"""Run or resume the prerehearsed 96 factual-memory decisions against the live model."""
import argparse
import asyncio
from contextvars import ContextVar
import fcntl
from getpass import getpass
import json
import os
from pathlib import Path

from check_hourly_choice_evidence import request_payload
from probe_frozen_hourly_branches import branch_kwargs, rehearse
from proto.app_entry.rollout import run_app_entry_rollout_hour
from proto.llm_trace import LLMRunInterrupted
from run_habit_execution_probe import digest, write_json
from run_hourly_strategy_factorial import archive_source
from run_strategy_memory_pairs import ENDPOINT, MODEL


CAP = 384
current_slot = ContextVar("branch_request")


class ProtocolError(LLMRunInterrupted):
    """A trace or input mismatch must stop the study."""


class Wire:
    """Mark each attempt just before HTTP dispatch; never store headers or credentials."""
    def __init__(self, prior_count):
        self.count = prior_count
        self.stopped = False

    async def meter(self, request):
        client, row = current_slot.get()
        body = json.loads(request.content)
        if (self.count >= CAP or row["state"] != "reserved" or
                request.method != "POST" or str(request.url) != ENDPOINT + "chat/completions" or
                body != dict(model=MODEL, messages=row["messages"], temperature=row["parameters"]["temperature"],
                             max_tokens=row["parameters"]["max_tokens"])):
            raise ProtocolError("Unexpected HTTP dispatch")
        self.count += 1
        row.update(dispatched=True, state="sent", dispatch_index=self.count)
        write_json(client.path, client.calls)


class CaseTransport:
    def __init__(self, provider, path, expected, wire):
        self.provider = provider
        self.path = path
        self.expected = expected
        self.wire = wire
        self.calls = json.loads(path.read_bytes()) if path.exists() else []
        self.cursor = 0

    async def atext_request(self, *, dialog, **parameters):
        request = dict(messages=dialog, parameters=parameters)
        phase = "initial" if parameters["temperature"] == 0.1 else "repair"
        if phase == "initial":
            if self.cursor == 0:
                module = "needs"
                if request != self.expected[0]:
                    raise ProtocolError("The initial Needs request differs from rehearsal")
            else:
                module = "plan"
                body = request_payload(request)
                reference = request_payload(self.expected[1])
                if (parameters != self.expected[1]["parameters"] or body["inputs"] != reference["inputs"]
                        or body["schema_version"] != reference["schema_version"]):
                    raise ProtocolError("The Plan observation or version differs from rehearsal")
        else:
            if self.cursor == 0 or parameters["temperature"] != 0.0:
                raise ProtocolError("Unexpected repair")
            module = self.calls[self.cursor - 1]["module"]

        prior = self.calls[:self.cursor]
        if (self.cursor >= 4 or any((r["module"], r["phase"]) == (module, phase) for r in prior)
                or (phase == "repair" and (not prior or prior[-1]["phase"] != "initial"))):
            raise ProtocolError("Unscheduled request or duplicate initial/repair")
        if self.cursor < len(self.calls):
            row = self.calls[self.cursor]
            self.cursor += 1
            if any(row.get(k) != v for k, v in dict(**request, module=module, phase=phase).items()):
                raise ProtocolError("Partial run cannot replay its saved request")
            if row["state"] == "ok":
                if row.get("model") != MODEL or not isinstance(row.get("raw"), str):
                    raise ProtocolError("Saved reply missing raw completion or model")
                return row["raw"]
            if row["state"] == "sent":
                row.update(state="error", error_type="InterruptedAfterDispatch")
                write_json(self.path, self.calls)
            if row["state"] == "error":
                raise LLMRunInterrupted(row["error_type"])
            if row["state"] != "reserved" or row["dispatched"]:
                raise ProtocolError("Unknown request journal state")
        else:
            row = dict(**request, module=module, phase=phase, state="reserved", dispatched=False)
            self.calls.append(row)
            self.cursor += 1
            write_json(self.path, self.calls)

        token = current_slot.set((self, row))
        try:
            r = await self.provider.chat.completions.create(
                model=MODEL, messages=dialog, max_tokens=parameters["max_tokens"],
                temperature=parameters["temperature"], timeout=parameters["timeout"])
        except Exception as exc:
            status = getattr(exc, "status_code", None)
            # The SDK wraps failures from httpx hooks. Never mistake a locally
            # rejected dispatch for a provider response or an observed decision.
            if not row["dispatched"] or isinstance(exc, ProtocolError):
                raise ProtocolError("HTTP dispatch failed before verified transmission") from None
            row.update(state="error", error_type=type(exc).__name__, http_status=status)
            write_json(self.path, self.calls)
            if status in (401, 402, 403, 429):
                self.wire.stopped = True
            raise LLMRunInterrupted(f"{type(exc).__name__} (HTTP {status})") from None
        finally:
            current_slot.reset(token)
        if not row["dispatched"]:
            raise ProtocolError("Reply without verified dispatch")
        raw = r.choices[0].message.content if r.choices else None
        row.update(raw=raw or "", response_id=r.id, model=r.model,
                   tokens=r.usage.total_tokens if r.usage else None, state="ok")
        if r.model != MODEL or not isinstance(raw, str):
            row.update(state="error", error_type="UnexpectedModel" if r.model != MODEL else "MissingContent")
        write_json(self.path, self.calls)
        if row["state"] == "error":
            self.wire.stopped = r.model != MODEL
            raise LLMRunInterrupted(row["error_type"])
        return row["raw"]


async def measure(client, base, case, cid):
    try:
        result = await run_app_entry_rollout_hour(llm=client, **branch_kwargs(base, case))
    except ProtocolError:
        raise
    except (LLMRunInterrupted, ValueError) as exc:
        record = dict(status="technical_failure", failure_type=type(exc).__name__, reason=str(exc))
        if getattr(exc, "audit", None):
            record["plan_audit"] = exc.audit
    else:
        result.bundle.validate()
        record = dict(status="ok", needs=result.needs.to_dict(), plan=result.plan.intent,
                      plan_detail=result.plan.to_dict(), resolution=result.needs.phone_use_resolution,
                      bundle=result.bundle.to_dict(), bundle_active=result.bundle.active, input_packet=result.input_packet)
    if client.cursor != len(client.calls):
        raise ProtocolError("Hour ended with unused archived replies")
    return dict(case_id=cid, **case, **record, requests=client.cursor, calls_sha256=digest(client.path))


async def run(args):
    import httpx
    from openai import AsyncOpenAI

    out = args.run_dir
    out.mkdir(parents=True, exist_ok=True)
    with (out / "run.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        frozen = json.loads(args.frozen.read_bytes())
        baseline = json.loads(args.rehearsal.read_bytes())
        rebuilt = await rehearse(frozen)
        if rebuilt != baseline or len(baseline["cases"]) != 96:
            raise ValueError("Current production requests do not reproduce the frozen rehearsal")
        design = dict(model=MODEL, endpoint=ENDPOINT, cap=CAP, cases=96,
                      frozen_sha256=digest(args.frozen), rehearsal_sha256=digest(args.rehearsal),
                      temperature=0.1, repair_temperature=0, max_calls_per_hour=4)
        manifest = out / "run.json"
        if manifest.exists():
            saved = json.loads(manifest.read_bytes())
            if any(saved.get(k) != v for k, v in design.items()) or saved["source_sha256"] != digest(out / "experiment_source.zip"):
                raise ValueError("The frozen run or source archive changed")
            verify_sources(out / "experiment_source.zip")
        else:
            if (out / "calls").exists() or (out / "decisions").exists():
                raise ValueError("Cannot resume an unbound run")
            archive = out / "experiment_source.zip"
            if archive.exists():
                verify_sources(archive)
            design["source_sha256"] = digest(archive) if archive.exists() else archive_source(out)
            write_json(manifest, design)
        call_dir, results_dir = out / "calls", out / "decisions"
        call_dir.mkdir(exist_ok=True)
        results_dir.mkdir(exist_ok=True)
        cases = frozen["cases"]
        pending = []
        indices = []
        for i, case in enumerate(cases):
            cid = f"{i+1:03}"
            calls_path, result_path = call_dir / f"{cid}.json", results_dir / f"{cid}.json"
            if calls_path.exists():
                indices.extend(row["dispatch_index"] for row in json.loads(calls_path.read_bytes()) if row["dispatched"])
            if result_path.exists():
                row = json.loads(result_path.read_bytes())
                if (row["case_id"] != cid or any(row[k] != v for k, v in case.items())
                        or row["calls_sha256"] != digest(calls_path)):
                    raise ValueError("Completed decision no longer matches its frozen case and calls")
            else:
                pending.append((i, cid, case, calls_path, result_path))
        if sorted(indices) != list(range(1, len(indices) + 1)):
            raise ValueError("Missing or duplicated HTTP dispatch index")
        if not pending:
            print(f"96/96 complete, {len(indices)} HTTP dispatches.", flush=True)
            return

        key = os.environ.get("ZHIPUAI_API_KEY") or getpass("智谱 API Key（隐藏输入）：")
        if not key.strip():
            raise SystemExit("Missing model credential")
        wire = Wire(len(indices))
        gate = asyncio.Semaphore(args.concurrency)
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False, event_hooks={"request":[wire.meter]}) as http:
            async with AsyncOpenAI(api_key=key.strip(), base_url=ENDPOINT, max_retries=0, http_client=http) as provider:
                async def one(item):
                    async with gate:
                        if wire.stopped:
                            return
                        i, cid, case, calls_path, result_path = item
                        client = CaseTransport(provider, calls_path, baseline["cases"][i]["requests"], wire)
                        record = await measure(client, frozen["bases"][str(case["agent_id"])], case, cid)
                        write_json(result_path, record)
                        print(f"{cid}/096 {record['status']} ({len(client.calls)} calls)", flush=True)
                await asyncio.gather(*(one(item) for item in pending))
        if wire.stopped:
            raise SystemExit("Provider suspended this run; saved all finished and failed requests.")
        print(f"96/96 complete, {wire.count} HTTP dispatches.", flush=True)


def verify_sources(archive):
    from zipfile import ZipFile
    root = Path(__file__).resolve().parent
    with ZipFile(archive) as files:
        for name in files.namelist():
            if name.startswith("proto/") or name in {
                    Path(__file__).name, "probe_frozen_hourly_branches.py", "probe_hourly_intention.py",
                    "probe_hourly_evidence.py", "check_hourly_choice_evidence.py", "run_habit_execution_probe.py"}:
                if files.read(name) != (root / name).read_bytes():
                    raise ValueError(f"Participating source changed since this run began: {name}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frozen", required=True, type=Path)
    parser.add_argument("--rehearsal", required=True, type=Path)
    parser.add_argument("--run-dir", required=True, type=Path)
    parser.add_argument("--concurrency", type=int, choices=(1,2,3,4), default=3)
    asyncio.run(run(parser.parse_args()))

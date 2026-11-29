"""Replay the clinic trial's frozen judgments and journal new downstream requests."""
from collections import Counter
import json
from pathlib import Path

from proto.llm_trace import _redact
from run_habit_execution_probe import digest, write_json
from run_login_value_pairs import Journal, MODEL, fingerprint, read_trace, require


PROTECTED = ("app_needs", "app_plan", "task_appraisal", "strategy")
DOWNSTREAM = ("support_preference", "helper", "attribution", "retry_review")
NATIVE_PARAMETERS = {"temperature", "timeout", "retries", "max_tokens"}


def _match_native(logged, request):
    require(logged["model"] == MODEL and logged["messages"] == _redact(request["messages"], ())
            and logged["parameters"] == {k: v for k, v in request["parameters"].items() if k in NATIVE_PARAMETERS},
            "Native request differs from the transport input")


def _answered(row):
    require(row["model"] == MODEL and row["state"] == "answered" and row["dispatched"] is True
            and isinstance(row["raw"], str) and row["response_id"]
            and row["request_sha256"] == fingerprint(row["request"]), "Unverified provider reply")


class SeedTransport:
    """Only dispatch unseen post-sample requests, using a per-branch physical journal."""

    configs = Journal.configs

    def __init__(self, source_trial_path, branch_path, physical_journal=None):
        source = Path(source_trial_path)
        self.branch = Path(branch_path)
        self.path = self.branch / "calls.json"
        require(source.resolve() != self.branch.resolve(), "Source and output trial must be different")
        self.physical = physical_journal
        self.cursor = 0
        self.calls = json.loads(self.path.read_bytes()) if self.path.exists() else []
        source_calls = source / "calls.json"
        self.source_hash = digest(source_calls)
        receipt = json.loads((source / "complete.json").read_bytes())
        require(receipt["artifacts"]["calls.json"] == self.source_hash, "Source calls differ from the sealed trial")
        rows = json.loads(source_calls.read_bytes())
        trace = read_trace(source / "trace")
        sent = [r for r in trace if r["kind"] == "request"]
        replies = {r["call_id"]: r for r in trace if r["kind"] == "response"}
        require(len(sent) == len(rows) == len(replies) == sum(r["kind"] == "response" for r in trace)
                and {r["call_id"] for r in sent} == set(replies), "Source trace/journal coverage differs")
        self.source = {}
        self.protected = []
        ordinals = Counter()
        for index, (req, row) in enumerate(zip(sent, rows, strict=True), 1):
            module, phase = req["module"], req["phase"]
            require(module in PROTECTED + DOWNSTREAM, "Unknown source module")
            _answered(row)
            _match_native(req, row["request"])
            reply = replies[req["call_id"]]
            require((reply["module"], reply["phase"], reply["raw"]) ==
                    (module, phase, _redact(row["raw"], ())), "Source native reply differs from provider answer")
            ordinals[module, phase] += 1
            key = module, phase, ordinals[module, phase]
            self.source[key] = (index, req["call_id"], row)
            if module in PROTECTED:
                require(index == len(self.protected) + 1, "Source decision stages are not a contiguous prefix")
                self.protected.append(key)
        require([m for m, phase, _ in self.protected if phase == "initial"] == list(PROTECTED),
                "Source lacks the expected frozen decision stages")
        self.ordinals = Counter()

    async def atext_request(self, dialog, **parameters):
        request = {"messages": dialog, "parameters": parameters}
        trace = read_trace(self.branch / "trace")
        require(trace and trace[-1]["kind"] == "request" and sum(r["kind"] == "request" for r in trace) == self.cursor + 1,
                "Expected one new native request at the transport boundary")
        req = trace[-1]
        _match_native(req, request)
        module, phase = req["module"], req["phase"]
        require(module in PROTECTED + DOWNSTREAM, "Unregistered seed experiment module")
        self.ordinals[module, phase] += 1
        key = module, phase, self.ordinals[module, phase]
        historical = self.source.get(key)
        reused = historical is not None and historical[2]["request_sha256"] == fingerprint(request) and historical[2]["request"] == request
        if self.cursor < len(self.protected) or module in PROTECTED:
            require(self.cursor < len(self.protected) and key == self.protected[self.cursor] and reused,
                    "Frozen pre-sample decision or repair changed")

        prior = self.calls[self.cursor] if self.cursor < len(self.calls) else None
        origin = "original" if reused else "new"
        if prior is not None:
            require((prior["origin"], prior["module"], prior["phase"], prior["ordinal"], prior["request"]) ==
                    (origin, *key, request), "Previously recorded logical exchange changed")
        if reused:
            index, source_id, row = historical
            source_hash, row_hash = self.source_hash, fingerprint(row)
            physical_index = None
        else:
            require(self.physical is not None, "Offline replay encountered a new downstream request")
            if prior is not None:
                require(self.physical.cursor < len(self.physical.calls), "A recorded physical response is missing")
            await self.physical.atext_request(dialog, **parameters)
            physical_index = self.physical.cursor
            row = self.physical.calls[physical_index - 1]
            _answered(row)
            require(row["request"] == request, "Physical provider request differs")
            index = source_id = source_hash = row_hash = None
        combined = dict(row, origin=origin, physical_dispatched=not reused, module=module, phase=phase, ordinal=key[2],
                        source_index=index, source_call_id=source_id, source_calls_sha256=source_hash,
                        source_row_sha256=row_hash, physical_index=physical_index)
        if prior is not None:
            require(prior == combined, "Logical exchange provenance or reply changed on resume")
        else:
            self.calls.append(combined)
            write_json(self.path, self.calls)
        self.cursor += 1
        return row["raw"]

    def finish(self, require_all_source=False):
        require(self.cursor == len(self.calls) and self.cursor >= len(self.protected),
                "Incomplete frozen-stage or resumed logical coverage")
        reused = sum(r["origin"] == "original" for r in self.calls)
        new = self.cursor - reused
        if self.physical is not None:
            require(self.physical.cursor == len(self.physical.calls) == new, "Unmatched physical provider exchanges")
        if require_all_source:
            require([r["source_index"] for r in self.calls] == list(range(1, len(self.source) + 1)),
                    "Golden seed did not reproduce every source exchange in order")
        return {"logical": self.cursor, "original_reuse": reused, "physical": new}

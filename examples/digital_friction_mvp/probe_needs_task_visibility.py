"""Paired, single-hour Needs→Plan tests on the three-person pilot's archived task windows."""

import argparse
import asyncio
from collections import defaultdict
from getpass import getpass
import json
import os
from pathlib import Path
import random

from check_hourly_channel_replay import RecordedReplies, event, require
from check_hourly_choice_evidence import exchanges, request_payload
from proto.agent_checkpoint import _decode
from proto.app_entry.intention_contract import with_actionable_task_facts
from proto.app_entry.rollout import run_app_entry_rollout_hour
from proto.llm_trace import LLMRunInterrupted
from proto.world_checkpoint import _digest
from run_frozen_hourly_branches import CaseTransport, ProtocolError, Wire
from run_habit_execution_probe import digest, scenario, write_json
from run_strategy_memory_pairs import ENDPOINT, MODEL
from select_phone_habit_cases import canonical, sha


SLOTS = [(person, day, hour) for person in (1, 2) for day, hour in ((4, 9), (5, 3), (7, 9))]
ARMS = ("baseline", "visible", "baseline_repeat")


def archive_hours(folder, checkpoint):
    config = json.loads((folder / "resolved_config.json").read_bytes())
    envelope = json.loads(checkpoint.read_bytes())
    boundary = envelope["data"]
    require(_digest(boundary) == envelope["sha256"] and boundary["parent_group"] == folder.name,
            "Checkpoint does not match the archived run")
    require(digest(folder / "experiment_source.zip") == config["source_sha256"], "Archived source hash mismatch")
    snaps = {actor["id"]: _decode(actor["status"]["proto_day4_replay_snapshot"]) for actor in boundary["actors"]
             if actor["id"] in (1, 2)}
    hours = defaultdict(list)
    for path in sorted((folder / "trace").glob("llm-requests-*.jsonl")):
        for line in path.open():
            row = json.loads(line)
            slot = row.get("agent_id"), row.get("talkingdata_day"), row.get("hour")
            if slot in SLOTS and row["module"] in ("app_needs", "app_plan", "hourly_intention", "app_entry"):
                require(row["group_id"] == folder.name and row["code_hash"] == config["source_sha256"],
                        "Foreign archived trace")
                hours[slot].append(row)
    return config["runtime"], snaps, hours


async def rehearse(folder, checkpoint):
    cfg, snaps, hours = archive_hours(folder, checkpoint)
    stimuli = {}
    for agent, day, hour in SLOTS:
        rows = hours[agent, day, hour]
        route = event(rows, "hourly_intention", "hourly_intention")
        require(route["opportunity_ids"] and route["goal_state_before"] is None, "Expected a visible opportunity")
        messages, replies = [], []
        for module in ("app_needs", "app_plan"):
            linked = exchanges(rows, module, route)
            require(len(linked) == 1 and linked[0][2]["status"] == "ok", "Expected an accepted archived first reply")
            request, response, _ = linked[0]
            messages.append({k: request[k] for k in ("messages", "parameters")})
            replies.append(response["raw"])
        needs_source = event(rows, "app_needs", "request", phase="initial")
        snap = snaps[agent]
        case = dict(agent_id=agent, talkingdata_day=day, hour=hour, device_id=snap["device_id"],
                    old_query_id=needs_source["query_id"], old_messages_sha256=sha(canonical(needs_source["messages"])))
        kwargs = scenario(case, rows, snap, cfg)
        kwargs.update(hourly_evidence_mode=cfg["proto_hourly_evidence_mode"],
                      phone_use_needs_version=cfg["proto_app_entry_phone_use_needs_version"],
                      paired_environment_seed=cfg["proto_paired_environment_seed"])
        cid = f"P{agent:02}-D{day}-{hour:02}"
        for arm in ARMS:
            kwargs_arm = dict(kwargs, needs_sees_actionable_tasks=arm == "visible")
            replay = RecordedReplies(replies)
            result = await run_app_entry_rollout_hour(llm=replay, **kwargs_arm)
            require(len(replay.requests) == 2 and result.plan.intent["kind"] == route["executed_choice"]
                    and result.bundle.primary_context == event(rows, "app_entry", "entry")["primary_context"],
                    "Archived route differs from replay")
            if arm == "visible":
                old, new = messages[0], replay.requests[0]
                original = request_payload(old)["inputs"]
                expected = with_actionable_task_facts(original, request_payload(messages[1])["inputs"])
                require(new["parameters"] == old["parameters"] and new["messages"][0] == old["messages"][0]
                        and list(expected.keys() - original.keys()) == ["actionable_task_facts"]
                        and expected["actionable_task_facts"] and request_payload(new) == {"inputs": expected}
                        and replay.requests[1] == messages[1], "Uncontrolled treatment input difference")
            else:
                require(replay.requests == messages, "Rebuilt baseline differs from the original wire messages")
            stimuli[cid, arm] = kwargs_arm, replay.requests
    return stimuli


async def main(args):
    os.umask(0o077)
    trials = await rehearse(args.archive, args.checkpoint)
    ordered = list(trials)
    random.Random(1128).shuffle(ordered)
    output = args.output
    output.mkdir(parents=True, exist_ok=False)
    write_json(output / "design.json", dict(source=args.archive.name, model=MODEL, order=ordered,
               archived_hours=len(SLOTS), conditions=list(ARMS), max_requests=4 * len(ordered),
               trace_hashes={k.name: digest(k) for k in (args.archive / "trace").glob("*.jsonl")},
               request_hashes={f"{cid}-{arm}": [_digest(req) for req in requests]
                               for (cid, arm), (_, requests) in trials.items()},
               scope="Only a frozen single-hour rollout and emitted App bundle; no state writeback or task settlement."))
    print(f"Verified {len(ordered)} frozen points across {len(SLOTS)} windows. {output}", flush=True)
    if not args.live:
        return
    import httpx
    from openai import AsyncOpenAI

    key = os.getenv("ZHIPUAI_API_KEY") or os.getenv("LLM_API_KEY") or getpass("智谱 API Key（隐藏）：")
    wire = Wire(0)
    http = httpx.AsyncClient(trust_env=False, follow_redirects=False, event_hooks={"request": [wire.meter]})
    results = []
    async with AsyncOpenAI(api_key=key.strip(), base_url=ENDPOINT, max_retries=0, http_client=http) as provider:
        for cid, arm in ordered:
            kwargs, expected = trials[cid, arm]
            client = CaseTransport(provider, output / f"{cid}-{arm}.json", expected, wire)
            try:
                result = await run_app_entry_rollout_hour(llm=client, **kwargs)
                result.bundle.validate()
                row = dict(status="ok", intent=result.plan.intent["kind"], dominant_need=result.needs.dominant_need,
                           needs=result.needs.need_pressures, primary_context=result.bundle.primary_context,
                           active=result.bundle.active, reason=result.plan.intent["reason"])
            except ProtocolError:
                raise
            except (LLMRunInterrupted, ValueError) as exc:
                row = dict(status="technical_failure", reason=str(exc))
            results.append(dict(window=cid, arm=arm, requests=client.cursor, **row))
            write_json(output / "results.json", dict(dispatched=wire.count, points=results))
            print(cid, arm, row.get("intent", row["status"]), flush=True)
            if wire.stopped:
                raise RuntimeError("Stopped after a provider error")
    require(wire.count == sum(row["requests"] for row in results), "Request count mismatch")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("archive", type=Path)
    cli.add_argument("checkpoint", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("--live", action="store_true")
    asyncio.run(main(cli.parse_args()))

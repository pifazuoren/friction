"""Exercise the fixed hourly route from frozen ten-person states, with archived answers only."""
import argparse
import asyncio
from collections import Counter
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from frozen_login_value_world import build_freeze, open_value_world, run_value_case


async def freeze(run, checkpoint_dir, workspace):
    source = workspace / "source"
    source.mkdir(mode=0o700, parents=True, exist_ok=False)
    (source / "control.path").write_text(str(run.resolve()))
    for name in ("day3.json", "answers.jsonl"):
        (source / name).symlink_to((checkpoint_dir / name).resolve(strict=True))
    slots = [(person, 4, 9) for person in range(1, 11)] + [(6, 5, 9)]
    await build_freeze(source, workspace / "frozen", slots)


class ArchivedHour:
    def __init__(self, events):
        self.requests = {}
        self.counts = Counter()
        self.missing_phone = False
        responses = {e["call_id"]: e["raw"] for e in events if e["kind"] == "response"}
        for e in events:
            if e["kind"] == "request":
                self.requests[e["module"], e["phase"]] = (e["messages"], responses[e["call_id"]])

    async def atext_request(self, dialog, **parameters):
        from check_social_memory_run import request_packet
        from proto.app_entry.intention_contract import NOTICEBOARD_TARGET_CONTRACT, TASK_DISPOSITION_VERSION
        from proto.llm_trace import LLMRunInterrupted

        packet = request_packet({"messages": dialog})
        version = packet.get("schema_version")
        module = {None: "app_needs", TASK_DISPOSITION_VERSION: "app_plan",
                  "ordinary_activity_after_task_v1": "task_phone_activity"}.get(version)
        phase = "repair" if self.counts[module] else "initial"
        self.counts[module] += 1
        key = module, phase
        if module == "task_phone_activity" and key not in self.requests:
            # This downstream decision never happened on the recorded trajectory.
            self.missing_phone = True
            raise LookupError("No archived ordinary-phone reply for this person-hour")
        if key not in self.requests:
            raise LLMRunInterrupted(f"Unexpected request in offline probe: {key}")
        original, reply = self.requests[key]
        if module == "app_plan":
            if phase == "initial":
                if (packet.pop("noticeboard_target_contract", None) != NOTICEBOARD_TARGET_CONTRACT
                        or packet != request_packet({"messages": original})):
                    raise LLMRunInterrupted("Task facts, menu or settings changed in addition to target handling")
            elif packet.get("repair_field") != "noticeboard_target":
                raise LLMRunInterrupted("Expected only the unresolved noticeboard target to be clarified")
        elif dialog != original:
            raise LLMRunInterrupted("Non-Plan archived request differs from original")
        return reply


async def verify(workspace, output):
    from check_hourly_intention_run import check_goal_step, check_plan_calls
    from proto.app_entry.intention_contract import NOTICEBOARD_TARGET_CONTRACT
    from score_weekly_behavior import read, route_details, traces

    frozen = workspace / "frozen"
    manifest = read(frozen / "manifest.json")
    cases = manifest["cases"]
    history, _ = traces(Path(manifest["control"]), {c["agent_id"] for c in cases})
    results = []
    with TemporaryDirectory(dir=workspace) as tmp:
        scratch = Path(tmp)
        meter = scratch / "provider-http"
        os.environ["AGENTSOCIETY_LLM_HTTP_METER_DIR"] = str(meter)
        async with open_value_world(frozen, scratch / "native", noticeboard_target_contract=NOTICEBOARD_TARGET_CONTRACT) as sim:
            for case in cases:
                events = history[case["agent_id"], case["day"], case["hour"]]
                previous, _, _, _ = route_details(events)
                transport = ArchivedHour(events)
                folder = scratch / case["id"]
                await run_value_case(sim, frozen, case, "urgency_tomorrow", transport, folder)
                observed = [json.loads(line) for f in folder.glob("*.jsonl") for line in f.read_text().splitlines()]
                route, packet, _, _ = route_details(observed)
                check_plan_calls(observed, route)
                actor = sim._id2agent[case["agent_id"]]
                ledger = await actor.status.get("proto_goal_state_json", {})
                check_goal_step(route, ledger.get("goal"), packet["inputs"], None, False)
                offered = [a for a in packet["actions"] if a.startswith("check_noticeboard@")]
                receipt = route.get("noticeboard_result")
                if case["day"] == 4:
                    token, = offered
                    target = packet["targets"][token.split("@")[1]]
                    if (target != case["opportunity_id"] or transport.counts["app_plan"] != 1
                            or route["executed_choice"] != "check_noticeboard" or not receipt
                            or receipt["opportunity_id"] != target or receipt["sim_hour"] != 81
                            or ledger["opportunities"][target]["status"] != "resolved_offline"
                            or ledger["opportunities"][target]["template"]["task_id"] != receipt["task_id"]
                            or ledger["opportunities"][target]["noticeboard_result"] != receipt
                            or route["task_started"] or receipt["source"] != "community_noticeboard"):
                        raise ValueError(f"Missing or incorrect settlement for {case['id']}")
                else:
                    if (len(offered) != 2 or transport.counts["app_plan"] != 2 or receipt
                            or route["executed_choice"] or not route["technical_failure"]
                            or any(ledger["opportunities"][oid].get("noticeboard_result")
                                   for oid in packet["targets"].values())):
                        raise ValueError("Unresolved choice executed or failed to request clarification")
                results.append(dict(person_hour=case["id"], previous_action=previous.get("executed_choice"),
                                    actual_action=route.get("executed_choice"), board_targets=len(offered),
                                    plan_replies=transport.counts["app_plan"], verified_receipt=bool(receipt),
                                    place=receipt["place"] if receipt else None,
                                    round_trip_minutes=receipt["round_trip_minutes"] if receipt else None,
                                    ordinary_phone_reply_unavailable=transport.missing_phone))
        if not meter.is_dir() or any(p.stat().st_size for p in meter.glob("*.jsonl")):
            raise ValueError("Missing HTTP meter or unexpected provider traffic in offline execution")
    report = dict(source_run=Path(manifest["control"]).name, frozen_checkpoint_sha256=manifest["checkpoint_sha256"],
                  matched_parent_exchanges=manifest["replayed_model_exchanges"], new_model_calls=0, cases=results)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    setup = sub.add_parser("freeze")
    for name in ("run", "checkpoint_dir", "workspace"):
        setup.add_argument(name, type=Path)
    replay = sub.add_parser("verify")
    replay.add_argument("workspace", type=Path)
    replay.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.command == "freeze":
        asyncio.run(freeze(args.run, args.checkpoint_dir, args.workspace.resolve()))
    else:
        asyncio.run(verify(args.workspace.resolve(), args.output))

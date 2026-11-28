"""Reconstruct post-admission decision inputs from fixed settlements, ablating one feedback term."""
import argparse
import asyncio
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from unittest.mock import patch

from audit_p03_login_efficacy import INPUTS, LOGIN, read, require
from check_social_memory_run import attempt_rows_table_name, request_packet
from proto import experience_memory as memory
from proto import llm_psychology as psychology
from proto.agent_checkpoint import _decode
from proto.memory.packet import build_task_relevant_memory_packet
from proto.models import AttemptOutcome, AttemptStrategy, DailyReflection, DigitalTask, HelplessnessUpdateInput
from proto.state_update import apply_helplessness_update
from proto.world_checkpoint import _digest, _file_digest

CONTROL = "scheduled_login_20261128_210152_5a8a01"
TEN = "scheduled_login_20261128_164754_f22f29"
# Three admitted high-information-value decisions plus the earliest D4 login by a
# different ten-person resident with prior helpless nonattempt and prior success.
CASES = [(3, 4, 10, CONTROL, "006"), (3, 5, 19, CONTROL, "009"),
         (2, 4, 15, CONTROL, "003"), (5, 4, 9, TEN, None)]
SUMMARY = ("recent_negative_feedback_ratio", "recent_avoid_ratio", "recent_help_seek_ratio",
           "recent_same_task_failure_count", "recent_failure_pressure")
MEMORY = ("task_domain_memory", "help_effect_memory", "recent_episode_buffer", "rationale_memory")


def inputs_at(trace, actor, day, hour):
    packet = {}
    for path in sorted(trace.glob("*.jsonl")):
        with path.open() as stream:
            for entry in map(json.loads, stream):
                if (entry.get("agent_id"), entry.get("simulation_day"), entry.get("hour")) != (actor, day-1, hour):
                    continue
                if entry["kind"] == "request" and entry["module"] in ("task_appraisal", "strategy") and entry["phase"] == "initial":
                    require(entry["module"] not in packet, "Ambiguous decision at target hour")
                    packet[entry["module"]] = request_packet(entry)
    require(set(packet) == {"strategy", "task_appraisal"}, "Missing admitted decision")
    return packet["task_appraisal"], packet["strategy"]


def event_log_entry(event, data):
    """Recover the documented facts used by the reflection and compact event-log views."""
    out = data["outcome"]
    request = data["support_request"] or {}
    response = data["support_response"] or {}
    decision = {k: data[k] for k in ("episode_id", "requested_strategy_type", "support_request_id",
                                     "support_delivery_status", "support_request", "support_response")}
    decision.update({k: out[k] for k in ("help_used", "avoid_reason", "support_mode", "support_quality",
                                         "event_level_uncontrollability")})
    if request:
        decision.update({k: request[k] for k in ("requested_support_style", "requested_support_style_source") if k in request})
        decision.update({k: response[k] for k in ("support_style", "instruction_quality", "autonomy_preservation",
                                                 "proxy_completion_level") if k in response})
    decision.update(primary_reason=out["outcome_type"], strategy_type=data["strategy"]["strategy_type"])
    valence = "positive" if out["success"] else ("negative" if out["negative_feedback"] else "neutral")
    return dict(day=event["day"], t=event["t"], attempt_uid=event["task_id"], scenario=event["task_family"],
                outcome=valence, decision=decision)


def next_update(state, task, out, appraisal, day, cfg):
    domain = state["task_domain_memory"][task.task_family]
    return apply_helplessness_update(HelplessnessUpdateInput(
        helplessness_now=state["helplessness_now"], outcome_type=out.outcome_type,
        consecutive_failures=state["consecutive_failures"], support_quality=out.support_quality,
        event_level_uncontrollability=out.event_level_uncontrollability,
        task_self_efficacy=domain["task_self_efficacy"], controllable_success_memory=domain["controllable_success_memory"],
        felt_control=appraisal["felt_control"], expected_help_effectiveness=appraisal["expected_help_effectiveness"],
        avoid_reason=out.avoid_reason, support_mode=out.support_mode,
        event_attribution_locus=out.event_attribution_locus, event_attribution_stability=out.event_attribution_stability,
        event_attribution_scope=out.event_attribution_scope, event_attribution_confidence=out.event_attribution_confidence,
        helplessness_update_mode=cfg.proto_helplessness_update_mode, h_update_calibration_mode=cfg.proto_h_update_calibration_mode,
        h_update_negative_scale=cfg.proto_h_update_negative_scale, h_update_damping_strength=cfg.proto_h_update_damping_strength,
        h_update_damping_power=cfg.proto_h_update_damping_power, h_update_damping_floor=cfg.proto_h_update_damping_floor,
        h_update_daily_harm_cap=cfg.proto_h_update_daily_harm_cap,
        h_update_daily_harm_used_before=state["daily_harm_used"] if day == state["last_day"] else 0.0))


def initial(profile, h):
    return dict(task_domain_memory=memory.build_initial_task_domain_memory(**profile),
                help_effect_memory=memory.build_initial_help_effect_memory(),
                recent_episode_buffer=[], rationale_memory=[], helplessness_now=h, consecutive_failures=0,
                daily_harm_used=0, last_day=-1)


def advance(state, row, data, cfg, penalize):
    task = DigitalTask(**data["task"])
    outcome = AttemptOutcome(**data["outcome"])
    appraisal = data["task_appraisal"]
    if penalize:
        require(state["task_domain_memory"][task.task_family]["task_self_efficacy"] == data["memory_features"]["task_self_efficacy"],
                "Historical starting efficacy mismatch")
    updated = next_update(state, task, outcome, appraisal, row["day"], cfg)
    if penalize:
        require(updated.to_dict() == data["update"], f"Historical H update mismatch: {data['episode_id']}")
    preference = {k: data["support_request"][k] for k in ("requested_support_style","requested_support_style_source")
                  if data.get("support_request") and k in data["support_request"]}
    with patch.object(memory, "load_runtime_config", return_value=cfg):
        m = memory.update_experience_memory(task=task, strategy=AttemptStrategy(**data["strategy"]), outcome=outcome,
            day=row["day"], helplessness_delta=updated.delta, **{k:state[k] for k in MEMORY},
            task_appraisal_result=appraisal, support_response=data["support_response"] or None, tick_seconds=row["t"],
            requested_strategy_type=data["requested_strategy_type"], support_request_id=data["support_request_id"],
            support_delivery_status=data["support_delivery_status"], penalize_helpless_nonattempt=penalize, **preference)
    if penalize:
        require(m["task_domain_snapshot"] == data["task_domain_snapshot"] and m["recent_episode_summary"] == data["recent_episode_summary"],
                "Historical post-event memory differs")
    state.update({k:m[k] for k in MEMORY}, helplessness_now=updated.helplessness_after,
                 consecutive_failures=updated.next_consecutive_failures, last_day=row["day"],
                 daily_harm_used=updated.daily_harm_used_after)
    return dict(helplessness_now=updated.helplessness_after, helplessness_delta=updated.delta,
                domain_efficacy=m["task_domain_snapshot"]["task_self_efficacy"],
                login_efficacy=m["task_domain_memory"][LOGIN]["task_self_efficacy"])


async def build_case(data_root, db, selection):
    actor, day, hour, group, trial = selection
    slot = f"P{actor:02}-D{day}-{hour:02}"
    runs = data_root/"runs"
    control = runs/"scheduled_login"/group
    trace = runs/"login_value/paired_20261128_01/trials"/trial/"trace" if trial else control/"trace"
    app, strat = inputs_at(trace, actor, day, hour)
    task = DigitalTask(**strat["task"])
    require(task.task_family == LOGIN, "Expected login decision")
    config = read(control/"resolved_config.json")
    require(config["source_sha256"] == _file_digest(control/"experiment_source.zip"), "Control source digest changed")
    cfg = SimpleNamespace(**config["runtime"])
    require(not cfg.proto_llm_daily_reflection_enabled and not cfg.proto_llm_event_appraisal_enabled,
            "Fixed observations require deterministic reflection and post-event emotion updates")
    meta, = control.glob("run_meta_*.json")
    experiment = read(meta)["exp_id"]
    table = attempt_rows_table_name(experiment)
    cutoff = (day-1, hour*3600+1)
    rows = list(db.execute(f"SELECT * FROM {table} WHERE agent_id=? AND (day,t)<(?,?) ORDER BY day,t,id",
                           (actor,*cutoff)))
    profile = {k:app["Agent Profile"][k] for k in INPUTS}
    snapshot = None
    if trial:
        frozen = runs/"reflection_rebuild/control_04"
        case, = [x for x in read(frozen/"manifest.json")["cases"] if x["id"] == slot]
        saved = read(frozen/case["snapshot"])
        require(_digest(saved["data"]) == saved["sha256"] == case["state_sha256"], "Frozen digest differs")
        snap, = [a for a in saved["data"]["actors"] if a["id"] == actor]
        snapshot = {k:_decode(v) for k,v in snap["status"].items()}
    initial_h = rows[0]["helplessness_before"] if rows else snapshot["helplessness_score"]
    arms = {name:initial(profile, initial_h) for name in ("original", "no_penalty")}
    source_events, ledger = [], []
    for e in rows:
        payload = json.loads(e["payload_json"])
        event = event_log_entry(e, payload)
        require(event["decision"]["episode_id"] == f"{e['task_id']}@{e['day']}/{float(e['t'])}", "Wrong historical episode key")
        source_events.append(event)
        entry = dict(episode_id=payload["episode_id"], sqlite_row_id=e["id"], payload_sha256=sha256(e["payload_json"].encode()).hexdigest(),
                     day=e["day"]+1, hour=int(e["t"]//3600), task_family=e["task_family"], outcome=e["outcome_type"],
                     avoid_reason=payload["outcome"]["avoid_reason"], avoid_reason_source=payload["outcome"]["avoid_reason_source"],
                     strategy=e["strategy_type"], requested=payload["requested_strategy_type"], delivery=payload["support_delivery_status"])
        for name, state in arms.items():
            entry[name] = advance(state, e, payload, cfg, penalize=name=="original")
        ledger.append(entry)
    reflection = dict(proto_daily_reflection={}, proto_daily_reflection_history=[], proto_last_reflection_day=-1)
    with patch.object(psychology, "load_runtime_config", return_value=cfg):
        for current in range(1,day):
            updates, _ = await psychology.maybe_generate_daily_reflection(llm=None, current_day=current,
                last_reflection_day=reflection["proto_last_reflection_day"], event_log=source_events,
                digital_emotion_state={}, task_domain_memory={}, help_effect_memory={},
                reflection_history=reflection["proto_daily_reflection_history"])
            reflection.update(updates)
    sidecar = runs/"reflection_repair/cohort_history_20261128"/f"{group}.json"
    require(reflection == read(sidecar)["days"][str(day-1)][str(actor)], "Corrected reflection reconstruction differs")
    common = DailyReflection.from_dict(psychology.reflection_for_decision(reflection["proto_daily_reflection"])).to_dict()
    require(common == strat["daily_reflection"], "Wire reflection is stale at selected point")
    if snapshot is not None:
        require(all(arms["original"][k]==snapshot[k] for k in MEMORY) and all(reflection[k]==snapshot[k] for k in reflection)
                and arms["original"]["helplessness_now"]==snapshot["helplessness_score"]
                and arms["original"]["consecutive_failures"]==snapshot["proto_consecutive_failures"], "Corrected checkpoint differs")
    for name, state in arms.items():
        feats = memory.extract_memory_features(task=task, helplessness_score=state["helplessness_now"],
                task_domain_memory=state["task_domain_memory"], help_effect_memory=state["help_effect_memory"],
                recent_episode_buffer=state["recent_episode_buffer"])
        summary = {k:getattr(feats,k) for k in SUMMARY}
        packet = build_task_relevant_memory_packet(task=task, task_domain_memory=state["task_domain_memory"],
                help_effect_memory=state["help_effect_memory"], recent_episode_summary=summary, event_log=source_events,
                recent_episode_buffer=state["recent_episode_buffer"], simulation_day=cutoff[0],tick_seconds=cutoff[1])
        state.update(task_relevant_memory=packet,recent_episode_summary=summary,task_self_efficacy=feats.task_self_efficacy,
                     effective_helplessness=feats.effective_helplessness,help_success_rate_smoothed=feats.help_success_rate_smoothed)
        if name == "original":
            wire_memory = psychology._strategy_task_memory_context(packet)
            for key in wire_memory:
                require(wire_memory[key] == strat["task_relevant_memory"][key], f"{slot}: wire memory differs at {key}")
            require(wire_memory == strat["task_relevant_memory"] and psychology._strategy_recent_context(summary) == strat["recent_episode_summary"]
                    and round(feats.effective_helplessness,4)==strat["effective_helplessness"]
                    and round(feats.task_self_efficacy,4)==strat["task_self_efficacy"]
                    and round(state["helplessness_now"],4)==app["Current Status"]["helplessness_now_0_100"],
                    f"{slot}: reconstructed decision inputs differ from actual wire")
    return dict(id=slot, agent_id=actor,day=day,hour=hour,task_id=task.task_id,trace_dir=str(trace),
                control_dir=str(control),experiment_id=experiment,source_sha256=config["source_sha256"],
                supported_by_full_checkpoint=snapshot is not None,episode_ids=[x["episode_id"] for x in ledger],
                shared_reflection=common,reflection_state=reflection,ledger=ledger, conditions=arms)


async def run(data):
    with closing(sqlite3.connect((data/"sqlite.db").resolve().as_uri()+"?mode=ro",uri=True)) as db:
        db.row_factory = sqlite3.Row
        return {"scope":"fixed observed settlements and historical judgments, post-admission decision inputs",
                "cases":[await build_case(data.resolve(),db,selection) for selection in CASES]}


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("data",type=Path)
    cli.add_argument("output",type=Path)
    args=cli.parse_args()
    result=asyncio.run(run(args.data))
    args.output.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    with args.output.open("x",encoding="utf8") as fp:
        json.dump(result,fp,ensure_ascii=False,allow_nan=False,indent=2)
        fp.write("\n")

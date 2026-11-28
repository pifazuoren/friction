"""Reconstruct P03's historical strategy and isolate the displayed login self-efficacy score."""
import argparse
from collections import Counter, defaultdict
from copy import deepcopy
import hashlib
import json
from math import isclose
from pathlib import Path
import random
import re
from statistics import mean
from itertools import combinations, product

from audit_pending_hours import db_actions
from proto.llm_psychology import _extract_json_object, _sanitize_strategy_deliberation

ROOT = Path(__file__).resolve().parents[2]
RUNS = ROOT / "agentsociety_data/runs"
HIST = RUNS / "task_reminder_comparison/three_arms_7gw7fb85"
SPLIT = RUNS / "scheduled_login/scheduled_login_20261129_002350_6efc9b"
DIR = RUNS / "pending_cause_20261129/p03"
REPORT = ROOT / "report/2026结项/仓库发布/2026-11-29"
INIT = REPORT.parent / "2026-11-28/p03-login-efficacy.json"
ACTIONS = ("attempt_self", "seek_help_then_attempt", "avoid")
SCORES = ("attempt_self_score", "seek_help_score", "avoid_score")
EFF = re.compile(r'("(?:task_self_efficacy|same_task_task_self_efficacy)"\s*:\s*)[\d.]+')
ARMS = ("control", "treatment")


def require(flag, msg):
    if not flag:
        raise ValueError(msg)


def read(path):
    return json.loads(path.read_bytes())


def lines(path):
    return [json.loads(s) for s in path.read_bytes().splitlines() if s.strip()]


def digest(x):
    return hashlib.sha256(json.dumps(x, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def trace(folder):
    files = list((folder / "trace").glob("*.jsonl"))
    require(len(files) == 1, "Expected one native worker trace")
    return [x for x in lines(files[0]) if x.get("agent_id") == 3 and x.get("talkingdata_day") in (4, 5, 6, 7)]


def scalar_edit(messages, initial):
    changed = deepcopy(messages)
    user, = [m for m in changed if m["role"] == "user"]
    text = user["content"]
    packet = json.loads(text[text.index("{"):])
    score = packet["task_self_efficacy"]
    require(score == packet["task_relevant_memory"]["same_task_task_self_efficacy"] != initial,
            "Unexpected login self-efficacy display")
    replacement, n = EFF.subn(lambda m: m[1] + str(initial), text)
    require(n == 2, "Expected exactly two copies of one score")
    corrected = json.loads(replacement[replacement.index("{"):])
    corrected["task_self_efficacy"] = corrected["task_relevant_memory"]["same_task_task_self_efficacy"] = score
    require(corrected == packet, "Additional change beyond efficacy")
    user["content"] = replacement
    return changed, packet


def reconstructed(parsed, rule, draw, threshold):
    # Recompute the historical hybrid and sampler floor independently of the online runner.
    llm = [parsed[k] for k in SCORES]
    norm = [n / sum(llm) for n in llm] if sum(llm) else [1 / 3] * 3
    blend = [0.30 * rule[a] + 0.70 * s for a, s in zip(ACTIONS, norm)]
    if parsed["judge_confidence"] < threshold:
        blend = [rule[a] for a in ACTIONS]
    clipped = [max(0.05, x) for x in blend]
    weights = [x / sum(clipped) for x in clipped]
    action = ACTIONS[0] if draw <= weights[0] else ACTIONS[1] if draw <= sum(weights[:2]) else ACTIONS[2]
    return dict(raw_scores=dict(zip(ACTIONS, llm)), judge_confidence=parsed["judge_confidence"],
                rule_fallback=parsed["judge_confidence"] < threshold, strategy_weights=dict(zip(ACTIONS, weights)),
                nonavoid_probability=sum(weights[:2]), strategy_draw=draw, sampled_strategy=action)


def prepare():
    control = Path((HIST / "control.path").read_text().strip())
    rows = trace(control)
    split = trace(SPLIT)
    db = RUNS.parent / "sqlite.db"
    old_actions = {k: v for k, v in db_actions(control, db).items() if k[0] == 3}
    require(not any(k[0] == 3 for k in db_actions(SPLIT, db)), "Split-menu SQLite has P03 operations")
    tape = defaultdict(list)
    for row in lines(HIST / "answers.jsonl"):
        if row.get("agent_id") == 3:
            tape[row["day"] + 1, row["tick"] // 3600].append(row)
    cfg = read(control / "resolved_config.json")["runtime"]
    require(cfg["proto_bayesian_policy_lite_mode"] == "off" and cfg["proto_llm_psychology_mode"] == "hybrid"
            and not cfg["proto_llm_psychology_cache_enabled"], "Unexpected strategy selection mode")
    threshold = cfg["proto_llm_psychology_min_confidence"]
    initial = read(INIT)["initialization"]["task_self_efficacy"]
    daily, cases, planned = {}, {}, []
    for day in range(4, 8):
        day_rows = [r for r in rows if r["talkingdata_day"] == day]
        split_rows = [r for r in split if r["talkingdata_day"] == day]
        hours = [r for r in split_rows if r["kind"] == "hourly_intention" and r["opportunity_ids"]]
        require(not any(r["module"] == "strategy" and r["kind"] == "request" for r in split_rows),
                "A separated-menu resident really reached strategy")
        entries = sorted([r for r in day_rows if r["module"] == "strategy" and r["kind"] == "request"
                          and r["phase"] == "initial"], key=lambda r:r["tick_seconds"])
        records = []
        for entry in entries:
            hour = entry["hour"]
            same = [r for r in day_rows if r.get("tick_id") == entry["tick_id"]]
            def one(module, kind):
                match, = [r for r in same if (r["module"], r["kind"]) == (module, kind)]
                return match
            sample, result = one("strategy", "sample"), one("task", "decision")
            route, settled = one("hourly_intention", "hourly_intention"), one("hourly_intention", "goal_outcome")
            reply = one("strategy", "response")
            require(result["episode_id"] == settled["episode_id"] and result["action"] == sample["action"]
                    and result["strategy_source"] == "hybrid_blended" and sample["environment_pair_seed"] == 101
                    and result["task_family"] == "account_login_verification", "Unmatched historical strategy")
            dbrow = old_actions.pop((3, day, hour))
            require(dbrow["episode_id"] == result["episode_id"] and dbrow["strategy_type"] == result["action"]
                    and dbrow["outcome_type"] == result["outcome"]
                    and dbrow["support_delivery_status"] == result["support_delivery_status"],
                    "Historical trace differs from SQLite")
            matches = [r for r in tape[day, hour] if r["request"]["messages"] == entry["messages"]
                       and r["request"]["parameters"] == entry["parameters"] and r["reply"] == reply["raw"]]
            require(len(matches) == 1, "No unique wire recording for native strategy")
            req = matches[0]["request"]
            alt, packet = scalar_edit(req["messages"], initial)
            native = one("strategy", "parse")["parsed"]
            parsed, _ = _sanitize_strategy_deliberation(_extract_json_object(reply["raw"]))
            require(parsed is not None and parsed == native, "Historical raw reply did not reproduce")
            out = reconstructed(parsed, result["rule_weights"], sample["draw"], threshold)
            require(out["sampled_strategy"] == sample["action"] and all(
                isclose(out["strategy_weights"][k], v, abs_tol=1e-12) for k,v in sample["final_weights"].items()),
                "Archived sampler did not reproduce")
            record = dict(day=day, hour=hour, upper_action=route["executed_choice"], operation=settled["operation_started"],
                          outcome=result["outcome"], help_delivery=result["support_delivery_status"],
                          efficacy=packet["task_self_efficacy"], helplessness=packet["effective_helplessness"],
                          felt_control=packet["task_appraisal"]["felt_control"], task_value=packet["task_appraisal"]["task_value"],
                          mode=packet["task_appraisal"]["mode"], source=result["strategy_source"],
                          rule_weights=result["rule_weights"], original_request_sha256=digest(req), **out)
            records.append(record)
            if entry is entries[0]:
                cases[day] = record
                for arm, msgs in zip(ARMS, (req["messages"], alt)):
                    for rep in (1, 2, 3):
                        planned.append(dict(id=f"p03-d{day}-{hour:02d}-{arm}-{rep}", day=day, hour=hour, arm=arm,
                                            repeat=rep, messages=msgs, parameters=req["parameters"], model=entry["model"]))
        daily[day] = dict(split=dict(pending_hours=len(hours), leave_pending=sum(r["executed_choice"] == "leave_pending" for r in hours),
                                    technical_missing=sum(r["technical_failure"] for r in hours), strategy_calls=0),
                          combined=dict(strategy_entries=len(records), operations=sum(r["operation"] for r in records),
                                        help_delivered=sum(r["help_delivery"] == "delivered" for r in records)),
                          historical_strategies=records)
    require(not old_actions and len(planned) == 24 and len({x["id"] for x in planned}) == 24,
            "Incomplete historical cases")
    # Block by repeated measurement; start half the cases in each condition.
    rng = random.Random(20261129)
    order = []
    for rep in (1, 2, 3):
        days = list(cases)
        rng.shuffle(days)
        for phase in (0, 1):
            block = [next(x for x in planned if x["day"] == day and x["repeat"] == rep
                          and x["arm"] == ARMS[(i + phase) % 2]) for i, day in enumerate(days)]
            rng.shuffle(block)
            order.extend(block)
    return order, daily, cases, threshold, initial


def design():
    order, _, _, _, _ = prepare()
    DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    raw = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in order)
    target = DIR / "design.jsonl"
    if target.exists():
        require(target.read_text() == raw, "Existing design differs")
    else:
        with target.open("x", encoding="utf-8") as f:
            f.write(raw)
    target.chmod(0o600)
    print(target)


def summarize(rows):
    valid = [x for x in rows if x["status"] == "valid"]
    return dict(decisions=len(rows), valid=len(valid), errors=len(rows)-len(valid),
                mean_llm_nonavoid_score=mean(r["raw_scores"]["attempt_self"] + r["raw_scores"]["seek_help_then_attempt"]
                                             for r in valid) if valid else None,
                mean_nonavoid_probability=mean(r["nonavoid_probability"] for r in valid) if valid else None,
                sampled=dict(Counter(r["sampled_strategy"] for r in valid)),
                rule_fallback=sum(r["rule_fallback"] for r in valid))


def score():
    order, daily, cases, threshold, initial = prepare()
    require(order == lines(DIR / "design.jsonl"), "Sent design no longer matches archive-derived design")
    answers = lines(DIR / "answers.jsonl")
    by_id = {a["id"]: a for a in answers}
    require(len(by_id) == len(answers) == len(order) and set(by_id) == {s["id"] for s in order},
            "Missing, duplicate, or unexpected provider exchange")
    decisions = []
    usage = Counter()
    ids = set()
    actual_order = [r["id"] for r in answers]
    seal = read(DIR.parent / "dispatch-design.json")
    require(actual_order == [k for k in seal["order"] if k in by_id]
            and seal["design_sha256"]["p03"] == hashlib.sha256((DIR/"design.jsonl").read_bytes()).hexdigest(),
            "Returned decisions do not match the sealed design")
    for slot in order:
        answer = by_id[slot["id"]]
        wire, = read(DIR / "wire" / (slot["id"] + ".json"))
        request = dict(messages=slot["messages"], parameters=slot["parameters"])
        require(wire["request"] == request and digest(request) == wire["request_sha256"] == answer["request_sha256"]
                and wire["dispatched"], "Provider request differs from the registered input")
        row = {k:slot[k] for k in ("id","day","hour","arm","repeat")}
        row["message_sha256"] = digest(slot["messages"])
        row["request_sha256"] = answer["request_sha256"]
        raw = answer.get("raw")
        if "error" not in answer:
            require(wire["state"] == "answered" and wire["model"] == slot["model"]
                    and raw == wire["raw"] and answer["usage"] == wire["usage"]
                    and wire["response_id"] == answer["response_id"] and wire["response_id"] not in ids,
                    "Unverified or duplicate model answer")
            ids.add(wire["response_id"])
        else:
            require(wire["state"] == "error", "Unverified technical failure")
        parsed, status = _sanitize_strategy_deliberation(_extract_json_object(raw) if isinstance(raw, str) else None)
        if parsed is not None:
            payload = _extract_json_object(raw)
            require(all(type(payload.get(k)) in (float,int) and 0 <= payload[k] <= 1 and payload[k] == parsed[k]
                        for k in (*SCORES, "judge_confidence")), "Raw reply required score coercion or clipping")
        if isinstance(answer.get("usage"), dict):
            usage.update({k:v for k,v in answer["usage"].items() if type(v) is int})
        if parsed is None or answer.get("error"):
            row.update(status="transport_error" if answer.get("error") else status)
        else:
            old = cases[slot["day"]]
            row.update(status="valid", **reconstructed(parsed, old["rule_weights"], old["strategy_draw"], threshold))
        decisions.append(row)
    by_day = {}
    between, within = [], []
    for day in cases:
        by_arm = {a: [r for r in decisions if r["arm"] == a and r["day"] == day] for a in ARMS}
        by_day[day] = {a:summarize(rs) for a,rs in by_arm.items()}
        choices = {a:[r["sampled_strategy"] for r in rs if r["status"] == "valid"] for a,rs in by_arm.items()}
        between.extend(x != y for x,y in product(choices["control"], choices["treatment"]))
        within.extend(x != y for vals in choices.values() for x,y in combinations(vals, 2))
    result = dict(model="glm-4-flashx", actor="P03", intervention="only display resident's initial login efficacy",
                  displayed_initial_efficacy=initial, daily_historical=daily, selected_hours={d:r["hour"] for d,r in cases.items()},
                  model_attempts=len(answers), returned_replies=sum(isinstance(a.get("raw"), str) for a in answers),
                  usage=dict(usage), design_sha256=hashlib.sha256((DIR/"design.jsonl").read_bytes()).hexdigest(),
                  responses_sha256=hashlib.sha256((DIR/"answers.jsonl").read_bytes()).hexdigest(),
                  by_day=by_day, by_arm={a:summarize([r for r in decisions if r["arm"]==a]) for a in ARMS},
                  strategy_disagreement=dict(between=dict(different=sum(between), comparisons=len(between)),
                                             within=dict(different=sum(within), comparisons=len(within))),
                  decisions=decisions)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("design", "score"))
    args = parser.parse_args()
    if args.action == "design":
        design()
    else:
        scored = score()
        out = REPORT/"p03-pending-cause.json"
        out.write_text(json.dumps(scored, indent=2, ensure_ascii=False, allow_nan=False)+"\n")
        print(out)

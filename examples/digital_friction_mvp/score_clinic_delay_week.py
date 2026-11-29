"""Reconstruct delayed clinic choices from the transmitted prompts, native events and opportunity ledger."""
import argparse
from collections import Counter, defaultdict
from itertools import combinations, product
import json
from pathlib import Path

from check_hourly_intention_run import check_plan_calls
from check_social_memory_run import request_packet
from proto.hourly_intention import opportunity_id_for_task
from proto.paired_random import PairedRandomProvider
from run_habit_execution_probe import digest, write_json
from run_login_value_pairs import fingerprint, require
from score_frozen_login_experience_channel import ADMISSIONS, single
from score_login_information_value import pair_disagreement, sum_observed

ARMS = ("self_success", "self_failure", "guided_success")
DAYS = (5, 7)
# Default for standalone helpers used to inspect pre-existing ten-person archives.
# The audit always supplies the roster verified against its own Day 3 checkpoint.
IDS = tuple(range(1, 11))
COMMON_STEPS = range(72, 81)
ARM_STEPS = range(81, 168)
PROBE_STEPS = tuple((day - 1) * 24 + 9 for day in DAYS)
STAGES = ("app_needs", "app_plan", "task_appraisal", "strategy")
ENDPOINTS = ("entered", "operation_started", "independent_start", "help_sent", "help_delivered",
             "assisted_start", "lower_avoid", "midway_exit", "success")


def read(path):
    return json.loads(path.read_bytes())


def lines(path):
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            yield json.loads(line)


def index_residents(records, persons, message, *, key="agent_id"):
    """One native record per assigned resident, rejecting duplicates and substituted IDs."""
    indexed = {record[key]: record for record in records}
    require(len(records) == len(persons) and set(indexed) == set(persons)
            and all(type(record[key]) is int for record in records), message)
    return indexed


def certified_residents(design, checkpoint, certificate, expected_agents=None):
    from certify_clinic_prefix import verify_checkpoint

    persons = verify_checkpoint(design["cohort"], checkpoint, certificate)
    require(expected_agents is None or len(persons) == expected_agents,
            "Requested resident count differs from the certified cohort")
    runtime = checkpoint["data"]["design"]["runtime"]
    require(design["original_group"] == certificate["group"] and
            design["replay_inputs_sha256"] == runtime["proto_app_entry_replay_bundle_path"] and
            design["seed"] == runtime["proto_paired_environment_seed"] and
            certificate.get("historical_answers_sha256", design["historical_answers_sha256"]) == design["historical_answers_sha256"] and
            design["certified_prefix_hours"] == certificate["hours"] == COMMON_STEPS.start * len(persons),
            "Branch study differs from its certified source cohort, replay or paired seed")
    return persons


def people_rows(directory, day, hour, persons=IDS, helpers=(), *, source_hash=None):
    residents = set(persons)
    rows = defaultdict(list)
    for file in sorted((directory / "trace").glob("*.jsonl")):
        for event in lines(file):
            actor = event.get("agent_id")
            if type(actor) is int and actor in residents:
                require((event["talkingdata_day"], event["hour"]) == (day, hour), "Misplaced hourly trace")
                require(source_hash is None or event.get("code_hash") == source_hash,
                        "Hourly trace is from a different source archive")
                rows[actor].append(event)
            else:
                require((actor is None and event["module"] != "hourly_intention") or
                        (type(actor) is int and actor in helpers and event["module"] == "helper"),
                        "Native trace includes a resident outside the certified cohort")
    require(set(rows) == residents, "Native trace does not cover the certified residents")
    return rows


def episode_exposure(request, episode):
    """A structured source and an explicit source reference have different evidentiary value."""
    text = next(m["content"] for m in request["messages"] if m["role"] == "user")
    source = episode["episode_id"]
    task = episode["task_id"]
    if source not in text and task not in text and episode["completion_action"] not in text:
        return "no_identifiable_reference"
    try:
        start = text.index("{")
        packet, _ = json.JSONDecoder().raw_decode(text[start:])
    except ValueError:
        return "text_reference"
    found = []
    def visit(value):
        if isinstance(value, dict):
            if value.get("episode_id") == source:
                fields = {k for k in ("task_id", "strategy_type", "outcome_type", "completion_action")
                          if k in value and k in episode}
                require(all(value[k] == episode[k] for k in fields), "Prior episode contradicted its assigned facts")
                if "outcome_type" in fields or "completion_action" in fields:
                    found.append(True)
            for item in value.values():
                visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)
    visit(packet)
    return "structured_facts" if found else "text_reference"


def menu_has_booking(packet, target):
    if packet is None:
        return None
    target_ids = {target}
    # Continuing a task uses the active goal ID on the wire. The input links it to the original offer.
    goal = packet.get("inputs", {}).get("current_intention") or {}
    if goal.get("opportunity_id") == target and goal.get("goal_id"):
        target_ids.add(goal["goal_id"])
    aliases = {alias for alias, identifier in packet.get("targets", {}).items() if identifier in target_ids}
    return any(len(parts := action.split("@")) >= 2 and parts[0] in ADMISSIONS and parts[1] in aliases
               for action in packet["actions"])


def disposition(rows, ledger, fixture, arm, episode):
    """Count only the focal operation; another actionable goal can legitimately take precedence."""
    resident, day, hour = (fixture[k] for k in ("agent_id", "day", "hour"))
    task, oid = fixture["task_id"], fixture["opportunity_id"]
    require(oid == opportunity_id_for_task(task) and oid in ledger["opportunities"], "Assigned booking absent from ledger")
    offer = ledger["opportunities"][oid]
    require(offer["template"]["task_id"] == task and offer["source"] == "clinic_booking", "Unexpected booking target")
    route = single(rows, "hourly_intention", "hourly_intention")
    require(route and (route["agent_id"], route["talkingdata_day"], route["hour"]) == (resident, day, hour),
            "Missing or misplaced native resident decision")
    check_plan_calls(rows, route)
    stages = [r for r in rows if r["kind"] == "request" and r["module"] in STAGES]
    initials = [r for r in stages if r["phase"] == "initial"]
    first_plan = single(initials, "app_plan", "request")
    packet = request_packet(first_plan) if first_plan else None
    first_needs = single(initials, "app_needs", "request")
    needs_facts = request_packet(first_needs)["inputs"].get("actionable_task_facts", []) if first_needs else None
    description = fixture.get("task_template",{}).get("visible_description")
    value_seen = None if needs_facts is None else any(f.get("visible_description") == description for f in needs_facts)
    actionable = menu_has_booking(packet, oid)
    visible = None if packet is None else any(x["opportunity_id"] == oid for x in packet["inputs"]["available_opportunities"])
    require(not actionable or visible, "Menu offers booking without showing the opportunity")
    choice = route.get("accepted_choice") or {}
    kind = choice.get("kind")
    chosen = choice.get("opportunity_id")
    if not chosen and choice.get("goal_id"):
        matches = [v for v in (route.get("goal_state_before"), route.get("goal_state_after")) if v and
                   v["goal_id"] == choice["goal_id"]]
        if matches:
            chosen = matches[0]["opportunity_id"]
    entered = kind in ADMISSIONS and route.get("task_id") == task
    if entered:
        require(actionable and route["task_started"] and route["opportunity_id"] == oid and
                chosen in (oid, None), "Booking admission differs from the displayed or chosen opportunity")
    focused = [r for r in rows if r.get("task_id") == task and r.get("opportunity_id") == oid]
    decision = single(focused, "task", "decision")
    settlement = single(focused, "hourly_intention", "goal_outcome")
    require(entered or not (decision or settlement), "Booking settled without entry")
    settled = settlement.get("status") == "completed"
    if settled:
        require(decision.get("status") == "completed" and settlement["episode_id"] == decision["episode_id"] and
                settlement["strategy_type"] == decision["action"] and settlement["outcome_type"] == decision["outcome"],
                "Task decision and persisted operation diverged")
    failed = bool(route["technical_failure"] or decision.get("status") == "technical_failure")
    require(kind or failed, "Missing choice without a failure marker")
    require(not entered or settled or failed, "Accepted booking neither settled nor marked failed")
    known = bool(settled or (kind and not entered))
    started = settlement["operation_started"] if settled else False if known else None
    outcome = decision.get("outcome")
    success = outcome in ("success_self", "success_with_help")
    require((not known or success == (offer["status"] == "completed")) and (not success or started),
            "Booking success disagrees with persisted target")
    helper = [r for r in focused if r["module"] == "helper" and r["kind"] == "request" and r.get("phase") == "initial"]
    require(len(helper) <= 1, "Duplicate clinic help request")
    if helper:
        require(request_packet(helper[0])["task"]["task_id"] == task, "Helper received a different booking")
        if settled:
            require(decision["support_request_id"], "Settled help request has no request ID")
    delivery = decision.get("support_delivery_status") == "delivered"
    if delivery:
        parsed = [r["parsed"] for r in focused if r["module"] == "helper" and r["kind"] == "parse" and r.get("parsed")]
        require(helper and parsed and parsed[-1].get("responded") is True, "Delivered support has no verified family response")
    if entered:
        status = "settled" if settled else "unresolved_after_entry"
    elif kind is None:
        status = "missing_plan"
    elif not actionable:
        status = "target_not_actionable"
    elif chosen and chosen != oid:
        status = "other_task_selected"
    else:
        status = kind
    exposures, other_task_exposures = defaultdict(dict), defaultdict(dict)
    for request in stages:
        module, phase = request["module"], request["phase"]
        relevant = module in {"app_needs", "app_plan"} or request.get("task_id") == task
        bucket = exposures if relevant else other_task_exposures
        require(phase not in bucket[module], "Duplicate module phase")
        bucket[module][phase] = episode_exposure(request, episode)
    draws = {}
    for event in focused:
        if event["kind"] != "sample" or event["module"] not in ("strategy", "outcome"):
            continue
        mod, value = event["module"], event["draw"]
        seed = event.get("environment_pair_seed")
        if seed is not None:
            require(value == PairedRandomProvider(seed).rng(resident, oid, event["decision_index"], mod).random(),
                    "Recorded draw differs from assigned resident and opportunity")
        require(mod not in draws, "Repeated draw for one booking decision")
        draws[mod] = dict(draw=value, pair_seed=seed, action=event["action"])
        if mod == "strategy":
            weights = event["final_weights"]
            require(set(weights) == {"attempt_self","seek_help_then_attempt","avoid"} and
                    all(0 <= w <= 1 for w in weights.values()) and abs(sum(weights.values())-1) < 1e-9,
                    "Invalid executable strategy distribution")
            draws[mod]["final_weights"] = weights
    parsed = [r["parsed"] for r in focused if r["module"] == "strategy" and r["kind"] == "parse" and r.get("parsed")]
    raw_scores = {k:v for k,v in (parsed[-1] if parsed else {}).items() if k.endswith("_score")}
    parse_status = defaultdict(list)
    for event in rows:
        if event["kind"] == "parse" and event["module"] in STAGES:
            parse_status[event["module"]].append(event["status"])
    return dict(agent_id=resident, day=day, lag_hours=(day - 4) * 24, arm=arm, task_id=task,
                source_episode_id=episode["episode_id"], target_visible=visible, target_actionable=actionable,
                needs_saw_booking_description=value_seen, plan_schema=packet.get("schema_version") if packet else None,
                visible_opportunity_count=len(packet["inputs"]["available_opportunities"]) if packet else None,
                choice=kind, selected_opportunity=chosen, measurement_status=status, technical_failure=failed,
                entry_route=route["status"], entered=entered if kind else None, operation_started=started,
                independent_start=(started and decision.get("action") == "attempt_self") if known else None,
                help_sent=True if helper else False if known else None, help_delivered=delivery if known else None,
                assisted_start=(started and delivery and decision.get("help_used") is True) if known else None,
                lower_avoid=(outcome == "avoid_without_attempt") if known else None,
                midway_exit=(outcome == "abandon_midway") if known else None,
                success=success if known else None, settlement=outcome, exposure=dict(exposures),
                other_task_exposure=dict(other_task_exposures),
                parse_status_by_stage=dict(parse_status),strategy_source=decision.get("strategy_source"),
                raw_strategy_scores=raw_scores or None,
                llm_weights=decision.get("llm_weights"), rule_weights=decision.get("rule_weights"),
                samples=draws, target_status=offer["status"])


def counts(rows):
    weights = [r["samples"]["strategy"]["final_weights"] for r in rows if "strategy" in r["samples"]]
    histories = [r["routine_memory_exposure_before_probe"] for r in rows if "routine_memory_exposure_before_probe" in r]
    return dict(scheduled=len(rows), endpoints={field: sum_observed(r[field] for r in rows) for field in ENDPOINTS},
                technical_failures=sum(r["technical_failure"] for r in rows),
                execution_status=dict(Counter(r["measurement_status"] for r in rows)),
                actionable=sum_observed(r["target_actionable"] for r in rows),
                initial_message_exposure={stage: dict(Counter(r["exposure"].get(stage, {}).get("initial", "not_reached")
                                                      for r in rows)) for stage in STAGES},
                routine_hours_with_facts_before_probe=dict(
                    scheduled=sum(r["intervening_scheduled_main_hours"] for r in histories),
                    any_core_stage_displays_fact=sum(r["hours_with_identifiable_facts"] for r in histories),
                    residents_saw_fact_in_immediately_preceding_hour=sum(
                        r["gap_from_last_fact_exposure_hours"] == 1 for r in histories)),
                strategy_sources=dict(Counter(r["strategy_source"] for r in rows if r["strategy_source"])),
                mean_executable_strategy_weights=dict(n=len(weights),means={
                    k:sum(w[k] for w in weights)/len(weights) for k in (weights[0] if weights else {})}),
                settlements=dict(Counter(r["settlement"] for r in rows if r["settlement"])))


def week_panel(rows, persons):
    indexed = {(r["day"], r["arm"], r["agent_id"]): r for r in rows}
    require(len(indexed) == len(rows) == len(DAYS) * len(ARMS) * len(persons)
            and set(indexed) == set(product(DAYS, ARMS, persons)), "Incomplete paired week")
    return indexed


def paired(rows, persons=IDS):
    indexed = week_panel(rows, persons)
    out = {}
    for day in DAYS:
        cells = {arm: [indexed[day, arm, person] for person in persons] for arm in ARMS}
        comparisons = {}
        for a, b in combinations(ARMS, 2):
            estimates = {}
            for field in ENDPOINTS:
                pairs = [(x[field], y[field]) for x, y in zip(cells[a], cells[b], strict=True)]
                estimates[field] = {**pair_disagreement(pairs), "increase": sum(x is False and y is True for x,y in pairs),
                                    "decrease": sum(x is True and y is False for x,y in pairs)}
            comparisons[f"{a}_to_{b}"] = estimates
        out[str(day)] = dict(by_experience={arm: counts(items) for arm,items in cells.items()}, paired=comparisons)
    return out


def delay_comparison(rows, persons=None):
    """Compare each person to themself and report changes in the arm contrast on a common panel."""
    people = sorted({r["agent_id"] for r in rows}) if persons is None else persons
    by = week_panel(rows, people)
    by_arm = {}
    for arm in ARMS:
        fields = {}
        for endpoint in ENDPOINTS:
            pairs = [(by[5,arm,p][endpoint],by[7,arm,p][endpoint]) for p in people]
            fields[endpoint] = {**pair_disagreement(pairs),
                "only_at_24h": sum(a is True and b is False for a,b in pairs),
                "only_at_72h": sum(a is False and b is True for a,b in pairs)}
        by_arm[arm] = fields
    contrasts = {}
    for left,right in combinations(ARMS,2):
        fields = {}
        for endpoint in ENDPOINTS:
            panels = [[by[day,arm,p][endpoint] for day in DAYS for arm in (left,right)] for p in people]
            observed = [p for p in panels if None not in p]
            at_24 = sum(b-a for a,b,_,_ in observed)
            at_72 = sum(d-c for _,_,c,d in observed)
            fields[endpoint] = dict(complete_people=len(observed),net_additional_at_24h=at_24,
                                    net_additional_at_72h=at_72,difference_in_net_counts=at_72-at_24)
        contrasts[f"{left}_to_{right}"] = fields
    return dict(paired_24h_to_72h_by_experience=by_arm, change_in_paired_arm_contrast=contrasts)


class ProviderAccounting:
    """Verify every logical answer against a historical or paid receipt; independently count POST attempts."""
    def __init__(self, out, historical_tape, actor_ids, historical_record_count=None):
        from proto.branch_replies import BranchReplies
        self.actor_ids = set(actor_ids)
        self.old = BranchReplies(historical_tape, replay=True, clock=None, original=None).saved
        require((historical_record_count is None or len(self.old) == historical_record_count) and
                all(type(r["agent_id"]) is int and r["agent_id"] in self.actor_ids for r in self.old.values()),
                "Historical reply tape disagrees with the certified population or record count")
        self.answers = {}
        self.origins = Counter()
        self.by_lane = defaultdict(Counter)
        self.used_new = set()
        self.totals = Counter()
        self.usage = Counter(prompt_tokens=0, completion_tokens=0, total_tokens=0)
        self.native_calls = Counter()
        self.uninstrumented = 0
        attempts, closed, response_ids = {}, set(), set()
        journal = out / "transport" / "physical.jsonl"
        for row in lines(journal) if journal.exists() else []:
            key = row["source_id"], row["attempt"]
            state = row["state"]
            if state == "sent":
                require(key not in attempts, "Duplicate physical dispatch")
                attempts[key] = row
            else:
                require(state in {"answered", "error"} and key in attempts and key not in closed and
                        all(attempts[key][k] == row[k] for k in ("day", "hour", "lane", "arm", "request_sha256")),
                        "Physical response has no matching dispatch")
                closed.add(key)
            if state == "answered":
                require(key[0] not in self.answers and row["response_id"] and row["response_id"] not in response_ids,
                        "Duplicate provider answer")
                u = row["usage"]
                require(u["total_tokens"] == u["prompt_tokens"] + u["completion_tokens"], "Token arithmetic differs")
                self.answers[key[0]] = row
                response_ids.add(row["response_id"])
                self.usage.update({k:u[k] for k in ("prompt_tokens","completion_tokens","total_tokens")})
            self.totals[state] += 1
        self.unconfirmed = len(set(attempts) - closed)

    def verify_lane(self, path, arm, day, hour, lane, rows):
        from proto.llm_trace import _redact
        from run_strategy_memory_pairs import MODEL
        directory = path / "exchanges.jsonl"
        wire = Counter()
        positions = set()
        for ex in lines(directory) if directory.exists() else []:
            actor, hashed, occurrence = ex["actor"], ex["request_sha256"], ex["occurrence"]
            pos = actor, hashed, occurrence
            require(type(actor) is int and actor in self.actor_ids and pos not in positions
                    and hashed == fingerprint(ex["request"]) and
                    (ex["arm"], ex["day"], ex["hour"], ex["lane"]) == (arm,day,hour,lane) and
                    ex["tick"] // 3600 == hour, "Wrong, duplicated or modified resident request")
            positions.add(pos)
            identity = fingerprint([actor,day-1,float(ex["tick"]),hashed])
            old = self.old.get((identity, occurrence)) if lane == "main" else None
            source = ex["source_id"]
            if old:
                require(ex["origin"] == "historical" and source == f"{identity}:{occurrence}" and
                        ex["request"] == old["request"] and ex["raw"] == old["reply"], "Invalid historical reuse")
            else:
                require(source == fingerprint([MODEL,lane,identity,occurrence]) and source in self.answers,
                        "Answer refers to wrong person, time, stage or physical dispatch")
                receipt = self.answers[source]
                require(ex["raw"] == receipt["raw"] and hashed == receipt["request_sha256"] and
                        ex["origin"] == ("new" if arm == receipt["arm"] else "shared"),
                        "Changed or incorrectly attributed physical reply")
                self.used_new.add(source)
            self.origins[ex["origin"]] += 1
            self.by_lane[lane][ex["origin"]] += 1
            request = ex["request"]
            subset = {k:v for k,v in request["parameters"].items() if k in {"temperature","timeout","retries","max_tokens"}}
            wire[fingerprint([_redact(request["messages"], ()), subset, _redact(ex["raw"], ())])] += 1
        native = Counter()
        for events in rows.values():
            replies = {r["call_id"]: r for r in events if r["kind"] == "response"}
            for r in events:
                if r["kind"] == "request":
                    require(r["call_id"] in replies and r["model"] == MODEL, "Missing native model response")
                    native[fingerprint([r["messages"], r["parameters"], replies[r["call_id"]]["raw"]])] += 1
                    self.native_calls[f"{lane}/{r['module']}/{r['phase']}"] += 1
        require(not (native - wire), "Native request or response cannot be found in the provider journal")
        self.uninstrumented += sum((wire - native).values())

    def result(self):
        require(set(self.answers) == self.used_new and self.origins["new"] == len(self.answers),
                "Physical and logical provider counts differ")
        return dict(actual_http_attempts=self.totals["sent"], verified_new_answers=len(self.answers),
                    http_error_receipts=self.totals["error"], unconfirmed_dispatches=self.unconfirmed,
                    physical_tokens=dict(self.usage), logical_origins=dict(self.origins),
                    by_lane={k:dict(v) for k,v in self.by_lane.items()}, native_calls=dict(self.native_calls),
                    other_logical_calls=self.uninstrumented)


def verify_experiences(experiences, persons=IDS):
    from clinic_delay_intervention import previous_booking
    require(set(experiences) == set(ARMS), "Missing experience arm")
    original = {}
    for arm in ARMS:
        assigned = experiences[arm]
        require(set(assigned) == set(persons), "Missing assigned history")
        for person, row in assigned.items():
            require(row["agent_id"] == person and row["arm"] == arm and (row["day"],row["hour"]) == (4,9) and
                    row["episode"] == previous_booking(person, arm), "Misdated or different booking history")
            baseline = tuple(row[k] for k in ("baseline_psychology_sha256","previous_recent_sha256",
                                               "previous_plan_history_sha256"))
            require(original.setdefault(person, baseline) == baseline, "Different pre-intervention resident state")
    return original


def main_hour(rows, arm, day, hour, experiences, exposure_history=None):
    plans, read_facts = Counter(), Counter()
    source = "clinic_delay_followup_p"
    for person, events in rows.items():
        route = single(events, "hourly_intention", "hourly_intention")
        require(route and (route["agent_id"], route["talkingdata_day"], route["hour"]) == (person,day,hour),
                "Missing undisturbed person-hour")
        require(not any(r.get("task_id","") and str(r["task_id"]).startswith(source) for r in events),
                "Probe booking entered the untested continuation")
        visible = route.get("visible_opportunities") or []
        require(all(o["source"] != "clinic_booking" for o in visible), "Probe changed subsequent opportunity menu")
        plans[route["status"]] += 1
        initial_modules, facts, references = [], [], []
        for r in events:
            if r["kind"] != "request" or r["module"] not in STAGES or r["phase"] != "initial":
                continue
            if arm == "common":
                require("clinic_history_p" not in json.dumps(r["messages"],ensure_ascii=False),
                        "Assigned history appeared before treatment")
            else:
                mode = episode_exposure(r, experiences[arm][person]["episode"])
                read_facts[f'{r["module"]}/{mode}'] += 1
                initial_modules.append(r["module"])
                if mode == "structured_facts":
                    facts.append(r["module"])
                elif mode == "text_reference":
                    references.append(r["module"])
        if arm != "common" and exposure_history is not None:
            exposure_history[arm,person].append(dict(day=day,hour=hour,asked=initial_modules,
                                                     facts=facts,reference=references))
    return plans, read_facts


def exposure_before(history, probe_day):
    """Use routine main-world initial requests only; the two disposable probe hours do not enter history."""
    before = [r for r in history if (r["day"],r["hour"]) < (probe_day,9)]
    hours = [r for r in before if r["facts"]]
    recent = hours[-1] if hours else None
    return dict(intervening_scheduled_main_hours=len(before), hours_with_identifiable_facts=len(hours),
                hours_with_only_reference=sum(bool(r["reference"]) and not r["facts"] for r in before),
                latest_fact_exposure_clock=([recent["day"],recent["hour"]] if recent else None),
                gap_from_last_fact_exposure_hours=(24*(probe_day-recent["day"])+9-recent["hour"] if recent else None),
                per_day={str(day):dict(main_hours=sum(r["day"]==day for r in before),
                    hours_with_facts=sum(r["day"]==day and bool(r["facts"]) for r in before)) for day in range(4,probe_day+1)},
                per_module={k:dict(hours_reached=sum(k in r["asked"] for r in before),
                                  hours_with_facts=sum(k in r["facts"] for r in before)) for k in STAGES})


def resident_coverage(per_person, persons=IDS):
    def stats(accepted, scheduled):
        return dict(accepted=accepted, scheduled=scheduled, rate=accepted/scheduled,
                    meets_95_percent=accepted*100 >= scheduled*95,
                    meets_90_percent=accepted*100 >= scheduled*90)
    require(set(per_person) == set(product(("common", *ARMS), persons)), "Incomplete resident coverage panel")
    scheduled = len(COMMON_STEPS) + len(ARM_STEPS)
    result = {}
    for arm in ARMS:
        counts_by_person = {}
        for person in persons:
            common, branch = per_person["common",person], per_person[arm,person]
            require(sum(common.values()) == len(COMMON_STEPS) and sum(branch.values()) == len(ARM_STEPS),
                    "Resident did not finish four days of hourly plans")
            counts_by_person[f"P{person:02}"] = stats(common["accepted"] + branch["accepted"], scheduled)
        result[arm] = dict(overall=stats(sum(r["accepted"] for r in counts_by_person.values()), scheduled * len(persons)),
                           by_person=counts_by_person,
                           residents_meeting_95_percent=sum(r["meets_95_percent"] for r in counts_by_person.values()),
                           residents_meeting_90_percent=sum(r["meets_90_percent"] for r in counts_by_person.values()))
    return result


def checked_files(path, arm, day, hour, lane, expected_before, persons=IDS):
    done = read(path / "complete.json")
    traces = list((path / "trace").glob("*.jsonl"))
    require((done["arm"],done["day"],done["hour"],done["step"]) ==
            (arm,day,hour,(day-1)*24+hour) and done["before_sha256"] == expected_before and
            len(traces) == 1 and done["trace_sha256"] == digest(traces[0]) and
            done["target_sha256"] == digest(path / "target.json"), "Hour or lineage receipt did not verify")
    if lane == "probe":
        require(done["rollback_sha256"] == expected_before and done["fixture_sha256"] == digest(path / "fixture.json"),
                "Probe was not rolled back to its untested state")
    return done, index_residents(read(path / "target.json"), persons, "Missing native ledger export", key="id")


def audit(out, certificate_dir, *, expected_agents=None):
    from clinic_delay_intervention import DESCRIPTION, FAMILY
    from proto.world_checkpoint import _digest

    design, complete = read(out / "design.json"), read(out / "run-complete.json")
    checkpoint, cert = read(certificate_dir / "day3.json"), read(certificate_dir / "day3-prefix-check.json")
    persons = certified_residents(design, checkpoint, cert, expected_agents)
    count = len(persons)
    actor_ids = {row["id"] for row in checkpoint["data"]["actors"]}
    helpers = actor_ids.difference(persons)
    before = _digest({k:checkpoint["data"][k] for k in ("actors","engine","worker","experiment_rng")})
    require(design["source_sha256"] == complete["source_sha256"] == digest(out / "experiment_source.zip")
            and complete["design_sha256"] == digest(out / "design.json") and
            design["day3_sha256"] == complete["day3_sha256"] == checkpoint["sha256"] and
            design["historical_answers_sha256"] == digest(certificate_dir / "answers.jsonl") and
            design["arms"] == complete["arms"] == list(ARMS) and
            design["common_main_steps"] == list(COMMON_STEPS) and design["arm_main_steps"] == list(ARM_STEPS) and
            design["installation_step"] == ARM_STEPS.start and design["probe_steps"] == list(PROBE_STEPS) and
            design["disabled_postprefix_scheduled_login"] and
            design["probe_flags"]["PROTO_TASK_PHONE_POLICY"] == "combined" and
            design["probe_flags"]["PROTO_NEEDS_SEES_ACTIONABLE_TASKS"] == "true",
            "Study design or certified common prefix changed")
    meter = ProviderAccounting(out, certificate_dir / "answers.jsonl", actor_ids, cert.get("historical_record_count"))
    common = read(out / "common-end.json")
    shared = common["state_sha256"]
    common_hours = len(COMMON_STEPS) * count
    branch_hours = len(ARM_STEPS) * count
    distinct_main_hours = common_hours + len(ARMS) * branch_hours
    require(shared == complete["common_state_sha256"] and common["day3_sha256"] == checkpoint["sha256"] and
            common["steps"] == len(COMMON_STEPS) and (common["day"], common["hour"]) == (4, 9) and
            common["person_hours"] == complete["common_main_person_hours"] == common_hours,
            "Different shared intervention starting world")
    histories = {}
    for arm in ARMS:
        saved = read(out / arm / "experience.json")
        require(saved["before_sha256"] == shared, "Different world before assigning the historical event")
        histories[arm] = index_residents(saved["episodes"], persons, "Repeated or missing event assignment")
    verify_experiences(histories, persons)
    decisions, exposure_history = [], defaultdict(list)
    main_plans, main_reads, per_person_plans = defaultdict(Counter), defaultdict(Counter), defaultdict(Counter)
    for arm in ("common", *ARMS):
        start = before if arm == "common" else shared
        steps = COMMON_STEPS if arm == "common" else ARM_STEPS
        for step in steps:
            day, hour = step // 24+1, step % 24
            if step in PROBE_STEPS:
                probe = out / arm / "probe" / f"D{day}-{hour:02}"
                _, targets = checked_files(probe, arm, day, hour, "probe", start, persons)
                fixtures = index_residents(read(probe / "fixture.json"), persons, "Incomplete probe opportunity assignments")
                events = people_rows(probe,day,hour,persons,helpers,source_hash=design["source_sha256"])
                meter.verify_lane(probe,arm,day,hour,"probe",events)
                for actor in persons:
                    fixture = fixtures[actor]
                    require((fixture["day"], fixture["hour"]) == (day, hour) and
                            fixture["task_id"] == fixture["task_template"]["task_id"] == f"clinic_delay_followup_p{actor:02d}" and
                            fixture["task_template"]["visible_description"] == DESCRIPTION and
                            fixture["task_template"]["task_family"] == FAMILY and
                            fixture["offer"]["offered_at_sim_hour"] == step and
                            fixture["offer"]["opportunity_id"] == fixture["opportunity_id"] and
                            fixture["opportunity_id"] in fixture["visible_opportunity_ids"],
                            "Wrong booking, date or missing task assignment")
                    result = disposition(events[actor], targets[actor]["goal_state"], fixture, arm,
                                         histories[arm][actor]["episode"])
                    result["unprobed_world_sha256"] = start
                    result["routine_memory_exposure_before_probe"] = exposure_before(exposure_history[arm,actor], day)
                    require(result["routine_memory_exposure_before_probe"]["intervening_scheduled_main_hours"] == (day-4)*24,
                            "Intervening native hours missing before delayed booking")
                    decisions.append(result)
            path = out / arm / "main" / f"D{day}-{hour:02}"
            done, targets = checked_files(path, arm, day, hour, "main", start, persons)
            for person, target in targets.items():
                task = f"clinic_delay_followup_p{person:02d}"
                require(opportunity_id_for_task(task) not in target["goal_state"]["opportunities"],
                        "Probe opportunity written back to the main world")
            events = people_rows(path,day,hour,persons,helpers,source_hash=design["source_sha256"])
            meter.verify_lane(path,arm,day,hour,"main",events)
            plans, reads = main_hour(events,arm,day,hour,histories,exposure_history)
            for person,resident_events in events.items():
                status = single(resident_events,"hourly_intention","hourly_intention")["status"]
                per_person_plans[arm,person][status] += 1
            main_plans[arm].update(plans)
            main_reads[f"{arm}/D{day}"].update(reads)
            start = done["after_sha256"]
        if arm == "common":
            require(start == shared, "Common continuation did not reach the intervention snapshot")
    summary = paired(decisions, persons)
    for actor in persons:
        person = [r for r in decisions if r["agent_id"] == actor]
        require(len({r["task_id"] for r in person}) == 1, "Comparison used different booking identities")
        for module in ("strategy","outcome"):
            streams = [r["samples"][module] for r in person if module in r["samples"]]
            require(all(s["pair_seed"] == design["seed"] for s in streams) and len({s["draw"] for s in streams}) <= 1,
                    "Equated environment draw differed between conditions or lags")
    provider = meter.result()
    require(provider["actual_http_attempts"] == complete["transport"]["http_attempts"] <= design["max_http"]
            and provider["verified_new_answers"] == complete["transport"]["http_answered"]
            and provider["physical_tokens"]["total_tokens"] == complete["transport"]["total_tokens"] and
            sum(sum(c.values()) for c in main_plans.values()) == complete["unique_postprefix_main_person_hours"] == distinct_main_hours
            and len(decisions) == complete["probe_person_hours"] == len(ARMS) * len(PROBE_STEPS) * count,
            "Completion, coverage or cost disagrees")
    return dict(people=count, simulated_days=7, certified_three_day_prefix_person_hours=cert["hours"],
                common_preintervention_person_hours=common_hours, per_arm_day4_to_7_person_hours=common_hours + branch_hours,
                distinct_day4_to_7_main_person_hours=distinct_main_hours, probe_person_hours=len(decisions),
                scheduled_lags_hours=[24,72], common_intervention_world_sha256=shared,
                prefix_certificate_sha256=digest(certificate_dir / "day3-prefix-check.json"),
                design_sha256=digest(out / "design.json"), scorer_sha256=digest(Path(__file__)),
                main_plan_status_by_segment={k:dict(v) for k,v in main_plans.items()},
                main_plan_coverage_including_common_hours=resident_coverage(per_person_plans, persons),
                identifiable_main_memory_exposure_by_segment={k:dict(v) for k,v in main_reads.items()},
                provider=provider, by_assessment_day=summary, delay_comparison=delay_comparison(decisions, persons),
                decisions=decisions)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ("run", "certificate_dir", "output"):
        cli.add_argument(name, type=Path)
    cli.add_argument("--agents", type=int, help="Require this many residents in the certified cohort")
    args = cli.parse_args()
    write_json(args.output, audit(args.run,args.certificate_dir,expected_agents=args.agents))

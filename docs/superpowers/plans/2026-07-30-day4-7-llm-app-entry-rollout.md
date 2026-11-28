# Day 4-7 LLM App Entry Rollout Implementation Plan

> **For agentic workers:** REQUIRED: Use superpowers:subagent-driven-development (if subagents available) or superpowers:executing-plans to implement this plan. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Run one continuous seven-day baseline experiment in which TalkingData forces Day 1-3 hourly app-entry bundles and an AgentSociety-inspired LLM Needs/Plan loop autonomously generates Day 4-7 bundles without reading held-out labels.

**Architecture:** Keep the existing `proto/app_entry/` Phase 1-2 modules as the single bundle, replay, habit-memory, and task-gate implementation. Add only three Phase 3 responsibilities: digital needs, constrained LLM planning, and rollout orchestration. Use one combined entry mode so Day 1-3 replay and Day 4-7 rollout occur in the same agent process; the Day 4 snapshot remains a checked boundary artifact, not a new state-restore system.

**Tech Stack:** Python dataclasses, AgentSociety LLM/memory/toolbox interfaces already exposed by `DigitalHelplessnessAgent`, existing `_query_json_payload`, existing `HourlyAppEntryBundle`, existing task occurrence gate, pytest, standard-library CSV/JSON analysis.

---

## Scope

This is Phase 3A only:

```text
baseline_low_friction
Day 1-3 forced replay
Day 4-7 LLM-first autonomous app entry
post-run held-out validation
```

Out of scope until Phase 3A is stable:

```text
four-world full rollout
new snapshot restore/resume mechanism
direct raw world-name input to the LLM
helplessness penalty tuning against held-out Day 4-7
silent rule fallback after invalid LLM output
AgentSociety core changes
```

The earlier plan at `docs/superpowers/plans/2026-06-04-agentsociety-style-digital-app-entry.md` is partially obsolete. It predates the completed `proto/app_entry/bundle.py`, `bundle_loader.py`, `replay.py`, `habit_memory.py`, and `snapshot.py` modules. Do not create duplicate top-level `app_entry_models.py`, `app_entry_replay.py`, or `app_entry_memory.py` files.

## AgentSociety Correspondence

The native runtime order is:

```text
NeedsBlock.forward
-> PlanBlock.forward
-> SocietyAgent.step_execution
-> completed-plan evaluation and memory update
```

Phase 3A mirrors the responsibilities, not the city-life data model:

```text
DigitalNeedsBlock
-> DigitalAppEntryPlanBlock
-> existing primary-context task gate
-> existing DigitalTask / Support / Outcome pipeline
-> existing psychology and memory updates
```

Important differences from native AgentSociety:

1. Native `NeedsBlock` mixes LLM initialization/evaluation with deterministic decay and priority thresholds. Our digital block uses observed Day 1-3 rhythm and pre-hour state as bounded evidence, then asks the LLM for latent need pressures.
2. Native `PlanBlock` uses one LLM call to select guidance and another to generate multi-step city actions. Our hourly bundle is already the executable plan, so Phase 3A uses one plan call that returns TPB scores and bundle counts.
3. `DigitalHelplessnessAgent.forward()` overrides the native `SocietyAgent.forward()`. New files do nothing unless the custom forward path explicitly calls the rollout orchestrator.
4. Do not inherit native city-agent `NeedsBlock` or `PlanBlock`; they depend on hunger, energy, location, weather, home/work, and mobility/social/economy steps. Mirror their responsibility boundaries and `forward` naming. Do not register digital Needs/Plan as action-dispatcher blocks, because the dispatcher is for executing plan steps.

## Fixed Behavioral Contract

### Digital needs output

The needs LLM returns exactly:

```json
{
  "need_pressures": {
    "social_need": 0.40,
    "entertainment_need": 0.25,
    "finance_need": 0.65,
    "tool_need": 0.20,
    "health_need": 0.10,
    "habitual_check_need": 0.45,
    "idle_browse_need": 0.20,
    "avoidance_need": 0.50,
    "no_app_need": 0.25
  },
  "active_intent": 0.70,
  "intensity_hint": 0.55,
  "confidence": 0.76,
  "reasoning": "This hour has a stable finance-use habit, with moderate avoidance pressure."
}
```

Rules:

```text
need pressures are independent pressures and do not have to sum to one
all scores must be numeric and in [0, 1]
all nine need keys are required
dominant_need is derived by code from need_pressures
the needs LLM cannot output app_context_counts or primary_context
active_intent is a hint; PlanBlock owns the final active decision
```

### Plan output

The plan LLM returns exactly:

```json
{
  "active": true,
  "app_context_counts": {
    "finance_context": 3,
    "communication_social_context": 1
  },
  "attitude": 0.72,
  "subjective_norm": 0.40,
  "perceived_control": 0.38,
  "confidence": 0.74,
  "reasoning": "Habit supports finance use, while recent failures reduce perceived control."
}
```

Rules:

```text
LLM does not output device_id, day, hour, source, or primary_context
app_context_counts keys must be a subset of candidate_app_contexts
active=False requires empty counts
active=True requires at least one positive count
counts must be non-negative integers
the program derives active_event_app_exposures as sum(counts)
the derived active exposures must be between 1 and a reference-only per-device calibration cap
the same-hour Day 1-3 mean is prompt evidence, not a hard min/max template
primary_context is derived by code using a versioned max-count then lexical tie rule
invalid output is retried through existing JSON repair
attempt exhaustion records an explicit missing/error hour and continues later hours
error hours are not converted to no_app or any rule-generated fallback bundle
any error row makes the run incomplete for formal validation, even if execution continues
```

The derived `active_event_app_exposures` is an event-sampling exposure-count proxy. It is not app duration, screen time, or a direct measure of digital need. Reports and prompts must use that wording.

### TPB semantics

Keep the predictors distinct:

```text
habit strength:
  observed Day 1-3 repetition/rhythm; an empirical predictor outside TPB

attitude:
  positive or negative evaluation of the planned app-use behavior;
  do not define it as historical frequency

subjective_norm:
  explicit perceived social or situational expectation supported by input;
  time-of-day fit alone is not subjective norm, and absent evidence stays neutral

perceived_control:
  pre-hour expectation of being able to carry out the behavior, based on
  capability, prior outcomes, helplessness, anticipated friction, and available support
```

The three LLM-returned TPB scores are model reasoning traces, not observed psychological labels. Use them for audit and later ablation, not as TalkingData validation targets.

### Information boundary

Allowed LLM evidence:

```text
current simulation day/hour
stable profile summary
Day 1-3 habit memory summary
recent simulated rollout bundles up to t-1
recent task/support/outcome summary up to t-1
pre-hour helplessness, trust, avoidance, and reflection summary
candidate digital needs and candidate app contexts
Day 1-3 same-hour exposure mean and per-device active-exposure calibration cap
```

Forbidden LLM evidence:

```text
Day 4-7 validation file or path
held-out active labels, counts, primary context, or distributions
future outcomes
current-hour outcome
raw WORLD_NAME or counterfactual world label
task strategy or outcome answers
```

For Phase 3A, baseline runs use no raw world-treatment label in either LLM prompt. Later four-world behavior should first flow through pre-hour memory and psychology state; direct local interface cues require a separate ablation.

## File Map

Create:

```text
examples/digital_friction_mvp/proto/app_entry/needs.py
  DigitalNeedsResult, sanitizer, prompt payload, DigitalNeedsBlock

examples/digital_friction_mvp/proto/app_entry/planner.py
  AppEntryPlanResult, plan sanitizer, DigitalAppEntryPlanBlock

examples/digital_friction_mvp/proto/app_entry/rollout.py
  input packet assembly helpers, candidate assembly, needs -> plan -> bundle orchestration

examples/digital_friction_mvp/analysis_app_entry_validation.py
  post-run generated-vs-heldout comparison; never imported by proto runtime

examples/digital_friction_mvp/tests/test_app_entry_needs.py
examples/digital_friction_mvp/tests/test_app_entry_planner.py
examples/digital_friction_mvp/tests/test_app_entry_rollout.py
examples/digital_friction_mvp/tests/test_app_entry_no_leakage.py
examples/digital_friction_mvp/tests/test_app_entry_validation.py
```

Modify:

```text
examples/digital_friction_mvp/proto/app_entry/bundle.py
  add deterministic primary-context derivation used by rollout

examples/digital_friction_mvp/proto/app_entry/habit_memory.py
  retain same-hour means and a bounded active-exposure sample needed for a per-device cap

examples/digital_friction_mvp/proto/app_entry/candidate.py
  build bounded rollout context candidates from habit and confirmed need-context mapping

examples/digital_friction_mvp/proto/app_entry/evaluator.py
  expose one public selected-bundle evaluator for replay and rollout task-gate reuse

examples/digital_friction_mvp/proto/app_entry/replay.py
  call the public evaluator without changing replay behavior/audit

examples/digital_friction_mvp/proto/runtime.py
  dispatch replay bundles and already-planned rollout bundles; no LLM prompt logic

examples/digital_friction_mvp/proto/agent.py
  choose replay vs rollout phase, call rollout, persist compact rollout state, continue existing task chain

examples/digital_friction_mvp/proto/state_schema.py
  add latest need/plan and bounded rollout-row status fields

examples/digital_friction_mvp/config_runtime.py
  add combined mode and minimum LLM planner settings

examples/digital_friction_mvp/main.py
  initialize replay mapping/start tick for combined mode and emit accurate metadata

examples/digital_friction_mvp/world_runner.py
  fingerprint combined-mode settings

examples/digital_friction_mvp/analysis_parallel_worlds.py
  export generated Day 4-7 hourly rows and rollout summary
```

Do not add aggregate imports to `proto/app_entry/__init__.py`.

---

## Chunk 1: Contracts And Pure Validation

### Task 1: Confirm need taxonomy and need-context mapping

**Files:**
- Modify: `app entry change todo.md`
- Create: `examples/digital_friction_mvp/proto/app_entry/needs.py`
- Test: `examples/digital_friction_mvp/tests/test_app_entry_needs.py`

- [ ] Write the nine allowed need labels into a tuple constant.
- [ ] Write a draft `DIGITAL_NEED_TO_APP_CONTEXTS` mapping in the plan review, but do not merge it until the human confirms each mapping.
- [ ] State explicitly that labels are latent usage pressures, not observed TalkingData needs.
- [ ] Add a test rejecting unknown needs and missing required need scores.
- [ ] Run the test and verify it fails because the sanitizer is absent.
- [ ] Implement `sanitize_digital_needs_payload(payload) -> tuple[DigitalNeedsResult | None, str]`.
- [ ] Derive `dominant_need` with `max(scores.items(), key=lambda item: (item[1], item[0]))`.
- [ ] Run:

```bash
/opt/anaconda3/envs/agent_env/bin/python -m pytest \
  examples/digital_friction_mvp/tests/test_app_entry_needs.py -q
```

Expected: pass.

### Task 2: Make primary-context derivation deterministic

**Files:**
- Modify: `examples/digital_friction_mvp/proto/app_entry/bundle.py`
- Modify: `examples/digital_friction_mvp/tests/test_app_entry_bundle.py`

- [ ] Add a failing tie test:

```python
def test_derive_primary_context_uses_rollout_v1_tie_rule():
    counts = {"communication_social_context": 2, "finance_context": 2}
    assert derive_primary_context(counts) == "finance_context"
```

- [ ] Implement:

```python
def derive_primary_context(app_context_counts: dict[str, int]) -> str:
    if not app_context_counts:
        return NO_APP_CONTEXT
    return max(
        app_context_counts.items(),
        key=lambda item: (int(item[1]), str(item[0])),
    )[0]
```

- [ ] Name and audit this rule as `primary_context_max_count_lexical_v1`.
- [ ] Do not claim this matches the current v3 data builder. That builder uses `Counter.most_common(1)`, so tied maxima depend on first event encounter order. In the current ten-person seven-day artifact, 157 of 1,290 active rows have a top-count tie and 68 would differ under the lexical rule.
- [ ] Add `HourlyAppEntryBundle.from_rollout_payload(...)` or an equivalently small builder that injects `device_id/day/hour/source` and derives primary context; do not let the LLM supply those fields.
- [ ] Keep `from_row()` compatibility and the stored v3 `primary_context` for Day 1-3 replay so Phase 1-2 behavior does not change silently.
- [ ] In held-out validation, rederive both generated and observed primary contexts from `app_context_counts` with the same versioned helper before computing agreement. Also report top-count tie rate as QC.
- [ ] Run `test_app_entry_bundle.py` and existing replay tests.

### Task 3: Build a reference-only intensity calibration envelope

**Files:**
- Modify: `examples/digital_friction_mvp/proto/app_entry/habit_memory.py`
- Modify: `examples/digital_friction_mvp/tests/test_app_entry_habit_memory.py`

- [ ] Keep the existing `intensity_by_hour[hour].count/sum/mean` as the hour-specific prompt reference.
- [ ] Retain at most the 72 Day 1-3 hourly exposure values, or an equivalent exact online summary, so the Day 4 snapshot can derive a per-device active-hour P95 cap.
- [ ] Define the rollout cap as the smaller of that reference P95 and a configured absolute safety cap; an active bundle has a lower bound of 1.
- [ ] Do not use a same-hour observed minimum or maximum as a hard range. Three observations per clock hour are too sparse, and an all-zero reference hour must not make future activity impossible.
- [ ] Do not read Day 4-7 validation to calculate these bounds.
- [ ] Preserve the existing habit schema shape and replay summary fields.
- [ ] Run habit-memory and replay-summary tests.

---

## Chunk 2: LLM Needs And Plan Blocks

### Task 4: Implement DigitalNeedsBlock with the existing JSON helper

**Files:**
- Modify: `examples/digital_friction_mvp/proto/app_entry/needs.py`
- Test: `examples/digital_friction_mvp/tests/test_app_entry_needs.py`

- [ ] Add an async fake LLM test for one valid JSON response.
- [ ] Add tests for unknown output keys, out-of-range scores, invented facts, and exhausted JSON attempts.
- [ ] Implement a logical block, without inheriting native `NeedsBlock`:

```python
class DigitalNeedsBlock:
    async def forward(
        self,
        *,
        llm: Any,
        input_payload: dict[str, Any],
        prompt_version: str,
        timeout: int,
        retries: int,
        json_attempts: int,
    ) -> DigitalNeedsResult:
        ...
```

- [ ] Reuse `proto.llm_psychology._query_json_payload`; do not create another JSON-repair loop.
- [ ] Prompt the model not to invent appointments, bills, family reminders, or real-world obligations absent from input.
- [ ] Record prompt version, compact payload hash, response hash, parse status, and attempts used in audit.
- [ ] Raise `ValueError` after bounded attempts; do not generate a habit-based substitute response.

### Task 5: Build constrained candidate app contexts

**Files:**
- Modify: `examples/digital_friction_mvp/proto/app_entry/candidate.py`
- Test: `examples/digital_friction_mvp/tests/test_app_entry_rollout.py`

- [ ] Add a test showing candidates include contexts observed for the same device/hour in Day 1-3.
- [ ] Add a test showing confirmed need-mapped contexts can be included even when secondary.
- [ ] Add a test showing no validation fields are accepted.
- [ ] Implement `build_rollout_app_context_candidates(...)` returning normalized weights for at most configured top K contexts.
- [ ] Keep `no_app_context` outside `APP_CONTEXT_SET`; inactivity is represented by `active=false`, zero exposures, and empty counts.
- [ ] Fail if the candidate pool is empty. The selected ten devices have reference exposure, so no global silent fallback is needed for Phase 3A.

### Task 6: Implement DigitalAppEntryPlanBlock

**Files:**
- Create: `examples/digital_friction_mvp/proto/app_entry/planner.py`
- Test: `examples/digital_friction_mvp/tests/test_app_entry_planner.py`

- [ ] Add a valid fake-LLM test producing an active mixed-context bundle.
- [ ] Add inactive-hour test.
- [ ] Add rejection tests for invented context, count mismatch, non-integer count, exposure above the calibration cap, low confidence, forbidden output fields, and LLM-supplied primary context.
- [ ] Implement:

```python
class DigitalAppEntryPlanBlock:
    async def forward(
        self,
        *,
        llm: Any,
        needs: DigitalNeedsResult,
        candidate_contexts: dict[str, float],
        input_payload: dict[str, Any],
        intensity_profile: dict[str, Any],
        prompt_version: str,
        min_confidence: float,
        timeout: int,
        retries: int,
        json_attempts: int,
    ) -> AppEntryPlanResult:
        ...
```

- [ ] Use one Plan LLM call per hour. Return overall TPB scores for the planned hourly behavior in Phase 3A; per-context TPB matrices are deferred.
- [ ] Keep habit strength separate from TPB scores in the prompt. Do not let the prompt define repeated use as attitude or clock-time fit as subjective norm.
- [ ] Reuse `_query_json_payload` and fail after bounded repair attempts.
- [ ] Convert sanitized output into the existing `HourlyAppEntryBundle` through the rollout builder.

---

## Chunk 3: Task Gate Reuse And Continuous Runtime

### Task 7: Expose one public bundle-to-task evaluator

**Files:**
- Modify: `examples/digital_friction_mvp/proto/app_entry/evaluator.py`
- Modify: `examples/digital_friction_mvp/proto/app_entry/replay.py`
- Modify: `examples/digital_friction_mvp/tests/test_app_entry_replay.py`
- Test: `examples/digital_friction_mvp/tests/test_app_entry_rollout.py`

- [ ] Write a test showing replay and rollout bundles with the same primary context use the same stable task-gate probability and roll.
- [ ] Promote/refactor the existing selected-context evaluator into a public helper; do not duplicate `_task_occurrence_probability_for_context` or `_stable_task_occurrence_gate_roll`.
- [ ] Keep replay-specific alignment and audit in `replay.py`.
- [ ] Add rollout-specific audit in `rollout.py` with:

```text
entry_mode=app_context_replay_then_llm_rollout
entry_phase=llm_rollout
source=llm_memory_rollout
forced_replay=false
uses_validation_data=false
uses_post_outcome_information=false
does_not_decide_strategy=true
does_not_decide_outcome=true
does_not_update_psychology=true
full sanitized bundle
needs/plan hashes and TPB scores
```

- [ ] Preserve the existing rule that a pending task blocks new task generation but does not erase the hourly app-entry bundle.

### Task 8: Implement rollout orchestration

**Files:**
- Create: `examples/digital_friction_mvp/proto/app_entry/rollout.py`
- Test: `examples/digital_friction_mvp/tests/test_app_entry_rollout.py`

- [ ] Build a compact pre-hour packet from stable habit memory, latest reflection, recent task episodes, and pre-hour psychological state.
- [ ] Do not pass raw event logs or unbounded memory into either LLM.
- [ ] Keep `proto_app_entry_habit_memory` as the frozen Day 1-3 calibration source during Phase 3A.
- [ ] Store recent simulated bundles separately so the planner can see t-1 behavior without relabeling simulated data as replay habit.
- [ ] Orchestrate exactly:

```text
DigitalNeedsBlock.forward
-> build_rollout_app_context_candidates
-> DigitalAppEntryPlanBlock.forward
-> evaluate planned bundle through shared task gate
```

- [ ] Assert `proto_day4_replay_snapshot` exists before the first Day 4 rollout hour.
- [ ] Return bundle, need result, plan result, `MobileEntryDecision`, and task-surface updates; do not execute strategy/outcome/psychology here.

### Task 9: Add the combined seven-day mode

**Files:**
- Modify: `examples/digital_friction_mvp/config_runtime.py`
- Modify: `examples/digital_friction_mvp/proto/runtime.py`
- Modify: `examples/digital_friction_mvp/proto/agent.py`
- Modify: `examples/digital_friction_mvp/proto/state_schema.py`
- Modify: `examples/digital_friction_mvp/main.py`
- Modify: `examples/digital_friction_mvp/world_runner.py`
- Modify: `examples/digital_friction_mvp/tests/test_runtime.py`
- Modify: `examples/digital_friction_mvp/tests/test_app_entry_replay_config.py`

- [ ] Add mode `app_context_replay_then_llm_rollout`; keep the current default `app_context_replay_bundle` until Phase 3A acceptance passes.
- [ ] Require `STAGE_MODE=single` for combined mode. `main.py` defaults to a three-stage workflow, which would run more than the intended seven continuous days; fail configuration early instead of allowing phase rollover.
- [ ] Add only these new settings initially:

```text
PROTO_APP_ENTRY_NEEDS_PROMPT_VERSION=digital_needs_v1
PROTO_APP_ENTRY_PLAN_PROMPT_VERSION=app_entry_plan_v3
PROTO_APP_ENTRY_ROLLOUT_JSON_ATTEMPTS=5
PROTO_APP_ENTRY_ROLLOUT_MIN_CONFIDENCE=0.50
PROTO_APP_ENTRY_ROLLOUT_TOP_K=5
PROTO_APP_ENTRY_ROLLOUT_MAX_EXPOSURES=<reference-informed safety cap>
```

- [ ] Reuse existing psychology timeout/retry settings.
- [ ] Require 60-minute entry intervals and start tick `00:00` for combined mode.
- [ ] Use effective phase:

```python
talkingdata_day = simulation_day_to_talkingdata_day(day)
if talkingdata_day in runtime_config.proto_app_entry_replay_days:
    effective_phase = "forced_replay"
elif 4 <= talkingdata_day <= 7:
    effective_phase = "llm_rollout"
else:
    raise ValueError("combined app-entry mode only supports TalkingData days 1..7")
```

- [ ] Ensure replay device assignment initialization runs for both replay-only and combined modes.
- [ ] Add status fields:

```text
proto_latest_digital_need
proto_latest_app_entry_plan
proto_app_entry_rollout_rows_json
```

- [ ] Keep rollout rows bounded to the 96 Day 4-7 hourly records per agent for this phase.
- [ ] In `agent.forward()`, call rollout only for Day 4-7. If no task is generated, persist context-only state and return; if a task is generated, continue the existing appraisal/strategy/support/outcome/helplessness code unchanged.
- [ ] Emit metadata distinguishing `hourly_bundle_forced_replay` from `hourly_bundle_llm_rollout` within the combined run.

---

## Chunk 4: No-Leakage, Analysis, And Acceptance

### Task 10: Add no-leakage tests

**Files:**
- Create: `examples/digital_friction_mvp/tests/test_app_entry_no_leakage.py`

- [ ] Inspect needs and plan prompt payload keys and assert no validation fields or paths occur.
- [ ] Assert runtime modules do not import `analysis_app_entry_validation`.
- [ ] Assert selected-device runtime mapping still reads only `selected_rank` and `device_id`.
- [ ] Assert current-hour outcome is absent from current-hour needs/plan inputs.
- [ ] Assert `uses_validation_data` is always false in rollout audit.
- [ ] Run the test independently before integration smoke.

### Task 11: Export generated hourly bundles

**Files:**
- Modify: `examples/digital_friction_mvp/analysis_parallel_worlds.py`
- Test: `examples/digital_friction_mvp/tests/test_app_entry_rollout_summary.py`

- [ ] Extract one unique rollout row per `(world, agent_id, talkingdata_day, hour)` from status/audit.
- [ ] Export `app_entry_rollout_hourly_<group_id>.csv`.
- [ ] Require 24 rows for `1 agent x Day 4`, 240 rows for `10 agents x Day 4`, and 960 rows for `10 agents x Day 4-7` in one baseline world.
- [ ] Include device ID, bundle fields, need label/scores, TPB scores, confidence, task-gate result, prompt hashes, and `uses_validation_data`.

### Task 12: Implement post-run held-out validation

**Files:**
- Create: `examples/digital_friction_mvp/analysis_app_entry_validation.py`
- Create: `examples/digital_friction_mvp/tests/test_app_entry_validation.py`

- [ ] Read generated rollout CSV and held-out CSV only after simulation exits.
- [ ] Join strictly on `(device_id, day, hour)` and require 960 matched rows for the full ten-agent baseline.
- [ ] Compute:

```text
active precision / recall / F1
all-hour exposure intensity MAE
active-hour exposure intensity MAE
global app-context distribution TVD
mean per-agent app-context distribution TVD
primary-context agreement after applying the same versioned derivation rule to both sides
observed/generated top-count tie rate
mean hourly bundle context-share L1 distance
```

- [ ] Report task-generated rate separately as a model sanity metric, not a TalkingData accuracy metric.
- [ ] Write JSON and CSV reports with input hashes and prompt/config versions.
- [ ] Never import this module from `proto/`, `main.py`, or agent runtime.

### Task 13: Run tests from smallest to largest

- [ ] Pure tests:

```bash
/opt/anaconda3/envs/agent_env/bin/python -m pytest \
  examples/digital_friction_mvp/tests/test_app_entry_bundle.py \
  examples/digital_friction_mvp/tests/test_app_entry_habit_memory.py \
  examples/digital_friction_mvp/tests/test_app_entry_needs.py \
  examples/digital_friction_mvp/tests/test_app_entry_planner.py \
  examples/digital_friction_mvp/tests/test_app_entry_rollout.py \
  examples/digital_friction_mvp/tests/test_app_entry_no_leakage.py \
  examples/digital_friction_mvp/tests/test_app_entry_validation.py -q
```

- [ ] Existing regression tests:

```bash
/opt/anaconda3/envs/agent_env/bin/python -m pytest \
  examples/digital_friction_mvp/tests/test_app_entry_replay.py \
  examples/digital_friction_mvp/tests/test_app_entry_replay_config.py \
  examples/digital_friction_mvp/tests/test_app_entry_replay_summary.py \
  examples/digital_friction_mvp/tests/test_runtime.py \
  examples/digital_friction_mvp/tests/test_proto_agent_status_summary.py -q
```

- [ ] Day 4 smoke: run one baseline world, one agent, four total simulation days. This is the first autonomous day, not a one-day process:

```bash
AGENT_COUNT=1 \
STAGE_DAYS=4 \
EVENT_DECISION_INTERVAL_MINUTES=60 \
PROTO_TASK_ENTRY_MODE=app_context_replay_then_llm_rollout \
/opt/anaconda3/envs/agent_env/bin/python \
  examples/digital_friction_mvp/world_runner.py \
  --group-id smoke_phase3a_baseline_1agent_day4_seed101 \
  --seed-list 101 \
  --world-batch baseline_low_friction \
  --python-bin /opt/anaconda3/envs/agent_env/bin/python \
  --summarize
```

Expected:

```text
72 replay rows
24 rollout rows
Day 4 snapshot present before first rollout row
no validation data used
all bundles valid
```

- [ ] Ten-agent Day 4 smoke: same command with `AGENT_COUNT=10`; expect 720 replay rows and 240 rollout rows.
- [ ] Full baseline: `AGENT_COUNT=10`, `STAGE_DAYS=7`; expect 720 replay rows and 960 rollout rows.
- [ ] Only after baseline validation is stable, run four worlds. Two logical app-entry decisions per rollout hour imply at least 1,920 LLM requests for one ten-agent baseline and at least 7,680 for four worlds, before JSON repair/retries and task/support/outcome calls.

## Validation And Tuning Rule

Do not repeatedly tune prompts against the same Day 4-7 file while continuing to call it held-out validation.

Recommended sequence:

```text
1. Debug schemas and prompts with synthetic cases and Day 1-3 rolling-origin checks.
2. Freeze prompt versions and config.
3. Run Day 4-7 held-out baseline once.
4. If Day 4-7 results are used to tune, relabel them as development results.
5. Reserve a new final test subset from the remaining cleaned devices, or use a predeclared cross-device split.
```

The selected ten devices were partly chosen using Day 4-7 coverage/representativeness fields. This is acceptable for a pilot, but final paper claims need an external or predeclared final test split.

## Phase 3A Acceptance Criteria

```text
combined mode completes Day 1-7 in one process
Day 1-3 remains forced replay and never calls app-entry Needs/Plan LLMs
Day 4-7 never reads held-out data
exactly two logical app-entry LLM decisions per evaluated rollout hour; audit actual requests and repair attempts separately
all generated bundles pass schema and reference-only exposure calibration cap
primary context is code-derived
only primary context enters the existing task gate
context-only hours do not update helplessness
task hours continue the existing task/support/outcome/psychology pipeline
one baseline world produces exactly 960 generated rows for ten agents
validation report joins exactly 960 held-out rows
existing Phase 1-2 tests remain green
```

## After Phase 3A

Freeze the accepted baseline prompt/config before expanding the mechanism:

```text
Phase 3B:
  run the same frozen app-entry planner across four worlds
  let world differences reach app entry through pre-hour experienced state
  test direct observable interface/support cues only as a declared ablation

Ablations:
  plan-only LLM without DigitalNeedsBlock
  Needs + Plan without helplessness feedback to app entry
  Needs + Plan without support expectation
  existing rule-based app entry
```

The plan-only comparison is necessary because digital needs are latent and TalkingData has no need labels. Keep `DigitalNeedsBlock` only if it improves held-out app-entry behavior, mechanism stability, or interpretable mediation enough to justify the extra LLM decision.

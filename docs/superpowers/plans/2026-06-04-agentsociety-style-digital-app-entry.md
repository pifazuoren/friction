# AgentSociety-Style Digital App Entry Implementation Plan

> **For agentic workers:** REQUIRED: Use superpowers:subagent-driven-development (if subagents available) or superpowers:executing-plans to implement this plan. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build an AgentSociety-inspired digital behavior loop that replaces city-life needs/plans with digital needs, LLM-first app-context planning, hourly app-entry bundles, task occurrence gating, and feedback into memory/state.

**Architecture:** Do not modify AgentSociety core in the first pass. Implement logical proto blocks that mirror AgentSociety's `NeedsBlock -> PlanBlock -> step_execution -> feedback` structure, then integrate them into `DigitalHelplessnessAgent.forward()` through a new task-entry mode. LLM owns app-entry planning, while schema/rule guards own validation, task gate owns DigitalTask generation, outcome model owns outcomes, and `theory_update_v2` owns helplessness updates.

**Tech Stack:** Python dataclasses, existing AgentSociety memory/status/stream, existing proto runtime, existing task occurrence gate, existing LLM JSON request helpers, pytest.

---

## Non-Negotiable Route

LLM-first is the chosen route for app entry. Do not reopen rule-first vs LLM-first as a design question.

However, LLM-first only means:

```text
LLM owns digital need / app-entry planning.
```

It does not mean:

```text
LLM owns validation labels.
LLM owns task occurrence.
LLM owns outcome.
LLM owns helplessness update.
LLM owns Bayesian posterior or controllability state.
```

Every LLM app-entry call must be reproducible and auditable:

```text
model_id
prompt_version
prompt_hash
payload_hash
candidate_hash
response_hash
schema_version
cache_hit
fallback_reason
forbidden_field_count
```

---

## Scope And Fit With `app entry change todo.md`

This plan matches `app entry change todo.md`.

It keeps the todo's central distinction:

```text
data / memory / validation layer: preserve multi-context hourly app exposure
task / strategy / outcome layer: only primary_context enters task occurrence gate
```

It also follows the AgentSociety-inspired loop:

```text
Digital Need
-> App-Context Plan
-> Hourly App Entry Bundle
-> Task Gate / DigitalTask Execution
-> Outcome / Helplessness / Memory Feedback
```

This is not a 1:1 copy of city-agent `SocietyAgent`. The first implementation should mimic AgentSociety's code organization, not hand control to `BlockDispatcher`. Dispatcher integration can be a later refactor after validation.

---

## File Structure

- Create: `examples/digital_friction_mvp/proto/app_entry_models.py`
  - Defines `DigitalNeedResult`, `HourlyAppEntryBundle`, `AppEntryPlanResult`, `AppEntryExecutionResult`, and validation helpers.

- Create: `examples/digital_friction_mvp/proto/app_entry_memory.py`
  - Updates habit memory from replayed or simulated bundles.
  - Summarizes recent app-entry memory for prompts and validation.

- Create: `examples/digital_friction_mvp/proto/app_entry_replay.py`
  - Reads Day 1-3 hourly bundle artifacts.
  - Aligns `device_id` to `agent_id`.
  - Emits chronological replay inputs without reading Day 4-7 validation artifacts.

- Create: `examples/digital_friction_mvp/proto/digital_needs.py`
  - Logical `DigitalNeedsBlock`.
  - Produces bounded digital need candidates from hour, habit, recent memory, state, and world context.

- Create: `examples/digital_friction_mvp/proto/app_entry_planner.py`
  - Logical `DigitalAppEntryPlanBlock`.
  - LLM-first app-entry planner that outputs a validated hourly bundle.
  - Rule/schema guard handles invalid JSON, impossible counts, low confidence, and forbidden fields.

- Create: `examples/digital_friction_mvp/proto/app_entry_execution.py`
  - Logical `DigitalAppEntryExecutionBlock`.
  - Records all app-context exposure.
  - Sends only `primary_context` into task occurrence gate.
  - Produces `DigitalTask` or context-only result.

- Create: `examples/digital_friction_mvp/proto/app_entry_loop.py`
  - Orchestrates `DigitalNeedsBlock -> DigitalAppEntryPlanBlock -> DigitalAppEntryExecutionBlock`.
  - Keeps `DigitalHelplessnessAgent.forward()` thin.

- Modify: `examples/digital_friction_mvp/proto/task_assignment.py`
  - Reuse existing `APP_CONTEXT_SET`, `TASK_ELIGIBLE_APP_CONTEXTS`, `TASK_OPPORTUNITY_BY_CONTEXT`, and task occurrence gate logic.
  - Expose a small public helper for `primary_context -> task gate -> DigitalTask`.
  - Do not duplicate task-gate code in new modules.

- Modify: `examples/digital_friction_mvp/proto/runtime.py`
  - Add `assign_task_with_app_entry_bundle(...)` with the same return style as `assign_task_with_entry_decision(...)`.
  - Keep existing fixed/mobile-intention modes working.

- Modify: `examples/digital_friction_mvp/proto/agent.py`
  - Add an `app_entry_bundle_llm_plan` branch in `forward()`.
  - Call `run_app_entry_loop(...)` from `app_entry_loop.py`.
  - If no task is generated, write idle/context-only state and return.
  - If a task is generated, enter the existing task appraisal / strategy / outcome / helplessness pipeline unchanged.

- Modify: `examples/digital_friction_mvp/proto/state_schema.py`
  - Add status fields for app-entry habit memory, recent app-entry buffer, latest bundle, latest plan audit, and execution audit.

- Modify: `examples/digital_friction_mvp/config_runtime.py`
  - Add `app_entry_bundle_llm_plan` to task-entry modes.
  - Add prompt/schema/version/min-confidence/config paths for app-entry bundle mode.

- Modify: `examples/digital_friction_mvp/world_runner.py`
  - Add new app-entry env keys to `FINGERPRINT_ENV_KEYS`.

- Modify: `examples/digital_friction_mvp/main.py`
  - Export app-entry metadata and summary fields.

- Modify: `examples/digital_friction_mvp/analysis_parallel_worlds.py`
  - Summarize active rate, exposure intensity, app-context distribution, task gate rate, context-only rate, and task density.

- Modify: `frictionchangeLog.md`
  - Record boundary: LLM plans app entry only; it does not decide outcome, H update, posterior, controllability update, or validation labels.

- Test: `examples/digital_friction_mvp/tests/test_app_entry_models.py`
- Test: `examples/digital_friction_mvp/tests/test_app_entry_memory.py`
- Test: `examples/digital_friction_mvp/tests/test_app_entry_replay.py`
- Test: `examples/digital_friction_mvp/tests/test_digital_needs.py`
- Test: `examples/digital_friction_mvp/tests/test_app_entry_planner.py`
- Test: `examples/digital_friction_mvp/tests/test_app_entry_execution.py`
- Test: `examples/digital_friction_mvp/tests/test_app_entry_feedback_boundary.py`
- Test: `examples/digital_friction_mvp/tests/test_app_entry_no_leakage.py`
- Test: extend `examples/digital_friction_mvp/tests/test_runtime.py`
- Test: extend or create `examples/digital_friction_mvp/tests/test_proto_agent_status_summary.py`

---

## Task 1: Data Models For AgentSociety-Style Digital Entry

**Files:**
- Create: `examples/digital_friction_mvp/proto/app_entry_models.py`
- Test: `examples/digital_friction_mvp/tests/test_app_entry_models.py`

- [ ] **Step 1: Write tests for valid hourly bundle**

```python
from examples.digital_friction_mvp.proto.app_entry_models import HourlyAppEntryBundle


def test_hourly_bundle_requires_counts_sum_to_exposures():
    bundle = HourlyAppEntryBundle(
        day=4,
        hour=9,
        active=True,
        active_event_app_exposures=3,
        app_context_counts={
            "finance_context": 2,
            "communication_social_context": 1,
        },
        primary_context="finance_context",
        source="llm_planned",
    )
    assert bundle.validate()["status"] == "ok"
```

- [ ] **Step 2: Write tests for invalid bundle**

```python
def test_hourly_bundle_rejects_primary_context_not_in_counts():
    bundle = HourlyAppEntryBundle(
        day=4,
        hour=9,
        active=True,
        active_event_app_exposures=2,
        app_context_counts={"finance_context": 2},
        primary_context="health_service_context",
        source="llm_planned",
    )
    assert bundle.validate()["status"] == "invalid"
```

- [ ] **Step 2b: Write tests for active/count constraints**

```python
def test_inactive_bundle_requires_zero_exposure_and_empty_counts():
    bundle = HourlyAppEntryBundle(
        day=4,
        hour=9,
        active=False,
        active_event_app_exposures=1,
        app_context_counts={"media_entertainment_context": 1},
        primary_context="media_entertainment_context",
        source="llm_planned",
    )
    assert bundle.validate()["status"] == "invalid"


def test_active_bundle_requires_positive_exposure():
    bundle = HourlyAppEntryBundle(
        day=4,
        hour=9,
        active=True,
        active_event_app_exposures=0,
        app_context_counts={},
        primary_context="",
        source="llm_planned",
    )
    assert bundle.validate()["status"] == "invalid"
```

- [ ] **Step 3: Implement dataclasses**

Create:

```python
@dataclass(slots=True)
class DigitalNeedResult:
    selected_need: str
    candidate_needs: dict[str, float]
    confidence: float
    source: str
    audit: dict[str, Any] = field(default_factory=dict)
```

Create:

```python
@dataclass(slots=True)
class HourlyAppEntryBundle:
    day: int
    hour: int
    active: bool
    active_event_app_exposures: int
    app_context_counts: dict[str, int]
    primary_context: str
    source: str
    selected_need: str = ""
    attitude: float = 0.0
    subjective_norm: float = 0.0
    perceived_control: float = 0.0
    confidence: float = 0.0
    reasoning: str = ""
    audit: dict[str, Any] = field(default_factory=dict)
```

Validation must enforce:

```text
day >= 1
hour in [0, 23]
active=False -> active_event_app_exposures == 0
active=False -> app_context_counts is empty or only no_app-style placeholder
active=True -> active_event_app_exposures > 0
counts are non-negative integers
sum(app_context_counts.values()) == active_event_app_exposures
all app_context_counts keys are known app contexts
primary_context is derived from max-count context by default
LLM-supplied primary_context is only accepted as a tie-break among max-count contexts
```

This means the LLM can propose a primary context, but the sanitizer owns the final primary-context decision. If the LLM wants a context to be primary, it must make it dominant in `app_context_counts`.

Create:

```python
@dataclass(slots=True)
class AppEntryPlanResult:
    mode: str
    status: str
    source: str
    bundle: HourlyAppEntryBundle | None
    fallback_used: bool = False
    fallback_reason: str = ""
    forbidden_field_count: int = 0
    schema_invalid_count: int = 0
    audit: dict[str, Any] = field(default_factory=dict)
```

Create:

```python
@dataclass(slots=True)
class AppEntryExecutionResult:
    entry_status: str
    task_generated: bool
    task: DigitalTask | None
    context_only_reason: str = ""
    task_occurrence_gate_passed: bool = False
    task_occurrence_probability: float = 0.0
    task_occurrence_gate_roll: float | None = None
    audit: dict[str, Any] = field(default_factory=dict)
```

- [ ] **Step 4: Run tests**

Run:

```bash
/opt/anaconda3/envs/agent_env/bin/python -m pytest \
  examples/digital_friction_mvp/tests/test_app_entry_models.py -q
```

Expected: pass.

---

## Task 2: Day 1-3 Replay And Habit Memory

**Files:**
- Create: `examples/digital_friction_mvp/proto/app_entry_replay.py`
- Create: `examples/digital_friction_mvp/proto/app_entry_memory.py`
- Modify: `examples/digital_friction_mvp/proto/state_schema.py`
- Test: `examples/digital_friction_mvp/tests/test_app_entry_memory.py`
- Test: `examples/digital_friction_mvp/tests/test_app_entry_replay.py`

- [ ] **Step 1: Define replay artifact contract**

Day 1-3 replay input must be an hourly bundle artifact, not raw label rows at runtime.

Required fields:

```text
device_id
agent_id or device_agent_mapping
day
hour
active
active_event_app_exposures
app_context_counts
primary_context or derivable primary context
source=talkingdata_replay
artifact_split=reference_may1_3
uses_validation_data=false
```

The replay loader must reject any artifact marked:

```text
uses_validation_data=true
artifact_split=validation_may4_7
```

- [ ] **Step 2: Implement chronological replay iterator**

Function:

```python
def iter_replay_bundles_for_agent(
    *,
    replay_path: str,
    agent_id: int,
    device_id: str,
) -> Iterator[HourlyAppEntryBundle]:
    ...
```

It must:

```text
load only Day 1-3 reference bundles
filter by device_id / agent_id mapping
sort by day then hour
yield one bundle per simulated hour when present
yield inactive bundle when the artifact explicitly records no activity
never read Day 4-7 validation summaries
```

- [ ] **Step 3: Add status fields**

Add to proto status:

```text
proto_app_entry_habit_memory
proto_app_entry_recent_buffer
proto_latest_app_entry_bundle
proto_latest_app_entry_plan
proto_latest_app_entry_execution
proto_app_entry_replay_device_id
proto_app_entry_replay_day_cursor
proto_app_entry_replay_hour_cursor
```

- [ ] **Step 4: Implement habit-memory update**

Function:

```python
def update_app_entry_habit_memory(
    *,
    raw_memory: Any,
    bundle: HourlyAppEntryBundle,
    max_recent: int = 48,
) -> tuple[dict[str, Any], dict[str, Any]]:
    ...
```

It must update:

```text
hourly_active_counts
hourly_exposure_sum
context_counts
primary_context_counts
recent_bundle_buffer
```

- [ ] **Step 5: Mark synthetic outcomes during replay**

If Day 1-3 replay passes task occurrence gate and runs `strategy -> outcome -> H update`, every task/outcome/H payload must include:

```text
app_entry_source=talkingdata_replay
outcome_observation_status=synthetic_outcome_during_replay
helplessness_label_status=latent_model_state_not_observed
```

TalkingData does not provide task outcomes or helplessness labels. This marker is mandatory.

- [ ] **Step 6: Add tests**

Test that all contexts in `app_context_counts` update habit memory, not only `primary_context`.

Test that replay iteration is chronological and rejects validation artifacts.

- [ ] **Step 7: Run tests**

Run:

```bash
/opt/anaconda3/envs/agent_env/bin/python -m pytest \
  examples/digital_friction_mvp/tests/test_app_entry_memory.py \
  examples/digital_friction_mvp/tests/test_app_entry_replay.py \
  -q
```

Expected: pass.

---

## Task 3: DigitalNeedsBlock

**Files:**
- Create: `examples/digital_friction_mvp/proto/digital_needs.py`
- Test: `examples/digital_friction_mvp/tests/test_digital_needs.py`

- [ ] **Step 1: Define allowed digital needs**

Use:

```text
social_need
entertainment_need
finance_need
tool_need
health_need
habitual_check_need
idle_browse_need
avoidance_need
no_app_need
```

- [ ] **Step 2: Implement rule candidate generation**

Function:

```python
def build_digital_need_candidates(
    *,
    day: int,
    hour: int,
    habit_memory: Any,
    recent_app_memory: Any,
    helplessness: float,
    trust: float,
    avoidance: float,
    env: dict[str, Any],
) -> dict[str, float]:
    ...
```

This is a candidate generator, not the final planner. The LLM planner may choose among these candidates.

- [ ] **Step 3: Implement logical block**

Class:

```python
class DigitalNeedsBlock:
    async def forward(self, context: dict[str, Any]) -> DigitalNeedResult:
        ...
```

First version can be rule-candidate only, because the LLM planner will consume candidates and choose the final need.

- [ ] **Step 4: Run tests**

Run:

```bash
/opt/anaconda3/envs/agent_env/bin/python -m pytest \
  examples/digital_friction_mvp/tests/test_digital_needs.py -q
```

Expected: pass.

---

## Task 4: LLM-First DigitalAppEntryPlanBlock

**Files:**
- Create: `examples/digital_friction_mvp/proto/app_entry_planner.py`
- Modify: `examples/digital_friction_mvp/config_runtime.py`
- Modify: `examples/digital_friction_mvp/world_runner.py`
- Test: `examples/digital_friction_mvp/tests/test_app_entry_planner.py`

- [ ] **Step 1: Add runtime fields**

Add:

```text
PROTO_APP_ENTRY_MODE=llm_bundle_plan
PROTO_APP_ENTRY_LLM_MIN_CONFIDENCE=0.70
PROTO_APP_ENTRY_LLM_TIMEOUT=30
PROTO_APP_ENTRY_LLM_RETRIES=1
PROTO_APP_ENTRY_BUNDLE_MAX_EXPOSURES_QUANTILE=0.99
PROTO_APP_ENTRY_BUNDLE_SCHEMA_VERSION=app_entry_bundle_v1
PROTO_APP_ENTRY_LLM_CACHE_ENABLED=1
PROTO_APP_ENTRY_LLM_CACHE_PATH
PROTO_APP_ENTRY_LLM_OFFLINE_SCHEDULE_PATH
PROTO_APP_ENTRY_LLM_MAX_CALLS_PER_RUN
```

Use `PROTO_APP_ENTRY_*` names for all new bundle-planner settings. Do not add new bundle-planner settings under `PROTO_MOBILE_INTENTION_*`.

- [ ] **Step 2: Build LLM prompt**

The prompt must say:

```text
You are a JSON-only digital app-entry planner.
You may choose only from candidate_app_contexts.
You must output one hourly app entry bundle.
You must not create DigitalTask outcome.
You must not update helplessness.
You must not output helplessness_delta, H_after, true_outcome, posterior, C_family, or state transition decisions.
```

- [ ] **Step 3: Define allowed LLM input payload**

The LLM planner may read:

```text
agent_id
day
hour
Day 1-3 habit memory summary
recent simulated app-entry memory up to t-1
recent task/outcome memory up to t-1
current structured state before current-hour execution
candidate_digital_needs
candidate_app_contexts
per-context task_pressure labels
per-context friction_sensitivity labels
exposure intensity quantile bounds derived from Day 1-3 reference only
```

The LLM planner must not read:

```text
Day 4-7 validation artifact
Day 4-7 validation summary
held-out app-context distribution
validation labels
future outcomes
current-hour outcome
WORLD_NAME string
raw high_friction_low_assist / low_friction_high_assist labels
```

Friction-world information should enter app entry primarily through prior simulated memory, helplessness, trust, avoidance, and controllability state. If a directly observable interface affordance is included, it must be a bounded local cue and separately audited. Do not let the planner reduce app entry just because it sees the counterfactual world label.

- [ ] **Step 4: Add prompt payload audit**

Each LLM call must log:

```text
model_id
prompt_version
prompt_hash
payload_hash
candidate_hash
response_hash
schema_version
cache_hit
input_allowed_keys
input_forbidden_key_hits
fallback_reason
```

- [ ] **Step 5: Validate output**

The sanitizer must enforce:

```text
active is bool
active_event_app_exposures is integer in allowed range
app_context_counts keys are subset of APP_CONTEXT_SET
app_context_counts values are non-negative integers
sum(app_context_counts) == active_event_app_exposures
active=False -> active_event_app_exposures == 0
active=False -> app_context_counts is empty or no_app-style placeholder
active=True -> active_event_app_exposures > 0
primary_context is derived from max-count context by default
LLM primary_context can only break ties among max-count contexts
confidence >= min_confidence, otherwise fallback
forbidden fields are ignored and counted
```

- [ ] **Step 6: Implement fallback**

Fallback should be deterministic and habit-based. It may use existing app-context priors from `task_assignment.py`, but must record:

```text
fallback_used=True
fallback_reason
llm_drives_real_entry=False
```

- [ ] **Step 7: Add cache / offline schedule support**

LLM-first must be runnable at experiment scale.

Implement at least two of the following:

```text
cache by prompt_hash + payload_hash + candidate_hash
offline schedule replay for app-entry LLM outputs
per-run max-call guard for smoke tests
```

Cost estimate to include in run metadata:

```text
agent_count
world_count
days
evals_per_day
estimated_app_entry_llm_calls
actual_app_entry_llm_calls
cache_hit_rate
```

- [ ] **Step 8: Run tests**

Run:

```bash
/opt/anaconda3/envs/agent_env/bin/python -m pytest \
  examples/digital_friction_mvp/tests/test_app_entry_planner.py -q
```

Expected: pass.

---

## Task 5: App Entry Execution And Task Gate Reuse

**Files:**
- Create: `examples/digital_friction_mvp/proto/app_entry_execution.py`
- Modify: `examples/digital_friction_mvp/proto/task_assignment.py`
- Test: `examples/digital_friction_mvp/tests/test_app_entry_execution.py`

- [ ] **Step 1: Expose task gate helper**

Add a public helper in `task_assignment.py`:

```python
def evaluate_task_occurrence_for_app_context(
    *,
    app_context: str,
    agent_id: int,
    day: int,
    tick_seconds: float,
    stable_profile: dict[str, Any] | None,
    task_occurrence_gate_enabled: bool,
    task_occurrence_prior_path: str,
    task_occurrence_gate_multiplier: float,
    task_opportunity_mapping_path: str = "",
) -> tuple[DigitalTask | None, dict[str, Any]]:
    ...
```

This helper must reuse existing task occurrence probability and task-family selection logic. Do not duplicate gate internals.

Implementation rule:

```text
wrap existing _task_occurrence_probability_for_context
wrap existing _stable_task_occurrence_gate_roll
wrap existing task-family selection for app context
do not create a second task occurrence probability table
do not create a second stable random roll formula
```

- [ ] **Step 2: Implement execution block**

Class:

```python
class DigitalAppEntryExecutionBlock:
    def forward(self, bundle: HourlyAppEntryBundle, context: dict[str, Any]) -> AppEntryExecutionResult:
        ...
```

It must:

```text
record all context counts in app-entry memory
send only primary_context to task gate
generate at most one DigitalTask per hour
return context-only result if gate fails
```

- [ ] **Step 3: Add tests**

Test:

```text
non-task context never generates task
task context can pass gate
gate fail returns context-only
one bundle never generates more than one task
all context counts remain in audit
```

- [ ] **Step 4: Run tests**

Run:

```bash
/opt/anaconda3/envs/agent_env/bin/python -m pytest \
  examples/digital_friction_mvp/tests/test_app_entry_execution.py -q
```

Expected: pass.

---

## Task 6: Runtime Integration

**Files:**
- Create: `examples/digital_friction_mvp/proto/app_entry_loop.py`
- Modify: `examples/digital_friction_mvp/proto/runtime.py`
- Modify: `examples/digital_friction_mvp/proto/agent.py`
- Modify: `examples/digital_friction_mvp/config_runtime.py`
- Modify: `examples/digital_friction_mvp/world_runner.py`
- Test: extend `examples/digital_friction_mvp/tests/test_runtime.py`

- [ ] **Step 1: Add entry mode**

Add:

```text
app_entry_bundle_llm_plan
```

to valid task entry modes.

- [ ] **Step 2: Add runtime function**

Add:

```python
async def assign_task_with_app_entry_bundle(...):
    ...
```

or a sync wrapper if all LLM planning is done in `agent.py`.

Preferred shape:

```text
app_entry_loop.py runs async app-entry orchestration
agent.py calls one entry point
runtime.py executes pure task-surface assignment
```

- [ ] **Step 3: Implement app-entry orchestrator**

Create:

```python
async def run_app_entry_loop(
    *,
    agent: Any,
    runtime_config: Any,
    day: int,
    tick_seconds: float,
    env: dict[str, Any],
    existing_task: DigitalTask | None,
    pre_entry_state: dict[str, Any],
) -> tuple[DigitalTask | None, dict[str, Any], AppEntryPlanResult | None, AppEntryExecutionResult | None]:
    ...
```

It must orchestrate:

```text
DigitalNeedsBlock
-> DigitalAppEntryPlanBlock
-> DigitalAppEntryExecutionBlock
```

It must not run task appraisal, strategy selection, outcome model, or helplessness update.

- [ ] **Step 4: Integrate into `DigitalHelplessnessAgent.forward()`**

When:

```text
runtime_config.proto_task_entry_mode == "app_entry_bundle_llm_plan"
```

call `run_app_entry_loop(...)`.

If execution returns no task:

```text
write friction_step_signal with context-only status
write proto_latest_app_entry_bundle / plan / execution
return 0.0
```

If execution returns task:

```text
write task surface
continue existing task appraisal / strategy / outcome / H update
```

- [ ] **Step 5: Add fingerprint keys**

Add all new app-entry env keys to `world_runner.py::FINGERPRINT_ENV_KEYS`.

- [ ] **Step 6: Run tests**

Run:

```bash
/opt/anaconda3/envs/agent_env/bin/python -m pytest \
  examples/digital_friction_mvp/tests/test_runtime.py -q
```

Expected: pass.

---

## Task 7: Feedback Boundary

**Files:**
- Modify: `examples/digital_friction_mvp/proto/agent.py`
- Modify: `examples/digital_friction_mvp/proto/app_entry_memory.py`
- Modify: `examples/digital_friction_mvp/proto/state_schema.py`
- Test: `examples/digital_friction_mvp/tests/test_app_entry_feedback_boundary.py`

- [ ] **Step 1: Define status vs stream vs audit boundaries**

Status memory stores compact state:

```text
proto_app_entry_habit_memory
proto_app_entry_recent_buffer
proto_latest_app_entry_bundle
proto_latest_app_entry_plan
proto_latest_app_entry_execution
```

Recommended structures:

```text
proto_app_entry_habit_memory:
  source_device_id
  initialized_from_days
  hourly_active_counts
  hourly_exposure_sum
  hourly_exposure_count
  context_counts
  primary_context_counts
  context_transition_counts
  last_updated_day

proto_app_entry_recent_buffer:
  list of latest N compact hourly bundles
  max length controlled by config

proto_latest_app_entry_bundle:
  latest sanitized bundle only

proto_latest_app_entry_plan:
  latest plan status, confidence, hashes, fallback flags

proto_latest_app_entry_execution:
  latest gate result, context-only reason, task_generated flag
```

Stream memory may store short human-readable app-entry episodes.

Audit/log stores detailed LLM payload hashes, raw validation status, and full bundle traces.

Do not store unbounded raw LLM prompt/response text in status memory.

- [ ] **Step 2: Feed prior state into planner**

Planner input may include:

```text
helplessness_score
trust_in_apps
avoidance_tendency
digital_emotion_state
task_domain_memory summary
controllability audit summary
recent app-entry memory
recent task episode summary
```

- [ ] **Step 3: Context-only feedback**

Context-only app use must update:

```text
app-entry habit memory
recent app-entry buffer
latest bundle / execution audit
```

Context-only app use must not trigger:

```text
task appraisal
strategy selection
outcome model
helplessness update
Bayesian posterior update
Huys-Dayan controllability update
```

- [ ] **Step 4: Enforce time boundary**

Current-hour outcome cannot affect current-hour app entry. The app-entry planner must read state from before the current hour's task execution.

- [ ] **Step 5: Add tests**

Test that a task outcome in hour `t` only changes app entry input for hour `t+1` or later.

- [ ] **Step 6: Run tests**

Run:

```bash
/opt/anaconda3/envs/agent_env/bin/python -m pytest \
  examples/digital_friction_mvp/tests/test_app_entry_feedback_boundary.py -q
```

Expected: pass.

---

## Task 8: Summary And Analysis

**Files:**
- Modify: `examples/digital_friction_mvp/main.py`
- Modify: `examples/digital_friction_mvp/analysis_parallel_worlds.py`
- Test: create or extend summary tests.

- [ ] **Step 1: Export app-entry metrics**

Add:

```text
hourly_active_rate
mean_active_event_app_exposures
app_context_distribution
primary_context_distribution
context_only_rate
task_occurrence_gate_pass_rate
task_generated_rate
task_density_per_agent_day
llm_app_entry_invalid_rate
llm_app_entry_fallback_rate
forbidden_field_count
```

- [ ] **Step 2: Add held-out validation metrics**

For baseline Day 4-7 validation:

```text
active_or_not F1
exposure intensity MAE
app_context distribution distance
primary_context distribution distance
per-agent app_context distribution distance
per-hour active-rate error
top-k context hit rate
primary_context accuracy / agreement
simple habit baseline comparison
task_generated_rate sanity check
```

- [ ] **Step 3: Add paired-world metrics**

For friction worlds:

```text
friction_world - baseline app-entry change
friction_world - baseline helplessness change
task-context entry suppression
avoid/help/attempt changes
```

- [ ] **Step 4: Run analysis smoke**

Run the existing smoke command used for 0528 report, then verify the new fields appear in run metadata or summary output.

---

## Task 9: Safety, No-Leakage, And Reproducibility Tests

**Files:**
- Test: `examples/digital_friction_mvp/tests/test_app_entry_no_leakage.py`
- Modify as needed.

- [ ] **Step 1: Banned fields test**

LLM planner output must not contain:

```text
outcome_type
success
helplessness_delta
helplessness_after
posterior
C_family
true_outcome
validation_label
validation_day4_7
```

- [ ] **Step 2: LLM input no-leakage test**

The test must inspect prompt payload / payload audit, not only LLM output.

LLM input must not include:

```text
Day 4-7 validation artifact
Day 4-7 validation summary
held-out app-context distribution
held-out active labels
held-out primary_context labels
future outcomes
current-hour outcome
world_name
raw counterfactual world label
```

- [ ] **Step 3: Validation artifact test**

Runtime must not read May 4-7 validation artifacts.

- [ ] **Step 4: Prompt audit reproducibility test**

Assert every LLM app-entry audit includes:

```text
model_id
prompt_version
prompt_hash
payload_hash
candidate_hash
response_hash
schema_version
cache_hit
fallback_reason
```

- [ ] **Step 5: Determinism test**

With fixed seed, fallback path should produce identical bundle and task gate result.

- [ ] **Step 6: Run tests**

Run:

```bash
/opt/anaconda3/envs/agent_env/bin/python -m pytest \
  examples/digital_friction_mvp/tests/test_app_entry_no_leakage.py -q
```

Expected: pass.

---

## Task 10: Documentation And Changelog

**Files:**
- Modify: `app entry change todo.md`
- Modify: `frictionchangeLog.md`

- [ ] **Step 1: Update todo wording**

Make clear:

```text
LLM-first means LLM owns app-entry planning only.
Task gate owns DigitalTask generation.
Outcome model owns realized outcome.
theory_update_v2 owns helplessness transition.
Day 1-3 replay may generate synthetic task outcomes, but these are latent model states, not TalkingData labels.
Day 4-7 validation is used only after rollout.
Friction worlds are counterfactual worlds, not extra validation targets.
```

- [ ] **Step 2: Add changelog entry**

Record:

```text
Implemented AgentSociety-style digital behavior loop.
Added digital need, LLM app-entry planner, hourly bundle, task-gate execution, and app-entry memory.
Did not modify AgentSociety core.
Did not let LLM decide outcome or H update.
```

- [ ] **Step 3: Run syntax checks**

Run:

```bash
/opt/anaconda3/envs/agent_env/bin/python -m py_compile \
  examples/digital_friction_mvp/config_runtime.py \
  examples/digital_friction_mvp/main.py \
  examples/digital_friction_mvp/world_runner.py \
  examples/digital_friction_mvp/analysis_parallel_worlds.py \
  examples/digital_friction_mvp/proto/agent.py \
  examples/digital_friction_mvp/proto/runtime.py \
  examples/digital_friction_mvp/proto/task_assignment.py \
  examples/digital_friction_mvp/proto/state_schema.py \
  examples/digital_friction_mvp/proto/app_entry_replay.py \
  examples/digital_friction_mvp/proto/app_entry_models.py \
  examples/digital_friction_mvp/proto/app_entry_memory.py \
  examples/digital_friction_mvp/proto/digital_needs.py \
  examples/digital_friction_mvp/proto/app_entry_planner.py \
  examples/digital_friction_mvp/proto/app_entry_execution.py \
  examples/digital_friction_mvp/proto/app_entry_loop.py
```

Expected: no output.

- [ ] **Step 4: Run focused tests**

Run:

```bash
/opt/anaconda3/envs/agent_env/bin/python -m pytest \
  examples/digital_friction_mvp/tests/test_app_entry_models.py \
  examples/digital_friction_mvp/tests/test_app_entry_memory.py \
  examples/digital_friction_mvp/tests/test_app_entry_replay.py \
  examples/digital_friction_mvp/tests/test_digital_needs.py \
  examples/digital_friction_mvp/tests/test_app_entry_planner.py \
  examples/digital_friction_mvp/tests/test_app_entry_execution.py \
  examples/digital_friction_mvp/tests/test_app_entry_feedback_boundary.py \
  examples/digital_friction_mvp/tests/test_app_entry_no_leakage.py \
  examples/digital_friction_mvp/tests/test_runtime.py \
  -q
```

Expected: pass.

---

## Acceptance Criteria

- `app_entry_bundle_llm_plan` runs without changing fixed assignment or existing mobile-intention modes.
- LLM plans hourly app-entry bundles, not outcomes or H updates.
- One hour can contain multiple app contexts in memory/audit, but at most one DigitalTask enters the task chain.
- Context-only app use does not trigger task appraisal, outcome model, or helplessness update.
- `primary_context` is the only context consumed by task occurrence gate.
- Day 4-7 validation artifacts are never read during rollout.
- Day 1-3 replay never reads or optimizes against Day 4-7 validation metrics during rollout.
- All app-entry decisions are audit logged.
- Baseline app-entry behavior can be compared with held-out TalkingData.
- Friction worlds are compared against baseline as counterfactuals, not against real validation data.
- Context-only app use updates app-entry memory but never triggers H update.
- LLM input payload and output payload both pass no-leakage checks.
- Prompt/model/payload/response hashes are available for reproducibility.
- LLM call count and cache hit rate are reported.

---

## Profile Alignment Rule

LLM-first app entry depends on profile quality, so profile alignment is part of the design.

Use two profile layers:

```text
behavioral profile: derived from TalkingData Day 1-3 app-entry habits
narrative profile: age/persona/story used for explanation and LLM phrasing
```

When the two conflict:

```text
app-entry behavior follows behavioral profile
LLM reasoning may mention narrative profile only as soft context
```

The planner payload must explicitly identify:

```text
profile_source_behavioral
profile_source_narrative
profile_conflict_flags
profile_conflict_resolution=behavioral_profile_wins_for_app_entry
```

---

## Implementation Notes

First implementation should not modify:

```text
packages/agentsociety/agentsociety/cityagent/societyagent.py
packages/agentsociety/agentsociety/cityagent/blocks/needs_block.py
packages/agentsociety/agentsociety/cityagent/blocks/plan_block.py
packages/agentsociety/agentsociety/agent/dispatcher.py
```

Those files are conceptual references only. The proto loop should remain controlled and auditable.

Later, if the app-entry loop is stable, the logical blocks can be wrapped as real AgentSociety `Block` subclasses and optionally attached to dispatcher. That should be a separate plan.

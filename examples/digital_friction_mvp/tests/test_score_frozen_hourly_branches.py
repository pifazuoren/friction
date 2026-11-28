import asyncio
from copy import deepcopy

import pytest

from probe_frozen_hourly_branches import branch_kwargs, comparable_messages
from probe_hourly_evidence import CaptureHour
from proto.app_entry.rollout import run_app_entry_rollout_hour
from score_frozen_hourly_branches import audit_case, contrast, sensitivity
from test_frozen_hourly_branches import frozen_panel


def test_person_weighted_estimates_and_repeats_treat_failed_measurements_as_missing():
    rows = [
        dict(agent_id=p, condition=c, repeat=i, value=v)
        for p, c, values in (
            (1, "success", [1, 1, 1]),
            (1, "failure", [0, 1, 0]),
            (2, "success", [1, None, None]),
            (2, "failure", [1, 0, None]),
        )
        for i, v in enumerate(values, 1)
    ]
    result = contrast(rows, "value", numeric=True)
    assert result["measured_pairs"] == 4
    assert result["person_equal_weight_mean"]["failure_minus_success"] == pytest.approx(-1 / 3)
    assert result["by_person"][0]["within_condition_pairs"] == 6


def test_raw_answers_regenerate_live_plans_and_detect_tampered_menu_or_report():
    async def verify():
        fixture = frozen_panel()
        for w in ("free", "task"):
            case = next(c for c in fixture["cases"] if c["window"] == w)
            base = fixture["bases"][str(case["agent_id"])]
            transport = CaptureHour()
            calls = []

            class Probe:
                async def atext_request(self, *, dialog, **params):
                    raw = await transport.atext_request(dialog=dialog, **params)
                    calls.append(
                        dict(
                            messages=dialog,
                            parameters=params,
                            state="ok",
                            dispatched=True,
                            raw=raw,
                            model="glm-4-flashx",
                            response_id=str(len(calls)),
                            module="needs" if not calls else "plan",
                            phase="initial",
                        )
                    )
                    return raw

            result = await run_app_entry_rollout_hour(llm=Probe(), **branch_kwargs(base, case))
            record = dict(
                **case,
                status="ok",
                needs=result.needs.to_dict(),
                plan=result.plan.intent,
                plan_detail=result.plan.to_dict(),
                bundle=result.bundle.to_dict(),
                bundle_active=result.bundle.active,
                resolution=result.needs.phone_use_resolution,
                input_packet=result.input_packet,
            )
            ref = dict(
                requests=transport.requests,
                masked_messages_sha256=comparable_messages(transport.requests, case),
            )
            row = await audit_case(case, base, ref, record, calls, "glm-4-flashx")
            assert row["status"] == "ok" and row["http_requests"] == 2
            with pytest.raises(ValueError, match="reproduce"):
                await audit_case(
                    case,
                    base,
                    ref,
                    dict(record, bundle_active=not record["bundle_active"]),
                    calls,
                    "glm-4-flashx",
                )
            changed = deepcopy(calls)
            changed[1]["messages"][0]["content"] += "Choose no_app."
            with pytest.raises(RuntimeError, match="Replay messages differ"):
                await audit_case(case, base, ref, record, changed, "glm-4-flashx")
        assert len(sensitivity(fixture["cases"], fixture["bases"])["by_person"]) == 8

    asyncio.run(verify())


def test_valid_needs_and_invalid_plan_are_counted_at_separate_stages():
    async def verify():
        fixture = frozen_panel()
        case = next(c for c in fixture["cases"] if c["window"] == "free")
        base = fixture["bases"][str(case["agent_id"])]
        reference = CaptureHour()
        await run_app_entry_rollout_hour(llm=reference, **branch_kwargs(base, case))
        ref = dict(
            requests=reference.requests, masked_messages_sha256=comparable_messages(reference.requests, case)
        )
        mock = CaptureHour()
        calls = []

        class BrokenPlan:
            async def atext_request(self, *, dialog, **params):
                module = "needs" if not calls else "plan"
                raw = await mock.atext_request(dialog=dialog, **params) if module == "needs" else "{}"
                calls.append(
                    dict(
                        messages=dialog,
                        parameters=params,
                        state="ok",
                        dispatched=True,
                        raw=raw,
                        model="glm-4-flashx",
                        response_id=str(len(calls)),
                        module=module,
                        phase="initial" if params["temperature"] else "repair",
                    )
                )
                return raw

        with pytest.raises(ValueError) as expected:
            await run_app_entry_rollout_hour(llm=BrokenPlan(), **branch_kwargs(base, case))
        exc = expected.value
        record = dict(
            **case,
            status="technical_failure",
            failure_type=type(exc).__name__,
            reason=str(exc),
            plan_audit=exc.audit,
        )
        row = await audit_case(case, base, ref, record, calls, "glm-4-flashx")
        assert row["needs_first_valid"] == 1 and row["plan_first_valid"] == 0 and row["plan_repair"] == 1
        assert row["plan_after_repair_valid"] == 0 and row["app_active"] is None
        assert row["free_recommendation"] == "follow_habit" and row["free_use_probability"] is not None

    asyncio.run(verify())


def test_terminal_http_error_matches_fresh_or_resumed_journal_without_guessing_status():
    async def verify():
        fixture = frozen_panel()
        case = fixture["cases"][0]
        base = fixture["bases"][str(case["agent_id"])]
        transport = CaptureHour()
        await run_app_entry_rollout_hour(llm=transport, **branch_kwargs(base, case))
        ref = dict(
            requests=transport.requests, masked_messages_sha256=comparable_messages(transport.requests, case)
        )
        calls = [
            dict(
                **transport.requests[0],
                module="needs",
                phase="initial",
                state="error",
                dispatched=True,
                http_status=503,
                error_type="InternalServerError",
            )
        ]
        record = dict(**case, status="technical_failure", failure_type="LLMRunInterrupted")
        for reason in ("InternalServerError", "InternalServerError (HTTP 503)"):
            row = await audit_case(case, base, ref, dict(record, reason=reason), calls, "glm-4-flashx")
            assert row["app_active"] is None and row["needs_first_valid"] == 0
        with pytest.raises(ValueError, match="Raw-response replay failed"):
            await audit_case(
                case, base, ref, dict(record, reason="InternalServerError (HTTP 401)"), calls, "glm-4-flashx"
            )

    asyncio.run(verify())

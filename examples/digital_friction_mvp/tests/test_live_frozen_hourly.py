import asyncio
import json

import httpx
from openai import AsyncOpenAI

from probe_frozen_hourly_branches import rehearse
from probe_hourly_evidence import CaptureHour
from run_frozen_hourly_branches import ENDPOINT, MODEL, CaseTransport, Wire, measure
from test_frozen_hourly_branches import frozen_panel


def test_wired_two_stage_hour_and_partial_restart_without_redispatch(tmp_path):
    async def check():
        frozen = frozen_panel()
        report = await rehearse(frozen)
        i = next(i for i, cell in enumerate(frozen["cases"]) if cell["window"] == "free")
        case = frozen["cases"][i]
        base, expected = frozen["bases"][str(case["agent_id"])], report["cases"][i]["requests"]
        wire = Wire(0)
        offline = CaptureHour()
        replies = [await offline.atext_request(dialog=r["messages"], **r["parameters"]) for r in expected]
        wire_observations = []

        def server(req):
            wire_observations.append(req)
            idx = len(wire_observations) - 1
            return httpx.Response(200, json=dict(id=f"resp-{idx}", model=MODEL, object="chat.completion", created=5,
                choices=[dict(index=0, message=dict(role="assistant", content=replies[idx]), finish_reason="stop")]))
        async with httpx.AsyncClient(transport=httpx.MockTransport(server), event_hooks={"request":[wire.meter]}) as http:
            async with AsyncOpenAI(api_key="fake", base_url=ENDPOINT, max_retries=0, http_client=http) as api:
                path = tmp_path / "001.json"
                first = CaseTransport(api, path, expected, wire)
                assert await first.atext_request(dialog=expected[0]["messages"], **expected[0]["parameters"]) == replies[0]
                recovered = await measure(CaseTransport(api, path, expected, wire), base, case, "001")
                rerun = await measure(CaseTransport(api, path, expected, wire), base, case, "001")
                assert recovered == rerun and recovered["status"] == "ok"
                assert wire.count == len(wire_observations) == 2
                rows = json.loads(path.read_bytes())
                assert [r["module"] for r in rows] == ["needs", "plan"]
                # An interrupted in-flight request is conservatively scored as missing.
                rows[1].update(state="sent")
                path.write_text(json.dumps(rows))
                lost = await measure(CaseTransport(api, path, expected, wire), base, case, "001")
                assert lost["status"] == "technical_failure" and wire.count == 2
    asyncio.run(check())


def test_provider_limit_is_logged_once_and_suspends_dispatch(tmp_path):
    async def check():
        frozen = frozen_panel()
        expected = (await rehearse(frozen))["cases"][0]["requests"]
        wire = Wire(0)
        def server(_):
            return httpx.Response(429, json={"error":{"message":"quota", "code":"429"}})
        async with httpx.AsyncClient(transport=httpx.MockTransport(server), event_hooks={"request":[wire.meter]}) as http:
            async with AsyncOpenAI(api_key="fake-secret", base_url=ENDPOINT, max_retries=0, http_client=http) as api:
                path = tmp_path / "001.json"
                case = frozen["cases"][0]
                record = await measure(CaseTransport(api, path, expected, wire),
                                       frozen["bases"][str(case["agent_id"])], case, "001")
                assert wire.stopped and record["status"] == "technical_failure" and wire.count == 1
                row, = json.loads(path.read_bytes())
                assert row["state"] == "error" and row["http_status"] == 429
                assert "fake-secret" not in path.read_text()
    asyncio.run(check())


def test_bounded_format_repair_uses_production_needs_and_plan(tmp_path):
    async def check():
        frozen = frozen_panel()
        expected = (await rehearse(frozen))["cases"][0]["requests"]
        wire = Wire(0)
        offline = CaptureHour()
        good = [await offline.atext_request(dialog=r["messages"], **r["parameters"]) for r in expected]
        replies = iter(["invalid", good[0], "invalid", good[1]])
        def server(_):
            return httpx.Response(200, json=dict(id="reply", model=MODEL, object="chat.completion", created=5,
                choices=[dict(index=0, message=dict(role="assistant", content=next(replies)), finish_reason="stop")]))
        async with httpx.AsyncClient(transport=httpx.MockTransport(server), event_hooks={"request":[wire.meter]}) as http:
            async with AsyncOpenAI(api_key="fake", base_url=ENDPOINT, max_retries=0, http_client=http) as api:
                path = tmp_path / "001.json"
                case = frozen["cases"][0]
                record = await measure(CaseTransport(api, path, expected, wire),
                                       frozen["bases"][str(case["agent_id"])], case, "001")
                assert record["status"] == "ok" and wire.count == 4
                assert [(r["module"], r["phase"]) for r in json.loads(path.read_bytes())] == [
                    ("needs","initial"), ("needs","repair"), ("plan","initial"), ("plan","repair")]
    asyncio.run(check())

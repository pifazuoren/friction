import asyncio
import json

import httpx

from agentsociety.llm.http_meter import usage_hooks


def test_provider_meter_counts_http_attempts_without_request_headers(tmp_path):
    async def exercise():
        replies = iter([429, 200])

        def send(request):
            status = next(replies)
            return httpx.Response(status, json={"id": "model-output", "usage": {"total_tokens": 16}}
                                  if status == 200 else {"private_error_detail": "sensitive error body"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(send), event_hooks=usage_hooks(tmp_path)) as client:
            for attempt in (0, 1):
                r = await client.post("https://example.test/chat/completions",
                                      headers={"Authorization": "private-auth", "x-stainless-retry-count": str(attempt)},
                                      json={"model": "test", "messages": [{"role": "user", "content": "test"}]})
                assert r.status_code == (429, 200)[attempt]
    asyncio.run(exercise())
    file, = tmp_path.glob("worker-*.jsonl")
    body = file.read_text()
    records = list(map(json.loads, body.splitlines()))
    assert "private-auth" not in body and "sensitive error body" not in body
    assert [r["sdk_retry"] for r in records if r["event"] == "send"] == [0, 1]
    assert records[0]["id"] == records[1]["id"] != records[2]["id"] == records[3]["id"]
    assert records[3]["usage"]["total_tokens"] == 16 and usage_hooks(None) == {}

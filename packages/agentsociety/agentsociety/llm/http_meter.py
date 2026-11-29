"""Optional local accounting of individual chat HTTP attempts, including SDK retries."""
import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4

import httpx

from .formal_budget import provider_code, redact_credentials


def usage_hooks(directory, *, formal=False):
    if not directory:
        return {}
    root = Path(directory)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Each Ray worker owns a different file. No headers, credentials or error response bodies are stored.
    file = root / f"worker-{os.getpid()}-{uuid4().hex}.jsonl"

    def record(row):
        line = json.dumps(row, separators=(",", ":"), ensure_ascii=False, allow_nan=False) + "\n"
        with open(file, "a", encoding="utf-8", opener=lambda path, flags: os.open(path, flags, 0o600)) as stream:
            stream.write(line)

    async def sent(request):
        if request.method != "POST" or not request.url.path.rstrip("/").endswith("/chat/completions"):
            return
        uid = request.extensions.get('formal_budget_id') or uuid4().hex
        request.extensions["usage_meter_id"] = uid
        raw = await request.aread()
        body = json.loads(raw)
        if formal:
            body = redact_credentials(body, request.headers.get('authorization','').removeprefix('Bearer '))
        record({"id": uid, "event": "send", "body_sha256": hashlib.sha256(raw).hexdigest(),
                "model": body["model"], "messages": body["messages"],
                **({'parameters': {k:v for k,v in body.items() if k not in ('model','messages')}} if formal else {}),
                "sdk_retry": int(request.headers.get("x-stainless-retry-count", "0"))})

    async def received(response):
        uid = response.request.extensions.get("usage_meter_id")
        if uid is None:
            return
        data = {}
        if (response.is_success or formal) and "application/json" in response.headers.get("content-type", ""):
            try:
                data = json.loads(await response.aread())
            except (UnicodeError, ValueError):
                pass
        data = data if isinstance(data, dict) else {}
        evidence = {}
        if formal:
            evidence['response_body_sha256'] = hashlib.sha256(await response.aread()).hexdigest()
            credential = response.request.headers.get('authorization','').removeprefix('Bearer ')
            data = redact_credentials(data, credential)
            evidence['provider_code'] = provider_code(data)
            if response.is_success:
                evidence.update({k:data[k] for k in ('model','choices','system_fingerprint','created') if k in data})
        record({"id": uid, "event": "response", "status": response.status_code,
                "response_id": data.get("id"), "usage": data.get("usage"), **evidence})

    return {"request": [sent], "response": [received]}


class FormalNativeTransport(httpx.AsyncBaseTransport):
    """Surround each native SDK network attempt, including retries and network failures."""

    def __init__(self, inner, directory, budget):
        if not directory:
            raise ValueError('The formal prefix requires a private provider-http audit directory')
        self.inner, self.budget = inner, budget
        self.hooks = usage_hooks(directory, formal=True)

    async def handle_async_request(self, request):
        if request.method != 'POST' or str(request.url) != self.budget.plan['endpoint']:
            raise ValueError('Unexpected endpoint in formal native transport')
        raw = await request.aread()
        digest = hashlib.sha256(raw).hexdigest()
        async with self.budget.attempt(json.loads(raw), digest, 'native') as uid:
            request.extensions['formal_budget_id'] = uid
            await self.hooks['request'][0](request)
            response = await self.inner.handle_async_request(request)
            response.request = request
            try:
                await self.hooks['response'][0](response)
                try:
                    data = json.loads(await response.aread())
                except (UnicodeError, ValueError):
                    data = {}
                credential = request.headers.get('authorization','').removeprefix('Bearer ')
                self.budget.settle(uid, response.status_code, redact_credentials(data, credential))
            except BaseException:
                await response.aclose()
                raise
            return response

    async def aclose(self):
        await self.inner.aclose()


def reject_offline_send(request):
    raise RuntimeError('An offline formal fixture attempted to dispatch an LLM network request')

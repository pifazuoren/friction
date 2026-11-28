"""Optional local accounting of individual chat HTTP attempts, including SDK retries."""
import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4


def usage_hooks(directory):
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
        uid = uuid4().hex
        request.extensions["usage_meter_id"] = uid
        raw = await request.aread()
        body = json.loads(raw)
        record({"id": uid, "event": "send", "body_sha256": hashlib.sha256(raw).hexdigest(),
                "model": body["model"], "messages": body["messages"],
                "sdk_retry": int(request.headers.get("x-stainless-retry-count", "0"))})

    async def received(response):
        uid = response.request.extensions.get("usage_meter_id")
        if uid is None:
            return
        data = {}
        if response.is_success and "application/json" in response.headers.get("content-type", ""):
            try:
                data = json.loads(await response.aread())
            except (UnicodeError, ValueError):
                pass
        record({"id": uid, "event": "response", "status": response.status_code,
                "response_id": data.get("id"), "usage": data.get("usage")})

    return {"request": [sent], "response": [received]}

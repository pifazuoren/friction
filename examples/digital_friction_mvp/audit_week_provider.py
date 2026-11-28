"""Reconcile observed native HTTP sends and provider usage with the experiment's SQLite token meter."""
import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import sqlite3
from uuid import UUID


def audit(folder, db):
    sent, replied = {}, {}
    for file in sorted((folder / "provider-http").glob("worker-*.jsonl")):
        with file.open() as stream:
            for line in stream:
                item = json.loads(line)
                entries = sent if item["event"] == "send" else replied
                if item["id"] in entries or item["event"] not in ("send", "response"):
                    raise ValueError("Duplicate or invalid native HTTP meter entry")
                entries[item["id"]] = item
    if not sent or not set(replied) <= set(sent):
        raise ValueError("Incomplete provider metering")
    manifest, = json.loads((folder / f"exp_group_manifest_{folder.name}.json").read_bytes())
    if manifest["status"] != "ok":
        raise ValueError("Incomplete native experiment")
    with closing(sqlite3.connect(db.resolve().as_uri()+"?mode=ro", uri=True)) as conn:
        in_tokens, out_tokens, start, end = conn.execute(
            "SELECT input_tokens,output_tokens,created_at,updated_at FROM as_experiment WHERE id=?",
            (UUID(manifest["exp_id"]).hex,)).fetchone()
    success = [v for v in replied.values() if 200 <= v["status"] < 300]
    usage = [r["usage"] for r in success if r.get("usage") is not None]
    measured = (sum(u["prompt_tokens"] for u in usage), sum(u["completion_tokens"] for u in usage))
    if len(usage) != len(success) or measured != (in_tokens, out_tokens):
        raise ValueError(f"Native token counters and provider replies disagree: {measured}, {(in_tokens, out_tokens)}")
    tape = json.loads((folder / "day4_model_replies.json").read_bytes())
    return dict(group=folder.name, http_sends=len(sent), http_answered=len(replied), http_success=len(success),
                http_statuses=dict(Counter(str(r["status"]) for r in replied.values())),
                sdk_retries=sum(r["sdk_retry"] > 0 for r in sent.values()), without_response=len(sent)-len(replied),
                prompt_tokens=in_tokens, completion_tokens=out_tokens, total_tokens=in_tokens+out_tokens,
                wall_minutes=round((datetime.fromisoformat(end)-datetime.fromisoformat(start)).total_seconds()/60, 2),
                native_transport=tape)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ("run_dir", "database", "output"):
        cli.add_argument(name, type=Path)
    args = cli.parse_args()
    result = audit(args.run_dir, args.database)
    with args.output.open("x") as stream:
        stream.write(json.dumps(result, indent=2)+"\n")
    print(json.dumps(result, indent=2))

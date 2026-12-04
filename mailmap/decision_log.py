"""Append-only JSONL log with one line per decision."""

import json
from datetime import UTC, datetime
from pathlib import Path


def append_decision(
    path: Path, *, mode, folder, uid, message_id, from_addr, subject, stage, target, score, action
) -> None:
    line = {
        "ts": datetime.now(UTC).isoformat(),
        "mode": mode,
        "folder": folder,
        "uid": uid,
        "message_id": message_id,
        "from": from_addr,
        "subject": subject,
        "stage": stage,
        "target": target,
        "score": score,
        "action": action,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(line) + "\n")

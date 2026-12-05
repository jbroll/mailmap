"""`mailmap sample`: draw a stratified random sample of messages to label by hand."""

from __future__ import annotations

import csv
import random
from pathlib import Path

from ..config import Config
from ..content import clean_email_content
from ..headers import parse_headers
from ..imap_client import ImapClient

COLUMNS = ["message_id", "folder", "date", "from", "to", "list_id", "subject", "snippet", "label",
           "reason"]


def strata_sizes(counts: dict[str, int], total: int) -> dict[str, int]:
    everything = sum(counts.values())
    if not everything:
        return dict.fromkeys(counts, 0)
    return {f: min(c, max(5, round(total * c / everything))) for f, c in counts.items()}


def sample_cmd(config: Config, total: int, out: Path, seed: int | None = None) -> int:
    rng = random.Random(seed)
    client = ImapClient(config.imap)
    client.connect()
    try:
        existing = set(client.list_folders())
        wanted = ["INBOX", *config.refile_map, "Junk"]
        uids = {f: client.fetch_uids(f) for f in dict.fromkeys(wanted) if f in existing}
        sizes = strata_sizes({f: len(u) for f, u in uids.items()}, total)
        rows = []
        for folder, folder_uids in uids.items():
            for uid in rng.sample(folder_uids, sizes[folder]):
                message = client.fetch_email(uid, folder)
                raw = client.fetch_header_bytes(folder, uid)
                if not message or not raw:
                    continue
                rows.append({
                    "message_id": message["message_id"], "folder": folder,
                    "date": message.get("date", ""), "from": message.get("from", ""),
                    "to": message.get("to", ""), "list_id": parse_headers(raw).list_id,
                    "subject": message.get("subject", ""),
                    "snippet": clean_email_content(message.get("body") or "")[:200],
                    "label": "", "reason": "",
                })
    finally:
        client.disconnect()
    with open(out, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    return len(rows)

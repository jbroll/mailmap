"""`mailmap label`: a strong model fills the empty labels of a key CSV."""

from __future__ import annotations

import csv
import os
from pathlib import Path

from ..config import Config
from ..content import clean_email_content
from ..database import Database
from ..headers import parse_headers
from ..imap_client import ImapClient
from ..llm import load_prompt
from ..pipeline import KEEP, build_context
from ..providers import INBOX_DESCRIPTION, ModelError, normalize_choice, provider_from_spec
from ..rules import RulesError
from .evaluate import JUNK
from .refile import _exit

BODY_LIMIT = 3000
JUNK_DESCRIPTION = "spam, phishing or scams"


def _schema(names: list[str]) -> dict[str, object]:
    return {
        "type": "object",
        "properties": {
            "label": {"type": "string", "enum": names},
            "reason": {"type": "string"},
        },
        "required": ["label", "reason"],
        "additionalProperties": False,
    }


def _write(path: Path, fields: list[str], rows: list[dict[str, str]]) -> None:
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fields, restval="", extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    os.replace(tmp, path)


async def label_cmd(
    config: Config, db: Database, key: Path, model: str = "anthropic:claude-opus-5-5"
) -> dict[str, int]:
    try:
        provider = provider_from_spec(model, config)
        ctx = build_context(config, db)
    except (RulesError, ValueError) as e:
        raise _exit(str(e)) from e

    with open(key, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        fields = list(reader.fieldnames or [])
        rows = list(reader)
    if "reason" not in fields:
        fields.insert(fields.index("label") + 1, "reason")
    choices = {**ctx.tree.descriptions, "INBOX": INBOX_DESCRIPTION, JUNK: JUNK_DESCRIPTION}
    choices_text = "\n".join(f"- {name}: {desc}" for name, desc in choices.items())
    schema = _schema(list(choices))

    counts = {"labeled": 0, "skipped": 0, "missing": 0, "failed": 0}
    client = ImapClient(config.imap)
    client.connect()
    try:
        folders = client.list_folders()
        for row in rows:
            if row["label"].strip():
                counts["skipped"] += 1
                continue
            found = client.find_message(row["message_id"], folders)
            message = client.fetch_email(*reversed(found)) if found else None
            raw = client.fetch_header_bytes(*found) if found else None
            if not message or not raw:
                counts["missing"] += 1
                continue
            h = parse_headers(raw)
            prompt = load_prompt("label_v1").format(
                choices_text=choices_text,
                from_addr=h.from_addr,
                to=", ".join(h.to),
                cc=", ".join(h.cc),
                date=h.date or "",
                list_id=h.list_id,
                subject=message.get("subject", ""),
                correspondent="yes" if h.from_addr in ctx.correspondents else "no",
                body=clean_email_content(message.get("body") or "", max_length=BODY_LIMIT),
            )
            try:
                data = await provider.ask(prompt, schema, effort="medium", max_tokens=4096)
            except ModelError:
                counts["failed"] += 1
                continue
            data = data if isinstance(data, dict) else {}
            value = str(data.get("label", ""))
            label = normalize_choice(value, {*ctx.tree.leaves, KEEP, JUNK})
            if label:
                row["label"], row["reason"] = label, str(data.get("reason", ""))
                counts["labeled"] += 1
            else:
                row["reason"] = f"invalid label: {value}"
                counts["failed"] += 1
            _write(key, fields, rows)
    finally:
        client.disconnect()
    return counts

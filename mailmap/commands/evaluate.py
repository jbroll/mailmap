"""`mailmap eval`: score each decision stage and the pipeline against a labeled key."""

from __future__ import annotations

import csv
import sys
from contextlib import suppress
from dataclasses import replace
from pathlib import Path

from ..config import Config
from ..database import Database
from ..headers import parse_headers
from ..imap_client import ImapClient
from ..pipeline import KEEP, build_context, decide
from ..providers import ModelError, build_input
from ..rules import RulesError
from .refile import _exit

STAGES = ["rule", "correspondent", "model", "pipeline"]
JUNK = "Junk"


async def _score_row(
    ctx, h, subject: str, body: str, errors: list[str]
) -> dict[str, str | None]:
    answers: dict[str, str | None] = dict.fromkeys(STAGES)
    answers["rule"] = ctx.rules.match(h)
    if h.from_addr in ctx.correspondents and h.from_addr not in ctx.aliases:
        answers["correspondent"] = KEEP
    try:
        result = await ctx.provider.classify(build_input(h, subject, body), ctx.tree.descriptions)
        filed = result.predicted_folder in ctx.tree.leaves and result.confidence >= ctx.min_confidence
        answers["model"] = result.predicted_folder if filed else KEEP
    except ModelError as e:
        errors.append(str(e))
    with suppress(ModelError):
        answers["pipeline"] = (await decide(h, subject, body, ctx, mode="daemon")).target
    return answers


def _fraction(num: int, den: int) -> str:
    return f"{num / den:.2f}" if den else "-"


def _table(scored: list[tuple[str, dict[str, str | None]]]) -> str:
    lines = ["| stage | label | rows | coverage | accuracy |", "|---|---|---|---|---|"]
    labels = sorted({label for label, _ in scored})
    for stage in STAGES:
        for name, subset in [("all", scored)] + [
            (lb, [r for r in scored if r[0] == lb]) for lb in labels
        ]:
            answered = [(lb, a[stage]) for lb, a in subset if a[stage] is not None]
            right = sum(1 for lb, ans in answered if lb == ans)
            lines.append(
                f"| {stage} | {name} | {len(subset)} | {_fraction(len(answered), len(subset))} "
                f"| {_fraction(right, len(answered))} |"
            )
    return "\n".join(lines)


async def eval_cmd(config: Config, db: Database, key: Path, provider: str | None = None) -> None:
    if provider:
        config = replace(config, model=replace(config.model, provider=provider))
    try:
        ctx = build_context(config, db)
    except (RulesError, ValueError) as e:
        raise _exit(str(e)) from e

    with open(key, newline="", encoding="utf-8") as f:
        labeled = [r for r in csv.DictReader(f) if r["label"].strip()]
    valid = ctx.tree.leaves | {KEEP, JUNK}
    invalid = [r for r in labeled if r["label"].strip() not in valid]
    rows = [r for r in labeled if r["label"].strip() in valid]
    for r in rows:
        db.upsert_label(r["message_id"], r["label"].strip())

    scored: list[tuple[str, dict[str, str | None]]] = []
    missing: list[str] = []
    junk_filed = 0
    model_errors: list[str] = []
    client = ImapClient(config.imap)
    client.connect()
    try:
        folders = client.list_folders()
        for r in rows:
            found = client.find_message(r["message_id"], folders)
            message = client.fetch_email(*reversed(found)) if found else None
            raw = client.fetch_header_bytes(*found) if found else None
            if not message or not raw:
                missing.append(r["message_id"])
                continue
            answers = await _score_row(
                ctx, parse_headers(raw), message.get("subject", ""), message.get("body", ""),
                model_errors,
            )
            label = r["label"].strip()
            if label == JUNK:
                junk_filed += answers["pipeline"] not in (None, KEEP)
            else:
                scored.append((label, answers))
    finally:
        client.disconnect()

    print(_table(scored))
    print(f"\nJunk rows the pipeline would file: {junk_filed}")
    if model_errors:
        print(f"Model errors: {len(model_errors)} (first: {model_errors[0]})")
    if invalid:
        print("Invalid labels (skipped): " + ", ".join(
            f"{r['message_id']} ({r['label'].strip()})" for r in invalid))
    if missing:
        print("Missing messages (skipped): " + ", ".join(missing))
    sys.stdout.flush()

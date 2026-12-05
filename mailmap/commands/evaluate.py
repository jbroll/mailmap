"""`mailmap eval`: score each decision stage and the pipeline against a labeled key."""

from __future__ import annotations

import csv
import sys
import time
from contextlib import suppress
from dataclasses import replace
from pathlib import Path

from ..config import Config
from ..database import Database
from ..headers import parse_headers
from ..imap_client import ImapClient
from ..pipeline import KEEP, build_context, decide
from ..providers import ModelError, build_input, provider_from_spec
from ..rules import RulesError
from .refile import _exit

STAGES = ["rule", "correspondent", "model", "pipeline"]
JUNK = "Junk"


class _Replay:
    def __init__(self, result=None, error: ModelError | None = None):
        self.result, self.error = result, error

    async def classify(self, inp, descriptions):
        if self.error:
            raise self.error
        return self.result


async def _score_row(
    ctx, h, subject: str, body: str, errors: list[str], durations: list[float]
) -> dict[str, str | None]:
    answers: dict[str, str | None] = dict.fromkeys(STAGES)
    answers["rule"] = ctx.rules.match(h)
    if h.from_addr in ctx.correspondents and h.from_addr not in ctx.aliases:
        answers["correspondent"] = KEEP
    start = time.perf_counter()
    replay = _Replay()
    try:
        result = replay.result = await ctx.provider.classify(build_input(h, subject, body), ctx.tree.descriptions)
        durations.append(time.perf_counter() - start)
        filed = result.predicted_folder in ctx.tree.leaves and result.confidence >= ctx.min_confidence
        answers["model"] = result.predicted_folder if filed else KEEP
    except ModelError as e:
        durations.append(time.perf_counter() - start)
        errors.append(str(e))
        replay.error = e
    with suppress(ModelError):
        answers["pipeline"] = (
            await decide(h, subject, body, replace(ctx, provider=replay), mode="daemon")
        ).target
    return answers


def _agrees(label: str, answer: str | None) -> bool:
    # The daemon leaves a person's mail in INBOX; refile files it to a .People leaf later.
    return answer == label or (answer == KEEP and label.endswith(".People"))


def _fraction(num: int, den: int) -> str:
    return f"{num / den:.2f}" if den else "-"


def _cov_acc(subset: list[tuple[str, dict[str, str | None]]], stage: str) -> tuple[str, str]:
    answered = [(lb, a[stage]) for lb, a in subset if a[stage] is not None]
    right = sum(1 for lb, ans in answered if _agrees(lb, ans))
    return _fraction(len(answered), len(subset)), _fraction(right, len(answered))


def _table(scored: list[tuple[str, dict[str, str | None]]]) -> str:
    lines = ["| stage | label | rows | coverage | accuracy |", "|---|---|---|---|---|"]
    labels = sorted({label for label, _ in scored})
    for stage in STAGES:
        for name, subset in [("all", scored)] + [
            (lb, [r for r in scored if r[0] == lb]) for lb in labels
        ]:
            coverage, accuracy = _cov_acc(subset, stage)
            lines.append(f"| {stage} | {name} | {len(subset)} | {coverage} | {accuracy} |")
    return "\n".join(lines)


async def eval_cmd(
    config: Config,
    db: Database,
    key: Path,
    models: list[str] | None = None,
    disagreements: Path | None = None,
) -> None:
    try:
        ctx = build_context(config, db)
        providers = (
            {spec: provider_from_spec(spec, config) for spec in models}
            if models else {config.model.provider: ctx.provider}
        )
    except (RulesError, ValueError) as e:
        raise _exit(str(e)) from e

    with open(key, newline="", encoding="utf-8") as f:
        all_rows = list(csv.DictReader(f))
    labeled = [r for r in all_rows if r["label"].strip()]
    unlabeled = len(all_rows) - len(labeled)
    valid = ctx.tree.leaves | {KEEP, JUNK}
    invalid = [r for r in labeled if r["label"].strip() not in valid]
    rows = [r for r in labeled if r["label"].strip() in valid]
    for r in rows:
        db.upsert_label(r["message_id"], r["label"].strip())

    fetched = []
    missing: list[str] = []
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
            fetched.append((r, parse_headers(raw), message.get("subject", ""),
                            message.get("body", "")))
    finally:
        client.disconnect()

    summary = ["| model | rows | model coverage | model accuracy | pipeline accuracy | sec/msg | errors |",
               "|---|---|---|---|---|---|---|"]
    answers_by_spec: dict[str, list[str | None]] = {}
    for spec, provider in providers.items():
        model_ctx = replace(ctx, provider=provider)
        scored: list[tuple[str, dict[str, str | None]]] = []
        junk_filed = 0
        model_errors: list[str] = []
        model_answers: list[str | None] = []
        durations: list[float] = []
        for r, h, subject, body in fetched:
            answers = await _score_row(model_ctx, h, subject, body, model_errors, durations)
            label = r["label"].strip()
            if label == JUNK:
                junk_filed += answers["pipeline"] not in (None, KEEP)
            else:
                scored.append((label, answers))
            model_answers.append(answers["model"])
        answers_by_spec[spec] = model_answers

        print(f"## {spec}\n")
        print(_table(scored))
        print(f"\nJunk rows the pipeline would file: {junk_filed}")
        if model_errors:
            print(f"Model errors: {len(model_errors)} (first: {model_errors[0]})")
        print()
        coverage, accuracy = _cov_acc(scored, "model")
        sec = f"{sum(durations) / len(durations):.2f}" if durations else "-"
        summary.append(f"| {spec} | {len(scored)} | {coverage} | {accuracy} "
                       f"| {_cov_acc(scored, 'pipeline')[1]} | {sec} | {len(model_errors)} |")

    print("## Summary\n")
    print("\n".join(summary))
    if unlabeled:
        print(f"Unlabeled rows (skipped): {unlabeled}")
    if invalid:
        print("Invalid labels (skipped): " + ", ".join(
            f"{r['message_id']} ({r['label'].strip()})" for r in invalid))
    if missing:
        print("Missing messages (skipped): " + ", ".join(missing))
    if disagreements:
        _write_disagreements(disagreements, fetched, answers_by_spec)
    sys.stdout.flush()


def _write_disagreements(path: Path, fetched, answers_by_spec: dict[str, list[str | None]]) -> None:
    key_rows = [r for r, *_ in fetched]
    columns = ["message_id", "folder", "from", "subject", "label", "reason", *answers_by_spec]
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, columns)
        writer.writeheader()
        for i, r in enumerate(key_rows):
            answers = {spec: a[i] for spec, a in answers_by_spec.items()}
            label = r["label"].strip()
            if any(a is not None and not _agrees(label, a) for a in answers.values()):
                writer.writerow({
                    **{c: r.get(c, "") for c in columns[:6]},
                    "label": label,
                    **{spec: a or "" for spec, a in answers.items()},
                })

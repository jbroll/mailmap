"""`mailmap refile`: move mail out of a retired flat folder through the decision pipeline."""

from __future__ import annotations

import asyncio
import logging
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

from ..config import Config
from ..database import Database, Email
from ..decision_log import append_decision
from ..folders import ensure_folder_path, server_delimiter
from ..headers import parse_headers
from ..imap_client import ImapClient
from ..pipeline import KEEP, Decision, build_context, decide
from ..providers import ModelError
from ..rules import RulesError

logger = logging.getLogger("mailmap")

MOVE_ATTEMPTS = 3
MOVE_RETRY_DELAY = 5


def _exit(message: str) -> SystemExit:
    print(message, file=sys.stderr)
    return SystemExit(1)


async def refile_folder(
    config: Config,
    db: Database,
    folder: str,
    *,
    dry_run: bool,
    limit: int | None,
    rate_limit: float = 1.0,
) -> dict[str, int]:
    try:
        ctx = build_context(config, db)
    except (RulesError, ValueError) as e:
        raise _exit(str(e)) from e
    for old, target in config.refile_map.items():
        if target != "classify" and target not in ctx.tree.leaves:
            raise _exit(f"refile.map: '{old}' maps to '{target}', which is not a leaf or 'classify'")
    if folder not in config.refile_map:
        raise _exit(f"Folder '{folder}' is not in [refile.map]")

    client = ImapClient(config.imap)
    client.connect()
    counts: Counter[str] = Counter()
    try:
        if folder not in client.list_folders():
            raise _exit(f"Folder '{folder}' does not exist on the server")
        delim = server_delimiter(client)

        def reconnect() -> ImapClient:
            client.disconnect()
            client.connect()
            return client

        def record(uid: int, message: dict, d: Decision, action: str) -> None:
            counts[action] += 1
            append_decision(
                Path(config.sorting.log_file),
                mode="refile", folder=folder, uid=uid, message_id=message["message_id"],
                from_addr=message.get("from", ""), subject=message.get("subject", ""),
                stage=d.stage, target=d.target, score=d.score, action=action,
            )

        async def move(uid: int, target: str) -> bool:
            for attempt in range(MOVE_ATTEMPTS):
                try:
                    client.move_email(uid, folder, ensure_folder_path(client, target, delim))
                    return True
                except Exception as e:
                    logger.warning(f"Move failed (attempt {attempt + 1}/{MOVE_ATTEMPTS}): {e}")
                    if attempt < MOVE_ATTEMPTS - 1:
                        await asyncio.sleep(MOVE_RETRY_DELAY)
                        reconnect()
            return False

        moved_any = False
        for uid in client.fetch_uids(folder, limit=limit):
            message = client.fetch_email(uid, folder)
            if not message:
                continue
            mid = message["message_id"]
            db.insert_email(Email(
                message_id=mid, folder_id=folder, subject=message.get("subject", ""),
                from_addr=message.get("from", ""), mbox_path="", processed_at=datetime.now(),
            ))

            try:
                try:
                    raw = client.fetch_header_bytes(folder, uid)
                except Exception as e:
                    logger.warning(f"Header fetch failed, reconnecting: {e}")
                    raw = reconnect().fetch_header_bytes(folder, uid)
                if not raw:
                    raise OSError("empty header fetch")
            except Exception as e:
                logger.error(f"Header fetch failed for {mid}: {e}")
                db.set_decision(mid, None, None, "auth")
                record(uid, message, Decision("auth", KEEP), "failed")
                continue

            try:
                d = await decide(
                    parse_headers(raw), message.get("subject", ""), message.get("body", ""),
                    ctx, mode="refile", source_folder=folder,
                )
            except ModelError as e:
                logger.error(f"Model call failed for {mid}: {e}")
                db.set_decision(mid, None, None, "model")
                record(uid, message, Decision("model", KEEP), "failed")
                continue

            db.set_decision(mid, d.target, d.score, d.stage)
            if d.is_keep:
                record(uid, message, d, "kept")
            elif dry_run:
                record(uid, message, d, "logged")
            else:
                if moved_any:
                    await asyncio.sleep(rate_limit)
                if not await move(uid, d.target):
                    record(uid, message, d, "failed")
                    continue
                moved_any = True
                db.mark_as_transferred(mid)
                record(uid, message, d, "moved")
    finally:
        client.disconnect()
    return dict(counts)

"""Daemon mode - IMAP listener and email processor."""

from __future__ import annotations

import asyncio
import logging
import sys
from datetime import datetime
from pathlib import Path

from ..config import Config
from ..correspondents import scan_sent
from ..database import Database, Email
from ..decision_log import append_decision
from ..folders import ensure_folder_path, server_delimiter
from ..headers import parse_headers
from ..imap_client import ImapClient, ImapListener
from ..pipeline import KEEP, Context, Decision, build_context, decide
from ..providers import ModelError
from ..rules import RulesError

logger = logging.getLogger("mailmap")


class EmailProcessor:
    """Process incoming emails through the decision pipeline."""

    MAX_MOVE_RETRIES = 3
    RETRY_DELAY = 5  # seconds

    def __init__(
        self,
        config: Config,
        db: Database,
        *,
        move: bool = False,
        dry_run: bool = False,
        ctx: Context | None = None,
    ):
        self.config = config
        self.db = db
        self.move = move
        self.dry_run = dry_run
        self.ctx = ctx
        self._queue: asyncio.Queue[dict] = asyncio.Queue()
        self._client: ImapClient | None = None

    def _get_client(self) -> ImapClient:
        """Get or create IMAP connection for moves."""
        if self._client is None:
            self._client = ImapClient(self.config.imap)
            self._client.connect()
        return self._client

    def _reconnect_client(self) -> ImapClient:
        """Force reconnection to IMAP server."""
        if self._client is not None:
            self._client.disconnect()
            self._client = None
        return self._get_client()

    async def _move_to_folder(self, message: dict, category: str) -> bool:
        """Move an email to the category's folder with retry on failure."""
        last_error = None

        for attempt in range(self.MAX_MOVE_RETRIES):
            try:
                client = self._get_client()
                folder = ensure_folder_path(client, category, server_delimiter(client))
                client.move_email(message["uid"], message["folder"], folder)
                logger.info(f"Moved to '{folder}'")
                return True
            except Exception as e:
                last_error = e
                logger.warning(f"Move failed (attempt {attempt + 1}/{self.MAX_MOVE_RETRIES}): {e}")
                if attempt < self.MAX_MOVE_RETRIES - 1:
                    logger.info(f"Reconnecting and retrying in {self.RETRY_DELAY}s...")
                    await asyncio.sleep(self.RETRY_DELAY)
                    self._reconnect_client()

        logger.error(f"Failed to move message after {self.MAX_MOVE_RETRIES} attempts: {last_error}")
        return False

    def enqueue(self, message: dict) -> None:
        """Add a message to the processing queue."""
        self._queue.put_nowait(message)

    async def process_loop(self) -> None:
        """Main processing loop for incoming emails."""
        while True:
            message = await self._queue.get()
            try:
                await self._process_email(message)
            except Exception as e:
                logger.error(f"Error processing email {message['message_id']}: {e}")
            finally:
                self._queue.task_done()

    def _log(self, message: dict, d: Decision, action: str) -> None:
        append_decision(
            Path(self.config.sorting.log_file),
            mode="daemon", folder=message["folder"], uid=message["uid"],
            message_id=message["message_id"], from_addr=message.get("from", ""),
            subject=message.get("subject", ""), stage=d.stage, target=d.target,
            score=d.score, action=action,
        )

    async def _process_email(self, message: dict) -> None:
        """Decide, record and (when enabled) move a single email."""
        if self.ctx is None:
            self.ctx = build_context(self.config, self.db)
        subject = message.get("subject", "")
        logger.info(f"Processing email: {subject[:50]}...")

        self.db.insert_email(
            Email(
                message_id=message["message_id"],
                folder_id=message["folder"],
                subject=subject,
                from_addr=message.get("from", ""),
                mbox_path="",
                processed_at=datetime.now(),
            )
        )

        try:
            try:
                raw = self._get_client().fetch_header_bytes(message["folder"], message["uid"])
            except Exception as e:
                logger.warning(f"Header fetch failed, reconnecting: {e}")
                raw = self._reconnect_client().fetch_header_bytes(message["folder"], message["uid"])
            if not raw:
                raise OSError("empty header fetch")
        except Exception as e:
            logger.error(f"Header fetch failed for {message['message_id']}: {e}")
            self.db.set_decision(message["message_id"], None, None, "auth")
            self._log(message, Decision("auth", KEEP), "failed")
            return

        try:
            d = await decide(
                parse_headers(raw), subject, message.get("body", ""), self.ctx,
                mode="daemon", source_folder=message["folder"],
            )
        except ModelError as e:
            logger.error(f"Model call failed for {message['message_id']}: {e}")
            self.db.set_decision(message["message_id"], None, None, "model")
            self._log(message, Decision("model", KEEP), "failed")
            return

        self.db.set_decision(message["message_id"], d.target, d.score, d.stage)
        logger.info(f"Decided '{d.target}' at stage {d.stage}")

        if d.is_keep:
            action = "kept"
        elif self.move and not self.dry_run and self.ctx.tree.is_enabled(
            d.target, self.config.sorting.enabled
        ):
            if await self._move_to_folder(message, d.target):
                self.db.mark_as_transferred(message["message_id"])
                action = "moved"
            else:
                action = "failed"
        else:
            action = "logged"
        self._log(message, d, action)


async def run_listener(
    config: Config, db: Database, ctx: Context, *, move: bool = False, dry_run: bool = False
) -> None:
    """Run the IMAP listener and email processor."""
    processor = EmailProcessor(config, db, move=move, dry_run=dry_run, ctx=ctx)
    loop = asyncio.get_event_loop()

    processor_task = asyncio.create_task(processor.process_loop())

    listener = ImapListener(config.imap)

    def on_new_email(message: dict) -> None:
        """Callback from IMAP thread - must use thread-safe scheduling."""
        logger.info(f"New email in {message['folder']}: {message.get('subject', '')[:50]}...")
        # Schedule enqueue on the event loop (called from thread)
        loop.call_soon_threadsafe(processor.enqueue, message)

    try:
        await listener.start(on_new_email)
    finally:
        listener.stop()
        processor_task.cancel()


async def process_existing_emails(
    config: Config, db: Database, ctx: Context, *, move: bool = False, dry_run: bool = False
) -> int:
    """Process existing unclassified emails in monitored folders.

    Returns the number of emails processed.
    """
    client = ImapClient(config.imap)
    processor = EmailProcessor(config, db, move=move, dry_run=dry_run, ctx=ctx)
    processed = 0

    try:
        client.connect()
        logger.info("Checking for existing unclassified emails...")

        for folder in config.imap.idle_folders:
            uids = client.fetch_uids(folder, limit=100)
            logger.info(f"Found {len(uids)} recent emails in {folder}")

            for uid in uids:
                msg = client.fetch_email(uid, folder)
                if msg:
                    # Check if already classified
                    existing = db.get_email(msg["message_id"])
                    if existing and existing.classification:
                        continue  # Already classified

                    # Process directly (not queued)
                    try:
                        await processor._process_email(msg)
                        processed += 1
                    except Exception as e:
                        logger.error(f"Error processing {msg['message_id']}: {e}")

        logger.info(f"Processed {processed} existing emails")
    finally:
        client.disconnect()

    return processed


async def refresh_correspondents(config: Config, db: Database, ctx: Context) -> None:
    """Scan the Sent folder now and every correspondent_refresh_hours."""
    while True:
        client = ImapClient(config.imap)
        try:
            client.connect()
            scan_sent(client, db, config.sorting.sent_folder, ctx.aliases)
            ctx.correspondents |= db.get_correspondents()
        except Exception as e:
            logger.error(f"Correspondent scan failed: {e}")
        finally:
            client.disconnect()
        await asyncio.sleep(config.sorting.correspondent_refresh_hours * 3600)


async def run_daemon(
    config: Config,
    db: Database,
    *,
    process_existing: bool = False,
    move: bool = False,
    dry_run: bool = False,
) -> None:
    """Run the full mailmap daemon."""
    from ..websocket_server import run_websocket_server

    db.connect()
    db.init_schema()

    try:
        try:
            ctx = build_context(config, db)
        except (RulesError, ValueError) as e:
            print(e, file=sys.stderr)
            raise SystemExit(1) from e

        if process_existing:
            await process_existing_emails(config, db, ctx, move=move, dry_run=dry_run)

        tasks = []

        logger.info("Starting email listener...")
        tasks.append(run_listener(config, db, ctx, move=move, dry_run=dry_run))
        tasks.append(refresh_correspondents(config, db, ctx))

        if config.websocket.enabled:
            logger.info("Starting WebSocket server...")
            tasks.append(run_websocket_server(config.websocket, db, config.database.categories_file))

        await asyncio.gather(*tasks)
    finally:
        db.close()

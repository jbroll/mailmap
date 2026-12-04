"""Collect the addresses John has written to from the Sent folder."""

from datetime import UTC, datetime

from .database import Database
from .headers import parse_headers
from .imap_client import ImapClient


def scan_sent(client: ImapClient, db: Database, sent_folder: str, aliases: set[str]) -> int:
    aliases = {a.lower() for a in aliases}
    count = 0
    for uid in client.fetch_uids(sent_folder):
        raw = client.fetch_header_bytes(sent_folder, uid)
        if not raw:
            continue
        h = parse_headers(raw)
        if h.from_addr not in aliases:
            continue
        for addr in {*h.to, *h.cc, *h.bcc} - aliases:
            db.upsert_correspondent(addr, h.date or datetime.now(UTC))
            count += 1
    return count

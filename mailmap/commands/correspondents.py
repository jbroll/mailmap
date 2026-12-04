"""`mailmap correspondents`: refresh the correspondents table from Sent."""

from ..config import Config
from ..correspondents import scan_sent
from ..database import Database
from ..imap_client import ImapClient


def correspondents_cmd(config: Config, db: Database) -> None:
    client = ImapClient(config.imap)
    client.connect()
    try:
        with db:
            n = scan_sent(client, db, config.sorting.sent_folder, set(config.sorting.aliases))
    finally:
        client.disconnect()
    print(f"Upserted {n} correspondent addresses from {config.sorting.sent_folder}")

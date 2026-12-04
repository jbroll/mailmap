from unittest.mock import patch

from mailmap.cli import build_parser
from mailmap.commands import correspondents_cmd
from mailmap.config import (
    Config,
    DatabaseConfig,
    ImapConfig,
    OllamaConfig,
    SortingConfig,
    ThunderbirdConfig,
)
from mailmap.correspondents import scan_sent
from mailmap.database import Database

SENT = {
    1: (
        b"From: John <John@RKRoll.com>\r\nTo: a@x.com, john@rkroll.com\r\n"
        b"Cc: b@y.com\r\nBcc: c@z.com\r\nDate: Mon, 1 Dec 2026 10:00:00 +0000\r\n\r\n"
    ),
    2: b"From: someone@else.com\r\nTo: d@w.com\r\n\r\n",
}


class FakeClient:
    def fetch_uids(self, folder):
        assert folder == "Sent"
        return list(SENT)

    def fetch_header_bytes(self, folder, uid):
        return SENT[uid]

    def connect(self):
        pass

    def disconnect(self):
        pass


def test_correspondents_command_scans_sent_and_prints_count(tmp_path, capsys):
    config = Config(
        imap=ImapConfig(host="h", port=993, username="u", password="p"),
        thunderbird=ThunderbirdConfig(),
        ollama=OllamaConfig(),
        database=DatabaseConfig(),
        sorting=SortingConfig(aliases=["john@rkroll.com"]),
    )
    with patch("mailmap.commands.correspondents.ImapClient", return_value=FakeClient()):
        correspondents_cmd(config, Database(tmp_path / "m.db"))
    assert "3" in capsys.readouterr().out
    assert build_parser().parse_args(["correspondents"]).command == "correspondents"


def test_scan_sent_only_from_aliases_collects_to_cc_bcc(tmp_path):
    with Database(tmp_path / "m.db") as db:
        n = scan_sent(FakeClient(), db, "Sent", {"John@rkroll.com"})
        assert n == 3
        assert db.get_correspondents() == {"a@x.com", "b@y.com", "c@z.com"}

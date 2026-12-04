import json
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from mailmap.commands.daemon import EmailProcessor, run_daemon
from mailmap.config import Config, DatabaseConfig, ImapConfig, ModelConfig, SortingConfig
from mailmap.database import Database
from mailmap.pipeline import Context, build_context
from mailmap.rules import RuleSet
from mailmap.tree import Tree
from tests.test_pipeline import FakeProvider

RAW = (
    b"From: News <news@example.com>\r\nTo: john@rkroll.com\r\n"
    b"Authentication-Results: mx; dmarc=pass; spf=pass\r\nDate: Thu, 04 Dec 2026 10:00:00 +0000\r\n\r\n"
)
MSG = {
    "message_id": "<m1@x>", "uid": 7, "folder": "INBOX", "subject": "Sale",
    "from": "news@example.com", "to": "john@rkroll.com", "date": "", "body": "b",
}


@pytest.fixture
def db(temp_dir):
    d = Database(temp_dir / "t.db")
    d.connect()
    d.init_schema()
    yield d
    d.close()


def make(db, temp_dir, *, enabled, move=True, dry_run=False, provider=None, delim="."):
    config = Config(
        imap=ImapConfig(host="h", username="u", password="p"),
        database=DatabaseConfig(categories_file=str(temp_dir / "categories.txt")),
        sorting=SortingConfig(enabled=enabled, log_file=str(temp_dir / "logs" / "d.jsonl")),
    )
    ctx = Context(
        tree=Tree({"Bulk.Events": "events", "Bulk.Promotions": "promos", "ECCG.People": "p"}),
        rules=RuleSet([]), correspondents=set(), aliases=set(), refile_map={},
        keep_days=30, min_confidence=0.5, provider=provider or FakeProvider("Bulk.Events"),
    )
    proc = EmailProcessor(config, db, move=move, dry_run=dry_run, ctx=ctx)
    client = MagicMock()
    client.fetch_header_bytes.return_value = RAW
    client.raw.list_folders.return_value = [((), delim.encode(), "")]
    client.folder_exists.return_value = True
    proc._client = client
    return proc, client, config


def log_lines(config):
    return [json.loads(x) for x in open(config.sorting.log_file).read().splitlines()]


async def test_dry_run_overrides_move(db, temp_dir):
    proc, client, config = make(db, temp_dir, enabled=["Bulk"], dry_run=True)
    await proc._process_email(MSG)
    client.move_email.assert_not_called()
    assert log_lines(config)[0]["action"] == "logged"


async def test_not_enabled_logged(db, temp_dir):
    proc, client, config = make(db, temp_dir, enabled=["ECCG"])
    await proc._process_email(MSG)
    client.move_email.assert_not_called()
    line = log_lines(config)[0]
    assert (line["action"], line["target"], line["stage"]) == ("logged", "Bulk.Events", "model")
    assert db.get_email("<m1@x>").classification == "Bulk.Events"


async def test_area_enabled_moves(db, temp_dir):
    proc, client, config = make(db, temp_dir, enabled=["Bulk"])
    await proc._process_email(MSG)
    client.move_email.assert_called_once_with(7, "INBOX", "Bulk.Events")
    email = db.get_email("<m1@x>")
    stage = db.conn.execute("SELECT stage FROM emails").fetchone()["stage"]
    assert stage == "model" and email.transferred_at is not None
    assert log_lines(config)[0]["action"] == "moved"


async def test_keep_logged_as_kept(db, temp_dir):
    proc, client, config = make(db, temp_dir, enabled=["Bulk"], provider=FakeProvider(confidence=0.1))
    await proc._process_email(MSG)
    client.move_email.assert_not_called()
    assert log_lines(config)[0]["action"] == "kept"
    assert db.get_email("<m1@x>").classification == "INBOX"


async def test_model_error_leaves_classification_null_and_logs_failed(db, temp_dir):
    proc, client, config = make(db, temp_dir, enabled=["Bulk"], provider=FakeProvider(error=True))
    await proc._process_email(MSG)
    line = log_lines(config)[0]
    assert (line["action"], line["stage"], line["target"]) == ("failed", "model", "INBOX")
    assert db.get_email("<m1@x>").classification is None


async def test_header_fetch_failure_logs_failed_classification_null(db, temp_dir):
    proc, client, config = make(db, temp_dir, enabled=["Bulk"])
    client.fetch_header_bytes.side_effect = OSError("gone")
    with patch.object(proc, "_reconnect_client", return_value=client):
        await proc._process_email(MSG)
    line = log_lines(config)[0]
    assert (line["action"], line["stage"], line["target"]) == ("failed", "auth", "INBOX")
    assert db.get_email("<m1@x>").classification is None


async def test_move_failure_logs_failed_keeps_classification(db, temp_dir):
    proc, client, config = make(db, temp_dir, enabled=["Bulk"])
    client.move_email.side_effect = ConnectionError("x")
    with patch("asyncio.sleep", new_callable=AsyncMock), \
            patch.object(proc, "_reconnect_client", return_value=client):
        await proc._process_email(MSG)
    assert log_lines(config)[0]["action"] == "failed"
    assert db.get_email("<m1@x>").classification == "Bulk.Events"


async def test_move_retry_does_not_block_loop(db, temp_dir):
    proc, client, _ = make(db, temp_dir, enabled=["Bulk"])
    client.move_email.side_effect = [ConnectionError("x"), None]
    with patch("asyncio.sleep", new_callable=AsyncMock) as sleep, \
            patch("time.sleep") as tsleep, \
            patch.object(proc, "_reconnect_client", return_value=client):
        assert await proc._move_to_folder(MSG, "Bulk.Events") is True
    sleep.assert_awaited_once_with(proc.RETRY_DELAY)
    tsleep.assert_not_called()


async def test_daemon_makes_no_embedding_call(db, temp_dir):
    proc, _, _ = make(db, temp_dir, enabled=["Bulk"])
    with patch("mailmap.embedding.EmbeddingClient") as emb:
        await proc._process_email(MSG)
    emb.assert_not_called()


async def test_slash_delimiter_db_records_dot_name(db, temp_dir):
    proc, client, config = make(db, temp_dir, enabled=["Bulk"], delim="/")
    await proc._process_email(MSG)
    client.move_email.assert_called_once_with(7, "INBOX", "Bulk/Events")
    assert db.get_email("<m1@x>").classification == "Bulk.Events"
    assert log_lines(config)[0]["target"] == "Bulk.Events"


async def test_enabled_outside_tree_exits_1(db, temp_dir, capsys):
    (temp_dir / "categories.txt").write_text("Bulk.Events: events\n")
    config = Config(
        imap=ImapConfig(host="h", username="u", password="p"),
        database=DatabaseConfig(
            path=str(temp_dir / "x.db"), categories_file=str(temp_dir / "categories.txt")
        ),
        sorting=SortingConfig(enabled=["Nope"]),
    )
    with pytest.raises(SystemExit) as exc:
        await run_daemon(config, Database(config.database.path))
    assert exc.value.code == 1
    assert "Nope" in capsys.readouterr().err


def test_build_context(db, temp_dir):
    (temp_dir / "categories.txt").write_text(
        "Bulk.Events: events\nECCG.People: p\nPersonal.People: q\n"
    )
    config = Config(
        imap=ImapConfig(host="h", username="u", password="p"),
        database=DatabaseConfig(categories_file=str(temp_dir / "categories.txt")),
        sorting=SortingConfig(
            enabled=["Bulk"], aliases=["John@RKRoll.com"], rules_file=str(temp_dir / "none")
        ),
        model=ModelConfig(min_confidence=0.7),
    )
    db.upsert_correspondent("a@b.c", datetime.now())
    ctx = build_context(config, db)
    assert ctx.aliases == {"john@rkroll.com"}
    assert ctx.correspondents == {"a@b.c"}
    assert ctx.min_confidence == 0.7
    assert ctx.tree.leaves == {"Bulk.Events", "ECCG.People", "Personal.People"}
    assert ctx.keep_days == config.sorting.refile_keep_days


async def test_header_fetch_reconnects_once_then_decides(db, temp_dir):
    proc, client, config = make(db, temp_dir, enabled=["Bulk"])
    client.fetch_header_bytes.side_effect = OSError("stale")
    fresh = MagicMock()
    fresh.fetch_header_bytes.return_value = RAW
    fresh.raw.list_folders.return_value = [((), b".", "")]
    fresh.folder_exists.return_value = True
    with patch.object(proc, "_reconnect_client", return_value=fresh) as rc:
        await proc._process_email(MSG)
    rc.assert_called_once()
    assert log_lines(config)[0]["stage"] == "model"
    assert db.get_email("<m1@x>").classification == "Bulk.Events"


def test_build_context_requires_people_leaves(db, temp_dir):
    (temp_dir / "categories.txt").write_text("Bulk.Events: events\nECCG.People: p\n")
    config = Config(
        imap=ImapConfig(host="h", username="u", password="p"),
        database=DatabaseConfig(categories_file=str(temp_dir / "categories.txt")),
        sorting=SortingConfig(rules_file=str(temp_dir / "none")),
    )
    with pytest.raises(ValueError, match="Personal.People"):
        build_context(config, db)

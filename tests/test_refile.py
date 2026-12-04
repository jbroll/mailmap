import json
from unittest.mock import MagicMock, patch

import pytest

from mailmap.commands.refile import refile_folder
from mailmap.config import Config, DatabaseConfig, ImapConfig, SortingConfig
from mailmap.database import Database
from mailmap.pipeline import Context
from mailmap.rules import RuleSet
from mailmap.tree import Tree
from tests.test_pipeline import FakeProvider

RAW = (
    b"From: News <news@example.com>\r\nTo: john@rkroll.com\r\n"
    b"Authentication-Results: mx; dmarc=pass; spf=pass\r\nDate: Thu, 04 Dec 2026 10:00:00 +0000\r\n\r\n"
)


def msg(uid):
    return {
        "message_id": f"<m{uid}@x>", "uid": uid, "folder": "Events", "subject": "Hi",
        "from": "news@example.com", "to": "john@rkroll.com", "date": "", "body": "b",
    }


@pytest.fixture
def db(temp_dir):
    d = Database(temp_dir / "t.db")
    d.connect()
    d.init_schema()
    yield d
    d.close()


def setup(temp_dir, *, refile_map=None, uids=(1, 2, 3), provider=None):
    refile_map = {"Events": "Bulk.Events", "Mixed": "classify"} \
        if refile_map is None else refile_map
    config = Config(
        imap=ImapConfig(host="h", username="u", password="p"),
        database=DatabaseConfig(categories_file=str(temp_dir / "categories.txt")),
        sorting=SortingConfig(enabled=[], log_file=str(temp_dir / "d.jsonl")),
        refile_map=refile_map,
    )
    ctx = Context(
        tree=Tree({"Bulk.Events": "e", "Bulk.Promotions": "p", "ECCG.People": "p"}),
        rules=RuleSet([]), correspondents=set(), aliases=set(), refile_map=refile_map,
        keep_days=30, min_confidence=0.5, provider=provider or FakeProvider("Bulk.Promotions"),
    )
    client = MagicMock()
    all_uids = list(uids)
    client.fetch_uids.side_effect = lambda folder, limit=None: all_uids[-limit:] if limit else all_uids
    client.list_folders.return_value = ["INBOX", "Events", "Mixed"]
    client.fetch_email.side_effect = lambda uid, folder: msg(uid)
    client.fetch_header_bytes.return_value = RAW
    client.raw.list_folders.return_value = [((), b".", "")]
    client.folder_exists.return_value = True
    return config, ctx, client


async def run(config, ctx, client, db, folder="Events", **kw):
    kw.setdefault("dry_run", False)
    kw.setdefault("limit", None)
    kw.setdefault("rate_limit", 0)
    with patch("mailmap.commands.refile.build_context", return_value=ctx), \
         patch("mailmap.commands.refile.ImapClient", return_value=client):
        return await refile_folder(config, db, folder, **kw)


def lines(config):
    return [json.loads(x) for x in open(config.sorting.log_file).read().splitlines()]


async def test_folder_not_in_map_exits_1(db, temp_dir):
    config, ctx, client = setup(temp_dir)
    with pytest.raises(SystemExit) as e:
        await run(config, ctx, client, db, folder="Nope")
    assert e.value.code == 1
    client.move_email.assert_not_called()


async def test_folder_missing_on_server_exits_1(db, temp_dir):
    config, ctx, client = setup(temp_dir)
    client.list_folders.return_value = ["INBOX"]
    with pytest.raises(SystemExit) as e:
        await run(config, ctx, client, db)
    assert e.value.code == 1
    client.move_email.assert_not_called()


async def test_bad_map_value_exits_1(db, temp_dir, capsys):
    config, ctx, client = setup(temp_dir, refile_map={"Events": "Bulk.Nope"})
    with pytest.raises(SystemExit) as e:
        await run(config, ctx, client, db)
    assert e.value.code == 1
    assert "Bulk.Nope" in capsys.readouterr().err


async def test_dry_run_moves_nothing(db, temp_dir):
    config, ctx, client = setup(temp_dir)
    counts = await run(config, ctx, client, db, dry_run=True)
    assert counts["logged"] == 3
    client.move_email.assert_not_called()
    assert {x["mode"] for x in lines(config)} == {"refile"}


async def test_fixed_map_moves_to_leaf(db, temp_dir):
    config, ctx, client = setup(temp_dir, uids=(5,))
    counts = await run(config, ctx, client, db)
    assert counts["moved"] == 1
    client.move_email.assert_called_once_with(5, "Events", "Bulk.Events")
    assert db.get_email("<m5@x>").classification == "Bulk.Events"


async def test_keep_leaves_message(db, temp_dir):
    config, ctx, client = setup(temp_dir, uids=(5,), provider=FakeProvider("INBOX"))
    counts = await run(config, ctx, client, db, folder="Mixed")
    assert counts["kept"] == 1
    client.move_email.assert_not_called()
    assert lines(config)[0]["action"] == "kept"


async def test_enabled_list_ignored(db, temp_dir):
    config, ctx, client = setup(temp_dir, uids=(5,))
    assert config.sorting.enabled == []
    counts = await run(config, ctx, client, db)
    assert counts["moved"] == 1


async def test_rate_limit_sleeps_between_moves(db, temp_dir):
    config, ctx, client = setup(temp_dir)
    with patch("mailmap.commands.refile.asyncio.sleep") as sleep:
        await run(config, ctx, client, db, rate_limit=2.0)
    assert [c.args for c in sleep.call_args_list] == [(2.0,), (2.0,)]


async def test_limit_caps_messages(db, temp_dir):
    config, ctx, client = setup(temp_dir)
    counts = await run(config, ctx, client, db, limit=2)
    assert counts["moved"] == 2


async def test_header_failure_records_auth_failed_and_continues(db, temp_dir):
    config, ctx, client = setup(temp_dir, uids=(1, 2))
    client.fetch_header_bytes.side_effect = [OSError("x"), OSError("x"), RAW]
    counts = await run(config, ctx, client, db)
    assert counts["failed"] == 1 and counts["moved"] == 1
    assert db.get_email("<m1@x>").classification is None
    assert lines(config)[0]["stage"] == "auth"


async def test_move_retries_after_transient_error(db, temp_dir):
    config, ctx, client = setup(temp_dir, uids=(5,))
    client.move_email.side_effect = [OSError("drop"), None]
    with patch("mailmap.commands.refile.asyncio.sleep"):
        counts = await run(config, ctx, client, db)
    assert counts == {"moved": 1}
    assert client.move_email.call_count == 2
    client.connect.assert_called()


async def test_move_fails_after_three_attempts_and_continues(db, temp_dir):
    config, ctx, client = setup(temp_dir, uids=(1, 2))
    client.move_email.side_effect = [OSError("x")] * 3 + [None]
    with patch("mailmap.commands.refile.asyncio.sleep"):
        counts = await run(config, ctx, client, db)
    assert counts == {"failed": 1, "moved": 1}
    assert db.get_email("<m1@x>").classification == "Bulk.Events"
    assert [x["action"] for x in lines(config)] == ["failed", "moved"]

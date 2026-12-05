import csv
from unittest.mock import MagicMock, patch

import pytest

from mailmap.commands.evaluate import eval_cmd
from mailmap.commands.sample import COLUMNS, sample_cmd, strata_sizes
from mailmap.config import Config, DatabaseConfig, ImapConfig, SortingConfig
from mailmap.database import Database
from mailmap.imap_client import ImapClient
from mailmap.pipeline import Context
from mailmap.rules import Rule, RuleSet
from mailmap.tree import Tree
from tests.test_pipeline import FakeProvider

TREE = Tree({"Bulk.Events": "e", "Bulk.Promotions": "p"})


def raw(sender: str, list_id: str = "") -> bytes:
    extra = f"List-Id: <{list_id}>\r\n" if list_id else ""
    return (
        f"From: {sender}\r\nTo: john@rkroll.com\r\n{extra}"
        "Authentication-Results: mx; dmarc=pass; spf=pass\r\n\r\n"
    ).encode()


def test_strata_min_five():
    assert strata_sizes({"A": 1000, "B": 10}, 100)["B"] == 5


def test_strata_capped_by_count():
    assert strata_sizes({"A": 3}, 100)["A"] == 3


def test_find_message_searches_each_folder():
    client = ImapClient.__new__(ImapClient)
    raw_client = MagicMock()
    raw_client.search.side_effect = [[], [7]]
    with patch.object(ImapClient, "raw", raw_client):
        assert client.find_message("<a@x>", ["INBOX", "Old"]) == ("Old", 7)
    raw_client.search.assert_called_with(["HEADER", "Message-ID", "<a@x>"])


def test_find_message_skips_unselectable_folder():
    client = ImapClient.__new__(ImapClient)
    raw_client = MagicMock()
    raw_client.select_folder.side_effect = [Exception("noselect"), None]
    raw_client.search.return_value = [7]
    with patch.object(ImapClient, "raw", raw_client):
        assert client.find_message("<a@x>", ["Area", "Old"]) == ("Old", 7)


def test_find_message_none_when_absent():
    client = ImapClient.__new__(ImapClient)
    with patch.object(ImapClient, "raw", MagicMock(search=MagicMock(return_value=[]))):
        assert client.find_message("<a@x>", ["INBOX"]) is None


def make_config(tmp_path, refile_map=None):
    return Config(
        imap=ImapConfig(host="h", username="u", password="p"),
        database=DatabaseConfig(categories_file=str(tmp_path / "c.txt")),
        sorting=SortingConfig(enabled=[]),
        refile_map=refile_map or {"Events": "Bulk.Events"},
    )


def test_sample_csv_columns(tmp_path):
    client = MagicMock()
    client.list_folders.return_value = ["INBOX", "Events"]
    client.fetch_uids.side_effect = lambda f: [1, 2, 3]
    client.fetch_email.side_effect = lambda uid, f: {
        "message_id": f"<{f}{uid}@x>", "from": "a@b.c", "to": "t@x", "date": "d",
        "subject": "s", "body": "z" * 300,
    }
    client.fetch_header_bytes.return_value = raw("a@b.c", "lst.x")
    out = tmp_path / "key.csv"
    with patch("mailmap.commands.sample.ImapClient", return_value=client):
        assert sample_cmd(make_config(tmp_path), 10, out, seed=1) == 6
    with open(out) as f:
        rows = list(csv.reader(f))
    assert rows[0] == ["message_id", "folder", "date", "from", "to", "list_id", "subject",
                       "snippet", "label", "reason"] == COLUMNS
    assert len(rows[1][7]) == 200 and rows[1][5] == "lst.x" and rows[1][8] == ""
    assert {r[1] for r in rows[1:]} == {"INBOX", "Events"}


def test_sample_snippet_is_text(tmp_path):
    client = MagicMock()
    client.list_folders.return_value = ["INBOX"]
    client.fetch_uids.side_effect = lambda f: [1]
    client.fetch_email.side_effect = lambda uid, f: {
        "message_id": "<m@x>", "subject": "s",
        "body": '<html><head><meta http-equiv="Content-Type"></head><body><p>Pool opens Friday</p></body></html>',
    }
    client.fetch_header_bytes.return_value = raw("a@b.c")
    out = tmp_path / "key.csv"
    with patch("mailmap.commands.sample.ImapClient", return_value=client):
        sample_cmd(make_config(tmp_path), 10, out, seed=1)
    with open(out) as f:
        snippet = list(csv.DictReader(f))[0]["snippet"]
    assert "Pool opens Friday" in snippet and "<" not in snippet


@pytest.fixture
def db(tmp_path):
    d = Database(tmp_path / "t.db")
    d.connect()
    d.init_schema()
    yield d
    d.close()


def write_key(tmp_path, labels):
    path = tmp_path / "key.csv"
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, COLUMNS)
        w.writeheader()
        for mid, label in labels:
            w.writerow({"message_id": mid, "label": label})
    return path


def fake_client(senders, missing=()):
    client = MagicMock()
    client.list_folders.return_value = ["INBOX"]
    client.find_message.side_effect = lambda mid, folders: None if mid in missing else ("INBOX", mid)
    client.fetch_email.side_effect = lambda uid, folder: {"subject": "s", "body": "b"}
    client.fetch_header_bytes.side_effect = lambda folder, mid: raw(senders[mid])
    return client


def make_ctx(**kw):
    base = Context(
        tree=TREE, rules=RuleSet([Rule("from", "ev@x.org", "Bulk.Events")]),
        correspondents={"friend@x.org"}, aliases=set(), refile_map={}, keep_days=30,
        min_confidence=0.5, provider=FakeProvider("Bulk.Promotions"),
    )
    for k, v in kw.items():
        setattr(base, k, v)
    return base


async def run_eval(tmp_path, db, labels, senders, ctx=None, missing=(), models=None,
                   disagreements=None, specs=None, client=None):
    key = write_key(tmp_path, labels)
    client = client or fake_client(senders, missing)
    with patch("mailmap.commands.evaluate.build_context", return_value=ctx or make_ctx()) as bc, \
         patch("mailmap.commands.evaluate.provider_from_spec",
               side_effect=lambda spec, config: specs[spec]), \
         patch("mailmap.commands.evaluate.ImapClient",
               return_value=client):
        await eval_cmd(make_config(tmp_path), db, key, models, disagreements)
    return bc


async def test_eval_imports_labels(tmp_path, db):
    await run_eval(tmp_path, db, [("1", "Bulk.Events"), ("2", "")], {"1": "ev@x.org"})
    assert db.get_labels() == {"1": "Bulk.Events"}


async def test_eval_unknown_label_listed_and_skipped(tmp_path, db, capsys):
    await run_eval(tmp_path, db, [("1", "Nope.Folder")], {"1": "ev@x.org"})
    assert "Invalid labels" in capsys.readouterr().out
    assert db.get_labels() == {}


async def test_eval_missing_message_listed_and_skipped(tmp_path, db, capsys):
    await run_eval(tmp_path, db, [("1", "Bulk.Events")], {}, missing={"1"})
    out = capsys.readouterr().out
    assert "Missing messages (skipped): 1" in out
    assert "| rule | all | 0 | - | - |" in out


async def test_eval_coverage_and_accuracy(tmp_path, db, capsys):
    labels = [("1", "Bulk.Events"), ("2", "Bulk.Promotions"), ("3", "Bulk.Promotions"),
              ("4", "Bulk.Promotions")]
    senders = {"1": "ev@x.org", "2": "ev@x.org", "3": "o@y.org", "4": "friend@x.org"}
    await run_eval(tmp_path, db, labels, senders)
    out = capsys.readouterr().out
    assert "| rule | all | 4 | 0.50 | 0.50 |" in out
    assert "| correspondent | all | 4 | 0.25 | 0.00 |" in out
    assert "| model | all | 4 | 1.00 | 0.75 |" in out
    assert "| pipeline | Bulk.Events | 1 | 1.00 | 1.00 |" in out


async def test_eval_correspondent_kept_in_inbox_counts_for_people_label(tmp_path, db, capsys):
    ctx = make_ctx(tree=Tree({"Bulk.Events": "e", "Personal.People": "p"}))
    await run_eval(tmp_path, db, [("1", "Personal.People")], {"1": "friend@x.org"}, ctx=ctx)
    out = capsys.readouterr().out
    assert "| correspondent | all | 1 | 1.00 | 1.00 |" in out
    assert "| pipeline | all | 1 | 1.00 | 1.00 |" in out


async def test_eval_model_error_is_unanswered(tmp_path, db, capsys):
    ctx = make_ctx(provider=FakeProvider(error=True))
    await run_eval(tmp_path, db, [("1", "Bulk.Events")], {"1": "o@y.org"}, ctx=ctx)
    out = capsys.readouterr().out
    assert "| model | all | 1 | 0.00 | - |" in out
    assert "| pipeline | all | 1 | 0.00 | - |" in out


async def test_eval_reports_model_errors(tmp_path, db, capsys):
    ctx = make_ctx(provider=FakeProvider(error=True))
    await run_eval(tmp_path, db, [("1", "Bulk.Events")], {"1": "o@y.org"}, ctx=ctx)
    assert "Model errors: 1 (first: boom)" in capsys.readouterr().out


async def test_eval_low_confidence_model_answers_inbox(tmp_path, db, capsys):
    ctx = make_ctx(provider=FakeProvider("Bulk.Events", confidence=0.1))
    await run_eval(tmp_path, db, [("1", "INBOX")], {"1": "o@y.org"}, ctx=ctx)
    assert "| model | all | 1 | 1.00 | 1.00 |" in capsys.readouterr().out


async def test_eval_junk_reported_separately(tmp_path, db, capsys):
    await run_eval(tmp_path, db, [("1", "Junk"), ("2", "Junk")],
                   {"1": "ev@x.org", "2": "friend@x.org"})
    out = capsys.readouterr().out
    assert "Junk rows the pipeline would file: 1" in out
    assert "| rule | all | 0 |" in out


async def test_eval_single_model_prints_heading_and_summary(tmp_path, db, capsys):
    await run_eval(tmp_path, db, [("1", "Bulk.Promotions")], {"1": "o@y.org"})
    out = capsys.readouterr().out
    assert "## " in out and "## Summary" in out
    assert "| model | rows | model coverage | model accuracy | pipeline accuracy | sec/msg | errors |" in out
    assert "| model | all | 1 | 1.00 | 1.00 |" in out
    assert "Junk rows the pipeline would file: 0" in out


async def test_eval_two_models_tables_summary_and_one_fetch(tmp_path, db, capsys):
    client = fake_client({"1": "o@y.org", "2": "o@y.org"})
    specs = {"a:good": FakeProvider("Bulk.Promotions"), "b:bad": FakeProvider("Bulk.Events")}
    await run_eval(tmp_path, db, [("1", "Bulk.Promotions"), ("2", "Bulk.Promotions")], {},
                   models=["a:good", "b:bad"], specs=specs, client=client)
    out = capsys.readouterr().out
    assert "## a:good" in out and "## b:bad" in out
    assert out.count("| stage | label | rows |") == 2
    summary = out.split("## Summary")[1]
    assert "| a:good | 2 | 1.00 | 1.00 | 1.00 |" in summary
    assert "| b:bad | 2 | 1.00 | 0.00 | 0.00 |" in summary
    assert client.fetch_email.call_count == 2


async def test_eval_disagreements_csv(tmp_path, db):
    out = tmp_path / "d.csv"
    specs = {"a:x": FakeProvider("Bulk.Promotions"), "b:y": FakeProvider(error=True)}
    await run_eval(tmp_path, db, [("1", "Bulk.Promotions"), ("2", "Bulk.Events"), ("3", "Junk")],
                   {"1": "o@y.org", "2": "o@y.org", "3": "o@y.org"}, models=["a:x", "b:y"],
                   specs=specs, disagreements=out)
    with open(out, newline="") as f:
        rows = list(csv.DictReader(f))
    assert [r["message_id"] for r in rows] == ["2", "3"]
    assert rows[0]["a:x"] == "Bulk.Promotions" and rows[0]["b:y"] == ""
    assert rows[1]["label"] == "Junk" and rows[1]["a:x"] == "Bulk.Promotions"
    assert list(rows[0])[:6] == ["message_id", "folder", "from", "subject", "label", "reason"]


async def test_eval_pipeline_answers_without_model_when_rule_matches(tmp_path, db, capsys):
    ctx = make_ctx(provider=FakeProvider(error=True))
    await run_eval(tmp_path, db, [("1", "Bulk.Events")], {"1": "ev@x.org"}, ctx=ctx)
    out = capsys.readouterr().out
    assert "| pipeline | all | 1 | 1.00 | 1.00 |" in out
    assert "| model | all | 1 | 0.00 | - |" in out


async def test_eval_bad_spec_exits_before_imap(tmp_path, db):
    key = write_key(tmp_path, [("1", "Bulk.Events")])
    with patch("mailmap.commands.evaluate.build_context", return_value=make_ctx()), \
         patch("mailmap.commands.evaluate.provider_from_spec", side_effect=ValueError("bad spec")), \
         patch("mailmap.commands.evaluate.ImapClient") as imap, pytest.raises(SystemExit):
        await eval_cmd(make_config(tmp_path), db, key, ["haiku"])
    imap.assert_not_called()


async def test_eval_sec_per_msg_times_only_the_model_stage_call(tmp_path, db, capsys):
    clock = [0.0]

    class SlowProvider(FakeProvider):
        async def classify(self, inp, descriptions):
            clock[0] += 1.0
            return await super().classify(inp, descriptions)

    fake_time = MagicMock()
    fake_time.perf_counter.side_effect = lambda: clock[0]
    ctx = make_ctx(provider=SlowProvider("Bulk.Promotions"))
    with patch("mailmap.commands.evaluate.time", fake_time):
        await run_eval(tmp_path, db, [("1", "Bulk.Promotions"), ("2", "Bulk.Promotions")],
                       {"1": "o@y.org", "2": "o@y.org"}, ctx=ctx)
    assert ctx.provider.calls == 2
    assert "| 2 | 1.00 | 1.00 | 1.00 | 1.00 | 0 |" in capsys.readouterr().out


async def test_eval_reports_unlabeled_rows(tmp_path, db, capsys):
    await run_eval(tmp_path, db, [("1", "Bulk.Events"), ("2", ""), ("3", "")], {"1": "ev@x.org"})
    assert "Unlabeled rows (skipped): 2" in capsys.readouterr().out


async def test_eval_no_unlabeled_line_when_all_labeled(tmp_path, db, capsys):
    await run_eval(tmp_path, db, [("1", "Bulk.Events")], {"1": "ev@x.org"})
    assert "Unlabeled" not in capsys.readouterr().out


async def test_eval_model_error_not_retried_by_pipeline(tmp_path, db, capsys):
    ctx = make_ctx(provider=FakeProvider(error=True))
    await run_eval(tmp_path, db, [("1", "Bulk.Promotions")], {"1": "o@y.org"}, ctx=ctx)
    assert ctx.provider.calls == 1
    assert "Model errors: 1" in capsys.readouterr().out

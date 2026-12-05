import csv
from unittest.mock import MagicMock, patch

import pytest

from mailmap.commands.label import label_cmd
from mailmap.commands.sample import COLUMNS
from mailmap.config import Config, DatabaseConfig, ImapConfig, ModelConfig, SortingConfig
from mailmap.pipeline import Context
from mailmap.providers import ModelError
from mailmap.rules import RuleSet
from mailmap.tree import Tree
from tests.test_sample_eval import raw

TREE = Tree({"Bulk.Events": "events", "Bulk.Promotions": "promos"})


class FakeAsk:
    def __init__(self, answers):
        self.answers, self.prompts, self.kwargs, self.schemas = list(answers), [], [], []

    async def ask(self, prompt, schema, **kw):
        self.prompts.append(prompt)
        self.schemas.append(schema)
        self.kwargs.append(kw)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def make_config(tmp_path):
    return Config(
        imap=ImapConfig(host="h", username="u", password="p"),
        database=DatabaseConfig(path=str(tmp_path / "t.db")),
        model=ModelConfig(), sorting=SortingConfig(),
    )


def write_key(tmp_path, rows, columns=COLUMNS):
    path = tmp_path / "key.csv"
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, columns)
        w.writeheader()
        for mid, label in rows:
            w.writerow({"message_id": mid, "label": label, "subject": f"subj {mid}"})
    return path


def read(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def client(missing=()):
    c = MagicMock()
    c.list_folders.return_value = ["INBOX"]
    c.find_message.side_effect = lambda mid, folders: None if mid in missing else ("INBOX", mid)
    c.fetch_email.side_effect = lambda uid, folder: {"subject": f"subj {uid}", "body": "body text"}
    c.fetch_header_bytes.side_effect = lambda folder, mid: raw("ev@x.org")
    return c


async def run(tmp_path, rows, answers, missing=(), columns=COLUMNS, model="anthropic:x"):
    key = write_key(tmp_path, rows, columns)
    provider = FakeAsk(answers)
    ctx = Context(
        tree=TREE, rules=RuleSet([]), correspondents={"ev@x.org"}, aliases=set(),
        refile_map={}, keep_days=30, min_confidence=0.5, provider=MagicMock(),
    )
    with patch("mailmap.commands.label.build_context", return_value=ctx), \
         patch("mailmap.commands.label.ImapClient", return_value=client(missing)), \
         patch("mailmap.commands.label.provider_from_spec", return_value=provider) as spec:
        counts = await label_cmd(make_config(tmp_path), MagicMock(), key, model)
    return counts, key, provider, spec


async def test_fills_empty_rows_only(tmp_path):
    counts, key, provider, spec = await run(
        tmp_path, [("1", ""), ("2", "INBOX")], [{"label": "Bulk.Events", "reason": "r1"}]
    )
    rows = read(key)
    assert (rows[0]["label"], rows[0]["reason"]) == ("Bulk.Events", "r1")
    assert rows[1]["label"] == "INBOX"
    assert counts == {"labeled": 1, "skipped": 1, "missing": 0, "failed": 0}
    assert len(provider.prompts) == 1
    assert spec.call_args.args[0] == "anthropic:x"


async def test_label_call_settings_and_prompt(tmp_path):
    _, _, provider, _ = await run(tmp_path, [("1", "")], [{"label": "Junk", "reason": "r"}])
    assert provider.kwargs[0] == {"effort": "medium", "max_tokens": 4096}
    p = provider.prompts[0]
    assert "Junk: spam, phishing or scams" in p and "ev@x.org" in p and "body text" in p
    assert "Bulk.Events: events" in p and "INBOX:" in p
    enum = provider.schemas[0]["properties"]["label"]["enum"]
    assert set(enum) == {"Bulk.Events", "Bulk.Promotions", "INBOX", "Junk"}


async def test_invalid_label_left_empty_with_reason(tmp_path):
    counts, key, *_ = await run(tmp_path, [("1", "")], [{"label": "Nope", "reason": "r"}])
    row = read(key)[0]
    assert (row["label"], row["reason"]) == ("", "invalid label: Nope")
    assert counts["labeled"] == 0


async def test_model_error_counts_failed_and_continues(tmp_path):
    counts, key, *_ = await run(
        tmp_path, [("1", ""), ("2", "")],
        [ModelError("boom"), {"label": "Bulk.Events", "reason": "r"}],
    )
    rows = read(key)
    assert rows[0]["label"] == "" and rows[1]["label"] == "Bulk.Events"
    assert counts["failed"] == 1 and counts["labeled"] == 1


async def test_missing_message_counted(tmp_path):
    counts, key, *_ = await run(tmp_path, [("1", "")], [], missing={"1"})
    assert counts["missing"] == 1 and read(key)[0]["label"] == ""


async def test_old_key_without_reason_column(tmp_path):
    old = [c for c in COLUMNS if c != "reason"]
    _, key, *_ = await run(
        tmp_path, [("1", "")], [{"label": "Bulk.Events", "reason": "r"}], columns=old
    )
    assert read(key)[0]["reason"] == "r"


async def test_file_valid_after_every_row(tmp_path):
    key = write_key(tmp_path, [("1", ""), ("2", "")])
    seen = []

    class Spy(FakeAsk):
        async def ask(self, prompt, schema, **kw):
            seen.append(read(key))
            if len(seen) == 2:
                raise KeyboardInterrupt
            return {"label": "Bulk.Events", "reason": "r"}

    ctx = Context(
        tree=TREE, rules=RuleSet([]), correspondents=set(), aliases=set(),
        refile_map={}, keep_days=30, min_confidence=0.5, provider=MagicMock(),
    )
    with patch("mailmap.commands.label.build_context", return_value=ctx), \
         patch("mailmap.commands.label.ImapClient", return_value=client()), \
         patch("mailmap.commands.label.provider_from_spec", return_value=Spy([])), \
         pytest.raises(KeyboardInterrupt):
        await label_cmd(make_config(tmp_path), MagicMock(), key)
    assert seen[1][0]["label"] == "Bulk.Events"
    assert read(key)[0]["label"] == "Bulk.Events" and read(key)[1]["label"] == ""
    assert not list(tmp_path.glob("*.tmp"))


async def test_bad_spec_exits_before_imap(tmp_path):
    key = write_key(tmp_path, [("1", "")])
    with patch("mailmap.commands.label.ImapClient") as imap, pytest.raises(SystemExit) as e:
        await label_cmd(make_config(tmp_path), MagicMock(), key, "haiku")
    assert e.value.code == 1
    imap.assert_not_called()

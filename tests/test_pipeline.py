import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from mailmap.decision_log import append_decision
from mailmap.headers import Headers
from mailmap.llm import ClassificationResult
from mailmap.pipeline import Context, Decision, decide
from mailmap.providers import ModelError
from mailmap.rules import Rule, RuleSet
from mailmap.tree import Tree

NOW = datetime(2026, 12, 4, tzinfo=UTC)
TREE = Tree({
    "RKRoll.GitHub": "GitHub mail",
    "ECCG.People": "co-op people",
    "Personal.People": "people",
    "Bulk.Newsletters": "newsletters",
})


class FakeProvider:
    def __init__(self, folder="Bulk.Newsletters", confidence=0.9, error=False):
        self.result = ClassificationResult(folder, [], confidence)
        self.error = error
        self.calls = 0

    async def classify(self, inp, descriptions):
        self.calls += 1
        if self.error:
            raise ModelError("boom")
        return self.result


def headers(**kw) -> Headers:
    base = Headers(
        from_addr="news@example.com", to=["john@rkroll.com"], cc=[], bcc=[],
        list_id="", auth_results="mx.purelymail.com; dmarc=pass; spf=pass", date=NOW,
    )
    return replace(base, **kw)


def ctx(**kw) -> Context:
    base = Context(
        tree=TREE,
        rules=RuleSet([Rule("domain", "github.com", "RKRoll.GitHub")]),
        correspondents={"friend@example.org", "john@rkroll.com", "pat@eccg.coop"},
        aliases={"john@rkroll.com"},
        refile_map={"GitHub": "RKRoll.GitHub", "Personal": "classify"},
        keep_days=30,
        min_confidence=0.5,
        provider=FakeProvider(),
    )
    return replace(base, **kw)


async def run(h, c=None, mode="daemon", folder="INBOX") -> Decision:
    return await decide(h, "subj", "body", c or ctx(), mode=mode, source_folder=folder, now=NOW)


async def test_auth_fail_keeps_before_rules():
    h = headers(from_addr="x@github.com", auth_results="mx; dmarc=fail; spf=pass")
    d = await run(h, mode="refile", folder="GitHub")
    assert (d.stage, d.target, d.score) == ("auth", "INBOX", None)
    assert d.is_keep


async def test_rule_hit():
    d = await run(headers(from_addr="x@github.com"))
    assert (d.stage, d.target) == ("rule", "RKRoll.GitHub")
    assert not d.is_keep


async def test_map_fixed_in_refile_only():
    d = await run(headers(), mode="refile", folder="GitHub")
    assert (d.stage, d.target) == ("map", "RKRoll.GitHub")
    d = await run(headers(), mode="daemon", folder="GitHub")
    assert d.stage == "model"


async def test_map_classify_falls_through():
    d = await run(headers(), mode="refile", folder="Personal")
    assert (d.stage, d.target) == ("model", "Bulk.Newsletters")


async def test_rule_beats_map():
    c = ctx(refile_map={"GitHub": "Bulk.Newsletters"})
    d = await run(headers(from_addr="x@github.com"), c, mode="refile", folder="GitHub")
    assert (d.stage, d.target) == ("rule", "RKRoll.GitHub")


async def test_correspondent_keeps_in_daemon():
    d = await run(headers(from_addr="friend@example.org", date=NOW - timedelta(days=90)))
    assert (d.stage, d.target, d.score) == ("correspondent", "INBOX", None)


async def test_alias_never_correspondent():
    d = await run(headers(from_addr="john@rkroll.com"))
    assert d.stage == "model"


async def test_refile_old_correspondent_to_people():
    old = NOW - timedelta(days=31)
    d = await run(headers(from_addr="friend@example.org", date=old), mode="refile")
    assert (d.stage, d.target) == ("correspondent", "Personal.People")
    d = await run(headers(from_addr="pat@eccg.coop", date=old), mode="refile")
    assert d.target == "ECCG.People"
    h = headers(from_addr="friend@example.org", cc=["board@eccg.coop"], date=old)
    assert (await run(h, mode="refile")).target == "ECCG.People"
    naive = (NOW - timedelta(days=31)).replace(tzinfo=None)
    d = await run(headers(from_addr="friend@example.org", date=naive), mode="refile")
    assert d.target == "Personal.People"


async def test_refile_recent_correspondent_kept():
    h = headers(from_addr="friend@example.org", date=NOW - timedelta(days=29))
    d = await run(h, mode="refile")
    assert (d.stage, d.target) == ("correspondent", "INBOX")
    d = await run(headers(from_addr="friend@example.org", date=None), mode="refile")
    assert (d.stage, d.target) == ("correspondent", "INBOX")


async def test_model_low_confidence_keeps():
    d = await run(headers(), ctx(provider=FakeProvider(confidence=0.4)))
    assert (d.stage, d.target, d.score) == ("model", "INBOX", 0.4)


async def test_model_file_carries_score():
    d = await run(headers())
    assert (d.stage, d.target, d.score) == ("model", "Bulk.Newsletters", 0.9)


async def test_model_invalid_choice_keeps():
    d = await run(headers(), ctx(provider=FakeProvider(folder="")))
    assert (d.stage, d.target) == ("model", "INBOX")


async def test_model_never_unknown():
    d = await run(headers(), ctx(provider=FakeProvider(folder="Unknown", confidence=0.99)))
    assert (d.stage, d.target) == ("model", "INBOX")


async def test_model_error_propagates():
    with pytest.raises(ModelError):
        await run(headers(), ctx(provider=FakeProvider(error=True)))


async def test_missing_from_flows_to_model():
    c = ctx(rules=RuleSet([Rule("from", "x@github.com", "RKRoll.GitHub")]))
    p = c.provider
    d = await run(headers(from_addr=""), c)
    assert d.stage == "model"
    assert p.calls == 1


def test_log_line_fields(tmp_path):
    path = tmp_path / "decisions.jsonl"
    for action in ("moved", "logged", "kept", "failed"):
        append_decision(
            path, mode="daemon", folder="INBOX", uid=7, message_id="<a@b>",
            from_addr="x@y.com", subject="hi", stage="model", target="INBOX",
            score=0.4, action=action,
        )
    lines = [json.loads(line) for line in path.read_text().splitlines()]
    assert [line["action"] for line in lines] == ["moved", "logged", "kept", "failed"]
    assert set(lines[0]) == {
        "ts", "mode", "folder", "uid", "message_id", "from", "subject",
        "stage", "target", "score", "action",
    }
    assert lines[0]["from"] == "x@y.com"
    assert lines[0]["score"] == 0.4

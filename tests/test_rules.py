import logging

import pytest

from mailmap.headers import Headers
from mailmap.rules import RulesError, RuleSet

VALID = {"Bulk.Promotions", "Money.BankBills", "Bulk.Events", "INBOX"}


def hdr(frm="a@example.com", list_id=""):
    return Headers(frm, [], [], [], list_id, "", None)


def load(tmp_path, text):
    p = tmp_path / "rules.txt"
    p.write_text(text)
    return RuleSet.load(p, VALID)


def test_rule_precedence_list_id_beats_from_beats_domain(tmp_path):
    rs = load(tmp_path, "domain example.com Bulk.Promotions\n"
                        "from a@example.com Money.BankBills\n"
                        "list_id news.example.com Bulk.Events\n")
    assert rs.match(hdr(list_id="news.example.com")) == "Bulk.Events"
    assert rs.match(hdr()) == "Money.BankBills"
    assert rs.match(hdr("b@example.com")) == "Bulk.Promotions"


def test_longest_domain_wins(tmp_path):
    rs = load(tmp_path, "domain example.com Bulk.Promotions\n"
                        "domain mail.example.com Money.BankBills\n")
    assert rs.match(hdr("a@x.mail.example.com")) == "Money.BankBills"


def test_domain_does_not_match_suffix_without_dot(tmp_path):
    rs = load(tmp_path, "domain example.com Bulk.Promotions\n")
    assert rs.match(hdr("a@notexample.com")) is None


def test_rule_case_insensitive(tmp_path):
    rs = load(tmp_path, "FROM A@Example.com Bulk.Events\n")
    assert rs.match(hdr("a@example.com")) == "Bulk.Events"


def test_rule_target_inbox_allowed(tmp_path):
    assert load(tmp_path, "from a@example.com INBOX\n").match(hdr()) == "INBOX"


def test_comments_and_blank_lines_skipped(tmp_path):
    assert load(tmp_path, "# c\n\nfrom a@example.com INBOX\n").match(hdr()) == "INBOX"


def test_malformed_line_raises_with_line_number(tmp_path):
    p = tmp_path / "rules.txt"
    p.write_text("# c\n\nfrom only-two\n")
    with pytest.raises(RulesError, match=r"rules.txt:3:"):
        RuleSet.load(p, VALID)


def test_unknown_kind_raises(tmp_path):
    with pytest.raises(RulesError, match=r"rules.txt:1:"):
        load(tmp_path, "subject x Bulk.Events\n")


def test_unknown_target_raises(tmp_path):
    with pytest.raises(RulesError, match=r"rules.txt:1:"):
        load(tmp_path, "from a@b.c Nope.Folder\n")


def test_missing_file_empty(tmp_path, caplog):
    with caplog.at_level(logging.WARNING):
        rs = RuleSet.load(tmp_path / "none.txt", VALID)
    assert rs.match(hdr()) is None and caplog.records

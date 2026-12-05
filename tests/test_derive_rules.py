from mailmap.commands.derive_rules import derive_lines
from mailmap.rules import Rule, RuleSet

VALID = {"Bulk.Events", "Bulk.Promotions", "INBOX"}


def row(addr, label, list_id=""):
    return {"from": f"Name <{addr.upper()}>", "list_id": list_id, "label": label}


def rows(addr, label, n, list_id=""):
    return [row(addr, label, list_id) for _ in range(n)]


def test_qualifying_from_rule():
    out = derive_lines(rows("a@x.org", "Bulk.Events", 6), VALID)
    assert out[:2] == ["# n=6 agreement=1.00", "from a@x.org Bulk.Events"]


def test_people_targets_never_proposed():
    data = rows("a@x.org", "Personal.People", 6) + rows("b@x.org", "Personal.People", 6)
    out = derive_lines(data, VALID | {"Personal.People"})
    assert not any("Personal.People" in line for line in out)


def test_group_under_min_count_skipped():
    out = derive_lines(rows("a@x.org", "Bulk.Events", 4), VALID)
    assert not any(line.startswith("from") for line in out)


def test_group_below_agreement_skipped():
    data = rows("a@x.org", "Bulk.Events", 5) + rows("a@x.org", "Bulk.Promotions", 1)
    assert not any(line.startswith("from") for line in derive_lines(data, VALID))
    assert "from a@x.org Bulk.Events" in derive_lines(data, VALID, min_agreement=0.8)


def test_junk_and_empty_ignored():
    data = rows("a@x.org", "Bulk.Events", 5) + rows("a@x.org", "Junk", 5) + rows("a@x.org", "", 5)
    out = derive_lines(data, VALID)
    assert out[:2] == ["# n=5 agreement=1.00", "from a@x.org Bulk.Events"]
    assert out[-1].startswith("# skipped 0 ")


def test_domain_needs_two_addresses():
    single = derive_lines(rows("a@x.org", "INBOX", 6), VALID)
    assert not any(line.startswith("domain") for line in single)
    data = rows("a@x.org", "INBOX", 3) + rows("b@x.org", "INBOX", 3)
    assert "domain x.org INBOX" in derive_lines(data, VALID)


def test_domain_skipped_when_address_rules_cover_it():
    data = rows("a@x.org", "Bulk.Events", 5) + rows("b@x.org", "Bulk.Events", 5)
    out = derive_lines(data, VALID)
    assert "from a@x.org Bulk.Events" in out and "from b@x.org Bulk.Events" in out
    assert not any(line.startswith("domain") for line in out)


def test_domain_kept_when_some_rows_uncovered():
    data = rows("a@x.org", "Bulk.Events", 5) + [row(f"u{i}@x.org", "Bulk.Events") for i in range(2)]
    assert "domain x.org Bulk.Events" in derive_lines(data, VALID)


def test_list_id_first_then_sorted_by_count():
    data = rows("a@x.org", "Bulk.Events", 5, "l.x.org") + rows("b@y.org", "INBOX", 7)
    kinds = [line.split()[0] for line in derive_lines(data, VALID) if not line.startswith("#")]
    assert kinds == ["list_id", "from", "from"]
    froms = [line for line in derive_lines(data, VALID) if line.startswith("from")]
    assert froms == ["from b@y.org INBOX", "from a@x.org Bulk.Events"]


def test_contradicted_existing_rule_reported():
    data = rows("a@x.org", "Bulk.Events", 3) + rows("a@x.org", "Bulk.Promotions", 3)
    existing = RuleSet([Rule("from", "a@x.org", "Bulk.Promotions"), Rule("from", "z@x.org", "INBOX")])
    out = derive_lines(data, VALID, existing=existing)
    line = "# contradicted: from a@x.org Bulk.Promotions  n=6 agreement=0.50 key says Bulk.Events"
    assert line in out
    assert sum(line.startswith("# contradicted") for line in out) == 1


def test_agreeing_existing_rule_not_reported():
    existing = RuleSet([Rule("domain", "x.org", "Bulk.Events")])
    out = derive_lines(rows("a@x.org", "Bulk.Events", 6), VALID, existing=existing)
    assert not any("contradicted" in line for line in out)


def test_unknown_label_counted_and_skipped():
    data = rows("a@x.org", "Nope.Folder", 6) + rows("b@x.org", "Bulk.Events", 5)
    out = derive_lines(data, VALID)
    assert not any("a@x.org" in line for line in out)
    assert out[-1] == "# skipped 6 rows with labels that are not valid targets"

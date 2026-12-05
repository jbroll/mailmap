"""`mailmap derive-rules`: sender rules that a labeled key supports, and existing rules it contradicts."""

from __future__ import annotations

import csv
import re
from collections import Counter, defaultdict
from email.utils import parseaddr
from pathlib import Path

from ..config import Config
from ..headers import Headers
from ..pipeline import KEEP
from ..rules import RulesError, RuleSet
from ..tree import Tree
from .evaluate import JUNK
from .refile import _exit

Row = dict[str, str]
Candidate = tuple[str, str, str, int, float]  # kind, value, target, rows, agreement


def _list_id(row: Row) -> str:
    raw = row.get("list_id", "").strip()
    m = re.search(r"<([^>]*)>", raw)
    return (m.group(1) if m else raw).strip().lower()


def _address(row: Row) -> str:
    return parseaddr(row.get("from", ""))[1].lower()


def _headers(row: Row) -> Headers:
    return Headers(_address(row), [], [], [], _list_id(row), "", None)


def _qualifying(
    groups: dict[str, list[Row]], kind: str, min_count: int, min_agreement: float
) -> list[Candidate]:
    found = []
    for value, rows in groups.items():
        target, top = Counter(r["label"].strip() for r in rows).most_common(1)[0]
        # People mail must reach the correspondent stage, which keeps new mail in INBOX.
        if target.endswith(".People"):
            continue
        if len(rows) >= min_count and top / len(rows) >= min_agreement:
            found.append((kind, value, target, len(rows), top / len(rows)))
    return sorted(found, key=lambda c: -c[3])


def derive_lines(
    rows: list[Row],
    valid: set[str],
    min_count: int = 5,
    min_agreement: float = 0.95,
    existing: RuleSet | None = None,
) -> list[str]:
    labeled = [r for r in rows if r["label"].strip() and r["label"].strip() != JUNK]
    usable = [r for r in labeled if r["label"].strip() in valid]
    unknown = len(labeled) - len(usable)

    by_list: dict[str, list[Row]] = defaultdict(list)
    by_from: dict[str, list[Row]] = defaultdict(list)
    by_domain: dict[str, list[Row]] = defaultdict(list)
    for r in usable:
        if lid := _list_id(r):
            by_list[lid].append(r)
        if addr := _address(r):
            by_from[addr].append(r)
            if "@" in addr:
                by_domain[addr.rpartition("@")[2]].append(r)

    list_rules = _qualifying(by_list, "list_id", min_count, min_agreement)
    from_rules = _qualifying(by_from, "from", min_count, min_agreement)
    list_targets = {c[1]: c[2] for c in list_rules}
    from_targets = {c[1]: c[2] for c in from_rules}

    def covered(r: Row, target: str) -> bool:
        return list_targets.get(_list_id(r)) == target or from_targets.get(_address(r)) == target

    domain_groups = {
        d: g for d, g in by_domain.items() if len({_address(r) for r in g}) >= 2
    }
    domain_rules = [
        c for c in _qualifying(domain_groups, "domain", min_count, min_agreement)
        if not all(covered(r, c[2]) for r in domain_groups[c[1]])
    ]

    out = []
    for kind, value, target, n, agreement in list_rules + from_rules + domain_rules:
        out += [f"# n={n} agreement={agreement:.2f}", f"{kind} {value} {target}"]

    if existing is not None:
        out += _contradicted(usable, existing, min_count, min_agreement)
    out.append(f"# skipped {unknown} rows with labels that are not valid targets")
    return out


def _contradicted(
    rows: list[Row], existing: RuleSet, min_count: int, min_agreement: float
) -> list[str]:
    out = []
    for rule in existing.rules:
        single = RuleSet([rule])
        matched = [r for r in rows if single.match(_headers(r)) is not None]
        if len(matched) < min_count:
            continue
        counts = Counter(r["label"].strip() for r in matched)
        agreement = counts[rule.target] / len(matched)
        if agreement < min_agreement:
            out.append(
                f"# contradicted: {rule.kind} {rule.value} {rule.target}  n={len(matched)} "
                f"agreement={agreement:.2f} key says {counts.most_common(1)[0][0]}"
            )
    return out


def derive_rules_cmd(
    config: Config,
    key: Path,
    min_count: int = 5,
    min_agreement: float = 0.95,
    rules: Path | None = None,
) -> list[str]:
    tree = Tree.from_categories(Path(config.database.categories_file))
    valid = tree.leaves | {KEEP}
    rules = rules or Path(config.sorting.rules_file)
    existing = None
    if rules.exists():
        try:
            existing = RuleSet.load(rules, valid)
        except RulesError as e:
            raise _exit(str(e)) from e
    with open(key, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    return derive_lines(rows, valid, min_count, min_agreement, existing)

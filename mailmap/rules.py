"""Sender rules file: `kind value target` per line."""

import logging
from dataclasses import dataclass
from pathlib import Path

from .headers import Headers

logger = logging.getLogger("mailmap")

KINDS = ("list_id", "from", "domain")


class RulesError(Exception):
    pass


@dataclass
class Rule:
    kind: str
    value: str
    target: str


class RuleSet:
    def __init__(self, rules: list[Rule]):
        self.rules = rules

    @classmethod
    def load(cls, path: Path, valid_targets: set[str]) -> "RuleSet":
        if not path.exists():
            logger.warning(f"Rules file {path} not found; no rules loaded")
            return cls([])
        rules = []
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            if len(parts) != 3:
                raise RulesError(f"{path}:{n}: expected 'kind value target'")
            kind, value, target = parts
            kind = kind.lower()
            if kind not in KINDS:
                raise RulesError(f"{path}:{n}: unknown kind '{kind}'")
            if target not in valid_targets:
                raise RulesError(f"{path}:{n}: unknown target '{target}'")
            rules.append(Rule(kind, value.lower(), target))
        return cls(rules)

    def match(self, h: Headers) -> str | None:
        for r in self.rules:
            if r.kind == "list_id" and h.list_id and r.value == h.list_id:
                return r.target
        for r in self.rules:
            if r.kind == "from" and r.value == h.from_addr:
                return r.target
        domain = h.from_addr.rpartition("@")[2]
        matches = [
            r for r in self.rules
            if r.kind == "domain" and (domain == r.value or domain.endswith("." + r.value))
        ]
        return max(matches, key=lambda r: len(r.value)).target if matches else None

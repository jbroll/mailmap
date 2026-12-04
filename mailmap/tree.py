"""Category tree: leaves are `Area.Leaf` names, areas are their parents."""

import logging
from pathlib import Path

from .categories import get_category_descriptions, load_categories

logger = logging.getLogger("mailmap")


class Tree:
    def __init__(self, descriptions: dict[str, str]):
        self.descriptions = descriptions
        self.leaves = set(descriptions)
        self.areas = {name.split(".", 1)[0] for name in descriptions}

    @classmethod
    def from_categories(cls, path: Path) -> "Tree":
        descriptions = {}
        for name, desc in get_category_descriptions(load_categories(path)).items():
            if "." in name:
                descriptions[name] = desc
            else:
                logger.warning(f"Category '{name}' has no '.'; ignored")
        return cls(descriptions)

    def is_enabled(self, target: str, enabled: list[str]) -> bool:
        return target in enabled or target.split(".", 1)[0] in enabled

    def validate_enabled(self, enabled: list[str]) -> None:
        for entry in enabled:
            if entry not in self.leaves and entry not in self.areas:
                raise ValueError(f"Unknown category or area in enabled list: {entry}")

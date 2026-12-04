from pathlib import Path

import pytest

from mailmap.tree import Tree


@pytest.fixture
def tree(tmp_path):
    p = tmp_path / "categories.txt"
    p.write_text("Bulk.Events: Event mail.\n\nBulk.Social: Social mail.\n\n"
                 "Money.BankBills: Bills.\n\nLoose: no dot.\n")
    return Tree.from_categories(p)


def test_tree_leaves_and_areas(tree):
    assert tree.areas == {"Bulk", "Money"}
    assert tree.leaves == {"Bulk.Events", "Bulk.Social", "Money.BankBills"}
    assert tree.descriptions["Bulk.Events"] == "Event mail."


def test_area_enable_covers_leaf(tree):
    assert tree.is_enabled("Bulk.Events", ["Bulk"])


def test_leaf_enable_exact(tree):
    assert tree.is_enabled("Bulk.Events", ["Bulk.Events"])
    assert not tree.is_enabled("Bulk.Social", ["Bulk.Events"])


def test_validate_enabled_accepts_leaf_and_area(tree):
    tree.validate_enabled(["Bulk", "Money.BankBills"])


def test_validate_enabled_rejects_unknown(tree):
    with pytest.raises(ValueError, match="Nope"):
        tree.validate_enabled(["Bulk", "Nope"])


def test_repo_categories_is_the_tree():
    leaves = Tree.from_categories(Path("categories.txt")).leaves
    assert leaves == {
        "ECCG.People", "ECCG.Security", "ECCG.Newsletters", "ECCG.Notifications",
        "RKRoll.Clients", "RKRoll.Infra", "RKRoll.GitHub",
        "Civic.CleanTeam", "Civic.ChangeMakers", "Civic.Otis4Mayor",
        "Personal.People", "Personal.Healthcare", "Personal.Travel", "Personal.Career",
        "Personal.TwilightPark",
        "Money.BankBills", "Money.ReceiptsOrders",
        "Accounts.Security", "Accounts.Services",
        "Bulk.Newsletters", "Bulk.Promotions", "Bulk.Social", "Bulk.Events",
    }

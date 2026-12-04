from unittest.mock import MagicMock

from mailmap.folders import ensure_folder_path, server_delimiter, to_server_name


def test_server_name_dot():
    assert to_server_name("Bulk.Promotions", ".") == "Bulk.Promotions"


def test_server_name_slash():
    assert to_server_name("Bulk.Promotions", "/") == "Bulk/Promotions"


def test_delimiter_from_list():
    client = MagicMock()
    client.raw.list_folders.return_value = [((b"\\Noselect",), b"/", "")]
    assert server_delimiter(client) == "/"
    client.raw.list_folders.assert_called_once_with("", "")


def test_delimiter_defaults_to_dot():
    client = MagicMock()
    client.raw.list_folders.return_value = []
    assert server_delimiter(client) == "."


def test_ensure_creates_parent_then_leaf_and_subscribes():
    client = MagicMock()
    client.folder_exists.return_value = False
    assert ensure_folder_path(client, "Bulk.Promotions", ".") == "Bulk.Promotions"
    created = [c.args[0] for c in client.raw.create_folder.call_args_list]
    subscribed = [c.args[0] for c in client.raw.subscribe_folder.call_args_list]
    assert created == subscribed == ["Bulk", "Bulk.Promotions"]


def test_ensure_skips_existing():
    client = MagicMock()
    client.folder_exists.side_effect = lambda name: name == "Bulk"
    assert ensure_folder_path(client, "Bulk.Promotions", "/") == "Bulk/Promotions"
    client.raw.create_folder.assert_called_once_with("Bulk/Promotions")
    client.raw.subscribe_folder.assert_called_once_with("Bulk/Promotions")


def test_ensure_tolerates_already_exists_on_noselect_parent():
    client = MagicMock()
    client.folder_exists.return_value = False
    client.raw.create_folder.side_effect = [Exception("[ALREADYEXISTS] Mailbox already exists"), None]
    assert ensure_folder_path(client, "Bulk.Promotions", ".") == "Bulk.Promotions"
    assert client.raw.create_folder.call_count == 2

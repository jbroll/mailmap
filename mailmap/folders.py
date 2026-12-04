"""Map dotted category names onto the server's folder hierarchy."""

from .imap_client import ImapClient


def server_delimiter(client: ImapClient) -> str:
    entries = client.raw.list_folders("", "")
    if entries and entries[0][1]:
        delim = entries[0][1]
        return delim.decode() if isinstance(delim, bytes) else delim
    return "."


def to_server_name(category: str, delim: str) -> str:
    return category.replace(".", delim)


def ensure_folder_path(client: ImapClient, category: str, delim: str) -> str:
    parts = category.split(".")
    for i in range(1, len(parts) + 1):
        name = delim.join(parts[:i])
        if not client.folder_exists(name):
            try:
                client.raw.create_folder(name)
            except Exception as e:
                # folder_exists misses a \Noselect parent, which the server reports as already there
                if "already" not in str(e).lower():
                    raise
            client.raw.subscribe_folder(name)
    return to_server_name(category, delim)

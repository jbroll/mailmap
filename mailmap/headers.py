"""Header parsing and sender-authentication check."""

import re
from dataclasses import dataclass
from datetime import datetime
from email.parser import BytesHeaderParser
from email.policy import default
from email.utils import getaddresses, parsedate_to_datetime


@dataclass
class Headers:
    from_addr: str
    to: list[str]
    cc: list[str]
    bcc: list[str]
    list_id: str
    auth_results: str
    date: datetime | None


def _addrs(msg, name: str) -> list[str]:
    return [a.lower() for _, a in getaddresses(msg.get_all(name, [])) if a]


def parse_headers(raw: bytes) -> Headers:
    msg = BytesHeaderParser(policy=default).parsebytes(raw)
    from_addrs = _addrs(msg, "From")
    list_id = str(msg.get("List-Id", "")).strip()
    if m := re.search(r"<([^>]*)>", list_id):
        list_id = m.group(1).strip()
    try:
        date = parsedate_to_datetime(str(msg["Date"])) if msg["Date"] else None
    except (TypeError, ValueError):
        date = None
    return Headers(
        from_addr=from_addrs[0] if from_addrs else "",
        to=_addrs(msg, "To"),
        cc=_addrs(msg, "Cc"),
        bcc=_addrs(msg, "Bcc"),
        list_id=list_id.lower(),
        auth_results=str(msg.get("Authentication-Results", "")),
        date=date,
    )


def auth_failed(h: Headers) -> bool:
    tokens = re.split(r"[\s;]+", h.auth_results.lower())
    return "dmarc=fail" in tokens or "spf=fail" in tokens

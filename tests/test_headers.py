from unittest.mock import MagicMock

import pytest

from mailmap.headers import auth_failed, parse_headers
from mailmap.imap_client import ImapClient

RAW = (b'From: "Ann B" <Ann@Example.COM>\r\nTo: john@rkroll.com, "R" <rkroll@rkroll.com>\r\n'
       b'Cc: Bob@X.org\r\nDate: Mon, 01 Dec 2025 10:00:00 +0000\r\n'
       b'List-Id: Announce <announce.eccg.coop>\r\n'
       b'Authentication-Results: mx.purelymail.com; dmarc=fail; spf=pass\r\n'
       b'Authentication-Results: other; dmarc=pass\r\n\r\n')


def test_parse_headers_addresses_lowercased():
    h = parse_headers(RAW)
    assert h.from_addr == "ann@example.com"
    assert h.to == ["john@rkroll.com", "rkroll@rkroll.com"]
    assert h.cc == ["bob@x.org"] and h.bcc == []
    assert h.date is not None and h.date.year == 2025


def test_list_id_inside_brackets():
    assert parse_headers(RAW).list_id == "announce.eccg.coop"


def test_list_id_without_brackets():
    assert parse_headers(b"List-Id: X.Example.org\r\n\r\n").list_id == "x.example.org"


def test_missing_headers_empty():
    h = parse_headers(b"Subject: hi\r\n\r\n")
    assert (h.from_addr, h.to, h.list_id, h.auth_results, h.date) == ("", [], "", "", None)


def test_auth_uses_first_header_only():
    assert auth_failed(parse_headers(RAW))


def test_auth_spf_fail():
    assert auth_failed(parse_headers(b"Authentication-Results: mx; spf=fail\r\n\r\n"))


def test_auth_softfail_passes():
    assert not auth_failed(parse_headers(b"Authentication-Results: mx; spf=softfail\r\n\r\n"))


def test_auth_missing_passes():
    assert not auth_failed(parse_headers(b"From: a@b.c\r\n\r\n"))


def _client(fetch_result):
    c = ImapClient.__new__(ImapClient)
    c._client = MagicMock()
    c._client.fetch.return_value = fetch_result
    return c


def test_fetch_header_bytes():
    c = _client({7: {b"BODY[HEADER]": b"From: a@b.c\r\n\r\n"}})
    assert c.fetch_header_bytes("INBOX", 7) == b"From: a@b.c\r\n\r\n"
    c._client.select_folder.assert_called_once_with("INBOX", readonly=True)
    c._client.fetch.assert_called_once_with([7], ["BODY.PEEK[HEADER]"])


def test_fetch_header_bytes_absent_uid():
    assert _client({}).fetch_header_bytes("INBOX", 7) is None


@pytest.mark.parametrize("value", ["mx; spf=fail(sender IP is 1.2.3.4)", "mx; dmarc=fail (p=none)"])
def test_auth_fail_with_glued_comment(value):
    assert auth_failed(parse_headers(f"Authentication-Results: {value}\r\n\r\n".encode()))

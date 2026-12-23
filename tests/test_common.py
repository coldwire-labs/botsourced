"""Tests for src/common.py. All names are invented."""

from typing import Any

import pytest

from src import common


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        (None, "missing"),
        (7, "missing"),
        ("http://example.com/1", "http, not https"),
        ("ftp://example.com/1", "not https"),
        ("javascript:alert(1)", "not https"),
        ("https://example.com/a b", "spaces"),
        ("https://example.com/\n1", "spaces"),
        ("https://ex\u0430mple.com/1", "non-ASCII"),
        ("https://user:pw@example.com/1", "login"),
        ("https://example.com:8080/1", "port"),
        ("https://example.com:x/1", "not valid"),
        ("https://example.com\\@evil.org/1", "host|backslash|login"),
        ("https://127.0.0.1/1", "public"),
        ("https://[::1]/1", "public"),
        ("https://localhost/1", "public"),
        ("https://printer.local/1", "public"),
        ("https://example.com/" + "a" * 2_000, "too long"),
    ],
)
def test_bad_urls(url: Any, reason: str) -> None:
    with pytest.raises(common.InvalidUrlError, match=reason):
        common.parse_url(url)


def test_good_url_is_returned_with_its_host() -> None:
    url = "https://News.Example.com/a?b=1"
    assert common.parse_url(url) == (url, "news.example.com")


@pytest.mark.parametrize(
    ("host", "expected"),
    [("example.com", True), ("a.example.com", True), ("badexample.com", False), ("com", False)],
)
def test_on_domain(host: str, expected: bool) -> None:
    assert common.on_domain(host, ("example.com",)) is expected


@pytest.mark.parametrize(
    ("name", "words"),
    [
        ("Acme Rockets, Inc.", ("acme", "rockets")),
        ("ACME ROCKETS CORP /DE/", ("acme", "rockets")),
        ("Company Inc", ("company",)),
        ("O\u2019Hara Foods L.L.C.", ("o'hara", "foods")),
        (" , ", ()),
    ],
)
def test_name_words(name: str, words: tuple[str, ...]) -> None:
    assert common.name_words(name) == words

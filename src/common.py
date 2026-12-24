"""Rules for URLs and company names that several modules share."""

import ipaddress
import re
from typing import Any
from urllib.parse import urlsplit

from src.collect_edgar import clean_line

MAX_URL_LENGTH = 2_000
HOSTNAME = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]")
PRIVATE_SUFFIXES = (".local", ".localhost", ".internal", ".lan", ".home", ".test", ".invalid")
LEGAL_SUFFIXES = frozenset(
    "inc incorporated corp corporation co company llc llp lp ltd limited plc".split()
)


class InvalidUrlError(ValueError):
    """A URL is malformed or is not one we may use."""


def parse_url(value: Any) -> tuple[str, str]:
    """Return an https URL and its hostname."""
    if not isinstance(value, str) or not value:
        raise InvalidUrlError("URL is missing")
    if len(value) > MAX_URL_LENGTH:
        raise InvalidUrlError("URL is too long")
    if not re.fullmatch(r"[!-~]+", value):
        raise InvalidUrlError("URL has spaces, control or non-ASCII characters")
    try:
        parts = urlsplit(value)
        host, port = parts.hostname or "", parts.port
    except ValueError as error:
        raise InvalidUrlError("URL is not valid") from error
    if parts.scheme == "http":
        raise InvalidUrlError("URL is http, not https")
    if parts.scheme != "https":
        raise InvalidUrlError("URL is not https")
    if parts.username is not None or port not in (None, 443) or "\\" in value:
        raise InvalidUrlError("URL has login details, a port or a backslash")
    if not _is_public_name(host):
        raise InvalidUrlError("URL host is not a public domain name")
    return value, host


def _is_public_name(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return False
    except ValueError:
        return bool(HOSTNAME.fullmatch(host)) and not host.endswith(PRIVATE_SUFFIXES)


def excerpt(text: str, needle: str, limit: int) -> str:
    """Return at most limit characters of a text, with the needle near the middle."""
    if len(text) <= limit:
        return text
    middle = max(text.find(needle), 0) + len(needle) // 2
    start = min(max(middle - limit // 2, 0), len(text) - limit)
    return text[start : start + limit]


def on_domain(host: str, domains: tuple[str, ...]) -> bool:
    """Return whether a host is one of the domains or a subdomain of one."""
    return any(host == domain or host.endswith(f".{domain}") for domain in domains)


def name_words(name: str) -> tuple[str, ...]:
    """Return a company name's words in lower case, without legal suffixes such as Inc."""
    name = re.sub(r"/[A-Za-z]{2,3}/?$", "", clean_line(name)).replace("\u2019", "'")
    words = [word.strip(".").lower() for word in re.split(r"[\s,()]+", name)]
    words = [word for word in words if word]
    while len(words) > 1 and words[-1].replace(".", "") in LEGAL_SUFFIXES:
        words.pop()
    return tuple(words)

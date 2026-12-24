"""The rules of a robots.txt file, by RFC 9309."""

import re
from urllib.parse import unquote, urlsplit

from src import config

# The name that a group of rules would use for us. It is the start of our User-Agent.
ROBOTS_NAME = config.PROJECT_NAME.lower()


def robots_allow(text: str, url: str) -> bool:
    """Tell whether a robots.txt lets us read a URL, by the rules of RFC 9309.

    Python's own parser ignores the * and $ wildcards, so it could miss a rule against us.
    """
    groups: dict[str, list[tuple[str, str]]] = {}
    names: list[str] = []
    in_rules = False
    for line in text.lstrip("\ufeff").splitlines():
        key, colon, value = line.partition("#")[0].partition(":")
        key, value = key.strip().lower(), value.strip()
        if not colon:
            continue
        if key == "user-agent":
            if in_rules:
                names, in_rules = [], False
            names.append(value.lower())
            groups.setdefault(value.lower(), [])
        elif key in ("allow", "disallow"):
            in_rules = True
            for name in names:
                groups[name].append((key, value))
    parts = urlsplit(url)
    path = unquote(f"{parts.path}?{parts.query}" if parts.query else parts.path)
    matches = [
        (len(rule), key == "allow")
        for key, rule in groups.get(ROBOTS_NAME, groups.get("*", []))
        if rule and _robots_match(unquote(rule), path)
    ]
    # The longest rule wins, and "allow" wins a tie.
    return max(matches, default=(0, True))[1]


def _robots_match(rule: str, path: str) -> bool:
    end = "$" if rule.endswith("$") else ""
    pattern = ".*".join(re.escape(part) for part in rule.removesuffix("$").split("*"))
    return re.match(pattern + end, path) is not None

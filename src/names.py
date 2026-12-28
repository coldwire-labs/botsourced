"""Turn an SEC filer name, such as "HUBSPOT INC", into the name that people know.

The SEC's index has names in capitals. The filing itself almost always has the usual spelling, so
that is where it is read. The words never change, only their capitals and the legal ending, so
the Candidate ID stays the same.
"""

import re
from collections import Counter
from collections.abc import Iterable

from src.collect_edgar import clean_line
from src.common import LEGAL_SUFFIXES, name_words

SMALL_WORDS = frozenset("a an and at by for in of on the to".split())
SUFFIX = rf"(?:,? (?:{'|'.join(sorted(LEGAL_SUFFIXES))})\b)"


def plain_name(filer: str, texts: Iterable[str]) -> tuple[str, list[str]]:
    """Return the name to show, and a line for the reviewer if it was changed."""
    words = name_words(filer)
    # A name with small letters is already as the company writes it.
    if not words or not filer.isupper():
        return filer, []
    written = _as_written(words, texts)
    name = written or _in_title_case(words)
    # The ID is made from these words, so a name that changes them can't be used.
    if name_words(name) != words or name == filer:
        return filer, []
    source = "as the filing writes it" if written else "CHECK: its capitals are a guess"
    return name, [f"SEC filer name: {clean_line(filer)}, shown as {name}, {source}."]


def _as_written(words: tuple[str, ...], texts: Iterable[str]) -> str:
    """Return the most common spelling. One followed by Inc or similar counts first."""
    pattern = re.compile(
        rf"(?<![\w.-])(?P<name>{r'[ ,]{1,2}'.join(map(re.escape, words))})(?P<end>{SUFFIX})?(?![\w-])",
        re.IGNORECASE,
    )
    formal: Counter[str] = Counter()
    bare: Counter[str] = Counter()
    for text in texts:
        for match in pattern.finditer(text.replace("\u2019", "'")):
            name, end = clean_line(match["name"]), match["end"] or ""
            # All in capitals, as on a cover page, says nothing. A small first letter can be an
            # ordinary word, such as "target".
            if (name + end).isupper() or not (end or name[0].isupper()):
                continue
            if end:
                formal[name] += 1
            elif not name.isupper():
                bare[name] += 1
    best = (formal or bare).most_common(1)
    return best[0][0] if best else ""


def _in_title_case(words: tuple[str, ...]) -> str:
    """Guess the capitals. Short words without a vowel, such as CVS, are probably initials."""
    shown = []
    for position, word in enumerate(words):
        if position and word in SMALL_WORDS:
            shown.append(word)
        elif not re.search(r"[aeiouy]", word) or any(c.isdigit() for c in word):
            shown.append(word.upper())
        else:
            shown.append(re.sub(r"(^|[-&/])([a-z])", lambda m: m[1] + m[2].upper(), word))
    return " ".join(shown)

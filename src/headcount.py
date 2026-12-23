"""Read the size of a layoff from text, with fixed rules. No LLM.

An 8-K gives its numbers only in prose. A number is used only if the text has a single clear
one. Ranges, upper limits and total staff numbers are refused, and so is a text with two
different numbers. A person still checks every number, against the sentence kept with it.
"""

import re
from dataclasses import dataclass

MAX_EMPLOYEES = 1_000_000
MAX_SENTENCE_LENGTH = 400

SENTENCE_END = re.compile(r"(?<=[.;!?])\s+(?=[A-Z])|\n")
# The sentence must be about cuts, not only about staff.
CUT = re.compile(
    r"\b(?:reduc|eliminat|terminat|lay(?:ing)?[ -]?off|laid off|layoff|cut|separat|sever"
    r"|displac|impact|affect|depart)",
    re.IGNORECASE,
)

NEWS_CUT = re.compile(
    r"\b(?:shed(?:s|ding)?|slash|ax(?:e[sd]?|ing)|let(?:s|ting)? go|job loss|downsiz|redundan)",
    re.IGNORECASE,
)

NUMBER = r"(?<![\w$.,])(?P<number>[0-9]{1,3}(?:,[0-9]{3})+|[0-9]{1,6})(?![\d.,]*\d)"
OF_ITS = r"(?: of (?:its|our|their|the company['\u2019]s)(?: (?:approximately )?[0-9][0-9,]*)?)?"
PEOPLE = r"(?:employees|workers|positions|roles|jobs|people|individuals|personnel|team members)"
COUNT = re.compile(
    rf"{NUMBER}{OF_ITS}(?P<words>(?: [a-z][\w./-]*){{0,3}}?) {PEOPLE}\b", re.IGNORECASE
)
# Words that show the number is not a count of people who lose their jobs.
OTHER_THING = frozenset(
    """
    percent million billion thousand hundred days weeks months years of to and or for from in by
    with its our their the open vacant unfilled new additional remaining locations sites
    """.split()
)

ADJECTIVE = (
    r"(?:(?:current|total|overall|entire|existing|global|worldwide|employee|full-time"
    r"|company-wide) ){0,3}"
)
STAFF = r"(?:workforce|headcount|employees|employee base|staff|personnel)"
OWNER = r"(?:its|our|the company['\u2019]s|the)"
PERCENT_NUMBER = r"(?<![\w$.,])(?P<number>[0-9]{1,3}(?:\.[0-9]{1,2})?) ?(?:%|percent\b)"
PERCENTS = (
    re.compile(rf"{PERCENT_NUMBER} of {OWNER} {ADJECTIVE}{STAFF}\b", re.IGNORECASE),
    re.compile(
        rf"\b{OWNER} {ADJECTIVE}{STAFF} by (?:(?:up to|approximately|about|roughly) ){{0,2}}"
        rf"(?:[0-9.]+ ?%? (?:to|and) )?{PERCENT_NUMBER}",
        re.IGNORECASE,
    ),
)

# What can come just before a number.
ABOUT = re.compile(
    r"(?:\b(?:approximately|about|roughly|around|nearly|an estimated|some|over|more than"
    r"|at least|a total of)|~)\s*$",
    re.IGNORECASE,
)
UNCLEAR = re.compile(
    r"(?:\b(?:up to|as many as|(?:fewer|less|no more) than|a maximum of|between)"
    r"|[0-9]\s*(?:%|percent)?\s*(?:to|and|or|-|\u2013|\u2014))\s*$",
    re.IGNORECASE,
)
TOTAL = re.compile(
    r"\b(?:(?:of|from) (?:its|our|their|the company['\u2019]s|the)(?: [\w-]+){0,2}"
    r"|(?:workforce|headcount|staff|base|team) (?:of|to)|from"
    r"|had|has|have|employs|employed|employ|employing)\s*$",
    re.IGNORECASE,
)
FROM_A_NUMBER = re.compile(r"\bfrom (?:approximately |about |roughly )?[0-9]", re.IGNORECASE)


@dataclass(frozen=True)
class Headcount:
    """The size of a layoff. At least one of the two numbers is set."""

    employees: int | None
    # 12.3% is 0.123.
    workforce_fraction: float | None
    # Where the numbers came from, word for word.
    sentences: tuple[str, ...]


def read_headcount(text: str) -> Headcount | None:
    """Return the one clear headcount, the one clear percentage, or None if there is neither."""
    counts: dict[int | None, str] = {}
    percents: dict[float | None, str] = {}
    for sentence in SENTENCE_END.split(text):
        if not CUT.search(sentence):
            continue
        for match in COUNT.finditer(sentence):
            if _is_count(match):
                counts.setdefault(_read_count(match), sentence)
        for pattern in PERCENTS:
            for match in pattern.finditer(sentence):
                percents.setdefault(_read_percent(match), sentence)
    employees = _only(counts)
    fraction = _only(percents)
    if employees is None and fraction is None:
        return None
    used = [counts[employees]] if employees is not None else []
    used += [percents[fraction]] if fraction is not None else []
    sentences = tuple(dict.fromkeys(sentence.strip()[:MAX_SENTENCE_LENGTH] for sentence in used))
    return Headcount(employees, fraction, sentences)


def find_number(text: str, number: float, is_percent: bool) -> tuple[str, bool] | None:
    """Return the sentence about job cuts that has this number, and whether it is exact.

    It is not exact if the text says "up to" or gives a range. A total number of staff is not
    a match. The text is a news page or press release, which uses more words for cuts.
    """
    if is_percent:
        written = rf"{re.escape(f'{number:g}')}(?:\.0)?"
        after = r" ?(?:%|percent\b|per cent\b)"
    else:
        written = rf"(?:{int(number):,}|{int(number)})"
        after = r"(?![\d.,]*\d)(?! ?(?:%|percent|per cent|million|billion))\b"
    pattern = re.compile(rf"(?<![\w$.,])(?P<number>{written}){after}", re.IGNORECASE)
    unclear = ""
    for sentence in SENTENCE_END.split(text):
        if not (CUT.search(sentence) or NEWS_CUT.search(sentence)):
            continue
        for match in pattern.finditer(sentence):
            before = _before(match)
            if not is_percent and TOTAL.search(before):
                continue
            shown = sentence.strip()[:MAX_SENTENCE_LENGTH]
            if not UNCLEAR.search(before):
                return shown, True
            unclear = unclear or shown
    return (unclear, False) if unclear else None


def _only[T](found: dict[T | None, str]) -> T | None:
    """Return the value if there is just one. An unclear value is None, so it spoils the rest."""
    return next(iter(found)) if len(found) == 1 else None


def _before(match: re.Match[str]) -> str:
    """Return the text before the number, without words such as "approximately"."""
    before = match.string[: match.start("number")]
    while (shorter := ABOUT.sub("", before)) != before:
        before = shorter
    return before


def _is_count(match: re.Match[str]) -> bool:
    """Tell whether a number counts people who lose their jobs, however unclear it is."""
    if OTHER_THING & set(match["words"].lower().split()):
        return False
    number = match["number"]
    if re.fullmatch(r"(?:19|20)[0-9]{2}", number):  # Probably a year.
        return False
    before = _before(match)
    if TOTAL.search(before):
        return False
    # "from 1,000 to 800 employees" says how many are left.
    return not (re.search(r"\bto\s*$", before) and FROM_A_NUMBER.search(before))


def _read_count(match: re.Match[str]) -> int | None:
    number = int(match["number"].replace(",", ""))
    if UNCLEAR.search(_before(match)) or not 1 <= number <= MAX_EMPLOYEES:
        return None
    return number


def _read_percent(match: re.Match[str]) -> float | None:
    number = float(match["number"])
    if UNCLEAR.search(_before(match)) or not 0.1 <= number <= 100:
        return None
    return round(number / 100, 4)

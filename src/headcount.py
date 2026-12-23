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


# For numbers of job cuts in the US. Case matters: "us" is a word, and states have capitals.
BARE_NUMBER = re.compile(
    r"(?<![\w$.,])(?P<number>[0-9]{1,3}(?:,[0-9]{3})+|[0-9]{1,6})(?![\d.,]*\d)"
)
MONTH_BEFORE = re.compile(
    r"\b(?:Jan|Feb|Mar|Apr|May|June?|July?|Aug|Sept?|Oct|Nov|Dec)[a-z]*\.? $"
)
US = r"(?:U\.S\.(?:A\.)?|USA?\b|United States\b)"
# "in the U.S. and Canada" is more than the US.
ONLY = r"(?!,? (?:and|or) (?:the )?[A-Z])"
STATES = (
    "Alabama|Alaska|Arizona|Arkansas|California|Colorado|Connecticut|Delaware|Florida|Georgia"
    "|Hawaii|Idaho|Illinois|Indiana|Iowa|Kansas|Kentucky|Louisiana|Maine|Maryland|Massachusetts"
    "|Michigan|Minnesota|Mississippi|Missouri|Montana|Nebraska|Nevada|New Hampshire|New Jersey"
    "|New Mexico|New York|North Carolina|North Dakota|Ohio|Oklahoma|Oregon|Pennsylvania"
    "|Rhode Island|South Carolina|South Dakota|Tennessee|Texas|Utah|Vermont|Virginia|Washington"
    "|West Virginia|Wisconsin|Wyoming|District of Columbia"
)
PLACE = (
    r"(?<!based )(?<!headquartered )\b(?:"
    rf"(?:[Ii]n|[Aa]cross|[Tt]hroughout|[Ww]ithin) (?:the )?{US}{ONLY}(?!-based)"
    rf"|(?:[Ii]n|[Aa]t|[Aa]cross|[Ff]rom) (?:[\w.&'-]+,? ){{0,5}}?(?:{STATES})\b(?!-based))"
)
IN_US_PLACE = re.compile(PLACE)
IN_US = re.compile(
    rf"{PLACE}|\b(?:{US}(?:-based)?|American) (?:[\w-]+ ){{0,2}}"
    r"(?:employees|workers|jobs|positions|roles|staff|workforce|team members|personnel)\b"
)
# "300 of them in the U.S.", with no word such as jobs.
BARE_IN_US = re.compile(rf"(?: of (?:them|those|these|which))?,?(?: are| were| will be)? {PLACE}")
WORLDWIDE = re.compile(
    r"\b(?:worldwide|global(?:ly)?|international(?:ly)?|(?:around|across) the (?:world|globe))\b",
    re.IGNORECASE,
)
NOT_THE_PLACE = re.compile(
    rf"{WORLDWIDE.pattern}|\b(?:includ|such as|some|most|many|part of|outside)", re.IGNORECASE
)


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


def find_us_numbers(text: str) -> dict[int, tuple[str, bool]]:
    """Return each number of job cuts that the text places in the US.

    Each comes with its sentence, and whether it is exact. The words that place it must be next
    to it, with no other count between them, so "1,500 jobs worldwide, 300 of them in the U.S."
    gives only 300. A state's name counts too. A person still confirms the figure.
    """
    found: dict[int, tuple[str, bool]] = {}
    for sentence in SENTENCE_END.split(text):
        if not (CUT.search(sentence) or NEWS_CUT.search(sentence)):
            continue
        numbers = [match for match in BARE_NUMBER.finditer(sentence) if _may_be_count(match)]
        for position, match in enumerate(numbers):
            start = numbers[position - 1].end() if position else 0
            later = numbers[position + 1].start() if position + 1 < len(numbers) else None
            before, after = sentence[start : match.start()], sentence[match.end() : later]
            count = COUNT.match(sentence, match.start())
            is_people = bool(count and _is_count(count)) or bool(BARE_IN_US.match(after))
            number = int(match["number"].replace(",", ""))
            if not is_people or not 1 <= number <= MAX_EMPLOYEES or TOTAL.search(_before(match)):
                continue
            if _is_us(before, after):
                is_exact = not UNCLEAR.search(_before(match))
                old = found.get(number)
                if old is None or (is_exact and not old[1]):
                    found[number] = (sentence.strip()[:MAX_SENTENCE_LENGTH], is_exact)
    return found


def _may_be_count(match: re.Match[str]) -> bool:
    """Leave out years, days of a month and percentages."""
    before, after = match.string[: match.start()], match.string[match.end() :]
    is_year = re.fullmatch(r"(?:19|20)[0-9]{2}", match["number"])
    return not (is_year or MONTH_BEFORE.search(before) or re.match(r" ?(?:%|percent)", after))


def _is_us(before: str, after: str) -> bool:
    """Tell whether the words around a number, up to the next count, place it in the US."""
    place = IN_US.search(after)
    if place and not NOT_THE_PLACE.search(after[: place.start()]):
        return True
    places = list(IN_US_PLACE.finditer(before))
    return bool(
        places
        and not WORLDWIDE.search(before[places[-1].end() :])
        and not WORLDWIDE.search(after)
    )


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

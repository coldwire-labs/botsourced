"""Collect news leads from the GDELT DOC 2.0 API: people-first statements, and AI layoffs.

GDELT is a bonus source. EDGAR and WARN cover layoffs, so a search that fails here is a
warning and must not make the pipeline fail.

Results are leads, not evidence. GDELT searches the full text of an article but returns
only its headline, so a match does not show that a company said or did anything. The
search that matched never decides whether a layoff was related to AI.

Everything downloaded is treated as untrusted and validated before it is returned.
Article pages are never opened here.

    python -m src.collect_gdelt 2026-12-20 2026-12-22 "Known Company Inc"
"""

import http.client
import ipaddress
import json
import re
import sys
import time
import urllib.error
import urllib.request
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from datetime import time as day_time
from typing import Any
from urllib.parse import urlencode, urlsplit

from src import config
from src.collect_edgar import NoRedirects, clean_line

STATEMENT = "statement"
LAYOFF = "layoff"
FILTERS = "sourcecountry:US sourcelang:english"

MAX_URL_LENGTH = 2_000
MAX_TITLE_LENGTH = 500
MAX_NAME_LENGTH = 200
# GDELT's shortest search window is 15 minutes, so a shorter one than this can't be halved.
MIN_SPLIT = timedelta(minutes=30)
# With this many bad articles, outnumbering the good ones, the format has probably changed.
MANY_REJECTIONS = 10
READ_CHUNK_BYTES = 65_536

SEEN_DATE = re.compile(r"[0-9]{8}T[0-9]{6}Z")
HOSTNAME = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]")
PRIVATE_SUFFIXES = (".local", ".localhost", ".internal", ".lan", ".home", ".test", ".invalid")

LEGAL_SUFFIXES = frozenset(
    "inc incorporated corp corporation co company llc llp lp ltd limited plc".split()
)
# A headline name with any of these words is not one company's name.
NOT_A_COMPANY = frozenset(
    """
    a ai all america american an another announces are as at big biggest both breaking bosses
    business businesses ceo ceos chief city companies company confirms could council county
    department district economy employees employer employers executives exclusive factory federal
    firm firms former giant giants global government governor here his hospital how hundreds in
    industry is it its latest layoffs local major maker manufacturer many mass may mayor media
    more most new news now officials one opinion our over plans plant president report reports
    retailer school schools several she he some startup startups state states tech thousands
    the their these they this to top trump two university update us u.s wall watch we what when
    where which white why will workers world you your
    alabama alaska arizona arkansas california colorado connecticut delaware florida georgia
    hawaii idaho illinois indiana iowa kansas kentucky louisiana maine maryland massachusetts
    michigan minnesota mississippi missouri montana nebraska nevada ohio oklahoma oregon
    pennsylvania tennessee texas utah vermont virginia washington wisconsin wyoming
    january february march april may june july august september october november december
    """.split()
)

_WORD = r"[a-z]?[A-Z0-9][\w.&'\u2019-]*"
_NAME = rf"(?P<name>{_WORD}(?: (?:&|{_WORD})){{0,4}}?)"
_LEAD_IN = r"(?:(?:is|will|plans|planning|set|reportedly|expected|preparing|to) ){0,4}"
_JOBS = r"(?:jobs|workers|employees|staff|staffers|positions|roles|workforce|headcount)"
_LAYOFF_ACTION = (
    rf"{_LEAD_IN}(?:lay off|lays off|laying off|laid off"
    rf"|(?:cut|cuts|cutting|slash|slashes|slashing|eliminate|eliminates|eliminating|axe|axes)"
    rf" (?:[\w,.%$]+ ){{0,4}}{_JOBS}"
    rf"|(?:announce|announces|announced|confirm|confirms|confirmed) (?:[\w,.%]+ ){{0,3}}"
    rf"(?:layoffs|job cuts))"
)
_EXECUTIVE = r"(?:CEO|chief executive|chief people officer|CHRO)"
HEADLINE = re.compile(rf"{_NAME} (?i:{_LAYOFF_ACTION}|{_EXECUTIVE})\b")


@dataclass(frozen=True)
class Query:
    """One search. The kind says what sort of lead its results are."""

    name: str
    kind: str
    terms: str

    @property
    def text(self) -> str:
        return f"{self.terms} {FILTERS}"


# GDELT does not allow nested ORs, so each query has one OR group.
QUERIES = (
    Query(
        "statement-people",
        STATEMENT,
        '("our greatest asset" OR "people first company" OR "invest in our people"'
        ' OR "value our employees")',
    ),
    Query(
        "statement-replace",
        STATEMENT,
        '("human workers" OR "not replace people" OR "not replace workers"'
        ' OR "not replace employees" OR "not replace humans")',
    ),
    Query(
        "layoff-ai",
        LAYOFF,
        'layoffs ("artificial intelligence" OR automation OR "AI agents" OR "replaced by AI")',
    ),
)
KINDS = {query.name: query.kind for query in QUERIES}


class GdeltError(Exception):
    """A search could not be read, so nothing from that request is returned."""


class RequestLimitError(GdeltError):
    """The run has used all its requests."""


class InvalidArticleError(ValueError):
    """An article failed validation and must be skipped."""


class UnusableArticleError(InvalidArticleError):
    """An article is well formed but no use to us, so it says nothing about the format."""


@dataclass(frozen=True)
class Article:
    """A validated article. seen_at is when GDELT saw it, not when it was published."""

    title: str
    url: str
    domain: str
    seen_at: datetime
    company: str
    # "known" if the name was supplied by the caller, "headline" if read from the title.
    company_match: str
    queries: tuple[str, ...]

    @property
    def kinds(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(KINDS[name] for name in self.queries))


@dataclass(frozen=True)
class Rejection:
    """An article that was skipped, and why."""

    source: str
    reason: str


@dataclass(frozen=True)
class QueryWarning:
    """A search that could not be read. The run carries on without it."""

    query: str
    reason: str


@dataclass
class CollectResult:
    """Everything one collection run found. Warnings must not make the pipeline fail."""

    articles: list[Article] = field(default_factory=list)
    rejections: list[Rejection] = field(default_factory=list)
    warnings: list[QueryWarning] = field(default_factory=list)
    # Windows with more articles than GDELT returned, or that were never searched.
    gaps: list[str] = field(default_factory=list)
    request_count: int = 0
    # True if GDELT did not answer any of the queries, so nothing was searched.
    every_query_failed: bool = False


# Downloading


class GdeltClient:
    """Sends one search at a time, within limits on pace, count, size and time."""

    def __init__(
        self,
        open_url: Callable[..., Any] | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._open_url = open_url or urllib.request.build_opener(NoRedirects).open
        self._clock = clock
        self._sleep = sleep
        self._next_start: float | None = None
        self.request_count = 0

    def search(self, query: Query, start: datetime, end: datetime) -> bytes:
        """Return the response to a search, retrying temporary failures."""
        parameters = {
            "query": query.text,
            "mode": "artlist",
            "format": "json",
            "maxrecords": config.GDELT_MAX_RECORDS,
            "sort": "datedesc",
            "startdatetime": f"{start:%Y%m%d%H%M%S}",
            "enddatetime": f"{end:%Y%m%d%H%M%S}",
        }
        url = f"{config.GDELT_URL}?{urlencode(parameters)}"
        for attempt in range(1, config.GDELT_MAX_ATTEMPTS + 1):
            try:
                return self._request(url)
            except urllib.error.HTTPError as error:
                error.close()
                if error.code != 429 and error.code < 500:
                    raise GdeltError(f"HTTP {error.code}") from error
                failure: Exception = error
            except (OSError, http.client.HTTPException) as error:
                failure = error
            if attempt < config.GDELT_MAX_ATTEMPTS:
                self._sleep(config.GDELT_BACKOFF_SECONDS * 2 ** (attempt - 1))
        raise GdeltError(f"Gave up after {attempt} attempts: {failure}") from failure

    def _request(self, url: str) -> bytes:
        if self.request_count >= config.GDELT_MAX_REQUESTS_PER_RUN:
            raise RequestLimitError(f"reached {config.GDELT_MAX_REQUESTS_PER_RUN} requests")
        if self._next_start is not None and (delay := self._next_start - self._clock()) > 0:
            self._sleep(delay)
        self.request_count += 1
        try:
            return self._download(url)
        finally:
            # Counted from the end of a request, so a slow one still leaves a full pause.
            self._next_start = self._clock() + config.GDELT_SECONDS_BETWEEN_REQUESTS

    def _download(self, url: str) -> bytes:
        deadline = self._clock() + config.GDELT_DOWNLOAD_SECONDS
        request = urllib.request.Request(url, headers={"User-Agent": config.GDELT_USER_AGENT})
        body = bytearray()
        with self._open_url(request, timeout=config.GDELT_TIMEOUT_SECONDS) as response:
            # read1 returns after one network read, so a slow download still meets the deadline.
            while chunk := response.read1(READ_CHUNK_BYTES):
                body += chunk
                if len(body) > config.GDELT_MAX_BYTES:
                    raise GdeltError(f"response over {config.GDELT_MAX_BYTES} bytes")
                if self._clock() > deadline:
                    raise GdeltError(f"took over {config.GDELT_DOWNLOAD_SECONDS} seconds")
            expected = response.headers.get("Content-Length")
        if expected and expected.isdigit() and len(body) < int(expected):
            raise http.client.IncompleteRead(bytes(body), int(expected) - len(body))
        return bytes(body)


def parse_response(body: bytes) -> list[Any]:
    """Return the articles in a response. GDELT can send an error as text with HTTP 200."""
    try:
        text = body.decode("utf-8-sig")
        # Titles can hold raw control characters, which are removed during validation.
        data = json.loads(text, strict=False)
    except (ValueError, RecursionError) as error:
        excerpt = clean_line(body[:500].decode("utf-8", "replace"))[:200]
        raise GdeltError(f"response is not JSON: {excerpt or 'empty'}") from error
    if data == {}:
        return []
    if not isinstance(data, dict) or not isinstance(data.get("articles"), list):
        raise GdeltError("JSON does not have a list of articles")
    return data["articles"]


# Validating


def parse_url(value: Any) -> tuple[str, str]:
    """Return an https URL and its hostname."""
    if not isinstance(value, str) or not value:
        raise InvalidArticleError("URL is missing")
    if len(value) > MAX_URL_LENGTH:
        raise InvalidArticleError("URL is too long")
    if not re.fullmatch(r"[!-~]+", value):
        raise InvalidArticleError("URL has spaces, control or non-ASCII characters")
    try:
        parts = urlsplit(value)
        host, port = parts.hostname or "", parts.port
    except ValueError as error:
        raise InvalidArticleError("URL is not valid") from error
    if parts.scheme == "http":
        raise UnusableArticleError("URL is http, not https")
    if parts.scheme != "https":
        raise InvalidArticleError("URL is not https")
    if parts.username is not None or port not in (None, 443) or "\\" in value:
        raise InvalidArticleError("URL has login details, a port or a backslash")
    if not _is_public_name(host):
        raise InvalidArticleError("URL host is not a public domain name")
    return value, host


def _is_public_name(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return False
    except ValueError:
        return bool(HOSTNAME.fullmatch(host)) and not host.endswith(PRIVATE_SUFFIXES)


def check_domain(value: Any, host: str) -> str:
    """Return the host without www, if GDELT's domain for the article agrees with it."""
    domain = value.strip().lower().removeprefix("www.") if isinstance(value, str) else ""
    if not HOSTNAME.fullmatch(domain):
        raise InvalidArticleError("domain is missing or not valid")
    if host != domain and not host.endswith(f".{domain}"):
        raise InvalidArticleError("domain does not match the URL")
    return host.removeprefix("www.")


def parse_title(value: Any) -> str:
    """Return a cleaned title."""
    title = clean_line(value) if isinstance(value, str) else ""
    if not title:
        raise InvalidArticleError("title is missing")
    if len(title) > MAX_TITLE_LENGTH:
        raise InvalidArticleError("title is too long")
    return title


def parse_seen(value: Any, start: datetime, end: datetime) -> datetime:
    """Parse GDELT's YYYYMMDDTHHMMSSZ time, which must be inside the search window."""
    if not isinstance(value, str) or not SEEN_DATE.fullmatch(value):
        raise InvalidArticleError("date is missing or not YYYYMMDDTHHMMSSZ")
    try:
        seen = datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
    except ValueError as error:
        raise InvalidArticleError("date does not exist") from error
    if not start <= seen <= end:
        raise InvalidArticleError("date is outside the search window")
    return seen


# Matching companies


def name_words(name: str) -> tuple[str, ...]:
    """Return a company name's words in lower case, without legal suffixes such as Inc."""
    name = re.sub(r"/[A-Za-z]{2,3}/?$", "", clean_line(name)).replace("\u2019", "'")
    words = [word.strip(".").lower() for word in re.split(r"[\s,()]+", name)]
    words = [word for word in words if word]
    while len(words) > 1 and words[-1].replace(".", "") in LEGAL_SUFFIXES:
        words.pop()
    return tuple(words)


class CompanyMatcher:
    """Finds the one company a title is about, or none if that is not clear."""

    def __init__(self, known: Iterable[str] = ()) -> None:
        self._known: dict[tuple[str, ...], str] = {}
        for name in known:
            words = name_words(name)
            if words and len(name) <= MAX_NAME_LENGTH:
                self._known.setdefault(words, clean_line(name))
        self._patterns = {words: _name_pattern(words) for words in self._known}

    def match(self, title: str) -> tuple[str, str] | None:
        """Return the company and how it was matched: "known" or "headline"."""
        text = _tidy_punctuation(title)
        # The headline's own subject beats a known name that is only part of it or is
        # mentioned later: "Acme Foods to lay off 90" is not about a known "Acme Inc".
        if name := _headline_name(text):
            known = self._known.get(name_words(name))
            return (known, "known") if known else (name, "headline")
        found = [words for words, pattern in self._patterns.items() if _named(pattern, text)]
        longest = [w for w in found if not any(w != o and _contains(o, w) for o in found)]
        return (self._known[longest[0]], "known") if len(longest) == 1 else None


def _name_pattern(words: tuple[str, ...]) -> re.Pattern[str]:
    name = r"[\s,.]+".join(re.escape(word) for word in words)
    # Very short names, such as GE, must be in capitals to count.
    short = len(words) == 1 and len(words[0]) < 4
    flags = re.NOFLAG if short else re.IGNORECASE
    return re.compile(rf"(?<![\w-]){name.upper() if short else name}(?![\w-]|\.\w)", flags)


def _named(pattern: re.Pattern[str], text: str) -> bool:
    """Whether the name appears as a name: "Target", not "target", but also "eBay"."""
    return any(re.search(r"[A-Z0-9]", match[0][:2]) for match in pattern.finditer(text))


def _contains(longer: tuple[str, ...], shorter: tuple[str, ...]) -> bool:
    size = len(shorter)
    return any(longer[i : i + size] == shorter for i in range(len(longer) - size + 1))


def _tidy_punctuation(title: str) -> str:
    """Undo GDELT's spaces around punctuation, such as "Acme ' s" and "Acme , Inc ."."""
    text = title.replace("\u2019", "'")
    text = re.sub(r" (?=[,.:;%?!])", "", text)
    return re.sub(r" ?' ?s\b", "'s", text)


def _headline_name(text: str) -> str | None:
    """Return the company that starts a headline such as "Acme to lay off 200 workers"."""
    match = HEADLINE.match(text)
    if not match:
        return None
    name = match["name"].removesuffix("'s").rstrip(".'-&")
    words = {word.strip(".'").lower().removesuffix("'s") for word in name.split()}
    if words & NOT_A_COMPANY or not re.search(r"[A-Za-z]", name) or len(name) < 2:
        return None
    return name if len(name) <= MAX_NAME_LENGTH else None


# Collecting


def validate(
    raw: Any, query: Query, start: datetime, end: datetime, matcher: CompanyMatcher
) -> Article:
    """Return a validated article, or raise InvalidArticleError."""
    if not isinstance(raw, dict):
        raise InvalidArticleError("article is not an object")
    title = parse_title(raw.get("title"))
    seen_at = parse_seen(raw.get("seendate"), start, end)
    url, host = parse_url(raw.get("url"))
    domain = check_domain(raw.get("domain"), host)
    matched = matcher.match(title)
    if not matched:
        raise UnusableArticleError("no single company matched in the title")
    return Article(title, url, domain, seen_at, *matched, (query.name,))


def collect(
    start: datetime,
    end: datetime,
    known_companies: Iterable[str] = (),
    client: GdeltClient | None = None,
    now: datetime | None = None,
) -> CollectResult:
    """Return the articles GDELT saw from start to end, both with a time zone.

    A search that fails is listed in the result's warnings and the others are kept.
    The pipeline must log warnings and carry on, even if every query failed.
    """
    now = now or datetime.now(UTC)
    start = start.astimezone(UTC).replace(microsecond=0)
    end = min(end, now).astimezone(UTC).replace(microsecond=0)
    if start >= end:
        raise ValueError(f"start {start} is not before end {end}")
    if start < now - timedelta(days=config.GDELT_WINDOW_DAYS):
        raise ValueError(f"start is over {config.GDELT_WINDOW_DAYS} days ago")
    client = client or GdeltClient()
    matcher = CompanyMatcher(known_companies)
    result = CollectResult()
    articles: dict[str, Article] = {}
    rejections: dict[tuple[str, str], None] = {}
    answered: set[str] = set()
    # Every query gets its first request before any full window is split.
    windows = deque((query, start, end) for query in QUERIES)
    while windows:
        query, first, last = windows.popleft()
        try:
            raw = parse_response(client.search(query, first, last))
            found, skipped = _validate_all(raw, query, first, last, matcher)
        except RequestLimitError as error:
            result.gaps.append(f"{_label(query, first, last)}: not searched, {error}")
            continue
        except Exception as error:  # Any error, even a bug, must not lose the other queries.
            reason = clean_line(f"{type(error).__name__}: {error}")[:300]
            result.warnings.append(QueryWarning(_label(query, first, last), reason))
            continue
        answered.add(query.name)
        for article in found:
            _merge(articles, article)
        rejections.update(dict.fromkeys(skipped))
        if len(raw) >= config.GDELT_MAX_RECORDS:
            if last - first < MIN_SPLIT:
                result.gaps.append(f"{_label(query, first, last)}: more articles than returned")
                continue
            middle = first + timedelta(seconds=(last - first).total_seconds() // 2)
            windows += [(query, first, middle), (query, middle, last)]
    result.articles = list(articles.values())
    result.rejections = [Rejection(*rejection) for rejection in rejections]
    result.request_count = client.request_count
    result.every_query_failed = not answered
    return result


def _label(query: Query, start: datetime, end: datetime) -> str:
    return f"{query.name} {start:%Y-%m-%dT%H:%M:%SZ} to {end:%Y-%m-%dT%H:%M:%SZ}"


def _merge(articles: dict[str, Article], article: Article) -> None:
    """Add an article, or add its query to the copy already found."""
    earlier = articles.get(article.url)
    if not earlier:
        articles[article.url] = article
    elif article.queries[0] not in earlier.queries:
        articles[article.url] = replace(earlier, queries=earlier.queries + article.queries)


def _validate_all(
    raw_articles: list[Any], query: Query, start: datetime, end: datetime, matcher: CompanyMatcher
) -> tuple[list[Article], list[tuple[str, str]]]:
    articles: list[Article] = []
    rejections: list[tuple[str, str]] = []
    invalid: list[str] = []
    for raw in raw_articles:
        try:
            articles.append(validate(raw, query, start, end, matcher))
        except InvalidArticleError as error:
            rejections.append((_describe(raw), str(error)))
            if not isinstance(error, UnusableArticleError):
                invalid.append(str(error))
    if len(invalid) >= MANY_REJECTIONS and len(invalid) > len(raw_articles) - len(invalid):
        raise GdeltError(f"{len(invalid)} articles are not valid, the first because: {invalid[0]}")
    return articles, rejections


def _describe(raw: Any) -> str:
    fields = (raw.get("url"), raw.get("title")) if isinstance(raw, dict) else ()
    return " ".join(clean_line(value[:1_000])[:150] for value in fields if isinstance(value, str))


def main(arguments: list[str]) -> int:
    """Print articles as JSON lines, and problems to stderr. Writes no files.

    Returns 1 only if every query failed. Fewer failures are warnings.
    """
    try:
        first, last = (date.fromisoformat(value) for value in arguments[:2])
        start = datetime.combine(first, day_time.min, UTC)
        end = datetime.combine(last, day_time.max, UTC)
        result = collect(start, end, arguments[2:])
    except ValueError as error:
        usage = "usage: python -m src.collect_gdelt START END [KNOWN_COMPANY ...]"
        print(f"{usage} ({error})", file=sys.stderr)
        return 2
    for article in result.articles:
        print(json.dumps(asdict(article) | {"kinds": article.kinds}, default=str))
    for rejection in result.rejections:
        print(f"skipped {rejection.source}: {rejection.reason}", file=sys.stderr)
    for gap in result.gaps:
        print(f"gap {gap}", file=sys.stderr)
    for warning in result.warnings:
        print(f"WARNING {warning.query}: {warning.reason}", file=sys.stderr)
    print(f"requests sent: {result.request_count}", file=sys.stderr)
    if result.every_query_failed:
        print("FAILED: GDELT did not answer any query", file=sys.stderr)
    return 1 if result.every_query_failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

"""Collect layoff events from SEC EDGAR 8-K and 6-K filings in the daily index.

8-K Item 2.05 is "Costs Associated with Exit or Disposal Activities". It covers most large
layoffs, but also closures without layoffs. Items 2.02, 7.01 and 8.01, and every 6-K, can be
about anything, so those are kept only if one sentence gives the size of a new layoff. A result
is a lead and not proof of a layoff.

A press release is often an exhibit, so each filing's EX-99 documents are read too.

Everything downloaded is treated as untrusted and validated before it is returned.
"""

import html
import http.client
import json
import re
import time
import unicodedata
import urllib.error
import urllib.request
from collections.abc import Callable, Collection, Iterator
from dataclasses import dataclass, field
from datetime import date, timedelta
from html.parser import HTMLParser
from typing import Any

from src import config
from src.headcount import find_layoff_sentences, read_headcount

FORM_TYPES = ("8-K", "6-K")
ITEM_NUMBER = "2.05"
INDEX_COLUMNS = "CIK|Company Name|Form Type|Date Filed|File Name"

MAX_NAME_LENGTH = 200
MAX_EXCERPT_LENGTH = 5_000
MAX_INDEX_BYTES = 20_000_000
MAX_HEADER_BYTES = 1_000_000
# Pictures come after the documents, so reading stops there.
PICTURES = b"<TYPE>GRAPHIC"
READ_CHUNK_BYTES = 65_536

SUBMISSIONS_URL = re.compile(r"https://data\.sec\.gov/submissions/CIK[0-9]{10}\.json")
MASTER_NAME = re.compile(r"master\.([0-9]{8})\.idx")
FILING_PATH = re.compile(r"edgar/data/([0-9]{1,10})/([0-9]{10}-[0-9]{2}-[0-9]{6})\.txt")
SAFE_FILENAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]+)+")

DOCUMENT = re.compile(r"<DOCUMENT>(.*?)<TEXT>(.*?)</TEXT>\s*</DOCUMENT>", re.DOTALL)

# A heading starts a line. "Item 2.05 of this report..." is a cross-reference.
NOT_A_REFERENCE = r"(?!\s+(?:of|above|below|is|are|shall|in|to|hereof|herein)\b)"
ITEM_HEADING = re.compile(
    rf"^items?\s+{re.escape(ITEM_NUMBER)}(?![0-9]){NOT_A_REFERENCE}", re.IGNORECASE | re.MULTILINE
)
SECTION_END = re.compile(
    rf"^(?:items?\s+[0-9]\.[0-9]{{2}}(?![0-9]){NOT_A_REFERENCE}"
    r"|signatures?[ .:]*$"
    r"|pursuant to the requirements of the securities exchange act)",
    re.IGNORECASE | re.MULTILINE,
)
ITEM_TITLE = re.compile(
    r"[\s.:\-\u2013\u2014]*costs?\s+associated\s+with\s+exit\s+or\s+disposal\s+activities[\s.:]*",
    re.IGNORECASE,
)


class EdgarError(Exception):
    """EDGAR could not be read. The run must stop instead of returning partial results."""


class NotFoundError(EdgarError):
    """EDGAR returned 404 for a URL."""


class TooBigError(EdgarError):
    """A file is over its size limit."""


class InvalidFilingError(ValueError):
    """One filing or index row failed validation and must be skipped."""


@dataclass(frozen=True)
class IndexRow:
    """An 8-K or 6-K row from a daily master index, already validated."""

    form: str
    company: str
    cik: str
    filing_date: date
    accession: str


@dataclass(frozen=True)
class Filing:
    """An 8-K or 6-K that may announce a layoff."""

    form: str
    company: str
    cik: str
    filing_date: date
    accession: str
    # The document that the excerpt comes from.
    url: str
    # Item 2.05, or the sentences that give the size of the layoff.
    excerpt: str
    # The URL and text of the filing itself and of each press release in it.
    pages: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class Rejection:
    """A filing or index row that was skipped, and why."""

    source: str
    reason: str


@dataclass
class CollectResult:
    """Everything one collection run found."""

    filings: list[Filing] = field(default_factory=list)
    rejections: list[Rejection] = field(default_factory=list)
    # Weekdays with no index: a federal holiday, or an index not published yet.
    missing_days: list[date] = field(default_factory=list)
    # Days whose filings were all read.
    days_read: list[date] = field(default_factory=list)
    # Why reading stopped early, if it did. The days before that are complete.
    failure: EdgarError | None = None


class NoRedirects(urllib.request.HTTPRedirectHandler):
    """Refuse redirects, so every request stays on sec.gov and is rate limited."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


class EdgarClient:
    """Fetches EDGAR files one at a time, inside the SEC's fair access limits."""

    def __init__(
        self,
        open_url: Callable[..., Any] | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._open_url = open_url or urllib.request.build_opener(NoRedirects).open
        self._clock = clock
        self._sleep = sleep
        self._next_start = 0.0
        self.request_count = 0

    def get(self, path: str, max_bytes: int, stop_after: bytes | None = None) -> str:
        """Return the text at a path under Archives, retrying temporary failures.

        With stop_after, reading ends once that marker has been downloaded.
        """
        return self._get(config.SEC_ARCHIVES_URL + path, max_bytes, stop_after)

    def get_data(self, url: str, max_bytes: int) -> str:
        """Return the list of companies, or the list of one company's filings."""
        if url != config.SEC_COMPANIES_URL and not SUBMISSIONS_URL.fullmatch(url):
            raise EdgarError("Not one of the SEC addresses that this project reads")
        return self._get(url, max_bytes, None)

    def _get(self, url: str, max_bytes: int, stop_after: bytes | None) -> str:
        for attempt in range(1, config.SEC_MAX_ATTEMPTS + 1):
            try:
                return _decode(self._request(url, max_bytes, stop_after))
            except urllib.error.HTTPError as error:
                error.close()
                if error.code == 404:
                    raise NotFoundError(f"HTTP 404 for {url}") from error
                if error.code != 429 and error.code < 500:
                    raise EdgarError(f"HTTP {error.code} for {url}") from error
                failure: Exception = error
            except (OSError, http.client.HTTPException) as error:
                failure = error
            if attempt < config.SEC_MAX_ATTEMPTS:
                self._sleep(config.SEC_BACKOFF_SECONDS * 2 ** (attempt - 1))
        raise EdgarError(f"Gave up on {url} after {attempt} attempts: {failure}") from failure

    def _request(self, url: str, max_bytes: int, stop_after: bytes | None) -> bytes:
        self._wait_for_turn()
        self.request_count += 1
        request = urllib.request.Request(url, headers={"User-Agent": config.SEC_USER_AGENT})
        with self._open_url(request, timeout=config.SEC_TIMEOUT_SECONDS) as response:
            return _read_body(response, url, max_bytes, stop_after)

    def _wait_for_turn(self) -> None:
        delay = self._next_start - self._clock()
        if delay > 0:
            self._sleep(delay)
        self._next_start = self._clock() + 1 / config.SEC_MAX_REQUESTS_PER_SECOND


def _read_body(response: Any, url: str, max_bytes: int, stop_after: bytes | None) -> bytes:
    body = bytearray()
    while chunk := response.read(READ_CHUNK_BYTES):
        # The marker may straddle two chunks, so search a little before the new one.
        search_from = max(0, len(body) - len(stop_after or b""))
        body += chunk
        if stop_after and (found := body.find(stop_after, search_from)) >= 0:
            return bytes(body[: found + len(stop_after)])
        if len(body) > max_bytes:
            raise TooBigError(f"Response over {max_bytes} bytes: {url}")
    expected = response.headers.get("Content-Length")
    if expected and expected.isdigit() and len(body) < int(expected):
        raise http.client.IncompleteRead(bytes(body), int(expected) - len(body))
    return bytes(body)


def _decode(body: bytes) -> str:
    try:
        return body.decode("utf-8")
    except UnicodeDecodeError:
        return body.decode("cp1252", errors="replace")


def failure_kind(error: BaseException) -> str:
    """Return a short code for the public log: "HTTP 403", "timeout" or an error type's name.

    It looks for the first cause, and never uses a message, which can hold a URL or page text.
    """
    while True:
        if isinstance(error, urllib.error.HTTPError):
            return f"HTTP {error.code}"
        if isinstance(error, TimeoutError):
            return "timeout"
        cause = error.__cause__
        if isinstance(error, urllib.error.URLError) and isinstance(error.reason, BaseException):
            cause = error.reason
        if cause is None:
            return type(error).__name__
        error = cause


def collect(
    start: date,
    end: date,
    client: EdgarClient | None = None,
    skip: Collection[date] = (),
) -> CollectResult:
    """Return the filings that may announce a layoff, filed from start to end, inclusive.

    Days in skip are not read. Raises EdgarError if EDGAR cannot be read at all. If it fails
    after the first day, the days that were read are kept. A single bad filing is skipped and
    listed in the result's rejections.
    """
    if start > end:
        raise ValueError(f"start {start} is after end {end}")
    client = client or EdgarClient()
    result = CollectResult()
    published = _published_days(client, start, end)
    seen: set[str] = set()
    for day in _days(start, end):
        if day in skip:
            continue
        if day not in published:
            if day.weekday() < 5:
                result.missing_days.append(day)
            continue
        try:
            filings, rejections = _read_day(client, day, (start, end), seen)
        except EdgarError as error:
            if not result.days_read:
                raise
            result.failure = error
            break
        result.filings += filings
        result.rejections += rejections
        result.days_read.append(day)
    return result


def _read_day(
    client: EdgarClient, day: date, window: tuple[date, date], seen: set[str]
) -> tuple[list[Filing], list[Rejection]]:
    index = client.get(f"{_quarter_path(day)}master.{day:%Y%m%d}.idx", MAX_INDEX_BYTES)
    rows, rejections = parse_index(index, *window)
    filings: list[Filing] = []
    for row in rows:
        # A filing with several co-registrants is listed once for each of them.
        if row.accession in seen:
            continue
        seen.add(row.accession)
        try:
            filing = _fetch_filing(client, row)
        except (InvalidFilingError, NotFoundError, TooBigError) as error:
            rejections.append(Rejection(row.accession, clean_line(str(error))[:300]))
            continue
        if filing:
            filings.append(filing)
    return filings, rejections


def _days(start: date, end: date) -> Iterator[date]:
    for offset in range((end - start).days + 1):
        yield start + timedelta(days=offset)


def _quarter_path(day: date) -> str:
    return f"edgar/daily-index/{day.year}/QTR{(day.month - 1) // 3 + 1}/"


def _published_days(client: EdgarClient, start: date, end: date) -> set[date]:
    """Return the days that have a master index, from each quarter's listing."""
    paths = list(dict.fromkeys(_quarter_path(day) for day in _days(start, end)))
    published: set[date] = set()
    not_found = 0
    for path in paths:
        try:
            published |= parse_listing(client.get(path + "index.json", MAX_INDEX_BYTES))
        except NotFoundError:
            # A quarter that has just begun may have no listing yet.
            not_found += 1
    if not_found == len(paths):
        raise EdgarError(f"No daily index listing found for {start} to {end}")
    return published


def parse_listing(text: str) -> set[date]:
    """Return the dates of the master indexes named in a quarter's index.json."""
    try:
        names = [item["name"] for item in json.loads(text)["directory"]["item"]]
    except (ValueError, KeyError, TypeError) as error:
        raise EdgarError("Daily index listing is not in the expected format") from error
    matches = (MASTER_NAME.fullmatch(name) for name in names if isinstance(name, str))
    try:
        return {parse_date(match[1]) for match in matches if match}
    except InvalidFilingError as error:
        raise EdgarError(f"Daily index listing: {error}") from error


def parse_index(text: str, start: date, end: date) -> tuple[list[IndexRow], list[Rejection]]:
    """Return the valid 8-K and 6-K rows of a master index, and the rows that failed."""
    lines = text.splitlines()
    if INDEX_COLUMNS not in lines:
        raise EdgarError("Master index does not have the expected columns")
    rows: list[IndexRow] = []
    rejections: list[Rejection] = []
    for line in lines[lines.index(INDEX_COLUMNS) + 1 :]:
        if not line.strip("- "):
            continue
        fields = line.split("|")
        if len(fields) == 5 and fields[2].strip() not in FORM_TYPES:
            continue
        try:
            rows.append(_parse_row(fields, start, end))
        except InvalidFilingError as error:
            rejections.append(Rejection(clean_line(line)[:300], str(error)))
    return rows, rejections


def _parse_row(fields: list[str], start: date, end: date) -> IndexRow:
    if len(fields) != 5:
        raise InvalidFilingError("index row does not have 5 fields")
    cik, name, form, filed, path = (value.strip() for value in fields)
    match = FILING_PATH.fullmatch(path)
    if not match:
        raise InvalidFilingError("unexpected file path")
    if parse_cik(cik) != parse_cik(match[1]):
        raise InvalidFilingError("CIK does not match the file path")
    filing_date = parse_date(filed)
    if not start <= filing_date <= end:
        raise InvalidFilingError("filing date is outside the requested range")
    return IndexRow(form, parse_name(name), parse_cik(cik), filing_date, match[2])


def parse_date(value: str) -> date:
    """Parse a YYYYMMDD date."""
    if not re.fullmatch(r"[0-9]{8}", value):
        raise InvalidFilingError("date is not YYYYMMDD")
    try:
        return date(int(value[:4]), int(value[4:6]), int(value[6:]))
    except ValueError as error:
        raise InvalidFilingError("date does not exist") from error


def parse_cik(value: str) -> str:
    """Return a CIK without leading zeros, as EDGAR paths use it."""
    if not re.fullmatch(r"[0-9]{1,10}", value) or not int(value):
        raise InvalidFilingError("CIK is not 1 to 10 digits")
    return str(int(value))


def parse_name(value: str) -> str:
    """Return a cleaned company name."""
    name = clean_line(value)
    if not name:
        raise InvalidFilingError("company name is empty")
    if len(name) > MAX_NAME_LENGTH:
        raise InvalidFilingError("company name is too long")
    return name


def clean_line(value: str) -> str:
    """Collapse whitespace and drop control and invisible characters."""
    visible = (c for c in value if c.isspace() or unicodedata.category(c)[0] != "C")
    return " ".join("".join(visible).split())


def _fetch_filing(client: EdgarClient, row: IndexRow) -> Filing | None:
    """Return the filing, or None if nothing in it announces a layoff."""
    items, pages = read_pages(client, row)
    found = _find_layoff(pages, ITEM_NUMBER in items, row.filing_date) if pages else None
    if not found:
        return None
    url, excerpt = found
    return Filing(
        form=row.form,
        company=row.company,
        cik=row.cik,
        filing_date=row.filing_date,
        accession=row.accession,
        url=url,
        excerpt=excerpt,
        pages=pages,
    )


def read_pages(
    client: EdgarClient, row: IndexRow
) -> tuple[list[str], tuple[tuple[str, str], ...]]:
    """Return a filing's items, and the URL and text of the filing and of each press release.

    There are no pages for an 8-K without one of the items that this project reads.
    """
    folder = f"edgar/data/{row.cik}/{row.accession.replace('-', '')}/"
    header = client.get(f"{folder}{row.accession}.hdr.sgml", MAX_HEADER_BYTES)
    items = check_header(header, row)
    if row.form == "8-K" and not set(items) & set(config.SEC_ITEMS):
        return items, ()
    submission = client.get(
        f"edgar/data/{row.cik}/{row.accession}.txt", config.SEC_MAX_FILING_BYTES, PICTURES
    )
    pages = tuple(
        (config.SEC_ARCHIVES_URL + folder + name, _document_text(name, body))
        for name, body in documents(submission, row.form)
    )
    return items, pages


def _find_layoff(
    pages: tuple[tuple[str, str], ...], has_item: bool, filed: date
) -> tuple[str, str] | None:
    """Return the URL and the text that gives the size of the layoff."""
    item = extract_item(pages[0][1]) if has_item else ""
    if item and read_headcount(item):
        return pages[0][0], item
    for url, text in pages:
        if sentences := find_layoff_sentences(text, filed):
            return url, "\n".join(sentences)[:MAX_EXCERPT_LENGTH]
    # Item 2.05 without a clear size is still a lead. The pipeline counts it.
    return (pages[0][0], item) if item else None


def _document_text(filename: str, body: str) -> str:
    return plain_text(body) if filename.lower().endswith(".txt") else html_to_text(body)


def check_header(header: str, row: IndexRow) -> list[str]:
    """Check that a filing's SGML header matches its index row. Return its items."""
    if _tag_values(header, "ACCESSION-NUMBER")[:1] != [row.accession]:
        raise InvalidFilingError("accession number does not match the header")
    if _tag_values(header, "TYPE")[:1] != [row.form]:
        raise InvalidFilingError("form type does not match the header")
    if row.cik not in [parse_cik(value) for value in _tag_values(header, "CIK")]:
        raise InvalidFilingError("CIK does not match the header")
    if _tag_values(header, "FILING-DATE")[:1] != [f"{row.filing_date:%Y%m%d}"]:
        raise InvalidFilingError("filing date does not match the header")
    return _tag_values(header, "ITEMS")


def _tag_values(text: str, tag: str) -> list[str]:
    return [value.strip() for value in re.findall(rf"^<{tag}>(.*)$", text, re.MULTILINE)]


def documents(submission: str, form: str) -> list[tuple[str, str]]:
    """Return the name and body of the filing itself, then of each press release (EX-99)."""
    found: list[tuple[str, str]] = []
    for match in DOCUMENT.finditer(submission):
        kinds = _tag_values(match[1], "TYPE")
        if not found and kinds != [form]:
            raise InvalidFilingError(f"first document is not the {form}")
        if found and not (kinds and kinds[0].startswith("EX-99")):
            continue
        names = _tag_values(match[1], "FILENAME")
        is_safe = len(names) == 1 and SAFE_FILENAME.fullmatch(names[0])
        if not found and not is_safe:
            raise InvalidFilingError("unsafe or missing document filename")
        if is_safe and not match[2].lstrip().startswith("<PDF>"):
            found.append((names[0], match[2]))
    if not found:
        raise InvalidFilingError("main document not found")
    return found


class _TextExtractor(HTMLParser):
    """Turns HTML into text, with a line break around each block element."""

    BLOCKS = frozenset("address br center dd div dl dt h1 h2 h3 h4 h5 h6 hr li ol p table tr ul".split())
    CELLS = frozenset(("td", "th"))
    SKIPPED = frozenset(("script", "style", "title", "ix:header"))

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._skip_depth += tag in self.SKIPPED
        self._separate(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._separate(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIPPED and self._skip_depth:
            self._skip_depth -= 1
        self._separate(tag)

    def handle_data(self, data: str) -> None:
        if not self._skip_depth:
            self.parts.append(re.sub(r"\s+", " ", data))

    def _separate(self, tag: str) -> None:
        if tag in self.BLOCKS:
            self.parts.append("\n")
        elif tag in self.CELLS:
            self.parts.append(" ")


def html_to_text(source: str) -> str:
    """Return the visible text of an HTML document, one block per line."""
    parser = _TextExtractor()
    parser.feed(source)
    parser.close()
    return _clean_lines("".join(parser.parts))


def plain_text(source: str) -> str:
    """Return the text of a plain text document, with any markup removed."""
    return _clean_lines(html.unescape(re.sub(r"<[^<>]*>", "", source)))


def _clean_lines(text: str) -> str:
    lines = (clean_line(line) for line in text.split("\n"))
    return "\n".join(line for line in lines if line)


def extract_item(text: str) -> str:
    """Return the Item 2.05 section, heading included, cut to the maximum length."""
    for heading in ITEM_HEADING.finditer(text):
        end = SECTION_END.search(text, heading.end())
        section = text[heading.start() : end.start() if end else len(text)].strip()
        # Skip a heading with nothing under it, such as a table of contents line.
        if ITEM_TITLE.sub("", section[len(heading[0]) :], count=1).strip(" .:\n"):
            return section[:MAX_EXCERPT_LENGTH].rstrip()
    raise InvalidFilingError("Item 2.05 section not found in the main document")

"""Collect WARN layoff notices from the files of six states: CA, TX, IL, NC, WA and NY.

Each record keeps the state's official WARN page, the fetch date and the SHA-256 of
the exact file read, because states replace these files as they add notices.

Everything downloaded is treated as untrusted and validated before it is returned.
Small notices are included: one layoff is often split into a notice for each site.

    python -m src.collect_warn 2026-12-01 2026-12-22
"""

import calendar
import csv
import hashlib
import http.client
import io
import json
import re
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qsl, unquote, urljoin, urlsplit

from src import config, xlsx
from src.collect_edgar import clean_line, failure_kind
from src.common import parse_url

CA_DOMAIN = "edd.ca.gov"
CA_PAGE = "https://edd.ca.gov/en/jobs_and_training/Layoff_Services_WARN/"
CA_FILE = "https://edd.ca.gov/siteassets/files/jobs_and_training/warn/warn_report1.xlsx"
CA_SHEET = "Detailed WARN Report"

TX_DOMAIN = "data.texas.gov"
TX_PAGE = "https://www.twc.texas.gov/data-reports/warn-notice"
TX_LIMIT = 20_000
TX_FILE = f"https://data.texas.gov/resource/8w53-c4f6.json?$order=:id&$limit={TX_LIMIT}"

IL_DOMAIN = "illinoisworknet.com"
IL_PAGE = "https://www.illinoisworknet.com/LayoffRecovery/Pages/IllinoisWARNData.aspx"
# The export behind the search on the page above. "Invalid Date" means no date filter.
IL_FILE = (
    "https://apps.illinoisworknet.com/iebs/api/public/export?search=&layoffTypes=&trade=0"
    "&dateReportedStart=Invalid%20Date&dateReportedEnd=Invalid%20Date&statuses=4&reasons="
    "&eventCauses=&naicsCodes=1&naicIndustries=&naics=&unionsInvolved=0&geolocation=1&cities="
    "&counties=&lwias=&includeAdditionalLwias=false&edrs=&lat=0&lng=0&distance=.5&memberType=1"
    "&users=&accessList=&bookmarked=false"
)
IL_NOTICES = "Layoffs"
IL_EVENTS = "Scheduled Layoffs"

NC_DOMAIN = "nc.gov"
NC_PAGE = (
    "https://www.commerce.nc.gov/data-tools-reports/labor-market-data-tools/"
    "workforce-warn-reports/report-workforce-warn-summary-list-{year}"
)

WA_DOMAIN = "wa.gov"
WA_PAGE = "https://fortress.wa.gov/esd/file/WARN/Public/SearchWARN.aspx"
# The page shows only the newest notices. If all of them are this recent, others may be hidden.
WA_RECENT_DAYS = 7

NY_DOMAIN = "dol.ny.gov"
NY_PAGE = "https://dol.ny.gov/warn-dashboard"
NY_WORKBOOK = "WorkerAdjustmentRetrainingNotificationWARN"
TABLEAU_HOST = "public.tableau.com"
TABLEAU_ROBOTS = f"https://{TABLEAU_HOST}/robots.txt"
# The state links to its workbook but doesn't publish this address, so it may change.
NY_FILE = f"https://{TABLEAU_HOST}/views/{NY_WORKBOOK}/WARN.csv?:embed=y&:showVizHome=n"
# The only two addresses that may be read on that host, which is not the state's own.
TABLEAU_URLS = (TABLEAU_ROBOTS, NY_FILE)
NY_EMBED = re.compile(rf"(?:^|[/=\"'\s]){NY_WORKBOOK}/")
NY_COUNT = "number of affected workers"
ROBOTS_NAME = config.PROJECT_NAME.lower()

# For the reviewer, about where a state's notices come from.
SOURCE_NOTES = {
    "WA": (
        "CHECK: Washington's search page shows only the newest notices, so this one may no longer "
        "be there. Layoff Announced is the date the state received the notice."
    ),
    "NY": (
        "New York's file comes from the workbook in the NY DOL's WARN dashboard, which is hosted "
        f"on {TABLEAU_HOST}. This run confirmed that the dashboard still embeds it."
    )
}

MAX_NAME_LENGTH = 200
MAX_DETAIL_LENGTH = 100
MAX_PDF_URL_LENGTH = 300
MAX_EMPLOYEES = 1_000_000
# The Illinois file goes back to 1987. A smaller number read as a date is not a date.
EARLIEST_YEAR = 1980
# Late notices are common, but a longer gap is usually a wrong year in the state's file.
MAX_DAYS_BEFORE_NOTICE = 60
MAX_DAYS_AFTER_NOTICE = 365
# With this many bad rows, outnumbering the good ones, the format has probably changed.
MANY_REJECTIONS = 10
HEADER_SEARCH_ROWS = 10
READ_CHUNK_BYTES = 65_536

US_DATE = re.compile(r"([0-9]{1,2})/([0-9]{1,2})/([0-9]{4})")
ISO_DATE = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})(?:T00:00:00(?:\.0+)?)?")
LONG_DATE = re.compile(r"([A-Z][a-z]+) ([0-9]{1,2}), ([0-9]{4})")
MONTHS = tuple(calendar.month_name)
CA_COVERAGE = re.compile(r"([0-9]{1,2}/[0-9]{1,2}/)(?:20)?([0-9]{2}) to ")
COUNT = re.compile(r"[0-9]{1,7}|[0-9]{1,3}(?:,[0-9]{3})+")

Cell = xlsx.Cell | None
# A row number and its cells by lower-case column title.
Record = tuple[int, dict[str, Cell]]


class WarnError(Exception):
    """A state's file could not be read, so nothing from that state is returned."""


class NotFoundError(WarnError):
    """A state's site returned 404 for a URL."""


class ProvenanceError(WarnError):
    """A file could not be tied to the state, so it was not read."""


class InvalidNoticeError(ValueError):
    """One notice failed validation and must be skipped."""


@dataclass(frozen=True)
class Notice:
    """A validated WARN notice. The state is the one that published it.

    An Illinois row can list several notices, with nothing to say which layoff each one
    covers. It is kept with multiple_notice_dates set, so that a person checks it: its
    notice date and layoff date are the earliest, and its employee count is the total.
    """

    company: str
    state: str
    notice_date: date
    # Every notice date the state lists, earliest first.
    notice_dates: tuple[date, ...]
    multiple_notice_dates: bool
    layoff_date: date
    employees: int
    source_url: str
    fetched_on: date
    file_sha256: str
    # The notice itself, if the state links to it. Never downloaded.
    pdf_url: str = ""
    # Other facts for the reviewer, such as the location.
    details: str = ""


@dataclass(frozen=True)
class Rejection:
    """A notice that was skipped, and why."""

    source: str
    reason: str


@dataclass(frozen=True)
class StateFailure:
    """A state that returned nothing because its file could not be read."""

    state: str
    reason: str
    # A fixed code for the public log, because the reason can hold a URL or page text.
    kind: str


@dataclass
class CollectResult:
    """Everything one collection run found. A failure that is not a known block is an error."""

    notices: list[Notice] = field(default_factory=list)
    rejections: list[Rejection] = field(default_factory=list)
    failures: list[StateFailure] = field(default_factory=list)
    # Parts of the date range that a state's file does not cover.
    gaps: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class RawNotice:
    """One notice as published, not yet validated."""

    row: int
    company: Cell
    notice_dates: tuple[Cell, ...]
    layoff_date: Cell
    employees: Cell
    # Every cell of the row, so that an exact copy can be told from another site.
    cells: str
    problem: str = ""
    pdf_url: str = ""
    details: str = ""


@dataclass(frozen=True)
class StateFile:
    """The notices read from one downloaded file."""

    page_url: str
    sha256: str
    notices: list[RawNotice]


# Downloading


def check_url(url: str, domain: str) -> None:
    """Allow only https URLs on the state's own domain, and two exact ones on Tableau's."""
    if domain == TABLEAU_HOST:
        if url not in TABLEAU_URLS:
            raise WarnError(f"URL is not one of the two allowed on {TABLEAU_HOST}")
        return
    try:
        parts = urlsplit(url)
        host, port = parts.hostname or "", parts.port
    except ValueError as error:
        raise WarnError("URL is not valid") from error
    on_domain = host == domain or host.endswith(f".{domain}")
    plain = re.fullmatch(r"[!-~]+", url) and parts.username is None and port in (None, 443)
    if parts.scheme != "https" or not on_domain or not plain:
        raise WarnError(f"URL is not https on {domain}: {clean_line(url)[:200]}")


class SameDomainRedirects(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only when it stays on the state's domain, over https."""

    max_redirections = 3

    def __init__(self, domain: str) -> None:
        self._domain = domain

    def redirect_request(
        self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> urllib.request.Request | None:
        check_url(newurl, self._domain)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(request: urllib.request.Request, domain: str, timeout: float) -> Any:
    opener = urllib.request.build_opener(SameDomainRedirects(domain))
    return opener.open(request, timeout=timeout)


class WarnClient:
    """Downloads state files, within limits on size and time."""

    def __init__(
        self,
        open_url: Callable[..., Any] = _open,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._open_url = open_url
        self._clock = clock
        self._sleep = sleep

    def pause(self, seconds: float) -> None:
        self._sleep(seconds)

    def get(self, url: str, domain: str) -> bytes:
        """Return the file at a URL, retrying temporary failures."""
        check_url(url, domain)
        for attempt in range(1, config.WARN_MAX_ATTEMPTS + 1):
            try:
                return self._request(url, domain)
            except urllib.error.HTTPError as error:
                error.close()
                if error.code == 404:
                    raise NotFoundError(f"HTTP 404 for {url}") from error
                if error.code != 429 and error.code < 500:
                    raise WarnError(f"HTTP {error.code} for {url}") from error
                failure: Exception = error
            except (OSError, http.client.HTTPException) as error:
                failure = error
            if attempt < config.WARN_MAX_ATTEMPTS:
                self._sleep(config.WARN_BACKOFF_SECONDS * 2 ** (attempt - 1))
        raise WarnError(f"Gave up on {url} after {attempt} attempts: {failure}") from failure

    def _request(self, url: str, domain: str) -> bytes:
        deadline = self._clock() + config.WARN_DOWNLOAD_SECONDS
        request = urllib.request.Request(url, headers={"User-Agent": config.WARN_USER_AGENT})
        body = bytearray()
        with self._open_url(request, domain, timeout=config.WARN_TIMEOUT_SECONDS) as response:
            # read1 returns after one network read, so a slow download still meets the deadline.
            while chunk := response.read1(READ_CHUNK_BYTES):
                body += chunk
                if len(body) > config.WARN_MAX_BYTES:
                    raise WarnError(f"File over {config.WARN_MAX_BYTES} bytes: {url}")
                if self._clock() > deadline:
                    # The cause gives it the kind "timeout" without making it a retry.
                    reason = f"Took over {config.WARN_DOWNLOAD_SECONDS} seconds: {url}"
                    raise WarnError(reason) from TimeoutError()
            expected = response.headers.get("Content-Length")
        if expected and expected.isdigit() and len(body) < int(expected):
            raise http.client.IncompleteRead(bytes(body), int(expected) - len(body))
        return bytes(body)


# Reading tables


def find_table(
    rows: Iterable[tuple[int, dict[str, Cell]]], columns: tuple[str, ...]
) -> list[Record]:
    """Find the header row by its column titles, and return the rows below it."""
    rows = list(rows)
    for position, (_, cells) in enumerate(rows[:HEADER_SEARCH_ROWS]):
        titles = {key: clean_line(str(cell)).lower() for key, cell in cells.items()}
        found = list(titles.values())
        if not set(columns) <= set(found):
            continue
        if any(found.count(column) > 1 for column in columns):
            raise WarnError("a column title appears twice")
        records = [
            (number, {title: values.get(key) for key, title in titles.items()})
            for number, values in rows[position + 1 :]
            if any(cell not in (None, "") for cell in values.values())
        ]
        if not records:
            raise WarnError("the table has no rows")
        return records
    raise WarnError(f"no header row with the columns: {', '.join(columns)}")


def read_csv(data: bytes) -> list[tuple[int, dict[str, Cell]]]:
    """Return the rows of a CSV file, with cells keyed by position."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252")
    rows: list[tuple[int, dict[str, Cell]]] = []
    for number, values in enumerate(csv.reader(io.StringIO(text, newline=""), strict=True), 1):
        if number > config.WARN_MAX_ROWS:
            raise WarnError(f"file has more than {config.WARN_MAX_ROWS} rows")
        rows.append((number, {str(key): value for key, value in enumerate(values)}))
    return rows


# States


def load_california(
    client: WarnClient, start: date, end: date
) -> tuple[list[StateFile], list[str]]:
    data = client.get(CA_FILE, CA_DOMAIN)
    rows = xlsx.read_sheets(data, (CA_SHEET,), config.WARN_MAX_ROWS)[CA_SHEET]
    table = find_table(rows, ("company", "notice date", "effective date", "no. of employees"))
    notices = [
        RawNotice(
            number,
            row["company"],
            (row["notice date"],),
            row["effective date"],
            row["no. of employees"],
            repr(row),
        )
        for number, row in table
    ]
    # The file restarts every July 1. Its title gives the dates it covers.
    title = " ".join(clean_line(str(cell)) for cell in rows[0][1].values())
    coverage = CA_COVERAGE.search(title)
    gaps: list[str] = []
    if not coverage:
        gaps.append("CA: the file does not say which dates it covers")
    elif start < (first := parse_date(f"{coverage[1]}20{coverage[2]}")):
        gaps.append(f"CA: the file starts at {first}, so earlier notices are missing")
    return [StateFile(CA_PAGE, _sha256(data), notices)], gaps


def load_texas(client: WarnClient, start: date, end: date) -> tuple[list[StateFile], list[str]]:
    data = client.get(TX_FILE, TX_DOMAIN)
    rows = json.loads(data)
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise WarnError("JSON is not a list of rows")
    if len(rows) >= TX_LIMIT:
        raise WarnError(f"reached the limit of {TX_LIMIT} rows, so some may be missing")
    # The API leaves empty fields out of a row, so a column counts if any row has it.
    columns = ("job_site_name", "notice_date", "layoff_date", "total_layoff_number")
    if missing := [column for column in columns if not any(column in row for row in rows)]:
        raise WarnError(f"no rows with the columns: {', '.join(missing)}")
    notices = [
        RawNotice(
            number,
            row.get("job_site_name"),
            (row.get("notice_date"),),
            row.get("layoff_date"),
            row.get("total_layoff_number"),
            repr(row),
        )
        for number, row in enumerate(rows, 1)
    ]
    return [StateFile(TX_PAGE, _sha256(data), notices)], []


def load_illinois(client: WarnClient, start: date, end: date) -> tuple[list[StateFile], list[str]]:
    data = client.get(IL_FILE, IL_DOMAIN)
    sheets = xlsx.read_sheets(data, (IL_NOTICES, IL_EVENTS), config.WARN_MAX_ROWS)
    events: dict[Cell, list[dict[str, Cell]]] = {}
    for _, event in find_table(sheets[IL_EVENTS], ("iebs id", "layoff count", "event date")):
        events.setdefault(event["iebs id"], []).append(event)
    table = find_table(
        sheets[IL_NOTICES],
        ("location name", "warn notice", "iebs id", "revised layoff", "notification date(s)"),
    )
    if not any(row["warn notice"] is True for _, row in table):
        raise WarnError("no row is marked as a WARN notice")
    notices = [
        _illinois_notice(number, row, events.get(row["iebs id"], []))
        for number, row in table
        if row["warn notice"] is True
    ]
    return [StateFile(IL_PAGE, _sha256(data), notices)], []


def _illinois_notice(number: int, row: dict[str, Cell], events: list[dict[str, Cell]]) -> RawNotice:
    """Combine a notice with its scheduled layoffs, using the earliest date and the total."""
    layoff_date: Cell = None
    problem = ""
    try:
        scheduled = [(e["event date"], c) for e in events if (c := e["layoff count"]) != 0]
        if not scheduled:
            raise InvalidNoticeError("no scheduled layoff")
        if sum(parse_count(c) for _, c in scheduled) != parse_count(row["revised layoff"]):
            raise InvalidNoticeError("scheduled layoffs do not add up to the total")
        layoff_date = min((d for d, _ in scheduled), key=parse_date)
    except InvalidNoticeError as error:
        problem = str(error)
    published = tuple(part.strip() for part in str(row["notification date(s)"] or "").split(","))
    return RawNotice(
        number,
        row["location name"],
        published,
        layoff_date,
        row["revised layoff"],
        repr(row),
        problem,
    )


def load_north_carolina(
    client: WarnClient, start: date, end: date
) -> tuple[list[StateFile], list[str]]:
    files: list[StateFile] = []
    gaps: list[str] = []
    for year in range(start.year, end.year + 1):
        page_url = NC_PAGE.format(year=year)
        try:
            page = client.get(page_url, NC_DOMAIN)
        except NotFoundError:
            gaps.append(f"NC: no report page for {year}, so its notices are missing")
            continue
        data = client.get(find_csv_link(page.decode("utf-8", "replace"), page_url), NC_DOMAIN)
        table = find_table(
            read_csv(data),
            (
                "warn notice: warn notice name",
                "date of notice",
                "effective date",
                "number affected at this location",
            ),
        )
        notices = [
            RawNotice(
                number,
                row["warn notice: warn notice name"],
                (row["date of notice"],),
                row["effective date"],
                row["number affected at this location"],
                repr(row),
            )
            for number, row in table
        ]
        files.append(StateFile(page_url, _sha256(data), notices))
    if not files:
        raise WarnError("no report page found for any year in the range")
    return files, gaps


class _LinkFinder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            self.links.extend(value for name, value in attrs if name == "href" and value)


def find_csv_link(page: str, page_url: str) -> str:
    """Return the page's one link to a WARN CSV file."""
    finder = _LinkFinder()
    finder.feed(page)
    finder.close()
    found: set[str] = set()
    for link in finder.links:
        try:
            url = urljoin(page_url, link.strip())
            path = unquote(urlsplit(url).path).lower()
        except ValueError:
            continue
        if path.endswith(".csv") and "warn" in path:
            found.add(url)
    if len(found) != 1:
        raise WarnError(f"expected one WARN CSV link on the report page, found {len(found)}")
    return found.pop()


class _TableReader(HTMLParser):
    """Collects the text of every table, one list of cells per row. Handles nested tables.

    links has the link addresses of each table, by row number. The first row is 1.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: list[list[list[str]]] = []
        self.links: list[dict[int, list[str]]] = []
        self._open: list[list[list[str]]] = []
        self._open_links: list[dict[int, list[str]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "table":
            self._open.append([])
            self.tables.append(self._open[-1])
            self._open_links.append({})
            self.links.append(self._open_links[-1])
        elif not self._open:
            return
        elif tag == "tr":
            self._open[-1].append([])
        elif tag in ("td", "th") and self._open[-1]:
            self._open[-1][-1].append("")
        elif tag == "br":
            self.handle_data(" ")
        elif tag == "a" and self._open[-1]:
            row_links = self._open_links[-1].setdefault(len(self._open[-1]), [])
            row_links.extend(value for name, value in attrs if name == "href" and value)

    def handle_endtag(self, tag: str) -> None:
        if tag == "table" and self._open:
            self._open.pop()
            self._open_links.pop()

    def handle_data(self, data: str) -> None:
        if self._open and self._open[-1] and self._open[-1][-1]:
            self._open[-1][-1][-1] += data


def read_html_table(
    page: str, columns: tuple[str, ...]
) -> tuple[list[Record], dict[int, list[str]]]:
    """Return the rows of the page's one table that has these columns, and each row's links."""
    reader = _TableReader()
    reader.feed(page)
    reader.close()
    found: list[tuple[list[Record], dict[int, list[str]]]] = []
    for table, links in zip(reader.tables, reader.links, strict=True):
        rows: list[tuple[int, dict[str, Cell]]] = [
            (number, {str(key): clean_line(cell) for key, cell in enumerate(cells)})
            for number, cells in enumerate(table, 1)
        ]
        titles = [{str(cell).lower() for cell in cells.values()} for _, cells in rows]
        if any(set(columns) <= found_titles for found_titles in titles[:HEADER_SEARCH_ROWS]):
            found.append((find_table(rows, columns), links))
    if len(found) != 1:
        raise WarnError(f"expected one table of notices on the page, found {len(found)}")
    return found[0]


def find_pdf_link(links: Iterable[str], page_url: str, domain: str) -> str:
    """Return a row's one link to a PDF on the state's domain, or nothing.

    The PDF's name can be in the path or, as in download.aspx?file=1.pdf, in the query.
    """
    found: set[str] = set()
    for link in links:
        try:
            url = urljoin(page_url, link.strip())
            parts = urlsplit(url)
            names = [unquote(parts.path), *(value for _, value in parse_qsl(parts.query))]
            if any(name.lower().endswith(".pdf") for name in names):
                check_url(url, domain)
                found.add(parse_url(url)[0])
        except (ValueError, WarnError):
            continue
    # Several would leave it unclear which one is the notice.
    url = found.pop() if len(found) == 1 else ""
    return url if len(url) <= MAX_PDF_URL_LENGTH else ""


def _washington_details(row: dict[str, Cell]) -> str:
    """Return the notice's location and type. A person may need them to find it later."""
    parts: list[str] = []
    for label, columns in (
        ("location", ("location",)),
        ("type", ("closure layoff", "type of layoff")),
    ):
        values = [clean_line(str(row.get(name) or ""))[:MAX_DETAIL_LENGTH] for name in columns]
        if text := ", ".join(value for value in values if value):
            parts.append(f"{label}: {text}")
    return "; ".join(parts)


def load_washington(
    client: WarnClient, start: date, end: date
) -> tuple[list[StateFile], list[str]]:
    """Read the first page of the state's list, which shows the newest notices first.

    The state gives the date it received a notice, which stands in for the notice's own date.
    """
    data = client.get(WA_PAGE, WA_DOMAIN)
    columns = ("company", "layoff start date", "# of workers", "received date")
    table, links = read_html_table(data.decode("utf-8", "replace"), columns)
    # The links to other pages are in a row of their own, with one wide cell.
    table = [(number, row) for number, row in table if row["received date"] is not None]
    notices = [
        RawNotice(
            number,
            row["company"],
            (row["received date"],),
            row["layoff start date"],
            row["# of workers"],
            repr(row),
            pdf_url=find_pdf_link(links.get(number, []), WA_PAGE, WA_DOMAIN),
            details=_washington_details(row),
        )
        for number, row in table
    ]
    received: list[date] = []
    for notice in notices:
        try:
            received.append(parse_date(notice.notice_dates[0]))
        except InvalidNoticeError:
            continue  # Reported when the notice is validated.
    if not received:
        raise WarnError("no row has a date received")
    if received != sorted(received, reverse=True):
        raise WarnError("the list is not sorted by date received, newest first")
    gaps: list[str] = []
    if received[-1] > end - timedelta(days=WA_RECENT_DAYS):
        gaps.append(f"WA: the list goes back only to {received[-1]}, so notices may be missing")
    return [StateFile(WA_PAGE, _sha256(data), notices)], gaps


class _EmbedReader(HTMLParser):
    """Collects tag attributes and scripts, where an embed can be. Skips text and comments."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.found: list[str] = []
        self._in_script = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.found += [value for _, value in attrs if value]
        self._in_script = tag == "script"

    def handle_endtag(self, tag: str) -> None:
        self._in_script = False

    def handle_data(self, data: str) -> None:
        if self._in_script:
            self.found.append(data)


def embeds_workbook(page: str) -> bool:
    """Tell whether the dashboard page still embeds New York's workbook."""
    reader = _EmbedReader()
    reader.feed(page)
    reader.close()
    # Scripts write a slash as \\/ and links can write it as %2F.
    return any(NY_EMBED.search(unquote(text).replace("\\/", "/")) for text in reader.found)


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


def check_new_york_source(client: WarnClient) -> None:
    """Confirm that the state still uses the workbook, and that its host lets us read it."""
    try:
        page = client.get(NY_PAGE, NY_DOMAIN).decode("utf-8", "replace")
        if not embeds_workbook(page):
            raise ProvenanceError("the dashboard page does not embed the expected workbook")
        robots = client.get(TABLEAU_ROBOTS, TABLEAU_HOST).decode("utf-8", "replace")
        if robots.lstrip("\ufeff \r\n\t").startswith("<"):
            raise ProvenanceError("robots.txt is a web page")
        if not robots_allow(robots, NY_FILE):
            raise ProvenanceError("robots.txt does not allow the workbook")
    except ProvenanceError:
        raise
    except Exception as error:  # If a check can't be made, it did not pass.
        raise ProvenanceError(f"a check could not be made: {error}") from error


def load_new_york(client: WarnClient, start: date, end: date) -> tuple[list[StateFile], list[str]]:
    check_new_york_source(client)
    client.pause(config.WARN_NY_PAUSE_SECONDS)
    data = client.get(NY_FILE, TABLEAU_HOST)
    columns = ("business legal name", "date layoff/closure starts", "date of warn notice", NY_COUNT)
    table = find_table(_merge_count_columns(read_csv(data)), columns)
    notices = [
        RawNotice(
            number,
            row["business legal name"],
            (row["date of warn notice"],),
            row["date layoff/closure starts"],
            row[NY_COUNT],
            repr(row),
        )
        for number, row in table
    ]
    return [StateFile(NY_PAGE, _sha256(data), notices)], []


def _merge_count_columns(
    rows: list[tuple[int, dict[str, Cell]]],
) -> list[tuple[int, dict[str, Cell]]]:
    """New York's file has its count column twice. Keep one, or none where they disagree."""
    if not rows:
        return rows
    titles = rows[0][1].items()
    first, *others = [
        key for key, cell in titles if clean_line(str(cell)).lower() == NY_COUNT
    ] or [""]
    merged = rows[:1]
    for number, cells in rows[1:]:
        if any(cells.get(key) != cells.get(first) for key in others):
            cells = {**cells, first: None}
        merged.append((number, cells))
    return [
        (number, {key: cell for key, cell in cells.items() if key not in others})
        for number, cells in merged
    ]


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


LOADERS = {
    "CA": load_california,
    "TX": load_texas,
    "IL": load_illinois,
    "NC": load_north_carolina,
    "WA": load_washington,
    "NY": load_new_york,
}


# Validating


def parse_date(value: Cell) -> date:
    """Parse a spreadsheet date number, M/D/YYYY, YYYY-MM-DD or "December 1, 2026"."""
    try:
        if isinstance(value, float):
            parsed = date(1899, 12, 30) + timedelta(days=int(value))
        elif isinstance(value, str) and (match := US_DATE.fullmatch(value.strip())):
            parsed = date(int(match[3]), int(match[1]), int(match[2]))
        elif isinstance(value, str) and (match := ISO_DATE.fullmatch(value.strip())):
            parsed = date(int(match[1]), int(match[2]), int(match[3]))
        elif (
            isinstance(value, str)
            and (match := LONG_DATE.fullmatch(value.strip()))
            and match[1] in MONTHS
        ):
            parsed = date(int(match[3]), MONTHS.index(match[1]), int(match[2]))
        else:
            raise InvalidNoticeError("date is missing or not in a known format")
    except (ValueError, OverflowError) as error:
        if isinstance(error, InvalidNoticeError):
            raise
        raise InvalidNoticeError("date does not exist") from error
    if not EARLIEST_YEAR <= parsed.year < 2100:
        raise InvalidNoticeError("date is not plausible")
    return parsed


def parse_count(value: Cell) -> int:
    """Parse a whole number of employees."""
    if isinstance(value, float) and value.is_integer():
        count = int(value)
    elif isinstance(value, str) and COUNT.fullmatch(value.strip()):
        count = int(value.replace(",", ""))
    else:
        raise InvalidNoticeError("employee count is missing or not a whole number")
    if not 1 <= count <= MAX_EMPLOYEES:
        raise InvalidNoticeError("employee count is out of range")
    return count


def parse_company(value: Cell) -> str:
    """Return a cleaned company name, otherwise as published."""
    name = clean_line(value) if isinstance(value, str) else ""
    if not name:
        raise InvalidNoticeError("company name is missing")
    if len(name) > MAX_NAME_LENGTH:
        raise InvalidNoticeError("company name is too long")
    return name


def validate(
    raw: RawNotice, state: str, file: StateFile, start: date, end: date, today: date
) -> Notice | None:
    """Return a validated notice, or None if all its notice dates are outside the range."""
    notice_dates = tuple(sorted({parse_date(value) for value in raw.notice_dates}))
    if notice_dates[-1] > today:
        raise InvalidNoticeError("notice date is in the future")
    if not any(start <= day <= end for day in notice_dates):
        return None
    if raw.problem:
        raise InvalidNoticeError(raw.problem)
    notice_date = notice_dates[0]
    layoff_date = parse_date(raw.layoff_date)
    days = (layoff_date - notice_date).days
    if not -MAX_DAYS_BEFORE_NOTICE <= days <= MAX_DAYS_AFTER_NOTICE:
        raise InvalidNoticeError(f"layoff date is {days} days from the notice date")
    return Notice(
        company=parse_company(raw.company),
        state=state,
        notice_date=notice_date,
        notice_dates=notice_dates,
        multiple_notice_dates=len(notice_dates) > 1,
        layoff_date=layoff_date,
        employees=parse_count(raw.employees),
        source_url=file.page_url,
        fetched_on=today,
        file_sha256=file.sha256,
        pdf_url=raw.pdf_url,
        details=raw.details,
    )


# Collecting


def is_known_block(failure: StateFailure) -> bool:
    """Tell whether a state refused us as it always does. Any other failure is news."""
    return failure.state in config.WARN_KNOWN_BLOCKS and failure.kind == "HTTP 403"


def _kind(error: Exception) -> str:
    return "provenance" if isinstance(error, ProvenanceError) else failure_kind(error)


def collect(
    start: date, end: date, client: WarnClient | None = None, today: date | None = None
) -> CollectResult:
    """Return the WARN notices dated from start to end, inclusive.

    A notice with several dates is returned if any of them is in the range, so its
    notice_date, the earliest, can be before start.

    A state that fails is listed in the result's failures and the others are kept.
    The caller must exit non-zero if any of them is not a known block.
    """
    if start > end:
        raise ValueError(f"start {start} is after end {end}")
    client = client or WarnClient()
    today = today or datetime.now(UTC).date()
    result = CollectResult()
    for state in LOADERS:
        try:
            found = _collect_state(state, client, start, end, today)
        except Exception as error:  # Any error, even a bug, must not lose the other states.
            reason = clean_line(f"{type(error).__name__}: {error}")[:300]
            result.failures.append(StateFailure(state, reason, _kind(error)))
            continue
        result.notices.extend(found.notices)
        result.rejections.extend(found.rejections)
        result.gaps.extend(found.gaps)
    return result


def _collect_state(
    state: str, client: WarnClient, start: date, end: date, today: date
) -> CollectResult:
    files, gaps = LOADERS[state](client, start, end)
    result = CollectResult(gaps=gaps)
    seen: set[str] = set()
    for file in files:
        for raw in file.notices:
            try:
                notice = validate(raw, state, file, start, end, today)
                if notice and raw.cells in seen:
                    raise InvalidNoticeError("exact copy of another row")
            except InvalidNoticeError as error:
                name = clean_line(str(raw.company or ""))[:100]
                result.rejections.append(Rejection(f"{state} row {raw.row}: {name}", str(error)))
                continue
            if notice:
                seen.add(raw.cells)
                result.notices.append(notice)
    rejected = len(result.rejections)
    if rejected >= MANY_REJECTIONS and rejected > len(result.notices):
        reason = result.rejections[0].reason
        raise WarnError(f"{rejected} notices failed validation, the first because: {reason}")
    return result


def main(arguments: list[str]) -> int:
    """Print notices as JSON lines, and problems to stderr. Writes no files."""
    try:
        start, end = (date.fromisoformat(value) for value in arguments)
        result = collect(start, end)
    except ValueError as error:
        print(f"usage: python -m src.collect_warn START END ({error})", file=sys.stderr)
        return 2
    for notice in result.notices:
        print(json.dumps(asdict(notice), default=str))
    for rejection in result.rejections:
        print(f"skipped {rejection.source}: {rejection.reason}", file=sys.stderr)
    for gap in result.gaps:
        print(f"gap {gap}", file=sys.stderr)
    for failure in result.failures:
        label = "BLOCKED" if is_known_block(failure) else "FAILED"
        print(f"{label} {failure.state}: {failure.reason}", file=sys.stderr)
    return 0 if all(map(is_known_block, result.failures)) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

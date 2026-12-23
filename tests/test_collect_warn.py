"""Tests for src/collect_warn.py. No test touches the network. All companies are invented."""

import email.message
import hashlib
import io
import json
import socket
import urllib.error
import urllib.request
import urllib.response
from datetime import date
from typing import Any

import pytest

from src import collect_warn as warn
from src import config
from tests.xlsx_files import workbook

START = date(2026, 12, 1)
END = date(2026, 12, 22)
NOTICE = date(2026, 12, 10)
LAYOFF = date(2027, 2, 8)
NC_PAGE = warn.NC_PAGE.format(year=2026)
NC_FILE = "https://files.nc.gov/commerce/2026-12/warn%20summary%20report.csv?VersionId=a_b"
NC_LINK = f'<a href="/about">About</a> <a href="{NC_FILE}&amp;x=1">Export</a>'

CA_TITLE = ["WARN REPORT - 07/01/26 to 12/21/2026\nA detailed WARN summary"]
CA_HEADER = ["County/Parish", "Notice\nDate", "Effective \nDate", "Company", "No. Of\nEmployees"]
CA_ROW = ["Kern County", NOTICE, LAYOFF, "Acme Rockets", 120]
TX_ROW = {
    "job_site_name": "Bluebonnet Widgets",
    "notice_date": "2026-12-10T00:00:00.000",
    "layoff_date": "2027-02-08T00:00:00.000",
    "total_layoff_number": "75",
}
IL_HEADER = ["Location Name", "WARN Notice", "IEBS Id", "Revised Layoff", "Notification Date(s)"]
IL_ROW = ["Prairie Gears", True, "20261210001", 90, "12/10/2026"]
IL_EVENTS_HEADER = ["Location Name", "IEBS ID", "Layoff Count", "Event Date"]
IL_EVENT = ["Prairie Gears", "20261210001", 90, LAYOFF]
NC_HEADER = (
    "County,Date of Notice,Effective Date,WARN Notice: WARN Notice Name,"
    "Number affected at this location"
)
NC_ROW = '"Wake County",12/10/2026,2/8/2027,"Pine Mills, Inc.","1,200"'


@pytest.fixture(autouse=True)
def block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("a test tried to use the network")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


class FakeResponse(io.BytesIO):
    def __init__(self, body: bytes, headers: dict[str, str] | None = None) -> None:
        super().__init__(body)
        self.headers = headers or {}


class FakeStates:
    """Serves files by URL. A list is served in order, one entry per request."""

    def __init__(self, pages: dict[str, Any]) -> None:
        self.pages = pages
        self.now = 0.0
        self.seconds_per_check = 0.0
        self.sleeps: list[float] = []
        self.requests: list[tuple[urllib.request.Request, str, float]] = []
        self.client = warn.WarnClient(self.open, self.clock, self.sleeps.append)

    def clock(self) -> float:
        self.now += self.seconds_per_check
        return self.now

    def open(self, request: urllib.request.Request, domain: str, timeout: float) -> FakeResponse:
        self.requests.append((request, domain, timeout))
        page = self.pages.get(request.full_url, 404)
        if isinstance(page, list):
            page = page.pop(0)
        if isinstance(page, int):
            headers = email.message.Message()
            raise urllib.error.HTTPError(request.full_url, page, "error", headers, io.BytesIO())
        if isinstance(page, Exception):
            raise page
        return page if isinstance(page, FakeResponse) else FakeResponse(page)


def california(*rows: list[Any], header: list[Any] = CA_HEADER, title: Any = CA_TITLE) -> bytes:
    return workbook({"Index": [["x"]], "Detailed WARN Report ": [title, header, *rows]})


def illinois(rows: list[list[Any]], events: list[list[Any]]) -> bytes:
    return workbook(
        {"Layoffs": [IL_HEADER, *rows], "Scheduled Layoffs": [IL_EVENTS_HEADER, *events]}
    )


def texas(*rows: dict[str, Any]) -> bytes:
    return json.dumps(rows).encode()


def north_carolina(*rows: str) -> bytes:
    return "\r\n".join([NC_HEADER, *rows]).encode()


def states(**changes: Any) -> FakeStates:
    return FakeStates(
        {
            warn.CA_FILE: changes.get("ca", california(CA_ROW)),
            warn.TX_FILE: changes.get("tx", texas(TX_ROW)),
            warn.IL_FILE: changes.get("il", illinois([IL_ROW], [IL_EVENT])),
            NC_PAGE: changes.get("nc_page", NC_LINK.encode()),
            f"{NC_FILE}&x=1": changes.get("nc", north_carolina(NC_ROW)),
        }
    )


def collect(start: date = START, end: date = END, **changes: Any) -> warn.CollectResult:
    return warn.collect(start, end, states(**changes).client, today=END)


def failure(result: warn.CollectResult) -> str:
    """Return the only failure's reason, checking that the other states were kept."""
    assert len(result.failures) == 1
    assert {n.state for n in result.notices} == set(warn.LOADERS) - {result.failures[0].state}
    return result.failures[0].reason


def with_changes(row: list[Any], **changes: Any) -> list[Any]:
    """Return a California row with some values replaced."""
    names = ("county", "notice", "layoff", "company", "employees")
    return [changes.get(name, value) for name, value in zip(names, row, strict=True)]


def ca_rejection(**changes: Any) -> str:
    result = collect(ca=california(CA_ROW, with_changes(CA_ROW, **changes)))
    assert result.failures == []
    assert len(result.rejections) == 1 and len(result.notices) == 4
    assert result.rejections[0].source.startswith("CA row 4: ")
    return result.rejections[0].reason


# Each state


def test_collects_every_field_from_every_state() -> None:
    fake = states()
    result = warn.collect(START, END, fake.client, today=END)
    assert result.failures == [] and result.rejections == [] and result.gaps == []

    def notice(company: str, state: str, employees: int, page: str, data: bytes) -> warn.Notice:
        digest = hashlib.sha256(data).hexdigest()
        return warn.Notice(
            company, state, NOTICE, (NOTICE,), False, LAYOFF, employees, page, END, digest
        )

    assert result.notices == [
        notice("Acme Rockets", "CA", 120, warn.CA_PAGE, california(CA_ROW)),
        notice("Bluebonnet Widgets", "TX", 75, warn.TX_PAGE, texas(TX_ROW)),
        notice("Prairie Gears", "IL", 90, warn.IL_PAGE, illinois([IL_ROW], [IL_EVENT])),
        notice("Pine Mills, Inc.", "NC", 1200, NC_PAGE, north_carolina(NC_ROW)),
    ]
    assert len(fake.requests) == 5
    for request, _, timeout in fake.requests:
        assert request.get_header("User-agent") == config.WARN_USER_AGENT
        assert timeout == config.WARN_TIMEOUT_SECONDS


def test_columns_can_move() -> None:
    order = [4, 3, 0, 2, 1]
    moved = california([CA_ROW[i] for i in order], header=[CA_HEADER[i] for i in order])
    assert collect(ca=moved).notices[0].employees == 120


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"ca": california(CA_ROW, header=["County", *CA_HEADER[1:4], "Jobs"])}, "no header row"),
        ({"ca": california(CA_ROW, header=["Company", *CA_HEADER[1:]])}, "appears twice"),
        ({"ca": california()}, "no rows"),
        ({"ca": b"<html>blocked</html>"}, "unreadable workbook"),
        ({"ca": workbook({"Index": [["x"]]})}, "sheet not found"),
        ({"tx": b"[]"}, "no rows"),
        ({"tx": b"<html>blocked</html>"}, "JSONDecodeError"),
        ({"tx": b'{"error": true}'}, "not a list"),
        ({"tx": b"[1]"}, "not a list"),
        ({"tx": texas({k: v for k, v in TX_ROW.items() if k != "layoff_date"})}, "layoff_date"),
        ({"il": illinois([IL_ROW], [])}, "no rows"),
        ({"il": illinois([[*IL_ROW[:1], False, *IL_ROW[2:]]], [IL_EVENT])}, "marked as a WARN"),
        ({"nc": b""}, "no header row"),
        ({"nc": north_carolina()}, "no rows"),
        ({"nc": north_carolina('"unclosed')}, "Error"),
        ({"nc": b"<html>blocked</html>"}, "no header row"),
        ({"nc_page": b"<a href='/x.csv'>x</a>"}, "found 0"),
        ({"nc_page": b"<a href='/warn1.csv'>x</a><a href='/warn2.csv'>x</a>"}, "found 2"),
        ({"nc_page": b"<a href='https://nc.gov.example.com/warn.csv'>x</a>"}, "not https on nc"),
        ({"nc_page": b"<a href='http://files.nc.gov/warn.csv'>x</a>"}, "not https on nc"),
    ],
)
def test_bad_file_fails_that_state_only(changes: dict[str, Any], reason: str) -> None:
    assert reason in failure(collect(**changes))


def test_texas_fails_when_rows_may_be_cut_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(warn, "TX_LIMIT", 2)
    assert "limit of 2" in failure(collect(tx=texas(TX_ROW, TX_ROW)))


def test_csv_row_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "WARN_MAX_ROWS", 3)
    assert "more than 3 rows" in failure(collect(nc=north_carolina(NC_ROW, NC_ROW, NC_ROW)))


def test_california_reports_dates_before_the_file_starts() -> None:
    assert collect(start=date(2026, 7, 1)).gaps == []
    [gap] = collect(start=date(2026, 6, 30)).gaps
    assert gap.startswith("CA: the file starts at 2026-07-01")
    [gap] = collect(ca=california(CA_ROW, title=["WARN"])).gaps
    assert "does not say" in gap


def test_illinois_uses_the_earliest_layoff_and_the_total() -> None:
    later = ["Prairie Gears", IL_ROW[2], 30, date(2027, 3, 1)]
    first = ["Prairie Gears", IL_ROW[2], 60, LAYOFF]
    empty = ["Prairie Gears", IL_ROW[2], 0, date(2027, 1, 1)]
    result = collect(il=illinois([IL_ROW], [later, first, empty]))
    [notice] = [n for n in result.notices if n.state == "IL"]
    assert (notice.layoff_date, notice.employees) == (LAYOFF, 90)


@pytest.mark.parametrize(
    ("row", "event", "reason"),
    [
        ([*IL_ROW[:4], "12/10/2026, soon"], IL_EVENT, "known format"),
        ([*IL_ROW[:4], "12/23/2026, 12/10/2026"], IL_EVENT, "in the future"),
        ([*IL_ROW[:3], 91, IL_ROW[4]], IL_EVENT, "do not add up"),
        (IL_ROW, ["Prairie Gears", "other", 90, LAYOFF], "no scheduled layoff"),
        (IL_ROW, [*IL_EVENT[:3], None], "date is missing"),
        ([*IL_ROW[:4], None], IL_EVENT, "date is missing"),
    ],
)
def test_illinois_rejects_unclear_rows(row: list[Any], event: list[Any], reason: str) -> None:
    result = collect(il=illinois([row], [event]))
    assert result.failures == []
    assert reason in result.rejections[0].reason


def test_illinois_keeps_and_flags_rows_with_several_notice_dates() -> None:
    row = [*IL_ROW[:4], "12/10/2026, 6/1/2026, 11/2/2026"]
    result = collect(il=illinois([row], [IL_EVENT]))
    assert result.failures == [] and result.rejections == []
    [notice] = [n for n in result.notices if n.state == "IL"]
    assert notice.multiple_notice_dates is True
    # Only the latest date is in the range, but the earliest is the notice date.
    assert notice.notice_date == date(2026, 6, 1) < START
    assert notice.notice_dates == (date(2026, 6, 1), date(2026, 11, 2), NOTICE)
    assert (notice.layoff_date, notice.employees) == (LAYOFF, 90)


def test_several_notice_dates_all_outside_the_range_are_ignored() -> None:
    row = [*IL_ROW[:4], "11/2/2026, 6/1/2026"]
    result = collect(il=illinois([row], [IL_EVENT]))
    assert len(result.notices) == 3 and result.rejections == []


def test_a_repeated_notice_date_is_not_flagged() -> None:
    row = [*IL_ROW[:4], "12/10/2026, 12/10/2026"]
    [notice] = [n for n in collect(il=illinois([row], [IL_EVENT])).notices if n.state == "IL"]
    assert notice.notice_dates == (NOTICE,) and notice.multiple_notice_dates is False


def test_illinois_skips_rows_that_are_not_warn_notices() -> None:
    trade = ["Trade Petition", False, "2", 5, "12/10/2026"]
    result = collect(il=illinois([IL_ROW, trade], [IL_EVENT]))
    assert len(result.notices) == 4 and result.rejections == []


def test_north_carolina_reads_each_year_and_reports_missing_pages() -> None:
    result = collect(start=date(2025, 12, 1))
    assert result.failures == []
    assert "NC: no report page for 2025, so its notices are missing" in result.gaps
    assert "no report page" in failure(collect(nc_page=404))


# Fields


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"company": None}, "company name is missing"),
        ({"company": 12}, "company name is missing"),
        ({"company": " \u200b\n"}, "company name is missing"),
        ({"company": "x" * 201}, "company name is too long"),
        ({"notice": None}, "date is missing"),
        ({"notice": "soon"}, "known format"),
        ({"notice": "13/40/2026"}, "does not exist"),
        ({"notice": 120}, "not plausible"),
        ({"notice": 1e300}, "does not exist"),
        ({"notice": date(2026, 12, 23)}, "in the future"),
        ({"layoff": None}, "date is missing"),
        ({"layoff": "3/19/27 - 4/2/27"}, "known format"),
        ({"layoff": date(2026, 10, 10)}, "-61 days"),
        ({"layoff": date(2027, 12, 11)}, "366 days"),
        ({"employees": None}, "not a whole number"),
        ({"employees": "50-75"}, "not a whole number"),
        ({"employees": "1,20"}, "not a whole number"),
        ({"employees": "-5"}, "not a whole number"),
        ({"employees": 1.5}, "not a whole number"),
        ({"employees": True}, "not a whole number"),
        ({"employees": 0}, "out of range"),
        ({"employees": 1_000_001}, "out of range"),
        ({}, "exact copy"),
    ],
)
def test_bad_rows_are_skipped_with_a_reason(changes: dict[str, Any], reason: str) -> None:
    assert reason in ca_rejection(**changes)


@pytest.mark.parametrize(
    "changes",
    [
        {"company": "x" * 200},
        {"notice": START, "layoff": START},
        {"notice": END},
        {"notice": "12/1/2026"},
        {"layoff": date(2026, 10, 11)},
        {"layoff": date(2027, 12, 10)},
        {"employees": 1},
        {"employees": 1_000_000},
        # The same company and dates at another site is a separate notice.
        {"county": "Napa County"},
    ],
)
def test_boundary_values_are_kept(changes: dict[str, Any]) -> None:
    result = collect(ca=california(CA_ROW, with_changes(CA_ROW, **changes)))
    assert result.rejections == [] and len(result.notices) == 5


def test_company_name_is_cleaned() -> None:
    result = collect(ca=california(with_changes(CA_ROW, company=" Acme\n Rockets\x7f\u202e ")))
    assert result.notices[0].company == "Acme Rockets"


def test_notices_outside_the_range_are_ignored() -> None:
    rows = [with_changes(CA_ROW, notice=day) for day in (date(2026, 11, 30), date(2026, 12, 21))]
    result = collect(end=date(2026, 12, 20), ca=california(CA_ROW, *rows))
    assert len(result.notices) == 4 and result.rejections == []


def test_decades_of_old_notices_are_ignored() -> None:
    old = [["Old Gears", True, str(year), 5, f"1/9/{year}"] for year in range(1987, 2007)]
    result = collect(il=illinois([*old, IL_ROW], [IL_EVENT]))
    assert result.failures == [] and result.rejections == [] and len(result.notices) == 4


def test_mostly_bad_rows_fail_the_state() -> None:
    rows = [with_changes(CA_ROW, notice="Dec 10")] * 10
    assert "10 notices failed validation" in failure(collect(ca=california(CA_ROW, *rows)))


def test_start_after_end() -> None:
    with pytest.raises(ValueError, match="is after end"):
        warn.collect(END, START, states().client)


# Network


def test_temporary_errors_are_retried() -> None:
    fake = states(tx=[503, TimeoutError("slow"), texas(TX_ROW)])
    assert warn.collect(START, END, fake.client, today=END).failures == []
    assert fake.sleeps == [2.0, 4.0]


@pytest.mark.parametrize(
    ("page", "reason", "attempts"),
    [
        ([429, 429, 429], "Gave up", 3),
        ([TimeoutError("slow")] * 3, "slow", 3),
        ([403], "HTTP 403", 1),
        ([404], "HTTP 404", 1),
        ([302], "HTTP 302", 1),
        ([FakeResponse(b"[", {"Content-Length": "50"}) for _ in range(3)], "IncompleteRead", 3),
    ],
)
def test_network_failures(page: list[Any], reason: str, attempts: int) -> None:
    fake = states(tx=page)
    assert reason in failure(warn.collect(START, END, fake.client, today=END))
    assert sum(request.full_url == warn.TX_FILE for request, _, _ in fake.requests) == attempts


def test_size_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    assert config.WARN_MAX_BYTES == 25_000_000
    body = texas(TX_ROW)
    fake = FakeStates({warn.TX_FILE: body})
    monkeypatch.setattr(config, "WARN_MAX_BYTES", len(body))
    assert fake.client.get(warn.TX_FILE, warn.TX_DOMAIN) == body
    monkeypatch.setattr(config, "WARN_MAX_BYTES", len(body) - 1)
    with pytest.raises(warn.WarnError, match="File over"):
        fake.client.get(warn.TX_FILE, warn.TX_DOMAIN)


def test_slow_download_is_stopped() -> None:
    fake = states()
    fake.seconds_per_check = config.WARN_DOWNLOAD_SECONDS + 1
    with pytest.raises(warn.WarnError, match="Took over"):
        fake.client.get(warn.TX_FILE, warn.TX_DOMAIN)


@pytest.mark.parametrize(
    "url",
    [
        "http://edd.ca.gov/a",
        "file:///etc/passwd",
        "https://ca.gov/a",
        "https://evil-edd.ca.gov/a",
        "https://edd.ca.gov.example.com/a",
        "https://example.com/edd.ca.gov",
        "https://user@edd.ca.gov/a",
        "https://edd.ca.gov:8443/a",
        "https://edd.ca.gov:x/a",
        "https://edd.ca.gov/a b",
        "https://edd.ca.gov/a\r\nHost: x",
    ],
)
def test_unsafe_urls_are_refused_before_any_request(url: str) -> None:
    fake = states()
    with pytest.raises(warn.WarnError):
        fake.client.get(url, warn.CA_DOMAIN)
    assert fake.requests == []


class Redirecting(urllib.request.HTTPSHandler):
    """Answers the first request with a redirect and later ones with a page."""

    def __init__(self, target: str) -> None:
        super().__init__()
        self.target = target
        self.visited: list[str] = []

    def https_open(self, req: urllib.request.Request) -> Any:
        self.visited.append(req.full_url)
        headers = email.message.Message()
        first = len(self.visited) == 1
        if first:
            headers["Location"] = self.target
        response = urllib.response.addinfourl(
            io.BytesIO(b"ok"), headers, req.full_url, 302 if first else 200
        )
        response.msg = "x"  # type: ignore[attr-defined]
        return response


@pytest.mark.parametrize(
    ("target", "allowed"),
    [
        ("/new", True),
        ("https://www.edd.ca.gov/new", True),
        ("http://edd.ca.gov/new", False),
        ("https://example.com/new", False),
    ],
)
def test_redirects_stay_on_the_state_domain(target: str, allowed: bool) -> None:
    handler = Redirecting(target)
    opener = urllib.request.build_opener(warn.SameDomainRedirects(warn.CA_DOMAIN), handler)
    if allowed:
        assert opener.open("https://edd.ca.gov/a").read() == b"ok"
        assert len(handler.visited) == 2
    else:
        with pytest.raises(warn.WarnError):
            opener.open("https://edd.ca.gov/a")
        assert len(handler.visited) == 1


# Command line


def test_exit_code_and_output(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    results = [collect(), collect(tx=403)]
    monkeypatch.setattr(warn, "collect", lambda start, end: results.pop(0))
    assert warn.main(["2026-12-01", "2026-12-22"]) == 0
    assert json.loads(capsys.readouterr().out.splitlines()[0])["notice_date"] == "2026-12-10"
    # The other states are still printed when one fails.
    assert warn.main(["2026-12-01", "2026-12-22"]) == 1
    output = capsys.readouterr()
    assert len(output.out.splitlines()) == 3 and "FAILED TX" in output.err


@pytest.mark.parametrize("arguments", [[], ["2026-12-01"], ["yesterday", "today"]])
def test_bad_arguments(arguments: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    assert warn.main(arguments) == 2
    assert "usage" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("page", "kind"),
    [
        ([403], "HTTP 403"),
        ([503] * 3, "HTTP 503"),
        ([TimeoutError("slow")] * 3, "timeout"),
        ([urllib.error.URLError(TimeoutError("slow"))] * 3, "timeout"),
        ([urllib.error.URLError(ConnectionResetError("reset"))] * 3, "ConnectionResetError"),
        ([b"<html>https://example.com/ blocked</html>"], "JSONDecodeError"),
        ([b"[]"], "WarnError"),
    ],
)
def test_failure_kind_is_a_fixed_code(page: list[Any], kind: str) -> None:
    fake = states(tx=page)
    (failed,) = warn.collect(START, END, fake.client, today=END).failures
    assert (failed.state, failed.kind) == ("TX", kind)

"""Tests for src/collect_edgar.py. No test touches the network."""

import email.message
import io
import json
import socket
import urllib.error
import urllib.request
from datetime import date
from typing import Any

import pytest

from src import collect_edgar as edgar
from src import config

DAY = date(2026, 12, 17)
CIK = "1234567"
ACCESSION = "0001234567-26-000001"
LISTING = "edgar/daily-index/2026/QTR4/index.json"
INDEX = "edgar/daily-index/2026/QTR4/master.20261217.idx"
FOLDER = f"edgar/data/{CIK}/000123456726000001/"
HEADER = f"{FOLDER}{ACCESSION}.hdr.sgml"
SUBMISSION = f"edgar/data/{CIK}/{ACCESSION}.txt"
BODY = (
    "<html><body><p>Item&#160;2.05 Costs Associated with Exit or Disposal Activities.</p>"
    "<p>The company will cut 120 jobs.</p><p>SIGNATURE</p></body></html>"
)


@pytest.fixture(autouse=True)
def block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("a test tried to use the network")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


class FakeClock:
    def __init__(self) -> None:
        self.now = 100.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class FakeResponse(io.BytesIO):
    def __init__(self, body: bytes, headers: dict[str, str] | None = None) -> None:
        super().__init__(body)
        self.headers = headers or {}


class FakeSec:
    """Serves pages by path. A list is served in order, one entry per request."""

    def __init__(self, pages: dict[str, Any]) -> None:
        self.pages = pages
        self.clock = FakeClock()
        self.requests: list[urllib.request.Request] = []
        self.timeouts: list[float] = []
        self.starts: list[float] = []
        self.client = edgar.EdgarClient(self.open, self.clock, self.clock.sleep)

    def open(self, request: urllib.request.Request, timeout: float) -> FakeResponse:
        self.requests.append(request)
        self.timeouts.append(timeout)
        self.starts.append(self.clock.now)
        page = self.pages.get(request.full_url.removeprefix(config.SEC_ARCHIVES_URL), 404)
        if isinstance(page, list):
            page = page.pop(0)
        if isinstance(page, int):
            raise urllib.error.HTTPError(
                request.full_url, page, "error", email.message.Message(), io.BytesIO()
            )
        if isinstance(page, Exception):
            raise page
        return page if isinstance(page, FakeResponse) else FakeResponse(page.encode())


def listing(*days: str) -> str:
    names = [f"{kind}.{day}.idx" for day in days for kind in ("form", "master")]
    return json.dumps({"directory": {"item": [{"name": name} for name in names]}})


def index(*rows: str) -> str:
    return "\n".join(["Description: Daily Index", "", edgar.INDEX_COLUMNS, "-" * 80, *rows]) + "\n"


def index_row(cik: str = CIK, name: str = "ACME CORP", form: str = "8-K", filed: str = "20261217",
              accession: str = ACCESSION) -> str:
    return f"{cik}|{name}|{form}|{filed}|edgar/data/{cik}/{accession}.txt"


def header(items: tuple[str, ...] = ("2.05", "9.01"), accession: str = ACCESSION, form: str = "8-K",
           cik: str = "0001234567", filed: str = "20261217") -> str:
    lines = [f"<ACCESSION-NUMBER>{accession}", f"<TYPE>{form}", *(f"<ITEMS>{i}" for i in items),
             f"<FILING-DATE>{filed}", "<CONFORMED-NAME>ACME CORP", f"<CIK>{cik}"]
    return "\n".join(lines)


def submission(body: str = BODY, filename: str = "acme-8k.htm", form: str = "8-K") -> str:
    return (
        f"<SEC-HEADER>x</SEC-HEADER>\n<DOCUMENT>\n<TYPE>{form}\n<SEQUENCE>1\n<FILENAME>{filename}\n"
        f"<TEXT>\n{body}\n</TEXT>\n</DOCUMENT>\n<DOCUMENT>\n<TYPE>EX-99.1\n"
    )


def sec(**changes: Any) -> FakeSec:
    pages: dict[str, Any] = {
        LISTING: changes.get("listing", listing("20261217")),
        INDEX: changes.get("index", index(index_row())),
        HEADER: changes.get("header", header()),
        SUBMISSION: changes.get("submission", submission()),
    }
    return FakeSec(pages)


# Collecting


def test_collect_returns_every_field() -> None:
    result = edgar.collect(DAY, DAY, sec().client)
    assert result.rejections == [] and result.missing_days == []
    assert result.filings == [
        edgar.Filing(
            form="8-K",
            company="ACME CORP",
            cik=CIK,
            filing_date=DAY,
            accession=ACCESSION,
            url=f"https://www.sec.gov/Archives/{FOLDER}acme-8k.htm",
            excerpt="Item 2.05 Costs Associated with Exit or Disposal Activities.\n"
            "The company will cut 120 jobs.",
            pages=(
                (
                    f"https://www.sec.gov/Archives/{FOLDER}acme-8k.htm",
                    "Item 2.05 Costs Associated with Exit or Disposal Activities.\n"
                    "The company will cut 120 jobs.\nSIGNATURE",
                ),
            ),
        )
    ]
    assert result.days_read == [DAY] and result.failure is None


def test_item_2_05_alone_is_collected() -> None:
    assert len(edgar.collect(DAY, DAY, sec(header=header(("2.05",))).client).filings) == 1


def test_filing_without_a_useful_item_is_ignored_and_not_downloaded() -> None:
    fake = sec(header=header(("5.02", "9.01")))
    result = edgar.collect(DAY, DAY, fake.client)
    assert result.filings == [] and result.rejections == []
    assert fake.client.request_count == 3


def exhibit(body: str, kind: str = "EX-99.1", filename: str = "release.htm") -> str:
    return (
        f"<DOCUMENT>\n<TYPE>{kind}\n<SEQUENCE>2\n<FILENAME>{filename}\n"
        f"<TEXT>\n{body}\n</TEXT>\n</DOCUMENT>\n"
    )


NEW_LAYOFF = "<p>Acme will reduce its workforce by approximately 400 employees.</p>"


@pytest.mark.parametrize("item", ["2.02", "7.01", "8.01"])
def test_other_items_count_only_with_a_new_layoff(item: str) -> None:
    head = header((item, "9.01"))
    found = edgar.collect(DAY, DAY, sec(header=head, submission=submission(NEW_LAYOFF)).client)
    sentence = "Acme will reduce its workforce by approximately 400 employees."
    assert found.filings[0].excerpt == sentence
    for text in ("<p>Revenue rose.</p>", "<p>Last year we cut 400 jobs.</p>"):
        nothing = edgar.collect(DAY, DAY, sec(header=head, submission=submission(text)).client)
        assert nothing.filings == [] and nothing.days_read == [DAY]


def test_a_6_k_is_read_with_its_press_release() -> None:
    text = submission("<p>Exhibit list.</p>", "acme-6k.htm", "6-K").split("<DOCUMENT>\n<TYPE>EX")[0]
    text += exhibit(NEW_LAYOFF) + exhibit("<p>120 jobs cut</p>", "EX-101.INS", "data.xml")
    fake = sec(
        index=index(index_row(form="6-K")), header=header((), form="6-K"), submission=text
    )
    (found,) = edgar.collect(DAY, DAY, fake.client).filings
    assert found.form == "6-K"
    assert found.url.endswith("/release.htm")
    assert [url.rsplit("/", 1)[1] for url, _ in found.pages] == ["acme-6k.htm", "release.htm"]


def test_days_already_handled_are_not_read_again() -> None:
    fake = sec()
    result = edgar.collect(DAY, DAY, fake.client, skip={DAY})
    assert (result.filings, result.days_read, result.missing_days) == ([], [], [])
    assert fake.client.request_count == 1


def test_a_failure_keeps_the_days_already_read() -> None:
    fake = sec(listing=listing("20261217", "20261218"))
    fake.pages["edgar/daily-index/2026/QTR4/master.20261218.idx"] = 403
    result = edgar.collect(DAY, date(2026, 12, 18), fake.client)
    assert result.days_read == [DAY] and len(result.filings) == 1
    assert isinstance(result.failure, edgar.EdgarError)


def test_amendments_and_other_forms_are_skipped() -> None:
    fake = sec(index=index(index_row(form="8-K/A"), index_row(form="10-K")))
    result = edgar.collect(DAY, DAY, fake.client)
    assert result.filings == [] and result.rejections == []
    assert fake.client.request_count == 2


def test_duplicate_accession_is_collected_once() -> None:
    fake = sec(index=index(index_row(), index_row(cik="7654321", name="ACME SUB")))
    assert [f.cik for f in edgar.collect(DAY, DAY, fake.client).filings] == [CIK]


def test_reversed_range_is_refused() -> None:
    with pytest.raises(ValueError, match="after end"):
        edgar.collect(DAY, date(2026, 12, 16), sec().client)


def test_missing_weekdays_are_reported_but_weekends_are_not() -> None:
    result = edgar.collect(DAY, date(2026, 12, 21), sec().client)
    assert result.missing_days == [date(2026, 12, 18), date(2026, 12, 21)]
    assert len(result.filings) == 1


def test_range_across_a_year_reads_both_quarters() -> None:
    first_quarter = "edgar/daily-index/2027/QTR1/"
    fake = FakeSec({
        LISTING: listing("20261231"),
        "edgar/daily-index/2026/QTR4/master.20261231.idx": index(),
        f"{first_quarter}index.json": listing("20270104"),
        f"{first_quarter}master.20270104.idx": index(),
    })
    result = edgar.collect(date(2026, 12, 31), date(2027, 1, 4), fake.client)
    assert result.missing_days == [date(2027, 1, 1)]
    assert fake.client.request_count == 4


def test_new_quarter_without_a_listing_is_reported_as_missing() -> None:
    result = edgar.collect(DAY, date(2027, 1, 1), sec().client)
    assert date(2027, 1, 1) in result.missing_days


def test_no_listing_at_all_fails() -> None:
    with pytest.raises(edgar.EdgarError, match="No daily index listing"):
        edgar.collect(DAY, DAY, FakeSec({}).client)


def test_listed_index_that_is_missing_fails() -> None:
    with pytest.raises(edgar.NotFoundError):
        edgar.collect(DAY, DAY, FakeSec({LISTING: listing("20261217")}).client)


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"header": 404}, "HTTP 404"),
        ({"header": header(accession="0001234567-26-000002")}, "accession number does not match"),
        ({"header": header(form="8-K/A")}, "form type does not match"),
        ({"header": header(cik="0007654321")}, "CIK does not match"),
        ({"header": header(filed="20261216")}, "filing date does not match"),
        ({"submission": "<DOCUMENT>"}, "main document not found"),
        ({"submission": submission(form="EX-99.1")}, "not the 8-K"),
        ({"submission": submission(filename="../evil.htm")}, "filename"),
        ({"submission": submission(filename="a.htm?x=1")}, "filename"),
        ({"submission": submission(filename="//evil.com/a.htm")}, "filename"),
        ({"submission": submission(body="<p>No such section</p>")}, "section not found"),
    ],
)
def test_bad_filing_is_rejected_with_a_reason(changes: dict[str, Any], reason: str) -> None:
    result = edgar.collect(DAY, DAY, sec(**changes).client)
    assert result.filings == []
    assert [r.source for r in result.rejections] == [ACCESSION]
    assert reason in result.rejections[0].reason


# Index parsing


@pytest.mark.parametrize("text", ["", "[]", '{"directory": {}}', listing("20261399")])
def test_bad_listing_fails(text: str) -> None:
    with pytest.raises(edgar.EdgarError):
        edgar.parse_listing(text)


def test_index_without_expected_columns_fails() -> None:
    with pytest.raises(edgar.EdgarError, match="columns"):
        edgar.parse_index("<html>Sorry</html>", DAY, DAY)


@pytest.mark.parametrize(
    ("row", "reason"),
    [
        ("1234567|ACME|8-K|20261217", "5 fields"),
        (index_row(name="ACME|INC"), "5 fields"),
        (index_row(cik="12345678901"), "file path"),
        (index_row(accession="0001234567-26-1"), "file path"),
        (f"999|ACME|8-K|20261217|{SUBMISSION}", "CIK does not match"),
        (index_row(cik="0"), "CIK is not"),
        (index_row(name=" \x07 "), "name is empty"),
        (index_row(name="A" * 201), "name is too long"),
        (index_row(filed="2026-12-17"), "not YYYYMMDD"),
        (index_row(filed="20261232"), "does not exist"),
        (index_row(filed="20261216"), "outside the requested range"),
    ],
)
def test_bad_index_row_is_rejected_and_others_are_kept(row: str, reason: str) -> None:
    rows, rejections = edgar.parse_index(index(row, index_row()), DAY, DAY)
    assert [r.accession for r in rows] == [ACCESSION]
    assert len(rejections) == 1 and reason in rejections[0].reason


def test_company_name_is_cleaned() -> None:
    assert edgar.parse_name("  ACME\u200b \x1b CORP\t") == "ACME CORP"


# Excerpts


def test_heading_split_across_tags_and_cells() -> None:
    body = (
        "<table><tr><td><b>It</b><b>em&nbsp;2.0</b>5.</td><td>Costs Associated with Exit or "
        "Disposal Activities</td></tr></table><div>Body text.</div><div>Item 9.01 Exhibits</div>"
    )
    assert edgar.extract_item(edgar.html_to_text(body)) == (
        "Item 2.05. Costs Associated with Exit or Disposal Activities\nBody text."
    )


def test_cross_references_do_not_start_or_end_the_section() -> None:
    text = (
        "Item 2.02 Results\nItem 2.05 of this report is incorporated here.\nSee Item 2.05.\n"
        "Item 2.05 Costs\nFirst.\nItem 2.02 above is incorporated.\nLast.\nItem 7.01 Reg FD\nOther."
    )
    assert edgar.extract_item(text) == (
        "Item 2.05 Costs\nFirst.\nItem 2.02 above is incorporated.\nLast."
    )


def test_heading_without_a_body_is_passed_over() -> None:
    title = "Item 2.05 Costs Associated with Exit or Disposal Activities"
    text = f"{title}\nItem 9.01 Exhibits\n{title}\nReal text.\nSIGNATURES\nJane Doe"
    assert edgar.extract_item(text) == f"{title}\nReal text."


def test_long_excerpt_is_cut() -> None:
    excerpt = edgar.extract_item("Item 2.05 Costs\n" + "a" * 6_000)
    assert len(excerpt) == edgar.MAX_EXCERPT_LENGTH


def test_hidden_content_is_not_extracted() -> None:
    body = "<ix:header>hidden</ix:header><style>p {}</style><script>x()</script><p>Shown</p>"
    assert edgar.html_to_text(body) == "Shown"


def test_plain_text_document_keeps_its_lines() -> None:
    fake = sec(submission=submission("<PAGE>\nItem 2.05 Costs\nCut 5 &amp; more.\nSIGNATURE", "a.txt"))
    assert edgar.collect(DAY, DAY, fake.client).filings[0].excerpt == (
        "Item 2.05 Costs\nCut 5 & more."
    )


# Network behaviour


def test_every_request_has_user_agent_timeout_and_spacing() -> None:
    fake = sec()
    edgar.collect(DAY, DAY, fake.client)
    assert len(fake.requests) == 4
    assert {r.get_header("User-agent") for r in fake.requests} == {
        "Botsourced corrections@coldwirelabs.com"
    }
    assert set(fake.timeouts) == {config.SEC_TIMEOUT_SECONDS}
    gaps = [later - earlier for earlier, later in zip(fake.starts, fake.starts[1:])]
    assert min(gaps) >= 0.2 - 1e-9


@pytest.mark.parametrize(
    "failure", [429, 500, 503, TimeoutError("slow"), urllib.error.URLError("reset")]
)
def test_temporary_failure_is_retried_with_backoff(failure: Any) -> None:
    fake = FakeSec({"a": [failure, failure, "ok"]})
    assert fake.client.get("a", 100) == "ok"
    assert fake.clock.sleeps == [2.0, 4.0]
    assert fake.client.request_count == 3


def test_gives_up_after_three_attempts() -> None:
    fake = FakeSec({"a": [503, 503, 503]})
    with pytest.raises(edgar.EdgarError, match="after 3 attempts"):
        fake.client.get("a", 100)


@pytest.mark.parametrize("status", [301, 302, 400, 403])
def test_block_or_redirect_stops_the_run_without_a_retry(status: int) -> None:
    fake = sec(header=status)
    with pytest.raises(edgar.EdgarError, match=f"HTTP {status}"):
        edgar.collect(DAY, DAY, fake.client)
    assert fake.client.request_count == 3


def test_redirect_handler_never_follows() -> None:
    handler = edgar.NoRedirects()
    request = urllib.request.Request("https://www.sec.gov/a")
    assert handler.redirect_request(request, None, 302, "", {}, "https://evil.com/") is None


def test_oversized_response_fails() -> None:
    with pytest.raises(edgar.EdgarError, match="over 10 bytes"):
        FakeSec({"a": "x" * 11}).client.get("a", 10)


def test_truncated_response_is_retried() -> None:
    fake = FakeSec({"a": [FakeResponse(b"par", {"Content-Length": "7"}), "partial"]})
    assert fake.client.get("a", 100) == "partial"


def test_reading_stops_at_a_marker_split_across_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(edgar, "READ_CHUNK_BYTES", 4)
    # Reading on past the marker would hit the 100 byte limit and fail.
    response = FakeResponse(b"abc</DOCUMENT>" + b"z" * 1_000)
    text = FakeSec({"a": response}).client.get("a", 100, stop_after=b"</DOCUMENT>")
    assert text == "abc</DOCUMENT>"


def test_text_that_is_not_utf_8_is_decoded() -> None:
    assert FakeSec({"a": FakeResponse(b"caf\xe9")}).client.get("a", 100) == "café"

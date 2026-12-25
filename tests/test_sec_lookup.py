"""Tests for src/sec_lookup.py. No test touches the network. All filings are invented."""

import json
from dataclasses import replace
from datetime import date
from typing import Any

import pytest

from src import config
from src.collect_edgar import EdgarError, Filing
from src.sec_lookup import (
    SecLookup,
    name_key,
    parse_companies,
    parse_submissions,
    ticker_key,
)
from tests.test_collect_edgar import (
    ACCESSION,
    CIK,
    HEADER,
    SUBMISSION,
    FakeSec,
    block_network,  # noqa: F401 - an autouse fixture
    header,
    submission,
)

FILED = date(2026, 12, 17)
SUBMISSIONS = f"https://data.sec.gov/submissions/CIK{CIK:0>10}.json"
WINDOW = date(2026, 12, 16), date(2026, 12, 23)


def companies(*names: tuple[int, str]) -> str:
    rows = [{"cik_str": cik, "ticker": f"T{cik}", "title": name} for cik, name in names]
    return json.dumps({str(number): row for number, row in enumerate(rows)})


def filings(*rows: tuple[str, str, str]) -> str:
    form, filed, accession = (list(column) for column in zip(*rows, strict=True))
    recent = {"form": form, "filingDate": filed, "accessionNumber": accession}
    return json.dumps({"filings": {"recent": recent}})


def fake(**changes: Any) -> FakeSec:
    pages = {
        config.SEC_COMPANIES_URL: companies((int(CIK), "ACME CORP"), (9, "Acme Boats Inc")),
        SUBMISSIONS: filings(("8-K", "2026-12-17", ACCESSION)),
        HEADER: header(),
        SUBMISSION: submission(),
    }
    return FakeSec(pages | changes)


def find(sec: FakeSec, company: str = "Acme", day: date = FILED, **names: str) -> list[Filing]:
    return list(SecLookup(sec.client).find(company, day, **names))


def test_a_companys_filing_is_found_by_name() -> None:
    sec = fake()
    (found,) = find(sec, "Acme, Inc.")
    assert (found.form, found.company, found.filing_date) == ("8-K", "ACME CORP", FILED)
    assert "The company will cut 120 jobs." in found.pages[0][1]
    urls = [request.full_url for request in sec.requests]
    assert urls[:2] == [config.SEC_COMPANIES_URL, SUBMISSIONS]
    assert all(url.startswith(config.SEC_ARCHIVES_URL) for url in urls[2:])
    agents = {request.get_header("User-agent") for request in sec.requests}
    assert agents == {config.SEC_USER_AGENT}
    gaps = [b - a for a, b in zip(sec.starts, sec.starts[1:], strict=False)]
    assert min(gaps) >= 0.199


@pytest.mark.parametrize("company", ["Acme Rockets", "Acm", "Rockets", "Boats"])
def test_the_name_must_match_word_for_word(company: str) -> None:
    sec = fake()
    assert find(sec, company) == [] and len(sec.requests) == 1


def test_two_companies_with_one_name_are_not_told_apart() -> None:
    names = companies((int(CIK), "ACME CORP"), (9, "Acme Inc"))
    assert find(fake(**{config.SEC_COMPANIES_URL: names})) == []


@pytest.mark.parametrize(
    ("announced", "count"),
    [("2026-12-10", 0), ("2026-12-11", 1), ("2026-12-18", 1), ("2026-12-19", 0)],
)
def test_the_window_is_one_day_before_to_six_after(announced: str, count: int) -> None:
    assert len(find(fake(), day=date.fromisoformat(announced))) == count


def test_filings_already_read_come_first_and_are_not_read_again() -> None:
    url = "https://www.sec.gov/a.htm"
    read = Filing("8-K", "Acme Corp", CIK, FILED, ACCESSION, url, "", ((url, "text"),))
    old = replace(read, filing_date=date(2026, 11, 1))
    other = replace(read, company="Beta Boats")
    sec = fake()
    lookup = SecLookup(sec.client, read=[old, other, read])
    found = lookup.find("Acme", FILED)
    assert next(found) == read and sec.requests == []
    assert list(found) == [] and len(sec.requests) == 2


def test_the_list_of_companies_is_read_once() -> None:
    sec = fake()
    lookup = SecLookup(sec.client)
    for company in ("Beta Boats", "Gamma Boats"):
        assert list(lookup.find(company, FILED)) == []
    assert len(sec.requests) == 1


def test_a_bad_filing_is_left_out() -> None:
    assert find(fake(**{HEADER: header(cik="0000000009")})) == []
    assert find(fake(**{SUBMISSION: 404})) == []
    assert find(fake(**{HEADER: header(items=("5.02",))})) == []


@pytest.mark.parametrize("url", [config.SEC_COMPANIES_URL, SUBMISSIONS])
@pytest.mark.parametrize("page", [403, "<html>", "[]", "{}"])
def test_a_failure_is_an_error_and_not_an_empty_result(url: str, page: Any) -> None:
    with pytest.raises(EdgarError):
        find(fake(**{url: page}))


@pytest.mark.parametrize(
    "url",
    [
        "https://efts.sec.gov/LATEST/search-index?q=acme",
        "https://data.sec.gov/api/xbrl/frames.json",
        "http://www.sec.gov/files/company_tickers.json",
        "https://data.sec.gov/submissions/CIK1.json",
        f"{SUBMISSIONS}?x=1",
        "https://example.com/",
    ],
)
def test_only_the_two_agreed_addresses_are_read(url: str) -> None:
    sec = fake()
    with pytest.raises(EdgarError):
        sec.client.get_data(url, 1000)
    assert sec.requests == []


def test_bad_rows_are_left_out() -> None:
    rows = [
        ("8-K", "2026-12-17", ACCESSION),
        ("10-K", "2026-12-17", ACCESSION),
        ("8-K", "2026-13-17", ACCESSION),
        ("8-K", "2026-12-17", "../../etc"),
        ("8-K", "2026-12-01", ACCESSION),
    ]
    assert len(parse_submissions(filings(*rows), CIK, "ACME CORP", WINDOW)) == 1
    bad = {"cik_str": "x", "ticker": "BAD", "title": "Bad"}
    good = {"cik_str": 7, "ticker": "GOOD", "title": "Good Co"}
    listed = parse_companies(json.dumps({"0": bad, "1": good}))
    assert list(listed.by_name) == [("good",)] and list(listed.by_ticker) == ["GOOD"]


# --- The form type of a page ---

FOLDER = f"https://www.sec.gov/Archives/edgar/data/{CIK}"


@pytest.mark.parametrize(
    "page",
    [
        f"{ACCESSION.replace('-', '')}/ex99-1.htm",
        f"{ACCESSION.replace('-', '')}/{ACCESSION}-index.htm",
        f"{ACCESSION}.txt",
    ],
)
@pytest.mark.parametrize("form", ["8-K", "6-K/A", "10-Q", "SC 13D"])
def test_the_form_of_a_page(page: str, form: str) -> None:
    listed = filings(("4", "2026-12-18", "0000000009-26-000009"), (form, "2025-01-02", ACCESSION))
    sec = fake(**{SUBMISSIONS: listed})
    assert SecLookup(sec.client).form_of(f"{FOLDER}/{page}") == form
    assert [request.full_url for request in sec.requests] == [SUBMISSIONS]


@pytest.mark.parametrize(
    "url", ["https://www.sec.gov/news/a.htm", f"{FOLDER}/", f"{FOLDER}/{'1' * 19}/a.htm"]
)
def test_a_page_without_an_accession_number_has_no_form(url: str) -> None:
    sec = fake()
    assert SecLookup(sec.client).form_of(url) == "" and sec.requests == []


@pytest.mark.parametrize(
    "listed",
    [404, filings(("8-K", "2026-12-17", "0000000009-26-000009")), filings(("<b>", "x", ACCESSION))],
)
def test_a_filing_that_is_not_listed_has_no_form(listed: Any) -> None:
    sec = fake(**{SUBMISSIONS: listed})
    assert SecLookup(sec.client).form_of(f"{FOLDER}/{ACCESSION}.txt") == ""


def test_the_form_of_a_filing_already_read_is_known() -> None:
    url = f"{FOLDER}/{ACCESSION}.txt"
    read = Filing("6-K", "Acme Corp", CIK, FILED, ACCESSION, url, "", ((url, "text"),))
    sec = fake()
    assert SecLookup(sec.client, read=[read]).form_of(url) == "6-K" and sec.requests == []


@pytest.mark.parametrize("page", [403, "", "<html>", "[]", "{}"])
def test_a_failed_form_lookup_is_an_error(page: Any) -> None:
    with pytest.raises(EdgarError):
        SecLookup(fake(**{SUBMISSIONS: page}).client).form_of(f"{FOLDER}/{ACCESSION}.txt")


# --- The legal name and the ticker ---


@pytest.mark.parametrize("names", [{"legal_name": "Acme Corp"}, {"ticker": f"T{CIK}"}])
def test_the_legal_name_or_the_ticker_is_enough(names: dict[str, str]) -> None:
    (found,) = find(fake(), "Rocket Shop", **names)
    assert found.company == "ACME CORP"


@pytest.mark.parametrize("names", [{"ticker": "T9"}, {"legal_name": "Acme Boats"}])
def test_names_that_lead_to_two_companies_are_refused(names: dict[str, str]) -> None:
    sec = fake()
    assert find(sec, "Acme", **names) == [] and len(sec.requests) == 1


@pytest.mark.parametrize("ticker", ["", "T", "T123", "ACME"])
def test_an_unknown_ticker_matches_nothing(ticker: str) -> None:
    assert find(fake(), "Rocket Shop", ticker=ticker) == []


def test_a_filing_already_read_is_found_by_ticker() -> None:
    url = "https://www.sec.gov/a.htm"
    read = Filing("8-K", "Acme Corp", CIK, FILED, ACCESSION, url, "", ((url, "text"),))
    sec = fake()
    lookup = SecLookup(sec.client, read=[read])
    assert list(lookup.find("Rocket Shop", FILED, ticker=f"T{CIK}")) == [read]
    assert len(sec.requests) == 2


def test_two_filings_already_read_from_companies_with_one_name_are_refused() -> None:
    url = "https://www.sec.gov/a.htm"
    read = Filing("8-K", "Acme Corp", CIK, FILED, ACCESSION, url, "", ((url, "text"),))
    sec = fake()
    lookup = SecLookup(sec.client, read=[read, replace(read, cik="9")])
    assert list(lookup.find("Acme", FILED)) == []


@pytest.mark.parametrize(
    ("name", "listed"),
    [
        ("Widgetco.com, Inc.", "WIDGETCO COM INC"),
        ("McDonald\u2019s", "MCDONALDS CORP"),
        ("Coca-Cola Co", "COCA COLA CO"),
    ],
)
def test_punctuation_does_not_matter(name: str, listed: str) -> None:
    assert name_key(name) == name_key(listed)


def test_a_class_of_shares_can_have_a_dot_or_a_hyphen() -> None:
    assert ticker_key("BRK.B") == ticker_key("BRK-B") == "BRK-B"

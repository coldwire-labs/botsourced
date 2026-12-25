"""Find a company's own SEC filings near a date, to confirm a layoff that a news site reported.

It also finds the form type of a filing from the address of one of its pages.

It uses the SEC's documented files: its list of companies, and the list of one company's filings.
https://www.sec.gov/search-filings/edgar-application-programming-interfaces

Everything downloaded is untrusted and is validated before it is used.
"""

import json
import re
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any
from urllib.parse import urlsplit

from src import config
from src.collect_edgar import (
    FILING_PATH,
    FORM_TYPES,
    EdgarClient,
    EdgarError,
    Filing,
    IndexRow,
    InvalidFilingError,
    NotFoundError,
    TooBigError,
    parse_cik,
    parse_name,
    read_pages,
)
from src.common import name_words

MAX_LIST_BYTES = 20_000_000
# A page of a filing. The accession number may be written with or without its hyphens.
FILING_PAGE = re.compile(
    r"/Archives/edgar/data/([0-9]{1,10})/([0-9]{10})-?([0-9]{2})-?([0-9]{6})(?![0-9])"
)
FORM_NAME = re.compile(r"[A-Z0-9][A-Z0-9 /-]{0,19}")


@dataclass(frozen=True)
class Companies:
    """The SEC's list: the CIK and name of each company, by the words of its name and by ticker."""

    by_name: dict[tuple[str, ...], dict[str, str]]
    by_ticker: dict[str, dict[str, str]]


def name_key(name: str) -> tuple[str, ...]:
    """Return a name's words without punctuation, which the SEC's list often leaves out."""
    text = " ".join(name_words(name)).replace("'", "")
    return tuple(re.findall(r"[^\W_]+", text))


def ticker_key(ticker: str) -> str:
    """Return a ticker as the SEC writes it, with a hyphen before the class of shares."""
    return ticker.upper().replace(".", "-")


class SecLookup:
    """Finds filings by company. The list of companies is read once, and only if needed."""

    def __init__(self, client: EdgarClient | None = None, read: Iterable[Filing] = ()) -> None:
        """Filings that this run has already read are looked at first."""
        self._client = client or EdgarClient()
        self._read = tuple(read)
        self._companies: Companies | None = None

    def find(
        self, company: str, announced_on: date, legal_name: str = "", ticker: str = ""
    ) -> Iterator[Filing]:
        """Yield the company's 8-Ks and 6-Ks from around the day a layoff was announced.

        The name, the legal name or the ticker must match exactly, apart from punctuation and
        endings such as Inc. If they lead to more than one company, none is used. Raises
        EdgarError if the SEC can't be read. A single bad filing is left out.

        A name or ticker can be wrong, so the caller must check that a filing names the company.
        """
        before, after = config.SEC_CONFIRM_DAYS
        window = announced_on - timedelta(days=before), announced_on + timedelta(days=after)
        names = {key for name in (company, legal_name) if (key := name_key(name))}
        recent = [f for f in self._read if window[0] <= f.filing_date <= window[1]]
        named = [filing for filing in recent if name_key(filing.company) in names]
        if len({filing.cik for filing in named}) > 1:
            return
        yield from named
        done = {filing.accession for filing in named}
        matches = self._match(names, ticker) | {f.cik: f.company for f in named}
        # Two companies can't be told apart.
        if len(matches) != 1:
            return
        ((cik, name),) = matches.items()
        for filing in recent:
            if filing.cik == cik and filing.accession not in done:
                done.add(filing.accession)
                yield filing
        for row in self._rows(cik, name, window):
            if row.accession in done:
                continue
            try:
                _, pages = read_pages(self._client, row)
            except (InvalidFilingError, NotFoundError, TooBigError):
                continue
            if pages:
                yield Filing(
                    row.form,
                    row.company,
                    row.cik,
                    row.filing_date,
                    row.accession,
                    pages[0][0],
                    "",
                    pages,
                )

    def form_of(self, url: str) -> str:
        """Return the form type of the filing that a page belongs to, such as 8-K/A.

        It is empty if the address has no accession number, or the SEC's list of the company's
        newest filings doesn't have it. Raises EdgarError if the SEC can't be read.
        """
        page = FILING_PAGE.match(urlsplit(url).path)
        if not page:
            return ""
        cik, accession = page[1].lstrip("0"), "-".join(page.groups()[1:])
        for filing in self._read:
            if filing.accession == accession:
                return filing.form
        for form, _, listed in _read_list(self._list(cik)):
            if listed == accession and isinstance(form, str) and FORM_NAME.fullmatch(form):
                return form
        return ""

    def _match(self, names: Iterable[tuple[str, ...]], ticker: str) -> dict[str, str]:
        """Return the CIK and name of every company that one of the names or the ticker gives."""
        if self._companies is None:
            text = self._client.get_data(config.SEC_COMPANIES_URL, MAX_LIST_BYTES)
            self._companies = parse_companies(text)
        found = dict(self._companies.by_ticker.get(ticker_key(ticker), {}))
        for name in names:
            found |= self._companies.by_name.get(name, {})
        return found

    def _rows(self, cik: str, name: str, window: tuple[date, date]) -> list[IndexRow]:
        rows = parse_submissions(self._list(cik), cik, name, window)
        return rows[: config.SEC_CONFIRM_MAX_FILINGS]

    def _list(self, cik: str) -> str | None:
        """Return the list of one company's filings, or None if the SEC has none."""
        try:
            return self._client.get_data(config.SEC_SUBMISSIONS_URL.format(cik=cik), MAX_LIST_BYTES)
        except NotFoundError:
            return None


def parse_companies(text: str) -> Companies:
    """Read the SEC's list. A company has one row for each of its tickers."""
    try:
        entries = json.loads(text).values()
        raw = [(entry["cik_str"], entry["title"], entry["ticker"]) for entry in entries]
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as error:
        raise EdgarError("The SEC's list of companies is not in the expected format") from error
    companies = Companies(defaultdict(dict), defaultdict(dict))
    for cik, title, ticker in raw:
        try:
            number, name = parse_cik(str(cik)), parse_name(str(title))
        except InvalidFilingError:
            continue
        if key := name_key(name):
            companies.by_name[key].setdefault(number, name)
        if isinstance(ticker, str) and ticker:
            companies.by_ticker[ticker_key(ticker)].setdefault(number, name)
    if not companies.by_name:
        raise EdgarError("The SEC's list of companies is empty")
    return companies


def _read_list(text: str | None) -> list[tuple[Any, Any, Any]]:
    """Return the form, the date and the accession number of each filing, not yet validated."""
    if text is None:
        return []
    try:
        recent: dict[str, Any] = json.loads(text)["filings"]["recent"]
        columns = [recent[key] for key in ("form", "filingDate", "accessionNumber")]
        return list(zip(*columns, strict=True))
    except (ValueError, KeyError, TypeError, RecursionError) as error:
        raise EdgarError("A company's list of filings is not in the expected format") from error


def parse_submissions(
    text: str | None, cik: str, name: str, window: tuple[date, date]
) -> list[IndexRow]:
    """Return the 8-Ks and 6-Ks filed in a window. The list holds a company's newest filings."""
    rows: list[IndexRow] = []
    for form, filed, accession in _read_list(text):
        if form not in FORM_TYPES:
            continue
        try:
            day = date.fromisoformat(filed)
        except (TypeError, ValueError):
            continue
        is_valid = FILING_PATH.fullmatch(f"edgar/data/{cik}/{accession}.txt")
        if is_valid and window[0] <= day <= window[1]:
            rows.append(IndexRow(form, name, cik, day, accession))
    return rows

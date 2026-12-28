"""Airtable client: creates Pending candidates, reads reviewed records, and cleans up weekly.

The code never sets a record to Approved. Only a person does. The one field it ever changes in
an existing entry is Reviewer Notes, and only while the entry is Pending. In the Seeds table it
fills in Result and nothing else.

Records read back are checked again, because a reviewer may have edited them.

The token and base ID come from the environment only. Errors never include them, nor the URL,
the headers or Airtable's own message.
"""

import csv
import hashlib
import http.client
import io
import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from itertools import islice
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from src import config
from src.collect_edgar import NoRedirects, clean_line
from src.common import name_words, on_domain, parse_url
from src.match import (
    MAX_NAME_LENGTH,
    MAX_SPEAKER_LENGTH,
    check_date,
    check_evidence_date,
    check_quote,
    check_text,
)

PENDING = "Pending"
APPROVED = "Approved"
REJECTED = "Rejected"

MAX_NOTES_LENGTH = 5_000
# Notes added later may go past the first limit, but not without end.
MAX_MERGED_NOTES_LENGTH = 20_000
MAX_EMPLOYEES = 5_000_000
READ_CHUNK_BYTES = 65_536
MAX_ERROR_BYTES = 10_000
GIT_TIMEOUT_SECONDS = 30
REPO = Path(__file__).resolve().parent.parent

TOKEN = re.compile(r"pat[A-Za-z0-9._-]{10,200}")
BASE_ID = re.compile(r"app[A-Za-z0-9]{14}")
RECORD_ID = re.compile(r"rec[A-Za-z0-9]{14}")
CANDIDATE_ID = re.compile(r"[0-9a-f]{32}")
ERROR_TYPE = re.compile(r"[A-Z][A-Z_]{0,79}")

# What the export needs. Reviewer Notes and Confidence are internal, so they are not read.
EXPORT_FIELDS = (
    config.FIELD_COMPANY,
    config.FIELD_SCOPE,
    config.FIELD_LAYOFF_ANNOUNCED,
    config.FIELD_LAYOFF_DATE,
    config.FIELD_EMPLOYEES,
    config.FIELD_EMPLOYEES_LIMIT,
    config.FIELD_WORKFORCE,
    config.FIELD_WORKFORCE_LIMIT,
    config.FIELD_LAYOFF_URL,
    config.FIELD_LAYOFF_SOURCE,
    config.FIELD_AI_LINK,
    config.FIELD_AI_QUOTE,
    config.FIELD_AI_SPEAKER,
    config.FIELD_AI_DATE,
    config.FIELD_AI_URL,
    config.FIELD_QUOTE,
    config.FIELD_SPEAKER,
    config.FIELD_STATEMENT_DATE,
    config.FIELD_STATEMENT_URL,
    config.FIELD_STATUS,
    config.FIELD_CANDIDATE_ID,
    config.FIELD_GAP,
)


STATEMENT_FIELDS = (
    config.FIELD_QUOTE,
    config.FIELD_SPEAKER,
    config.FIELD_STATEMENT_DATE,
    config.FIELD_STATEMENT_URL,
)


class AirtableError(Exception):
    """A request failed. The message is safe to log."""


class CredentialsError(AirtableError):
    """The token or base ID is missing or malformed."""


class RequestLimitError(AirtableError):
    """The job reached its own cap on requests."""


class RateLimitedError(AirtableError):
    """Airtable refused the request with a 429, so it had no effect."""


class TemporaryError(AirtableError):
    """No clear answer came back. A create or delete may still have worked."""


class InvalidRecordError(ValueError):
    """A candidate or record breaks the entry rules."""


@dataclass(frozen=True)
class Credentials:
    # Hidden from repr, so that neither can end up in a log.
    token: str = field(repr=False)
    base_id: str = field(repr=False)


@dataclass(frozen=True)
class SourcedQuote:
    """Something a company or a named executive said, and where."""

    quote: str
    speaker: str
    day: date
    url: str


@dataclass(frozen=True)
class Entry:
    """The public facts of one entry: a layoff, and what the company said about AI."""

    company: str
    # Where the number applies: one of config.SCOPES.
    scope: str
    layoff_announced: date
    layoff_date: date
    layoff_url: str
    layoff_source: str
    # One of config.AI_LINKS.
    ai_link: str
    ai: SourcedQuote
    employees_cut: int | None = None
    # A fraction: 12.3% is 0.123.
    workforce_fraction: float | None = None
    # A people-first statement made before the layoff. Shown when there is one.
    statement: SourcedQuote | None = None
    # How the company limited each number: one of config.SIZE_LIMITS, or empty.
    employees_limit: str = ""
    workforce_limit: str = ""


@dataclass(frozen=True)
class Candidate:
    """An entry for a person to review."""

    entry: Entry
    confidence: float | None = None
    reviewer_notes: str = ""


@dataclass(frozen=True)
class ApprovedRecord:
    entry: Entry
    candidate_id: str
    # From the statement to the layoff's announcement, in whole weeks. Computed here, and checked
    # against Airtable's formula. None without a statement.
    gap_weeks: int | None


@dataclass(frozen=True)
class Rejection:
    """Something refused, and why. The source is a position in the input or a record ID."""

    source: str
    reason: str


@dataclass(frozen=True)
class PendingRecord:
    """What is needed to add a second source to a record that waits for review."""

    record_id: str
    candidate_id: str
    layoff_source: str
    layoff_url: str
    notes: str


@dataclass
class CreateResult:
    # Candidate IDs, in the order given.
    created: list[str] = field(default_factory=list)
    already_present: list[str] = field(default_factory=list)
    rejections: list[Rejection] = field(default_factory=list)


@dataclass
class ReviewedResult:
    # Approved records that passed every check.
    records: list[ApprovedRecord] = field(default_factory=list)
    # The Airtable record ID behind each of them, by Candidate ID.
    record_ids: dict[str, str] = field(default_factory=dict)
    # Candidate IDs of Rejected records.
    rejected_ids: set[str] = field(default_factory=set)
    # Records of either status that can't be used.
    rejections: list[Rejection] = field(default_factory=list)


@dataclass
class CleanupResult:
    rejected_deleted: int = 0
    approved_deleted: int = 0
    # How many records the table holds after the cleanup.
    record_count: int = 0
    # For the run log.
    warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Record:
    """A record as Airtable returned it. Its fields have not been checked."""

    record_id: str
    created_at: datetime
    fields: dict[str, Any]


# --- Requests ---


def read_credentials(environment: Mapping[str, str] = os.environ) -> Credentials:
    """Return the token and base ID, checked for format.

    The check matters: Python quotes a malformed header in its error, which would leak the token.
    """
    token = environment.get("AIRTABLE_TOKEN", "")
    base_id = environment.get("AIRTABLE_BASE_ID", "")
    if not TOKEN.fullmatch(token):
        raise CredentialsError("AIRTABLE_TOKEN is missing or is not a personal access token")
    if not BASE_ID.fullmatch(base_id):
        raise CredentialsError("AIRTABLE_BASE_ID is missing or is not a base ID")
    return Credentials(token, base_id)


class AirtableClient:
    """Sends one request at a time, within limits on pace, count, size and time.

    Use one client for each job, with that job's cap from config.py.
    """

    def __init__(
        self,
        credentials: Credentials,
        max_requests: int,
        open_url: Callable[..., Any] | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._credentials = credentials
        self._max_requests = max_requests
        self._open_url = open_url or urllib.request.build_opener(NoRedirects).open
        self._clock = clock
        self._sleep = sleep
        self._next_start: float | None = None
        # Every attempt counts: Airtable doesn't say whether refused calls use up the quota.
        self.request_count = 0

    def list_records(
        self,
        fields: Iterable[str],
        formula: str | None = None,
        table: str = config.AIRTABLE_TABLE,
    ) -> Iterator[Record]:
        """Yield every matching record. The formula goes in the body, never in a URL."""
        body: dict[str, Any] = {"fields": list(fields), "pageSize": config.AIRTABLE_PAGE_SIZE}
        if formula is not None:
            body["filterByFormula"] = formula
        seen: set[str] = set()
        offsets: set[str] = set()
        while True:
            answer = self._call("list records", "POST", "/listRecords", body, table=table)
            for raw in _records(answer, "list records"):
                record = _parse_record(raw)
                # Airtable can restart a list from the beginning if it times out.
                if record.record_id in seen:
                    raise AirtableError("list records: Airtable returned a record twice")
                seen.add(record.record_id)
                yield record
            offset = answer.get("offset")
            if offset is None:
                return
            if not isinstance(offset, str) or not offset or offset in offsets:
                raise AirtableError("list records: the next page marker is invalid or repeated")
            offsets.add(offset)
            body = {**body, "offset": offset}

    def create(self, batch: list[dict[str, Any]]) -> None:
        """Create up to 10 records. Raises TemporaryError if they may or may not exist."""
        _check_batch(batch)
        body = {"records": [{"fields": fields} for fields in batch], "typecast": False}
        answer = self._call("create records", "POST", "", body, repeatable=False)
        created = [_parse_record(raw).fields for raw in _records(answer, "create records")]
        found = Counter(str(fields.get(config.FIELD_CANDIDATE_ID)) for fields in created)
        if found != Counter(fields[config.FIELD_CANDIDATE_ID] for fields in batch):
            raise AirtableError("create records: the answer doesn't match what was sent")

    def update_notes(self, notes: dict[str, str]) -> None:
        """Replace the Reviewer Notes of up to 10 records, by record ID. Changes nothing else."""
        self._update(config.AIRTABLE_TABLE, config.FIELD_NOTES, notes)

    def update_results(self, results: dict[str, str]) -> None:
        """Fill in the Result of up to 10 rows of the Seeds table. Changes nothing else."""
        self._update(config.AIRTABLE_SEEDS_TABLE, config.FIELD_RESULT, results)

    def _update(self, table: str, name: str, values: dict[str, str]) -> None:
        _check_batch(list(values))
        if not all(RECORD_ID.fullmatch(record_id) for record_id in values):
            raise AirtableError("update records: a record ID is invalid")
        rows = [{"id": key, "fields": {name: text}} for key, text in values.items()]
        # PATCH leaves every field that isn't named alone. PUT would clear them.
        body = {"records": rows, "typecast": False}
        answer = self._call("update records", "PATCH", "", body, table=table)
        updated = {_parse_record(raw).record_id for raw in _records(answer, "update records")}
        if updated != set(values):
            raise AirtableError("update records: the answer doesn't match what was sent")

    def delete(self, record_ids: list[str]) -> None:
        """Delete up to 10 records."""
        _check_batch(record_ids)
        if not all(RECORD_ID.fullmatch(record_id) for record_id in record_ids):
            raise AirtableError("delete records: a record ID is invalid")
        query = urlencode([("records[]", record_id) for record_id in record_ids])
        answer = self._call("delete records", "DELETE", f"?{query}", repeatable=False)
        deleted = {
            str(raw.get("id"))
            for raw in _records(answer, "delete records")
            if isinstance(raw, dict) and raw.get("deleted") is True
        }
        if deleted != set(record_ids):
            raise AirtableError("delete records: the answer doesn't match what was sent")

    def pause(self) -> None:
        """Give a request that went unanswered time to finish."""
        self._sleep(config.AIRTABLE_BACKOFF_SECONDS)

    def _call(
        self,
        action: str,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        repeatable: bool = True,
        table: str = config.AIRTABLE_TABLE,
    ) -> dict[str, Any]:
        """Send a request, retrying a 429, and other temporary failures if repeatable."""
        for attempt in range(1, config.AIRTABLE_MAX_ATTEMPTS + 1):
            last = attempt == config.AIRTABLE_MAX_ATTEMPTS
            try:
                return self._request(action, method, table + path, body)
            except RateLimitedError:
                if last:
                    raise
                self._sleep(config.AIRTABLE_RATE_LIMIT_SECONDS)
            except TemporaryError:
                if last or not repeatable:
                    raise
                self._sleep(config.AIRTABLE_BACKOFF_SECONDS)
        raise AssertionError("unreachable")

    def _request(
        self, action: str, method: str, path: str, body: dict[str, Any] | None
    ) -> dict[str, Any]:
        if self.request_count >= self._max_requests:
            raise RequestLimitError(f"{action}: reached the cap of {self._max_requests} requests")
        if self._next_start is not None and (delay := self._next_start - self._clock()) > 0:
            self._sleep(delay)
        self._next_start = self._clock() + 1 / config.AIRTABLE_MAX_REQUESTS_PER_SECOND
        self.request_count += 1
        request = urllib.request.Request(
            f"{config.AIRTABLE_URL}/{self._credentials.base_id}/{path}",
            data=None if body is None else json.dumps(body).encode(),
            method=method,
            headers={
                "Authorization": f"Bearer {self._credentials.token}",
                "Content-Type": "application/json",
            },
        )
        # Errors are raised after the except blocks, so the original one, which can hold the
        # URL, is not attached to them.
        failure: AirtableError
        try:
            return _parse_answer(self._download(request), action)
        except urllib.error.HTTPError as error:
            failure = _http_failure(error, action)
        except (OSError, http.client.HTTPException) as error:
            failure = TemporaryError(f"{action}: no complete answer ({type(error).__name__})")
        raise failure

    def _download(self, request: urllib.request.Request) -> bytes:
        deadline = self._clock() + config.AIRTABLE_DOWNLOAD_SECONDS
        body = bytearray()
        with self._open_url(request, timeout=config.AIRTABLE_TIMEOUT_SECONDS) as response:
            # read1 returns after one network read, so a slow download still meets the deadline.
            while chunk := response.read1(READ_CHUNK_BYTES):
                body += chunk
                if len(body) > config.AIRTABLE_MAX_BYTES:
                    raise http.client.HTTPException("the answer is too big")
                if self._clock() > deadline:
                    raise TimeoutError("the answer took too long")
            expected = response.headers.get("Content-Length")
        if expected and expected.isdigit() and len(body) < int(expected):
            raise http.client.IncompleteRead(bytes(body), int(expected) - len(body))
        return bytes(body)


def _check_batch(batch: list[Any]) -> None:
    if not 1 <= len(batch) <= config.AIRTABLE_BATCH_SIZE:
        raise ValueError(f"a batch must hold 1 to {config.AIRTABLE_BATCH_SIZE} records")


def _http_failure(error: urllib.error.HTTPError, action: str) -> AirtableError:
    """Describe a refusal by its status and error type. Airtable's message may quote our data."""
    kind = _error_type(error)
    message = f"{action}: HTTP {error.code}" + (f" {kind}" if kind else "")
    if error.code == 429:
        return RateLimitedError(
            f"{message}. Either requests came too fast, or the workspace has used up its "
            "monthly API calls"
        )
    if error.code >= 500:
        return TemporaryError(message)
    if 300 <= error.code < 400:
        return AirtableError(f"{message}: redirects are refused")
    return AirtableError(message)


def _error_type(error: urllib.error.HTTPError) -> str:
    """Return Airtable's error type, such as NOT_FOUND, or nothing if it isn't a plain code."""
    try:
        with error:
            answer = json.loads(error.read(MAX_ERROR_BYTES))
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        return ""
    kind = answer.get("error") if isinstance(answer, dict) else None
    if isinstance(kind, dict):
        kind = kind.get("type")
    return kind if isinstance(kind, str) and ERROR_TYPE.fullmatch(kind) else ""


def _parse_answer(body: bytes, action: str) -> dict[str, Any]:
    try:
        answer = json.loads(body)
    except (ValueError, RecursionError):
        answer = None
    if not isinstance(answer, dict):
        raise TemporaryError(f"{action}: the answer is not a JSON object")
    return answer


def _records(answer: dict[str, Any], action: str) -> list[Any]:
    records = answer.get("records")
    if not isinstance(records, list):
        raise AirtableError(f"{action}: the answer has no list of records")
    return records


def _parse_record(raw: Any) -> Record:
    if not isinstance(raw, dict):
        raise AirtableError("a record is not a JSON object")
    record_id, created, fields = raw.get("id"), raw.get("createdTime"), raw.get("fields")
    if not isinstance(record_id, str) or not RECORD_ID.fullmatch(record_id):
        raise AirtableError("a record has no valid ID")
    if not isinstance(fields, dict):
        raise AirtableError(f"{record_id} has no fields")
    try:
        created_at = datetime.fromisoformat(created) if isinstance(created, str) else None
    except ValueError:
        created_at = None
    if created_at is None or created_at.tzinfo is None:
        raise AirtableError(f"{record_id} has no valid creation time")
    return Record(record_id, created_at.astimezone(UTC), fields)


# --- Formulas ---


def escape_text(value: str) -> str:
    """Return a quoted formula string that the value can't break out of.

    Backslashes must be doubled first, or the ones added for quotes would be doubled too.
    """
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def candidate_formula(candidate_ids: Iterable[str]) -> str:
    """Match records with any of these IDs. Refuses anything that isn't an ID."""
    ids = list(candidate_ids)
    if not ids or not all(CANDIDATE_ID.fullmatch(value) for value in ids):
        raise InvalidRecordError("Candidate ID is not 32 hex characters")
    tests = (f"{{{config.FIELD_CANDIDATE_ID}}}={escape_text(value)}" for value in ids)
    return f"OR({', '.join(tests)})"


# --- Entry rules ---


def candidate_id(company: str, layoff_date: date) -> str:
    """Return the dedup key: one ID for each company and layoff month."""
    words = name_words(company)
    if not words:
        raise InvalidRecordError("company has no name")
    key = f"{' '.join(words)}|{layoff_date:%Y-%m}"
    return hashlib.sha256(key.encode()).hexdigest()[:32]


def check_entry(entry: Entry, today: date) -> None:
    """Raise a ValueError if an entry breaks the entry rules."""
    check_text(entry.company, "company", MAX_NAME_LENGTH)
    if not name_words(entry.company):
        raise InvalidRecordError("company has no name")
    if entry.layoff_announced > today:
        raise InvalidRecordError(f"{config.FIELD_LAYOFF_ANNOUNCED} is in the future")
    _check_source_url(entry.layoff_url, "layoff")
    for value, options, name in (
        (entry.scope, config.SCOPES, "scope"),
        (entry.layoff_source, config.LAYOFF_SOURCES, "layoff source"),
        (entry.ai_link, config.AI_LINKS, "AI link"),
    ):
        if value not in options:
            raise InvalidRecordError(f"{name} is not one of the options")
    _check_size(entry)
    _check_said(entry.ai, "AI statement")
    check_evidence_date(entry.ai.day.isoformat(), entry.layoff_announced, today)
    if entry.statement:
        _check_said(entry.statement, "statement")
        check_date(entry.statement.day.isoformat(), entry.layoff_announced, today)


def _check_said(said: SourcedQuote, name: str) -> None:
    check_text(said.speaker, f"{name} speaker", MAX_SPEAKER_LENGTH)
    check_quote(said.quote)
    _check_source_url(said.url, name)


def _check_source_url(value: Any, name: str) -> None:
    try:
        _, host = parse_url(value)
    except ValueError as error:
        raise InvalidRecordError(f"{name}: {error}") from error
    if on_domain(host, config.MATCH_BLOCKED_DOMAINS):
        raise InvalidRecordError(f"{name}: URL is social media")
    if on_domain(host, config.NO_FETCH_DOMAINS):
        raise InvalidRecordError(f"{name}: URL is on a site that this project never uses")


def _check_size(entry: Entry) -> None:
    employees, fraction = entry.employees_cut, entry.workforce_fraction
    if employees is None and fraction is None:
        raise InvalidRecordError("neither employees cut nor % of workforce is given")
    if employees is not None and (
        type(employees) is not int or not 1 <= employees <= MAX_EMPLOYEES
    ):
        raise InvalidRecordError("employees cut is not a realistic whole number")
    # The field holds one decimal of a percent, so 0.1% is the least it can show.
    if fraction is not None and (
        type(fraction) not in (int, float) or not 0.001 <= fraction <= 1
    ):
        raise InvalidRecordError("% of workforce is not between 0.1% and 100%")
    for number, limit, name in (
        (employees, entry.employees_limit, config.FIELD_EMPLOYEES_LIMIT),
        (fraction, entry.workforce_limit, config.FIELD_WORKFORCE_LIMIT),
    ):
        if limit not in ("", *config.SIZE_LIMITS):
            raise InvalidRecordError(f"{name} is not one of the options")
        if limit and number is None:
            raise InvalidRecordError(f"{name} is set, but there is no number")


def to_fields(candidate: Candidate, today: date) -> dict[str, Any]:
    """Return the fields of a new Pending record. Unknown values are left out."""
    entry = candidate.entry
    check_entry(entry, today)
    confidence = candidate.confidence
    if confidence is not None and (
        type(confidence) not in (int, float) or not 0 <= confidence <= 1
    ):
        raise InvalidRecordError("confidence is not a number from 0 to 1")
    notes = clean_notes(candidate.reviewer_notes)
    if len(notes) > MAX_NOTES_LENGTH:
        raise InvalidRecordError("reviewer notes are too long")
    fraction, said = entry.workforce_fraction, entry.statement
    fields = {
        config.FIELD_COMPANY: entry.company,
        config.FIELD_SCOPE: entry.scope,
        config.FIELD_LAYOFF_ANNOUNCED: entry.layoff_announced.isoformat(),
        config.FIELD_LAYOFF_DATE: entry.layoff_date.isoformat(),
        config.FIELD_EMPLOYEES: entry.employees_cut,
        config.FIELD_EMPLOYEES_LIMIT: entry.employees_limit or None,
        config.FIELD_WORKFORCE_LIMIT: entry.workforce_limit or None,
        config.FIELD_WORKFORCE: None if fraction is None else round(fraction, 3),
        config.FIELD_LAYOFF_URL: entry.layoff_url,
        config.FIELD_LAYOFF_SOURCE: entry.layoff_source,
        config.FIELD_AI_LINK: entry.ai_link,
        config.FIELD_AI_QUOTE: entry.ai.quote,
        config.FIELD_AI_SPEAKER: entry.ai.speaker,
        config.FIELD_AI_DATE: entry.ai.day.isoformat(),
        config.FIELD_AI_URL: entry.ai.url,
        config.FIELD_QUOTE: said and said.quote,
        config.FIELD_SPEAKER: said and said.speaker,
        config.FIELD_STATEMENT_DATE: said and said.day.isoformat(),
        config.FIELD_STATEMENT_URL: said and said.url,
        config.FIELD_STATUS: PENDING,
        config.FIELD_CANDIDATE_ID: candidate_id(entry.company, entry.layoff_date),
        config.FIELD_CONFIDENCE: None if confidence is None else round(confidence, 2),
        config.FIELD_NOTES: notes or None,
    }
    return {name: value for name, value in fields.items() if value is not None}


def from_fields(fields: Mapping[str, Any], today: date) -> ApprovedRecord:
    """Check an Approved record as strictly as a new one."""
    if fields.get(config.FIELD_STATUS) != APPROVED:
        raise InvalidRecordError("status is not Approved")
    identifier = fields.get(config.FIELD_CANDIDATE_ID)
    if not isinstance(identifier, str) or not CANDIDATE_ID.fullmatch(identifier):
        raise InvalidRecordError("Candidate ID is missing or malformed")
    entry = Entry(
        company=_text(fields, config.FIELD_COMPANY),
        scope=_text(fields, config.FIELD_SCOPE),
        layoff_announced=_date(fields, config.FIELD_LAYOFF_ANNOUNCED),
        layoff_date=_date(fields, config.FIELD_LAYOFF_DATE),
        layoff_url=_text(fields, config.FIELD_LAYOFF_URL),
        layoff_source=_text(fields, config.FIELD_LAYOFF_SOURCE),
        ai_link=_text(fields, config.FIELD_AI_LINK),
        ai=SourcedQuote(
            _text(fields, config.FIELD_AI_QUOTE),
            _text(fields, config.FIELD_AI_SPEAKER),
            _date(fields, config.FIELD_AI_DATE),
            _text(fields, config.FIELD_AI_URL),
        ),
        employees_cut=fields.get(config.FIELD_EMPLOYEES),
        workforce_fraction=fields.get(config.FIELD_WORKFORCE),
        statement=_read_statement(fields),
        employees_limit=fields.get(config.FIELD_EMPLOYEES_LIMIT) or "",
        workforce_limit=fields.get(config.FIELD_WORKFORCE_LIMIT) or "",
    )
    check_entry(entry, today)
    return ApprovedRecord(entry, identifier, _check_gap(entry, fields.get(config.FIELD_GAP)))


def _read_statement(fields: Mapping[str, Any]) -> SourcedQuote | None:
    """Return the people-first statement. Its four fields are all filled in or all blank."""
    # Airtable leaves out a blank field.
    if not any(fields.get(name) for name in STATEMENT_FIELDS):
        return None
    return SourcedQuote(
        _text(fields, config.FIELD_QUOTE),
        _text(fields, config.FIELD_SPEAKER),
        _date(fields, config.FIELD_STATEMENT_DATE),
        _text(fields, config.FIELD_STATEMENT_URL),
    )


def _text(fields: Mapping[str, Any], name: str) -> str:
    value = fields.get(name)
    if not isinstance(value, str) or not value:
        raise InvalidRecordError(f"{name} is missing or is not text")
    return value


def _date(fields: Mapping[str, Any], name: str) -> date:
    value = _text(fields, name)
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise InvalidRecordError(f"{name} is not YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise InvalidRecordError(f"{name} does not exist") from None


def _check_gap(entry: Entry, formula: Any) -> int | None:
    """Return the gap in whole weeks, if Airtable's formula agrees.

    Airtable returns whole weeks but doesn't document how it rounds, so either way is accepted.
    """
    if entry.statement is None:
        if formula is not None:
            raise InvalidRecordError(f"{config.FIELD_GAP} is not blank, but there is no statement")
        return None
    days = (entry.layoff_announced - entry.statement.day).days
    if type(formula) not in (int, float) or not abs(formula - days / 7) < 1:
        raise InvalidRecordError(f"{config.FIELD_GAP} is missing or disagrees with the dates")
    return days // 7


# --- Jobs ---


def create_candidates(
    candidates: Iterable[Candidate], client: AirtableClient, today: date | None = None
) -> CreateResult:
    """Create the candidates that Airtable doesn't have yet, as Pending.

    An invalid candidate is returned as a rejection, and the others still go ahead.
    """
    today = today or datetime.now(UTC).date()
    result = CreateResult()
    wanted: dict[str, dict[str, Any]] = {}
    for number, candidate in enumerate(candidates, start=1):
        try:
            fields = to_fields(candidate, today)
            identifier = fields[config.FIELD_CANDIDATE_ID]
            if identifier in wanted:
                raise InvalidRecordError("same company and layoff month as an earlier candidate")
        except ValueError as error:
            result.rejections.append(Rejection(f"candidate {number}", str(error)))
            continue
        wanted[identifier] = fields
    if not wanted:
        return result
    present = _find_existing(wanted, client)
    result.already_present = [identifier for identifier in wanted if identifier in present]
    missing = [identifier for identifier in wanted if identifier not in present]
    for batch in _batches(missing):
        _create_batch({identifier: wanted[identifier] for identifier in batch}, client)
        result.created += batch
    return result


def _create_batch(batch: dict[str, dict[str, Any]], client: AirtableClient) -> None:
    """Create one batch. If the outcome is unclear, look before trying once more."""
    try:
        client.create(list(batch.values()))
        return
    except TemporaryError:
        client.pause()
    present = _find_existing(batch, client)
    if missing := [fields for identifier, fields in batch.items() if identifier not in present]:
        client.create(missing)


def _find_existing(candidate_ids: Iterable[str], client: AirtableClient) -> set[str]:
    wanted = set(candidate_ids)
    formula = candidate_formula(sorted(wanted))
    records = client.list_records([config.FIELD_CANDIDATE_ID], formula)
    # Compared here as well, so the result doesn't rest on how Airtable compares text.
    return wanted & {str(record.fields.get(config.FIELD_CANDIDATE_ID)) for record in records}


def read_pending(candidate_ids: Iterable[str], client: AirtableClient) -> dict[str, PendingRecord]:
    """Return the records with these Candidate IDs that still wait for review."""
    wanted = set(candidate_ids)
    if not wanted:
        return {}
    fields = (
        config.FIELD_CANDIDATE_ID,
        config.FIELD_STATUS,
        config.FIELD_LAYOFF_SOURCE,
        config.FIELD_LAYOFF_URL,
        config.FIELD_NOTES,
    )
    pending: dict[str, PendingRecord] = {}
    for record in client.list_records(fields, candidate_formula(sorted(wanted))):
        # Checked here as well, so a reviewed record is never changed.
        identifier = str(record.fields.get(config.FIELD_CANDIDATE_ID))
        if identifier not in wanted or record.fields.get(config.FIELD_STATUS) != PENDING:
            continue
        source, url, notes = (str(record.fields.get(name) or "") for name in fields[2:])
        found = PendingRecord(record.record_id, identifier, source, url, notes)
        pending.setdefault(identifier, found)
    return pending


def read_seeds(client: AirtableClient) -> dict[str, dict[str, Any]]:
    """Return the fields of the next seeds without a Result, by record ID. Not yet checked."""
    fields = (
        config.FIELD_COMPANY,
        config.FIELD_LAYOFF_URL,
        config.FIELD_LAYOFF_ANNOUNCED,
        config.FIELD_EMPLOYEES,
        config.FIELD_RESULT,
    )
    # An empty row is one that nobody has filled in yet.
    formula = f"AND({{{config.FIELD_RESULT}}}='', {{{config.FIELD_COMPANY}}}!='')"
    found = (
        record
        for record in client.list_records(fields, formula, config.AIRTABLE_SEEDS_TABLE)
        if record.fields.get(config.FIELD_COMPANY) and not record.fields.get(config.FIELD_RESULT)
    )
    # Stops after one batch, so that one update can answer them all.
    return {record.record_id: record.fields for record in islice(found, config.AIRTABLE_BATCH_SIZE)}


def clean_notes(text: str) -> str:
    return "\n".join(clean_line(line) for line in text.splitlines()).strip()


def read_reviewed(client: AirtableClient, today: date | None = None) -> ReviewedResult:
    """Return the Approved records that pass the entry rules, and the IDs of the Rejected ones.

    One query reads both. A Rejected record needs only a valid Candidate ID, so an entry can be
    withdrawn whatever else is wrong with it. If the two disagree about an ID, Rejected wins.
    """
    today = today or datetime.now(UTC).date()
    tests = (f"{{{config.FIELD_STATUS}}}={escape_text(value)}" for value in (APPROVED, REJECTED))
    records = list(client.list_records(EXPORT_FIELDS, f"OR({', '.join(tests)})"))
    result = ReviewedResult()
    others: list[Record] = []
    for record in records:
        if record.fields.get(config.FIELD_STATUS) != REJECTED:
            others.append(record)
            continue
        identifier = record.fields.get(config.FIELD_CANDIDATE_ID)
        if isinstance(identifier, str) and CANDIDATE_ID.fullmatch(identifier):
            result.rejected_ids.add(identifier)
        else:
            reason = "Rejected, but its Candidate ID is missing or malformed"
            result.rejections.append(Rejection(record.record_id, reason))
    uses = Counter(str(record.fields.get(config.FIELD_CANDIDATE_ID)) for record in others)
    for record in others:
        try:
            approved = from_fields(record.fields, today)
            if approved.candidate_id in result.rejected_ids:
                raise InvalidRecordError("a Rejected record has the same Candidate ID")
            if uses[approved.candidate_id] > 1:
                raise InvalidRecordError("another Approved record has the same Candidate ID")
        except ValueError as error:
            result.rejections.append(Rejection(record.record_id, str(error)))
        else:
            result.records.append(approved)
            result.record_ids[approved.candidate_id] = record.record_id
    return result


def read_committed_ids(repo: Path = REPO) -> set[str]:
    """Return the Candidate IDs in the last commit's entries.csv.

    It reads the commit, not the file on disk, because an uncommitted row could still be lost.
    """
    command = ["git", "show", f"HEAD:{config.ENTRIES_CSV}"]
    try:
        shown = subprocess.run(
            command, cwd=repo, capture_output=True, check=True, timeout=GIT_TIMEOUT_SECONDS
        )
        text = shown.stdout.decode("utf-8-sig")
        rows = list(csv.DictReader(io.StringIO(text, newline=""), strict=True))
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError, csv.Error) as error:
        reason = type(error).__name__
        raise AirtableError(f"can't read the committed {config.ENTRIES_CSV}: {reason}") from None
    ids = [row.get(config.FIELD_CANDIDATE_ID) for row in rows]
    if not all(isinstance(value, str) and CANDIDATE_ID.fullmatch(value) for value in ids):
        raise AirtableError(f"a row in the committed {config.ENTRIES_CSV} has no Candidate ID")
    return set(map(str, ids))


def clean_up(
    client: AirtableClient,
    now: datetime | None = None,
    read_published: Callable[[], set[str]] = read_committed_ids,
) -> CleanupResult:
    """Delete old Rejected records, and old Approved ones that are safely in git.

    A Rejected record that is still published is kept, because it tells the export to withdraw
    the entry. It can go once its row has left the committed file.

    It lists the whole table without a filter: that gives the record count, and the choice of
    what to delete is made here and not by a formula.
    """
    now = now or datetime.now(UTC)
    published = read_published()
    records = list(client.list_records([config.FIELD_STATUS, config.FIELD_CANDIDATE_ID]))
    result = CleanupResult(record_count=len(records))
    records.sort(key=lambda record: record.created_at)
    due = [record for record in records if _may_delete(record, published, now)]
    chosen = due[: config.AIRTABLE_MAX_DELETES_PER_CLEANUP]
    for batch in _batches(chosen):
        try:
            client.delete([record.record_id for record in batch])
        except AirtableError as error:
            done = result.rejected_deleted + result.approved_deleted
            raise type(error)(f"{error}. Confirmed deletions before this: {done}") from None
        rejected = sum(record.fields[config.FIELD_STATUS] == REJECTED for record in batch)
        result.rejected_deleted += rejected
        result.approved_deleted += len(batch) - rejected
        result.record_count -= len(batch)
    if withdrawn := sum(_is_withdrawn(record, published) for record in records):
        result.warnings.append(
            f"{withdrawn} Rejected records are still in {config.ENTRIES_CSV}, so they were kept"
        )
    if left := len(due) - len(chosen):
        result.warnings.append(f"{left} more records can be deleted at the next cleanup")
    if result.record_count >= config.AIRTABLE_RECORD_WARNING:
        result.warnings.append(
            f"Airtable holds {result.record_count} of {config.AIRTABLE_RECORD_LIMIT} records. "
            "New candidates fail once it is full"
        )
    return result


def _is_withdrawn(record: Record, published: set[str]) -> bool:
    """Tell whether a record was rejected after it was published, and is still public."""
    identifier = record.fields.get(config.FIELD_CANDIDATE_ID)
    status = record.fields.get(config.FIELD_STATUS)
    return status == REJECTED and isinstance(identifier, str) and identifier in published


def _may_delete(record: Record, published: set[str], now: datetime) -> bool:
    """Decide from the record itself. Anything unexpected is kept."""
    identifier = record.fields.get(config.FIELD_CANDIDATE_ID)
    if not isinstance(identifier, str) or not CANDIDATE_ID.fullmatch(identifier):
        return False
    age = now - record.created_at
    status = record.fields.get(config.FIELD_STATUS)
    if status == REJECTED:
        old = age >= timedelta(days=config.AIRTABLE_REJECTED_MIN_DAYS)
        return old and not _is_withdrawn(record, published)
    if status == APPROVED:
        old = age >= timedelta(days=config.AIRTABLE_APPROVED_MIN_DAYS)
        return old and identifier in published
    return False


def _batches[T](items: list[T]) -> Iterator[list[T]]:
    size = config.AIRTABLE_BATCH_SIZE
    return (items[start : start + size] for start in range(0, len(items), size))

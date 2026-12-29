"""Tests for src/airtable.py. No test touches the network. All companies are invented."""

import ast
import email.message
import io
import json
import re
import socket
import subprocess
import traceback
import urllib.error
import urllib.request
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import pytest

from src import airtable, config, limits
from src.airtable import Candidate, Entry, SourcedQuote

TODAY = date(2026, 12, 22)
NOW = datetime(2026, 12, 22, 12, tzinfo=UTC)
TOKEN = "patFAKEFAKEFAKE00.notarealtoken"
BASE = "appFAKEFAKEFAKE00"
CREDENTIALS = airtable.Credentials(TOKEN, BASE)
AI = SourcedQuote(
    "We will use AI agents for this work",
    "Sam Example, CFO",
    date(2026, 12, 2),
    "https://www.example.com/ai",
)
STATEMENT = SourcedQuote(
    "People are at the heart of everything we do",
    "Jo Example, CEO",
    date(2026, 6, 1),
    "https://www.example.com/statement",
)
ENTRY = Entry(
    company="Acme Rockets Inc",
    scope="US",
    layoff_announced=date(2026, 12, 1),
    layoff_date=date(2026, 12, 10),
    layoff_url="https://www.example.com/layoff",
    layoff_source="WARN notice",
    ai_link="AI cited",
    ai=AI,
    employees_cut=120,
    statement=STATEMENT,
)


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


def http_error(code: int, body: Any = None) -> urllib.error.HTTPError:
    data = io.BytesIO(json.dumps(body).encode())
    url = f"https://api.airtable.com/v0/{BASE}"
    return urllib.error.HTTPError(url, code, TOKEN, email.message.Message(), data)


def record_id(number: int) -> str:
    return f"rec{number:014d}"


class FakeAirtable:
    """A small in-memory table. Faults are used up in order, one per request; None means none.

    A fault is an exception, raw bytes, or a pair ("lost", exception) that does the work first.
    """

    def __init__(self, max_requests: int = 50, faults: list[Any] | None = None) -> None:
        self.rows: dict[str, dict[str, Any]] = {}
        # The Seeds table. table is the one that the current request names.
        self.seeds: dict[str, dict[str, Any]] = {}
        self.table = self.rows
        self.faults = faults or []
        self.requests: list[tuple[str, str, Any]] = []
        self.headers: list[dict[str, str]] = []
        self.timeouts: list[float] = []
        self.starts: list[float] = []
        self.sleeps: list[float] = []
        self.now = 100.0
        # Filters are ignored when this is on, as if Airtable's filter had failed.
        self.broken_filter = False
        self.client = airtable.AirtableClient(
            CREDENTIALS, max_requests, self.open, lambda: self.now, self.sleep
        )

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def add(self, fields: dict[str, Any], days_old: float = 0) -> str:
        identifier = record_id(len(self.rows) + 1)
        created = (NOW - timedelta(days=days_old)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        self.rows[identifier] = {"id": identifier, "createdTime": created, "fields": fields}
        return identifier

    def sent(self, kind: str) -> list[Any]:
        return [body for name, _, body in self.requests if name == kind]

    def open(self, request: urllib.request.Request, timeout: float) -> FakeResponse:
        parts = urlsplit(request.full_url)
        assert (parts.scheme, parts.netloc) == ("https", "api.airtable.com")
        body = json.loads(request.data) if request.data else None
        self.table = self.seeds if parts.path.split("/")[3] == "Seeds" else self.rows
        if request.get_method() == "DELETE":
            kind, work = "delete", lambda: self._delete(parts.query)
        elif request.get_method() == "PATCH":
            kind, work = "update", lambda: self._update(body)
        elif parts.path.endswith("/listRecords"):
            kind, work = "list", lambda: self._list(body)
        else:
            kind, work = "create", lambda: self._create(body)
        self.requests.append((kind, request.full_url, body))
        self.headers.append(dict(request.header_items()))
        self.timeouts.append(timeout)
        self.starts.append(self.now)
        fault = self.faults.pop(0) if self.faults else None
        if isinstance(fault, tuple):
            work()
            fault = fault[1]
        if isinstance(fault, Exception):
            raise fault
        if isinstance(fault, FakeResponse):
            return fault
        return FakeResponse(fault if fault is not None else json.dumps(work()).encode())

    def _delete(self, query: str) -> dict[str, Any]:
        ids = [value for _, value in parse_qsl(query)]
        for identifier in ids:
            del self.rows[identifier]
        return {"records": [{"id": identifier, "deleted": True} for identifier in ids]}

    def _update(self, body: dict[str, Any]) -> dict[str, Any]:
        for row in body["records"]:
            self.table[row["id"]]["fields"] |= row["fields"]
        return {"records": [self.table[row["id"]] for row in body["records"]]}

    def _create(self, body: dict[str, Any]) -> dict[str, Any]:
        ids = [self.add(row["fields"]) for row in body["records"]]
        return {"records": [self.rows[identifier] for identifier in ids]}

    def _list(self, body: dict[str, Any]) -> dict[str, Any]:
        rows = [row for row in self.table.values() if self._matches(row, body)]
        start = int(body.get("offset", 0))
        end = start + body["pageSize"]
        return {"records": rows[start:end]} | ({"offset": str(end)} if end < len(rows) else {})

    def _matches(self, row: dict[str, Any], body: dict[str, Any]) -> bool:
        formula = body.get("filterByFormula")
        if formula is None or self.broken_filter:
            return True
        tests = re.findall(r"\{([^}]+)\}='([^']*)'", formula)
        return any((row["fields"].get(name) or "") == value for name, value in tests)


def candidates(count: int) -> list[Candidate]:
    return [Candidate(replace(ENTRY, company=f"Company {n}")) for n in range(count)]


def approved_fields(company: str = "Acme Rockets Inc", **changes: Any) -> dict[str, Any]:
    fields = airtable.to_fields(Candidate(replace(ENTRY, company=company)), TODAY)
    return fields | {config.FIELD_STATUS: "Approved", config.FIELD_GAP: 26} | changes


def small(status: str, number: int) -> dict[str, Any]:
    return {config.FIELD_STATUS: status, config.FIELD_CANDIDATE_ID: f"{number:032x}"}


def create(fake: FakeAirtable, items: list[Candidate]) -> airtable.CreateResult:
    return airtable.create_candidates(items, fake.client, TODAY)


def clean(fake: FakeAirtable, published: set[str] | None = None) -> airtable.CleanupResult:
    return airtable.clean_up(fake.client, NOW, lambda: published or set())


# --- Schema ---


def setup_fields() -> dict[str, dict[str, Any]]:
    source = Path(airtable.REPO / "scripts/setup_airtable.py").read_text()
    wanted = [
        node
        for node in ast.parse(source).body
        if isinstance(node, ast.Assign) and node.targets[0].id in ("ISO_DATE", "FIELDS")
    ]
    names: dict[str, Any] = {}
    exec(compile(ast.Module(wanted, []), "setup", "exec"), names)
    return {item["name"]: item for item in names["FIELDS"]}


def test_field_names_and_options_match_the_setup_script() -> None:
    fields = setup_fields()
    ours = {value for name, value in vars(config).items() if name.startswith("FIELD_")}
    ours -= {"Result"}  # Only in the Seeds table.
    assert ours == set(fields) | {"Gap (weeks)"}

    def options(name: str) -> tuple[str, ...]:
        return tuple(choice["name"] for choice in fields[name]["options"]["choices"])

    assert options("Layoff Source") == config.LAYOFF_SOURCES
    assert options("Scope") == config.SCOPES
    assert options("AI Link") == config.AI_LINKS
    assert options("Status") == (airtable.PENDING, airtable.APPROVED, airtable.REJECTED)


def test_values_have_the_types_the_fields_expect() -> None:
    entry = replace(
        ENTRY,
        workforce_fraction=0.12345,
        employees_limit="up to",
        workforce_limit="less than",
    )
    sent = airtable.to_fields(Candidate(entry, 0.876, "Check\x00 this\n line "), TODAY)
    kinds = {
        "singleLineText": str,
        "multilineText": str,
        "url": str,
        "date": str,
        "singleSelect": str,
        "number": (int, float),
        "percent": float,
    }
    fields = setup_fields()
    assert set(sent) == set(fields)
    assert all(isinstance(value, kinds[fields[name]["type"]]) for name, value in sent.items())
    assert sent["% of Workforce"] == 0.123
    assert sent["Confidence"] == 0.88
    assert sent["Reviewer Notes"] == "Check this\nline"
    assert (sent["Layoff Announced"], sent["Layoff Date"]) == ("2026-12-01", "2026-12-10")


# --- Creating ---


def test_create_sends_the_exact_request() -> None:
    fake = FakeAirtable()
    result = create(fake, [Candidate(ENTRY)])
    identifier = airtable.candidate_id(ENTRY.company, ENTRY.layoff_date)
    assert result == airtable.CreateResult(created=[identifier])
    lookup, sent = fake.requests
    assert lookup[1] == f"https://api.airtable.com/v0/{BASE}/Entries/listRecords"
    assert lookup[2] == {
        "fields": ["Candidate ID"],
        "pageSize": 100,
        "filterByFormula": f"OR({{Candidate ID}}='{identifier}')",
    }
    assert sent[1] == f"https://api.airtable.com/v0/{BASE}/Entries"
    assert sent[2] == {
        "typecast": False,
        "records": [
            {
                "fields": {
                    "Company": "Acme Rockets Inc",
                    "Scope": "US",
                    "AI Link": "AI cited",
                    "AI Quote": "We will use AI agents for this work",
                    "AI Speaker": "Sam Example, CFO",
                    "AI Statement Date": "2026-12-02",
                    "AI Statement URL": "https://www.example.com/ai",
                    "Statement Quote": "People are at the heart of everything we do",
                    "Speaker": "Jo Example, CEO",
                    "Statement Date": "2026-06-01",
                    "Statement URL": "https://www.example.com/statement",
                    "Layoff Announced": "2026-12-01",
                    "Layoff Date": "2026-12-10",
                    "Employees Cut": 120,
                    "Layoff URL": "https://www.example.com/layoff",
                    "Layoff Source": "WARN notice",
                    "Status": "Pending",
                    "Candidate ID": identifier,
                }
            }
        ],
    }
    assert fake.headers[0]["Authorization"] == f"Bearer {TOKEN}"
    assert fake.timeouts == [config.AIRTABLE_TIMEOUT_SECONDS] * 2


def test_no_candidates_means_no_requests() -> None:
    fake = FakeAirtable()
    assert create(fake, []) == airtable.CreateResult()
    assert fake.client.request_count == 0


@pytest.mark.parametrize(("count", "sizes"), [(10, [10]), (11, [10, 1])])
def test_create_sends_batches_of_ten(count: int, sizes: list[int]) -> None:
    fake = FakeAirtable()
    assert len(create(fake, candidates(count)).created) == count
    assert [len(body["records"]) for body in fake.sent("create")] == sizes


def test_existing_and_repeated_candidates_are_not_created() -> None:
    fake = FakeAirtable()
    first, second = candidates(2)
    create(fake, [first])
    result = create(fake, [first, second, second])
    assert (len(result.already_present), len(result.created)) == (1, 1)
    assert "earlier candidate" in result.rejections[0].reason
    assert len(fake.rows) == 2


def test_existing_ids_are_compared_exactly() -> None:
    fake = FakeAirtable()
    fake.add(small("Pending", 1))
    fake.broken_filter = True
    assert len(create(fake, candidates(1)).created) == 1


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"statement": replace(STATEMENT, quote=" ".join(["word"] * 15))}, "over 14 words"),
        ({"statement": replace(STATEMENT, quote="People ... first")}, "ellipsis"),
        ({"ai": replace(AI, quote=" ".join(["word"] * 15))}, "over 14 words"),
        ({"company": "Acme\nRockets"}, "company"),
        ({"statement": replace(STATEMENT, speaker="")}, "statement speaker"),
        ({"ai": replace(AI, speaker="")}, "AI statement speaker"),
        ({"statement": replace(STATEMENT, day=date(2026, 12, 1))}, "not before the layoff"),
        ({"statement": replace(STATEMENT, day=date(2025, 11, 30))}, "over 12 months"),
        ({"ai": replace(AI, day=date(2026, 12, 23))}, "in the future"),
        ({"ai": replace(AI, day=date(2026, 8, 30))}, "not within 3 months"),
        ({"layoff_announced": date(2026, 12, 23)}, "Layoff Announced is in the future"),
        ({"statement": replace(STATEMENT, url="http://www.example.com/")}, "not https"),
        ({"layoff_url": "https://x.com/post"}, "social media"),
        ({"layoff_url": "https://techcrunch.com/list"}, "never uses"),
        ({"scope": "Europe"}, "scope is not"),
        ({"ai_link": "neither"}, "AI link is not"),
        ({"layoff_source": "Rumor"}, "layoff source"),
        ({"employees_cut": None}, "neither"),
        ({"employees_cut": 0}, "whole number"),
        ({"employees_cut": True}, "whole number"),
        ({"workforce_fraction": 12.3}, "% of workforce"),
        ({"workforce_fraction": float("nan")}, "% of workforce"),
        ({"ai": replace(AI, url="javascript:alert(1)")}, "AI statement"),
    ],
)
def test_invalid_candidates_are_rejected_and_the_rest_go_ahead(
    changes: dict[str, Any], reason: str
) -> None:
    fake = FakeAirtable()
    result = create(fake, [Candidate(replace(ENTRY, **changes)), *candidates(1)])
    assert reason in result.rejections[0].reason
    assert result.rejections[0].source == "candidate 1"
    assert len(result.created) == 1


# Invisible characters that change the direction of text, so that it can read as something else.
DIRECTION_CONTROLS = [0x200E, 0x200F, *range(0x202A, 0x202F), *range(0x2066, 0x206A)]


@pytest.mark.parametrize("code", DIRECTION_CONTROLS, ids=hex)
def test_text_direction_controls_are_never_accepted(code: int) -> None:
    mark = chr(code)
    for text in (f"{mark}Acme", f"Ac{mark}me", f"Acme{mark}"):
        entries = [
            replace(ENTRY, company=text),
            replace(ENTRY, ai=replace(AI, quote=text)),
            replace(ENTRY, ai=replace(AI, speaker=text)),
            replace(ENTRY, statement=replace(STATEMENT, quote=text)),
            replace(ENTRY, statement=replace(STATEMENT, speaker=text)),
        ]
        for entry in entries:
            with pytest.raises(ValueError, match="hidden characters"):
                airtable.check_entry(entry, TODAY)
        for changed in (
            replace(ENTRY, layoff_url=f"https://www.example.com/{text}"),
            replace(ENTRY, ai=replace(AI, url=f"https://www.example.com/{text}")),
            replace(ENTRY, layoff_source=f"News{mark}"),
        ):
            with pytest.raises(ValueError):
                airtable.check_entry(changed, TODAY)


@pytest.mark.parametrize("bad", [Candidate(ENTRY, 1.5), Candidate(ENTRY, None, "x" * 5_001)])
def test_invalid_review_details_are_rejected(bad: Candidate) -> None:
    fake = FakeAirtable()
    assert len(create(fake, [bad]).rejections) == 1
    assert fake.requests == []


def test_candidate_id_is_one_per_company_and_month() -> None:
    first = airtable.candidate_id("Acme Rockets Inc", date(2026, 12, 1))
    assert re.fullmatch(r"[0-9a-f]{32}", first)
    assert first == airtable.candidate_id("ACME ROCKETS, LLC", date(2026, 12, 31))
    assert first != airtable.candidate_id("Acme Rockets", date(2027, 12, 1))
    assert first != airtable.candidate_id("Acme Rockets", date(2026, 11, 1))
    with pytest.raises(airtable.InvalidRecordError):
        airtable.candidate_id(" , ", date(2026, 12, 1))


# --- Formulas ---


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("plain", "'plain'"),
        ("O'Brien", r"'O\'Brien'"),
        ("a\\b", r"'a\\b'"),
        ("\\'", r"'\\\''"),
        ("' , TRUE()) & ('", r"'\' , TRUE()) & (\''"),
    ],
)
def test_text_is_escaped_in_the_documented_order(value: str, expected: str) -> None:
    assert airtable.escape_text(value) == expected


@pytest.mark.parametrize("value", ["", "a" * 31, "A" * 32, "a" * 32 + "\n", "')=1,TRUE()"])
def test_formula_refuses_anything_but_an_id(value: str) -> None:
    with pytest.raises(airtable.InvalidRecordError):
        airtable.candidate_formula([value])


def test_company_names_never_reach_a_formula() -> None:
    fake = FakeAirtable()
    create(fake, [Candidate(replace(ENTRY, company="Acme'), TRUE(), ('"))])
    formula = fake.sent("list")[0]["filterByFormula"]
    assert re.fullmatch(r"OR\(\{Candidate ID\}='[0-9a-f]{32}'\)", formula)


# --- Failures ---


def test_429_waits_and_retries_once() -> None:
    fake = FakeAirtable(faults=[http_error(429), None, http_error(429)])
    assert len(create(fake, candidates(1)).created) == 1
    assert fake.sleeps.count(31.0) == 2
    assert fake.client.request_count == 4
    assert len(fake.rows) == 1


def test_second_429_stops_and_names_both_causes() -> None:
    fake = FakeAirtable(faults=[http_error(429), http_error(429)])
    with pytest.raises(airtable.RateLimitedError, match="too fast.*monthly API calls"):
        create(fake, candidates(1))
    assert fake.client.request_count == 2


@pytest.mark.parametrize("fault", [TimeoutError(), http_error(502), b"<html>", b"[]"])
def test_reads_retry_a_temporary_failure(fault: Any) -> None:
    fake = FakeAirtable(faults=[fault])
    assert airtable.read_reviewed(fake.client, TODAY) == airtable.ReviewedResult()
    assert fake.client.request_count == 2


@pytest.mark.parametrize("happened", [True, False])
@pytest.mark.parametrize("error", [TimeoutError(), http_error(500), ConnectionResetError()])
def test_unclear_create_looks_before_trying_again(happened: bool, error: Exception) -> None:
    fake = FakeAirtable(faults=[None, ("lost", error) if happened else error])
    result = create(fake, candidates(3))
    assert len(result.created) == len(fake.rows) == 3
    kinds = [kind for kind, _, _ in fake.requests]
    assert kinds == ["list", "create", "list"] + ([] if happened else ["create"])


def test_two_unclear_creates_stop_the_run() -> None:
    fake = FakeAirtable(faults=[None, TimeoutError(), None, TimeoutError()])
    with pytest.raises(airtable.TemporaryError, match="TimeoutError"):
        create(fake, candidates(1))


def test_create_checks_what_came_back() -> None:
    fake = FakeAirtable(faults=[None, b'{"records": []}'])
    with pytest.raises(airtable.AirtableError, match="doesn't match"):
        create(fake, candidates(1))


def test_refusals_are_not_retried() -> None:
    error = {"error": {"type": "INVALID_MULTIPLE_CHOICE_OPTIONS", "message": "secret data"}}
    fake = FakeAirtable(faults=[None, http_error(422, error)])
    with pytest.raises(airtable.AirtableError) as caught:
        create(fake, candidates(1))
    assert str(caught.value) == "create records: HTTP 422 INVALID_MULTIPLE_CHOICE_OPTIONS"
    assert fake.client.request_count == 2


@pytest.mark.parametrize("body", [{"error": "bad\ntype"}, {"error": {"type": [1]}}, [], None])
def test_odd_error_bodies_are_not_quoted(body: Any) -> None:
    fake = FakeAirtable(faults=[http_error(403, body)])
    with pytest.raises(airtable.AirtableError) as caught:
        airtable.read_reviewed(fake.client, TODAY)
    assert str(caught.value) == "list records: HTTP 403"


def test_redirects_are_refused() -> None:
    handler = airtable.NoRedirects()
    assert handler.redirect_request(None, None, 302, "", {}, "https://example.com") is None
    client = airtable.AirtableClient(CREDENTIALS, 1)
    handlers = client._open_url.__self__.handlers
    assert any(isinstance(item, airtable.NoRedirects) for item in handlers)
    fake = FakeAirtable(faults=[http_error(302)])
    with pytest.raises(airtable.AirtableError, match="redirects are refused"):
        airtable.read_reviewed(fake.client, TODAY)
    assert fake.client.request_count == 1


def test_the_cap_counts_every_attempt() -> None:
    fake = FakeAirtable(max_requests=2, faults=[http_error(429)])
    with pytest.raises(airtable.RequestLimitError, match="cap of 2"):
        create(fake, candidates(1))
    assert len(fake.requests) == 2


def test_requests_are_spaced_out() -> None:
    fake = FakeAirtable()
    create(fake, candidates(30))
    gaps = [later - earlier for earlier, later in zip(fake.starts, fake.starts[1:])]
    assert len(gaps) == 3
    assert min(gaps) >= 0.25


def test_answers_are_limited_in_size_and_must_be_complete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config, "AIRTABLE_MAX_BYTES", 20)
    short = FakeResponse(b"{}", {"Content-Length": "9"})
    for fault, name in ((b" " * 21, "HTTPException"), (short, "IncompleteRead")):
        fake = FakeAirtable(max_requests=1, faults=[fault])
        with pytest.raises(airtable.AirtableError, match=name):
            fake.client._request("list records", "POST", "/listRecords", {})


def test_slow_answers_are_stopped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "AIRTABLE_DOWNLOAD_SECONDS", -1)
    fake = FakeAirtable()
    with pytest.raises(airtable.TemporaryError, match="TimeoutError"):
        airtable.read_reviewed(fake.client, TODAY)


# --- Secrets ---


def test_credentials_come_from_the_environment() -> None:
    environment = {"AIRTABLE_TOKEN": TOKEN, "AIRTABLE_BASE_ID": BASE}
    credentials = airtable.read_credentials(environment)
    assert credentials == CREDENTIALS
    assert TOKEN not in repr(credentials) and BASE not in repr(credentials)


@pytest.mark.parametrize(
    ("token", "base"),
    [("", BASE), (TOKEN + "\n", BASE), ("key" + TOKEN, BASE), (TOKEN, ""), (TOKEN, BASE + "/x")],
)
def test_malformed_credentials_are_refused_without_quoting_them(token: str, base: str) -> None:
    with pytest.raises(airtable.CredentialsError) as caught:
        airtable.read_credentials({"AIRTABLE_TOKEN": token, "AIRTABLE_BASE_ID": base})
    assert TOKEN not in str(caught.value) and BASE not in str(caught.value)


@pytest.mark.parametrize(
    "make_fault",
    [
        lambda: http_error(401, {"error": {"type": "AUTH", "message": TOKEN}}),
        lambda: http_error(429, {"error": TOKEN}),
        lambda: http_error(500, {"error": BASE}),
        lambda: urllib.error.URLError(f"{TOKEN} {BASE}"),
        lambda: TOKEN.encode(),
    ],
)
def test_secrets_never_reach_errors_or_output(
    make_fault: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeAirtable(faults=[make_fault(), make_fault()])
    with pytest.raises(airtable.AirtableError) as caught:
        airtable.read_reviewed(fake.client, TODAY)
    output = capsys.readouterr()
    shown = "".join(traceback.format_exception(caught.value)) + repr(caught.value)
    shown += output.out + output.err + repr(fake.client)
    assert TOKEN not in shown and BASE not in shown
    assert caught.value.__cause__ is None


# --- Reading reviewed records ---


def test_read_reviewed_returns_checked_records() -> None:
    fake = FakeAirtable()
    fake.add(approved_fields(**{"% of Workforce": 0.05}))
    fake.add(airtable.to_fields(candidates(1)[0], TODAY))
    result = airtable.read_reviewed(fake.client, TODAY)
    assert result.rejections == []
    assert [item.entry for item in result.records] == [replace(ENTRY, workforce_fraction=0.05)]
    assert result.records[0].gap_weeks == 26
    assert result.record_ids == {result.records[0].candidate_id: record_id(1)}
    body = fake.sent("list")[0]
    assert body["filterByFormula"] == "OR({Status}='Approved', {Status}='Rejected')"
    assert not {"Reviewer Notes", "Confidence"} & set(body["fields"])


def test_read_reviewed_follows_pages() -> None:
    fake = FakeAirtable()
    for number in range(201):
        fake.add(approved_fields(f"Company {number}"))
    assert len(airtable.read_reviewed(fake.client, TODAY).records) == 201
    assert [body.get("offset") for body in fake.sent("list")] == [None, "100", "200"]


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"Statement Quote": " ".join(["word"] * 15)}, "over 14 words"),
        ({"Statement Date": "2026-13-01"}, "does not exist"),
        ({"Statement Date": "20260601"}, "not YYYY-MM-DD"),
        ({"Statement Date": "2026-12-01"}, "not before the layoff"),
        ({"Layoff Announced": None}, "Layoff Announced is missing"),
        ({"Layoff Announced": "12/1/2026"}, "Layoff Announced is not YYYY-MM-DD"),
        ({"Layoff URL": None}, "Layoff URL"),
        ({"Statement URL": "http://example.com"}, "not https"),
        ({"Employees Cut": "120"}, "whole number"),
        ({"AI Quote": None}, "AI Quote is missing"),
        ({"AI Link": "AI caused"}, "AI link is not"),
        ({"AI Statement URL": None}, "AI Statement URL is missing"),
        ({"Scope": None}, "Scope is missing"),
        # A people-first statement must be whole.
        ({"Speaker": None}, "Speaker is missing"),
        ({"Statement Quote": None}, "Statement Quote is missing"),
        ({"Company": "(,)"}, "company has no name"),
        ({"Candidate ID": "edited"}, "Candidate ID"),
        ({"Gap (weeks)": 24}, "Gap (weeks)"),
        ({"Gap (weeks)": None}, "Gap (weeks)"),
        ({"Gap (weeks)": {"error": "#ERROR!"}}, "Gap (weeks)"),
    ],
)
def test_edited_records_that_break_the_rules_are_reported(
    changes: dict[str, Any], reason: str
) -> None:
    fake = FakeAirtable()
    bad = fake.add(approved_fields(**changes))
    fake.add(approved_fields("Good Company"))
    result = airtable.read_reviewed(fake.client, TODAY)
    assert result.rejections[0].source == bad
    assert reason in result.rejections[0].reason
    assert [item.entry.company for item in result.records] == ["Good Company"]


def test_gap_accepts_either_rounding() -> None:
    entry = replace(ENTRY, statement=replace(STATEMENT, day=date(2026, 11, 18)))  # 13 days
    assert airtable._check_gap(entry, 1) == airtable._check_gap(entry, 2) == 1


def test_an_entry_needs_no_people_first_statement() -> None:
    fields = airtable.to_fields(Candidate(replace(ENTRY, statement=None)), TODAY)
    assert not {"Statement Quote", "Speaker", "Statement Date", "Statement URL"} & set(fields)
    record = airtable.from_fields(fields | {"Status": "Approved"}, TODAY)
    assert (record.entry.statement, record.gap_weeks) == (None, None)
    # The old formula gives an error here, so it must be changed first.
    with pytest.raises(airtable.InvalidRecordError, match="is not blank"):
        airtable.from_fields(
            fields | {"Status": "Approved", "Gap (weeks)": {"error": "#ERROR!"}}, TODAY
        )


def test_a_notice_filed_after_the_layoff_is_accepted() -> None:
    entry = replace(ENTRY, layoff_date=date(2026, 11, 20))
    fields = airtable.to_fields(Candidate(entry), TODAY)
    assert (fields["Layoff Announced"], fields["Layoff Date"]) == ("2026-12-01", "2026-11-20")


def test_the_setup_script_measures_the_gap_from_the_announcement() -> None:
    source = Path(airtable.REPO / "scripts/setup_airtable.py").read_text()
    formula = "DATETIME_DIFF({Layoff Announced}, {Statement Date}, 'weeks')"
    assert f"IF({{Statement Date}}, {formula}, BLANK())" in source


def test_only_approved_records_are_exported_even_if_the_filter_fails() -> None:
    fake = FakeAirtable()
    fake.broken_filter = True
    fake.add(approved_fields() | {"Status": "Pending"})
    result = airtable.read_reviewed(fake.client, TODAY)
    assert result.records == []
    assert result.rejections[0].reason == "status is not Approved"


def test_approved_records_sharing_an_id_are_all_reported() -> None:
    fake = FakeAirtable()
    fake.add(approved_fields())
    fake.add(approved_fields())
    result = airtable.read_reviewed(fake.client, TODAY)
    assert (len(result.records), len(result.rejections)) == (0, 2)


def test_rejected_records_need_only_a_valid_id() -> None:
    fake = FakeAirtable()
    fake.add(small("Rejected", 7))
    bad = [fake.add(small("Rejected", 8) | {"Candidate ID": value}) for value in ("edited", None)]
    result = airtable.read_reviewed(fake.client, TODAY)
    assert result.rejected_ids == {f"{7:032x}"}
    assert [item.source for item in result.rejections] == bad
    assert result.records == []
    assert fake.client.request_count == 1


@pytest.mark.parametrize("rejected_first", [True, False])
def test_rejected_wins_over_approved(rejected_first: bool) -> None:
    fake = FakeAirtable()
    pair = [approved_fields() | {"Status": "Rejected"}, approved_fields()]
    for fields in pair if rejected_first else reversed(pair):
        fake.add(fields)
    result = airtable.read_reviewed(fake.client, TODAY)
    assert result.records == []
    assert result.rejected_ids == {approved_fields()["Candidate ID"]}
    assert "a Rejected record has the same" in result.rejections[0].reason


def page(number: int, **changes: Any) -> bytes:
    raw = {"id": record_id(number), "createdTime": "2026-12-01T00:00:00.000Z", "fields": {}}
    return json.dumps({"records": [raw], "offset": "same"} | changes).encode()


@pytest.mark.parametrize(
    ("answers", "message"),
    [
        ([page(1), page(1)], "twice"),
        ([page(1), page(2)], "repeated"),
        ([page(1, offset=5)], "invalid"),
        ([page(1, records=None)], "no list"),
        ([page(1, records=["x"])], "not a JSON object"),
        ([page(1, records=[{"id": "x"}])], "no valid ID"),
        ([page(1, records=[{"id": record_id(1)}])], "no fields"),
        ([page(1, records=[{"id": record_id(1), "fields": {}}])], "creation time"),
    ],
)
def test_broken_lists_are_refused(answers: list[bytes], message: str) -> None:
    fake = FakeAirtable(faults=answers)
    with pytest.raises(airtable.AirtableError, match=message):
        airtable.read_reviewed(fake.client, TODAY)


# --- Cleanup ---


def test_cleanup_deletes_only_what_is_due() -> None:
    fake = FakeAirtable()
    gone = [
        fake.add(small("Rejected", 1), days_old=7),
        fake.add(small("Approved", 2), days_old=30),
    ]
    kept = [
        fake.add(small("Rejected", 3), days_old=6.9),
        fake.add(small("Approved", 4), days_old=29.9),
        fake.add(small("Approved", 5), days_old=90),  # not in the committed file
        fake.add(small("Pending", 6), days_old=90),
        fake.add({"Status": "Rejected"}, days_old=90),
        fake.add({"Status": "Rejected", "Candidate ID": "edited"}, days_old=90),
        fake.add({}, days_old=90),
        fake.add(small("rejected", 7), days_old=90),
    ]
    result = clean(fake, {f"{number:032x}" for number in (2, 4, 6)})
    assert list(fake.rows) == kept
    assert result == airtable.CleanupResult(1, 1, record_count=8)
    assert fake.sent("list") == [{"fields": ["Status", "Candidate ID"], "pageSize": 100}]
    url = next(url for kind, url, _ in fake.requests if kind == "delete")
    query = parse_qsl(urlsplit(url).query)
    assert sorted(query) == [("records[]", identifier) for identifier in gone]


def test_cleanup_keeps_a_rejected_record_until_its_row_is_gone() -> None:
    fake = FakeAirtable()
    withdrawn = fake.add(small("Rejected", 1), days_old=90)
    fake.add(small("Rejected", 2), days_old=90)
    result = clean(fake, {f"{1:032x}"})
    assert list(fake.rows) == [withdrawn]
    assert (result.rejected_deleted, result.record_count) == (1, 1)
    [warning] = result.warnings
    assert warning == "1 Rejected records are still in data/entries.csv, so they were kept"
    # The export has now removed the row, and that was committed.
    result = clean(fake, set())
    assert fake.rows == {}
    assert result == airtable.CleanupResult(rejected_deleted=1)


def test_cleanup_deletes_in_batches_up_to_its_limit() -> None:
    fake = FakeAirtable(limits.load().airtable_max_requests_cleanup)
    for number in range(1_000):
        fake.add(small("Rejected", number), days_old=20 - number / 100)
    result = clean(fake)
    assert result.rejected_deleted == 100
    # The oldest go first.
    assert next(iter(fake.rows)) == record_id(101)
    assert fake.client.request_count == 20
    assert "900 of 1000 records" in result.warnings[1]


def test_cleanup_reports_what_it_left_for_next_time() -> None:
    fake = FakeAirtable()
    for number in range(103):
        fake.add(small("Rejected", number), days_old=10)
    assert clean(fake).warnings == ["3 more records can be deleted at the next cleanup"]


@pytest.mark.parametrize(("count", "warns"), [(799, False), (800, True), (801, True)])
def test_cleanup_warns_at_800_records(count: int, warns: bool) -> None:
    fake = FakeAirtable()
    for number in range(count):
        fake.add(small("Pending", number))
    result = clean(fake)
    assert result.record_count == count
    assert bool(result.warnings) is warns


@pytest.mark.parametrize("fault", [TimeoutError(), b'{"records": []}'])
def test_failed_delete_stops_and_is_not_repeated(fault: Any) -> None:
    fake = FakeAirtable(faults=[None, None, fault])
    for number in range(30):
        fake.add(small("Rejected", number), days_old=10)
    with pytest.raises(airtable.AirtableError, match="Confirmed deletions before this: 10"):
        clean(fake)
    assert len(fake.requests) == 3


def test_cleanup_sends_nothing_if_the_published_file_cannot_be_read() -> None:
    def fail() -> set[str]:
        raise airtable.AirtableError("no file")

    fake = FakeAirtable()
    with pytest.raises(airtable.AirtableError, match="no file"):
        airtable.clean_up(fake.client, NOW, fail)
    assert fake.requests == []


# --- The committed entries.csv ---


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / "data").mkdir()
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    return tmp_path


def commit(repo: Path, text: str) -> None:
    (repo / config.ENTRIES_CSV).write_text(text)
    settings = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", *settings, "commit", "-qm", "x"], cwd=repo, check=True)


def test_only_committed_ids_count_as_published(repo: Path) -> None:
    first, second = "a" * 32, "b" * 32
    text = f'Company,Candidate ID\n"Acme, Inc",{first}\n'
    commit(repo, text)
    (repo / config.ENTRIES_CSV).write_text(f"{text}Other,{second}\n")
    assert airtable.read_committed_ids(repo) == {first}


def test_an_empty_committed_file_has_no_ids(repo: Path) -> None:
    commit(repo, "")
    assert airtable.read_committed_ids(repo) == set()


@pytest.mark.parametrize("text", ["Company\nAcme\n", "Company,Candidate ID\nAcme,edited\n"])
def test_committed_rows_without_a_valid_id_are_an_error(repo: Path, text: str) -> None:
    commit(repo, text)
    with pytest.raises(airtable.AirtableError, match="has no Candidate ID"):
        airtable.read_committed_ids(repo)


def test_a_missing_committed_file_is_an_error(repo: Path) -> None:
    with pytest.raises(airtable.AirtableError, match="can't read"):
        airtable.read_committed_ids(repo)


# --- Adding a source to a Pending record ---


def test_a_full_base_fits_in_one_cleanup() -> None:
    pages = config.AIRTABLE_RECORD_LIMIT // config.AIRTABLE_PAGE_SIZE
    deletions = config.AIRTABLE_MAX_DELETES_PER_CLEANUP // config.AIRTABLE_BATCH_SIZE
    assert limits.load().airtable_max_requests_cleanup >= pages + deletions


@pytest.mark.parametrize("broken_filter", [False, True])
def test_only_pending_records_that_were_asked_for_are_returned(broken_filter: bool) -> None:
    fake = FakeAirtable()
    fake.broken_filter = broken_filter
    for number, status in enumerate(("Pending", "Approved", "Rejected", "Pending")):
        fake.add(small(status, number))
    found = airtable.read_pending([f"{number:032x}" for number in range(3)], fake.client)
    assert list(found) == [f"{0:032x}"]
    assert airtable.read_pending([], fake.client) == {}
    assert len(fake.requests) == 1


def test_update_changes_only_the_notes() -> None:
    fake = FakeAirtable()
    key = fake.add(small("Pending", 1))
    fake.client.update_notes({key: "new"})
    assert fake.rows[key]["fields"] == small("Pending", 1) | {config.FIELD_NOTES: "new"}
    (body,) = fake.sent("update")
    assert body["records"] == [{"id": key, "fields": {config.FIELD_NOTES: "new"}}]


def test_update_checks_ids_and_the_answer() -> None:
    fake = FakeAirtable()
    with pytest.raises(airtable.AirtableError, match="record ID is invalid"):
        fake.client.update_notes({"x": "new"})
    assert fake.requests == []
    fake.faults = [b'{"records": []}']
    with pytest.raises(airtable.AirtableError, match="doesn't match"):
        fake.client.update_notes({record_id(1): "new"})

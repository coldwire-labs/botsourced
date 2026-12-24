"""Tests for the discovery test in src/run.py. Nothing touches the network.

These use the real discovery code, with a canned answer. All companies are invented.
"""

import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import anthropic
import pytest

from src import airtable, config, discover, match, public_files, run, verify
from src.collect_edgar import EdgarError
from tests.test_discover import COMPANY_URL, NEWS_URL, FakePages, FakeSec, answer, layoff
from tests.test_match import (
    FakeClient,
    isolate,  # noqa: F401 - an autouse fixture
    search_block,
    search_error,
    status_error,
    timeout_error,
)

START, END = "2026-12-08", "2026-12-10"
RAW = layoff(announced_on="2026-12-09")
TEXT = "<p>December 9, 2026. Acme Rockets will lay off about 1,200 employees.</p>"


class Test:
    """Runs the job with canned answers, and reads the log that it prints."""

    __test__ = False

    def __init__(self, logs: Path, capfd: pytest.CaptureFixture[str]) -> None:
        self.logs, self.capfd = logs, capfd
        self.client = FakeClient(answer(RAW), answer())
        self.pages = FakePages({COMPANY_URL: TEXT, NEWS_URL: TEXT})
        self.shown = ""

    def go(self, *arguments: str) -> tuple[int, dict[str, Any]]:
        code = run.main(["discovery-test", *(arguments or (START, END))], self.logs)
        output = self.capfd.readouterr()
        self.shown = output.out + output.err
        assert list(self.logs.iterdir()) == []
        public_files.check_log(output.out, "discovery-test")
        return code, json.loads(output.out)


@pytest.fixture
def job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> Test:
    test = Test(tmp_path, capfd)
    for name in (*match.FORBIDDEN_CREDENTIALS, "ANTHROPIC_IDENTITY_TOKEN_FILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv(run.TEST_COMPANY, "Acme")
    monkeypatch.setattr(anthropic, "Anthropic", lambda **options: test.client)
    monkeypatch.setattr(verify, "PageClient", lambda: test.pages)
    monkeypatch.setattr(run, "SecLookup", lambda read: FakeSec())
    refuse = "The discovery test must not use Airtable"
    monkeypatch.setattr(run, "AirtableClient", lambda *args: pytest.fail(refuse))
    monkeypatch.setattr(airtable, "read_credentials", lambda *args: pytest.fail(refuse))
    return test


def test_a_company_that_is_found_passes(job: Test) -> None:
    code, log = job.go()
    assert code == 0
    assert (log["control"], log["control_reason"]) == ("control_passed", "")
    assert (log["plan"], log["window_start"], log["window_end"]) == ("ai_and_tech", START, END)
    assert (log["dollars"], log["searches"]) == ("0.0490", 4)
    assert set(log["counts"]) == set(public_files.DISCOVERY_COUNTS)
    assert "airtable_calls" not in log
    assert len(job.client.requests) == 2
    for request, kind in zip(job.client.requests, ("listed", "open"), strict=True):
        assert request["system"] == discover.system_prompt(discover.AI_AND_TECH, kind, 2)
        assert json.loads(request["messages"][0]["content"]) == {
            "earliest_announcement_date": START,
            "latest_announcement_date": END,
        }


def test_the_plan_can_be_chosen(job: Test) -> None:
    _, log = job.go("--plan", "everything_else", "--", START, END)
    assert log["plan"] == "everything_else"
    assert job.client.requests[0]["system"] == discover.system_prompt(
        discover.EVERYTHING_ELSE, discover.LISTED, 2
    )


def test_a_company_that_claude_did_not_list(job: Test) -> None:
    job.client = FakeClient(
        answer(layoff(company="Beta Boats", announced_on="2026-12-09")), answer()
    )
    code, log = job.go()
    assert code == 0
    assert (log["control"], log["control_reason"]) == ("control_not_returned", "")


@pytest.mark.parametrize(
    ("raw", "pages", "reason"),
    [
        (RAW | {"announced_on": "2026-12-11"}, None, "announcement date is outside the window"),
        (RAW, {}, "HTTP 403"),
        (
            RAW,
            {NEWS_URL: "<p>Acme Rockets has news.</p>"},
            "HTTP 403; number is not on the page in a sentence about job cuts",
        ),
    ],
)
def test_a_refused_company_has_a_fixed_reason(
    raw: Any, pages: dict[str, Any] | None, reason: str, job: Test
) -> None:
    job.client = FakeClient(answer(raw), answer())
    if pages is not None:
        job.pages = FakePages(pages)
    code, log = job.go()
    assert (code, log["control"], log["control_reason"]) == (0, "control_refused", reason)


def test_nothing_shown_names_a_company_or_a_page(
    job: Test, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(run.TEST_COMPANY, "Acme Rockets")
    bad = RAW | {"employees": 3}
    job.client = FakeClient(
        answer(bad, RAW, layoff(company="Beta Boats", announced_on=START)), answer()
    )
    job.go()
    for text in ("Acme", "acme", "Beta", "https:", "reuters", "1200", "1,200"):
        assert text not in job.shown


# --- The limit ---


def test_requests_over_the_limit_fails_the_run_and_still_gives_the_result(job: Test) -> None:
    job.client = FakeClient(answer(RAW, input_tokens=250_000), answer())
    code, log = job.go()
    assert (code, log["errors"]) == (1, ["discovery_test_over_limit"])
    assert Decimal(log["dollars"]) > config.DISCOVERY_TEST_MAX_DOLLARS == Decimal("0.06")
    assert log["control"] == "control_passed"


@pytest.mark.parametrize(
    ("outcome", "error"),
    [
        (timeout_error(), "discovery_failed: APITimeoutError"),
        (
            status_error(anthropic.InternalServerError, 500),
            "discovery_failed: InternalServerError HTTP 500",
        ),
        (answer(blocks=[search_error("unavailable")]), "discovery_failed: web search"),
        (answer(stop_reason="max_tokens"), "discovery_test_no_answer"),
    ],
)
def test_after_a_failed_request_there_is_no_result(
    outcome: Any, error: str, job: Test
) -> None:
    job.client = FakeClient(outcome, answer(RAW))
    code, log = job.go()
    assert (code, log["errors"], log["control"]) == (1, [error], "")
    assert len(job.client.requests) == 2  # The failed one is not sent again.


# --- Checks before anything is spent ---

TOMORROW = f"{datetime.now(UTC).date() + timedelta(days=2)}"


@pytest.mark.parametrize(
    ("start", "end", "reason"),
    [
        ("Acme Rockets", END, "a date is not YYYY-MM-DD"),
        ("20261208", END, "a date is not YYYY-MM-DD"),
        ("2026-02-30", END, "a date does not exist"),
        (END, START, "the start date is after the end date"),
        (START, TOMORROW, "the end date is in the future"),
        ("2026-12-06", END, "the window is over 4 days"),
    ],
)
def test_bad_dates_stop_the_run(start: str, end: str, reason: str, job: Test) -> None:
    code, log = job.go(start, end)
    assert (code, log["reasons"]) == (1, {f"setup: {reason}": 1})
    assert job.client.requests == [] and "Acme" not in job.shown


def test_four_days_are_allowed() -> None:
    window = run.parse_window("2026-12-07", END, date(2026, 12, 10))
    assert window == (date(2026, 12, 7), date(2026, 12, 10))


@pytest.mark.parametrize("company", ["", "  ", ","])
def test_a_missing_company_stops_the_run(
    company: str, job: Test, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(run.TEST_COMPANY, company)
    code, log = job.go()
    assert (code, log["reasons"]) == (1, {"setup: DISCOVERY_TEST_COMPANY is not set": 1})
    assert job.client.requests == []


# --- Matching the name ---


@pytest.mark.parametrize(
    ("wanted", "returned", "found"),
    [
        ("Acme", "Acme Rockets, Inc.", True),
        ("ACME Rockets", "Acme", True),
        ("Acme Rockets", "Acme Boats", False),
        ("Acme", "Acmeville", False),
        ("Rockets", "Acme Rockets", False),
        ("Acme", ",", False),
    ],
)
def test_names_match_from_the_first_word(wanted: str, returned: str, found: bool) -> None:
    control, _ = run.find_control(wanted, [discover.Outcome(returned)])
    assert (control == "control_passed") is found


def test_one_pass_is_enough() -> None:
    outcomes = [discover.Outcome("Acme", "HTTP 403"), discover.Outcome("Acme")]
    assert run.find_control("Acme", outcomes) == ("control_passed", "")


def test_the_commit_job_refuses_this_job() -> None:
    assert public_files.DISCOVERY_TEST not in public_files.JOBS
    assert public_files.main(["discovery-test", "a", "b"]) == 2


def test_a_lead_without_a_source_is_unconfirmed(job: Test) -> None:
    url = "https://www.tradepaper.example.com/a"
    lead = RAW | {"company_url": None, "news_url": None, "lead_url": url}
    job.client = FakeClient(answer(), answer(lead, blocks=[search_block(url)]))
    code, log = job.go()
    assert (code, log["control"]) == (0, "control_unconfirmed")
    assert log["control_reason"] == "no SEC filing or allowed page found"
    assert log["counts"]["discovery_unconfirmed"] == 1
    assert log["counts"]["confirmation_searches"] == 0
    assert len(job.client.requests) == 2
    assert "tradepaper" not in job.shown and "Acme" not in job.shown


def test_an_sec_failure_still_gives_a_result(job: Test, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(run, "SecLookup", lambda read: FakeSec(EdgarError("x")))
    url = "https://www.tradepaper.example.com/a"
    lead = RAW | {"company_url": None, "news_url": None, "lead_url": url}
    job.client = FakeClient(answer(), answer(lead, blocks=[search_block(url)]))
    code, log = job.go()
    assert (code, log["control"]) == (1, "control_unconfirmed")
    assert [error.partition(":")[0] for error in log["errors"]] == ["sec_lookup_failed"]


def test_unconfirmed_says_more_than_refused() -> None:
    outcomes = [
        discover.Outcome("Acme", "HTTP 403"),
        discover.Outcome("Acme", "x", is_unconfirmed=True),
    ]
    assert run.find_control("Acme", outcomes) == ("control_unconfirmed", "x")

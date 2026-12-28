"""Tests for src/run.py. Nothing touches the network. All companies are invented."""

import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from src import (
    limits,
    airtable,
    backfill,
    collect_edgar,
    collect_warn,
    config,
    discover,
    export,
    match,
    public_files,
    run,
    second_check,
    sites,
    verify,
)
from src.collect_edgar import Filing
from src.collect_warn import Notice
from tests.test_airtable import (
    TOKEN,
    FakeAirtable,
    block_network,  # noqa: F401 - an autouse fixture
    http_error,
)
from tests.conftest import CAPS
from tests.fake_claude import AI_QUOTE, QUOTE, FakeClaude, ai_evidence, statement, verified
from tests.test_match import FakeClient, reply, search_block

NOW = datetime.now(UTC).replace(microsecond=0)
TODAY = NOW.date()
BASE = "appFAKEFAKEFAKE00"
LAYOFF_DAY = TODAY + timedelta(days=30)
SHA = "f" * 64
CA_PAGE = "https://edd.ca.gov/warn"
NEWS_URL = "https://www.reuters.com/a"


def notice(company: str = "Acme Rockets Inc", employees: int = 300, **changes: Any) -> Notice:
    base = Notice(
        company=company,
        state="CA",
        notice_date=TODAY,
        notice_dates=(TODAY,),
        multiple_notice_dates=False,
        layoff_date=LAYOFF_DAY,
        employees=employees,
        source_url=CA_PAGE,
        fetched_on=TODAY,
        file_sha256=SHA,
    )
    return replace(base, **changes)


def filing(
    company: str = "Beta Boats Corp",
    excerpt: str = "The layoffs affect 300 employees.",
    form: str = "8-K",
    day: date = TODAY,
) -> Filing:
    url = "https://www.sec.gov/f.htm"
    pages = ((url, excerpt),)
    return Filing(form, company, "1", day, "0000000001-26-000001", url, excerpt, pages)


def announced(company: str = "Acme Rockets", **changes: Any) -> discover.Discovery:
    base = discover.Discovery(company, TODAY, NEWS_URL, "News", 5000, None, (sites.NEWS_CHECK,))
    return replace(base, **changes)


def lead_id(company: str, day: date = LAYOFF_DAY) -> str:
    return airtable.candidate_id(company, day)


class World:
    """Fakes for everything outside run.py. By default each search finds a good statement."""

    def __init__(self, tmp_path: Path) -> None:
        self.seen = tmp_path / "seen.csv"
        self.seen.write_text(f"{public_files.SEEN_HEADER}\n")
        self.logs = tmp_path / "logs"
        self.logs.mkdir()
        self.edgar: Any = collect_edgar.CollectResult()
        self.warn: Any = collect_warn.CollectResult(notices=[notice()])
        self.discovery: Any = discover.DiscoveryResult()
        self.airtable = FakeAirtable()
        self.calls: list[str] = []
        self.claude = FakeClaude(self.calls)
        self.skipped: Any = None
        self.focus = ""
        self.sec: Any = None

    def give(self, name: str) -> Any:
        self.calls.append(name)
        value = getattr(self, name)
        if isinstance(value, Exception):
            raise value
        return value

    def collect_edgar(self, start: date, end: date, skip: Any) -> Any:
        self.skipped = skip
        return self.give("edgar")

    def discover(
        self, matcher: Any, today: date, start: Any, focus: str, sec: Any, is_paid: bool
    ) -> discover.DiscoveryResult:
        assert today == TODAY and start is None and is_paid
        self.sec = sec
        self.focus = focus
        return self.give("discovery")

    def seen_ids(self) -> set[str]:
        return set(public_files.parse_seen(self.seen.read_text()))

    def log(self) -> dict[str, Any]:
        (path,) = self.logs.iterdir()
        job = path.stem.rsplit("-", 1)[1]
        public_files.check_log(path.read_text(), job)
        return json.loads(path.read_text())

    def rows(self) -> list[dict[str, Any]]:
        return [row["fields"] for row in self.airtable.rows.values()]


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    world = World(tmp_path)
    for name in (*match.FORBIDDEN_CREDENTIALS, "ANTHROPIC_IDENTITY_TOKEN_FILE", "CI"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("AIRTABLE_TOKEN", TOKEN)
    monkeypatch.setenv("AIRTABLE_BASE_ID", BASE)
    monkeypatch.setattr(collect_edgar, "collect", world.collect_edgar)
    monkeypatch.setattr(collect_warn, "collect", lambda *args: world.give("warn"))
    monkeypatch.setattr(discover, "discover", world.discover)

    world.claude.install(monkeypatch)
    monkeypatch.setattr(run, "AirtableClient", lambda *args: world.airtable.client)
    real = run.run_pipeline
    monkeypatch.setattr(run, "run_pipeline", lambda r, dry, logs: real(r, dry, world.seen, logs))
    return world


def go(world: World, *arguments: str) -> int:
    return run.main(list(arguments or ("pipeline",)), world.logs)


# --- The whole pipeline ---

RESEARCH = ["ai", "verify", "label", "people", "verify", "people_check"]


def test_creates_a_pending_candidate_then_marks_it_seen(world: World) -> None:
    assert go(world) == 0
    assert world.calls == ["edgar", "warn", "discovery", *RESEARCH]
    (row,) = world.rows()
    assert row["Status"] == "Pending"
    assert row["Employees Cut"] == 300
    assert row["Layoff Source"] == "WARN notice"
    assert (row["Scope"], row["AI Link"], row["AI Quote"]) == ("US", "AI cited", AI_QUOTE)
    assert row["Statement Quote"] == QUOTE
    assert f"official page {CA_PAGE}, fetched {TODAY}, SHA-256 {SHA}" in row["Reviewer Notes"]
    assert world.seen_ids() == {lead_id("Acme Rockets Inc")}
    log = world.log()
    assert (log["exit_code"], log["counts"]["created"], log["dollars"]) == (0, 1, "0.0300")
    assert log["airtable_calls"] == 2


def test_a_seen_layoff_is_not_searched_again(world: World) -> None:
    assert go(world) == 0
    world.calls.clear()
    for path in world.logs.iterdir():
        path.unlink()
    assert go(world) == 0
    assert "ai" not in world.calls
    assert world.log()["counts"]["already_seen"] == 1


def test_dry_run_has_no_airtable_calls_and_changes_no_files(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("AIRTABLE_TOKEN")
    monkeypatch.delenv("GITHUB_ACTIONS")
    before = world.seen.read_bytes()
    assert go(world, "pipeline", "--dry-run") == 0
    assert "verify" in world.calls
    assert world.airtable.requests == []
    assert world.seen.read_bytes() == before
    assert list(world.logs.iterdir()) == []
    # On a maintainer's own computer it shows what it would create.
    output = capsys.readouterr().out
    assert "Company: Acme Rockets Inc" in output and AI_QUOTE in output


def test_public_output_and_log_have_no_names_text_or_secrets(
    world: World, capfd: pytest.CaptureFixture[str]
) -> None:
    names = ["Zyzzyva Foods", "Quuxly Motors", "Plugh Airlines", "Xyzzy Retail"]
    world.warn.notices = [notice(name, 900 - n) for n, name in enumerate(names)]
    world.warn.rejections = [collect_warn.Rejection("CA row 4: Frobozz", "date is missing")]
    world.warn.gaps = ["CA: the file starts at Frobozz"]
    world.warn.failures = [
        collect_warn.StateFailure("TX", "HTTP 500 for https://frobozz.example", "HTTP 500")
    ]
    world.edgar = collect_edgar.EdgarError("HTTP 403 for https://www.sec.gov/frobozz")
    world.discovery = discover.DiscoveryResult(
        failure="BadRequestError (HTTP 400): Frobozz", details=["Frobozz"]
    )

    outcomes = {
        names[2]: match.InvalidAnswerError("quote is over 14 words"),
        names[3]: match.RequestFailedError("BadRequestError (HTTP 400): Xyzzy Retail", True),
    }
    world.claude.ai = lambda event: outcomes.get(event.company) or ai_evidence(event)
    world.claude.checks = [
        {"status": verify.Status.FAILED, "reason": "quote is not on the page"},
        ValueError("Quuxly Motors"),
    ]
    assert go(world) == 1
    output = capfd.readouterr()
    (path,) = world.logs.iterdir()
    shown = output.out + output.err + path.read_text()
    private = (*names, "Frobozz", "frobozz", QUOTE, AI_QUOTE, "Zanzibarium", TOKEN, BASE, "https:")
    for text in (*private, *(lead_id(name) for name in names)):
        assert text not in shown
    for text in private:
        assert text not in world.seen.read_text()
    log = world.log()
    assert log["errors"] == [
        "edgar_failed: EdgarError",
        "warn_failed: TX HTTP 500",
        "discovery_failed: BadRequestError HTTP 400",
        "research_crashed: ValueError",
        "claude_failed: BadRequestError HTTP 400",
    ]
    assert log["reasons"] == {
        "failed: quote is not on the page": 1,
        "invalid AI answer: quote is over 14 words": 1,
    }
    # The failed request and the crash are tried again. The other two are settled.
    assert world.seen_ids() == {lead_id(names[0]), lead_id(names[2])}


# --- Exit codes ---


def test_a_known_block_is_a_warning(world: World) -> None:
    world.warn.failures = [collect_warn.StateFailure("CA", "HTTP 403 for x", "HTTP 403")]
    assert go(world) == 0
    assert world.log()["warnings"] == ["warn_blocked: CA"]


@pytest.mark.parametrize(("state", "kind"), [("CA", "timeout"), ("NY", "provenance")])
def test_other_state_failures_are_errors(state: str, kind: str, world: World) -> None:
    world.warn.failures = [collect_warn.StateFailure(state, "down", kind)]
    assert go(world) == 1
    assert world.log()["errors"] == [f"warn_failed: {state} {kind}"]


@pytest.mark.parametrize(
    ("outcome", "error"),
    [
        (RuntimeError("bug"), "discovery_crashed: RuntimeError"),
        (
            discover.DiscoveryResult(failure="APITimeoutError: x", dollars=Decimal("0.07")),
            "discovery_failed: APITimeoutError",
        ),
    ],
)
def test_a_discovery_failure_keeps_the_official_sources(
    outcome: Any, error: str, world: World
) -> None:
    world.discovery = outcome
    assert go(world) == 1
    assert world.log()["errors"] == [error]
    assert len(world.rows()) == 1


def test_edgar_failure_keeps_warn_results_and_exits_1(world: World) -> None:
    world.edgar = collect_edgar.EdgarError("down")
    assert go(world) == 1
    assert len(world.rows()) == 1


@pytest.mark.parametrize("kind", ["HTTP 403", "timeout", "ParseError"])
def test_warn_state_failure_keeps_the_others_and_exits_1(kind: str, world: World) -> None:
    world.warn.failures = [collect_warn.StateFailure("NC", "down", kind)]
    assert go(world) == 1
    assert len(world.rows()) == 1
    # log() also runs check_log.
    assert world.log()["errors"] == [f"warn_failed: NC {kind}"]


@pytest.mark.parametrize("source", ["edgar", "warn"])
@pytest.mark.parametrize(
    ("cause", "kind"), [(http_error(403), "HTTP 403"), (TimeoutError("slow"), "timeout")]
)
def test_a_source_failure_is_logged_by_its_kind(
    source: str, cause: Exception, kind: str, world: World
) -> None:
    failure = collect_edgar.EdgarError("Gave up on https://www.sec.gov/frobozz")
    failure.__cause__ = cause
    setattr(world, source, failure)
    assert go(world) == 1
    assert world.log()["errors"] == [f"{source}_failed: {kind}"]


def test_gaps_and_missing_days_are_warnings(world: World) -> None:
    yesterday, earlier = TODAY - timedelta(days=1), TODAY - timedelta(days=3)
    world.edgar.missing_days = [earlier, yesterday]
    world.warn.gaps = ["CA: gap"]
    assert go(world) == 0
    log = world.log()
    assert log["warnings"] == ["edgar_missing_days", "warn_gaps"]
    assert log["counts"]["edgar_missing_days"] == 1


@pytest.mark.parametrize("status", [verify.Status.FAILED, verify.Status.UNREACHABLE])
def test_a_page_that_does_not_pass_is_settled_without_airtable(
    status: verify.Status, world: World
) -> None:
    world.claude.checks = [{"status": status, "reason": "HTTP 403"}]
    assert go(world) == 0
    assert world.airtable.requests == []
    assert world.seen_ids() == {lead_id("Acme Rockets Inc")}
    assert world.log()["reasons"] == {f"{status.value}: HTTP 403": 1}


def test_needs_review_becomes_a_candidate_with_the_reason(world: World) -> None:
    reason = "company name is not on the page"
    world.claude.checks = [{"status": verify.Status.NEEDS_REVIEW, "reason": reason}]
    assert go(world) == 0
    assert "needs review: company name is not on the page" in world.rows()[0]["Reviewer Notes"]


def test_layoffs_past_the_cap_wait_for_the_next_run(world: World) -> None:
    world.warn.notices = [notice(f"Company {n}", 900 - n) for n in range(6)]
    world.claude.cost = Decimal("0.01")
    assert go(world) == 0
    log = world.log()
    assert (len(world.claude.searched), log["counts"]["waiting"]) == (4, 2)
    assert len(world.seen_ids()) == 4


def test_the_run_stops_before_it_could_pass_the_spending_cap(world: World) -> None:
    world.warn.notices = [notice(f"Company {n}", 900 - n) for n in range(4)]
    world.claude.cost = Decimal("0.12")
    assert go(world) == 0
    # After two, the next one no longer fits under the cap.
    assert world.log()["counts"]["waiting"] == 2
    assert len(world.rows()) == 2


def test_the_people_first_search_is_skipped_when_the_budget_is_low(world: World) -> None:
    world.claude.cost = Decimal("0.28")
    assert go(world) == 0
    (row,) = world.rows()
    assert not {"Statement Quote", "Speaker", "Statement Date", "Statement URL"} & set(row)
    assert "No people-first statement: this run had no budget left" in row["Reviewer Notes"]
    assert "people" not in world.calls


def test_claude_sign_in_failure_exits_1_and_nothing_is_seen(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail() -> None:
        raise match.MatchError("sign-in failed")

    monkeypatch.setenv("ANTHROPIC_IDENTITY_TOKEN_FILE", "/nowhere")
    monkeypatch.setattr(match, "refresh_identity_token", fail)
    assert go(world) == 1
    assert world.seen_ids() == set()
    assert world.log()["counts"]["waiting"] == 1


@pytest.mark.parametrize(
    ("error", "logged", "tried"),
    [
        (match.SearchFailedError("web search failed: x"), "claude_failed: web search", 2),
        (match.RequestFailedError("APITimeoutError: x", False), "claude_failed: APITimeout", 2),
        (match.RequestFailedError("RateLimitError (HTTP 429)", True), "claude_failed: Rate", 1),
    ],
)
def test_a_failed_request_waits_and_a_final_one_stops_the_run(
    error: Exception, logged: str, tried: int, world: World
) -> None:
    world.warn.notices = [notice("Large Co", 900), notice("Small Co", 260)]
    world.claude.ai = lambda event: error
    assert go(world) == 1
    log = world.log()
    assert log["errors"][0].startswith(logged)
    assert (len(world.claude.searched), log["counts"]["waiting"]) == (tried, 2)
    assert world.seen_ids() == set()


# --- Quotes and their checks ---


def test_the_real_searches_and_checks_fit_together(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Uses the real modules, with canned answers in place of Claude's."""
    monkeypatch.undo()
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv(limits.VARIABLE, json.dumps(CAPS))
    for name in match.FORBIDDEN_CREDENTIALS:
        monkeypatch.delenv(name, raising=False)
    ai_url, people_url = "https://www.reuters.com/ai", "https://www.betaboats.com/people"
    said = {"found": True, "speaker": "Jo Example, CEO", "confidence": 0.9}
    ai = {"quote": AI_QUOTE, "url": ai_url, "statement_date": f"{TODAY}", "label": "AI cited"}
    day = f"{TODAY - timedelta(days=60)}"
    people = {"quote": QUOTE, "url": people_url, "statement_date": day}
    fine = {"in_context": True, "said_by_company": True, "reason": "It fits."}
    small = {"input_tokens": 5_000, "output_tokens": 500}
    client = FakeClient(
        reply(said | ai, [search_block(ai_url)], searches=2, **small),
        reply(fine | {"label": "AI in context"}, [], searches=0, **small),
        reply(said | people, [search_block(people_url)], searches=1, **small),
        reply(fine | {"people_first": True}, [], searches=0, **small),
    )
    page = f"<p>Beta Boats said: {AI_QUOTE}. {QUOTE}.</p>"
    monkeypatch.setattr(verify.PageClient, "get", lambda self, url: verify.Page(url, page))
    matcher = match.Matcher(client, lambda: None, TODAY)
    item = report()
    (lead,) = run.edgar_leads([filing()], item)
    (candidate,), settled = run.research_leads(matcher, [lead], 4, item)
    assert settled == {} and item.errors == []
    fields = airtable.to_fields(candidate, TODAY)
    assert (fields["AI Link"], fields["AI Quote"]) == ("AI in context", AI_QUOTE)
    assert (fields["Statement Quote"], fields["Statement URL"]) == (QUOTE, people_url)
    assert [request["model"] for request in client.requests] == [
        config.CLAUDE_MODEL,
        config.SECOND_CHECK_MODEL,
    ] * 2
    # Three searches, 10,000 tokens in and 1,000 out for each model.
    assert item.values["dollars"] == "0.0615"


def test_no_link_to_ai_means_no_entry(world: World) -> None:
    world.claude.ai = lambda event: None
    assert go(world) == 0
    assert world.rows() == [] and world.airtable.requests == []
    assert world.seen_ids() == {lead_id("Acme Rockets Inc")}
    assert world.log()["counts"]["no_ai_quote"] == 1


def test_the_second_check_can_lower_a_label(world: World) -> None:
    world.claude.label = second_check.Opinion("", "It is only a plan.", config.AI_IN_CONTEXT)
    assert go(world) == 0
    (row,) = world.rows()
    assert row["AI Link"] == "AI in context"
    assert (
        "CHECK: AI Link is AI in context. The first search said AI cited. Second check by "
        "claude-sonnet-5-6: It is only a plan."
    ) in row["Reviewer Notes"]
    assert world.log()["counts"]["second_check_lowered"] == 1


def test_the_second_check_never_raises_a_label(world: World) -> None:
    world.claude.ai = lambda event: ai_evidence(event, config.AI_IN_CONTEXT)
    assert go(world) == 0
    assert world.rows()[0]["AI Link"] == "AI in context"
    assert world.log()["counts"]["second_check_confirmed"] == 2


def test_the_second_check_can_reject_the_layoff(world: World) -> None:
    world.claude.label = second_check.Opinion("the quote is out of context", "Zyzzyva", "AI cited")
    assert go(world) == 0
    assert world.rows() == [] and "people" not in world.calls
    assert world.seen_ids() == {lead_id("Acme Rockets Inc")}
    log = world.log()
    assert log["reasons"] == {"second check: the quote is out of context": 1}
    assert log["counts"]["second_check_rejected"] == 1


def test_an_unusable_second_check_creates_nothing_and_is_tried_again(world: World) -> None:
    world.claude.label = match.InvalidAnswerError("model stopped early: refusal")
    assert go(world) == 0
    assert world.rows() == [] and world.seen_ids() == set()
    log = world.log()
    assert log["warnings"] == ["second_check_unusable"]
    assert (log["counts"]["second_check_unusable"], log["counts"]["waiting"]) == (1, 1)


def test_a_pdf_cannot_be_checked_twice_so_it_is_refused(world: World) -> None:
    pdf = {"status": verify.Status.NEEDS_REVIEW, "reason": "page is a PDF", "text": ""}
    world.claude.checks = [pdf]
    assert go(world) == 0
    assert world.rows() == [] and "label" not in world.calls


@pytest.mark.parametrize(
    ("change", "note"),
    [
        ({"statement": lambda event: None}, "none was found"),
        (
            {"statement": lambda event: match.InvalidAnswerError("quote is over 14 words")},
            "an answer could not be used: quote is over 14 words",
        ),
        ({"people": match.InvalidAnswerError("x")}, "an answer could not be used"),
        (
            {"people": second_check.Opinion("the company did not say it", "No.")},
            "the second check refused the one found: the company did not say it",
        ),
        (
            {"checks": [{}, {"status": verify.Status.FAILED, "reason": "HTTP 404"}]},
            "the page of the one found failed its check: HTTP 404",
        ),
    ],
)
def test_an_entry_goes_ahead_without_a_people_first_statement(
    change: dict[str, Any], note: str, world: World
) -> None:
    for name, value in change.items():
        setattr(world.claude, name, value)
    assert go(world) == 0
    (row,) = world.rows()
    assert row["AI Quote"] == AI_QUOTE and "Statement Quote" not in row
    assert f"No people-first statement: {note}" in row["Reviewer Notes"]


def test_a_failed_people_first_search_is_an_error_but_keeps_the_entry(world: World) -> None:
    world.claude.statement = lambda event: match.RequestFailedError("APITimeoutError", False)
    assert go(world) == 1
    assert len(world.rows()) == 1 and world.seen_ids() == {lead_id("Acme Rockets Inc")}


def test_airtable_failure_exits_1_and_is_tried_again(world: World) -> None:
    world.airtable.faults = [http_error(401, {"error": {"type": "AUTHENTICATION_REQUIRED"}})]
    assert go(world) == 1
    assert world.seen_ids() == set()
    assert world.log()["reasons"] == {
        "airtable: list records: HTTP 401 AUTHENTICATION_REQUIRED": 1
    }


def test_refused_candidate_exits_1_and_is_not_seen(world: World) -> None:
    def answer(event: match.LayoffEvent) -> Any:
        found = ai_evidence(event)
        late = replace(found.statement, statement_date=TODAY + timedelta(days=1))
        return replace(found, statement=late)

    world.claude.ai = answer
    assert go(world) == 1
    assert world.seen_ids() == set()
    assert world.log()["counts"]["refused_candidates"] == 1


@pytest.mark.parametrize(
    "break_it",
    [
        lambda world, patch: world.seen.write_text("wrong\n"),
        lambda world, patch: world.seen.unlink(),
        lambda world, patch: patch.setenv("AIRTABLE_TOKEN", "x"),
        lambda world, patch: patch.setenv("ANTHROPIC_API_KEY", ""),
    ],
)
def test_setup_problems_stop_the_run_before_anything_is_spent(
    break_it: Any, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    break_it(world, monkeypatch)
    assert go(world) == 1
    assert world.calls == []
    assert world.log()["exit_code"] == 1


def test_a_crash_still_writes_a_log_without_its_message(
    world: World, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    def crash(*args: Any) -> None:
        raise RuntimeError("Acme Rockets Inc")

    monkeypatch.setattr(run, "choose_new", crash)
    assert go(world) == 1
    assert world.log()["errors"] == ["crashed: RuntimeError"]
    output = capfd.readouterr()
    assert "Acme" not in output.out + output.err
    assert "crashed at test_run.py:" in output.err


def test_an_unsafe_log_is_not_written_or_shown(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        run,
        "collect_leads",
        lambda day, report, skip, seen, filings: report.warnings.append("a\nb") or ({}, {}),
    )
    assert go(world) == 1
    assert list(world.logs.iterdir()) == []
    assert capsys.readouterr().out == ""


def test_the_identity_token_is_fetched_after_collecting(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_IDENTITY_TOKEN_FILE", "/nowhere")
    monkeypatch.setattr(match, "refresh_identity_token", lambda: world.calls.append("token"))
    assert go(world) == 0
    assert world.calls == ["edgar", "warn", "token", "discovery", *RESEARCH]


# --- Building layoffs ---


def report() -> run.Report:
    return run.Report("pipeline", NOW)


def test_notices_from_one_state_are_added_up_and_flagged() -> None:
    first = notice(employees=30, layoff_date=date(2027, 1, 20))
    second = notice("ACME ROCKETS, INC.", 40, layoff_date=date(2027, 1, 5))
    (lead,) = run.warn_leads([first, second])
    assert (lead.employees, lead.layoff_date) == (70, date(2027, 1, 5))
    text = "\n".join(lead.notes)
    assert "CHECK: Employees Cut adds up 2 notices" in text
    assert "30 employees, layoff date 2027-01-20" in text


def test_the_earliest_notice_date_is_the_announcement() -> None:
    late = notice(layoff_date=date(2027, 1, 5))
    early = notice(layoff_date=date(2027, 1, 20), notice_date=TODAY - timedelta(days=9))
    (lead,) = run.warn_leads([late, early])
    assert (lead.layoff_announced, lead.layoff_date) == (early.notice_date, late.layoff_date)
    # The search uses the announcement, not the day the layoff takes effect.
    sent = json.loads(match.build_request(lead.event)["messages"][0]["content"])
    assert sent["statement_must_be_before"] == early.notice_date.isoformat()


PDF = "https://fortress.wa.gov/esd/file/WARN/Public/DownloadFile.aspx?file=1.pdf"


def washington(**changes: Any) -> Notice:
    base = notice(state="WA", source_url=collect_warn.WA_PAGE, pdf_url=PDF)
    return replace(base, details="location: Everett; type: Layoff, Permanent", **changes)


def test_a_washington_pdf_is_the_layoff_url_and_the_page_is_noted() -> None:
    (lead,) = run.warn_leads([washington()])
    assert lead.layoff_url == PDF
    text = "\n".join(lead.notes)
    assert collect_warn.WA_PAGE in text and "shows only the newest notices" in text
    assert lead.notes[-1] == (
        f"- Notice received {TODAY}: 300 employees, layoff date {LAYOFF_DAY}; "
        f"location: Everett; type: Layoff, Permanent; PDF: {PDF}"
    )


def test_washington_without_a_pdf_keeps_the_page() -> None:
    (lead,) = run.warn_leads([washington(pdf_url="")])
    assert lead.layoff_url == collect_warn.WA_PAGE
    assert "PDF" not in "\n".join(lead.notes)


def test_one_pdf_of_several_notices_is_flagged() -> None:
    other = f"{PDF}&download=1"
    (lead,) = run.warn_leads([washington(), washington(employees=40, pdf_url=other)])
    assert (lead.layoff_url, lead.employees) == (PDF, 340)
    text = "\n".join(lead.notes)
    assert "CHECK: Layoff URL is one of these notices" in text and other in text


def test_an_earlier_second_source_is_flagged() -> None:
    official = run.merge_leads(run.warn_leads([notice()]), report())
    earlier = TODAY - timedelta(days=2)
    lead = run.Lead("Acme Rockets", earlier, earlier, NEWS_URL, "News", 5000)
    (main,) = run.fold_discoveries(official, [lead], [])
    assert main.layoff_announced == TODAY
    assert "this is earlier than Layoff Announced" in main.notes[-1]


@pytest.mark.parametrize(("days", "flagged"), [(61, True), (60, True), (59, False)])
def test_a_statement_after_a_late_notices_layoff_is_flagged(
    days: int, flagged: bool, world: World
) -> None:
    # The statement is 60 days old.
    world.warn.notices = [notice(layoff_date=TODAY - timedelta(days=days))]
    assert go(world) == 0
    text = world.rows()[0]["Reviewer Notes"]
    assert ("made on or after Layoff Date" in text) is flagged


def test_the_state_with_the_most_employees_is_used() -> None:
    texas = notice(employees=500, state="TX", source_url="https://www.twc.texas.gov/warn")
    (lead,) = run.warn_leads([notice(), texas])
    assert (lead.employees, lead.layoff_url) == (500, texas.source_url)
    assert any("CA also has notices for 300 employees" in note for note in lead.notes)


DAYS = (date(2026, 12, 9), date(2027, 1, 9), date(2027, 9, 9))


def test_a_companys_notices_in_several_months_are_one_layoff() -> None:
    (lead,) = run.warn_leads(notice(layoff_date=day) for day in reversed(DAYS))
    assert (lead.employees, lead.notice_total, lead.layoff_date) == (900, 900, DAYS[0])
    assert lead.other_ids == [lead_id("Acme Rockets", day) for day in DAYS[1:]]
    text = "\n".join(lead.notes)
    assert "layoff dates in 2026-12, 2027-01, 2027-09. Is it one layoff?" in text
    # Its own months are not possible duplicates, but those next to any of them are.
    seen = [lead_id("Acme Rockets", date(2027, month, 1)) for month in (1, 11)]
    run.note_possible_duplicates([lead], seen)
    assert [note for note in lead.notes if "possible duplicate" in note] == [
        "CHECK: possible duplicate. This company was also seen for 2027-11."
    ]


def test_a_month_that_was_already_handled_stays_separate() -> None:
    seen = [lead_id("Acme Rockets", DAYS[0])]
    leads = run.warn_leads([notice(layoff_date=day) for day in DAYS], seen)
    assert [(lead.layoff_date, lead.employees) for lead in leads] == [
        (DAYS[0], 300),
        (DAYS[1], 600),
    ]


def test_a_seed_still_looks_at_one_month() -> None:
    leads = run.warn_leads([notice(layoff_date=day) for day in DAYS], by_month=True)
    assert [lead.employees for lead in leads] == [300, 300, 300]
    assert all(lead.other_ids == [] for lead in leads)


def test_all_states_count_for_the_total_but_not_for_employees_cut() -> None:
    texas = notice(
        employees=100, state="TX", source_url="https://www.twc.texas.gov/w", layoff_date=DAYS[1]
    )
    (lead,) = run.warn_leads([notice(employees=160, layoff_date=DAYS[0]), texas])
    assert (lead.employees, lead.notice_total, lead.layoff_url) == (160, 260, CA_PAGE)
    assert lead.other_ids == [lead_id("Acme Rockets", DAYS[1])]
    assert any("TX also has notices for 100 employees, which are not in" in n for n in lead.notes)


@pytest.mark.parametrize(("employees", "searched"), [(124, False), (125, True)])
def test_only_notices_for_250_people_are_searched_for(
    employees: int, searched: bool, world: World
) -> None:
    texas = notice(employees=125, state="TX", source_url="https://www.twc.texas.gov/w")
    world.warn.notices = [notice(employees=employees), texas]
    assert go(world) == 0
    counts = world.log()["counts"]
    assert bool(world.claude.searched) is searched
    assert (counts["searched_warn"], counts["warn_under_250"]) == (searched, not searched)
    assert counts["waiting"] == 0
    # A small one is not marked as seen, so that it is searched for once more notices come.
    assert len(world.seen_ids()) == searched


def test_every_month_of_a_group_is_finished_together(world: World) -> None:
    months = [TODAY, TODAY + timedelta(days=60)]
    world.warn.notices = [notice(employees=150, layoff_date=day) for day in months]
    assert go(world) == 0
    assert world.claude.searched == ["Acme Rockets Inc"]
    assert world.seen_ids() == {lead_id("Acme Rockets", day) for day in months}
    clear_logs(world)
    # A new notice for a later month is a layoff of its own.
    world.warn.notices.append(notice(employees=280, layoff_date=TODAY + timedelta(days=120)))
    assert go(world) == 0
    assert len(world.claude.searched) == 2 and len(world.rows()) == 2
    assert world.rows()[1]["Employees Cut"] == 280


def test_a_small_notice_is_searched_for_if_there_is_also_an_announcement_or_filing(
    world: World,
) -> None:
    world.warn.notices = [notice(employees=60), notice("Beta Boats", 60, layoff_date=TODAY)]
    world.edgar.filings = [filing("Beta Boats Corp")]
    world.discovery.found = [announced()]
    assert go(world) == 0
    counts = world.log()["counts"]
    assert counts["warn_under_250"] == 0
    assert (counts["searched_sec"], counts["searched_warn"]) == (1, 1)


def test_a_filing_joins_a_group_that_has_its_month_and_not_only_the_first() -> None:
    days = [TODAY - timedelta(days=40), TODAY]
    group = run.warn_leads([notice("Beta Boats", layoff_date=day) for day in days])
    leads = [*run.edgar_leads([filing()], report()), *group]
    (lead,) = run.merge_leads(leads, report()).values()
    assert (lead.layoff_source, lead.employees) == ("SEC 8-K", 300)
    assert lead.other_ids == [lead_id("Beta Boats", days[0])]


def test_an_announcement_joins_a_group_by_any_of_its_months() -> None:
    days = [TODAY - timedelta(days=200), TODAY]
    official = run.merge_leads(run.warn_leads([notice(layoff_date=d) for d in days]), report())
    (lead,) = run.fold_discoveries(official, [run.announced_lead(announced())], [])
    assert lead.is_announced and lead.layoff_source == "WARN notice"


def test_small_notices_are_still_added_to_a_pending_record(world: World) -> None:
    key = pending(world, month(-1))
    world.warn.notices = [notice(employees=60, layoff_date=TODAY)]
    assert go(world) == 0
    assert "WARN notice" in world.airtable.rows[key]["fields"][config.FIELD_NOTES]
    assert world.log()["counts"]["warn_under_250"] == 0


def test_a_seen_layoff_in_a_nearby_month_is_flagged() -> None:
    leads = run.merge_leads(run.warn_leads([notice(layoff_date=date(2027, 1, 9))]), report())
    run.note_possible_duplicates(leads.values(), [lead_id("Acme Rockets", date(2026, 10, 1))])
    (lead,) = leads.values()
    assert "2026-10" in lead.notes[-1]


def test_many_notices_are_cut_to_a_short_list() -> None:
    (lead,) = run.warn_leads([notice(employees=n + 1) for n in range(25)])
    assert lead.notes[-1] == "- and 5 more notices"


def test_a_notice_with_several_dates_is_flagged() -> None:
    (lead,) = run.warn_leads([notice(multiple_notice_dates=True)])
    assert "CHECK: the state lists several notice dates" in lead.notes[-1]


@pytest.mark.parametrize(("found", "flagged"), [(False, True), (True, False), (None, False)])
def test_a_statement_date_that_is_not_on_the_page_is_flagged(
    found: bool | None, flagged: bool
) -> None:
    (lead,) = run.warn_leads([notice()])
    checked = verified(statement(lead.event), has_statement_date=found)
    for name, date_field in (("Statement", "Statement Date"), ("AI quote", "AI Statement Date")):
        notes = run.page_notes(name, date_field, checked, "")
        text = f"CHECK: {date_field} is Claude's. It was not found on the page."
        assert (text in notes) is flagged


def test_an_8k_uses_a_clear_headcount_and_is_always_flagged() -> None:
    item = report()
    (lead,) = run.edgar_leads([filing(), filing(excerpt="Exit costs were recorded.")], item)
    assert (lead.employees, lead.layoff_source, lead.is_filing_date) == (300, "SEC 8-K", True)
    assert lead.event.layoff_date_is_filing_date
    assert lead.layoff_announced == lead.layoff_date == TODAY
    text = "\n".join(lead.notes)
    assert "accession 0000000001-26-000001" in text
    assert "Layoff Date is the filing date" in text
    assert '"The layoffs affect 300 employees."' in text
    assert item.counts["edgar_no_clear_headcount"] == 1
    assert lead.scope == "Worldwide" and "CHECK: confirm Scope" in text
    assert lead.pages == [("https://www.sec.gov/f.htm", "The layoffs affect 300 employees.")]


def test_a_6k_has_its_own_source_and_the_us_scope_comes_from_its_words() -> None:
    text = "We will lay off 300 employees in the United States."
    (lead,) = run.edgar_leads([filing(excerpt=text, form="6-K")], report())
    assert (lead.layoff_source, lead.scope) == ("SEC 6-K", "US")


def test_the_announcement_is_given_to_the_ai_search(world: World) -> None:
    world.warn.notices = []
    world.edgar.filings = [filing()]
    assert go(world) == 0
    assert world.claude.sizes == ["300 employees"]
    assert world.claude.pages == [
        [("https://www.sec.gov/f.htm", "The layoffs affect 300 employees.")]
    ]


@pytest.mark.parametrize(
    ("employees", "fraction", "text"),
    [
        (1500, None, "1,500 employees"),
        (1500, 0.123, "1,500 employees, 12.3% of the workforce"),
        (None, 0.05, "5% of the workforce"),
    ],
)
def test_the_size_is_written_as_a_page_would(
    employees: int | None, fraction: float | None, text: str
) -> None:
    lead = run.Lead("Acme", TODAY, TODAY, CA_PAGE, "SEC 8-K", employees, fraction)
    assert run.size_text(lead) == text


# --- Days of SEC filings ---


def clear_logs(world: World) -> None:
    for path in world.logs.iterdir():
        path.unlink()


def test_a_finished_day_of_filings_is_not_read_again(world: World) -> None:
    yesterday = TODAY - timedelta(days=1)
    world.edgar = collect_edgar.CollectResult(
        filings=[filing(day=yesterday)], days_read=[yesterday]
    )
    assert go(world) == 0
    assert world.log()["edgar_days_done"] == [f"{yesterday}"]
    assert run.read_edgar_days(world.logs, TODAY) == {yesterday}


def test_a_day_with_a_waiting_layoff_is_read_again(world: World) -> None:
    yesterday, before = TODAY - timedelta(days=1), TODAY - timedelta(days=2)
    world.edgar = collect_edgar.CollectResult(
        filings=[filing(day=yesterday), filing("Small Co", "It cut 9 jobs.", day=before)],
        days_read=[before, yesterday],
    )
    world.claude.ai = lambda event: match.RequestFailedError("APITimeoutError", False)
    assert go(world) == 1
    assert world.log()["edgar_days_done"] == [f"{before}"]


def test_done_days_come_from_recent_pipeline_logs_only(world: World) -> None:
    day = f"{TODAY - timedelta(days=1)}"
    for name, log in {
        f"{TODAY}T010000Z-pipeline.json": {"edgar_days_done": [day]},
        f"{TODAY}T020000Z-pipeline.json": {},  # From before the list existed.
        f"{TODAY}T030000Z-export.json": {"edgar_days_done": ["2026-01-01"]},
        "2020-01-01T010000Z-pipeline.json": {"edgar_days_done": ["2020-01-01"]},
    }.items():
        (world.logs / name).write_text(json.dumps(log))
    assert run.read_edgar_days(world.logs, TODAY) == {date.fromisoformat(day)}


def test_an_unreadable_log_means_that_every_day_is_read(world: World) -> None:
    broken = world.logs / f"{TODAY}T000000Z-pipeline.json"
    broken.write_text("{")
    assert go(world) == 1
    assert world.skipped == set() and len(world.rows()) == 1
    broken.unlink()
    assert world.log()["errors"] == ["logs_unreadable: JSONDecodeError"]


def test_a_failure_partway_keeps_the_filings_read_before_it(world: World) -> None:
    world.warn.notices = []
    world.edgar = collect_edgar.CollectResult(
        filings=[filing()], days_read=[TODAY], failure=collect_edgar.EdgarError("down")
    )
    assert go(world) == 1
    assert world.log()["errors"] == ["edgar_failed: EdgarError"]
    assert len(world.rows()) == 1


@pytest.mark.parametrize("day", [date(2026, 12, 25), date(2027, 7, 1)])  # Winter and summer time.
@pytest.mark.parametrize(
    ("hour", "focus"), [(4, discover.AI_AND_TECH), (17, discover.EVERYTHING_ELSE)]
)
def test_the_two_daily_runs_look_in_different_places(
    hour: int, focus: str, day: date, world: World
) -> None:
    assert (run.PIPELINE, hour, 45, None) in backfill.SCHEDULE
    started = datetime(day.year, day.month, day.day, hour, 45, tzinfo=backfill.NEW_YORK)
    item = run.Report("pipeline", started.astimezone(UTC))
    run.find_candidates(None, {}, TODAY, item, world.logs)
    assert world.focus == focus


def test_an_8k_and_a_notice_for_the_same_month_become_one_layoff() -> None:
    small = filing("Acme Rockets Inc", "It will reduce its workforce by 2%.")
    leads = [*run.edgar_leads([small], report()), *run.warn_leads([notice(layoff_date=TODAY)])]
    (lead,) = run.merge_leads(leads, report()).values()
    assert lead.layoff_source == "SEC 8-K"
    assert "also reported here: WARN notice" in lead.notes[-1]
    # The notice is big enough, so the layoff counts even though 2% alone would not.
    assert lead.is_in_scope


@pytest.mark.parametrize(
    ("employees", "fraction", "expected"),
    [(50, None, True), (49, None, False), (None, 0.05, True), (None, 0.049, False)],
)
def test_scope(employees: int | None, fraction: float | None, expected: bool) -> None:
    lead = run.Lead("Acme", TODAY, TODAY, CA_PAGE, "SEC 8-K", employees, fraction)
    assert lead.is_in_scope is expected


def test_search_order(world: World) -> None:
    world.warn.notices = [notice("Small Co", 60), notice("Large Co", 900), notice("Tiny Co", 9)]
    world.edgar.filings = [
        filing("Percent Co", "It will reduce its workforce by 20%."),
        filing("Robot Co", "It will cut 200 jobs. AI will do more of the work."),
    ]
    world.discovery.found = [announced("Announced Co", employees=150)]
    assert go(world) == 0
    # A mention of AI comes first, and bare notices come last. Four fit in one run.
    assert world.claude.searched == ["Robot Co", "Announced Co", "Percent Co", "Large Co"]
    counts = world.log()["counts"]
    assert counts["too_small"] == 1
    # Small Co has 60 people. Discovery and SEC filings went before every bare notice.
    assert counts["warn_under_250"] == 1 and counts["waiting"] == 0
    sources = ("searched_sec", "searched_discovery", "searched_warn")
    assert [counts[name] for name in sources] == [2, 1, 1]


def test_a_company_without_a_usable_name_is_skipped() -> None:
    item = report()
    assert run.merge_leads(run.warn_leads([notice(",")]), item) == {}
    assert item.counts["unusable_company_names"] == 1


def test_a_new_york_lead_says_where_its_file_comes_from() -> None:
    (lead,) = run.warn_leads([notice(state="NY", source_url=collect_warn.NY_PAGE)])
    assert "workbook in the NY DOL's WARN dashboard" in lead.notes[1]


# --- Discovery leads and duplicates ---


def test_a_discovery_becomes_a_flagged_candidate(world: World) -> None:
    world.warn.notices = []
    world.discovery = discover.DiscoveryResult(
        found=[announced()], searches=4, input_tokens=75_000, dollars=Decimal("0.049")
    )
    world.discovery.counts["discovery_leads"] = 1
    assert go(world) == 0
    (row,) = world.rows()
    assert (row["Layoff Source"], row["Layoff URL"], row["Employees Cut"]) == (
        "News",
        NEWS_URL,
        5000,
    )
    assert row["Layoff Announced"] == row["Layoff Date"] == TODAY.isoformat()
    assert row["Status"] == "Pending"
    assert sites.NEWS_CHECK in row["Reviewer Notes"]
    log = world.log()
    # Both kinds of search are in the totals.
    assert (log["searches"], log["dollars"]) == (6, "0.0790")
    assert log["counts"]["discovery_leads"] == 1


def test_an_announcement_and_a_notice_in_one_run_are_one_layoff(world: World) -> None:
    world.warn.notices = [notice(layoff_date=TODAY + timedelta(days=60))]
    world.discovery.found = [announced()]
    assert go(world) == 0
    (row,) = world.rows()
    assert (row["Layoff Source"], row["Layoff URL"]) == ("WARN notice", CA_PAGE)
    assert f"also reported here: News, dated {TODAY}, 5000 employees: {NEWS_URL}" in (
        row["Reviewer Notes"]
    )
    assert "possible duplicate" not in row["Reviewer Notes"]
    # Both IDs are settled, so tomorrow's search doesn't start again.
    later = TODAY + timedelta(days=60)
    assert world.seen_ids() == {
        lead_id("Acme Rockets", TODAY),
        lead_id("Acme Rockets", later),
    }


def test_a_new_announcement_is_not_lost_in_an_old_small_notice(world: World) -> None:
    later = TODAY + timedelta(days=60)
    world.warn.notices = [notice(layoff_date=later)]
    mark_seen(world, lead_id("Acme Rockets", later))
    world.discovery.found = [announced()]
    assert go(world) == 0
    (row,) = world.rows()
    assert (row["Layoff Source"], row["Employees Cut"]) == ("News", 5000)
    assert "possible duplicate" in row["Reviewer Notes"]


def mark_seen(world: World, *ids: str) -> None:
    world.seen.write_text(public_files.format_seen(dict.fromkeys(ids, "2026-12-01")))


def pending(world: World, day: date, status: str = "Pending", **changes: Any) -> str:
    """Put a record for Acme Rockets in Airtable and mark it as seen."""
    identifier = lead_id("Acme Rockets", day)
    mark_seen(world, identifier)
    fields = {
        config.FIELD_STATUS: status,
        config.FIELD_CANDIDATE_ID: identifier,
        config.FIELD_LAYOFF_SOURCE: "News",
        config.FIELD_LAYOFF_URL: NEWS_URL,
        config.FIELD_NOTES: "My own note",
    }
    return world.airtable.add(fields | changes)


def month(offset: int) -> date:
    """Return a day in the month that is this many months from now."""
    total = TODAY.year * 12 + TODAY.month - 1 + offset
    return date(total // 12, total % 12 + 1, 1)


def test_a_later_notice_is_added_to_the_pending_record(world: World) -> None:
    key = pending(world, month(-2))
    before = dict(world.airtable.rows[key]["fields"])
    world.warn.notices = [notice(layoff_date=TODAY)]
    assert go(world) == 0
    assert "ai" not in world.calls
    after = world.airtable.rows[key]["fields"]
    # Nothing but the notes may change.
    assert {**after, config.FIELD_NOTES: ""} == {**before, config.FIELD_NOTES: ""}
    text = after[config.FIELD_NOTES]
    assert text.startswith("My own note\nCHECK: probably the same layoff, also reported here: WARN")
    assert CA_PAGE in text and SHA in text
    assert world.seen_ids() == {lead_id("Acme Rockets", d) for d in (month(-2), TODAY)}
    log = world.log()
    assert log["counts"]["merged_into_pending"] == log["counts"]["pending_notes_added"] == 1
    assert log["airtable_calls"] == 2


def test_a_filing_in_the_same_month_is_added_once(world: World) -> None:
    key = pending(world, TODAY)
    world.warn.notices = []
    world.edgar.filings = [filing("Acme Rockets Inc")]
    assert go(world) == 0
    text = world.airtable.rows[key]["fields"][config.FIELD_NOTES]
    assert "also reported here: SEC 8-K" in text and "f.htm" in text
    for path in world.logs.iterdir():
        path.unlink()
    assert go(world) == 0
    assert world.airtable.rows[key]["fields"][config.FIELD_NOTES] == text
    # The second run only looked. The fake client counts both runs.
    assert [kind for kind, *_ in world.airtable.requests] == ["list", "update", "list"]


def test_an_announcement_seen_again_does_not_add_more_links(world: World) -> None:
    key = pending(world, TODAY)
    world.warn.notices = []
    world.discovery.found = [announced(url="https://other.example.org/b")]
    assert go(world) == 0
    assert world.airtable.rows[key]["fields"][config.FIELD_NOTES] == "My own note"


def test_an_announcement_across_a_month_end_is_merged(world: World) -> None:
    key = pending(world, month(-1))
    world.warn.notices = []
    world.discovery.found = [announced(url="https://other.example.org/b")]
    assert go(world) == 0
    assert "https://other.example.org/b" in world.airtable.rows[key]["fields"][config.FIELD_NOTES]
    assert len(world.rows()) == 1


@pytest.mark.parametrize("status", ["Approved", "Rejected", None])
def test_a_reviewed_or_missing_record_means_a_new_flagged_candidate(
    status: str | None, world: World
) -> None:
    if status:
        key = pending(world, month(-1), status)
    else:
        mark_seen(world, lead_id("Acme Rockets", month(-1)))
    world.warn.notices = [notice(layoff_date=TODAY)]
    assert go(world) == 0
    assert world.claude.searched == ["Acme Rockets Inc"]
    assert "possible duplicate" in world.rows()[-1]["Reviewer Notes"]
    if status:
        assert world.airtable.rows[key]["fields"][config.FIELD_NOTES] == "My own note"


def test_two_notices_in_different_months_stay_two_layoffs(world: World) -> None:
    pending(world, month(-1), **{config.FIELD_LAYOFF_SOURCE: "WARN notice"})
    world.warn.notices = [notice(layoff_date=TODAY)]
    assert go(world) == 0
    assert len(world.rows()) == 2


def test_a_failed_merge_waits_and_is_not_repeated_as_a_new_record(world: World) -> None:
    key = pending(world, month(-1))
    world.warn.notices = [notice(layoff_date=TODAY)]
    refusal = http_error(422, {"error": {"type": "INVALID_REQUEST"}})
    world.airtable.faults = [None, refusal]
    assert go(world) == 1
    assert "ai" not in world.calls
    assert world.log()["counts"]["waiting"] == 1
    assert world.seen_ids() == {lead_id("Acme Rockets", month(-1))}
    # An update that worked but was reported as failed is not written twice.
    for path in world.logs.iterdir():
        path.unlink()
    unclear = http_error(500)
    world.airtable.faults = [None, ("lost", unclear), ("lost", unclear)]
    assert go(world) == 1
    text = world.airtable.rows[key]["fields"][config.FIELD_NOTES]
    for path in world.logs.iterdir():
        path.unlink()
    assert go(world) == 0
    assert world.airtable.rows[key]["fields"][config.FIELD_NOTES] == text
    assert world.log()["counts"]["merged_into_pending"] == 1


def test_the_worst_run_of_airtable_calls_fits_the_cap(world: World) -> None:
    """The lookup and the update each need a retry, and a candidate is still created."""
    world.airtable = FakeAirtable(limits.load().airtable_max_requests_pipeline)
    pending(world, month(-1))
    world.warn.notices = [notice(layoff_date=TODAY), notice("Beta Boats", 300)]
    failed = http_error(500)
    world.airtable.faults = [failed, None, failed, None, None, None]
    assert go(world) == 0
    assert world.log()["airtable_calls"] == 6
    assert len(world.rows()) == 2


# --- Export and cleanup ---


def test_export_logs_ids_and_exits_1_on_rejections(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = "rec" + "0" * 14
    result = export.ExportResult(
        added=["a" * 32],
        rejections=[airtable.Rejection(record, "Statement Date is not YYYY-MM-DD")],
        row_count=1,
    )
    monkeypatch.setattr(export, "export", lambda client: result)
    assert go(world, "export") == 1
    log = world.log()
    assert log["errors"] == ["records_refused"]
    assert log["added"] == ["a" * 32]
    assert log["rejections"] == [
        {"record_id": record, "reason": "Statement Date is not YYYY-MM-DD"}
    ]


@pytest.mark.parametrize(
    "message",
    [
        "data/entries.csv line 3: % of Workforce is not a number with one decimal",
        "data/entries.csv is empty. Restore it from git",
        "list records: HTTP 429. Either requests came too fast, or the workspace has used up "
        "its monthly API calls",
    ],
)
def test_export_failure_is_logged(
    message: str, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(client: Any) -> None:
        raise export.ExportError(message)

    monkeypatch.setattr(export, "export", fail)
    assert go(world, "export") == 1
    assert world.log()["errors"] == [f"export_failed: {message}"]


def test_real_export_and_cleanup_warnings_fit_the_log(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    warnings = [
        "Airtable holds 800 of 1000 records. New candidates fail once it is full",
        f"3 Rejected records are still in {config.ENTRIES_CSV}, so they were kept",
        f"{'a' * 32} was edited in Airtable after it was published (% of Workforce, "
        "Gap (weeks)). The published row was not changed",
    ]
    result = airtable.CleanupResult(1, 2, 800, warnings)
    monkeypatch.setattr(airtable, "clean_up", lambda client: result)
    assert go(world, "cleanup") == 0
    log = world.log()
    assert log["warnings"] == warnings
    assert (log["rejected_deleted"], log["approved_deleted"], log["record_count"]) == (1, 2, 800)


@pytest.mark.parametrize("job", ["export", "cleanup"])
def test_missing_credentials_exit_1(
    job: str, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AIRTABLE_BASE_ID")
    assert go(world, job) == 1
    assert world.log()["airtable_calls"] == 0


# --- Leads that an SEC filing confirmed ---

LEAD_NOTE = f"{discover.LEAD_NOTE} https://www.tradepaper.example.com/a"


def confirmed(found: Filing) -> discover.Discovery:
    notes = (LEAD_NOTE, discover.filing_note(found))
    return announced(
        found.company, url=found.url, source="SEC 8-K", employees=300, notes=notes, filing=found
    )


def test_a_lead_confirmed_by_a_filing_becomes_a_candidate(world: World) -> None:
    world.warn.notices = []
    world.discovery.found = [confirmed(filing(excerpt="Acme will cut 300 jobs."))]
    assert go(world) == 0
    (row,) = world.rows()
    assert (row["Layoff Source"], row["Employees Cut"]) == ("SEC 8-K", 300)
    assert LEAD_NOTE in row["Reviewer Notes"]
    assert "Layoff source verified by provenance" in row["Reviewer Notes"]


def test_the_same_filing_is_not_noted_as_a_second_source() -> None:
    found = filing()
    official = run.merge_leads(run.edgar_leads([found], report()), report())
    (lead,) = run.fold_discoveries(official, [run.announced_lead(confirmed(found))], [])
    text = "\n".join(lead.notes)
    assert lead.is_announced and LEAD_NOTE in text
    assert "also reported here" not in text and len(lead.pages) == 1


def test_the_note_about_a_lead_moves_to_the_main_source() -> None:
    official = run.merge_leads(run.warn_leads([notice()]), report())
    item = announced(notes=(LEAD_NOTE, sites.NEWS_CHECK))
    (lead,) = run.fold_discoveries(official, [run.announced_lead(item)], [])
    text = "\n".join(lead.notes)
    assert LEAD_NOTE in text and "also reported here" in text


def test_filings_already_read_can_confirm_a_lead(world: World) -> None:
    world.edgar.filings = [filing("Beta Boats Corp")]
    assert go(world) == 0
    (found,) = world.sec._read
    assert found.company == "Beta Boats Corp"


def test_a_failed_sec_lookup_fails_the_run_and_keeps_the_rest(world: World) -> None:
    world.discovery = discover.DiscoveryResult(sec_failure="HTTP 503")
    assert go(world) == 1
    assert world.log()["errors"] == ["sec_lookup_failed: HTTP 503"]
    assert len(world.rows()) == 1

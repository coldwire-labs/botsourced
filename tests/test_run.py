"""Tests for src/run.py. Nothing touches the network. All companies are invented."""

import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from src import (
    airtable,
    collect_edgar,
    collect_warn,
    config,
    discover,
    export,
    match,
    public_files,
    run,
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

NOW = datetime.now(UTC).replace(microsecond=0)
TODAY = NOW.date()
BASE = "appFAKEFAKEFAKE00"
LAYOFF_DAY = TODAY + timedelta(days=30)
SHA = "f" * 64
QUOTE = "Our people are the heart of Zanzibarium"
CA_PAGE = "https://edd.ca.gov/warn"
NEWS_URL = "https://news.example.com/a"


def notice(company: str = "Acme Rockets Inc", employees: int = 120, **changes: Any) -> Notice:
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
    company: str = "Beta Boats Corp", excerpt: str = "The layoffs affect 300 employees."
) -> Filing:
    return Filing(company, "1", TODAY, "0000000001-26-000001", "https://www.sec.gov/f.htm", excerpt)


def announced(company: str = "Acme Rockets", **changes: Any) -> discover.Discovery:
    base = discover.Discovery(company, TODAY, NEWS_URL, "News", 5000, None, (discover.NEWS_CHECK,))
    return replace(base, **changes)


def statement(event: match.LayoffEvent) -> match.Statement:
    day = TODAY - timedelta(days=60)
    return match.Statement(event, QUOTE, "https://www.example.com/s", day, "Jo Example, CEO", 0.8)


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
        self.answer: Any = lambda events: match.MatchResult(
            statements=[statement(event) for event in events], searches=3, dollars=Decimal("0.04")
        )
        self.checks: list[Any] = []
        self.airtable = FakeAirtable()
        self.calls: list[str] = []
        self.searched: list[str] = []
        self.caps: list[dict[str, Any]] = []

    def give(self, name: str) -> Any:
        self.calls.append(name)
        value = getattr(self, name)
        if isinstance(value, Exception):
            raise value
        return value

    def discover(self, matcher: Any, today: date, start: Any = None) -> discover.DiscoveryResult:
        assert today == TODAY and start is None
        return self.give("discovery")

    def find(self, events: Any) -> match.MatchResult:
        self.calls.append("match")
        found = list(events)
        self.searched = [event.company for event in found]
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer(found)

    def check(self, item: match.Statement) -> verify.Verification:
        self.calls.append("verify")
        result = self.checks.pop(0) if self.checks else (verify.Status.VERIFIED, "")
        if isinstance(result, Exception):
            raise result
        return verify.Verification(item, *result, item.url, NOW)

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
    monkeypatch.setattr(collect_edgar, "collect", lambda *args: world.give("edgar"))
    monkeypatch.setattr(collect_warn, "collect", lambda *args: world.give("warn"))
    monkeypatch.setattr(discover, "discover", world.discover)

    class FakeMatcher:
        def __init__(self, **caps: Any) -> None:
            world.caps.append(caps)

        match = staticmethod(world.find)

    monkeypatch.setattr(match, "Matcher", FakeMatcher)
    monkeypatch.setattr(verify, "verify", world.check)
    monkeypatch.setattr(run, "AirtableClient", lambda *args: world.airtable.client)
    real = run.run_pipeline
    monkeypatch.setattr(run, "run_pipeline", lambda r, dry: real(r, dry, world.seen))
    return world


def go(world: World, *arguments: str) -> int:
    return run.main(list(arguments or ("pipeline",)), world.logs)


# --- The whole pipeline ---


def test_creates_a_pending_candidate_then_marks_it_seen(world: World) -> None:
    assert go(world) == 0
    assert world.calls == ["edgar", "warn", "discovery", "match", "verify"]
    (row,) = world.rows()
    assert row["Status"] == "Pending"
    assert row["Employees Cut"] == 120
    assert row["Layoff Source"] == "WARN notice"
    assert config.FIELD_AI_CONFIRMED not in row
    assert f"official page {CA_PAGE}, fetched {TODAY}, SHA-256 {SHA}" in row["Reviewer Notes"]
    assert world.seen_ids() == {lead_id("Acme Rockets Inc")}
    log = world.log()
    assert (log["exit_code"], log["counts"]["created"], log["dollars"]) == (0, 1, "0.0400")
    assert log["airtable_calls"] == 2


def test_a_seen_layoff_is_not_searched_again(world: World) -> None:
    assert go(world) == 0
    world.calls.clear()
    for path in world.logs.iterdir():
        path.unlink()
    assert go(world) == 0
    assert "match" not in world.calls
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
    assert "Company: Acme Rockets Inc" in output and QUOTE in output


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

    def answer(events: list[match.LayoffEvent]) -> match.MatchResult:
        return match.MatchResult(
            statements=[statement(events[0]), statement(events[1])],
            rejections=[match.Problem(events[2], "quote is over 14 words")],
            failures=[match.Problem(events[3], "BadRequestError (HTTP 400): Xyzzy Retail")],
        )

    world.answer = answer
    world.checks = [
        (verify.Status.FAILED, "quote is not on the page"),
        ValueError("Quuxly Motors"),
    ]
    assert go(world) == 1
    output = capfd.readouterr()
    (path,) = world.logs.iterdir()
    shown = output.out + output.err + path.read_text()
    private = (*names, "Frobozz", "frobozz", QUOTE, "Zanzibarium", TOKEN, BASE, "https:")
    for text in (*private, *(lead_id(name) for name in names)):
        assert text not in shown
    for text in private:
        assert text not in world.seen.read_text()
    log = world.log()
    assert log["errors"] == [
        "edgar_failed: EdgarError",
        "warn_failed: TX HTTP 500",
        "discovery_failed: BadRequestError HTTP 400",
        "claude_failed: BadRequestError HTTP 400",
        "verify_crashed: ValueError",
    ]
    assert log["reasons"] == {
        "failed: quote is not on the page": 1,
        "invalid answer: quote is over 14 words": 1,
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
    world.checks = [(status, "HTTP 403")]
    assert go(world) == 0
    assert world.airtable.requests == []
    assert world.seen_ids() == {lead_id("Acme Rockets Inc")}
    assert world.log()["reasons"] == {f"{status.value}: HTTP 403": 1}


def test_needs_review_becomes_a_candidate_with_the_reason(world: World) -> None:
    world.checks = [(verify.Status.NEEDS_REVIEW, "company name is not on the page")]
    assert go(world) == 0
    assert "needs review: company name is not on the page" in world.rows()[0]["Reviewer Notes"]


def test_companies_past_the_cap_wait_for_the_next_run(world: World) -> None:
    world.answer = lambda events: match.MatchResult(
        not_searched=[match.Problem(event, "reached 4 companies") for event in events]
    )
    assert go(world) == 0
    assert world.seen_ids() == set()
    assert world.log()["counts"]["waiting"] == 1


def test_claude_sign_in_failure_exits_1_and_nothing_is_seen(world: World) -> None:
    world.answer = match.MatchError("sign-in failed")
    assert go(world) == 1
    assert world.seen_ids() == set()
    assert world.log()["counts"]["waiting"] == 1


def test_failed_web_search_is_reported(world: World) -> None:
    world.answer = lambda events: match.MatchResult(
        failures=[match.Problem(events[0], "web search failed: too_many_requests")]
    )
    assert go(world) == 1
    assert world.log()["errors"] == ["claude_failed: web search"]


def test_airtable_failure_exits_1_and_is_tried_again(world: World) -> None:
    world.airtable.faults = [http_error(401, {"error": {"type": "AUTHENTICATION_REQUIRED"}})]
    assert go(world) == 1
    assert world.seen_ids() == set()
    assert world.log()["reasons"] == {
        "airtable: list records: HTTP 401 AUTHENTICATION_REQUIRED": 1
    }


def test_refused_candidate_exits_1_and_is_not_seen(world: World) -> None:
    def answer(events: list[match.LayoffEvent]) -> match.MatchResult:
        late = replace(statement(events[0]), statement_date=TODAY + timedelta(days=1))
        return match.MatchResult(statements=[late])

    world.answer = answer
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
        run, "collect_leads", lambda day, report: report.warnings.append("a\nb") or {}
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
    assert world.calls == ["edgar", "warn", "token", "discovery", "match", "verify"]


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
        f"- Notice received {TODAY}: 120 employees, layoff date {LAYOFF_DAY}; "
        f"location: Everett; type: Layoff, Permanent; PDF: {PDF}"
    )


def test_washington_without_a_pdf_keeps_the_page() -> None:
    (lead,) = run.warn_leads([washington(pdf_url="")])
    assert lead.layoff_url == collect_warn.WA_PAGE
    assert "PDF" not in "\n".join(lead.notes)


def test_one_pdf_of_several_notices_is_flagged() -> None:
    other = f"{PDF}&download=1"
    (lead,) = run.warn_leads([washington(), washington(employees=40, pdf_url=other)])
    assert (lead.layoff_url, lead.employees) == (PDF, 160)
    text = "\n".join(lead.notes)
    assert "CHECK: Layoff URL is one of these notices" in text and other in text


def test_an_earlier_second_source_is_flagged() -> None:
    official = run.merge_leads(run.warn_leads([notice()]), report())
    earlier = TODAY - timedelta(days=2)
    lead = run.Lead("Acme Rockets", earlier, earlier, NEWS_URL, "News", 5000)
    (main,) = run.fold_discoveries(official, [lead], [])
    assert main.layoff_announced == TODAY
    assert "this is earlier than Layoff Announced" in main.notes[-1]


def test_a_statement_after_a_late_notices_layoff_is_flagged() -> None:
    # The statement is 60 days old.
    for days, flagged in ((61, True), (60, True), (59, False)):
        (lead,) = run.warn_leads([notice(layoff_date=TODAY - timedelta(days=days))])
        said = statement(lead.event)
        checked = verify.Verification(said, verify.Status.VERIFIED, "", said.url, NOW)
        made = run.to_candidate(lead, said, checked)
        assert ("made on or after Layoff Date" in made.reviewer_notes) is flagged


def test_the_state_with_the_most_employees_is_used() -> None:
    texas = notice(employees=500, state="TX", source_url="https://www.twc.texas.gov/warn")
    (lead,) = run.warn_leads([notice(), texas])
    assert (lead.employees, lead.layoff_url) == (500, texas.source_url)
    assert any("CA also has notices for 120 employees" in note for note in lead.notes)


def test_months_are_separate_layoffs_and_flagged_as_possible_duplicates() -> None:
    leads = run.warn_leads(
        notice(layoff_date=day) for day in (date(2026, 12, 9), date(2027, 1, 9), date(2027, 9, 9))
    )
    merged = run.merge_leads(leads, report())
    assert len(merged) == 3
    run.note_possible_duplicates(merged.values(), [])
    flagged = [lead.layoff_date for lead in leads if "possible duplicate" in lead.notes[-1]]
    assert flagged == [date(2026, 12, 9), date(2027, 1, 9)]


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
    said = statement(lead.event)
    checked = verify.Verification(said, verify.Status.VERIFIED, "", said.url, NOW, found)
    notes = run.to_candidate(lead, said, checked).reviewer_notes
    assert ("CHECK: Statement Date is Claude's" in notes) is flagged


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
    world.edgar.filings = [filing("Percent Co", "It will reduce its workforce by 20%.")]
    world.discovery.found = [announced("Announced Co", employees=150)]
    assert go(world) == 0
    assert world.searched == ["Announced Co", "Percent Co", "Large Co", "Small Co"]
    assert world.log()["counts"]["too_small"] == 1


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
    assert discover.NEWS_CHECK in row["Reviewer Notes"]
    log = world.log()
    # Both kinds of search are in the totals.
    assert (log["searches"], log["dollars"]) == (7, "0.0890")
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
    assert "match" not in world.calls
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
    assert world.searched == ["Acme Rockets Inc"]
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
    assert "match" not in world.calls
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
    world.airtable = FakeAirtable(config.AIRTABLE_MAX_REQUESTS_PIPELINE)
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

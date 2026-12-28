"""Tests for the backfill. Nothing touches the network. All companies are invented."""

import json
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from src import (
    airtable,
    backfill,
    collect_warn,
    config,
    discover,
    match,
    public_files,
    run,
    sites,
    verify,
)
from src.backfill import History, Seed, SeedError
from src.collect_edgar import EdgarError
from src.collect_warn import Notice
from src.public_files import BACKFILL
from tests.test_airtable import (
    TOKEN,
    FakeAirtable,
    block_network,  # noqa: F401 - an autouse fixture
    http_error,
    record_id,
)
from tests.fake_claude import FakeClaude

NOW = datetime(2026, 12, 29, 15, tzinfo=UTC)
TODAY = NOW.date()
PAGE_URL = "https://www.reuters.com/acme"
US_PAGE = "<p>Acme Rockets will cut 1,500 jobs worldwide, including 300 in the U.S.</p>"
NOTHING = History(Decimal(0), Decimal(0), 0, Counter(), frozenset())
NEWEST = [week.start.isoformat() for week in backfill.all_weeks()[:5]]


# --- Weeks and limits ---


def test_the_weeks_cover_a_year_without_gaps() -> None:
    weeks = backfill.all_weeks()
    assert len(weeks) == 52
    assert (weeks[0].start, weeks[0].end) == (date(2026, 12, 17), date(2026, 12, 23))
    assert weeks[-1].start == date(2025, 12, 25)
    for newer, older in zip(weeks, weeks[1:], strict=False):
        assert older.end + timedelta(days=1) == newer.start


def test_the_agreed_caps() -> None:
    assert config.BACKFILL_MAX_DOLLARS == 12
    assert config.BACKFILL_MAX_DOLLARS_PER_RUN == Decimal("0.50")
    assert config.BACKFILL_MAX_DOLLARS_PER_MONTH == Decimal("3.50")
    assert not config.BACKFILL_WEEKS_PAUSED
    assert config.AIRTABLE_MAX_REQUESTS_PER_MONTH == 900


def test_the_worst_month_stays_under_the_spending_limit() -> None:
    """62 pipeline runs in 31 days, and the seeds, each at their cap."""
    worst = 62 * config.MATCH_MAX_DOLLARS_PER_RUN + config.BACKFILL_MAX_DOLLARS_PER_MONTH
    assert config.CLAUDE_MAX_DOLLARS_PER_MONTH == 15
    assert worst == Decimal("14.66") < config.CLAUDE_MAX_DOLLARS_PER_MONTH


@pytest.mark.parametrize(
    ("total", "month", "left"),
    [
        ("0", "0", "0.50"),
        ("0.2626", "0.2626", "0.50"),
        ("3.30", "3.30", "0.20"),
        ("3.55", "3.55", "-0.05"),
        ("11.90", "0", "0.10"),
        ("12.05", "0", "-0.05"),
    ],
)
def test_dollars_left(total: str, month: str, left: str) -> None:
    history = History(Decimal(total), Decimal(month), 0, Counter(), frozenset())
    assert backfill.dollars_left(history) == Decimal(left)


def test_scheduled_calls_left() -> None:
    # January 2027 has 31 days and 5 Sundays, like the worst month in docs/SETUP.md.
    assert backfill.scheduled_calls_left(datetime(2027, 1, 1, tzinfo=UTC)) == 854
    # 8 days with one Sunday. The run at 9:45 UTC on December 24 may still be about to start.
    december_24 = datetime(2026, 12, 24, 10, tzinfo=UTC)
    assert backfill.scheduled_calls_left(december_24) == 16 * 7 + 16 * 5 + 22
    late = datetime(2026, 12, 31, 23, tzinfo=UTC)
    assert backfill.scheduled_calls_left(late) == 7  # The last pipeline run, at 22:45 UTC.
    # In summer, New York is 4 hours behind UTC. June 30, 2027 is a Wednesday.
    june_30 = datetime(2027, 6, 30, 4, tzinfo=UTC)
    assert backfill.scheduled_calls_left(june_30) == 2 * 7 + 2 * 5


def test_a_scheduled_run_that_may_be_late_still_counts() -> None:
    due = datetime(2026, 12, 30, 17, 45, tzinfo=UTC)  # The export, at 12:45 PM.
    before = backfill.scheduled_calls_left(due - timedelta(minutes=1))
    assert backfill.scheduled_calls_left(due + timedelta(hours=2)) == before
    assert backfill.scheduled_calls_left(due + timedelta(hours=4)) == before - 5


def test_the_airtable_guard() -> None:
    start = datetime(2027, 1, 1, tzinfo=UTC)
    room = 900 - backfill.scheduled_calls_left(start)
    for used, fits in ((room - 7, True), (room - 6, False)):
        history = History(Decimal(0), Decimal(0), used, Counter(), frozenset())
        assert backfill.fits_airtable(history, start, 7) is fits


def test_room_for_another_week() -> None:
    assert backfill.has_room(Decimal("0.14"), 0)
    assert not backfill.has_room(Decimal("0.13"), 0)
    assert backfill.has_room(Decimal("0.34"), 5)
    assert not backfill.has_room(Decimal("0.33"), 5)
    assert not backfill.has_room(Decimal("9"), 10)


# --- History ---


def write_log(logs: Path, started: datetime, job: str = BACKFILL, **changes: Any) -> None:
    report = run.Report(job, started)
    if job == BACKFILL:
        report.values["mode"] = "weeks"
    text = public_files.format_log(report.to_log() | changes)
    public_files.check_log(text, job)
    (logs / public_files.log_name(job, started)).write_text(text)


def test_history_adds_up_the_logs(tmp_path: Path) -> None:
    weeks = {"weeks_searched": NEWEST[:2], "weeks_done": NEWEST[:1]}
    write_log(tmp_path, NOW - timedelta(hours=1), dollars="0.4000", airtable_calls=4, **weeks)
    write_log(tmp_path, NOW - timedelta(days=40), dollars="0.3000", airtable_calls=5)
    write_log(tmp_path, NOW - timedelta(hours=2), "export", airtable_calls=2)
    write_log(tmp_path, NOW - timedelta(hours=3), "pipeline", airtable_calls=3, dollars="0.2000")
    history = backfill.read_history(tmp_path, NOW)
    assert (history.total_dollars, history.month_dollars) == (Decimal("0.7"), Decimal("0.4"))
    assert history.month_calls == 9
    left = [week.start.isoformat() for week in backfill.weeks_left(history)]
    assert left[0] == NEWEST[1] and len(left) == 51


def test_the_committed_logs_can_be_read() -> None:
    assert backfill.read_history(run.LOGS_PATH, NOW).month_calls >= 4


@pytest.mark.parametrize("text", ["", "[]", "{}", '{"started_at": "2026-12-24T00:00:00Z"}'])
def test_an_unreadable_log_stops_the_run(tmp_path: Path, text: str) -> None:
    (tmp_path / "x.json").write_text(text)
    with pytest.raises(backfill.HistoryError):
        backfill.read_history(tmp_path, NOW)


# --- Seeds ---


def seed_fields(**changes: Any) -> dict[str, Any]:
    fields = {"Company": "Acme Rockets", "Layoff URL": PAGE_URL, "Layoff Announced": "2026-03-02"}
    return {name: value for name, value in (fields | changes).items() if value is not None}


def test_a_valid_seed() -> None:
    fields = seed_fields(Company=" Acme  Rockets ", **{"Employees Cut": 300})
    seed = backfill.parse_seed(fields, TODAY)
    assert seed == Seed("Acme Rockets", PAGE_URL, date(2026, 3, 2), 300)


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"Company": None}, "Company is missing"),
        ({"Company": "x" * 300}, "Company is missing or too long"),
        ({"Company": "(,)"}, "Company has no name"),
        ({"Layoff URL": None}, "Layoff URL is missing"),
        ({"Layoff URL": "http://example.com"}, "Layoff URL is http"),
        ({"Layoff URL": "https://127.0.0.1/"}, "Layoff URL host is not a public"),
        ({"Layoff URL": "https://x.com/acme"}, "Layoff URL is social media"),
        ({"Layoff URL": "https://techcrunch.com/list"}, "Layoff URL: site is not the company"),
        ({"Layoff URL": "https://blog.example.com/a"}, "Layoff URL: site is not the company"),
        ({"Layoff Announced": None}, "Layoff Announced is missing"),
        ({"Layoff Announced": 5}, "Layoff Announced is missing or not a date"),
        ({"Layoff Announced": "2026-12-30"}, "Layoff Announced is in the future"),
        ({"Employees Cut": 0}, "Employees Cut is not"),
        ({"Employees Cut": 1.5}, "Employees Cut is not"),
        ({"Employees Cut": True}, "Employees Cut is not"),
    ],
)
def test_bad_seeds_say_what_is_wrong(changes: dict[str, Any], reason: str) -> None:
    with pytest.raises(SeedError, match=reason) as caught:
        backfill.parse_seed(seed_fields(**changes), TODAY)
    assert public_files.SAFE_TEXT.fullmatch(str(caught.value))


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://www.twc.texas.gov/a.pdf", True),
        ("https://apps.illinoisworknet.com/a", True),
        ("https://www.sec.gov/Archives/a.htm", False),
        ("https://texas.gov.example.com/a", False),
        (PAGE_URL, False),
    ],
)
def test_which_pages_may_be_warn_notices(url: str, expected: bool) -> None:
    assert backfill.is_government(url) is expected


def check(html: str | None, employees: int | None = None, url: str = PAGE_URL) -> Any:
    seed = Seed("Acme Rockets", PAGE_URL, date(2026, 3, 2), employees)
    return backfill.check_seed_page(seed, verify.Page(url, html))


TWO_NUMBERS = "<p>Acme Rockets cut 90 jobs in Ohio and 60 jobs in Iowa.</p>"
WORLD_PAGE = "<p>Acme Rockets will cut 1,500 jobs worldwide, or 5% of its workforce.</p>"


@pytest.mark.parametrize("employees", [None, 1500])
def test_the_figure_is_used_as_the_company_states_it(employees: int | None) -> None:
    found = check(WORLD_PAGE, employees)
    assert (found.employees, found.workforce_fraction) == (1500, 0.05)
    assert (found.source, found.scope) == ("News", "Worldwide")
    assert "1,500 jobs worldwide" in found.text
    text = "\n".join(found.notes)
    assert sites.NEWS_CHECK in text and "The number is taken to be for: Worldwide." in text
    assert "Layoff Announced was typed by hand" in text
    assert "typed by hand" not in "\n".join(check(f"{WORLD_PAGE}<p>March 2, 2026</p>").notes)


def test_a_us_figure_gets_the_us_scope() -> None:
    assert (check(US_PAGE, 300).scope, check(US_PAGE, 1500).scope) == ("US", "Worldwide")


def test_a_percentage_is_enough_for_a_seed() -> None:
    found = check("<p>Acme Rockets will cut 12% of its workforce.</p>")
    assert (found.employees, found.workforce_fraction) == (None, 0.12)


def test_an_upper_limit_must_be_typed_and_is_flagged() -> None:
    page = "<p>Acme Rockets will cut up to 300 jobs.</p>"
    with pytest.raises(SeedError, match="no clear figure"):
        check(page)
    assert "a range or an upper limit" in "\n".join(check(page, 300).notes)


@pytest.mark.parametrize(
    ("html", "employees", "reason"),
    [
        (TWO_NUMBERS, None, "no clear figure on the page"),
        ("<p>Acme Rockets will cut jobs.</p>", None, "no clear figure on the page"),
        (US_PAGE, 400, "Employees Cut is not on the page"),
        ("<p>Acme Rockets has 1,500 employees and will cut jobs.</p>", 1500, "is not on the page"),
        ("<p>Acme Rockets cut 40 jobs in Ohio.</p>", None, "under the size limit"),
        ("<p>Beta Boats cut 300 jobs in Ohio.</p>", None, "company name is not on the page"),
        (None, 300, "page is a PDF"),
    ],
)
def test_pages_that_do_not_support_a_seed(
    html: str | None, employees: int | None, reason: str
) -> None:
    with pytest.raises(SeedError, match=reason) as caught:
        check(html, employees)
    assert public_files.SAFE_TEXT.fullmatch(str(caught.value))


def test_a_redirect_to_another_site_is_refused() -> None:
    with pytest.raises(SeedError, match="different domain"):
        check(US_PAGE, 300, "https://other.example.org/")


# --- Whole runs ---


class World:
    """Fakes for the outside. Each week finds nothing unless found gives it something."""

    def __init__(self, tmp_path: Path) -> None:
        self.logs = tmp_path / "logs"
        self.logs.mkdir()
        self.seen = tmp_path / "seen.csv"
        self.seen.write_text(f"{public_files.SEEN_HEADER}\n")
        self.found: dict[str, Any] = {}
        self.weeks: list[str] = []
        self.claude = FakeClaude([])
        self.pages: dict[str, Any] = {}
        self.published: set[str] = set()
        self.warn = collect_warn.CollectResult()
        self.warn_windows: list[tuple[date, date]] = []
        self.airtable = FakeAirtable()

    def discover(
        self, matcher: Any, end: date, start: date, focus: str, sec: Any, is_paid: bool
    ) -> discover.DiscoveryResult:
        assert (end - start).days == 6
        self.weeks.append(start.isoformat())
        given = self.found.get(start.isoformat(), [])
        if isinstance(given, discover.DiscoveryResult):
            return given
        return discover.DiscoveryResult(found=given, searches=4, dollars=Decimal("0.0490"))

    def collect_warn(self, start: date, end: date) -> collect_warn.CollectResult:
        self.warn_windows.append((start, end))
        return self.warn

    def seen_ids(self) -> set[str]:
        return set(public_files.parse_seen(self.seen.read_text()))

    def rows(self) -> list[dict[str, Any]]:
        return [row["fields"] for row in self.airtable.rows.values()]

    def add_seed(self, **changes: Any) -> dict[str, Any]:
        """Return the row's fields, which change when the code writes a Result."""
        identifier = record_id(100 + len(self.airtable.seeds))
        created = "2026-12-24T00:00:00.000Z"
        row = {"id": identifier, "createdTime": created, "fields": seed_fields(**changes)}
        self.airtable.seeds[identifier] = row
        return row["fields"]

    def go(self, mode: str = "weeks", now: datetime = NOW) -> dict[str, Any]:
        """Run, write the log as run.main does, and return it."""
        report = run.Report(BACKFILL, now)
        run.run_backfill(report, mode, self.logs, self.seen)
        text = public_files.format_log(report.to_log())
        public_files.check_log(text, BACKFILL)
        for name in ("Acme", "Zanzibarium", "example.com", "reuters"):
            assert name not in text
        (self.logs / public_files.log_name(BACKFILL, now)).write_text(text)
        return json.loads(text)


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    world = World(tmp_path)
    for name in (*match.FORBIDDEN_CREDENTIALS, "ANTHROPIC_IDENTITY_TOKEN_FILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("AIRTABLE_TOKEN", TOKEN)
    monkeypatch.setenv("AIRTABLE_BASE_ID", "appFAKEFAKEFAKE00")

    world.claude.install(monkeypatch)
    monkeypatch.setattr(airtable, "read_committed_ids", lambda: world.published)

    class FakePages:
        def get(self, url: str) -> verify.Page:
            page = world.pages.get(url, verify.UnreachableError("HTTP 404"))
            if isinstance(page, Exception):
                raise page
            return verify.Page(url, page)

    monkeypatch.setattr(discover, "discover", world.discover)
    monkeypatch.setattr(verify, "PageClient", FakePages)
    monkeypatch.setattr(collect_warn, "collect", world.collect_warn)

    def client(credentials: Any, cap: int) -> airtable.AirtableClient:
        world.airtable.client._max_requests = cap
        world.airtable.client.request_count = 0
        return world.airtable.client

    monkeypatch.setattr(run, "AirtableClient", client)
    return world


def layoff(company: str, day: str, employees: int = 500) -> discover.Discovery:
    return discover.Discovery(
        company, date.fromisoformat(day), PAGE_URL, "News", employees, None, ()
    )


def test_the_weeks_mode_can_be_paused(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "BACKFILL_WEEKS_PAUSED", True)
    log = world.go()
    assert log["errors"] == ["backfill_refused: the weeks mode is paused"]
    assert world.weeks == world.claude.caps == world.airtable.requests == []


BEFORE = config.BACKFILL_WEEKS_SINCE - timedelta(minutes=1)


def test_weeks_searched_before_the_cutoff_are_searched_again(world: World) -> None:
    """Only their weeks are forgotten. What they cost and the Airtable calls still count."""
    old = {"weeks_searched": NEWEST[:4], "weeks_done": NEWEST[:4], "dollars": "0.2626"}
    write_log(world.logs, BEFORE, **old, airtable_calls=3)
    history = backfill.read_history(world.logs, NOW)
    assert (history.total_dollars, history.month_dollars) == (Decimal("0.2626"),) * 2
    assert history.month_calls == 3
    assert not history.done and not history.tries
    assert len(backfill.weeks_left(history)) == 52
    log = world.go()
    assert log["weeks_searched"] == log["weeks_done"] == NEWEST[:4]
    # From now on they are done.
    after = backfill.read_history(world.logs, NOW + timedelta(hours=1))
    assert backfill.weeks_left(after)[0].start.isoformat() == NEWEST[4]


def test_the_real_logs_before_the_cutoff_leave_every_week_to_search(tmp_path: Path) -> None:
    for started in ("2026-12-23T223722Z", "2026-12-28T182446Z", "2026-12-28T183809Z"):
        name = f"{started}-backfill.json"
        (tmp_path / name).write_bytes((run.LOGS_PATH / name).read_bytes())
    history = backfill.read_history(tmp_path, NOW)
    assert len(backfill.weeks_left(history)) == 52
    assert history.total_dollars == Decimal("0.2626") + Decimal("0.3326") + Decimal("0.2082")


def test_a_past_week_follows_the_current_entry_rule(world: World) -> None:
    """No AI quote means no record. A record needs no people-first statement."""
    world.found[NEWEST[0]] = [layoff("Acme Rockets", NEWEST[0]), layoff("Acme Boats", NEWEST[0])]
    found = world.claude.ai
    world.claude.ai = lambda event: None if event.company == "Acme Boats" else found(event)
    world.claude.statement = lambda event: None
    log = world.go()
    (row,) = world.rows()
    assert (row["Company"], row["Status"]) == ("Acme Rockets", "Pending")
    assert row["AI Link"] and row["AI Quote"] and not row.get("Statement Quote")
    counts = log["counts"]
    assert counts["no_ai_quote"] == counts["verified"] == counts["second_check_confirmed"] == 1
    assert log["weeks_done"] == NEWEST[:4]


def test_weeks_become_pending_records_and_the_next_run_goes_on(world: World) -> None:
    world.found[NEWEST[1]] = [layoff("Acme Rockets", NEWEST[1])]
    log = world.go()
    assert world.weeks == log["weeks_searched"] == log["weeks_done"] == NEWEST[:4]
    assert (log["exit_code"], log["weeks_left"], log["counts"]["created"]) == (0, 48, 1)
    assert log["dollars"] == "0.2260"
    (row,) = world.rows()
    assert (row["Status"], row["Layoff Announced"]) == ("Pending", NEWEST[1])
    assert world.seen_ids() == {row["Candidate ID"]}
    # Each week, and then the statements, get a new sign-in and only what is left to spend.
    caps = [caps["max_dollars"] for caps in world.claude.caps]
    assert caps[:2] == [Decimal("0.50"), Decimal("0.4510")]
    assert world.claude.caps[4] == {"max_dollars": Decimal("0.3040")}
    assert log["airtable_calls"] <= 7
    world.weeks.clear()
    world.go(now=NOW + timedelta(hours=1))
    assert world.weeks[0] == NEWEST[4]


def test_many_leads_stop_the_run_from_searching_more_weeks(world: World) -> None:
    world.found[NEWEST[0]] = [layoff(f"Acme {n}", NEWEST[0]) for n in range(8)]
    log = world.go()
    assert log["weeks_searched"] == log["weeks_done"] == NEWEST[:1]
    # All 8 are handled, not just the 4 of a scheduled run.
    assert log["counts"]["created"] == 8


def test_an_unfinished_week_is_tried_twice(world: World) -> None:
    world.found[NEWEST[0]] = [layoff("Acme One", NEWEST[0]), layoff("Acme Two", NEWEST[0], 400)]
    world.claude.cost = Decimal("0.25")  # Room for one of them.
    first = world.go()
    assert NEWEST[0] in first["weeks_searched"] and NEWEST[0] not in first["weeks_done"]
    assert first["weeks_left"] == 49
    # The second try skips the finished layoff and handles the other one.
    second = world.go(now=NOW + timedelta(hours=1))
    assert world.claude.searched == ["Acme One", "Acme Two"]
    assert second["weeks_done"][0] == NEWEST[0]


def test_a_week_is_given_up_after_two_tries(world: World) -> None:
    bad = discover.DiscoveryResult(warnings=["discovery_invalid_answer"], dollars=Decimal("0.04"))
    world.found[NEWEST[0]] = bad
    assert world.go()["weeks_left"] == 49
    log = world.go(now=NOW + timedelta(hours=1))
    assert "backfill_given_up: 1 weeks were not finished" in log["warnings"]
    assert log["weeks_left"] == 45
    world.weeks.clear()
    world.go(now=NOW + timedelta(hours=2))
    assert NEWEST[0] not in world.weeks


def test_a_failed_search_stops_the_run_and_is_not_a_try(world: World) -> None:
    world.found[NEWEST[0]] = [layoff("Acme Rockets", NEWEST[0])]
    world.found[NEWEST[1]] = discover.DiscoveryResult(failure="APITimeoutError", dollars=Decimal(0))
    log = world.go()
    assert world.weeks == NEWEST[:2]
    assert log["weeks_searched"] == log["weeks_done"] == NEWEST[:1]
    assert (log["exit_code"], log["counts"]["created"]) == (1, 1)


def test_nothing_is_marked_done_when_airtable_fails(world: World) -> None:
    world.found[NEWEST[0]] = [layoff("Acme Rockets", NEWEST[0])]
    world.airtable.faults = [http_error(403)] * 9
    log = world.go()
    assert log["exit_code"] == 1 and NEWEST[0] not in log["weeks_done"]
    assert world.seen_ids() == set()


@pytest.mark.parametrize("mode", backfill.MODES)
@pytest.mark.parametrize(
    ("before", "error"),
    [
        ({"dollars": "3.4500"}, "spending cap"),
        ({"airtable_calls": 890}, "monthly Airtable limit"),
    ],
)
def test_limits_stop_a_run_before_it_does_anything(
    world: World, mode: str, before: dict[str, Any], error: str
) -> None:
    write_log(world.logs, NOW - timedelta(hours=1), **before)
    world.add_seed()
    log = world.go(mode)
    assert log["exit_code"] == 1 and error in log["errors"][0]
    assert world.weeks == world.claude.caps == world.airtable.requests == []


def test_finished_weeks_are_not_an_error(world: World) -> None:
    done = [week.start.isoformat() for week in backfill.all_weeks()]
    write_log(world.logs, NOW - timedelta(hours=1), weeks_searched=done, weeks_done=done)
    log = world.go()
    assert (log["exit_code"], log["weeks_left"]) == (0, 0)
    assert log["warnings"] == ["backfill_finished: no weeks are left"]


def test_a_damaged_log_stops_the_run(world: World) -> None:
    (world.logs / "x.json").write_text("{")
    report = run.Report(BACKFILL, NOW)
    run.run_backfill(report, "weeks", world.logs, world.seen)
    assert report.errors == ["setup_failed: HistoryError"]
    assert world.weeks == []


def test_a_seed_goes_to_review_and_only_its_result_changes(world: World) -> None:
    world.pages[PAGE_URL] = US_PAGE
    row = world.add_seed(**{"Employees Cut": 1500})
    before = dict(row)
    log = world.go("seeds")
    assert row == before | {"Result": "sent to review"}
    (entry,) = world.rows()
    assert (entry["Status"], entry["Employees Cut"]) == ("Pending", 1500)
    assert "Added by hand in the Seeds table" in entry["Reviewer Notes"]
    assert (log["seeds_read"], log["seeds_answered"], log["weeks_searched"]) == (1, 1, [])
    assert world.warn_windows == []
    # It has a Result now, so it isn't read again.
    assert world.go("seeds", NOW + timedelta(hours=1))["seeds_read"] == 0


def test_a_page_without_a_clear_number_goes_nowhere(world: World) -> None:
    world.pages[PAGE_URL] = TWO_NUMBERS
    row = world.add_seed()
    log = world.go("seeds")
    assert row["Result"] == "no clear figure on the page. Fill in Employees Cut"
    assert world.rows() == [] and world.seen_ids() == set() and world.claude.caps == []
    assert (log["exit_code"], log["reasons"]) == (0, {f"seed: {row['Result']}": 1})


def test_a_seed_may_look_again_at_a_layoff_seen_before(world: World) -> None:
    identifier = airtable.candidate_id("Acme Rockets", date(2026, 3, 2))
    before = public_files.format_seen({identifier: "2026-12-01", "a" * 32: "2026-12-02"})
    world.seen.write_text(before)
    world.pages[PAGE_URL] = WORLD_PAGE
    row = world.add_seed()
    world.go("seeds")
    assert row["Result"] == "sent to review" and len(world.rows()) == 1
    # The list only ever grows, so the first date stays.
    assert world.seen.read_text() == before


def test_a_published_layoff_is_not_looked_at_again(world: World) -> None:
    world.published = {airtable.candidate_id("Acme Rockets", date(2026, 3, 2))}
    world.pages[PAGE_URL] = WORLD_PAGE
    row = world.add_seed()
    world.go("seeds")
    assert row["Result"].startswith("already published") and world.claude.searched == []


def test_a_record_that_exists_is_not_changed(world: World) -> None:
    identifier = airtable.candidate_id("Acme Rockets", date(2026, 3, 2))
    record = {"Status": "Rejected", "Candidate ID": identifier}
    world.airtable.add(dict(record))
    world.pages[PAGE_URL] = WORLD_PAGE
    row = world.add_seed()
    world.go("seeds")
    assert row["Result"] == "already has a record in Airtable, which was not changed"
    assert world.rows() == [record]


def warn_notice(company: str = "Acme Rockets, Inc.", employees: int = 120) -> Notice:
    day = date(2026, 3, 5)
    return Notice(
        company, "TX", day, (day,), False, date(2026, 5, 4), employees,
        collect_warn.TX_PAGE, TODAY, "f" * 64,
    )  # fmt: skip


def test_a_warn_notice_is_checked_in_the_states_own_file(world: World) -> None:
    world.warn.notices = [warn_notice("Beta Boats"), warn_notice()]
    row = world.add_seed(**{"Layoff URL": "https://www.twc.texas.gov/notice.pdf"})
    world.go("seeds")
    assert world.warn_windows == [(date(2026, 2, 16), date(2026, 3, 16))]
    assert row["Result"] == "sent to review"
    (entry,) = world.rows()
    assert (entry["Layoff Source"], entry["Employees Cut"]) == ("WARN notice", 120)
    # The dates are the state's, not the ones that were typed.
    assert (entry["Layoff Announced"], entry["Layoff Date"]) == ("2026-03-05", "2026-05-04")
    assert entry["Layoff URL"] == collect_warn.TX_PAGE


FILING_URL = "https://www.sec.gov/Archives/edgar/data/1/000000000126000001/ex99-1.htm"


def fake_forms(monkeypatch: pytest.MonkeyPatch, answer: str | Exception) -> list[str]:
    """Answer every question about a filing's form. Return the list of addresses asked about."""
    asked: list[str] = []

    class FakeSec:
        def form_of(self, url: str) -> str:
            asked.append(url)
            if isinstance(answer, Exception):
                raise answer
            return answer

    monkeypatch.setattr(run, "SecLookup", FakeSec)
    return asked


@pytest.mark.parametrize(
    ("form", "source", "note"),
    [
        ("8-K", "SEC 8-K", None),
        ("8-K/A", "SEC 8-K", None),
        ("6-K", "SEC 6-K", None),
        ("6-K/A", "SEC 6-K", None),
        ("10-Q", "Company statement", "lists this filing as form 10-Q"),
        ("", "SEC 8-K", "form type was not found"),
    ],
)
def test_a_seed_on_sec_gov_gets_its_form(
    form: str, source: str, note: str | None, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = fake_forms(monkeypatch, form)
    world.pages[FILING_URL] = WORLD_PAGE
    row = world.add_seed(**{"Layoff URL": FILING_URL})
    log = world.go("seeds")
    assert (log["exit_code"], row["Result"], asked) == (0, "sent to review", [FILING_URL])
    (entry,) = world.rows()
    assert (entry["Layoff Source"], entry["Layoff URL"]) == (source, FILING_URL)
    notes = entry["Reviewer Notes"]
    assert (note or "Added by hand") in notes
    assert ("form type was not found" in notes) == (form == "")
    assert ("the SEC lists" in notes) == (form == "10-Q")


def test_a_failed_form_lookup_keeps_the_seeds_and_is_not_repeated(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = fake_forms(monkeypatch, EdgarError("x"))
    world.pages[FILING_URL] = WORLD_PAGE + "<p>Beta Boats is a rival.</p>"
    rows = [world.add_seed(Company=n, **{"Layoff URL": FILING_URL}) for n in ("Acme", "Beta Boats")]
    log = world.go("seeds")
    assert log["errors"] == ["sec_lookup_failed: EdgarError"] and len(asked) == 1
    assert [row["Result"] for row in rows] == ["sent to review"] * 2
    assert {entry["Layoff Source"] for entry in world.rows()} == {"SEC 8-K"}


def test_other_seeds_make_no_form_lookup(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    asked = fake_forms(monkeypatch, "8-K")
    world.pages[PAGE_URL] = WORLD_PAGE
    world.add_seed()
    world.go("seeds")
    assert asked == [] and world.rows()[0]["Layoff Source"] == "News"


def test_a_warn_notice_that_is_not_in_the_files(world: World) -> None:
    row = world.add_seed(**{"Layoff URL": "https://www.twc.texas.gov/notice.pdf"})
    world.go("seeds")
    assert row["Result"] == "WARN notice not found; HTTP 404"


def test_other_results(world: World) -> None:
    world.pages[PAGE_URL] = WORLD_PAGE + "<p>Beta Boats is a rival.</p>"
    first = world.add_seed()
    same = world.add_seed(Company="Acme Rockets Inc")
    other = world.add_seed(Company="Beta Boats")
    bad = world.add_seed(Company="Gamma Gears")
    found = world.claude.ai
    world.claude.ai = lambda event: None if event.company == "Beta Boats" else found(event)
    world.go("seeds")
    assert first["Result"] == same["Result"] == "sent to review"
    assert other["Result"] == "no link to AI found"
    assert bad["Result"] == "company name is not on the page"


def test_a_seed_that_was_not_searched_stays_blank(world: World) -> None:
    world.pages[PAGE_URL] = WORLD_PAGE
    row = world.add_seed()
    world.claude.ai = lambda event: match.RequestFailedError("APITimeoutError", False)
    assert world.go("seeds")["exit_code"] == 1
    assert "Result" not in row and world.seen_ids() == set()


def test_ten_seeds_a_run_and_empty_rows_are_skipped(world: World) -> None:
    world.add_seed(Company=None)
    rows = [world.add_seed(Company=f"Acme {n}") for n in range(12)]
    log = world.go("seeds")
    assert (log["seeds_read"], log["seeds_answered"]) == (10, 10)
    assert sum("Result" in row for row in rows) == 10


def test_the_worst_seed_run_fits_its_cap(world: World) -> None:
    """Every request that can be repeated fails once, and the seed still gets its answer."""
    world.pages[PAGE_URL] = WORLD_PAGE
    row = world.add_seed()
    march = airtable.candidate_id("Beta Boats", date(2026, 2, 2))
    other = world.add_seed(Company="Beta Boats")
    world.pages[PAGE_URL] += "<p>Beta Boats is a rival.</p>"
    world.seen.write_text(public_files.format_seen({march: "2026-12-01"}))
    world.airtable.add({"Status": "Pending", "Candidate ID": march, "Layoff Source": "News"})
    failed = http_error(500)
    # The seeds, the pending record, its note, the lookup, the new record, the results.
    world.airtable.faults = [failed, None, failed, None, failed, None, failed, None, None, failed]
    log = world.go("seeds")
    assert log["airtable_calls"] == 11 == config.AIRTABLE_MAX_REQUESTS_SEEDS
    assert row["Result"] == "sent to review"
    assert other["Result"] == "added to a record that already waits for review"


def test_a_missing_seeds_table_is_an_error(world: World) -> None:
    world.airtable.faults = [http_error(404)]
    log = world.go("seeds")
    assert log["errors"] == ["airtable_failed: AirtableError"]


def test_the_command_needs_a_mode(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    called: list[Any] = []
    monkeypatch.setattr(run, "run_backfill", lambda *args: called.append(args[1:]))
    monkeypatch.setattr(run, "finish", lambda *args: 0)
    assert run.main(["backfill", "seeds"], tmp_path) == 0
    assert called == [("seeds", tmp_path)]
    for arguments in (["backfill"], ["backfill", "Acme"]):
        with pytest.raises(SystemExit):
            run.main(arguments, tmp_path)

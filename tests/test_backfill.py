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
    verify,
)
from src.backfill import History, Seed, SeedError
from src.collect_warn import Notice
from src.public_files import BACKFILL
from tests.test_airtable import (
    TOKEN,
    FakeAirtable,
    block_network,  # noqa: F401 - an autouse fixture
    http_error,
    record_id,
)

NOW = datetime(2026, 12, 24, 15, tzinfo=UTC)
TODAY = NOW.date()
QUOTE = "Our people are the heart of Zanzibarium"
PAGE_URL = "https://news.example.com/acme"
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
    assert config.BACKFILL_MAX_DOLLARS == 5
    assert config.BACKFILL_MAX_DOLLARS_PER_RUN == Decimal("0.50")
    assert config.BACKFILL_MAX_DOLLARS_PER_MONTH == Decimal("2.50")
    assert config.BACKFILL_MONTH_DOLLARS == {"2026-12": 5}
    assert config.AIRTABLE_MAX_REQUESTS_PER_MONTH == 900


@pytest.mark.parametrize(
    ("total", "month", "now", "left"),
    [
        ("0", "0", NOW, "0.50"),
        ("4.80", "4.80", NOW, "0.20"),
        ("5.05", "5.05", NOW, "-0.05"),
        ("2.60", "2.60", NOW, "0.50"),
        ("2.60", "2.60", datetime(2027, 1, 9, tzinfo=UTC), "-0.10"),
        ("2.60", "2.40", datetime(2027, 1, 9, tzinfo=UTC), "0.10"),
        ("4.90", "0", datetime(2027, 1, 9, tzinfo=UTC), "0.10"),
        ("0", "2.50", datetime(2027, 12, 9, tzinfo=UTC), "0.00"),
    ],
)
def test_dollars_left(total: str, month: str, now: datetime, left: str) -> None:
    history = History(Decimal(total), Decimal(month), 0, Counter(), frozenset())
    assert backfill.dollars_left(history, now) == Decimal(left)


def test_scheduled_calls_left() -> None:
    # January 2027 has 31 days and 5 Sundays, like the worst month in docs/SETUP.md.
    assert backfill.scheduled_calls_left(datetime(2027, 1, 1, tzinfo=UTC)) == 885
    # 8 days with one Sunday. The last run, on December 31 at 7:17 PM in New York, is in January
    # in UTC, so it isn't counted.
    december_24 = datetime(2026, 12, 24, 10, tzinfo=UTC)
    assert backfill.scheduled_calls_left(december_24) == 15 * 7 + 8 * 11 + 22
    late = datetime(2026, 12, 31, 23, tzinfo=UTC)
    assert backfill.scheduled_calls_left(late) == 0


def test_a_scheduled_run_that_may_be_late_still_counts() -> None:
    due = datetime(2026, 12, 30, 17, 23, tzinfo=UTC)  # The export, at 12:23 PM.
    before = backfill.scheduled_calls_left(due - timedelta(minutes=1))
    assert backfill.scheduled_calls_left(due + timedelta(hours=2)) == before
    assert backfill.scheduled_calls_left(due + timedelta(hours=4)) == before - 11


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
    fields = seed_fields(Company=" Acme  Rockets ", **{"US Employees Cut": 300})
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
        ({"Layoff Announced": None}, "Layoff Announced is missing"),
        ({"Layoff Announced": 5}, "Layoff Announced is missing or not a date"),
        ({"Layoff Announced": "2026-12-25"}, "Layoff Announced is in the future"),
        ({"US Employees Cut": 0}, "US Employees Cut is not"),
        ({"US Employees Cut": 1.5}, "US Employees Cut is not"),
        ({"US Employees Cut": True}, "US Employees Cut is not"),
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


def test_the_us_figure_is_used_and_flagged() -> None:
    for employees in (None, 300):
        found = check(US_PAGE, employees)
        assert (found.employees, found.source) == (300, "News")
        text = "\n".join(found.notes)
        assert discover.NEWS_CHECK in text and "including 300 in the U.S." in text
        assert "Layoff Announced was typed by hand" in text
    assert "typed by hand" not in "\n".join(check(f"{US_PAGE}<p>March 2, 2026</p>").notes)


@pytest.mark.parametrize(
    ("html", "employees", "reason"),
    [
        ("<p>Acme Rockets will cut 1,500 jobs worldwide.</p>", None, "no US figure"),
        ("<p>Acme Rockets will cut 1,500 jobs worldwide.</p>", 1500, "no US figure"),
        (US_PAGE, 1500, "no US figure"),
        ("<p>Acme Rockets will cut jobs.</p>", None, "no US figure"),
        (US_PAGE, 400, "US Employees Cut is not on the page"),
        ("<p>Acme Rockets cut 90 jobs in Ohio and 60 jobs in Iowa.</p>", None, "is not clear"),
        ("<p>Acme Rockets will cut up to 300 jobs in Ohio.</p>", None, "is not clear"),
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
        self.caps: list[dict[str, Any]] = []
        self.searched: list[str] = []
        self.pages: dict[str, Any] = {}
        self.warn = collect_warn.CollectResult()
        self.warn_windows: list[tuple[date, date]] = []
        self.answer: Any = lambda events: match.MatchResult(
            statements=[self.statement(event) for event in events], dollars=Decimal("0.0300")
        )
        self.airtable = FakeAirtable()

    @staticmethod
    def statement(event: match.LayoffEvent) -> match.Statement:
        day = event.layoff_announced - timedelta(days=60)
        return match.Statement(event, QUOTE, "https://www.example.com/s", day, "Jo, CEO", 0.8)

    def discover(self, matcher: Any, end: date, start: date) -> discover.DiscoveryResult:
        assert (end - start).days == 6
        self.weeks.append(start.isoformat())
        given = self.found.get(start.isoformat(), [])
        if isinstance(given, discover.DiscoveryResult):
            return given
        return discover.DiscoveryResult(found=given, searches=4, dollars=Decimal("0.0490"))

    def find(self, events: Any) -> match.MatchResult:
        found = list(events)
        self.searched += [event.company for event in found]
        return self.answer(found)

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
        for name in ("Acme", "Zanzibarium", "example.com"):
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

    class FakeMatcher:
        def __init__(self, **caps: Any) -> None:
            world.caps.append(caps)

        match = staticmethod(world.find)

    class FakePages:
        def get(self, url: str) -> verify.Page:
            page = world.pages.get(url, verify.UnreachableError("HTTP 404"))
            if isinstance(page, Exception):
                raise page
            return verify.Page(url, page)

    monkeypatch.setattr(match, "Matcher", FakeMatcher)
    monkeypatch.setattr(discover, "discover", world.discover)
    monkeypatch.setattr(verify, "PageClient", FakePages)
    monkeypatch.setattr(
        verify,
        "verify",
        lambda item: verify.Verification(item, verify.Status.VERIFIED, "", item.url, NOW, True),
    )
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
    assert [caps["max_dollars"] for caps in world.caps[:2]] == [Decimal("0.50"), Decimal("0.4510")]
    assert world.caps[4] == {"max_dollars": Decimal("0.3040"), "max_companies": 10}
    assert log["airtable_calls"] <= 7
    world.weeks.clear()
    world.go(now=NOW + timedelta(hours=1))
    assert world.weeks[0] == NEWEST[4]


def test_many_leads_stop_the_run_from_searching_more_weeks(world: World) -> None:
    world.found[NEWEST[0]] = [layoff(f"Acme {n}", NEWEST[0]) for n in range(8)]
    log = world.go()
    assert log["weeks_searched"] == log["weeks_done"] == NEWEST[:1]
    # All 8 are created, not just the 5 of a scheduled run.
    assert log["counts"]["created"] == 8


def test_an_unfinished_week_is_tried_twice(world: World) -> None:
    world.found[NEWEST[0]] = [layoff("Acme One", NEWEST[0]), layoff("Acme Two", NEWEST[0], 400)]
    world.answer = lambda events: match.MatchResult(
        statements=[world.statement(events[0])],
        not_searched=[match.Problem(event, "cap") for event in events[1:]],
        dollars=Decimal("0.0300"),
    )
    first = world.go()
    assert NEWEST[0] in first["weeks_searched"] and NEWEST[0] not in first["weeks_done"]
    assert first["weeks_left"] == 49
    # The second try skips the finished layoff and handles the other one.
    second = world.go(now=NOW + timedelta(hours=1))
    assert world.searched == ["Acme One", "Acme Two", "Acme Two"]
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
        ({"dollars": "4.9500"}, "spending cap"),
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
    assert world.weeks == world.caps == world.airtable.requests == []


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
    row = world.add_seed()
    before = dict(row)
    log = world.go("seeds")
    assert row == before | {"Result": "sent to review"}
    (entry,) = world.rows()
    assert (entry["Status"], entry["Employees Cut"]) == ("Pending", 300)
    assert "Added by hand in the Seeds table" in entry["Reviewer Notes"]
    assert (log["seeds_read"], log["seeds_answered"], log["weeks_searched"]) == (1, 1, [])
    assert world.warn_windows == []
    # It has a Result now, so it isn't read again.
    assert world.go("seeds", NOW + timedelta(hours=1))["seeds_read"] == 0


def test_a_worldwide_number_goes_nowhere(world: World) -> None:
    world.pages[PAGE_URL] = "<p>Acme Rockets will cut 1,500 jobs worldwide.</p>"
    row = world.add_seed(**{"US Employees Cut": 1500})
    log = world.go("seeds")
    assert row["Result"] == "no US figure"
    assert world.rows() == [] and world.seen_ids() == set() and world.caps == []
    assert (log["exit_code"], log["reasons"]) == (0, {"seed: no US figure": 1})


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


def test_a_warn_notice_that_is_not_in_the_files(world: World) -> None:
    row = world.add_seed(**{"Layoff URL": "https://www.twc.texas.gov/notice.pdf"})
    world.go("seeds")
    assert row["Result"] == "WARN notice not found; HTTP 404"


def test_other_results(world: World) -> None:
    world.pages[PAGE_URL] = US_PAGE + US_PAGE.replace("Acme Rockets", "Beta Boats")
    first = world.add_seed()
    same = world.add_seed(Company="Acme Rockets Inc")
    other = world.add_seed(Company="Beta Boats")
    bad = world.add_seed(Company="Gamma Gears")
    known = world.add_seed(Company="Beta Boats", **{"Layoff Announced": "2026-07-02"})
    world.seen.write_text(
        public_files.format_seen(
            {airtable.candidate_id("Beta Boats", date(2026, 7, 2)): "2026-12-01"}
        )
    )
    world.answer = lambda events: match.MatchResult(
        statements=[world.statement(events[0])], not_found=events[1:], dollars=Decimal("0.05")
    )
    world.go("seeds")
    results = [row["Result"] for row in (first, same, other, bad, known)]
    assert sorted(results[:1] + results[2:3]) == [
        "no human-first statement found",
        "sent to review",
    ]
    assert results[0] == results[1]
    assert results[3] == "company name is not on the page"
    assert results[4].startswith("already looked at")


def test_a_seed_that_was_not_searched_stays_blank(world: World) -> None:
    world.pages[PAGE_URL] = US_PAGE
    row = world.add_seed()
    world.answer = lambda events: match.MatchResult(
        failures=[match.Problem(events[0], "APITimeoutError")]
    )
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
    world.pages[PAGE_URL] = US_PAGE
    row = world.add_seed()
    march = airtable.candidate_id("Beta Boats", date(2026, 2, 2))
    other = world.add_seed(Company="Beta Boats")
    world.pages[PAGE_URL] += US_PAGE.replace("Acme Rockets", "Beta Boats")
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

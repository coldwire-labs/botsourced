"""Rules for the one-time backfill: which weeks are left, what may be spent, and hand-made seeds.

src/run.py runs the job. It has two modes: "weeks" searches one past week at a time for layoffs,
and "seeds" reads layoffs that a maintainer listed in Airtable's Seeds table.

The run logs are the memory. Each backfill log lists the weeks it searched and what it spent, so
the next run can go on from there. Nothing here names a company.
"""

import json
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from src import config, discover, verify
from src.collect_edgar import clean_line
from src.common import name_words, on_domain, parse_url
from src.headcount import find_number, find_us_numbers
from src.match import MAX_NAME_LENGTH, check_text
from src.public_files import BACKFILL, CLEANUP, EXPORT, PIPELINE

WEEKS = "weeks"
SEEDS = "seeds"
MODES = (WEEKS, SEEDS)

NEW_YORK = ZoneInfo("America/New_York")
# The schedules in .github/workflows, as (job, hour, minute, weekday). A test compares them.
SCHEDULE: tuple[tuple[str, int, int, int | None], ...] = (
    (PIPELINE, 7, 17, None),
    (PIPELINE, 19, 17, None),
    (EXPORT, 12, 23, None),
    (CLEANUP, 14, 37, 6),  # Sunday, as Python counts.
)
CAPS = {
    PIPELINE: config.AIRTABLE_MAX_REQUESTS_PIPELINE,
    EXPORT: config.AIRTABLE_MAX_REQUESTS_EXPORT,
    CLEANUP: config.AIRTABLE_MAX_REQUESTS_CLEANUP,
}
# GitHub can start a scheduled run late, or make it wait for this one.
LATE = timedelta(hours=3)

# What the Seeds table can say in Result, besides a page problem.
NO_US_FIGURE = "no US figure"
SENT = "sent to review"


class HistoryError(Exception):
    """A run log can't be read, so past spending is unknown. The message is safe to log."""


class SeedError(Exception):
    """A seed can't be used. The message is a fixed text, safe for the log and for Result."""


@dataclass(frozen=True)
class Week:
    start: date
    end: date


@dataclass(frozen=True)
class History:
    """What earlier runs did, from their logs."""

    total_dollars: Decimal
    month_dollars: Decimal
    # Airtable calls this month, by every job.
    month_calls: int
    # How often each week was searched, by its first day.
    tries: Counter[date]
    done: frozenset[date]


@dataclass(frozen=True)
class Seed:
    """A layoff that a maintainer added by hand, in the right format."""

    company: str
    url: str
    announced_on: date
    us_employees: int | None


# --- History and limits ---


def read_history(logs: Path, now: datetime) -> History:
    """Read every run log. Months are in UTC, as for Airtable's own limit."""
    total = month = Decimal(0)
    calls = 0
    tries: Counter[date] = Counter()
    done: set[date] = set()
    for path in sorted(logs.glob("*.json")):
        try:
            log = json.loads(path.read_bytes())
            started = datetime.strptime(log["started_at"], "%Y-%m-%dT%H:%M:%SZ")
            is_this_month = (started.year, started.month) == (now.year, now.month)
            if type(log["airtable_calls"]) is not int:
                raise TypeError
            calls += log["airtable_calls"] if is_this_month else 0
            if log["job"] != BACKFILL:
                continue
            dollars = Decimal(log["dollars"])
            total += dollars
            month += dollars if is_this_month else 0
            tries.update(map(date.fromisoformat, log["weeks_searched"]))
            done.update(map(date.fromisoformat, log["weeks_done"]))
        except (OSError, ValueError, KeyError, TypeError, ArithmeticError) as error:
            raise HistoryError(f"a run log can't be read: {type(error).__name__}") from None
    return History(total, month, calls, tries, frozenset(done))


def dollars_left(history: History, now: datetime) -> Decimal:
    """Return what this run may spend, under the caps for a run, a month and the whole backfill."""
    month_cap = config.BACKFILL_MONTH_DOLLARS.get(
        f"{now:%Y-%m}", config.BACKFILL_MAX_DOLLARS_PER_MONTH
    )
    return min(
        config.BACKFILL_MAX_DOLLARS_PER_RUN,
        month_cap - history.month_dollars,
        config.BACKFILL_MAX_DOLLARS - history.total_dollars,
    )


def scheduled_calls_left(now: datetime) -> int:
    """Return the most Airtable calls that this month's remaining scheduled runs can make."""
    calls = 0
    day = now.astimezone(NEW_YORK).date() - timedelta(days=1)
    while day <= now.date() + timedelta(days=31):
        for job, hour, minute, weekday in SCHEDULE:
            local = datetime(day.year, day.month, day.day, hour, minute, tzinfo=NEW_YORK)
            due = local.astimezone(UTC)
            is_this_month = (due.year, due.month) == (now.year, now.month)
            if is_this_month and due > now - LATE and weekday in (None, day.weekday()):
                calls += CAPS[job]
        day += timedelta(days=1)
    return calls


def fits_airtable(history: History, now: datetime, cap: int) -> bool:
    """Tell whether this run fits the month's calls, even if every later run reaches its cap."""
    worst = history.month_calls + scheduled_calls_left(now) + cap
    return worst <= config.AIRTABLE_MAX_REQUESTS_PER_MONTH


# --- Weeks ---


def all_weeks() -> list[Week]:
    """Return every week of the backfill, newest first. They must never move between runs."""
    last = config.BACKFILL_LAST_DAY
    ends = [last - timedelta(weeks=number) for number in range(config.BACKFILL_WEEKS)]
    return [Week(end - timedelta(days=6), end) for end in ends]


def weeks_left(history: History) -> list[Week]:
    """Return the weeks to search: not finished, and not tried too often."""
    return [
        week
        for week in all_weeks()
        if week.start not in history.done
        and history.tries[week.start] < config.BACKFILL_MAX_TRIES_PER_WEEK
    ]


def has_room(left: Decimal, leads: int) -> bool:
    """Tell whether to search another week. The leads found so far must be affordable first."""
    kept = leads * config.BACKFILL_DOLLARS_PER_LEAD
    # One reserve for the discovery search, and one for a company it finds.
    needed = 2 * config.MATCH_RESERVE_DOLLARS
    return leads < config.BACKFILL_MAX_COMPANIES_PER_RUN and left - kept >= needed


# --- Seeds ---


def parse_seed(fields: dict[str, Any], today: date) -> Seed:
    """Check what a person typed."""
    company = clean_line(str(fields.get(config.FIELD_COMPANY) or ""))
    try:
        check_text(company, "company", MAX_NAME_LENGTH)
    except ValueError:
        raise SeedError("Company is missing or too long") from None
    if not name_words(company):
        raise SeedError("Company has no name")
    try:
        url, host = parse_url(fields.get(config.FIELD_LAYOFF_URL))
    except ValueError as error:
        raise SeedError(f"Layoff {error}") from None
    if on_domain(host, config.MATCH_BLOCKED_DOMAINS):
        raise SeedError("Layoff URL is social media")
    try:
        day = date.fromisoformat(fields.get(config.FIELD_LAYOFF_ANNOUNCED) or "")
    except (TypeError, ValueError):
        raise SeedError("Layoff Announced is missing or not a date") from None
    if day > today:
        raise SeedError("Layoff Announced is in the future")
    employees = fields.get(config.FIELD_US_EMPLOYEES)
    if employees is not None and (
        type(employees) is not int or not 1 <= employees <= discover.MAX_EMPLOYEES
    ):
        raise SeedError("US Employees Cut is not a realistic whole number")
    return Seed(company, url, day, employees)


def is_government(url: str) -> bool:
    """Tell whether a page may be a state's WARN notice."""
    host = urlsplit(url).hostname or ""
    if on_domain(host, config.COMPANY_STATEMENT_DOMAINS):  # sec.gov has companies' own filings.
        return False
    return host.endswith(".gov") or on_domain(host, config.WARN_OTHER_DOMAINS)


def check_seed_page(seed: Seed, page: verify.Page) -> discover.Discovery:
    """Return the layoff if the page has the company's name and a US number of job cuts."""
    if not verify.same_domain(parse_url(seed.url)[1], parse_url(page.url)[1]):
        raise SeedError("page redirected to a different domain")
    if page.html is None:
        raise SeedError("page is a PDF, so nothing in it was checked")
    body, title = verify.read_text(page.html)
    text = f"{title}\n{body}"
    if not verify.has_company(seed.company, text):
        raise SeedError("company name is not on the page")
    found = find_us_numbers(text)
    if seed.us_employees is not None:
        if seed.us_employees not in found:
            on_page = find_number(text, seed.us_employees, False)
            raise SeedError(NO_US_FIGURE if on_page else "US Employees Cut is not on the page")
        employees = seed.us_employees
    elif not found:
        raise SeedError(NO_US_FIGURE)
    else:
        exact = [number for number, (_, is_exact) in found.items() if is_exact]
        if len(found) != 1 or len(exact) != 1:
            raise SeedError("the US figure is not clear. Fill in US Employees Cut")
        employees = exact[0]
    if employees < config.MIN_EMPLOYEES:
        raise SeedError("the US figure is under the size limit")
    sentence, is_exact = found[employees]
    source = discover.source_of(seed.url, seed.company)
    notes = [discover.NEWS_CHECK] if source == discover.NEWS else []
    if on_domain(parse_url(seed.url)[1], config.COMPANY_STATEMENT_DOMAINS):
        notes.append("CHECK: confirm the company itself issued this release or filing.")
    notes.append("CHECK: Layoff Date is the date of the announcement, not the day jobs end.")
    if not verify.has_date(seed.announced_on, text, page.html):
        notes.append("CHECK: Layoff Announced was typed by hand. It was not found on the page.")
    if not is_exact:
        notes.append("CHECK: the page gives a range or an upper limit, not an exact number.")
    notes += ["CHECK: confirm that Employees Cut is the US figure. The page says:", f'"{sentence}"']
    return discover.Discovery(
        seed.company, seed.announced_on, seed.url, source, employees, None, tuple(notes)
    )


def near(day: date, days: Iterable[date]) -> bool:
    """Tell whether a WARN notice's date fits the one that a person typed."""
    return any(abs((day - other).days) <= config.SEED_WARN_DAYS for other in days)

"""Pipeline entry point: collect, discover, dedup, find and check quotes, submit for review.

    python -m src.run pipeline [--dry-run]
    python -m src.run export
    python -m src.run cleanup
    python -m src.run backfill weeks|seeds
    python -m src.run discovery-test --plan ai_and_tech 2026-12-01 2026-12-03

The repo is public, and so are its run logs and the output of its GitHub Actions. Both get
totals and fixed reasons only, never the name or text of an unpublished candidate. Those are
printed only when this runs outside GitHub Actions.

Exits with 1 if something needs fixing, so that GitHub emails the maintainers.
"""

import argparse
import json
import os
import re
import sys
import traceback
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from src import (
    airtable,
    backfill,
    collect_edgar,
    collect_warn,
    config,
    discover,
    evidence,
    export,
    limits,
    match,
    names,
    public_files,
    second_check,
    sites,
    verify,
)
from src.airtable import (
    AirtableClient,
    AirtableError,
    Candidate,
    Entry,
    InvalidRecordError,
    SourcedQuote,
)
from src.collect_edgar import Filing
from src.collect_warn import SOURCE_NOTES, Notice, is_known_block
from src.common import name_words
from src.headcount import choose_scope, read_headcount
from src.public_files import (
    BACKFILL,
    CLEANUP,
    DISCOVERY_TEST,
    EXPORT,
    PIPELINE,
    SEARCH_JOBS,
)
from src.sec_lookup import SecLookup

SEEN_PATH = airtable.REPO / config.SEEN_CSV
LOGS_PATH = airtable.REPO / config.RUN_LOGS
WARN_NOTICE = "WARN notice"
# Starts the error for a lead that the SEC's files could not confirm, because reading them failed.
SEC_LOOKUP_FAILED = "sec_lookup_failed"
# The company that the discovery test looks for in Claude's answer. It must never be printed.
TEST_COMPANY = "DISCOVERY_TEST_COMPANY"
MAX_NOTICES_LISTED = 20
# How much text a second source may add to a record that waits for review.
MAX_ADDED_NOTES = 1_500
FAILURE = re.compile(r"([A-Za-z]+)(?: \(HTTP ([0-9]{3})\))?(?=:|$)")


@dataclass
class Lead:
    """One company's layoff, from an official source or an announcement."""

    company: str
    layoff_announced: date
    layoff_date: date
    layoff_url: str
    layoff_source: str
    employees: int | None
    workforce_fraction: float | None = None
    # One of config.SIZE_LIMITS for each number, or empty.
    employees_limit: str = ""
    workforce_limit: str = ""
    scope: str = config.SCOPE_US
    is_filing_date: bool = False
    # The URL and text of each page of the announcement that code has read.
    pages: list[evidence.PageText] = field(default_factory=list, repr=False)
    # Lines for the reviewer.
    notes: list[str] = field(default_factory=list)
    # Found by the discovery search, on its own or as well as in an official source.
    is_announced: bool = False
    # Another source for the same layoff is big enough.
    other_in_scope: bool = False
    # Candidate IDs that are finished when this lead is: those of the other months of a group of
    # WARN notices, and of other sources that were folded into this lead.
    other_ids: list[str] = field(default_factory=list)
    # A day in each other month of a group of WARN notices.
    other_days: list[date] = field(default_factory=list)
    # The employees in the WARN notices of every state. Only for the 250 rule.
    notice_total: int = 0

    @property
    def candidate_id(self) -> str:
        return airtable.candidate_id(self.company, self.layoff_date)

    @property
    def event(self) -> match.LayoffEvent:
        return match.LayoffEvent(
            self.company, self.layoff_announced, self.layoff_date, self.is_filing_date
        )

    @property
    def is_from_discovery(self) -> bool:
        return self.layoff_source in (sites.COMPANY_STATEMENT, sites.NEWS)

    @property
    def is_only_a_notice(self) -> bool:
        """Tell whether a WARN notice is all there is. Notices don't give a reason."""
        return self.layoff_source == WARN_NOTICE and not self.is_announced

    @property
    def source_count(self) -> str:
        """Return the name of the count, in the run log, of searches for this kind of source."""
        if self.is_from_discovery:
            return "searched_discovery"
        return "searched_warn" if self.layoff_source == WARN_NOTICE else "searched_sec"

    @property
    def is_in_scope(self) -> bool:
        return (
            self.other_in_scope
            or (self.employees or 0) >= config.MIN_EMPLOYEES
            or (self.workforce_fraction or 0) >= config.MIN_WORKFORCE_FRACTION
        )


class Report:
    """What a run did. Everything in it is public, except what detail() prints."""

    def __init__(self, job: str, now: datetime) -> None:
        self.started = now
        self.is_private = "GITHUB_ACTIONS" not in os.environ and "CI" not in os.environ
        self.errors: list[str] = []
        self.warnings: list[str] = []
        self.counts: Counter[str] = Counter()
        self.reasons: Counter[str] = Counter()
        self.values: dict[str, Any] = {name: 0 for name in public_files.JOB_KEYS[job]}
        self.job = job
        if job == DISCOVERY_TEST:
            texts = ("plan", "window_start", "window_end", "control", "control_reason")
            self.values |= dict.fromkeys(texts, "")
        if job in SEARCH_JOBS:
            self.values["dollars"] = f"{Decimal(0):.4f}"
        if job == PIPELINE:
            self.values["edgar_days_done"] = []
        elif job == BACKFILL:
            self.values |= {"weeks_searched": [], "weeks_done": []}
        elif job == EXPORT:
            self.values |= {"added": [], "withdrawn": [], "rejections": []}

    def error(self, what: str, error: BaseException | None = None) -> None:
        """Record an error by its type. Its message can hold a name or URL, so it is private."""
        self.errors.append(f"{what}: {type(error).__name__}" if error else what)
        if error:
            self.detail(f"{what}: {error}")

    def detail(self, text: str) -> None:
        if self.is_private:
            print(collect_edgar.clean_line(text))

    def to_log(self) -> dict[str, Any]:
        log = {
            "job": self.job,
            "started_at": f"{self.started:%Y-%m-%dT%H:%M:%SZ}",
            "finished_at": f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}",
            "exit_code": 1 if self.errors else 0,
            "errors": self.errors,
            "warnings": self.warnings,
        } | self.values
        if self.job in SEARCH_JOBS:
            log["counts"] = {
                name: self.counts[name] for name in public_files.count_names(self.job)
            }
            log["reasons"] = dict(sorted(self.reasons.items()))
        return log


# --- Layoffs ---


def warn_leads(
    notices: Iterable[Notice], seen: Collection[str] = (), by_month: bool = False
) -> list[Lead]:
    """Combine each company's notices into one layoff.

    A month that was already handled stays on its own, so that it can't hide a later layoff.
    With by_month, as for a seed, every month does.

    The headcount is the total from one state's page, so that it matches the page linked. If
    several states have notices, that is the one with the most employees.
    """
    groups: defaultdict[Any, defaultdict[str, list[Notice]]]
    groups = defaultdict(lambda: defaultdict(list))
    for notice in notices:
        words, day = name_words(notice.company), notice.layoff_date
        is_alone = by_month or (words and airtable.candidate_id(notice.company, day) in seen)
        pages = groups[words, (day.year, day.month) if is_alone else None]
        pages[notice.source_url].append(notice)
    return [_warn_lead(list(pages.values())) for pages in groups.values()]


def _warn_lead(pages: list[list[Notice]]) -> Lead:
    pages.sort(key=lambda page: (-_total(page), page[0].source_url))
    chosen, *others = pages
    chosen.sort(key=lambda notice: (notice.layoff_date, -notice.employees))
    first = chosen[0]
    notes = [
        f"Layoff source verified by provenance: {first.state} WARN file, from the official "
        f"page {first.source_url}, fetched {first.fetched_on}, SHA-256 {first.file_sha256}."
    ]
    if first.state in SOURCE_NOTES:
        notes.append(SOURCE_NOTES[first.state])
    if len(chosen) > 1:
        notes.append(
            f"CHECK: Employees Cut adds up {len(chosen)} notices from this state, and Layoff "
            "Announced and Layoff Date are the earliest. Make sure none of them replaces another."
        )
    # The earliest day in each month, over all states.
    days = {
        (day.year, day.month): day
        for day in sorted((n.layoff_date for page in pages for n in page), reverse=True)
    }
    if len(days) > 1:
        months = ", ".join(f"{day:%Y-%m}" for day in sorted(days.values()))
        notes.append(f"CHECK: these notices have layoff dates in {months}. Is it one layoff?")
    other_days = sorted(
        day
        for month, day in days.items()
        if month != (first.layoff_date.year, first.layoff_date.month)
    )
    # Prefer the notice itself to a page that lists many. The page is in the first note.
    pdf_url = next((notice.pdf_url for notice in chosen if notice.pdf_url), "")
    if pdf_url and len(chosen) > 1:
        notes.append("CHECK: Layoff URL is one of these notices, so it doesn't show the total.")
    notes += [_describe_notice(notice) for notice in chosen[:MAX_NOTICES_LISTED]]
    if (left := len(chosen) - MAX_NOTICES_LISTED) > 0:
        notes.append(f"- and {left} more notices")
    for page in others:
        notes.append(
            f"CHECK: {page[0].state} also has notices for {_total(page)} employees, "
            f"which are not in Employees Cut: {page[0].source_url}"
        )
    return Lead(
        company=first.company,
        layoff_announced=min(notice.notice_date for notice in chosen),
        layoff_date=first.layoff_date,
        layoff_url=pdf_url or first.source_url,
        layoff_source=WARN_NOTICE,
        employees=_total(chosen),
        notes=notes,
        # A name without words has no ID, and merge_leads() drops it.
        other_ids=[
            airtable.candidate_id(first.company, day)
            for day in other_days
            if name_words(first.company)
        ],
        other_days=other_days,
        notice_total=sum(map(_total, pages)),
    )


def _total(notices: Iterable[Notice]) -> int:
    return sum(notice.employees for notice in notices)


def _describe_notice(notice: Notice) -> str:
    # Washington gives only the day it received a notice.
    dated = "received" if notice.state == "WA" else "dated"
    text = (
        f"- Notice {dated} {notice.notice_date}: {notice.employees} employees, "
        f"layoff date {notice.layoff_date}"
    )
    if notice.details:
        text += f"; {notice.details}"
    if notice.pdf_url:
        text += f"; PDF: {notice.pdf_url}"
    if notice.multiple_notice_dates:
        text += ". CHECK: the state lists several notice dates for this layoff"
    return text


def edgar_leads(filings: Iterable[Filing], report: Report) -> list[Lead]:
    """Return a layoff for each filing that gives one clear size."""
    leads: list[Lead] = []
    for filing in filings:
        size = read_headcount(filing.excerpt)
        company, name_note = names.plain_name(filing.company, (text for _, text in filing.pages))
        if not size:
            report.counts["edgar_no_clear_headcount"] += 1
            report.detail(f"no clear headcount: {filing.company} {filing.url}")
            continue
        scope = choose_scope(filing.excerpt, size.sentences, size.employees)
        notes = [
            f"Layoff source verified by provenance: SEC {filing.form}, accession "
            f"{filing.accession}, filed {filing.filing_date}, fetched from sec.gov.",
            "CHECK: Layoff Date is the filing date, not the layoff date.",
            *name_note,
            *discover.scope_notes(scope),
            "CHECK: the headcount or % of workforce was read by fixed rules from this text:",
            *(f'"{sentence}"' for sentence in size.sentences),
        ]
        leads.append(
            Lead(
                company=company,
                layoff_announced=filing.filing_date,
                layoff_date=filing.filing_date,
                layoff_url=filing.url,
                layoff_source=f"SEC {filing.form}",
                employees=size.employees,
                workforce_fraction=size.workforce_fraction,
                employees_limit=size.employees_limit,
                workforce_limit=size.workforce_limit,
                scope=scope,
                pages=list(filing.pages),
                is_filing_date=True,
                notes=notes,
            )
        )
    return leads


def also_reported(source: str) -> str:
    """Return the start of the note that names a second source for a layoff."""
    return f"CHECK: probably the same layoff, also reported here: {source}, dated"


def second_source(lead: Lead) -> str:
    size = _limited(f"{lead.employees} employees", lead.employees_limit)
    if not lead.employees:
        size = "no headcount"
    if lead.workforce_fraction:
        share = f"{lead.workforce_fraction:.1%} of the workforce"
        size += f", {_limited(share, lead.workforce_limit)}"
    dates = f"{lead.layoff_announced}"
    if lead.layoff_date != lead.layoff_announced:
        dates += f", layoff date {lead.layoff_date}"
    return f"{also_reported(lead.layoff_source)} {dates}, {size}: {lead.layoff_url}"


def is_same_filing(main: Lead, other: Lead) -> bool:
    """Tell whether both leads come from one SEC filing, perhaps from different documents in it."""
    folders = {lead.layoff_url.rpartition("/")[0] for lead in (main, other)}
    return main.is_filing_date and other.is_filing_date and len(folders) == 1


def add_second_source(main: Lead, other: Lead) -> None:
    """Note another source for a lead, which keeps its own dates and headcount."""
    main.notes += [note for note in other.notes if note.startswith(discover.LEAD_NOTE)]
    main.other_in_scope |= other.is_in_scope
    if is_same_filing(main, other):
        return
    note = second_source(other)
    if other.layoff_announced < main.layoff_announced:
        note += " CHECK: this is earlier than Layoff Announced. The statement must be older still."
    main.notes.append(note)
    main.pages += other.pages


def merge_leads(leads: Iterable[Lead], report: Report) -> dict[str, Lead]:
    """Return one lead for each layoff, by Candidate ID. The first wins, and mentions the others.

    A group of WARN notices can have several IDs. Sharing one of them is enough.
    """
    merged: dict[str, Lead] = {}
    owners: dict[str, Lead] = {}
    for lead in leads:
        try:
            ids = [lead.candidate_id, *lead.other_ids]
        except InvalidRecordError:
            report.counts["unusable_company_names"] += 1
            continue
        first = next((owners[i] for i in ids if i in owners), None)
        if first is None:
            merged[lead.candidate_id] = first = lead
        else:
            add_second_source(first, lead)
            first.other_ids += [i for i in ids if i not in owners]
            first.other_days += [lead.layoff_date, *lead.other_days]
        for identifier in ids:
            owners.setdefault(identifier, first)
    return merged


def nearby_ids(lead: Lead) -> list[tuple[date, str]]:
    """Return the IDs this company has in the months around the layoff, the nearest first.

    An announcement often comes months before the date in a WARN notice.
    """
    months = [day.year * 12 + day.month - 1 for day in (lead.layoff_date, *lead.other_days)]
    near = [
        month + sign * distance
        for distance in range(1, config.DUPLICATE_MONTHS + 1)
        for month in months
        for sign in (-1, 1)
    ]
    days = [date(n // 12, n % 12 + 1, 1) for n in dict.fromkeys(near) if n not in months]
    return [(day, airtable.candidate_id(lead.company, day)) for day in days]


def fold_discoveries(
    official: dict[str, Lead], discoveries: Iterable[Lead], seen: Iterable[str]
) -> list[Lead]:
    """Combine each announcement with an official source for the same layoff.

    The SEC filing or WARN notice stays the main source. One that was handled in an earlier run
    is left alone, because folding a new announcement into it would lose the announcement.
    """
    known = set(seen)
    separate: list[Lead] = []
    # A lead's own ID comes before one that it only shares.
    owners = {i: lead for lead in official.values() for i in lead.other_ids} | official
    for lead in discoveries:
        ids = [lead.candidate_id, *(identifier for _, identifier in nearby_ids(lead))]
        found = (owners[i] for i in ids if i in owners and i not in known)
        main = next((lead for lead in found if lead.candidate_id not in known), None)
        if main is None:
            separate.append(lead)
            continue
        main.is_announced = True
        add_second_source(main, lead)
        main.other_ids.append(lead.candidate_id)
    return [*official.values(), *separate]


def note_possible_duplicates(leads: Iterable[Lead], seen: Iterable[str]) -> None:
    """Flag a company that was also seen in a nearby month."""
    leads = list(leads)
    known = {*seen, *(lead.candidate_id for lead in leads)}
    for lead in leads:
        for day, identifier in sorted(nearby_ids(lead)):
            if identifier in known and identifier not in lead.other_ids:
                lead.notes.append(
                    f"CHECK: possible duplicate. This company was also seen for {day:%Y-%m}."
                )


def priority(lead: Lead) -> tuple[bool, bool, bool, bool, int, str]:
    """Order leads for the search. A bare WARN notice comes last, and a mention of AI first.

    Then come newly announced layoffs, those with an unknown headcount, and the largest.
    """
    return (
        lead.is_only_a_notice,
        not evidence.mentions_ai(lead.pages, lead.company),
        not lead.is_announced,
        lead.employees is not None,
        -(lead.employees or 0),
        lead.candidate_id,
    )


# --- Collecting ---


def read_edgar_days(logs: Path, today: date) -> set[date]:
    """Return the days whose SEC filings were already handled, from recent pipeline logs."""
    oldest = f"{today - timedelta(days=config.EDGAR_LOOKBACK_DAYS + 1)}"
    days: set[date] = set()
    for path in logs.glob(f"*-{PIPELINE}.json"):
        # A log's name starts with its date. Older logs have no list of days.
        if path.name >= oldest:
            log = json.loads(path.read_bytes())
            days.update(map(date.fromisoformat, log.get("edgar_days_done", [])))
    return days


def collect_leads(
    today: date,
    report: Report,
    skip: Collection[date] = (),
    seen: Collection[str] = (),
    filings: list[Filing] | None = None,
) -> tuple[dict[str, Lead], dict[date, set[str]]]:
    """Read every official source. One that fails is recorded, and the others are kept.

    Also returns the IDs of the layoffs found in each day of SEC filings that was read. The
    filings themselves are added to the list in filings.
    """
    filings = [] if filings is None else filings
    leads: list[Lead] = []
    filed: dict[date, set[str]] = {}
    for name, collect in (
        ("edgar", lambda: _collect_edgar(today, report, skip, filed, filings)),
        ("warn", lambda: _collect_warn(today, report, seen)),
    ):
        try:
            leads += collect()
        except Exception as error:  # Any error, even a bug, must not lose the other source.
            report.error(f"{name}_failed: {collect_edgar.failure_kind(error)}")
            report.detail(f"{name}: {error}")
    return merge_leads(leads, report), filed


def _collect_edgar(
    today: date,
    report: Report,
    skip: Collection[date],
    filed: dict[date, set[str]],
    filings: list[Filing],
) -> list[Lead]:
    start = today - timedelta(days=config.EDGAR_LOOKBACK_DAYS)
    found = collect_edgar.collect(start, today, skip=skip)
    if found.failure:
        report.error(f"edgar_failed: {collect_edgar.failure_kind(found.failure)}")
        report.detail(f"edgar: {found.failure}")
    # Today's index comes out in the evening, so only earlier days are missing.
    missing = [day for day in found.missing_days if day < today - timedelta(days=1)]
    report.counts["edgar_filings"] = len(found.filings)
    report.counts["edgar_skipped"] = len(found.rejections)
    report.counts["edgar_missing_days"] = len(missing)
    if missing:
        report.warnings.append("edgar_missing_days")
    for rejection in found.rejections:
        report.detail(f"skipped {rejection.source}: {rejection.reason}")
    filings += found.filings
    leads = edgar_leads(found.filings, report)
    filed |= {day: set() for day in found.days_read}
    for lead in leads:
        # A name without words has no ID. merge_leads() counts it, and it can't be used.
        if lead.is_in_scope and name_words(lead.company):
            filed.setdefault(lead.layoff_announced, set()).add(lead.candidate_id)
    return leads


def _collect_warn(today: date, report: Report, seen: Collection[str]) -> list[Lead]:
    start = today - timedelta(days=config.WARN_LOOKBACK_DAYS)
    return warn_leads(read_notices(start, today, report), seen)


def read_notices(start: date, end: date, report: Report) -> list[Notice]:
    """Read the states' files. A state that fails is recorded, and the others are kept."""
    found = collect_warn.collect(start, end)
    report.counts["warn_notices"] = len(found.notices)
    report.counts["warn_skipped"] = len(found.rejections)
    report.counts["warn_gaps"] = len(found.gaps)
    for failure in found.failures:
        if is_known_block(failure):
            report.warnings.append(f"warn_blocked: {failure.state}")
        else:
            report.error(f"warn_failed: {failure.state} {failure.kind}")
        report.detail(f"{failure.state}: {failure.reason}")
    if found.gaps:
        report.warnings.append("warn_gaps")
    for text in (*found.gaps, *(f"skipped {r.source}: {r.reason}" for r in found.rejections)):
        report.detail(text)
    return found.notices


def discover_leads(
    matcher: match.Matcher,
    today: date,
    report: Report,
    start: date | None = None,
    focus: str = discover.AI_AND_TECH,
    filings: Iterable[Filing] = (),
) -> list[Lead]:
    """Look for newly announced layoffs. A failure here must not lose the official sources."""
    found = run_discovery(matcher, today, report, start, focus, filings)
    return list(merge_leads(map(announced_lead, found.found), report).values())


def run_discovery(
    matcher: match.Matcher,
    today: date,
    report: Report,
    start: date | None,
    focus: str,
    filings: Iterable[Filing] = (),
    is_paid: bool = True,
) -> discover.DiscoveryResult:
    """Make the discovery requests, check what they found, and report the totals.

    The filings that this run has read can confirm a lead without asking the SEC again.
    """
    sec = SecLookup(read=filings)
    try:
        found = discover.discover(
            matcher, today, start=start, focus=focus, sec=sec, is_paid=is_paid
        )
    except Exception as error:
        report.error("discovery_crashed", error)
        return discover.DiscoveryResult()
    add_usage(report, found)
    report.counts.update(found.counts)
    report.reasons.update(found.reasons)
    report.warnings += found.warnings
    for text in found.details:
        report.detail(text)
    if found.failure:
        report.error(f"discovery_failed: {_failure_type(found.failure)}")
        report.detail(f"discovery: {found.failure}")
    if found.sec_failure:
        report.error(f"{SEC_LOOKUP_FAILED}: {found.sec_failure}")
    return found


def announced_lead(item: discover.Discovery) -> Lead:
    pages = [(item.url, item.text)] if item.text else []
    company, name_note = item.company, []
    if item.filing:
        pages = list(item.filing.pages)
        company, name_note = names.plain_name(item.company, (text for _, text in pages))
    return Lead(
        company=company,
        layoff_announced=item.announced_on,
        layoff_date=item.announced_on,
        layoff_url=item.url,
        layoff_source=item.source,
        employees=item.employees,
        workforce_fraction=item.workforce_fraction,
        employees_limit=item.employees_limit,
        workforce_limit=item.workforce_limit,
        scope=item.scope,
        is_filing_date=item.filing is not None,
        pages=pages,
        notes=[*item.notes, *name_note],
        is_announced=True,
    )


def add_usage(report: Report, used: match.Usage | discover.DiscoveryResult) -> None:
    """Add to the run's totals. Discovery and the other requests share one budget."""
    report.values["searches"] += used.searches
    report.values["input_tokens"] += used.input_tokens
    report.values["output_tokens"] += used.output_tokens
    report.values["dollars"] = f"{Decimal(report.values['dollars']) + used.dollars:.4f}"


# --- The seen list ---


def read_seen(path: Path) -> dict[str, str]:
    return public_files.parse_seen(path.read_bytes().decode())


def write_seen(path: Path, seen: dict[str, str]) -> None:
    """Replace the file in one step, so a crash leaves either the old one or the new one."""
    temporary = path.with_name(f".{path.name}.tmp")
    try:
        temporary.write_bytes(public_files.format_seen(seen).encode())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def add_seen(path: Path, seen: dict[str, str], done: Iterable[str], today: date) -> None:
    """Add layoffs to the seen list. One that a seed looked at again keeps its first date."""
    new = [identifier for identifier in sorted(done) if identifier not in seen]
    if new:
        write_seen(path, seen | dict.fromkeys(new, today.isoformat()))


# --- The pipeline ---


def sign_in(report: Report, **caps: Any) -> match.Matcher | None:
    """Return a client for Claude requests, with a fresh sign-in and its own total spent."""
    try:
        # GitHub's token lasts about 5 minutes, so it is fetched just before it is used.
        if "ANTHROPIC_IDENTITY_TOKEN_FILE" in os.environ:
            match.refresh_identity_token()
        return match.Matcher(**caps)
    except Exception as error:
        report.error("claude_failed", error)
        return None


class Settled(Exception):
    """A layoff that needs no more work. The message is a fixed text, safe for the log."""


def research_leads(
    matcher: match.Matcher | None, leads: list[Lead], max_leads: int, report: Report
) -> tuple[list[Candidate], dict[str, str]]:
    """Look for quotes for each lead, in order, within the caps in config.py.

    Returns the candidates, and why each other finished lead has none, by Candidate ID.
    """
    candidates: list[Candidate] = []
    settled: dict[str, str] = {}
    left = len(leads)
    for lead in leads[:max_leads]:
        if matcher is None or not matcher.has_room(limits.load().match_reserve_dollars):
            break
        report.counts[lead.source_count] += 1
        try:
            candidates.append(research(matcher, lead, report))
        except Settled as reason:
            settled[lead.candidate_id] = str(reason)
        except (match.RequestFailedError, match.SearchFailedError) as error:
            _claude_failed(error, report)
            if getattr(error, "is_final", False):
                break
            continue
        except UnusableCheckError as error:
            report.counts["second_check_unusable"] += 1
            report.warnings.append("second_check_unusable")
            report.reasons[f"second check: {error}"] += 1
            continue
        except Exception as error:  # A bug must not lose the other leads.
            report.error("research_crashed", error)
            continue
        left -= 1
    report.counts["waiting"] += left
    if matcher is not None:
        add_usage(report, matcher.used)
    return candidates, settled


class UnusableCheckError(Exception):
    """The second model's answer broke its format, so the lead must wait."""


def _claude_failed(error: Exception, report: Report) -> None:
    report.counts["claude_failures"] += 1
    report.error(f"claude_failed: {_failure_type(str(error))}")
    report.detail(f"Claude failed: {error}")


def research(matcher: match.Matcher, lead: Lead, report: Report) -> Candidate:
    """Find and check a quote about AI, then a people-first statement if the budget allows.

    Raises Settled if the layoff can't be an entry.
    """
    size = size_text(lead)
    pages = evidence.trim_pages(lead.pages, size_number(lead), lead.company)
    try:
        found = evidence.find(matcher, lead.event, size, pages)
    except match.InvalidAnswerError as error:
        report.counts["invalid_answers"] += 1
        report.reasons[f"invalid AI answer: {error}"] += 1
        report.detail(f"invalid AI answer for {lead.company}: {error}")
        raise Settled(f"AI quote refused: {error}") from None
    if found is None:
        report.counts["no_ai_quote"] += 1
        report.detail(f"no AI quote found: {lead.company}")
        raise Settled("no link to AI found")
    report.counts["ai_quotes_found"] += 1
    checked = check_page(found.statement, report)
    if isinstance(checked, str):
        raise Settled(f"AI quote page failed: {checked}")
    if problem := evidence.quote_problem(found.statement.quote, checked.text, lead.company):
        report.reasons[f"AI quote: {problem}"] += 1
        raise Settled(f"AI quote refused: {problem}")
    try:
        opinion = second_check.check_label(matcher, found.statement, checked.text, size, pages)
    except match.InvalidAnswerError as error:
        report.detail(f"second check for {lead.company}: {error}")
        raise UnusableCheckError(str(error)) from None
    if opinion.problem:
        count_opinion("second_check_rejected", opinion, lead, report)
        raise Settled(f"second check refused the AI quote: {opinion.problem}")
    label = second_check.weaker(found.label, opinion.label)
    was_lowered = label != found.label
    outcome = "second_check_lowered" if was_lowered else "second_check_confirmed"
    count_opinion(outcome, opinion, lead, report)
    notes = [
        *page_notes("AI quote", "AI Statement Date", checked, found.site_check),
        f"CHECK: AI Link is {label}."
        + (f" The first search said {found.label}." if was_lowered else "")
        + f" Second check by {config.SECOND_CHECK_MODEL}: {opinion.reason}",
    ]
    statement, more = find_people_first(matcher, lead, report)
    return to_candidate(lead, label, found.statement, statement, [*notes, *more])


def find_people_first(
    matcher: match.Matcher, lead: Lead, report: Report
) -> tuple[match.Statement | None, list[str]]:
    """Look for a people-first statement. The entry goes ahead without one, with a note why."""
    if not matcher.has_room(limits.load().statement_reserve_dollars):
        return None, _without("this run had no budget left to search for one")
    report.counts["statement_searches"] += 1
    try:
        found = matcher.find_statement(lead.event)
        if found is None:
            return None, _without("none was found")
        checked = check_page(found, report)
        if isinstance(checked, str):
            return None, _without(f"the page of the one found failed its check: {checked}")
        opinion = second_check.check_statement(matcher, found, checked.text)
    except match.InvalidAnswerError as error:
        report.counts["invalid_answers"] += 1
        report.reasons[f"invalid statement answer: {error}"] += 1
        return None, _without(f"an answer could not be used: {error}")
    except (match.RequestFailedError, match.SearchFailedError) as error:
        _claude_failed(error, report)
        return None, _without("the search or its check did not work")
    if opinion.problem:
        count_opinion("second_check_rejected", opinion, lead, report)
        return None, _without(f"the second check refused the one found: {opinion.problem}")
    count_opinion("second_check_confirmed", opinion, lead, report)
    report.counts["statements_used"] += 1
    site_check = sites.quote_check(found.url, lead.company) or ""
    notes = page_notes("Statement", "Statement Date", checked, site_check)
    if found.statement_date >= lead.layoff_date:
        # Possible when a notice was filed late.
        notes.append("CHECK: the statement was made on or after Layoff Date.")
    notes.append(f"Second check of the statement: {opinion.reason}")
    return found, notes


def _without(reason: str) -> list[str]:
    return [f"No people-first statement: {reason}."]


def count_opinion(
    outcome: str, opinion: second_check.Opinion, lead: Lead, report: Report
) -> None:
    report.counts[outcome] += 1
    if opinion.problem:
        report.reasons[f"second check: {opinion.problem}"] += 1
    report.detail(f"{outcome}: {lead.company}: {opinion.reason}")


def size_text(lead: Lead) -> str:
    """Describe a layoff's size, with the limit that the company put on it."""
    fraction = lead.workforce_fraction
    percent = f"{fraction * 100:.4g}% of the workforce" if fraction else ""
    percent = _limited(percent, lead.workforce_limit) if percent else ""
    if lead.employees is None:
        return percent or "unknown"
    count = _limited(f"{lead.employees:,} employees", lead.employees_limit)
    return count + (f", {percent}" if percent else "")


def size_number(lead: Lead) -> str:
    """Return the main number as a page would write it."""
    if lead.employees is not None:
        return f"{lead.employees:,}"
    return f"{lead.workforce_fraction * 100:.4g}%" if lead.workforce_fraction else "unknown"


def _limited(size: str, limit: str) -> str:
    return f"{limit} {size}" if limit else size


def check_page(statement: match.Statement, report: Report) -> verify.Verification | str:
    """Check that a quote is on its page. Returns the reason if it can't be used."""
    checked = verify.verify(statement)
    report.counts[checked.status.value] += 1
    if checked.reason:
        report.reasons[f"{checked.status.value}: {checked.reason}"] += 1
    report.detail(
        f"{checked.status.value}: {statement.event.company}, {statement.url} {checked.reason}"
    )
    if checked.status not in (verify.Status.VERIFIED, verify.Status.NEEDS_REVIEW):
        return checked.reason
    # The second check must read the page, so a PDF can't be used.
    return checked if checked.text else checked.reason or "the page has no text"


def page_notes(
    name: str, date_field: str, checked: verify.Verification, site_check: str
) -> list[str]:
    """Return what the reviewer must know about a quote's page."""
    if checked.reason:
        notes = [f"CHECK: {name} page needs review: {checked.reason}."]
    else:
        day = f"{checked.checked_at:%Y-%m-%d}"
        notes = [f"{name} page verified {day}: quote and company found."]
    if site_check:
        notes.append(f"{name} page. {site_check}")
    if checked.has_statement_date is False:
        notes.append(f"CHECK: {date_field} is Claude's. It was not found on the page.")
    return notes


def _failure_type(reason: str) -> str:
    """Return the error type and HTTP status. The rest of the reason can quote the request."""
    known = FAILURE.match(reason)
    if not known:
        return "web search"
    return f"{known[1]} HTTP {known[2]}" if known[2] else known[1]


def to_candidate(
    lead: Lead,
    label: str,
    ai: match.Statement,
    statement: match.Statement | None,
    notes: list[str],
) -> Candidate:
    entry = Entry(
        company=lead.company,
        scope=lead.scope,
        layoff_announced=lead.layoff_announced,
        layoff_date=lead.layoff_date,
        layoff_url=lead.layoff_url,
        layoff_source=lead.layoff_source,
        ai_link=label,
        ai=_said(ai),
        employees_cut=lead.employees,
        workforce_fraction=lead.workforce_fraction,
        statement=_said(statement) if statement else None,
        employees_limit=lead.employees_limit,
        workforce_limit=lead.workforce_limit,
    )
    text = "\n".join([*notes, *lead.notes])[: airtable.MAX_NOTES_LENGTH]
    return Candidate(entry, ai.confidence, text)


def _said(statement: match.Statement) -> SourcedQuote:
    return SourcedQuote(
        statement.quote, statement.speaker, statement.statement_date, statement.url
    )


def merge_into_pending(
    leads: list[Lead],
    new: list[Lead],
    seen: Iterable[str],
    client: AirtableClient,
    report: Report,
) -> tuple[set[str], set[str]]:
    """Add a second source to records that still wait for review, instead of making new ones.

    Returns the IDs of the new leads that were merged, and of those that must wait because
    Airtable could not be read or changed. Any other lead goes on as a separate layoff, with a
    note, so that a real second layoff is never dropped.
    """
    known = set(seen)
    is_new = {lead.candidate_id for lead in new}
    wanted: list[tuple[Lead, list[str]]] = []
    asked: set[str] = set()
    for lead in [*new, *sorted((x for x in leads if x.candidate_id in known), key=priority)]:
        ids = [lead.candidate_id, *(identifier for _, identifier in nearby_ids(lead))]
        # A lead that was seen before can only be a new source for its own record.
        ids = [i for i in (ids if lead.candidate_id in is_new else ids[:1]) if i in known]
        if ids and len(asked | set(ids)) <= config.AIRTABLE_MAX_LOOKUPS:
            wanted.append((lead, ids))
            asked |= set(ids)
    if not wanted:
        return set(), set()
    merged: set[str] = set()
    notes: dict[str, str] = {}
    try:
        pending = airtable.read_pending(asked, client)
        for lead, ids in wanted:
            records = [pending[i] for i in ids if i in pending]
            was_new = lead.candidate_id in is_new
            record = next((r for r in records if _is_other_source(lead, r, was_new)), None)
            if record is None:
                continue
            text = notes.get(record.record_id, record.notes)
            # It is already there if the last run changed Airtable but then failed.
            if airtable.clean_notes(second_source(lead)) not in text:
                added = "\n".join([second_source(lead), *lead.notes])[:MAX_ADDED_NOTES]
                text = f"{text}\n{airtable.clean_notes(added)}".strip()
                too_long = len(text) > airtable.MAX_MERGED_NOTES_LENGTH
                is_full = record.record_id not in notes and len(notes) >= config.AIRTABLE_BATCH_SIZE
                if too_long or is_full:
                    continue
                notes[record.record_id] = text
            if was_new:
                merged.add(lead.candidate_id)
        if notes:
            client.update_notes(notes)
    except AirtableError as error:
        report.error("airtable_failed", error)
        report.reasons[f"airtable: {error}"] += 1
        waiting = {lead.candidate_id for lead, _ in wanted} & is_new
        report.counts["waiting"] += len(waiting)
        return set(), waiting
    report.counts["merged_into_pending"] = len(merged)
    report.counts["pending_notes_added"] = len(notes)
    return merged, set()


def _is_other_source(lead: Lead, record: airtable.PendingRecord, is_new: bool) -> bool:
    """Tell whether a lead adds something to a record of the same company.

    Two WARN notices or two 8-Ks in different months are kept apart: they can be two layoffs.
    """
    if is_new and lead.is_from_discovery:
        return True
    if lead.layoff_source == record.layoff_source:
        return False
    if is_new:
        return True
    # Seen before. Each kind of source is added once, and news adds nothing to a statement.
    is_weaker = (lead.layoff_source, record.layoff_source) == (
        sites.NEWS,
        sites.COMPANY_STATEMENT,
    )
    return also_reported(lead.layoff_source) not in record.notes and not is_weaker


def submit(
    candidates: list[Candidate], client: AirtableClient | None, today: date, report: Report
) -> dict[str, str]:
    """Create the candidates in Airtable. Return the IDs that it now holds, each with a result.

    Without a client, as in a dry run, the entry rules are checked and nothing is sent.
    """
    report.counts["candidates"] = len(candidates)
    if not candidates:
        return {}
    if client is None:
        for candidate in candidates:
            try:
                fields = airtable.to_fields(candidate, today)
            except ValueError as error:
                _refuse(str(error), report)
            else:
                report.detail("--- would create ---")
                for name, value in fields.items():
                    for line in str(value).splitlines():
                        report.detail(f"{name}: {line}")
        return {}
    try:
        result = airtable.create_candidates(candidates, client, today)
    except AirtableError as error:
        report.error("airtable_failed", error)
        # Airtable's errors are safe to show, and say what to fix.
        report.reasons[f"airtable: {error}"] += 1
        return {}
    report.counts["created"] = len(result.created)
    report.counts["already_in_airtable"] = len(result.already_present)
    for rejection in result.rejections:
        _refuse(rejection.reason, report)
    return dict.fromkeys(result.created, backfill.SENT) | dict.fromkeys(
        result.already_present, "already has a record in Airtable, which was not changed"
    )


def _refuse(reason: str, report: Report) -> None:
    report.counts["refused_candidates"] += 1
    report.reasons[f"refused candidate: {reason}"] += 1
    if "candidate_refused" not in report.errors:
        report.error("candidate_refused")


def run_pipeline(
    report: Report, dry_run: bool = False, seen_path: Path = SEEN_PATH, logs: Path = LOGS_PATH
) -> None:
    """Find new candidates. A dry run makes no Airtable calls and changes no files."""
    today = report.started.date()
    # All of these are checked first, before anything is spent.
    client: AirtableClient | None = None
    try:
        if not dry_run:
            cap = limits.load().airtable_max_requests_pipeline
            client = AirtableClient(airtable.read_credentials(), cap)
        seen = read_seen(seen_path)
        match.check_credentials()
    except (AirtableError, match.MatchError, OSError, ValueError) as error:
        report.error("setup_failed", error)
        report.reasons[f"setup: {_setup_problem(error)}"] += 1
        return
    try:
        done = find_candidates(client, seen, today, report, logs)
    finally:
        report.values["airtable_calls"] = client.request_count if client else 0
    if done and not dry_run:
        try:
            add_seen(seen_path, seen, done, today)
        except OSError as error:
            report.error("seen_not_written", error)


def find_candidates(
    client: AirtableClient | None,
    seen: dict[str, str],
    today: date,
    report: Report,
    logs: Path = LOGS_PATH,
) -> list[str]:
    """Run every step. Return the IDs of the layoffs that need no more work."""
    try:
        skip = read_edgar_days(logs, today)
    except (OSError, ValueError, TypeError, AttributeError) as error:
        report.error("logs_unreadable", error)
        skip = set()
    filings: list[Filing] = []
    official, filed = collect_leads(today, report, skip, seen, filings)
    matcher = sign_in(report)
    # Each day's two runs look in different places.
    is_morning = report.started.astimezone(backfill.NEW_YORK).hour < 12
    focus = discover.AI_AND_TECH if is_morning else discover.EVERYTHING_ELSE
    announced = (
        discover_leads(matcher, today, report, focus=focus, filings=filings) if matcher else []
    )
    leads = fold_discoveries(official, announced, seen)
    minimum = config.WARN_MIN_SEARCH_EMPLOYEES
    done = handle_leads(client, matcher, leads, seen, today, report, min_notice=minimum)
    settled = seen.keys() | done.keys()
    report.values["edgar_days_done"] = [f"{day}" for day in sorted(filed) if filed[day] <= settled]
    return sorted(done)


def handle_leads(
    client: AirtableClient | None,
    matcher: match.Matcher | None,
    leads: list[Lead],
    seen: dict[str, str],
    today: date,
    report: Report,
    max_leads: int = config.MATCH_MAX_COMPANIES_PER_RUN,
    min_notice: int = 0,
) -> dict[str, str]:
    """Take layoffs from dedup to review. Return each new ID that needs no more work, and why.

    A layoff known only from WARN notices for fewer than min_notice employees is not searched
    for. It is not marked as seen either, because more notices or an announcement may follow.
    """
    new = choose_new(leads, seen, report)
    merged: set[str] = set()
    if client:
        in_scope = [lead for lead in leads if lead.is_in_scope]
        merged, held = merge_into_pending(in_scope, new, seen, client, report)
        new = [lead for lead in new if lead.candidate_id not in merged | held]
    large = [x for x in new if not x.is_only_a_notice or x.notice_total >= min_notice]
    report.counts["warn_under_250"] = len(new) - len(large)
    new = large
    note_possible_duplicates(new, seen)
    # Anything not settled, such as after a failed request, is tried again in the next run.
    candidates, settled = research_leads(matcher, new, max_leads, report)
    done = dict.fromkeys(merged, "added to a record that already waits for review")
    done |= submit(candidates, client, today, report)
    done |= settled
    # An announcement that was folded into a layoff is finished when that layoff is.
    for lead in leads:
        if lead.candidate_id in done:
            done |= dict.fromkeys(lead.other_ids, done[lead.candidate_id])
    return {identifier: reason for identifier, reason in done.items() if identifier not in seen}


def _setup_problem(error: Exception) -> str:
    """Return a message that is safe to show, or only the error's type."""
    safe = (
        AirtableError,
        backfill.HistoryError,
        match.MatchError,
        public_files.InvalidFileError,
    )
    return str(error) if isinstance(error, safe) else type(error).__name__


def choose_new(leads: list[Lead], seen: dict[str, str], report: Report) -> list[Lead]:
    """Return the leads to search for: in scope and not seen before, the most important first."""
    in_scope = [lead for lead in leads if lead.is_in_scope]
    new = [lead for lead in in_scope if lead.candidate_id not in seen]
    report.counts["layoffs"] = len(leads)
    report.counts["too_small"] = len(leads) - len(in_scope)
    report.counts["already_seen"] = len(in_scope) - len(new)
    report.counts["new_layoffs"] = len(new)
    return sorted(new, key=priority)


# --- The backfill ---


def run_backfill(
    report: Report, mode: str, logs: Path = LOGS_PATH, seen_path: Path = SEEN_PATH
) -> None:
    """Look for past layoffs, within caps of its own. Started by hand only."""
    now = report.started
    report.values["mode"] = mode
    if mode == backfill.WEEKS and config.BACKFILL_WEEKS_PAUSED:
        report.error("backfill_refused: the weeks mode is paused")
        return
    client: AirtableClient | None = None
    caps = {
        backfill.WEEKS: limits.load().airtable_max_requests_backfill,
        backfill.SEEDS: limits.load().airtable_max_requests_seeds,
    }
    # All of these are checked first, before anything is spent.
    try:
        history = backfill.read_history(logs, now)
        seen = read_seen(seen_path)
        client = AirtableClient(airtable.read_credentials(), caps[mode])
        match.check_credentials()
    except (
        AirtableError,
        backfill.HistoryError,
        match.MatchError,
        OSError,
        ValueError,
    ) as error:
        report.error("setup_failed", error)
        report.reasons[f"setup: {_setup_problem(error)}"] += 1
        return
    dollars = backfill.dollars_left(history)
    if mode == backfill.WEEKS:
        report.values["weeks_left"] = len(backfill.weeks_left(history))
        if not backfill.weeks_left(history):
            report.warnings.append("backfill_finished: no weeks are left")
            return
    if not backfill.fits_airtable(history, now, caps[mode]):
        report.error("backfill_refused: it could pass the monthly Airtable limit")
        return
    is_affordable = (
        backfill.has_room(dollars, 0)
        if mode == backfill.WEEKS
        else dollars >= limits.load().match_reserve_dollars
    )
    if not is_affordable:
        report.error("backfill_refused: the spending cap for the month or the backfill is reached")
        return
    work = backfill_weeks if mode == backfill.WEEKS else backfill_seeds
    done: dict[str, str] = {}
    try:
        work(client, history, seen, dollars, done, report)
    finally:
        report.values["airtable_calls"] = client.request_count
        # Written even after a crash, so that nothing is searched or created twice.
        if done:
            try:
                add_seen(seen_path, seen, done, now.date())
            except OSError as error:
                report.error("seen_not_written", error)


def backfill_weeks(
    client: AirtableClient,
    history: backfill.History,
    seen: dict[str, str],
    dollars: Decimal,
    done: dict[str, str],
    report: Report,
) -> None:
    """Search a few past weeks, newest first, then handle everything they gave together."""
    leads: list[Lead] = []
    found_in: dict[date, set[str]] = {}
    for week in backfill.weeks_left(history)[: config.BACKFILL_MAX_WEEKS_PER_RUN]:
        new = {lead.candidate_id for lead in leads} - seen.keys()
        left = dollars - Decimal(report.values["dollars"])
        if not backfill.has_room(left, len(new)):
            break
        # The sign-in lasts 10 minutes, so each week gets a new one.
        matcher = sign_in(report, max_dollars=left)
        if matcher is None:
            break
        errors, warnings = len(report.errors), len(report.warnings)
        found = discover_leads(matcher, week.end, report, week.start)
        leads += found
        if len(report.errors) > errors:
            break  # The search didn't work, so this doesn't count as a try.
        report.values["weeks_searched"].append(week.start.isoformat())
        if len(report.warnings) == warnings:
            found_in[week.start] = {lead.candidate_id for lead in found}
    leads = list(merge_leads(leads, report).values())
    if leads:
        left = dollars - Decimal(report.values["dollars"])
        limit = config.BACKFILL_MAX_COMPANIES_PER_RUN
        matcher = sign_in(report, max_dollars=left)
        today = report.started.date()
        done |= handle_leads(client, matcher, leads, seen, today, report, limit)
    # A week is finished when each of its layoffs is. Otherwise it is searched once more.
    finished = [day for day, ids in found_in.items() if ids <= seen.keys() | done.keys()]
    report.values["weeks_done"] = [day.isoformat() for day in finished]
    searched = [date.fromisoformat(day) for day in report.values["weeks_searched"]]
    tries = history.tries + Counter(searched)
    given_up = [
        day
        for day in searched
        if day not in finished and tries[day] >= config.BACKFILL_MAX_TRIES_PER_WEEK
    ]
    if given_up:
        report.warnings.append(f"backfill_given_up: {len(given_up)} weeks were not finished")
    report.values["weeks_left"] -= len(finished) + len(given_up)


def backfill_seeds(
    client: AirtableClient,
    history: backfill.History,
    seen: dict[str, str],
    dollars: Decimal,
    done: dict[str, str],
    report: Report,
) -> None:
    """Check the layoffs in the Seeds table, and write what became of each one.

    A seed may look again at a layoff that is in the seen list, but not at a published one.
    """
    try:
        published = airtable.read_committed_ids()
        rows = airtable.read_seeds(client)
    except AirtableError as error:
        _airtable_failed(error, report)
        return
    report.values["seeds_read"] = len(rows)
    results: dict[str, str] = {}
    leads: dict[str, Lead] = {}
    for record_id, lead in seed_leads(rows, report.started.date(), report).items():
        if isinstance(lead, str):
            results[record_id] = lead
            report.reasons[f"seed: {lead}"] += 1
        elif lead.candidate_id in published:
            results[record_id] = "already published: this company and layoff month"
        else:
            leads[record_id] = lead
    if leads:
        limit = config.BACKFILL_MAX_COMPANIES_PER_RUN
        matcher = sign_in(report, max_dollars=dollars)
        unique = merge_leads(leads.values(), report)
        others = {identifier: day for identifier, day in seen.items() if identifier not in unique}
        today = report.started.date()
        leads_to_do = list(unique.values())
        done |= handle_leads(client, matcher, leads_to_do, others, today, report, limit)
        # One without an answer, such as after a failed request, stays blank for the next run.
        results |= {
            record_id: done[lead.candidate_id]
            for record_id, lead in leads.items()
            if lead.candidate_id in done
        }
    if not results:
        return
    try:
        client.update_results(results)
    except AirtableError as error:
        _airtable_failed(error, report)
        return
    report.values["seeds_answered"] = len(results)


def _airtable_failed(error: AirtableError, report: Report) -> None:
    report.error("airtable_failed", error)
    report.reasons[f"airtable: {error}"] += 1


def seed_leads(
    rows: dict[str, dict[str, Any]], today: date, report: Report
) -> dict[str, Lead | str]:
    """Return a layoff for each seed, or the reason that it can't be used, by record ID."""
    results: dict[str, Lead | str] = {}
    seeds: dict[str, backfill.Seed] = {}
    for record_id, fields in rows.items():
        try:
            seeds[record_id] = backfill.parse_seed(fields, today)
        except backfill.SeedError as error:
            results[record_id] = str(error)
    notices = _seed_notices(seeds.values(), today, report)
    pages = verify.PageClient()
    sec = SecLookup()
    for record_id, seed in seeds.items():
        lead = _seed_warn_lead(seed, notices)
        if lead is None:
            try:
                found = backfill.check_seed_page(seed, pages.get(seed.url))
            except (backfill.SeedError, verify.RefusedError, verify.UnreachableError) as error:
                prefix = "WARN notice not found; " if backfill.is_government(seed.url) else ""
                results[record_id] = f"{prefix}{error}"
                continue
            if discover.is_sec_page(seed.url):
                found = discover.label_filing(found, _seed_form(seed.url, sec, report))
            lead = announced_lead(found)
        lead.notes.insert(0, "Added by hand in the Seeds table, not found by the pipeline.")
        results[record_id] = lead
    return results


def _seed_form(url: str, sec: SecLookup, report: Report) -> str:
    """Return a filing's form type, or an empty text. A failure must not lose the seed."""
    if any(error.startswith(SEC_LOOKUP_FAILED) for error in report.errors):
        return ""  # It failed for another seed, so don't keep asking.
    try:
        return sec.form_of(url)
    except collect_edgar.EdgarError as error:
        report.error(f"{SEC_LOOKUP_FAILED}: {collect_edgar.failure_kind(error)}")
        report.detail(f"SEC lookup: {error}")
        return ""


def _seed_notices(
    seeds: Iterable[backfill.Seed], today: date, report: Report
) -> list[Notice]:
    """Read the states' own files if a seed links to a government page."""
    days = [seed.announced_on for seed in seeds if backfill.is_government(seed.url)]
    if not days:
        return []
    margin = timedelta(days=config.SEED_WARN_DAYS)
    try:
        return read_notices(min(days) - margin, min(max(days) + margin, today), report)
    except Exception as error:  # A bug here must not lose the other seeds.
        report.error(f"warn_failed: {collect_edgar.failure_kind(error)}")
        return []


def _seed_warn_lead(seed: backfill.Seed, notices: Iterable[Notice]) -> Lead | None:
    """Return the layoff from an official WARN file, which is a US figure by law."""
    if not backfill.is_government(seed.url):
        return None
    words = name_words(seed.company)
    near = [
        notice
        for notice in notices
        if name_words(notice.company) == words
        and backfill.near(seed.announced_on, notice.notice_dates)
    ]
    leads = warn_leads(near, by_month=True)
    if not leads:
        return None
    lead = max(leads, key=lambda item: item.employees or 0)
    if not lead.is_in_scope:
        return None
    if len(leads) > 1:
        lead.notes.append("CHECK: this company also has notices for layoffs in other months.")
    return lead


# --- The discovery test ---


def parse_window(first: str, last: str, today: date) -> tuple[date, date]:
    """Return the days to search. Raises ValueError with a fixed text that is safe to log."""
    if not all(match.ISO_DATE.fullmatch(value) for value in (first, last)):
        raise ValueError("a date is not YYYY-MM-DD")
    try:
        start, end = date.fromisoformat(first), date.fromisoformat(last)
    except ValueError:
        raise ValueError("a date does not exist") from None
    if start > end:
        raise ValueError("the start date is after the end date")
    if end > today:
        raise ValueError("the end date is in the future")
    if (end - start).days >= config.DISCOVERY_TEST_MAX_DAYS:
        raise ValueError(f"the window is over {config.DISCOVERY_TEST_MAX_DAYS} days")
    return start, end


def find_control(company: str, outcomes: Iterable[discover.Outcome]) -> tuple[str, str]:
    """Return what became of the test company, and why if it was not kept."""
    wanted = name_words(company)
    matches: list[discover.Outcome] = []
    for outcome in outcomes:
        # Claude may write the name with or without words such as Technologies.
        pairs = list(zip(wanted, name_words(outcome.company), strict=False))
        if pairs and all(a == b for a, b in pairs):
            matches.append(outcome)
    if not matches:
        return public_files.CONTROL_NOT_RETURNED, ""
    if any(not outcome.problem for outcome in matches):
        return public_files.CONTROL_PASSED, ""
    for outcome in matches:
        if outcome.is_unconfirmed:
            return public_files.CONTROL_UNCONFIRMED, outcome.problem
    return public_files.CONTROL_REFUSED, matches[0].problem


def run_discovery_test(report: Report, first: str, last: str, plan: str) -> None:
    """Make the discovery requests for a past window. It uses no Airtable and writes no files."""
    company = os.environ.get(TEST_COMPANY, "").strip()
    try:
        start, end = parse_window(first, last, report.started.date())
        if not name_words(company):
            raise ValueError(f"{TEST_COMPANY} is not set")
        match.check_credentials()
    except (ValueError, match.MatchError) as error:
        report.error("setup_failed", error)
        report.reasons[f"setup: {error}"] += 1
        return
    report.values |= {"plan": plan, "window_start": f"{start}", "window_end": f"{end}"}
    limit = limits.load().discovery_test_max_dollars
    matcher = sign_in(report, max_dollars=limit)
    if matcher is None:
        return
    found = run_discovery(matcher, end, report, start, plan, is_paid=False)
    if found.dollars > limit:
        report.error("discovery_test_over_limit")
    if "discovery_invalid_answer" in found.warnings:
        report.error("discovery_test_no_answer")
    harmless = ("discovery_test_over", SEC_LOOKUP_FAILED)
    if any(not error.startswith(harmless) for error in report.errors):
        return  # An answer is missing, so the other says too little about the test company.
    control, reason = find_control(company, found.outcomes)
    report.values |= {"control": control, "control_reason": reason}


# --- The other jobs ---


def run_export(report: Report) -> None:
    """Publish Approved entries and withdraw Rejected ones. Rejections still exit with 1."""
    client: AirtableClient | None = None
    try:
        cap = limits.load().airtable_max_requests_export
        client = AirtableClient(airtable.read_credentials(), cap)
        result = export.export(client)
    except (AirtableError, export.ExportError) as error:
        # These messages are written to be safe to log.
        report.errors.append(f"export_failed: {error}")
        return
    finally:
        report.values["airtable_calls"] = client.request_count if client else 0
    report.warnings += result.warnings
    report.values |= {
        "added": result.added,
        "withdrawn": result.withdrawn,
        "rejections": [{"record_id": r.source, "reason": r.reason} for r in result.rejections],
        "row_count": result.row_count,
    }
    if result.rejections:
        report.error("records_refused")


def run_cleanup(report: Report) -> None:
    client: AirtableClient | None = None
    try:
        cap = limits.load().airtable_max_requests_cleanup
        client = AirtableClient(airtable.read_credentials(), cap)
        result = airtable.clean_up(client)
    except AirtableError as error:
        report.errors.append(f"cleanup_failed: {error}")
        return
    finally:
        report.values["airtable_calls"] = client.request_count if client else 0
    report.warnings += result.warnings
    report.values |= {
        "rejected_deleted": result.rejected_deleted,
        "approved_deleted": result.approved_deleted,
        "record_count": result.record_count,
    }


# --- Command line ---


def finish(report: Report, write_log: bool, logs: Path) -> int:
    """Print the log, and write it unless this is a dry run. Return the exit code."""
    log = report.to_log()
    text = public_files.format_log(log)
    try:
        public_files.check_log(text, report.job)
    except public_files.InvalidFileError as error:
        # Something unexpected is in the log, so it must not be shown in public.
        print(f"FAILED: the run log was not written: {error}", file=sys.stderr)
        return 1
    print(text, end="")
    if write_log:
        try:
            # "x" refuses to replace a log.
            with (logs / public_files.log_name(report.job, report.started)).open("x") as file:
                file.write(text)
        except OSError as error:
            print(f"FAILED: can't write the run log: {type(error).__name__}", file=sys.stderr)
            return 1
    return log["exit_code"]


def main(arguments: list[str], logs: Path = LOGS_PATH) -> int:
    parser = argparse.ArgumentParser(prog="python -m src.run")
    commands = parser.add_subparsers(dest="job", required=True)
    commands.add_parser(PIPELINE).add_argument(
        "--dry-run", action="store_true", help="no Airtable calls and no file changes"
    )
    commands.add_parser(EXPORT)
    commands.add_parser(CLEANUP)
    commands.add_parser(BACKFILL).add_argument("mode", choices=backfill.MODES)
    test = commands.add_parser(DISCOVERY_TEST)
    test.add_argument("start", help="first announcement date, YYYY-MM-DD")
    test.add_argument("end", help="last announcement date, YYYY-MM-DD")
    test.add_argument("--plan", choices=public_files.PLANS, default=discover.AI_AND_TECH)
    options = parser.parse_args(arguments)
    dry_run = getattr(options, "dry_run", False)
    jobs: dict[str, Callable[[Report], None]] = {
        PIPELINE: lambda report: run_pipeline(report, dry_run, logs=logs),
        EXPORT: run_export,
        CLEANUP: run_cleanup,
        BACKFILL: lambda report: run_backfill(report, options.mode, logs),
        DISCOVERY_TEST: lambda report: run_discovery_test(
            report, options.start, options.end, options.plan
        ),
    }
    report = Report(options.job, datetime.now(UTC))
    if options.job == BACKFILL:
        report.values["mode"] = options.mode  # A refused run has a log too.
    try:
        # First of all, for every job: without its caps, a run must not start.
        limits.load()
        jobs[options.job](report)
    except limits.LimitsError as error:
        report.errors.append(f"limits_refused: {error}")
    except Exception as error:  # The log must be written, and a traceback could show a name.
        report.error("crashed", error)
        frame = traceback.extract_tb(error.__traceback__)[-1]
        print(f"crashed at {Path(frame.filename).name}:{frame.lineno}", file=sys.stderr)
        if report.is_private:
            traceback.print_exc()
    return finish(report, not dry_run and options.job != DISCOVERY_TEST, logs)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

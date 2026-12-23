"""Pipeline entry point: collect, discover, dedup, match, verify, then submit for review.

    python -m src.run pipeline [--dry-run]
    python -m src.run export
    python -m src.run cleanup

The repo is public, and so are its run logs and the output of its GitHub Actions. Both get
totals and fixed reasons only, never the name or text of an unpublished candidate. Those are
printed only when this runs outside GitHub Actions.

Exits with 1 if something needs fixing, so that GitHub emails the maintainers.
"""

import argparse
import os
import re
import sys
import traceback
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from src import (
    airtable,
    collect_edgar,
    collect_warn,
    config,
    discover,
    export,
    match,
    public_files,
    verify,
)
from src.airtable import AirtableClient, AirtableError, Candidate, Entry, InvalidRecordError
from src.collect_edgar import Filing
from src.collect_warn import SOURCE_NOTES, Notice, is_known_block
from src.common import name_words
from src.headcount import read_headcount
from src.public_files import CLEANUP, EXPORT, PIPELINE

SEEN_PATH = airtable.REPO / config.SEEN_CSV
LOGS_PATH = airtable.REPO / config.RUN_LOGS
MAX_NOTICES_LISTED = 20
# How much text a second source may add to a record that waits for review.
MAX_ADDED_NOTES = 1_500
FAILURE = re.compile(r"([A-Za-z]+)(?: \(HTTP ([0-9]{3})\))?(?=:|$)")


@dataclass
class Lead:
    """One company's layoff in one month, from an official source or an announcement."""

    company: str
    layoff_announced: date
    layoff_date: date
    layoff_url: str
    layoff_source: str
    employees: int | None
    workforce_fraction: float | None = None
    is_filing_date: bool = False
    # Lines for the reviewer.
    notes: list[str] = field(default_factory=list)
    # Found by the discovery search, on its own or as well as in an official source.
    is_announced: bool = False
    # Another source for the same layoff is big enough.
    other_in_scope: bool = False
    # Candidate IDs of announcements that were folded into this lead.
    other_ids: list[str] = field(default_factory=list)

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
        return self.layoff_source in (discover.COMPANY_STATEMENT, discover.NEWS)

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
        if job == PIPELINE:
            self.values["dollars"] = f"{Decimal(0):.4f}"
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
        if self.job == PIPELINE:
            log["counts"] = {name: self.counts[name] for name in public_files.COUNTS}
            log["reasons"] = dict(sorted(self.reasons.items()))
        return log


# --- Layoffs ---


def month_key(company: str, day: date) -> tuple[tuple[str, ...], int, int]:
    return name_words(company), day.year, day.month


def warn_leads(notices: Iterable[Notice]) -> list[Lead]:
    """Combine each company's notices for a month into one layoff.

    The headcount is the total from one state's page, so that it matches the page linked. If
    several states have notices, that is the one with the most employees.
    """
    groups: defaultdict[Any, defaultdict[str, list[Notice]]]
    groups = defaultdict(lambda: defaultdict(list))
    for notice in notices:
        pages = groups[month_key(notice.company, notice.layoff_date)]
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
    # Prefer the notice itself to a page that lists many. The page is in the first note.
    pdf_url = next((notice.pdf_url for notice in chosen if notice.pdf_url), "")
    if pdf_url and len(chosen) > 1:
        notes.append("CHECK: Layoff URL is one of these notices, so it doesn't show the total.")
    notes += [_describe_notice(notice) for notice in chosen[:MAX_NOTICES_LISTED]]
    if (left := len(chosen) - MAX_NOTICES_LISTED) > 0:
        notes.append(f"- and {left} more notices")
    for page in others:
        notes.append(
            f"CHECK: {page[0].state} also has notices for {_total(page)} employees that month, "
            f"which are not in Employees Cut: {page[0].source_url}"
        )
    return Lead(
        company=first.company,
        layoff_announced=min(notice.notice_date for notice in chosen),
        layoff_date=first.layoff_date,
        layoff_url=pdf_url or first.source_url,
        layoff_source="WARN notice",
        employees=_total(chosen),
        notes=notes,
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
    """Return a layoff for each 8-K that gives one clear size."""
    leads: list[Lead] = []
    for filing in filings:
        size = read_headcount(filing.excerpt)
        if not size:
            report.counts["edgar_no_clear_headcount"] += 1
            report.detail(f"no clear headcount: {filing.company} {filing.url}")
            continue
        notes = [
            "Layoff source verified by provenance: SEC 8-K Item 2.05, accession "
            f"{filing.accession}, filed {filing.filing_date}, fetched from sec.gov.",
            "CHECK: Layoff Date is the filing date, not the layoff date.",
            "CHECK: the headcount or % of workforce was read by fixed rules from this text:",
            *(f'"{sentence}"' for sentence in size.sentences),
        ]
        leads.append(
            Lead(
                company=filing.company,
                layoff_announced=filing.filing_date,
                layoff_date=filing.filing_date,
                layoff_url=filing.url,
                layoff_source="SEC 8-K",
                employees=size.employees,
                workforce_fraction=size.workforce_fraction,
                is_filing_date=True,
                notes=notes,
            )
        )
    return leads


def also_reported(source: str) -> str:
    """Return the start of the note that names a second source for a layoff."""
    return f"CHECK: probably the same layoff, also reported here: {source}, dated"


def second_source(lead: Lead) -> str:
    size = f"{lead.employees} employees" if lead.employees else "no headcount"
    if lead.workforce_fraction:
        size += f", {lead.workforce_fraction:.1%} of the workforce"
    dates = f"{lead.layoff_announced}"
    if lead.layoff_date != lead.layoff_announced:
        dates += f", layoff date {lead.layoff_date}"
    return f"{also_reported(lead.layoff_source)} {dates}, {size}: {lead.layoff_url}"


def add_second_source(main: Lead, other: Lead) -> None:
    """Note another source for a lead, which keeps its own dates and headcount."""
    note = second_source(other)
    if other.layoff_announced < main.layoff_announced:
        note += " CHECK: this is earlier than Layoff Announced. The statement must be older still."
    main.notes.append(note)
    main.other_in_scope |= other.is_in_scope


def merge_leads(leads: Iterable[Lead], report: Report) -> dict[str, Lead]:
    """Return one lead for each Candidate ID. The first one wins, and mentions the others."""
    merged: dict[str, Lead] = {}
    for lead in leads:
        try:
            first = merged.setdefault(lead.candidate_id, lead)
        except InvalidRecordError:
            report.counts["unusable_company_names"] += 1
            continue
        if first is not lead:
            add_second_source(first, lead)
    return merged


def nearby_ids(lead: Lead) -> list[tuple[date, str]]:
    """Return the IDs this company has in the months around the layoff, the nearest first.

    An announcement often comes months before the date in a WARN notice.
    """
    month = lead.layoff_date.year * 12 + lead.layoff_date.month - 1
    offsets = [
        sign * distance for distance in range(1, config.DUPLICATE_MONTHS + 1) for sign in (-1, 1)
    ]
    days = [date((month + offset) // 12, (month + offset) % 12 + 1, 1) for offset in offsets]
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
    for lead in discoveries:
        ids = [lead.candidate_id, *(identifier for _, identifier in nearby_ids(lead))]
        match_id = next((i for i in ids if i in official and i not in known), None)
        if match_id is None:
            separate.append(lead)
            continue
        main = official[match_id]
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


def priority(lead: Lead) -> tuple[bool, bool, int, str]:
    """Order leads for the search: just announced, then unknown headcount, then the largest."""
    return (
        not lead.is_announced,
        lead.employees is not None,
        -(lead.employees or 0),
        lead.candidate_id,
    )


# --- Collecting ---


def collect_leads(today: date, report: Report) -> dict[str, Lead]:
    """Read every official source. One that fails is recorded, and the others are kept."""
    leads: list[Lead] = []
    for name, collect in (("edgar", _collect_edgar), ("warn", _collect_warn)):
        try:
            leads += collect(today, report)
        except Exception as error:  # Any error, even a bug, must not lose the other source.
            report.error(f"{name}_failed: {collect_edgar.failure_kind(error)}")
            report.detail(f"{name}: {error}")
    return merge_leads(leads, report)


def _collect_edgar(today: date, report: Report) -> list[Lead]:
    start = today - timedelta(days=config.EDGAR_LOOKBACK_DAYS)
    found = collect_edgar.collect(start, today)
    # Today's index comes out in the evening, so only earlier days are missing.
    missing = [day for day in found.missing_days if day < today - timedelta(days=1)]
    report.counts["edgar_filings"] = len(found.filings)
    report.counts["edgar_skipped"] = len(found.rejections)
    report.counts["edgar_missing_days"] = len(missing)
    if missing:
        report.warnings.append("edgar_missing_days")
    for rejection in found.rejections:
        report.detail(f"skipped {rejection.source}: {rejection.reason}")
    return edgar_leads(found.filings, report)


def _collect_warn(today: date, report: Report) -> list[Lead]:
    start = today - timedelta(days=config.WARN_LOOKBACK_DAYS)
    found = collect_warn.collect(start, today)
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
    return warn_leads(found.notices)


def discover_leads(matcher: match.Matcher, today: date, report: Report) -> list[Lead]:
    """Look for newly announced layoffs. A failure here must not lose the official sources."""
    try:
        found = discover.discover(matcher, today)
    except Exception as error:
        report.error("discovery_crashed", error)
        return []
    add_usage(report, found)
    report.counts.update(found.counts)
    report.reasons.update(found.reasons)
    report.warnings += found.warnings
    for text in found.details:
        report.detail(text)
    if found.failure:
        report.error(f"discovery_failed: {_failure_type(found.failure)}")
        report.detail(f"discovery: {found.failure}")
    leads = [
        Lead(
            company=item.company,
            layoff_announced=item.announced_on,
            layoff_date=item.announced_on,
            layoff_url=item.url,
            layoff_source=item.source,
            employees=item.employees,
            workforce_fraction=item.workforce_fraction,
            notes=list(item.notes),
            is_announced=True,
        )
        for item in found.found
    ]
    return list(merge_leads(leads, report).values())


def add_usage(report: Report, used: match.MatchResult | discover.DiscoveryResult) -> None:
    """Add to the run's totals. Discovery and the statement searches share one budget."""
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


# --- The pipeline ---


def sign_in(report: Report) -> match.Matcher | None:
    """Return the client for every Claude request of the run."""
    try:
        # GitHub's token lasts about 5 minutes, so it is fetched just before it is used.
        if "ANTHROPIC_IDENTITY_TOKEN_FILE" in os.environ:
            match.refresh_identity_token()
        return match.Matcher()
    except Exception as error:
        report.error("claude_failed", error)
        return None


def search(
    matcher: match.Matcher | None, leads: list[Lead], report: Report
) -> match.MatchResult:
    """Look for a statement for each lead, in order, within the caps in config.py."""
    if not leads:
        return match.MatchResult()
    if matcher is None:
        report.counts["waiting"] += len(leads)
        return match.MatchResult()
    try:
        found = matcher.match(lead.event for lead in leads)
    except Exception as error:
        report.error("claude_failed", error)
        report.counts["waiting"] += len(leads)
        return match.MatchResult()
    add_usage(report, found)
    report.counts["statements_found"] = len(found.statements)
    report.counts["no_statement"] = len(found.not_found)
    report.counts["invalid_answers"] = len(found.rejections)
    report.counts["claude_failures"] = len(found.failures)
    report.counts["waiting"] += len(found.not_searched)
    for problem in found.rejections:
        report.reasons[f"invalid answer: {problem.reason}"] += 1
        report.detail(f"invalid answer for {problem.event.company}: {problem.reason}")
    for problem in found.failures:
        report.error(f"claude_failed: {_failure_type(problem.reason)}")
        report.detail(f"Claude failed for {problem.event.company}: {problem.reason}")
    for event in found.not_found:
        report.detail(f"no statement found: {event.company}")
    return found


def _failure_type(reason: str) -> str:
    """Return the error type and HTTP status. The rest of the reason can quote the request."""
    known = FAILURE.match(reason)
    if not known:
        return "web search"
    return f"{known[1]} HTTP {known[2]}" if known[2] else known[1]


def check_statements(
    statements: Iterable[match.Statement], leads: dict[match.LayoffEvent, Lead], report: Report
) -> tuple[list[Candidate], list[match.LayoffEvent]]:
    """Check each statement's page. Return the candidates, and the events that did not pass."""
    candidates: list[Candidate] = []
    refused: list[match.LayoffEvent] = []
    for statement in statements:
        try:
            checked = verify.verify(statement)
        except Exception as error:  # A bug must not lose the other statements.
            report.error("verify_crashed", error)
            continue
        report.counts[checked.status.value] += 1
        if checked.reason:
            report.reasons[f"{checked.status.value}: {checked.reason}"] += 1
        report.detail(
            f"{checked.status.value}: {statement.event.company}, {statement.url} {checked.reason}"
        )
        if checked.status in (verify.Status.VERIFIED, verify.Status.NEEDS_REVIEW):
            candidates.append(to_candidate(leads[statement.event], statement, checked))
        else:
            refused.append(statement.event)
    return candidates, refused


def to_candidate(
    lead: Lead, statement: match.Statement, checked: verify.Verification
) -> Candidate:
    if checked.reason:
        page = f"CHECK: statement page needs review: {checked.reason}."
    else:
        page = f"Statement page verified {checked.checked_at:%Y-%m-%d}: quote and company found."
    lines = [page, *lead.notes]
    if statement.statement_date >= lead.layoff_date:
        # Possible when a notice was filed late.
        lines.insert(1, "CHECK: the statement was made on or after Layoff Date.")
    notes = "\n".join(lines)
    entry = Entry(
        company=lead.company,
        quote=statement.quote,
        speaker=statement.speaker,
        statement_date=statement.statement_date,
        statement_url=statement.url,
        layoff_announced=lead.layoff_announced,
        layoff_date=lead.layoff_date,
        layoff_url=lead.layoff_url,
        layoff_source=lead.layoff_source,
        employees_cut=lead.employees,
        workforce_fraction=lead.workforce_fraction,
    )
    return Candidate(entry, statement.confidence, notes[: airtable.MAX_NOTES_LENGTH])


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
        discover.NEWS,
        discover.COMPANY_STATEMENT,
    )
    return also_reported(lead.layoff_source) not in record.notes and not is_weaker


def submit(
    candidates: list[Candidate], client: AirtableClient | None, today: date, report: Report
) -> list[str]:
    """Create the candidates in Airtable. Return the IDs that it now holds.

    Without a client, as in a dry run, the entry rules are checked and nothing is sent.
    """
    report.counts["candidates"] = len(candidates)
    if not candidates:
        return []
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
        return []
    try:
        result = airtable.create_candidates(candidates, client, today)
    except AirtableError as error:
        report.error("airtable_failed", error)
        # Airtable's errors are safe to show, and say what to fix.
        report.reasons[f"airtable: {error}"] += 1
        return []
    report.counts["created"] = len(result.created)
    report.counts["already_in_airtable"] = len(result.already_present)
    for rejection in result.rejections:
        _refuse(rejection.reason, report)
    return result.created + result.already_present


def _refuse(reason: str, report: Report) -> None:
    report.counts["refused_candidates"] += 1
    report.reasons[f"refused candidate: {reason}"] += 1
    if "candidate_refused" not in report.errors:
        report.error("candidate_refused")


def run_pipeline(report: Report, dry_run: bool = False, seen_path: Path = SEEN_PATH) -> None:
    """Find new candidates. A dry run makes no Airtable calls and changes no files."""
    today = report.started.date()
    # All of these are checked first, before anything is spent.
    client: AirtableClient | None = None
    try:
        if not dry_run:
            cap = config.AIRTABLE_MAX_REQUESTS_PIPELINE
            client = AirtableClient(airtable.read_credentials(), cap)
        seen = read_seen(seen_path)
        match.check_credentials()
    except (AirtableError, match.MatchError, OSError, ValueError) as error:
        report.error("setup_failed", error)
        report.reasons[f"setup: {_setup_problem(error)}"] += 1
        return
    try:
        done = find_candidates(client, seen, today, report)
    finally:
        report.values["airtable_calls"] = client.request_count if client else 0
    if done and not dry_run:
        try:
            write_seen(seen_path, seen | dict.fromkeys(done, today.isoformat()))
        except OSError as error:
            report.error("seen_not_written", error)


def find_candidates(
    client: AirtableClient | None, seen: dict[str, str], today: date, report: Report
) -> list[str]:
    """Run every step. Return the IDs of the layoffs that need no more work."""
    official = collect_leads(today, report)
    matcher = sign_in(report)
    announced = discover_leads(matcher, today, report) if matcher else []
    leads = fold_discoveries(official, announced, seen)
    new = choose_new(leads, seen, report)
    merged: set[str] = set()
    if client:
        in_scope = [lead for lead in leads if lead.is_in_scope]
        merged, held = merge_into_pending(in_scope, new, seen, client, report)
        new = [lead for lead in new if lead.candidate_id not in merged | held]
    note_possible_duplicates(new, seen)
    found = search(matcher, new, report)
    by_event = {lead.event: lead for lead in new}
    # The caps already allow fewer companies than this.
    statements = found.statements[: config.MAX_CANDIDATES_PER_RUN]
    candidates, refused = check_statements(statements, by_event, report)
    done = {*merged, *submit(candidates, client, today, report)}
    # Anything else, such as a failed request, is tried again in the next run.
    settled = [*found.not_found, *(problem.event for problem in found.rejections), *refused]
    done |= {by_event[event].candidate_id for event in settled}
    # An announcement that was folded into a layoff is finished when that layoff is.
    others = [other for lead in leads if lead.candidate_id in done for other in lead.other_ids]
    return sorted((done | set(others)) - seen.keys())


def _setup_problem(error: Exception) -> str:
    """Return a message that is safe to show, or only the error's type."""
    safe = (AirtableError, match.MatchError, public_files.InvalidFileError)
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


# --- The other jobs ---


def run_export(report: Report) -> None:
    """Publish Approved entries and withdraw Rejected ones. Rejections still exit with 1."""
    client: AirtableClient | None = None
    try:
        client = AirtableClient(airtable.read_credentials(), config.AIRTABLE_MAX_REQUESTS_EXPORT)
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
        client = AirtableClient(airtable.read_credentials(), config.AIRTABLE_MAX_REQUESTS_CLEANUP)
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
    options = parser.parse_args(arguments)
    dry_run = getattr(options, "dry_run", False)
    jobs: dict[str, Callable[[Report], None]] = {
        PIPELINE: lambda report: run_pipeline(report, dry_run),
        EXPORT: run_export,
        CLEANUP: run_cleanup,
    }
    report = Report(options.job, datetime.now(UTC))
    try:
        jobs[options.job](report)
    except Exception as error:  # The log must be written, and a traceback could show a name.
        report.error("crashed", error)
        frame = traceback.extract_tb(error.__traceback__)[-1]
        print(f"crashed at {Path(frame.filename).name}:{frame.lineno}", file=sys.stderr)
        if report.is_private:
            traceback.print_exc()
    return finish(report, not dry_run, logs)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

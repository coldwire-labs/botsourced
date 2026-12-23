"""Pipeline entry point: collect, dedup, match, verify, then submit candidates for review.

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
    collect_gdelt,
    collect_warn,
    config,
    export,
    match,
    public_files,
    verify,
)
from src.airtable import AirtableClient, AirtableError, Candidate, Entry, InvalidRecordError
from src.collect_edgar import Filing
from src.collect_gdelt import Article, name_words
from src.collect_warn import Notice
from src.headcount import read_headcount
from src.public_files import CLEANUP, EXPORT, PIPELINE

SEEN_PATH = airtable.REPO / config.SEEN_CSV
LOGS_PATH = airtable.REPO / config.RUN_LOGS
MAX_NOTICES_LISTED = 20
MAX_NEWS_LINKS = 3
FAILURE = re.compile(r"([A-Za-z]+)(?: \(HTTP ([0-9]{3})\))?(?=:|$)")


@dataclass
class Lead:
    """One company's layoff in one month, from an official source."""

    company: str
    layoff_date: date
    layoff_url: str
    layoff_source: str
    employees: int | None
    workforce_fraction: float | None = None
    is_filing_date: bool = False
    # Lines for the reviewer.
    notes: list[str] = field(default_factory=list)
    in_ai_news: bool = False
    # Another official source for the same company and month is big enough.
    other_in_scope: bool = False

    @property
    def candidate_id(self) -> str:
        return airtable.candidate_id(self.company, self.layoff_date)

    @property
    def event(self) -> match.LayoffEvent:
        return match.LayoffEvent(self.company, self.layoff_date, self.is_filing_date)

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
    if len(chosen) > 1:
        notes.append(
            f"CHECK: Employees Cut adds up {len(chosen)} notices from this state, and Layoff "
            "Date is the earliest. Make sure none of them replaces another."
        )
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
        layoff_date=first.layoff_date,
        layoff_url=first.source_url,
        layoff_source="WARN notice",
        employees=_total(chosen),
        notes=notes,
    )


def _total(notices: Iterable[Notice]) -> int:
    return sum(notice.employees for notice in notices)


def _describe_notice(notice: Notice) -> str:
    text = (
        f"- Notice dated {notice.notice_date}: {notice.employees} employees, "
        f"layoff date {notice.layoff_date}"
    )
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
            first.other_in_scope |= lead.is_in_scope
            size = f"{lead.employees} employees" if lead.employees else "no headcount"
            first.notes.append(
                f"CHECK: also in a {lead.layoff_source} dated {lead.layoff_date}, "
                f"{size}: {lead.layoff_url}"
            )
    return merged


def note_possible_duplicates(leads: dict[str, Lead], seen: Iterable[str]) -> None:
    """Flag a company also seen in a nearby month. An 8-K often comes months before a notice."""
    known = {*seen, *leads}
    for lead in leads.values():
        month = lead.layoff_date.year * 12 + lead.layoff_date.month - 1
        for offset in range(-config.DUPLICATE_MONTHS, config.DUPLICATE_MONTHS + 1):
            nearby = date((month + offset) // 12, (month + offset) % 12 + 1, 1)
            if offset and airtable.candidate_id(lead.company, nearby) in known:
                lead.notes.append(
                    f"CHECK: possible duplicate. This company was also seen for {nearby:%Y-%m}."
                )


def add_news(leads: Iterable[Lead], articles: Iterable[Article]) -> None:
    """Add news links for the reviewer. News is never a source, and never sets a field."""
    by_name: defaultdict[tuple[str, ...], list[Article]] = defaultdict(list)
    for article in articles:
        by_name[name_words(article.company)].append(article)
    for lead in leads:
        found = by_name[name_words(lead.company)]
        lead.in_ai_news = any(collect_gdelt.LAYOFF in article.kinds for article in found)
        lead.notes += [
            f"Unverified news lead: {article.url}" for article in found[:MAX_NEWS_LINKS]
        ]


def priority(lead: Lead) -> tuple[bool, bool, int, str]:
    """Order leads for the search: in AI layoff news, then unknown headcount, then the largest."""
    return (
        not lead.in_ai_news,
        lead.employees is not None,
        -(lead.employees or 0),
        lead.candidate_id,
    )


# --- Collecting ---


def collect_leads(today: date, now: datetime, report: Report) -> dict[str, Lead]:
    """Read every source. One that fails is recorded, and the others are kept."""
    leads: list[Lead] = []
    for name, collect in (("edgar", _collect_edgar), ("warn", _collect_warn)):
        try:
            leads += collect(today, report)
        except Exception as error:  # Any error, even a bug, must not lose the other source.
            report.error(f"{name}_failed: {collect_edgar.failure_kind(error)}")
            report.detail(f"{name}: {error}")
    merged = merge_leads(leads, report)
    try:
        add_news(merged.values(), _collect_gdelt(merged.values(), now, report))
    except Exception as error:  # GDELT is a bonus, so nothing about it is an error.
        report.warnings.append(f"gdelt_failed: {type(error).__name__}")
    return merged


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
        report.error(f"warn_failed: {failure.state} {failure.kind}")
        report.detail(f"{failure.state}: {failure.reason}")
    if found.gaps:
        report.warnings.append("warn_gaps")
    for text in (*found.gaps, *(f"skipped {r.source}: {r.reason}" for r in found.rejections)):
        report.detail(text)
    return warn_leads(found.notices)


def _collect_gdelt(leads: Iterable[Lead], now: datetime, report: Report) -> list[Article]:
    start = now - timedelta(days=config.GDELT_LOOKBACK_DAYS)
    found = collect_gdelt.collect(start, now, [lead.company for lead in leads])
    report.counts["gdelt_articles"] = len(found.articles)
    report.counts["gdelt_requests"] = found.request_count
    report.counts["gdelt_warnings"] = len(found.warnings) + len(found.gaps)
    if found.warnings or found.gaps:
        report.warnings.append("gdelt_incomplete")
    for warning in found.warnings:
        report.detail(f"GDELT {warning.query}: {warning.reason}")
    return found.articles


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


def search(leads: list[Lead], report: Report) -> match.MatchResult:
    """Look for a statement for each lead, in order, within the caps in config.py."""
    if not leads:
        return match.MatchResult()
    try:
        # GitHub's token lasts about 5 minutes, so it is fetched just before it is used.
        if "ANTHROPIC_IDENTITY_TOKEN_FILE" in os.environ:
            match.refresh_identity_token()
        found = match.Matcher().match(lead.event for lead in leads)
    except Exception as error:
        report.error("claude_failed", error)
        report.counts["waiting"] = len(leads)
        return match.MatchResult()
    report.values |= {
        "searches": found.searches,
        "input_tokens": found.input_tokens,
        "output_tokens": found.output_tokens,
        "dollars": f"{found.dollars:.4f}",
    }
    report.counts["statements_found"] = len(found.statements)
    report.counts["no_statement"] = len(found.not_found)
    report.counts["invalid_answers"] = len(found.rejections)
    report.counts["claude_failures"] = len(found.failures)
    report.counts["waiting"] = len(found.not_searched)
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
    notes = "\n".join([page, *lead.notes])
    entry = Entry(
        company=lead.company,
        quote=statement.quote,
        speaker=statement.speaker,
        statement_date=statement.statement_date,
        statement_url=statement.url,
        layoff_date=lead.layoff_date,
        layoff_url=lead.layoff_url,
        layoff_source=lead.layoff_source,
        employees_cut=lead.employees,
        workforce_fraction=lead.workforce_fraction,
    )
    return Candidate(entry, statement.confidence, notes[: airtable.MAX_NOTES_LENGTH])


def submit(
    candidates: list[Candidate],
    credentials: airtable.Credentials | None,
    today: date,
    report: Report,
) -> list[str]:
    """Create the candidates in Airtable. Return the IDs that it now holds.

    Without credentials, as in a dry run, the entry rules are checked and nothing is sent.
    """
    report.counts["candidates"] = len(candidates)
    if not candidates:
        return []
    if credentials is None:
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
    client = AirtableClient(credentials, config.AIRTABLE_MAX_REQUESTS_CREATE)
    try:
        result = airtable.create_candidates(candidates, client, today)
    except AirtableError as error:
        report.error("airtable_failed", error)
        # Airtable's errors are safe to show, and say what to fix.
        report.reasons[f"airtable: {error}"] += 1
        return []
    finally:
        report.values["airtable_calls"] = client.request_count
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
    now = report.started
    today = now.date()
    # Both are checked first, before anything is spent.
    try:
        credentials = None if dry_run else airtable.read_credentials()
        seen = read_seen(seen_path)
        match.check_credentials()
    except (AirtableError, match.MatchError, OSError, ValueError) as error:
        report.error("setup_failed", error)
        report.reasons[f"setup: {_setup_problem(error)}"] += 1
        return
    leads = collect_leads(today, now, report)
    new = choose_new(leads, seen, report)
    found = search(new, report)
    by_event = {lead.event: lead for lead in new}
    # The caps already allow fewer companies than this.
    statements = found.statements[: config.MAX_CANDIDATES_PER_RUN]
    candidates, refused = check_statements(statements, by_event, report)
    done = submit(candidates, credentials, today, report)
    # Anything else, such as a failed request, is tried again in the next run.
    settled = [*found.not_found, *(problem.event for problem in found.rejections), *refused]
    done += [by_event[event].candidate_id for event in settled]
    if done and not dry_run:
        try:
            write_seen(seen_path, seen | dict.fromkeys(done, today.isoformat()))
        except OSError as error:
            report.error("seen_not_written", error)


def _setup_problem(error: Exception) -> str:
    """Return a message that is safe to show, or only the error's type."""
    safe = (AirtableError, match.MatchError, public_files.InvalidFileError)
    return str(error) if isinstance(error, safe) else type(error).__name__


def choose_new(leads: dict[str, Lead], seen: dict[str, str], report: Report) -> list[Lead]:
    """Return the leads to search for: in scope and not seen before, the most important first."""
    in_scope = {key: lead for key, lead in leads.items() if lead.is_in_scope}
    new = {key: lead for key, lead in in_scope.items() if key not in seen}
    note_possible_duplicates(new, seen)
    report.counts["layoffs"] = len(leads)
    report.counts["too_small"] = len(leads) - len(in_scope)
    report.counts["already_seen"] = len(in_scope) - len(new)
    report.counts["new_layoffs"] = len(new)
    return sorted(new.values(), key=priority)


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

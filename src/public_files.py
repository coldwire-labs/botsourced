"""Formats of the files that the workflows commit, and the check made before each commit.

These files are public. The commit job has write access to the repo, so it treats the files
from the job before it as untrusted: only the expected paths, each in its exact format.

This module uses the standard library only, because the commit job installs nothing.

    python -m src.public_files JOB ARTIFACT_FOLDER REPO_FOLDER
"""

import csv
import json
import os
import re
import stat
import sys
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path
from typing import Any

from src import config

PIPELINE = "pipeline"
EXPORT = "export"
CLEANUP = "cleanup"
BACKFILL = "backfill"
JOBS = (PIPELINE, EXPORT, CLEANUP, BACKFILL)
# Only prints its log. It is not in JOBS, so the commit job refuses anything from it.
DISCOVERY_TEST = "discovery-test"
# Jobs whose logs count what became of each layoff.
SEARCH_JOBS = (PIPELINE, BACKFILL, DISCOVERY_TEST)

MAX_FILE_BYTES = 20_000_000
FOLDERS = ("data", "logs", config.RUN_LOGS)
# Which data file each job may change, besides its log. Only the export can publish.
DATA_FILES = {
    PIPELINE: config.SEEN_CSV,
    EXPORT: config.ENTRIES_CSV,
    CLEANUP: None,
    BACKFILL: config.SEEN_CSV,
}

CANDIDATE_ID = re.compile(r"[0-9a-f]{32}")
RECORD_ID = re.compile(r"rec[A-Za-z0-9]{14}")
ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
HTTPS_URL = re.compile(r"https://[!-~]+")
WHOLE_NUMBER = re.compile(r"[0-9]{1,7}")
PERCENT = re.compile(r"[0-9]{1,3}\.[0-9]")
DOLLARS = re.compile(r"[0-9]{1,3}\.[0-9]{4}")
# The same characters as in src/export.py.
FORMULA_START = re.compile("[=+\\-@\t\r\uff1d\uff0b\uff0d\uff20]")
# Fixed messages from this project's own code. No @, URL, quote mark or line break.
SAFE_TEXT = re.compile(r"[A-Za-z0-9 _.,:;()%$'/-]{1,400}")

SEEN_HEADER = "Candidate ID,First Seen"
ENTRIES_COLUMNS = (
    config.FIELD_COMPANY,
    config.FIELD_SCOPE,
    config.FIELD_LAYOFF_ANNOUNCED,
    config.FIELD_LAYOFF_DATE,
    config.FIELD_EMPLOYEES,
    config.FIELD_EMPLOYEES_LIMIT,
    config.FIELD_WORKFORCE,
    config.FIELD_WORKFORCE_LIMIT,
    config.FIELD_LAYOFF_URL,
    config.FIELD_LAYOFF_SOURCE,
    config.FIELD_AI_LINK,
    config.FIELD_AI_QUOTE,
    config.FIELD_AI_SPEAKER,
    config.FIELD_AI_DATE,
    config.FIELD_AI_URL,
    config.FIELD_QUOTE,
    config.FIELD_SPEAKER,
    config.FIELD_STATEMENT_DATE,
    config.FIELD_STATEMENT_URL,
    config.FIELD_GAP,
    config.FIELD_CANDIDATE_ID,
)

# What became of the discovery search, in order. Totals only: nothing about a single company.
DISCOVERY_COUNTS = (
    # Before Claude's answer: different pages in the results, then the same pages by kind of site.
    "discovery_results",
    "results_listed",
    "results_wire",
    "results_sec",
    "results_blocked",
    "results_other",
    # Claude's own count of the layoffs that it saw and did not list.
    "left_out_outside_dates",
    "left_out_no_exact_date",
    "left_out_no_size",
    "left_out_too_small",
    "left_out_not_confirmed",
    "left_out_not_one_company",
    "left_out_no_allowed_page",
    # After its answer.
    "discovery_found",
    "discovery_invalid",
    # Leads from the second request that the first one had already given.
    "discovery_repeated",
    "discovery_refused",
    "discovery_unreachable",
    "discovery_unchecked",
    # Leads from other news sites: those that no page we may use confirmed, and what did confirm
    # the others.
    "discovery_unconfirmed",
    "confirmed_sec",
    "confirmed_company",
    "confirmed_outlet",
    "confirmation_searches",
    # Layoffs whose page could not be read, by the kind of page that replaced it.
    "replaced_sec",
    "replaced_company",
    "replaced_wire",
    "replaced_outlet",
    "discovery_leads",
)
# Every number in a pipeline log's "counts". The same rule applies.
COUNTS = (
    "edgar_filings",
    "edgar_skipped",
    "edgar_missing_days",
    "edgar_no_clear_headcount",
    "warn_notices",
    "warn_skipped",
    "warn_gaps",
    *DISCOVERY_COUNTS,
    "unusable_company_names",
    "layoffs",
    "too_small",
    "already_seen",
    "new_layoffs",
    "merged_into_pending",
    "pending_notes_added",
    # Not searched for, because WARN notices are the only source and they are too small.
    "warn_under_250",
    "waiting",
    # Layoffs that an AI evidence search was made for, by main source.
    "searched_sec",
    "searched_discovery",
    "searched_warn",
    "ai_quotes_found",
    "no_ai_quote",
    "invalid_answers",
    "claude_failures",
    # Pages checked for both kinds of quote.
    "verified",
    "needs_review",
    "failed",
    "unreachable",
    # The second check of both kinds of quote.
    "second_check_confirmed",
    "second_check_lowered",
    "second_check_rejected",
    "second_check_unusable",
    "statement_searches",
    "statements_used",
    "candidates",
    "created",
    "already_in_airtable",
    "refused_candidates",
)
COMMON_KEYS = ("job", "started_at", "finished_at", "exit_code", "errors", "warnings")
SEARCH_KEYS = (
    "airtable_calls",
    "counts",
    "reasons",
    "searches",
    "input_tokens",
    "output_tokens",
    "dollars",
)
JOB_KEYS = {
    # Days of SEC filings that need no more work, so that a later run doesn't read them again.
    PIPELINE: (*SEARCH_KEYS, "edgar_days_done"),
    EXPORT: ("airtable_calls", "added", "withdrawn", "rejections", "row_count"),
    CLEANUP: ("airtable_calls", "rejected_deleted", "approved_deleted", "record_count"),
    # The weeks are first days. They say nothing about what was found.
    BACKFILL: (
        *SEARCH_KEYS,
        "mode",
        "weeks_searched",
        "weeks_done",
        "weeks_left",
        "seeds_read",
        "seeds_answered",
    ),
    DISCOVERY_TEST: (
        *(key for key in SEARCH_KEYS if key != "airtable_calls"),
        "plan",
        "window_start",
        "window_end",
        "control",
        "control_reason",
    ),
}
PLANS = ("ai_and_tech", "everything_else")
# What became of the test company, which the log never names.
CONTROL_NOT_RETURNED = "control_not_returned"
CONTROL_REFUSED = "control_refused"
CONTROL_UNCONFIRMED = "control_unconfirmed"
CONTROL_PASSED = "control_passed"
CONTROLS = (CONTROL_NOT_RETURNED, CONTROL_REFUSED, CONTROL_UNCONFIRMED, CONTROL_PASSED)


class InvalidFileError(ValueError):
    """A file must not be committed. The message never quotes the file."""


def _require(condition: object, problem: str) -> None:
    if not condition:
        raise InvalidFileError(problem)


# --- Seen list ---


def parse_seen(text: str) -> dict[str, str]:
    """Return the first-seen date of each Candidate ID, in file order."""
    header, *lines = text.split("\n")
    _require(header == SEEN_HEADER, "line 1: the header is not the expected one")
    _require(lines and lines.pop() == "", "the file doesn't end with a line break")
    seen: dict[str, str] = {}
    for number, line in enumerate(lines, start=2):
        identifier, _, day = line.partition(",")
        _require(CANDIDATE_ID.fullmatch(identifier), f"line {number}: the ID is not valid")
        _require(_is_date(day), f"line {number}: the date is not valid")
        _require(identifier not in seen, f"line {number}: an earlier line has the same ID")
        seen[identifier] = day
    return seen


def format_seen(seen: dict[str, str]) -> str:
    return "".join(f"{line}\n" for line in (SEEN_HEADER, *map(",".join, seen.items())))


def check_seen(text: str, current: str) -> None:
    """Check the seen list. It only ever grows."""
    parse_seen(text)
    _require(text.startswith(current), "lines were changed or removed, not only added")


def _is_date(value: str) -> bool:
    try:
        return bool(ISO_DATE.fullmatch(value) and date.fromisoformat(value))
    except ValueError:
        return False


# --- Entries ---


def check_entries(text: str, current: str) -> None:
    """Check the format of the public record. src/export.py has already checked the content."""
    header, *lines = text.split("\n")
    _require(header == ",".join(ENTRIES_COLUMNS), "line 1: the header is not the expected one")
    _require(lines and lines.pop() == "", "the file doesn't end with a line break")
    seen: set[str] = set()
    for number, line in enumerate(lines, start=2):
        try:
            cells = next(csv.reader([line], strict=True), [])
        except csv.Error:
            raise InvalidFileError(f"line {number}: not valid CSV") from None
        _require(len(cells) == len(ENTRIES_COLUMNS), f"line {number}: wrong number of cells")
        _check_entry(dict(zip(ENTRIES_COLUMNS, cells, strict=True)), f"line {number}")
        identifier = cells[-1]
        _require(identifier not in seen, f"line {number}: an earlier line has the same ID")
        seen.add(identifier)


def _check_entry(row: dict[str, str], place: str) -> None:
    for name, cell in row.items():
        _require(cell.isprintable(), f"{place}: {name} has hidden characters")
        _require(not FORMULA_START.match(cell), f"{place}: {name} could run as a formula")
    tests: dict[str, Callable[[str], object]] = {
        config.FIELD_COMPANY: bool,
        config.FIELD_SCOPE: config.SCOPES.__contains__,
        config.FIELD_LAYOFF_ANNOUNCED: _is_date,
        config.FIELD_LAYOFF_DATE: _is_date,
        config.FIELD_EMPLOYEES: lambda cell: not cell or WHOLE_NUMBER.fullmatch(cell),
        config.FIELD_WORKFORCE: lambda cell: not cell or PERCENT.fullmatch(cell),
        config.FIELD_EMPLOYEES_LIMIT: ("", *config.SIZE_LIMITS).__contains__,
        config.FIELD_WORKFORCE_LIMIT: ("", *config.SIZE_LIMITS).__contains__,
        config.FIELD_LAYOFF_URL: HTTPS_URL.fullmatch,
        config.FIELD_LAYOFF_SOURCE: config.LAYOFF_SOURCES.__contains__,
        config.FIELD_AI_LINK: config.AI_LINKS.__contains__,
        config.FIELD_AI_QUOTE: bool,
        config.FIELD_AI_SPEAKER: bool,
        config.FIELD_AI_DATE: _is_date,
        config.FIELD_AI_URL: HTTPS_URL.fullmatch,
        config.FIELD_CANDIDATE_ID: CANDIDATE_ID.fullmatch,
    }
    # The people-first statement is optional, but never half there.
    statement: dict[str, Callable[[str], object]] = {
        config.FIELD_QUOTE: bool,
        config.FIELD_SPEAKER: bool,
        config.FIELD_STATEMENT_DATE: _is_date,
        config.FIELD_STATEMENT_URL: HTTPS_URL.fullmatch,
        config.FIELD_GAP: WHOLE_NUMBER.fullmatch,
    }
    if any(row[name] for name in statement):
        tests |= statement
    for name, test in tests.items():
        _require(test(row[name]), f"{place}: {name} is not valid")


# --- Run logs ---


def count_names(job: str) -> tuple[str, ...]:
    return DISCOVERY_COUNTS if job == DISCOVERY_TEST else COUNTS


def log_name(job: str, started: datetime) -> str:
    return f"{started:%Y-%m-%dT%H%M%SZ}-{job}.json"


def format_log(log: dict[str, Any]) -> str:
    return json.dumps(log, indent=2) + "\n"


def check_log(text: str, job: str) -> None:
    """Check that a run log has exactly the expected keys, with values that are safe to show."""
    try:
        log = json.loads(text)
        # Also refuses repeated keys, which json.loads would hide.
        same = format_log(log) == text
    except (ValueError, RecursionError):
        raise InvalidFileError("not valid JSON") from None
    _require(same, "not in the format that the pipeline writes")
    _require(isinstance(log, dict), "not a JSON object")
    _require(log.keys() == {*COMMON_KEYS, *JOB_KEYS[job]}, "keys are missing or unexpected")
    _require(log["job"] == job, "job is not the expected one")
    for name, value in log.items():
        _require(_LOG_TESTS.get(name, _is_count)(value), f"{name} is not valid")
    if job in SEARCH_JOBS:
        _require(log["counts"].keys() == {*count_names(job)}, "counts is not valid")


def _is_count(value: Any) -> bool:
    return type(value) is int and 0 <= value < 10**12


def _is_safe(value: Any) -> bool:
    return isinstance(value, str) and bool(SAFE_TEXT.fullmatch(value))


def _is_time(value: Any) -> bool:
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError):
        return False
    return True


def _is_list(test: Callable[[Any], object]) -> Callable[[Any], bool]:
    return lambda value: isinstance(value, list) and all(test(item) for item in value)


def _is_id(value: Any) -> bool:
    return isinstance(value, str) and bool(CANDIDATE_ID.fullmatch(value))


def _is_rejection(value: Any) -> bool:
    return (
        isinstance(value, dict)
        and value.keys() == {"record_id", "reason"}
        and isinstance(value["record_id"], str)
        and bool(RECORD_ID.fullmatch(value["record_id"]))
        and _is_safe(value["reason"])
    )


# Every other value is a whole number.
_LOG_TESTS: dict[str, Callable[[Any], bool]] = {
    "job": _is_safe,
    "started_at": _is_time,
    "finished_at": _is_time,
    "exit_code": lambda value: type(value) is int and value in (0, 1),
    "errors": _is_list(_is_safe),
    "warnings": _is_list(_is_safe),
    "counts": lambda value: isinstance(value, dict) and all(map(_is_count, value.values())),
    "reasons": lambda value: (
        isinstance(value, dict)
        and all(map(_is_safe, value))
        and all(map(_is_count, value.values()))
    ),
    "dollars": lambda value: isinstance(value, str) and bool(DOLLARS.fullmatch(value)),
    "added": _is_list(_is_id),
    "withdrawn": _is_list(_is_id),
    "rejections": _is_list(_is_rejection),
    "mode": lambda value: value in ("weeks", "seeds"),
    "edgar_days_done": _is_list(lambda item: isinstance(item, str) and _is_date(item)),
    # Each of these is empty if the test stopped before it was known.
    "plan": lambda value: value in ("", *PLANS),
    "window_start": lambda value: value == "" or (isinstance(value, str) and _is_date(value)),
    "window_end": lambda value: value == "" or (isinstance(value, str) and _is_date(value)),
    "control": lambda value: value in ("", *CONTROLS),
    "control_reason": lambda value: value == "" or _is_safe(value),
    "weeks_searched": _is_list(lambda item: isinstance(item, str) and _is_date(item)),
    "weeks_done": _is_list(lambda item: isinstance(item, str) and _is_date(item)),
}


# --- The commit job ---


def find_files(folder: Path) -> list[str]:
    """Return the path of every file in a folder. Refuses links and anything unusual."""
    _require(stat.S_ISDIR(folder.lstat().st_mode), "the artifact is not a folder")
    found: list[str] = []
    waiting = [""]
    while waiting:
        parent = waiting.pop()
        with os.scandir(folder / parent) as items:
            for item in items:
                path = f"{parent}/{item.name}".lstrip("/")
                mode = item.stat(follow_symlinks=False).st_mode
                if stat.S_ISDIR(mode) and path in FOLDERS:
                    waiting.append(path)
                elif stat.S_ISREG(mode):
                    found.append(path)
                else:
                    raise InvalidFileError(f"{ascii(path)[:200]} is a link or is not expected")
    return sorted(found)


def check_artifact(job: str, artifact: Path, repo: Path) -> dict[str, bytes]:
    """Return the files to commit. Raises InvalidFileError if any of them is not as expected."""
    log_path = re.compile(
        rf"{re.escape(config.RUN_LOGS)}/[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}T[0-9]{{6}}Z-{job}\.json"
    )
    checks = {config.SEEN_CSV: check_seen, config.ENTRIES_CSV: check_entries}
    files: dict[str, bytes] = {}
    for path in find_files(artifact):
        is_log = log_path.fullmatch(path)
        if not is_log and path != DATA_FILES[job]:
            raise InvalidFileError(f"{ascii(path)[:200]} is not a file the {job} job may change")
        try:
            _require((artifact / path).stat().st_size <= MAX_FILE_BYTES, "the file is too big")
            data = (artifact / path).read_bytes()
            text = data.decode()
            if is_log:
                _require(not os.path.lexists(repo / path), "a log with this name already exists")
                check_log(text, job)
            else:
                checks[path](text, (repo / path).read_bytes().decode())
        except UnicodeDecodeError:
            raise InvalidFileError(f"{path}: not UTF-8") from None
        except InvalidFileError as error:
            raise InvalidFileError(f"{path}: {error}") from None
        files[path] = data
    _require(files, "the artifact is empty")
    return files


def main(arguments: list[str]) -> int:
    """Check an artifact and copy its files into the repo. Copies nothing if any file fails."""
    if len(arguments) != 3 or arguments[0] not in JOBS:
        print("usage: python -m src.public_files JOB ARTIFACT_FOLDER REPO_FOLDER", file=sys.stderr)
        return 2
    job, repo = arguments[0], Path(arguments[2])
    try:
        files = check_artifact(job, Path(arguments[1]), repo)
        for path, data in files.items():
            (repo / path).write_bytes(data)
    except InvalidFileError as error:
        print(f"REFUSED: {error}", file=sys.stderr)
        return 1
    except OSError as error:
        print(f"FAILED: {type(error).__name__}", file=sys.stderr)
        return 1
    print("\n".join(files))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

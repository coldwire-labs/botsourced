"""Export Approved Airtable records to data/entries.csv.

The file is the permanent public record, so it is never rebuilt from Airtable. New Approved
entries go at the end, and a row is removed only when its Airtable record is Rejected. Every
other row stays exactly as it is. If the file has a row this module would not have written, the
export stops and changes nothing.

Run it with: python -m src.export
"""

import csv
import io
import json
import os
import re
import sys
from collections import Counter
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from src import config, limits
from src.airtable import (
    CANDIDATE_ID,
    REPO,
    STATEMENT_FIELDS,
    AirtableClient,
    AirtableError,
    ApprovedRecord,
    Entry,
    InvalidRecordError,
    Rejection,
    ReviewedResult,
    SourcedQuote,
    candidate_id,
    check_entry,
    read_credentials,
    read_reviewed,
)

ENTRIES_PATH = REPO / config.ENTRIES_CSV

COLUMNS = (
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

# A spreadsheet may run a cell that starts with one of these as a formula. The last four are the
# full-width forms of = + - @. Apostrophes before them are matched too, so that restore() can
# always tell an added apostrophe from one that was already there.
FORMULA_START = re.compile("'*[=+\\-@\t\r\uff1d\uff0b\uff0d\uff20]")
WHOLE_NUMBER = re.compile(r"[0-9]{1,7}")
PERCENT = re.compile(r"[0-9]{1,3}\.[0-9]")
ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


class ExportError(Exception):
    """The export stopped without changing the file. The message is safe to log."""


@dataclass
class ExportResult:
    """What changed, for the run log. It never names a company that isn't published."""

    # Candidate IDs, in file order.
    added: list[str] = field(default_factory=list)
    withdrawn: list[str] = field(default_factory=list)
    # Airtable records that could not be used, by record ID.
    rejections: list[Rejection] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    row_count: int = 0
    request_count: int = 0


# --- Cells and lines ---


def neutralize(text: str) -> str:
    """Add an apostrophe if a spreadsheet could read the text as a formula."""
    return f"'{text}" if FORMULA_START.match(text) else text


def restore(cell: str) -> str:
    """Undo neutralize(). The site must apply the same rule before it shows a cell."""
    return cell[1:] if cell.startswith("'") and FORMULA_START.match(cell) else cell


def format_percent(fraction: float) -> str:
    """Return 0.123 as 12.3."""
    percent = Decimal(str(fraction)) * 100
    return str(percent.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def to_cells(record: ApprovedRecord) -> list[str]:
    """Return a record's text in column order. Unknown values are empty."""
    entry = record.entry
    fraction = entry.workforce_fraction
    return [
        entry.company,
        entry.scope,
        entry.layoff_announced.isoformat(),
        entry.layoff_date.isoformat(),
        "" if entry.employees_cut is None else str(entry.employees_cut),
        entry.employees_limit,
        "" if fraction is None else format_percent(fraction),
        entry.workforce_limit,
        entry.layoff_url,
        entry.layoff_source,
        entry.ai_link,
        *_said_cells(entry.ai),
        *(_said_cells(entry.statement) if entry.statement else [""] * 4),
        "" if record.gap_weeks is None else str(record.gap_weeks),
        record.candidate_id,
    ]


def _said_cells(said: SourcedQuote) -> list[str]:
    return [said.quote, said.speaker, said.day.isoformat(), said.url]


def format_line(cells: Iterable[str]) -> str:
    """Return one CSV line, without its line ending."""
    output = io.StringIO()
    csv.writer(output, lineterminator="\n").writerow([neutralize(cell) for cell in cells])
    return output.getvalue().removesuffix("\n")


HEADER = format_line(COLUMNS)


# --- Reading the published file ---


def parse_line(line: str, today: date) -> ApprovedRecord:
    """Read a published row and check it as strictly as a new one."""
    try:
        cells = [restore(cell) for cell in next(csv.reader([line], strict=True), [])]
    except csv.Error:
        raise InvalidRecordError("not valid CSV") from None
    if len(cells) != len(COLUMNS):
        raise InvalidRecordError(f"has {len(cells)} cells, not {len(COLUMNS)}")
    row = dict(zip(COLUMNS, cells, strict=True))
    employees, percent = row[config.FIELD_EMPLOYEES], row[config.FIELD_WORKFORCE]
    if employees and not WHOLE_NUMBER.fullmatch(employees):
        raise InvalidRecordError(f"{config.FIELD_EMPLOYEES} is not a whole number")
    if percent and not PERCENT.fullmatch(percent):
        raise InvalidRecordError(f"{config.FIELD_WORKFORCE} is not a number with one decimal")
    if not CANDIDATE_ID.fullmatch(row[config.FIELD_CANDIDATE_ID]):
        raise InvalidRecordError(f"{config.FIELD_CANDIDATE_ID} is missing or malformed")
    entry = Entry(
        company=row[config.FIELD_COMPANY],
        scope=row[config.FIELD_SCOPE],
        layoff_announced=_parse_date(row, config.FIELD_LAYOFF_ANNOUNCED),
        layoff_date=_parse_date(row, config.FIELD_LAYOFF_DATE),
        layoff_url=row[config.FIELD_LAYOFF_URL],
        layoff_source=row[config.FIELD_LAYOFF_SOURCE],
        ai_link=row[config.FIELD_AI_LINK],
        ai=SourcedQuote(
            row[config.FIELD_AI_QUOTE],
            row[config.FIELD_AI_SPEAKER],
            _parse_date(row, config.FIELD_AI_DATE),
            row[config.FIELD_AI_URL],
        ),
        employees_cut=int(employees) if employees else None,
        workforce_fraction=float(Decimal(percent) / 100) if percent else None,
        statement=_parse_statement(row),
        employees_limit=row[config.FIELD_EMPLOYEES_LIMIT],
        workforce_limit=row[config.FIELD_WORKFORCE_LIMIT],
    )
    check_entry(entry, today)
    said = entry.statement
    gap = (entry.layoff_announced - said.day).days // 7 if said else None
    record = ApprovedRecord(entry, row[config.FIELD_CANDIDATE_ID], gap)
    # Catches a wrong gap, a missing apostrophe and any other difference in format.
    for name, cell, expected in zip(COLUMNS, cells, to_cells(record), strict=True):
        if cell != expected:
            raise InvalidRecordError(f"{name} is not what the export would write")
    if format_line(cells) != line:
        raise InvalidRecordError("quotes or apostrophes are not what the export would write")
    return record


def _parse_statement(row: dict[str, str]) -> SourcedQuote | None:
    """Return the people-first statement. Its four cells are all filled in or all empty."""
    if not any(row[name] for name in STATEMENT_FIELDS):
        return None
    return SourcedQuote(
        row[config.FIELD_QUOTE],
        row[config.FIELD_SPEAKER],
        _parse_date(row, config.FIELD_STATEMENT_DATE),
        row[config.FIELD_STATEMENT_URL],
    )


def _parse_date(row: dict[str, str], name: str) -> date:
    if not ISO_DATE.fullmatch(row[name]):
        raise InvalidRecordError(f"{name} is not YYYY-MM-DD")
    try:
        return date.fromisoformat(row[name])
    except ValueError:
        raise InvalidRecordError(f"{name} does not exist") from None


def read_entries(path: Path, today: date) -> list[ApprovedRecord]:
    """Return the published rows, or stop if any of them is not exactly as expected."""
    try:
        text = path.read_bytes().decode()
    except (OSError, UnicodeDecodeError) as error:
        raise ExportError(f"can't read {config.ENTRIES_CSV}: {type(error).__name__}") from None
    if not text:
        raise ExportError(f"{config.ENTRIES_CSV} is empty. Restore it from git")
    # Every entry is one line: check_text allows no line breaks in a cell.
    header, *lines = text.split("\n")
    if header != HEADER:
        raise ExportError(f"{config.ENTRIES_CSV} line 1: the header is not the expected one")
    if not lines or lines.pop() != "":
        raise ExportError(f"{config.ENTRIES_CSV} doesn't end with a line break")
    records: list[ApprovedRecord] = []
    seen: set[str] = set()
    for number, line in enumerate(lines, start=2):
        try:
            record = parse_line(line, today)
            if record.candidate_id in seen:
                raise InvalidRecordError("an earlier row has the same Candidate ID")
        except ValueError as error:
            raise ExportError(f"{config.ENTRIES_CSV} line {number}: {error}") from None
        seen.add(record.candidate_id)
        records.append(record)
    return records


# --- The export ---


def _month_key(record: ApprovedRecord) -> str:
    """Return the ID that the company and layoff month give now.

    It can differ from the stored one, which is made before a reviewer corrects anything.
    """
    return candidate_id(record.entry.company, record.entry.layoff_date)


def _changed_fields(published: ApprovedRecord, reviewed: ApprovedRecord) -> list[str]:
    pairs = zip(COLUMNS, to_cells(published), to_cells(reviewed), strict=True)
    return [name for name, old, new in pairs if old != new]


def _write_entries(path: Path, records: Iterable[ApprovedRecord]) -> None:
    """Replace the file in one step, so a crash leaves either the old one or the new one."""
    lines = [HEADER, *(format_line(to_cells(record)) for record in records)]
    data = "".join(f"{line}\n" for line in lines).encode()
    # In the same folder, because a rename is a single step only within one disk.
    temporary = path.with_name(f".{path.name}.tmp")
    try:
        with temporary.open("wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    except OSError as error:
        reason = type(error).__name__
        raise ExportError(f"can't write {config.ENTRIES_CSV}: {reason}") from None
    finally:
        temporary.unlink(missing_ok=True)


def export(
    client: AirtableClient, path: Path = ENTRIES_PATH, today: date | None = None
) -> ExportResult:
    """Add new Approved entries and remove Rejected ones. Leaves the file alone if none changed."""
    today = today or datetime.now(UTC).date()
    published = read_entries(path, today)
    reviewed = read_reviewed(client, today)
    result = ExportResult(rejections=list(reviewed.rejections))
    kept = [row for row in published if row.candidate_id not in reviewed.rejected_ids]
    result.withdrawn = [
        row.candidate_id for row in published if row.candidate_id in reviewed.rejected_ids
    ]
    added = _choose_new(kept, reviewed, result)
    result.added = [record.candidate_id for record in added]
    result.row_count = len(kept) + len(added)
    result.request_count = client.request_count
    if result.added or result.withdrawn:
        _write_entries(path, kept + added)
    return result


def _choose_new(
    kept: list[ApprovedRecord], reviewed: ReviewedResult, result: ExportResult
) -> list[ApprovedRecord]:
    """Return the entries to add, in a fixed order. Notes the refused and edited ones."""
    by_id = {row.candidate_id: row for row in kept}
    new: list[ApprovedRecord] = []
    # Airtable doesn't promise an order.
    for record in sorted(reviewed.records, key=lambda r: (r.entry.layoff_date, r.candidate_id)):
        row = by_id.get(record.candidate_id)
        if row is None:
            new.append(record)
        elif changed := _changed_fields(row, record):
            result.warnings.append(
                f"{record.candidate_id} was edited in Airtable after it was published "
                f"({', '.join(changed)}). The published row was not changed"
            )
    published_keys = {_month_key(row) for row in kept}
    uses = Counter(_month_key(record) for record in new)
    chosen: list[ApprovedRecord] = []
    for record in new:
        key = _month_key(record)
        if key in published_keys:
            reason = "a published row has the same company and layoff month"
        elif uses[key] > 1:
            reason = "another Approved record has the same company and layoff month"
        else:
            chosen.append(record)
            continue
        result.rejections.append(Rejection(reviewed.record_ids[record.candidate_id], reason))
    return chosen


def main() -> int:
    """Run the export and print the result as JSON. Exits with 1 if anything needs fixing."""
    client: AirtableClient | None = None
    try:
        cap = limits.load().airtable_max_requests_export
        client = AirtableClient(read_credentials(), cap)
        result = export(client)
    except (AirtableError, ExportError, limits.LimitsError) as error:
        calls = client.request_count if client else 0
        print(f"FAILED: {error}. Airtable calls: {calls}", file=sys.stderr)
        return 1
    print(json.dumps(asdict(result)))
    return 1 if result.rejections else 0


if __name__ == "__main__":
    sys.exit(main())

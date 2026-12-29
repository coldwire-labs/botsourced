"""Tests for src/export.py. No test touches the network. All companies are invented."""

import csv
import io
import json
import os
import random
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from src import airtable, config, export, limits
from src.airtable import Candidate
from tests.test_airtable import (
    BASE,
    ENTRY,
    TODAY,
    TOKEN,
    FakeAirtable,
    block_network,  # noqa: F401 - an autouse fixture
    http_error,
    record_id,
    small,
)

HEADER = (
    "Company,Scope,Layoff Announced,Layoff Date,Employees Cut,Employees Cut Limit,% of Workforce,"
    "% of Workforce Limit,Layoff URL,"
    "Layoff Source,AI Link,AI Quote,AI Speaker,AI Statement Date,AI Statement URL,"
    "Statement Quote,Speaker,Statement Date,Statement URL,Gap (weeks),Candidate ID"
)
ACME_ID = airtable.candidate_id("Acme Rockets Inc", date(2026, 12, 1))
ACME_LINE = (
    "Acme Rockets Inc,US,2026-12-01,2026-12-10,120,,,,https://www.example.com/layoff,WARN notice,"
    'AI cited,We will use AI agents for this work,"Sam Example, CFO",2026-12-02,'
    "https://www.example.com/ai,People are at the heart of everything we do,"
    f'"Jo Example, CEO",2026-06-01,https://www.example.com/statement,26,{ACME_ID}'
)
REAL_EXPORT = export.export


@pytest.fixture
def path(tmp_path: Path) -> Path:
    file = tmp_path / "entries.csv"
    file.write_bytes(f"{HEADER}\n".encode())
    return file


def approved(company: str = "Acme Rockets Inc", **changes: Any) -> dict[str, Any]:
    """Return an Approved record's fields. Changes are made by the reviewer, after creation."""
    entry = replace(ENTRY, company=company)
    fields = airtable.to_fields(Candidate(entry), TODAY) | {"Status": "Approved"} | changes
    announced = date.fromisoformat(fields["Layoff Announced"])
    days = announced - date.fromisoformat(fields["Statement Date"])
    return {"Gap (weeks)": days.days // 7} | fields


def run(path: Path, *rows: dict[str, Any], **options: Any) -> export.ExportResult:
    fake = FakeAirtable(limits.load().airtable_max_requests_export, **options)
    for fields in rows:
        fake.add(fields)
    return export.export(fake.client, path, TODAY)


def ids_in(path: Path) -> list[str]:
    return [row["Candidate ID"] for row in csv.DictReader(io.StringIO(path.read_text()))]


# --- Format ---


def test_the_committed_file_starts_with_the_header() -> None:
    assert export.HEADER == HEADER
    assert export.ENTRIES_PATH.read_bytes().split(b"\n")[0] == HEADER.encode()


def test_the_committed_rows_are_what_the_export_would_write() -> None:
    today = datetime.now(UTC).date()
    for record in export.read_entries(export.ENTRIES_PATH, today):
        assert not record.entry.ai.quote.endswith((",", ";"))


def test_the_old_format_stops_the_export(path: Path) -> None:
    old = HEADER.replace("AI Link,", "Confirmed AI-Related,")
    path.write_text(f"{old}\n")
    with pytest.raises(export.ExportError, match="line 1: the header"):
        run(path, approved())


def test_exact_bytes(path: Path) -> None:
    result = run(path, approved())
    assert path.read_bytes() == f"{HEADER}\n{ACME_LINE}\n".encode()
    assert result == export.ExportResult(added=[ACME_ID], row_count=1, request_count=1)


def test_optional_values(path: Path) -> None:
    fields = approved(**{"% of Workforce": 0.123, "Scope": "Worldwide"})
    statement = ["Statement Quote", "Speaker", "Statement Date", "Statement URL", "Gap (weeks)"]
    for name in ("Employees Cut", *statement):
        del fields[name]
    run(path, fields)
    row = next(csv.DictReader(io.StringIO(path.read_text())))
    assert (row["Employees Cut"], row["% of Workforce"]) == ("", "12.3")
    assert [row[name] for name in statement] == [""] * 5
    assert (row["Scope"], row["AI Link"]) == ("Worldwide", "AI cited")
    assert run(path).row_count == 1  # The row it wrote is one it accepts.


@pytest.mark.parametrize(
    ("fraction", "text"),
    [(0.001, "0.1"), (0.05, "5.0"), (0.12349, "12.3"), (0.1235, "12.4"), (1, "100.0")],
)
def test_percent_has_one_decimal(fraction: float, text: str) -> None:
    assert export.format_percent(fraction) == text


def test_output_is_the_same_on_every_run_and_in_any_order(path: Path) -> None:
    rows = [approved(f"Company {n}", **{"Layoff Date": f"2026-12-{n + 1:02}"}) for n in range(9)]
    random.Random(1).shuffle(rows)
    run(path, *rows)
    first = path.read_bytes()
    dates = [row["Layoff Date"] for row in csv.DictReader(io.StringIO(first.decode()))]
    assert dates == sorted(dates)
    path.write_bytes(f"{HEADER}\n".encode())
    run(path, *reversed(rows))
    assert path.read_bytes() == first


def test_an_unchanged_file_is_not_written(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run(path, approved())
    monkeypatch.setattr(export, "_write_entries", lambda *_: pytest.fail("wrote the file"))
    result = run(path, approved())
    assert (result.added, result.withdrawn, result.row_count) == ([], [], 1)


# --- Text that reads right to left ---


@pytest.mark.parametrize(
    "changes",
    [
        {"Company": "\u202eevil\u202d Corp \u2067abc"},
        {"AI Quote": "right \u202eto left"},
        {"Speaker": "Jo\u200fExample"},
    ],
)
def test_text_direction_controls_are_never_published(path: Path, changes: dict[str, str]) -> None:
    result = run(path, approved() | changes)
    assert "hidden characters" in result.rejections[0].reason
    assert (result.added, ids_in(path)) == ([], [])


def test_a_published_row_with_a_direction_control_stops_the_export(path: Path) -> None:
    path.write_text(f"{HEADER}\n{ACME_LINE.replace('Acme', 'Ac\u202eme', 1)}\n")
    with pytest.raises(export.ExportError, match="line 2: .*hidden characters"):
        run(path)


# --- CSV injection ---


@pytest.mark.parametrize("start", list("=+-@\t\r＝＋－＠"))
def test_formula_starts_are_neutralized_and_restored(start: str) -> None:
    for text in (f"{start}1", f"'{start}1", f"''{start}1"):
        assert export.neutralize(text) == f"'{text}"
        assert export.restore(f"'{text}") == text


@pytest.mark.parametrize("text", ["", "Acme", "'Tis the season", "''", "a=b", "3-2"])
def test_other_text_is_left_alone(text: str) -> None:
    assert export.neutralize(text) == export.restore(text) == text


@pytest.mark.parametrize("name", ["Company", "AI Quote", "Statement Quote", "Speaker"])
def test_no_cell_in_the_file_can_start_a_formula(path: Path, name: str) -> None:
    run(path, approved(**{name: '=HYPERLINK("https://example.com")'}))
    row = next(csv.DictReader(io.StringIO(path.read_text())))
    assert row[name] == '\'=HYPERLINK("https://example.com")'
    assert run(path).row_count == 1


# --- Changes ---


def test_new_rows_go_at_the_end_and_old_ones_stay(path: Path) -> None:
    run(path, approved("Zed Ltd"))
    before = path.read_bytes()
    # Zed has left Airtable, and Acme's layoff is earlier.
    result = run(path, approved(**{"Layoff Date": "2026-11-01"}))
    assert path.read_bytes().startswith(before)
    assert (len(result.added), result.withdrawn, result.row_count) == (1, [], 2)


def test_rejected_entries_are_withdrawn_even_if_otherwise_broken(path: Path) -> None:
    run(path, approved(), approved("Zed Ltd"))
    rejected = {"Status": "Rejected", "Candidate ID": ACME_ID, "Statement Quote": ""}
    result = run(path, rejected)
    assert result.withdrawn == [ACME_ID]
    assert ids_in(path) == [airtable.candidate_id("Zed Ltd", date(2026, 12, 1))]


def test_add_and_withdraw_together(path: Path) -> None:
    run(path, approved())
    result = run(path, approved() | {"Status": "Rejected"}, approved("Zed Ltd"))
    assert (len(result.added), result.withdrawn, result.row_count) == (1, [ACME_ID], 1)
    assert ids_in(path) == result.added


def test_withdrawing_the_last_row_leaves_the_header(path: Path) -> None:
    run(path, approved())
    run(path, approved() | {"Status": "Rejected"})
    assert path.read_bytes() == f"{HEADER}\n".encode()


def test_unpublished_rejected_and_pending_records_change_nothing(path: Path) -> None:
    result = run(path, small("Rejected", 1), small("Pending", 2))
    assert result == export.ExportResult(request_count=1)


def test_a_published_row_stays_if_its_record_is_pending_again(path: Path) -> None:
    run(path, approved())
    assert run(path, approved() | {"Status": "Pending"}).row_count == 1
    assert ids_in(path) == [ACME_ID]


def test_edits_after_publishing_are_reported_and_not_applied(path: Path) -> None:
    run(path, approved())
    before = path.read_bytes()
    result = run(path, approved(**{"Employees Cut": 999, "Speaker": "Secret Name"}))
    assert path.read_bytes() == before
    assert len(result.warnings) == 1
    assert ACME_ID in result.warnings[0] and "(Employees Cut, Speaker)" in result.warnings[0]
    assert "999" not in result.warnings[0] and "Secret" not in result.warnings[0]


# --- Records that fail ---


def test_a_bad_record_is_reported_and_the_rest_go_ahead(path: Path) -> None:
    result = run(path, approved(**{"Speaker": ""}), approved("Zed Ltd"))
    assert [item.source for item in result.rejections] == [record_id(1)]
    assert len(result.added) == 1
    assert "Acme" not in path.read_text() + repr(result)


def test_same_company_and_month_as_a_published_row_is_refused(path: Path) -> None:
    run(path, approved())
    result = run(path, approved(**{"Candidate ID": "a" * 32}))
    assert result.added == []
    assert result.rejections[0].source == record_id(1)
    assert "a published row has the same company" in result.rejections[0].reason


def test_a_withdrawn_entry_can_be_replaced_in_the_same_run(path: Path) -> None:
    run(path, approved())
    corrected = approved(**{"Candidate ID": "a" * 32})
    result = run(path, approved() | {"Status": "Rejected"}, corrected)
    assert (result.withdrawn, result.added) == ([ACME_ID], ["a" * 32])


def test_two_new_records_for_one_company_and_month_are_both_refused(path: Path) -> None:
    result = run(path, approved(), approved(**{"Candidate ID": "a" * 32}))
    assert result.added == []
    assert {item.source for item in result.rejections} == {record_id(1), record_id(2)}


def test_two_approved_records_with_one_id_are_both_refused(path: Path) -> None:
    result = run(path, approved(), approved())
    assert (result.added, len(result.rejections)) == ([], 2)


def test_rejected_wins_over_approved(path: Path) -> None:
    run(path, approved())
    result = run(path, approved(), approved() | {"Status": "Rejected"})
    assert (result.withdrawn, result.added, len(result.rejections)) == ([ACME_ID], [], 1)
    assert ids_in(path) == []


# --- A published file that isn't as expected ---


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "is empty"),
        (HEADER, "doesn't end with a line break"),
        (f"\ufeff{HEADER}\n", "line 1: the header"),
        (f"{HEADER}\r\n", "line 1: the header"),
        (f"{HEADER.replace(',Speaker', ',Name')}\n", "line 1: the header"),
        (f"{HEADER}\n{ACME_LINE}", "doesn't end with a line break"),
        (f"{HEADER}\n{ACME_LINE}\n\n", "line 3: has 0 cells"),
        (f"{HEADER}\n{ACME_LINE},\n", "line 2: has 22 cells"),
        (f"{HEADER}\n{ACME_LINE}\n{ACME_LINE}\n", "line 3: an earlier row has the same"),
        (f'{HEADER}\n"{ACME_LINE}\n', "line 2: not valid CSV"),
    ],
)
def test_a_damaged_file_stops_the_export(path: Path, text: str, message: str) -> None:
    path.write_bytes(text.encode())
    fake = FakeAirtable()
    with pytest.raises(export.ExportError, match=message):
        export.export(fake.client, path, TODAY)
    assert path.read_bytes() == text.encode()
    assert fake.requests == []


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        (ACME_ID, "", "Candidate ID is missing"),
        (ACME_ID, ACME_ID.upper(), "Candidate ID is missing"),
        ("2026-06-01", "6/1/2026", "Statement Date is not YYYY-MM-DD"),
        ("2026-06-01", "2026-02-30", "Statement Date does not exist"),
        ("2026-06-01", "2025-06-01", "over 12 months"),
        (",120,", ',"1,200",', "Employees Cut is not a whole number"),
        (",120,", ",0120,", "Employees Cut is not what"),
        (",120,,,,", ",120,,0.123,,", "% of Workforce is not a number"),
        (",120,,,,", ",120,,999.9,,", "% of workforce is not between"),
        (",120,,,,", ",120,maybe,,,", "Employees Cut Limit is not one of the options"),
        (",120,,,,", ",120,,,up to,", "% of Workforce Limit is set, but there is no number"),
        (",26,", ",25,", "Gap \\(weeks\\) is not what"),
        (",26,", ",27,", "Gap \\(weeks\\) is not what"),  # From Layoff Date.
        (",2026-12-01,", ",,", "Layoff Announced is not YYYY-MM-DD"),
        (",2026-12-01,", ",2026-12-23,", "Layoff Announced is in the future"),
        (",AI cited,", ",ai cited,", "AI link is not one of"),
        (",AI cited,", ",,", "AI link is not one of"),
        (",US,", ",Mars,", "scope is not one of"),
        ("2026-12-02", "2026-08-30", "not within 3 months"),
        ("https://www.example.com/statement", "", "statement: URL is missing"),
        (",26,", ",,", "Gap \\(weeks\\) is not what"),
        ("https://www.example.com/layoff", "javascript:alert(1)", "layoff: URL is not https"),
        ("Acme Rockets Inc", "=Acme Rockets", "quotes or apostrophes"),
        ("Acme Rockets Inc", '"Acme Rockets Inc"', "quotes or apostrophes"),
    ],
)
def test_a_bad_row_stops_the_export(path: Path, old: str, new: str, message: str) -> None:
    line = ACME_LINE.replace(old, new)
    path.write_bytes(f"{HEADER}\n{line}\n".encode())
    before = path.read_bytes()
    with pytest.raises(export.ExportError, match=f"line 2: .*{message}"):
        run(path, approved("Zed Ltd"))
    assert path.read_bytes() == before


def test_a_missing_or_unreadable_file_stops_the_export(path: Path) -> None:
    path.write_bytes(b"\xff")
    with pytest.raises(export.ExportError, match="UnicodeDecodeError"):
        run(path)
    path.unlink()
    with pytest.raises(export.ExportError, match="FileNotFoundError"):
        run(path, approved())
    assert not path.exists()


# --- Failures and limits ---


@pytest.mark.parametrize("step", ["fsync", "replace"])
def test_a_failed_write_keeps_the_old_file(
    path: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    run(path, approved())
    before = path.read_bytes()

    def fail(*args: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, step, fail)
    with pytest.raises(export.ExportError, match="can't write"):
        run(path, approved("Zed Ltd"))
    assert path.read_bytes() == before
    assert list(path.parent.iterdir()) == [path]


def test_a_leftover_temporary_file_is_replaced(path: Path) -> None:
    (path.parent / ".entries.csv.tmp").write_text("half a row")
    run(path, approved())
    assert path.read_text() == f"{HEADER}\n{ACME_LINE}\n"
    assert list(path.parent.iterdir()) == [path]


def test_nothing_is_written_if_a_later_page_fails(path: Path) -> None:
    before = path.read_bytes()
    rows = [approved(f"Company {n}") for n in range(150)]
    with pytest.raises(airtable.AirtableError):
        run(path, *rows, faults=[None, http_error(500), http_error(500)])
    assert path.read_bytes() == before


def test_500_records_fit_in_the_cap_with_one_retry(path: Path) -> None:
    rows = [approved(f"Company {n}") for n in range(500)]
    result = run(path, *rows, faults=[None, http_error(500)])
    assert result.row_count == 500
    assert result.request_count == limits.load().airtable_max_requests_export


def test_the_cap_stops_the_export(path: Path) -> None:
    before = path.read_bytes()
    rows = [approved(f"Company {n}") for n in range(601)]
    with pytest.raises(airtable.RequestLimitError):
        run(path, *rows)
    assert path.read_bytes() == before


# --- The command ---


def run_main(monkeypatch: pytest.MonkeyPatch, path: Path, fake: FakeAirtable) -> int:
    monkeypatch.setattr(export, "read_credentials", lambda: airtable.Credentials(TOKEN, BASE))
    monkeypatch.setattr(export, "AirtableClient", lambda *_: fake.client)
    monkeypatch.setattr(export, "export", lambda client: REAL_EXPORT(client, path, TODAY))
    return export.main()


def test_main_writes_valid_changes_and_exits_1_for_a_bad_record(
    path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeAirtable()
    fake.add(approved())
    assert run_main(monkeypatch, path, fake) == 0
    capsys.readouterr()
    fake.add(approved("Zed Ltd"))
    fake.add(approved("Hidden Co", **{"Speaker": ""}))
    assert run_main(monkeypatch, path, fake) == 1
    output = capsys.readouterr().out
    result = json.loads(output)
    assert (len(result["added"]), result["row_count"]) == (1, 2)
    assert result["rejections"][0]["source"] == record_id(3)
    assert "Hidden" not in output
    assert len(ids_in(path)) == 2


def test_main_reports_failures_without_secrets(
    path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeAirtable(faults=[http_error(401, {"error": TOKEN})])
    assert run_main(monkeypatch, path, fake) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert output.err.startswith("FAILED: list records: HTTP 401")
    assert "Airtable calls: 1" in output.err
    assert TOKEN not in output.err and BASE not in output.err


def test_main_needs_credentials(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("AIRTABLE_TOKEN", raising=False)
    monkeypatch.delenv("AIRTABLE_BASE_ID", raising=False)
    assert export.main() == 1
    assert "AIRTABLE_TOKEN is missing" in capsys.readouterr().err


def test_an_upper_limit_is_published_next_to_its_number(path: Path) -> None:
    change = {"% of Workforce": 0.15, "Employees Cut Limit": "up to"}
    result = run(path, approved(**change, **{"% of Workforce Limit": "less than"}))
    assert len(result.added) == 1
    assert ",120,up to,15.0,less than,https" in path.read_text()
    # Reading the file back accepts what was written.
    assert run(path).row_count == 1

"""Tests for src/xlsx.py."""

import zipfile

import pytest

from src import xlsx
from tests.xlsx_files import MAIN, sheet_xml, workbook, zip_files


def read_cells(cells: str) -> dict[str, xlsx.Cell]:
    sheet = {"xl__worksheets__sheet1.xml": sheet_xml(f'<row r="7">{cells}</row>')}
    rows = xlsx.read_sheets(workbook({"One": [["text"]]}, **sheet), ("One",), 10)["One"]
    assert rows[0][0] == 7
    return rows[0][1]


def refuse(data: bytes, reason: str, max_rows: int = 10) -> None:
    with pytest.raises(xlsx.XlsxError, match=reason):
        xlsx.read_sheets(data, ("One",), max_rows)


def test_reads_named_sheets_only_and_ignores_spaces_in_names() -> None:
    data = workbook({"Other": [["no"]], "One ": [["a & b", None, 2.5], [True, "x"]]})
    assert xlsx.read_sheets(data, ("One",), 10) == {
        "One": [(1, {"A": "a & b", "C": 2.5}), (2, {"A": True, "B": "x"})]
    }


@pytest.mark.parametrize(
    ("cell", "expected"),
    [
        ('<c r="B7" t="inlineStr"><is><t>in</t></is></c>', {"B": "in"}),
        ('<c r="B7" t="inlineStr"><is><r><t>a</t></r><r><t>b</t></r></is></c>', {"B": "ab"}),
        ('<c r="B7" t="str"><v>text</v></c>', {"B": "text"}),
        ('<c r="B7"/>', {}),
        ('<c r="B7" t="e"><v>#N/A</v></c>', {}),
        # Only the stored result of a formula is read.
        ('<c r="B7"><f>1+1</f><v>5</v></c>', {"B": 5.0}),
        ('<c r="B7"><f>1+1</f></c>', {}),
    ],
)
def test_cell_types(cell: str, expected: dict[str, xlsx.Cell]) -> None:
    assert read_cells(cell) == expected


@pytest.mark.parametrize(
    ("cell", "reason"),
    [
        ('<c r="B7" t="s"><v>99</v></c>', "shared string"),
        ('<c r="B7" t="s"><v>-1</v></c>', "shared string"),
        ('<c r="B7"><v>inf</v></c>', "finite"),
        ('<c r="B7"><v>abc</v></c>', "unreadable"),
        ("<c><v>1</v></c>", "reference"),
    ],
)
def test_bad_cells_are_refused(cell: str, reason: str) -> None:
    with pytest.raises(xlsx.XlsxError, match=reason):
        read_cells(cell)


def test_phonetic_hints_are_left_out() -> None:
    strings = f'<sst xmlns="{MAIN}"><si><t>name</t><rPh><t>hint</t></rPh></si></sst>'
    data = workbook({"One": [["x"]]}, **{"xl__sharedStrings.xml": strings})
    assert xlsx.read_sheets(data, ("One",), 10)["One"] == [(1, {"A": "name"})]


@pytest.mark.parametrize("data", [b"", b"<html>blocked</html>", workbook({"One": [["x"]]})[:-60]])
def test_not_a_zip(data: bytes) -> None:
    refuse(data, "unreadable")


def test_damaged_contents() -> None:
    stored = zip_files({"xl/_rels/workbook.xml.rels": "<a>good</a>"}, zipfile.ZIP_STORED)
    refuse(stored.replace(b"good", b"evil"), "unreadable")


def test_missing_sheet() -> None:
    refuse(workbook({"Two": [["x"]]}), "sheet not found: One")


def test_missing_file_in_workbook() -> None:
    refuse(zip_files({"other.xml": "<a/>"}), "workbook has no")


def test_malformed_xml() -> None:
    refuse(workbook({"One": [["x"]]}, **{"xl__workbook.xml": "<workbook>"}), "unreadable")


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_dtd_is_refused_in_any_encoding(encoding: str) -> None:
    text = f'<?xml version="1.0" encoding="{encoding}"?><!DOCTYPE a [<!ENTITY b "c">]><a>&b;</a>'
    files = {"xl__workbook.xml": text.encode(encoding)}
    refuse(workbook({"One": [["x"]]}, **files), "DTD|unreadable")


def test_macros_are_refused() -> None:
    refuse(workbook({"One": [["x"]]}, **{"xl__vbaProject.bin": b"x"}), "macros")


def test_1904_dates_are_refused() -> None:
    text = f'<workbook xmlns="{MAIN}"><workbookPr date1904="1"/></workbook>'
    refuse(workbook({"One": [["x"]]}, **{"xl__workbook.xml": text}), "1904")


def test_unexpected_compression_is_refused() -> None:
    files = {"xl/_rels/workbook.xml.rels": "<a/>"}
    refuse(zip_files(files, zipfile.ZIP_BZIP2), "compression")


def test_row_limit() -> None:
    data = workbook({"One": [["x"], ["y"], ["z"]]})
    assert len(xlsx.read_sheets(data, ("One",), 3)["One"]) == 3
    refuse(data, "more than 2 rows", max_rows=2)


def test_unzipped_size_limit_covers_the_whole_workbook(monkeypatch: pytest.MonkeyPatch) -> None:
    data = workbook({"One": [["x" * 100_000]]})
    assert len(data) < 5_000
    monkeypatch.setattr(xlsx, "MAX_UNZIPPED_BYTES", 100_000)
    refuse(data, "bytes unzipped")


def test_element_and_file_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    data = workbook({"One": [["x"]]})
    monkeypatch.setattr(xlsx, "MAX_ELEMENTS", 5)
    refuse(data, "too many XML elements")
    monkeypatch.setattr(xlsx, "MAX_ZIP_ENTRIES", 2)
    refuse(data, "too many files")

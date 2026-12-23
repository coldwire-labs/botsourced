"""Read cell values from an untrusted XLSX file, using only the standard library.

Only stored values are read. Formulas are never evaluated, and a workbook that
contains macros is refused.
"""

import io
import math
import posixpath
import re
import zipfile
import zlib
from collections.abc import Iterator
from xml.etree import ElementTree

Cell = str | float | bool
# A row number and its non-empty cells by column letter.
Row = tuple[int, dict[str, Cell]]

MAX_ZIP_ENTRIES = 500
MAX_UNZIPPED_BYTES = 50_000_000
MAX_ELEMENTS = 3_000_000
READ_CHARACTERS = 65_536

CELL_REFERENCE = re.compile(r"([A-Z]{1,3})[0-9]{1,7}")
WORKBOOK = "xl/workbook.xml"
RELATIONSHIPS = "xl/_rels/workbook.xml.rels"


class XlsxError(ValueError):
    """The file is not a workbook this reader accepts."""


def read_sheets(data: bytes, names: tuple[str, ...], max_rows: int) -> dict[str, list[Row]]:
    """Return the rows of each named sheet. Spaces around sheet names are ignored."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            return _Workbook(archive, max_rows).read(names)
    except XlsxError:
        raise
    except (
        zipfile.BadZipFile, zlib.error, ElementTree.ParseError,
        EOFError, OSError, RuntimeError, ValueError,
    ) as error:
        raise XlsxError(f"unreadable workbook: {error}") from error


class _Workbook:
    def __init__(self, archive: zipfile.ZipFile, max_rows: int) -> None:
        entries = archive.infolist()
        if len(entries) > MAX_ZIP_ENTRIES:
            raise XlsxError("too many files in the workbook")
        if any(entry.filename.lower().endswith("vbaproject.bin") for entry in entries):
            raise XlsxError("workbook contains macros")
        self._archive = archive
        self._entries = {entry.filename: entry for entry in entries}
        self._max_rows = max_rows
        self._bytes_left = MAX_UNZIPPED_BYTES
        self._elements_left = MAX_ELEMENTS

    def read(self, names: tuple[str, ...]) -> dict[str, list[Row]]:
        targets: dict[str, str] = {}
        strings_path = ""
        for element in self._elements(RELATIONSHIPS):
            if _tag(element) == "Relationship":
                path = posixpath.normpath(posixpath.join("/xl", element.get("Target", "")))
                targets[element.get("Id", "")] = path.lstrip("/")
                if element.get("Type", "").endswith("/sharedStrings"):
                    strings_path = path.lstrip("/")
        paths = self._sheet_paths(targets)
        if missing := [name for name in names if name not in paths]:
            raise XlsxError(f"sheet not found: {', '.join(missing)}")
        strings = self._shared_strings(strings_path) if strings_path else []
        return {name: self._rows(paths[name], strings) for name in names}

    def _sheet_paths(self, targets: dict[str, str]) -> dict[str, str]:
        paths: dict[str, str] = {}
        for element in self._elements(WORKBOOK):
            if _tag(element) == "workbookPr" and element.get("date1904") in ("1", "true"):
                raise XlsxError("workbook uses the 1904 date system")
            if _tag(element) == "sheet":
                relation = next((v for k, v in element.attrib.items() if k.endswith("}id")), "")
                paths[element.get("name", "").strip()] = targets.get(relation, "")
        return paths

    def _shared_strings(self, path: str) -> list[str]:
        strings: list[str] = []
        for element in self._elements(path):
            if _tag(element) == "si":
                strings.append(_text(element))
                element.clear()
        return strings

    def _rows(self, path: str, strings: list[str]) -> list[Row]:
        rows: list[Row] = []
        for element in self._elements(path):
            if _tag(element) != "row":
                continue
            if len(rows) >= self._max_rows:
                raise XlsxError(f"sheet has more than {self._max_rows} rows")
            cells: dict[str, Cell] = {}
            for cell in element:
                if _tag(cell) != "c":
                    continue
                reference = CELL_REFERENCE.fullmatch(cell.get("r", ""))
                if not reference:
                    raise XlsxError("cell has no valid reference")
                value = _cell_value(cell, strings)
                if value is not None and value != "":
                    cells[reference[1]] = value
            number = element.get("r", "")
            is_number = re.fullmatch(r"[0-9]{1,7}", number)
            rows.append((int(number) if is_number else len(rows) + 1, cells))
            element.clear()
        return rows

    def _elements(self, path: str) -> Iterator[ElementTree.Element]:
        """Yield each element of one XML file as it closes."""
        for _, element in ElementTree.iterparse(io.StringIO(self._xml(path))):
            self._elements_left -= 1
            if self._elements_left < 0:
                raise XlsxError("workbook has too many XML elements")
            yield element

    def _xml(self, path: str) -> str:
        entry = self._entries.get(path)
        if entry is None:
            raise XlsxError(f"workbook has no {path or 'sheet file'}")
        if entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise XlsxError("unsupported compression")
        # Count the bytes that come out. The size declared in the file can be false.
        with self._archive.open(entry) as file:
            data = file.read(self._bytes_left + 1)
        self._bytes_left -= len(data)
        if self._bytes_left < 0:
            raise XlsxError(f"workbook is over {MAX_UNZIPPED_BYTES} bytes unzipped")
        # Decoding here, not in the parser, means no other encoding can hide a DTD.
        text = data.decode("utf-8-sig")
        if "<!DOCTYPE" in text:
            raise XlsxError("workbook contains a DTD")
        return text


def _tag(element: ElementTree.Element) -> str:
    return element.tag.rpartition("}")[2]


def _text(element: ElementTree.Element) -> str:
    """Join the text of a string item, leaving out phonetic hints."""
    parts: list[str] = []
    for child in element:
        if _tag(child) == "t":
            parts.append(child.text or "")
        elif _tag(child) == "r":
            parts.extend(run.text or "" for run in child if _tag(run) == "t")
    return "".join(parts)


def _cell_value(cell: ElementTree.Element, strings: list[str]) -> Cell | None:
    kind = cell.get("t", "n")
    if kind == "inlineStr":
        return next((_text(child) for child in cell if _tag(child) == "is"), None)
    value = next((child.text for child in cell if _tag(child) == "v"), None)
    if not value or kind == "e":
        return None
    if kind == "s":
        if not re.fullmatch(r"[0-9]{1,9}", value) or int(value) >= len(strings):
            raise XlsxError("cell points to a missing shared string")
        return strings[int(value)]
    if kind == "b":
        return value == "1"
    if kind == "n":
        number = float(value)
        if not math.isfinite(number):
            raise XlsxError("cell number is not finite")
        return number
    return value

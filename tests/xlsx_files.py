"""Builds small XLSX files for tests."""

import io
import zipfile
from datetime import date
from typing import Any
from xml.sax.saxutils import escape, quoteattr

MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
RELATIONS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def workbook(sheets: dict[str, list[list[Any]]], **replaced_files: str | bytes) -> bytes:
    """Return a workbook. Replace a file inside it by name, with "/" written as "__"."""
    strings: list[str] = []
    files: dict[str, str | bytes] = {}
    names = links = ""
    for number, (name, rows) in enumerate(sheets.items(), 1):
        names += f'<sheet name={quoteattr(name)} sheetId="{number}" r:id="rId{number}"/>'
        links += (
            f'<Relationship Id="rId{number}" Type="{RELATIONS}/worksheet" '
            f'Target="worksheets/sheet{number}.xml"/>'
        )
        body = "".join(_row(index, row, strings) for index, row in enumerate(rows, 1))
        files[f"xl/worksheets/sheet{number}.xml"] = sheet_xml(body)
    links += f'<Relationship Id="s" Type="{RELATIONS}/sharedStrings" Target="/xl/sharedStrings.xml"/>'
    files["xl/workbook.xml"] = (
        f'<workbook xmlns="{MAIN}" xmlns:r="{RELATIONS}"><sheets>{names}</sheets></workbook>'
    )
    files["xl/_rels/workbook.xml.rels"] = f"<Relationships>{links}</Relationships>"
    items = "".join(f"<si><t>{escape(text)}</t></si>" for text in strings)
    files["xl/sharedStrings.xml"] = f'<sst xmlns="{MAIN}">{items}</sst>'
    files.update({name.replace("__", "/"): data for name, data in replaced_files.items()})
    return zip_files(files)


def zip_files(files: dict[str, str | bytes], compression: int = zipfile.ZIP_DEFLATED) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return output.getvalue()


def sheet_xml(rows: str) -> str:
    return f'<worksheet xmlns="{MAIN}"><sheetData>{rows}</sheetData></worksheet>'


def _row(number: int, values: list[Any], strings: list[str]) -> str:
    cells = ""
    for column, value in enumerate(values):
        reference = f"{chr(65 + column)}{number}"
        if value is None:
            continue
        if isinstance(value, bool):
            cells += f'<c r="{reference}" t="b"><v>{int(value)}</v></c>'
        elif isinstance(value, str):
            strings.append(value)
            cells += f'<c r="{reference}" t="s"><v>{len(strings) - 1}</v></c>'
        else:
            if isinstance(value, date):
                value = (value - date(1899, 12, 30)).days
            cells += f'<c r="{reference}"><v>{value}</v></c>'
    return f'<row r="{number}">{cells}</row>'

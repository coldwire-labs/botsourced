"""Checks on the public site's files. tests/site.test.mjs tests what its code does."""

import json
import re
import struct
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest

from src import config, export

SITE = Path(__file__).resolve().parent.parent / "site"
LOGO = "coldwire-logo.png"
FILES = {path.name: path.read_text() for path in SITE.iterdir() if path.name != LOGO}
SCRIPTS = ("app.js", "data.mjs")
LINKS = {
    "https://coldwirelabs.com",
    "https://github.com/coldwire-labs/botsourced/blob/main/docs/METHOD.md",
    "mailto:corrections@coldwirelabs.com",
    "entries.csv",
}
POLICY = {
    "default-src 'none'",
    "script-src 'self'",
    "style-src 'self'",
    "img-src 'self'",
    "connect-src 'self'",
    "base-uri 'none'",
    "form-action 'none'",
    "require-trusted-types-for 'script'",
    "trusted-types 'none'",
}


class Page(HTMLParser):
    """Keeps every tag with its attributes, and any text inside a script or style."""

    def __init__(self) -> None:
        super().__init__()
        self.tags: list[tuple[str, dict[str, str | None]]] = []
        self.inline = ""
        self.text = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append((tag, dict(attrs)))

    def handle_data(self, data: str) -> None:
        if self.tags and self.tags[-1][0] in ("script", "style"):
            self.inline += data.strip()
        self.text += data


@pytest.fixture
def page() -> Page:
    parsed = Page()
    parsed.feed(FILES["index.html"])
    return parsed


def test_only_the_expected_files_are_published() -> None:
    expected = {"index.html", "style.css", "favicon.svg", LOGO, *SCRIPTS}
    assert {path.name for path in SITE.iterdir()} == expected


def test_the_logo_is_small_and_has_no_metadata() -> None:
    data = (SITE / LOGO).read_bytes()
    assert data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) < 20_000
    assert struct.unpack(">II", data[16:24]) == (96, 96)
    kinds, position = [], 8
    while position < len(data):
        length, kind = struct.unpack(">I4s", data[position : position + 8])
        kinds.append(kind)
        position += 12 + length
    assert set(kinds) == {b"IHDR", b"IDAT", b"IEND"} and position == len(data)


def test_the_only_picture_is_the_logo_in_its_link(page: Page) -> None:
    images = [number for number, (tag, _) in enumerate(page.tags) if tag == "img"]
    assert len(images) == 1
    size = {"width": "32", "height": "32"}
    assert page.tags[images[0]][1] == {"src": LOGO, "alt": "Coldwire Labs"} | size
    link = {"class": "brand", "href": "https://coldwirelabs.com", "rel": "noopener noreferrer"}
    assert page.tags[images[0] - 1] == ("a", link)


def test_the_content_policy_comes_first_and_is_strict(page: Page) -> None:
    metas = [attributes for tag, attributes in page.tags if tag == "meta"]
    assert metas[0] == {"charset": "utf-8"}
    assert metas[1]["http-equiv"] == "Content-Security-Policy"
    assert set((metas[1]["content"] or "").split("; ")) == POLICY


def test_nothing_is_inline_or_from_another_site(page: Page) -> None:
    assert page.inline == ""
    for tag, attributes in page.tags:
        assert not [name for name in attributes if name.startswith("on") or name == "style"], tag
        assert tag not in ("iframe", "object", "embed", "base", "form"), tag
        if tag in ("script", "link"):
            assert (attributes.get("src") or attributes.get("href")) in FILES
    assert {attributes["href"] for tag, attributes in page.tags if tag == "a"} == LINKS
    assert not re.search(r"@import|url\(|https?:", FILES["style.css"])
    # The one address in the image is the name of the SVG format. Nothing is fetched from it.
    assert FILES["favicon.svg"].count("http") == 1 and "<script" not in FILES["favicon.svg"]


@pytest.mark.parametrize("name", SCRIPTS)
def test_the_scripts_never_make_html_or_leave_traces(name: str) -> None:
    text = FILES[name]
    unsafe = r"innerHTML|outerHTML|insertAdjacent|document\.write|DOMParser|\beval\b|\bFunction\("
    traces = r"cookie|localStorage|sessionStorage|indexedDB|sendBeacon|XMLHttp|WebSocket"
    assert not re.search(f"{unsafe}|{traces}", text)
    assert not re.search(r"https?://", text)
    assert set(re.findall(r'from "([^"]+)"', text)) <= {"./data.mjs"}


def test_the_page_says_what_it_must(page: Page) -> None:
    text = " ".join(page.text.split())
    assert config.PROJECT_NAME in text
    assert "We show what each company said. We don’t claim AI caused any layoff." in text
    assert "Checked twice a day." in text and "A Coldwire Labs project" in text
    assert "Candidate ID" not in FILES["app.js"] and "Reviewer Notes" not in FILES["app.js"]


def test_the_site_knows_the_columns_of_the_export() -> None:
    columns = FILES["data.mjs"].split("const COLUMNS = [")[1].split("];")[0]
    not_shown = {config.FIELD_LAYOFF_DATE, config.FIELD_CANDIDATE_ID}
    assert re.findall(r'"([^"]+)"', columns) == [c for c in export.COLUMNS if c not in not_shown]


def test_python_and_the_site_share_the_apostrophe_cases() -> None:
    cases = json.loads((SITE.parent / "tests/apostrophe_cases.json").read_text())
    for cell, text in cases:
        assert export.restore(cell) == text
        assert export.neutralize(text) == cell


def test_the_gathered_files_are_only_the_site_and_the_data(tmp_path: Path) -> None:
    """Runs the workflow's own script on this repo."""
    workflow = (SITE.parent / ".github/workflows/pages.yml").read_text()
    script = workflow.split("- name: Gather the files\n        run: |\n")[1].split("\n\n")[0]
    subprocess.run(
        ["bash", "-e", "-c", script], cwd=SITE.parent, env={"RUNNER_TEMP": str(tmp_path), "PATH": "/usr/bin:/bin"},
        check=True,
    )  # fmt: skip
    assert {path.name for path in (tmp_path / "site").iterdir()} == {*FILES, LOGO, "entries.csv", "updated.txt"}
    assert re.fullmatch(r"\d{4}-\d\d-\d\d\n", (tmp_path / "site/updated.txt").read_text())


def test_the_site_accepts_the_same_layoff_sources_as_the_export() -> None:
    match = re.search(r"^const SOURCES = (\[.*\]);$", FILES["data.mjs"], re.MULTILINE)
    assert match and sorted(json.loads(match[1])) == sorted(config.LAYOFF_SOURCES)

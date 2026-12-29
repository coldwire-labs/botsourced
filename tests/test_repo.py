"""Checks that private files and details stay out of this public repo."""

import re
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
PRIVATE = re.compile(r"(?:.*/)?CLAUDE(?:\.local)?\.md|\.claude/.*|ops/.*|docs/SETUP\.md|\.env(?:\.local)?")
EMAIL = re.compile(r"[\w.%+-]+@[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}\b", re.IGNORECASE)
# Our contact, the commit bot, and addresses that belong to nobody.
ALLOWED_EMAIL = re.compile(
    r"corrections@coldwirelabs\.com|41898282\+github-actions(?:\[bot\])?@users\.noreply\.github\.com"
    r"|\w+@(?:[\w-]+\.)*example\.com|user@(?:edd\.ca|fortress\.wa)\.gov|@?pytest\..*"
)
SECRET = re.compile(
    r"\b(?:pat[A-Za-z0-9]{14}\.[0-9a-f]{20}|gh[a-z]_[A-Za-z0-9]{20}|github_pat_\w{20}|sk-ant-\w+"
    r"|(?:fdrl|svac|wrkspc|fdis)_[0-9]\w{10,})|[\w-]+\.[\w-]+\.workers\.dev\b"
)
SVG_SCRIPT = re.compile(r"<\s*(?:\w+:)?(?:script|foreignObject)\b", re.IGNORECASE)
SVG_OUTSIDE = re.compile(r"url\(\s*['\"]?\s*(?!['\"#\s])|@import", re.IGNORECASE)
AIRTABLE_ID = re.compile(r"\b(?:app|tbl|viw|fld)(?=[A-Za-z]*[0-9])[A-Za-z0-9]{14}\b")


def tracked() -> list[str]:
    command = ["git", "ls-files", "-z"]
    result = subprocess.run(command, cwd=REPO, check=True, capture_output=True, text=True)
    return [name for name in result.stdout.split("\0") if name and (REPO / name).exists()]


def test_private_files_are_not_tracked() -> None:
    assert [name for name in tracked() if PRIVATE.fullmatch(name)] == []


@pytest.mark.parametrize("name", ["CLAUDE.md", ".claude/x", "ops/COSTS.md", "docs/SETUP.md", ".env"])
def test_private_files_are_ignored(name: str) -> None:
    command = ["git", "check-ignore", "-q", "--no-index", name]
    assert subprocess.run(command, cwd=REPO, check=False).returncode == 0


def test_no_private_details_in_tracked_files() -> None:
    found = []
    for name in tracked():
        text = (REPO / name).read_text(errors="replace")
        emails = (m[0] for m in EMAIL.finditer(text) if not name.startswith("requirements"))
        found += [(name, email) for email in emails if not ALLOWED_EMAIL.fullmatch(email)]
        found += [(name, match[0][:8]) for match in SECRET.finditer(text)]
        ids = (match[0] for match in AIRTABLE_ID.finditer(text))
        found += [(name, value[:5]) for value in ids if "FAKE" not in value]
    assert found == []


def test_links_in_the_docs_work() -> None:
    for name in ("README.md", "CONTRIBUTING.md", "CORRECTIONS.md", "SECURITY.md", "docs/METHOD.md"):
        path = REPO / name
        for link in re.findall(r"\]\(([^)#]+)", path.read_text()):
            assert link.startswith("https://") or (path.parent / link).exists(), (name, link)


def svg_problems(text: str) -> list[str]:
    """Return what could run code in an SVG or load something from outside it."""
    problems = [match[0] for match in (*SVG_SCRIPT.finditer(text), *SVG_OUTSIDE.finditer(text))]
    for element in ET.fromstring(text).iter():
        for name, value in element.attrib.items():
            local = name.rsplit("}")[-1].lower()  # ElementTree writes xlink:href as {...}href.
            if local.startswith("on") or (local in ("href", "src") and not value.startswith("#")):
                problems.append(f"{local}={value}")
    return problems


def test_svg_files_run_nothing_and_load_nothing() -> None:
    files = [*(REPO / "docs/images").rglob("*.svg"), *(REPO / "site").rglob("*.svg")]
    assert {"how-it-works.svg", "architecture.svg", "favicon.svg"} <= {path.name for path in files}
    for path in files:
        assert svg_problems(path.read_text()) == [], path.name


@pytest.mark.parametrize(
    "content",
    [
        "<script>1</script>",
        "<foreignObject/>",
        '<rect onclick="x()"/>',
        '<image href="https://example.com/a.png"/>',
        '<image href="data:image/png;base64,AAAA"/>',
        '<a xmlns:xlink="http://www.w3.org/1999/xlink" xlink:href="https://example.com"/>',
        '<rect fill="url(https://example.com/a)"/>',
        "<style>text { src: url( 'https://example.com/f' ) }</style>",
        "<style>@import 'https://example.com/a.css';</style>",
    ],
)
def test_an_unsafe_svg_is_noticed(content: str) -> None:
    assert svg_problems(f'<svg xmlns="http://www.w3.org/2000/svg">{content}</svg>')


def test_an_svg_may_refer_to_itself() -> None:
    content = '<use href="#a"/><rect fill="url(#b)"/>'
    assert svg_problems(f'<svg xmlns="http://www.w3.org/2000/svg">{content}</svg>') == []

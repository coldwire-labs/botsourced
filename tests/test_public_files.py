"""Tests for src/public_files.py, the check made before each commit."""

import ast
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from src import config, export, public_files
from src.public_files import CLEANUP, EXPORT, PIPELINE, SEARCH_JOBS, InvalidFileError

ID = "a" * 32
OTHER_ID = "b" * 32
SEEN = f"{public_files.SEEN_HEADER}\n"
ENTRIES = ",".join(public_files.ENTRIES_COLUMNS) + "\n"
ROW = [
    "Acme Rockets Inc",
    "US",
    "2026-12-01",
    "2026-12-10",
    "120",
    "up to",
    "12.3",
    "",
    "https://www.example.com/layoff",
    "WARN notice",
    "AI cited",
    "We will use AI agents for this work",
    "Sam Example, CFO",
    "2026-12-02",
    "https://www.example.com/ai",
    "People come first",
    "Jo Example, CEO",
    "2026-06-01",
    "https://www.example.com/statement",
    "26",
    ID,
]
LOG_PATHS = {job: f"logs/runs/2026-12-23T121700Z-{job}.json" for job in public_files.JOBS}


def log(job: str, /, **changes: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "job": job,
        "started_at": "2026-12-23T12:17:00Z",
        "finished_at": "2026-12-23T12:30:00Z",
        "exit_code": 0,
        "errors": [],
        "warnings": [],
    } | dict.fromkeys(public_files.JOB_KEYS[job], 0)
    if job in SEARCH_JOBS:
        counts = dict.fromkeys(public_files.COUNTS, 0)
        values |= {"counts": counts, "reasons": {}, "dollars": "0.1200"}
    if job == public_files.BACKFILL:
        weeks = ["2026-12-17"]
        values |= {"mode": "weeks", "weeks_searched": weeks, "weeks_done": weeks}
    if job == PIPELINE:
        values |= {"edgar_days_done": ["2026-12-22"]}
    if job == EXPORT:
        values |= {"added": [ID], "withdrawn": [], "rejections": []}
    return values | changes


def write(root: Path, path: str, text: str) -> None:
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_bytes(text.encode())


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    write(tmp_path, "repo/data/seen.csv", SEEN)
    write(tmp_path, "repo/data/entries.csv", ENTRIES)
    (tmp_path / "repo/logs/runs").mkdir(parents=True)
    return tmp_path / "repo"


@pytest.fixture
def artifact(tmp_path: Path) -> Path:
    write(tmp_path, f"artifact/{LOG_PATHS[PIPELINE]}", public_files.format_log(log(PIPELINE)))
    return tmp_path / "artifact"


def refused(job: str, artifact: Path, repo: Path) -> str:
    with pytest.raises(InvalidFileError) as caught:
        public_files.check_artifact(job, artifact, repo)
    return str(caught.value)


def test_uses_the_standard_library_only() -> None:
    """The commit job installs nothing, so neither module may need a package."""
    for name in ("public_files", "config"):
        tree = ast.parse(Path(f"src/{name}.py").read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                modules = [node.module or ""]
            elif isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            else:
                continue
            for module in modules:
                assert module == "src" or module.split(".")[0] in sys.stdlib_module_names


def test_formats_match_the_export_and_the_committed_files() -> None:
    assert public_files.ENTRIES_COLUMNS == export.COLUMNS
    entries = Path(config.ENTRIES_CSV).read_bytes().decode()
    public_files.check_entries(entries, entries)
    public_files.parse_seen(Path(config.SEEN_CSV).read_bytes().decode())


def test_copies_valid_files(artifact: Path, repo: Path) -> None:
    write(artifact, "data/seen.csv", f"{SEEN}{ID},2026-12-23\n")
    assert public_files.main([PIPELINE, str(artifact), str(repo)]) == 0
    assert (repo / "data/seen.csv").read_text() == f"{SEEN}{ID},2026-12-23\n"
    assert (repo / LOG_PATHS[PIPELINE]).exists()


@pytest.mark.parametrize(
    "path",
    [
        "src/run.py",
        ".github/workflows/pipeline.yml",
        "data/other.csv",
        "data/.seen.csv.tmp",
        "logs/runs/notes.txt",
        "logs/runs/2026-12-23T121700Z-export.json",
        "logs/runs/deeper/2026-12-23T121700Z-pipeline.json",
        "logs/2026-12-23T121700Z-pipeline.json",
        # Only the export may publish.
        "data/entries.csv",
    ],
)
def test_refuses_any_other_path_and_copies_nothing(path: str, artifact: Path, repo: Path) -> None:
    write(artifact, path, ENTRIES)
    refused(PIPELINE, artifact, repo)
    assert public_files.main([PIPELINE, str(artifact), str(repo)]) == 1
    assert not (repo / LOG_PATHS[PIPELINE]).exists()


def test_only_the_pipeline_may_change_the_seen_list(tmp_path: Path, repo: Path) -> None:
    for job in (EXPORT, CLEANUP):
        write(tmp_path, f"{job}/data/seen.csv", SEEN)
        assert "may change" in refused(job, tmp_path / job, repo)


def test_refuses_links(artifact: Path, repo: Path, tmp_path: Path) -> None:
    write(tmp_path, "outside/seen.csv", SEEN)
    (artifact / "data").symlink_to(tmp_path / "outside")
    assert "is a link" in refused(PIPELINE, artifact, repo)
    (artifact / "data").unlink()
    (artifact / "data").mkdir()
    (artifact / "data/seen.csv").symlink_to(tmp_path / "outside/seen.csv")
    assert "is a link" in refused(PIPELINE, artifact, repo)


def test_refuses_an_artifact_that_is_a_link_or_empty(
    artifact: Path, repo: Path, tmp_path: Path
) -> None:
    (tmp_path / "link").symlink_to(artifact)
    assert "not a folder" in refused(PIPELINE, tmp_path / "link", repo)
    (tmp_path / "empty").mkdir()
    assert "empty" in refused(PIPELINE, tmp_path / "empty", repo)


def test_refuses_to_replace_a_log(artifact: Path, repo: Path) -> None:
    write(repo, LOG_PATHS[PIPELINE], "{}")
    assert "already exists" in refused(PIPELINE, artifact, repo)


@pytest.mark.parametrize(
    "text",
    [
        "",
        SEEN.rstrip("\n"),
        "Candidate ID,Company\n",
        f"{SEEN}{ID},2026-02-30\n",
        f"{SEEN}{ID}\n",
        f"{SEEN}{ID},2026-12-23,Acme\n",
        f"{SEEN}Acme,2026-12-23\n",
        f"{SEEN}{ID},2026-12-23\r\n",
        f"{SEEN}{ID},2026-12-23\n{ID},2026-12-24\n",
    ],
)
def test_refuses_a_malformed_seen_list(text: str) -> None:
    with pytest.raises(InvalidFileError):
        public_files.parse_seen(text)


def test_the_seen_list_only_grows(artifact: Path, repo: Path) -> None:
    write(repo, "data/seen.csv", f"{SEEN}{ID},2026-12-22\n")
    write(artifact, "data/seen.csv", f"{SEEN}{OTHER_ID},2026-12-23\n")
    assert "not only added" in refused(PIPELINE, artifact, repo)


def entry_line(**changes: str) -> str:
    row = dict(zip(public_files.ENTRIES_COLUMNS, ROW, strict=True)) | changes
    return export.format_line(row.values()) + "\n"


def test_accepts_entries_that_the_export_writes(tmp_path: Path, repo: Path) -> None:
    write(tmp_path, "out/data/entries.csv", ENTRIES + entry_line(Company="=Acme"))
    assert public_files.check_artifact(EXPORT, tmp_path / "out", repo)


def test_the_people_first_statement_is_optional_but_never_half_there() -> None:
    names = ("Statement Quote", "Speaker", "Statement Date", "Statement URL", "Gap (weeks)")
    public_files.check_entries(ENTRIES + entry_line(**dict.fromkeys(names, "")), "")
    for name in names:
        with pytest.raises(InvalidFileError):
            public_files.check_entries(ENTRIES + entry_line(**{name: ""}), "")


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Company\n",
        ENTRIES + "Acme\n",
        ENTRIES + '"Acme\n',
        ENTRIES + entry_line().replace("Acme Rockets Inc", "=Acme()"),
        ENTRIES + entry_line() * 2,
        ENTRIES + entry_line(**{"Company": ""}),
        ENTRIES + entry_line(**{"Statement URL": "http://www.example.com/"}),
        ENTRIES + entry_line(**{"Layoff URL": "javascript:alert(1)"}),
        ENTRIES + entry_line(**{"AI Statement URL": "x"}),
        ENTRIES + entry_line(**{"Statement Date": "June 1"}),
        ENTRIES + entry_line(**{"Layoff Announced": ""}),
        ENTRIES + entry_line(**{"Employees Cut": "1,200"}),
        ENTRIES + entry_line(**{"Layoff Source": "Rumor"}),
        ENTRIES + entry_line(**{"Scope": ""}),
        ENTRIES + entry_line(**{"AI Link": "AI caused"}),
        ENTRIES + entry_line(**{"AI Quote": ""}),
        ENTRIES + entry_line(**{"AI Statement Date": ""}),
        ENTRIES + entry_line(**{"Candidate ID": "1"}),
        ENTRIES + entry_line(**{"Speaker": "Jo\u202eExample"}),
    ],
)
def test_refuses_malformed_entries(text: str) -> None:
    with pytest.raises(InvalidFileError):
        public_files.check_entries(text, "")


@pytest.mark.parametrize("job", public_files.JOBS)
def test_accepts_each_kind_of_log(job: str) -> None:
    public_files.check_log(public_files.format_log(log(job)), job)


@pytest.mark.parametrize(
    "changes",
    [
        {"company": "Acme"},
        {"job": EXPORT},
        {"exit_code": 2},
        {"exit_code": True},
        {"started_at": "today"},
        {"errors": "none"},
        {"errors": ["see https://example.com/?a=b"]},
        {"warnings": ["two\nlines"]},
        {"airtable_calls": -1},
        {"searches": "3"},
        {"dollars": 0.12},
        {"counts": {"Acme": 1}},
        {"edgar_days_done": ["Acme"]},
        {"reasons": {"<b>": 1}},
        {"reasons": {"fine": "Acme"}},
    ],
)
def test_refuses_an_unexpected_log(changes: dict[str, Any]) -> None:
    with pytest.raises(InvalidFileError):
        public_files.check_log(public_files.format_log(log(PIPELINE, **changes)), PIPELINE)


def test_refuses_missing_and_repeated_keys_and_other_json() -> None:
    values = log(CLEANUP)
    del values["record_count"]
    text = public_files.format_log(log(CLEANUP))
    for bad in (
        public_files.format_log(values),
        text.replace('  "job"', '  "job": "Acme",\n  "job"', 1),
        json.dumps(log(CLEANUP)),
        "[]\n",
        "not JSON",
    ):
        with pytest.raises(InvalidFileError):
            public_files.check_log(bad, CLEANUP)


def test_rejections_hold_only_a_record_id_and_a_reason() -> None:
    good = {"record_id": "rec" + "0" * 14, "reason": "status is not Approved"}
    public_files.check_log(public_files.format_log(log(EXPORT, rejections=[good])), EXPORT)
    for bad in (good | {"company": "Acme"}, good | {"record_id": "Acme"}):
        with pytest.raises(InvalidFileError):
            public_files.check_log(public_files.format_log(log(EXPORT, rejections=[bad])), EXPORT)


def test_messages_never_quote_a_file(
    artifact: Path, repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(artifact, "data/seen.csv", f"{SEEN}Secretive Startup,2026-12-23\n")
    assert public_files.main([PIPELINE, str(artifact), str(repo)]) == 1
    assert "Secretive" not in capsys.readouterr().err


def test_usage() -> None:
    assert public_files.main(["other", "a", "b"]) == 2

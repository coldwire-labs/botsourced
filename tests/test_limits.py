"""Tests for src/limits.py: without every cap, nothing may start."""

import json
import os
from collections import Counter
from decimal import Decimal
from pathlib import Path

import pytest

from src import backfill, limits, public_files, run

JOBS = (
    ["pipeline"],
    ["pipeline", "--dry-run"],
    ["export"],
    ["cleanup"],
    ["backfill", "weeks"],
    ["backfill", "seeds"],
    ["discovery-test", "2026-12-01", "2026-12-02"],
)


def test_reads_every_cap(caps: dict[str, str]) -> None:
    found = limits.load()
    assert set(caps) == set(limits.NAMES)
    for name, text in caps.items():
        assert getattr(found, name.lower()) == Decimal(text)
    # Other names don't matter.
    assert limits.parse(json.dumps(caps | {"OTHER": "x"})) == found


@pytest.mark.parametrize("name", limits.NAMES)
def test_each_missing_cap_is_refused(name: str, caps: dict[str, str]) -> None:
    del caps[name]
    with pytest.raises(limits.LimitsError, match=f"^{name} is missing$"):
        limits.parse(json.dumps(caps))


@pytest.mark.parametrize("name", limits.NAMES)
@pytest.mark.parametrize(
    "value",
    ["", " ", "abc", "$5", "-1", "+1", "0", "0.00", "1e3", "NaN", "Infinity", "1,000", "5 ", "5\n"]
    + ["\u0665", ".5", "5.", "0x5", "99999999", None, True, 5, 0.5, [], {}],
)
def test_each_invalid_cap_is_refused(name: str, value: object, caps: dict[str, str]) -> None:
    with pytest.raises(limits.LimitsError, match=f"^{name} is ") as caught:
        limits.parse(json.dumps(caps | {name: value}))
    assert public_files.SAFE_TEXT.fullmatch(str(caught.value))


def test_requests_must_be_whole(caps: dict[str, str]) -> None:
    with pytest.raises(limits.LimitsError, match="not a whole number"):
        limits.parse(json.dumps(caps | {"AIRTABLE_MAX_REQUESTS_EXPORT": "5.5"}))


@pytest.mark.parametrize("text", ["", "  ", "{", "[]", "null", "5", "[" * 100_000])
def test_anything_but_a_json_object_is_refused(text: str) -> None:
    with pytest.raises(limits.LimitsError, match="^LIMITS is not "):
        limits.parse(text)


def test_the_secret_must_be_a_single_line(caps: dict[str, str]) -> None:
    """GitHub hides a secret line by line, so a line with only a brace would garble the log."""
    with pytest.raises(limits.LimitsError, match="^LIMITS is not on a single line$"):
        limits.parse(json.dumps(caps, indent=2))
    assert limits.parse(json.dumps(caps) + "\n") == limits.load()


@pytest.mark.parametrize(
    ("name", "value", "total"),
    [
        ("MATCH_MAX_DOLLARS_PER_RUN", "3.2", "CLAUDE_MAX_DOLLARS_PER_MONTH"),
        ("BACKFILL_MAX_DOLLARS_PER_MONTH", "90", "CLAUDE_MAX_DOLLARS_PER_MONTH"),
        ("AIRTABLE_MAX_REQUESTS_EXPORT", "60", "AIRTABLE_MAX_REQUESTS_PER_MONTH"),
    ],
)
def test_caps_that_do_not_fit_together_are_refused(
    name: str, value: str, total: str, caps: dict[str, str]
) -> None:
    with pytest.raises(limits.LimitsError, match=total) as caught:
        limits.parse(json.dumps(caps | {name: value}))
    assert value not in str(caught.value)


def test_the_run_counts_match_the_schedule() -> None:
    """In a month of 31 days with five Sundays."""
    counts: Counter[str] = Counter()
    for job, _, _, weekday in backfill.SCHEDULE:
        counts[job] += 31 if weekday is None else 5
    assert counts == {
        "pipeline": limits.PIPELINE_RUNS,
        "export": limits.EXPORT_RUNS,
        "cleanup": limits.CLEANUP_RUNS,
    }


@pytest.mark.parametrize("arguments", JOBS)
@pytest.mark.parametrize("problem", ["unset", "missing", "not a number"])
def test_no_job_starts_without_its_caps(
    arguments: list[str],
    problem: str,
    caps: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    started: list[str] = []
    for name in ("pipeline", "export", "cleanup", "backfill", "discovery_test"):
        monkeypatch.setattr(run, f"run_{name}", lambda *_, **__: started.append("ran"))
    name = "CLAUDE_MAX_DOLLARS_PER_MONTH"
    if problem == "unset":
        monkeypatch.delenv(limits.VARIABLE)
    elif problem == "missing":
        del caps[name]
        monkeypatch.setenv(limits.VARIABLE, json.dumps(caps))
    else:
        monkeypatch.setenv(limits.VARIABLE, json.dumps(caps | {name: "secret-ish"}))
    assert run.main(arguments, tmp_path) == 1
    assert started == []
    log = json.loads(capsys.readouterr().out)
    assert len(log["errors"]) == 1 and log["errors"][0].startswith("limits_refused: ")
    assert "secret-ish" not in str(log)


def test_a_job_starts_with_its_caps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[str] = []
    monkeypatch.setattr(run, "run_export", lambda report: started.append(report.job))
    assert limits.VARIABLE in os.environ
    assert run.main(["export"], tmp_path) == 0
    assert started == ["export"]


def test_no_cap_is_in_the_code() -> None:
    root = Path(limits.__file__).parent
    for path in root.glob("*.py"):
        for name in limits.NAMES:
            assert f"{name} =" not in path.read_text(), path.name

"""Checks on the workflow files, and a run of the commit job's own script on local repos."""

import os
import re
import subprocess
import textwrap
import tomllib
from calendar import day_abbr
from pathlib import Path

import pytest

from src import backfill, public_files

WORKFLOWS = {path.name: path.read_text() for path in Path(".github/workflows").glob("*.yml")}
CALLERS = ("pipeline.yml", "export.yml", "cleanup.yml", "backfill.yml")
TEST = "discovery-test.yml"
PAGES = "pages.yml"
CALLS_CLAUDE = ("pipeline.yml", "backfill.yml", TEST)
SCHEDULER = Path("scheduler")
# What the scheduler starts, in New York time.
SLOTS = [
    ("04:45", "pipeline.yml", ""),
    ("17:45", "pipeline.yml", ""),
    ("06:45", "export.yml", ""),
    ("12:45", "export.yml", ""),
    ("14:45", "cleanup.yml", "Sun"),
]


def test_the_expected_workflows_exist() -> None:
    assert set(WORKFLOWS) == {*CALLERS, "commit.yml", TEST, PAGES}


@pytest.mark.parametrize("name", WORKFLOWS)
def test_security_rules(name: str) -> None:
    text = WORKFLOWS[name]
    assert "pull_request" not in text
    assert "ANTHROPIC_API_KEY" not in text
    # GitHub hides secrets in logs, but not variables, and this repo's logs are public.
    assert not re.search(r"\bvars\b", text)
    caps = "          LIMITS: ${{ secrets.LIMITS }} # The caps. The run refuses to start without them.\n"
    assert text.count(caps) == text.count("LIMITS") // 2 == (name not in ("commit.yml", PAGES))
    assert "\npermissions:\n  contents: read\n" in text
    for action in re.findall(r"uses: (.+)", text):
        pinned = re.fullmatch(r"actions/[a-z-]+@[0-9a-f]{40} # v[0-9]+\.[0-9]+\.[0-9]+", action)
        assert pinned or action == "./.github/workflows/commit.yml"
    for install in re.findall(r"pip install.*", text):
        assert install == "pip install --require-hashes -r requirements.txt"
    # GitHub fills these in before the shell sees them, so a script must use env instead.
    for script in re.findall(r"run: \|\n((?: {10}.*\n)+)|run: (.*)", text):
        assert "${{" not in "".join(script)


@pytest.mark.parametrize("name", WORKFLOWS)
def test_github_schedules_nothing(name: str) -> None:
    """The scheduler starts the workflows, so a schedule here would run them twice."""
    assert "schedule:" not in WORKFLOWS[name]
    assert "cron:" not in WORKFLOWS[name]


def test_the_scheduler_starts_the_agreed_runs() -> None:
    text = (SCHEDULER / "schedule.mjs").read_text()
    slot = r'\{ time: "(\d\d:\d\d)", file: "([\w.-]+)"(?:, day: "(\w+)")? \}'
    assert re.findall(slot, text) == SLOTS
    assert text.count("{ time:") == len(SLOTS)
    for _, name, _ in SLOTS:
        assert "\n  workflow_dispatch:" in WORKFLOWS[name]
    # Only the pipeline has an input, and it must be a real run.
    assert '"pipeline.yml": { dry_run: "false" },' in text


def test_the_backfill_budget_knows_every_scheduled_run() -> None:
    known = [
        (f"{hour:02}:{minute:02}", f"{job}.yml", "" if weekday is None else day_abbr[weekday])
        for job, hour, minute, weekday in backfill.SCHEDULE
    ]
    assert known == SLOTS


def test_the_scheduler_has_no_public_address_and_no_secret() -> None:
    settings = tomllib.loads((SCHEDULER / "wrangler.toml").read_text())
    assert settings["name"] == "botsourced-scheduler"
    assert settings["triggers"] == {"crons": ["45 * * * *"]}
    assert settings["workers_dev"] is settings["preview_urls"] is False
    assert not {"route", "routes", "vars"} & settings.keys()


def test_the_backfill_takes_only_a_mode() -> None:
    """Logs are public and show what a step is given, so an input must never name a company."""
    text = WORKFLOWS["backfill.yml"]
    inputs = text.split("    inputs:\n")[1].split("\npermissions:\n")[0]
    assert re.findall(r"^ {6}(\w+):", inputs, re.MULTILINE) == ["mode"]
    assert re.findall(r"^ {10}- (\w+)", inputs, re.MULTILINE) == [backfill.SEEDS, backfill.WEEKS]
    assert "        default: seeds\n" in inputs + "\n"
    assert text.count("${{ inputs.") == 1 and "MODE: ${{ inputs.mode }}" in text


def test_only_dry_run_makes_a_dry_run() -> None:
    """The scheduler sends dry_run=false, and that must mean a real run everywhere it is used."""
    uses = [line.strip() for line in WORKFLOWS["pipeline.yml"].splitlines() if "inputs." in line]
    assert uses == [
        "DRY_RUN: ${{ inputs.dry_run && '1' || '' }}",
        "AIRTABLE_TOKEN: ${{ !inputs.dry_run && secrets.AIRTABLE_TOKEN || '' }}",
        "AIRTABLE_BASE_ID: ${{ !inputs.dry_run && secrets.AIRTABLE_BASE_ID || '' }}",
        "if: ${{ !cancelled() && !inputs.dry_run }}",
        "if: ${{ !cancelled() && !inputs.dry_run }}",
    ]
    # An empty DRY_RUN adds no flag.
    assert "run: python -m src.run pipeline ${DRY_RUN:+--dry-run}\n" in WORKFLOWS["pipeline.yml"]


def test_only_the_commit_job_keeps_git_credentials() -> None:
    for name in (*CALLERS, TEST):
        text = WORKFLOWS[name]
        assert text.count("actions/checkout@") == text.count("persist-credentials: false") == 1
    commit = WORKFLOWS["commit.yml"]
    assert commit.count("actions/checkout@") == commit.count("persist-credentials: true") == 1
    assert "secrets." not in commit


def test_permissions() -> None:
    for name, text in WORKFLOWS.items():
        assert text.count("  id-token: write") == (name in (*CALLS_CLAUDE, PAGES))
        assert text.count("contents: write") == (name not in (TEST, PAGES))
    for name in CALLERS:
        run_job, commit_job = WORKFLOWS[name].split("\n  commit:\n")
        assert "contents: write" not in run_job
        assert "contents: write" in commit_job
        assert "group: botsourced-data\n  queue: max" in WORKFLOWS[name]


def test_secrets_are_passed_only_to_the_step_that_runs_the_job() -> None:
    for name in (*CALLERS, TEST):
        job = name.removesuffix(".yml")
        steps = WORKFLOWS[name].split("\n      - ")
        using = [step for step in steps if "secrets." in step]
        assert len(using) == 1
        assert f"run: python -m src.run {job}" in using[0]
        assert ("secrets.ANTHROPIC_" in using[0]) == (name in CALLS_CLAUDE)


def test_the_discovery_test_only_reads() -> None:
    text = WORKFLOWS[TEST]
    triggers = text.split("\non:\n")[1].split("\npermissions:\n")[0]
    assert re.findall(r"^ {2}(\w+):", triggers, re.MULTILINE) == ["workflow_dispatch"]
    assert re.findall(r"^ {6}(\w+):", triggers, re.MULTILINE) == ["start", "end", "plan"]
    assert re.findall(r"^ {10}- (\w+)", triggers, re.MULTILINE) == [*public_files.PLANS]
    assert "        default: ai_and_tech\n" in triggers
    # One job, on main only, and it alone gets the sign-in.
    before, job = text.split("\njobs:\n")
    assert re.findall(r"^ {2}([\w-]+):", job, re.MULTILINE) == ["discovery-test"]
    assert "    if: github.ref == 'refs/heads/main'\n" in job
    assert "id-token" not in before and "id-token: write" in job
    for word in ("AIRTABLE", "artifact@", "commit.yml", "GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY"):
        assert word not in text
    # Inputs reach the shell only through env, and "--" stops one from being read as an option.
    assert re.findall(r"(\w+): \$\{\{ inputs\.(\w+) \}\}", text) == [
        ("START", "start"),
        ("END", "end"),
        ("PLAN", "plan"),
    ]
    assert text.count("inputs.") == 3
    assert 'run: python -m src.run discovery-test --plan "$PLAN" -- "$START" "$END"\n' in text


def test_pages_can_only_publish_the_site() -> None:
    text = WORKFLOWS[PAGES]
    triggers = text.split("\non:\n")[1].split("\npermissions:\n")[0]
    # Never workflow_dispatch: with id-token: write, a manual run could sign in to Claude.
    assert re.findall(r"^ {2}(\w+):", triggers, re.MULTILINE) == ["push", "workflow_run"]
    assert "    branches: [main]\n" in triggers
    paths = re.findall(r"^ {6}- (.+)", triggers, re.MULTILINE)
    assert paths == ["site/**", "data/entries.csv", ".github/workflows/pages.yml"]
    assert "    workflows: [Export]\n    types: [completed]\n" in triggers
    assert WORKFLOWS["export.yml"].split("\n")[1] == "name: Export"
    before, jobs = text.split("\njobs:\n")
    assert before.count("write") == before.count("id-token: write") == 1  # Only in the comment.
    build, deploy = jobs.split("\n  deploy:\n")
    assert "    permissions:\n      contents: read\n    steps:" in build and "write" not in build
    assert "ref: main #" in build and "persist-credentials: false" in build
    assert "node --test tests/site.test.mjs" in build
    granted = deploy.split("    permissions:\n")[1].split("    environment:\n")[0]
    assert re.findall(r"([\w-]+): (\w+)", granted) == [("pages", "write"), ("id-token", "write")]
    assert "run:" not in deploy and deploy.count("uses:") == 1 and "actions/deploy-pages@" in deploy
    assert "secrets" not in text and "github.event" not in text


# --- The commit script ---


def git(folder: Path, *arguments: str) -> str:
    command = ["git", *arguments]
    return subprocess.run(command, cwd=folder, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def repos(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, Path]:
    """Return a bare origin, the commit job's clone, and a maintainer's clone."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)
    origin, job, person = tmp_path / "origin.git", tmp_path / "job", tmp_path / "person"
    git(tmp_path, "init", "--bare", "-b", "main", str(origin))
    git(tmp_path, "clone", str(origin), str(person))
    git(person, "config", "user.name", "Person")
    git(person, "config", "user.email", "person@example.com")
    git(person, "checkout", "-B", "main")
    for path in ("data/seen.csv", "data/entries.csv", "logs/runs/.gitkeep"):
        (person / path).parent.mkdir(parents=True, exist_ok=True)
        (person / path).write_text("header\n")
    push(person)
    git(tmp_path, "clone", str(origin), str(job))
    git(job, "checkout", "--detach")
    return origin, job, person


def push(person: Path) -> None:
    git(person, "add", ".")
    git(person, "commit", "-m", "Change")
    git(person, "push", "origin", "main")


def run_commit_script(job: Path) -> subprocess.CompletedProcess[str]:
    script = WORKFLOWS["commit.yml"].split("- name: Commit and push\n        run: |\n")[1]
    script = textwrap.dedent(script.split("        env:\n")[0])
    environment = os.environ | {"JOB": "pipeline"}
    return subprocess.run(
        ["bash", "-e", "-c", script], cwd=job, env=environment, capture_output=True, text=True
    )


def test_commit_script_lands_on_top_of_a_newer_main(repos: tuple[Path, Path, Path]) -> None:
    origin, job, person = repos
    (person / "README.md").write_text("new\n")
    push(person)
    (job / "data/seen.csv").write_text("header\nrow\n")
    (job / "stray.txt").write_text("not committed\n")
    assert run_commit_script(job).returncode == 0
    assert git(origin, "show", "main:data/seen.csv") == "header\nrow\n"
    assert git(origin, "show", "main:README.md") == "new\n"
    assert "stray.txt" not in git(origin, "ls-tree", "-r", "--name-only", "main")
    assert git(origin, "log", "-1", "--format=%an", "main").strip() == "github-actions[bot]"


def test_commit_script_fails_on_a_conflict_and_pushes_nothing(
    repos: tuple[Path, Path, Path],
) -> None:
    origin, job, person = repos
    (person / "data/seen.csv").write_text("header\ntheirs\n")
    push(person)
    before = git(origin, "rev-parse", "main")
    (job / "data/seen.csv").write_text("header\nours\n")
    result = run_commit_script(job)
    assert result.returncode == 1
    assert "::error::main has a conflicting change" in result.stdout
    assert git(origin, "rev-parse", "main") == before


@pytest.mark.parametrize(("refusals", "code"), [(1, 0), (2, 1)])
def test_commit_script_retries_a_refused_push_once(
    refusals: int, code: int, repos: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    origin, job, _ = repos
    counter = tmp_path / "pushes"
    hook = origin / "hooks/pre-receive"
    hook.parent.mkdir(exist_ok=True)
    count = f'$(wc -l < "{counter}")'
    hook.write_text(f'#!/bin/sh\necho x >> "{counter}"\n[ {count} -gt {refusals} ]\n')
    hook.chmod(0o755)
    (job / "data/seen.csv").write_text("header\nrow\n")
    assert run_commit_script(job).returncode == code
    assert len(counter.read_text().splitlines()) == 2

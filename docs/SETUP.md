# Setup and operations guide

## 1. Accounts and costs

## 2. Secrets: where they live, how to add and rotate them

## 3. Cost and secrets rules

## 4. Repo security settings

- **Private vulnerability reporting:** on. `SECURITY.md` sends people there, so keep it enabled (repo Settings, under the security section).
- **Dependabot version updates:** `.github/dependabot.yml` checks pip packages and GitHub Actions weekly and opens pull requests. Review them like any other change. Dependabot is free.

## 5. Running tests and the pipeline locally

Use Python 3.12, the version GitHub Actions runs. From the repo root:

```sh
python3.12 -m venv .venv
source .venv/bin/activate
pip install --require-hashes -r requirements-dev.txt
python -m pytest
```

### Checking the WARN collector

This downloads the live state files and prints the notices dated in a range, as JSON lines. It needs no account or key and writes no files:

```sh
python -m src.collect_warn 2026-12-01 2026-12-22
```

Skipped rows, gaps and failed states are printed to stderr. If a state fails, the others are still printed and the command exits with code 1.

### Dependencies

Direct dependencies are listed in the `.in` files. The `.txt` files are generated from them and lock every package, including indirect ones, to an exact version and hash. `--require-hashes` makes pip refuse anything that doesn't match. Don't edit the `.txt` files by hand.

| File | Holds |
| --- | --- |
| `requirements.in` | What the pipeline needs |
| `requirements-dev.in` | Test and maintenance tools |
| `requirements.txt` | Generated: pipeline lock file |
| `requirements-dev.txt` | Generated: pipeline and dev lock file |

To add or change a dependency, get maintainer approval, edit the `.in` file, then run both commands in this order, with the Python 3.12 virtual environment active:

```sh
pip-compile --generate-hashes --strip-extras requirements.in
pip-compile --generate-hashes --strip-extras --allow-unsafe requirements-dev.in
```

`--allow-unsafe` locks `pip` and `setuptools`, which `pip-tools` needs. Add `--upgrade` to both commands to move indirect dependencies to newer versions. Commit the `.in` and `.txt` files together.

## 6. Known limits

### WARN notices

The collector reads free, public files from four states:

| State | Official page | File read | Limits |
| --- | --- | --- | --- |
| California | [EDD](https://edd.ca.gov/en/jobs_and_training/Layoff_Services_WARN/) | XLSX | Restarts every July 1; earlier years are PDF only and are not read |
| Texas | [TWC](https://www.twc.texas.gov/data-reports/warn-notice) | JSON from data.texas.gov | Can be a few days behind the TWC page |
| Illinois | [Illinois workNet](https://www.illinoisworknet.com/LayoffRecovery/Pages/IllinoisWARNData.aspx) | XLSX export behind the page's search | The export address is undocumented and may change. Some rows list several notice dates without saying which layoff each notice covers. They are kept with `multiple_notice_dates` set to true, the earliest notice and layoff dates, and the total headcount, so check them by hand |
| North Carolina | [Commerce](https://www.commerce.nc.gov/data-tools-reports/labor-market-data-tools/workforce-warn-reports) | CSV linked from the current year's report page | Last year's page is removed, so its notices can't be read once that happens |

- **Coverage:** layoffs in other states are found only through SEC filings and news.
- **New York is a later addition.** Its data is a Tableau Public dashboard, and the CSV address still has to be confirmed as the one the state's [WARN dashboard](https://dol.ny.gov/warn-dashboard) uses.
- **Late notices:** states can publish a notice weeks after its date, so runs should look back several weeks.
- **Files change:** states replace these files. Each record keeps the fetch date and the file's SHA-256, but the project doesn't keep a copy of the file.
- **When a state fails:** its site is down, is blocking us, or has changed its format. Fix the parser, or remove the state. Never disguise the client to get past a block.

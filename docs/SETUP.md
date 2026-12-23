# Setup and operations guide

## 1. Accounts and costs

### Claude API

The pipeline pays for each search it makes with `claude-haiku-5-5`. [Prices](https://platform.claude.com/docs/en/about-claude/pricing) as of December 2026:

| Item | Price |
| --- | --- |
| Web search | $0.01 each |
| Input tokens | $0.10 per million ($0.50 for prompts over 100,000 tokens) |
| Output tokens | $0.50 per million ($2.50 for prompts over 100,000 tokens) |

These caps are in `src/config.py`. Raising one needs maintainer approval and an update to this section.

| Cap | Value | Setting |
| --- | --- | --- |
| Searches per company | 3 | `MATCH_MAX_SEARCHES_PER_COMPANY` |
| Companies per run | 4 | `MATCH_MAX_COMPANIES_PER_RUN` |
| Spend per run | $0.16 | `MATCH_MAX_DOLLARS_PER_RUN` |
| Set aside before each company | $0.08 | `MATCH_RESERVE_DOLLARS` |

A run stops before a company if the amount already spent plus the $0.08 set aside would pass $0.16. At the expected cost of about $0.04 each, that is after 3 companies; a 4th is searched only if the first three cost $0.08 or less in total. A request that times out counts as the full $0.08, because it may still have been billed.

What a 31-day month costs, at 2 runs a day (62 runs):

| Case | Per run | Per month |
| --- | --- | --- |
| Expected, if every run searches 3 companies (about $0.04 each) | $0.12 | about $7 |
| **Worst case, if every run reaches its ceiling** | **$0.16** | **$9.92** |

- **The expected cost is an estimate.** It assumes about 10,000 tokens of results per search. Check it against the first real runs.
- **The ceiling can be passed by one request.** The API has no limit on the size of search results, and the code learns a request's cost only when it ends. The run then stops.
- **Set a [monthly spend limit](https://platform.claude.com/spending/spend-limits) in the Claude Console.** It is the backstop if the caps in the code fail.

### Airtable

Airtable is on the Free plan and costs nothing. The plan allows [1,000 API calls per workspace per month](https://support.airtable.com/docs/managing-api-call-limits-in-airtable), [1,000 records per base](https://support.airtable.com/docs/airtable-plans) and 5 requests per second. The call limit covers the whole **workspace**, so give this base a workspace of its own.

Monthly API calls, for a 31-day month:

| Job | Runs | Expected | Busiest | Worst case (hard caps) | Cap per run |
| --- | --- | --- | --- | --- | --- |
| Create candidates, twice a day | 62 | 124 | 124 | 372 | 6 |
| Export reviewed records, daily | 31 | 62 | 93 | 372 | 12 |
| Cleanup, weekly | 5 | 40 | 50 | 110 | 22 |
| **Total** | | **226** | **267** | **854** | |

- **Expected:** every run has a candidate, and Airtable holds up to 200 records in total. The export reads the Approved and Rejected ones together, 100 per call.
- **Busiest:** every run creates 4 candidates, all are approved within a day, and the cleanup keeps up.
- **Worst case:** every run reaches its cap in `src/config.py` (`AIRTABLE_MAX_REQUESTS_...`). Retries count toward the caps.
- **Not included:** extra runs by hand, and anything else that uses the workspace's API.
- **Over the limit:** Airtable gives one 30-day grace period, once. After that it refuses calls until the 1st of the next month (UTC).

## 2. Secrets: where they live, how to add and rotate them

| Secret | Where it lives |
| --- | --- |
| `AIRTABLE_TOKEN` | GitHub repository secret, and the local `.env` file |
| `AIRTABLE_BASE_ID` | The same two places. It can't open the base by itself, but keep it out of the repo |
| `ANTHROPIC_FEDERATION_RULE_ID` | GitHub repository secret |
| `ANTHROPIC_ORGANIZATION_ID` | GitHub repository secret |
| `ANTHROPIC_SERVICE_ACCOUNT_ID` | GitHub repository secret |
| `ANTHROPIC_WORKSPACE_ID` | GitHub repository secret |

The four `ANTHROPIC_` IDs can't sign in by themselves, so they don't need rotating. They are secrets and not GitHub Actions variables because this repo's Actions logs are public, and GitHub hides secrets in logs but not variables. Add or change one with `gh secret set NAME`. The values are in the Claude Console, with the federation rule.

`.env` is ignored by git. The code reads both values from the environment and does not load `.env` by itself yet. Never put either one in a shell profile or export it in a terminal.

### Creating the Airtable token

1. Open [airtable.com/create/tokens](https://airtable.com/create/tokens) and create a token for the pipeline. Don't reuse the one from `scripts/setup_airtable.py`: it can change the table's structure, so delete it once setup is done.
2. Add two scopes only: `data.records:read` and `data.records:write`.
3. Give it access to the Botsourced base only.
4. Copy the token. Airtable shows it only once.
5. Add both secrets from the repo folder. Each command asks for the value, so it stays out of your shell history:

```sh
gh secret set AIRTABLE_TOKEN
gh secret set AIRTABLE_BASE_ID
```

The base ID starts with `app` and is in the base's web address.

### Rotating the Airtable token

Some Airtable accounts set a token expiry at creation; check the token list. If an expiry is set, rotate before it. Either way, rotate the token every 90 days.

If the token may have leaked, rotate it straight away.

To rotate it:

1. On [airtable.com/create/tokens](https://airtable.com/create/tokens), open the token's **…** menu and choose **Regenerate token**. The old value stops working, and the scopes stay the same.
2. Run `gh secret set AIRTABLE_TOKEN` and paste the new value.
3. Update `.env` if you use it.

To cut off access completely, choose **Delete token** instead.

## 3. Cost and secrets rules

- **The Claude API has no stored key.** GitHub Actions signs in with Workload Identity Federation, and local runs use the `ant` CLI sign-in. `src/match.py` refuses to run if `ANTHROPIC_API_KEY` or `ANTHROPIC_AUTH_TOKEN` is set, even to an empty value, because either one replaces federation.

- **Everything GitHub Actions produces here is public:** run logs, workflow output and artifacts. They hold totals and fixed reasons only, never the name or text of an unpublished candidate.

## 4. Repo security settings

- **Ruleset on `main`:** `protect-main` blocks deleting the branch and force pushes. Requiring pull requests as well would stop the workflows from committing.
- **Actions permissions:** read-only by default. Only the job that calls Claude gets `id-token: write`, and only `commit.yml` gets `contents: write`.
- **Pinned actions:** every action is pinned to a full commit SHA, with its version in a comment. Dependabot proposes updates.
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

### Running the pipeline by hand

```sh
python -m src.run pipeline --dry-run
```

A dry run collects, searches and checks as usual, then prints the candidates it would create. It makes no Airtable calls and changes no files, so it needs no Airtable token. **It does spend Claude credit**, up to the $0.16 cap, and needs the `ant` CLI sign-in. It can take over half an hour when GDELT is refusing requests.

On your own computer it prints company names. In GitHub Actions it prints totals only, because that output is public.

`python -m src.run pipeline`, `export` and `cleanup` without `--dry-run` make **live** Airtable calls and change files, so leave those to GitHub Actions.

### Checking the WARN collector

This downloads the live state files and prints the notices dated in a range, as JSON lines. It needs no account or key and writes no files:

```sh
python -m src.collect_warn 2026-12-01 2026-12-22
```

Skipped rows, gaps and failed states are printed to stderr. If a state fails, the others are still printed and the command exits with code 1.

### Checking the GDELT collector

This searches GDELT for news in a range of dates (UTC, within the last 90 days) and prints the matches as JSON lines. It needs no account or key and writes no files. Company names after the dates are optional and are matched against headlines:

```sh
python -m src.collect_gdelt 2026-12-21 2026-12-22 "Example Company Inc"
```

It sends at most 20 requests, at least 6 seconds apart, and waits 30 then 60 seconds when GDELT refuses one, so it can take several minutes. Skipped articles, gaps, warnings and the request count are printed to stderr. A failed search is a warning: the others are still printed and the command exits with code 0. It exits with code 1 only if every search failed.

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

## 6. The workflows

| Workflow | Does | Commits |
| --- | --- | --- |
| `pipeline.yml` | Finds candidates and sends them to Airtable | `data/seen.csv`, its run log |
| `export.yml` | Publishes Approved entries, withdraws Rejected ones | `data/entries.csv`, its run log |
| `cleanup.yml` | Deletes old reviewed records from Airtable | Its run log |
| `commit.yml` | Called by the other three. Checks their files and commits them | |

- **One at a time:** the three share a concurrency group, and waiting runs queue up.
- **How files are committed:** the first job hands its files over as an artifact. `src/public_files.py` refuses the whole artifact if it finds a link, a file that job may not change, or anything not in the exact format. Only the export may change `data/entries.csv`, and `data/seen.csv` can only grow.
- **Conflicts:** the commit is rebased onto the latest `main` and pushed, with one retry. If `main` has a conflicting change, the job fails and nothing is pushed. Run the workflow again. A repeated pipeline run doesn't create duplicates in Airtable, but it pays for its searches again.
- **Commits by the workflows don't start other workflows.** This is [how `GITHUB_TOKEN` works](https://docs.github.com/en/actions/concepts/security/github_token). A site deploy that runs on `push` would miss every export, so it also needs a `workflow_run` trigger on `Export`.

### First test

1. On your computer, run the dry run above and read the candidates.
2. Push the workflows, then run a dry run on GitHub. This tests the Claude sign-in:

   ```sh
   gh workflow run pipeline.yml -f dry_run=true
   gh run watch
   ```

3. Run it for real, then check Airtable and the new commit:

   ```sh
   gh workflow run pipeline.yml -f dry_run=false
   ```

4. Test the other two:

   ```sh
   gh workflow run export.yml
   gh workflow run cleanup.yml
   ```

A manual pipeline run is a dry run unless you set `dry_run=false`.

### Turning on the schedules

The workflows have no schedule yet. After the tests above pass, add these blocks in a separate commit. In each file, `schedule` goes under `on:`, next to `workflow_dispatch:`. In the same commit, remove the "There is no schedule yet" comment from each file, and the `schedule:` check in `tests/test_workflows.py`.

`pipeline.yml`, 7:17 AM and 7:17 PM every day:

```yaml
  schedule:
    - cron: "17 7 * * *"
      timezone: "America/New_York"
    - cron: "17 19 * * *"
      timezone: "America/New_York"
```

`export.yml`, 12:23 PM every day:

```yaml
  schedule:
    - cron: "23 12 * * *"
      timezone: "America/New_York"
```

`cleanup.yml`, 2:37 PM every Sunday:

```yaml
  schedule:
    - cron: "37 14 * * 0"
      timezone: "America/New_York"
```

- **Time zone:** GitHub reads cron times in the [`timezone`](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax) given, so daylight saving needs no change.
- **Late or missing runs:** GitHub can [delay or drop scheduled runs](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows) when it is busy, mostly on the hour. Each run looks back several days, so the next one catches up.
- **Scheduled pipeline runs are real runs,** not dry runs.

### When a run fails

A failed scheduled run [emails](https://docs.github.com/en/actions/concepts/workflows-and-actions/notifications-for-workflow-runs) the person who created the workflow, last edited its cron line, or last re-enabled it. Results from before the failure are still committed.

| Exit code 1 | Warning in the log only |
| --- | --- |
| EDGAR fails | Any GDELT failure |
| Any WARN state fails | WARN date gaps, missing EDGAR days |
| Claude sign-in, a request or a search fails | A spending cap was reached |
| Airtable fails, or a candidate breaks the entry rules | Invalid model answer, or a page `failed` or `unreachable` |
| `data/seen.csv` is malformed, or a file can't be written | Single bad rows skipped |
| The export refuses a record or stops | Cleanup warnings, such as 800 or more records |

The log gives the kind of failure for each source, never a URL or page text:

| In `errors` | Meaning |
| --- | --- |
| `warn_failed: CA HTTP 403` | The site refused the request. HTTP 403 usually means that it blocks us |
| `warn_failed: CA timeout` | The site was too slow. It often works in the next run |
| `warn_failed: CA ParseError`, or another error name | The file could not be read, or the connection failed |
| `warn_failed: CA WarnError` | The file broke one of our own checks, so its format has probably changed |
| `edgar_failed: HTTP 403` | The same codes, for SEC EDGAR |

For the full message, run `python -m src.collect_warn` on your own computer. **Never change the User-Agent or disguise the client to get past a block.** If a state blocks us, drop the state.

A state that stays down sends an email after every run until it is fixed or removed.

### Reading a run log

Each run writes `logs/runs/<UTC time>-<job>.json`. In a pipeline log, `counts` shows how many layoffs reached each step and `reasons` says why some stopped.

- **`waiting`** is how many new layoffs were not searched, because of the caps or a failure. They are tried again until they leave the look-back window: 7 days for SEC filings, 45 for WARN notices.
- **Search order:** companies in AI layoff headlines first, then 8-Ks that give only a percentage, then the largest headcount.
- **`edgar_no_clear_headcount`** counts 8-Ks skipped because their text has no single clear headcount or percentage.
- **To see names,** do a dry run on your own computer.

## 7. Known limits

### Schedules stop after 60 days without activity

GitHub [disables scheduled workflows](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/disable-and-enable-workflows) in a public repo after 60 days with no repository activity. Every run commits a log, which should count, but GitHub doesn't define "activity". If the schedules stop, turn each one back on:

```sh
gh workflow enable pipeline.yml
gh workflow enable export.yml
gh workflow enable cleanup.yml
```

### `data/seen.csv` can be guessed at

It holds a hash of each company name and layoff month. Someone who guesses both can confirm that the pipeline looked at that layoff, but not what it found. To make the pipeline look at a layoff again, delete its line by hand.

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

### Airtable

`src/airtable.py` creates `Pending` candidates, reads `Approved` and `Rejected` records and runs the weekly cleanup. It never sets a record to `Approved`.

**`data/entries.csv` in git is the permanent record. Airtable is only the review queue**, because the Free plan holds 1,000 records. The weekly cleanup makes room by deleting:

| Status | Deleted when | Setting |
| --- | --- | --- |
| `Rejected` | Created at least 7 days ago, and its Candidate ID is not in the last commit's `data/entries.csv` | `AIRTABLE_REJECTED_MIN_DAYS` |
| `Approved` | Created at least 30 days ago, and its Candidate ID is in the last commit's `data/entries.csv` | `AIRTABLE_APPROVED_MIN_DAYS` |

- **Never deleted:** `Pending` records, and any record without a valid Candidate ID. Delete those by hand if you don't need them.
- **Ages count from creation.** Airtable doesn't store when a record was reviewed, so one rejected late can go at the next cleanup.
- **Rejections are not published.** `data/seen.csv` stops them from coming back.
- **The export appends and never rebuilds.** A published entry leaves Airtable after about 30 days, so rebuilding `data/entries.csv` from Airtable would lose it. The file needs a `Candidate ID` column with a valid ID in every row, or the cleanup stops with an error.
- **Withdrawing a published entry:** set its Airtable record to `Rejected`. The export removes the row from `data/entries.csv`, and the cleanup keeps the record, with a warning, until the row is gone from the last commit.
- **After a record has left Airtable,** correct or remove the entry in `data/entries.csv` itself. See [Export](#export-to-dataentriescsv) for the format.
- **At most 100 deletions per cleanup,** oldest first. The rest wait a week.
- **Record warning:** at 800 records or more after a cleanup, it returns a warning for the run log. Review the `Pending` records first. The count is taken weekly and covers the `Entries` table only. The 1,000 limit covers every table in the base, so delete any others.
- **When the base is full,** Airtable refuses new records and the run fails.
- **Duplicates:** the Candidate ID is made from the company name and layoff month, so two layoffs by one company in one month count as one.
- **Edited records:** the export checks every Approved record again and reports any that break the rules, with the record ID and reason. Editing a record after it is published doesn't change the published row. Don't edit `Candidate ID`.
- **HTTP 429:** the code waits 31 seconds and tries once more. A second 429 means requests came too fast or the monthly calls are used up. Airtable's answer doesn't say which.

### Export to data/entries.csv

`src/export.py` adds new `Approved` entries to the end of `data/entries.csv` and removes rows whose record is now `Rejected`. It never moves or changes any other row, and it doesn't commit. If nothing changed, it doesn't touch the file.

`python -m src.run export` makes **live** Airtable calls and changes the file, so it is meant for GitHub Actions. It prints and logs `added` and `withdrawn` Candidate IDs, `rejections`, `warnings`, the row count and the call count.

| What you see | What to do |
| --- | --- |
| Exit code 1, with `rejections` in the output | Valid changes were still written. Fix each listed record in Airtable, or delete it if it isn't needed. It fails every day until then |
| Exit code 1, with `export_failed` | Nothing was written. If it names a line of `data/entries.csv`, fix that line or restore the file from git |
| A warning that a record was edited after it was published | The published row was not changed. If the edit is right, make it in `data/entries.csv` too |

- **The workflow commits the file even when the export exits with code 1.** Otherwise one bad record would hold back every valid change.
- **Rejected wins:** if an Approved and a Rejected record share a Candidate ID, the entry is not published, and any published row is removed.
- **Editing the file by hand:** use a text editor, not a spreadsheet, which changes the format. Keep the header, UTF-8 without a BOM, LF line endings and quotes only where CSV needs them. `% of Workforce` is `12.3` for 12.3%, and `Gap (weeks)` is whole weeks, rounded down. The export checks every row and stops at the first one it would not have written the same way, which also holds back withdrawals.
- **Leading apostrophes:** a cell that a spreadsheet could run as a formula, such as one starting with `=`, `+`, `-` or `@`, gets one `'` in front. Remove that one apostrophe to get the exact text.

### GDELT news

- **Bonus source:** SEC filings and WARN notices cover layoffs. GDELT adds people-first statements and layoffs linked to AI, so its failures are warnings and must not make the pipeline fail, even if every search fails.
- **Leads only:** GDELT returns headlines, not article text. The date is when GDELT saw the article, not when it was published, and the company is matched from the headline. Check all of it against the source page.
- **Three months of news:** statements can be up to 12 months older than a layoff, so most have to be found by the Claude search instead.
- **Rate limits:** GDELT answers HTTP 429 and asks for one request every 5 seconds. In a test in December 2026 it also refused requests sent 40 to 75 seconds apart, so expect some searches to fail.
- **https only:** articles with `http` links are skipped.

### Source page checks

`src/verify.py` fetches each statement's page and checks it with fixed rules. It uses no account, key or paid service. Its limits are in `src/config.py`:

| Limit | Value | Setting |
| --- | --- | --- |
| Page size | 3 MB | `VERIFY_MAX_BYTES` |
| One network step | 10 seconds | `VERIFY_TIMEOUT_SECONDS` |
| Whole fetch, with DNS, redirects and the retry | 30 seconds | `VERIFY_TOTAL_SECONDS` |
| Redirects | 3 | `VERIFY_MAX_REDIRECTS` |
| Attempts, for temporary failures only | 2 | `VERIFY_MAX_ATTEMPTS` |

| Result | Meaning |
| --- | --- |
| `verified` | The quote and company name are on the page |
| `failed` | The quote is not on the page, or the URL is not safe or allowed to fetch |
| `unreachable` | No complete, readable page could be fetched, so nothing was checked |
| `needs_review` | A person must check it: the source is a PDF, the company name is not on the page, or the page redirected to a different domain |

- **What reaches Airtable:** `verified` and `needs_review` results can become `Pending` candidates, with any review reason in `Reviewer Notes`. `failed` and `unreachable` results are only logged.
- **Meaning is not checked:** code can't tell who said the quote, or whether the text around it changes its meaning. A reviewer must read the page, even for a `verified` result.
- **Pages built with JavaScript:** only the HTML that the server sends is read. A quote that a script adds later is marked `failed`. So is a page that shows a bot check instead of the article.
- **Hidden text:** styles are not applied, so text that the page hides with CSS counts as being on the page.
- **Sites that block bots:** these are `unreachable`. Never disguise the client to get past a block.
- **PDFs:** the standard library can't read their text reliably, so they are never checked.
- **Company names:** the full name must appear, apart from a legal ending such as Inc or LLC. Names with a site or "DBA" added, which some WARN notices have, usually need review.
- **Domains:** `www.` is ignored, and a domain matches its own subdomains. Two different subdomains, such as `news.` and `ir.`, count as different domains and need review.
- **Private addresses:** a site is refused if any of its addresses is not public. The blocked ranges are listed in `BLOCKED_NETWORKS`.

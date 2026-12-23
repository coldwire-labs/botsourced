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
| Discovery searches per run | 4 | `DISCOVERY_MAX_SEARCHES` |
| Spend per run | $0.20 | `MATCH_MAX_DOLLARS_PER_RUN` |
| Set aside before each company | $0.07 | `MATCH_RESERVE_DOLLARS` |

A run stops before a company if the amount already spent plus the $0.07 set aside would pass $0.20, so a company can start only while $0.13 or less has been spent. Discovery goes first and counts toward the total. That leaves room for about 3 companies, even if each uses all 3 searches (about $0.038). A 4th is searched only if the run has been cheap. A request that times out counts as the full $0.07, because it may still have been billed.

What a 31-day month costs, at 2 runs a day (62 runs):

| Case | Per run | Per month |
| --- | --- | --- |
| Discovery: 4 searches | $0.049 | about $3.04 |
| 3 companies, about $0.028 each | $0.085 | about $5.28 |
| **Expected total** | **$0.134** | **about $8.32** |
| **Worst case, if every run reaches its ceiling** | **$0.20** | **$12.40** |

- **Discovery** is one request per run that looks for newly announced layoffs. One of its searches is focused on tech and AI layoffs. See [Discovery search](#discovery-search).
- **The expected cost is an estimate.** It comes from one real run in December 2026, before discovery was added: 3 companies, 7 searches, about 18,800 input tokens per search and $0.0852 in total. Check it against later runs.
- **The ceiling can be passed by one request.** The API has no limit on the size of search results, and the code learns a request's cost only when it ends. The run then stops.
- **Set a [monthly spend limit](https://platform.claude.com/spending/spend-limits) in the Claude Console.** It is the backstop if the caps in the code fail.

**The backfill has caps of its own,** on top of the scheduled runs. Both of its modes share them:

| Cap | Value | Setting |
| --- | --- | --- |
| Whole backfill | $5.00 | `BACKFILL_MAX_DOLLARS` |
| Per run | $0.50 | `BACKFILL_MAX_DOLLARS_PER_RUN` |
| December 2026 | $5.00 | `BACKFILL_MONTH_DOLLARS` |
| Any later month | $2.50 | `BACKFILL_MAX_DOLLARS_PER_MONTH` |

A full month of scheduled runs at their ceiling ($12.40) plus $2.50 is $14.90. Searching all 52 weeks costs about $2.55, and each company about $0.028 more.

### Airtable

Airtable is on the Free plan and costs nothing. The plan allows [1,000 API calls per workspace per month](https://support.airtable.com/docs/managing-api-call-limits-in-airtable), [1,000 records per base](https://support.airtable.com/docs/airtable-plans) and 5 requests per second. The call limit covers the whole **workspace**, so give this base a workspace of its own.

Monthly API calls, for a 31-day month:

| Job | Runs | Expected | Busiest | Worst case (hard caps) | Cap per run |
| --- | --- | --- | --- | --- | --- |
| Pipeline, twice a day | 62 | 186 | 248 | 434 | 7 |
| Export reviewed records, daily | 31 | 62 | 93 | 341 | 11 |
| Cleanup, weekly | 5 | 40 | 50 | 110 | 22 |
| **Total** | | **288** | **391** | **885** | |

- **Limit we set:** the worst case must stay at 900 or less. A test checks it.
- **Pipeline calls:** one to look for `Pending` records of the same layoff, one to add notes if it finds any, and two to create candidates.
- **Expected:** every run looks for Pending records and has a candidate, none needs a note, and Airtable holds up to 200 records in total. The export reads the Approved and Rejected ones together, 100 per call.
- **Busiest:** every run also adds notes and creates 4 candidates, all are approved within a day, and the cleanup keeps up.
- **Worst case:** every run reaches its cap in `src/config.py` (`AIRTABLE_MAX_REQUESTS_...`). Retries count toward the caps. The export's cap covers a full base of 1,000 records with one retry.
- **Backfill:** at most 7 calls per `weeks` run and 11 per `seeds` run. A run refuses to start if the calls logged this month, the scheduled runs still to come at their caps, and its own cap add up to more than 900. So early in a full month only 1 or 2 runs fit, and later more do.
- **Not included:** other extra runs by hand, and anything else that uses the workspace's API.
- **Over the limit:** Airtable gives one 30-day grace period, once. After that it refuses calls until the 1st of the next month (UTC).

### The Airtable table

`python3 scripts/setup_airtable.py` creates the `Entries` table once, with a temporary token that can change the table's structure. Then add the `Gap (weeks)` field by hand, as a formula:

```text
DATETIME_DIFF({Layoff Announced}, {Statement Date}, 'weeks')
```

The pipeline's own token can't add or change fields, so any later change to them is made by hand.

**A table made before `Layoff Announced` existed** needs these steps, in this order. Don't run the pipeline or the export until they are done and the matching code is pushed:

1. Add a field named exactly `Layoff Announced`: type Date, format ISO (2026-12-31), no time.
2. Fill it in for every `Approved` record, and for every `Pending` record you may approve. For a WARN notice it is the notice date, for an 8-K the filing date, and for other sources the announcement date.
3. Make each published record match its row in `data/entries.csv`, or the export warns about it every day.
4. Change the `Gap (weeks)` formula to the one above.
5. Push the code, then run the export. It should give no errors or warnings.

If the field is missing, Airtable refuses every new candidate and every export. If the formula still uses `Layoff Date`, the export refuses records whose two dates are a week or more apart.

### The Seeds table

`Seeds` is a second table in the same base, for layoffs that you add by hand. The pipeline's token already covers the whole base, so it needs no new access. Create it by hand with these exact names:

| Field | Type |
| --- | --- |
| `Company` | Single line text (the first field) |
| `Layoff URL` | URL |
| `Layoff Announced` | Date, ISO format, no time |
| `US Employees Cut` | Number, no decimals |
| `Result` | Single line text. Leave it blank: the code fills it in |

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

A dry run collects, searches and checks as usual, then prints the candidates it would create. It makes no Airtable calls and changes no files, so it needs no Airtable token. **It does spend Claude credit**, up to the $0.20 cap, and needs the `ant` CLI sign-in.

On your own computer it prints company names. In GitHub Actions it prints totals only, because that output is public.

`python -m src.run pipeline`, `export` and `cleanup` without `--dry-run` make **live** Airtable calls and change files, so leave those to GitHub Actions.

### Checking the WARN collector

This downloads the live state files and prints the notices dated in a range, as JSON lines. It needs no account or key and writes no files:

```sh
python -m src.collect_warn 2026-12-01 2026-12-22
```

Skipped rows, gaps and failed states are printed to stderr. If a state fails, the others are still printed and the command exits with code 1, unless the failure is California's known block.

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
| `backfill.yml` | Looks for layoffs of the past year. Started by hand only | `data/seen.csv`, its run log |
| `commit.yml` | Called by the other four. Checks their files and commits them | |

- **One at a time:** the four share a concurrency group, and waiting runs queue up.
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

### Schedules

The schedules are on. Each one is under `on:` in its workflow file, and starts from the version on `main`:

| Workflow | When, New York time | Cron |
| --- | --- | --- |
| `pipeline.yml` | 7:17 AM and 7:17 PM every day | `17 7 * * *` and `17 19 * * *` |
| `export.yml` | 12:23 PM every day | `23 12 * * *` |
| `cleanup.yml` | 2:37 PM every Sunday | `37 14 * * 0` |

- **To change a time,** edit the workflow file, `SCHEDULES` in `tests/test_workflows.py` and this table together.
- **To pause one,** run `gh workflow disable pipeline.yml`, and `gh workflow enable pipeline.yml` to start it again. While it is disabled, it can't be run by hand either.
- **Time zone:** GitHub reads cron times in the [`timezone`](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax) given, so daylight saving needs no change.
- **Late or missing runs:** GitHub can [delay or drop scheduled runs](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows) when it is busy, mostly on the hour. Each run looks back several days, so the next one catches up.
- **Scheduled pipeline runs are real runs,** not dry runs. They spend Claude credit and create `Pending` records. The dry-run default applies only when you start a run by hand.

### The backfill

It has no schedule. Each run is a real run: it spends Claude credit and creates `Pending` records.

```sh
gh workflow run backfill.yml -f mode=weeks
gh workflow run backfill.yml -f mode=seeds
```

**`weeks`** searches up to 4 past weeks per run, newest first, over the 52 weeks that end on December 23, 2026. Run it again to go on.

- **How it resumes:** each log in `logs/runs/` lists the weeks searched, the weeks finished and the dollars spent. Never delete a backfill log: the caps and the resume point depend on it.
- **`weeks_left`** in the log says how many weeks remain. At 0, the backfill is finished.
- **An unfinished week** is searched once more, for example when the money ran out before each layoff was checked. After 2 tries it is dropped, with the warning `backfill_given_up`. A search that failed doesn't count as a try.
- **If a run's commit fails,** its spending and progress are not counted. The Claude Console limit is the backstop.

**`seeds`** checks up to 10 rows of the [Seeds table](#the-seeds-table) that have no `Result`.

- **Fill in** `Company` as the page writes it, `Layoff URL` and `Layoff Announced`. `US Employees Cut` is needed only if the page gives several US figures.
- **A seed needs a US headcount.** Code accepts a number only if words next to it place it in the US or a US state, such as "300 jobs in Ohio". Confirm the figure in review: code can misread a sentence.
- **For a WARN notice,** link to the state's own page. The code then looks for the company in the files of the six states it reads, within 14 days of your date, and uses the state's date and number. It can't read PDFs, or notices from other states. Washington's list has only the newest notices.
- **Never name a company in a workflow input, a commit or an issue** before it is published. The table is private, and this repo is not.

| Result | Meaning |
| --- | --- |
| `sent to review` | It is in `Entries` as `Pending` |
| `added to a record that already waits for review` | It is in that record's `Reviewer Notes` |
| `no US figure` | The page has no US number of job cuts, or only a worldwide one. Nothing was stored |
| `already looked at...` | The company and month are in `data/seen.csv` |
| `no human-first statement found`, or `statement ...` | The layoff was fine, but there is no usable statement |
| Blank after a run | Not reached, or a request failed. The next run tries again |
| Anything else | What to fix in the row, or why the page can't be used |

To try a seed again after a page or format problem, fix the row and clear its `Result`.

| In `errors` | Meaning |
| --- | --- |
| `backfill_refused: the spending cap...` | This month's cap or the $5 total is used up |
| `backfill_refused: it could pass the monthly Airtable limit` | Try again later in the month, or next month |
| `setup_failed: HistoryError` | A log in `logs/runs/` can't be read, so past spending is unknown. Restore it from git |

### When a run fails

A failed scheduled run [emails](https://docs.github.com/en/actions/concepts/workflows-and-actions/notifications-for-workflow-runs) the person who created the workflow, last edited its cron line, or last re-enabled it. Results from before the failure are still committed.

| Exit code 1 | Warning in the log only |
| --- | --- |
| EDGAR fails | California answers HTTP 403 (`warn_blocked: CA`) |
| Any other WARN failure, including New York's source check | WARN date gaps, missing EDGAR days |
| Claude sign-in, a request or a search fails, for discovery too | A spending cap was reached, or discovery ran out of time (`discovery_incomplete`) |
| Airtable fails, or a candidate breaks the entry rules | Invalid model answer (`discovery_invalid_answer` for discovery), or a page `failed` or `unreachable` |
| `data/seen.csv` is malformed, or a file can't be written | Single bad rows skipped |
| The export refuses a record or stops | Cleanup warnings, such as 800 or more records |

The log gives the kind of failure for each source, never a URL or page text:

| In `errors` | Meaning |
| --- | --- |
| `warn_failed: TX HTTP 403` | The site refused the request. HTTP 403 usually means that it blocks us |
| `warn_failed: NY provenance` | New York was skipped: its dashboard no longer embeds the workbook we read, `robots.txt` doesn't allow the file, or one of those checks could not be made |
| `warn_failed: TX timeout` | The site was too slow. It often works in the next run |
| `warn_failed: TX ParseError`, or another error name | The file could not be read, or the connection failed |
| `warn_failed: TX WarnError` | The file broke one of our own checks, so its format has probably changed |
| `edgar_failed: HTTP 403` | The same codes, for SEC EDGAR |
| `discovery_failed: APITimeoutError`, or another error name | The discovery request failed. The other sources were still used |

For the full message, run `python -m src.collect_warn` on your own computer. **Never change the User-Agent or disguise the client to get past a block.** If a state blocks us, drop the state. California is the one exception: it blocks GitHub's servers, so we keep asking and log a warning.

A state that stays down sends an email after every run until it is fixed or removed.

### Reading a run log

Each run writes `logs/runs/<UTC time>-<job>.json`. In a pipeline log, `counts` shows how many layoffs reached each step and `reasons` says why some stopped.

- **`waiting`** is how many new layoffs were not searched, because of the caps or a failure. They are tried again until they leave the look-back window: 3 days for discovery, 7 for SEC filings, 45 for WARN notices.
- **`discovery_...`** counts what became of Claude's leads: `found` in its answer, `invalid`, `refused` because the page didn't support them, `unreachable`, `unchecked`, and `leads` that passed.
- **`merged_into_pending`** counts new layoffs that were added to a record already waiting for review.
- **Search order:** newly announced layoffs first, then 8-Ks that give only a percentage, then the largest headcount.
- **`edgar_no_clear_headcount`** counts 8-Ks skipped because their text has no single clear headcount or percentage.
- **To see names,** do a dry run on your own computer.

## 7. Coverage

**The tracker does not catch every layoff.** This section says what it looks for and what it can miss.

### What is collected

| Source | What it covers |
| --- | --- |
| SEC filings | Form 8-K with Item 2.05 (costs of exit or layoffs), if the text gives one clear headcount or percentage |
| WARN notices | Texas, Illinois, North Carolina, Washington and New York. California too, when its site doesn't block us |
| Discovery search | Layoffs of 100 or more employees, or 5% or more of the workforce, in any state, announced in the last 3 days by the company or reported by major news |

An entry also needs a human-first statement from the 12 months before the layoff was announced. A layoff without one is not published.

A human-first statement is the company or a named executive saying that it values its employees or their jobs: people first, job security, growing careers, investing in its workforce, or not replacing people with AI or automation. Claims about how training works, safety, quality, products or hiring don't count unless the quoted words also say that. **Code can't check this, so judge it for every candidate.**

**Some layoffs are added by hand.** A maintainer can list a known layoff as a seed. It passes the same kind of checks and review as any other, and needs a US headcount, but a person chose it. The one-time backfill also looks for layoffs from December 25, 2025 to December 23, 2026. So the tracker is not a random sample, and its rows can't be used to work out how common this is.

### What can be missed

- **Older layoffs.** A web search finds recent news better than old news, and old pages can be gone or behind a paywall.

- **Small layoffs outside the covered states.** There, only an SEC filing or the discovery search can find a layoff, and discovery ignores those under 100 employees and 5%.
- **California layoffs, while its site blocks us,** unless an SEC filing or the discovery search finds them.
- **Layoffs that the search doesn't surface.** A web search doesn't return everything, and it only looks back 3 days.
- **Pages that block us.** If we can't read a page, we can't check it, so we don't use it. We never disguise the client.
- **Name variants.** Sources can name one company differently, such as Google and Alphabet. We don't match these, so one layoff can appear as two candidates until a reviewer notices.
- **Layoffs that were never announced,** or that were reported without a number.

## 8. Known limits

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

The collector reads free, public files from six states:

| State | Official page | File read | Limits |
| --- | --- | --- | --- |
| California | [EDD](https://edd.ca.gov/en/jobs_and_training/Layoff_Services_WARN/) | XLSX | Blocks GitHub's servers with HTTP 403, so it is usually missing. Restarts every July 1; earlier years are PDF only and are not read |
| Texas | [TWC](https://www.twc.texas.gov/data-reports/warn-notice) | JSON from data.texas.gov | Can be a few days behind the TWC page |
| Illinois | [Illinois workNet](https://www.illinoisworknet.com/LayoffRecovery/Pages/IllinoisWARNData.aspx) | XLSX export behind the page's search | The export address is undocumented and may change. Some rows list several notice dates without saying which layoff each notice covers. They are kept with `multiple_notice_dates` set to true, the earliest notice and layoff dates, and the total headcount, so check them by hand |
| North Carolina | [Commerce](https://www.commerce.nc.gov/data-tools-reports/labor-market-data-tools/workforce-warn-reports) | CSV linked from the current year's report page | Last year's page is removed, so its notices can't be read once that happens |
| Washington | [ESD](https://fortress.wa.gov/esd/file/WARN/Public/SearchWARN.aspx) | The web page itself | Only the newest notices, 15 in December 2026. If they are all from the last 7 days, the log has a `warn_gaps` warning. The date received stands in for the notice date. See below for its PDFs |
| New York | [Department of Labor](https://dol.ny.gov/warn-dashboard) | CSV from the dashboard's Tableau workbook | The state doesn't publish the CSV's address, so it may change. See below |

- **Coverage:** see [Coverage](#coverage) for what this finds and misses.
- **Washington's PDFs:** when a notice links to one PDF on `wa.gov`, that PDF is the `Layoff URL`. The code checks its address but never opens it, so open it yourself. `Reviewer Notes` has the search page and the notice's location, type and date received, because the notice soon leaves the first page. If several notices are added up, `Layoff URL` is one of their PDFs, and the notes list the others. Without a PDF, `Layoff URL` is the search page. The search page doesn't say how long the state keeps the PDFs, so a link may stop working.
- **New York's source check:** the file is on public.tableau.com, not the state's site. Before each read, the collector confirms that the state's dashboard page still embeds the `WorkerAdjustmentRetrainingNotificationWARN` workbook, and that Tableau's `robots.txt` allows the file. If not, New York is skipped with `warn_failed: NY provenance`. Those two addresses are the only ones the code may open on that host.
- **Late notices:** states can publish a notice weeks after its date, so runs should look back several weeks.
- **Files change:** states replace these files. Each record keeps the fetch date and the file's SHA-256, but the project doesn't keep a copy of the file.
- **When a state fails:** its site is down, is blocking us, or has changed its format. Fix the parser, or remove the state. Never disguise the client to get past a block.

### Airtable

`src/airtable.py` creates `Pending` candidates, adds notes to them, reads `Approved` and `Rejected` records and runs the weekly cleanup. It never sets a record to `Approved`. In an existing record it only ever changes `Reviewer Notes`, and only while the record is `Pending`.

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
- **Three dates:** `Layoff Announced` is when the layoff became known: the notice, filing or announcement date. `Layoff Date` is when it takes effect. `Gap (weeks)` runs from `Statement Date` to `Layoff Announced`.
- **Late notices:** `Layoff Announced` can be after `Layoff Date`. If the statement was not made before `Layoff Date` either, `Reviewer Notes` has a CHECK line.
- **Leading apostrophes:** a cell that a spreadsheet could run as a formula, such as one starting with `=`, `+`, `-` or `@`, gets one `'` in front. Remove that one apostrophe to get the exact text.

### Discovery search

`src/discover.py` sends one Claude request per run, before the statement searches. It looks for layoffs of 100 or more employees, or 5% or more of the workforce, announced in the last 3 days.

- **Claude's answer is only a lead.** Code fetches the page and keeps the lead only if the company name is on it, and the number is in a sentence about job cuts. A number that is not on the page is dropped.
- **Which page is used:** the company's own page or a press-release wire first, then news. The other page is listed in `Reviewer Notes`.
- **`Layoff Source` comes from the address:** a press-release wire, sec.gov, or a site named exactly after the company is `Company statement`. Everything else is `News`, including a company site with a shorter name than the company's. Correct it by hand if needed.
- **Always check a `News` entry:** approve it only if the article credits the number to the company, a named executive or a filing. The note says so every time.
- **Dates and numbers:** `Layoff Announced` and `Layoff Date` are both the day of the announcement, and the number may be worldwide. Both are always flagged.
- **Limits:** 10 layoffs and 4 minutes of page checks per run. A page that blocks us is only counted. The layoff can be found again, perhaps on another page, until it is 3 days old.

### One layoff, several sources

The Candidate ID uses the company and month, so an announcement and a later WARN notice get different IDs. The pipeline treats sources within 3 months of each other as probably the same layoff:

| When | What happens |
| --- | --- |
| Both are new in the same run | The 8-K or WARN notice is the main source. The announcement goes in its `Reviewer Notes`, with a CHECK if it is older than `Layoff Announced` |
| The earlier record is still `Pending` | The new source is added to its `Reviewer Notes`. Nothing else in the record changes, and no new record is made |
| The earlier record was reviewed, or none was made | The new one goes on as its own candidate, flagged as a possible duplicate |
| Two WARN notices, or two 8-Ks, in different months | They stay separate and are flagged, because they can be two layoffs |

- **If a note joins two layoffs that are really separate,** add the second one to Airtable by hand. The pipeline has marked it as seen.
- **A dry run can't look in Airtable,** so it searches these layoffs as new ones.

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
- **The statement's date:** if it is not on the page, `Reviewer Notes` has a CHECK line. Claude gave the date, so confirm it by hand.
- **End of the quote:** one comma or semicolon at the end is removed before the check. Nothing else in the quote is changed.
- **Meaning is not checked:** code can't tell who said the quote, or whether the text around it changes its meaning. A reviewer must read the page, even for a `verified` result.
- **Pages built with JavaScript:** only the HTML that the server sends is read. A quote that a script adds later is marked `failed`. So is a page that shows a bot check instead of the article.
- **Hidden text:** styles are not applied, so text that the page hides with CSS counts as being on the page.
- **Sites that block bots:** these are `unreachable`. Never disguise the client to get past a block.
- **PDFs:** the standard library can't read their text reliably, so they are never checked.
- **Company names:** the full name must appear, apart from a legal ending such as Inc or LLC. Names with a site or "DBA" added, which some WARN notices have, usually need review.
- **Domains:** `www.` is ignored, and a domain matches its own subdomains. Two different subdomains, such as `news.` and `ir.`, count as different domains and need review.
- **Private addresses:** a site is refused if any of its addresses is not public. The blocked ranges are listed in `BLOCKED_NETWORKS`.

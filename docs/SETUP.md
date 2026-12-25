# Setup and operations guide

## 1. Accounts and costs

### Claude API

The pipeline searches with `claude-haiku-5-5`, and `claude-sonnet-5-6` makes a second check of each quote. [Prices](https://platform.claude.com/docs/en/about-claude/pricing) as of December 2026:

| Item | Price |
| --- | --- |
| Web search | $0.01 each |
| Haiku input tokens | $0.10 per million ($0.50 for prompts over 100,000 tokens) |
| Haiku output tokens | $0.50 per million ($2.50 for prompts over 100,000 tokens) |
| Sonnet input tokens | $2 per million |
| Sonnet output tokens | $10 per million |

These caps are in `src/config.py`. Raising one needs maintainer approval and an update to this section.

| Cap | Value | Setting |
| --- | --- | --- |
| Spend per run | $0.18 | `MATCH_MAX_DOLLARS_PER_RUN` |
| Discovery searches per run | 4, over two requests | `DISCOVERY_MAX_SEARCHES` |
| Searches to confirm a lead, per run | 2 | `CONFIRM_MAX_SEARCHES_PER_RUN` |
| Layoffs researched per run | 4 | `MATCH_MAX_COMPANIES_PER_RUN` |
| AI evidence searches per layoff | 2 | `EVIDENCE_MAX_SEARCHES` |
| People-first searches per layoff | 2 | `MATCH_MAX_SEARCHES_PER_COMPANY` |
| Set aside before a search to confirm a lead | $0.02 | `CONFIRM_RESERVE_DOLLARS` |
| Set aside before each layoff | $0.07 | `MATCH_RESERVE_DOLLARS` |
| Set aside before a people-first search | $0.05 | `STATEMENT_RESERVE_DOLLARS` |

A run starts a layoff only while $0.11 or less has been spent, because $0.07 is set aside for its AI evidence search and the second check. It looks for a people-first statement only while $0.13 or less has been spent. Otherwise the entry goes ahead without one. Discovery goes first and counts toward the total. A request that times out counts as $0.035, because it may still have been billed.

About what each part costs:

| Part | Cost |
| --- | --- |
| Discovery: 2 requests with 2 searches each | $0.05 |
| A search to confirm a lead | $0.013 |
| One [discovery test](#testing-the-discovery-search) | $0.05 |
| A layoff with no link to AI | $0.026 |
| The second check of one quote | $0.01 to $0.03 |
| A layoff with an AI quote and a people-first statement | $0.10 |

| What a month costs | Per month |
| --- | --- |
| **Scheduled runs, worst case:** 62 runs in 31 days, each at its $0.18 cap | **$11.16** |
| **Seeds, worst case** | **$3.50** |
| **Most in one month** | **$14.66** |

- **The project's limit is $15 a month** (`CLAUDE_MAX_DOLLARS_PER_MONTH`). A test checks that the worst month stays under it.
- **Not included:** pipeline runs that you start by hand, dry runs too, at up to $0.18 each, and discovery tests, about $0.05 each. In the worst month, only $0.34 is left for them. Dry runs and discovery tests are not in the logs in `logs/runs/`.
- **WARN notices** for fewer than 250 employees cost nothing: they are not searched for (`WARN_MIN_SEARCH_EMPLOYEES`).
- **Discovery** is two requests per run that look for newly announced layoffs, and at most 2 searches to confirm what they found. All of it counts toward the $0.18, so a run that uses both has room for about 2 AI evidence searches instead of 3. See [Discovery search](#discovery-search).
- **The costs of the parts are estimates.** Discovery's is based on real runs with one request instead of two. Check the others against the `dollars` in the run logs.
- **The ceiling can be passed by one request.** The API has no limit on the size of search results, and the code learns a request's cost only when it ends. The run then stops.
- **Set a [monthly spend limit](https://platform.claude.com/spending/spend-limits) in the Claude Console** to the project's $15. It is the backstop if the caps in the code fail.

**The backfill has caps of its own,** on top of the scheduled runs. Seeds use them, and so would the paused `weeks` mode:

| Cap | Value | Setting |
| --- | --- | --- |
| Whole backfill | $12.00 | `BACKFILL_MAX_DOLLARS` |
| Per run | $0.50 | `BACKFILL_MAX_DOLLARS_PER_RUN` |
| Per month | $3.50 | `BACKFILL_MAX_DOLLARS_PER_MONTH` |

**The $12.00 total never resets.** Once it is used up, seeds stop until a maintainer raises it.

### Airtable

Airtable is on the Free plan and costs nothing. The plan allows [1,000 API calls per workspace per month](https://support.airtable.com/docs/managing-api-call-limits-in-airtable), [1,000 records per base](https://support.airtable.com/docs/airtable-plans) and 5 requests per second. The call limit covers the whole **workspace**, so give this base a workspace of its own.

Monthly API calls, for a 31-day month:

| Job | Runs | Expected | Busiest | Worst case (hard caps) | Cap per run |
| --- | --- | --- | --- | --- | --- |
| Pipeline, twice a day | 62 | 186 | 248 | 434 | 7 |
| Export reviewed records, twice a day | 62 | 124 | 186 | 310 | 5 |
| Cleanup, weekly | 5 | 40 | 50 | 110 | 22 |
| **Total** | | **350** | **484** | **854** | |

- **Limit we set:** the worst case must stay at 900 or less. A test checks it.
- **Pipeline calls:** one to look for `Pending` records of the same layoff, one to add notes if it finds any, and two to create candidates.
- **Expected:** every run looks for Pending records and has a candidate, none needs a note, and Airtable holds up to 200 records in total. The export reads the Approved and Rejected ones together, 100 per call.
- **Busiest:** every run also adds notes and creates 4 candidates, all are approved within a day, and the cleanup keeps up.
- **Worst case:** every run reaches its cap in `src/config.py` (`AIRTABLE_MAX_REQUESTS_...`). Retries count toward the caps. The export's cap covers 500 `Approved` and `Rejected` records, or 400 with one retry. With more, the export fails with `export_failed` and publishes nothing: delete `Rejected` records that have no row in `data/entries.csv` by hand, or ask for a higher cap.
- **Seeds:** at most 11 calls per run. A run refuses to start if the calls logged this month, the scheduled runs still to come at their caps, and its own cap add up to more than 900. So early in a full month only about 4 runs fit, and later more do.
- **Not included:** other extra runs by hand, and anything else that uses the workspace's API.
- **Over the limit:** Airtable gives one 30-day grace period, once. After that it refuses calls until the 1st of the next month (UTC).

### Cloudflare

A Cloudflare Worker starts the scheduled runs. It fits the [Free plan](https://developers.cloudflare.com/workers/platform/limits/) and costs nothing: it uses 1 of the 5 cron triggers and about 24 of the 100,000 daily requests. No payment method is needed. Don't turn on a paid plan.

### The Airtable table

`python3 scripts/setup_airtable.py` creates the `Entries` table once, with a temporary token that can change the table's structure. Then add the `Gap (weeks)` field by hand, as a formula:

```text
IF({Statement Date}, DATETIME_DIFF({Layoff Announced}, {Statement Date}, 'weeks'), BLANK())
```

The pipeline's own token can't add or change fields, so any later change to them is made by hand.

| Field | Type | Notes |
| --- | --- | --- |
| `Scope` | Single select: `US`, `Worldwide`, `Outside US` | Where the number applies. For `Outside US`, the country is in `Reviewer Notes` |
| `AI Link` | Single select: `AI cited`, `AI in context` | See [What makes an entry](#what-makes-an-entry) |
| `AI Quote`, `AI Speaker`, `AI Statement Date`, `AI Statement URL` | Long text, single line text, date, URL | Always filled in |
| `Statement Quote`, `Speaker`, `Statement Date`, `Statement URL` | The same types | The people-first statement: all four filled in, or all blank |
| `Layoff Source` | Single select: `SEC 8-K`, `WARN notice`, `Company statement`, `News`, `SEC 6-K` | |

**A table made before `Scope` and `AI Link` existed** needs these steps, in this order. Pause the pipeline first with `gh workflow disable pipeline.yml`.

Before the matching code is pushed:

1. Finish with every old record in `Entries`: they have no AI evidence, so the export would refuse them. Delete them, including any published one whose row the push removes. Do the last steps close together, because the export runs every day at 6:45 AM and 12:45 PM New York time.
2. Add `Scope` and `AI Link` as single selects with the options above, spelled exactly like that.
3. Add `AI Quote` (long text), `AI Speaker` (single line text) and `AI Statement Date` (date, ISO format, no time). `AI Statement URL` already exists.
4. Add the option `SEC 6-K` to `Layoff Source`.
5. Change the `Gap (weeks)` formula to the one above. The old one gives an error when there is no statement.

After the push:

6. Delete the field `Confirmed AI-Related`.
7. In `Seeds`, rename `US Employees Cut` to `Employees Cut`.
8. Run `gh workflow enable pipeline.yml`, then a dry run, then the export. The export should give no errors.

If a field or option is missing, Airtable refuses every new candidate and every export.

### The Seeds table

`Seeds` is a second table in the same base, for layoffs that you add by hand. The pipeline's token already covers the whole base, so it needs no new access. Create it by hand with these exact names:

| Field | Type |
| --- | --- |
| `Company` | Single line text (the first field) |
| `Layoff URL` | URL |
| `Layoff Announced` | Date, ISO format, no time |
| `Employees Cut` | Number, no decimals. Optional |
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
| `GITHUB_TOKEN` (the scheduler's) | Cloudflare Worker secret. Nowhere else |
| `DISCOVERY_TEST_COMPANY` | GitHub repository secret. A company name for the [discovery test](#testing-the-discovery-search), so it doesn't need rotating |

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

### The scheduler's GitHub token

The scheduler needs a GitHub token to start workflows. **Rotate before: 1 year after you create it.** Put the exact expiry date in your calendar, with a reminder 2 weeks earlier. Once the token expires, no scheduled run starts, and the Worker sends no email about it.

1. On GitHub, open **Settings > Credentials > Fine-grained personal access tokens** and choose **Generate new token**.
2. Name it `botsourced-scheduler`, choose `coldwire-labs` as the resource owner, and set it to expire in 1 year.
3. Under **Repository access**, choose **Only select repositories**, then `coldwire-labs/botsourced`.
4. Under **Repository permissions**, set **Actions** to **Read and write**. GitHub adds **Metadata: Read-only** by itself. Add nothing else.
5. Copy the token. GitHub shows it only once.
6. In `scheduler/`, run `npx wrangler secret put GITHUB_TOKEN` and paste it when asked. Never put it in a file or on the command line.

To rotate it, make a new token in the same way, run step 6 again, check the next run, then delete the old token. If it may have leaked, delete it on GitHub first.

**What it can do:** start, cancel and disable any workflow in this repo, including the backfill and the discovery test, and delete run logs. It can't change code or read secrets. The spending caps still apply to every run.

## 3. Cost and secrets rules

- **The Claude API has no stored key.** GitHub Actions signs in with Workload Identity Federation, and local runs use the `ant` CLI sign-in. `src/match.py` refuses to run if `ANTHROPIC_API_KEY` or `ANTHROPIC_AUTH_TOKEN` is set, even to an empty value, because either one replaces federation.

- **Everything GitHub Actions produces here is public:** run logs, workflow output and artifacts. They hold totals and fixed reasons only, never the name or text of an unpublished candidate.

## 4. Repo security settings

- **Ruleset on `main`:** `protect-main` blocks deleting the branch and force pushes. Requiring pull requests as well would stop the workflows from committing.
- **Actions permissions:** read-only by default. Only a job that calls Claude gets `id-token: write`, and only `commit.yml` gets `contents: write`.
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

The scheduler has its own tests, without dependencies. They need [Node.js](https://nodejs.org):

```sh
cd scheduler
node --test
```

### Running the pipeline by hand

```sh
python -m src.run pipeline --dry-run
```

A dry run collects, searches and checks as usual, then prints the candidates it would create. It makes no Airtable calls and changes no files, so it needs no Airtable token. **It does spend Claude credit**, up to the $0.18 cap, and needs the `ant` CLI sign-in.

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
| `backfill.yml` | Checks the layoffs in the Seeds table. Started by hand only | `data/seen.csv`, its run log |
| `discovery-test.yml` | Tries the discovery search on past dates. Started by hand only | Nothing |
| `commit.yml` | Called by the first four. Checks their files and commits them | |

- **One at a time:** the first four share a concurrency group, and waiting runs queue up.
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

GitHub's own schedules never fired in this repo, so a Cloudflare Worker, `botsourced-scheduler`, starts the workflows. Its code is in `scheduler/`. It wakes up every hour at :45 and starts what is due in New York time, so daylight saving needs no change:

| Workflow | When, New York time |
| --- | --- |
| `pipeline.yml` | 4:45 AM and 5:45 PM every day |
| `export.yml` | 6:45 AM and 12:45 PM every day |
| `cleanup.yml` | 2:45 PM every Sunday |

- **These pipeline runs are real runs,** not dry runs. They spend Claude credit and create `Pending` records. The Worker sends `dry_run=false`. The dry-run default applies only when you start a run by hand.
- **On GitHub they look like runs started by hand,** with the event `workflow_dispatch`, by the owner of the token.
- **To change a time,** edit `scheduler/schedule.mjs`, `SCHEDULE` in `src/backfill.py` (the Airtable budget counts the runs from it), `SLOTS` in `tests/test_workflows.py` and this table together. Then deploy again. Pushing to GitHub doesn't update the Worker.
- **Don't add `schedule:` to a workflow.** If GitHub's schedules start to work, every job would run twice.
- **A missed run is not repeated.** Each pipeline run looks back several days, so the next one catches up.

#### Deploying the scheduler

You need a free Cloudflare account, [Node.js](https://nodejs.org) and [the token](#the-schedulers-github-token). `npx` downloads Cloudflare's Wrangler tool when it is needed.

**On a new Cloudflare account,** first open **Workers & Pages** once in the [dashboard](https://dash.cloudflare.com). This creates the account's `workers.dev` subdomain. Without one, the cron trigger fails with code 10063. The Worker itself stays off that address, because of `workers_dev = false`.

From the repo root:

```sh
cd scheduler
npx wrangler login
npx wrangler deploy
npx wrangler secret put GITHUB_TOKEN
```

`login` opens the browser. The secret comes last because it belongs to the Worker, which the first deploy creates. A slot that falls between the two commands fails and starts nothing. After a change to the code, only `npx wrangler deploy` is needed. The secret stays. A new or changed cron trigger can take [up to 15 minutes](https://developers.cloudflare.com/workers/configuration/cron-triggers/) to work.

#### Checking the scheduler

In the [Cloudflare dashboard](https://dash.cloudflare.com), open **Workers & Pages** and choose `botsourced-scheduler`:

- **Settings > Trigger Events > View events** lists the last 100 runs and whether each one failed. For a new Worker, it can take 30 minutes to fill.
- **Observability** has the logs, for up to 7 days. Each line is a workflow name and GitHub's answer. An hour when nothing is due has no such line.

| Log line | Meaning |
| --- | --- |
| `pipeline.yml: HTTP 200` or `HTTP 204` | GitHub accepted it. See the run with `gh run list --workflow pipeline.yml` |
| `HTTP 401` | The token is missing, wrong or expired. [Replace it](#the-schedulers-github-token) |
| `HTTP 403` or `HTTP 404` | The token doesn't cover this repo or lacks Actions write, or the workflow file was renamed |
| `HTTP 422` | GitHub refused the request: the workflow is disabled, or its inputs have changed |
| `no answer` | GitHub couldn't be reached within 30 seconds. The run may still have started, so check before you start it by hand |

Check once a month, and whenever `logs/runs/` has no new log for a day.

#### Pausing the scheduler

- **One workflow:** `gh workflow disable pipeline.yml`, and `gh workflow enable pipeline.yml` to start it again. While it is disabled, it can't be run by hand either, and the Worker shows a failed run at its times.
- **Everything:** in `scheduler/wrangler.toml`, set `crons = []` and run `npx wrangler deploy`. Don't remove or comment out the line: Cloudflare then [keeps the old trigger](https://developers.cloudflare.com/workers/wrangler/configuration/). To start again, restore `crons = ["45 * * * *"]` and deploy. Both can take up to 15 minutes to work. A test fails while it is paused, so that a pause isn't committed by accident.
- **For good:** `npx wrangler delete` in `scheduler/` removes the Worker and its secret. Then delete the token on GitHub.

### Testing the discovery search

`discovery-test.yml` runs the discovery search on past dates, to see whether it finds a layoff that you know about. It makes the two discovery requests and checks the pages and SEC filings as usual, but makes no paid search to confirm a lead. It has no Airtable access, saves nothing and commits nothing.

1. Store the company to look for. The command asks for the name, so it stays out of your shell history. Use the short name that every article uses:

   ```sh
   gh secret set DISCOVERY_TEST_COMPANY
   ```

2. Start the test with the first and last announcement date, at most 4 days in all. `plan` is `ai_and_tech` (the morning search, and the default) or `everything_else` (the evening one):

   ```sh
   gh workflow run discovery-test.yml -f start=YYYY-MM-DD -f end=YYYY-MM-DD -f plan=ai_and_tech
   ```

3. Read `control` in the log:

| `control` | Meaning |
| --- | --- |
| `control_passed` | Claude listed the company, and an allowed page or an SEC filing supported it. The `confirmed_...` counts are above 0 if a lead was confirmed |
| `control_unconfirmed` | Claude listed it from a news site that can't support an entry, and nothing confirmed it. `control_reason` says why. The pipeline might still confirm it with a paid search |
| `control_refused` | Claude listed it, but our checks refused it. `control_reason` says why |
| `control_not_returned` | Claude did not list it. The `left_out_...` counts may show why |
| Empty | There was no usable answer. See `errors` |

- **Never name the company** in an input, a commit or an issue. The log is public.
- **Cost:** about $0.05. The run fails with `discovery_test_over_limit` if both requests together cost more than $0.06 (`DISCOVERY_TEST_MAX_DOLLARS`). This is checked afterwards, because the API can't stop a request at a price. A request is never repeated after it may have been billed.
- **One test is not proof.** Claude's answers vary, and there is more news about past dates now than there was then.

### Seeds and the paused backfill

`backfill.yml` has no schedule. Each run is a real run: it spends Claude credit and creates `Pending` records.

```sh
gh workflow run backfill.yml -f mode=seeds
```

It checks up to 10 rows of the [Seeds table](#the-seeds-table) that have no `Result`. The $0.50 cap is enough for about 5 layoffs that have both quotes, and for more if some have no link to AI. The rest stay blank for the next run.

- **Fill in** `Company` as the page writes it, `Layoff URL` and `Layoff Announced`. Fill in `Employees Cut` if the page gives several numbers, a range or an upper limit.
- **Which pages count:** the company's own site, a filing, a press-release wire, or a [listed news outlet](#which-sites-count).
- **For a page on sec.gov,** the code gets the form type from the SEC and sets `Layoff Source` to match. See [SEC filings](#sec-filings).
- **Lead lists are for reading only.** Never link a seed to a layoff tracker or list. Find the company's own page or a listed outlet, and link to that. TechCrunch's terms don't allow automated reading, so the code never opens it.
- **A seed may look again** at a layoff that the pipeline already looked at, but not at a published one. If `Entries` still has a record for the layoff, that record is not changed. Delete it first to get a new one.
- **For a WARN notice,** link to the state's own page. The code then looks for the company in the files of the six states it reads, within 14 days of your date, and uses the state's date and number. It can't read PDFs, or notices from other states. Washington's list has only the newest notices.
- **Never name a company in a workflow input, a commit or an issue** before it is published. The table is private, and this repo is not.

| Result | Meaning |
| --- | --- |
| `sent to review` | It is in `Entries` as `Pending` |
| `added to a record that already waits for review` | It is in that record's `Reviewer Notes` |
| `already has a record in Airtable...` | A record for the company and month exists, and was left alone |
| `already published...` | The company and month are in `data/entries.csv` |
| `no clear figure on the page...` | Fill in `Employees Cut`, exactly as the page gives it |
| `no link to AI found` | The layoff was fine, but Claude found no quote that fits |
| `AI quote refused...`, `AI quote page failed...` or `second check refused...` | A quote was found, but it failed a check |
| Blank after a run | Not reached, or a request failed. The next run tries again |
| Anything else | What to fix in the row, or why the page can't be used |

To try a seed again, fix the row and clear its `Result`.

- **Never delete a backfill log.** The caps count the dollars in the logs. If a run's commit fails, its spending is not counted, and the Claude Console limit is the backstop.

**The `weeks` mode is paused** (`BACKFILL_WEEKS_PAUSED` in `src/config.py`). It searched past weeks for layoffs, and 4 of its 52 weeks were done with the old entry rule. To start it again, a maintainer must approve the cost, turn the setting off, add `weeks` to the options in `backfill.yml`, and decide how to search those 4 weeks again: the logs list them as done.

| In `errors` | Meaning |
| --- | --- |
| `backfill_refused: the weeks mode is paused` | See above |
| `backfill_refused: the spending cap...` | This month's cap or the $12 total is used up |
| `backfill_refused: it could pass the monthly Airtable limit` | Try again later in the month, or next month |
| `setup_failed: HistoryError` | A log in `logs/runs/` can't be read, so past spending is unknown. Restore it from git |

### When a run fails

GitHub [emails](https://docs.github.com/en/actions/concepts/workflows-and-actions/notifications-for-workflow-runs) the person who started a run when it fails, if their notification settings allow it. For a scheduled run, that is the owner of the scheduler's token. If a run never started, see [Checking the scheduler](#checking-the-scheduler). Results from before the failure are still committed.

| Exit code 1 | Warning in the log only |
| --- | --- |
| EDGAR fails, also when it is asked to confirm a lead | California answers HTTP 403 (`warn_blocked: CA`) |
| Any other WARN failure, including New York's source check | WARN date gaps, missing EDGAR days |
| Claude sign-in, a request or a search fails, for discovery too | A spending cap was reached, discovery ran out of time (`discovery_incomplete`), or a site refused Claude's search (`discovery_domains_refused`) |
| Airtable fails, or a candidate breaks the entry rules | Invalid model answer (`discovery_invalid_answer` for discovery), or a page `failed` or `unreachable` |
| A recent run log can't be read (`logs_unreadable`) | The second check gave no usable answer (`second_check_unusable`). The layoff is tried again |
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
| `discovery_failed: APITimeoutError`, or another error name | A discovery request, or a search to confirm a lead, failed. Everything else was still used |
| `sec_lookup_failed: HTTP 403`, or another code | The SEC's files could not be read, to confirm a lead or to find a filing's form type. A layoff whose form is not known goes on as `SEC 8-K`, with a CHECK line |

**If a log has the warning `discovery_domains_refused`,** a news outlet has begun to block Claude's search. Nothing was billed for the refused request, and the other one got all 4 searches. A dry run on your own computer shows which site it was. Add it to `SEARCH_BLOCKED_OUTLETS` in `src/config.py`, or the warning comes back in every run.

For the full message of a WARN failure, run `python -m src.collect_warn` on your own computer. **Never change the User-Agent or disguise the client to get past a block.** If a state blocks us, drop the state. California is the one exception: it blocks GitHub's servers, so we keep asking and log a warning.

A state that stays down sends an email after every run until it is fixed or removed.

### Reading a run log

Each run writes `logs/runs/<UTC time>-<job>.json`. In a pipeline log, `counts` shows how many layoffs reached each step and `reasons` says why some stopped.

- **`waiting`** is how many new layoffs were not finished, because of the caps or a failure. They are tried again until they leave the look-back window: 3 days for discovery, 7 for SEC filings, 45 for WARN notices.
- **`searched_sec`, `searched_discovery`, `searched_warn`** count the layoffs that an AI evidence search was made for, by main source.
- **`warn_under_250`** counts new layoffs that were not searched for, because WARN notices are the only source and add up to fewer than 250 employees over all states. They are not in `waiting`, and not marked as seen: they are counted again in each run, and searched for once more notices or an announcement come.
- **`discovery_results`** is how many different pages the searches returned. The next five split them by site: `results_listed` (outlets in `MAJOR_OUTLETS`), `results_wire`, `results_sec`, `results_blocked` (sites that we tell the search to leave out, so it should be 0) and `results_other`. The last one includes companies' own sites, because code can't tell those from other news sites.
- **`left_out_...`** is Claude's own count of the layoffs that it saw and did not list, by reason. Treat it as a guide: code can't check it.
- **`discovery_...`** counts what became of Claude's leads: `found` in its answer, `invalid`, `refused` because the page didn't support them, `unreachable`, `unchecked`, `repeated` because the first request had already given the company, `unconfirmed`, and `leads` that passed.
- **`confirmed_sec`, `confirmed_company`, `confirmed_outlet`** count the leads from other news sites that were confirmed, by what confirmed them. A press wire counts as the company. `confirmation_searches` is how many paid searches that took.
- **`unconfirmed: ...` in `reasons`** says why a lead was not confirmed: `no SEC filing or allowed page found`, `the page found does not give the number`, or `no budget left to search`.
- **`merged_into_pending`** counts new layoffs that were added to a record already waiting for review.
- **`ai_quotes_found`, `no_ai_quote`** count the results of the AI evidence search.
- **`second_check_confirmed`, `..._lowered`, `..._rejected`, `..._unusable`** count the second check's answers, for both kinds of quote.
- **`verified`, `needs_review`, `failed`, `unreachable`** count page checks, also for both kinds.
- **`edgar_days_done`** lists the days of SEC filings that need no more work. The next runs skip them.
- **Search order:** layoffs whose announcement mentions AI first, then newly announced ones, then those that give only a percentage, then the largest. A WARN notice with no other source comes after every SEC filing and announcement, because notices don't give a reason.
- **`edgar_no_clear_headcount`** counts Item 2.05 filings skipped because their text has no single clear headcount or percentage.
- **To see names,** do a dry run on your own computer.

## 7. Coverage

**The tracker does not catch every layoff.** This section says what it looks for and what it can miss.

### What is collected

| Source | What it covers |
| --- | --- |
| SEC filings | Form 8-K with Item 2.05 (costs of exit or layoffs), if the text gives one clear headcount or percentage. Form 8-K with Item 2.02, 7.01 or 8.01, and Form 6-K from foreign companies, only if one sentence gives the size of a new layoff. Their press releases (EX-99) are read too |
| WARN notices | Texas, Illinois, North Carolina, Washington and New York. California too, when its site doesn't block us |
| Discovery search | Layoffs of 100 or more employees, or 5% or more of the workforce, anywhere in the world, announced in the last 3 days. It looks for layoffs linked to AI first |

**Some layoffs are added by hand.** A maintainer can list a known layoff as a seed. It passes the same checks and review as any other, but a person chose it. The searches also look for a link to AI on purpose. So the tracker is not a random sample, and its rows can't be used to work out how many layoffs are linked to AI.

### What makes an entry

A layoff is listed only with a link to AI, in the company's own words:

| `AI Link` | The company or a named executive says that | When |
| --- | --- | --- |
| `AI cited` | The cuts are because of AI, automation or agents, or AI will do work that the people losing their jobs did | Within about 3 months (92 days) before or after the announcement |
| `AI in context` | The company has a plan to move to, or invest in, AI, automation or agents | The same |

- **These never count:** reported AI spending, AI products for customers, risk warnings, general opinions about AI, and what analysts, journalists or unnamed sources think.
- **Earnings calls count** if the company publishes the transcript or a listed outlet quotes a named executive. The quote must be on that page word for word.
- **Quotes are at most 14 words** and are checked on the page by code.
- **A people-first statement is optional.** It is the company or a named executive saying, in the 12 months before the announcement, that it values its employees or their jobs: people first, job security, growing careers, investing in its workforce, or not replacing people with AI. Claims about how training works, safety, quality, products or hiring don't count.

**Each quote is checked three times:** by code, by a second model, and by you. **You decide.** The first two can be wrong about meaning, so read the page for every candidate.

### Which sites count

Each URL must be on the company's own site, sec.gov, a press-release wire, a state's WARN page, or one of the news outlets in `MAJOR_OUTLETS` in `src/config.py`. Adding an outlet needs maintainer approval. The code decides from the address:

- **A site named like the company** counts as its own, but gets a CHECK line in `Reviewer Notes` unless the names match exactly.
- **An outlet on the list may still block us.** Then its page can't be checked, and it isn't used.
- **`robots.txt` comes first.** Before any page on a listed outlet is opened, the code reads that outlet's `robots.txt`, once per run. It follows the rules for Botsourced, or those for every robot (`*`) if there are none for us. If they don't allow the page, it is refused with `robots.txt does not allow us`. If the file can't be read, the page isn't opened either. A site without the file has no rules. This is not needed for the company's own site, sec.gov or a press wire.
- **17 outlets block Claude's search:** Reuters, AP, the BBC (bbc.com and bbc.co.uk), The New York Times, The Wall Street Journal, the Financial Times, The Guardian, The Economist, MarketWatch, The Verge, The Globe and Mail, the Los Angeles Times, Politico, USA Today, DW and The Straits Times. Claude's API refuses a whole request that names one of them, because these sites don't let Anthropic's crawler in. So `SEARCH_BLOCKED_OUTLETS` keeps them out of the first discovery request, and Claude's searches don't return their pages. They stay in `MAJOR_OUTLETS`, because a [seed](#the-seeds-table) may link to one if our own page check can open it. Last checked on December 23, 2026.
- **Any other news site can only give a lead.** Its page is never opened and never supports an entry. Trade sites such as Music Business Worldwide and DJ Mag are used this way.
- **Never a lead:** the trackers, aggregators, republishers, forums and blogs in `LEAD_BLOCKED_DOMAINS`, and social media.
- **Never read:** the sites in `NO_FETCH_DOMAINS`, now only TechCrunch, whose terms don't allow automated reading.

### What the site says

The site shows what companies said. It never says that AI caused a layoff.

| Entry | Words on the site |
| --- | --- |
| `AI cited` | "Linked the cuts to AI" |
| `AI in context`, from the same announcement | "Mentioned AI alongside the cuts" |
| `AI in context`, from another date | "Mentioned AI N weeks before the cuts", or "after the cuts" |
| Scope | "400 worldwide", "536 in the US" |
| Footer | "We show what each company said. We don't claim that AI caused any layoff." |

### What can be missed

- **Links to AI that we don't find.** Two searches per layoff can miss a quote, and many companies give no reason. A missing layoff doesn't mean that AI played no part.
- **Quotes behind a paywall, in a PDF or in a video.** Code can't read them, so they are not used.
- **Older layoffs.** A web search finds recent news better than old news, and old pages can be gone.
- **Small layoffs outside the US and the covered states.** There, only an SEC filing or the discovery search can find a layoff, and discovery ignores those under 100 employees and 5%.
- **Layoffs of under 250 people that only a WARN notice shows.** We don't search for a link to AI for them.
- **California layoffs, while its site blocks us,** unless an SEC filing or the discovery search finds them.
- **Layoffs that only an unlisted news site reports.** Without an SEC filing, a company page or a listed outlet that confirms it, a lead is only counted.
- **Layoffs that the search doesn't surface.** A web search doesn't return everything, and it only looks back 3 days.
- **Pages that block us.** If we can't read a page, we can't check it, so we don't use it. We never disguise the client.
- **Name variants.** Sources can name one company differently, such as Google and Alphabet. We don't match these, so one layoff can appear as two candidates until a reviewer notices.
- **Layoffs that were never announced,** or that were reported without a number.

## 8. Known limits

### Runs stop if the scheduler stops

If the scheduler's token expires or its Worker is removed, no scheduled run starts and nothing sends an email. See [Checking the scheduler](#checking-the-scheduler). GitHub's rule that turns off schedules after 60 days without activity doesn't matter here, because no workflow has one.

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

`src/discover.py` sends two Claude requests per run, before the other searches. It looks for layoffs of 100 or more employees, or 5% or more of the workforce, announced anywhere in the last 3 days. The morning run looks for layoffs linked to AI and at technology companies. The evening run looks at other industries and at companies outside the US.

| Request | Searches | Where it looks |
| --- | --- | --- |
| First | 2 | Only sec.gov, the press wires and the listed outlets that let Claude's search in |
| Second | 2 | Everywhere except social media, `NO_FETCH_DOMAINS` and `LEAD_BLOCKED_DOMAINS` |

If a site on the first list refuses Claude's search, the second request gets all 4 searches and the log has the warning `discovery_domains_refused`.

**A lead from any other news site must be confirmed.** The code never opens that page. It tries these in order and stops at the first that gives the number in a sentence about job cuts:

1. The SEC filings that this run has already read.
2. The company's 8-K and 6-K filings from 1 day before to 6 days after the announcement (`src/sec_lookup.py`). Claude gives the company's name, plus its full registered name and stock ticker if a page has them. One of the three must match the SEC's list exactly, apart from punctuation and endings such as Inc. If they lead to more than one company, none is used. The filing must also name the company as the news does, so a wrong ticker confirms nothing.
3. The company page or listed outlet that Claude gave, if any.
4. One paid search for such a page, at most 2 per run.

What confirms the layoff becomes the `Layoff URL`. The lead's address goes in `Reviewer Notes`, marked as not read. If nothing confirms it, it is only counted, without a name.

- **Claude's answer is only a lead.** Code fetches the page and keeps the lead only if the company name is on it, and the number is in a sentence about job cuts. A number that is not on the page is dropped.
- **Which page is used:** the company's own page or a press-release wire first, then news. The other page is listed in `Reviewer Notes`. [Other sites](#which-sites-count) can only give a lead.
- **`Scope`** comes from the words next to the number. If they don't say, it is Claude's answer. It is always flagged, and `Reviewer Notes` names the country for `Outside US`.
- **Always check a `News` entry:** approve it only if the article credits the number to the company, a named executive or a filing. The note says so every time.
- **Dates and numbers:** `Layoff Announced` and `Layoff Date` are both the day of the announcement, so the date is always flagged.
- **Limits:** 10 layoffs per request, and 4 minutes of checks per run. A page that blocks us is only counted. The layoff can be found again, perhaps on another page, until it is 3 days old.

### AI evidence and the second check

For each layoff, `src/evidence.py` asks Haiku for one quote that links the company to AI. It gets the announcement's text first, if code has read it, and can then make 2 searches. A WARN notice has no such text. Code checks the date, the length, the site, and that the quote is on the page word for word.

`src/second_check.py` then asks Sonnet, which sees the quote and up to 12,000 characters of its page and of the announcement, but not Haiku's label.

| Sonnet says | What happens |
| --- | --- |
| The same label, or a stronger one | Haiku's label stays |
| A weaker label | The weaker one is used, and `Reviewer Notes` says so |
| No link to AI, out of context, or not said by the company | The layoff is dropped |
| Nothing usable | Nothing is created, and the layoff is tried again |

**It can only lower a label or drop a layoff, never raise one.** People-first statements get the same kind of check. If one fails it, the entry goes ahead without the statement, and `Reviewer Notes` says why.

### SEC filings

- **To confirm a lead,** the code also reads two of the SEC's data files, and nothing else outside the filing archive: `https://www.sec.gov/files/company_tickers.json` and `https://data.sec.gov/submissions/CIK##########.json`. They get the same User-Agent and the same limit of 5 requests per second. The first lists only companies with a ticker, by their legal names.
- **`Layoff Source` for a page on sec.gov** that a seed or the discovery search gives: the code finds the filing's form type in the second of those files. An 8-K or 6-K, amended or not, gets `SEC 8-K` or `SEC 6-K`. Any other form stays `Company statement`, with a CHECK line that names it. If the form can't be found, it is `SEC 8-K` with a CHECK line.
- **Each day of filings is read once.** An ordinary day took about 2.5 minutes in December 2026, and a busy one about 10. That is why `pipeline.yml` may run for 150 minutes.
- **A day is read again** if one of its layoffs is still waiting.
- **Old layoffs are ignored:** results often repeat them, so a sentence with an earlier date or words such as "last year" doesn't count. This can also drop a new layoff.

### One layoff, several sources

The Candidate ID uses the company and month, so an announcement and a later WARN notice get different IDs. The pipeline treats sources within 3 months of each other as probably the same layoff:

| When | What happens |
| --- | --- |
| Both are new in the same run | The 8-K or WARN notice is the main source. The announcement goes in its `Reviewer Notes`, with a CHECK if it is older than `Layoff Announced` |
| The earlier record is still `Pending` | The new source is added to its `Reviewer Notes`. Nothing else in the record changes, and no new record is made |
| The earlier record was reviewed, or none was made | The new one goes on as its own candidate, flagged as a possible duplicate |
| Several WARN notices of one company, all new | They become one layoff, even if they are in different months. `Employees Cut` is the total of the state with the most employees, and `Reviewer Notes` lists the months and the other states |
| A WARN notice, after one for an earlier month was handled | It stays separate and is flagged, because it can be a second layoff |
| Two 8-Ks in different months | The same |

- **If a note joins two layoffs that are really separate,** add the second one to Airtable by hand. The pipeline has marked it as seen.
- **A dry run can't look in Airtable,** so it searches these layoffs as new ones.

### Source page checks

`src/verify.py` fetches each quote's page and checks it with fixed rules. It uses no account, key or paid service. Its limits are in `src/config.py`:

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
| `needs_review` | A person must check it: the company name is not on the page, or the page redirected to a different domain |

- **What reaches Airtable:** `verified` and `needs_review` results go on to the second check, with any review reason in `Reviewer Notes`. If the AI quote is `failed` or `unreachable`, the layoff is dropped. If the people-first statement is, the entry goes ahead without it.
- **The quote's date:** if it is not on the page, `Reviewer Notes` has a CHECK line. Claude gave the date, so confirm it by hand.
- **End of the quote:** one comma or semicolon at the end is removed before the check. Nothing else in the quote is changed.
- **Meaning is not checked here:** code can't tell who said the quote, or whether the text around it changes its meaning. The [second check](#ai-evidence-and-the-second-check) looks at that, and a reviewer must still read the page.
- **Pages built with JavaScript:** only the HTML that the server sends is read. A quote that a script adds later is marked `failed`. So is a page that shows a bot check instead of the article.
- **Hidden text:** styles are not applied, so text that the page hides with CSS counts as being on the page.
- **Sites that block bots:** these are `unreachable`. Never disguise the client to get past a block.
- **PDFs:** the standard library can't read their text reliably, so a quote from a PDF is never used.
- **Company names:** the full name must appear, apart from a legal ending such as Inc or LLC. Names with a site or "DBA" added, which some WARN notices have, usually need review.
- **Domains:** `www.` is ignored, and a domain matches its own subdomains. Two different subdomains, such as `news.` and `ir.`, count as different domains and need review.
- **Private addresses:** a site is refused if any of its addresses is not public. The blocked ranges are listed in `BLOCKED_NETWORKS`.

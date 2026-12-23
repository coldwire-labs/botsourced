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

## 2. Secrets: where they live, how to add and rotate them

## 3. Cost and secrets rules

- **The Claude API has no stored key.** GitHub Actions signs in with Workload Identity Federation, and local runs use the `ant` CLI sign-in. `src/match.py` refuses to run if `ANTHROPIC_API_KEY` or `ANTHROPIC_AUTH_TOKEN` is set, even to an empty value, because either one replaces federation.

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

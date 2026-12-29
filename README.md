# Botsourced

**What companies said about people, next to what they did.**

[Browse the entries](https://coldwire-labs.github.io/botsourced/)

<img src="docs/images/site-desktop.png" width="100%" alt="The Botsourced table: each layoff with its date, its size, how the company linked it to AI, the quote and the sources">

## What it is

Botsourced tracks large layoffs where the company itself linked the cuts to AI, or mentioned AI alongside them. Each entry quotes the company's own words, next to any people-first statement it made in the year before.

We show what each company said. We don't claim that AI caused any layoff.

## How an entry gets in

```mermaid
flowchart TD
    sec["SEC filings"] --> claude
    warn["State WARN notices"] --> claude
    company["Company statements"] --> claude
    news["Listed news outlets"] --> claude
    claude["Claude proposes a quote"] --> code["Code checks it word for word on the source page"]
    code --> second["A second model can only lower the label or reject the quote"]
    second --> person["A person approves it"]
    person --> published["Published within a day"]
```

An entry that fails any step isn't published. The full rules are in [How entries are chosen and checked](docs/METHOD.md).

## How it runs

Each colored area is a separate system with its own access.

```mermaid
flowchart TD
    subgraph cloudflare["Cloudflare"]
        worker["botsourced-scheduler<br>Cron only, no public URL<br>Token works only on this repo's Actions"]
    end
    subgraph sources["Sources"]
        official["SEC EDGAR<br>State WARN notices"]
        web["Company sites<br>Listed news outlets<br>(robots.txt respected)"]
    end
    subgraph anthropic["Claude API"]
        claude["Short-lived sign-in, no stored key<br>Accepts only this repo's main branch, in scheduled or manual runs"]
    end
    subgraph actions["GitHub Actions: public logs, totals only"]
        subgraph jobs["Can read the repo, not change it"]
            pipeline["Pipeline"]
            export["Export"]
            cleanup["Cleanup"]
        end
        commit["Commit job<br>The only one that can change the repo<br>Accepts only expected data files"]
        pages["Pages build and deploy"]
    end
    subgraph airtable["Airtable: private"]
        queue["Review queue<br>A person approves or rejects"]
    end
    subgraph public["Public"]
        csv["data/entries.csv"]
        site["GitHub Pages site"]
    end
    worker -->|starts| jobs
    sources --> pipeline
    pipeline <-->|finds and checks quotes| claude
    pipeline -->|candidates| queue
    queue -->|approved entries| export
    cleanup -->|deletes old records| queue
    jobs -->|new files| commit
    commit --> csv
    csv --> pages
    pages --> site
```

- **Secrets stay out of the repo:** they are only in GitHub Actions secrets and the Worker's secret store. The Airtable token is a GitHub Actions secret.
- **Hard caps:** code limits the spending and API calls of every run. The limits come from a secret, and a run refuses to start without them.
- **Nothing unpublished in public logs:** they never show the name, quote or link of a layoff that isn't published.
- **Pinned code:** third-party actions are pinned to a full commit SHA, and Python packages to their hashes.
- **The site deploy can't sign in to Claude:** it starts only after a push or an export, and the sign-in rule refuses both.
- **`main` is protected:** nobody can delete it or rewrite its history.

## The data

[`data/entries.csv`](data/entries.csv) has one row for each layoff: the company, dates, size and scope, the AI label, each quote with its speaker, date and link, and the source of the layoff.

It is updated up to twice a day. You can use it under [CC BY 4.0](data/LICENSE). Please cite it as "Botsourced, Coldwire Labs".

## Corrections

Found a mistake? Email corrections@coldwirelabs.com. [CORRECTIONS.md](CORRECTIONS.md) says what to include and what happens next.

## Security

- **No stored Claude API key:** the workflows sign in to Claude with short-lived workload identity tokens.
- **Pinned actions:** every third-party GitHub Action is pinned to a full commit SHA.
- **Reporting a problem:** please report it privately, as described in [SECURITY.md](SECURITY.md).

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for the ground rules and how to run the tests.

## License

The code is under [MIT](LICENSE), and the data in `data/` is under [CC BY 4.0](data/LICENSE).

---

[A Coldwire Labs project](https://coldwirelabs.com)

# Botsourced

**What companies said about people, next to what they did.**

[Browse the entries](https://coldwire-labs.github.io/botsourced/)

<img src="docs/images/site-desktop.png" width="100%" alt="The Botsourced table: each layoff with its date, its size, how the company linked it to AI, the quote and the sources">

## What it is

Botsourced tracks large layoffs where the company itself linked the cuts to AI, or mentioned AI alongside them. Each entry quotes the company's own words, next to any people-first statement it made in the year before.

We show what each company said. We don't claim that AI caused any layoff.

## How an entry gets in

<img src="docs/images/how-it-works.svg" width="100%" alt="A diagram of the steps: SEC filings, state WARN notices, company statements and listed news outlets lead to a quote that Claude proposes, code checks it word for word on the source page, a second model can only lower the label or reject it, a person approves it, and it is published within a day.">

An entry that fails any step isn't published. The full rules are in [How entries are chosen and checked](docs/METHOD.md).

## How it runs

Each system has only the access that it needs.

<img src="docs/images/architecture.svg" width="100%" alt="A diagram of the systems: a Cloudflare Worker starts read-only jobs in GitHub Actions, which read the sources, find and check quotes with the Claude API, and use a private Airtable queue where a person approves or rejects each entry; one commit job writes the data file, and a separate job publishes the site from it.">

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

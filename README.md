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

A Cloudflare Worker starts the jobs on a schedule. Everything else runs in GitHub Actions, and each part gets only the access it needs.

<img src="docs/images/architecture.svg" width="100%" alt="A diagram of the systems: a Cloudflare Worker starts read-only jobs in GitHub Actions, which read the sources, find and check quotes with the Claude API, and use a private Airtable queue where a person approves or rejects each entry; one commit job writes the data file, and a separate job publishes the site from it.">

## The data

[data/entries.csv](data/entries.csv) has one row per layoff, with the company, dates, size, the AI label, each quote with who said it, when and where, and how the layoff was reported.

It is updated up to twice a day. You can use it under [CC BY 4.0](data/LICENSE). Please cite it as "Botsourced, Coldwire Labs".

## Corrections

Found a mistake? Email corrections@coldwirelabs.com. [CORRECTIONS.md](CORRECTIONS.md) says what to include and what happens next.

## Security

There are no keys or passwords in this repo. The Airtable token is stored in GitHub Actions secrets, and the scheduler's token is stored in the Cloudflare Worker.

There's no stored Claude API key either. The workflows sign in with short-lived tokens, and only scheduled or manual runs on main are let in, so the site deploy can't sign in at all.

Every run has hard limits on spending and API calls, and it won't start without them. The public run logs show totals only, never the name, quote or link of a layoff that hasn't been published. Third-party actions are pinned to full commit SHAs, Python packages are pinned to hashes, and nobody can delete main or rewrite its history.

Found a security problem? Please report it privately, as described in [SECURITY.md](SECURITY.md).

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for the ground rules and how to run the tests.

## License

The code is under [MIT](LICENSE), and the data in `data/` is under [CC BY 4.0](data/LICENSE).

---

[A Coldwire Labs project](https://coldwirelabs.com)

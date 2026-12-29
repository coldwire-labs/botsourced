# Botsourced

**What companies said about people, next to what they did.**

[Browse the entries](https://coldwire-labs.github.io/botsourced/)

<p>
  <img src="docs/images/site-desktop.png" width="72%" alt="The Botsourced table: each layoff with its date, its size, how the company linked it to AI, the quote and the sources">
  <img src="docs/images/site-phone.png" width="24%" alt="The same entries as cards on a phone">
</p>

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

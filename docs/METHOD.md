# How entries are chosen and checked

Botsourced shows what a company said about AI next to a layoff it announced. It never says that AI caused a layoff.

## Which layoffs count

A layoff is listed if it cuts at least 50 jobs or 5% of the workforce, anywhere in the world, and the company linked it to AI in its own words. The number is the one the company gave, with where it applies. "Up to 500" and "fewer than 4,000" are shown that way, not as exact numbers.

| The company or a named executive said that | Shown as |
| --- | --- |
| The cuts are because of AI, automation or agents, or these will do the work of the people who are leaving | "Linked the cuts to AI" |
| The company is moving to, or investing in, AI, automation or agents | "Mentioned AI alongside the cuts", or how many weeks before or after |

The words must be from the announcement itself, or from within 92 days before or after it.

**These never count:**

- risk factors and forward-looking statements sections in filings and press releases
- "AI" that is only part of a company's name, ticker or web address
- reported AI spending, and AI products for customers
- general opinions about AI
- what analysts, journalists or unnamed sources think

Some entries also show a people-first statement: the company or a named executive saying, in the year before the layoff, that it values its employees or their jobs.

## Where the facts come from

- **Layoffs:** SEC filings (8-K and 6-K), WARN notices from California, Texas, Illinois, North Carolina, Washington and New York, company statements, press-release wires, and [a fixed list of news outlets](../src/config.py) (`MAJOR_OUTLETS`). A few layoffs are added by hand and pass the same checks.
- **Quotes:** the company's own site, filings and releases, or a listed outlet that quotes a named executive.
- **Never:** social media, layoff trackers, forums or blogs.

We follow each outlet's `robots.txt` and never disguise our client.

## How a quote is checked

1. **A model proposes it.** Claude reads the announcement and searches for a quote. Its answer is only a lead.
2. **Code checks it.** The page is fetched, and the quote must be there word for word. It must be under 15 words, dated, and from an allowed site.
3. **A second model checks it.** It reads the page without seeing the first model's label. It can lower a label or reject a quote, never raise one.
4. **A person decides.** Nothing is published until a reviewer has read the source and approved it.

## What is missing

A missing layoff doesn't mean that AI played no part.

- Many companies give no reason, and we can miss a quote.
- We can't use pages that block us, sit behind a paywall, or are PDFs or videos.
- Small layoffs outside the US and the six states are rarely found.
- We look for links to AI on purpose, so this is not a random sample. Don't use it to work out how many layoffs are linked to AI.

## The data

[`data/entries.csv`](../data/entries.csv) has one row for each layoff. Its data is under [CC BY 4.0](../data/LICENSE).

- **`Layoff Announced`** is when it became known. **`Layoff Date`** is when it takes effect, or the same day if the source doesn't say.
- **`Employees Cut Limit`** and **`% of Workforce Limit`** are `up to`, `less than` or blank, and belong to the number before them.
- **`Gap (weeks)`** runs from the people-first statement to the announcement.
- **A leading apostrophe** before `=`, `+`, `-` or `@` stops spreadsheets from running a cell as a formula. Remove it to get the exact text.

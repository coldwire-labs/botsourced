// Reads data/entries.csv and turns it into what the page shows. No page code here, so that
// tests/site.test.mjs can check all of it.

const COLUMNS = [
  "Company", "Scope", "Layoff Announced", "Employees Cut", "Employees Cut Limit",
  "% of Workforce", "% of Workforce Limit", "Layoff URL", "Layoff Source", "AI Link", "AI Quote",
  "AI Speaker", "AI Statement Date", "AI Statement URL", "Statement Quote", "Speaker",
  "Statement Date", "Statement URL", "Gap (weeks)",
];
const SCOPES = { Worldwide: "worldwide", US: "in the US", "Outside US": "outside the US" };
const LIMITS = ["", "up to", "less than"];
const SOURCES = ["SEC 8-K", "SEC 6-K", "WARN notice", "Company statement", "News"];
export const LABELS = { "AI cited": "Linked the cuts to AI", "AI in context": "Mentioned AI" };
const DAY = 86_400_000;

// Invisible characters that change the direction of text, so that it can read as something else.
const DIRECTION_CONTROLS = /[\u200e\u200f\u202a-\u202e\u2066-\u2069]/g;

// The same rule as FORMULA_START in src/export.py.
const FORMULA_START = /^'*[=+\-@\t\r\uff1d\uff0b\uff0d\uff20]/;

/** Remove the one apostrophe that the export adds to a cell that looks like a formula. */
export function restore(cell) {
  return cell.startsWith("'") && FORMULA_START.test(cell) ? cell.slice(1) : cell;
}

function clean(cell) {
  return restore(cell.replace(DIRECTION_CONTROLS, ""));
}

/** Return the rows of a CSV file as lists of cells. Throws if the quotes are wrong. */
export function parseCsv(text) {
  const rows = [];
  let row = [];
  let at = 0;
  while (at < text.length) {
    let cell = "";
    if (text[at] === '"') {
      for (at += 1; ; at += 2) {
        const end = text.indexOf('"', at);
        if (end < 0) throw new Error("a quoted cell doesn't end");
        cell += text.slice(at, end);
        at = end;
        if (text[at + 1] !== '"') break;
        cell += '"';
      }
      at += 1;
    } else {
      const end = text.slice(at).search(/[,\n]/);
      cell = end < 0 ? text.slice(at) : text.slice(at, at + end);
      if (cell.includes('"')) throw new Error("a quote is in the wrong place");
      at += cell.length;
    }
    row.push(cell);
    if (text[at] === ",") {
      at += 1;
      if (at < text.length) continue;
      row.push("");
    } else if (at < text.length && text[at] !== "\n") {
      throw new Error("a quote is in the wrong place");
    } else {
      at += 1;
    }
    rows.push(row);
    row = [];
  }
  return rows;
}

/** Return the link if it is a plain https address, or null. */
export function safeUrl(text) {
  try {
    const url = new URL(text);
    return url.protocol === "https:" && !url.username && !url.password ? url.href : null;
  } catch {
    return null;
  }
}

function readDate(text) {
  const time = /^\d{4}-\d\d-\d\d$/.test(text) ? Date.parse(`${text}T00:00:00Z`) : NaN;
  // Date.parse may roll a day such as February 30 over.
  if (Number.isNaN(time) || new Date(time).toISOString().slice(0, 10) !== text) {
    throw new Error("a date is wrong");
  }
  return text;
}

function readNumber(text, pattern) {
  if (text === "") return null;
  if (!pattern.test(text)) throw new Error("a number is wrong");
  return Number(text);
}

function oneOf(value, allowed) {
  if (!allowed.includes(value)) throw new Error("a cell has an unknown value");
  return value;
}

function readEntry(row) {
  if (!row.Company || !row["AI Quote"]) throw new Error("a cell is empty");
  const entry = {
    company: row.Company,
    scope: oneOf(row.Scope, Object.keys(SCOPES)),
    announced: readDate(row["Layoff Announced"]),
    people: readNumber(row["Employees Cut"], /^\d{1,7}$/),
    peopleLimit: oneOf(row["Employees Cut Limit"], LIMITS),
    percent: readNumber(row["% of Workforce"], /^\d{1,3}\.\d$/),
    percentLimit: oneOf(row["% of Workforce Limit"], LIMITS),
    layoffUrl: safeUrl(row["Layoff URL"]),
    source: oneOf(row["Layoff Source"], SOURCES),
    label: oneOf(row["AI Link"], Object.keys(LABELS)),
    quote: row["AI Quote"],
    speaker: row["AI Speaker"],
    quoteDate: readDate(row["AI Statement Date"]),
    quoteUrl: safeUrl(row["AI Statement URL"]),
    statement: null,
  };
  if (entry.people === null && entry.percent === null) throw new Error("a size is missing");
  if (row["Statement Quote"]) {
    entry.statement = {
      quote: row["Statement Quote"],
      speaker: row.Speaker,
      date: readDate(row["Statement Date"]),
      url: safeUrl(row["Statement URL"]),
      weeks: readNumber(row["Gap (weeks)"], /^\d{1,3}$/),
    };
  }
  return entry;
}

/** Return the entries in a CSV file. Throws if anything is not as expected. */
export function readEntries(text) {
  const [header = [], ...rows] = parseCsv(text);
  if (COLUMNS.some((name) => !header.includes(name))) throw new Error("a column is missing");
  return rows.map((cells, index) => {
    try {
      if (cells.length !== header.length) throw new Error("the number of cells is wrong");
      // Only the columns above are kept, so nothing else can reach the page.
      return readEntry(
        Object.fromEntries(COLUMNS.map((name) => [name, clean(cells[header.indexOf(name)])])),
      );
    } catch (error) {
      throw new Error(`entry ${index + 1}: ${error.message}`);
    }
  });
}

// --- Words ---

const DATE = new Intl.DateTimeFormat("en-US", { dateStyle: "medium", timeZone: "UTC" });
const COUNT = new Intl.NumberFormat("en-US");

export function formatDate(text) {
  return DATE.format(new Date(`${text}T00:00:00Z`));
}

function plural(count, word) {
  return `${count} ${word}${count === 1 ? "" : "s"}`;
}

/** Return the size as the company gave it: "2,600 (7%)", "Up to 400" or "15% of staff". */
export function formatSize(entry) {
  const people =
    entry.people === null ? "" : `${entry.peopleLimit} ${COUNT.format(entry.people)}`.trim();
  const percent = entry.percent === null ? "" : `${entry.percentLimit} ${entry.percent}%`.trim();
  const size = people && percent ? `${people} (${percent})` : people || `${percent} of staff`;
  return size[0].toUpperCase() + size.slice(1);
}

export function formatScope(entry) {
  return SCOPES[entry.scope];
}

/** Say how the company linked the layoff to AI, and when, if not in the same announcement. */
export function formatLabel(entry) {
  if (entry.label === "AI cited") return LABELS[entry.label];
  const days = Math.round((Date.parse(entry.quoteDate) - Date.parse(entry.announced)) / DAY);
  if (days === 0) return "Mentioned AI alongside the cuts";
  const gap = Math.abs(days);
  const time = gap < 7 ? plural(gap, "day") : plural(Math.floor(gap / 7), "week");
  return `Mentioned AI ${time} ${days < 0 ? "before" : "after"} the cuts`;
}

/**
 * Decide from the words alone where a quote may be part of a longer sentence. A capital proves
 * nothing in a word that always has one, such as "AI" or "I".
 */
export function ellipses(quote) {
  const first = quote.match(/[\p{L}\p{N}]+/u)?.[0] ?? "";
  const unclear = /^(?:[\p{Ll}\p{N}]|I$|\p{Lu}[\p{Lu}\p{N}]+$)/u.test(first);
  return {
    before: unclear && !/^(?:…|\.\.\.)/.test(quote),
    after: !/[.!?…]["'”’)\]]*$/.test(quote),
  };
}

// --- Sorting and filters ---

const SORT_VALUES = {
  company: (entry) => entry.company,
  announced: (entry) => entry.announced,
  people: (entry) => entry.people,
  percent: (entry) => entry.percent,
};
const ORDER = new Intl.Collator("en", { sensitivity: "base", numeric: true });

/** Return the entries in order. Those without the number go last in both directions. */
export function sortEntries(entries, key, direction) {
  const value = SORT_VALUES[key];
  const sign = direction === "asc" ? 1 : -1;
  return [...entries].sort((a, b) => {
    const [x, y] = [value(a), value(b)];
    if ((x === null) !== (y === null)) return x === null ? 1 : -1;
    const order = typeof x === "string" ? ORDER.compare(x, y) : (x ?? 0) - (y ?? 0);
    return (
      sign * order || ORDER.compare(b.announced, a.announced) || ORDER.compare(a.company, b.company)
    );
  });
}

const FILTER_VALUES = {
  label: (entry) => entry.label,
  scope: (entry) => entry.scope,
  source: (entry) => entry.source,
  statement: (entry) => (entry.statement ? "yes" : "no"),
};

/** Return the choices of a filter, or none if every entry has the same value. */
export function filterChoices(entries, name) {
  const values = [...new Set(entries.map(FILTER_VALUES[name]))].sort(ORDER.compare);
  return values.length > 1 ? values : [];
}

function plain(text) {
  return text.normalize("NFKD").replace(/\p{M}/gu, "").replace(/[’‘]/g, "'").toLowerCase();
}

/** Return the entries that have every chosen value and every word of the search. */
export function filterEntries(entries, { search = "", ...chosen }) {
  const words = plain(search).split(/\s+/).filter(Boolean);
  return entries.filter((entry) => {
    const text = plain(`${entry.company}\n${entry.quote}\n${entry.speaker}`);
    return (
      Object.entries(chosen).every(([name, value]) => !value || FILTER_VALUES[name](entry) === value) &&
      words.every((word) => text.includes(word))
    );
  });
}

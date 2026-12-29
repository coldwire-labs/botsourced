// Tests for site/data.mjs. Run them with: node --test tests/site.test.mjs

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import {
  ellipses, filterChoices, filterEntries, formatDate, formatLabel, formatScope, formatSize,
  parseCsv, readEntries, restore, safeUrl, sortEntries,
} from "../site/data.mjs";

const read = (path) => readFileSync(new URL(path, import.meta.url), "utf8");
const PUBLISHED = read("../data/entries.csv");
const HEADER = PUBLISHED.split("\n")[0].split(",");

const ROW = {
  Company: "Acme", Scope: "Worldwide", "Layoff Announced": "2026-07-28", "Layoff Date": "2026-09-01",
  "Employees Cut": "2600", "% of Workforce": "7.0", "Layoff URL": "https://acme.example.com/cuts",
  "Layoff Source": "News", "AI Link": "AI in context", "AI Quote": "we use AI", "AI Speaker": "Ann Lee, CEO",
  "AI Statement Date": "2026-07-28", "AI Statement URL": "https://acme.example.com/ai",
  "Candidate ID": "f".repeat(32),
};
const STATEMENT = {
  "Statement Quote": "Our people come first.", Speaker: "Ann Lee, CEO", "Statement Date": "2026-07-01",
  "Statement URL": "https://acme.example.com/people", "Gap (weeks)": "3",
};

const quote = (cell) => `"${cell.replaceAll('"', '""')}"`;
const csv = (...rows) =>
  [HEADER, ...rows.map((row) => HEADER.map((name) => quote({ ...ROW, ...row }[name] ?? "")))]
    .map((cells) => `${cells.join(",")}\n`)
    .join("");
const entry = (row = {}) => readEntries(csv(row))[0];

test("reads quoted cells, doubled quotes, commas, line breaks and empty cells", () => {
  assert.deepEqual(parseCsv('a,"b, ""c""\nd",\n,,\n'), [["a", 'b, "c"\nd', ""], ["", "", ""]]);
  assert.deepEqual(parseCsv('a,"b"'), [["a", "b"]]);
  assert.deepEqual(parseCsv("a,"), [["a", ""]]);
  assert.deepEqual(parseCsv(""), []);
});

test("refuses CSV with quotes in the wrong place", () => {
  for (const text of ['"a', '"a"b', 'a"b', '"a""', 'a,"b" ,c']) {
    assert.throws(() => parseCsv(text), /quote/, text);
  }
});

test("removes the export's apostrophe, and no other", () => {
  for (const [cell, text] of JSON.parse(read("apostrophe_cases.json"))) {
    assert.equal(restore(cell), text, JSON.stringify(cell));
  }
  assert.equal(entry({ "AI Quote": "'@Acme uses AI" }).quote, "@Acme uses AI");
});

test("removes characters that change the direction of text, from every cell", () => {
  const codes = [0x200e, 0x200f, 0x202a, 0x202b, 0x202c, 0x202d, 0x202e, 0x2066, 0x2067, 0x2068, 0x2069];
  const plain = { ...ROW, ...STATEMENT, "Employees Cut Limit": "up to", "% of Workforce Limit": "less than" };
  for (const code of codes) {
    const mark = String.fromCharCode(code);
    const marked = Object.fromEntries(
      Object.entries(plain).map(([name, cell]) => [name, mark + cell[0] + mark + cell.slice(1) + mark]),
    );
    assert.deepEqual(entry(marked), entry(plain), code.toString(16));
  }
  const hostile = entry({ Company: "\u202eevil\u202d Corp \u2067abc", "AI Quote": "right \u202eto left" });
  assert.equal(hostile.company, "evil Corp abc");
  assert.equal(hostile.quote, "right to left");
  assert.equal(entry({ "AI Quote": "\u202e'=AI" }).quote, "=AI");
  // Letters that are written right to left stay.
  assert.equal(entry({ Company: "\u05d0\u05d1 Ltd" }).company, "\u05d0\u05d1 Ltd");
});

test("accepts every known layoff source, and no other", () => {
  for (const source of ["SEC 8-K", "SEC 6-K", "WARN notice", "Company statement", "News"]) {
    assert.equal(entry({ "Layoff Source": source }).source, source);
  }
  for (const source of ["", "news", "SEC 10-K", "News ", "<b>News</b>", "toString"]) {
    assert.throws(() => entry({ "Layoff Source": source }), /unknown value/, source);
  }
});

test("every published row can be shown", () => {
  const entries = readEntries(PUBLISHED);
  assert.equal(entries.length, PUBLISHED.trimEnd().split("\n").length - 1);
  assert.ok(entries.length > 0);
  for (const item of entries) {
    assert.ok(item.layoffUrl && item.quoteUrl, item.company);
    assert.match(formatSize(item), /^(?:(?:Up to |Less than )?[\d,]+(?: \(.+%\))?|.+% of staff)$/);
    assert.match(formatLabel(item), /^(?:Linked the cuts to AI|Mentioned AI .+ the cuts)$/);
  }
});

test("keeps nothing that the page must not show", () => {
  const text = csv({ ...STATEMENT }).replace("Candidate ID", "Candidate ID,Reviewer Notes")
    .replace(/"\n$/, '","private note"\n');
  const [item] = readEntries(text);
  assert.ok(item.statement);
  assert.doesNotMatch(JSON.stringify(item), /private note|f{32}|2026-09-01/);
});

test("refuses rows that are not as the export writes them", () => {
  const wrong = [
    { Company: "" }, { Scope: "Mars" }, { "AI Link": "AI caused it" }, { "AI Quote": "" },
    { "Layoff Announced": "2026-02-30" }, { "Layoff Announced": "July 28" }, { "Employees Cut": "-5" },
    { "Employees Cut": "1e5" }, { "Employees Cut": "", "% of Workforce": "" }, { "% of Workforce": "7" },
    { "Employees Cut Limit": "about" }, { ...STATEMENT, "Gap (weeks)": "x" },
  ];
  for (const row of wrong) assert.throws(() => entry(row), /^Error: entry 1: /, JSON.stringify(row));
  assert.throws(() => readEntries("Company\nAcme\n"), /column is missing/);
  assert.throws(() => readEntries(""), /column is missing/);
  assert.throws(() => readEntries(`${csv({})}"short"\n`), /entry 2: the number of cells/);
});

test("links only to plain https addresses", () => {
  assert.equal(safeUrl("https://example.com/a?b=1"), "https://example.com/a?b=1");
  const unsafe = [
    "", "x", "/a", "//example.com", "http://example.com", "javascript:alert(1)", " JaVaScRiPt:alert(1)",
    "java\nscript:alert(1)", "data:text/html,<script>1</script>", "https://user:pass@example.com",
    // In two parts, because tests/test_repo.py would take it for an email address.
    "https://sec.gov" + "@example.com",
  ];
  for (const url of unsafe) assert.equal(safeUrl(url), null, url);
  assert.equal(entry({ "Layoff URL": "javascript:alert(1)" }).layoffUrl, null);
});

test("shows the size as the company gave it", () => {
  const size = (people, peopleLimit, percent, percentLimit) =>
    formatSize(entry({
      "Employees Cut": people, "Employees Cut Limit": peopleLimit,
      "% of Workforce": percent, "% of Workforce Limit": percentLimit,
    }));
  assert.equal(size("2600", "", "7.0", ""), "2,600 (7%)");
  assert.equal(size("400", "up to", "5.0", "less than"), "Up to 400 (less than 5%)");
  assert.equal(size("4000", "less than", "", ""), "Less than 4,000");
  assert.equal(size("", "", "12.5", ""), "12.5% of staff");
  assert.equal(size("", "", "15.0", "up to"), "Up to 15% of staff");
});

test("says where the number applies", () => {
  const words = ["Worldwide", "US", "Outside US"].map((Scope) => formatScope(entry({ Scope })));
  assert.deepEqual(words, ["worldwide", "in the US", "outside the US"]);
});

test("words the link to AI without saying that AI caused the cuts", () => {
  const label = (day, link = "AI in context") =>
    formatLabel(entry({ "AI Statement Date": day, "AI Link": link }));
  assert.equal(label("2026-07-28"), "Mentioned AI alongside the cuts");
  assert.equal(label("2026-07-27"), "Mentioned AI 1 day before the cuts");
  assert.equal(label("2026-07-21"), "Mentioned AI 1 week before the cuts");
  assert.equal(label("2026-07-02"), "Mentioned AI 3 weeks before the cuts");
  assert.equal(label("2026-08-03"), "Mentioned AI 6 days after the cuts");
  assert.equal(label("2026-08-20"), "Mentioned AI 3 weeks after the cuts");
  assert.equal(label("2026-07-01", "AI cited"), "Linked the cuts to AI");
});

test("dates don't depend on the reader's time zone", () => {
  assert.equal(formatDate("2026-01-01"), "Jan 1, 2026");
});

test("marks where a quote may be part of a longer sentence", () => {
  const cases = [
    ["utilizing AI and automation", true, true],
    ["AI changing how we work", true, true],
    ["AI-native from here on.", true, false],
    ["I believe in AI", true, true],
    ["I'm sure of it.", true, false],
    ["3 teams now use AI.", true, false],
    ["We are joining the list.", false, false],
    ["Expanding our AI leadership", false, true],
    ["A new era for AI!", false, false],
    ["“We use AI.”", false, false],
    ["“we use AI”", true, true],
    ["…we use AI…", false, false],
    ["", false, true],
  ];
  for (const [text, before, after] of cases) assert.deepEqual(ellipses(text), { before, after }, text);
});

test("sorts, with missing numbers last in both directions", () => {
  const entries = readEntries(csv(
    { Company: "beta", "Layoff Announced": "2026-01-01", "Employees Cut": "50", "% of Workforce": "" },
    { Company: "Alpha", "Layoff Announced": "2026-03-01", "Employees Cut": "", "% of Workforce": "9.0" },
    { Company: "Gamma", "Layoff Announced": "2026-02-01", "Employees Cut": "1000", "% of Workforce": "10.0" },
    { Company: "Delta", "Layoff Announced": "2026-03-01", "Employees Cut": "50", "% of Workforce": "" },
  ));
  const order = (key, way) => sortEntries(entries, key, way).map((item) => item.company[0]).join("");
  assert.equal(order("company", "asc"), "AbDG");
  assert.equal(order("company", "desc"), "GDbA");
  assert.equal(order("announced", "desc"), "ADGb");
  assert.equal(order("announced", "asc"), "bGAD");
  assert.equal(order("people", "desc"), "GDbA");
  assert.equal(order("people", "asc"), "DbGA");
  assert.equal(order("percent", "desc"), "GADb");
  assert.equal(order("percent", "asc"), "AGDb");
  assert.equal(entries[0].company, "beta");
});

test("filters by value and by every word of the search", () => {
  const entries = readEntries(csv(
    { Company: "Nestlé", Scope: "US", "AI Link": "AI cited" },
    { Company: "Acme", "AI Speaker": "Zoë O’Hara, CFO", "Layoff Source": "SEC 8-K", ...STATEMENT },
  ));
  const names = (chosen) => filterEntries(entries, chosen).map((item) => item.company);
  assert.deepEqual(names({}), ["Nestlé", "Acme"]);
  assert.deepEqual(names({ search: "  NESTLE ai " }), ["Nestlé"]);
  assert.deepEqual(names({ search: "zoe o'hara" }), ["Acme"]);
  assert.deepEqual(names({ search: "nestle zoe" }), []);
  assert.deepEqual(names({ search: ".*" }), []);
  assert.deepEqual(names({ scope: "US" }), ["Nestlé"]);
  assert.deepEqual(names({ label: "AI in context", source: "SEC 8-K", scope: "" }), ["Acme"]);
  assert.deepEqual(names({ statement: "yes" }), ["Acme"]);
  assert.deepEqual(names({ statement: "no", search: "acme" }), []);
});

test("offers a filter only if it would split the list", () => {
  const entries = readEntries(csv({}, { "Layoff Source": "SEC 8-K" }));
  assert.deepEqual(filterChoices(entries, "source"), ["News", "SEC 8-K"]);
  assert.deepEqual(filterChoices(entries, "scope"), []);
  assert.deepEqual(filterChoices(entries, "statement"), []);
});

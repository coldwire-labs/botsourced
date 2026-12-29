// Draws the table. Text from the CSV goes in only as text (textContent), never as HTML.

import {
  LABELS, ellipses, filterChoices, filterEntries, formatDate, formatLabel, formatScope,
  formatSize, readEntries, sortEntries,
} from "./data.mjs";

const FILTERS = ["label", "scope", "source", "statement"];
const FIRST_DIRECTION = { company: "asc", announced: "desc", people: "desc" };

const find = (id) => document.getElementById(id);
const state = { entries: [], key: "announced", direction: "desc" };

/** Make an element with a class and children. A string becomes plain text. */
function make(tag, className, ...children) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  element.append(...children);
  return element;
}

/** Make a link, or plain text if the address is not a safe one. */
function link(url, text, description) {
  if (!url) return make("span", "", text);
  const element = make("a", "", text);
  element.href = url;
  element.rel = "noopener noreferrer";
  if (description) element.setAttribute("aria-label", description);
  return element;
}

/** Show a quote. The marks around the words are ours, so they are outside the <q>'s text. */
function quoted(text) {
  const { before, after } = ellipses(text);
  const mark = () => make("span", "cut", "…");
  return make("q", "", ...(before ? [mark()] : []), text, ...(after ? [mark()] : []));
}

function byline(speaker, day, url, company) {
  const line = make("p", "byline", speaker);
  if (day) line.append(`, ${formatDate(day)}`);
  line.append(" · ", link(url, "Source", `Source of the quote, ${company}`));
  return line;
}

function cell(name, ...children) {
  const element = make("td", name.toLowerCase().replaceAll(" ", "-"), ...children);
  element.setAttribute("role", "cell");
  element.dataset.name = name;
  return element;
}

function row(...cells) {
  const element = make("tr", "", ...cells);
  element.setAttribute("role", "row");
  return element;
}

function rows(entry, index) {
  const company = make("th", "company", entry.company);
  company.scope = "row";
  company.setAttribute("role", "rowheader");
  const badge = make("span", entry.label === "AI cited" ? "badge cited" : "badge", formatLabel(entry));
  // The date is shown only if it is not the day of the announcement.
  const day = entry.quoteDate === entry.announced ? "" : entry.quoteDate;
  const said = cell("What they said", quoted(entry.quote));
  said.append(byline(entry.speaker, day, entry.quoteUrl, entry.company));
  const main = row(
    company,
    cell("Announced", formatDate(entry.announced)),
    cell("People cut", make("strong", "", formatSize(entry)), make("small", "", formatScope(entry))),
    cell("AI", badge),
    said,
    cell("Source type", link(entry.layoffUrl, entry.source, `${entry.source} on the layoff, ${entry.company}`)),
  );
  if (!entry.statement) return [main];

  const { quote, speaker, date, url, weeks } = entry.statement;
  const details = cell("People-first statement");
  details.colSpan = 6;
  const gap = weeks === 0 ? "Less than a week" : `${weeks} ${weeks === 1 ? "week" : "weeks"}`;
  details.append(
    make("p", "lead", `${gap} before the layoff, the company said about its people:`),
    quoted(quote),
    byline(speaker, date, url, entry.company),
  );
  const extra = row(details);
  extra.className = "extra";
  extra.id = `statement-${index}`;
  extra.hidden = true;
  const button = make("button", "more", "People-first statement");
  button.type = "button";
  button.setAttribute("aria-expanded", "false");
  button.setAttribute("aria-controls", extra.id);
  button.addEventListener("click", () => {
    extra.hidden = !extra.hidden;
    button.setAttribute("aria-expanded", String(!extra.hidden));
  });
  said.append(button);
  return [main, extra];
}

function draw() {
  const chosen = Object.fromEntries(FILTERS.map((name) => [name, find(name).value]));
  const shown = filterEntries(state.entries, { search: find("search").value, ...chosen });
  const sorted = sortEntries(shown, state.key, state.direction);
  find("rows").replaceChildren(...sorted.flatMap(rows));
  find("sort").value = `${state.key} ${state.direction}`;
  for (const button of document.querySelectorAll("[data-sort]")) {
    const heading = button.closest("th");
    if (button.dataset.sort !== state.key) heading.removeAttribute("aria-sort");
    else heading.setAttribute("aria-sort", state.direction === "asc" ? "ascending" : "descending");
  }
  const total = state.entries.length;
  const all = shown.length === total;
  find("count").textContent = all
    ? `${total} ${total === 1 ? "layoff" : "layoffs"}`
    : `${shown.length} of ${total} layoffs`;
  find("clear").hidden = all;
  find("none").hidden = shown.length > 0;
  find("table").hidden = shown.length === 0;
}

function sortBy(key, direction) {
  Object.assign(state, { key, direction });
  draw();
}

function setUpControls() {
  for (const name of FILTERS) {
    const choices = filterChoices(state.entries, name);
    find(name).closest("label").hidden = choices.length === 0;
    if (name !== "statement") {
      for (const value of choices) find(name).add(new Option(LABELS[value] ?? value, value));
    }
    find(name).addEventListener("change", draw);
  }
  find("search").addEventListener("input", draw);
  find("sort").addEventListener("change", (event) => sortBy(...event.target.value.split(" ")));
  for (const button of document.querySelectorAll("[data-sort]")) {
    button.addEventListener("click", () => {
      const key = button.dataset.sort;
      const flipped = state.direction === "asc" ? "desc" : "asc";
      sortBy(key, key === state.key ? flipped : FIRST_DIRECTION[key]);
    });
  }
  find("clear").addEventListener("click", () => {
    for (const name of ["search", ...FILTERS]) find(name).value = "";
    draw();
    find("search").focus();
  });
}

async function read(file) {
  const response = await fetch(file, { cache: "no-cache" });
  if (!response.ok) throw new Error(`${file}: HTTP ${response.status}`);
  return response.text();
}

async function showDate() {
  try {
    const day = (await read("updated.txt")).trim();
    find("updated").textContent = `Data last changed ${formatDate(day)}. `;
  } catch {
    // Only the deploy workflow writes this file. The page works without it.
  }
}

async function start() {
  showDate();
  try {
    state.entries = readEntries(await read("entries.csv"));
    setUpControls();
    draw();
    find("controls").hidden = false;
    find("loading").hidden = true;
  } catch (error) {
    console.error(error);
    find("table").hidden = true;
    find("loading").hidden = true;
    find("failed").hidden = false;
  }
}

start();

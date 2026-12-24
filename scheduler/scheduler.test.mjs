// Run with `node --test` in this folder. Nothing touches the network.

import assert from "node:assert/strict";
import { afterEach, beforeEach, mock, test } from "node:test";

import { dueWorkflows } from "./schedule.mjs";
import worker from "./worker.mjs";

const TOKEN = "not-a-real-token";
const HOUR = 3_600_000;

/** Return what starts on one New York day, as "UTC time file". Its first :45 is at `start`. */
function wholeDay(start, hours = 24) {
  const first = Date.parse(start);
  return Array.from({ length: hours }, (_, n) => new Date(first + n * HOUR)).flatMap((date) =>
    dueWorkflows(date).map((file) => `${date.toISOString().slice(11, 16)} ${file}`),
  );
}

test("a winter weekday, five hours behind UTC", () => {
  assert.deepEqual(wholeDay("2026-12-25T05:45Z"), [
    "09:45 pipeline.yml",
    "11:45 export.yml",
    "17:45 export.yml",
    "22:45 pipeline.yml",
  ]);
});

test("a summer weekday, four hours behind UTC", () => {
  assert.deepEqual(wholeDay("2027-07-01T04:45Z"), [
    "08:45 pipeline.yml",
    "10:45 export.yml",
    "16:45 export.yml",
    "21:45 pipeline.yml",
  ]);
});

test("Sundays also have the cleanup, in winter and summer", () => {
  assert.ok(wholeDay("2026-12-27T05:45Z").includes("19:45 cleanup.yml"));
  assert.ok(wholeDay("2027-07-04T04:45Z").includes("18:45 cleanup.yml"));
  assert.equal(wholeDay("2026-12-27T05:45Z").length, 5);
});

test("the days when the clocks change skip and repeat nothing", () => {
  const jobs = ["pipeline.yml", "export.yml", "export.yml", "cleanup.yml", "pipeline.yml"];
  const files = (day) => day.map((line) => line.slice(6));
  assert.deepEqual(files(wholeDay("2027-03-14T05:45Z", 23)), jobs);
  assert.deepEqual(files(wholeDay("2027-11-07T04:45Z", 25)), jobs);
});

test("only the exact minute counts", () => {
  assert.deepEqual(dueWorkflows(new Date("2026-12-25T09:44Z")), []);
  assert.deepEqual(dueWorkflows(new Date("2026-12-25T09:46Z")), []);
});

let logged;

beforeEach(() => {
  logged = [];
  for (const method of ["log", "info", "warn", "error", "debug"]) {
    mock.method(console, method, (...values) => logged.push(values.join(" ")));
  }
});

afterEach(() => mock.restoreAll());

/** Run the Worker at a time, with a fake GitHub. Return the requests it made. */
async function run(time, answer) {
  const fake = mock.method(globalThis, "fetch", async () => answer());
  const event = { scheduledTime: Date.parse(time) };
  let error;
  try {
    await worker.scheduled(event, { GITHUB_TOKEN: TOKEN });
  } catch (caught) {
    error = caught;
  }
  return { error, requests: fake.mock.calls.map((call) => call.arguments) };
}

test("the pipeline is started as a real run on main", async () => {
  const { error, requests } = await run("2026-12-25T09:45Z", () => new Response("{}"));
  assert.equal(error, undefined);
  assert.equal(requests.length, 1);
  const [url, options] = requests[0];
  assert.equal(
    url,
    "https://api.github.com/repos/coldwire-labs/botsourced/actions/workflows/pipeline.yml/dispatches",
  );
  assert.equal(options.method, "POST");
  assert.deepEqual(options.headers, {
    Authorization: `Bearer ${TOKEN}`,
    Accept: "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
    "User-Agent": "botsourced-scheduler",
  });
  assert.deepEqual(JSON.parse(options.body), { ref: "main", inputs: { dry_run: "false" } });
  assert.deepEqual(logged, ["pipeline.yml: HTTP 200"]);
});

test("the export and the cleanup have no inputs", async () => {
  for (const time of ["2026-12-25T11:45Z", "2026-12-27T19:45Z"]) {
    const { error, requests } = await run(time, () => new Response(null, { status: 204 }));
    assert.equal(error, undefined);
    assert.deepEqual(JSON.parse(requests[0][1].body), { ref: "main" });
    mock.restoreAll();
  }
});

test("nothing is sent when nothing is due", async () => {
  const { error, requests } = await run("2026-12-25T10:45Z", () => new Response());
  assert.equal(error, undefined);
  assert.deepEqual(requests, []);
  assert.deepEqual(logged, []);
});

test("a refusal fails the run, once, without its text", async () => {
  const refuse = () => new Response(`secret ${TOKEN}`, { status: 401 });
  const { error, requests } = await run("2026-12-25T09:45Z", refuse);
  assert.equal(error.message, "not started: pipeline.yml");
  assert.equal(requests.length, 1);
  assert.deepEqual(logged, ["pipeline.yml: HTTP 401"]);
});

test("a network error never shows the token", async () => {
  const { error, requests } = await run("2026-12-25T09:45Z", () => {
    throw new TypeError(`invalid header: Bearer ${TOKEN}`);
  });
  assert.equal(error.message, "not started: pipeline.yml");
  assert.equal(error.cause, undefined);
  assert.equal(requests.length, 1);
  assert.deepEqual(logged, ["pipeline.yml: no answer"]);
});

test("the Worker answers no web requests", () => {
  assert.deepEqual(Object.keys(worker), ["scheduled"]);
});

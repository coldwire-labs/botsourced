// Which workflow to start at which New York time. src/backfill.py has the same list for the
// Airtable budget, and tests/test_workflows.py compares the two.

export const SLOTS = [
  { time: "04:45", file: "pipeline.yml" },
  { time: "17:45", file: "pipeline.yml" },
  { time: "06:45", file: "export.yml" },
  { time: "12:45", file: "export.yml" },
  { time: "14:45", file: "cleanup.yml", day: "Sun" },
];

// A pipeline run is a dry run unless it is told otherwise.
export const INPUTS = {
  "pipeline.yml": { dry_run: "false" },
};

const NEW_YORK = new Intl.DateTimeFormat("en-US", {
  timeZone: "America/New_York",
  weekday: "short",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});

/** Return the workflow files to start at this moment. */
export function dueWorkflows(date) {
  const parts = Object.fromEntries(
    NEW_YORK.formatToParts(date).map(({ type, value }) => [type, value]),
  );
  const time = `${parts.hour}:${parts.minute}`;
  return SLOTS.filter(
    (slot) => slot.time === time && (!slot.day || slot.day === parts.weekday),
  ).map((slot) => slot.file);
}

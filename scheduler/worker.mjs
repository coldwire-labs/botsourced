// Starts this repo's GitHub Actions workflows on time, because GitHub's own schedules don't fire.
// It has no fetch handler, so nobody can call it. Log only workflow names and HTTP statuses.

import { INPUTS, dueWorkflows } from "./schedule.mjs";

const WORKFLOWS_URL =
  "https://api.github.com/repos/coldwire-labs/botsourced/actions/workflows";
const TIMEOUT_MS = 30_000;

/** Start one workflow. Return whether GitHub accepted it. */
async function dispatch(file, token) {
  let status;
  let accepted = false;
  try {
    const response = await fetch(`${WORKFLOWS_URL}/${file}/dispatches`, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${token}`,
        Accept: "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "botsourced-scheduler",
      },
      body: JSON.stringify({ ref: "main", inputs: INPUTS[file] }),
      redirect: "manual",
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
    status = `HTTP ${response.status}`;
    accepted = response.ok;
  } catch {
    // Not the error itself: its message could quote a header.
    status = "no answer";
  }
  console.log(`${file}: ${status}`);
  return accepted;
}

export default {
  async scheduled(controller, env) {
    // The planned time, so a run that starts late still finds its slot.
    const failed = [];
    for (const file of dueWorkflows(new Date(controller.scheduledTime))) {
      // Never repeated: GitHub may have started a run that spends money.
      if (!(await dispatch(file, env.GITHUB_TOKEN))) failed.push(file);
    }
    // Cloudflare then shows this run as failed.
    if (failed.length) throw new Error(`not started: ${failed.join(", ")}`);
  },
};

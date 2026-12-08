const API_VERSION = "2022-11-28";
const FALLBACK_GRACE_MS = 30 * 60 * 1000;
const EXPECTED_BACKUP_HOUR_UTC = 3;
const EXPECTED_BACKUP_MINUTE_UTC = 30;

function requiredEnv(env, name) {
  const value = env && env[name];
  if (typeof value !== "string" || value.trim() === "") throw new Error(name + " is required");
  return value.trim();
}

function expectedBackupWindow(scheduledTime) {
  const scheduled = new Date(scheduledTime);
  if (!Number.isFinite(scheduled.getTime())) throw new Error("scheduledTime must be a valid timestamp");
  const start = new Date(Date.UTC(scheduled.getUTCFullYear(), scheduled.getUTCMonth(), scheduled.getUTCDate(), EXPECTED_BACKUP_HOUR_UTC, EXPECTED_BACKUP_MINUTE_UTC));
  return { start, graceDeadline: new Date(start.getTime() + FALLBACK_GRACE_MS) };
}

async function githubRequest(url, token, fetchImpl, init = {}) {
  const response = await fetchImpl(url, {
    ...init,
    headers: {
      Accept: "application/vnd.github+json",
      Authorization: "Bearer " + token,
      "X-GitHub-Api-Version": API_VERSION,
      ...(init.headers || {}),
    },
  });
  if (!response.ok) throw new Error("GitHub API request failed with status " + response.status);
  return response;
}

function hasRunForExpectedWindow(runs, branch, window, now) {
  return runs.some((run) => {
    if (run?.head_branch !== branch || typeof run?.created_at !== "string") return false;
    const created = Date.parse(run.created_at);
    return Number.isFinite(created) && created >= window.start.getTime() && created <= now;
  });
}

export async function runBackupFallback({ env, scheduledTime, now = Date.now(), fetchImpl = fetch }) {
  const token = requiredEnv(env, "GITHUB_TOKEN");
  const owner = requiredEnv(env, "GITHUB_OWNER");
  const repo = requiredEnv(env, "GITHUB_REPO");
  const workflowId = requiredEnv(env, "GITHUB_BACKUP_WORKFLOW_ID");
  const branch = requiredEnv(env, "GITHUB_DEFAULT_BRANCH");
  const currentTime = typeof now === "number" ? now : new Date(now).getTime();
  if (!Number.isFinite(currentTime)) throw new Error("now must be a valid timestamp");
  const window = expectedBackupWindow(scheduledTime);
  if (currentTime < window.graceDeadline.getTime()) {
    return { action: "not_due", expected_backup_at: window.start.toISOString(), grace_deadline: window.graceDeadline.toISOString() };
  }
  const configuredApiRoot = env.GITHUB_API_URL || "https://api.github.com";
  const apiRoot = configuredApiRoot.endsWith("/") ? configuredApiRoot.slice(0, -1) : configuredApiRoot;
  const base = apiRoot + "/repos/" + encodeURIComponent(owner) + "/" + encodeURIComponent(repo);
  const workflow = encodeURIComponent(workflowId);
  const runsUrl = new URL(base + "/actions/workflows/" + workflow + "/runs");
  runsUrl.searchParams.set("branch", branch);
  runsUrl.searchParams.set("per_page", "100");
  const historyResponse = await githubRequest(runsUrl, token, fetchImpl);
  const history = await historyResponse.json();
  if (!Array.isArray(history?.workflow_runs)) throw new Error("GitHub workflow run history response is invalid");
  if (hasRunForExpectedWindow(history.workflow_runs, branch, window, currentTime)) {
    return { action: "already_started", expected_backup_at: window.start.toISOString() };
  }
  const dispatchUrl = base + "/actions/workflows/" + workflow + "/dispatches";
  await githubRequest(dispatchUrl, token, fetchImpl, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ref: branch }) });
  return { action: "dispatched", expected_backup_at: window.start.toISOString(), branch };
}

export default {
  async scheduled(event, env, ctx) {
    ctx.waitUntil(runBackupFallback({ env, scheduledTime: event.scheduledTime }));
  },
  async fetch() { return new Response("Not found", { status: 404 }); },
};

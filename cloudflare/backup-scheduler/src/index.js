const API_VERSION = "2022-11-28";
const FALLBACK_GRACE_MS = 18 * 60 * 60 * 1000;
const EXPECTED_BACKUP_HOUR_UTC = 3;
const EXPECTED_BACKUP_MINUTE_UTC = 30;
const MAX_HISTORY_PAGES = 10;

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

function nextHistoryPage(response, expectedUrl, branch, createdRange) {
  const link = response.headers.get("link") || "";
  const match = link.match(/<([^>]+)>;\s*rel="next"/i);
  if (!match) return null;

  const next = new URL(match[1]);
  if (
    next.origin !== expectedUrl.origin ||
    next.pathname !== expectedUrl.pathname ||
    next.searchParams.get("branch") !== branch ||
    next.searchParams.get("created") !== createdRange ||
    next.searchParams.get("per_page") !== "100" ||
    !/^\d+$/.test(next.searchParams.get("page") || "")
  ) {
    throw new Error("pagination URL is outside the configured GitHub workflow-runs endpoint");
  }
  return next;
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
  let parsedApiRoot;
  try {
    parsedApiRoot = new URL(configuredApiRoot);
  } catch {
    throw new Error("GITHUB_API_URL must use the official GitHub API origin");
  }
  if (parsedApiRoot.origin !== "https://api.github.com" || parsedApiRoot.pathname !== "/" || parsedApiRoot.search || parsedApiRoot.hash) {
    throw new Error("GITHUB_API_URL must use the official GitHub API origin");
  }
  const apiRoot = "https://api.github.com";
  const base = apiRoot + "/repos/" + encodeURIComponent(owner) + "/" + encodeURIComponent(repo);
  const workflow = encodeURIComponent(workflowId);
  const runsUrl = new URL(base + "/actions/workflows/" + workflow + "/runs");
  const createdRange = window.start.toISOString() + ".." + new Date(currentTime).toISOString();
  runsUrl.searchParams.set("branch", branch);
  runsUrl.searchParams.set("created", createdRange);
  runsUrl.searchParams.set("per_page", "100");

  let pageUrl = runsUrl;
  let observedRunCount = 0;
  const observedRunIds = new Set();
  for (let page = 1; page <= MAX_HISTORY_PAGES; page += 1) {
    const historyResponse = await githubRequest(pageUrl, token, fetchImpl);
    const history = await historyResponse.json();
    if (
      !Array.isArray(history?.workflow_runs) ||
      !Number.isSafeInteger(history?.total_count) ||
      history.total_count < 0
    ) {
      throw new Error("GitHub workflow run history response is invalid");
    }
    if (history.workflow_runs.some((run) =>
      !Number.isSafeInteger(run?.id) ||
      run.id <= 0 ||
      typeof run?.head_branch !== "string" ||
      run.head_branch.trim() === "" ||
      typeof run?.created_at !== "string" ||
      !Number.isFinite(Date.parse(run.created_at))
    )) {
      throw new Error("GitHub workflow run history contains an invalid run record");
    }
    for (const run of history.workflow_runs) {
      if (observedRunIds.has(run.id)) {
        throw new Error("GitHub workflow run history contains duplicate run IDs");
      }
      observedRunIds.add(run.id);
    }
    if (history.total_count > MAX_HISTORY_PAGES * 100) {
      throw new Error("GitHub workflow run history exceeds the 1,000-result API limit");
    }
    observedRunCount += history.workflow_runs.length;
    if (observedRunCount > history.total_count) {
      throw new Error("GitHub workflow run history response is inconsistent");
    }
    if (hasRunForExpectedWindow(history.workflow_runs, branch, window, currentTime)) {
      const lockNamespace = env.BACKUP_DISPATCH_LOCK;
      if (lockNamespace) {
        const lock = lockNamespace.get(lockNamespace.idFromName(window.start.toISOString()));
        await lock.fetch("https://backup-dispatch-lock/complete", { method: "POST" });
      }
      return { action: "already_started", expected_backup_at: window.start.toISOString() };
    }
    const next = nextHistoryPage(historyResponse, runsUrl, branch, createdRange);
    if (!next) {
      if (observedRunCount >= MAX_HISTORY_PAGES * 100) {
        throw new Error("GitHub workflow run history reached the safe pagination cap");
      }
      if (observedRunCount !== history.total_count) {
        throw new Error("GitHub workflow run history pagination is incomplete");
      }
      break;
    }
    if (page === MAX_HISTORY_PAGES) throw new Error("GitHub workflow run history exceeded the safe pagination limit");
    pageUrl = next;
  }

  const lockNamespace = env.BACKUP_DISPATCH_LOCK;
  if (!lockNamespace || typeof lockNamespace.idFromName !== "function" || typeof lockNamespace.get !== "function") {
    throw new Error("BACKUP_DISPATCH_LOCK durable binding is required before dispatch");
  }
  const lock = lockNamespace.get(lockNamespace.idFromName(window.start.toISOString()));
  const claim = await lock.fetch("https://backup-dispatch-lock/claim", { method: "POST" });
  if (claim.status === 409) {
    return { action: "dispatch_pending", expected_backup_at: window.start.toISOString() };
  }
  if (!claim.ok) throw new Error("Could not durably claim backup dispatch slot");

  const dispatchUrl = base + "/actions/workflows/" + workflow + "/dispatches";
  await githubRequest(dispatchUrl, token, fetchImpl, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ref: branch }) });
  return { action: "dispatched", expected_backup_at: window.start.toISOString(), branch };
}

export class BackupDispatchLock {
  constructor(state) {
    this.state = state;
  }

  async fetch(request) {
    const path = new URL(request.url).pathname;
    if (request.method !== "POST" || (path !== "/claim" && path !== "/complete")) {
      return new Response("Not found", { status: 404 });
    }
    if (path === "/complete") {
      await this.state.storage.put("dispatch", { status: "observed", observed_at: Date.now() });
      return new Response(null, { status: 204 });
    }
    const claimed = await this.state.storage.transaction(async (txn) => {
      const existing = await txn.get("dispatch");
      if (existing) return false;
      await txn.put("dispatch", { status: "pending", claimed_at: Date.now() });
      return true;
    });
    return new Response(null, { status: claimed ? 204 : 409 });
  }
}

export default {
  async scheduled(event, env, ctx) {
    ctx.waitUntil(runBackupFallback({ env, scheduledTime: event.scheduledTime }));
  },
  async fetch() { return new Response("Not found", { status: 404 }); },
};

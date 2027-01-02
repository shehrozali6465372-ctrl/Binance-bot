const API_VERSION = "2022-11-28";
const FALLBACK_GRACE_MS = 18 * 60 * 60 * 1000;
const EXPECTED_BACKUP_HOUR_UTC = 3;
const EXPECTED_BACKUP_MINUTE_UTC = 30;
const MAX_HISTORY_PAGES = 10;
const MAX_GITHUB_REQUESTS_PER_INVOCATION = 20;
const MAX_HOURLY_JOB_CHECKS = 8;
const MAX_BACKUP_SLOT_CATCHUP_DAYS = 7;
const MIN_PENDING_CLAIM_RECONCILIATION_AGE_MS = 30 * 60 * 1000;


function githubFetchFailure(endpoint, error) {
  const allowedTypes = new Set(["Error", "TypeError", "RangeError", "SyntaxError"]);
  const failureType = error && allowedTypes.has(error.name) ? error.name : "UnknownError";
  console.error(JSON.stringify({ event: "github_fetch_failed", endpoint, failure_type: failureType }));
  return Response.json({ ok: false, ...(endpoint === "identity" ? { authenticated: false } : { repository_access: false }), reason: "github_fetch_failed", failure_type: failureType }, { status: 502 });
}

function githubFailureDiagnostics(response, upstreamMessage = "") {
  const remaining = response.headers.get("x-ratelimit-remaining");
  const reset = response.headers.get("x-ratelimit-reset");
  const retryAfter = response.headers.get("retry-after");
  const requestId = response.headers.get("x-github-request-id");
  const ssoHeader = response.headers.get("x-github-sso") || "";
  const contentType = response.headers.get("content-type") || "";
  const serverHeader = response.headers.get("server") || "";
  const cloudflareRayPresent = Boolean(response.headers.get("cf-ray"));
  const cloudflareMitigated = (response.headers.get("cf-mitigated") || "").trim().toLowerCase();
  const normalizedMessage = upstreamMessage.trim();
  const missingUserAgent = /request forbidden by administrative rules[\s\S]*user-agent header/i.test(normalizedMessage);
  const cloudflareBlockPage = /sorry, you have been blocked|attention required.*cloudflare|error 1020|cf-error-details|cloudflare ray id/i.test(normalizedMessage);
  const cloudflareChallengePage = /just a moment|challenge-platform|cf_chl_/i.test(normalizedMessage);
  const rateLimited = remaining === "0" || /^\d+$/.test(retryAfter || "") || /rate limit|secondary rate limit|abuse detection/i.test(upstreamMessage);
  const ssoRequired = /(?:^|[,; ])required(?:$|[,; ])/i.test(ssoHeader);
  const safe = {};
  if (response.status === 403 || response.status === 429) {
    safe.upstream_content_type = !contentType ? "missing" : /application\/json/i.test(contentType) ? "json" : "non_json";
    safe.upstream_server_class = cloudflareRayPresent || /cloudflare/i.test(serverHeader)
      ? "cloudflare_edge"
      : requestId || /github/i.test(serverHeader) ? "github"
        : serverHeader ? "other" : "missing";
    safe.upstream_message_class = missingUserAgent ? "missing_user_agent"
      : cloudflareBlockPage ? "cloudflare_block_page"
      : cloudflareMitigated === "challenge" || cloudflareChallengePage ? "cloudflare_challenge_page"
        : !normalizedMessage ? "missing"
          : /^forbidden\.?$/i.test(normalizedMessage) ? "generic_forbidden"
            : /rate limit|secondary rate limit|abuse detection/i.test(normalizedMessage) ? "rate_limit"
              : /resource not accessible|requires authentication|bad credentials|authentication required|not found/i.test(normalizedMessage) ? "known_rejection"
                : "unclassified";
    safe.upstream_edge_ray_present = cloudflareRayPresent;
    if (cloudflareMitigated === "challenge") safe.upstream_challenge_class = "challenge";
  }
  if (requestId && /^[A-Za-z0-9:-]{1,100}$/.test(requestId)) safe.github_request_id = requestId;
  if (remaining && /^\d{1,10}$/.test(remaining)) safe.rate_limit_remaining = remaining;
  if (reset && /^\d{1,12}$/.test(reset)) safe.rate_limit_reset = reset;
  if (retryAfter && /^\d{1,6}$/.test(retryAfter)) safe.retry_after = retryAfter;
  if (ssoHeader) safe.sso_authorization_required = ssoRequired;
  if (response.status === 403 && missingUserAgent) safe.reason = "github_user_agent_required";
  else if ((response.status === 403 || response.status === 429) && rateLimited) safe.reason = "github_rate_limited";
  else if (response.status === 403 && ssoRequired) safe.reason = "github_sso_authorization_required";
  else if (/resource not accessible by personal access token/i.test(upstreamMessage)) safe.reason = "github_token_lacks_repository_permission";
  else if (/resource not accessible by integration/i.test(upstreamMessage)) safe.reason = "github_resource_not_accessible";
  else if (/requires authentication|bad credentials|authentication required/i.test(upstreamMessage)) safe.reason = "github_authentication_required";
  else if ((response.status === 403 || response.status === 404) && /not found/i.test(upstreamMessage)) safe.reason = "github_not_found_or_private";
  else if (response.status === 403) safe.reason = "github_forbidden_other";
  else if ((response.status === 403 || response.status === 404 || response.status === 429) && !safe.reason) safe.reason = "github_response_unclassified";
  return safe;
}

function requiredEnv(env, name) {
  const value = env && env[name];
  if (typeof value !== "string" || value.trim() === "") throw new Error(name + " is required");
  return value.trim();
}

function expectedBackupWindowForDate(date) {
  const scheduled = new Date(date);
  if (!Number.isFinite(scheduled.getTime())) throw new Error("scheduledTime must be a valid timestamp");
  const start = new Date(Date.UTC(scheduled.getUTCFullYear(), scheduled.getUTCMonth(), scheduled.getUTCDate(), EXPECTED_BACKUP_HOUR_UTC, EXPECTED_BACKUP_MINUTE_UTC));
  return { start, graceDeadline: new Date(start.getTime() + FALLBACK_GRACE_MS) };
}

function previousBackupWindow(window) {
  return expectedBackupWindowForDate(window.start.getTime() - 24 * 60 * 60 * 1000);
}

async function readResponseTextPrefix(response, maxBytes = 8192) {
  const reader = response.clone().body?.getReader();
  if (!reader) return "";
  const chunks = [];
  let totalBytes = 0;
  try {
    while (totalBytes < maxBytes) {
      const { done, value } = await reader.read();
      if (done) break;
      const remaining = maxBytes - totalBytes;
      const chunk = value.byteLength > remaining ? value.subarray(0, remaining) : value;
      chunks.push(chunk);
      totalBytes += chunk.byteLength;
      if (chunk.byteLength < value.byteLength) {
        await reader.cancel();
        break;
      }
    }
  } finally {
    reader.releaseLock();
  }
  const bytes = new Uint8Array(totalBytes);
  let offset = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return new TextDecoder().decode(bytes);
}

async function githubRequest(url, token, fetchImpl, init = {}) {
  const response = await fetchImpl(url, {
    ...init,
    headers: {
      Accept: "application/vnd.github+json",
      "User-Agent": "Binance-Square-Backup-Scheduler",
      ...(typeof token === "string" && token.trim() !== "" ? { Authorization: "Bearer " + token.trim() } : {}),
      "X-GitHub-Api-Version": API_VERSION,
      ...(init.headers || {}),
    },
  });
  if (!response.ok) {
    let upstreamMessage = "";
    try {
      upstreamMessage = String((await response.clone().json())?.message || "");
    } catch {
      const contentType = response.headers.get("content-type") || "";
      if (/text\/html|text\/plain/i.test(contentType)) {
        try { upstreamMessage = await readResponseTextPrefix(response); } catch {}
      }
    }
    const error = new Error("GitHub API request failed with status " + response.status);
    error.status = response.status;
    error.endpoint = new URL(url).pathname;
    error.githubDiagnostics = githubFailureDiagnostics(response, upstreamMessage);
    // Fetch exposes the final response URL after followed redirects. Record only
    // a differing hostname; never persist paths, query strings, or credentials.
    if (typeof response.url === "string" && response.url !== "") {
      try {
        const requestedHost = new URL(url).hostname;
        const responseHost = new URL(response.url).hostname;
        if (responseHost && responseHost !== requestedHost && /^[a-z0-9.-]{1,253}$/i.test(responseHost)) {
          error.githubDiagnostics.upstream_response_host = responseHost;
        }
      } catch {}
    }
    console.error(JSON.stringify({
      event: "github_api_request_failed",
      endpoint: error.endpoint,
      status: response.status,
      ...error.githubDiagnostics,
    }));
    throw error;
  }
  return response;
}

async function backupRunCoverage(run, branch, window, now, base, token, fetchImpl) {
  if (
    run?.head_branch !== branch ||
    !["schedule", "workflow_dispatch"].includes(run?.event) ||
    typeof run?.created_at !== "string"
  ) return "not_covered";
  const created = Date.parse(run.created_at);
  if (!Number.isFinite(created) || created < window.start.getTime() || created > now) return "not_covered";
  const slotDayEnd = window.start.getTime() + 24 * 60 * 60 * 1000 - 1;
  if (created > slotDayEnd) {
    const recoverySlot = window.start.toISOString().replace(".000Z", "Z");
    const expectedRecoveryTitle = "Encrypted PostgreSQL backup recovery [" + recoverySlot + "]";
    if (run.event !== "workflow_dispatch" || run.display_title !== expectedRecoveryTitle) return "not_covered";
  }
  if (["queued", "in_progress", "requested", "waiting", "pending"].includes(run.status)) {
    return "in_flight";
  }
  if (run.status !== "completed" || run.conclusion !== "success") return "observed";
  if (!Number.isSafeInteger(run.id) || run.id <= 0) {
    throw new Error("GitHub workflow run ID is invalid for backup job verification");
  }
  const jobsUrl = base + "/actions/runs/" + encodeURIComponent(String(run.id)) + "/jobs?per_page=100";
  const jobsResponse = await githubRequest(jobsUrl, token, fetchImpl);
  const jobsPayload = await jobsResponse.json();
  if (!Array.isArray(jobsPayload?.jobs)) {
    throw new Error("GitHub backup job verification response is invalid");
  }
  const backupJobs = jobsPayload.jobs.filter((job) =>
    job && job.name === "Read-only encrypted off-site backup"
  );
  return backupJobs.length === 1 && backupJobs[0].conclusion === "success"
    ? "covered"
    : "observed";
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

async function readDispatchStatus(lockNamespace, slot) {
  const lock = lockNamespace.get(lockNamespace.idFromName(slot));
  const response = await lock.fetch(new Request("https://backup-dispatch-lock/status", { method: "GET" }));
  if (!response.ok) throw new Error("Could not inspect durable backup dispatch status");
  let payload;
  try {
    payload = await response.json();
  } catch {
    throw new Error("Durable backup dispatch status is malformed");
  }
  if (!payload || !Object.hasOwn(payload, "dispatch")) {
    throw new Error("Durable backup dispatch status is invalid");
  }
  const dispatch = payload.dispatch;
  if (dispatch !== null) {
    const timestamp = dispatch?.status === "pending" ? dispatch.claimed_at
      : dispatch?.status === "accepted" ? dispatch.accepted_at
        : dispatch?.status === "observed" ? dispatch.observed_at : null;
    if (!Number.isSafeInteger(timestamp)) {
      throw new Error("Durable backup dispatch status is invalid");
    }
  }
  return dispatch;
}

async function findHourlyBackupCoverage({ workflowId, base, branch, slotStart, now, token, fetchImpl }) {
  if (workflowId === "0") return { covered: false, inFlight: false };
  const dayStart = new Date(Date.UTC(
    slotStart.getUTCFullYear(),
    slotStart.getUTCMonth(),
    slotStart.getUTCDate(),
  ));
  const dayEnd = dayStart.getTime() + 24 * 60 * 60 * 1000 - 1;
  const historyEnd = Math.min(now, dayEnd);
  const createdRange = dayStart.toISOString() + ".." + new Date(historyEnd).toISOString();
  const runsUrl = new URL(base + "/actions/workflows/" + encodeURIComponent(workflowId) + "/runs");
  runsUrl.searchParams.set("branch", branch);
  runsUrl.searchParams.set("created", createdRange);
  runsUrl.searchParams.set("per_page", "100");

  let pageUrl = runsUrl;
  let observedRunCount = 0;
  let expectedTotalCount = null;
  let inFlight = false;
  let successfulJobChecks = 0;
  const observedRunIds = new Set();
  for (let page = 1; page <= MAX_HISTORY_PAGES; page += 1) {
    const historyResponse = await githubRequest(pageUrl, token, fetchImpl);
    const history = await historyResponse.json();
    if (
      !Array.isArray(history?.workflow_runs) ||
      !Number.isSafeInteger(history?.total_count) ||
      history.total_count < 0
    ) {
      throw new Error("GitHub hourly workflow run history response is invalid");
    }
    if (expectedTotalCount === null) expectedTotalCount = history.total_count;
    else if (history.total_count !== expectedTotalCount) {
      throw new Error("GitHub hourly workflow run history changed during pagination");
    }
    if (history.workflow_runs.some((run) =>
      !Number.isSafeInteger(run?.id) ||
      run.id <= 0 ||
      typeof run?.head_branch !== "string" ||
      run.head_branch.trim() === "" ||
      typeof run?.created_at !== "string" ||
      !Number.isFinite(Date.parse(run.created_at))
    )) {
      throw new Error("GitHub hourly workflow run history contains an invalid run record");
    }
    for (const run of history.workflow_runs) {
      if (observedRunIds.has(run.id)) {
        throw new Error("GitHub hourly workflow run history contains duplicate run IDs");
      }
      observedRunIds.add(run.id);
    }
    if (history.total_count > MAX_HISTORY_PAGES * 100) {
      throw new Error("GitHub hourly workflow run history exceeds the 1,000-result API limit");
    }
    observedRunCount += history.workflow_runs.length;
    if (observedRunCount > history.total_count) {
      throw new Error("GitHub hourly workflow run history response is inconsistent");
    }
    for (const run of history.workflow_runs) {
      if (
        run?.head_branch === branch &&
        ["schedule", "workflow_dispatch"].includes(run?.event) &&
        run.status === "completed" &&
        run.conclusion === "success"
      ) {
        successfulJobChecks += 1;
        if (successfulJobChecks > MAX_HOURLY_JOB_CHECKS) {
          throw new Error("GitHub hourly backup verification exceeded the safe job-check budget");
        }
      }
      const coverage = await backupRunCoverage(
        run,
        branch,
        { start: dayStart },
        historyEnd,
        base,
        token,
        fetchImpl,
      );
      if (coverage === "covered") return { covered: true, inFlight };
      if (coverage === "in_flight") inFlight = true;
    }
    const next = nextHistoryPage(historyResponse, runsUrl, branch, createdRange);
    if (!next) {
      if (observedRunCount !== expectedTotalCount) {
        throw new Error("GitHub hourly workflow run history pagination is incomplete");
      }
      break;
    }
    if (page === MAX_HISTORY_PAGES) {
      throw new Error("GitHub hourly workflow run history exceeded the safe pagination limit");
    }
    pageUrl = next;
  }
  return { covered: false, inFlight };
}

export async function runBackupFallback({ env, scheduledTime, now = Date.now(), fetchImpl = fetch }) {
  const token = requiredEnv(env, "GITHUB_TOKEN");
  const owner = requiredEnv(env, "GITHUB_OWNER");
  const repo = requiredEnv(env, "GITHUB_REPO");
  const workflowId = requiredEnv(env, "GITHUB_BACKUP_WORKFLOW_ID");
  const hourlyWorkflowId = requiredEnv(env, "GITHUB_HOURLY_BACKUP_WORKFLOW_ID");
  const branch = requiredEnv(env, "GITHUB_DEFAULT_BRANCH");
  const currentTime = typeof now === "number" ? now : new Date(now).getTime();
  if (!Number.isFinite(currentTime)) throw new Error("now must be a valid timestamp");
  let githubRequestCount = 0;
  let githubRateLimitRemaining = null;
  const budgetedFetch = async (url, init) => {
    if (githubRateLimitRemaining === 0) {
      throw new Error("GitHub API rate limit exhausted; stopping this invocation until the provider reset window");
    }
    if (githubRequestCount >= MAX_GITHUB_REQUESTS_PER_INVOCATION) {
      throw new Error("GitHub API request budget exceeded for this invocation");
    }
    githubRequestCount += 1;
    const response = await fetchImpl(url, init);
    const remaining = response.headers.get("x-ratelimit-remaining");
    if (remaining !== null && /^\d+$/.test(remaining)) githubRateLimitRemaining = Number(remaining);
    const retryAfter = response.headers.get("retry-after");
    const reset = response.headers.get("x-ratelimit-reset");
    let secondaryRateLimit = response.status === 429;
    if (response.status === 403) {
      try {
        const message = String((await response.clone().json())?.message || "");
        secondaryRateLimit = /rate limit|secondary rate limit|abuse detection/i.test(message);
      } catch {}
    }
    const deadlines = [];
    if (githubRateLimitRemaining === 0 && reset && /^\d{1,12}$/.test(reset)) deadlines.push(Number(reset) * 1000 + 3000);
    if (retryAfter && /^\d{1,6}$/.test(retryAfter)) deadlines.push(currentTime + Number(retryAfter) * 1000 + 3000);
    else if (retryAfter && Number.isFinite(Date.parse(retryAfter))) deadlines.push(Date.parse(retryAfter) + 3000);
    const futureDeadlines = deadlines.filter((deadline) => Number.isSafeInteger(deadline) && deadline > currentTime);
    if (secondaryRateLimit && futureDeadlines.length === 0) futureDeadlines.push(currentTime + 60_000);
    if (githubRateLimitRemaining === 0 && futureDeadlines.length === 0) futureDeadlines.push(currentTime + 60_000);
    if (futureDeadlines.length) {
      const blockedUntil = Math.max(...futureDeadlines);
      const persisted = await rateCoordinator.fetch(new Request("https://backup-dispatch-lock/rate-limit", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ blocked_until: blockedUntil }),
      }));
      if (!persisted.ok) throw new Error("Could not persist GitHub API rate-limit cooldown");
    }
    return response;
  };
  const lockNamespace = env.BACKUP_DISPATCH_LOCK;
  if (!lockNamespace || typeof lockNamespace.idFromName !== "function" || typeof lockNamespace.get !== "function") {
    throw new Error("BACKUP_DISPATCH_LOCK durable binding is required before dispatch");
  }
  const rateCoordinator = lockNamespace.get(lockNamespace.idFromName("github-api-rate-limit"));
  const rateStateResponse = await rateCoordinator.fetch(new Request("https://backup-dispatch-lock/rate-limit?now=" + encodeURIComponent(String(currentTime))));
  if (!rateStateResponse.ok || rateStateResponse.status !== 200) {
    throw new Error("Could not read durable GitHub API rate-limit state");
  }
  let rateState;
  try { rateState = await rateStateResponse.json(); }
  catch { throw new Error("Durable GitHub API rate-limit state is malformed"); }
  if (!Number.isSafeInteger(rateState?.blocked_until) || rateState.blocked_until < 0) {
    throw new Error("Durable GitHub API rate-limit state is invalid");
  }
  if (rateState.blocked_until > currentTime) {
    throw new Error("GitHub API rate-limit cooldown active until " + new Date(rateState.blocked_until).toISOString());
  }
  const activeCoordinator = lockNamespace.get(lockNamespace.idFromName("active-backup-slot"));
  const activeResponse = await activeCoordinator.fetch(new Request("https://backup-dispatch-lock/active", { method: "GET" }));
  if (!activeResponse.ok) throw new Error("Could not read durable backup slot state");
  const activeState = await activeResponse.json();
  let window;
  if (typeof activeState.active_slot === "string") {
    window = expectedBackupWindowForDate(activeState.active_slot);
  } else {
    const today = expectedBackupWindowForDate(currentTime);
    const previous = previousBackupWindow(today);
    const lastCompleted = activeState.last_completed_slot;
    if (lastCompleted !== null && (
      typeof lastCompleted !== "string" || !Number.isFinite(Date.parse(lastCompleted))
    )) {
      throw new Error("Durable last-completed backup slot is invalid");
    }
    let candidate = null;
    if (previous.graceDeadline.getTime() <= currentTime) {
      if (typeof lastCompleted === "string" && lastCompleted < previous.start.toISOString()) {
        const lastCompletedTime = Date.parse(lastCompleted);
        const backlogDays = Math.floor((previous.start.getTime() - lastCompletedTime) / (24 * 60 * 60 * 1000));
        if (backlogDays > MAX_BACKUP_SLOT_CATCHUP_DAYS) {
          throw new Error("Durable backup slot backlog exceeds the safe catch-up window");
        }
        for (let offset = 1; offset <= backlogDays; offset += 1) {
          const overdue = expectedBackupWindowForDate(lastCompletedTime + offset * 24 * 60 * 60 * 1000);
          if (overdue.graceDeadline.getTime() > currentTime) break;
          const dispatch = await readDispatchStatus(lockNamespace, overdue.start.toISOString());
          if (dispatch?.status !== "observed") {
            candidate = overdue;
            break;
          }
        }
      } else if (lastCompleted === null) {
        for (let daysAgo = MAX_BACKUP_SLOT_CATCHUP_DAYS; daysAgo >= 1; daysAgo -= 1) {
          const overdue = expectedBackupWindowForDate(today.start.getTime() - daysAgo * 24 * 60 * 60 * 1000);
          if (overdue.graceDeadline.getTime() > currentTime) continue;
          const dispatch = await readDispatchStatus(lockNamespace, overdue.start.toISOString());
          if (dispatch?.status !== "observed") {
            candidate = overdue;
            break;
          }
        }
      } else if (lastCompleted === today.start.toISOString()) {
        for (let daysAgo = MAX_BACKUP_SLOT_CATCHUP_DAYS; daysAgo >= 1; daysAgo -= 1) {
          const overdue = expectedBackupWindowForDate(today.start.getTime() - daysAgo * 24 * 60 * 60 * 1000);
          if (overdue.graceDeadline.getTime() > currentTime) continue;
          const dispatch = await readDispatchStatus(lockNamespace, overdue.start.toISOString());
          if (dispatch?.status !== "observed") {
            candidate = overdue;
            break;
          }
        }
      } else if (lastCompleted !== previous.start.toISOString()) {
        const previousDispatch = await readDispatchStatus(lockNamespace, previous.start.toISOString());
        if (previousDispatch?.status !== "observed") candidate = previous;
      }
    }
    if (!candidate && currentTime >= today.graceDeadline.getTime() && lastCompleted !== today.start.toISOString()) {
      const todayDispatch = await readDispatchStatus(lockNamespace, today.start.toISOString());
      if (todayDispatch?.status !== "observed") candidate = today;
    }
    if (!candidate) {
      return { action: "not_due", expected_backup_at: today.start.toISOString(), grace_deadline: today.graceDeadline.toISOString() };
    }
    const activation = await activeCoordinator.fetch(new Request("https://backup-dispatch-lock/activate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ slot: candidate.start.toISOString() }),
    }));
    if (!activation.ok) throw new Error("Could not durably activate overdue backup slot");
    const activationState = await activation.json();
    if (activationState.completed) {
      return { action: "already_started", expected_backup_at: candidate.start.toISOString() };
    }
    window = expectedBackupWindowForDate(activationState.active_slot || candidate.start.toISOString());
  }
  if (currentTime < window.graceDeadline.getTime()) {
    throw new Error("durable active backup slot is not yet due");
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

  const hourlyCoverage = await findHourlyBackupCoverage({
    workflowId: hourlyWorkflowId,
    base,
    branch,
    slotStart: window.start,
    now: currentTime,
    token,
    fetchImpl: budgetedFetch,
  });
  if (hourlyCoverage.covered) {
    const lock = lockNamespace.get(lockNamespace.idFromName(window.start.toISOString()));
    const completedDispatch = await lock.fetch(new Request("https://backup-dispatch-lock/complete", { method: "POST" }));
    if (!completedDispatch.ok) throw new Error("Could not record verified hourly backup coverage");
    const completed = await activeCoordinator.fetch(new Request("https://backup-dispatch-lock/complete-active", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ slot: window.start.toISOString() }),
    }));
    if (!completed.ok) throw new Error("Could not complete active slot after verified hourly backup");
    return {
      action: "already_started",
      expected_backup_at: window.start.toISOString(),
      coverage_source: "hourly",
    };
  }


  let pageUrl = runsUrl;
  let observedRunCount = 0;
  let inFlightBackupObserved = false;
  let completedBackupRunObserved = false;
  const observedRunIds = new Set();
  for (let page = 1; page <= MAX_HISTORY_PAGES; page += 1) {
    const historyResponse = await githubRequest(pageUrl, token, budgetedFetch);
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
    for (const run of history.workflow_runs) {
      const coverage = await backupRunCoverage(run, branch, window, currentTime, base, token, budgetedFetch);
      if (coverage === "covered") {
        const lock = lockNamespace.get(lockNamespace.idFromName(window.start.toISOString()));
        await lock.fetch(new Request("https://backup-dispatch-lock/complete", { method: "POST" }));
        const completed = await activeCoordinator.fetch(new Request("https://backup-dispatch-lock/complete-active", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ slot: window.start.toISOString() }),
        }));
        if (!completed.ok) throw new Error("Could not complete durable backup slot");
        return { action: "already_started", expected_backup_at: window.start.toISOString() };
      }
      if (coverage === "in_flight") inFlightBackupObserved = true;
      if (coverage === "observed") completedBackupRunObserved = true;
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

  if (inFlightBackupObserved) {
    return { action: "run_pending", expected_backup_at: window.start.toISOString() };
  }
  if (hourlyCoverage.inFlight) {
    return {
      action: "run_pending",
      expected_backup_at: window.start.toISOString(),
      coverage_source: "hourly",
    };
  }
  if (completedBackupRunObserved) {
    return { action: "run_observed", expected_backup_at: window.start.toISOString() };
  }

  const lock = lockNamespace.get(lockNamespace.idFromName(window.start.toISOString()));
  const claim = await lock.fetch(new Request("https://backup-dispatch-lock/claim", { method: "POST" }));
  if (claim.status === 409) {
    const dispatch = await readDispatchStatus(lockNamespace, window.start.toISOString());
    if (!dispatch) throw new Error("Existing durable backup dispatch claim is missing");
    if (dispatch.status === "observed") {
      const completed = await activeCoordinator.fetch(new Request("https://backup-dispatch-lock/complete-active", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ slot: window.start.toISOString() }),
      }));
      if (!completed.ok) throw new Error("Could not complete slot with an already observed dispatch claim");
      return {
        action: "already_started",
        expected_backup_at: window.start.toISOString(),
        coverage_source: "observed_lock",
      };
    }
    const timestamp = dispatch.status === "pending" ? dispatch.claimed_at : dispatch.accepted_at;
    return {
      action: "dispatch_pending",
      expected_backup_at: window.start.toISOString(),
      dispatch_status: { status: dispatch.status, timestamp },
    };
  }
  if (!claim.ok) throw new Error("Could not durably claim backup dispatch slot");

  const dispatchUrl = base + "/actions/workflows/" + workflow + "/dispatches";
  try {
    const recoverySlotUtc = window.start.toISOString().replace(".000Z", "Z");
    await githubRequest(dispatchUrl, token, budgetedFetch, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        ref: branch,
        inputs: { recovery_run: true, recovery_slot_utc: recoverySlotUtc },
      }),
    });
    const accepted = await lock.fetch(new Request("https://backup-dispatch-lock/accepted", { method: "POST" }));
    if (!accepted.ok) {
      throw new Error("GitHub accepted workflow dispatch but durable acceptance state could not be recorded");
    }
  } catch (error) {
    // A 4xx response is a definitive rejection: the dispatch was not accepted,
    // so release only the pending claim and allow a later scheduled check to retry.
    // Network errors and 5xx responses remain uncertain and keep the claim locked.
    if (Number.isInteger(error?.status) && error.status >= 400 && error.status < 500) {
      const released = await lock.fetch(new Request("https://backup-dispatch-lock/release", { method: "POST" }));
      if (!released.ok && released.status !== 409) {
        throw new Error("GitHub rejected workflow dispatch and the durable claim could not be released");
      }
    }
    throw error;
  }
  return { action: "dispatched", expected_backup_at: window.start.toISOString(), branch };
}

export class BackupDispatchLock {
  constructor(state) {
    this.state = state;
  }

  async fetch(request) {
    const url = new URL(request.url);
    const path = url.pathname;
    if (path === "/rate-limit" && request.method === "GET") {
      const now = Number(url.searchParams.get("now"));
      if (!Number.isFinite(now)) return new Response("Invalid clock", { status: 400 });
      const blockedUntil = await this.state.storage.transaction(async (txn) => {
        const current = await txn.get("github_rate_limit_blocked_until") || 0;
        if (current <= now) {
          if (current) await txn.delete("github_rate_limit_blocked_until");
          return 0;
        }
        return current;
      });
      return Response.json({ blocked_until: blockedUntil });
    }
    if (path === "/rate-limit" && request.method === "POST") {
      const payload = await request.json();
      if (!Number.isSafeInteger(payload?.blocked_until) || payload.blocked_until <= 0) {
        return new Response("Invalid rate-limit deadline", { status: 400 });
      }
      await this.state.storage.transaction(async (txn) => {
        const existing = await txn.get("github_rate_limit_blocked_until") || 0;
        await txn.put("github_rate_limit_blocked_until", Math.max(existing, payload.blocked_until));
      });
      return new Response(null, { status: 204 });
    }
    if (path === "/active" && request.method === "GET") {
      return Response.json({
        active_slot: await this.state.storage.get("active_slot") || null,
        last_completed_slot: await this.state.storage.get("last_completed_slot") || null,
      });
    }
    if (path === "/status" && request.method === "GET") {
      return Response.json({ dispatch: await this.state.storage.get("dispatch") || null });
    }
    if (path === "/activate" && request.method === "POST") {
      const payload = await request.json();
      if (typeof payload?.slot !== "string" || !Number.isFinite(Date.parse(payload.slot))) {
        return new Response("Invalid slot", { status: 400 });
      }
      const result = await this.state.storage.transaction(async (txn) => {
        const active = await txn.get("active_slot");
        const completed = await txn.get("last_completed_slot");
        if (active) return { active_slot: active, completed: false };
        if (completed === payload.slot) return { active_slot: null, completed: true };
        await txn.put("active_slot", payload.slot);
        return { active_slot: payload.slot, completed: false };
      });
      return Response.json(result);
    }
    if (path === "/complete-active" && request.method === "POST") {
      const payload = await request.json();
      if (typeof payload?.slot !== "string" || !Number.isFinite(Date.parse(payload.slot))) {
        return new Response("Invalid slot", { status: 400 });
      }
      await this.state.storage.transaction(async (txn) => {
        const active = await txn.get("active_slot");
        if (active === payload.slot) await txn.delete("active_slot");
        const lastCompleted = await txn.get("last_completed_slot");
        if (typeof lastCompleted !== "string" || payload.slot > lastCompleted) {
          await txn.put("last_completed_slot", payload.slot);
        }
      });
      return new Response(null, { status: 204 });
    }
    if (path === "/deactivate" && request.method === "POST") {
      const payload = await request.json();
      if (typeof payload?.slot !== "string" || !Number.isFinite(Date.parse(payload.slot))) {
        return new Response("Invalid slot", { status: 400 });
      }
      const deactivated = await this.state.storage.transaction(async (txn) => {
        const active = await txn.get("active_slot");
        if (active !== payload.slot) return false;
        await txn.delete("active_slot");
        return true;
      });
      return new Response(null, { status: deactivated ? 204 : 409 });
    }
    if (path === "/complete" && request.method === "POST") {
      await this.state.storage.put("dispatch", { status: "observed", observed_at: Date.now() });
      return new Response(null, { status: 204 });
    }
    if (path === "/accepted" && request.method === "POST") {
      const accepted = await this.state.storage.transaction(async (txn) => {
        const existing = await txn.get("dispatch");
        if (!existing) return false;
        // A concurrent history check may observe the dispatched run before
        // this caller persists GitHub's 204 acknowledgement. Preserve that
        // stronger terminal state and treat the acknowledgement as successful.
        if (existing.status === "observed" || existing.status === "accepted") return true;
        if (existing.status !== "pending") return false;
        await txn.put("dispatch", { status: "accepted", accepted_at: Date.now() });
        return true;
      });
      return new Response(null, { status: accepted ? 204 : 409 });
    }
    if (path === "/release" && request.method === "POST") {
      const released = await this.state.storage.transaction(async (txn) => {
        const existing = await txn.get("dispatch");
        if (!existing || existing.status !== "pending") return false;
        await txn.delete("dispatch");
        return true;
      });
      return new Response(null, { status: released ? 204 : 409 });
    }
    if (path !== "/claim" || request.method !== "POST") return new Response("Not found", { status: 404 });
    const claimed = await this.state.storage.transaction(async (txn) => {
      const existing = await txn.get("dispatch");
      if (existing) return false;
      await txn.put("dispatch", { status: "pending", claimed_at: Date.now() });
      return true;
    });
    return new Response(null, { status: claimed ? 204 : 409 });
  }
}

async function constantTimeSecretMatch(expected, supplied) {
  if (typeof expected !== "string" || typeof supplied !== "string") return false;
  const encoder = new TextEncoder();
  const [expectedHash, suppliedHash] = await Promise.all([
    crypto.subtle.digest("SHA-256", encoder.encode(expected)),
    crypto.subtle.digest("SHA-256", encoder.encode(supplied)),
  ]);
  const a = new Uint8Array(expectedHash);
  const b = new Uint8Array(suppliedHash);
  let difference = 0;
  for (let i = 0; i < a.length; i += 1) difference |= a[i] ^ b[i];
  return difference === 0;
}

function safeSchedulerFailureRecord(event, error) {
  const record = {
    event: "backup_fallback_scheduler_failed",
    scheduled_time: Number.isSafeInteger(event?.scheduledTime) ? event.scheduledTime : null,
    cron: typeof event?.cron === "string" && event.cron.length <= 100
      && [...event.cron].every((character) => "0123456789*/ ,-".includes(character))
      ? event.cron
      : null,
    action: "error",
    error_type: error && ["Error", "TypeError", "RangeError", "SyntaxError"].includes(error.name)
      ? error.name
      : "UnknownError",
    status: Number.isInteger(error?.status) && error.status >= 100 && error.status <= 599
      ? error.status
      : null,
    endpoint: typeof error?.endpoint === "string"
      && error.endpoint.startsWith("/")
      && error.endpoint.length <= 300
      && !error.endpoint.includes("?")
      && !error.endpoint.includes("#")
      && error.endpoint.slice(1).split("/").every((segment) => /^[A-Za-z0-9._-]+$/.test(segment))
      ? error.endpoint
      : null,
  };
  const diagnostics = error?.githubDiagnostics;
  if (diagnostics && typeof diagnostics === "object" && !Array.isArray(diagnostics)) {
    const stringFields = [
      "upstream_content_type",
      "upstream_server_class",
      "upstream_message_class",
      "upstream_challenge_class",
      "github_request_id",
      "rate_limit_remaining",
      "rate_limit_reset",
      "retry_after",
      "reason",
      "upstream_response_host",
    ];
    for (const key of stringFields) {
      const value = diagnostics[key];
      if (typeof value === "string" && value.length <= 253 && /^[A-Za-z0-9_.:-]+$/.test(value)) {
        record[key] = value;
      }
    }
    if (typeof diagnostics.upstream_edge_ray_present === "boolean") {
      record.upstream_edge_ray_present = diagnostics.upstream_edge_ray_present;
    }
    if (typeof diagnostics.sso_authorization_required === "boolean") {
      record.sso_authorization_required = diagnostics.sso_authorization_required;
    }
  }
  if (!record.reason) record.reason = "scheduler_execution_failed";
  return record;
}

export default {
  async scheduled(event, env, ctx) {
    ctx.waitUntil((async () => {
      try {
        const result = await runBackupFallback({ env, scheduledTime: event.scheduledTime });
        console.log(JSON.stringify({
          event: "backup_fallback_scheduler_decision",
          scheduled_time: event.scheduledTime,
          cron: typeof event.cron === "string" ? event.cron : null,
          action: result.action,
          expected_backup_at: result.expected_backup_at ?? null,
          grace_deadline: result.grace_deadline ?? null,
          ...(result.dispatch_status ? { dispatch_status: result.dispatch_status } : {}),
          ...(result.coverage_source ? { coverage_source: result.coverage_source } : {}),
        }));
      } catch (error) {
        console.error(JSON.stringify(safeSchedulerFailureRecord(event, error)));
        throw error;
      }
    })());
  },
  async fetch(request, env) {
    const expectedKey = env?.STAGING_PROBE_KEY;
    const suppliedKey = request.headers.get("x-staging-probe-key");
    const pathname = new URL(request.url).pathname;
    if (pathname === "/__production/release-pending-backup-slot") {
      const expectedKey = env?.PRODUCTION_RECONCILIATION_KEY;
      const suppliedKey = request.headers.get("x-production-reconciliation-key");
      if (
        request.method !== "POST" ||
        env?.GITHUB_DEFAULT_BRANCH !== "main" ||
        env?.GITHUB_BACKUP_WORKFLOW_ID === "0" ||
        typeof expectedKey !== "string" ||
        new TextEncoder().encode(expectedKey).length < 32 ||
        !(await constantTimeSecretMatch(expectedKey, suppliedKey))
      ) {
        return new Response("Not found", { status: 404 });
      }
      let payload;
      try {
        payload = await request.json();
      } catch {
        return Response.json({ ok: false, reason: "invalid_reconciliation_request" }, { status: 400 });
      }
      if (
        typeof payload?.slot !== "string" ||
        !/^\\d{4}-\\d{2}-\\d{2}T03:30:00Z$/.test(payload.slot) ||
        payload.confirmation !== "I_VERIFIED_NO_MATCHING_GITHUB_RUN_AND_NO_B2_MARKER" ||
        typeof payload.operator_reason !== "string" ||
        payload.operator_reason.trim().length < 10 ||
        payload.operator_reason.length > 500 ||
        /[\\u0000-\\u001F\\u007F]/.test(payload.operator_reason)
      ) {
        return Response.json({ ok: false, reason: "invalid_operator_confirmation" }, { status: 400 });
      }
      const now = Date.now();
      const slotDate = new Date(payload.slot);
      if (
        !Number.isFinite(slotDate.getTime()) ||
        slotDate.toISOString().replace(".000Z", "Z") !== payload.slot ||
        slotDate.getTime() + FALLBACK_GRACE_MS > now ||
        now - slotDate.getTime() > MAX_BACKUP_SLOT_CATCHUP_DAYS * 24 * 60 * 60 * 1000 + FALLBACK_GRACE_MS
      ) {
        return Response.json({ ok: false, reason: "slot_outside_manual_reconciliation_window" }, { status: 409 });
      }
      const namespace = env?.BACKUP_DISPATCH_LOCK;
      if (!namespace || typeof namespace.idFromName !== "function" || typeof namespace.get !== "function") {
        return Response.json({ ok: false, reason: "durable_binding_unavailable" }, { status: 503 });
      }
      const slotId = slotDate.toISOString();
      let dispatch;
      try {
        dispatch = await readDispatchStatus(namespace, slotId);
      } catch {
        return Response.json({ ok: false, reason: "dispatch_status_unavailable" }, { status: 503 });
      }
      if (!dispatch || dispatch.status !== "pending") {
        return Response.json({ ok: false, reason: "claim_is_not_pending" }, { status: 409 });
      }
      const claimAge = now - dispatch.claimed_at;
      if (claimAge < MIN_PENDING_CLAIM_RECONCILIATION_AGE_MS) {
        return Response.json({ ok: false, reason: "pending_claim_too_recent" }, { status: 409 });
      }
      const activeCoordinator = namespace.get(namespace.idFromName("active-backup-slot"));
      const activeResponse = await activeCoordinator.fetch(new Request("https://backup-dispatch-lock/active", { method: "GET" }));
      if (!activeResponse.ok) {
        return Response.json({ ok: false, reason: "active_slot_status_unavailable" }, { status: 503 });
      }
      const activeState = await activeResponse.json();
      if (activeState?.active_slot !== slotId || activeState?.last_completed_slot === slotId) {
        return Response.json({ ok: false, reason: "slot_is_not_the_active_pending_slot" }, { status: 409 });
      }
      const lock = namespace.get(namespace.idFromName(slotId));
      const released = await lock.fetch(new Request("https://backup-dispatch-lock/release", { method: "POST" }));
      if (released.status !== 204) {
        return Response.json({ ok: false, reason: "pending_claim_release_rejected" }, { status: 409 });
      }
      const deactivated = await activeCoordinator.fetch(new Request("https://backup-dispatch-lock/deactivate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ slot: slotId }),
      }));
      if (deactivated.status !== 204) {
        return Response.json({ ok: false, reason: "active_slot_deactivation_failed", claim_released: true }, { status: 503 });
      }
      console.warn(JSON.stringify({
        event: "backup_dispatch_claim_manually_released",
        slot: payload.slot,
        claim_age_ms: claimAge,
        operator_reason_length: payload.operator_reason.trim().length,
      }));
      return Response.json({ ok: true, released: true, slot: payload.slot, claim_age_ms: claimAge });
    }
    const productionProbePaths = [
      "/__production/github-auth",
      "/__production/github-repo-access",
      "/__production/github-actions-write-probe",
      "/__production/backup-slot-status",
    ];
    if (productionProbePaths.includes(pathname)) {
      const expectedKey = env?.PRODUCTION_PROBE_KEY;
      const suppliedKey = request.headers.get("x-production-probe-key");
      if (
        request.method !== "POST" ||
        env?.GITHUB_DEFAULT_BRANCH !== "main" ||
        env?.GITHUB_BACKUP_WORKFLOW_ID === "0" ||
        typeof expectedKey !== "string" || new TextEncoder().encode(expectedKey).length < 32 ||
        !(await constantTimeSecretMatch(expectedKey, suppliedKey))
      ) {
        return new Response("Not found", { status: 404 });
      }

      if (pathname === "/__production/backup-slot-status") {
        try {
          const payload = await request.json();
          if (
            typeof payload?.slot !== "string" ||
            !/^\d{4}-\d{2}-\d{2}T03:30:00Z$/.test(payload.slot)
          ) {
            return Response.json({ ok: false, reason: "invalid_backup_slot" }, { status: 400 });
          }
          const slotDate = new Date(payload.slot);
          if (
            !Number.isFinite(slotDate.getTime()) ||
            slotDate.toISOString().replace(".000Z", "Z") !== payload.slot ||
            slotDate.getTime() > Date.now()
          ) {
            return Response.json({ ok: false, reason: "invalid_backup_slot" }, { status: 400 });
          }
          const namespace = env?.BACKUP_DISPATCH_LOCK;
          if (!namespace || typeof namespace.idFromName !== "function" || typeof namespace.get !== "function") {
            return Response.json({ ok: false, reason: "durable_binding_unavailable" }, { status: 503 });
          }
          const slotId = slotDate.toISOString();
          const dispatch = await readDispatchStatus(namespace, slotId);
          const activeCoordinator = namespace.get(namespace.idFromName("active-backup-slot"));
          const activeResponse = await activeCoordinator.fetch(new Request("https://backup-dispatch-lock/active", { method: "GET" }));
          if (!activeResponse.ok) {
            return Response.json({ ok: false, reason: "active_slot_status_unavailable" }, { status: 503 });
          }
          const activeState = await activeResponse.json();
          if (
            !activeState ||
            !(activeState.active_slot === null || typeof activeState.active_slot === "string") ||
            !(activeState.last_completed_slot === null || typeof activeState.last_completed_slot === "string")
          ) {
            return Response.json({ ok: false, reason: "active_slot_status_invalid" }, { status: 503 });
          }
          return Response.json({
            ok: true,
            slot: payload.slot,
            dispatch,
            active_slot: activeState.active_slot,
            last_completed_slot: activeState.last_completed_slot,
          });
        } catch {
          return Response.json({ ok: false, reason: "backup_slot_status_unavailable" }, { status: 503 });
        }
      }

      const token = env?.GITHUB_TOKEN;
      if (typeof token !== "string" || token.trim() === "") {
        return Response.json({
          ok: false,
          ...(pathname.endsWith("/github-auth") ? { authenticated: false } : { repository_access: false }),
          reason: "github_token_missing",
        }, { status: 503 });
      }

      const identityProbe = pathname === "/__production/github-auth";
      const actionsWriteProbe = pathname === "/__production/github-actions-write-probe";
      let endpoint;
      try {
        if (actionsWriteProbe) {
          endpoint = "actions_dispatch";
          const owner = requiredEnv(env, "GITHUB_OWNER");
          const repo = requiredEnv(env, "GITHUB_REPO");
          const workflow = "production-write-permission-probe.yml";
          const response = await fetch("https://api.github.com/repos/" + encodeURIComponent(owner) + "/" + encodeURIComponent(repo) + "/actions/workflows/" + workflow + "/dispatches", {
            method: "POST",
            headers: {
              Accept: "application/vnd.github+json",
              Authorization: "Bearer " + token.trim(),
              "Content-Type": "application/json",
              "User-Agent": "Binance-Square-Backup-Scheduler",
              "X-GitHub-Api-Version": API_VERSION,
            },
            body: JSON.stringify({ ref: "main" }),
          });
          if (!response.ok) {
            let upstreamMessage = "";
            try { upstreamMessage = String((await response.clone().json())?.message || ""); } catch {}
            const diagnostics = githubFailureDiagnostics(response, upstreamMessage);
            const reason = /resource not accessible by personal access token/i.test(upstreamMessage)
              ? "github_token_lacks_actions_write_permission"
              : diagnostics.reason || (response.status === 401 ? "github_token_invalid_or_expired"
                : response.status === 403 ? "github_actions_dispatch_forbidden"
                : response.status === 404 ? "github_probe_workflow_not_found_or_not_accessible"
                : "github_api_unavailable");
            return Response.json({ ok: false, dispatch_accepted: false, reason, upstream_status: response.status, ...diagnostics }, { status: 502 });
          }
          return Response.json({ ok: true, dispatch_accepted: true, workflow });
        }

        if (identityProbe) {
          endpoint = "identity";
          const response = await fetch("https://api.github.com/user", {
            method: "GET",
            headers: {
              Accept: "application/vnd.github+json",
              Authorization: "Bearer " + token.trim(),
              "User-Agent": "Binance-Square-Backup-Scheduler",
              "X-GitHub-Api-Version": API_VERSION,
            },
          });
          if (!response.ok) {
            let upstreamMessage = "";
            try { upstreamMessage = String((await response.clone().json())?.message || ""); } catch {}
            const diagnostics = githubFailureDiagnostics(response, upstreamMessage);
            return Response.json({
              ok: false,
              authenticated: false,
              reason: diagnostics.reason || (response.status === 401 || response.status === 403 ? "github_auth_rejected" : "github_api_unavailable"),
              upstream_status: response.status,
              ...diagnostics,
            }, { status: 502 });
          }
          return Response.json({ ok: true, authenticated: true });
        }

        endpoint = "repository";
        const owner = requiredEnv(env, "GITHUB_OWNER");
        const repo = requiredEnv(env, "GITHUB_REPO");
        const response = await fetch("https://api.github.com/repos/" + encodeURIComponent(owner) + "/" + encodeURIComponent(repo), {
          method: "GET",
          headers: {
            Accept: "application/vnd.github+json",
            Authorization: "Bearer " + token.trim(),
            "User-Agent": "Binance-Square-Backup-Scheduler",
            "X-GitHub-Api-Version": API_VERSION,
          },
        });
        if (!response.ok) {
          let upstreamMessage = "";
          try { upstreamMessage = String((await response.clone().json())?.message || ""); } catch {}
          const diagnostics = githubFailureDiagnostics(response, upstreamMessage);
          const reason = /resource not accessible by personal access token/i.test(upstreamMessage)
            ? "github_token_lacks_repository_permission"
            : diagnostics.reason || (response.status === 401 ? "github_token_invalid_or_expired"
              : response.status === 403 ? "github_access_forbidden_check_token_policy_or_sso"
              : response.status === 404 ? "github_repository_not_accessible" : "github_api_unavailable");
          return Response.json({ ok: false, repository_access: false, reason, upstream_status: response.status, ...diagnostics }, { status: 502 });
        }
        return Response.json({ ok: true, repository_access: true });
      } catch (error) {
        return githubFetchFailure(endpoint || "identity", error);
      }
    }

    if (
      !["/__staging/lock-contention", "/__staging/github-auth", "/__staging/github-repo-access"].includes(pathname) ||
      request.method !== "POST" ||
      env?.GITHUB_DEFAULT_BRANCH !== "staging" ||
      env?.GITHUB_BACKUP_WORKFLOW_ID !== "0" ||
      typeof expectedKey !== "string" || new TextEncoder().encode(expectedKey).length < 32 ||
      !(await constantTimeSecretMatch(expectedKey, suppliedKey))
    ) {
      return new Response("Not found", { status: 404 });
    }

    if (pathname === "/__staging/github-repo-access") {
      const token = env?.GITHUB_TOKEN;
      if (typeof token !== "string" || token.trim() === "") {
        return Response.json({ ok: false, repository_access: false, reason: "github_token_missing" }, { status: 503 });
      }
      try {
        const response = await fetch("https://api.github.com/repos/shehrozali6465372-ctrl/Binance-bot", {
          method: "GET",
          headers: { Accept: "application/vnd.github+json", Authorization: "Bearer " + token.trim(), "User-Agent": "Binance-Square-Backup-Scheduler", "X-GitHub-Api-Version": API_VERSION },
        });
        if (!response.ok) {
          let upstreamMessage = "";
          try { upstreamMessage = String((await response.clone().json())?.message || ""); } catch {}
          const diagnostics = githubFailureDiagnostics(response, upstreamMessage);
          const reason = /resource not accessible by personal access token/i.test(upstreamMessage)
            ? "github_token_lacks_repository_permission"
            : diagnostics.reason || (response.status === 401 ? "github_token_invalid_or_expired"
              : response.status === 403 ? "github_access_forbidden_check_token_policy_or_sso"
              : response.status === 404 ? "github_repository_not_accessible" : "github_api_unavailable");
          return Response.json({ ok: false, repository_access: false, reason, upstream_status: response.status, ...diagnostics }, { status: 502 });
        }
        return Response.json({ ok: true, repository_access: true });
      } catch (error) {
        return githubFetchFailure("repository", error);
      }
    }

    if (pathname === "/__staging/github-auth") {
      const token = env?.GITHUB_TOKEN;
      if (typeof token !== "string" || token.trim() === "") {
        return Response.json({ ok: false, authenticated: false, reason: "github_token_missing" }, { status: 503 });
      }
      try {
        const response = await fetch("https://api.github.com/user", {
          method: "GET",
          headers: {
            Accept: "application/vnd.github+json",
            Authorization: "Bearer " + token.trim(),
            "User-Agent": "Binance-Square-Backup-Scheduler",
            "X-GitHub-Api-Version": API_VERSION,
          },
        });
        if (!response.ok) {
          let upstreamMessage = "";
          try { upstreamMessage = String((await response.clone().json())?.message || ""); } catch {}
          const diagnostics = githubFailureDiagnostics(response, upstreamMessage);
          return Response.json({
            ok: false, authenticated: false,
            reason: diagnostics.reason || (response.status === 401 || response.status === 403 ? "github_auth_rejected" : "github_api_unavailable"),
            upstream_status: response.status, ...diagnostics,
          }, { status: 502 });
        }
        return Response.json({ ok: true, authenticated: true });
      } catch (error) {
        return githubFetchFailure("identity", error);
      }
    }

    const namespace = env.BACKUP_DISPATCH_LOCK;
    if (!namespace || typeof namespace.idFromName !== "function" || typeof namespace.get !== "function") {
      return new Response("Staging probe unavailable", { status: 503 });
    }

    const probeId = namespace.idFromName("staging-contention-probe-" + crypto.randomUUID());
    const lock = namespace.get(probeId);
    const claims = await Promise.all([
      lock.fetch(new Request("https://backup-dispatch-lock/claim", { method: "POST" })),
      lock.fetch(new Request("https://backup-dispatch-lock/claim", { method: "POST" })),
    ]);
    const claimStatuses = claims.map((response) => response.status);
    const winnerCount = claimStatuses.filter((status) => status === 204).length;
    let released = winnerCount === 0;
    if (winnerCount === 1) {
      const release = await lock.fetch(new Request("https://backup-dispatch-lock/release", { method: "POST" }));
      released = release.status === 204;
    }
    const lockOk = winnerCount === 1 && claimStatuses.filter((status) => status === 409).length === 1 && released;
    const now = Date.now();
    const blockedUntil = now + 30_000;
    const rateCoordinator = namespace.get(namespace.idFromName("staging-rate-limit-probe-" + crypto.randomUUID()));
    const saved = await rateCoordinator.fetch(new Request("https://backup-dispatch-lock/rate-limit", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ blocked_until: blockedUntil }),
    }));
    const active = saved.status === 204
      ? await rateCoordinator.fetch(new Request("https://backup-dispatch-lock/rate-limit?now=" + now))
      : null;
    let activeState;
    try { activeState = active?.ok ? await active.json() : null; } catch {}
    const expired = activeState?.blocked_until === blockedUntil
      ? await rateCoordinator.fetch(new Request("https://backup-dispatch-lock/rate-limit?now=" + blockedUntil))
      : null;
    let expiredState;
    try { expiredState = expired?.ok ? await expired.json() : null; } catch {}
    const rateLimitOk = saved.status === 204 && activeState?.blocked_until === blockedUntil && expiredState?.blocked_until === 0;
    const ok = lockOk && rateLimitOk;
    return Response.json({
      ok, claim_statuses: claimStatuses, released,
      rate_limit_persisted: saved.status === 204,
      rate_limit_active_cooldown: activeState?.blocked_until === blockedUntil,
      rate_limit_expiry_cleared: expiredState?.blocked_until === 0,
    }, { status: ok ? 200 : 503 });
  },
};

import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import worker, { BackupDispatchLock, runBackupFallback } from "../src/index.js";

const scheduledTime = Date.parse("2026-12-08T22:00:00.000Z");
const env = {
  GITHUB_TOKEN: "test-token",
  GITHUB_OWNER: "owner",
  GITHUB_REPO: "repo",
  GITHUB_BACKUP_WORKFLOW_ID: "441503108",
  GITHUB_HOURLY_BACKUP_WORKFLOW_ID: "0",
  GITHUB_DEFAULT_BRANCH: "main",
  BACKUP_DISPATCH_LOCK: {
    idFromName: (name) => name,
    get: (id) => ({
      fetch: async (request) => {
        const path = new URL(request.url).pathname;
        if (id === "github-api-rate-limit" && path === "/rate-limit" && request.method === "GET") return Response.json({ blocked_until: 0 });
        if (id === "active-backup-slot" && path === "/active") return Response.json({ active_slot: null, last_completed_slot: "2026-12-07T03:30:00.000Z" });
        if (id === "active-backup-slot" && path === "/activate") return Response.json({ active_slot: (await request.json()).slot, completed: false });
        if (path === "/status") return Response.json({ dispatch: null });
        return new Response(null, { status: 204 });
      },
    }),
  },
};

function durableNamespace(initialActiveSlot = null, initialLastCompletedSlot = null, initialDispatchStates = {}) {
  const objects = new Map();
  return {
    idFromName: (name) => name,
    get: (id) => {
      if (!objects.has(id)) {
        const values = new Map();
        if (id === "active-backup-slot" && initialActiveSlot) values.set("active_slot", initialActiveSlot);
        if (id === "active-backup-slot" && initialLastCompletedSlot) values.set("last_completed_slot", initialLastCompletedSlot);
        if (initialDispatchStates[id]) values.set("dispatch", initialDispatchStates[id]);
        const state = { storage: {
          get: async (key) => values.get(key),
          put: async (key, value) => values.set(key, value),
          transaction: async (callback) => callback({
            get: async (key) => values.get(key),
            put: async (key, value) => values.set(key, value),
            delete: async (key) => values.delete(key),
          }),
        } };
        objects.set(id, new BackupDispatchLock(state));
      }
      return objects.get(id);
    },
  };
}

let syntheticRunId = 10000;

function jsonResponse(payload, status = 200, headers = {}) {
  const body = { ...payload };
  if (Array.isArray(body.workflow_runs)) {
    body.workflow_runs = body.workflow_runs.map((run) => ({ id: ++syntheticRunId, ...run }));
  }
  if (!Object.hasOwn(body, "total_count") && Array.isArray(body.workflow_runs)) {
    body.total_count = body.workflow_runs.length;
  }
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json", ...headers },
  });
}

test("production Wrangler config monitors the daily and hourly backup workflows", () => {
  const config = readFileSync(new URL("../wrangler.toml", import.meta.url), "utf8");
  assert.match(config, /GITHUB_BACKUP_WORKFLOW_ID = "441503108"/);
  assert.match(config, /GITHUB_HOURLY_BACKUP_WORKFLOW_ID = "457310778"/);
  assert.match(config, /GITHUB_DEFAULT_BRANCH = "main"/);
});

test("staging Wrangler config is isolated and cannot schedule production dispatch", () => {
  const config = readFileSync(new URL("../wrangler.staging.toml", import.meta.url), "utf8");
  assert.match(config, /name = "binance-backup-fallback-scheduler-staging"/);
  assert.match(config, /account_id = "81d020cda41d9d2ac3b1af88fbe286f4"/);
  assert.match(config, /GITHUB_BACKUP_WORKFLOW_ID = "0"/);
  assert.match(config, /GITHUB_HOURLY_BACKUP_WORKFLOW_ID = "0"/);
  assert.match(config, /GITHUB_DEFAULT_BRANCH = "staging"/);
  assert.match(config, /name = "BACKUP_DISPATCH_LOCK"/);
  assert.match(config, /new_sqlite_classes = \["BackupDispatchLock"\]/);
  assert.doesNotMatch(config, /^\s*\[triggers\]/m);
  assert.doesNotMatch(config, /^\s*crons\s*=/m);
});

test("durable dispatch lock atomically rejects duplicate claims and records observed runs", async () => {
  const values = new Map();
  const state = {
    storage: {
      get: async (key) => values.get(key),
      put: async (key, value) => values.set(key, value),
      transaction: async (callback) => callback({
        get: async (key) => values.get(key),
        put: async (key, value) => values.set(key, value),
        delete: async (key) => values.delete(key),
      }),
    },
  };
  const lock = new BackupDispatchLock(state);
  assert.equal((await lock.fetch(new Request("https://lock/claim", { method: "POST" }))).status, 204);
  assert.equal((await lock.fetch(new Request("https://lock/claim", { method: "POST" }))).status, 409);
  assert.equal((await lock.fetch(new Request("https://lock/complete", { method: "POST" }))).status, 204);
  assert.equal(values.get("dispatch").status, "observed");
  assert.equal((await lock.fetch(new Request("https://lock/claim", { method: "POST" }))).status, 409);

  const activated = await lock.fetch(new Request("https://lock/activate", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ slot: "2026-12-08T03:30:00.000Z" }),
  }));
  assert.deepEqual(await activated.json(), { active_slot: "2026-12-08T03:30:00.000Z", completed: false });
  const completed = await lock.fetch(new Request("https://lock/complete-active", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ slot: "2026-12-08T03:30:00.000Z" }),
  }));
  assert.equal(completed.status, 204);
  const stateAfterCompletion = await lock.fetch(new Request("https://lock/active", { method: "GET" }));
  assert.deepEqual(await stateAfterCompletion.json(), {
    active_slot: null, last_completed_slot: "2026-12-08T03:30:00.000Z",
  });
  const duplicateActivation = await lock.fetch(new Request("https://lock/activate", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ slot: "2026-12-08T03:30:00.000Z" }),
  }));
  assert.deepEqual(await duplicateActivation.json(), { active_slot: null, completed: true });
});

test("dispatches fallback only when the scheduled backup is absent after grace", async () => {
  const calls = [];
  const fetchImpl = async (url, init = {}) => {
    calls.push({ url: String(url), init });
    if (init.method === "POST") return new Response(null, { status: 204 });
    return jsonResponse({ workflow_runs: [] });
  };

  const result = await runBackupFallback({
    env,
    scheduledTime,
    now: Date.parse("2026-12-08T22:00:00.000Z"),
    fetchImpl,
  });

  assert.equal(result.action, "dispatched");
  assert.equal(calls.length, 2);
  assert.match(calls[0].url, /actions\/workflows\/441503108\/runs\?branch=main/);
  assert.equal(calls[0].init.headers.Authorization, "Bearer test-token", "workflow history reads must use the configured Actions read token");
  assert.equal(calls[0].init.headers["User-Agent"], "Binance-Square-Backup-Scheduler");
  assert.match(calls[1].url, /actions\/workflows\/441503108\/dispatches$/);
  assert.deepEqual(JSON.parse(calls[1].init.body), { ref: "main", inputs: { recovery_run: true, recovery_slot_utc: "2026-12-08T03:30:00Z" } });
  assert.equal(calls[1].init.headers.Authorization, "Bearer test-token");
  assert.equal(calls[1].init.headers["User-Agent"], "Binance-Square-Backup-Scheduler");
});

test("enforces a hard per-invocation GitHub API request budget and never dispatches after exhaustion", async () => {
  let githubCalls = 0;
  let dispatchCalls = 0;
  const runs = Array.from({ length: 21 }, () => ({
    head_branch: "main", event: "schedule", created_at: "2026-12-08T04:00:00.000Z",
    status: "completed", conclusion: "success",
  }));
  const fetchImpl = async (url, init = {}) => {
    githubCalls += 1;
    if (init.method === "POST") { dispatchCalls += 1; return new Response(null, { status: 204 }); }
    if (String(url).includes("/jobs?")) return jsonResponse({ jobs: [] });
    return jsonResponse({ workflow_runs: runs });
  };
  await assert.rejects(
    runBackupFallback({ env, scheduledTime, now: Date.parse("2026-12-08T22:00:00.000Z"), fetchImpl }),
    /GitHub API request budget exceeded/,
  );
  assert.equal(githubCalls, 20);
  assert.equal(dispatchCalls, 0);
});

test("stops making GitHub API calls immediately when provider remaining quota reaches zero", async () => {
  let githubCalls = 0;
  const fetchImpl = async () => {
    githubCalls += 1;
    return jsonResponse({ workflow_runs: [{
      head_branch: "main", event: "schedule", created_at: "2026-12-08T04:00:00.000Z",
      status: "completed", conclusion: "success",
    }] }, 200, { "x-ratelimit-remaining": "0", "x-ratelimit-reset": "1798183040" });
  };
  await assert.rejects(
    runBackupFallback({ env, scheduledTime, now: Date.parse("2026-12-08T22:00:00.000Z"), fetchImpl }),
    /GitHub API rate limit exhausted/,
  );
  assert.equal(githubCalls, 1);
});

test("fallback dispatch includes the explicit recovery slot contract required by the daily backup workflow", async () => {
  let dispatchPayload;
  const fetchImpl = async (_url, init = {}) => {
    if (init.method === "POST") {
      dispatchPayload = JSON.parse(init.body);
      return new Response(null, { status: 204 });
    }
    return jsonResponse({ workflow_runs: [] });
  };
  const result = await runBackupFallback({ env, scheduledTime, now: Date.parse("2026-12-08T22:00:00.000Z"), fetchImpl });
  assert.equal(result.action, "dispatched");
  assert.deepEqual(dispatchPayload, { ref: "main", inputs: { recovery_run: true, recovery_slot_utc: "2026-12-08T03:30:00Z" } });
});

test("does not dispatch the same slot twice while an accepted dispatch is not yet visible", async () => {
  let claimed = false;
  let dispatches = 0;
  const lock = {
    idFromName: (name) => name,
    get: (id) => ({
      fetch: async (request) => {
        const path = new URL(typeof request === "string" ? request : request.url).pathname;
        if (id === "github-api-rate-limit" && path === "/rate-limit") return Response.json({ blocked_until: 0 });
        if (path === "/active") return Response.json({ active_slot: null, last_completed_slot: "2026-12-07T03:30:00.000Z" });
        if (path === "/activate") return Response.json({ active_slot: (await request.json()).slot, completed: false });
        if (path === "/status") return Response.json({ dispatch: { status: "pending", claimed_at: 1798900000000 } });
        if (path === "/claim") {
          if (claimed) return new Response(null, { status: 409 });
          claimed = true;
          return new Response(null, { status: 200 });
        }
        return new Response(null, { status: 200 });
      },
    }),
  };
  const guardedEnv = { ...env, BACKUP_DISPATCH_LOCK: lock };
  const fetchImpl = async (_url, init = {}) => {
    if (init.method === "POST") {
      dispatches += 1;
      return new Response(null, { status: 204 });
    }
    return jsonResponse({ workflow_runs: [] });
  };
  const first = await runBackupFallback({ env: guardedEnv, scheduledTime, now: Date.parse("2026-12-08T22:00:00.000Z"), fetchImpl });
  const second = await runBackupFallback({ env: guardedEnv, scheduledTime, now: Date.parse("2026-12-08T22:15:00.000Z"), fetchImpl });
  assert.equal(first.action, "dispatched");
  assert.equal(second.action, "dispatch_pending");
  assert.deepEqual(second.dispatch_status, { status: "pending", timestamp: 1798900000000 });
  assert.equal(dispatches, 1);
});

test("keeps checking the previous UTC backup slot after midnight until it is observed or dispatched", async () => {
  const calls = [];
  const fetchImpl = async (url, init = {}) => {
    calls.push({ url: String(url), init });
    if (init.method === "POST") return new Response(null, { status: 204 });
    return jsonResponse({ workflow_runs: [] });
  };
  const result = await runBackupFallback({
    env,
    scheduledTime: Date.parse("2026-12-09T00:15:00.000Z"),
    now: Date.parse("2026-12-09T00:15:00.000Z"),
    fetchImpl,
  });
  assert.equal(result.action, "dispatched");
  assert.equal(result.expected_backup_at, "2026-12-08T03:30:00.000Z");
  assert.match(calls[0].url, /created=2026-12-08T03%3A30%3A00\.000Z/);
  assert.match(calls[1].url, /actions\/workflows\/441503108\/dispatches$/);
});

test("retains an overdue backup slot across midnight when GitHub history is temporarily unavailable", async () => {
  const active = new Map([["last_completed_slot", "2026-12-07T03:30:00.000Z"]]);
  const dispatches = [];
  const activeState = {
    storage: {
      get: async (key) => active.get(key),
      put: async (key, value) => active.set(key, value),
      transaction: async (callback) => callback({
        get: async (key) => active.get(key),
        put: async (key, value) => active.set(key, value),
        delete: async (key) => active.delete(key),
      }),
    },
  };
  const activeObject = new BackupDispatchLock(activeState);
  const lockBySlot = new Map();
  const durable = {
    idFromName: (name) => name,
    get: (id) => id === "active-backup-slot" ? activeObject : id === "github-api-rate-limit" ? {
      fetch: async () => Response.json({ blocked_until: 0 }),
    } : {
      fetch: async (request) => {
        const path = new URL(request.url).pathname;
        if (path === "/status") return Response.json({ dispatch: null });
        if (path === "/claim") {
          if (lockBySlot.has(id)) return new Response(null, { status: 409 });
          lockBySlot.set(id, "pending");
          return new Response(null, { status: 204 });
        }
        return new Response(null, { status: 204 });
      },
    },
  };
  const guardedEnv = { ...env, BACKUP_DISPATCH_LOCK: durable };
  await assert.rejects(runBackupFallback({
    env: guardedEnv,
    scheduledTime: Date.parse("2026-12-09T00:15:00.000Z"),
    now: Date.parse("2026-12-09T00:15:00.000Z"),
    fetchImpl: async () => { throw new Error("temporary GitHub API outage"); },
  }), /temporary GitHub API outage/);
  assert.equal(active.get("active_slot"), "2026-12-08T03:30:00.000Z");

  const result = await runBackupFallback({
    env: guardedEnv,
    scheduledTime: Date.parse("2026-12-09T04:00:00.000Z"),
    now: Date.parse("2026-12-09T04:00:00.000Z"),
    fetchImpl: async (url, init = {}) => {
      if (init.method === "POST") { dispatches.push(String(url)); return new Response(null, { status: 204 }); }
      return jsonResponse({ workflow_runs: [] });
    },
  });
  assert.equal(result.action, "dispatched");
  assert.equal(result.expected_backup_at, "2026-12-08T03:30:00.000Z");
  assert.equal(dispatches.length, 1);
});

test("does not dispatch before the 18-hour delayed-schedule grace period expires", async () => {
  let calls = 0;
  const result = await runBackupFallback({
    env,
    scheduledTime,
    now: Date.parse("2026-12-08T21:29:59.000Z"),
    fetchImpl: async () => { calls += 1; return jsonResponse({ workflow_runs: [] }); },
  });

  assert.equal(result.action, "not_due");
  assert.equal(calls, 0);
});


test("does not dispatch during the observed delayed primary-workflow window", async () => {
  let calls = 0;
  const result = await runBackupFallback({
    env,
    scheduledTime,
    now: Date.parse("2026-12-08T15:30:00.000Z"),
    fetchImpl: async () => { calls += 1; return jsonResponse({ workflow_runs: [] }); },
  });

  assert.equal(result.action, "not_due");
  assert.equal(calls, 0);
});

test("does not dispatch when the scheduled workflow already started", async () => {
  let dispatches = 0;
  const result = await runBackupFallback({
    env,
    scheduledTime,
    now: Date.parse("2026-12-08T22:00:00.000Z"),
    fetchImpl: async (_url, init = {}) => {
      if (init.method === "POST") dispatches += 1;
      return jsonResponse({
        workflow_runs: [{
          event: "schedule",
          head_branch: "main",
          created_at: "2026-12-08T03:30:10Z",
          status: "in_progress",
          conclusion: null,
        }],
      });
    },
  });

  assert.equal(result.action, "run_pending");
  assert.equal(dispatches, 0);
});

test("does not dispatch a second export after the scheduled workflow failed", async () => {
  let dispatches = 0;
  const result = await runBackupFallback({
    env,
    scheduledTime,
    now: Date.parse("2026-12-08T22:00:00.000Z"),
    fetchImpl: async (_url, init = {}) => {
      if (init.method === "POST") {
        dispatches += 1;
        return new Response(null, { status: 204 });
      }
      return jsonResponse({
        workflow_runs: [{
          event: "schedule",
          head_branch: "main",
          created_at: "2026-12-08T03:31:00Z",
          status: "completed",
          conclusion: "failure",
        }],
      });
    },
  });

  assert.equal(result.action, "run_observed");
  assert.equal(dispatches, 0);
});

test("does not dispatch a second export after a scheduled workflow is cancelled", async () => {
  let dispatches = 0;
  const result = await runBackupFallback({
    env,
    scheduledTime,
    now: Date.parse("2026-12-08T22:00:00.000Z"),
    fetchImpl: async (_url, init = {}) => {
      if (init.method === "POST") dispatches += 1;
      return jsonResponse({
        workflow_runs: [{
          event: "schedule",
          head_branch: "main",
          created_at: "2026-12-08T03:31:00Z",
          status: "completed",
          conclusion: "cancelled",
        }],
      });
    },
  });

  assert.equal(result.action, "run_observed");
  assert.equal(dispatches, 0);
});

test("counts a completed run only after its encrypted backup job is verified", async () => {
  let jobChecks = 0;
  let jobReadAuthorization;
  let jobReadUserAgent;
  let dispatches = 0;
  const result = await runBackupFallback({
    env,
    scheduledTime,
    now: Date.parse("2026-12-08T22:00:00.000Z"),
    fetchImpl: async (url, init = {}) => {
      if (init.method === "POST") {
        dispatches += 1;
        return new Response(null, { status: 204 });
      }
      if (String(url).includes("/actions/runs/7001/jobs")) {
        jobChecks += 1;
        jobReadAuthorization = init.headers?.Authorization;
        jobReadUserAgent = init.headers?.["User-Agent"];
        return jsonResponse({ jobs: [{ name: "Read-only encrypted off-site backup", conclusion: "success" }] });
      }
      return jsonResponse({ workflow_runs: [{
        id: 7001,
        event: "schedule",
        head_branch: "main",
        created_at: "2026-12-08T03:31:00Z",
        status: "completed",
        conclusion: "success",
      }] });
    },
  });
  assert.equal(result.action, "already_started");
  assert.equal(jobChecks, 1);
  assert.equal(jobReadAuthorization, "Bearer test-token", "backup-job reads must use the configured Actions read token");
  assert.equal(jobReadUserAgent, "Binance-Square-Backup-Scheduler");
  assert.equal(dispatches, 0);
});

test("does not dispatch a second export when the completed workflow skipped its backup job", async () => {
  let dispatches = 0;
  const result = await runBackupFallback({
    env,
    scheduledTime,
    now: Date.parse("2026-12-08T22:00:00.000Z"),
    fetchImpl: async (url, init = {}) => {
      if (init.method === "POST") {
        dispatches += 1;
        return new Response(null, { status: 204 });
      }
      if (String(url).includes("/actions/runs/7002/jobs")) {
        return jsonResponse({ jobs: [{ name: "Read-only encrypted off-site backup", conclusion: "skipped" }] });
      }
      return jsonResponse({ workflow_runs: [{
        id: 7002,
        event: "schedule",
        head_branch: "main",
        created_at: "2026-12-08T03:31:00Z",
        status: "completed",
        conclusion: "success",
      }] });
    },
  });
  assert.equal(result.action, "run_observed");
  assert.equal(dispatches, 0);
});

test("ignores runs from another branch and older runs before dispatching", async () => {
  let dispatches = 0;
  const result = await runBackupFallback({
    env,
    scheduledTime,
    now: Date.parse("2026-12-08T22:00:00.000Z"),
    fetchImpl: async (_url, init = {}) => {
      if (init.method === "POST") {
        dispatches += 1;
        return new Response(null, { status: 204 });
      }
      return jsonResponse({
        workflow_runs: [
          { head_branch: "feature", created_at: "2026-12-08T03:35:00Z" },
          { head_branch: "main", created_at: "2026-12-07T03:30:00Z" },
        ],
      });
    },
  });

  assert.equal(result.action, "dispatched");
  assert.equal(dispatches, 1);
});

test("fails closed when GitHub run history cannot be verified", async () => {
  let dispatches = 0;
  await assert.rejects(
    runBackupFallback({
      env,
      scheduledTime,
      now: Date.parse("2026-12-08T22:00:00.000Z"),
      fetchImpl: async (_url, init = {}) => {
        if (init.method === "POST") dispatches += 1;
        return jsonResponse({ message: "forbidden" }, 403);
      },
    }),
    /GitHub API request failed with status 403/,
  );
  assert.equal(dispatches, 0);
});

test("captures sanitized GitHub diagnostics when public workflow history is forbidden", async () => {
  let dispatches = 0;
  await assert.rejects(
    runBackupFallback({
      env,
      scheduledTime,
      now: Date.parse("2026-12-08T22:00:00.000Z"),
      fetchImpl: async (_url, init = {}) => {
        if (init.method === "POST") dispatches += 1;
        return new Response(JSON.stringify({ message: "API rate limit exceeded for shared egress" }), {
          status: 403,
          headers: {
            "content-type": "application/json",
            "x-ratelimit-remaining": "0",
            "x-ratelimit-reset": "1798183040",
            "x-github-request-id": "ABC123:DEF456:123456:ABCDEF:12345678",
          },
        });
      },
    }),
    (error) => {
      assert.equal(error.status, 403);
      assert.equal(error.endpoint, "/repos/owner/repo/actions/workflows/441503108/runs");
      assert.equal(error.githubDiagnostics.reason, "github_rate_limited");
      assert.equal(error.githubDiagnostics.rate_limit_remaining, "0");
      assert.equal(error.githubDiagnostics.rate_limit_reset, "1798183040");
      assert.match(error.githubDiagnostics.github_request_id, /^ABC123:/);
      assert.equal(JSON.stringify(error.githubDiagnostics).includes("shared egress"), false);
      return true;
    },
  );
  assert.equal(dispatches, 0);
});

test("classifies GitHub missing User-Agent administrative-rule responses safely", async () => {
  const originalError = console.error;
  const logged = [];
  console.error = (...args) => logged.push(args.join(" "));
  try {
    await assert.rejects(runBackupFallback({
      env,
      scheduledTime,
      now: Date.parse("2026-12-08T22:00:00.000Z"),
      fetchImpl: async () => new Response("Request forbidden by administrative rules. Please make sure you have a User-Agent header. private upstream detail", {
        status: 403,
        headers: { "content-type": "text/html" },
      }),
    }), (error) => {
      assert.equal(error.githubDiagnostics.upstream_message_class, "missing_user_agent");
      assert.equal(error.githubDiagnostics.reason, "github_user_agent_required");
      assert.equal(JSON.stringify(error.githubDiagnostics).includes("private upstream detail"), false);
      return true;
    });
    assert.equal(logged.length, 1);
    assert.equal(logged[0].includes("administrative rules"), false);
    assert.equal(logged[0].includes("private upstream detail"), false);
  } finally {
    console.error = originalError;
  }
});

test("classifies GitHub 403 response messages without logging upstream text", async () => {
  const originalError = console.error;
  const logged = [];
  console.error = (...args) => logged.push(args.join(" "));
  try {
    await assert.rejects(runBackupFallback({
      env,
      scheduledTime,
      now: Date.parse("2026-12-08T22:00:00.000Z"),
      fetchImpl: async () => new Response(JSON.stringify({ message: "Resource not accessible by integration: private repo internal detail" }), {
        status: 403,
        headers: { "content-type": "application/json", "x-github-request-id": "SAFE-REQ-123" },
      }),
    }), (error) => {
      assert.equal(error.githubDiagnostics.reason, "github_resource_not_accessible");
      assert.equal(error.githubDiagnostics.github_request_id, "SAFE-REQ-123");
      assert.equal(JSON.stringify(error.githubDiagnostics).includes("private repo"), false);
      return true;
    });
    assert.equal(logged.length, 1);
    assert.equal(logged[0].includes("Resource not accessible"), false);
    assert.equal(logged[0].includes("private repo"), false);
  } finally {
    console.error = originalError;
  }
});

test("classifies upstream 403 origin and content type without exposing response content", async () => {
  const originalError = console.error;
  const logged = [];
  console.error = (...args) => logged.push(args.join(" "));
  try {
    await assert.rejects(runBackupFallback({
      env,
      scheduledTime,
      now: Date.parse("2026-12-08T22:00:00.000Z"),
      fetchImpl: async () => new Response("<html>Access denied: private edge detail</html>", {
        status: 403,
        headers: { "content-type": "text/html", server: "cloudflare", "cf-ray": "safe-ray-id" },
      }),
    }), (error) => {
      assert.equal(error.githubDiagnostics.reason, "github_forbidden_other");
      assert.equal(error.githubDiagnostics.upstream_content_type, "non_json");
      assert.equal(error.githubDiagnostics.upstream_server_class, "cloudflare_edge");
      assert.equal(error.githubDiagnostics.upstream_message_class, "unclassified");
      return true;
    });
    assert.equal(logged.length, 1);
    assert.equal(logged[0].includes("Access denied"), false);
    assert.equal(logged[0].includes("private edge detail"), false);
    assert.equal(logged[0].includes("safe-ray-id"), false);
  } finally {
    console.error = originalError;
  }
});

test("classifies Cloudflare HTML block pages without logging page content or Ray IDs", async () => {
  const originalError = console.error;
  const logged = [];
  console.error = (...args) => logged.push(args.join(" "));
  try {
    await assert.rejects(runBackupFallback({
      env,
      scheduledTime,
      now: Date.parse("2026-12-08T22:00:00.000Z"),
      fetchImpl: async () => new Response("<html><title>Sorry, you have been blocked</title><p>Cloudflare Ray ID: secret-ray-123</p><p>private edge detail</p></html>", {
        status: 403,
        headers: { "content-type": "text/html", server: "cloudflare", "cf-ray": "secret-ray-123" },
      }),
    }), (error) => {
      assert.equal(error.githubDiagnostics.upstream_server_class, "cloudflare_edge");
      assert.equal(error.githubDiagnostics.upstream_message_class, "cloudflare_block_page");
      assert.equal(error.githubDiagnostics.upstream_edge_ray_present, true);
      return true;
    });
    assert.equal(logged.length, 1);
    assert.equal(logged[0].includes("secret-ray-123"), false);
    assert.equal(logged[0].includes("private edge detail"), false);
    assert.equal(logged[0].includes("Sorry, you have been blocked"), false);
  } finally {
    console.error = originalError;
  }
});

test("classifies Cloudflare challenge header without exposing arbitrary header values", async () => {
  const originalError = console.error;
  const logged = [];
  console.error = (...args) => logged.push(args.join(" "));
  try {
    await assert.rejects(runBackupFallback({
      env,
      scheduledTime,
      now: Date.parse("2026-12-08T22:00:00.000Z"),
      fetchImpl: async () => new Response("<html>opaque challenge body</html>", {
        status: 403,
        headers: { "content-type": "text/html", "cf-mitigated": "challenge", "cf-ray": "private-ray" },
      }),
    }), (error) => {
      assert.equal(error.githubDiagnostics.upstream_message_class, "cloudflare_challenge_page");
      assert.equal(error.githubDiagnostics.upstream_challenge_class, "challenge");
      return true;
    });
    assert.equal(logged.length, 1);
    assert.equal(logged[0].includes("opaque challenge body"), false);
    assert.equal(logged[0].includes("private-ray"), false);
  } finally {
    console.error = originalError;
  }
});

test("records only the final response hostname when an API fetch followed a redirect", async () => {
  const originalError = console.error;
  const logged = [];
  console.error = (...args) => logged.push(args.join(" "));
  try {
    await assert.rejects(runBackupFallback({
      env,
      scheduledTime,
      now: Date.parse("2026-12-08T22:00:00.000Z"),
      fetchImpl: async () => {
        const response = new Response("<html>blocked</html>", {
          status: 403,
          headers: { "content-type": "text/html", server: "cloudflare" },
        });
        Object.defineProperty(response, "url", { value: "https://edge.example/private/path?secret=value" });
        return response;
      },
    }), (error) => {
      assert.equal(error.githubDiagnostics.upstream_response_host, "edge.example");
      return true;
    });
    assert.equal(logged.length, 1);
    assert.equal(logged[0].includes("/private/path"), false);
    assert.equal(logged[0].includes("secret=value"), false);
  } finally {
    console.error = originalError;
  }
});

test("fails closed when GitHub returns malformed run history", async () => {
  let dispatches = 0;
  await assert.rejects(
    runBackupFallback({
      env,
      scheduledTime,
      now: Date.parse("2026-12-08T22:00:00.000Z"),
      fetchImpl: async (_url, init = {}) => {
        if (init.method === "POST") dispatches += 1;
        return jsonResponse({ workflow_runs: "unexpected" });
      },
    }),
    /GitHub workflow run history response is invalid/,
  );
  assert.equal(dispatches, 0);
});

test("durable dispatch lock releases only a pending rejected dispatch claim", async () => {
  const values = new Map();
  const state = { storage: {
    get: async (key) => values.get(key),
    put: async (key, value) => values.set(key, value),
    transaction: async (callback) => callback({
      get: async (key) => values.get(key),
      put: async (key, value) => values.set(key, value),
      delete: async (key) => values.delete(key),
    }),
  } };
  const lock = new BackupDispatchLock(state);
  assert.equal((await lock.fetch(new Request("https://lock/claim", { method: "POST" }))).status, 204);
  assert.equal((await lock.fetch(new Request("https://lock/release", { method: "POST" }))).status, 204);
  assert.equal(values.has("dispatch"), false);
  assert.equal((await lock.fetch(new Request("https://lock/claim", { method: "POST" }))).status, 204);
  assert.equal((await lock.fetch(new Request("https://lock/complete", { method: "POST" }))).status, 204);
  assert.equal((await lock.fetch(new Request("https://lock/release", { method: "POST" }))).status, 409);
  assert.equal(values.get("dispatch").status, "observed");
});

test("releases a durable dispatch claim after definitive 4xx rejection so a later check can retry", async () => {
  const makeState = () => {
    const values = new Map();
    return { values, state: { storage: {
      get: async (key) => values.get(key),
      put: async (key, value) => values.set(key, value),
      transaction: async (callback) => callback({
        get: async (key) => values.get(key),
        put: async (key, value) => values.set(key, value),
        delete: async (key) => values.delete(key),
      }),
    } } };
  };
  const active = makeState();
  const slot = makeState();
  const activeObject = new BackupDispatchLock(active.state);
  const slotObject = new BackupDispatchLock(slot.state);
  const durable = {
    idFromName: (name) => name,
    get: (id) => id === "active-backup-slot" ? activeObject : slotObject,
  };
  const guardedEnv = { ...env, BACKUP_DISPATCH_LOCK: durable };
  let dispatchAttempts = 0;
  const fetchImpl = async (_url, init = {}) => {
    if (init.method === "POST") {
      dispatchAttempts += 1;
      return new Response(null, { status: dispatchAttempts === 1 ? 403 : 204 });
    }
    return jsonResponse({ workflow_runs: [] });
  };

  await assert.rejects(runBackupFallback({
    env: guardedEnv, scheduledTime,
    now: Date.parse("2026-12-08T22:00:00.000Z"), fetchImpl,
  }), /GitHub API request failed with status 403/);
  assert.equal(slot.values.has("dispatch"), false);

  const retried = await runBackupFallback({
    env: guardedEnv, scheduledTime,
    now: Date.parse("2026-12-08T22:15:00.000Z"), fetchImpl,
  });
  assert.equal(retried.action, "dispatched");
  assert.equal(dispatchAttempts, 2);
  assert.equal(slot.values.get("dispatch").status, "accepted");
});

test("keeps a dispatch claim after an uncertain GitHub 5xx response", async () => {
  const values = new Map();
  const state = { storage: {
    get: async (key) => values.get(key),
    put: async (key, value) => values.set(key, value),
    transaction: async (callback) => callback({
      get: async (key) => values.get(key),
      put: async (key, value) => values.set(key, value),
      delete: async (key) => values.delete(key),
    }),
  } };
  const activeState = { storage: {
    get: async (key) => values.get("active:" + key),
    put: async (key, value) => values.set("active:" + key, value),
    transaction: async (callback) => callback({
      get: async (key) => values.get("active:" + key),
      put: async (key, value) => values.set("active:" + key, value),
      delete: async (key) => values.delete("active:" + key),
    }),
  } };
  const activeObject = new BackupDispatchLock(activeState);
  const slotObject = new BackupDispatchLock(state);
  const guardedEnv = { ...env, BACKUP_DISPATCH_LOCK: {
    idFromName: (name) => name,
    get: (id) => id === "active-backup-slot" ? activeObject : slotObject,
  } };
  await assert.rejects(runBackupFallback({
    env: guardedEnv, scheduledTime,
    now: Date.parse("2026-12-08T22:00:00.000Z"),
    fetchImpl: async (_url, init = {}) => init.method === "POST"
      ? new Response(null, { status: 503 })
      : jsonResponse({ workflow_runs: [] }),
  }), /GitHub API request failed with status 503/);
  assert.equal(values.get("dispatch").status, "pending");
});

test("does not report dispatch success when GitHub rejects workflow dispatch", async () => {
  let calls = 0;
  await assert.rejects(
    runBackupFallback({
      env,
      scheduledTime,
      now: Date.parse("2026-12-08T22:00:00.000Z"),
      fetchImpl: async (_url, init = {}) => {
        calls += 1;
        if (init.method === "POST") return jsonResponse({ message: "forbidden" }, 403);
        return jsonResponse({ workflow_runs: [] });
      },
    }),
    /GitHub API request failed with status 403/,
  );
  assert.equal(calls, 2);
});

test("rejects missing scheduler credentials without making network calls", async () => {
  let calls = 0;
  await assert.rejects(
    runBackupFallback({
      env: { ...env, GITHUB_TOKEN: "" },
      scheduledTime,
      now: Date.parse("2026-12-08T22:00:00.000Z"),
      fetchImpl: async () => { calls += 1; return jsonResponse({ workflow_runs: [] }); },
    }),
    /GITHUB_TOKEN is required/,
  );
  assert.equal(calls, 0);
});

test("checks every paginated run-history page before dispatching", async () => {
  let dispatches = 0;
  let historyPages = 0;
  const fetchImpl = async (url, init = {}) => {
    if (init.method === "POST") {
      dispatches += 1;
      return new Response(null, { status: 204 });
    }
    if (String(url).includes("/actions/runs/8001/jobs")) {
      return jsonResponse({ jobs: [{ name: "Read-only encrypted off-site backup", conclusion: "success" }] });
    }
    historyPages += 1;
    if (historyPages === 1) {
      return jsonResponse({ workflow_runs: [] }, 200, {
        link: '<https://api.github.com/repos/owner/repo/actions/workflows/441503108/runs?branch=main&created=2026-12-08T03%3A30%3A00.000Z..2026-12-08T22%3A00%3A00.000Z&per_page=100&page=2>; rel="next"',
      });
    }
    return jsonResponse({ workflow_runs: [{
      id: 8001,
      event: "schedule",
      head_branch: "main",
      created_at: "2026-12-08T03:30:10Z",
      status: "completed",
      conclusion: "success",
    }] });
  };
  const result = await runBackupFallback({ env, scheduledTime, now: Date.parse("2026-12-08T22:00:00.000Z"), fetchImpl });
  assert.equal(result.action, "already_started");
  assert.equal(historyPages, 2);
  assert.equal(dispatches, 0);
});

test("fails closed when pagination points outside the configured GitHub API origin", async () => {
  let dispatches = 0;
  await assert.rejects(runBackupFallback({
    env, scheduledTime, now: Date.parse("2026-12-08T22:00:00.000Z"),
    fetchImpl: async (_url, init = {}) => {
      if (init.method === "POST") { dispatches += 1; return new Response(null, { status: 204 }); }
      return jsonResponse({ workflow_runs: [] }, 200, {
        link: '<https://attacker.invalid/steal-token>; rel="next"',
      });
    },
  }), /pagination URL is outside the configured GitHub workflow-runs endpoint/);
  assert.equal(dispatches, 0);
});


test("rejects an untrusted GitHub API origin before sending the token", async () => {
  let calls = 0;
  await assert.rejects(
    runBackupFallback({
      env: { ...env, GITHUB_API_URL: "https://attacker.invalid" },
      scheduledTime,
      now: Date.parse("2026-12-08T22:00:00.000Z"),
      fetchImpl: async () => { calls += 1; return jsonResponse({ workflow_runs: [] }); },
    }),
    /GITHUB_API_URL must use the official GitHub API origin/,
  );
  assert.equal(calls, 0);
});

test("fails closed when GitHub reports more than 1,000 matching runs", async () => {
  let dispatches = 0;
  await assert.rejects(runBackupFallback({
    env, scheduledTime, now: Date.parse("2026-12-08T22:00:00.000Z"),
    fetchImpl: async (_url, init = {}) => {
      if (init.method === "POST") {
        dispatches += 1;
        return new Response(null, { status: 204 });
      }
      return jsonResponse({ total_count: 1001, workflow_runs: [] });
    },
  }), /GitHub workflow run history exceeds the 1,000-result API limit/);
  assert.equal(dispatches, 0);
});

test("fails closed when GitHub omits pagination despite reporting additional matching runs", async () => {
  let dispatches = 0;
  await assert.rejects(runBackupFallback({
    env,
    scheduledTime,
    now: Date.parse("2026-12-08T22:00:00.000Z"),
    fetchImpl: async (_url, init = {}) => {
      if (init.method === "POST") {
        dispatches += 1;
        return new Response(null, { status: 204 });
      }
      return jsonResponse({ total_count: 101, workflow_runs: Array.from({ length: 100 }, () => ({ head_branch: "other", created_at: "2026-12-08T03:31:00Z" })) });
    },
  }), /GitHub workflow run history pagination is incomplete/);
  assert.equal(dispatches, 0);
});

test("fails closed at the 1,000-result history ceiling even when GitHub omits a next link", async () => {
  let dispatches = 0;
  await assert.rejects(runBackupFallback({
    env,
    scheduledTime,
    now: Date.parse("2026-12-08T22:00:00.000Z"),
    fetchImpl: async (_url, init = {}) => {
      if (init.method === "POST") {
        dispatches += 1;
        return new Response(null, { status: 204 });
      }
      return jsonResponse({
        total_count: 1000,
        workflow_runs: Array.from({ length: 1000 }, () => ({ head_branch: "other", created_at: "2026-12-08T03:31:00Z" })),
      });
    },
  }), /GitHub workflow run history reached the safe pagination cap/);
  assert.equal(dispatches, 0);
});

test("fails closed when paginated run history repeats a run ID and can omit a matching run", async () => {
  let historyPages = 0;
  let dispatches = 0;
  const fetchImpl = async (_url, init = {}) => {
    if (init.method === "POST") {
      dispatches += 1;
      return new Response(null, { status: 204 });
    }
    historyPages += 1;
    if (historyPages === 1) {
      return jsonResponse({ total_count: 2, workflow_runs: [{ id: 7001, head_branch: "feature", created_at: "2026-12-08T03:31:00Z" }] }, 200, {
        link: '<https://api.github.com/repos/owner/repo/actions/workflows/441503108/runs?branch=main&created=2026-12-08T03%3A30%3A00.000Z..2026-12-08T22%3A00%3A00.000Z&per_page=100&page=2>; rel="next"',
      });
    }
    return jsonResponse({ total_count: 2, workflow_runs: [{ id: 7001, head_branch: "feature", created_at: "2026-12-08T03:31:00Z" }] });
  };

  await assert.rejects(
    runBackupFallback({ env, scheduledTime, now: Date.parse("2026-12-08T22:00:00.000Z"), fetchImpl }),
    /GitHub workflow run history contains duplicate run IDs/,
  );
  assert.equal(historyPages, 2);
  assert.equal(dispatches, 0);
});


test("scheduler cron rechecks the delayed fallback grace deadline every 15 minutes", () => {
  const config = readFileSync(new URL("../wrangler.toml", import.meta.url), "utf8");
  assert.match(config, /crons\s*=\s*\["\*\/15 \* \* \* \*"\]/);
});

test("fails closed when a workflow run lacks the fields needed to prove its slot", async () => {
  let dispatches = 0;
  await assert.rejects(runBackupFallback({
    env,
    scheduledTime,
    now: Date.parse("2026-12-08T22:00:00.000Z"),
    fetchImpl: async (_url, init = {}) => {
      if (init.method === "POST") {
        dispatches += 1;
        return new Response(null, { status: 204 });
      }
      return jsonResponse({ workflow_runs: [{ head_branch: "main" }] });
    },
  }), /GitHub workflow run history contains an invalid run record/);
  assert.equal(dispatches, 0);
});

test("durably records an accepted GitHub dispatch separately from a pending claim", async () => {
  const values = new Map();
  const state = {
    storage: {
      get: async (key) => values.get(key),
      put: async (key, value) => values.set(key, value),
      transaction: async (callback) => callback({
        get: async (key) => values.get(key),
        put: async (key, value) => values.set(key, value),
        delete: async (key) => values.delete(key),
      }),
    },
  };
  const lock = new BackupDispatchLock(state);
  assert.equal((await lock.fetch(new Request("https://lock/claim", { method: "POST" }))).status, 204);
  assert.equal(values.get("dispatch").status, "pending");
  assert.equal((await lock.fetch(new Request("https://lock/accepted", { method: "POST" }))).status, 204);
  assert.equal(values.get("dispatch").status, "accepted");
  assert.equal(typeof values.get("dispatch").accepted_at, "number");
  assert.equal((await lock.fetch(new Request("https://lock/claim", { method: "POST" }))).status, 409);
});


test("accepted dispatch acknowledgement is idempotent when the run was already observed", async () => {
  const values = new Map();
  const state = { storage: {
    get: async (key) => values.get(key),
    put: async (key, value) => values.set(key, value),
    transaction: async (callback) => callback({
      get: async (key) => values.get(key),
      put: async (key, value) => values.set(key, value),
      delete: async (key) => values.delete(key),
    }),
  } };
  const lock = new BackupDispatchLock(state);
  assert.equal((await lock.fetch(new Request("https://lock/claim", { method: "POST" }))).status, 204);
  assert.equal((await lock.fetch(new Request("https://lock/complete", { method: "POST" }))).status, 204);
  const observed = values.get("dispatch");
  assert.equal(observed.status, "observed");
  assert.equal((await lock.fetch(new Request("https://lock/accepted", { method: "POST" }))).status, 204);
  assert.deepEqual(values.get("dispatch"), observed);
});

test("authenticated staging-only HTTP probe proves one winner under concurrent Durable Object claims", async () => {
  const values = new Map();
  const durableObjects = new Map();
  const namespace = {
    idFromName: (name) => name,
    get: (id) => {
      if (id.startsWith("staging-rate-limit-probe-") && !durableObjects.has(id)) {
        const rateValues = new Map();
        durableObjects.set(id, new BackupDispatchLock({ storage: {
          get: async (key) => rateValues.get(key),
          transaction: async (callback) => callback({
            get: async (key) => rateValues.get(key),
            put: async (key, value) => rateValues.set(key, value),
            delete: async (key) => rateValues.delete(key),
          }),
        } }));
      }
      if (id.startsWith("staging-rate-limit-probe-")) return durableObjects.get(id);
      return { fetch: async (request) => {
        const path = new URL(request.url).pathname;
        if (path === "/claim") {
          await Promise.resolve();
          if (values.has(id)) return new Response(null, { status: 409 });
          values.set(id, { status: "pending" });
          return new Response(null, { status: 204 });
        }
        if (path === "/release") {
          if (values.get(id)?.status !== "pending") return new Response(null, { status: 409 });
          values.delete(id);
          return new Response(null, { status: 204 });
        }
        return new Response("Not found", { status: 404 });
      } };
    },
  };
  const response = await (await import("../src/index.js")).default.fetch(
    new Request("https://staging.example/__staging/lock-contention", {
      method: "POST", headers: { "x-staging-probe-key": "probe-secret-value-that-is-at-least-32-bytes" },
    }),
    {
      ...env,
      GITHUB_BACKUP_WORKFLOW_ID: "0",
      GITHUB_DEFAULT_BRANCH: "staging",
      STAGING_PROBE_KEY: "probe-secret-value-that-is-at-least-32-bytes",
      BACKUP_DISPATCH_LOCK: namespace,
    },
  );
  assert.equal(response.status, 200);
  assert.deepEqual(await response.json(), {
    ok: true, claim_statuses: [204, 409], released: true,
    rate_limit_persisted: true, rate_limit_active_cooldown: true, rate_limit_expiry_cleared: true,
  });
  assert.equal(values.size, 0);
});

test("staging contention probe stays hidden without exact staging markers and authentication", async () => {
  let namespaceCalls = 0;
  const namespace = {
    idFromName: () => "probe",
    get: () => { namespaceCalls += 1; return { fetch: async () => new Response(null, { status: 204 }) }; },
  };
  const worker = (await import("../src/index.js")).default;
  const baseEnv = { ...env, STAGING_PROBE_KEY: "probe-secret-value-that-is-at-least-32-bytes", BACKUP_DISPATCH_LOCK: namespace };
  const wrongBranch = await worker.fetch(new Request("https://staging.example/__staging/lock-contention", { method: "POST", headers: { "x-staging-probe-key": "probe-secret-value-that-is-at-least-32-bytes" } }), { ...baseEnv, GITHUB_BACKUP_WORKFLOW_ID: "0", GITHUB_DEFAULT_BRANCH: "main" });
  const wrongKey = await worker.fetch(new Request("https://staging.example/__staging/lock-contention", { method: "POST", headers: { "x-staging-probe-key": "wrong" } }), { ...baseEnv, GITHUB_BACKUP_WORKFLOW_ID: "0", GITHUB_DEFAULT_BRANCH: "staging" });
  assert.equal(wrongBranch.status, 404);
  assert.equal(wrongKey.status, 404);
  assert.equal(namespaceCalls, 0);
});

test("staging contention probe rejects every path except its exact POST endpoint", async () => {
  let namespaceCalls = 0;
  const namespace = { idFromName: () => "probe", get: () => { namespaceCalls += 1; return { fetch: async () => new Response(null, { status: 204 }) }; } };
  const worker = (await import("../src/index.js")).default;
  const baseEnv = { ...env, GITHUB_BACKUP_WORKFLOW_ID: "0", GITHUB_DEFAULT_BRANCH: "staging", STAGING_PROBE_KEY: "probe-secret-value-that-is-at-least-32-bytes", BACKUP_DISPATCH_LOCK: namespace };
  const headers = { "x-staging-probe-key": baseEnv.STAGING_PROBE_KEY };
  const wrongPath = await worker.fetch(new Request("https://staging.example/anything", { method: "POST", headers }), baseEnv);
  const wrongMethod = await worker.fetch(new Request("https://staging.example/__staging/lock-contention", { method: "GET", headers }), baseEnv);
  assert.equal(wrongPath.status, 404);
  assert.equal(wrongMethod.status, 404);
  assert.equal(namespaceCalls, 0);
});


test("staging Worker disables version preview URLs while retaining its explicit staging endpoint", () => {
  const config = readFileSync(new URL("../wrangler.staging.toml", import.meta.url), "utf8");
  assert.match(config, /^preview_urls = false$/m);
});


test("repository ignores Wrangler local secret files", () => {
  const ignore = readFileSync(new URL("../../../.gitignore", import.meta.url), "utf8");
  assert.match(ignore, /^\.dev\.vars\*?$/m);
});


test("staging GitHub identity probe verifies the configured token using a read-only identity request", async () => {
  const worker = (await import("../src/index.js")).default;
  const key = "x".repeat(40);
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    assert.equal(String(url), "https://api.github.com/user");
    assert.equal(init.method, "GET");
    assert.equal(init.headers.Authorization, "Bearer test-token");
    assert.equal(init.headers["User-Agent"], "Binance-Square-Backup-Scheduler");
    return Response.json({ login: "test" });
  };
  try {
    const response = await worker.fetch(new Request("https://staging.example/__staging/github-auth", {
      method: "POST", headers: { "x-staging-probe-key": key },
    }), {
      ...env,
      GITHUB_BACKUP_WORKFLOW_ID: "0",
      GITHUB_DEFAULT_BRANCH: "staging",
      STAGING_PROBE_KEY: key,
    });
    assert.equal(response.status, 200);
    assert.deepEqual(await response.json(), { ok: true, authenticated: true });
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("staging GitHub identity probe rejects invalid probe keys and sanitizes upstream auth failures", async () => {
  const worker = (await import("../src/index.js")).default;
  const key = "x".repeat(40);
  const originalFetch = globalThis.fetch;
  let calls = 0;
  const base = {
    ...env,
    GITHUB_BACKUP_WORKFLOW_ID: "0",
    GITHUB_DEFAULT_BRANCH: "staging",
    STAGING_PROBE_KEY: key,
  };
  try {
    globalThis.fetch = async () => {
      calls += 1;
      return new Response("upstream response must not be exposed", { status: 401 });
    };
    const denied = await worker.fetch(new Request("https://staging.example/__staging/github-auth", {
      method: "POST", headers: { "x-staging-probe-key": "wrong" },
    }), base);
    assert.equal(denied.status, 404);
    assert.equal(calls, 0);

    const rejected = await worker.fetch(new Request("https://staging.example/__staging/github-auth", {
      method: "POST", headers: { "x-staging-probe-key": key },
    }), base);
    assert.equal(rejected.status, 502);
    assert.deepEqual(await rejected.json(), {
      ok: false,
      authenticated: false,
      reason: "github_auth_rejected",
      upstream_status: 401,
    });
    assert.equal(calls, 1);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("staging GitHub probes expose only a sanitized fetch exception class when upstream fetch throws", async () => {
  const worker = (await import("../src/index.js")).default;
  const key = "x".repeat(40);
  const originalFetch = globalThis.fetch;
  const originalError = console.error;
  const logged = [];
  globalThis.fetch = async () => { throw new TypeError("socket failed; Authorization: Bearer DO_NOT_LOG_THIS"); };
  console.error = (...args) => logged.push(args.join(" "));
  try {
    for (const pathname of ["/__staging/github-auth", "/__staging/github-repo-access"]) {
      const response = await worker.fetch(new Request(`https://staging.example${pathname}`, {
        method: "POST", headers: { "x-staging-probe-key": key },
      }), { ...env, GITHUB_BACKUP_WORKFLOW_ID: "0", GITHUB_DEFAULT_BRANCH: "staging", STAGING_PROBE_KEY: key, GITHUB_TOKEN: "test-token" });
      assert.equal(response.status, 502);
      const body = await response.json();
      assert.equal(body.reason, "github_fetch_failed");
      assert.equal(body.failure_type, "TypeError");
      assert.equal(JSON.stringify(body).includes("DO_NOT_LOG_THIS"), false);
    }
    assert.equal(logged.length, 2);
    assert.equal(logged.every((line) => line.includes("github_fetch_failed") && line.includes("TypeError")), true);
    assert.equal(logged.some((line) => line.includes("DO_NOT_LOG_THIS") || line.includes("test-token")), false);
  } finally {
    globalThis.fetch = originalFetch;
    console.error = originalError;
  }
});

test("staging GitHub repository-access probe checks only the configured Binance-bot repository", async () => {
  const worker = (await import("../src/index.js")).default;
  const key = "x".repeat(40);
  const originalFetch = globalThis.fetch;
  let requestedUrl;
  globalThis.fetch = async (url, init) => {
    requestedUrl = String(url);
    assert.equal(init.method, "GET");
    assert.equal(init.headers.Authorization, "Bearer test-token");
    assert.equal(init.headers["User-Agent"], "Binance-Square-Backup-Scheduler");
    return Response.json({ full_name: "shehrozali6465372-ctrl/Binance-bot", permissions: { actions: "write" } });
  };
  try {
    const response = await worker.fetch(new Request("https://staging.example/__staging/github-repo-access", {
      method: "POST", headers: { "x-staging-probe-key": key },
    }), {
      ...env, GITHUB_BACKUP_WORKFLOW_ID: "0", GITHUB_DEFAULT_BRANCH: "staging",
      STAGING_PROBE_KEY: key, GITHUB_TOKEN: "test-token",
    });
    assert.equal(response.status, 200);
    assert.equal(requestedUrl, "https://api.github.com/repos/shehrozali6465372-ctrl/Binance-bot");
    assert.deepEqual(await response.json(), { ok: true, repository_access: true });
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("staging repository probe classifies GitHub's permission-denial message without exposing raw upstream text", async () => {
  const worker = (await import("../src/index.js")).default;
  const key = "x".repeat(40);
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async () => new Response(JSON.stringify({ message: "Resource not accessible by personal access token" }), {
    status: 403, headers: { "content-type": "application/json", "x-github-request-id": "TEST-REQUEST-ID" },
  });
  try {
    const response = await worker.fetch(new Request("https://staging.example/__staging/github-repo-access", {
      method: "POST", headers: { "x-staging-probe-key": key },
    }), { ...env, GITHUB_BACKUP_WORKFLOW_ID: "0", GITHUB_DEFAULT_BRANCH: "staging", STAGING_PROBE_KEY: key, GITHUB_TOKEN: "test-token" });
    assert.equal(response.status, 502);
    const body = await response.json();
    assert.equal(body.reason, "github_token_lacks_repository_permission");
    assert.equal(body.github_request_id, "TEST-REQUEST-ID");
    assert.equal("message" in body, false);
  } finally { globalThis.fetch = originalFetch; }
});

test("staging GitHub identity probe returns safe upstream diagnostics for 403 responses", async () => {
  const worker = (await import("../src/index.js")).default;
  const key = "x".repeat(40);
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async () => new Response(JSON.stringify({ message: "API rate limit exceeded" }), {
    status: 403,
    headers: {
      "content-type": "application/json",
      "x-github-request-id": "AUTH-REQUEST-123",
      "x-ratelimit-remaining": "0",
      "x-ratelimit-reset": "1797734129",
      "retry-after": "60",
      "x-github-sso": "required; url=https://github.com/orgs/example/sso",
    },
  });
  try {
    const response = await worker.fetch(new Request("https://staging.example/__staging/github-auth", {
      method: "POST", headers: { "x-staging-probe-key": key },
    }), {
      ...env, GITHUB_BACKUP_WORKFLOW_ID: "0", GITHUB_DEFAULT_BRANCH: "staging", STAGING_PROBE_KEY: key,
      GITHUB_TOKEN: "test-token",
    });
    assert.equal(response.status, 502);
    const body = await response.json();
    assert.equal(body.reason, "github_rate_limited");
    assert.equal(body.github_request_id, "AUTH-REQUEST-123");
    assert.equal(body.rate_limit_remaining, "0");
    assert.equal(body.rate_limit_reset, "1797734129");
    assert.equal(body.retry_after, "60");
    assert.equal(body.sso_authorization_required, true);
    assert.equal("message" in body, false);
    assert.equal("sso_url" in body, false);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("staging repository probe includes safe rate-limit diagnostics for generic 403 responses", async () => {
  const worker = (await import("../src/index.js")).default;
  const key = "x".repeat(40);
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async () => new Response(JSON.stringify({ message: "Forbidden" }), {
    status: 403,
    headers: {
      "content-type": "application/json",
      "x-github-request-id": "REPO-REQUEST-456",
      "x-ratelimit-remaining": "4990",
      "x-ratelimit-reset": "1797734129",
      "retry-after": "30",
    },
  });
  try {
    const response = await worker.fetch(new Request("https://staging.example/__staging/github-repo-access", {
      method: "POST", headers: { "x-staging-probe-key": key },
    }), {
      ...env, GITHUB_BACKUP_WORKFLOW_ID: "0", GITHUB_DEFAULT_BRANCH: "staging", STAGING_PROBE_KEY: key,
      GITHUB_TOKEN: "test-token",
    });
    assert.equal(response.status, 502);
    const body = await response.json();
    assert.equal(body.github_request_id, "REPO-REQUEST-456");
    assert.equal(body.rate_limit_remaining, "4990");
    assert.equal(body.rate_limit_reset, "1797734129");
    assert.equal(body.retry_after, "30");
    assert.equal(body.reason, "github_rate_limited");
    assert.equal("message" in body, false);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("staging GitHub identity probe classifies HTTP 429 as rate limiting", async () => {
  const worker = (await import("../src/index.js")).default;
  const key = "x".repeat(40);
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async () => new Response(JSON.stringify({ message: "You have exceeded a secondary rate limit" }), {
    status: 429,
    headers: {
      "content-type": "application/json",
      "x-github-request-id": "AUTH-429-REQUEST",
      "retry-after": "120",
    },
  });
  try {
    const response = await worker.fetch(new Request("https://staging.example/__staging/github-auth", {
      method: "POST", headers: { "x-staging-probe-key": key },
    }), {
      ...env, GITHUB_BACKUP_WORKFLOW_ID: "0", GITHUB_DEFAULT_BRANCH: "staging", STAGING_PROBE_KEY: key,
      GITHUB_TOKEN: "test-token",
    });
    assert.equal(response.status, 502);
    const body = await response.json();
    assert.equal(body.reason, "github_rate_limited");
    assert.equal(body.retry_after, "120");
    assert.equal(body.github_request_id, "AUTH-429-REQUEST");
    assert.equal("message" in body, false);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("staging probe workflow synchronizes only the existing probe key to the scoped staging Worker before probing", () => {
  const workflow = readFileSync(new URL("../../../.github/workflows/cloudflare-staging-do-contention-probe.yml", import.meta.url), "utf8");
  assert.match(workflow, /CLOUDFLARE_API_TOKEN:\s*\$\{\{\s*secrets\.CLOUDFLARE_STAGING_WORKER_EDIT_TOKEN\s*\}\}/);
  assert.match(workflow, /STAGING_PROBE_KEY:\s*\$\{\{\s*secrets\.STAGING_PROBE_KEY\s*\}\}/);
  assert.match(workflow, /wrangler secret put STAGING_PROBE_KEY[\s\S]*?--name binance-backup-fallback-scheduler-staging[\s\S]*?--config wrangler\.staging\.toml/);
  assert.match(workflow, /working-directory:\s*cloudflare\/backup-scheduler/);
  assert.match(workflow, /for attempt in 1 2 3 4 5 6; do/);
  assert.ok(workflow.includes('if [[ "$http_status" == "200" ]]; then break; fi'));
  assert.match(workflow, /sleep 10/);
  assert.doesNotMatch(workflow, /wrangler deploy(?! --dry-run)/);
});


test("production GitHub identity probe is separately gated and performs only a read-only identity request", async () => {
  const worker = (await import("../src/index.js")).default;
  const key = "p".repeat(40);
  const originalFetch = globalThis.fetch;
  let calls = 0;
  globalThis.fetch = async (url, init) => {
    calls += 1;
    assert.equal(String(url), "https://api.github.com/user");
    assert.equal(init.method, "GET");
    assert.equal(init.headers.Authorization, "Bearer test-token");
    return Response.json({ login: "test" });
  };
  const productionEnv = { ...env, GITHUB_DEFAULT_BRANCH: "main", PRODUCTION_PROBE_KEY: key };
  try {
    const denied = await worker.fetch(new Request("https://production.example/__production/github-auth", {
      method: "POST", headers: { "x-production-probe-key": "wrong" },
    }), productionEnv);
    assert.equal(denied.status, 404);
    assert.equal(calls, 0);
    const response = await worker.fetch(new Request("https://production.example/__production/github-auth", {
      method: "POST", headers: { "x-production-probe-key": key },
    }), productionEnv);
    assert.equal(response.status, 200);
    assert.deepEqual(await response.json(), { ok: true, authenticated: true });
    assert.equal(calls, 1);
  } finally { globalThis.fetch = originalFetch; }
});

test("production Actions write probe dispatches only the fixed no-op workflow on main", async () => {
  const worker = (await import("../src/index.js")).default;
  const key = "p".repeat(40);
  const originalFetch = globalThis.fetch;
  let requestedUrl;
  let requestBody;
  globalThis.fetch = async (url, init) => {
    requestedUrl = String(url);
    requestBody = JSON.parse(init.body);
    assert.equal(init.method, "POST");
    assert.equal(init.headers.Authorization, "Bearer test-token");
    return new Response(null, { status: 204 });
  };
  try {
    const response = await worker.fetch(new Request("https://production.example/__production/github-actions-write-probe", {
      method: "POST", headers: { "x-production-probe-key": key },
    }), { ...env, GITHUB_DEFAULT_BRANCH: "main", PRODUCTION_PROBE_KEY: key });
    assert.equal(response.status, 200);
    assert.equal(requestedUrl, "https://api.github.com/repos/owner/repo/actions/workflows/production-write-permission-probe.yml/dispatches");
    assert.deepEqual(requestBody, { ref: "main" });
    assert.deepEqual(await response.json(), { ok: true, dispatch_accepted: true, workflow: "production-write-permission-probe.yml" });
  } finally { globalThis.fetch = originalFetch; }
});

test("production Actions write probe rejects invalid authentication and never dispatches", async () => {
  const worker = (await import("../src/index.js")).default;
  const key = "p".repeat(40);
  const originalFetch = globalThis.fetch;
  let calls = 0;
  globalThis.fetch = async () => { calls += 1; return new Response(null, { status: 204 }); };
  try {
    const denied = await worker.fetch(new Request("https://production.example/__production/github-actions-write-probe", {
      method: "POST", headers: { "x-production-probe-key": "wrong" },
    }), { ...env, GITHUB_DEFAULT_BRANCH: "main", PRODUCTION_PROBE_KEY: key });
    assert.equal(denied.status, 404);
    assert.equal(calls, 0);
  } finally { globalThis.fetch = originalFetch; }
});

test("Actions permission probe workflow is a no-op and grants no GITHUB_TOKEN permissions", () => {
  const workflow = readFileSync(new URL("../../../.github/workflows/production-write-permission-probe.yml", import.meta.url), "utf8");
  assert.match(workflow, /workflow_dispatch:/);
  assert.match(workflow, /^permissions:\s*\{\s*\}/m);
  assert.match(workflow, /echo "Production Actions write permission probe completed"/);
  assert.doesNotMatch(workflow, /secrets\.|BACKUP_|B2_|postgres|wrangler|actions\/checkout/);
});

test("production repository probe checks only the configured repository and never dispatches workflows", async () => {
  const worker = (await import("../src/index.js")).default;
  const key = "p".repeat(40);
  const originalFetch = globalThis.fetch;
  let requestedUrl;
  globalThis.fetch = async (url, init) => {
    requestedUrl = String(url);
    assert.equal(init.method, "GET");
    assert.equal(init.headers.Authorization, "Bearer test-token");
    return Response.json({ full_name: "owner/repo" });
  };
  try {
    const response = await worker.fetch(new Request("https://production.example/__production/github-repo-access", {
      method: "POST", headers: { "x-production-probe-key": key },
    }), { ...env, GITHUB_DEFAULT_BRANCH: "main", PRODUCTION_PROBE_KEY: key });
    assert.equal(response.status, 200);
    assert.equal(requestedUrl, "https://api.github.com/repos/owner/repo");
    assert.deepEqual(await response.json(), { ok: true, repository_access: true });
  } finally { globalThis.fetch = originalFetch; }
});

test("production probes reject missing or invalid probe keys and do not run under staging configuration", async () => {
  const worker = (await import("../src/index.js")).default;
  let calls = 0;
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async () => { calls += 1; return Response.json({}); };
  try {
    for (const probeEnv of [
      { ...env, GITHUB_DEFAULT_BRANCH: "main" },
      { ...env, GITHUB_DEFAULT_BRANCH: "staging", PRODUCTION_PROBE_KEY: "p".repeat(40) },
    ]) {
      const response = await worker.fetch(new Request("https://production.example/__production/github-auth", {
        method: "POST", headers: { "x-production-probe-key": "p".repeat(40) },
      }), probeEnv);
      assert.equal(response.status, 404);
    }
    assert.equal(calls, 0);
  } finally { globalThis.fetch = originalFetch; }
});

test("durable rate-limit state preserves the longest cooldown and expires at its deadline", async () => {
  const values = new Map();
  const state = { storage: {
    get: async (key) => values.get(key),
    put: async (key, value) => values.set(key, value),
    transaction: async (callback) => callback({
      get: async (key) => values.get(key),
      put: async (key, value) => values.set(key, value),
      delete: async (key) => values.delete(key),
    }),
  } };
  const lock = new BackupDispatchLock(state);
  const save = (until) => lock.fetch(new Request("https://lock/rate-limit", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ blocked_until: until }),
  }));
  assert.equal((await save(5000)).status, 204);
  assert.equal((await save(3000)).status, 204);
  const active = await lock.fetch(new Request("https://lock/rate-limit?now=4000"));
  assert.deepEqual(await active.json(), { blocked_until: 5000 });
  const expired = await lock.fetch(new Request("https://lock/rate-limit?now=5000"));
  assert.deepEqual(await expired.json(), { blocked_until: 0 });
});

test("expiring an old cooldown cannot delete a concurrently extended cooldown", async () => {
  const values = new Map([["github_rate_limit_blocked_until", 5000]]);
  let injectedConcurrentExtension = false;
  const state = { storage: {
    get: async (key) => values.get(key),
    transaction: async (callback) => {
      if (!injectedConcurrentExtension) {
        injectedConcurrentExtension = true;
        values.set("github_rate_limit_blocked_until", 9000);
      }
      return callback({
        get: async (key) => values.get(key),
        put: async (key, value) => values.set(key, value),
        delete: async (key) => values.delete(key),
      });
    },
  } };
  const lock = new BackupDispatchLock(state);
  const response = await lock.fetch(new Request("https://lock/rate-limit?now=6000"));
  assert.deepEqual(await response.json(), { blocked_until: 9000 });
  assert.equal(values.get("github_rate_limit_blocked_until"), 9000);
});

test("durable rate-limit state rejects invalid deadlines", async () => {
  const lock = new BackupDispatchLock({ storage: {
    get: async () => undefined, put: async () => {}, transaction: async (callback) => callback({ get: async () => undefined, put: async () => {} }),
  } });
  const response = await lock.fetch(new Request("https://lock/rate-limit", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ blocked_until: -1 }),
  }));
  assert.equal(response.status, 400);
});

test("persists GitHub quota exhaustion across Cron invocations and suppresses API traffic during cooldown", async () => {
  const objects = new Map();
  const namespace = {
    idFromName: (name) => name,
    get: (id) => {
      if (!objects.has(id)) {
        const values = new Map();
        const state = { storage: {
          get: async (key) => values.get(key),
          put: async (key, value) => values.set(key, value),
          delete: async (key) => values.delete(key),
          transaction: async (callback) => callback({
            get: async (key) => values.get(key),
            put: async (key, value) => values.set(key, value),
            delete: async (key) => values.delete(key),
          }),
        } };
        objects.set(id, new BackupDispatchLock(state));
      }
      return objects.get(id);
    },
  };
  const guardedEnv = { ...env, BACKUP_DISPATCH_LOCK: namespace };
  const firstNow = Date.parse("2026-12-08T22:00:00.000Z");
  const resetSeconds = Math.floor((firstNow + 30 * 60_000) / 1000);
  let githubCalls = 0;
  const fetchImpl = async () => {
    githubCalls += 1;
    return jsonResponse({ workflow_runs: [] }, 200, {
      "x-ratelimit-remaining": "0", "x-ratelimit-reset": String(resetSeconds),
    });
  };
  await assert.rejects(runBackupFallback({ env: guardedEnv, scheduledTime, now: firstNow, fetchImpl }), /rate limit exhausted/);
  assert.equal(githubCalls, 1);
  await assert.rejects(runBackupFallback({
    env: guardedEnv, scheduledTime, now: firstNow + 15 * 60_000, fetchImpl,
  }), /rate-limit cooldown active/);
  assert.equal(githubCalls, 1, "a later Cron invocation must not contact GitHub during the persisted cooldown");
});

test("persists HTTP 429 Retry-After cooldown and blocks later Cron invocations", async () => {
  const objects = new Map();
  const namespace = {
    idFromName: (name) => name,
    get: (id) => {
      if (!objects.has(id)) {
        const values = new Map();
        const state = { storage: {
          get: async (key) => values.get(key), put: async (key, value) => values.set(key, value),
          delete: async (key) => values.delete(key),
          transaction: async (callback) => callback({
            get: async (key) => values.get(key), put: async (key, value) => values.set(key, value),
            delete: async (key) => values.delete(key),
          }),
        } };
        objects.set(id, new BackupDispatchLock(state));
      }
      return objects.get(id);
    },
  };
  const guardedEnv = { ...env, BACKUP_DISPATCH_LOCK: namespace };
  const firstNow = Date.parse("2026-12-08T22:00:00.000Z");
  let githubCalls = 0;
  const fetchImpl = async () => {
    githubCalls += 1;
    return jsonResponse({ message: "secondary rate limit" }, 429, { "retry-after": "120" });
  };
  await assert.rejects(runBackupFallback({ env: guardedEnv, scheduledTime, now: firstNow, fetchImpl }), /GitHub API/);
  assert.equal(githubCalls, 1);
  await assert.rejects(runBackupFallback({ env: guardedEnv, scheduledTime, now: firstNow + 60_000, fetchImpl }), /rate-limit cooldown active/);
  assert.equal(githubCalls, 1);
});

test("fails closed when durable GitHub rate-limit state is malformed", async () => {
  let githubCalls = 0;
  const namespace = {
    idFromName: (name) => name,
    get: (name) => ({ fetch: async () => name === "github-api-rate-limit"
      ? new Response(null, { status: 200 })
      : Response.json({ active_slot: null }) }),
  };
  await assert.rejects(runBackupFallback({
    env: { ...env, BACKUP_DISPATCH_LOCK: namespace }, scheduledTime,
    fetchImpl: async () => { githubCalls += 1; return jsonResponse({ workflow_runs: [] }); },
  }), /rate-limit state is malformed/);
  assert.equal(githubCalls, 0);
});


test("scheduled handler logs the sanitized scheduler decision after the fallback check completes", async () => {
  const originalNow = Date.now;
  const originalLog = console.log;
  const scheduledTime = Date.parse("2026-12-27T17:00:00.000Z");
  const records = [];
  let pending;
  Date.now = () => scheduledTime;
  console.log = (value) => records.push(value);
  const scheduledEnv = { ...env, BACKUP_DISPATCH_LOCK: durableNamespace(null, "2026-12-26T03:30:00.000Z") };
  try {
    await worker.scheduled({ scheduledTime }, scheduledEnv, { waitUntil(promise) { pending = promise; } });
    assert.ok(pending instanceof Promise);
    await pending;
    assert.equal(records.length, 1);
    assert.deepEqual(JSON.parse(records[0]), {
      event: "backup_fallback_scheduler_decision",
      scheduled_time: scheduledTime,
      cron: null,
      action: "not_due",
      expected_backup_at: "2026-12-27T03:30:00.000Z",
      grace_deadline: "2026-12-27T21:30:00.000Z",
    });
  } finally {
    Date.now = originalNow;
    console.log = originalLog;
  }
});

test("scheduled handler emits a sanitized failure event and preserves rejection when fallback throws", async () => {
  const originalNow = Date.now;
  const originalFetch = globalThis.fetch;
  const originalLog = console.log;
  const originalError = console.error;
  const scheduledTime = Date.parse("2026-12-27T22:00:00.000Z");
  const records = [];
  let pending;
  Date.now = () => scheduledTime;
  globalThis.fetch = async () => new Response(JSON.stringify({
    message: "API rate limit exceeded for private diagnostic detail",
  }), {
    status: 403,
    headers: {
      "content-type": "application/json",
      "x-ratelimit-remaining": "0",
      "x-ratelimit-reset": "1798410000",
      "x-github-request-id": "SAFE-REQUEST-123",
    },
  });
  console.log = (value) => records.push({ level: "log", value });
  console.error = (value) => records.push({ level: "error", value });
  const scheduledEnv = { ...env, BACKUP_DISPATCH_LOCK: durableNamespace(null, "2026-12-26T03:30:00.000Z") };
  try {
    await worker.scheduled({ scheduledTime, cron: "*/15 * * * *" }, scheduledEnv, {
      waitUntil(promise) { pending = promise; },
    });
    assert.ok(pending instanceof Promise);
    await assert.rejects(pending, /GitHub API request failed with status 403/);
    const failure = records
      .map((record) => ({ ...record, parsed: JSON.parse(record.value) }))
      .find((record) => record.parsed.event === "backup_fallback_scheduler_failed");
    assert.ok(failure);
    assert.equal(failure.level, "error");
    assert.deepEqual(failure.parsed, {
      event: "backup_fallback_scheduler_failed",
      scheduled_time: scheduledTime,
      cron: "*/15 * * * *",
      action: "error",
      error_type: "Error",
      status: 403,
      endpoint: "/repos/owner/repo/actions/workflows/441503108/runs",
      upstream_content_type: "json",
      upstream_server_class: "github",
      upstream_message_class: "rate_limit",
      upstream_edge_ray_present: false,
      github_request_id: "SAFE-REQUEST-123",
      rate_limit_remaining: "0",
      rate_limit_reset: "1798410000",
      reason: "github_rate_limited",
    });
    assert.equal(records.some((record) => record.value.includes("private diagnostic detail")), false);
    assert.equal(records.some((record) => record.value.includes("test-token")), false);
  } finally {
    Date.now = originalNow;
    globalThis.fetch = originalFetch;
    console.log = originalLog;
    console.error = originalError;
  }
});


test("durable dispatch lock exposes read-only status without changing a pending claim", async () => {
  const claimedAt = 1798900000000;
  const values = new Map([["dispatch", { status: "pending", claimed_at: claimedAt }]]);
  const state = {
    storage: {
      get: async (key) => values.get(key),
      put: async (key, value) => values.set(key, value),
      transaction: async (callback) => callback({
        get: async (key) => values.get(key),
        put: async (key, value) => values.set(key, value),
        delete: async (key) => values.delete(key),
      }),
    },
  };
  const lock = new BackupDispatchLock(state);
  const response = await lock.fetch(new Request("https://lock/status", { method: "GET" }));
  assert.equal(response.status, 200);
  assert.deepEqual(await response.json(), { dispatch: { status: "pending", claimed_at: claimedAt } });
  assert.deepEqual(values.get("dispatch"), { status: "pending", claimed_at: claimedAt });
});

test("a verified hourly backup on the same UTC date satisfies daily fallback coverage", async () => {
  const objects = new Map();
  const namespace = {
    idFromName: (name) => name,
    get: (id) => {
      if (!objects.has(id)) {
        const values = new Map();
        if (id === "active-backup-slot") values.set("active_slot", "2026-12-08T03:30:00.000Z");
        objects.set(id, new BackupDispatchLock({ storage: {
          get: async (key) => values.get(key),
          put: async (key, value) => values.set(key, value),
          transaction: async (callback) => callback({
            get: async (key) => values.get(key),
            put: async (key, value) => values.set(key, value),
            delete: async (key) => values.delete(key),
          }),
        } }));
      }
      return objects.get(id);
    },
  };
  const guardedEnv = { ...env, BACKUP_DISPATCH_LOCK: namespace, GITHUB_HOURLY_BACKUP_WORKFLOW_ID: "457310778" };
  const calls = [];
  let dispatches = 0;
  const fetchImpl = async (url, init = {}) => {
    const requested = String(url);
    calls.push(requested);
    if (requested.includes("/actions/workflows/457310778/runs")) {
      return jsonResponse({ workflow_runs: [{
        head_branch: "main",
        event: "schedule",
        created_at: "2026-12-08T03:07:00.000Z",
        status: "completed",
        conclusion: "success",
      }] });
    }
    if (requested.includes("/actions/runs/") && requested.includes("/jobs?")) {
      return jsonResponse({ jobs: [{
        name: "Read-only encrypted off-site backup",
        conclusion: "success",
      }] });
    }
    if (init.method === "POST") {
      dispatches += 1;
      return new Response(null, { status: 204 });
    }
    return jsonResponse({ workflow_runs: [] });
  };

  const result = await runBackupFallback({
    env: guardedEnv,
    scheduledTime,
    now: Date.parse("2026-12-08T22:00:00.000Z"),
    fetchImpl,
  });

  assert.equal(result.action, "already_started");
  assert.equal(result.coverage_source, "hourly");
  assert.equal(dispatches, 0);
  assert.equal(calls.some((url) => url.includes("/actions/workflows/441503108/runs")), false);
});

test("an in-flight hourly backup suppresses a duplicate daily fallback dispatch", async () => {
  const objects = new Map();
  const namespace = {
    idFromName: (name) => name,
    get: (id) => {
      if (!objects.has(id)) {
        const values = new Map();
        if (id === "active-backup-slot") values.set("active_slot", "2026-12-08T03:30:00.000Z");
        objects.set(id, new BackupDispatchLock({ storage: {
          get: async (key) => values.get(key),
          put: async (key, value) => values.set(key, value),
          transaction: async (callback) => callback({
            get: async (key) => values.get(key),
            put: async (key, value) => values.set(key, value),
            delete: async (key) => values.delete(key),
          }),
        } }));
      }
      return objects.get(id);
    },
  };
  const guardedEnv = { ...env, BACKUP_DISPATCH_LOCK: namespace, GITHUB_HOURLY_BACKUP_WORKFLOW_ID: "457310778" };
  let dispatches = 0;
  const fetchImpl = async (url, init = {}) => {
    if (String(url).includes("/actions/workflows/457310778/runs")) {
      return jsonResponse({ workflow_runs: [{
        head_branch: "main",
        event: "schedule",
        created_at: "2026-12-08T21:37:00.000Z",
        status: "in_progress",
        conclusion: null,
      }] });
    }
    if (init.method === "POST") {
      dispatches += 1;
      return new Response(null, { status: 204 });
    }
    return jsonResponse({ workflow_runs: [] });
  };

  const result = await runBackupFallback({
    env: guardedEnv,
    scheduledTime,
    now: Date.parse("2026-12-08T22:00:00.000Z"),
    fetchImpl,
  });

  assert.equal(result.action, "run_pending");
  assert.equal(dispatches, 0);
});

test("next-day hourly and primary runs cannot satisfy the previous UTC backup slot", async () => {
  const guardedEnv = {
    ...env,
    GITHUB_HOURLY_BACKUP_WORKFLOW_ID: "457310778",
    BACKUP_DISPATCH_LOCK: durableNamespace("2026-12-08T03:30:00.000Z"),
  };
  let dispatches = 0;
  let jobChecks = 0;
  const fetchImpl = async (url, init = {}) => {
    const requested = String(url);
    if (requested.includes("/actions/workflows/457310778/runs")) {
      return jsonResponse({ workflow_runs: [{
        head_branch: "main",
        event: "schedule",
        created_at: "2026-12-09T03:07:00.000Z",
        status: "completed",
        conclusion: "success",
      }] });
    }
    if (requested.includes("/actions/workflows/441503108/runs")) {
      return jsonResponse({ workflow_runs: [{
        head_branch: "main",
        event: "schedule",
        display_title: "Encrypted PostgreSQL backup recovery [scheduled-or-manual]",
        created_at: "2026-12-09T03:30:00.000Z",
        status: "completed",
        conclusion: "success",
      }] });
    }
    if (requested.includes("/actions/runs/") && requested.includes("/jobs?")) {
      jobChecks += 1;
      return jsonResponse({ jobs: [{ name: "Read-only encrypted off-site backup", conclusion: "success" }] });
    }
    if (init.method === "POST") {
      dispatches += 1;
      return new Response(null, { status: 204 });
    }
    return jsonResponse({ workflow_runs: [] });
  };

  const result = await runBackupFallback({
    env: guardedEnv,
    scheduledTime: Date.parse("2026-12-09T22:00:00.000Z"),
    now: Date.parse("2026-12-09T22:00:00.000Z"),
    fetchImpl,
  });

  assert.equal(result.action, "dispatched");
  assert.equal(result.expected_backup_at, "2026-12-08T03:30:00.000Z");
  assert.equal(jobChecks, 0);
  assert.equal(dispatches, 1);
});

test("an explicit recovery run created after midnight still covers its original UTC slot", async () => {
  const guardedEnv = {
    ...env,
    GITHUB_HOURLY_BACKUP_WORKFLOW_ID: "0",
    BACKUP_DISPATCH_LOCK: durableNamespace("2026-12-08T03:30:00.000Z"),
  };
  let dispatches = 0;
  const fetchImpl = async (url, init = {}) => {
    const requested = String(url);
    if (requested.includes("/actions/workflows/441503108/runs")) {
      return jsonResponse({ workflow_runs: [{
        head_branch: "main",
        event: "workflow_dispatch",
        display_title: "Encrypted PostgreSQL backup recovery [2026-12-08T03:30:00Z]",
        created_at: "2026-12-09T00:15:00.000Z",
        status: "completed",
        conclusion: "success",
      }] });
    }
    if (requested.includes("/actions/runs/") && requested.includes("/jobs?")) {
      return jsonResponse({ jobs: [{ name: "Read-only encrypted off-site backup", conclusion: "success" }] });
    }
    if (init.method === "POST") {
      dispatches += 1;
      return new Response(null, { status: 204 });
    }
    return jsonResponse({ workflow_runs: [] });
  };

  const result = await runBackupFallback({
    env: guardedEnv,
    scheduledTime: Date.parse("2026-12-09T22:00:00.000Z"),
    now: Date.parse("2026-12-09T22:00:00.000Z"),
    fetchImpl,
  });

  assert.equal(result.action, "already_started");
  assert.equal(result.expected_backup_at, "2026-12-08T03:30:00.000Z");
  assert.equal(dispatches, 0);
});

test("first invocation after today's backup time still catches up yesterday's overdue slot", async () => {
  const guardedEnv = {
    ...env,
    GITHUB_HOURLY_BACKUP_WORKFLOW_ID: "0",
    BACKUP_DISPATCH_LOCK: durableNamespace(null, "2026-12-07T03:30:00.000Z"),
  };
  let dispatches = 0;
  const fetchImpl = async (url, init = {}) => {
    if (String(url).includes("/actions/workflows/441503108/runs")) {
      return jsonResponse({ workflow_runs: [] });
    }
    if (init.method === "POST") {
      dispatches += 1;
      return new Response(null, { status: 204 });
    }
    return jsonResponse({ workflow_runs: [] });
  };

  const result = await runBackupFallback({
    env: guardedEnv,
    scheduledTime: Date.parse("2026-12-09T04:00:00.000Z"),
    now: Date.parse("2026-12-09T04:00:00.000Z"),
    fetchImpl,
  });

  assert.equal(result.action, "dispatched");
  assert.equal(result.expected_backup_at, "2026-12-08T03:30:00.000Z");
  assert.equal(dispatches, 1);
});

test("multi-day catch-up processes the oldest uncompleted UTC slot first", async () => {
  const guardedEnv = {
    ...env,
    GITHUB_HOURLY_BACKUP_WORKFLOW_ID: "0",
    BACKUP_DISPATCH_LOCK: durableNamespace(
      null,
      "2026-12-07T03:30:00.000Z",
      { "2026-12-08T03:30:00.000Z": { status: "observed", observed_at: 1796740000000 } },
    ),
  };
  let dispatches = 0;
  const fetchImpl = async (url, init = {}) => {
    if (String(url).includes("/actions/workflows/441503108/runs")) {
      return jsonResponse({ workflow_runs: [] });
    }
    if (init.method === "POST") {
      dispatches += 1;
      return new Response(null, { status: 204 });
    }
    return jsonResponse({ workflow_runs: [] });
  };

  const result = await runBackupFallback({
    env: guardedEnv,
    scheduledTime: Date.parse("2026-12-10T22:00:00.000Z"),
    now: Date.parse("2026-12-10T22:00:00.000Z"),
    fetchImpl,
  });

  assert.equal(result.action, "dispatched");
  assert.equal(result.expected_backup_at, "2026-12-09T03:30:00.000Z");
  assert.equal(dispatches, 1);
});

test("an observed dispatch claim completes the active slot instead of remaining pending", async () => {
  const slot = "2026-12-08T03:30:00.000Z";
  const guardedEnv = {
    ...env,
    GITHUB_HOURLY_BACKUP_WORKFLOW_ID: "0",
    BACKUP_DISPATCH_LOCK: durableNamespace(
      slot,
      null,
      { [slot]: { status: "observed", observed_at: 1798900000000 } },
    ),
  };
  const fetchImpl = async () => jsonResponse({ workflow_runs: [] });

  const result = await runBackupFallback({
    env: guardedEnv,
    scheduledTime,
    now: Date.parse("2026-12-08T22:00:00.000Z"),
    fetchImpl,
  });

  assert.equal(result.action, "already_started");
  assert.equal(result.coverage_source, "observed_lock");
});

test("an empty completion cursor scans the seven-day window oldest-first", async () => {
  const priorStates = {};
  for (let day = 2; day <= 7; day += 1) {
    const slot = new Date(Date.UTC(2026, 11, day, 3, 30)).toISOString();
    priorStates[slot] = { status: "observed", observed_at: 1798900000000 };
  }
  const guardedEnv = {
    ...env,
    GITHUB_HOURLY_BACKUP_WORKFLOW_ID: "0",
    BACKUP_DISPATCH_LOCK: durableNamespace(null, null, priorStates),
  };
  let dispatches = 0;
  const fetchImpl = async (url, init = {}) => {
    if (String(url).includes("/actions/workflows/441503108/runs")) {
      return jsonResponse({ workflow_runs: [] });
    }
    if (init.method === "POST") {
      dispatches += 1;
      return new Response(null, { status: 204 });
    }
    return jsonResponse({ workflow_runs: [] });
  };

  const result = await runBackupFallback({
    env: guardedEnv,
    scheduledTime: Date.parse("2026-12-09T04:00:00.000Z"),
    now: Date.parse("2026-12-09T04:00:00.000Z"),
    fetchImpl,
  });

  assert.equal(result.action, "dispatched");
  assert.equal(result.expected_backup_at, "2026-12-08T03:30:00.000Z");
  assert.equal(dispatches, 1);
});

test("a newer completed slot does not hide an older gap in the seven-day catch-up window", async () => {
  const priorStates = {};
  for (let day = 2; day <= 8; day += 1) {
    if (day === 7) continue;
    const slot = new Date(Date.UTC(2026, 11, day, 3, 30)).toISOString();
    priorStates[slot] = { status: "observed", observed_at: 1798900000000 };
  }
  const guardedEnv = {
    ...env,
    GITHUB_HOURLY_BACKUP_WORKFLOW_ID: "0",
    BACKUP_DISPATCH_LOCK: durableNamespace(
      null,
      "2026-12-09T03:30:00.000Z",
      priorStates,
    ),
  };
  let dispatches = 0;
  const fetchImpl = async (url, init = {}) => {
    if (String(url).includes("/actions/workflows/441503108/runs")) {
      return jsonResponse({ workflow_runs: [] });
    }
    if (init.method === "POST") {
      dispatches += 1;
      return new Response(null, { status: 204 });
    }
    return jsonResponse({ workflow_runs: [] });
  };

  const result = await runBackupFallback({
    env: guardedEnv,
    scheduledTime: Date.parse("2026-12-09T22:00:00.000Z"),
    now: Date.parse("2026-12-09T22:00:00.000Z"),
    fetchImpl,
  });

  assert.equal(result.action, "dispatched");
  assert.equal(result.expected_backup_at, "2026-12-07T03:30:00.000Z");
  assert.equal(dispatches, 1);
});

test("authenticated production backup-slot status endpoint is read-only", async () => {
  const slot = "2026-12-08T03:30:00Z";
  const slotId = "2026-12-08T03:30:00.000Z";
  const key = "production-status-test-key-012345678901";
  const namespace = durableNamespace(
    slotId,
    null,
    { [slotId]: { status: "pending", claimed_at: 1798900000000 } },
  );
  const statusEnv = {
    ...env,
    GITHUB_DEFAULT_BRANCH: "main",
    GITHUB_BACKUP_WORKFLOW_ID: "441503108",
    PRODUCTION_PROBE_KEY: key,
    BACKUP_DISPATCH_LOCK: namespace,
  };

  const response = await worker.fetch(new Request("https://worker/__production/backup-slot-status", {
    method: "POST",
    headers: { "Content-Type": "application/json", "x-production-probe-key": key },
    body: JSON.stringify({ slot }),
  }), statusEnv);
  const payload = await response.json();

  assert.equal(response.status, 200);
  assert.equal(payload.ok, true);
  assert.equal(payload.slot, slot);
  assert.equal(payload.dispatch.status, "pending");
  assert.equal(payload.dispatch.claimed_at, 1798900000000);
  assert.equal(payload.active_slot, slotId);
  assert.equal(payload.last_completed_slot, null);
  const unchanged = await namespace.get(namespace.idFromName(slotId)).fetch(
    new Request("https://backup-dispatch-lock/status", { method: "GET" }),
  );
  const unchangedPayload = await unchanged.json();
  assert.equal(unchangedPayload.dispatch.status, "pending");
  assert.equal(unchangedPayload.dispatch.claimed_at, 1798900000000);
});

test("production backup-slot status endpoint rejects missing authentication and invalid slots", async () => {
  const key = "production-status-test-key-012345678901";
  const statusEnv = {
    ...env,
    GITHUB_DEFAULT_BRANCH: "main",
    GITHUB_BACKUP_WORKFLOW_ID: "441503108",
    PRODUCTION_PROBE_KEY: key,
    BACKUP_DISPATCH_LOCK: durableNamespace(),
  };
  const unauthenticated = await worker.fetch(new Request("https://worker/__production/backup-slot-status", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ slot: "2026-12-08T03:30:00Z" }),
  }), statusEnv);
  const invalid = await worker.fetch(new Request("https://worker/__production/backup-slot-status", {
    method: "POST",
    headers: { "Content-Type": "application/json", "x-production-probe-key": key },
    body: JSON.stringify({ slot: "2026-12-08T04:30:00Z" }),
  }), statusEnv);

  assert.equal(unauthenticated.status, 404);
  assert.equal(invalid.status, 400);
});

test("manual pending-claim reconciliation requires separate authentication and explicit confirmation", async () => {
  const slot = "2026-12-08T03:30:00Z";
  const slotId = "2026-12-08T03:30:00.000Z";
  const key = "backup-reconciliation-test-key-0123456789";
  const namespace = durableNamespace(
    slotId,
    "2026-12-07T03:30:00.000Z",
    { [slotId]: { status: "pending", claimed_at: Date.parse("2026-12-08T21:00:00.000Z") } },
  );
  const reconciliationEnv = {
    ...env,
    GITHUB_DEFAULT_BRANCH: "main",
    GITHUB_BACKUP_WORKFLOW_ID: "441503108",
    PRODUCTION_RECONCILIATION_KEY: key,
    BACKUP_DISPATCH_LOCK: namespace,
  };
  const originalNow = Date.now;
  Date.now = () => Date.parse("2026-12-09T22:00:00.000Z");
  try {
    const response = await worker.fetch(new Request("https://worker/__production/release-pending-backup-slot", {
      method: "POST",
      headers: { "Content-Type": "application/json", "x-production-reconciliation-key": key },
      body: JSON.stringify({
        slot,
        confirmation: "I_VERIFIED_NO_MATCHING_GITHUB_RUN_AND_NO_B2_MARKER",
        operator_reason: "Verified GitHub history and B2 marker are both absent.",
      }),
    }), reconciliationEnv);
    const payload = await response.json();

    assert.equal(response.status, 200);
    assert.equal(payload.ok, true);
    assert.equal(payload.released, true);
    assert.equal(payload.slot, slot);

    const slotStatus = await namespace.get(namespace.idFromName(slotId)).fetch(
      new Request("https://backup-dispatch-lock/status", { method: "GET" }),
    );
    const slotPayload = await slotStatus.json();
    const activeResponse = await namespace.get(namespace.idFromName("active-backup-slot")).fetch(
      new Request("https://backup-dispatch-lock/active", { method: "GET" }),
    );
    const activePayload = await activeResponse.json();
    assert.equal(slotPayload.dispatch, null);
    assert.equal(activePayload.active_slot, null);
    assert.equal(activePayload.last_completed_slot, "2026-12-07T03:30:00.000Z");
  } finally {
    Date.now = originalNow;
  }
});

test("manual reconciliation refuses accepted and too-recent pending claims", async () => {
  const slot = "2026-12-08T03:30:00Z";
  const slotId = "2026-12-08T03:30:00.000Z";
  const key = "backup-reconciliation-test-key-0123456789";
  const originalNow = Date.now;
  Date.now = () => Date.parse("2026-12-09T22:00:00.000Z");
  try {
    for (const dispatch of [
      { status: "accepted", accepted_at: Date.parse("2026-12-08T21:00:00.000Z") },
      { status: "pending", claimed_at: Date.parse("2026-12-09T21:50:00.000Z") },
    ]) {
      const namespace = durableNamespace(
        slotId,
        "2026-12-07T03:30:00.000Z",
        { [slotId]: dispatch },
      );
      const reconciliationEnv = {
        ...env,
        GITHUB_DEFAULT_BRANCH: "main",
        GITHUB_BACKUP_WORKFLOW_ID: "441503108",
        PRODUCTION_RECONCILIATION_KEY: key,
        BACKUP_DISPATCH_LOCK: namespace,
      };
      const response = await worker.fetch(new Request("https://worker/__production/release-pending-backup-slot", {
        method: "POST",
        headers: { "Content-Type": "application/json", "x-production-reconciliation-key": key },
        body: JSON.stringify({
          slot,
          confirmation: "I_VERIFIED_NO_MATCHING_GITHUB_RUN_AND_NO_B2_MARKER",
          operator_reason: "Verified GitHub history and B2 marker are both absent.",
        }),
      }), reconciliationEnv);
      assert.equal(response.status, 409);
      const unchanged = await namespace.get(namespace.idFromName(slotId)).fetch(
        new Request("https://backup-dispatch-lock/status", { method: "GET" }),
      );
      const unchangedPayload = await unchanged.json();
      assert.deepEqual(unchangedPayload.dispatch, dispatch);
    }
  } finally {
    Date.now = originalNow;
  }
});

test("manual reconciliation rejects missing secret and incorrect operator confirmation", async () => {
  const slot = "2026-12-08T03:30:00Z";
  const key = "backup-reconciliation-test-key-0123456789";
  const baseEnv = {
    ...env,
    GITHUB_DEFAULT_BRANCH: "main",
    GITHUB_BACKUP_WORKFLOW_ID: "441503108",
    BACKUP_DISPATCH_LOCK: durableNamespace(),
  };
  const request = (secret, confirmation) => worker.fetch(new Request("https://worker/__production/release-pending-backup-slot", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      ...(secret ? { "x-production-reconciliation-key": secret } : {}),
    },
    body: JSON.stringify({
      slot,
      confirmation,
      operator_reason: "Verified GitHub history and B2 marker are both absent.",
    }),
  }), { ...baseEnv, PRODUCTION_RECONCILIATION_KEY: key });

  const missingSecret = await request(null, "I_VERIFIED_NO_MATCHING_GITHUB_RUN_AND_NO_B2_MARKER");
  const wrongConfirmation = await request(key, "RELEASE_THE_LOCK");

  assert.equal(missingSecret.status, 404);
  assert.equal(wrongConfirmation.status, 400);
});


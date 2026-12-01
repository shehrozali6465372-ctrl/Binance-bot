import test from "node:test";
import assert from "node:assert/strict";
import { AnnouncementStore, SCHEMA_SQL } from "../src/store.js";

test("schema is idempotent and enforces exact topic and content uniqueness", () => {
  assert.match(SCHEMA_SQL, /CREATE TABLE IF NOT EXISTS binance_announcement_events/);
  assert.match(SCHEMA_SQL, /content_hash CHAR\(64\) NOT NULL UNIQUE/);
  assert.match(SCHEMA_SQL, /CHECK \(topic = 'com_announcement_en'\)/);
  assert.match(SCHEMA_SQL, /CREATE TABLE IF NOT EXISTS binance_announcement_worker_state/);
});

test("save uses parameterized SQL and reports inserted versus duplicate", async () => {
  const calls = [];
  let eventInsertCount = 0;
  const client = {
    async query(sql, params) {
      calls.push({ sql, params });
      if (sql.includes("INSERT INTO binance_announcement_events")) {
        eventInsertCount += 1;
        return { rowCount: eventInsertCount === 1 ? 1 : 0, rows: [] };
      }
      if (/SELECT\s+id,\s*source_id,\s*observed_at\s+FROM\s+binance_announcement_events/.test(sql)) {
        return { rowCount: 1, rows: [{ id: 7, source_id: "a".repeat(64), observed_at: "2026-11-10T00:00:00.000Z" }] };
      }
      return { rowCount: 0, rows: [] };
    },
    release() {},
  };
  const pool = { async connect() { return client; } };
  const store = new AnnouncementStore(pool);
  const event = {
    sourceId: "a".repeat(64),
    contentHash: "b".repeat(64),
    topic: "com_announcement_en",
    catalogId: "48",
    catalogName: "Listing",
    eventType: "listing",
    title: "A listing",
    body: "body",
    disclaimer: "",
    publisher: "Binance",
    sourceUrl: "https://www.binance.com/en/support/announcement",
    publishedAt: "2026-11-09T23:00:00.000Z",
    observedAt: "2026-11-10T00:00:00.000Z",
    rawPayload: { title: "A listing" },
  };

  assert.equal(await store.save(event), true);
  assert.equal(await store.save(event), false);
  const inserts = calls.filter((call) => call.sql.includes("INSERT INTO binance_announcement_events"));
  assert.match(inserts[0].sql, /ON CONFLICT \(content_hash\) DO NOTHING/);
  assert.equal(inserts[0].params[0], event.sourceId);
  assert.equal(inserts[0].params[13], JSON.stringify(event.rawPayload));
  assert.equal(inserts.length, 2);
  assert.ok(calls.some((call) => call.sql === "COMMIT"));
});

test("worker state updates use a fixed worker identity and bound values", async () => {
  let captured;
  const pool = { async query(sql, params) { captured = { sql, params }; return { rowCount: 1 }; } };
  const store = new AnnouncementStore(pool);
  await store.setState("DEGRADED", { lastError: "test error" });
  assert.match(captured.sql, /'binance-cms-announcements'/);
  assert.equal(captured.params[0], "DEGRADED");
  assert.equal(captured.params[4], "test error");
});


test("runtime initialization checks required table access without executing DDL", async () => {
  const calls = [];
  const pool = { async query(sql) { calls.push(sql); return { rowCount: 0, rows: [] }; } };
  const store = new AnnouncementStore(pool);

  await store.initialize();

  assert.equal(calls.length, 3);
  assert.match(calls[0], /^SELECT id, content_hash, source_id, observed_at FROM binance_announcement_events LIMIT 0$/);
  assert.match(calls[1], /^SELECT worker_name FROM binance_announcement_worker_state LIMIT 0$/);
  assert.match(calls[2], /^SELECT content_hash, observation_id FROM binance_announcement_receipt_observations LIMIT 0$/);
  assert.ok(calls.every((sql) => !/ingestion_receipt|SELECT .*receipt\b/i.test(sql)), "worker startup must not read receipt contents");
  assert.ok(calls.every((sql) => !/\b(CREATE|ALTER|DROP)\b/i.test(sql)));
});


test("runtime grants are least privilege and importer cannot mutate the event ledger", async () => {
  const fs = await import("node:fs/promises");
  const grants = await fs.readFile(new URL("../migrations/001_runtime_role_grants.sql", import.meta.url), "utf8");
  assert.match(grants, /GRANT INSERT, SELECT \(id, content_hash, source_id, observed_at\).*binance_announcement_worker/s);
  assert.match(grants, /GRANT INSERT, SELECT \(content_hash, observation_id\).*binance_announcement_worker/s);
  assert.match(grants, /GRANT SELECT ON TABLE binance_announcement_receipt_observations\s+TO binance_announcement_importer/);
  assert.match(grants, /GRANT SELECT, INSERT, UPDATE ON TABLE binance_announcement_worker_state/s);
  assert.match(grants, /GRANT SELECT ON TABLE binance_announcement_events\s+TO binance_announcement_importer/);
  assert.doesNotMatch(grants, /GRANT (ALL|INSERT|UPDATE|DELETE).*binance_announcement_importer/i);
  assert.doesNotMatch(grants, /GRANT ALL/i);
});

test("event receipt and append-only observation are persisted in one transaction", async () => {
  const calls = [];
  const client = {
    async query(sql, params) {
      calls.push({ sql, params });
      if (sql.includes("INSERT INTO binance_announcement_events")) return { rowCount: 1, rows: [{ id: 7 }] };
      if (/SELECT\s+id,\s*source_id,\s*observed_at\s+FROM\s+binance_announcement_events/.test(sql)) return { rowCount: 1, rows: [{ id: 7, source_id: "a".repeat(64), observed_at: "2026-11-10T00:00:00.000Z" }] };
      if (sql.includes("INSERT INTO binance_announcement_receipt_observations")) return { rowCount: 1, rows: [{ observation_id: params[0] }] };
      return { rowCount: 0, rows: [] };
    },
    release() {},
  };
  const pool = { async connect() { return client; } };
  const store = new AnnouncementStore(pool);
  const event = {
    sourceId: "a".repeat(64), contentHash: "b".repeat(64), topic: "com_announcement_en",
    catalogId: "48", catalogName: "Listing", eventType: "listing", title: "A listing",
    body: "body", disclaimer: "", publisher: "Binance",
    sourceUrl: "https://www.binance.com/en/support/announcement",
    publishedAt: "2026-11-09T23:00:00.000Z", observedAt: "2026-11-10T00:00:00.000Z",
    rawPayload: { title: "A listing" },
  };
  const receipt = { version: 1, authority_id: "binance_announcement_cms", key_id: "cms-v1", payload_hash: "c".repeat(64), signature: "d".repeat(64) };
  assert.equal(await store.save(event, receipt), true);
  const eventInsert = calls.find((call) => call.sql.includes("INSERT INTO binance_announcement_events"));
  const observationInsert = calls.find((call) => call.sql.includes("INSERT INTO binance_announcement_receipt_observations"));
  assert.match(eventInsert.sql, /ingestion_receipt/);
  assert.equal(eventInsert.params[14], JSON.stringify(receipt));
  assert.equal(observationInsert.params[0], receipt.signature);
  assert.equal(observationInsert.params[4], JSON.stringify(receipt));
  assert.ok(calls.some((call) => call.sql === "COMMIT"));
});

test("missing receipt is stored as SQL NULL and never synthesized by the store", async () => {
  const calls = [];
  const client = {
    async query(sql, params) {
      calls.push({ sql, params });
      if (sql.includes("INSERT INTO binance_announcement_events")) return { rowCount: 1, rows: [{ id: 8 }] };
      if (/SELECT\s+id,\s*source_id,\s*observed_at\s+FROM\s+binance_announcement_events/.test(sql)) return { rowCount: 1, rows: [{ id: 8, source_id: "a".repeat(64), observed_at: "2026-11-10T00:00:00.000Z" }] };
      return { rowCount: 0, rows: [] };
    },
    release() {},
  };
  const pool = { async connect() { return client; } };
  const store = new AnnouncementStore(pool);
  const event = {
    sourceId: "a".repeat(64), contentHash: "b".repeat(64), topic: "com_announcement_en",
    catalogId: "48", catalogName: "Listing", eventType: "listing", title: "A listing",
    body: "body", disclaimer: "", publisher: "Binance",
    sourceUrl: "https://www.binance.com/en/support/announcement",
    publishedAt: "2026-11-09T23:00:00.000Z", observedAt: "2026-11-10T00:00:00.000Z",
    rawPayload: { title: "A listing" },
  };
  await store.save(event);
  const eventInsert = calls.find((call) => call.sql.includes("INSERT INTO binance_announcement_events"));
  assert.equal(eventInsert.params[14], null);
  assert.equal(calls.some((call) => call.sql.includes("INSERT INTO binance_announcement_receipt_observations")), false);
});


function receiptReplayHarness({ eventExists = true } = {}) {
  const calls = [];
  const observations = new Set();
  let hasEvent = eventExists;
  let released = false;
  const client = {
    async query(sql, params = []) {
      calls.push({ sql, params });
      if (sql.includes("INSERT INTO binance_announcement_events")) {
        const inserted = !hasEvent;
        hasEvent = true;
        return { rowCount: inserted ? 1 : 0, rows: inserted ? [{ id: 77 }] : [] };
      }
      if (/SELECT\s+id,\s*source_id,\s*observed_at\s+FROM\s+binance_announcement_events/.test(sql)) {
        return { rowCount: 1, rows: [{ id: 77, source_id: "a".repeat(64), observed_at: "2026-11-10T00:00:00.000Z" }] };
      }
      if (sql.includes("INSERT INTO binance_announcement_receipt_observations")) {
        const key = `${params[3]}:${params[0]}`;
        if (observations.has(key)) return { rowCount: 0, rows: [] };
        observations.add(key);
        return { rowCount: 1, rows: [{ observation_id: params[0] }] };
      }
      return { rowCount: 0, rows: [] };
    },
    release() { released = true; },
  };
  return {
    pool: { async connect() { return client; } },
    calls,
    observations,
    get released() { return released; },
  };
}

function replayEvent() {
  return {
    sourceId: "a".repeat(64), contentHash: "b".repeat(64), topic: "com_announcement_en",
    catalogId: "48", catalogName: "Listing", eventType: "listing", title: "A listing",
    body: "body", disclaimer: "", publisher: "Binance",
    sourceUrl: "https://www.binance.com/en/support/announcement",
    publishedAt: "2026-11-09T23:00:00.000Z", observedAt: "2026-11-10T00:00:00.000Z",
    rawPayload: { title: "A listing" },
  };
}

function replayReceipt(signature) {
  return {
    version: 1, authority_id: "binance_announcement_cms", key_id: "cms-v1",
    payload_hash: "c".repeat(64), signature,
  };
}

test("legacy duplicate with NULL receipt appends a receipt observation without updating the event", async () => {
  const harness = receiptReplayHarness({ eventExists: true });
  const store = new AnnouncementStore(harness.pool);
  const event = replayEvent();
  const receipt = replayReceipt("d".repeat(64));

  assert.equal(await store.save(event, receipt), true);
  const eventInsert = harness.calls.find((call) => call.sql.includes("INSERT INTO binance_announcement_events"));
  const observationInsert = harness.calls.find((call) => call.sql.includes("INSERT INTO binance_announcement_receipt_observations"));

  assert.ok(eventInsert, "duplicate replay still attempts the immutable event insert");
  assert.ok(observationInsert, "valid receipt is appended independently of event insertion");
  assert.equal(observationInsert.params[0], receipt.signature, "receipt signature is the stable observation identity");
  assert.equal(observationInsert.params[2], event.sourceId);
  assert.equal(observationInsert.params[3], event.contentHash);
  assert.equal(observationInsert.params[4], JSON.stringify(receipt));
  assert.ok(harness.calls.some((call) => call.sql === "BEGIN"));
  assert.ok(harness.calls.some((call) => call.sql === "COMMIT"));
  assert.equal(harness.calls.some((call) => /UPDATE\s+binance_announcement_events/i.test(call.sql)), false);
  assert.equal(harness.released, true);
});

test("receipt observation replay is idempotent and conflicting receipts remain separately observable", async () => {
  const harness = receiptReplayHarness({ eventExists: true });
  const store = new AnnouncementStore(harness.pool);
  const event = replayEvent();
  const receiptA = replayReceipt("d".repeat(64));
  const receiptB = replayReceipt("e".repeat(64));

  assert.equal(await store.save(event, receiptA), true);
  assert.equal(await store.save(event, receiptA), false, "same observation identity is not appended twice");
  assert.equal(await store.save(event, receiptB), true, "a conflicting receipt is retained as a distinct observation");
  assert.equal(harness.observations.size, 2);
});

test("receipt observation is bound to the exact existing event identity", async () => {
  const harness = receiptReplayHarness({ eventExists: true });
  const originalQuery = harness.pool.connect;
  harness.pool.connect = async () => {
    const client = await originalQuery();
    const original = client.query;
    client.query = async (sql, params) => {
      if (/SELECT\s+id,\s*source_id,\s*observed_at\s+FROM\s+binance_announcement_events/.test(sql)) {
        harness.calls.push({ sql, params });
        return { rowCount: 1, rows: [{ id: 77, source_id: "f".repeat(64), observed_at: "2026-11-10T00:00:00.000Z" }] };
      }
      return original(sql, params);
    };
    return client;
  };
  const store = new AnnouncementStore(harness.pool);

  await assert.rejects(store.save(replayEvent(), replayReceipt("d".repeat(64))), /event identity mismatch/i);
  assert.equal(harness.calls.some((call) => call.sql.includes("INSERT INTO binance_announcement_receipt_observations")), false);
  assert.equal(harness.calls.some((call) => call.sql === "ROLLBACK"), true);
});

test("new receipt observation migration and grants are additive and append-only", async () => {
  const fs = await import("node:fs/promises");
  const migration = await fs.readFile(new URL("../migrations/003_receipt_observations.sql", import.meta.url), "utf8");
  const grants = await fs.readFile(new URL("../migrations/001_runtime_role_grants.sql", import.meta.url), "utf8");

  assert.match(migration, /CREATE TABLE IF NOT EXISTS binance_announcement_receipt_observations/);
  assert.match(migration, /PRIMARY KEY \(content_hash, observation_id\)/);
  assert.match(migration, /INSERT INTO binance_announcement_receipt_observations[\s\S]*FROM binance_announcement_events[\s\S]*ingestion_receipt IS NOT NULL/);
  assert.match(grants, /GRANT INSERT, SELECT \(content_hash, observation_id\).*binance_announcement_worker/s);
  assert.match(grants, /GRANT SELECT ON TABLE binance_announcement_receipt_observations\s+TO binance_announcement_importer/);
  assert.doesNotMatch(grants, /GRANT (UPDATE|DELETE|ALL).*binance_announcement_receipt_observations/i);
});


test("duplicate replay receipt is re-signed against the original stored observed_at", async () => {
  const harness = receiptReplayHarness({ eventExists: true });
  const store = new AnnouncementStore(harness.pool);
  const originalEvent = replayEvent();
  const replay = { ...originalEvent, observedAt: "2026-11-10T00:05:00.000Z" };
  let factoryEvent;
  const receiptFactory = (value) => {
    factoryEvent = value;
    return replayReceipt("e".repeat(64));
  };

  assert.equal(await store.save(replay, replayReceipt("d".repeat(64)), receiptFactory), true);
  assert.equal(factoryEvent.observedAt, originalEvent.observedAt);
  const observation = harness.calls.find((call) => call.sql.includes("INSERT INTO binance_announcement_receipt_observations"));
  assert.equal(observation.params[0], "e".repeat(64));
});

test("duplicate replay with changed observed_at fails closed without a receipt factory", async () => {
  const harness = receiptReplayHarness({ eventExists: true });
  const store = new AnnouncementStore(harness.pool);
  const replay = { ...replayEvent(), observedAt: "2026-11-10T00:05:00.000Z" };

  await assert.rejects(
    store.save(replay, replayReceipt("d".repeat(64))),
    /receipt factory is required/i,
  );
  assert.equal(harness.calls.some((call) => call.sql.includes("INSERT INTO binance_announcement_receipt_observations")), false);
  assert.equal(harness.calls.some((call) => call.sql === "ROLLBACK"), true);
});

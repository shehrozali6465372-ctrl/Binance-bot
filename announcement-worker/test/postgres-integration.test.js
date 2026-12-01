import test from "node:test";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import pg from "pg";
import { AnnouncementStore } from "../src/store.js";
import { RECEIPT_OBSERVATIONS_MIGRATION_SQL } from "../src/migrate.js";
import { createSourceIngestionReceipt, loadReceiptSigningConfig } from "../src/receipts.js";

const { Pool, Client } = pg;
const workerUrl = process.env.POSTGRES_WORKER_URL;
const importerUrl = process.env.POSTGRES_IMPORTER_URL;
const tlsMismatchUrl = process.env.POSTGRES_TLS_MISMATCH_URL;
const migrationUrl = process.env.POSTGRES_MIGRATION_URL;
const enabled = Boolean(workerUrl && importerUrl && tlsMismatchUrl);

function makeEvent() {
  const contentHash = createHash("sha256").update(`integration-${Date.now()}-${Math.random()}`).digest("hex");
  return {
    sourceId: createHash("sha256").update(`source-${contentHash}`).digest("hex"),
    contentHash,
    topic: "com_announcement_en",
    catalogId: "48",
    catalogName: "Integration Test",
    eventType: "test",
    title: "Disposable PostgreSQL integration test",
    body: "Test-only content",
    disclaimer: "",
    publisher: "Binance",
    sourceUrl: "https://www.binance.com/en/support/announcement",
    publishedAt: new Date().toISOString(),
    observedAt: new Date().toISOString(),
    rawPayload: { test: true },
  };
}

test("PostgreSQL roles enforce runtime least privilege over verified TLS", { skip: !enabled }, async () => {
  if (migrationUrl) {
    const migrator = new Pool({ connectionString: migrationUrl, max: 1 });
    try {
      const ledger = await migrator.query(
        "SELECT version, checksum FROM binance_announcement_schema_migrations WHERE version = ANY($1::text[]) ORDER BY version",
        [["001_initial_schema", "002_ingestion_receipts", "003_receipt_observations"]],
      );
      assert.deepEqual(ledger.rows.map((row) => row.version), [
        "001_initial_schema", "002_ingestion_receipts", "003_receipt_observations",
      ]);
      assert.ok(ledger.rows.every((row) => /^[a-f0-9]{64}$/.test(row.checksum.trim())));
    } finally {
      await migrator.end();
    }
  }

  let previousWorkerState = null;
  if (migrationUrl) {
    const migrator = new Pool({ connectionString: migrationUrl, max: 1 });
    try {
      const previous = await migrator.query(
        "SELECT worker_name, status, started_at, last_message_at, last_persisted_at, last_error, updated_at FROM binance_announcement_worker_state WHERE worker_name = $1",
        ["binance-cms-announcements"],
      );
      previousWorkerState = previous.rows[0] ?? null;
    } finally {
      await migrator.end();
    }
  }

  const worker = new Pool({ connectionString: workerUrl, max: 2 });
  const importer = new Pool({ connectionString: importerUrl, max: 1 });
  const testEvents = [];
  try {
    const store = new AnnouncementStore(worker);
    await store.initialize();

    const signingKey = Buffer.from("postgres-integration-cms-receipt-key-32-bytes", "utf8");
    const secondSigningKey = Buffer.from("postgres-integration-cms-second-key-32-bytes", "utf8");
    const receiptConfig = loadReceiptSigningConfig({
      BINANCE_CMS_RECEIPT_HMAC_KEYRING_JSON: JSON.stringify({
        "cms-ci-v1": signingKey.toString("hex"),
        "cms-ci-v2": secondSigningKey.toString("hex"),
      }),
      BINANCE_CMS_RECEIPT_ACTIVE_KEY_ID: "cms-ci-v1",
      BINANCE_CMS_RECEIPT_TRUSTED_KEY_IDS: "cms-ci-v1,cms-ci-v2",
    });

    // Legacy duplicate replay: first persist the event without a receipt,
    // then attach the signed observation without mutating the event row.
    const legacyEvent = makeEvent();
    testEvents.push(legacyEvent);
    const receiptFactory = (receiptEvent) => createSourceIngestionReceipt(receiptEvent, receiptConfig);
    const legacyReceipt = receiptFactory(legacyEvent);
    assert.equal(await store.save(legacyEvent, null), true, "worker inserts a legacy-style NULL-receipt event");
    const replayedEvent = {
      ...legacyEvent,
      observedAt: new Date(Date.parse(legacyEvent.observedAt) + 60_000).toISOString(),
    };
    const replayReceipt = receiptFactory(replayedEvent);
    const concurrentReplay = await Promise.all([
      store.save(replayedEvent, replayReceipt, receiptFactory),
      store.save(replayedEvent, replayReceipt, receiptFactory),
    ]);
    assert.deepEqual(concurrentReplay.sort(), [false, true], "concurrent duplicate replay appends one receipt observation");
    assert.equal(await store.save(replayedEvent, replayReceipt, receiptFactory), false, "same event remains idempotent after timestamp rebinding");

    const legacyImported = await importer.query(
      `SELECT e.content_hash, e.title, o.observation_id, o.receipt,
              COUNT(*) OVER (PARTITION BY e.id) AS observation_count
       FROM binance_announcement_events e
       JOIN binance_announcement_receipt_observations o
         ON o.event_id = e.id AND o.source_id = e.source_id AND o.content_hash = e.content_hash
       WHERE e.content_hash = $1`,
      [legacyEvent.contentHash],
    );
    assert.equal(legacyImported.rowCount, 1, "importer sees one receipt observation for the legacy event");
    assert.equal(legacyImported.rows[0].title, legacyEvent.title);
    assert.equal(legacyImported.rows[0].observation_id.trim(), legacyReceipt.signature);
    assert.equal(Number(legacyImported.rows[0].observation_count), 1);
    assert.deepEqual(legacyImported.rows[0].receipt, legacyReceipt);

    // A distinct receipt for an existing event is appended, not used to
    // rewrite the immutable event-level receipt column. Importers see conflict.
    const immutableEvent = makeEvent();
    testEvents.push(immutableEvent);
    const firstReceipt = createSourceIngestionReceipt(immutableEvent, receiptConfig);
    const secondReceipt = createSourceIngestionReceipt(immutableEvent, {
      activeKeyId: "cms-ci-v2", signingKey: secondSigningKey,
    });
    assert.equal(await store.save(immutableEvent, firstReceipt), true);
    assert.equal(await store.save(immutableEvent, secondReceipt), true);
    const immutableRow = await importer.query(
      "SELECT ingestion_receipt FROM binance_announcement_events WHERE content_hash = $1",
      [immutableEvent.contentHash],
    );
    assert.deepEqual(immutableRow.rows[0].ingestion_receipt, firstReceipt, "event-level receipt remains immutable");
    const conflicts = await importer.query(
      `SELECT observation_id, receipt, COUNT(*) OVER () AS observation_count
       FROM binance_announcement_receipt_observations
       WHERE content_hash = $1 ORDER BY observation_id`,
      [immutableEvent.contentHash],
    );
    assert.equal(conflicts.rowCount, 2, "both conflicting receipt observations remain auditable");
    assert.ok(conflicts.rows.every((row) => Number(row.observation_count) === 2));

    if (migrationUrl) {
      const migrator = new Pool({ connectionString: migrationUrl, max: 1 });
      try {
        await migrator.query(
          "DELETE FROM binance_announcement_receipt_observations WHERE content_hash = $1",
          [immutableEvent.contentHash],
        );
        await migrator.query(RECEIPT_OBSERVATIONS_MIGRATION_SQL);
      } finally {
        await migrator.end();
      }
      const backfilled = await importer.query(
        "SELECT observation_id, receipt FROM binance_announcement_receipt_observations WHERE content_hash = $1",
        [immutableEvent.contentHash],
      );
      assert.equal(backfilled.rowCount, 1, "re-running the additive migration backfills the immutable event receipt");
      assert.equal(backfilled.rows[0].observation_id.trim(), firstReceipt.signature);
      assert.deepEqual(backfilled.rows[0].receipt, firstReceipt);
    }

    await store.setState("LISTENING", { startedAt: new Date().toISOString() });

    await assert.rejects(
      worker.query("SELECT title FROM binance_announcement_events LIMIT 1"),
      /permission denied/i,
      "worker cannot read event payload columns",
    );
    await assert.rejects(
      worker.query("SELECT ingestion_receipt FROM binance_announcement_events LIMIT 1"),
      /permission denied/i,
      "worker cannot read back persisted receipt or event provenance",
    );
    await assert.rejects(
      worker.query("SELECT receipt FROM binance_announcement_receipt_observations LIMIT 1"),
      /permission denied/i,
      "worker cannot read receipt-observation payloads",
    );
    await assert.rejects(
      worker.query("UPDATE binance_announcement_receipt_observations SET inserted_at = NOW()"),
      /permission denied/i,
      "worker cannot update the append-only receipt ledger",
    );
    await assert.rejects(
      worker.query("DELETE FROM binance_announcement_receipt_observations"),
      /permission denied/i,
      "worker cannot delete receipt observations",
    );
    await assert.rejects(
      importer.query("INSERT INTO binance_announcement_receipt_observations (observation_id, event_id, source_id, content_hash, receipt) VALUES ('x', 1, 'x', 'x', '{}'::jsonb)"),
      /permission denied/i,
      "importer cannot write to the receipt ledger",
    );
    await assert.rejects(
      worker.query("CREATE TABLE public.worker_must_not_ddl(id integer)"),
      /permission denied/i,
      "worker cannot create schema objects",
    );
    await assert.rejects(
      importer.query("INSERT INTO binance_announcement_events (source_id, content_hash, topic, catalog_id, catalog_name, event_type, title, body, disclaimer, publisher, source_url, published_at, observed_at, raw_payload) VALUES ('x', 'y', 'com_announcement_en', 'x', 'x', 'x', 'x', '', '', 'Binance', 'https://example.com', NOW(), NOW(), '{}'::jsonb)"),
      /permission denied/i,
      "importer cannot write to the ledger",
    );
  } finally {
    await Promise.all([worker.end(), importer.end()]);
    if (migrationUrl && testEvents.length) {
      const cleanup = new Pool({ connectionString: migrationUrl, max: 1 });
      try {
        for (const event of testEvents) {
          await cleanup.query(
            "DELETE FROM binance_announcement_receipt_observations WHERE content_hash = $1",
            [event.contentHash],
          );
          const deleted = await cleanup.query(
            "DELETE FROM binance_announcement_events WHERE content_hash = $1 RETURNING id",
            [event.contentHash],
          );
          assert.equal(deleted.rowCount, 1, "staging integration fixture is removed");
        }
        if (previousWorkerState) {
          await cleanup.query(
            `INSERT INTO binance_announcement_worker_state
             (worker_name, status, started_at, last_message_at, last_persisted_at, last_error, updated_at)
             VALUES ($1, $2, $3, $4, $5, $6, $7)
             ON CONFLICT (worker_name) DO UPDATE SET
               status = EXCLUDED.status,
               started_at = EXCLUDED.started_at,
               last_message_at = EXCLUDED.last_message_at,
               last_persisted_at = EXCLUDED.last_persisted_at,
               last_error = EXCLUDED.last_error,
               updated_at = EXCLUDED.updated_at`,
            [
              previousWorkerState.worker_name,
              previousWorkerState.status,
              previousWorkerState.started_at,
              previousWorkerState.last_message_at,
              previousWorkerState.last_persisted_at,
              previousWorkerState.last_error,
              previousWorkerState.updated_at,
            ],
          );
        } else {
          await cleanup.query(
            "DELETE FROM binance_announcement_worker_state WHERE worker_name = $1",
            ["binance-cms-announcements"],
          );
        }
      } finally {
        await cleanup.end();
      }
    }
  }

  const wrongHost = new Client({ connectionString: tlsMismatchUrl, connectionTimeoutMillis: 5000 });
  try {
    await assert.rejects(wrongHost.connect(), /certificate|hostname|does not match|altname/i,
      "verify-full rejects a trusted certificate issued for a different hostname");
  } finally {
    await wrongHost.end().catch(() => {});
  }
});

import assert from "node:assert/strict";
import test from "node:test";
import { startAnnouncementWorker, startConfiguredWorker } from "../src/worker.js";

const originalReceiptEnv = Object.fromEntries([
  "BINANCE_CMS_RECEIPT_HMAC_KEYRING_JSON",
  "BINANCE_CMS_RECEIPT_ACTIVE_KEY_ID",
  "BINANCE_CMS_RECEIPT_TRUSTED_KEY_IDS",
].map((name) => [name, process.env[name]]));
const testReceiptKey = Buffer.from("worker-lifecycle-test-key-material-over-32-bytes", "utf8");
process.env.BINANCE_CMS_RECEIPT_HMAC_KEYRING_JSON = JSON.stringify({ "cms-test-v1": testReceiptKey.toString("hex") });
process.env.BINANCE_CMS_RECEIPT_ACTIVE_KEY_ID = "cms-test-v1";
process.env.BINANCE_CMS_RECEIPT_TRUSTED_KEY_IDS = "cms-test-v1";
process.env.PORT = "0";

class FakePool {
  constructor({ failInitialize = false, insertBarrier = null, onInsertStarted = null, failStateUpdates = {} } = {}) {
    this.queries = [];
    this.ended = false;
    this.failInitialize = failInitialize;
    this.insertBarrier = insertBarrier;
    this.onInsertStarted = onInsertStarted;
    this.failStateUpdates = { ...failStateUpdates };
    this.events = new Map();
    this.observations = new Set();
  }

  async connect() {
    return {
      query: (sql, values = []) => this.query(sql, values),
      release() {},
    };
  }

  async query(sql, values = []) {
    this.queries.push({ sql, values });
    if (this.failInitialize && sql.includes("SELECT id, content_hash, source_id, observed_at FROM binance_announcement_events")) {
      throw new Error("offline simulated runtime schema permission failure");
    }
    if (sql.includes("binance_announcement_worker_state")) {
      const state = values[0];
      if ((this.failStateUpdates[state] || 0) > 0) {
        this.failStateUpdates[state] -= 1;
        throw new Error(`offline simulated ${state} state update failure`);
      }
    }
    if (sql.includes("INSERT INTO binance_announcement_events")) {
      this.onInsertStarted?.();
      if (this.insertBarrier) await this.insertBarrier;
      const [sourceId, contentHash] = values;
      const existing = this.events.get(contentHash);
      if (existing) return { rowCount: 0, rows: [] };
      const event = { id: this.queries.length, source_id: sourceId, content_hash: contentHash, observed_at: values[12] };
      this.events.set(contentHash, event);
      return { rowCount: 1, rows: [{ id: event.id }] };
    }
    if (sql.includes("SELECT id, source_id, observed_at") && sql.includes("binance_announcement_events")) {
      const event = this.events.get(values[0]);
      return event
        ? { rowCount: 1, rows: [{ id: event.id, source_id: event.source_id, observed_at: event.observed_at }] }
        : { rowCount: 0, rows: [] };
    }
    if (sql.includes("INSERT INTO binance_announcement_receipt_observations")) {
      const key = `${values[3]}:${values[0]}`;
      if (this.observations.has(key)) return { rowCount: 0, rows: [] };
      this.observations.add(key);
      return { rowCount: 1, rows: [{ observation_id: values[0] }] };
    }
    return { rowCount: 1, rows: [] };
  }

  async end() {
    this.ended = true;
  }
}

class FakeStream {
  constructor() {
    this.listeners = new Map();
    this.unsubscribed = false;
  }

  on(event, callback) {
    if (event !== "message") throw new Error("unsupported stream event");
    this.listeners.set(event, callback);
  }

  emitMessage(message) {
    this.listeners.get("message")?.(message);
  }

  unsubscribe() {
    this.unsubscribed = true;
  }
}

class FakeConnection {
  constructor() {
    this.listeners = new Map();
    this.stream = new FakeStream();
    this.disconnected = false;
    this.pingCount = 0;
    this.onPing = null;
  }

  isConnected() {
    return !this.disconnected;
  }

  pingServer() {
    this.pingCount += 1;
    this.onPing?.();
  }

  comAnnouncementEn() {
    return this.stream;
  }

  on(event, callback) {
    this.listeners.set(event, callback);
  }

  emit(event, ...args) {
    this.listeners.get(event)?.(...args);
  }

  async disconnect() {
    this.disconnected = true;
  }
}

const logger = {
  info() {},
  warn() {},
  error() {},
};

async function startWithFakes({ connectError, poolOptions, shutdownTimeoutMs, heartbeatIntervalMs, heartbeatTimeoutMs, healthServerFactory, publicServiceUrl, keepaliveIntervalMs, fetchImpl } = {}) {
  const pool = new FakePool(poolOptions);
  const connection = new FakeConnection();
  const configuration = {};
  const worker = await startAnnouncementWorker({
    apiKey: "offline-test-key",
    apiSecret: "offline-test-secret",
    databaseUrl: "postgresql://offline.invalid/db?sslmode=verify-full",
    cmsFactory: (value) => {
      Object.assign(configuration, value);
      return {
        websocketStreams: {
          connect: async () => {
            if (connectError) throw connectError;
            return connection;
          },
        },
      };
    },
    poolFactory: (options) => {
      Object.assign(configuration.poolOptions ??= {}, options);
      return pool;
    },
    logger,
    shutdownTimeoutMs,
    heartbeatIntervalMs,
    heartbeatTimeoutMs,
    healthServerFactory,
    publicServiceUrl,
    keepaliveIntervalMs,
    fetchImpl,
  });
  return { worker, pool, connection, configuration, poolOptions: configuration.poolOptions };
}


test("worker starts an injectable health listener and exposes readiness without secrets", async () => {
  const lifecycle = [];
  const healthServerFactory = ({ handler }) => {
    lifecycle.push({ handler });
    return {
      async listen() { lifecycle.push("listen"); },
      async close() { lifecycle.push("close"); },
    };
  };
  const { worker } = await startWithFakes({ healthServerFactory });
  assert.equal(lifecycle[1], "listen");
  const response = await lifecycle[0].handler({ method: "GET", url: "/health" });
  assert.equal(response.statusCode, 200);
  assert.deepEqual(response.body, { status: "ok", service: "binance-cms-announcement-worker" });
  assert.equal(lifecycle[1], "listen");
  await worker.shutdown("test");
  assert.equal(lifecycle.at(-1), "close");
});


test("default health server binds PORT on 0.0.0.0 and responds over HTTP", async () => {
  const { worker } = await startWithFakes();
  const address = worker.healthServer.address();
  assert.equal(address.address, "0.0.0.0");
  const response = await fetch(`http://127.0.0.1:${address.port}/health`);
  assert.equal(response.status, 200);
  assert.deepEqual(await response.json(), { status: "ok", service: "binance-cms-announcement-worker" });
  const missing = await fetch(`http://127.0.0.1:${address.port}/not-health`);
  assert.equal(missing.status, 404);
  await worker.shutdown("test");
});

test("worker rejects malformed public service URLs before starting resources", async () => {
  let poolCreated = false;
  await assert.rejects(startAnnouncementWorker({
    apiKey: "offline-test-key", apiSecret: "offline-test-secret",
    databaseUrl: "postgresql://offline.invalid/db?sslmode=verify-full",
    publicServiceUrl: "http://127.0.0.1:10000/health",
    poolFactory: () => { poolCreated = true; throw new Error("should not start"); },
    logger,
  }), /PUBLIC_SERVICE_URL must be an absolute HTTPS URL/);
  assert.equal(poolCreated, false);
});

test("keepalive sends a real HTTP request to the configured public health URL and stops on shutdown", async () => {
  const requests = [];
  const fetchImpl = async (url, options) => {
    requests.push({ url, options });
    return { ok: true, status: 200 };
  };
  const { worker } = await startWithFakes({
    publicServiceUrl: "https://cms-worker.example.onrender.com/health",
    keepaliveIntervalMs: 5,
    fetchImpl,
  });
  await new Promise((resolve) => setTimeout(resolve, 18));
  assert.ok(requests.length > 0, "keepalive must make an inbound request, not only schedule a timer");
  assert.equal(String(requests[0].url), "https://cms-worker.example.onrender.com/health");
  assert.equal(requests[0].options.method, "GET");
  await worker.shutdown("test");
  const countAtShutdown = requests.length;
  await new Promise((resolve) => setTimeout(resolve, 15));
  assert.equal(requests.length, countAtShutdown, "keepalive must stop on shutdown");
});

test("worker bounds PostgreSQL connection establishment", async () => {
  const { worker, poolOptions } = await startWithFakes();
  assert.equal(poolOptions.connectionTimeoutMillis, 10_000);
  await worker.shutdown();
});

test("worker rejects invalid heartbeat timing before creating a database pool", async () => {
  let poolFactoryCalled = false;
  await assert.rejects(startAnnouncementWorker({
    apiKey: "offline-test-key",
    apiSecret: "offline-test-secret",
    databaseUrl: "postgresql://offline.invalid/db?sslmode=verify-full",
    heartbeatIntervalMs: 0,
    poolFactory: () => { poolFactoryCalled = true; throw new Error("pool must not be created"); },
    logger,
  }), /heartbeatIntervalMs must be between 1 and 2147483647/);
  assert.equal(poolFactoryCalled, false);
});

test("worker sends WebSocket heartbeats and restores LISTENING after a pong", async () => {
  const { worker, pool, connection } = await startWithFakes({ heartbeatIntervalMs: 5, heartbeatTimeoutMs: 20 });
  connection.onPing = () => setImmediate(() => connection.emit("pong"));
  await new Promise((resolve) => setTimeout(resolve, 20));
  assert.ok(connection.pingCount > 0, "worker should actively ping the CMS socket");
  const states = pool.queries
    .filter(({ sql }) => sql.includes("binance_announcement_worker_state"))
    .map(({ values }) => values[0]);
  assert.equal(states.at(-1), "LISTENING", "a successful pong should refresh healthy state");
  await worker.shutdown("test");
});

test("worker marks the CMS stream DEGRADED when heartbeat pong times out", async () => {
  const { worker, pool, connection } = await startWithFakes({ heartbeatIntervalMs: 5, heartbeatTimeoutMs: 5 });
  await new Promise((resolve) => setTimeout(resolve, 40));
  assert.ok(connection.pingCount > 0, "worker should send a ping before waiting for pong");
  const degraded = pool.queries.find(({ sql, values }) =>
    sql.includes("binance_announcement_worker_state") && values[0] === "DEGRADED" &&
    String(values[4] || "").includes("heartbeat pong timeout"),
  );
  assert.ok(degraded, "missing pong should be recorded as DEGRADED with a diagnostic");
  await worker.shutdown("test");
});

test("shutdown stops heartbeat scheduling and cancels an outstanding pong timeout", async () => {
  const { worker, connection, pool } = await startWithFakes({ heartbeatIntervalMs: 5, heartbeatTimeoutMs: 100 });
  await new Promise((resolve) => setTimeout(resolve, 12));
  assert.ok(connection.pingCount > 0);
  await worker.shutdown("test");
  const pingCountAtShutdown = connection.pingCount;
  await new Promise((resolve) => setTimeout(resolve, 15));
  assert.equal(connection.pingCount, pingCountAtShutdown, "no heartbeat should run after shutdown");
  const states = pool.queries
    .filter(({ sql }) => sql.includes("binance_announcement_worker_state"))
    .map(({ values }) => values[0]);
  assert.equal(states.at(-1), "STOPPED");
});

test("heartbeat recovery does not erase an unrelated database degradation", async () => {
  const { worker, pool, connection } = await startWithFakes({
    poolOptions: { failStateUpdates: { RECEIVING: 1 } },
    heartbeatIntervalMs: 5,
    heartbeatTimeoutMs: 20,
  });
  connection.onPing = () => setImmediate(() => connection.emit("pong"));
  connection.stream.emitMessage({
    catalogId: 48,
    catalogName: "New Cryptocurrency Listing",
    publishDate: Date.now(),
    title: "Database failure must remain degraded (DBX)",
    body: "Mock announcement body",
    disclaimer: "",
  });
  await new Promise((resolve) => setTimeout(resolve, 20));
  const latest = pool.queries
    .filter(({ sql }) => sql.includes("binance_announcement_worker_state"))
    .at(-1);
  assert.equal(latest.values[0], "DEGRADED");
  assert.match(latest.values[4], /offline simulated RECEIVING state update failure/);
  await worker.shutdown("test");
});

test("worker consumes a mocked CMS message and shuts down all resources", async () => {
  const { worker, pool, connection, configuration } = await startWithFakes();
  assert.equal(configuration.apiKey, "offline-test-key");
  assert.equal(configuration.apiSecret, "offline-test-secret");

  connection.stream.emitMessage({
    catalogId: 48,
    catalogName: "New Cryptocurrency Listing",
    publishDate: Date.now(),
    title: "Binance will list Example (BTC)",
    body: "Mock announcement body",
    disclaimer: "",
  });
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(
    pool.queries.filter(({ sql }) => sql.includes("INSERT INTO binance_announcement_events")).length,
    1,
  );
  await worker.shutdown("test");
  assert.equal(connection.stream.unsubscribed, true);
  assert.equal(connection.disconnected, true);
  assert.equal(pool.ended, true);
  assert.ok(pool.queries.some(({ values }) => values[0] === "STOPPED"));
});


function deferred() {
  let resolve;
  const promise = new Promise((done) => { resolve = done; });
  return { promise, resolve };
}

test("shutdown drains every accepted message queued behind a delayed database write", async () => {
  const insertBarrier = deferred();
  const firstInsertStarted = deferred();
  const { worker, pool, connection } = await startWithFakes({
    poolOptions: {
      insertBarrier: insertBarrier.promise,
      onInsertStarted: () => firstInsertStarted.resolve(),
    },
  });
  const message = (title) => ({
    catalogId: 48,
    catalogName: "New Cryptocurrency Listing",
    publishDate: Date.now(),
    title,
    body: "Mock announcement body",
    disclaimer: "",
  });

  connection.stream.emitMessage(message("First queued announcement (AAA)"));
  connection.stream.emitMessage(message("Second queued announcement (BBB)"));
  await firstInsertStarted.promise;

  const shutdown = worker.shutdown("SIGTERM");
  connection.stream.emitMessage(message("Must not be accepted after shutdown (CCC)"));
  insertBarrier.resolve();
  await shutdown;

  const persistedCount = pool.queries.filter(({ sql }) =>
    sql.includes("INSERT INTO binance_announcement_events"),
  ).length;
  assert.equal(persistedCount, 2, "both messages accepted before shutdown must persist");
  assert.equal(connection.stream.unsubscribed, true);
  assert.equal(connection.disconnected, true);
  assert.equal(pool.ended, true);
});

test("shutdown timeout leaves the pool open until accepted writes settle", async () => {
  const insertBarrier = deferred();
  const firstInsertStarted = deferred();
  const { worker, pool, connection } = await startWithFakes({
    poolOptions: {
      insertBarrier: insertBarrier.promise,
      onInsertStarted: () => firstInsertStarted.resolve(),
    },
    shutdownTimeoutMs: 10,
  });

  connection.stream.emitMessage({
    catalogId: 48,
    catalogName: "New Cryptocurrency Listing",
    publishDate: Date.now(),
    title: "Delayed announcement (DDD)",
    body: "Mock announcement body",
    disclaimer: "",
  });
  await firstInsertStarted.promise;

  await assert.rejects(worker.shutdown("SIGTERM"), {
    code: "ERR_SHUTDOWN_TIMEOUT",
  });
  assert.equal(connection.stream.unsubscribed, true);
  assert.equal(pool.ended, false, "pool must stay open while an accepted write is in flight");

  insertBarrier.resolve();
  for (let attempt = 0; attempt < 10 && !pool.ended; attempt += 1) {
    await new Promise((resolve) => setImmediate(resolve));
  }
  assert.equal(pool.ended, true, "resources close after the accepted write settles");
});

test("write queue recovers after RECEIVING and DEGRADED state updates both fail", async () => {
  const pool = new FakePool({ failStateUpdates: { RECEIVING: 1, DEGRADED: 1 } });
  const connection = new FakeConnection();
  const worker = await startAnnouncementWorker({
    apiKey: "offline-test-key",
    apiSecret: "offline-test-secret",
    databaseUrl: "postgresql://offline.invalid/db?sslmode=verify-full",
    cmsFactory: () => ({ websocketStreams: { connect: async () => connection } }),
    poolFactory: () => pool,
    logger,
  });

  const message = (symbol) => ({
    catalogId: 48,
    catalogName: "New Cryptocurrency Listing",
    publishDate: Date.now(),
    title: `Recovery announcement (${symbol})`,
    body: "Mock announcement body",
    disclaimer: "",
  });
  connection.stream.emitMessage(message("FIRST"));
  await new Promise((resolve) => setImmediate(resolve));
  connection.stream.emitMessage(message("RECOVERED"));
  await new Promise((resolve) => setImmediate(resolve));
  await new Promise((resolve) => setImmediate(resolve));

  const inserted = pool.queries.filter(({ sql }) => sql.includes("INSERT INTO binance_announcement_events"));
  assert.equal(inserted.length, 1, "the next accepted message must run after the prior callback rejects");
  assert.match(inserted[0].values[6], /RECOVERED/);
  await worker.shutdown("test");
});

test("startup failure after websocket connect disconnects the opened connection", async () => {
  const pool = new FakePool({ failStateUpdates: { LISTENING: 1 } });
  const connection = new FakeConnection();
  await assert.rejects(
    startAnnouncementWorker({
      apiKey: "offline-test-key",
      apiSecret: "offline-test-secret",
      databaseUrl: "postgresql://offline.invalid/db?sslmode=verify-full",
      cmsFactory: () => ({ websocketStreams: { connect: async () => connection } }),
      poolFactory: () => pool,
      logger,
    }),
    /offline simulated LISTENING state update failure/,
  );
  assert.equal(connection.disconnected, true, "startup cleanup must close a socket opened before failure");
  assert.equal(pool.ended, true);
});

test("registers transport error handlers before the SDK handshake and first state write", async () => {
  const pool = new FakePool();
  const connection = new FakeConnection();
  const originalQuery = pool.query.bind(pool);
  pool.query = async (sql, values = []) => {
    if (sql.includes("binance_announcement_worker_state") && values[0] === "LISTENING") {
      assert.ok(connection.listeners.has("error"), "error handler must exist before the first post-connect state write");
    }
    return originalQuery(sql, values);
  };
  let handshakeStarted = false;
  const logEntries = [];
  const testLogger = {
    info(...args) { logEntries.push(args); },
    warn(...args) { logEntries.push(args); },
    error(...args) { logEntries.push(args); },
  };

  const worker = await startAnnouncementWorker({
    apiKey: "offline-test-key",
    apiSecret: "offline-test-secret",
    databaseUrl: "postgresql://offline.invalid/db?sslmode=verify-full",
    cmsFactory: null,
    transportFactory: () => ({
      connection,
      connect: async () => {
        handshakeStarted = true;
        assert.ok(connection.listeners.has("error"), "error handler must exist before the SDK handshake");
        connection.emit("error", Object.assign(
          new Error("Unexpected server response: 451 wss://example.invalid/signed?signature=secret"),
          { statusCode: 451 },
        ));
      },
    }),
    poolFactory: () => pool,
    logger: testLogger,
  });

  assert.equal(handshakeStarted, true);
  await new Promise((resolve) => setImmediate(resolve));
  assert.ok(pool.queries.some(({ sql, values }) => sql.includes("binance_announcement_worker_state") && values[0] === "DEGRADED"));
  assert.equal(JSON.stringify(logEntries).includes("signature=secret"), false, "signed WebSocket URLs must not enter logs");
  assert.equal(JSON.stringify(pool.queries).includes("signature=secret"), false, "signed WebSocket URLs must not enter persisted state");
  await worker.shutdown("test");
});

test("transport errors mark DEGRADED and reconnect open restores LISTENING", async () => {
  const { worker, pool, connection } = await startWithFakes();
  connection.emit("error", new Error("offline simulated socket error"));
  await new Promise((resolve) => setImmediate(resolve));
  assert.ok(pool.queries.some(({ values }) => values[0] === "DEGRADED"));

  connection.emit("open");
  await new Promise((resolve) => setImmediate(resolve));
  const states = pool.queries
    .filter(({ sql }) => sql.includes("binance_announcement_worker_state"))
    .map(({ values }) => values[0]);
  assert.equal(states.at(-1), "LISTENING");
  await worker.shutdown("test");
});

test("failed initial connection records FAILED and closes the database pool", async () => {
  const pool = new FakePool();
  await assert.rejects(
    startAnnouncementWorker({
      apiKey: "offline-test-key",
      apiSecret: "offline-test-secret",
      databaseUrl: "postgresql://offline.invalid/db?sslmode=verify-full",
      cmsFactory: () => ({
        websocketStreams: {
          connect: async () => {
            throw new Error("offline simulated connection failure");
          },
        },
      }),
      poolFactory: () => pool,
      logger,
    }),
    /offline simulated connection failure/,
  );
  assert.ok(pool.queries.some(({ values }) => values[0] === "FAILED"));
  assert.equal(pool.ended, true);
});


test("runtime schema permission failure prevents CMS startup and closes the pool", async () => {
  const pool = new FakePool({ failInitialize: true });
  let cmsFactoryCalled = false;
  await assert.rejects(
    startAnnouncementWorker({
      apiKey: "offline-test-key",
      apiSecret: "offline-test-secret",
      databaseUrl: "postgresql://offline.invalid/db?sslmode=verify-full",
      cmsFactory: () => {
        cmsFactoryCalled = true;
        throw new Error("CMS must not initialize after database failure");
      },
      poolFactory: () => pool,
      logger,
    }),
    /offline simulated runtime schema permission failure/,
  );
  assert.equal(cmsFactoryCalled, false);
  assert.ok(pool.queries.some(({ values }) => values[0] === "FAILED"));
  assert.equal(pool.ended, true);
});


test("worker rejects a database URL without verified TLS before creating a pool", async () => {
  let poolFactoryCalled = false;
  await assert.rejects(startAnnouncementWorker({
    apiKey: "offline-test-key",
    apiSecret: "offline-test-secret",
    databaseUrl: "postgresql://offline.invalid/db",
    poolFactory: () => { poolFactoryCalled = true; throw new Error("pool must not be created"); },
    logger,
  }), /DATABASE_URL must include sslmode=verify-full/);
  assert.equal(poolFactoryCalled, false);
});


test("worker signs and atomically persists a receipt with each normalized CMS event", async () => {
  const { worker, pool, connection } = await startWithFakes();
  connection.stream.emitMessage({
    catalogId: 48, catalogName: "New Cryptocurrency Listing", publishDate: Date.now(),
    title: "Receipt-backed announcement (RCPT)", body: "Mock announcement body", disclaimer: "",
  });
  await new Promise((resolve) => setImmediate(resolve));
  const insert = pool.queries.find(({ sql }) => sql.includes("INSERT INTO binance_announcement_events"));
  assert.ok(insert);
  const receipt = JSON.parse(insert.values[14]);
  assert.equal(receipt.authority_id, "binance_announcement_cms");
  assert.equal(receipt.key_id, "cms-test-v1");
  assert.equal(receipt.version, 1);
  assert.match(receipt.payload_hash, /^[a-f0-9]{64}$/);
  assert.match(receipt.signature, /^[a-f0-9]{64}$/);
  await worker.shutdown("test");
});

test("worker keeps ingesting without a signer but records DEGRADED and stores no receipt", async () => {
  const names = [
    "BINANCE_CMS_RECEIPT_HMAC_KEYRING_JSON",
    "BINANCE_CMS_RECEIPT_ACTIVE_KEY_ID",
    "BINANCE_CMS_RECEIPT_TRUSTED_KEY_IDS",
  ];
  const saved = Object.fromEntries(names.map((name) => [name, process.env[name]]));
  for (const name of names) delete process.env[name];
  try {
    const { worker, pool, connection } = await startWithFakes();
    connection.stream.emitMessage({
      catalogId: 48, catalogName: "New Cryptocurrency Listing", publishDate: Date.now(),
      title: "Unreceipted announcement (UNTR)", body: "Mock announcement body", disclaimer: "",
    });
    await new Promise((resolve) => setImmediate(resolve));
    const insert = pool.queries.find(({ sql }) => sql.includes("INSERT INTO binance_announcement_events"));
    assert.ok(insert);
    assert.equal(insert.values[14], null);
    assert.ok(pool.queries.some(({ sql, values }) =>
      sql.includes("binance_announcement_worker_state") && values[0] === "DEGRADED"
      && String(values[4]).includes("receipt signing is not configured"),
    ));
    await worker.shutdown("test");
  } finally {
    for (const name of names) {
      if (saved[name] === undefined) delete process.env[name];
      else process.env[name] = saved[name];
    }
  }
});

test("partial CMS receipt signing configuration prevents worker resource startup", async () => {
  const names = [
    "BINANCE_CMS_RECEIPT_HMAC_KEYRING_JSON",
    "BINANCE_CMS_RECEIPT_ACTIVE_KEY_ID",
    "BINANCE_CMS_RECEIPT_TRUSTED_KEY_IDS",
  ];
  const saved = Object.fromEntries(names.map((name) => [name, process.env[name]]));
  for (const name of names) delete process.env[name];
  process.env.BINANCE_CMS_RECEIPT_ACTIVE_KEY_ID = "cms-test-v1";
  let poolCreated = false;
  try {
    await assert.rejects(startAnnouncementWorker({
      apiKey: "offline-test-key", apiSecret: "offline-test-secret",
      databaseUrl: "postgresql://offline.invalid/db?sslmode=verify-full",
      poolFactory: () => { poolCreated = true; throw new Error("pool must not be created"); },
      logger,
    }), /CMS receipt signing configuration is incomplete/);
    assert.equal(poolCreated, false);
  } finally {
    for (const name of names) {
      if (saved[name] === undefined) delete process.env[name];
      else process.env[name] = saved[name];
    }
  }
});


test("CMS ingestion is disabled by default while the health endpoint remains available", async () => {
  let workerStarted = false;
  let listenArguments;
  let closed = false;
  let healthHandler;
  const healthServer = {
    async listen(...args) { listenArguments = args; },
    async close() { closed = true; },
  };
  const configured = await startConfiguredWorker({
    env: { PORT: "12345" },
    startWorker: async () => { workerStarted = true; throw new Error("must remain disabled"); },
    healthServerFactory: ({ handler }) => { healthHandler = handler; return healthServer; },
    logger,
  });

  assert.equal(workerStarted, false, "disabled startup must not create a database pool or CMS socket");
  assert.deepEqual(listenArguments, [12345, "0.0.0.0"]);
  assert.deepEqual(healthHandler({ method: "GET", url: "/health" }), {
    statusCode: 200,
    body: { status: "ok", service: "binance-cms-announcement-worker", ingestion: "disabled" },
  });
  assert.equal(configured.ingestionEnabled, false);
  await configured.shutdown("test");
  assert.equal(closed, true);
});

test("CMS ingestion starts only when the explicit enable flag is exactly true", async () => {
  let workerStarted = false;
  const worker = { shutdown: async () => {} };
  const configured = await startConfiguredWorker({
    env: { BINANCE_CMS_INGESTION_ENABLED: "true" },
    startWorker: async () => { workerStarted = true; return worker; },
    logger,
  });

  assert.equal(workerStarted, true);
  assert.equal(configured, worker);
});

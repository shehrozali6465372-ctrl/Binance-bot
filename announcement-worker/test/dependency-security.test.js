import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const lock = JSON.parse(readFileSync(new URL("../package-lock.json", import.meta.url), "utf8"));

function compareVersions(left, right) {
  const a = left.split(".").map(Number);
  const b = right.split(".").map(Number);
  for (let index = 0; index < 3; index += 1) {
    if ((a[index] ?? 0) !== (b[index] ?? 0)) return (a[index] ?? 0) - (b[index] ?? 0);
  }
  return 0;
}

test("locked ws version includes the fixes for the published high-severity DoS advisories", () => {
  const version = lock.packages["node_modules/ws"]?.version;
  assert.equal(typeof version, "string", "ws must be present in the lockfile");
  assert.ok(
    compareVersions(version, "8.23.4") >= 0,
    `ws ${version} is vulnerable; require ws >= 8.23.4`,
  );
});

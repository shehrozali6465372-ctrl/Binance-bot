import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import test from 'node:test';

const packageDir = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const packageJson = JSON.parse(readFileSync(resolve(packageDir, 'package.json'), 'utf8'));
const packageLock = JSON.parse(readFileSync(resolve(packageDir, 'package-lock.json'), 'utf8'));

function isAtLeastVersion(version, minimum) {
  const actual = version.split('.').map(Number);
  const required = minimum.split('.').map(Number);
  for (let i = 0; i < 3; i += 1) {
    if ((actual[i] || 0) > (required[i] || 0)) return true;
    if ((actual[i] || 0) < (required[i] || 0)) return false;
  }
  return true;
}

test('WebSocket dependency is pinned to a patched release', () => {
  assert.equal(packageJson.overrides?.ws, '8.23.4');
  const resolved = Object.entries(packageLock.packages || {}).filter(([path]) =>
    path === 'node_modules/ws' || path.endsWith('/node_modules/ws')
  );
  assert.ok(resolved.length > 0, 'lockfile must contain a resolved ws package');
  for (const [path, pkg] of resolved) {
    assert.ok(isAtLeastVersion(pkg.version, '8.23.4'), `${path} resolves vulnerable ws ${pkg.version}`);
  }
});

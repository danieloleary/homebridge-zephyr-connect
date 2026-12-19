// Install the npm artifact into a disposable prefix and exercise its real settings server.
import assert from 'node:assert/strict';
import { fork, spawnSync } from 'node:child_process';
import { once } from 'node:events';
import { mkdtemp, rm, stat } from 'node:fs/promises';
import { existsSync } from 'node:fs';
import { resolve, join } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';

const archive = resolve(process.argv[2]);
const directory = await mkdtemp('/tmp/zephyr-packed-');
let child;
try {
  const installation = spawnSync(
    'npm',
    ['install', '--prefix', directory, '--no-audit', '--no-fund', '--ignore-scripts', archive],
    { stdio: 'ignore', timeout: 120_000 },
  );
  assert.equal(installation.status, 0, 'packaged npm installation');
  const root = join(directory, 'node_modules', 'homebridge-zephyr-connect');
  child = fork(join(root, 'homebridge-ui', 'server.js'), [], {
    env: { ...process.env, HOMEBRIDGE_STORAGE_PATH: directory },
    stdio: ['ignore', 'ignore', 'ignore', 'ipc'],
  });
  const first = await Promise.race([
    once(child, 'message'),
    delay(10_000).then(() => {
      throw new Error('Settings IPC not ready');
    }),
  ]);
  assert.equal(first[0].action, 'ready');
  let id = 0;
  async function request(path) {
    const requestId = String(++id);
    const response = new Promise((resolve) => {
      const listener = (message) => {
        if (message.action === 'response' && message.payload.requestId === requestId) {
          child.off('message', listener);
          resolve(message.payload.data);
        }
      };
      child.on('message', listener);
    });
    child.send({ action: 'request', requestId, path, body: {} });
    return await Promise.race([
      response,
      delay(8000, undefined, { ref: false }).then(() => {
        throw new Error('Settings IPC timeout');
      }),
    ]);
  }
  assert.equal((await request('/status')).code, 'setup_needed');
  assert.equal((await request('/prepare')).ok, true);
  let status;
  const deadline = Date.now() + 480_000;
  do {
    await delay(500);
    status = await request('/status');
    if (status.job.phase === 'error')
      throw new Error('Packaged preparation failed: ' + status.job.code);
    if (status.job.phase === 'prepared') break;
  } while (Date.now() < deadline);
  assert.equal(status.job.phase, 'prepared');
  assert.equal(status.authorized, false);
  assert.equal(status.code, 'no_account');
  const runtime = join(directory, 'zephyr-connect');
  assert.equal((await stat(runtime)).mode & 0o777, 0o700);
  assert.equal((await stat(join(runtime, 'prepared.json'))).mode & 0o777, 0o600);
  assert.equal(existsSync(join(runtime, 'session.json')), false);
  assert.equal(existsSync(join(runtime, 'hood.sock')), false);
  console.log('Packed UI setup prepared privately; account sign-in is ready.');
} finally {
  if (child) {
    const exited = once(child, 'exit');
    if (child.connected) child.disconnect();
    if (child.exitCode === null) await exited;
  }
  await rm(directory, { recursive: true, force: true });
}

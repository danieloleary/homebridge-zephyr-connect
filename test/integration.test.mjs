import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { mkdtemp, rm } from 'node:fs/promises';
import { join } from 'node:path';
import { test } from 'node:test';
import { HomebridgeAPI } from '../node_modules/homebridge/dist/api.js';
import register from '../dist/index.js';
import { rpc } from '../dist/protocol.js';

test(
  'real Homebridge registration and HAP write over the real Python fixture socket',
  { timeout: 15_000 },
  async (t) => {
    const runtime = await mkdtemp('/tmp/zephyr-wire-');
    const socketPath = join(runtime, 'hood.sock');
    const child = spawn('.venv/bin/python', ['tests/fixture_worker.py', runtime], {
      stdio: ['ignore', 'pipe', 'inherit'],
    });
    const exited = once(child, 'exit');
    t.after(async () => {
      if (child.exitCode === null && child.signalCode === null) child.kill('SIGTERM');
      await exited;
      await rm(runtime, { recursive: true, force: true });
    });
    const ready = await Promise.race([
      once(child.stdout, 'data'),
      exited.then(() => {
        throw new Error('Fixture worker exited');
      }),
    ]);
    assert.match(String(ready[0]), /FIXTURE_READY/);
    const api = new HomebridgeAPI();
    let Platform;
    const registrations = [];
    api.on('registerPlatform', (_alias, constructor) => {
      Platform = constructor;
    });
    api.on('registerPlatformAccessories', (accessories) => registrations.push(...accessories));
    register(api);
    const platform = new Platform(
      { info() {}, warn() {} },
      { platform: 'ZephyrConnect', enabled: true, socketPath },
      api,
    );
    t.after(() => api.emit('shutdown'));
    await platform.refresh();
    assert.equal(registrations.length, 1);
    const fan = registrations[0].getServiceById(api.hap.Service.Fanv2, 'fan');
    const C = api.hap.Characteristic;
    assert.equal(await fan.getCharacteristic(C.RotationSpeed).handleGetRequest(), 33);
    await fan.getCharacteristic(C.RotationSpeed).handleSetRequest(50);
    assert.equal(await fan.getCharacteristic(C.RotationSpeed).handleGetRequest(), 50);
    const observed = await rpc(socketPath, { op: 'status' });
    assert.equal(observed.snapshot.state.fan_speed, 3);
    assert.equal(observed.needs_read, false);
    assert.equal(registrations.length, 1);
  },
);

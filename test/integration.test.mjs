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

test(
  'real HAP request with slow vendor pre-read never dispatches a late setter',
  { timeout: 20_000 },
  async (t) => {
    const runtime = await mkdtemp('/tmp/zephyr-timing-');
    const { readFile } = await import('node:fs/promises');
    const { setTimeout: delay } = await import('node:timers/promises');
    const socketPath = join(runtime, 'hood.sock');
    const child = spawn('.venv/bin/python', ['tests/fixture_worker.py', runtime, 'slow'], {
      stdio: ['ignore', 'pipe', 'ignore'],
    });
    const exited = once(child, 'exit');
    t.after(async () => {
      if (child.exitCode === null && child.signalCode === null) child.kill('SIGTERM');
      await exited;
      await rm(runtime, { recursive: true, force: true });
    });
    await Promise.race([
      once(child.stdout, 'data'),
      exited.then(() => {
        throw new Error('Fixture worker exited');
      }),
    ]);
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
    const accessory = registrations[0];
    const fan = accessory.getServiceById(api.hap.Service.Fanv2, 'fan');
    const characteristic = fan.getCharacteristic(api.hap.Characteristic.RotationSpeed);
    const hap = accessory._associatedHAPAccessory;
    // Address the actual HAP characteristic without publishing any network bridge.
    hap.findServedCharacteristic = () => characteristic;
    const started = performance.now();
    const result = await new Promise((resolve, reject) =>
      hap.handleSetCharacteristics(
        {},
        { characteristics: [{ aid: 1, iid: 2, value: 50 }] },
        (error, response) => (error ? reject(error) : resolve(response)),
      ),
    );
    assert.notEqual(result.characteristics[0].status, 0);
    assert.ok(performance.now() - started < 9000, 'worker must refuse inside the HAP deadline');
    await delay(Math.max(0, 9700 - (performance.now() - started)));
    child.kill('SIGTERM');
    await exited;
    assert.deepEqual(JSON.parse(await readFile(join(runtime, 'fixture-writes.json'), 'utf8')), []);
  },
);

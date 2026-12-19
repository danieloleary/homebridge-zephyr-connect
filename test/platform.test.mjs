import assert from 'node:assert/strict';
import { mkdtemp, chmod, rm } from 'node:fs/promises';
import { createServer } from 'node:net';
import { join } from 'node:path';
import { test } from 'node:test';
import { HomebridgeAPI } from '../node_modules/homebridge/dist/api.js';
import register from '../dist/index.js';
import { discrete, percent } from '../dist/levels.js';
import { rpc } from '../dist/protocol.js';

function snapshot() {
  return {
    schema_version: 1,
    model: 'TEST-600',
    cloud_online: true,
    mqtt_connected: true,
    observed_at: new Date().toISOString(),
    capabilities: {
      max_fan_speed: 6,
      max_light_level: 3,
      max_grease_filter_hours: 60,
      max_charcoal_filter_hours: 200,
    },
    state: {
      fan_speed: 2,
      light_level: 1,
      power_on: true,
      delay_set_s: 0,
      delay_remaining_s: 0,
      grease_used_min: 642,
      grease_life_pct: 82.2,
      charcoal_used_min: 0,
      charcoal_life_pct: 100,
      recirculating: false,
    },
  };
}

async function fixture(t) {
  const directory = await mkdtemp('/tmp/zephyr-hap-');
  const socketPath = join(directory, 'hood.sock');
  const state = snapshot();
  const writes = [];
  const flags = {
    confirm: true,
    available: true,
    controlEnabled: true,
    needsRead: false,
    malformed: false,
    stale: false,
  };
  const server = createServer((socket) => {
    socket.setEncoding('utf8');
    let body = '';
    socket.on('data', (chunk) => {
      body += chunk;
      if (!body.includes('\n')) return;
      const request = JSON.parse(body);
      const isCommand = request.op !== 'status';
      if (isCommand) {
        assert.equal(request.confirm, true);
        writes.push([request.op, request.value]);
        if (flags.confirm) {
          if (request.op === 'fan') state.state.fan_speed = request.value;
          if (request.op === 'light') state.state.light_level = request.value;
          if (request.op === 'delay')
            state.state.delay_set_s = state.state.delay_remaining_s = request.value;
        } else {
          flags.needsRead = true;
        }
      }
      state.observed_at = new Date(Date.now() - (flags.stale ? 180_000 : 0)).toISOString();
      const ok = !isCommand || flags.confirm;
      const result = {
        schema_version: 1,
        ok,
        outcome: isCommand ? (ok ? 'confirmed' : 'uncertain') : 'status',
        available: flags.available,
        control_enabled: flags.controlEnabled,
        needs_read: flags.needsRead,
        written: isCommand,
        confirmed: isCommand && flags.confirm,
        snapshot: state,
        error: ok ? null : 'Uncertain fixture reply',
      };
      socket.end(JSON.stringify(flags.malformed ? { ok: true } : result) + '\n');
    });
  });
  await new Promise((resolve, reject) => server.listen(socketPath, resolve).once('error', reject));
  await chmod(socketPath, 0o600);
  t.after(async () => {
    await new Promise((resolve) => server.close(resolve));
    await rm(directory, { recursive: true, force: true });
  });
  const api = new HomebridgeAPI();
  const registrations = [];
  let constructor;
  api.on('registerPlatform', (alias, platform, name) => {
    assert.equal(name, 'homebridge-zephyr-connect');
    assert.equal(alias, 'ZephyrConnect');
    constructor = platform;
  });
  api.on('registerPlatformAccessories', (accessories) => registrations.push(...accessories));
  register(api);
  const log = { info() {}, warn() {} };
  const makePlatform = (enabled = true) =>
    new constructor(log, { platform: 'ZephyrConnect', enabled, socketPath }, api);
  t.after(() => api.emit('shutdown'));
  return { api, makePlatform, registrations, writes, flags, state, socketPath, directory };
}

test('percentage mappings reject invalid levels and preserve every advertised discrete level', () => {
  for (const max of [1, 2, 3, 6, 10]) {
    for (let level = 0; level <= max; level++)
      assert.equal(discrete(percent(level, max), max), level);
  }
  assert.equal(discrete(1, 6), 1);
  assert.throws(() => discrete(true, 6));
  assert.throws(() => discrete(50, null));
  assert.throws(() => percent(7, 6));
});

test('actual HAP classes expose one accessory and only explicitly requested writes', async (t) => {
  const { api, makePlatform, registrations, writes, flags } = await fixture(t);
  const C = api.hap.Characteristic;
  const S = api.hap.Service;
  const platform = makePlatform();
  await platform.refresh();
  await platform.refresh();
  assert.equal(registrations.length, 1);
  assert.equal(writes.length, 0);
  const accessory = registrations[0];
  const fan = accessory.getServiceById(S.Fanv2, 'fan');
  const light = accessory.getServiceById(S.Lightbulb, 'light');
  const delay = accessory.getServiceById(S.Switch, 'delay');
  const grease = accessory.getServiceById(S.FilterMaintenance, 'grease');
  assert.equal(await fan.getCharacteristic(C.RotationSpeed).handleGetRequest(), 33);
  assert.equal(await light.getCharacteristic(C.Brightness).handleGetRequest(), 33);
  assert.equal(await grease.getCharacteristic(C.FilterLifeLevel).handleGetRequest(), 82);
  assert.equal(grease.testCharacteristic(C.ResetFilterIndication), false);
  assert.equal(accessory.getServiceById(S.FilterMaintenance, 'charcoal'), undefined);
  await fan.getCharacteristic(C.RotationSpeed).handleSetRequest(50);
  await light.getCharacteristic(C.Brightness).handleSetRequest(67);
  await delay.getCharacteristic(C.On).handleSetRequest(true);
  await delay.getCharacteristic(C.On).handleSetRequest(false);
  await fan.getCharacteristic(C.Active).handleSetRequest(C.Active.INACTIVE);
  await light.getCharacteristic(C.On).handleSetRequest(false);
  assert.deepEqual(writes, [
    ['fan', 3],
    ['light', 2],
    ['delay', 300],
    ['delay', 0],
    ['fan', 0],
    ['light', 0],
  ]);
  flags.confirm = false;
  await assert.rejects(fan.getCharacteristic(C.RotationSpeed).handleSetRequest(67));
  await assert.rejects(fan.getCharacteristic(C.Active).handleGetRequest());
  await platform.refresh();
  await assert.rejects(fan.getCharacteristic(C.RotationSpeed).handleSetRequest(67));
  assert.equal(writes.length, 7);
  assert.equal(registrations.length, 1);
});

test('disabled and cached accessories, read-only worker, stale and malformed replies fail closed', async (t) => {
  const { api, makePlatform, registrations, flags, state, writes } = await fixture(t);
  const C = api.hap.Characteristic;
  const S = api.hap.Service;
  const disabled = makePlatform(false);
  await disabled.refresh();
  assert.equal(registrations.length, 0);
  const platform = makePlatform();
  flags.controlEnabled = false;
  await platform.refresh();
  const accessory = registrations[0];
  const fan = accessory.getServiceById(S.Fanv2, 'fan');
  await assert.rejects(fan.getCharacteristic(C.RotationSpeed).handleSetRequest(70));
  assert.equal(writes.length, 0);
  assert.equal(await fan.getCharacteristic(C.RotationSpeed).handleGetRequest(), 33);
  const restored = makePlatform();
  const cached = api.platformAccessory.deserialize(api.platformAccessory.serialize(accessory));
  restored.configureAccessory(cached);
  const cachedFan = cached.getServiceById(S.Fanv2, 'fan');
  await assert.rejects(cachedFan.getCharacteristic(C.Active).handleGetRequest());
  flags.stale = true;
  await restored.refresh();
  await assert.rejects(cachedFan.getCharacteristic(C.Active).handleGetRequest());
  flags.stale = false;
  flags.malformed = true;
  await restored.refresh();
  await assert.rejects(cachedFan.getCharacteristic(C.Active).handleGetRequest());
  flags.malformed = false;
  state.cloud_online = null;
  await restored.refresh();
  await assert.rejects(cachedFan.getCharacteristic(C.Active).handleGetRequest());
});

test('private socket permissions are required before an RPC', async (t) => {
  const { socketPath, writes } = await fixture(t);
  await chmod(socketPath, 0o666);
  await assert.rejects(rpc(socketPath, { op: 'fan', value: 3, confirm: true }));
  assert.equal(writes.length, 0);
});

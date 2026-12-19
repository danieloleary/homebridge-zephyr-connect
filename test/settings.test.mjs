import assert from 'node:assert/strict';
import { fork } from 'node:child_process';
import { createHash } from 'node:crypto';
import { EventEmitter, once } from 'node:events';
import { chmod, mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { PassThrough } from 'node:stream';
import { setTimeout as delay } from 'node:timers/promises';
import { test } from 'node:test';
import { SetupJobs } from '../homebridge-ui/setup-jobs.js';

const email = 'fixture@example.invalid';
const password = 'fixture-private-input';
function fakeChild() {
  const child = new EventEmitter();
  child.stdin = new PassThrough();
  child.stdout = new PassThrough();
  return child;
}

test('settings sends credentials exclusively through stdin and correlates confirmation', () => {
  const child = fakeChild();
  const invocations = [];
  let piped = '';
  child.stdin.on('data', (data) => {
    piped += data;
  });
  const jobs = new SetupJobs('/tmp/zephyr-fixture', {
    prepared: () => true,
    spawn: (...args) => {
      invocations.push(args);
      return child;
    },
  });
  try {
    assert.equal(jobs.authorize({ email, password }).phase, 'signing_in');
    assert.deepEqual(JSON.parse(piped), { email, password });
    assert.doesNotMatch(
      JSON.stringify(invocations) + JSON.stringify(jobs.view()),
      /fixture-private-input|fixture@example.invalid/,
    );
    assert.throws(() => jobs.confirm({ id: 0, confirm: true }));
    child.stdout.write(
      JSON.stringify({
        event: 'choices',
        choices: [{ id: 0, model: 'TEST-600', mac_suffix: '00:00:42', private: password }],
      }) + '\n',
    );
    const { flow, choices } = jobs.view();
    assert.deepEqual(choices, [{ id: 0, model: 'TEST-600', mac_suffix: '00:00:42' }]);
    assert.throws(() => jobs.confirm({ flow: 'old-flow', id: 0, confirm: true }));
    assert.throws(() => jobs.confirm({ flow, id: 1, confirm: true }));
    assert.throws(() => jobs.confirm({ flow, id: 0, confirm: false }));
    jobs.confirm({ flow, id: 0, confirm: true });
    assert.deepEqual(JSON.parse(piped.split('\n')[1]), { id: 0, confirm: true });
    child.stdout.write('{"event":"authorized"}\n');
    child.emit('close', 0);
    assert.deepEqual(jobs.view(), { phase: 'authorized' });
  } finally {
    jobs.close();
  }
});

test('invalid response and cancel avoid saving or accepting a second in-flight action', () => {
  const child = fakeChild();
  const jobs = new SetupJobs('/tmp/zephyr-fixture', { prepared: () => true, spawn: () => child });
  jobs.authorize({ email, password });
  assert.throws(() => jobs.authorize({ email, password }));
  child.stdout.write(`unexpected ${password}\n`);
  child.emit('close', 1);
  assert.deepEqual(jobs.view(), { phase: 'error', code: 'invalid_response' });
  const second = fakeChild();
  jobs.spawn = () => second;
  jobs.authorize({ email, password });
  jobs.cancel();
  second.stdout.write('{"event":"authorized"}\n');
  second.emit('close', 0);
  assert.deepEqual(jobs.view(), { phase: 'idle' });
});

test(
  'real Config UI process IPC validates requests and keeps credentials out of responses and logs',
  { timeout: 20_000 },
  async (t) => {
    const storage = await mkdtemp('/tmp/zephyr-settings-');
    const runtime = join(storage, 'zephyr-connect');
    await mkdir(join(runtime, 'venv', 'bin'), { recursive: true, mode: 0o700 });
    const requirements = await readFile(
      new URL('../zephyr_bridge/requirements.lock', import.meta.url),
    );
    await writeFile(
      join(runtime, 'prepared.json'),
      JSON.stringify({
        requirements_sha256: createHash('sha256').update(requirements).digest('hex'),
      }),
      { mode: 0o600 },
    );
    // A disposable interpreter stand-in exercises the real IPC dispatcher and job
    // process lifecycle without accessing any real vendor or household session.
    const fixture = `#!${process.execPath}
const fs = require('node:fs'); const readline = require('node:readline'); const path = require('node:path');
const root = process.argv[process.argv.indexOf('--runtime')+1]; const file=path.join(root,'session.json');
if(process.argv.includes('sign-out')) { fs.rmSync(file,{force:true}); console.log(JSON.stringify({event:'signed_out'})); process.exit(0); }
const lines=readline.createInterface({input:process.stdin}); let phase=0;
lines.on('line', text=>{const data=JSON.parse(text); if(phase++===0){
  if(data.password==='fixture-wrong'){console.log(JSON.stringify({event:'error',code:'wrong_credentials'}));process.exit(1);}
  if(data.password==='fixture-empty'){console.log(JSON.stringify({event:'error',code:'no_hood'}));process.exit(1);}
  if(data.email!==${JSON.stringify(email)} || data.password!==${JSON.stringify(password)}) process.exit(1);
  console.log(JSON.stringify({event:'choices',choices:[{id:0,model:'TEST-600',mac_suffix:'00:00:42'}]}));
}else {if(data.id!==0 || data.confirm!==true)process.exit(1); fs.writeFileSync(file,'{}',{mode:0o600}); console.log(JSON.stringify({event:'authorized'}));process.exit(0);}});
`;
    const python = join(runtime, 'venv', 'bin', 'python');
    await writeFile(python, fixture, { mode: 0o700 });
    await chmod(python, 0o700);
    const server = fork(new URL('../homebridge-ui/server.js', import.meta.url), [], {
      env: { ...process.env, HOMEBRIDGE_STORAGE_PATH: storage },
      stdio: ['ignore', 'pipe', 'pipe', 'ipc'],
    });
    const exited = once(server, 'exit');
    let logs = '';
    server.stdout.on('data', (chunk) => {
      logs += chunk;
    });
    server.stderr.on('data', (chunk) => {
      logs += chunk;
    });
    t.after(async () => {
      if (server.connected) server.disconnect();
      await exited;
      await rm(storage, { recursive: true, force: true });
    });
    const ready = await once(server, 'message');
    assert.equal(ready[0].action, 'ready');
    let index = 0;
    async function request(path, body = {}) {
      const requestId = String(++index);
      const response = new Promise((resolve) => {
        const listener = (message) => {
          if (message.action === 'response' && message.payload.requestId === requestId) {
            server.off('message', listener);
            resolve(message.payload.data);
          }
        };
        server.on('message', listener);
      });
      server.send({ action: 'request', requestId, path, body });
      return await response;
    }
    async function phase(expected) {
      for (let i = 0; i < 80; i++) {
        const status = await request('/status');
        if (status.job.phase === expected) return status;
        await delay(25);
      }
      assert.fail('Expected settings phase ' + expected);
    }
    assert.equal((await request('/status')).code, 'no_account');
    assert.deepEqual(await request('/unknown-' + password, { password }), {
      ok: false,
      code: 'invalid_request',
    });
    for (const [input, code] of [
      ['fixture-wrong', 'wrong_credentials'],
      ['fixture-empty', 'no_hood'],
    ]) {
      assert.equal((await request('/authorize', { email, password: input })).ok, true);
      assert.equal((await phase('error')).job.code, code);
    }
    assert.equal((await request('/authorize', { email, password })).ok, true);
    const selection = await phase('choose');
    assert.equal(selection.authorized, false);
    assert.equal((await request('/confirm', { id: 0, flow: 'stale', confirm: true })).ok, false);
    assert.equal(
      (await request('/confirm', { id: 0, flow: selection.job.flow, confirm: true })).ok,
      true,
    );
    assert.equal((await phase('authorized')).authorized, true);
    assert.equal((await request('/sign-out', { confirm: false })).ok, false);
    assert.equal((await request('/sign-out', { confirm: true })).ok, true);
    assert.equal((await phase('signed_out')).authorized, false);
    assert.doesNotMatch(
      logs,
      /fixture-private-input|fixture@example.invalid|fixture-wrong|fixture-empty/,
    );
  },
);

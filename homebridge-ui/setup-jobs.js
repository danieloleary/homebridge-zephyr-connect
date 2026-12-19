// The password travels once over a private stdin pipe, never in arguments,
// config, events, child stdout/stderr, exception text or job state.
import { spawn } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { join } from 'node:path';
import {
  ConnectionError,
  ROOT,
  prepared,
  pythonFor,
  safeCode,
  socketFor,
} from '../dist/managed.js';

const ACTIVE = new Set([
  'preparing',
  'signing_in',
  'choose',
  'confirming',
  'signing_out',
  'canceling',
]);

export class SetupJobs {
  constructor(runtime, dependencies = {}) {
    this.runtime = runtime;
    this.spawn = dependencies.spawn || spawn;
    this.prepared = dependencies.prepared || prepared;
    this.state = { phase: 'idle' };
  }

  view() {
    return this.state;
  }

  ensureIdle() {
    if (this.child || ACTIVE.has(this.state.phase)) throw new ConnectionError('busy');
    socketFor(this.runtime);
  }

  prepare() {
    this.ensureIdle();
    this.begin(
      'preparing',
      process.execPath,
      [join(ROOT, 'homebridge-ui', 'prepare.js'), this.runtime],
      480_000,
    );
    return this.view();
  }

  authorize(payload) {
    this.ensureIdle();
    if (!this.prepared(this.runtime)) throw new ConnectionError('setup_needed');
    const { email, password } = payload || {};
    if (
      typeof email !== 'string' ||
      !email.trim() ||
      email.trim().length > 254 ||
      typeof password !== 'string' ||
      !password ||
      password.length > 512
    ) {
      throw new ConnectionError('invalid_request');
    }
    this.begin(
      'signing_in',
      pythonFor(this.runtime),
      ['-E', '-s', '-B', '-m', 'zephyr_bridge.setup', '--runtime', this.runtime, 'authorize'],
      150_000,
    );
    this.child?.stdin.write(JSON.stringify({ email: email.trim(), password }) + '\n');
    return this.view();
  }

  confirm(payload) {
    if (
      this.state.phase !== 'choose' ||
      !this.child ||
      payload?.flow !== this.state.flow ||
      payload?.confirm !== true ||
      !this.state.choices.some(({ id }) => id === payload.id)
    ) {
      throw new ConnectionError('invalid_request');
    }
    this.state = { phase: 'confirming' };
    this.setDeadline(this.child, 45_000);
    this.child.stdin.end(JSON.stringify({ id: payload.id, confirm: true }) + '\n');
    return this.view();
  }

  signOut(payload) {
    this.ensureIdle();
    if (payload?.confirm !== true) throw new ConnectionError('invalid_request');
    this.begin(
      'signing_out',
      pythonFor(this.runtime),
      ['-E', '-s', '-B', '-m', 'zephyr_bridge.setup', '--runtime', this.runtime, 'sign-out'],
      45_000,
    );
    this.child?.stdin.end();
    return this.view();
  }

  begin(phase, binary, args, deadline) {
    this.state = { phase };
    let child;
    try {
      child = this.spawn(binary, args, {
        cwd: ROOT,
        detached: true,
        stdio: ['pipe', 'pipe', 'ignore'],
      });
    } catch {
      this.state = { phase: 'error', code: 'service_error' };
      return;
    }
    this.child = child;
    this.result = undefined;
    this.failure = undefined;
    let buffer = '';
    this.setDeadline(child, deadline);
    child.stdout.setEncoding('utf8');
    child.stdout.on('data', (part) => {
      if (this.child !== child || this.failure) return;
      buffer += part;
      if (Buffer.byteLength(buffer) > 16_384) return this.fail(child, 'invalid_response');
      let end;
      while ((end = buffer.indexOf('\n')) >= 0) {
        const line = buffer.slice(0, end).trim();
        buffer = buffer.slice(end + 1);
        if (line && !this.failure) this.line(child, phase, line);
      }
    });
    child.stdin.on('error', () => {
      /* An auth error can close stdin first. */
    });
    child.once('error', () =>
      this.fail(child, phase === 'preparing' ? 'prepare_failed' : 'service_error'),
    );
    child.once('close', (code) => {
      if (this.child !== child) return;
      clearTimeout(this.timer);
      clearTimeout(this.killTimer);
      this.child = undefined;
      if (this.state.phase === 'canceling') this.state = { phase: 'idle' };
      else if (
        !this.failure &&
        code === 0 &&
        ((this.result === 'prepared' && phase === 'preparing') ||
          (this.result === 'authorized' && this.state.phase === 'confirming') ||
          (this.result === 'signed_out' && phase === 'signing_out'))
      ) {
        this.state = { phase: this.result };
      } else {
        this.state = {
          phase: 'error',
          code: safeCode(
            this.failure || this.result,
            phase === 'preparing' ? 'prepare_failed' : 'service_error',
          ),
        };
      }
    });
  }

  line(child, phase, line) {
    if (phase === 'preparing') {
      this.result = line === 'prepared' ? line : safeCode(line, 'prepare_failed');
      return;
    }
    let message;
    try {
      message = JSON.parse(line);
    } catch {
      return this.fail(child, 'invalid_response');
    }
    if (message?.event === 'choices' && this.state.phase === 'signing_in') {
      const choices = message.choices;
      if (
        !Array.isArray(choices) ||
        choices.length < 1 ||
        choices.length > 20 ||
        choices.some(
          (choice, index) =>
            choice?.id !== index ||
            typeof choice.model !== 'string' ||
            !/^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$/.test(choice.model) ||
            typeof choice.mac_suffix !== 'string' ||
            !/^[0-9A-F]{2}:[0-9A-F]{2}:[0-9A-F]{2}$/.test(choice.mac_suffix),
        )
      ) {
        return this.fail(child, 'invalid_response');
      }
      this.state = {
        phase: 'choose',
        flow: randomUUID(),
        choices: choices.map(({ id, model, mac_suffix }) => ({ id, model, mac_suffix })),
      };
      this.setDeadline(child, 180_000);
    } else if (message?.event === 'authorized' && this.state.phase === 'confirming') {
      this.result = 'authorized';
    } else if (message?.event === 'signed_out' && this.state.phase === 'signing_out') {
      this.result = 'signed_out';
    } else if (message?.event === 'error') {
      this.result = safeCode(message.code);
    } else this.fail(child, 'invalid_response');
  }

  setDeadline(child, duration) {
    clearTimeout(this.timer);
    this.timer = setTimeout(() => this.fail(child, 'timeout'), duration);
    this.timer.unref();
  }

  terminate(child) {
    if (!child) return;
    child.stdin?.destroy();
    if (!child.pid) return;
    try {
      process.kill(-child.pid, 'SIGTERM');
    } catch {
      /* Already exited. */
    }
    // Also reap bootstrap subprocesses if a download/install does not exit on TERM.
    clearTimeout(this.killTimer);
    this.killTimer = setTimeout(() => {
      try {
        process.kill(-child.pid, 'SIGKILL');
      } catch {
        /* Already exited. */
      }
    }, 2500);
  }

  fail(child, code) {
    if (this.child !== child) return;
    this.failure = safeCode(code);
    clearTimeout(this.timer);
    this.terminate(child);
  }

  cancel() {
    if (['confirming', 'signing_out'].includes(this.state.phase)) throw new ConnectionError('busy');
    if (!this.child) this.state = { phase: 'idle' };
    else {
      this.state = { phase: 'canceling' };
      clearTimeout(this.timer);
      this.terminate(this.child);
    }
    return this.view();
  }

  close() {
    clearTimeout(this.timer);
    this.terminate(this.child);
  }
}

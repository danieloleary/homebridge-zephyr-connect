import { spawn } from 'node:child_process';
import type { ChildProcess } from 'node:child_process';
import { createHash } from 'node:crypto';
import { existsSync, lstatSync, readFileSync } from 'node:fs';
import { isAbsolute, join } from 'node:path';
import { freshOnline, rpc } from './protocol.js';

export const ROOT = join(import.meta.dirname, '..');
const LOCK = join(ROOT, 'zephyr_bridge', 'requirements.lock');
const TERMINAL_CODES = new Set([
  'authorization_expired',
  'permission_denied',
  'identity_changed',
  'session_invalid',
  'storage_error',
  'certificate',
]);
const CODES = new Set([
  ...TERMINAL_CODES,
  'setup_needed',
  'python_required',
  'unsupported_host',
  'prepare_failed',
  'no_account',
  'account_not_found',
  'wrong_credentials',
  'account_action_required',
  'no_hood',
  'too_many_hoods',
  'invalid_request',
  'invalid_response',
  'cancelled',
  'busy',
  'network',
  'binding_busy',
  'pending_conflict',
  'service_error',
  'socket_error',
  'invalid_socket',
  'starting',
  'stopped',
  'acknowledgement_failed',
  'ready',
  'hood_offline',
  'hood_unknown',
  'stale',
  'external_setup',
  'timeout',
]);

export class ConnectionError extends Error {
  constructor(readonly code: string) {
    super(code);
  }
}

export function safeCode(code: unknown, fallback = 'service_error'): string {
  return typeof code === 'string' && CODES.has(code) ? code : fallback;
}

export function managedRuntime(storage: string): string {
  if (!isAbsolute(storage)) throw new ConnectionError('storage_error');
  return join(storage, 'zephyr-connect');
}

export function socketFor(runtime: string): string {
  const socket = join(runtime, 'hood.sock');
  if (!isAbsolute(socket) || Buffer.byteLength(socket) >= 104)
    throw new ConnectionError('invalid_socket');
  return socket;
}

export function privateInfo(path: string, kind: 'directory' | 'file') {
  const info = lstatSync(path);
  const uid = process.getuid?.();
  if (
    uid === undefined ||
    info.uid !== uid ||
    (info.mode & 0o077) !== 0 ||
    (kind === 'directory' ? !info.isDirectory() : !info.isFile())
  ) {
    throw new ConnectionError('storage_error');
  }
  return info;
}

function missing(error: unknown): boolean {
  return typeof error === 'object' && error !== null && 'code' in error && error.code === 'ENOENT';
}

export function privateFile(runtime: string, filename: string): boolean {
  try {
    privateInfo(runtime, 'directory');
    privateInfo(join(runtime, filename), 'file');
    return true;
  } catch (error) {
    if (missing(error)) return false;
    throw new ConnectionError('storage_error');
  }
}

function privateJson(runtime: string, filename: string): unknown {
  const path = join(runtime, filename);
  privateInfo(runtime, 'directory');
  if (privateInfo(path, 'file').size > 16_384) throw new ConnectionError('storage_error');
  return JSON.parse(readFileSync(path, 'utf8')) as unknown;
}

export function accountRevision(runtime: string): string | null {
  try {
    const value = privateJson(runtime, 'authorization.json');
    if (
      value &&
      typeof value === 'object' &&
      'revision' in value &&
      typeof value.revision === 'string' &&
      /^[0-9a-f]{32}$/.test(value.revision)
    )
      return value.revision;
  } catch {
    /* A missing or invalid generation denies manual controls. */
  }
  return null;
}

export function pythonFor(runtime: string): string {
  return join(runtime, 'venv', 'bin', 'python');
}

export function prepared(runtime: string): boolean {
  if (!privateFile(runtime, 'prepared.json')) return false;
  try {
    const marker = privateJson(runtime, 'prepared.json');
    const hash = createHash('sha256').update(readFileSync(LOCK)).digest('hex');
    privateInfo(join(runtime, 'venv'), 'directory');
    return (
      !!marker &&
      typeof marker === 'object' &&
      'requirements_sha256' in marker &&
      marker.requirements_sha256 === hash &&
      existsSync(pythonFor(runtime))
    );
  } catch (error) {
    if (error instanceof ConnectionError) throw error;
    return false;
  }
}

function healthCode(runtime: string): string {
  try {
    const health = privateJson(runtime, 'health.json');
    if (health && typeof health === 'object' && 'code' in health)
      return safeCode(health.code, 'stopped');
  } catch (error) {
    if (error instanceof ConnectionError) return error.code;
  }
  return 'stopped';
}

export async function inspectConnection(runtime: string) {
  try {
    const ready = prepared(runtime);
    const authorized = privateFile(runtime, 'session.json');
    const revision = authorized ? accountRevision(runtime) : null;
    const socket = socketFor(runtime);
    let code = !ready ? 'setup_needed' : !authorized ? 'no_account' : healthCode(runtime);
    if (code === 'ready') code = 'starting';
    let reachable = false;
    let reading = null;
    let uncertain = false;
    let pending = null;
    let controlEnabled = false;
    try {
      const result = await rpc(socket, { op: 'recovery_status' });
      if (result.ok && result.outcome === 'status') {
        reachable = true;
        uncertain = result.needs_read;
        pending = result.pending ?? null;
        controlEnabled = result.control_enabled;
        const snapshot = result.snapshot;
        if (snapshot && result.available && freshOnline(snapshot)) {
          reading = snapshot;
          code = 'ready';
        } else if (snapshot?.cloud_online === false) code = 'hood_offline';
        else if (snapshot?.cloud_online == null) code = 'hood_unknown';
        else code = 'stale';
      }
    } catch {
      /* The worker may not yet have started. */
    }
    return {
      prepared: ready,
      authorized,
      code,
      reachable,
      reading,
      uncertain,
      pending,
      controlEnabled,
      revision,
    };
  } catch (error) {
    return {
      prepared: false,
      authorized: false,
      code: error instanceof ConnectionError ? error.code : 'storage_error',
      reachable: false,
      reading: null,
      uncertain: false,
      pending: null,
      controlEnabled: false,
      revision: null,
    };
  }
}

/** Homebridge owns the Python worker. The settings server only prepares or changes its private session. */
export class ManagedWorker {
  private child?: ChildProcess;
  private timer?: NodeJS.Timeout;
  private retryAt = 0;
  private delay = 5_000;
  private warning?: string;
  private stopped = false;

  constructor(
    private readonly runtime: string,
    private readonly allowControl: boolean,
    private readonly controlRevision: string | undefined,
    private readonly warn: (code: string) => void,
  ) {}

  private note(code: string): void {
    if (this.warning === code) return;
    this.warning = code;
    this.warn(code);
  }

  start(): void {
    if (this.stopped || this.timer) return;
    this.tick();
    this.timer = setInterval(() => this.tick(), 3_000);
    this.timer.unref();
  }

  private tick(): void {
    if (this.stopped || this.child || Date.now() < this.retryAt) return;
    try {
      if (!prepared(this.runtime)) return this.note('setup_needed');
      if (!privateFile(this.runtime, 'session.json')) return this.note('no_account');
      const health = healthCode(this.runtime);
      if (TERMINAL_CODES.has(health)) return this.note(health);
      socketFor(this.runtime);
      const args = [
        '-E',
        '-s',
        '-B',
        '-m',
        'zephyr_bridge',
        '--runtime-dir',
        this.runtime,
        'serve',
        '--managed-parent',
        String(process.pid),
      ];
      if (
        this.allowControl &&
        this.controlRevision &&
        accountRevision(this.runtime) === this.controlRevision
      )
        args.push('--allow-control', '--managed-control-revision', this.controlRevision);
      const child = spawn(pythonFor(this.runtime), args, { cwd: ROOT, stdio: 'ignore' });
      this.child = child;
      const started = Date.now();
      const finished = () => {
        if (child !== this.child) return;
        this.child = undefined;
        this.delay = Date.now() - started >= 60_000 ? 5_000 : Math.min(60_000, this.delay * 2);
        this.retryAt = Date.now() + this.delay;
      };
      child.once('error', () => {
        this.note('service_error');
        finished();
      });
      child.once('exit', finished);
      this.warning = undefined;
    } catch (error) {
      this.note(error instanceof ConnectionError ? error.code : 'storage_error');
    }
  }

  stop(): void {
    this.stopped = true;
    clearInterval(this.timer);
    this.child?.kill('SIGTERM');
  }
}

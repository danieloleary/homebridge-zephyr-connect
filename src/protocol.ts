import { randomUUID } from 'node:crypto';
import { lstat } from 'node:fs/promises';
import { createConnection } from 'node:net';
import { dirname, isAbsolute } from 'node:path';
import { z } from 'zod';

export const MAX_AGE_MS = 150_000;
const MAX_RESPONSE_BYTES = 16_384;
const READ_TIMEOUT_MS = 30_000;
const WRITE_TIMEOUT_MS = 8_000;

const level = z.int().nonnegative().nullable();
const positive = z.int().positive().nullable();
const percentage = z.number().min(0).max(100).nullable();

export const snapshotSchema = z.strictObject({
  schema_version: z.literal(1),
  model: z
    .string()
    .min(1)
    .max(64)
    .regex(/^[A-Za-z0-9][A-Za-z0-9 ._-]*$/),
  observed_at: z.iso.datetime({ offset: true }),
  cloud_online: z.boolean().nullable(),
  mqtt_connected: z.boolean(),
  capabilities: z.strictObject({
    max_fan_speed: positive,
    max_light_level: positive,
    max_grease_filter_hours: positive,
    max_charcoal_filter_hours: positive,
  }),
  state: z.strictObject({
    power_on: z.boolean().nullable(),
    fan_speed: level,
    light_level: level,
    delay_remaining_s: level,
    delay_set_s: level,
    grease_used_min: level,
    grease_life_pct: percentage,
    charcoal_used_min: level,
    charcoal_life_pct: percentage,
    recirculating: z.boolean().nullable(),
  }),
});

export const resultSchema = z.strictObject({
  schema_version: z.literal(1),
  ok: z.boolean(),
  outcome: z.enum(['status', 'read', 'confirmed', 'unchanged', 'refused', 'uncertain']),
  available: z.boolean(),
  control_enabled: z.boolean(),
  needs_read: z.boolean(),
  written: z.boolean().nullable(),
  confirmed: z.boolean(),
  snapshot: snapshotSchema.nullable(),
  error: z.string().nullable(),
  pending: z
    .strictObject({
      id: z.string().regex(/^[0-9a-f]{32}$/),
      operation: z.enum(['fan', 'light', 'delay', 'unknown']),
      value: level,
      confirmed: z.boolean(),
    })
    .nullable()
    .optional(),
});

export type Snapshot = z.infer<typeof snapshotSchema>;
export type Result = z.infer<typeof resultSchema>;
export type WriteOperation = 'fan' | 'light' | 'delay';
export type Request =
  | { op: 'status' | 'read' | 'recovery_status' }
  | { op: WriteOperation; value: number; confirm: true }
  | { op: 'acknowledge'; id: string; checked: true };
type WireRequest =
  | Request
  | { op: 'receipt'; id: string }
  | { op: WriteOperation; value: number; confirm: true; id: string };

export function freshOnline(snapshot: Snapshot): boolean {
  const age = Date.now() - Date.parse(snapshot.observed_at);
  return snapshot.cloud_online === true && Number.isFinite(age) && age >= 0 && age <= MAX_AGE_MS;
}

async function requirePrivateSocket(socketPath: string): Promise<void> {
  const uid = process.getuid?.();
  if (uid === undefined || !isAbsolute(socketPath)) throw new Error('Invalid private socket path');
  const [parent, socket] = await Promise.all([lstat(dirname(socketPath)), lstat(socketPath)]);
  if (
    !parent.isDirectory() ||
    !socket.isSocket() ||
    parent.uid !== uid ||
    socket.uid !== uid ||
    (parent.mode & 0o077) !== 0 ||
    (socket.mode & 0o077) !== 0
  ) {
    throw new Error('The worker socket must belong to the current OS user');
  }
}

export function confirms(
  snapshot: Snapshot | null,
  operation: WriteOperation,
  value: number,
): boolean {
  if (!snapshot || !freshOnline(snapshot)) return false;
  if (operation === 'fan') return snapshot.state.fan_speed === value;
  if (operation === 'light') return snapshot.state.light_level === value;
  const remaining = snapshot.state.delay_remaining_s;
  return (
    snapshot.state.delay_set_s === value &&
    remaining !== null &&
    (value === 0 ? remaining === 0 : remaining > 0 && remaining <= value)
  );
}

/** A single write, followed only by a correlated receipt for a confirmed outcome. */
export async function rpc(socketPath: string, request: Request): Promise<Result> {
  const isWrite = 'value' in request;
  const deadline = performance.now() + (isWrite ? WRITE_TIMEOUT_MS : READ_TIMEOUT_MS);
  if (!isWrite) return exchange(socketPath, request, deadline);
  const id = randomUUID().replaceAll('-', '');
  const result = await exchange(socketPath, { ...request, id }, deadline);
  if (result.confirmed && !confirms(result.snapshot, request.op, request.value)) {
    throw new Error('Zephyr response did not confirm the requested setting');
  }
  if (result.confirmed && result.outcome === 'confirmed' && result.needs_read) {
    const receipt = await exchange(socketPath, { op: 'receipt', id }, deadline);
    if (!receipt.ok || receipt.needs_read) throw new Error('Zephyr command receipt unavailable');
    result.needs_read = false;
  }
  return result;
}

async function exchange(
  socketPath: string,
  request: WireRequest,
  deadline: number,
): Promise<Result> {
  await requirePrivateSocket(socketPath);
  const remaining = deadline - performance.now();
  if (remaining <= 0) throw new Error('Zephyr worker timeout');
  return new Promise<Result>((resolve, reject) => {
    const client = createConnection(socketPath);
    let buffer = Buffer.alloc(0);
    const timer = setTimeout(() => client.destroy(new Error('Zephyr worker timeout')), remaining);
    client.once('connect', () => {
      if (performance.now() >= deadline) client.destroy(new Error('Zephyr worker timeout'));
      else client.write(`${JSON.stringify(request)}\n`);
    });
    client.on('data', (chunk: Buffer) => {
      buffer = Buffer.concat([buffer, chunk]);
      if (buffer.length > MAX_RESPONSE_BYTES) {
        client.destroy(new Error('Invalid Zephyr response size'));
        return;
      }
      const end = buffer.indexOf(10);
      if (end < 0) return;
      try {
        const data: unknown = JSON.parse(buffer.subarray(0, end).toString('utf8'));
        if (performance.now() >= deadline) throw new Error('Zephyr worker timeout');
        resolve(resultSchema.parse(data));
        client.destroy();
      } catch {
        client.destroy(new Error('Invalid Zephyr worker response'));
      }
    });
    client.once('error', reject);
    client.once('end', () => reject(new Error('Zephyr worker closed without a response')));
    client.once('close', () => {
      clearTimeout(timer);
      reject(new Error('Zephyr worker disconnected'));
    });
  });
}

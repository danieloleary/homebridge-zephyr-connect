// Run only on a settings request. Use a supported Python already on the host,
// or a hash-pinned portable CPython on supported macOS and Linux hosts.
import { spawn, spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import {
  chmodSync,
  createWriteStream,
  existsSync,
  mkdirSync,
  mkdtempSync,
  renameSync,
  rmSync,
} from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { Readable, Transform } from 'node:stream';
import { pipeline } from 'node:stream/promises';
import { ROOT, ConnectionError, privateInfo, safeCode } from '../dist/managed.js';

// https://github.com/astral-sh/python-build-standalone/releases/tag/20261215
const RELEASE = '20261215';
const VERSION = `3.13.18+${RELEASE}`;
const ASSETS = {
  'aarch64-apple-darwin': '181427362c2020b901e316118aecf7f1c8960a5cba34981c597e2dde35b01793',
  'x86_64-apple-darwin': '7acd7e68e2acfc14a3ef90b9b542083a098cd2a34372827cc3169482b7516391',
  'aarch64-unknown-linux-gnu': 'afa942232391bfac4d2be350fc27cb5d9cff324ec3f1e6c512d7d3d9d59d8737',
  'x86_64-unknown-linux-gnu': 'f047c0214cc4e037b2189b0d48be9e499bb51d8342fe981d4584b2e1414f9740',
  'aarch64-unknown-linux-musl': '53f76acc21552fd4d0476ed83d72d8bb515f2a741ca5af8ede22673e0d75a55f',
  'x86_64-unknown-linux-musl': 'f7290615c5abda1ee1f8a17867354bbc81d9cf4db021d02b3e7c600f88529c3a',
};

function supported(binary) {
  return (
    spawnSync(
      binary,
      [
        '-E',
        '-s',
        '-c',
        'import sys, venv, ensurepip; raise SystemExit(not ((3,12) <= sys.version_info[:2] < (3,15)))',
      ],
      { stdio: 'ignore', timeout: 4_000 },
    ).status === 0
  );
}

function hostTarget() {
  const arch = { arm64: 'aarch64', x64: 'x86_64' }[process.arch];
  if (!arch) throw new ConnectionError('unsupported_host');
  if (process.platform === 'darwin') return `${arch}-apple-darwin`;
  if (process.platform === 'linux') {
    const libc = process.report.getReport().header.glibcVersionRuntime ? 'gnu' : 'musl';
    return `${arch}-unknown-linux-${libc}`;
  }
  throw new ConnectionError('unsupported_host');
}

export async function downloadPython(runtime) {
  const target = hostTarget();
  const digest = ASSETS[target];
  if (!digest) throw new ConnectionError('unsupported_host');
  const folder = join(runtime, `python-${VERSION}-${target}`);
  const binary = join(folder, 'bin', 'python3');
  if (existsSync(folder)) {
    privateInfo(folder, 'directory');
    if (supported(binary)) return binary;
    throw new ConnectionError('prepare_failed');
  }
  const staging = mkdtempSync(join(runtime, '.python-'));
  try {
    const archive = join(staging, 'python.tar.gz');
    const asset = `cpython-${VERSION}-${target}-install_only.tar.gz`;
    const url = `https://github.com/astral-sh/python-build-standalone/releases/download/${RELEASE}/${encodeURIComponent(asset)}`;
    const response = await fetch(url, { signal: AbortSignal.timeout(150_000) });
    if (!response.ok || !response.body) throw new ConnectionError('prepare_failed');
    const hash = createHash('sha256');
    let size = 0;
    await pipeline(
      Readable.fromWeb(response.body),
      new Transform({
        transform(chunk, _encoding, callback) {
          size += chunk.length;
          if (size > 80_000_000) return callback(new ConnectionError('prepare_failed'));
          hash.update(chunk);
          callback(null, chunk);
        },
      }),
      createWriteStream(archive, { flags: 'wx', mode: 0o600 }),
    );
    if (hash.digest('hex') !== digest) throw new ConnectionError('prepare_failed');
    // Only the official, exact verified archive is extracted into a private staging directory.
    if (
      spawnSync(
        'tar',
        ['-xzf', archive, '-C', staging, '--no-same-owner', '--no-same-permissions'],
        { stdio: 'ignore', timeout: 90_000 },
      ).status !== 0
    )
      throw new ConnectionError('prepare_failed');
    const extracted = join(staging, 'python');
    chmodSync(extracted, 0o700);
    if (!supported(join(extracted, 'bin', 'python3'))) throw new ConnectionError('prepare_failed');
    try {
      renameSync(extracted, folder);
    } catch (error) {
      // A second settings window may have published the same verified archive.
      if (!['EEXIST', 'ENOTEMPTY'].includes(error.code)) throw error;
    }
    privateInfo(folder, 'directory');
    if (!supported(binary)) throw new ConnectionError('prepare_failed');
    return binary;
  } finally {
    rmSync(staging, { recursive: true, force: true });
  }
}

async function main(runtime) {
  process.umask(0o077);
  try {
    mkdirSync(runtime, { mode: 0o700 });
  } catch (error) {
    if (error.code !== 'EEXIST') throw error;
  }
  privateInfo(runtime, 'directory');
  const commands = ['python3.14', 'python3.13', 'python3.12', 'python3'];
  const candidates = [
    ...commands,
    ...['/opt/homebrew/bin', '/usr/local/bin', '/usr/bin'].flatMap((dir) =>
      commands.map((name) => join(dir, name)),
    ),
  ];
  const host = candidates.find(supported);
  try {
    await preparePython(host || (await downloadPython(runtime)), runtime);
  } catch (error) {
    if (!host || error.code !== 'python_required') throw error;
    await preparePython(await downloadPython(runtime), runtime);
  }
  process.stdout.write('prepared\n');
}

async function preparePython(python, runtime) {
  const child = spawn(
    python,
    ['-E', '-s', '-B', '-m', 'zephyr_bridge.prepare', '--runtime', runtime],
    {
      cwd: ROOT,
      stdio: ['ignore', 'pipe', 'ignore'],
    },
  );
  let output = '';
  child.stdout.setEncoding('utf8').on('data', (part) => {
    output += part;
    if (output.length > 128) child.kill('SIGTERM');
  });
  const code = await new Promise((resolve) => {
    child.once('error', () => resolve(1));
    child.once('close', resolve);
  });
  const result = output.trim();
  if (code !== 0 || result !== 'prepared')
    throw new ConnectionError(safeCode(result, 'prepare_failed'));
}

if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) {
  try {
    await main(process.argv[2]);
  } catch (error) {
    process.stdout.write(safeCode(error.code, 'prepare_failed') + '\n');
    process.exitCode = 1;
  }
}

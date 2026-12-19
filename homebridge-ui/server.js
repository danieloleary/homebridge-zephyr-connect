import { HomebridgePluginUiServer } from '@homebridge/plugin-ui-utils';
import {
  ConnectionError,
  inspectConnection,
  managedRuntime,
  safeCode,
  socketFor,
} from '../dist/managed.js';
import { rpc } from '../dist/protocol.js';
import { SetupJobs } from './setup-jobs.js';

export class ZephyrSettingsServer extends HomebridgePluginUiServer {
  constructor() {
    super();
    this.paths = new Set();
    const runtime = () => managedRuntime(this.homebridgeStoragePath);
    const jobs = () => (this.jobs ??= new SetupJobs(runtime()));
    this.route('/status', async () => ({
      ...(await inspectConnection(runtime())),
      job: this.jobs?.view() || { phase: 'idle' },
    }));
    this.route('/prepare', () => ({ job: jobs().prepare() }));
    this.route('/authorize', (payload) => ({ job: jobs().authorize(payload) }));
    this.route('/confirm', (payload) => ({ job: jobs().confirm(payload) }));
    this.route('/cancel', () => ({ job: jobs().cancel() }));
    this.route('/sign-out', (payload) => ({ job: jobs().signOut(payload) }));
    this.route('/acknowledge', async (payload) => {
      if (
        payload?.checked !== true ||
        typeof payload.id !== 'string' ||
        !/^[0-9a-f]{32}$/.test(payload.id)
      )
        throw new ConnectionError('invalid_request');
      const result = await rpc(socketFor(runtime()), {
        op: 'acknowledge',
        id: payload.id,
        checked: true,
      });
      if (!result.ok || result.needs_read || !result.available)
        throw new ConnectionError('acknowledgement_failed');
      return { acknowledged: true };
    });
    const stop = () => {
      if (this.closing) return;
      this.closing = true;
      this.jobs?.close();
      process.exitCode = 0;
    };
    process.once('disconnect', stop);
    process.once('SIGTERM', stop);
    process.once('SIGINT', stop);
    this.ready();
  }

  // The pinned utility logs request paths. Only allow our fixed paths into
  // its dispatcher; a malformed or unknown path is never printed or echoed.
  processRequest(request) {
    if (this.paths.has(request.path)) return super.processRequest(request);
    this.send({
      action: 'response',
      payload: {
        requestId: request.requestId,
        success: true,
        data: { ok: false, code: 'invalid_request' },
      },
    });
  }

  route(path, handler) {
    this.paths.add(path);
    this.onRequest(path, async (payload) => {
      try {
        return { ok: true, ...(await handler(payload)) };
      } catch (error) {
        return { ok: false, code: safeCode(error?.code) };
      }
    });
  }
}

new ZephyrSettingsServer();

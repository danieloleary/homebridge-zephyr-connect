(() => {
  const hb = window.homebridge;
  const byId = (id) => document.getElementById(id);
  const text = (id, value) => {
    byId(id).textContent = value;
  };
  const show = (id, visible) => {
    byId(id).hidden = !visible;
  };
  const messages = {
    setup_needed: ['Ready to set up', 'Prepare the private connection to get started.'],
    no_account: ['Connect your account', 'Sign in using your Zephyr Connect app account.'],
    python_required: [
      'Connection needs Python',
      'The Homebridge host needs a supported Python 3.12–3.14 runtime. Try preparing again.',
    ],
    unsupported_host: [
      'Host needs attention',
      'Automatic Python setup is available on supported 64-bit macOS and Linux hosts.',
    ],
    prepare_failed: [
      'Setup could not finish',
      'Check Homebridge internet access and available disk space, then retry Prepare connection.',
    ],
    account_not_found: [
      'Connect account not found',
      'Open the Zephyr Connect app and verify the email. A Zephyr Web Store login is a separate account.',
    ],
    wrong_credentials: [
      'Sign-in rejected',
      'Check your Zephyr Connect app email and password. If you used a Web Store account, use your Connect app account instead.',
    ],
    account_action_required: [
      'Account needs attention',
      'Open Zephyr Connect and finish verification, password reset or additional sign-in steps, then try again.',
    ],
    no_hood: [
      'No hood found',
      'Sign in to the Zephyr Connect app and check that your hood appears on this account.',
    ],
    too_many_hoods: [
      'Hood selection unavailable',
      'This account returned too many hoods to confirm here. Contact support.',
    ],
    authorization_expired: [
      'Reconnect your account',
      'The saved session expired. Sign in again using the Connect app account.',
    ],
    identity_changed: [
      'Check your hood',
      'The saved hood is missing from this account. Check the Connect app, or sign out to connect a different hood.',
    ],
    session_invalid: [
      'Account needs attention',
      'The saved connection could not be read. Sign out and connect your account again.',
    ],
    permission_denied: [
      'Account access paused',
      'Zephyr refused account access. Check the app and reconnect.',
    ],
    certificate: [
      'Secure connection failed',
      'Check the Homebridge host clock and internet connection. If this persists, contact support.',
    ],
    network: [
      'Connection interrupted',
      'Check internet access. Homebridge will retry a temporary outage.',
    ],
    storage_error: [
      'Private storage needs attention',
      'Homebridge could not access the private connection files. Check host storage and permissions.',
    ],
    invalid_socket: [
      'Connection path needs attention',
      'The Homebridge storage location is too long for a local connection.',
    ],
    starting: ['Connecting', 'Homebridge is starting the hood connection.'],
    stopped: [
      'Account saved',
      'Enable the hood, save the settings and restart the Zephyr bridge if prompted.',
    ],
    ready: ['Connected', 'Latest confirmed reading from Zephyr Connect.'],
    hood_offline: ['Hood offline', 'Check the hood’s power and Wi-Fi.'],
    hood_unknown: [
      'Waiting for hood status',
      'Zephyr has yet to report whether the hood is online.',
    ],
    stale: ['Waiting for a fresh reading', 'Homebridge will retry the hood connection.'],
    busy: ['Connection busy', 'Another settings window or the worker is busy. Try again shortly.'],
    acknowledgement_failed: [
      'Controls remain paused',
      'Could not get a fresh reading of the affected setting. Check the hood and try again.',
    ],
    pending_conflict: [
      'Command needs recovery',
      'An earlier unresolved command needs attention. Leave manual controls off until it is reviewed.',
    ],
    binding_busy: [
      'Hood control already in use',
      'Another worker owns control of this hood. Turn off manual controls here or stop the other worker.',
    ],
    cancelled: ['Connection canceled', 'You can try again.'],
    invalid_request: [
      'Check your selection',
      'Enter your Connect credentials or confirm the selected hood.',
    ],
    invalid_response: [
      'Connection unavailable',
      'The local connection returned an unreadable reply. Try again.',
    ],
    timeout: ['Connection timed out', 'Check internet access and try again.'],
    service_error: [
      'Connection unavailable',
      'Try again. If this continues, reopen plugin settings.',
    ],
    socket_error: [
      'Connection unavailable',
      'Homebridge could not reach the plugin settings service.',
    ],
  };
  const message = (code) => messages[code] || messages.service_error;
  let blocks = [];
  let index = 0;
  let legacy = false;
  let status;
  let job = { phase: 'idle' };
  let reconnecting = false;
  let signOutConfirm = false;
  let actionPending = false;
  let errorCode = '';
  let choiceFlow;
  let pendingId;
  let timer;
  let generation = 0;
  let configQueue = Promise.resolve();
  let initialStatus = true;
  let initialized = false;
  const active = () =>
    ['preparing', 'signing_in', 'confirming', 'signing_out', 'canceling'].includes(job.phase);
  const resize = () => requestAnimationFrame(() => hb?.fixScrollHeight?.());

  async function request(path, payload = {}) {
    const result = await hb.request(path, payload);
    if (result?.ok !== true)
      throw { code: Object.hasOwn(messages, result?.code) ? result.code : 'service_error' };
    return result;
  }

  function drawChoices() {
    if (choiceFlow === job.flow) return;
    choiceFlow = job.flow;
    const choices = byId('choices');
    choices.querySelectorAll('label').forEach((label) => label.remove());
    for (const item of job.choices || []) {
      const label = document.createElement('label');
      label.className = 'zm-choice';
      const radio = document.createElement('input');
      radio.type = 'radio';
      radio.name = 'hood-choice';
      radio.value = String(item.id);
      radio.required = true;
      radio.addEventListener('change', render);
      const content = document.createElement('span');
      const title = document.createElement('strong');
      const detail = document.createElement('small');
      title.textContent = item.model;
      detail.textContent = 'Wi-Fi address ends in ' + item.mac_suffix;
      content.append(title, detail);
      label.append(radio, content);
      choices.append(label);
    }
  }

  function drawReading(reading) {
    const age = Date.now() - Date.parse(reading?.observed_at);
    const fresh = reading && age >= 0 && age <= 150_000;
    show('reading-card', Boolean(fresh));
    if (!fresh) return;
    const { state, capabilities } = reading;
    text('reading-model', reading.model);
    text(
      'reading-time',
      age < 60_000 ? 'Updated just now' : `Updated ${Math.floor(age / 60_000)} min ago`,
    );
    const level = (value, max) =>
      value == null || max == null ? 'Unknown' : value === 0 ? 'Off' : `${value} / ${max}`;
    text('reading-fan', level(state.fan_speed, capabilities.max_fan_speed));
    text('reading-light', level(state.light_level, capabilities.max_light_level));
    text(
      'reading-filter',
      state.grease_life_pct == null ? 'Unknown' : `${Math.round(state.grease_life_pct)}%`,
    );
  }

  function render() {
    if (!status || !initialized) return;
    const prepared = status.prepared === true;
    const authorized = status.authorized === true;
    const choosing = job.phase === 'choose';
    const working = active();
    const needsLogin =
      reconnecting ||
      ['authorization_expired', 'permission_denied', 'identity_changed'].includes(status.code);
    const saved = authorized && !needsLogin && status.code !== 'session_invalid';
    const code = legacy ? 'external' : status.code;
    const [title, description] = legacy
      ? ['Existing worker', 'Use the built-in connection to sign in here.']
      : message(code);
    text('status-title', title);
    text('status-description', description);
    byId('connection-status').dataset.tone = [
      'ready',
      'stopped',
      'starting',
      'no_account',
      'setup_needed',
    ].includes(code)
      ? 'normal'
      : 'attention';
    show('legacy-card', legacy);
    show(
      'setup-card',
      !legacy &&
        (!status.reachable ||
          !saved ||
          working ||
          choosing ||
          Boolean(errorCode) ||
          job.phase === 'error'),
    );
    show('account-card', !legacy && authorized && !working && !choosing);
    show('sign-out-panel', signOutConfirm);
    show('prepare-panel', !legacy && !prepared && !working && !choosing);
    show(
      'account-panel',
      !legacy && prepared && (!authorized || needsLogin) && !working && !choosing,
    );
    show('choose-panel', !legacy && choosing);
    show('working-panel', !legacy && working);
    show('success-panel', !legacy && prepared && saved && !working && !choosing);
    for (const [i, id] of ['step-prepare', 'step-account', 'step-enable'].entries()) {
      const step = byId(id);
      const done = [prepared, saved || choosing, saved][i];
      step.dataset.done = String(done);
      step.querySelector('span').textContent = done ? '✓' : String(i + 1);
      if (i === (!prepared ? 0 : !saved && !choosing ? 1 : 2))
        step.setAttribute('aria-current', 'step');
      else step.removeAttribute('aria-current');
    }
    if (working) {
      const titles = {
        preparing: 'Preparing the connection',
        signing_in: 'Finding your hood',
        confirming: 'Saving the connection',
        signing_out: 'Signing out',
        canceling: 'Canceling',
      };
      text('working-heading', titles[job.phase]);
      text(
        'working-message',
        job.phase === 'preparing'
          ? 'Downloading and checking required connection files. Keep this window open.'
          : 'Keep this window open for a moment.',
      );
      show('cancel-work', ['preparing', 'signing_in'].includes(job.phase));
    }
    if (choosing) drawChoices();
    else choiceFlow = undefined;
    const feedback = errorCode || (job.phase === 'error' ? job.code : '');
    show('setup-feedback', Boolean(feedback));
    if (feedback) text('setup-feedback', message(feedback).join('. '));
    for (const id of [
      'prepare',
      'authorize',
      'cancel-work',
      'cancel-choice',
      'confirm-sign-out',
      'reconnect',
      'sign-out',
    ])
      byId(id).disabled = actionPending;
    byId('confirm').disabled =
      actionPending || !document.querySelector('input[name="hood-choice"]:checked');
    show('settings-card', legacy || authorized || !!blocks[index]?.enabled);
    byId('allow-control').disabled =
      !byId('enabled').checked || (!legacy && (!authorized || !status.revision));
    if (!legacy && (!authorized || !status.revision)) byId('allow-control').checked = false;
    show('uncertain-card', !legacy && status.uncertain === true);
    if (pendingId !== status.pending?.id) {
      pendingId = status.pending?.id;
      byId('checked-hood').checked = false;
    }
    text(
      'pending-operation',
      status.pending?.operation ? `Pending change: ${status.pending.operation}` : '',
    );
    byId('acknowledge').disabled =
      actionPending || !status.controlEnabled || !pendingId || !byId('checked-hood').checked;
    drawReading(legacy ? null : status.reading);
    resize();
  }

  function acceptJob(next) {
    if (!next) return;
    const previous = job.phase;
    job = next;
    if (job.phase === 'authorized' && previous !== 'authorized') {
      reconnecting = false;
      signOutConfirm = false;
      byId('enabled').checked = true;
      byId('allow-control').checked = false;
      void updateConfig();
    }
    if (job.phase === 'signed_out' && previous !== 'signed_out') {
      reconnecting = false;
      signOutConfirm = false;
      byId('allow-control').checked = false;
      void updateConfig();
    }
  }

  async function refresh() {
    clearTimeout(timer);
    const revision = ++generation;
    try {
      const result = await request('/status');
      if (revision !== generation) return;
      status = result;
      if (initialStatus && !legacy && blocks[index]?.controlRevision !== status.revision)
        byId('allow-control').checked = false;
      initialStatus = false;
      acceptJob(status.job);
    } catch {
      if (revision !== generation) return;
      errorCode = 'socket_error';
      status ||= { code: 'socket_error', prepared: false, authorized: false };
    }
    render();
    timer = setTimeout(refresh, active() || job.phase === 'choose' ? 600 : 7000);
  }

  async function action(path, payload) {
    if (actionPending) return;
    actionPending = true;
    errorCode = '';
    generation++;
    clearTimeout(timer);
    render();
    try {
      const answer = await request(path, payload);
      acceptJob(answer.job);
    } catch (error) {
      errorCode = Object.hasOwn(messages, error?.code) ? error.code : 'service_error';
    } finally {
      actionPending = false;
      await refresh();
    }
  }

  function updateConfig(save = false) {
    if (!initialized) return Promise.resolve();
    const name = byId('hood-name').value.trim();
    if (!name || name.length > 64) {
      text('save-feedback', 'Enter an accessory name between 1 and 64 characters.');
      return Promise.resolve();
    }
    const current = blocks[index];
    const next = {
      ...current,
      platform: 'ZephyrConnect',
      name,
      enabled: byId('enabled').checked,
      allowControl: byId('allow-control').checked,
    };
    // Only ordinary configuration values are sent; credentials never enter this object.
    if (!legacy) {
      delete next.socketPath;
      if (next.allowControl && status?.revision) next.controlRevision = status.revision;
      else {
        next.allowControl = false;
        delete next.controlRevision;
      }
    }
    delete next.email;
    delete next.password;
    delete next.tokens;
    const updated = blocks.map((block, i) => (i === index ? next : block));
    configQueue = configQueue
      .catch(() => {})
      .then(async () => {
        try {
          await hb.updatePluginConfig(updated);
          blocks = updated;
          if (save) {
            await hb.savePluginConfig();
            text('save-feedback', 'Settings saved. Restart your Zephyr bridge if prompted.');
          } else text('save-feedback', 'Settings ready to save.');
        } catch {
          text('save-feedback', 'Could not save settings. Try again.');
        }
        resize();
      });
    return configQueue;
  }

  async function initialize() {
    if (!hb) {
      text('status-title', 'Open in Homebridge');
      text('status-description', 'Find Zephyr Connect in Homebridge plugin settings.');
      return;
    }
    try {
      blocks = (await hb.getPluginConfig()) || [];
      index = blocks.findIndex((block) => block?.platform === 'ZephyrConnect');
      if (index < 0) {
        index = blocks.length;
        blocks.push({ platform: 'ZephyrConnect' });
      }
      const current = blocks[index];
      legacy = typeof current.socketPath === 'string' && Boolean(current.socketPath);
      byId('hood-name').value = current.name || 'Range hood';
      byId('enabled').checked = current.enabled === true;
      byId('allow-control').checked = legacy
        ? current.allowControl !== false
        : current.allowControl === true;
      initialized = true;
      await refresh();
    } catch {
      text('status-title', 'Settings unavailable');
      text('status-description', 'Close this window and try again.');
    }
  }

  byId('refresh').addEventListener('click', refresh);
  byId('prepare').addEventListener('click', () => action('/prepare', {}));
  byId('account-panel').addEventListener('submit', (event) => {
    event.preventDefault();
    if (actionPending) return;
    const email = byId('email').value;
    const password = byId('password').value;
    byId('email').value = '';
    byId('password').value = '';
    void action('/authorize', { email, password });
  });
  byId('choose-panel').addEventListener('submit', (event) => {
    event.preventDefault();
    const selected = document.querySelector('input[name="hood-choice"]:checked');
    if (selected)
      void action('/confirm', { id: Number(selected.value), flow: job.flow, confirm: true });
  });
  for (const id of ['cancel-work', 'cancel-choice'])
    byId(id).addEventListener('click', () => {
      reconnecting = false;
      void action('/cancel', {});
    });
  byId('reconnect').addEventListener('click', () => {
    reconnecting = true;
    signOutConfirm = false;
    errorCode = '';
    render();
    byId('setup-card').scrollIntoView({ block: 'start' });
  });
  byId('sign-out').addEventListener('click', () => {
    signOutConfirm = true;
    render();
  });
  byId('cancel-sign-out').addEventListener('click', () => {
    signOutConfirm = false;
    render();
  });
  byId('confirm-sign-out').addEventListener('click', () => {
    signOutConfirm = false;
    void action('/sign-out', { confirm: true });
  });
  byId('use-managed').addEventListener('click', () => {
    legacy = false;
    byId('allow-control').checked = false;
    void updateConfig();
    render();
  });
  byId('checked-hood').addEventListener('change', render);
  byId('acknowledge').addEventListener('click', () => {
    if (pendingId && byId('checked-hood').checked)
      void action('/acknowledge', { id: pendingId, checked: true });
  });
  for (const id of ['hood-name', 'enabled', 'allow-control'])
    byId(id).addEventListener('change', () => {
      void updateConfig();
      render();
    });
  byId('save').addEventListener('click', async () => {
    byId('save').disabled = true;
    await updateConfig(true);
    byId('save').disabled = false;
  });
  window.addEventListener('pagehide', () => clearTimeout(timer));
  void initialize();
})();

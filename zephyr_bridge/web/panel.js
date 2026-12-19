'use strict';

const node = (id) => document.getElementById(id);
const text = (id, content) => {
  node(id).textContent = content;
};
const bar = (id, value) => {
  node(id).style.width = `${Math.max(0, Math.min(100, value || 0))}%`;
};
const known = (value) => typeof value === 'number' && Number.isFinite(value);

function level(id, value, maximum) {
  const present = known(value);
  const ranged = present && known(maximum) && maximum > 0;
  text(id, present ? (value === 0 ? 'Off' : `Level ${value}`) : '—');
  text(`${id}-detail`, ranged ? `${value} of ${maximum} levels` : 'Reading unavailable');
  bar(`${id}-bar`, ranged ? (100 * value) / maximum : 0);
}

function timer(state) {
  const seconds = state?.delay_remaining_s;
  if (!known(seconds)) {
    text('timer', '—');
    text('timer-detail', 'Reading unavailable');
    bar('timer-bar', 0);
    return;
  }
  text(
    'timer',
    seconds === 0
      ? 'Off'
      : `${Math.floor(seconds / 60)}m ${String(seconds % 60).padStart(2, '0')}s`,
  );
  text('timer-detail', seconds === 0 ? 'Timer inactive' : 'Remaining');
  bar(
    'timer-bar',
    known(state.delay_set_s) && state.delay_set_s > 0 ? (100 * seconds) / state.delay_set_s : 0,
  );
}

function filter(id, value) {
  text(id, known(value) ? `${Math.round(value)}%` : '—');
  bar(`${id}-bar`, value);
}

function render(result, demo) {
  node('demo').hidden = !demo;
  const snapshot = result.snapshot;
  const observed = snapshot ? new Date(snapshot.observed_at) : null;
  const age = observed ? Date.now() - observed.getTime() : Infinity;
  const available =
    result.ok && result.available && snapshot?.cloud_online === true && age >= 0 && age <= 150000;
  const status = node('status');
  status.className = `status ${available ? 'online' : 'offline'}`;
  status.textContent = available ? 'Online' : 'Unavailable';
  text('model', snapshot?.model || 'No hood state available');
  const timestamp = observed && !Number.isNaN(observed.getTime()) ? observed.toISOString() : null;
  const today = new Date().toISOString().slice(0, 10);
  text(
    'observed',
    timestamp
      ? `${timestamp.slice(0, 10) === today ? '' : timestamp.slice(0, 10) + ' '}${timestamp.slice(11, 19)} UTC`
      : '—',
  );
  if (observed && !Number.isNaN(observed.getTime()))
    node('observed').dateTime = observed.toISOString();
  else node('observed').removeAttribute('datetime');
  const state = available ? snapshot.state : null;
  const caps = available ? snapshot.capabilities : null;
  level('fan', state?.fan_speed, caps?.max_fan_speed);
  level('light', state?.light_level, caps?.max_light_level);
  timer(state);
  filter('grease', state?.grease_life_pct);
  node('charcoal-row').hidden = state?.recirculating !== true;
  filter('charcoal', state?.recirculating === true ? state.charcoal_life_pct : null);
  text(
    'cloud',
    available ? 'Online' : snapshot?.cloud_online === false ? 'Offline' : 'Unavailable',
  );
  text('mqtt', available ? (snapshot.mqtt_connected ? 'Connected' : 'Disconnected') : 'Unknown');
  text(
    'control',
    result.needs_read ? 'Fresh read required' : result.control_enabled ? 'Enabled' : 'Disabled',
  );
  const message = result.needs_read
    ? 'A command is pending or uncertain. Request a fresh read before another command.'
    : !available
      ? result.error ||
        'Fresh online state is unavailable. Refresh status when the worker is ready.'
      : '';
  node('notice').hidden = !message;
  text('notice', message);
}

let refreshing = false;
let isDemo = false;
async function refresh() {
  if (refreshing) return;
  refreshing = true;
  node('refresh').disabled = true;
  try {
    const response = await fetch('/api/status', {
      cache: 'no-store',
      signal: AbortSignal.timeout(5000),
    });
    if (!response.ok) throw new Error('Status unavailable');
    const payload = await response.json();
    isDemo = payload.demo === true;
    render(payload.result, isDemo);
  } catch {
    render(
      { ok: false, available: false, error: 'The local status service is unavailable.' },
      isDemo,
    );
  } finally {
    refreshing = false;
    node('refresh').disabled = false;
  }
}

node('refresh').addEventListener('click', refresh);
void refresh();
setInterval(refresh, 10000);

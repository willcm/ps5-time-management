// Exercise the shipped inline UI against simulated API responses, without a browser or console.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import test from 'node:test';

const html = fs.readFileSync(new URL('../addons/ps5_time_management/templates/index.html', import.meta.url), 'utf8');
const script = html.match(/<script>\s*([\s\S]*?)<\/script>/)[1].split('// Initialize on page load')[0];

function fixture(outcome = 'requested') {
  class Element {
    constructor() {
      this.children = []; this.attributes = {}; this.textContent = ''; this.disabled = false;
      const classes = new Set();
      this.classList = {
        add: c => classes.add(c), remove: c => classes.delete(c), contains: c => classes.has(c),
        toggle: (c, on) => on ? classes.add(c) : classes.delete(c),
      };
    }
    setAttribute(k, v) { this.attributes[k] = v; }
    appendChild(child) { this.children.push(child); }
    replaceChildren() { this.children = []; this.textContent = ''; }
  }
  const elements = new Map();
  const element = id => {
    if (!elements.has(id)) elements.set(id, new Element());
    return elements.get(id);
  };
  const state = {
    power: 'AWAKE', ps5_id: 'console', players: ['Eddie'], tracking_available: true,
    account_health: {}, paused_players: [],
    shutdown: {status: outcome, created_at: '2026-12-13T12:00:00', detail: 'No standby confirmation'},
  };
  const alerts = [];
  const context = vm.createContext({
    document: {getElementById: element, createElement: () => new Element()},
    alert: text => alerts.push(text),
    fetch: async path => {
      if (path === './api/status') return {json: async () => state};
      if (path === './api/shutdown_events') return {json: async () => ({events: [state.shutdown]})};
      if (path === './api/standby') return {json: async () => state.shutdown.status === 'failed'
        ? {success: false, error: 'MQTT rejected command'} : {success: true, status: 'requested'}};
      throw new Error('Unexpected request: ' + path);
    },
  });
  vm.runInContext(script, context);
  return {context, element, state, alerts};
}

test('requested keeps the console awake and disables duplicate requests', async () => {
  const {context, element} = fixture();
  await context.fetchStatus();
  assert.equal(element('standby-toggle').attributes['aria-checked'], 'true');
  assert.equal(element('standby-toggle').disabled, true);
  assert.match(element('shutdown-status').textContent, /waiting for console confirmation/);
});

test('confirmed rest mode updates the power control only from console state', async () => {
  const {context, element, state} = fixture('confirmed');
  state.power = 'STANDBY'; state.players = [];
  await context.fetchStatus();
  assert.equal(element('standby-toggle').attributes['aria-checked'], 'false');
  assert.equal(element('standby-toggle-container').classList.contains('hidden'), true);
  assert.match(element('shutdown-status').textContent, /confirmed by console feedback/);
});

test('failed requests keep awake state and show the failure detail', async () => {
  const {context, element} = fixture('failed');
  await context.fetchStatus();
  assert.equal(element('standby-toggle').attributes['aria-checked'], 'true');
  assert.equal(element('shutdown-status').classList.contains('text-destructive'), true);
  assert.match(element('shutdown-status').textContent, /No standby confirmation/);
});

test('manual accepted request does not optimistically flip the power toggle off', async () => {
  const {context, element, alerts} = fixture();
  await context.fetchStatus();
  await context.toggleStandby();
  assert.equal(element('standby-toggle').attributes['aria-checked'], 'true');
  assert.equal(alerts.length, 0);
  assert.match(element('shutdown-history').children[0].textContent, /requested/);
});

test('manual failure is visible without changing reported console power', async () => {
  const {context, element, alerts} = fixture('failed');
  await context.fetchStatus();
  await context.toggleStandby();
  assert.equal(alerts.length, 1);
  assert.match(alerts[0], /MQTT rejected command/);
  assert.equal(element('standby-toggle').attributes['aria-checked'], 'true');
});

test('affected account shows paused tracking using text rather than HTML', async () => {
  const {context, element, state} = fixture();
  state.account_health = {'Thomas <b>': {message: 'PSN account unavailable', can_track: false}};
  state.paused_players = ['Thomas <b>'];
  await context.fetchStatus();
  assert.match(element('account-health').children[0].textContent,
    /Thomas <b>: PSN account unavailable — time tracking and automatic shutdown paused/);
});

test('legacy audit outcomes are visibly unknown', async () => {
  const {context, element} = fixture('unknown');
  await context.fetchShutdownHistory();
  assert.match(element('shutdown-history').children[0].textContent, /outcome was not recorded/);
});

test('unknown console state is not displayed as powered off', async () => {
  const {context, element, state} = fixture();
  state.power = 'UNKNOWN';
  await context.fetchStatus();
  assert.equal(element('status-badge').textContent, 'PS5 status unavailable');
});

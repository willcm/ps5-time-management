// Execute the shipped Admin UI against controlled responses; no live notifications.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import test from 'node:test';

const html = fs.readFileSync(new URL('../addons/ps5_time_management/templates/admin.html', import.meta.url), 'utf8');
const script = html.match(/<script>\s*([\s\S]*?)<\/script>/)[1];

function fixture({devicesFail = false, testFails = false, target = 'notify.mobile_app_wcm_iphone'} = {}) {
  class Element {
    constructor() { this.value = ''; this.checked = false; this.disabled = false; this.textContent = ''; this.options = []; this.style = {};
      const classes = new Set(); this.classList = {add: c => classes.add(c), remove: c => classes.delete(c), contains: c => classes.has(c)}; }
    addEventListener() {}
    replaceChildren(...items) { this.options = items; }
    add(item) { this.options.push(item); }
    get value() { return this._value; }
    set value(value) { this._value = String(value); }
  }
  const elements = new Map(), calls = [];
  const element = id => { if (!elements.has(id)) elements.set(id, new Element()); return elements.get(id); };
  const context = vm.createContext({document: {getElementById: element}, window: {addEventListener() {}},
    Option: class { constructor(text, value) { this.text = text; this.value = value; } }, console,
    alert: text => { throw Error(text); },
    fetch: async (url, options = {}) => {
      calls.push({url, options});
      if (url === './api/admin/settings') return {ok: true, json: async () => options.method === 'POST' ? {status: 'success'} : {
        default_daily_limit_minutes: 0, warning_before_shutdown_minutes: 0, enable_auto_shutdown: true, notification_target: target}};
      if (url === './api/admin/notification-targets') return {ok: !devicesFail, json: async () => devicesFail
        ? {error: 'Home Assistant unavailable'} : {targets: [{id: 'notify.mobile_app_wcm_iphone', name: 'WCM iPhone'}]}};
      if (url === './api/admin/notification-test') return {ok: !testFails, json: async () => testFails ? {error: 'Delivery failed'} : {status: 'success'}};
      throw Error(url);
    }});
  vm.runInContext(script, context);
  vm.runInContext('animateSaveButton = (button, done) => done()', context);
  return {context, element, calls};
}

test('loads device selection and preserves valid zero settings', async () => {
  const {context, element} = fixture(); await context.loadGlobalSettings();
  assert.equal(element('notification-target').value, 'notify.mobile_app_wcm_iphone');
  assert.equal(element('default-daily-limit').value, '0');
  assert.equal(element('warning-time').value, '0');
  assert.equal(element('test-notification-btn').disabled, false);
});
test('failed device lookup preserves saved target visibly', async () => {
  const {context, element} = fixture({devicesFail: true}); await context.loadGlobalSettings();
  assert.equal(element('notification-target').value, 'notify.mobile_app_wcm_iphone');
  assert.match(element('notification-device-status').textContent, /preserved/);
});
test('unsaved selection disables test and saving Off persists', async () => {
  const {context, element, calls} = fixture(); await context.loadGlobalSettings();
  element('notification-target').value = ''; context.checkGlobalSettingsChanged();
  assert.equal(element('test-notification-btn').disabled, true);
  await context.saveGlobalSettings();
  const save = calls.find(c => c.options.method === 'POST');
  assert.equal(JSON.parse(save.options.body).notification_target, '');
  assert.equal(element('save-global-settings-btn').classList.contains('hidden'), true);
});
test('test reports acceptance without promising phone receipt', async () => {
  const {context, element} = fixture(); await context.loadGlobalSettings(); await context.testNotification();
  assert.match(element('notification-test-status').textContent, /Home Assistant accepted/);
  assert.equal(element('test-notification-btn').disabled, false);
});
test('test failure remains visible', async () => {
  const {context, element} = fixture({testFails: true}); await context.loadGlobalSettings(); await context.testNotification();
  assert.equal(element('notification-test-status').textContent, 'Delivery failed');
});

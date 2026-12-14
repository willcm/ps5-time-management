// Execute the shipped Admin UI against controlled responses; no live notifications.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import test from 'node:test';

const html = fs.readFileSync(new URL('../addons/ps5_time_management/templates/admin.html', import.meta.url), 'utf8');
const script = html.match(/<script>\s*([\s\S]*?)<\/script>/)[1];

function fixture({devicesFail = false, testFails = false, target = 'notify.mobile_app_wcm_iphone',
  spokenTarget = 'media_player.test_speaker', spokenEngine = 'tts.test_voice', spokenUnavailable = false} = {}) {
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
        default_daily_limit_minutes: 0, warning_before_shutdown_minutes: 0, enable_auto_shutdown: true, notification_target: target,
        announcement_target: spokenTarget, announcement_tts_entity: spokenEngine}};
      if (url === './api/admin/announcement-devices') return {ok: !devicesFail, json: async () => devicesFail
        ? {error: 'Home Assistant unavailable'} : {
          targets: [{id: 'media_player.test_speaker', name: 'Discovered speaker', available: !spokenUnavailable}],
          engines: [{id: 'tts.test_voice', name: 'Discovered voice', available: true}]}};
      if (url === './api/admin/announcement-test') return {ok: !testFails, json: async () => testFails
        ? {error: 'Speaker unavailable'} : {status: 'success', message: 'Home Assistant accepted the spoken test. Listen on the selected device.'}};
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

test('discovers spoken devices and providers, restoring saved choices', async () => {
  const {context, element} = fixture(); await context.loadGlobalSettings();
  assert.equal(element('announcement-target').value, 'media_player.test_speaker');
  assert.equal(element('announcement-tts').value, 'tts.test_voice');
  assert.equal(element('announcement-target').options[1].text, 'Discovered speaker');
  assert.equal(element('test-announcement-btn').disabled, false);
});
test('discovery failure preserves spoken choices and disables test', async () => {
  const {context, element} = fixture({devicesFail: true}); await context.loadGlobalSettings();
  assert.equal(element('announcement-target').value, 'media_player.test_speaker');
  assert.equal(element('announcement-tts').value, 'tts.test_voice');
  assert.match(element('announcement-device-status').textContent, /preserved/);
  assert.equal(element('test-announcement-btn').disabled, true);
});
test('unavailable saved speaker is visible but cannot be tested', async () => {
  const {context, element} = fixture({spokenUnavailable: true}); await context.loadGlobalSettings();
  assert.match(element('announcement-target').options[1].text, /unavailable/);
  assert.equal(element('test-announcement-btn').disabled, true);
});
test('changed speaker requires save; Off persists without losing mobile target', async () => {
  const {context, element, calls} = fixture(); await context.loadGlobalSettings();
  element('announcement-target').value = ''; context.checkGlobalSettingsChanged();
  assert.equal(element('test-announcement-btn').disabled, true);
  await context.saveGlobalSettings();
  const saved = JSON.parse(calls.find(c => c.options.method === 'POST').options.body);
  assert.equal(saved.announcement_target, '');
  assert.equal(saved.notification_target, 'notify.mobile_app_wcm_iphone');
  assert.equal(element('save-global-settings-btn').classList.contains('hidden'), true);
});
test('spoken test reports service acceptance, not guaranteed audibility', async () => {
  const {context, element} = fixture(); await context.loadGlobalSettings(); await context.testAnnouncement();
  assert.match(element('announcement-test-status').textContent, /accepted.*Listen/);
  assert.equal(element('test-announcement-btn').disabled, false);
});
test('spoken failure stays visible and allows another deliberate test', async () => {
  const {context, element} = fixture({testFails: true}); await context.loadGlobalSettings(); await context.testAnnouncement();
  assert.equal(element('announcement-test-status').textContent, 'Speaker unavailable');
  assert.equal(element('test-announcement-btn').disabled, false);
});
test('refresh retains an unsaved speaker choice and cannot test it', async () => {
  const {context, element} = fixture(); await context.loadGlobalSettings();
  element('announcement-target').value = 'media_player.other'; await context.refreshAnnouncementDevices();
  assert.equal(element('announcement-target').value, 'media_player.other');
  assert.equal(element('test-announcement-btn').disabled, true);
});
test('volume change requires save and is submitted as a number', async () => {
  const {context, element, calls} = fixture(); await context.loadGlobalSettings();
  element('announcement-volume').value = '30'; context.checkGlobalSettingsChanged();
  assert.equal(element('test-announcement-btn').disabled, true);
  await context.saveGlobalSettings();
  const saved = JSON.parse(calls.find(c => c.options.method === 'POST').options.body);
  assert.equal(saved.announcement_volume, 30);
  assert.equal(element('test-announcement-btn').disabled, false);
});
test('blank volume preserves the device default', async () => {
  const {context, calls} = fixture(); await context.loadGlobalSettings(); await context.saveGlobalSettings();
  assert.equal(JSON.parse(calls.find(c => c.options.method === 'POST').options.body).announcement_volume, null);
});

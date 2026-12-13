"""Real SQLite and MQTT callback tests; no broker, credentials or console required."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import Mock, patch
import json
import os
import sqlite3
import unittest

from flask import Flask
import test_tracking as harness
import main
from models.time_manager import PS5TimeManager
from mqtt import handler
from routes.api import register_routes
from shutdown import manager as shutdown
from utils.timers import check_timers_once
from config.mqtt_config import get_mqtt_config


class HealthAndShutdownTests(unittest.TestCase):
    assume_healthy_accounts = False
    advance = harness.TrackingTests.advance
    commands = harness.TrackingTests.commands
    users = harness.TrackingTests.users

    def setUp(self):
        harness.TrackingTests.setUp(self)
        main.time_manager, main.mqtt_client, main.config = self.tm, self.mqtt, {}
        main.latest_device_status = handler.latest_device_status
        self.addCleanup(setattr, main, 'time_manager', None)
        self.tm.set_global_setting('enable_auto_shutdown', True)
        self.names = {'1': 'Eddie', '2': 'Thomas', '3': 'Dad', '4': 'Nolan', '5': 'Nicolas'}
        for account_id in self.names:
            self.discover(account_id)
        self.app = Flask(__name__)
        register_routes(self.app, self.tm, set(), True, self.mqtt, Mock(), Mock(),
                        handler.latest_device_status, None, {})

    def send(self, topic, payload, retained=False, duplicate=False):
        text = payload if isinstance(payload, str) else json.dumps(payload)
        main.on_message(self.mqtt, None, SimpleNamespace(topic=topic, payload=text.encode(),
            retain=retained, dup=duplicate))

    def discover(self, account_id, name=None, retained=True, prefix='ps5-mqtt'):
        self.send(f'homeassistant/binary_sensor/psn_account_{account_id}/online/config', {
            'state_topic': f'{prefix}/account/{account_id}',
            'device': {'name': 'PSN ' + (name or self.names[account_id]),
                       'identifiers': ['psn_account_' + account_id]}}, retained)

    def poll(self, account_id, online='ON', retained=False, duplicate=False):
        prefix = main.config.get('mqtt_topic_prefix', 'ps5-mqtt')
        self.send(f'{prefix}/account/{account_id}', {'online': online}, retained, duplicate)
        self.send(f'{prefix}/account/{account_id}/availability', 'online', retained, duplicate)

    def device(self, players=(), power='AWAKE', activity='playing', device='console',
               online=True, retained=False, duplicate=False):
        prefix = main.config.get('mqtt_topic_prefix', 'ps5-mqtt')
        self.send(f'{prefix}/{device}', {'players': list(players), 'power': power,
            'activity': activity, 'device_status': 'online' if online else 'offline',
            'title_name': 'Game'}, retained, duplicate)

    def play(self, account_ids, seconds):
        for _ in range(seconds // 5):
            self.advance(5)
            for account_id in account_ids:
                self.poll(account_id)
            self.device([self.names[key] for key in account_ids])

    def total(self, name):
        return self.tm.get_user_time_today(name, rounded=False) * 60

    def latest(self, device='console'):
        return self.tm.shutdowns.latest(device)

    def standby(self, device='console'):
        self.advance(1)
        self.device(power='STANDBY', activity='none', device=device)

    def post(self, data=None):
        return self.app.test_client().post('/api/standby', json=data or {'ps5_id': 'console'})

    def test_unknown_player_cannot_be_billed_or_enforced(self):
        self.tm.set_global_setting('default_daily_limit_minutes', 0)
        self.device(['Unknown'])
        self.advance(10)
        self.device(['Unknown'])
        self.assertFalse(self.users())
        self.assertFalse(self.commands())

    def test_retained_account_success_does_not_start_tracking(self):
        self.poll('1', retained=True)
        self.device(['Eddie'])
        self.assertFalse(self.users())
        self.poll('1')
        self.device(['Eddie'])
        self.assertEqual(self.users(), {'Eddie'})

    def test_one_failed_account_freezes_without_affecting_other_player(self):
        self.play(['1', '2'], 20)
        before = self.total('Thomas')
        self.send('ps5-mqtt/account/2/availability', 'offline')
        self.tm.set_user_limit('Thomas', 0)
        for _ in range(12):
            self.advance(5)
            self.poll('1')
            self.device(['Eddie', 'Thomas'])  # Upstream continues publishing cached players.
            check_timers_once(self.tm, {}, shutdown.apply_shutdown_policy)
        self.assertEqual(self.total('Thomas'), before)
        self.assertGreater(self.total('Eddie'), before)
        self.assertEqual(self.users(), {'Eddie'})
        self.assertFalse(self.commands())
        status = self.app.test_client().get('/api/status').get_json()
        self.assertEqual(status['players'], ['Eddie'])
        self.assertEqual(status['paused_players'], ['Thomas'])
        self.assertEqual(status['account_health']['Thomas']['status'], 'unavailable')

    def test_short_account_failure_is_not_backfilled_after_recovery(self):
        self.play(['2'], 20)
        before = self.total('Thomas')
        self.send('ps5-mqtt/account/2/availability', 'offline')
        self.advance(10)
        self.poll('2')
        self.device(['Thomas'])
        self.assertEqual(self.total('Thomas'), before)
        self.play(['2'], 10)
        self.assertAlmostEqual(self.total('Thomas'), before + 10)

    def test_silent_health_feed_expires_despite_fresh_console_messages(self):
        self.poll('1'); self.device(['Eddie'])
        for _ in range(9):
            self.advance(5)
            self.device(['Eddie'])
        self.assertFalse(self.users())
        self.assertEqual(self.total('Eddie'), 25)
        self.poll('1'); self.device(['Eddie'])
        self.assertEqual(self.total('Eddie'), 25)

    def test_late_account_poll_cannot_revive_expired_interval(self):
        self.poll('1'); self.device(['Eddie'])
        self.advance(25); self.device(['Eddie'])
        self.advance(6); self.poll('1'); self.device(['Eddie'])
        self.assertEqual(self.total('Eddie'), 25)

    def test_duplicate_or_retained_health_cannot_refresh_deadline(self):
        self.poll('1'); self.device(['Eddie'])
        self.advance(20)
        self.poll('1', duplicate=True)
        self.poll('1', retained=True)
        self.advance(10); self.device(['Eddie'])
        self.assertFalse(self.users())

    def test_connected_but_offline_account_does_not_authorize_cached_player(self):
        self.poll('1', online='OFF'); self.device(['Eddie'])
        self.assertEqual(self.tm.account_health.status('Eddie')['status'], 'healthy')
        self.assertFalse(self.users())

    def test_retained_failure_blocks_immediately(self):
        self.poll('1'); self.device(['Eddie'])
        self.send('ps5-mqtt/account/1/availability', 'offline', retained=True)
        self.assertFalse(self.users())

    def test_restart_keeps_identity_but_requires_fresh_account_and_device(self):
        self.play(['1'], 20)
        before = self.total('Eddie')
        replacement = PS5TimeManager(self.tm.db_path)
        self.assertEqual(replacement.account_health.links['1'], 'Eddie')
        self.assertFalse(replacement.account_health.can_track('Eddie'))
        self.assertEqual(replacement.get_user_time_today('Eddie', rounded=False) * 60, before)
        self.assertFalse(replacement.active_sessions)

    def test_disconnect_requires_fresh_account_poll_before_resuming(self):
        self.play(['1'], 20)
        main.on_disconnect(self.mqtt, None, None, 1, None)
        self.device(['Eddie'])
        self.assertFalse(self.users())
        self.poll('1', retained=True); self.device(['Eddie'])
        self.assertFalse(self.users())
        self.poll('1'); self.device(['Eddie'])
        self.assertEqual(self.users(), {'Eddie'})

    def test_ambiguous_account_labels_block_tracking(self):
        self.discover('2', name='Eddie')
        self.poll('1'); self.poll('2'); self.device(['Eddie'])
        self.assertFalse(self.users())
        self.assertEqual(self.tm.account_health.status('Eddie')['status'], 'unknown')

    def test_malformed_or_incomplete_health_cannot_enable_tracking(self):
        for body in [None, [], {'online': True}, {'online': 'invalid'}]:
            self.send('ps5-mqtt/account/1', body)
        self.send('ps5-mqtt/account/1/availability', 'online')
        self.device(['Eddie'])
        self.assertFalse(self.users())
        self.poll('1')
        self.send('ps5-mqtt/account/1/availability', 'offline')
        self.send('ps5-mqtt/account/1/availability', 'garbage')
        self.device(['Eddie'])
        self.assertFalse(self.users())

    def test_custom_prefix_discovery_and_health_route(self):
        main.config = {'mqtt_topic_prefix': 'games'}
        self.tm.account_health.prefix = 'games/account/'
        self.discover('1', prefix='games')
        self.poll('1'); self.device(['Eddie'])
        self.assertEqual(self.users(), {'Eddie'})

    def test_account_failure_blocks_enforcement_even_when_database_unavailable(self):
        self.poll('1'); self.device(['Eddie'])
        with patch('models.session_ledger.sqlite3.connect', side_effect=sqlite3.OperationalError()):
            self.send('ps5-mqtt/account/1/availability', 'offline')
        self.assertFalse(self.tm.player_is_confirmed('Eddie', 'console'))
        self.tm.set_user_limit('Eddie', 0)
        shutdown.enforce_standby('console', 'Eddie', 'limit_reached')
        self.assertFalse(self.commands())

    def test_account_failure_invalidates_old_warning_callback(self):
        self.poll('1'); self.device(['Eddie'])
        self.tm.set_user_limit('Eddie', 1)
        shutdown.start_shutdown_warning('Eddie', 'console', 10)
        timer = shutdown.warning_timers[('Eddie', 'console')]
        self.send('ps5-mqtt/account/1/availability', 'offline')
        self.tm.set_user_limit('Eddie', 0)
        timer.callback()
        self.assertFalse(self.commands())

    def test_manual_request_stays_requested_until_fresh_standby_feedback(self):
        response = self.post()
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.get_json()['status'], 'requested')
        self.assertEqual(self.latest()['status'], 'requested')
        self.advance(5); self.device(power='AWAKE', activity='idle')
        self.assertEqual(self.latest()['status'], 'requested')
        self.standby()
        self.assertEqual(self.latest()['status'], 'confirmed')
        self.assertIsNone(self.latest()['user'])

    def test_each_reported_player_triggers_and_confirms_limit_on_same_console(self):
        self.tm.set_global_setting('default_daily_limit_minutes', 0)
        for account_id in ['1', '2', '3', '4', '5']:
            with self.subTest(player=self.names[account_id]):
                self.advance(61); self.poll(account_id)
                self.device([self.names[account_id]])
                self.play([account_id], 30)  # Allow shared-player discovery to settle.
                self.assertEqual(self.latest()['user'], self.names[account_id])
                self.assertEqual(self.latest()['status'], 'requested')
                self.standby()
                self.assertEqual(self.latest()['status'], 'confirmed')
        self.assertEqual(len(self.commands()), 5)
        self.assertTrue(all(call.args == ('ps5-mqtt/console/set/power', 'STANDBY') for call in self.commands()))

    def test_manual_standby_with_each_local_player_preserves_their_accounting(self):
        for account_id in ['1', '2']:
            with self.subTest(player=self.names[account_id]):
                self.play([account_id], 20)
                before = self.total(self.names[account_id])
                self.assertEqual(self.post().status_code, 202)
                self.assertIn(self.names[account_id], self.users())
                self.standby()
                self.assertFalse(self.users())
                self.assertEqual(self.latest()['status'], 'confirmed')
                self.assertEqual(self.total(self.names[account_id]), before)
        self.assertEqual(len(self.commands()), 2)

    def test_account_state_and_availability_must_both_be_fresh(self):
        self.poll('1'); self.device(['Eddie'])
        self.advance(31)
        self.send('ps5-mqtt/account/1/availability', 'online')
        self.device(['Eddie'])
        self.assertFalse(self.users())
        self.poll('1'); self.device(['Eddie'])
        self.assertEqual(self.users(), {'Eddie'})
        self.advance(31)
        self.send('ps5-mqtt/account/1', {'online': 'ON'})
        self.device(['Eddie'])
        self.assertFalse(self.users())

    def test_subscribes_to_discovery_as_well_as_account_and_console_topics(self):
        main.config = {'_discovery_topic': 'custom-home', 'mqtt_topic_prefix': 'games'}
        with patch.object(main, 'discover_users_from_ps5_mqtt'), patch.object(main.threading, 'Thread'):
            main.on_connect(self.mqtt, None, {}, 0, None)
        self.mqtt.subscribe.assert_any_call('games/#', qos=1)
        self.mqtt.subscribe.assert_any_call('custom-home/binary_sensor/+/+/config', qos=1)

    def test_explicit_discovery_prefix_is_respected_with_supervisor_broker_settings(self):
        with patch.dict(os.environ, {'MQTT_HOST': 'test-broker', 'DISCOVERY_TOPIC': 'homeassistant'}):
            settings = get_mqtt_config({'mqtt': {'discovery_topic': 'custom-home'}})
        self.assertEqual(settings['discovery_topic'], 'custom-home')

    def test_mqtt_rejection_is_failed_in_api_and_audit(self):
        self.mqtt.publish.return_value.rc = 4
        response = self.post()
        self.assertEqual(response.status_code, 502)
        self.assertFalse(response.get_json()['success'])
        self.assertEqual(self.latest()['status'], 'failed')
        self.standby()
        self.assertEqual(self.latest()['status'], 'failed')

    def test_mqtt_exception_is_failed_without_exposing_exception_text(self):
        self.mqtt.publish.side_effect = RuntimeError('private broker connection details')
        response = self.post()
        self.assertEqual(response.status_code, 502)
        self.assertNotIn('private', response.get_data(as_text=True))
        self.assertEqual(self.latest()['status'], 'failed')

    def test_disconnected_manual_command_is_recorded_failed_and_not_published(self):
        shutdown.mqtt_connected = False
        self.assertEqual(self.post().status_code, 503)
        self.assertEqual(self.latest()['status'], 'failed')
        self.assertFalse(self.commands())

    def test_no_command_if_audit_cannot_be_saved(self):
        with patch.object(self.tm.shutdowns, 'request', side_effect=sqlite3.OperationalError()):
            self.assertEqual(self.post().status_code, 503)
        self.assertFalse(self.commands())

    def test_pending_requests_coalesce_across_threads_and_players(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: shutdown.enforce_standby('console'), range(8)))
        self.assertEqual(len(self.commands()), 1)
        self.assertTrue(all(result['status'] == 'requested' for result in results))
        self.tm.set_global_setting('default_daily_limit_minutes', 0)
        self.poll('1'); self.poll('2'); self.device(['Eddie', 'Thomas'])
        self.assertEqual(len(self.commands()), 1)

    def test_timeout_during_total_update_loss_fails_without_retrying_absent_players(self):
        self.tm.set_user_limit('Eddie', 0)
        self.poll('1'); self.device(['Eddie'])
        self.play(['1'], 30)
        self.advance(150)
        check_timers_once(self.tm, {}, shutdown.apply_shutdown_policy)
        self.assertEqual(self.latest()['status'], 'failed')
        self.advance(100)
        check_timers_once(self.tm, {}, shutdown.apply_shutdown_policy)
        self.assertEqual(len(self.commands()), 1)
        self.standby()
        self.assertEqual(self.latest()['status'], 'failed')

    def test_auto_retry_waits_for_failure_cooldown_and_current_healthy_player(self):
        self.tm.set_user_limit('Eddie', 0)
        self.poll('1'); self.device(['Eddie'])
        self.play(['1'], 30)
        self.play(['1'], 150)
        self.assertEqual(self.latest()['status'], 'failed')
        self.play(['1'], 55)
        self.assertEqual(len(self.commands()), 1)
        self.play(['1'], 5)
        self.assertEqual(len(self.commands()), 2)
        self.assertEqual(self.latest()['status'], 'requested')

    def test_player_switch_does_not_retry_previous_players_limit(self):
        self.tm.set_user_limit('Eddie', 0)
        self.poll('1'); self.device(['Eddie'])
        self.play(['1'], 30)
        self.play(['2'], 220)
        self.assertEqual(len(self.commands()), 1)
        self.assertEqual(self.latest()['status'], 'failed')

    def test_retained_duplicate_wrong_console_and_offline_feedback_do_not_confirm(self):
        self.post(); self.advance(1)
        for options in [{'retained': True}, {'duplicate': True}, {'device': 'other'}, {'online': False}]:
            self.device(power='STANDBY', activity='none', **options)
            self.assertEqual(self.latest()['status'], 'requested')
        self.standby()
        self.assertEqual(self.latest()['status'], 'confirmed')

    def test_restart_marks_pending_unconfirmed_without_resending(self):
        self.post()
        replacement = PS5TimeManager(self.tm.db_path)
        event = replacement.shutdowns.latest('console')
        self.assertEqual(event['status'], 'failed')
        self.assertIn('restarted', event['detail'])
        self.assertEqual(len(self.commands()), 1)
        replacement = PS5TimeManager(self.tm.db_path)
        self.assertEqual(replacement.shutdowns.latest('console'), event)

    def test_disconnect_marks_pending_failed_and_replay_cannot_confirm(self):
        self.post()
        main.on_disconnect(self.mqtt, None, None, 1, None)
        self.assertEqual(self.latest()['status'], 'failed')
        self.standby()
        self.assertEqual(self.latest()['status'], 'failed')

    def test_old_audit_records_are_unknown_not_relabelled_as_successful(self):
        with closing(sqlite3.connect(self.tm.db_path)) as conn, conn:
            conn.execute('INSERT INTO shutdown_events (user,ps5_id,reason,mode) VALUES (?,?,?,?)',
                         ('Eddie', 'console', 'time_limit', 'standby'))
            for column in ['status', 'updated_at', 'detail']:
                conn.execute('ALTER TABLE shutdown_events DROP COLUMN ' + column)
        replacement = PS5TimeManager(self.tm.db_path)
        self.assertEqual(replacement.shutdowns.latest('console')['status'], 'unknown')
        self.assertEqual(replacement.get_user_limit_for_today('Eddie'), 120)

    def test_history_and_status_report_requested_then_confirmed(self):
        self.device(activity='idle'); self.post()
        client = self.app.test_client()
        self.assertEqual(client.get('/api/status').get_json()['shutdown']['status'], 'requested')
        self.standby()
        event = client.get('/api/shutdown_events').get_json()['events'][0]
        self.assertEqual(event['status'], 'confirmed')
        self.assertIsNotNone(event['updated_at'])

    def test_invalid_target_does_not_publish_to_arbitrary_mqtt_topic(self):
        for target in ['console/set/power', '+', '#', '  ']:
            self.assertEqual(self.post({'ps5_id': target}).status_code, 400)
        self.assertEqual(self.post(['console']).status_code, 400)
        self.assertFalse(self.commands())


if __name__ == '__main__':
    unittest.main()

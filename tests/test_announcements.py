"""Real settings/outbox tests; fake HA, time and console commands only."""
import sqlite3
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlparse, parse_qs
from threading import Thread
from flask import Flask
import test_tracking as harness
from models.time_manager import PS5TimeManager
from mqtt import handler
from routes.api import register_routes
from notifications.announcements import SpokenAnnouncements
from notifications.home_assistant import announcement_devices, send_announcement, NotificationError

TARGET = 'media_player.test_speaker'
ENGINE = 'tts.test_voice'
DEVICES = {'targets': [{'id': TARGET, 'name': 'Test speaker', 'available': True}],
           'engines': [{'id': ENGINE, 'name': 'Test voice', 'available': True}]}


class AnnouncementTests(unittest.TestCase):
    advance = harness.TrackingTests.advance
    commands = harness.TrackingTests.commands
    update = harness.TrackingTests.update
    play_for = harness.TrackingTests.play_for

    def setUp(self):
        harness.TrackingTests.setUp(self)
        self.tm.set_global_setting('announcement_target', TARGET)
        self.tm.set_global_setting('announcement_tts_entity', ENGINE)
        self.tm.set_global_setting('enable_auto_shutdown', False)
        self.tm.set_user_limit('Eddie', 1)
        self.tm.set_global_setting('warning_before_shutdown_minutes', 1)
        app = Flask(__name__)
        register_routes(app, self.tm, {'Eddie', 'Thomas'}, True, self.mqtt,
                        Mock(), Mock(), handler.latest_device_status, None, {'admin_pin': '1234'})
        self.client = app.test_client()

    def login(self):
        self.client.post('/api/admin/verify-pin', json={'pin': '1234'})

    def test_discovery_is_capability_based_and_accepts_unused_tts(self):
        states = [
            {'entity_id': TARGET, 'state': 'playing', 'attributes': {'friendly_name': 'Any brand', 'supported_features': 1049088}},
            {'entity_id': 'media_player.music_only', 'state': 'idle', 'attributes': {'supported_features': 512}},
            {'entity_id': 'media_player.offline', 'state': 'unavailable', 'attributes': {'supported_features': 1049088}},
            {'entity_id': ENGINE, 'state': 'unknown', 'attributes': {'friendly_name': 'Voice'}},
            {'entity_id': 'light.lamp', 'state': 'on', 'attributes': {'supported_features': 1049088}},
        ]
        with patch('notifications.home_assistant.core_request', return_value=states):
            devices = announcement_devices()
        self.assertEqual({d['id'] for d in devices['targets']}, {TARGET, 'media_player.offline'})
        self.assertTrue(devices['engines'][0]['available'])
        self.assertFalse(next(d for d in devices['targets'] if d['id'].endswith('offline'))['available'])

    def test_send_uses_selected_entities_and_encodes_text_as_media_source(self):
        message = 'Eddie & Thomas: 5 minutes? #test'
        with patch('notifications.home_assistant.announcement_devices', return_value=DEVICES), \
                patch('notifications.home_assistant.core_request') as request:
            send_announcement(TARGET, ENGINE, message)
        path, payload = request.call_args.args
        self.assertEqual(path, '/services/media_player/play_media')
        self.assertEqual(payload['entity_id'], TARGET)
        self.assertTrue(payload['announce'])
        self.assertEqual(parse_qs(urlparse(payload['media_content_id']).query)['message'], [message])
        self.assertIn('/' + ENGINE + '?', payload['media_content_id'])
        self.assertNotIn('volume_level', payload)

    def test_unavailable_target_never_sends_audio(self):
        with patch('notifications.home_assistant.announcement_devices', return_value={'targets': [], 'engines': []}), \
                patch('notifications.home_assistant.core_request') as request:
            with self.assertRaises(NotificationError):
                send_announcement(TARGET, ENGINE, 'Test')
            request.assert_not_called()

    def test_warning_and_expiry_work_without_phone_or_auto_standby(self):
        self.update(['Eddie', 'Thomas']); self.play_for(35)
        with patch('notifications.announcements.send_announcement') as send:
            self.tm.announcements.deliver_once()
            self.assertIn('Eddie, you have', send.call_args.args[2])
            self.play_for(25)
            self.tm.announcements.deliver_once()
            self.assertEqual(send.call_count, 2)
            self.assertIn('Thomas has 119 minutes remaining', send.call_args.args[2])
        self.assertEqual(self.tm.get_user_time_today('Eddie'), 1)
        self.assertFalse(self.commands())

    def test_off_and_zero_warning_disable_the_right_alerts(self):
        self.tm.set_global_setting('announcement_target', '')
        self.update(['Eddie']); self.play_for(35)
        self.assertIsNone(self.tm.announcements.latest())
        self.tm.set_global_setting('announcement_target', TARGET)
        self.tm.set_global_setting('warning_before_shutdown_minutes', 0)
        self.play_for(5)
        self.assertIsNone(self.tm.announcements.latest())
        self.play_for(20)
        self.assertEqual(self.tm.announcements.latest()['kind'], 'expired')

    def test_repeated_updates_and_restart_do_not_repeat_accepted_warning(self):
        self.update(['Eddie']); self.play_for(35)
        with patch('notifications.announcements.send_announcement') as send:
            self.tm.announcements.deliver_once()
            self.tm.announcements = SpokenAnnouncements(self.tm)
            self.play_for(10)
            self.tm.announcements.deliver_once()
            self.assertEqual(send.call_count, 1)
        restored = PS5TimeManager(self.tm.db_path)
        self.assertEqual(restored.get_global_setting('announcement_target'), TARGET)
        self.assertEqual(restored.get_global_setting('announcement_tts_entity'), ENGINE)

    def test_crash_during_send_is_unknown_failure_not_replayed(self):
        self.update(['Eddie']); self.play_for(35)
        with sqlite3.connect(self.tm.db_path) as conn:
            conn.execute("UPDATE spoken_alerts SET status='sending'")
        self.tm.announcements = SpokenAnnouncements(self.tm)
        with patch('notifications.announcements.send_announcement') as send:
            self.tm.announcements.deliver_once(); send.assert_not_called()
        self.assertEqual(self.tm.announcements.latest()['status'], 'failed')
        self.assertIn('unknown', self.tm.announcements.latest()['error'])

    def test_stale_or_changed_settings_cancel_old_messages(self):
        for change in ['stale', 'target', 'engine', 'allowance', 'warning', 'off']:
            with self.subTest(change=change):
                with sqlite3.connect(self.tm.db_path) as conn:
                    conn.execute('DELETE FROM spoken_alerts')
                self.tm.set_global_setting('announcement_target', TARGET)
                self.tm.set_global_setting('announcement_tts_entity', ENGINE)
                self.tm.set_global_setting('warning_before_shutdown_minutes', 1)
                self.tm.set_user_limit('Eddie', 1)
                self.update(['Eddie']); self.play_for(35)
                if change == 'stale': self.advance(91)
                if change == 'target': self.tm.set_global_setting('announcement_target', 'media_player.another')
                if change == 'engine': self.tm.set_global_setting('announcement_tts_entity', 'tts.other')
                if change == 'allowance': self.tm.set_user_limit('Eddie', 10)
                if change == 'warning': self.tm.set_global_setting('warning_before_shutdown_minutes', 0)
                if change == 'off': self.tm.set_global_setting('announcement_target', '')
                with patch('notifications.announcements.send_announcement') as send:
                    self.tm.announcements.deliver_once(); send.assert_not_called()
                # Reset accounting between cases.
                self.update([], power='STANDBY', activity='none')
                with sqlite3.connect(self.tm.db_path) as conn:
                    conn.execute('DELETE FROM user_stats')

    def test_lost_player_update_drops_warning(self):
        self.update(['Eddie']); self.play_for(35); self.advance(31)
        with patch('notifications.announcements.send_announcement') as send:
            self.tm.announcements.deliver_once(); send.assert_not_called()

    def test_warning_waiting_until_expiry_is_not_spoken_late(self):
        self.update(['Eddie']); self.play_for(60)
        with patch('notifications.announcements.send_announcement') as send:
            self.tm.announcements.deliver_once()
            self.assertEqual(send.call_count, 1)
            self.assertIn('finished', send.call_args.args[2])

    def test_two_players_are_announced_serially(self):
        self.tm.set_user_limit('Thomas', 1)
        self.update(['Eddie', 'Thomas']); self.play_for(35)
        with patch('notifications.announcements.send_announcement') as send:
            self.tm.announcements.deliver_once(); self.tm.announcements.deliver_once()
            self.assertEqual(send.call_count, 1)
            self.play_for(15); self.tm.announcements.deliver_once()
            self.assertEqual(send.call_count, 2)

    def test_delivery_failure_does_not_retry_or_hold_tracking_lock(self):
        self.update(['Eddie']); self.play_for(35)
        acquired = []
        def fail(*args, **kwargs):
            def check_lock():
                with self.tm.session_lock: acquired.append(True)
            thread = Thread(target=check_lock); thread.start(); thread.join(1)
            self.assertFalse(thread.is_alive())
            raise NotificationError('Unavailable')
        with patch('notifications.announcements.send_announcement', side_effect=fail) as send:
            self.tm.announcements.deliver_once()
            self.play_for(15); self.tm.announcements.deliver_once()
            self.assertEqual(send.call_count, 1)
        self.assertEqual(acquired, [True])
        self.assertEqual(self.tm.announcements.latest()['status'], 'failed')
        self.assertGreater(self.tm.get_user_time_today('Eddie', rounded=False), .8)

    def test_api_requires_pin_for_discovery_settings_and_test(self):
        self.assertEqual(self.client.get('/api/admin/announcement-devices').status_code, 401)
        self.assertEqual(self.client.post('/api/admin/announcement-test').status_code, 401)
        self.assertEqual(self.client.post('/api/admin/settings', json={'announcement_target': ''}).status_code, 401)

    def test_api_discovery_and_test_use_saved_selection(self):
        self.login()
        with patch('routes.api.announcement_devices', return_value=DEVICES):
            self.assertEqual(self.client.get('/api/admin/announcement-devices').json, DEVICES)
        with patch('routes.api.send_announcement') as send:
            result = self.client.post('/api/admin/announcement-test')
            self.assertEqual(result.status_code, 200)
            self.assertEqual(send.call_args.args[:2], (TARGET, ENGINE))
            self.assertIn('accepted', result.json['message'])

    def test_api_validates_entire_update_before_changing_limits(self):
        self.login()
        for bad in ['light.turn_off', 'media_player.all', True]:
            with patch('routes.api.announcement_devices', return_value=DEVICES):
                result = self.client.post('/api/admin/settings', json={
                    'default_daily_limit_minutes': 0, 'announcement_target': bad})
            self.assertEqual(result.status_code, 400)
            self.assertEqual(self.tm.get_global_setting('default_daily_limit_minutes'), '120')

    def test_api_handles_discovery_failure_preserves_settings_and_allows_off(self):
        self.login()
        with patch('routes.api.announcement_devices', side_effect=NotificationError('Unavailable')):
            self.assertEqual(self.client.get('/api/admin/announcement-devices').status_code, 503)
            self.assertEqual(self.client.post('/api/admin/settings', json={'announcement_target': 'media_player.other'}).status_code, 503)
            self.assertEqual(self.tm.get_global_setting('announcement_target'), TARGET)
            self.assertEqual(self.client.post('/api/admin/settings', json={'announcement_target': ''}).status_code, 200)
        self.assertEqual(self.client.post('/api/admin/announcement-test').status_code, 400)

    def test_api_reports_delivery_failure(self):
        self.login()
        with patch('routes.api.send_announcement', side_effect=NotificationError('Speaker unavailable')):
            result = self.client.post('/api/admin/announcement-test')
        self.assertEqual(result.status_code, 503)
        self.assertEqual(result.json['error'], 'Speaker unavailable')

    def test_volume_override_is_per_announcement_and_not_normal_volume(self):
        with patch('notifications.home_assistant.announcement_devices', return_value=DEVICES), \
                patch('notifications.home_assistant.core_request') as request:
            send_announcement(TARGET, ENGINE, 'Test', volume=30)
        self.assertEqual(request.call_args.args[1]['extra'], {'volume': 30})
        self.assertEqual(request.call_count, 1)
        self.assertEqual(request.call_args.args[0], '/services/media_player/play_media')

    def test_volume_settings_require_pin_validate_and_persist(self):
        self.assertEqual(self.client.post('/api/admin/settings', json={'announcement_volume': 30}).status_code, 401)
        self.login()
        for volume in [True, 0, 101, -1, '30', 30.5]:
            self.assertEqual(self.client.post('/api/admin/settings', json={'announcement_volume': volume}).status_code, 400)
        self.assertEqual(self.client.post('/api/admin/settings', json={'announcement_volume': 30}).status_code, 200)
        restored = PS5TimeManager(self.tm.db_path)
        self.assertEqual(restored.announcements.volume(), 30)
        with patch('routes.api.send_announcement') as send:
            self.client.post('/api/admin/announcement-test')
            self.assertEqual(send.call_args.kwargs['volume'], 30)
        self.assertEqual(self.client.post('/api/admin/settings', json={'announcement_volume': None}).status_code, 200)
        self.assertIsNone(self.tm.announcements.volume())

    def test_automatic_warning_uses_configured_volume(self):
        self.tm.set_global_setting('announcement_volume', 30)
        self.update(['Eddie']); self.play_for(35)
        with patch('notifications.announcements.send_announcement') as send:
            self.tm.announcements.deliver_once()
            self.assertEqual(send.call_args.kwargs['volume'], 30)

"""Shared-console policy and real SQLite notification outbox, without live power."""
import sqlite3
import unittest
from unittest.mock import Mock, patch
from flask import Flask
import test_tracking as harness
from models.time_manager import PS5TimeManager
from mqtt import handler
from routes.api import register_routes
from shutdown import manager as shutdown
from notifications.limits import LimitNotifications
from notifications.home_assistant import NotificationError, list_targets, send_notification
from utils.timers import check_timers_once


class SharedPlayTests(unittest.TestCase):
    advance = harness.TrackingTests.advance
    commands = harness.TrackingTests.commands
    update = harness.TrackingTests.update
    play_for = harness.TrackingTests.play_for

    def setUp(self):
        harness.TrackingTests.setUp(self)
        self.tm.set_global_setting('notification_target', 'notify.mobile_app_wcm_iphone')
        self.app = Flask(__name__)
        register_routes(self.app, self.tm, {'Eddie', 'Thomas'}, True, self.mqtt,
                        Mock(), Mock(), handler.latest_device_status, None, {'admin_pin': '1234'})
        self.client = self.app.test_client()

    def alert_count(self):
        with sqlite3.connect(self.tm.db_path) as conn:
            return conn.execute('SELECT COUNT(*) FROM limit_alerts').fetchone()[0]

    def test_eddie_zero_thomas_27_keeps_console_on_and_notifies_once(self):
        with sqlite3.connect(self.tm.db_path) as conn:
            conn.executemany('INSERT INTO user_stats (user,date,total_minutes) VALUES (?,?,?)',
                [('Eddie', '2026-12-13', 119.5), ('Thomas', '2026-12-13', 92.5)])
        self.update(['Eddie', 'Thomas'])
        self.play_for(60)
        check_timers_once(self.tm, {}, shutdown.apply_shutdown_policy)
        self.assertFalse(self.commands())
        self.assertEqual(self.alert_count(), 1)
        alert = self.tm.limit_notifications.latest()
        self.assertIn('Eddie', alert['message'])
        self.assertIn('Thomas has 27 minutes left', alert['message'])
        with patch('notifications.limits.send_notification') as send:
            self.tm.limit_notifications.deliver_once()
            self.tm.limit_notifications.deliver_once()
            send.assert_called_once()
            self.assertEqual(send.call_args.args[0], 'notify.mobile_app_wcm_iphone')

    def test_both_player_orders_protect_new_join(self):
        for players in [['Eddie', 'Thomas'], ['Thomas', 'Eddie']]:
            with self.subTest(players=players):
                self.update([], power='STANDBY', activity='none')
                self.tm.set_user_limit('Eddie', 0)
                self.update(players)
                self.play_for(40)
                self.assertFalse(self.commands())

    def test_startup_polls_wait_for_other_player(self):
        self.tm.set_user_limit('Eddie', 0)
        self.update(['Eddie'])
        self.play_for(5)
        self.assertFalse(self.commands())
        self.update(['Eddie', 'Thomas'])
        self.play_for(40)
        self.assertFalse(self.commands())

    def test_alternating_missing_player_keeps_console_on(self):
        self.tm.set_user_limit('Eddie', 0)
        self.update(['Eddie', 'Thomas'])
        self.play_for(40)
        for _ in range(15):
            self.advance(4); self.update(['Eddie'])
            check_timers_once(self.tm, {}, shutdown.apply_shutdown_policy)
            self.advance(1); self.update(['Eddie', 'Thomas'])
        self.assertFalse(self.commands())

    def test_departure_then_only_exhausted_player_requests_standby(self):
        self.tm.set_user_limit('Eddie', 0)
        self.update(['Eddie', 'Thomas']); self.play_for(40)
        self.update(['Eddie']); self.play_for(25)
        self.assertFalse(self.commands())
        self.play_for(5)
        self.assertEqual(len(self.commands()), 1)

    def test_offline_sibling_allowance_does_not_keep_console_on(self):
        self.tm.set_user_limit('Eddie', 0)
        self.update(['Eddie']); self.play_for(30)
        self.assertEqual(len(self.commands()), 1)

    def test_both_exhausted_issue_one_command_and_two_alerts(self):
        self.tm.set_global_setting('default_daily_limit_minutes', 1)
        self.update(['Eddie', 'Thomas']); self.play_for(60)
        check_timers_once(self.tm, {}, shutdown.apply_shutdown_policy)
        self.assertEqual(len(self.commands()), 1)
        self.assertEqual(self.alert_count(), 2)

    def test_warning_callback_cannot_shut_down_eligible_sibling(self):
        self.tm.set_user_limit('Eddie', 1)
        self.update(['Eddie', 'Thomas']); self.play_for(35)
        shutdown.start_shutdown_warning('Eddie', 'console', 25)
        timer = shutdown.warning_timers[('Eddie', 'console')]
        self.play_for(25); timer.callback()
        self.assertFalse(self.commands())

    def test_blocked_access_does_not_override_other_player(self):
        self.tm.set_user_access('Eddie', False)
        self.update(['Eddie', 'Thomas']); self.play_for(40)
        shutdown.enforce_standby('console', 'Eddie', 'access_disabled')
        self.assertFalse(self.commands())

    def test_other_console_cannot_protect_this_console(self):
        self.update(['Thomas']); self.play_for(40)
        self.tm.set_user_limit('Eddie', 0)
        for _ in range(8):
            self.advance(5)
            handler.handle_device_update('other', {'players': ['Eddie'], 'activity': 'playing',
                'power': 'AWAKE', 'device_status': 'online', 'title_name': 'Fortnite'})
            self.update(['Thomas'])
        self.assertEqual(len(self.commands()), 1)
        self.assertEqual(self.commands()[0].args[0], 'ps5-mqtt/other/set/power')

    def test_manual_standby_remains_explicit_override(self):
        self.update(['Eddie', 'Thomas'])
        self.assertEqual(shutdown.enforce_standby('console')['status'], 'requested')
        self.assertEqual(len(self.commands()), 1)

    def test_tracking_continues_past_expired_allowance(self):
        self.tm.set_user_limit('Eddie', 0)
        self.update(['Eddie', 'Thomas']); self.play_for(120)
        self.assertEqual(self.tm.get_user_time_today('Eddie'), 2)
        self.assertEqual(self.tm.get_user_time_today('Thomas'), 2)
        self.assertFalse(self.commands())

    def test_disabled_auto_shutdown_still_notifies(self):
        self.tm.set_global_setting('enable_auto_shutdown', False)
        self.tm.set_user_limit('Eddie', 0)
        self.update(['Eddie']); self.play_for(40)
        self.assertEqual(self.alert_count(), 1)
        self.assertFalse(self.commands())

    def test_disabled_notifications_do_not_queue(self):
        self.tm.set_global_setting('notification_target', '')
        self.tm.set_user_limit('Eddie', 0)
        self.update(['Eddie', 'Thomas']); self.play_for(40)
        self.assertEqual(self.alert_count(), 0)

    def test_restart_deduplicates_and_larger_allowance_rearms(self):
        self.tm.set_user_limit('Eddie', 0)
        self.update(['Eddie', 'Thomas']); self.play_for(40)
        replacement = LimitNotifications(self.tm)
        replacement.observe('console')
        self.assertEqual(self.alert_count(), 1)
        self.tm.set_user_limit('Eddie', 1)
        self.play_for(25)
        self.assertEqual(self.alert_count(), 2)

    def test_failed_delivery_is_bounded_and_does_not_block_tracking(self):
        self.tm.set_user_limit('Eddie', 0)
        self.update(['Eddie', 'Thomas']); self.play_for(30)
        with patch('notifications.limits.send_notification', side_effect=NotificationError('Unavailable')) as send:
            for _ in range(4):
                self.tm.limit_notifications.deliver_once()
                self.play_for(60)
            self.assertEqual(send.call_count, 3)
        self.assertEqual(self.tm.limit_notifications.latest()['status'], 'failed')
        self.assertFalse(self.commands())

    def test_turning_notifications_off_cancels_pending_delivery(self):
        self.tm.set_user_limit('Eddie', 0)
        self.update(['Eddie', 'Thomas']); self.play_for(30)
        self.tm.set_global_setting('notification_target', '')
        with patch('notifications.limits.send_notification') as send:
            self.tm.limit_notifications.deliver_once(); send.assert_not_called()
        self.assertEqual(self.tm.limit_notifications.latest()['status'], 'cancelled')

    def login(self):
        self.assertEqual(self.client.post('/api/admin/verify-pin', json={'pin': '1234'}).status_code, 200)

    def test_device_selection_requires_pin_and_rejects_arbitrary_services(self):
        self.assertEqual(self.client.get('/api/admin/notification-targets').status_code, 401)
        self.assertEqual(self.client.post('/api/admin/notification-test').status_code, 401)
        self.assertEqual(self.client.post('/api/admin/settings', json={'notification_target': ''}).status_code, 401)
        self.login()
        for target in ['light.turn_off', 'notify.notify', 'notify.mobile_app_x/../', True]:
            self.assertEqual(self.client.post('/api/admin/settings', json={'notification_target': target}).status_code, 400)

    def test_settings_validate_before_writing_and_keep_existing_on_ha_failure(self):
        self.login()
        with patch('routes.api.list_targets', side_effect=NotificationError('Unavailable')):
            response = self.client.post('/api/admin/settings', json={
                'default_daily_limit_minutes': 0, 'notification_target': 'notify.mobile_app_other'})
        self.assertEqual(response.status_code, 503)
        self.assertEqual(self.tm.get_user_limit_for_today('Eddie'), 120)
        self.assertEqual(self.tm.get_global_setting('notification_target'), 'notify.mobile_app_wcm_iphone')

    def test_select_device_test_and_persist_through_restart(self):
        self.login()
        with patch('routes.api.list_targets', return_value=[{'id': 'notify.mobile_app_other', 'name': 'Other'}]):
            self.assertEqual(self.client.post('/api/admin/settings', json={'notification_target': 'notify.mobile_app_other'}).status_code, 200)
        with patch('routes.api.send_notification') as send:
            self.assertEqual(self.client.post('/api/admin/notification-test').status_code, 200)
            self.assertEqual(send.call_args.args[0], 'notify.mobile_app_other')
        restored = PS5TimeManager(self.tm.db_path)
        self.assertEqual(restored.get_global_setting('notification_target'), 'notify.mobile_app_other')

    def test_test_delivery_failure_is_reported(self):
        self.login()
        with patch('routes.api.send_notification', side_effect=NotificationError('Unavailable')):
            self.assertEqual(self.client.post('/api/admin/notification-test').status_code, 503)

    def test_core_only_lists_mobile_devices_and_sends_to_selected_service(self):
        with patch('notifications.home_assistant.core_request', return_value=[
                {'domain': 'notify', 'services': {'mobile_app_phone': {}, 'notify': {}, 'persistent_notification': {}}}]):
            self.assertEqual(list_targets(), [{'id': 'notify.mobile_app_phone', 'name': 'phone'}])
        with patch('notifications.home_assistant.core_request') as request:
            send_notification('notify.mobile_app_phone', 'Title', 'Message', 'tag')
            self.assertEqual(request.call_args.args[0], '/services/notify/mobile_app_phone')
            self.assertEqual(request.call_args.args[1]['data']['tag'], 'tag')


if __name__ == '__main__':
    unittest.main()

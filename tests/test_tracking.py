"""Real SQLite/session logic with a controlled clock and no network/power calls."""
from datetime import datetime, timedelta
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'addons/ps5_time_management'))
from models.time_manager import PS5TimeManager
from mqtt import handler
from shutdown import manager as shutdown
from utils.timers import check_timers_once


class Clock(datetime):
    current = datetime(2026, 12, 13, 12)

    @classmethod
    def now(cls, tz=None):
        return cls.current


class FakeTimer:
    def __init__(self, seconds, callback):
        self.seconds, self.callback = seconds, callback
        self.cancelled = False

    def start(self):
        pass

    def cancel(self):
        self.cancelled = True


class TrackingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        Clock.current = datetime(2026, 12, 13, 12)
        for module in ['models.time_manager', 'models.session_ledger', 'models.account_health', 'models.shutdown_ledger', 'models.shared_play', 'notifications.limits', 'notifications.announcements', 'mqtt.handler', 'shutdown.manager', 'routes.api']:
            p = patch(module + '.datetime', Clock)
            p.start()
            self.addCleanup(p.stop)
        p = patch('shutdown.manager.Timer', FakeTimer)
        p.start()
        self.addCleanup(p.stop)
        # These accounting tests assume successful account polls; the health suite
        # exercises real discovery, health loss and recovery through MQTT.
        if getattr(self, 'assume_healthy_accounts', True):
            p = patch('models.account_health.AccountHealth.can_track', return_value=True)
            p.start()
            self.addCleanup(p.stop)
        self.tm = PS5TimeManager(str(Path(self.tmp.name) / 'test.db'))
        self.tm.set_global_setting('default_daily_limit_minutes', 120)
        self.tm.set_global_setting('warning_before_shutdown_minutes', 10)
        self.mqtt = Mock()
        self.mqtt.publish.return_value.rc = 0
        shutdown.warning_timers.clear()
        shutdown.user_warning_until.clear()
        shutdown.set_dependencies(self.tm, self.mqtt, True, {})
        handler.set_dependencies(self.tm, self.mqtt, False, {}, set(), {}, None,
                                 shutdown.apply_shutdown_policy,
                                 shutdown.start_shutdown_warning, Mock(), Mock())

    def advance(self, seconds):
        Clock.current += timedelta(seconds=seconds)

    def update(self, players, activity='playing', power='AWAKE'):
        self.players = players
        handler.handle_device_update('console', {'players': players, 'activity': activity,
            'power': power, 'device_status': 'online', 'title_name': 'Fortnite'})

    def play_for(self, seconds):
        while seconds:
            step = min(seconds, 5)
            self.advance(step)
            self.update(self.players)
            seconds -= step

    def users(self):
        return {s['user'] for s in self.tm.active_sessions.values()}

    def commands(self):
        return [c for c in self.mqtt.publish.call_args_list if c.args[0].endswith('/set/power')]

    def test_late_join_starts_and_counts_both_players(self):
        self.update(['Eddie'])
        self.play_for(60)
        self.update(['Eddie', 'Thomas'])
        self.play_for(120)
        self.assertEqual(self.users(), {'Eddie', 'Thomas'})
        self.assertEqual(self.tm.get_user_time_today('Eddie'), 3)
        self.assertEqual(self.tm.get_user_time_today('Thomas'), 2)

    def test_late_first_player_after_empty_playing_update(self):
        self.update([])
        self.update(['Thomas'])
        self.assertEqual(self.users(), {'Thomas'})

    def test_alternating_polls_do_not_reset_thomas(self):
        self.update(['Eddie', 'Thomas'])
        for _ in range(24):
            self.advance(4)
            self.update(['Eddie'])
            self.advance(1)
            self.update(['Eddie', 'Thomas'])
        self.assertEqual(len(self.tm.active_sessions), 2)
        self.assertEqual(self.tm.get_user_time_today('Thomas'), 2)

    def test_departed_player_stops_after_poll_grace(self):
        self.update(['Eddie', 'Thomas'])
        self.advance(31)
        self.update(['Eddie'])
        self.assertEqual(self.users(), {'Eddie'})

    def test_idle_and_standby_stop_both(self):
        for activity, power in [('idle', 'AWAKE'), ('playing', 'STANDBY')]:
            self.update(['Eddie', 'Thomas'])
            self.update(['Eddie', 'Thomas'], activity, power)
            self.assertFalse(self.tm.active_sessions)

    def test_global_limit_applies_to_both_accounts(self):
        self.tm.set_global_setting('default_daily_limit_minutes', 1)
        self.update(['Eddie', 'Thomas'])
        self.play_for(59)
        for user in ['Eddie', 'Thomas']:
            self.assertEqual(self.tm.get_user_limit_for_today(user), 1)
            self.assertFalse(self.tm.check_limit_exceeded(user))
        self.advance(1)
        self.update(['Eddie', 'Thomas'])
        check_timers_once(self.tm, {}, shutdown.apply_shutdown_policy)
        self.assertTrue(self.tm.check_limit_exceeded('Thomas'))
        self.assertTrue(self.commands())

    def test_stats_and_limit_api_match_admin_default(self):
        from flask import Flask
        from routes.api import register_routes
        app = Flask(__name__)
        register_routes(app, self.tm, {'Eddie', 'Thomas'}, True, self.mqtt,
                        Mock(), Mock(), {}, None, {})
        self.tm.set_global_setting('default_daily_limit_minutes', 120)
        self.update(['Eddie', 'Thomas'])
        self.play_for(120)
        with app.test_client() as client:
            for user in ['Eddie', 'Thomas']:
                stats = client.get(f'/api/users/{user}/stats').get_json()
                limits = client.get(f'/api/limits/{user}').get_json()
                self.assertEqual(stats['daily'], 2)
                self.assertEqual(stats['remaining'], 118)
                self.assertEqual(limits, {'current_time': 2, 'daily_limit': 120, 'remaining': 118})

    def test_weekly_and_daily_overrides_global(self):
        self.tm.set_user_limit('Eddie', 90)
        self.tm.set_user_weekly_limits('Thomas', {'sunday': 45})
        self.assertEqual(self.tm.get_user_limit_for_today('Eddie'), 90)
        self.assertEqual(self.tm.get_user_limit_for_today('Thomas'), 45)

    def test_zero_limit_late_join_does_not_interrupt_eligible_player(self):
        self.update(['Eddie'])
        self.tm.set_user_weekly_limits('Thomas', {'sunday': 0})
        self.update(['Eddie', 'Thomas'])
        self.play_for(40)
        self.assertEqual(len(self.commands()), 0)

    def test_disabled_shutdown_still_tracks_without_commands(self):
        self.tm.set_global_setting('enable_auto_shutdown', False)
        self.tm.set_global_setting('default_daily_limit_minutes', 0)
        self.update(['Eddie', 'Thomas'])
        self.play_for(60)
        check_timers_once(self.tm, {}, shutdown.apply_shutdown_policy)
        self.assertEqual(self.tm.get_user_time_today('Thomas'), 1)
        self.assertFalse(self.commands())
        self.assertFalse(shutdown.warning_timers)

    def warning(self):
        self.tm.set_global_setting('default_daily_limit_minutes', 5)
        self.update(['Thomas'])
        self.play_for(60)
        check_timers_once(self.tm, {}, shutdown.apply_shutdown_policy)
        return shutdown.warning_timers[('Thomas', 'console')]

    def test_warning_uses_remaining_time_and_is_not_duplicated(self):
        timer = self.warning()
        self.assertEqual(timer.seconds, 240)
        self.play_for(60)
        check_timers_once(self.tm, {}, shutdown.apply_shutdown_policy)
        self.assertIs(shutdown.warning_timers[('Thomas', 'console')], timer)
        self.assertFalse(self.commands())
        self.play_for(180)
        timer.callback()
        self.assertEqual(len(self.commands()), 1)

    def test_increased_limit_prevents_old_timer_shutdown(self):
        timer = self.warning()
        self.tm.set_global_setting('default_daily_limit_minutes', 60)
        self.play_for(240)
        timer.callback()
        self.assertFalse(self.commands())

    def test_disabled_shutdown_prevents_old_timer_shutdown(self):
        timer = self.warning()
        self.tm.set_global_setting('enable_auto_shutdown', False)
        self.play_for(240)
        timer.callback()
        self.assertFalse(self.commands())

    def test_departed_player_cannot_shutdown_other_player(self):
        timer = self.warning()
        self.advance(31)
        self.update(['Eddie'])
        self.play_for(240)
        timer.callback()
        self.assertFalse(self.commands())


if __name__ == '__main__':
    unittest.main()

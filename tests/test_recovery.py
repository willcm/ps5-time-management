"""Behavioral regressions for identity, recovery and unconfirmed time."""
from contextlib import closing
from datetime import datetime, timedelta
from itertools import combinations
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import json
import sqlite3
import threading
import unittest

import test_tracking as harness
from models.time_manager import PS5TimeManager
from mqtt import handler
from shutdown import manager as shutdown
from utils.timers import check_timers_once
import main


class RecoveryTests(unittest.TestCase):
    advance = harness.TrackingTests.advance
    update = harness.TrackingTests.update
    play_for = harness.TrackingTests.play_for
    users = harness.TrackingTests.users
    commands = harness.TrackingTests.commands

    def setUp(self):
        harness.TrackingTests.setUp(self)
        self.tm.set_global_setting('enable_auto_shutdown', False)
        self.addCleanup(setattr, main, 'time_manager', None)
        main.config = {}
        main.mqtt_client = self.mqtt
        main.time_manager = self.tm
        main.latest_device_status = handler.latest_device_status
        for name in ['PlayerA', 'PlayerB', 'PlayerC', 'PlayerD', 'PlayerE']:
            self.tm.add_user_if_new(name)

    def restart(self):
        self.tm = PS5TimeManager(self.tm.db_path)
        main.time_manager = self.tm
        handler.set_dependencies(self.tm, self.mqtt, False, {}, set(), {}, None,
            shutdown.apply_shutdown_policy, shutdown.start_shutdown_warning, Mock(), Mock())
        shutdown.set_dependencies(self.tm, self.mqtt, True, {})

    def total(self, name):
        return self.tm.get_user_time_today(name, rounded=False)

    def receive(self, players, retained=False, duplicate=False, topic='ps5-mqtt/console'):
        data = {'players': players, 'activity': 'playing', 'power': 'AWAKE',
                'device_status': 'online', 'title_name': 'Fortnite'}
        main.on_message(self.mqtt, None, SimpleNamespace(topic=topic,
            payload=json.dumps(data).encode(), retain=retained, dup=duplicate))

    def test_all_ten_pairs_among_five_accounts_keep_separate_totals(self):
        expected = {name: 0 for name in ['PlayerA', 'PlayerB', 'PlayerC', 'PlayerD', 'PlayerE']}
        for pair in combinations(expected, 2):
            with self.subTest(pair=pair):
                self.update(list(pair))
                self.play_for(60)
                self.update([], activity='none', power='STANDBY')
                for user in pair:
                    expected[user] += 1
                for user, minutes in expected.items():
                    self.assertAlmostEqual(self.total(user), minutes)

    def test_switch_from_third_player_to_pair(self):
        self.update(['PlayerC'])
        self.play_for(60)
        self.update(['PlayerA', 'PlayerB'])
        self.play_for(300)
        self.assertEqual(self.users(), {'PlayerA', 'PlayerB'})
        self.assertEqual([self.total(p) for p in ['PlayerA', 'PlayerB', 'PlayerC']], [5, 5, 1])

    def test_absent_player_is_not_charged_during_grace(self):
        self.update(['PlayerC'])
        self.play_for(60)
        self.advance(5)
        self.update(['PlayerA', 'PlayerB'])
        self.play_for(20)
        self.assertEqual(self.total('PlayerC'), 1)
        self.assertFalse(self.tm.player_is_confirmed('PlayerC', 'console'))
        self.play_for(20)
        self.assertEqual(self.total('PlayerC'), 1)
        self.assertNotIn('PlayerC', self.users())

    def test_restart_cannot_restore_absent_player_or_charge_downtime(self):
        self.update(['PlayerC'])
        self.play_for(60)
        self.advance(300)
        self.restart()
        self.receive(['PlayerA', 'PlayerB'])
        self.assertEqual(self.users(), {'PlayerA', 'PlayerB'})
        self.assertEqual(self.total('PlayerC'), 1)
        self.advance(5)
        self.receive(['PlayerA', 'PlayerB'])
        self.assertAlmostEqual(self.total('PlayerA'), 5/60)
        self.restart()
        self.restart()
        self.assertEqual(self.total('PlayerC'), 1)
        self.assertAlmostEqual(self.total('PlayerA'), 5/60)

    def test_same_pair_after_restart_starts_new_confirmed_intervals(self):
        self.update(['PlayerA', 'PlayerB'])
        self.play_for(60)
        self.advance(300)
        self.restart()
        self.update(['PlayerA', 'PlayerB'])
        self.play_for(60)
        self.assertEqual([self.total(p) for p in ['PlayerA', 'PlayerB']], [2, 2])

    def test_total_freezes_without_messages_even_before_watchdog_runs(self):
        self.update(['PlayerC'])
        self.play_for(60)
        self.advance(600)
        self.assertEqual(self.total('PlayerC'), 1)
        check_timers_once(self.tm, {}, shutdown.apply_shutdown_policy)
        self.assertFalse(self.users())
        self.assertEqual(self.total('PlayerC'), 1)
        self.assertFalse(self.commands())

    def test_late_update_does_not_bridge_a_silent_gap(self):
        self.update(['PlayerA'])
        self.play_for(60)
        self.advance(600)
        self.update(['PlayerA'])
        self.play_for(60)
        self.assertEqual(self.total('PlayerA'), 2)

    def test_retained_and_duplicate_messages_cannot_start_or_extend_sessions(self):
        self.receive(['PlayerC'], retained=True)
        self.receive(['PlayerC'], duplicate=True)
        self.assertFalse(self.users())
        self.receive(['PlayerA'])
        self.advance(20)
        self.receive(['PlayerA'], retained=True)
        self.advance(10)
        check_timers_once(self.tm, {}, Mock())
        self.assertFalse(self.users())
        self.assertEqual(self.total('PlayerA'), 0)

    def test_broker_disconnect_settles_and_reconnect_waits_for_fresh_data(self):
        self.update(['PlayerA', 'PlayerB'])
        self.play_for(60)
        main.on_disconnect(self.mqtt, None, None, 1, None)
        self.assertFalse(self.users())
        self.advance(300)
        self.receive(['PlayerA', 'PlayerB'], retained=True)
        self.assertFalse(self.users())
        self.receive(['PlayerC'])
        self.assertEqual(self.users(), {'PlayerC'})
        self.assertEqual([self.total(p) for p in ['PlayerA', 'PlayerB']], [1, 1])

    def test_subminute_sessions_keep_seconds_when_closed_and_restarted(self):
        for _ in range(3):
            self.update(['PlayerA'])
            self.play_for(35)
            before = self.total('PlayerA')
            self.update([], activity='none', power='STANDBY')
            self.assertEqual(self.total('PlayerA'), before)
            self.restart()
        self.assertAlmostEqual(self.total('PlayerA'), 105/60)
        self.assertEqual(self.tm.get_user_time_today('PlayerA'), 2)

    def test_midnight_splits_confirmed_time_between_days(self):
        harness.Clock.current = datetime(2026, 12, 13, 23, 59, 50)
        self.update(['PlayerA'])
        self.play_for(20)
        self.assertAlmostEqual(self.total('PlayerA'), 10/60)
        self.update([], activity='none', power='STANDBY')
        self.restart()
        self.assertAlmostEqual(self.total('PlayerA'), 10/60)
        with closing(sqlite3.connect(self.tm.db_path)) as conn:
            rows = conn.execute('SELECT date,total_minutes FROM user_stats WHERE user=? ORDER BY date',
                                ('PlayerA',)).fetchall()
        self.assertEqual([r[0] for r in rows], ['2026-12-13', '2026-12-14'])
        self.assertAlmostEqual(sum(r[1] for r in rows), 20/60)

    def test_game_switch_preserves_player_time_and_previous_game(self):
        self.update(['PlayerA'])
        self.play_for(60)
        handler.handle_device_update('console', {'players': ['PlayerA'], 'power': 'AWAKE',
            'device_status': 'online', 'activity': 'playing', 'title_name': 'Second game'})
        for _ in range(12):
            self.advance(5)
            handler.handle_device_update('console', {'players': ['PlayerA'], 'power': 'AWAKE',
                'device_status': 'online', 'activity': 'playing', 'title_name': 'Second game'})
        self.assertEqual(self.total('PlayerA'), 2)
        self.assertEqual(self.tm.get_game_time_today('PlayerA', 'Fortnite'), 1)
        self.assertEqual(self.tm.get_game_time_today('PlayerA', 'Second game'), 1)

    def test_old_database_keeps_completed_statistics_and_admin_settings(self):
        with closing(sqlite3.connect(self.tm.db_path)) as conn, conn:
            conn.execute('ALTER TABLE sessions DROP COLUMN last_confirmed_at')
            conn.execute('INSERT INTO user_stats (user,date,total_minutes,session_count) VALUES (?,?,?,?)',
                         ('PlayerC', '2026-12-13', 72, 3))
            conn.execute('''INSERT INTO sessions (user,game,start_time,ps5_id,active)
                VALUES ('PlayerC','Game','2026-12-13T08:00:00','console',1)''')
        self.tm.set_global_setting('default_daily_limit_minutes', 95)
        self.restart()
        self.assertEqual(self.total('PlayerC'), 72)
        self.assertEqual(self.tm.get_user_limit_for_today('PlayerC'), 95)
        self.assertFalse(self.users())
        self.restart()
        self.assertEqual(self.total('PlayerC'), 72)

    def test_malformed_payloads_and_account_topics_cannot_create_players(self):
        for topic, payload in [('ps5-mqtt/console', '[]'), ('ps5-mqtt/console', 'null'),
            ('ps5-mqtt/console/set/power', 'STANDBY'), ('ps5-mqtt/account/123', '{}')]:
            main.on_message(self.mqtt, None, SimpleNamespace(topic=topic, payload=payload.encode(), retain=False))
        self.receive('PlayerC')
        self.receive(['PlayerC', None])
        self.assertFalse(self.users())

    def test_console_updates_do_not_change_another_consoles_player(self):
        self.update(['PlayerA'])
        for _ in range(13):
            handler.handle_device_update('other', {'players': ['PlayerB'], 'power': 'AWAKE',
                'device_status': 'online', 'activity': 'playing', 'title_name': 'Game'})
            self.update(['PlayerA'])
            if _ < 12:
                self.advance(5)
        handler.handle_device_update('other', {'power': 'STANDBY', 'device_status': 'online', 'activity': 'none'})
        self.assertEqual(self.users(), {'PlayerA'})
        self.assertEqual(self.total('PlayerA'), 1)
        self.assertEqual(self.total('PlayerB'), 1)

    def test_missing_player_cannot_trigger_shutdown_during_grace(self):
        self.tm.set_global_setting('enable_auto_shutdown', True)
        self.tm.set_user_limit('PlayerC', 2)
        self.update(['PlayerC'])
        self.play_for(60)
        check_timers_once(self.tm, {}, shutdown.apply_shutdown_policy)
        timer = shutdown.warning_timers[('PlayerC', 'console')]
        self.advance(5)
        self.update(['PlayerA', 'PlayerB'])
        self.tm.set_user_limit('PlayerC', 0)
        timer.callback()
        check_timers_once(self.tm, {}, shutdown.apply_shutdown_policy)
        self.assertFalse(self.commands())

    def test_failed_checkpoint_write_does_not_expose_unpersisted_time(self):
        self.update(['PlayerA'])
        self.play_for(10)
        self.advance(5)
        with patch('models.session_ledger.sqlite3.connect', side_effect=sqlite3.OperationalError('test failure')):
            with self.assertRaises(sqlite3.OperationalError):
                self.update(['PlayerA'])
        self.assertAlmostEqual(self.total('PlayerA'), 10/60)
        self.restart()
        self.assertAlmostEqual(self.total('PlayerA'), 10/60)

    def test_disconnect_with_failed_database_write_still_blocks_enforcement(self):
        self.update(['PlayerA'])
        self.play_for(10)
        with patch('models.session_ledger.sqlite3.connect', side_effect=sqlite3.OperationalError('test failure')):
            main.on_disconnect(self.mqtt, None, None, 1, None)
        self.assertFalse(self.tm.player_is_confirmed('PlayerA', 'console'))
        self.assertFalse(shutdown.mqtt_connected)
        self.advance(60)
        check_timers_once(self.tm, {}, shutdown.apply_shutdown_policy)
        self.assertFalse(self.users())
        self.assertAlmostEqual(self.total('PlayerA'), 10/60)

    def test_gap_at_timeout_boundary_is_not_backfilled(self):
        self.update(['PlayerA'])
        self.play_for(10)
        self.advance(30)
        self.update(['PlayerA'])
        self.play_for(10)
        self.assertAlmostEqual(self.total('PlayerA'), 20/60)

    def test_offline_console_stops_even_if_old_activity_says_playing(self):
        self.update(['PlayerA'])
        self.play_for(10)
        handler.handle_device_update('console', {'players': ['PlayerA'], 'power': 'AWAKE',
            'device_status': 'offline', 'activity': 'playing', 'title_name': 'Fortnite'})
        self.advance(60)
        self.assertFalse(self.users())
        self.assertAlmostEqual(self.total('PlayerA'), 10/60)

    def test_concurrent_stats_reads_during_session_updates(self):
        self.update(['PlayerA', 'PlayerB'])
        failures = []
        def read():
            try:
                for _ in range(80):
                    self.tm.get_user_time_today('PlayerA')
                    self.tm.session_snapshot()
            except Exception as error:
                failures.append(error)
        thread = threading.Thread(target=read)
        thread.start()
        self.play_for(60)
        self.tm.pause_tracking()
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertFalse(failures)
        self.assertEqual(self.total('PlayerA'), 1)

    def test_replay_anonymized_live_multiplayer_messages(self):
        fixture = json.loads((Path(__file__).parent / 'fixtures/multiplayer_mqtt.json').read_text())
        records = fixture['records']
        self.assertGreater(len(records), 5)
        start = harness.Clock.current
        sightings = {}
        for record in records:
            harness.Clock.current = start + timedelta(seconds=record['seconds'])
            handler.handle_device_update('console', record['data'])
            for user in record['data']['players']:
                sightings.setdefault(user, []).append(record['seconds'])
        self.assertEqual(len(sightings), 2)
        for user, times in sightings.items():
            self.assertTrue(all(b-a < 30 for a,b in zip(times,times[1:])))
            self.assertAlmostEqual(self.total(user), (times[-1]-times[0])/60, places=6)
        before = {u: self.total(u) for u in sightings}
        self.advance(600)
        check_timers_once(self.tm, {}, Mock())
        self.assertFalse(self.users())
        self.restart()
        for user, minutes in before.items():
            self.assertAlmostEqual(self.total(user), minutes)
        self.assertEqual(self.total('PlayerC'), 0)


if __name__ == '__main__':
    unittest.main()

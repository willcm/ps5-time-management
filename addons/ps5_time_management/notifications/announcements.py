"""Durable spoken warnings, separate from mobile alerts and console control."""
from contextlib import closing
from datetime import datetime, timedelta
import hashlib
import json
import logging
import sqlite3
from threading import Thread, Lock
import time
from models.shared_play import console_allowances, remaining_text
from notifications.home_assistant import send_announcement, NotificationError

logger = logging.getLogger(__name__)
MAX_AGE_SECONDS = 90


class SpokenAnnouncements:
    def __init__(self, tm):
        self.tm = tm
        self.started = False
        self.delivery_lock = Lock()
        self.next_delivery = datetime.min
        with closing(sqlite3.connect(tm.db_path)) as conn, conn:
            conn.execute('''CREATE TABLE IF NOT EXISTS spoken_alerts (
                id TEXT PRIMARY KEY, user TEXT NOT NULL, console TEXT NOT NULL,
                day TEXT NOT NULL, allowance INTEGER NOT NULL, kind TEXT NOT NULL,
                warning INTEGER NOT NULL, target TEXT NOT NULL, engine TEXT NOT NULL,
                status TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                message TEXT, error TEXT)''')
            # A crash may occur after HA accepted audio. Never replay it blindly.
            conn.execute("UPDATE spoken_alerts SET status='failed', error=? WHERE status='sending'",
                         ('Delivery was interrupted; whether it played is unknown',))

    def settings(self):
        return (self.tm.get_global_setting('announcement_target', ''),
                self.tm.get_global_setting('announcement_tts_entity', ''))

    def warning_minutes(self):
        return int(self.tm.get_global_setting('warning_before_shutdown_minutes',
                   self.tm.config.get('warning_before_shutdown_minutes', 1)))

    def volume(self):
        value = self.tm.get_global_setting('announcement_volume', '')
        return int(value) if value else None

    def observe(self, ps5_id):
        """Under the session lock. No network calls on the tracking path."""
        target, engine = self.settings()
        if not target or not engine:
            return
        snapshot = console_allowances(self.tm, ps5_id)
        if snapshot['settling']:
            return
        now = datetime.now()
        warning = self.warning_minutes()
        for user, player in snapshot['players'].items():
            remaining = player['remaining']
            if (remaining is None or not player['allowed']
                    or not self.tm.player_is_confirmed(user, ps5_id)):
                continue
            kind = 'expired' if remaining <= 0 else 'warning'
            if kind == 'warning' and (warning <= 0 or remaining > warning):
                continue
            key = [now.date().isoformat(), ps5_id, user, player['limit'], kind]
            event_id = hashlib.sha256(json.dumps(key).encode()).hexdigest()
            with closing(sqlite3.connect(self.tm.db_path)) as conn, conn:
                conn.execute('''INSERT OR IGNORE INTO spoken_alerts
                    (id,user,console,day,allowance,kind,warning,target,engine,status,created_at,updated_at)
                    VALUES (?,?,?,?,?,?,?,?,?,'pending',?,?)''',
                    (event_id, user, ps5_id, key[0], player['limit'], kind, warning,
                     target, engine, now.isoformat(), now.isoformat()))
                conn.execute('DELETE FROM spoken_alerts WHERE day < ?',
                             ((now.date() - timedelta(days=30)).isoformat(),))

    def message_if_current(self, row, now):
        """Discard old warnings instead of speaking yesterday's or stale balances."""
        if (self.settings() != (row['target'], row['engine'])
                or row['day'] != now.date().isoformat()
                or not 0 <= (now - datetime.fromisoformat(row['created_at'])).total_seconds() <= MAX_AGE_SECONDS
                or self.tm.get_user_limit_for_today(row['user']) != row['allowance']
                or not self.tm.get_user_access(row['user'])):
            return None
        remaining = max(0, row['allowance'] - self.tm.get_user_time_today(row['user'], rounded=False))
        if row['kind'] == 'warning':
            if (not self.tm.player_is_confirmed(row['user'], row['console'])
                    or self.warning_minutes() != row['warning']
                    or not 0 < remaining <= row['warning']):
                return None
            return f"{row['user']}, you have {remaining_text(remaining)} of PS5 time remaining."
        if remaining > 0:
            return None
        message = f"{row['user']}, your PS5 time has finished. Please stop playing."
        snapshot = console_allowances(self.tm, row['console'])
        others = sorted((p for p in snapshot['eligible'] if p['user'] != row['user']), key=lambda p: p['user'])
        if others:
            message += ' ' + ' '.join(f"{p['user']} has {remaining_text(p['remaining'])} remaining."
                                     for p in others)
        return message

    def deliver_once(self):
        # Serial delivery avoids overlapping two children's spoken messages.
        with self.delivery_lock:
            now = datetime.now()
            if now < self.next_delivery:
                return
            with closing(sqlite3.connect(self.tm.db_path)) as conn:
                conn.row_factory = sqlite3.Row
                rows = conn.execute("SELECT * FROM spoken_alerts WHERE status='pending' ORDER BY created_at,id").fetchall()
            for row in rows:
                with self.tm.session_lock:
                    message = self.message_if_current(row, now)
                    with closing(sqlite3.connect(self.tm.db_path)) as conn, conn:
                        claimed = conn.execute('''UPDATE spoken_alerts SET status=?,message=?,updated_at=?
                            WHERE id=? AND status='pending' ''',
                            ('sending' if message else 'cancelled', message, now.isoformat(), row['id']))
                    if not claimed.rowcount or not message:
                        continue
                status, error = 'accepted', None
                try:
                    send_announcement(row['target'], row['engine'], message, volume=self.volume())
                except NotificationError as exc:
                    status, error = 'failed', str(exc)
                except Exception:
                    status, error = 'failed', 'Home Assistant could not complete the announcement'
                    logger.exception('Spoken warning delivery failed')
                with closing(sqlite3.connect(self.tm.db_path)) as conn, conn:
                    conn.execute('UPDATE spoken_alerts SET status=?,error=?,updated_at=? WHERE id=?',
                                 (status, error, datetime.now().isoformat(), row['id']))
                self.next_delivery = datetime.now() + timedelta(seconds=max(10, len(message.split()) / 2 + 3))
                # No automatic retry after an ambiguous timeout: it may have played.
                return

    def latest(self):
        with closing(sqlite3.connect(self.tm.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute('SELECT user,target,kind,status,message,error,updated_at FROM spoken_alerts '
                               'ORDER BY updated_at DESC,rowid DESC LIMIT 1').fetchone()
        return dict(row) if row else None

    def start(self):
        if self.started:
            return
        self.started = True

        def worker():
            while True:
                try:
                    self.deliver_once()
                except Exception:
                    logger.exception('Could not process spoken warnings')
                time.sleep(2)

        Thread(target=worker, daemon=True, name='ps5-spoken-warnings').start()

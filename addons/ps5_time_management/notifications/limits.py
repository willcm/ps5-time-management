"""Durable, deduplicated limit alerts; delivery never blocks MQTT accounting."""
from contextlib import closing
from datetime import datetime, timedelta
import hashlib
import json
import logging
import sqlite3
from threading import Thread
import time
from models.shared_play import console_allowances, remaining_text
from notifications.home_assistant import send_notification, NotificationError

logger = logging.getLogger(__name__)


class LimitNotifications:
    def __init__(self, tm):
        self.tm = tm
        self.started = False
        with closing(sqlite3.connect(tm.db_path)) as conn, conn:
            conn.execute('''CREATE TABLE IF NOT EXISTS limit_alerts (
                id TEXT PRIMARY KEY, user TEXT NOT NULL, day TEXT NOT NULL,
                target TEXT NOT NULL, message TEXT NOT NULL, status TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0, next_attempt TEXT NOT NULL,
                updated_at TEXT NOT NULL, error TEXT)''')

    def observe(self, ps5_id):
        """Called after ALL players have been reconciled, under the session lock."""
        try:
            self.tm.announcements.observe(ps5_id)
        except Exception:
            logger.exception('Could not queue spoken warning; tracking continues')
        target = self.tm.get_global_setting('notification_target', '')
        if not target:
            return
        snapshot = console_allowances(self.tm, ps5_id)
        if snapshot['settling']:
            return
        now = datetime.now()
        day = now.date().isoformat()
        for user, player in snapshot['players'].items():
            if (player['remaining'] is None or player['remaining'] > 0
                    or not self.tm.player_is_confirmed(user, ps5_id)):
                continue
            others = [p for p in snapshot['eligible'] if p['user'] != user]
            message = f"{user} has used today's PS5 time. "
            if others:
                message += ' '.join(f"{p['user']} has {remaining_text(p['remaining'])} left."
                                    for p in sorted(others, key=lambda p: p['user']))
                message += f' PS5 stays on. {user} should stop playing.'
            else:
                message += 'No other active player has time remaining. '
                message += ('Standby will be requested.' if self.tm.auto_shutdown_enabled()
                            else 'Automatic standby is disabled.')
            # A larger allowance can expire again. Reconnects, restarts and
            # changing notification devices must not repeat the same event.
            key = json.dumps([day, ps5_id, user, player['limit']])
            event_id = hashlib.sha256(key.encode()).hexdigest()
            with closing(sqlite3.connect(self.tm.db_path)) as conn, conn:
                inserted = conn.execute('''INSERT OR IGNORE INTO limit_alerts
                    (id,user,day,target,message,status,next_attempt,updated_at)
                    VALUES (?,?,?,?,?,'pending',?,?)''',
                    (event_id, user, day, target, message, now.isoformat(), now.isoformat()))
                if inserted.rowcount:
                    logger.info('Queued PS5 limit notification: %s', message)
                conn.execute('DELETE FROM limit_alerts WHERE day < ?',
                             ((now.date() - timedelta(days=30)).isoformat(),))

    def deliver_once(self):
        now = datetime.now()
        with closing(sqlite3.connect(self.tm.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute("SELECT * FROM limit_alerts WHERE status='pending' AND next_attempt<=?",
                                (now.isoformat(),)).fetchall()
        for row in rows:
            # Turning off/changing the target also cancels queued old deliveries.
            current_target = self.tm.get_global_setting('notification_target', '')
            error = None
            status = 'sent'
            if current_target != row['target'] or row['day'] != now.date().isoformat():
                status = 'cancelled'
            else:
                try:
                    send_notification(row['target'], 'PS5 time limit reached', row['message'],
                                      'ps5-limit-' + row['id'][:24])
                except NotificationError as exc:
                    error = str(exc)
                    status = 'failed' if row['attempts'] >= 2 else 'pending'
                    logger.warning('PS5 limit notification delivery failed; attempt %s', row['attempts'] + 1)
            with closing(sqlite3.connect(self.tm.db_path)) as conn, conn:
                conn.execute('''UPDATE limit_alerts SET status=?, attempts=attempts+1,
                    updated_at=?, next_attempt=?, error=? WHERE id=?''',
                    (status, now.isoformat(), (now + timedelta(seconds=60)).isoformat(), error, row['id']))

    def latest(self):
        with closing(sqlite3.connect(self.tm.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute('SELECT user,target,message,status,updated_at,error FROM limit_alerts '
                               'ORDER BY updated_at DESC LIMIT 1').fetchone()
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
                    logger.exception('Could not process PS5 limit notifications')
                time.sleep(5)

        Thread(target=worker, daemon=True, name='ps5-limit-notifications').start()

"""Persist confirmed play intervals; never extrapolate through missing evidence."""
from datetime import datetime, timedelta
from functools import wraps
from contextlib import closing
import logging
import sqlite3
import uuid

logger = logging.getLogger(__name__)
PRESENCE_TIMEOUT_SECONDS = 30


def locked(method):
    @wraps(method)
    def call(self, *args, **kwargs):
        with self.session_lock:
            return method(self, *args, **kwargs)
    return call


class SessionLedger:
    @locked
    def session_snapshot(self):
        return {key: dict(value) for key, value in self.active_sessions.items()}

    @locked
    def start_session(self, user, game, ps5_id):
        if not self.account_health.can_track(user):
            return False
        if any(s['user'] == user and s['ps5_id'] == ps5_id
               for s in self.active_sessions.values()):
            return False
        now = datetime.now()
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            cursor = conn.execute('''INSERT INTO sessions
                (user, game, start_time, ps5_id, active, ended_normally, last_confirmed_at)
                VALUES (?, ?, ?, ?, 1, 0, ?)''', (user, game, now.isoformat(), ps5_id, now.isoformat()))
            db_id = cursor.lastrowid
        session_id = uuid.uuid4().hex
        self.active_sessions[session_id] = {
            'user': user, 'game': game, 'ps5_id': ps5_id, 'start_time': now,
            'last_seen_at': now, 'missing': False, 'warnings_sent': [], 'db_id': db_id}
        return session_id

    @locked
    def confirm_session(self, session_id, game):
        session = self.active_sessions[session_id]
        if not self.account_health.can_track(session['user']):
            self.end_session(session_id, ended_normally=False)
            return False
        now = datetime.now()
        gap = (now - session['last_seen_at']).total_seconds()
        if gap < 0:
            return session_id  # A backwards wall-clock adjustment is not play evidence.
        if gap >= PRESENCE_TIMEOUT_SECONDS:
            user, ps5_id = session['user'], session['ps5_id']
            self.end_session(session_id, ended_normally=False)
            return self.start_session(user, game, ps5_id)
        # Commit the checkpoint before exposing the additional time to readers.
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute('UPDATE sessions SET last_confirmed_at=? WHERE id=? AND active=1',
                         (now.isoformat(), session['db_id']))
        session['last_seen_at'] = now
        session['missing'] = False
        if game != session['game']:
            user, ps5_id = session['user'], session['ps5_id']
            self.end_session(session_id)
            return self.start_session(user, game, ps5_id)
        return session_id

    @staticmethod
    def _day_intervals(start, end):
        while start < end:
            midnight = datetime.combine(start.date() + timedelta(days=1), datetime.min.time())
            stop = min(end, midnight)
            yield start.date().isoformat(), (stop - start).total_seconds() / 60
            start = stop

    def _finish_record(self, conn, row, ended_normally):
        db_id, user, game, start_text, checkpoint = row
        start = datetime.fromisoformat(start_text)
        # Old versions did not persist a checkpoint. Preserve their record, but
        # do not invent playtime between its start and this process starting.
        end = max(start, datetime.fromisoformat(checkpoint)) if checkpoint else start
        if not checkpoint:
            logger.warning('Interrupted session %s has no confirmed checkpoint; downtime excluded', db_id)
        duration = (end - start).total_seconds()
        changed = conn.execute('''UPDATE sessions SET end_time=?, duration_seconds=?,
            active=0, ended_normally=? WHERE id=? AND (active=1 OR end_time IS NULL)''',
            (end.isoformat(), duration, int(ended_normally), db_id)).rowcount
        if not changed:
            return
        for date, minutes in self._day_intervals(start, end):
            existing = conn.execute('SELECT id FROM user_stats WHERE user=? AND date=?',
                                    (user, date)).fetchone()
            if existing:
                conn.execute('''UPDATE user_stats SET total_minutes=COALESCE(total_minutes,0)+?,
                    session_count=COALESCE(session_count,0)+1 WHERE id=?''', (minutes, existing[0]))
            else:
                conn.execute('''INSERT INTO user_stats (user,date,total_minutes,session_count)
                    VALUES (?,?,?,1)''', (user, date, minutes))
            existing = conn.execute('SELECT id FROM game_stats WHERE user=? AND game=? AND date=?',
                                    (user, game, date)).fetchone()
            if existing:
                conn.execute('UPDATE game_stats SET minutes_played=COALESCE(minutes_played,0)+? WHERE id=?',
                             (minutes, existing[0]))
            else:
                conn.execute('INSERT INTO game_stats (user,game,date,minutes_played) VALUES (?,?,?,?)',
                             (user, game, date, minutes))

    @locked
    def end_session(self, session_id, ended_normally=True):
        session = self.active_sessions.get(session_id)
        if session is None:
            return False
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            row = conn.execute('''SELECT id,user,game,start_time,last_confirmed_at
                FROM sessions WHERE id=?''', (session['db_id'],)).fetchone()
            self._finish_record(conn, row, ended_normally)
        self.active_sessions.pop(session_id)
        return True

    @locked
    def recover_interrupted_sessions(self):
        """Settle once at saved evidence, before accepting any MQTT messages."""
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            rows = conn.execute('''SELECT id,user,game,start_time,last_confirmed_at
                FROM sessions WHERE active=1 OR end_time IS NULL''').fetchall()
            for row in rows:
                self._finish_record(conn, row, False)
        return len(rows)

    @locked
    def expire_sessions(self):
        now = datetime.now()
        for session_id, session in list(self.active_sessions.items()):
            if (not self.account_health.can_track(session['user']) or
                    (now - session['last_seen_at']).total_seconds() >= PRESENCE_TIMEOUT_SECONDS):
                session['missing'] = True  # Block enforcement even if settlement fails.
                self.end_session(session_id, ended_normally=False)

    @locked
    def pause_tracking(self):
        for session in self.active_sessions.values():
            session['missing'] = True
        for session_id in list(self.active_sessions):
            try:
                self.end_session(session_id, ended_normally=False)
            except sqlite3.Error:
                # Freeze immediately even if storage is temporarily unavailable;
                # the watchdog/recovery can retry settlement from the checkpoint.
                logger.exception('Could not settle paused session %s', session_id)

    def session_is_confirmed(self, session):
        age = (datetime.now() - session['last_seen_at']).total_seconds()
        return (not session.get('missing', False) and 0 <= age < PRESENCE_TIMEOUT_SECONDS
                and self.account_health.can_track(session['user']))

    @locked
    def player_is_confirmed(self, user, ps5_id):
        return any(s['user'] == user and s['ps5_id'] == ps5_id and self.session_is_confirmed(s)
                   for s in self.active_sessions.values())

    @staticmethod
    def confirmed_seconds(session, lower=None, upper=None):
        start, end = session['start_time'], session['last_seen_at']
        if lower is not None:
            start = max(start, lower)
        if upper is not None:
            end = min(end, upper)
        return max(0, (end - start).total_seconds())

    @locked
    def period_minutes(self, user, days=0, game=None, rounded=True):
        today = datetime.now().date()
        lower = datetime.combine(today - timedelta(days=days), datetime.min.time())
        upper = datetime.combine(today + timedelta(days=1), datetime.min.time())
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            if game is None:
                saved = conn.execute('''SELECT SUM(total_minutes) FROM user_stats
                    WHERE user=? AND date>=? AND date<?''',
                    (user, lower.date().isoformat(), upper.date().isoformat())).fetchone()[0]
            else:
                saved = conn.execute('''SELECT SUM(minutes_played) FROM game_stats
                    WHERE user=? AND game=? AND date>=? AND date<?''',
                    (user, game, lower.date().isoformat(), upper.date().isoformat())).fetchone()[0]
        active = sum(self.confirmed_seconds(s, lower, upper) / 60
                     for s in self.active_sessions.values()
                     if s['user'] == user and (game is None or s['game'] == game))
        minutes = (saved or 0) + active
        return int(round(minutes)) if rounded else minutes

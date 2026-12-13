"""Durable command outcomes; publishing a command is never proof of standby."""
from contextlib import closing
from datetime import datetime, timedelta
import sqlite3

# PS5-MQTT can spend 115 seconds on three Remote Play attempts plus pauses.
CONFIRMATION_TIMEOUT_SECONDS = 150
RETRY_DELAY_SECONDS = 60


class ShutdownLedger:
    def __init__(self, db_path):
        self.db_path = db_path
        with closing(sqlite3.connect(db_path)) as conn, conn:
            columns = {r[1] for r in conn.execute('PRAGMA table_info(shutdown_events)')}
            for name, definition in [('status', "TEXT NOT NULL DEFAULT 'unknown'"),
                                     ('updated_at', 'TEXT'), ('detail', 'TEXT')]:
                if name not in columns:
                    conn.execute(f'ALTER TABLE shutdown_events ADD COLUMN {name} {definition}')
            conn.execute("""UPDATE shutdown_events SET status='failed',updated_at=?,detail=?
                WHERE status='requested'""", (datetime.now().isoformat(),
                'Tracker restarted before standby could be confirmed'))

    def events(self, ps5_id=None, limit=50):
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            query = 'SELECT * FROM shutdown_events'
            args = []
            if ps5_id is not None:
                query += ' WHERE ps5_id=?'
                args.append(ps5_id)
            rows = conn.execute(query + ' ORDER BY id DESC LIMIT ?', args + [limit]).fetchall()
        result = [dict(row) for row in rows]
        for row in result:
            if row['status'] == 'requested':
                row['deadline'] = (datetime.fromisoformat(row['created_at']) +
                    timedelta(seconds=CONFIRMATION_TIMEOUT_SECONDS)).isoformat()
        return result

    def latest(self, ps5_id):
        events = self.events(ps5_id, 1)
        return events[0] if events else None

    def request(self, ps5_id, user, reason):
        now = datetime.now().isoformat()
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            cursor = conn.execute('''INSERT INTO shutdown_events
                (user,ps5_id,reason,mode,created_at,status,updated_at,detail)
                VALUES (?,?,?,'standby',?,'requested',?,?)''',
                (user, ps5_id, reason, now, now, 'Waiting for fresh console standby feedback'))
        return cursor.lastrowid

    def finish(self, event_id, status, detail):
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute('''UPDATE shutdown_events SET status=?,updated_at=?,detail=?
                WHERE id=? AND status='requested' ''',
                (status, datetime.now().isoformat(), detail, event_id))

    def expire(self):
        cutoff = (datetime.now() - timedelta(seconds=CONFIRMATION_TIMEOUT_SECONDS)).isoformat()
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute("""UPDATE shutdown_events SET status='failed',updated_at=?,detail=?
                WHERE status='requested' AND created_at<=?""", (datetime.now().isoformat(),
                'No standby confirmation within 150 seconds; the console may still be awake', cutoff))

    def observe(self, ps5_id, data):
        self.expire()
        event = self.latest(ps5_id)
        if (event and event['status'] == 'requested'
                and datetime.now() > datetime.fromisoformat(event['created_at'])
                and data.get('power') == 'STANDBY' and data.get('device_status') == 'online'
                and data.get('activity') == 'none'):
            self.finish(event['id'], 'confirmed', 'PS5-MQTT reported the console in standby')

    def disconnect(self):
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute("""UPDATE shutdown_events SET status='failed',updated_at=?,detail=?
                WHERE status='requested'""", (datetime.now().isoformat(),
                'MQTT disconnected before standby could be confirmed'))

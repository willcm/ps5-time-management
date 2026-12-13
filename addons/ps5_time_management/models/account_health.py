"""Use PS5-MQTT's per-account poll results, never cached console players, as health evidence."""
from contextlib import closing
from datetime import datetime
import re
import sqlite3
from threading import RLock
from models.session_ledger import locked

HEALTH_TIMEOUT_SECONDS = 30


class AccountHealth:
    def __init__(self, db_path, topic_prefix='ps5-mqtt', session_lock=None):
        self.db_path = db_path
        self.session_lock = session_lock if session_lock is not None else RLock()
        self.prefix = topic_prefix.rstrip('/') + '/account/'
        self.polls = {}  # Deliberately not persisted: restart requires new evidence.
        with closing(sqlite3.connect(db_path)) as conn, conn:
            conn.execute('''CREATE TABLE IF NOT EXISTS psn_account_links
                (account_id TEXT PRIMARY KEY, user TEXT NOT NULL)''')
            self.links = dict(conn.execute('SELECT account_id,user FROM psn_account_links'))

    @locked
    def discover(self, data):
        """Retained discovery identifies accounts; it never proves authentication."""
        if not isinstance(data, dict):
            return False
        topic = data.get('state_topic', '')
        if not isinstance(topic, str) or not topic.startswith(self.prefix):
            return False
        account_id = topic[len(self.prefix):]
        device = data.get('device')
        if not re.fullmatch(r'[0-9]+', account_id) or not isinstance(device, dict):
            return False
        name = device.get('name')
        identifiers = device.get('identifiers')
        if (not isinstance(name, str) or not name.startswith('PSN ') or not name[4:]
                or not isinstance(identifiers, list)
                or 'psn_account_' + account_id not in identifiers):
            return False
        user = name[4:]
        if self.links.get(account_id) != user:
            with closing(sqlite3.connect(self.db_path)) as conn, conn:
                conn.execute('INSERT OR REPLACE INTO psn_account_links VALUES (?,?)', (account_id, user))
            self.links[account_id] = user
            self.polls.pop(account_id, None)
        return True

    @locked
    def receive(self, topic, payload, retained=False, duplicate=False):
        if not topic.startswith(self.prefix):
            return False
        parts = topic[len(self.prefix):].split('/')
        if not re.fullmatch(r'[0-9]+', parts[0]) or parts[1:] not in ([], ['availability']):
            return False
        if duplicate:
            return True
        poll = self.polls.setdefault(parts[0], {})
        now = datetime.now()
        if parts[1:]:
            if payload == 'offline':
                # A retained failure may block, but retained success cannot enable billing.
                poll.update(available=False, available_at=now)
            elif payload == 'online' and not retained:
                poll.update(available=True, available_at=now)
        elif not retained and isinstance(payload, dict) and payload.get('online') in ('ON', 'OFF'):
            poll.update(online=payload['online'] == 'ON', state_at=now)
        return True

    @locked
    def status(self, user):
        ids = [key for key, name in self.links.items() if name == user]
        if len(ids) != 1:
            return {'status': 'unknown', 'can_track': False,
                    'message': 'Waiting for a unique PSN account link'}
        poll = self.polls.get(ids[0], {})
        if poll.get('available') is False:
            return {'status': 'unavailable', 'can_track': False,
                    'message': 'PSN account unavailable; check the account link or PSN connection'}
        now = datetime.now()
        if not all(poll.get(key) and 0 <= (now - poll[key]).total_seconds() < HEALTH_TIMEOUT_SECONDS
                   for key in ('available_at', 'state_at')):
            return {'status': 'waiting', 'can_track': False,
                    'message': 'Waiting for fresh PSN account updates'}
        return {'status': 'healthy', 'can_track': poll.get('available') is True and poll.get('online') is True,
                'message': 'Account connected' if poll.get('online') else 'Account connected; player offline'}

    @locked
    def can_track(self, user):
        return self.status(user)['can_track']

    @locked
    def disconnect(self):
        self.polls.clear()

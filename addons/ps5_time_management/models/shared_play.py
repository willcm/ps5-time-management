"""Console-wide limits, with a short window for alternating player reports."""
from datetime import datetime
from models.session_ledger import PRESENCE_TIMEOUT_SECONDS


def console_allowances(tm, ps5_id):
    """Recent players can protect shared play, but cannot enforce against others.

    A missing player is retained only for the existing presence window. Account
    health must still be valid, and users on another console do not count.
    Call under the session lock.
    """
    now = datetime.now()
    players = {}
    for session in list(tm.active_sessions.values()):
        age = (now - session['last_seen_at']).total_seconds()
        if (session['ps5_id'] != ps5_id or not 0 <= age < PRESENCE_TIMEOUT_SECONDS
                or not tm.account_health.can_track(session['user'])):
            continue
        user = session['user']
        limit = tm.get_user_limit_for_today(user)
        used = tm.get_user_time_today(user, rounded=False)
        remaining = None if limit is None else max(0, limit - used)
        players[user] = {'user': user, 'limit': limit, 'remaining': remaining,
                         'allowed': tm.get_user_access(user),
                         'started_at': session['start_time']}
    eligible = [p for p in players.values()
                if p['allowed'] and (p['remaining'] is None or p['remaining'] > 0)]
    # Wait for at least one full presence window on a newly observed console.
    # The first post-restart poll may contain only the exhausted child.
    settling = bool(players) and min((now - p['started_at']).total_seconds()
                                    for p in players.values()) < PRESENCE_TIMEOUT_SECONDS
    return {'players': players, 'eligible': eligible, 'settling': settling}


def remaining_text(minutes):
    if minutes is None:
        return 'unlimited time'
    if 0 < minutes < 0.5:
        return 'less than 1 minute'
    value = round(minutes)
    return f'{value} minute' + ('' if value == 1 else 's')

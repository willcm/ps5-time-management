"""Periodic limit checks, separate from the clock loop for deterministic tests."""
import logging
import time

logger = logging.getLogger(__name__)


def check_timers_once(time_manager, config, apply_shutdown_policy_func):
    with time_manager.session_lock:
        time_manager.shutdowns.expire()
        time_manager.expire_sessions()
        for ps5_id in {s['ps5_id'] for s in time_manager.active_sessions.values()}:
            time_manager.limit_notifications.observe(ps5_id)
        _check_confirmed_players(time_manager, config, apply_shutdown_policy_func)


def _check_confirmed_players(time_manager, config, apply_shutdown_policy_func):
    for session in list(time_manager.active_sessions.values()):
        if not time_manager.session_is_confirmed(session):
            continue
        user = session['user']
        limit = time_manager.get_user_limit_for_today(user)
        used = time_manager.get_user_time_today(user, rounded=False)
        remaining = None if limit is None else max(0, limit - used)
        if not time_manager.get_user_access(user):
            apply_shutdown_policy_func(user, session['ps5_id'], reason='access_disabled')
        elif remaining is not None and remaining <= 0:
            if 'limit_exceeded' not in session.setdefault('warnings_sent', []):
                session['warnings_sent'].append('limit_exceeded')
                time_manager.add_notification(user, 'limit_exceeded',
                                              'Your time limit has been reached for today')
            apply_shutdown_policy_func(user, session['ps5_id'], reason='limit_exceeded', immediate=True)
        elif remaining is not None and config.get('graceful_shutdown_warnings', True):
            warning = int(time_manager.get_global_setting(
                'warning_before_shutdown_minutes', config.get('warning_before_shutdown_minutes', 1)))
            if remaining <= warning:
                if 'warning_sent' not in session.setdefault('warnings_sent', []):
                    session['warnings_sent'].append('warning_sent')
                    time_manager.add_notification(user, 'warning',
                                                  f'You have {remaining:.0f} minutes remaining')
                apply_shutdown_policy_func(user, session['ps5_id'], reason='limit_warning')


def check_timers(time_manager, config, apply_shutdown_policy_func):
    while True:
        time.sleep(5)
        try:
            check_timers_once(time_manager, config, apply_shutdown_policy_func)
        except Exception:
            logger.exception('Error in timer check')

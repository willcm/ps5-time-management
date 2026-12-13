"""Shutdown management for PS5 Time Management add-on"""
import logging
from datetime import datetime, timedelta
from threading import Timer
import sqlite3
from models.shutdown_ledger import RETRY_DELAY_SECONDS
from models.shared_play import console_allowances
import paho.mqtt.client as mqtt

logger = logging.getLogger(__name__)

# Global state that needs to be accessed
time_manager = None  # Will be set by main
mqtt_client = None  # Will be set by main
mqtt_connected = False  # Will be set by main
config_dict = {}  # Will be set by main
user_warning_until = {}  # user -> datetime when warning expires
warning_timers = {}  # (user, ps5_id) -> Timer


def set_dependencies(tm, mqtt, mqtt_conn, cfg):
    """Set the time manager, mqtt client, connection status, and config dependencies"""
    global time_manager, mqtt_client, mqtt_connected, config_dict
    time_manager = tm
    mqtt_client = mqtt
    mqtt_connected = mqtt_conn
    config_dict = cfg


def apply_shutdown_policy(user: str, ps5_id: str, reason: str, immediate: bool = False):
    """Respect the auto-shutdown toggle and warn only until the actual deadline."""
    if not time_manager or not time_manager.auto_shutdown_enabled():
        return
    if not time_manager.player_is_confirmed(user, ps5_id):
        return
    if immediate:
        enforce_standby(ps5_id, user, reason)
        return
    delay_seconds = None
    if reason.startswith('limit'):
        limit = time_manager.get_user_limit_for_today(user)
        if limit is None:
            return
        remaining = limit - time_manager.get_user_time_today(user, rounded=False)
        if remaining <= 0:
            enforce_standby(ps5_id, user, reason)
            return
        delay_seconds = remaining * 60
    start_shutdown_warning(user, ps5_id, delay_seconds, reason)


def start_shutdown_warning(user: str, ps5_id: str, delay_seconds=None, reason='time_limit'):
    """Schedule one warning per player/console, and recheck policy at expiry."""
    if not mqtt_client or not time_manager.auto_shutdown_enabled():
        return
    key = (user, ps5_id)
    if key in warning_timers:
        return
    if delay_seconds is None:
        delay_seconds = int(time_manager.get_global_setting(
            'warning_before_shutdown_minutes',
            config_dict.get('warning_before_shutdown_minutes', 1))) * 60
    warning_end = datetime.now() + timedelta(seconds=delay_seconds)
    user_warning_until[user] = warning_end
    mqtt_client.publish(f"ps5_time_management/{user}/warning", "ON", retain=True)

    def standby_after_delay():
        with time_manager.session_lock:
            # A cancelled callback must not clear a replacement timer.
            if warning_timers.get(key) is not timer:
                return
            warning_timers.pop(key, None)
            user_warning_until.pop(user, None)
            mqtt_client.publish(f"ps5_time_management/{user}/warning", "OFF", retain=True)
            time_manager.expire_sessions()
            if not time_manager.auto_shutdown_enabled():
                return
            if not time_manager.player_is_confirmed(user, ps5_id):
                return
            still_blocked = (not time_manager.get_user_access(user) if reason == 'access_disabled'
                             else time_manager.check_limit_exceeded(user))
            if still_blocked:
                enforce_standby(ps5_id, user, reason)

    timer = Timer(delay_seconds, standby_after_delay)
    timer.daemon = True
    warning_timers[key] = timer
    timer.start()
    logger.info(f"Started shutdown warning for {user}; deadline {warning_end}")


def enforce_standby(ps5_id: str, user: str | None = None, reason: str = 'manual_or_policy'):
    """Request standby and return an honest outcome; console feedback confirms it."""
    if not time_manager:
        return {'success': False, 'status': 'failed', 'error': 'Tracker is not ready', 'http_status': 503}
    with time_manager.session_lock:
        if user and (not time_manager.auto_shutdown_enabled()
                     or not time_manager.player_is_confirmed(user, ps5_id)):
            return {'success': False, 'status': 'blocked', 'error': 'Player is not confirmed', 'http_status': 409}
        if user:
            # Every automatic path (MQTT, timer and warning callback) must pass
            # the same console-wide check immediately before publishing.
            shared = console_allowances(time_manager, ps5_id)
            if shared['eligible'] or shared['settling']:
                return {'success': False, 'status': 'deferred',
                        'reason': 'shared_play' if shared['eligible'] else 'confirming_players',
                        'http_status': 409}
        try:
            time_manager.shutdowns.expire()
            previous = time_manager.shutdowns.latest(ps5_id)
            if previous and previous['status'] == 'requested':
                return {'success': True, 'status': 'requested', 'request': previous, 'http_status': 202}
            if user and previous and previous['status'] in ('failed', 'confirmed'):
                age = (datetime.now() - datetime.fromisoformat(previous['updated_at'])).total_seconds()
                if age < RETRY_DELAY_SECONDS:
                    return {'success': False, 'status': 'cooldown', 'request': previous, 'http_status': 409}
            event_id = time_manager.shutdowns.request(ps5_id, user, reason)
            error = None
            http_status = 502
            if not mqtt_client or not mqtt_connected:
                error = 'MQTT not connected; standby command was not sent'
                http_status = 503
            else:
                # Retire callbacks for this console. A published request cannot be withdrawn.
                for key, timer in list(warning_timers.items()):
                    if key[1] == ps5_id:
                        timer.cancel()
                        warning_timers.pop(key, None)
                        user_warning_until.pop(key[0], None)
                        try:
                            mqtt_client.publish(f'ps5_time_management/{key[0]}/warning', 'OFF', retain=True)
                        except Exception:
                            logger.warning('Could not clear warning sensor')
                if user:
                    user_warning_until.pop(user, None)
                topic = config_dict.get('mqtt_topic_prefix', 'ps5-mqtt').rstrip('/') + f'/{ps5_id}/set/power'
                try:
                    result = mqtt_client.publish(topic, 'STANDBY', qos=0, retain=False)
                    if result.rc != mqtt.MQTT_ERR_SUCCESS:
                        error = f'MQTT rejected the standby command (code {result.rc})'
                except Exception:
                    error = 'Could not publish the standby command'
            if error:
                time_manager.shutdowns.finish(event_id, 'failed', error)
                logger.warning(error)
            else:
                logger.info('Standby requested for console %s; awaiting confirmation (request %s)', ps5_id, event_id)
            event = time_manager.shutdowns.latest(ps5_id)
            return {'success': not error, 'status': event['status'], 'request': event,
                    **({'error': error} if error else {}), 'http_status': http_status if error else 202}
        except sqlite3.Error:
            logger.exception('Could not persist standby request outcome')
            return {'success': False, 'status': 'failed', 'error': 'Shutdown audit storage unavailable', 'http_status': 503}

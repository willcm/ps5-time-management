"""Shutdown management for PS5 Time Management add-on"""
import logging
from datetime import datetime, timedelta
from threading import Timer
import sqlite3
import paho.mqtt.client as mqtt

logger = logging.getLogger(__name__)

# Global state that needs to be accessed
time_manager = None  # Will be set by main
mqtt_client = None  # Will be set by main
mqtt_connected = False  # Will be set by main
config_dict = {}  # Will be set by main
user_warning_until = {}  # user -> datetime when warning expires
warning_timers = {}  # (user, ps5_id) -> Timer
last_standby_request = {}  # Bound automatic retries and coalesce simultaneous limits.


def set_dependencies(tm, mqtt, mqtt_conn, cfg):
    """Set the time manager, mqtt client, connection status, and config dependencies"""
    global time_manager, mqtt_client, mqtt_connected, config_dict
    time_manager = tm
    mqtt_client = mqtt
    mqtt_connected = mqtt_conn
    config_dict = cfg


def log_shutdown_event(user: str, ps5_id: str, reason: str, mode: str):
    """Log a shutdown event to the database"""
    if not time_manager:
        logger.error("Time manager not initialized")
        return
    try:
        conn = sqlite3.connect(time_manager.db_path)
        c = conn.cursor()
        c.execute('''INSERT INTO shutdown_events (user, ps5_id, reason, mode) VALUES (?, ?, ?, ?)''',
                  (user, ps5_id, reason, mode))
        conn.commit()
        conn.close()
        logger.info(f"Logged shutdown event: user={user}, reason={reason}, mode={mode}")
    except Exception as e:
        logger.warning(f"Failed to log shutdown event for {user}: {e}")


def has_shutdown_today(user: str) -> bool:
    """Return True if we have already enforced a shutdown for this user today."""
    if not time_manager:
        return False
    try:
        today = datetime.now().date().isoformat()
        conn = sqlite3.connect(time_manager.db_path)
        c = conn.cursor()
        c.execute('''SELECT 1 FROM shutdown_events 
                     WHERE user=? AND substr(created_at,1,10)=? 
                     LIMIT 1''', (user, today))
        row = c.fetchone()
        conn.close()
        return row is not None
    except Exception as e:
        logger.warning(f"Failed to check shutdown today for {user}: {e}")
        return False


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
    """Immediately enforce standby mode"""
    if user and not time_manager.player_is_confirmed(user, ps5_id):
        return
    if not mqtt_client:
        logger.error("MQTT client not initialized")
        return
    
    if not mqtt_connected:
        logger.error("MQTT client not connected - cannot send standby command")
        return

    now = datetime.now()
    if user and ps5_id in last_standby_request:
        if (now - last_standby_request[ps5_id]).total_seconds() < 30:
            return
    
    global user_warning_until
    # Retire other pending callbacks for this console after enforcing a limit.
    for key, timer in list(warning_timers.items()):
        if key[1] == ps5_id:
            timer.cancel()
            warning_timers.pop(key, None)
            user_warning_until.pop(key[0], None)
            mqtt_client.publish(f"ps5_time_management/{key[0]}/warning", "OFF", retain=True)
    if user:
        # Clear warning sensor (matching format used in publish_user_sensors)
        user_warning_until.pop(user, None)
        try:
            topic = f"ps5_time_management/{user}/warning"
            mqtt_client.publish(topic, "OFF", retain=True)
            logger.info(f"Cleared shutdown warning for {user}")
        except Exception as e:
            logger.error(f"Failed to clear warning sensor: {e}")
        
        # Log the shutdown event
        log_shutdown_event(user, ps5_id, reason, 'standby')
    
    # Send STANDBY command
    try:
        topic_prefix = config_dict.get('mqtt_topic_prefix', 'ps5-mqtt')
        standby_topic = f"{topic_prefix}/{ps5_id}/set/power"
        # Use QoS 0 for commands (as per ps5-mqtt plugin documentation)
        result = mqtt_client.publish(standby_topic, "STANDBY", qos=0, retain=False)
        
        # Check if publish was successful
        if result.rc == mqtt.MQTT_ERR_SUCCESS:
            if user:
                last_standby_request[ps5_id] = now
            logger.info(f"Published STANDBY command to {standby_topic} (message_id={result.mid})")
            if user:
                logger.info(f"Requested standby for {user} due to: {reason}")
        else:
            logger.error(f"Failed to publish STANDBY command - return code: {result.rc}")
    except Exception as e:
        logger.error(f"Failed to enforce standby: {e}", exc_info=True)


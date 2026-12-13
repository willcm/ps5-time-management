"""MQTT message handlers for PS5 Time Management add-on"""
import logging
from datetime import datetime
from models.time_manager import set_latest_device_status

logger = logging.getLogger(__name__)

# These will be set by main.py via set_dependencies
time_manager = None
mqtt_client = None
mqtt_connected = False
config = {}
discovered_users = set()
latest_device_status = {}
debug_user_name = None
apply_shutdown_policy_func = None
start_shutdown_warning_func = None
update_all_sensor_states_func = None
publish_user_sensors_func = None


def set_dependencies(tm, mqtt, mqtt_conn, cfg, discovered, latest_status, debug_user, 
                    shutdown_policy_func, warning_func, sensor_update_func, publish_func):
    """Set dependencies for MQTT handlers"""
    global time_manager, mqtt_client, mqtt_connected, config
    global discovered_users, latest_device_status, debug_user_name
    global apply_shutdown_policy_func, start_shutdown_warning_func, update_all_sensor_states_func
    global publish_user_sensors_func
    time_manager = tm
    mqtt_client = mqtt
    mqtt_connected = mqtt_conn
    config = cfg
    discovered_users = discovered
    latest_device_status = latest_status
    debug_user_name = debug_user
    apply_shutdown_policy_func = shutdown_policy_func
    start_shutdown_warning_func = warning_func
    update_all_sensor_states_func = sensor_update_func
    publish_user_sensors_func = publish_func


def handle_device_update(ps5_id, data):
    """Handle complete device update from ps5-mqtt"""
    logger.debug(f"Processing device update for PS5 {ps5_id}: {data}")
    
    # Extract players from the message
    players = data.get('players') or []
    
    power = data.get('power')
    device_status = data.get('device_status')
    activity = data.get('activity')
    
    # NOW update latest device status snapshot
    try:
        latest_device_status.update({
            'ps5_id': ps5_id,
            'power': power or latest_device_status.get('power'),
            'device_status': device_status or latest_device_status.get('device_status'),
            'activity': activity or latest_device_status.get('activity'),
            'players': players or [],
            'title_id': data.get('title_id'),
            'title_name': data.get('title_name'),
            'title_image': data.get('title_image'),
            'last_update': datetime.now().isoformat()
        })
        # Update the models module so PS5TimeManager can access it
        set_latest_device_status(latest_device_status)
    except Exception as e:
        logger.warning(f"Failed updating latest device status: {e}")
    if players:
        for player in players:
            if player and player not in discovered_users:
                discovered_users.add(player)
                # Persist the discovered user so it survives restarts/updates
                time_manager.add_user_if_new(player)
                logger.info(f"Discovered new user: {player}")
                # Publish sensors for new user
                if publish_user_sensors_func:
                    publish_user_sensors_func(player)
    
    # Account polls arrive separately: a player may appear after the console is
    # already playing, and may briefly disappear while the next poll completes.
    playing = (activity == 'playing' and power != 'STANDBY'
               and not (power == 'UNKNOWN' and device_status == 'offline'))
    now = datetime.now()
    grace_seconds = 30
    for session_id, session in list(time_manager.active_sessions.items()):
        if session.get('ps5_id') != ps5_id:
            continue
        if not playing:
            time_manager.end_session(session_id)
        elif session['user'] in players:
            session['last_seen_at'] = now
            session['game'] = data.get('title_name') or 'Unknown Game'
        else:
            last_seen = session.setdefault('last_seen_at', now)
            if (now - last_seen).total_seconds() >= grace_seconds:
                time_manager.end_session(session_id)

    if playing:
        for player in players:
            if not player or any(s['user'] == player and s.get('ps5_id') == ps5_id
                                 for s in list(time_manager.active_sessions.values())):
                continue
            game_name = data.get('title_name') or 'Unknown Game'
            # Track play even while a warning is pending or auto-shutdown is off.
            session_id = time_manager.start_session(player, game_name, ps5_id)
            if not session_id:
                continue
            time_manager.active_sessions[session_id]['last_seen_at'] = now
            if data.get('title_image'):
                time_manager.cache_game_image(game_name, data['title_image'])
            if not time_manager.get_user_access(player):
                apply_shutdown_policy_func(player, ps5_id, reason='access_disabled')
            elif time_manager.check_limit_exceeded(player):
                apply_shutdown_policy_func(player, ps5_id, reason='limit_reached', immediate=True)

    # Update sensor states for all discovered users (only if MQTT is ready)
    if mqtt_connected and mqtt_client is not None:
        update_all_sensor_states_func()


def handle_state_change(ps5_id, data):
    """Handle state change message"""
    logger.debug(f"State change for PS5 {ps5_id}: {data}")
    handle_device_update(ps5_id, data)


def handle_game_change(ps5_id, data):
    """Handle game change message"""
    logger.debug(f"Game change for PS5 {ps5_id}: {data}")
    # These legacy handlers just call handle_device_update
    handle_device_update(ps5_id, data)


def handle_user_change(ps5_id, data):
    """Handle user change message"""
    logger.debug(f"User change for PS5 {ps5_id}: {data}")
    # These legacy handlers just call handle_device_update
    handle_device_update(ps5_id, data)


def handle_activity_change(ps5_id, data):
    """Handle activity change message"""
    logger.debug(f"Activity change for PS5 {ps5_id}: {data}")
    # These legacy handlers just call handle_device_update
    handle_device_update(ps5_id, data)


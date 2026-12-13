"""MQTT message handlers for PS5 Time Management add-on"""
import logging
from datetime import datetime
from threading import Thread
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


def handle_device_update(ps5_id, data, retained=False):
    """Reconcile fresh player sightings, retaining only confirmed play intervals."""
    if retained or not isinstance(data, dict):
        return
    players = data.get('players') or []
    if not isinstance(players, list) or any(not isinstance(p, str) for p in players):
        logger.warning("Ignoring invalid player list for %s", ps5_id)
        return
    if data.get('power') not in ('AWAKE', 'STANDBY', 'UNKNOWN'):
        return
    if data.get('device_status') not in ('online', 'offline'):
        return
    if data.get('activity') not in ('playing', 'idle', 'none'):
        return
    players = list(dict.fromkeys(p for p in players if p))
    now = datetime.now()
    new_users = []
    new_game = False
    with time_manager.session_lock:
        time_manager.shutdowns.observe(ps5_id, data)
        time_manager.expire_sessions()
        latest_device_status.update({
            'ps5_id': ps5_id, 'power': data['power'],
            'device_status': data['device_status'], 'activity': data['activity'],
            'players': players, 'title_id': data.get('title_id'),
            'title_name': data.get('title_name'), 'title_image': data.get('title_image'),
            'last_update': now.isoformat()})
        set_latest_device_status(latest_device_status)
        for player in players:
            if player not in discovered_users:
                time_manager.add_user_if_new(player)
                discovered_users.add(player)
                new_users.append(player)
        playing = (data['activity'] == 'playing' and data['power'] == 'AWAKE'
                   and data['device_status'] == 'online')
        for session_id, session in list(time_manager.active_sessions.items()):
            if session['ps5_id'] != ps5_id:
                continue
            if not playing:
                time_manager.end_session(session_id)
            elif session['user'] not in players:
                # Wait briefly for the next account poll, without billing the
                # waiting time or allowing this absent player to shut down others.
                session['missing'] = True
        if playing:
            for player in players:
                if not time_manager.account_health.can_track(player):
                    continue
                game = data.get('title_name') or 'Unknown Game'
                existing = next((key for key, s in time_manager.active_sessions.items()
                                 if s['user'] == player and s['ps5_id'] == ps5_id), None)
                if existing:
                    time_manager.confirm_session(existing, game)
                else:
                    time_manager.start_session(player, game, ps5_id)
                    new_game = True
            # Reconcile everyone before checking any limit: list order must
            # never let an exhausted player shut down a newly joined sibling.
            time_manager.limit_notifications.observe(ps5_id)
            for player in players:
                if not time_manager.player_is_confirmed(player, ps5_id):
                    continue
                if not time_manager.get_user_access(player):
                    apply_shutdown_policy_func(player, ps5_id, reason='access_disabled')
                elif time_manager.check_limit_exceeded(player):
                    apply_shutdown_policy_func(player, ps5_id, reason='limit_reached', immediate=True)
    for player in new_users:
        if publish_user_sensors_func:
            publish_user_sensors_func(player)
    if new_game and data.get('title_image'):
        # Network image requests must not stall processing of player updates.
        Thread(target=time_manager.cache_game_image,
               args=(data.get('title_name') or 'Unknown Game', data['title_image']), daemon=True).start()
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


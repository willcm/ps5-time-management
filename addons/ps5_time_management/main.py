#!/usr/bin/env python3
"""
PS5 Time Management Add-on for Home Assistant
Tracks playtime by user and game, implements parental controls and time limits
"""

import os
import json
import sqlite3
import time
import glob
from datetime import datetime, timedelta
from threading import Thread, Timer
import threading
import paho.mqtt.client as mqtt
from flask import Flask, jsonify, request, render_template, url_for
from flask_cors import CORS
import logging
from flask import send_from_directory
from urllib.request import urlopen, Request

# Import from config modules
from config.logging import setup_logging
from config.loader import load_config as _load_config_from_module
from config.mqtt_config import get_mqtt_config as _get_mqtt_config_from_module

# Import from shutdown module
from shutdown.manager import (
    apply_shutdown_policy,
    start_shutdown_warning,
    enforce_standby,
    set_dependencies as set_shutdown_dependencies
)

# Import from utils modules
from utils.timers import check_timers as _check_timers
from utils.data_cleanup import clear_all_user_data as _clear_all_user_data

# Import from mqtt modules
from mqtt.discovery import discover_users_from_ps5_mqtt as _discover_users_from_ps5_mqtt
from mqtt.handler import (
    handle_device_update as _handle_device_update,
    handle_state_change as _handle_state_change,
    handle_game_change as _handle_game_change,
    handle_user_change as _handle_user_change,
    handle_activity_change as _handle_activity_change,
    set_dependencies as set_handler_dependencies
)
from mqtt.sensors import (
    publish_user_sensors as _publish_user_sensors,
    update_all_sensor_states as _update_all_sensor_states,
    update_user_sensor_states as _update_user_sensor_states,
    set_dependencies as set_sensor_dependencies
)

# Import from routes modules
from routes.api import register_routes as register_api_routes
from routes.web import register_routes as register_web_routes
from routes.static import register_routes as register_static_routes

# Import from models module
from models.time_manager import PS5TimeManager, set_latest_device_status

# Create logger - will be reconfigured with proper level after config load
logger = setup_logging()
# Explicitly register date adapter to avoid Python 3.12 deprecation warnings
sqlite3.register_adapter(datetime.date, lambda d: d.isoformat())

# Initialize Flask app
app = Flask(__name__, template_folder='templates')
CORS(app)

# Configuration
config = {}
mqtt_client = None
discovered_users = set()  # Set of discovered usernames
# Latest device status snapshot from ps5-mqtt
latest_device_status = {
    'ps5_id': None,
    'power': 'UNKNOWN',
    'device_status': 'offline',
    'activity': 'none',
    'players': [],
    'title_id': None,
    'title_name': None,
    'title_image': None,
    'last_update': None,
}
mqtt_connected = False
debug_user_name = None
user_warning_until = {}  # user -> datetime when warning expires

# Shutdown functions are now imported from shutdown.manager module
published_sensors = set()  # Track which sensors we've published via MQTT Discovery
current_session = {
    'user': None,
    'game': None,
    'start_time': None,
    'ps5_id': None
}

# PS5TimeManager class has been moved to models/time_manager.py
# Initialize time manager
time_manager = None

def discover_users_from_ps5_mqtt():
    """Discover users from ps5-mqtt configuration and MQTT topics"""
    global discovered_users
    _discover_users_from_ps5_mqtt(discovered_users)


def publish_user_sensors(user):
    """Publish MQTT Discovery sensors for a user"""
    _publish_user_sensors(user)


def update_all_sensor_states():
    """Update MQTT sensor states for all discovered users"""
    _update_all_sensor_states()


def update_user_sensor_states(user):
    """Update MQTT sensor states for a specific user"""
    _update_user_sensor_states(user)

def on_connect(client, userdata, flags, reason_code, properties):
    """Callback when connected to MQTT broker"""
    global mqtt_connected
    mqtt_connected = reason_code == 0
    if not mqtt_connected:
        logger.error("MQTT connection rejected: %s", reason_code)
        return
    logger.info(f"MQTT on_connect callback: reason_code={reason_code}, flags={flags}")
    
    # Update shutdown manager with connected client
    set_shutdown_dependencies(time_manager, mqtt_client, True, config)
    
    # Update MQTT handler dependencies with connected client
    set_handler_dependencies(
        time_manager, mqtt_client, True, config, discovered_users, 
        latest_device_status, debug_user_name, 
        apply_shutdown_policy, start_shutdown_warning, 
        update_all_sensor_states, publish_user_sensors
    )
    
    # Update MQTT sensor dependencies with connected client
    set_sensor_dependencies(
        time_manager, mqtt_client, True, config, discovered_users, 
        published_sensors, user_warning_until
    )
    
    if reason_code == 0:
        logger.info("Connected to MQTT broker successfully")
        
        # Discover users from ps5-mqtt configuration
        discover_users_from_ps5_mqtt()
        
        # Subscribe to device updates; retained snapshots are ignored by on_message.
        topic_prefix = config.get('mqtt_topic_prefix', 'ps5-mqtt')
        subscribe_topic = f"{topic_prefix}/#"
        logger.info(f"Subscribing to MQTT topic: {subscribe_topic} (QoS 1)")
        client.subscribe(subscribe_topic, qos=1)
        discovery = config.get('_discovery_topic', config.get('mqtt', {}).get('discovery_topic', 'homeassistant'))
        client.subscribe(f'{discovery}/binary_sensor/+/+/config', qos=1)
        
        logger.info(f"Subscribed to MQTT topics with prefix: {topic_prefix}")
        # Publish discovery for all known users now that we're connected
        try:
            if discovered_users:
                for user in list(discovered_users):
                    publish_user_sensors(user)
            # Immediately publish current states so entities have retained values
            update_all_sensor_states()
            
            # Log sessions once fresh updates have had a chance to arrive.
            if time_manager:
                # Give fresh polls a moment to arrive, then log sessions
                def log_sessions_delayed():
                    time.sleep(2)  # Wait briefly for fresh messages
                    if time_manager:
                        time_manager.log_all_active_sessions()
                threading.Thread(target=log_sessions_delayed, daemon=True).start()
        except Exception as e:
            logger.warning(f"Failed to publish discovery on connect: {e}")
    else:
        logger.error(f"Failed to connect to MQTT broker with code {reason_code}")

def on_message(client, userdata, msg):
    """Route identity metadata, account health, and fresh console evidence separately."""
    try:
        if not time_manager:
            return
        text = msg.payload.decode('utf-8')
        discovery = config.get('_discovery_topic', config.get('mqtt', {}).get('discovery_topic', 'homeassistant'))
        if msg.topic.startswith(discovery + '/binary_sensor/') and msg.topic.endswith('/config'):
            with time_manager.session_lock:
                time_manager.account_health.discover(json.loads(text))
                time_manager.expire_sessions()
            return
        prefix = config.get('mqtt_topic_prefix', 'ps5-mqtt').rstrip('/') + '/'
        if not msg.topic.startswith(prefix):
            return
        if msg.topic.startswith(prefix + 'account/'):
            payload = text if msg.topic.endswith('/availability') else json.loads(text)
            with time_manager.session_lock:
                # Settle an expired interval before a late healthy poll can revive it.
                time_manager.expire_sessions()
                time_manager.account_health.receive(msg.topic, payload, msg.retain, getattr(msg, 'dup', False))
                time_manager.expire_sessions()
            return
        if msg.retain or getattr(msg, 'dup', False):
            return
        ps5_id = msg.topic[len(prefix):]
        if not ps5_id or '/' in ps5_id:
            return
        data = json.loads(text)
        handle_device_update(ps5_id, data)
    except (UnicodeDecodeError, json.JSONDecodeError):
        logger.warning('Invalid MQTT payload on topic %s', msg.topic)
    except Exception:
        logger.exception('Could not process MQTT topic %s', msg.topic)


def on_disconnect(client, userdata, disconnect_flags, reason_code, properties):
    """Freeze totals at saved confirmations as soon as the broker is lost."""
    global mqtt_connected
    mqtt_connected = False
    if time_manager:
        with time_manager.session_lock:
            time_manager.account_health.disconnect()
            time_manager.pause_tracking()
            try:
                time_manager.shutdowns.disconnect()
            except sqlite3.Error:
                logger.exception('Could not persist interrupted shutdown requests')
    set_shutdown_dependencies(time_manager, mqtt_client, False, config)
    set_handler_dependencies(time_manager, mqtt_client, False, config, discovered_users,
                            latest_device_status, debug_user_name, apply_shutdown_policy,
                            start_shutdown_warning, update_all_sensor_states, publish_user_sensors)
    set_sensor_dependencies(time_manager, mqtt_client, False, config, discovered_users,
                            published_sensors, user_warning_until)
    latest_device_status.update(last_update=None, players=[], activity='none', power='UNKNOWN')


def handle_device_update(ps5_id, data):
    """Handle complete device update from ps5-mqtt"""
    _handle_device_update(ps5_id, data)


def handle_state_change(ps5_id, data):
    """Handle PS5 state changes (on/off)"""
    _handle_state_change(ps5_id, data)


def handle_game_change(ps5_id, data):
    """Handle game changes"""
    _handle_game_change(ps5_id, data)


def handle_user_change(ps5_id, data):
    """Handle user changes"""
    _handle_user_change(ps5_id, data)


def handle_activity_change(ps5_id, data):
    """Handle activity changes (user presence, game activity)"""
    _handle_activity_change(ps5_id, data)

def check_timers():
    """Background thread to check timers and enforce limits"""
    _check_timers(time_manager, config, apply_shutdown_policy)

# Register all Flask routes
def register_all_routes():
    """Register all Flask routes from route modules"""
    # Register static file routes
    register_static_routes(app)
    
    # Register web page routes
    register_web_routes(app, time_manager, discovered_users)
    
    # Register API routes
    register_api_routes(app, time_manager, discovered_users, mqtt_connected, mqtt_client,
                       publish_user_sensors, update_user_sensor_states, 
                       latest_device_status, debug_user_name, config)

# Routes are registered via register_all_routes() which is called after time_manager is initialized

# All Flask routes have been moved to routes/ modules
# They are registered via register_all_routes() which is called after initialization

def clear_all_user_data():
    """Clear all historic data for all users"""
    return _clear_all_user_data(time_manager, discovered_users, update_all_sensor_states)

def load_config():
    """Load configuration from options.json"""
    global logger, debug_user_name
    
    config_dict = _load_config_from_module()
    
    # Setup logging based on config
    log_level = config_dict.get('log_level', 'INFO')
    logger = setup_logging(log_level)
    logger.info(f"Configuration loaded")
    # Set per-user debug if provided
    debug_user_name = config_dict.get('debug_user')
    
    # Ensure always-enabled options default to True
    config_dict.setdefault('enable_parental_controls', True)
    config_dict.setdefault('graceful_shutdown_enabled', True)
    config_dict.setdefault('graceful_shutdown_warnings', True)
    
    return config_dict

def get_mqtt_config():
    """Get MQTT configuration from Home Assistant or manual config"""
    return _get_mqtt_config_from_module(config)

def main():
    """Main entry point"""
    global config, time_manager, mqtt_client
    
    # Load configuration
    config = load_config()
    logger.info("Configuration loaded")
    
    # Initialize time manager
    db_path = config.get('database_path', '/data/ps5_time_management.db')
    time_manager = PS5TimeManager(db_path, config)
    time_manager.limit_notifications.start()
    time_manager.announcements.start()
    
    # Register all Flask routes now that time_manager is initialized
    register_all_routes()
    
    # Load any previously persisted users (defers publishing until MQTT is connected)
    try:
        persisted_users = time_manager.load_users()
        if persisted_users:
            for user in persisted_users:
                if user not in discovered_users:
                    discovered_users.add(user)
            logger.info(f"Loaded persisted users from DB: {persisted_users}")
        else:
            logger.info("No persisted users found in DB yet")
    except Exception as e:
        logger.warning(f"Failed to initialize users from DB: {e}")
    
    # Get MQTT configuration (automatic or manual)
    mqtt_config = get_mqtt_config()
    config['_discovery_topic'] = mqtt_config.get('discovery_topic', 'homeassistant')
    
    logger.info(f"MQTT Configuration: {mqtt_config['host']}:{mqtt_config['port']}")
    
    # Initialize shutdown manager dependencies
    set_shutdown_dependencies(time_manager, None, False, config)  # Will update mqtt_client and mqtt_connected after connection
    
    # Initialize MQTT handler dependencies (will update mqtt_client after connection)
    set_handler_dependencies(
        time_manager, None, False, config, discovered_users, 
        latest_device_status, debug_user_name, 
        apply_shutdown_policy, start_shutdown_warning, 
        update_all_sensor_states, publish_user_sensors
    )
    
    # Initialize MQTT sensor dependencies (will update mqtt_client after connection)
    set_sensor_dependencies(
        time_manager, None, False, config, discovered_users, 
        published_sensors, user_warning_until
    )
    
    # Set up MQTT client
    mqtt_client = mqtt.Client(client_id="ps5_time_management", callback_api_version=mqtt.CallbackAPIVersion.VERSION2)
    mqtt_client.on_connect = on_connect
    mqtt_client.on_message = on_message
    mqtt_client.on_disconnect = on_disconnect
    
    if mqtt_config['user']:
        mqtt_client.username_pw_set(mqtt_config['user'], mqtt_config['password'])
        logger.debug(f"MQTT authentication enabled for user: {mqtt_config['user']}")
    
    # Connect to MQTT broker
    try:
        mqtt_client.connect(mqtt_config['host'], mqtt_config['port'], 60)
        mqtt_client.loop_start()
        logger.info(f"Connected to MQTT broker at {mqtt_config['host']}:{mqtt_config['port']}")
    except Exception as e:
        logger.error(f"Failed to connect to MQTT broker: {e}")
        logger.error("Make sure MQTT broker is running and accessible")
    
    # Start timer checking thread
    timer_thread = Thread(target=check_timers, daemon=True)
    timer_thread.start()
    
    # Start periodic sensor updates
    def periodic_sensor_update():
        """Update sensor states every 30 seconds"""
        while True:
            try:
                time.sleep(30)
                if discovered_users and mqtt_client:
                    update_all_sensor_states()
            except Exception as e:
                logger.error(f"Error in periodic sensor update: {e}")
    
    # Start sensor update thread
    sensor_thread = Thread(target=periodic_sensor_update, daemon=True)
    sensor_thread.start()
    logger.info("Started periodic sensor update thread")
    
    # Start Flask app
    port = int(os.environ.get('PORT', 8080))
    logger.info(f"Starting Flask app on port {port}")
    app.run(host='0.0.0.0', port=port, threaded=True)

if __name__ == '__main__':
    main()


#!/usr/bin/env bashio

bashio::log.info "Starting PS5 Time Management add-on..."

# Use explicit broker settings without depending on Supervisor service discovery.
if ! bashio::config.is_empty 'mqtt'; then
    export MQTT_HOST="$(bashio::config 'mqtt.host')"
    export MQTT_PORT="$(bashio::config 'mqtt.port')"
    export MQTT_USERNAME="$(bashio::config 'mqtt.user')"
    export MQTT_PASSWORD="$(bashio::config 'mqtt.pass')"
    bashio::log.info "Using configured MQTT broker"
else
    export MQTT_HOST="$(bashio::services 'mqtt' 'host')"
    export MQTT_PORT="$(bashio::services 'mqtt' 'port')"
    export MQTT_USERNAME="$(bashio::services 'mqtt' 'username')"
    export MQTT_PASSWORD="$(bashio::services 'mqtt' 'password')"
    bashio::log.info "Using Home Assistant MQTT service"
fi

export DISCOVERY_TOPIC="homeassistant"
exec python3 main.py

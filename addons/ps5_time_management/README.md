# PS5 Time Management

Track and manage PS5 playtime with user authentication, time limits, and parental controls.

## Support This Project

If you find this add-on useful, please consider supporting its development!

Like many parents, my coding time happens in the early morning hours before the kids wake up - and let's be honest, that 5 AM coffee is essential for making this code actually work! 😴☕

[![Buy Me A Coffee](https://img.shields.io/badge/Buy%20Me%20A%20Coffee-FFDD00?style=for-the-badge&logo=buy-me-a-coffee&logoColor=black)](https://buymeacoffee.com/willcm)

Your support helps keep the coffee flowing and the code improving!

## Features

- **Automatic User Discovery**: Automatically detects users from your existing PS5-MQTT setup
- **Comprehensive Time Tracking**: Daily, weekly, monthly, and yearly statistics with rolling time periods
- **Per-Day Limits**: Set different time limits for each day of the week (Monday-Sunday)
- **Game-Specific Analytics**: Track time spent on individual games
- **PIN-Protected Admin Area**: Secure admin interface for managing limits and settings
- **Auto-Shutdown**: Automatically turn off the PS5 when time limits are reached
- **Configurable Warnings**: Customizable warnings before shutdown
- **Real-time Monitoring**: Live playtime tracking via MQTT
- **Auto-Created Sensors**: Sensors automatically created via MQTT Discovery - no manual configuration needed

## Requirements

- Home Assistant 2023.1.0 or newer
- PS5-MQTT 1.9.0 or later installed and configured (1.9.5 recommended for standby fixes)
- MQTT broker (Mosquitto recommended)

## Installation

1. Add this repository to Home Assistant
2. Install the PS5 Time Management add-on
3. Start the add-on
4. Configure your settings (admin PIN, MQTT topic prefix, etc.)

## Configuration

The add-on automatically discovers users from your PS5-MQTT configuration and connects to your MQTT broker. No manual user setup required!

### Key Settings

- **Admin PIN**: 4-digit PIN for accessing the admin area (default: 0000)
- **MQTT Topic Prefix**: Topic prefix for ps5-mqtt (default: ps5-mqtt)
- **Log Level**: Configure debug output (DEBUG, INFO, WARNING, ERROR)

### Managing Settings

Most settings (default daily limit, shutdown warning time, auto-shutdown) are managed via the Admin UI on the web interface, not in the configuration file.

## Shared play and notifications (1.0.7)

The PS5 stays on while at least one active player on that console has time left
and access is allowed. An offline sibling's unused balance does not count. All
automatic shutdown paths recheck this policy; a manual standby request overrides
it. A new session has a 30-second discovery window, and short missing-player polls
retain protection for up to 30 seconds without billing unconfirmed time.

In **Admin → Global Settings → Time-limit notification device**, choose a Home
Assistant companion-app device or **Off**, save, then use **Send Test Notification**.
The alert names the player who ran out and the other active players' remaining
time, even with automatic standby disabled. Delivery is separate from accounting,
with three bounded attempts and a stable mobile notification tag. Alerts are
deduplicated for each child, console, date and allowance; increasing an allowance
permits another expiry alert. Status means Home Assistant accepted the send, not
that the phone displayed it. Turning notifications off cancels queued delivery.
The add-on requires `homeassistant_api: true`; no long-lived user token is needed.

Manage time limits and notifications in this app only. When a player's time
expires while someone else can continue, the parent receives a notification and
the expired player needs to stop playing. The app cannot log out individual
players. No separate PlayStation playtime setup is required.

## Support

For issues, feature requests, or questions:
- GitHub Issues: [willcm/ps5-time-management](https://github.com/willcm/ps5-time-management)

## License

MIT License - feel free to modify and distribute

## Credits

Built as a companion to [ps5-mqtt](https://github.com/FunkeyFlo/ps5-mqtt) by FunkeyFlo


### Player attribution and interrupted updates

Version 1.0.4 counts confirmed intervals for each player, rather than running a
clock indefinitely from the last message. Fresh sightings less than 30 seconds
apart establish continuity; this accommodates PS5-MQTT's alternating account polls.
A missing player's counter freezes. If they do not reappear within that window,
the session ends at their last confirmed sighting, without charging the wait.
A longer gap starts a new interval, even for the same player.

Confirmed timestamps are saved to SQLite. Restart recovery settles each old
session once at its saved timestamp, then waits for fresh MQTT data. Retained
broker snapshots and duplicate deliveries do not start tracking. MQTT disconnects
pause tracking immediately; a five-second watchdog handles silent update loss.
This deliberately excludes unverified downtime, even if someone kept playing.

The player names still come from PS5-MQTT/PSN. The tracker cannot determine who
holds a controller or correct an incorrectly labelled account upstream. Brief
sampling gaps are an estimate of continuous play, not controller-level telemetry.

The upgrade preserves completed historical totals and Admin settings. Older open
sessions have no durable confirmation timestamp: capture fresh player checkpoints
before a planned upgrade; otherwise they are closed without inventing downtime.
Already misattributed historical statistics are not automatically rewritten.

### Account health and standby outcomes (1.0.5)

Each player needs their own PSN account entry in PS5-MQTT with a unique account
label. The tracker learns the label/account ID from Home Assistant MQTT discovery;
use the same MQTT discovery prefix in both add-ons. It stores no Sony tokens.
PS5-MQTT's per-account state and availability must both be fresh (under 30 seconds),
and PSN must report that account online, before player sightings can accrue time
or trigger automatic shutdown. Keep active account polling below 30 seconds
(the upstream default is five seconds). Unknown or ambiguous account links pause
tracking rather than guessing which player an error belongs to.

A 401, connection problem or lost account polling pauses only the affected player.
Recovery needs fresh account polls and a new player sighting, and does not bill
the gap. The UI explains which accounts are unavailable or waiting for updates.
Idle account polling is slower, so waiting while the console sleeps does not by
itself mean a token has expired. Reauthentication remains in PS5-MQTT.

The UI shows **requested**, **confirmed** or **failed/unconfirmed** for standby,
plus recent history. Confirmed means a new, non-retained console message reports
online + STANDBY + no activity after the request; publication alone is not enough.
The tracker cannot independently verify the physical console or identify which
command caused a state change. No feedback within 150 seconds, a failed publish,
restart or disconnect leaves a failed/unconfirmed audit record. Old records remain
unknown. A command already sent to PS5-MQTT cannot be recalled.

Only one request per console can be pending. Automatic retries wait 60 seconds
after an outcome and recheck current player health, access and allowance. Manual
standby remains available even with a broken account link because console power
control is separate from PSN presence. Rest mode affects the whole console.

`POST /api/standby` returns HTTP 202 and `status: requested`, including a request
ID, while awaiting confirmation. Publication/storage failures return HTTP 502/503
with `success: false`. Read `/api/status` for the latest outcome and account health,
or `/api/shutdown_events` for the most recent 50 audit records.

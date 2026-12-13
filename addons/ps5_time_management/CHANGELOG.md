# 1.0.4

- Charge only intervals bounded by fresh sightings of the same player, less than
  30 seconds apart. Brief PS5-MQTT player-list omissions can reconnect a session;
  a departed player is never charged the final waiting period.
- Persist each confirmed timestamp. After a crash/restart, settle interrupted
  sessions at that checkpoint exactly once and start again only on fresh data.
  Never attribute tracker downtime to an old player.
- Ignore retained/duplicate broker messages, freeze immediately on disconnect,
  and expire silent sessions independently every five seconds. Stale or absent
  players cannot issue automatic shutdown requests.
- Preserve fractional minutes when sessions finish, split intervals at midnight,
  keep game changes separate, and serialize accounting updates with stats reads.
- Keep image downloads off the MQTT callback and coalesce automatic standby
  retries to at most one request per console every 30 seconds.
- Show when tracking is waiting for fresh updates.

Completed historical totals and Admin settings are preserved. Legacy interrupted
sessions without a saved confirmation are not extended to startup time. Before
upgrading a running older tracker, capture a fresh checkpoint for its current
players; unverified historical time cannot be reconstructed safely.

Tests include anonymized live multiplayer MQTT replay, all ten pairs among five
accounts, restarts, retained messages, disconnects, silent updates, departures,
rounding, midnight, database failures and concurrent statistics reads.

# 1.0.3

- Start tracking each player who joins an already-running game. Tolerate brief
  missing-player updates during PSN polling, and stop departed players after
  30 seconds without confirmation. Idle and standby stop sessions immediately.
- Use the same effective daily limit for statistics, MQTT sensors and enforcement:
  today's per-day allowance, then the user's daily allowance, then the Admin default.
- Keep recording playtime when automatic shutdown is disabled or a warning is pending.
- Warn before the limit, schedule standby for the remaining allowance, and prevent
  duplicate warning timers. Check current settings and player activity before an
  outstanding warning can issue standby. Zero-minute days enforce immediately.
- Ignore non-device MQTT topics before parsing JSON, and reduce routine message logging.
- Supply an explicit Home Assistant base image for local builds.
- Use configured MQTT broker settings without an unconditional service-discovery
  call, and omit credentials from startup logging.

Existing allowances and statistics are preserved. Previously unrecorded playtime
cannot be reconstructed by this update. Limit checks run every minute; warning timers
also check policy when their deadline arrives.

Regression tests: `python -m unittest discover -s tests -v` from the repository root
with the add-on requirements installed. Tests use a fake clock, temporary SQLite
databases and a simulated MQTT client; they do not send console commands.

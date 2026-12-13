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

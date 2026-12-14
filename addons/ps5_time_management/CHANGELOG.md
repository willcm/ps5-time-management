# 1.0.9

- Add a configurable announcement volume in Admin, including device-default
  mode and validation. Sonos and other integrations supporting a separate
  announcement volume use it without changing normal TV or music volume.
- Preserve device discovery, warning timing, independent phone alerts and
  existing allowances. Both automatic speech and the test use the saved volume.

# 1.0.8

- Add an Admin spoken-warning device and speech-service selector, discovered
  from Home Assistant capabilities rather than fixed names or speaker brands.
  Include Off, refresh, unavailable-device feedback, and a PIN-gated spoken test.
- Announce the configured warning threshold and allowance expiry, including
  other active players' remaining time. Works independently of mobile alerts
  and automatic standby. Use Home Assistant's announcement overlay feature.
- Persist and deduplicate spoken events across restarts, discard stale warnings,
  serialize delivery, and keep speech/network failures outside tracking locks.
  Report acceptance separately from audibility; do not automatically repeat an
  ambiguous failed delivery. Preserve existing settings, tracking and statistics.
- Use the shared clock consistently when selecting weekday limits so the
  existing time-controlled tests do not depend on the machine's real weekday.

# 1.0.7

- Remove the separate Sony child-account setup recommendation and Admin section.
  Manage limits and notifications in this app only. Shared-play protection and
  the selected mobile notification device continue to work as before. The UI
  explains that expired players need to stop themselves; there is no individual
  logout action.

# 1.0.6

- Keep the console awake while any recent, healthy active player on that console
  has access and remaining time. Apply this check to every automatic standby path,
  including warning callbacks. Manual standby remains an explicit override.
- Reconcile all players before enforcing any limit. Allow 30 seconds to discover
  players at session start, and tolerate alternating player polls within the same
  existing presence window. Offline users' balances do not keep a console awake.
- Add a PIN-gated Admin mobile-notification device selector, Off option, test
  button and delivery status. An expiry alert includes other active players'
  remaining time. Delivery runs outside MQTT processing, persists across restarts,
  deduplicates each daily allowance and retries failures at most three times.
- Use the Supervisor Core API permission for notifications; no user token is
  stored in settings. Device selection and test sending require an Admin login.
- Include Sony child-account setup guidance. This app does not log out individual
  users or sync Sony's settings; native PlayStation controls must be configured
  separately. Fortnite split-screen may end when either player leaves.

# 1.0.5

- Record standby as requested, confirmed by fresh PS5-MQTT console feedback, or
  failed/unconfirmed. MQTT publication alone no longer counts as success. Manual
  requests return HTTP 202 while pending, and an error if publication fails.
- Show the latest outcome, recent request history and each account's health in
  the web interface. Older audit records retain an unknown outcome.
- Allow one pending request per console. Wait up to 150 seconds for confirmation
  to accommodate PS5-MQTT's Remote Play retries. Automatic retries wait a further
  60 seconds and require a currently confirmed, healthy player still over their
  limit or denied access. Restart/disconnect marks pending requests unconfirmed;
  it never replays them as successful commands.
- Discover PSN account identities from MQTT discovery and require fresh account
  state and availability alongside fresh player sightings. An unavailable,
  offline, ambiguous, unknown or stale account cannot accrue time or trigger
  automatic shutdown. Recovery starts a new interval without charging the gap.
- Retained discovery can identify accounts; retained/duplicate successes cannot
  enable tracking or confirm standby. Account health must be refreshed after a
  restart or broker disconnect. Settings and completed statistics are preserved.

Requires PS5-MQTT 1.9.0 or later with per-account presence topics; 1.9.5 includes
additional standby reliability fixes. This does not renew Sony credentials or
repair an upstream Remote Play pairing. Confirmation is based on reported console
state; physical shutdown tests still require a console and player participation.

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

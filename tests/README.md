# Offline verification

Run from the repository root with the add-on Python requirements installed:

```sh
python -m unittest discover -s tests -v
node --test tests/frontend_admin.mjs tests/frontend_status.mjs
```

The Python tests use temporary SQLite databases, a controlled clock and a mocked
MQTT client. They never contact Home Assistant, Sony or a PS5. The frontend tests
execute the shipped JavaScript against simulated API responses and DOM elements;
they verify behavior, not a browser screenshot or CSS layout.

Version 1.0.5 verification: 72 Python tests and 8 frontend tests passed. The parent
workspace's six existing deployment/migration tests also passed. The new coverage
includes all five example players, both Eddie and Thomas, unknown/stale/failed PSN
accounts, cached activity, broker loss, restart, storage and publication failures,
pending request deduplication, timeout, retry delay and legacy audit migration.
Manual requests and automatic limits both remain requested until fresh simulated
console feedback reports standby.

## Deferred physical verification

These checks intentionally remain outstanding until the players are available
and console interruptions are agreed. No physical standby test was performed for
this change, and offline tests cannot prove Remote Play pairing works.

For Eddie and then Thomas, separately:

1. Confirm the account-health display is connected and their active session is
   accruing time. Record the versions, console ID and test start time.
2. Use PS5-MQTT's own standby control. Check the physical console enters rest mode
   and capture fresh console state and PS5-MQTT logs. A failure here identifies a
   console-control problem outside Time Management.
3. Resume play. Use Time Management's manual rest-mode button. Verify requested
   appears first and confirmed follows fresh standby feedback. Check its audit row.
4. With an agreed temporary allowance, let that player's limit expire. Verify one
   pending request, physical rest mode, the correct audit user and settled time.
   Restore the original allowance afterwards.

The shared-play policy must also be physically checked with both players
present, including one player still having an allowance. Do not close issue #2
solely on the basis of these offline tests.

## Shared play and notification coverage (1.0.6–1.0.7)

The combined implementation passed 94 Python tests, 13 frontend tests and the
parent workspace's six migration tests. After the 1.0.7 documentation/UI-only
change, the five Admin frontend tests passed again. The live Admin page was
verified without sending a console power command.

`test_shared_play.py` covers the Eddie 0 / Thomas 27 incident, both player orders,
startup and alternating polls, departure, single-player/all-expired enforcement,
warning callbacks, access blocks, console separation, manual override, continued
accounting, notification opt-out, durable deduplication, extra allowances, bounded
delivery failures, device validation, Admin PIN checks and test delivery errors.

`node --test tests/frontend_admin.mjs tests/frontend_status.mjs` checks saved
device selection, zero settings, failed discovery, Off, test acceptance/errors,
and the existing console/account status UI. No test sends real console commands.

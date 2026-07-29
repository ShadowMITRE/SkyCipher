# SkyCipher Upgrade Punch List

The punch list is executed sequentially. Work stops after each completed item
until the user explicitly approves the next item.

| Item | Priority fix | Status | Approval gate |
| --- | --- | --- | --- |
| 1 | Preserve radiotap metadata and verify real RSSI | Complete; Pi bench validation required | Implemented 2026-07-14 |
| 2 | Separate management and capture Wi-Fi interfaces | Complete; Pi bench validation required | Implemented 2026-07-14 |
| 3 | Add controlled channel hopping | Complete; Pi bench validation required | Implemented 2026-07-14 |
| 4 | Build one reproducible GPS/telemetry pipeline | Complete; Pi/GPS bench validation required | Implemented 2026-07-14 |
| 5 | Implement and test the wireless/GPS merge process | Complete; Pi flight validation required | Implemented 2026-07-14 |
| 6 | Implement live RSSI-based wireless-node localization | Complete; calibrated Pi flight validation required | Implemented 2026-07-14 |
| 7 | Add complete per-flight diagnostics | Complete; Pi failure-injection validation required | Implemented 2026-07-25 |

## Item 1 completion record

- Added a required radiotap link-type check before capture.
- Added a short preflight capture that must contain
  `radiotap.dbm_antsignal` values.
- Changed flight output from `.pcap` to `.pcapng` so receiver metadata is
  preserved.
- Added a post-capture RSSI validation. A capture without RSSI is treated as a
  failed flight and does not create the completion lock.
- Added managed-mode restoration when the RSSI preflight or capture fails.
- Normalized the executable to Unix LF line endings for Raspberry Pi Bash.
- Added environment settings for capture interface, duration, and link type.
- Documented operation and troubleshooting in `USER_MANUAL.md`.

## Item 2 completion record

- Changed the default management interface to `wlan0` and the default capture
  interface to the dedicated ALFA adapter at `wlan1`.
- Added an explicit check that management and capture interfaces are different
  and both exist before the script changes radio state.
- Removed global termination of NetworkManager, `wpa_supplicant`, and `dhcpcd`.
- Added capture-device-only NetworkManager release and restoration when
  `nmcli` reports that NetworkManager owns the ALFA interface.
- Added monitor-mode verification and failure recovery for the capture adapter.
- Added a post-capture check confirming the management interface still exists.
- Documented configuration, bench validation, and troubleshooting in
  `USER_MANUAL.md`.

## Item 3 completion record

- Added a configurable frequency plan covering common non-DFS 2.4 and 5 GHz
  channels by default.
- Added a configurable dwell interval and positive-number validation.
- Added PHY discovery and validation of every requested frequency against the
  adapter's currently enabled frequencies.
- Added a preflight tune test for every requested frequency.
- Reset the adapter to the plan's first frequency before the RSSI preflight.
- Added a supervised background channel hopper that aborts the flight if it
  exits early.
- Added a per-flight CSV channel log with UTC timestamps and frequencies.
- Added signal cleanup so interruption stops the hopper before returning the
  capture adapter to managed mode.
- Documented default plans, overrides, validation, and troubleshooting in
  `USER_MANUAL.md`.

## Item 4 completion record

- Added `gps_logger.py`, a standard-library GPSD recorder and validator with no
  third-party Python dependencies.
- Added the versioned `skycipher.telemetry.v1` NDJSON envelope while preserving
  each original GPSD JSON object.
- Added configurable mode-2 or mode-3 fix requirements; mode 3 also requires
  an altitude field.
- Added GPS ready and live status JSON files, connection failure handling, fix
  acquisition timeout, stale-fix detection, buffered socket handling, periodic
  data synchronization, and clean signal shutdown.
- Integrated GPS startup, readiness, supervision, shutdown, and final
  validation into the flight script.
- Assigned PCAPNG, channel log, telemetry, and GPS status artifacts the same
  flight identifier.
- Added five automated tests, including an end-to-end fake-GPSD socket test.
- Documented GPSD setup, configuration, artifacts, validation, and
  troubleshooting in `USER_MANUAL.md`.

## Item 5 completion record

- Added `merge_flight.py`, a standard-library post-flight merger with explicit
  `merge` and `validate` commands.
- Limited wireless observations to beacon and probe-response management frames
  and preserved BSSID, transmitter, SSID, frequency, and RSSI fields.
- Matched packets to telemetry on the Raspberry Pi receipt clock using bounded
  nearest-fix or linear interpolation; observations outside the bound remain
  visible but are marked unusable.
- Compared packet radiotap frequency with the channel-hop history and retained
  tune-boundary mismatches as reviewable warnings.
- Added versioned deterministic CSV and GeoJSON outputs, atomic creation,
  overwrite refusal, consistent-count checks, coordinate validation, quality
  flags, and a configurable minimum usable rate.
- Integrated merge validation into `skyscrape.sh` before the completion lock is
  created.
- Added five merger tests. Together with Item 4, the suite now contains ten
  passing tests.
- Documented output interpretation, manual operation, validation,
  troubleshooting, privacy, and localization limitations in `USER_MANUAL.md`.

## Item 6 completion record

- Added `live_localizer.py`, a standard-library live fusion, estimation, state,
  and HTTP service.
- Grouped observations by BSSID so hidden networks can be tracked independently
  of SSID disclosure.
- Added five-meter spatial-cell aggregation with per-cell median RSSI and GPS
  error weighting.
- Added a robust log-distance grid estimator that jointly fits node position,
  reference power, and path-loss exponent.
- Added minimum cell-count and minor-axis geometry checks so a straight flight
  line is not presented as a resolved two-dimensional position.
- Added modeled confidence radii and explicit `collecting`, `geometry_weak`,
  `converging`, and `estimate_ready` states.
- Added a self-contained offline dashboard with receiver track, nodes,
  confidence circles, live metrics, filtering, and an unauthenticated local
  JSON API intended for the protected management network.
- Added an independent live TShark decoder so the authoritative PCAP writer
  remains isolated, plus supervised startup, runtime, and shutdown in
  `skyscrape.sh`.
- Added versioned live-frame, fused-observation, and final-state artifacts.
- Added nine tests for parsing, per-BSSID rate limiting, hidden networks,
  synthetic known-node estimation, bounded estimator load, weak geometry, GPS
  fusion, offline dashboard dependencies, and end-to-end file tailing/API/clean
  shutdown. The subsequent optimization pass expanded the suite to 25 passing
  tests with stricter coordinate/timestamp validation, atomic output-gate
  coverage, out-of-order frame handling, and utility coverage.

## Item 7 completion record

- Assigned the flight identifier before dependency, configuration, interface,
  and radio preflight so unsuccessful attempts remain independently traceable.
- Added a per-flight console log containing the complete stdout/stderr stream
  while preserving the cumulative legacy log.
- Added a durable NDJSON event stream with timestamped stage transitions,
  passes, warnings, and failures.
- Added a versioned final diagnostic JSON report containing the result, failed
  stage, primary error, exit code, exact configuration, initial/final
  host/software/network/service/thermal snapshots, cleanup outcomes, and
  artifact inventory.
- Added SHA-256 hashes for immutable flight evidence and a validation command
  that can optionally recheck every recorded hash.
- Prevented creation of the completion lock unless diagnostic finalization
  succeeds; interruption and ordinary failure paths finalize after cleanup.
- Added three diagnostic tests, including a Linux integration test proving that
  an early missing-TShark failure still produces a final diagnostic bundle.

## Current gate

All seven approved software punch-list items are implemented. Raspberry Pi
bench, failure-injection, calibration, and flight validation remain required
before operational use.

# SkyCipher Field Test Outline

## Objective

Verify that the complete Raspberry Pi, GPS, Wi-Fi, live-dashboard, and
post-flight merge workflow behaves safely and produces complete, internally
consistent evidence under realistic conditions.

## 1. Test controls

- Obtain written authorization for the location, flight, frequencies, and
  passive wireless collection.
- Record hardware models, serial numbers, OS/kernel, regulatory domain,
  TShark version, Python version, configuration variables, operator, weather,
  and UTC start time.
- Use at least two stationary test access points at surveyed coordinates. Use
  one visible SSID and one hidden SSID, with known channels and fixed power.
- Define abort roles and a safe landing response before powering the aircraft.

Pass condition: authorization and configuration records are complete, test
nodes are independently surveyed, and the crew agrees on abort criteria.

## 2. Static and bench validation

1. Run the 28 automated tests, Python compilation, and `bash -n skyscrape.sh`.
2. Verify `wlan0` carries management traffic and `wlan1` is the capture adapter.
3. Confirm every configured frequency is enabled under the current regulatory
   domain and that each tune command succeeds.
4. Verify GPSD produces continuous mode-3 TPV messages with latitude,
   longitude, altitude, and realistic error estimates.
5. Run a 60-second stationary capture with the props removed.
6. Open `/healthz` and `/api/state` from a separate management-network device.
7. Confirm management connectivity remains stable while `wlan1` enters monitor
   mode and hops channels.

Pass condition: no process exits early; RSSI values vary; GPS never exceeds the
stale threshold; all channel hops are logged; the dashboard remains reachable;
and CSV/GeoJSON validation meets the configured usable rate.

## 3. Ground localization calibration

1. Place one known access point in an open area and record its surveyed
   coordinate and antenna height.
2. Carry the receiver through a slow crosshatch or perimeter path at the planned
   flight altitude/orientation while the aircraft remains grounded.
3. Repeat three runs with identical settings, then one focused-channel run.
4. For each run, record final estimate error, modeled confidence radius,
   residual RMS, path-loss exponent, spatial-cell count, and geometry span.

Pass condition: every run transitions beyond `collecting`; straight-line data
is labeled `geometry_weak`; estimates are repeatable; and actual error is
documented relative to the modeled radius. Do not tune the confidence target to
hide misses.

## 4. Controlled flight test

1. Start with a low, slow, short flight in an open area.
2. Fly a crosshatch that passes on multiple sides of both test nodes.
3. Continuously monitor management connectivity, GPS age/mode, live-service
   status, node count, observation count, and channel-hopper health.
4. Repeat with the same route and settings to measure run-to-run variation.

Immediate abort criteria:

- management link loss or unexpected interface changes;
- loss of mode-3 GPS beyond the stale threshold;
- early exit of TShark, GPS logger, channel hopper, or live localizer;
- repeated tune failures, constant/missing RSSI, unsafe aircraft behavior, or
  any authorization/safety boundary concern.

## 5. Post-flight evidence checks

- Preserve the raw PCAPNG, telemetry NDJSON, channel CSV, logs, live history,
  final state, diagnostics, merged CSV, and GeoJSON as one immutable flight set.
- Confirm the per-flight diagnostic report is final, identifies the correct
  outcome/stage, and inventories every artifact that survived the attempt.
- Run `gps_logger.py validate` and `merge_flight.py validate` independently.
- Confirm artifact flight IDs agree, timestamps are ordered, CSV and GeoJSON
  counts match, coordinates are in range, and no temporary files remain.
- Review unusable records and every quality flag; quantify telemetry coverage,
  RSSI coverage, channel mismatches, and usable rate.
- Compare estimated coordinates with surveyed test-node coordinates using
  horizontal distance, not visual map inspection alone.

Pass condition: validators pass, the completion lock exists only after success,
no raw evidence was overwritten, and observed accuracy/coverage meets the
predeclared acceptance threshold.

## 6. Acceptance record

For every run, retain a table containing: flight ID, configuration hash or
snapshot, route, duration, total/usable observations, GPS gap, service failures,
per-node actual error, modeled radius, pass/fail decision, anomalies, and the
operator who reviewed the evidence. Promote the system to operational use only
after repeated passes under representative conditions.

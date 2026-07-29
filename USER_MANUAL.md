# SkyCipher User Manual

## Purpose

SkyCipher is a passive aerial wireless survey recorder. It captures wireless
observations together with receiver metadata needed for later geographic and
signal-strength analysis. Operate it only where the flight and wireless survey
are authorized.

This manual is updated after every approved upgrade punch-list item.

## Upgrade status

- Item 1 complete: radiotap and real-RSSI capture validation.
- Item 2 complete: separate management and capture interfaces.
- Item 3 complete: controlled and logged frequency hopping.
- Item 4 complete: reproducible GPSD telemetry pipeline.
- Item 5 complete: tested wireless/GPS merger with CSV and GeoJSON output.
- Item 6 complete: live per-BSSID node localization with confidence reporting.

## Item 1: RSSI-preserving capture

### What changed

`skyscrape.sh` now requires the capture interface to expose the
`IEEE802_11_RADIO` link type. This link type carries radiotap receiver metadata,
including `radiotap.dbm_antsignal` when the adapter and driver support it.

Before starting a flight capture, the script records a short sample and checks
for a numeric RSSI value. It stops with an error if radiotap is unavailable or
if no sampled packet contains RSSI. After the flight, it checks the completed
file again and reports the number of RSSI-bearing packets. Failure paths return
the selected interface to managed mode before exiting.

Flight files now use the `.pcapng` extension.
The script is stored with Unix LF line endings so its Bash shebang works after
deployment to the Raspberry Pi.

### Current configuration

The following environment variables are supported:

| Variable | Default | Purpose |
| --- | --- | --- |
| `SKYCIPHER_LOCK_FILE` | `/home/pi/.skynetscrape_done` | One-shot completion lock path |
| `SKYCIPHER_CAPTURE_DIR` | `/home/pi/skynet_logs` | Flight artifact and log directory |
| `SKYCIPHER_BOOT_DELAY_SECONDS` | `30` | Startup settling delay; use `0` for an interactive run after boot |
| `SKYCIPHER_MANAGEMENT_INTERFACE` | `wlan0` | Interface reserved for SSH, status, and file access |
| `SKYCIPHER_CAPTURE_INTERFACE` | `wlan1` | Dedicated ALFA interface placed in monitor mode |
| `SKYCIPHER_CAPTURE_DURATION` | `20m` | Maximum flight capture duration |
| `SKYCIPHER_CAPTURE_LINKTYPE` | `IEEE802_11_RADIO` | Required TShark capture link type |
| `SKYCIPHER_HOP_FREQUENCIES` | `2412,2437,2462,5180,5200,5220,5240` | Comma-separated frequencies in MHz |
| `SKYCIPHER_HOP_DWELL_SECONDS` | `0.5` | Time spent on each frequency |
| `SKYCIPHER_PYTHON_BIN` | `python3` | Python interpreter used by the GPS logger |
| `SKYCIPHER_TSHARK_BIN` | `tshark` | TShark executable used for capture, inspection, and merge extraction |
| `SKYCIPHER_MERGE_SCRIPT` | Project `merge_flight.py` | Wireless/GPS merger path |
| `SKYCIPHER_DIAGNOSTICS_SCRIPT` | Project `flight_diagnostics.py` | Structured diagnostic recorder and validator path |
| `SKYCIPHER_GPSD_HOST` | `127.0.0.1` | GPSD server address |
| `SKYCIPHER_GPSD_PORT` | `2947` | GPSD server port |
| `SKYCIPHER_GPS_MIN_MODE` | `3` | Minimum fix: `2` for 2D or `3` for altitude-bearing 3D |
| `SKYCIPHER_GPS_FIX_TIMEOUT_SECONDS` | `60` | Maximum preflight wait for a valid fix |
| `SKYCIPHER_GPS_STALE_TIMEOUT_SECONDS` | `10` | Maximum allowed interval without a valid fix |
| `SKYCIPHER_GPS_STATUS_INTERVAL_SECONDS` | `1` | Minimum interval between durable in-progress GPS status rewrites |
| `SKYCIPHER_MERGE_MAX_TIME_DELTA_SECONDS` | `2` | Furthest telemetry fix allowed on either side of a packet |
| `SKYCIPHER_MERGE_MIN_USABLE_RATE` | `0.95` | Minimum usable merged-observation fraction required for flight success |
| `SKYCIPHER_LIVE_ENABLED` | `1` | Enable the supervised live estimator and dashboard; use `0` only for capture-only troubleshooting |
| `SKYCIPHER_LIVE_HOST` | `0.0.0.0` | Dashboard listen address; restrict this with firewall rules or a management-interface address when required |
| `SKYCIPHER_LIVE_PORT` | `8080` | Dashboard TCP port |
| `SKYCIPHER_LIVE_CELL_SIZE_METERS` | `5` | Spatial aggregation-cell width; repeated packets in one cell are median-filtered |
| `SKYCIPHER_LIVE_MIN_CELLS` | `8` | Minimum distinct spatial cells before model fitting |
| `SKYCIPHER_LIVE_MIN_MINOR_SPAN_METERS` | `15` | Minimum cross-track geometry required for a model estimate |
| `SKYCIPHER_LIVE_CONFIDENCE_TARGET_METERS` | `10` | Modeled radius required for `estimate_ready`; this is not a guaranteed real-world error bound |
| `SKYCIPHER_LIVE_MAX_NODES` | `64` | Maximum distinct BSSIDs actively modeled during one flight |
| `SKYCIPHER_LIVE_MAX_ESTIMATOR_CELLS` | `160` | Maximum spatial cells used in one node's model update; strongest and spatially distributed cells are retained |
| `SKYCIPHER_LIVE_SAMPLE_INTERVAL_SECONDS` | `0.2` | Minimum live fusion interval per BSSID; the full unsampled stream remains in the TSV artifact |
| `SKYCIPHER_LIVE_ASSUMED_NODE_ALTITUDE_METERS` | unset | Optional node altitude matching the GPSD altitude reference; unset uses horizontal distance only |
| `SKYCIPHER_LIVE_IGNORE_BSSIDS` | unset | Comma-separated BSSIDs excluded from localization, such as the management access point |

The script refuses to start if the management and capture interface names are
the same.

### Preflight procedure

1. Connect and power the wireless adapter.
2. Confirm that `tshark`, `iw`, `ip`, `timeout`, and `sudo` are installed.
3. Ensure the configured interface exists with `iw dev`.
4. Remove `/home/pi/.skynetscrape_done` only when intentionally preparing a
   new flight under the current one-shot workflow.
5. Run the script from the Raspberry Pi:

   ```bash
   chmod +x skyscrape.sh
   sudo -v
   ./skyscrape.sh
   ```

To perform a shorter bench test:

```bash
SKYCIPHER_CAPTURE_DURATION=60s ./skyscrape.sh
```

### Expected messages

A successful start includes:

```text
[+] Preserving management interface wlan0.
[*] Preparing dedicated capture interface wlan1.
[+] Validated hopping frequencies: 2412,2437,2462,5180,5200,5220,5240
[*] Starting GPSD telemetry logger; requiring mode 3.
[+] GPS fix ready after 4s; telemetry: /home/pi/skynet_logs/flight_TIMESTAMP_telemetry.ndjson
[*] Verifying radiotap RSSI on wlan1...
[+] Radiotap RSSI preflight passed.
[*] Starting live node-localization service on 0.0.0.0:8080.
[+] Live dashboard: http://MANAGEMENT_IP:8080/
[*] Capturing packets with IEEE802_11_RADIO...
[+] Channel hopper started with PID 1234.
```

At completion, the script reports the number of packets that contain RSSI and
the path of the `.pcapng` file.

### Verify a completed capture

Run:

```bash
tshark -r /home/pi/skynet_logs/flight_TIMESTAMP.pcapng \
  -T fields \
  -e frame.time_epoch \
  -e wlan.bssid \
  -e radiotap.dbm_antsignal \
  | head
```

The last column should contain varying negative dBm values. A blank RSSI column
means the adapter or driver is not supplying the required radio metadata.

### Per-attempt diagnostics

SkyCipher assigns a flight identifier and opens its per-flight console log
before dependency and hardware preflight. When the required Python runtime is
available, it also initializes the event stream and JSON report before the
remaining checks, so ordinary early failures receive:

```text
flight_TIMESTAMP_diagnostics.log
flight_TIMESTAMP_diagnostic_events.ndjson
flight_TIMESTAMP_diagnostics.json
```

The `.log` contains the complete stdout/stderr stream for that attempt with
timestamped SkyCipher stage messages. The NDJSON file is an append-only event
stream containing each stage transition, pass, warning, and failure. The final
JSON report contains the result, failed stage, primary error, exit code, exact
configuration, initial and final software/system/network snapshots, disk and
memory status, GPSD service state, recent kernel warnings, Raspberry Pi
temperature/throttling data when available, cleanup outcomes, and an inventory
of surviving artifacts. Immutable evidence files include SHA-256 hashes in the
report.

Validate a completed report and optionally recheck every evidence hash:

```bash
python3 flight_diagnostics.py validate \
  --input /home/pi/skynet_logs/flight_TIMESTAMP_diagnostics.json \
  --verify-hashes
```

If a run fails, preserve all three diagnostic files together with every other
file sharing the same flight identifier. The diagnostic environment snapshot
can contain interface addresses and source-repository state, while other flight
artifacts can contain coordinates and wireless identifiers; protect the bundle
accordingly.

### Troubleshooting

**`IEEE802_11_RADIO` is not offered**

The selected interface/driver cannot provide radiotap capture in its current
configuration. Confirm monitor-mode support and test the ALFA adapter and its
driver. Do not override the link type with bare `IEEE802_11`, because that
would recreate the original loss of RSSI.

**Radiotap packets contain no `radiotap.dbm_antsignal`**

Radiotap is present, but the driver is not populating signal strength. Check
driver and firmware support or use a compatible capture adapter.

**The ALFA adapter is not named `wlan1`**

Run `iw dev` and use the reported ALFA interface name:

```bash
SKYCIPHER_CAPTURE_INTERFACE=wlxYOURALFAMAC ./skyscrape.sh
```

**Monitor mode does not remain active**

NetworkManager is handled automatically when `nmcli` is available. On systems
using another network manager, configure that service to ignore only the ALFA
capture interface. Do not disable networking globally or assign `wlan0` as the
capture interface.

**Verify management connectivity during the bench test**

Keep a second SSH session open through `wlan0`, run a 60-second capture, and
confirm that the session remains responsive throughout the preflight, capture,
and cleanup stages. Also confirm that only the ALFA interface changes to
monitor mode with `iw dev`.

## Item 3: Controlled channel hopping

### Operation

SkyCipher expresses its hopping plan as frequencies because Wi-Fi channel
numbers can be ambiguous across bands. Before capture, the script discovers
the ALFA adapter's PHY, reads its enabled frequencies, validates the complete
plan, and attempts to tune to every requested frequency.

During capture, a supervised background process rotates through the plan. Each
successful change is recorded in:

```text
/home/pi/skynet_logs/flight_TIMESTAMP_channels.csv
```

The log contains UTC timestamps and frequencies, allowing post-processing to
associate observations with the receiver's tuned frequency. If the hopper
exits early, the flight is marked failed.

### Common hopping plans

2.4 GHz channels 1, 6, and 11 only:

```bash
SKYCIPHER_HOP_FREQUENCIES=2412,2437,2462 ./skyscrape.sh
```

Default 2.4 GHz plus common non-DFS 5 GHz channels 36, 40, 44, and 48:

```bash
SKYCIPHER_HOP_FREQUENCIES=2412,2437,2462,5180,5200,5220,5240 \
  ./skyscrape.sh
```

Example 6 GHz frequencies must be explicitly requested and will be accepted
only if the driver and current regulatory configuration report them as enabled:

```bash
SKYCIPHER_HOP_FREQUENCIES=5955,5975,5995 ./skyscrape.sh
```

Do not copy a frequency plan between jurisdictions without checking `iw reg
get`. The script does not change the regulatory domain.

### Dwell-time guidance

The default is 0.5 seconds per frequency. With the seven-frequency default,
each frequency is revisited approximately every 3.5 seconds. A longer dwell
collects more packets per frequency but revisits each frequency less often.

For a one-minute bench test with a one-second dwell:

```bash
SKYCIPHER_CAPTURE_DURATION=60s \
SKYCIPHER_HOP_DWELL_SECONDS=1 \
./skyscrape.sh
```

### Channel-hopping verification

After the bench test:

1. Open the corresponding `_channels.csv` file.
2. Confirm that all configured frequencies repeat in the expected order.
3. Confirm that timestamps progress by approximately the configured dwell.
4. Inspect the PCAPNG with TShark and verify that radiotap frequency/channel
   fields change during the capture.

Example:

```bash
tshark -r /home/pi/skynet_logs/flight_TIMESTAMP.pcapng \
  -T fields \
  -e frame.time_epoch \
  -e radiotap.channel.freq \
  -e radiotap.dbm_antsignal \
  | head -100
```

**A configured frequency is rejected**

Run `iw phy` and `iw reg get`. A missing or disabled frequency indicates a
driver, firmware, hardware, or regulatory limitation. Remove it from the plan
or correct the underlying configuration; do not bypass the validation.

**The channel hopper exits early**

Review both `skynetscrape.log` and the flight `_channels.csv`. A tune failure
usually indicates that the interface was reclaimed by another service, the
adapter disconnected, or its regulatory state changed.

## Item 4: GPSD telemetry pipeline

### GPSD setup

Install GPSD and its client utilities on the Raspberry Pi:

```bash
sudo apt-get install gpsd gpsd-clients
```

Configure GPSD for the actual device carrying the NMEA feed. Common examples
are `/dev/serial0` for the GPIO UART and `/dev/ttyACM0` for a USB-connected
XIAO. A typical `/etc/default/gpsd` configuration is:

```text
START_DAEMON="true"
USBAUTO="false"
DEVICES="/dev/serial0"
GPSD_OPTIONS="-n"
```

Substitute the correct device, then enable and restart GPSD using the service
management provided by the installed Raspberry Pi OS package. Confirm that
GPSD produces JSON before running SkyCipher:

```bash
gpspipe -w -n 10
```

Look for `TPV` messages containing `mode`, `lat`, `lon`, and—when using the
default mode-3 requirement—`altHAE`, `altMSL`, or `alt`.

### Flight behavior

The flight script starts `gps_logger.py` before the RSSI preflight. Capture
does not begin until the logger writes a ready file after receiving a valid
fix. The defaults require a mode-3 fix with altitude and allow 60 seconds for
acquisition.

After readiness, a gap of more than ten seconds without a qualifying TPV fix
causes the logger to fail. The channel hopper observes the GPS logger process,
and the flight cannot be marked complete unless the logger remains alive,
stops cleanly, and its final telemetry passes validation.

Use mode 2 only when a two-dimensional survey is intentional:

```bash
SKYCIPHER_GPS_MIN_MODE=2 ./skyscrape.sh
```

Mode 2 is unsuitable for floor/elevation estimation.

### Telemetry artifacts

Every flight uses one timestamped identifier. Item 4 produces:

```text
flight_TIMESTAMP.pcapng
flight_TIMESTAMP_channels.csv
flight_TIMESTAMP_telemetry.ndjson
flight_TIMESTAMP_gps_status.json
```

Each telemetry line preserves the original GPSD object inside a versioned
envelope:

```json
{"schema":"skycipher.telemetry.v1","sequence":1,"received_at_utc":"2026-07-14T12:00:00.000Z","gpsd":{"class":"TPV","mode":3,"lat":40.0,"lon":-111.0,"altHAE":1500.0}}
```

The received timestamp records when SkyCipher obtained the message. The
original GPSD `time` field, error estimates, speed, track, climb, DOP, and
satellite information remain inside the `gpsd` object when the receiver
provides them.

The status JSON reports `starting`, `waiting_for_fix`, `recording`, `stopped`,
or `failed`, along with record counts and the most recent GPSD class/time.

### Validate telemetry manually

```bash
python3 gps_logger.py validate \
  --input /home/pi/skynet_logs/flight_TIMESTAMP_telemetry.ndjson \
  --min-mode 3 \
  --max-gap-seconds 10
```

A successful command prints a JSON summary containing total records, valid
fixes, altitude-bearing fixes, mode counts, time range, and largest valid-fix
gap.

### Run automated tests

From the project directory:

```bash
python3 -m unittest discover -s tests -v
```

The tests require no live GPS. The integration test starts a local fake GPSD
server and verifies the complete watch, ready, record, stop, and validation
path.

### GPS troubleshooting

**GPS logger exits before obtaining a fix**

Check `flight_TIMESTAMP_gps_status.json`, `systemctl status gpsd`, and
`gpspipe -w`. Confirm the device path, UART baud, permissions, wiring, sky
view, and that no second program has exclusively opened the serial device.

**Only mode 1 or 2 appears**

The receiver does not have the mode-3 fix required for altitude. Improve its
sky view and allow additional cold-start time. Use mode 2 only for an
explicitly two-dimensional bench survey.

**GPS fix becomes stale**

Inspect the status file and GPSD output. A stale fix can indicate lost sky
view, interrupted serial data, XIAO reset, GPSD failure, or loose wiring.

**Telemetry output already exists**

The logger refuses to overwrite an existing flight artifact. Preserve or move
the earlier evidence and start with a new flight identifier.

## Item 5: Wireless/GPS merge and map export

### Flight behavior

After capture, `merge_flight.py` extracts beacon and probe-response frames from
the PCAPNG. Each observation includes the BSSID, transmitter address, SSID,
radiotap frequency, and RSSI when present. It then associates the packet with
the GPSD fixes and channel-hop record by timestamp.

Packet and telemetry-receipt timestamps both use the Raspberry Pi system
clock. The default two-second bound prevents a packet from being assigned to a
distant or stale fix. A packet between two fixes is linearly interpolated when
both fixes are within the bound; otherwise, the nearest fix is used only when
it is within the bound. Records outside the bound remain in the output but are
marked unusable.

The flight completion lock is created only if the merger succeeds, the CSV and
GeoJSON agree, and at least 95 percent of extracted observations are usable.
Existing outputs are never overwritten.

### Item 5 artifacts

The completed flight artifact set is:

```text
flight_TIMESTAMP.pcapng
flight_TIMESTAMP_channels.csv
flight_TIMESTAMP_telemetry.ndjson
flight_TIMESTAMP_gps_status.json
flight_TIMESTAMP_observations.csv
flight_TIMESTAMP_observations.geojson
flight_TIMESTAMP_live_frames.tsv
flight_TIMESTAMP_live_observations.ndjson
flight_TIMESTAMP_live_state.json
flight_TIMESTAMP_diagnostics.log
flight_TIMESTAMP_diagnostic_events.ndjson
flight_TIMESTAMP_diagnostics.json
```

The CSV and GeoJSON use schema `skycipher.observations.v1`. Both preserve the
source packet time, frame identity, radio values, matched GPS data, altitude
reference, GPS error estimates, channel-plan comparison, match method, and
quality flags. GeoJSON coordinates are longitude, latitude, and altitude in
meters when altitude is available.

Important: a GeoJSON point is the drone/receiver location when the wireless
frame was heard. It is not a direct transmitter-location or building-floor
measurement. Estimating a node's position requires multiple spatially diverse
observations, calibration, uncertainty modeling, and preferably barometric or
surveyed altitude data.

### Quality fields

`usable=false` is accompanied by one or more explicit flags:

- `missing_bssid`
- `missing_rssi`
- `missing_frequency`
- `no_telemetry_match`
- `no_channel_plan_match`

`channel_frequency_mismatch` is retained as a warning but does not by itself
make a record unusable because the packet's radiotap frequency is the direct
measurement. A mismatch can occur at a tuning boundary and should be reviewed
if it is frequent.

### Run the merger manually

Normally `skyscrape.sh` runs the merger automatically. To process preserved
flight evidence manually:

```bash
python3 merge_flight.py merge \
  --pcapng /home/pi/skynet_logs/flight_TIMESTAMP.pcapng \
  --telemetry /home/pi/skynet_logs/flight_TIMESTAMP_telemetry.ndjson \
  --channels /home/pi/skynet_logs/flight_TIMESTAMP_channels.csv \
  --csv-output /home/pi/skynet_logs/flight_TIMESTAMP_observations.csv \
  --geojson-output /home/pi/skynet_logs/flight_TIMESTAMP_observations.geojson \
  --flight-id flight_TIMESTAMP \
  --min-mode 3 \
  --max-time-delta 2 \
  --min-usable-rate 0.95
```

Validate already-created outputs:

```bash
python3 merge_flight.py validate \
  --csv-input /home/pi/skynet_logs/flight_TIMESTAMP_observations.csv \
  --geojson-input /home/pi/skynet_logs/flight_TIMESTAMP_observations.geojson \
  --min-usable-rate 0.95
```

A successful command prints JSON statistics for total and usable
observations, telemetry matches, RSSI records, and channel-plan matches.

### Merge troubleshooting

**No beacon or probe-response observations were extracted**

Confirm that the flight PCAPNG contains 802.11 management frames and that the
adapter was tuned to active frequencies long enough to hear them. The raw
capture is preserved even when the merge fails.

**Usable observation rate is below the configured threshold**

Inspect `quality_flags` in the CSV. Common causes are stale/missing GPS fixes,
missing radiotap RSSI, or packet timestamps outside the configured telemetry
bound. Do not loosen the bound merely to force a pass; first verify clock and
GPS health.

**Merged output already exists**

The merger refuses to overwrite derived evidence. Move or deliberately remove
the earlier CSV and GeoJSON before a manual rerun, or use new output names.

**Many channel-frequency mismatch warnings appear**

Compare radiotap frequency against `_channels.csv`. Occasional differences at
hop boundaries are expected. Persistent differences may indicate tune-command
latency, a driver reporting issue, or clock inconsistency.

## Item 6: Live wireless-node localization

### Live behavior

`skyscrape.sh` starts a second, lightweight TShark decoder for beacon and
probe-response frames. It is independent of the authoritative PCAPNG writer;
a decoder or dashboard problem cannot modify the raw packet evidence. The
decoder writes `flight_TIMESTAMP_live_frames.tsv` while `live_localizer.py`
tails both that file and the flushed GPS telemetry.

Each usable observation is grouped by BSSID, so a hidden network remains a
distinct node even when its SSID is blank. Repeated frames within the same
spatial cell are median-filtered. Once enough spatially diverse cells exist,
the estimator fits node position, reference power, and path-loss exponent with
a robust log-distance model. GPS error estimates influence the model weight.

Open the URL printed by the flight script from a device connected through the
management interface. The page is self-contained and does not require an
internet connection or external map service. It displays the receiver track,
node estimates, modeled confidence circles, SSID/BSSID, frequency, RSSI,
sample count, and spatial-cell count. The HTTP dashboard has no application
login of its own; protect the management network and restrict port 8080 to
authorized ground users.

### Estimate states

| State | Meaning |
| --- | --- |
| `collecting` | Fewer than the configured number of spatial cells are available; the displayed point is only a signal-weighted preliminary center |
| `geometry_weak` | Measurements are too line-like to constrain a two-dimensional node position |
| `converging` | A propagation model was fitted, but its modeled confidence radius remains above the configured target |
| `estimate_ready` | The modeled radius meets the target; multipath can still make the true error larger |

The confidence circle is an engineering indicator based on model residual,
score-surface width, and reported GPS error. It is not a legal, surveyed, or
guaranteed accuracy statement. Do not report a `collecting` or
`geometry_weak` point as a node location.

### Flight pattern

Use a lawnmower or crosshatch route that passes on multiple sides of the
surveyed area. A single straight pass is deliberately rejected as weak
geometry. Keep antenna mounting and drone orientation consistent, avoid
unnecessary altitude, and collect several spatial cells on each side of the
likely node. Slower flight, fewer simultaneously scanned frequencies, or a
target-channel pass provides denser measurements.

With the default seven frequencies and 0.5-second dwell, one frequency is
revisited about every 3.5 seconds. At 5 m/s this is roughly 17.5 meters between
opportunities on the same frequency. A three-meter objective therefore
requires slower or focused-channel collection and favorable RF conditions.

### Live artifacts and API

- `flight_TIMESTAMP_live_frames.tsv` is the complete direct live TShark field
  stream before per-BSSID rate limiting.
- `flight_TIMESTAMP_live_observations.ndjson` records every selected GPS
  fusion, including rejected or unmatched selected observations and their
  reason.
- `flight_TIMESTAMP_live_state.json` is the final versioned state snapshot.
- `GET /api/state` returns the same live state used by the dashboard.
- `GET /healthz` returns service status without the complete node history.

The state and history schema is `skycipher.live.v1`. Existing files are not
overwritten. Set `SKYCIPHER_LIVE_IGNORE_BSSIDS` to the management access-point
BSSID so the drone's own link does not appear as a survey target.

### Live troubleshooting

**Dashboard does not open**

Confirm the ground device can reach the printed management-interface address,
that port 8080 is permitted by the Raspberry Pi firewall, and that
`flight_TIMESTAMP_live_state.json` reports `running`. Review
`skynetscrape.log` for a port conflict or localizer startup error.

**Nodes remain collecting**

Confirm the route crosses at least eight five-meter cells while the adapter is
on the node's frequency. Slow the flight, narrow the frequency plan, or add a
focused pass. Packet count alone does not help when every packet is heard from
the same location.

**Geometry remains weak**

Add a perpendicular or surrounding pass. The estimator checks the minor-axis
spread of the receiver positions and rejects an effectively straight flight
line.

**Confidence radius remains large**

Large residuals usually indicate multipath, obstruction, antenna-orientation
changes, sparse channel visits, or GPS uncertainty. Treat the result as a broad
search area. Lowering `SKYCIPHER_LIVE_CONFIDENCE_TARGET_METERS` only changes
the label and does not improve the measurement.

## Analysis limitations

- SkyCipher now produces passive RSSI-based latitude/longitude estimates, but
  they remain approximate and can be strongly biased by multipath, shadowing,
  unknown transmit power, and antenna orientation.
- The live estimator does not determine a building floor or guarantee a
  three-meter position. Use direction finding, additional sensors, or surveyed
  calibration when a tighter defensible result is required.
- GPS altitude alone is generally not precise enough for confident floor
  classification. The exported `epv` and altitude reference must be retained
  in any future localization model.
- SSIDs and MAC addresses can be sensitive. Protect raw and derived artifacts
  and collect them only during an authorized survey.

## Hardware-validation note

Items 1-7 have passed source review. The project has passed 28
automated tests, including fake-GPSD integration, bounded interpolation,
TShark extraction mocking, quality rejection, CSV/GeoJSON validation,
synthetic known-node localization, weak-geometry rejection, hidden-network
handling, invalid-coordinate and timestamp rejection, atomic quality-gate
failure handling, SRT conversion, live file tailing, HTTP API service, clean
shutdown, diagnostic lifecycle, hash verification, and early-failure bundle
creation. The
complete workflow cannot be exercised against the Raspberry Pi, ALFA adapter,
GPS receiver, and installed Linux drivers from this Windows project workspace.
Complete the 60-second bench test before flight use. Treat validation as failed
if RSSI is blank or constant, management connectivity drops, a configured
frequency cannot be tuned, the channel log is incomplete, a mode-3 fix cannot
be maintained, telemetry validation fails, the live service stops, the merge
fails, or the usable observation rate is below the configured threshold.

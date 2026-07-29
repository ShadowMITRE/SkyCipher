# SkyCipher

SkyCipher is an evidence-preserving, passive Wi-Fi survey pipeline for a
Raspberry Pi flight platform. It records radiotap-enabled 802.11 observations,
GPSD telemetry, and channel-hop history; produces validated CSV and GeoJSON;
and serves a self-contained live RSSI-localization dashboard.

> Use SkyCipher only for flights and wireless surveys you are authorized to
> conduct. BSSIDs, SSIDs, coordinates, and packet captures can be sensitive.

![SkyCipher drone banner](SkyCipher-drone-banner.png)

## What is included

- `skyscrape.sh` — supervised Raspberry Pi flight workflow and hardware cleanup.
- `gps_logger.py` — dependency-free GPSD recorder and telemetry validator.
- `merge_flight.py` — streaming TShark extraction, GPS fusion, and atomic export.
- `live_localizer.py` — bounded live estimator, state writer, and HTTP service.
- `flight_diagnostics.py` — structured per-attempt diagnostics and artifact inventory.
- `live_dashboard.html` — offline live dashboard with no external dependencies.
- `heatmap.html` — legacy sample-data heat map (requires internet-hosted libraries).
- `tools/` — optional SRT, serial-diagnostic, and video utilities.
- `firmware/gps_bridge/` — ESP32 GPS-to-Pi serial bridge sketch.
- `tests/` — standard-library unit and integration tests.

The detailed operating guide is in [USER_MANUAL.md](USER_MANUAL.md). The field
acceptance sequence is in [FIELD_TEST_PLAN.md](FIELD_TEST_PLAN.md).

## Requirements

The flight pipeline targets Raspberry Pi OS with:

- Python 3.10 or newer (the core Python programs use only the standard library)
- TShark/Wireshark with radiotap RSSI support
- GPSD and a mode-3-capable GPS receiver for altitude-bearing surveys
- `iw`, `ip`, `timeout`, `sudo`, `awk`, `grep`, and `tee`
- separate management and monitor-mode-capable Wi-Fi interfaces

Optional utilities require `pyserial`, or MoviePy 1.x plus NumPy. Install those
only when the corresponding tool is needed:

```bash
python3 -m pip install -r requirements-tools.txt
```

## Quick start

Run the automated checks before deployment:

```bash
python3 -m unittest discover -s tests -v
python3 -m compileall -q gps_logger.py merge_flight.py live_localizer.py flight_diagnostics.py tools tests
bash -n skyscrape.sh
```

On the Raspberry Pi, perform a short bench run before any flight:

```bash
chmod +x skyscrape.sh
sudo -v
SKYCIPHER_BOOT_DELAY_SECONDS=0 \
SKYCIPHER_CAPTURE_DURATION=60s \
./skyscrape.sh
```

The defaults reserve `wlan0` for management, use `wlan1` for capture, require a
mode-3 GPS fix, and serve the dashboard on port 8080. Review every environment
setting and acceptance criterion in the user manual before operational use.

## Data integrity and limitations

Raw PCAPNG is authoritative and remains independent of the live decoder. The
merger refuses to overwrite existing derived evidence and publishes its CSV and
GeoJSON only after the temporary pair passes validation and the configured
usable-observation threshold.

RSSI localization is approximate. Multipath, obstruction, unknown transmitter
power, antenna orientation, sparse channel visits, and GPS error can move the
true transmitter outside the modeled radius. `estimate_ready` is an engineering
indicator, not a surveyed or legal location statement.

## GitHub publication status

Repository hygiene, continuous integration, line-ending rules, and generated
artifact exclusions are prepared. Local captures, GPS-bearing samples, editable
media, and research notes are excluded by default; review them individually
before forcing any into Git. No license has been selected. Choose and add
a license before making the repository public; without one, others do not
automatically receive permission to copy, modify, or redistribute the code.

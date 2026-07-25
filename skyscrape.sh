#!/bin/bash

# Pipelines are used for hardware discovery and validation. Propagate a failed
# producer instead of accidentally accepting only the final command's status.
set -o pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
LOCK_FILE="${SKYCIPHER_LOCK_FILE:-/home/pi/.skynetscrape_done}"
CAPTURE_DIR="${SKYCIPHER_CAPTURE_DIR:-/home/pi/skynet_logs}"
LOG_FILE="$CAPTURE_DIR/skynetscrape.log"
BOOT_DELAY_SECONDS="${SKYCIPHER_BOOT_DELAY_SECONDS:-30}"
MANAGEMENT_INTERFACE="${SKYCIPHER_MANAGEMENT_INTERFACE:-wlan0}"
CAPTURE_INTERFACE="${SKYCIPHER_CAPTURE_INTERFACE:-wlan1}"
CAPTURE_DURATION="${SKYCIPHER_CAPTURE_DURATION:-20m}"
CAPTURE_LINKTYPE="${SKYCIPHER_CAPTURE_LINKTYPE:-IEEE802_11_RADIO}"
HOP_FREQUENCIES="${SKYCIPHER_HOP_FREQUENCIES:-2412,2437,2462,5180,5200,5220,5240}"
HOP_DWELL_SECONDS="${SKYCIPHER_HOP_DWELL_SECONDS:-0.5}"
PYTHON_BIN="${SKYCIPHER_PYTHON_BIN:-python3}"
GPS_LOGGER_SCRIPT="${SKYCIPHER_GPS_LOGGER_SCRIPT:-$SCRIPT_DIR/gps_logger.py}"
MERGE_SCRIPT="${SKYCIPHER_MERGE_SCRIPT:-$SCRIPT_DIR/merge_flight.py}"
LIVE_LOCALIZER_SCRIPT="${SKYCIPHER_LIVE_LOCALIZER_SCRIPT:-$SCRIPT_DIR/live_localizer.py}"
LIVE_DASHBOARD_FILE="${SKYCIPHER_LIVE_DASHBOARD_FILE:-$SCRIPT_DIR/live_dashboard.html}"
TSHARK_BIN="${SKYCIPHER_TSHARK_BIN:-tshark}"
GPSD_HOST="${SKYCIPHER_GPSD_HOST:-127.0.0.1}"
GPSD_PORT="${SKYCIPHER_GPSD_PORT:-2947}"
GPS_MIN_MODE="${SKYCIPHER_GPS_MIN_MODE:-3}"
GPS_FIX_TIMEOUT_SECONDS="${SKYCIPHER_GPS_FIX_TIMEOUT_SECONDS:-60}"
GPS_STALE_TIMEOUT_SECONDS="${SKYCIPHER_GPS_STALE_TIMEOUT_SECONDS:-10}"
GPS_STATUS_INTERVAL_SECONDS="${SKYCIPHER_GPS_STATUS_INTERVAL_SECONDS:-1}"
MERGE_MAX_TIME_DELTA_SECONDS="${SKYCIPHER_MERGE_MAX_TIME_DELTA_SECONDS:-2}"
MERGE_MIN_USABLE_RATE="${SKYCIPHER_MERGE_MIN_USABLE_RATE:-0.95}"
LIVE_ENABLED="${SKYCIPHER_LIVE_ENABLED:-1}"
LIVE_HOST="${SKYCIPHER_LIVE_HOST:-0.0.0.0}"
LIVE_PORT="${SKYCIPHER_LIVE_PORT:-8080}"
LIVE_CELL_SIZE_METERS="${SKYCIPHER_LIVE_CELL_SIZE_METERS:-5}"
LIVE_MIN_CELLS="${SKYCIPHER_LIVE_MIN_CELLS:-8}"
LIVE_MIN_MINOR_SPAN_METERS="${SKYCIPHER_LIVE_MIN_MINOR_SPAN_METERS:-15}"
LIVE_CONFIDENCE_TARGET_METERS="${SKYCIPHER_LIVE_CONFIDENCE_TARGET_METERS:-10}"
LIVE_MAX_NODES="${SKYCIPHER_LIVE_MAX_NODES:-64}"
LIVE_MAX_ESTIMATOR_CELLS="${SKYCIPHER_LIVE_MAX_ESTIMATOR_CELLS:-160}"
LIVE_SAMPLE_INTERVAL_SECONDS="${SKYCIPHER_LIVE_SAMPLE_INTERVAL_SECONDS:-0.2}"
LIVE_ASSUMED_NODE_ALTITUDE_METERS="${SKYCIPHER_LIVE_ASSUMED_NODE_ALTITUDE_METERS:-}"
LIVE_IGNORE_BSSIDS="${SKYCIPHER_LIVE_IGNORE_BSSIDS:-}"
RSSI_FIELD="radiotap.dbm_antsignal"
MONITOR_MODE_ACTIVE=0
RESTORE_NETWORKMANAGER_CONTROL=0
HOPPER_PID=""
HOP_LOG_FILE=""
GPS_LOGGER_PID=""
GPS_LOG_FILE=""
GPS_READY_FILE=""
GPS_STATUS_FILE=""
MERGED_CSV_FILE=""
MERGED_GEOJSON_FILE=""
LIVE_TSHARK_PID=""
LIVE_LOCALIZER_PID=""
LIVE_OBSERVATION_STREAM=""
LIVE_HISTORY_FILE=""
LIVE_STATE_FILE=""
LIVE_READY_FILE=""
PROBE_FILE=""
if ! mkdir -p "$CAPTURE_DIR"; then
    printf '[!] Could not create capture directory: %s\n' "$CAPTURE_DIR" >&2
    exit 1
fi

log() {
    printf '%s\n' "$1" | tee -a "$LOG_FILE"
}

require_positive_number() {
    if ! awk -v value="$2" \
        'BEGIN { exit !(value ~ /^[0-9]+([.][0-9]+)?$/ && value > 0) }'; then
        fail "$1 must be a positive number."
    fi
}

require_nonnegative_number() {
    if ! awk -v value="$2" \
        'BEGIN { exit !(value ~ /^[0-9]+([.][0-9]+)?$/ && value >= 0) }'; then
        fail "$1 must be a nonnegative number."
    fi
}

require_positive_integer() {
    case "$2" in
        *[!0-9]*|'') fail "$1 must be a positive integer." ;;
    esac
    if [ "$2" -le 0 ]; then
        fail "$1 must be greater than zero."
    fi
}

stop_channel_hopper() {
    if [ -n "$HOPPER_PID" ]; then
        if kill -0 "$HOPPER_PID" >/dev/null 2>&1; then
            kill "$HOPPER_PID" >/dev/null 2>&1 || true
        fi
        wait "$HOPPER_PID" >/dev/null 2>&1 || true
        HOPPER_PID=""
    fi
}

stop_gps_logger() {
    if [ -n "$GPS_LOGGER_PID" ]; then
        GPS_STOP_STATUS=0
        if kill -0 "$GPS_LOGGER_PID" >/dev/null 2>&1; then
            kill "$GPS_LOGGER_PID" >/dev/null 2>&1 || true
        fi
        wait "$GPS_LOGGER_PID" >/dev/null 2>&1 || GPS_STOP_STATUS=$?
        GPS_LOGGER_PID=""
        rm -f "$GPS_READY_FILE"
        return "$GPS_STOP_STATUS"
    fi
    return 0
}

stop_live_localization() {
    LIVE_STOP_STATUS=0
    if [ -n "$LIVE_TSHARK_PID" ]; then
        if kill -0 "$LIVE_TSHARK_PID" >/dev/null 2>&1; then
            kill "$LIVE_TSHARK_PID" >/dev/null 2>&1 || true
        fi
        wait "$LIVE_TSHARK_PID" >/dev/null 2>&1 || true
        LIVE_TSHARK_PID=""
    fi
    if [ -n "$LIVE_LOCALIZER_PID" ]; then
        if kill -0 "$LIVE_LOCALIZER_PID" >/dev/null 2>&1; then
            kill "$LIVE_LOCALIZER_PID" >/dev/null 2>&1 || true
        fi
        wait "$LIVE_LOCALIZER_PID" >/dev/null 2>&1 || LIVE_STOP_STATUS=$?
        LIVE_LOCALIZER_PID=""
    fi
    rm -f "$LIVE_READY_FILE"
    return "$LIVE_STOP_STATUS"
}

restore_managed_mode() {
    if [ "$MONITOR_MODE_ACTIVE" -eq 1 ]; then
        sudo ip link set "$CAPTURE_INTERFACE" down || true
        sudo iw dev "$CAPTURE_INTERFACE" set type managed || true
        sudo ip link set "$CAPTURE_INTERFACE" up || true
        MONITOR_MODE_ACTIVE=0
    fi

    if [ "$RESTORE_NETWORKMANAGER_CONTROL" -eq 1 ]; then
        sudo nmcli device set "$CAPTURE_INTERFACE" managed yes || true
        RESTORE_NETWORKMANAGER_CONTROL=0
    fi
}

cleanup() {
    stop_channel_hopper
    stop_live_localization || true
    stop_gps_logger || true
    if [ -n "$PROBE_FILE" ]; then
        rm -f "$PROBE_FILE"
    fi
    restore_managed_mode
}

fail() {
    log "[!] $1"
    stop_channel_hopper
    stop_live_localization || true
    stop_gps_logger || true
    restore_managed_mode
    exit 1
}

handle_signal() {
    log "[!] Capture interrupted; stopping channel hopper and restoring the capture interface."
    stop_channel_hopper
    stop_live_localization || true
    stop_gps_logger || true
    restore_managed_mode
    exit 130
}

channel_hopper() {
    trap 'exit 0' INT TERM
    while true; do
        for frequency in $HOP_FREQUENCY_WORDS; do
            if [ -n "$GPS_LOGGER_PID" ] \
                && ! kill -0 "$GPS_LOGGER_PID" >/dev/null 2>&1; then
                echo "GPS logger exited while channel hopping" >&2
                return 1
            fi
            if [ "$LIVE_ENABLED" -eq 1 ]; then
                if [ -z "$LIVE_TSHARK_PID" ] \
                    || ! kill -0 "$LIVE_TSHARK_PID" >/dev/null 2>&1; then
                    echo "Live wireless observation stream exited while channel hopping" >&2
                    return 1
                fi
                if [ -z "$LIVE_LOCALIZER_PID" ] \
                    || ! kill -0 "$LIVE_LOCALIZER_PID" >/dev/null 2>&1; then
                    echo "Live localization service exited while channel hopping" >&2
                    return 1
                fi
            fi
            if ! sudo iw dev "$CAPTURE_INTERFACE" set freq "$frequency"; then
                echo "Channel hop failed at ${frequency} MHz" >&2
                return 1
            fi
            printf '%s,%s\n' "$(date -u +%Y-%m-%dT%H:%M:%S.%3NZ)" "$frequency"
            sleep "$HOP_DWELL_SECONDS"
        done
    done
}

start_live_localization() {
    if [ "$LIVE_ENABLED" -eq 0 ]; then
        log "[*] Live localization disabled by SKYCIPHER_LIVE_ENABLED=0."
        return 0
    fi
    if [ ! -f "$LIVE_LOCALIZER_SCRIPT" ]; then
        fail "Live localizer was not found at $LIVE_LOCALIZER_SCRIPT."
    fi
    if [ ! -f "$LIVE_DASHBOARD_FILE" ]; then
        fail "Live dashboard was not found at $LIVE_DASHBOARD_FILE."
    fi

    : > "$LIVE_OBSERVATION_STREAM"
    rm -f "$LIVE_READY_FILE"
    LIVE_ARGS=(
        serve
        --observations-file "$LIVE_OBSERVATION_STREAM"
        --telemetry-file "$GPS_LOG_FILE"
        --state-output "$LIVE_STATE_FILE"
        --history-output "$LIVE_HISTORY_FILE"
        --ready-file "$LIVE_READY_FILE"
        --dashboard "$LIVE_DASHBOARD_FILE"
        --flight-id "$FLIGHT_ID"
        --host "$LIVE_HOST"
        --port "$LIVE_PORT"
        --min-mode "$GPS_MIN_MODE"
        --max-gps-delta "$MERGE_MAX_TIME_DELTA_SECONDS"
        --cell-size "$LIVE_CELL_SIZE_METERS"
        --min-cells "$LIVE_MIN_CELLS"
        --min-minor-span "$LIVE_MIN_MINOR_SPAN_METERS"
        --confidence-target "$LIVE_CONFIDENCE_TARGET_METERS"
        --max-nodes "$LIVE_MAX_NODES"
        --max-estimator-cells "$LIVE_MAX_ESTIMATOR_CELLS"
        --sample-interval "$LIVE_SAMPLE_INTERVAL_SECONDS"
    )
    if [ -n "$LIVE_ASSUMED_NODE_ALTITUDE_METERS" ]; then
        LIVE_ARGS+=(--assumed-node-altitude "$LIVE_ASSUMED_NODE_ALTITUDE_METERS")
    fi
    LIVE_IGNORE_WORDS="$(printf '%s' "$LIVE_IGNORE_BSSIDS" | tr ',' ' ')"
    for ignored_bssid in $LIVE_IGNORE_WORDS; do
        LIVE_ARGS+=(--ignore-bssid "$ignored_bssid")
    done

    log "[*] Starting live node-localization service on ${LIVE_HOST}:${LIVE_PORT}."
    "$PYTHON_BIN" "$LIVE_LOCALIZER_SCRIPT" "${LIVE_ARGS[@]}" >> "$LOG_FILE" 2>&1 &
    LIVE_LOCALIZER_PID=$!
    LIVE_WAITED_SECONDS=0
    while [ ! -s "$LIVE_READY_FILE" ]; do
        if ! kill -0 "$LIVE_LOCALIZER_PID" >/dev/null 2>&1; then
            fail "Live localization service exited during startup. Review $LIVE_STATE_FILE and $LOG_FILE."
        fi
        if [ "$LIVE_WAITED_SECONDS" -ge 10 ]; then
            fail "Live localization service did not become ready within 10 seconds."
        fi
        sleep 1
        LIVE_WAITED_SECONDS=$((LIVE_WAITED_SECONDS + 1))
    done

    sudo "$TSHARK_BIN" \
        -i "$CAPTURE_INTERFACE" \
        -I \
        -y "$CAPTURE_LINKTYPE" \
        -l \
        -Y 'wlan.fc.type_subtype == 8 || wlan.fc.type_subtype == 5' \
        -T fields \
        -E header=y \
        -E separator=/t \
        -E quote=d \
        -E occurrence=f \
        -e frame.number \
        -e frame.time_epoch \
        -e wlan.fc.type_subtype \
        -e wlan.bssid \
        -e wlan.ta \
        -e wlan.ssid \
        -e radiotap.channel.freq \
        -e "$RSSI_FIELD" \
        >> "$LIVE_OBSERVATION_STREAM" 2>> "$LOG_FILE" &
    LIVE_TSHARK_PID=$!
    sleep 1
    if ! kill -0 "$LIVE_TSHARK_PID" >/dev/null 2>&1; then
        fail "Live TShark observation stream failed to start. Review $LOG_FILE."
    fi
    if ! kill -0 "$LIVE_LOCALIZER_PID" >/dev/null 2>&1; then
        fail "Live localization service exited after the observation stream started. Review $LIVE_STATE_FILE and $LOG_FILE."
    fi

    MANAGEMENT_IP="$(ip -4 -o addr show dev "$MANAGEMENT_INTERFACE" 2>/dev/null \
        | awk '{ split($4, address, "/"); print address[1]; exit }')"
    log "[+] Live dashboard: http://${MANAGEMENT_IP:-management-interface}:${LIVE_PORT}/"
    log "[+] Live state: $LIVE_STATE_FILE"
}

start_gps_logger() {
    if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
        fail "Python executable $PYTHON_BIN was not found."
    fi
    if [ ! -f "$GPS_LOGGER_SCRIPT" ]; then
        fail "GPS logger was not found at $GPS_LOGGER_SCRIPT."
    fi

    rm -f "$GPS_READY_FILE" "$GPS_STATUS_FILE"
    log "[*] Starting GPSD telemetry logger; requiring mode $GPS_MIN_MODE."
    "$PYTHON_BIN" "$GPS_LOGGER_SCRIPT" record \
        --host "$GPSD_HOST" \
        --port "$GPSD_PORT" \
        --output "$GPS_LOG_FILE" \
        --ready-file "$GPS_READY_FILE" \
        --status-file "$GPS_STATUS_FILE" \
        --min-mode "$GPS_MIN_MODE" \
        --stale-timeout "$GPS_STALE_TIMEOUT_SECONDS" \
        --status-interval "$GPS_STATUS_INTERVAL_SECONDS" \
        >> "$LOG_FILE" 2>&1 &
    GPS_LOGGER_PID=$!

    GPS_WAITED_SECONDS=0
    while [ ! -s "$GPS_READY_FILE" ]; do
        if ! kill -0 "$GPS_LOGGER_PID" >/dev/null 2>&1; then
            fail "GPS logger exited before obtaining a valid fix. Review $GPS_STATUS_FILE."
        fi
        if [ "$GPS_WAITED_SECONDS" -ge "$GPS_FIX_TIMEOUT_SECONDS" ]; then
            fail "No mode-$GPS_MIN_MODE GPS fix was obtained within ${GPS_FIX_TIMEOUT_SECONDS}s."
        fi
        sleep 1
        GPS_WAITED_SECONDS=$((GPS_WAITED_SECONDS + 1))
    done
    log "[+] GPS fix ready after ${GPS_WAITED_SECONDS}s; telemetry: $GPS_LOG_FILE"
}

start_channel_hopper() {
    printf 'timestamp_utc,frequency_mhz\n' > "$HOP_LOG_FILE"
    channel_hopper >> "$HOP_LOG_FILE" 2>> "$LOG_FILE" &
    HOPPER_PID=$!
    sleep 1
    if ! kill -0 "$HOPPER_PID" >/dev/null 2>&1; then
        fail "Channel hopper failed during startup. Review $HOP_LOG_FILE and $LOG_FILE."
    fi
    log "[+] Channel hopper started with PID $HOPPER_PID."
}

trap cleanup EXIT
trap handle_signal HUP INT TERM

# Prevent rerun
if [ -f "$LOCK_FILE" ]; then
    log "[!] Skynetscrape already ran. Exiting."
    exit 0
fi

log "[*] Skynetscrape starting..."

if ! command -v "$TSHARK_BIN" >/dev/null 2>&1; then
    fail "TShark executable $TSHARK_BIN was not found."
fi
if [ ! -f "$MERGE_SCRIPT" ]; then
    fail "Flight merger was not found at $MERGE_SCRIPT."
fi
if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
    fail "Python executable $PYTHON_BIN was not found."
fi
for required_command in sudo ip iw awk grep timeout tee; do
    if ! command -v "$required_command" >/dev/null 2>&1; then
        fail "Required command $required_command was not found."
    fi
done

case "$GPS_MIN_MODE" in
    2|3) ;;
    *) fail "SKYCIPHER_GPS_MIN_MODE must be 2 or 3." ;;
esac
case "$LIVE_ENABLED" in
    0|1) ;;
    *) fail "SKYCIPHER_LIVE_ENABLED must be 0 or 1." ;;
esac
require_nonnegative_number "SKYCIPHER_BOOT_DELAY_SECONDS" "$BOOT_DELAY_SECONDS"
require_positive_integer "SKYCIPHER_GPS_FIX_TIMEOUT_SECONDS" "$GPS_FIX_TIMEOUT_SECONDS"
require_positive_integer "SKYCIPHER_GPSD_PORT" "$GPSD_PORT"
if [ "$GPSD_PORT" -gt 65535 ]; then
    fail "SKYCIPHER_GPSD_PORT must not exceed 65535."
fi
require_positive_number "SKYCIPHER_GPS_STALE_TIMEOUT_SECONDS" "$GPS_STALE_TIMEOUT_SECONDS"
require_positive_number "SKYCIPHER_GPS_STATUS_INTERVAL_SECONDS" "$GPS_STATUS_INTERVAL_SECONDS"
require_positive_number "SKYCIPHER_MERGE_MAX_TIME_DELTA_SECONDS" "$MERGE_MAX_TIME_DELTA_SECONDS"
if ! awk -v value="$MERGE_MIN_USABLE_RATE" \
    'BEGIN { exit !(value ~ /^[0-9]+([.][0-9]+)?$/ && value >= 0 && value <= 1) }'; then
    fail "SKYCIPHER_MERGE_MIN_USABLE_RATE must be between zero and one."
fi
require_positive_number "SKYCIPHER_HOP_DWELL_SECONDS" "$HOP_DWELL_SECONDS"
if [ "$LIVE_ENABLED" -eq 1 ]; then
    require_positive_integer "SKYCIPHER_LIVE_PORT" "$LIVE_PORT"
    if [ "$LIVE_PORT" -gt 65535 ]; then
        fail "SKYCIPHER_LIVE_PORT must not exceed 65535."
    fi
    require_positive_number "SKYCIPHER_LIVE_CELL_SIZE_METERS" "$LIVE_CELL_SIZE_METERS"
    require_positive_integer "SKYCIPHER_LIVE_MIN_CELLS" "$LIVE_MIN_CELLS"
    require_positive_number "SKYCIPHER_LIVE_MIN_MINOR_SPAN_METERS" "$LIVE_MIN_MINOR_SPAN_METERS"
    require_positive_number "SKYCIPHER_LIVE_CONFIDENCE_TARGET_METERS" "$LIVE_CONFIDENCE_TARGET_METERS"
    require_positive_integer "SKYCIPHER_LIVE_MAX_NODES" "$LIVE_MAX_NODES"
    require_positive_integer "SKYCIPHER_LIVE_MAX_ESTIMATOR_CELLS" "$LIVE_MAX_ESTIMATOR_CELLS"
    require_nonnegative_number "SKYCIPHER_LIVE_SAMPLE_INTERVAL_SECONDS" "$LIVE_SAMPLE_INTERVAL_SECONDS"
fi
if ! timeout "$CAPTURE_DURATION" true >/dev/null 2>&1; then
    fail "SKYCIPHER_CAPTURE_DURATION is not accepted by timeout: $CAPTURE_DURATION"
fi

# Allow system services and USB radios to settle after boot. Set the delay to
# zero for an interactive run on an already-started system.
if [ "$BOOT_DELAY_SECONDS" != "0" ]; then
    log "[*] Waiting ${BOOT_DELAY_SECONDS}s for boot services to settle."
    sleep "$BOOT_DELAY_SECONDS"
fi

# Require separate management and capture radios. The management interface is
# never changed by this script and remains available for SSH/status access.
if [ "$MANAGEMENT_INTERFACE" = "$CAPTURE_INTERFACE" ]; then
    fail "Management and capture interfaces must be different."
fi

if ! ip link show dev "$MANAGEMENT_INTERFACE" >/dev/null 2>&1; then
    fail "Management interface $MANAGEMENT_INTERFACE was not found."
fi

if ! ip link show dev "$CAPTURE_INTERFACE" >/dev/null 2>&1; then
    fail "Capture interface $CAPTURE_INTERFACE was not found. Connect the ALFA adapter or set SKYCIPHER_CAPTURE_INTERFACE."
fi

log "[+] Preserving management interface $MANAGEMENT_INTERFACE."
log "[*] Preparing dedicated capture interface $CAPTURE_INTERFACE."

# Release only the capture adapter from NetworkManager when it currently owns
# the device. Never stop NetworkManager, wpa_supplicant, or dhcpcd globally.
if command -v nmcli >/dev/null 2>&1; then
    NM_MANAGED="$(nmcli -g GENERAL.MANAGED device show "$CAPTURE_INTERFACE" 2>/dev/null \
        | tr -d '[:space:]' || true)"
    if [ "$NM_MANAGED" = "yes" ]; then
        sudo nmcli device set "$CAPTURE_INTERFACE" managed no \
            || fail "Could not release $CAPTURE_INTERFACE from NetworkManager."
        RESTORE_NETWORKMANAGER_CONTROL=1
        log "[*] Temporarily released $CAPTURE_INTERFACE from NetworkManager."
    fi
fi

# Switch only the dedicated capture adapter to monitor mode.
MONITOR_MODE_ACTIVE=1
sudo ip link set "$CAPTURE_INTERFACE" down \
    || fail "Could not bring $CAPTURE_INTERFACE down."
sudo iw dev "$CAPTURE_INTERFACE" set type monitor \
    || fail "Could not put $CAPTURE_INTERFACE into monitor mode. Check for a per-interface network manager."
sudo ip link set "$CAPTURE_INTERFACE" up \
    || fail "Could not bring $CAPTURE_INTERFACE up in monitor mode."

CAPTURE_MODE="$(iw dev "$CAPTURE_INTERFACE" info 2>/dev/null \
    | awk '$1 == "type" { print $2; exit }')"
if [ "$CAPTURE_MODE" != "monitor" ]; then
    fail "$CAPTURE_INTERFACE did not remain in monitor mode; another service may still control it."
fi

# Resolve and validate the controlled hopping plan against the adapter's
# currently enabled frequencies. Frequencies avoid ambiguous channel numbers
# across the 2.4, 5, and 6 GHz bands.
HOP_FREQUENCY_WORDS="$(printf '%s' "$HOP_FREQUENCIES" | tr ',' ' ')"
if [ -z "$(printf '%s' "$HOP_FREQUENCY_WORDS" | tr -d '[:space:]')" ]; then
    fail "SKYCIPHER_HOP_FREQUENCIES must contain at least one frequency."
fi

CAPTURE_PHY_INDEX="$(iw dev "$CAPTURE_INTERFACE" info 2>/dev/null \
    | awk '$1 == "wiphy" { print $2; exit }')"
if [ -z "$CAPTURE_PHY_INDEX" ]; then
    fail "Could not determine the wireless PHY for $CAPTURE_INTERFACE."
fi
CAPTURE_PHY="phy$CAPTURE_PHY_INDEX"
SUPPORTED_FREQUENCIES="$(iw phy "$CAPTURE_PHY" info 2>/dev/null \
    | awk '/\* [0-9]+ MHz/ && $0 !~ /disabled/ { print $2 }')"

for frequency in $HOP_FREQUENCY_WORDS; do
    case "$frequency" in
        *[!0-9]*|'') fail "Invalid hopping frequency: $frequency" ;;
    esac
    if ! printf '%s\n' "$SUPPORTED_FREQUENCIES" | grep -Fxq "$frequency"; then
        fail "Frequency ${frequency} MHz is not enabled on $CAPTURE_PHY under the current driver/regulatory configuration."
    fi
    sudo iw dev "$CAPTURE_INTERFACE" set freq "$frequency" \
        || fail "The adapter could not tune to ${frequency} MHz."
done

FIRST_HOP_FREQUENCY="$(printf '%s\n' "$HOP_FREQUENCY_WORDS" | awk '{ print $1 }')"
sudo iw dev "$CAPTURE_INTERFACE" set freq "$FIRST_HOP_FREQUENCY" \
    || fail "Could not return the adapter to the first hopping frequency."

REGULATORY_DOMAIN="$(iw reg get 2>/dev/null \
    | awk '$1 == "country" { gsub(":", "", $2); print $2; exit }')"
log "[+] Validated hopping frequencies: $HOP_FREQUENCIES"
log "[*] Hop dwell: ${HOP_DWELL_SECONDS}s; regulatory domain: ${REGULATORY_DOMAIN:-unknown}."

# Require radiotap capture before the flight. Bare IEEE 802.11 captures omit the
# receiver metadata SkyCipher needs for signal-strength and 3D localization.
LINK_TYPES="$(sudo "$TSHARK_BIN" -i "$CAPTURE_INTERFACE" -I -L 2>&1)"
if ! printf '%s\n' "$LINK_TYPES" | grep -q "$CAPTURE_LINKTYPE"; then
    printf '%s\n' "$LINK_TYPES" | tee -a "$LOG_FILE"
    fail "Interface $CAPTURE_INTERFACE does not offer $CAPTURE_LINKTYPE; refusing to create an RSSI-less capture."
fi

# Assign all flight artifacts the same identifier.
FLIGHT_ID="flight_$(date +%Y%m%d_%H%M%S)"
FILENAME="$FLIGHT_ID.pcapng"
HOP_LOG_FILE="$CAPTURE_DIR/${FLIGHT_ID}_channels.csv"
GPS_LOG_FILE="$CAPTURE_DIR/${FLIGHT_ID}_telemetry.ndjson"
GPS_READY_FILE="$CAPTURE_DIR/.${FLIGHT_ID}_gps_ready.json"
GPS_STATUS_FILE="$CAPTURE_DIR/${FLIGHT_ID}_gps_status.json"
MERGED_CSV_FILE="$CAPTURE_DIR/${FLIGHT_ID}_observations.csv"
MERGED_GEOJSON_FILE="$CAPTURE_DIR/${FLIGHT_ID}_observations.geojson"
LIVE_OBSERVATION_STREAM="$CAPTURE_DIR/${FLIGHT_ID}_live_frames.tsv"
LIVE_HISTORY_FILE="$CAPTURE_DIR/${FLIGHT_ID}_live_observations.ndjson"
LIVE_STATE_FILE="$CAPTURE_DIR/${FLIGHT_ID}_live_state.json"
LIVE_READY_FILE="$CAPTURE_DIR/.${FLIGHT_ID}_live_ready.json"

# Obtain and continuously supervise a valid GPS fix before radio capture.
start_gps_logger

# Capture a short preflight sample and confirm the adapter/driver reports RSSI.
PROBE_FILE="$CAPTURE_DIR/.skycipher_rssi_probe.pcapng"
rm -f "$PROBE_FILE"
log "[*] Verifying radiotap RSSI on $CAPTURE_INTERFACE..."
sudo timeout 20s "$TSHARK_BIN" \
    -i "$CAPTURE_INTERFACE" \
    -I \
    -y "$CAPTURE_LINKTYPE" \
    -a packets:10 \
    -w "$PROBE_FILE" >/dev/null 2>>"$LOG_FILE" || true

if [ ! -s "$PROBE_FILE" ]; then
    fail "The radiotap preflight capture did not produce a file."
fi

if ! "$TSHARK_BIN" -r "$PROBE_FILE" -T fields -e "$RSSI_FIELD" 2>/dev/null \
    | grep -Eq -- '-?[0-9]+'; then
    fail "Radiotap packets were captured, but none contained $RSSI_FIELD. Check the adapter and driver."
fi
rm -f "$PROBE_FILE"
PROBE_FILE=""
log "[+] Radiotap RSSI preflight passed."

# The live decoder is intentionally separate from the authoritative PCAP
# writer. If the dashboard fails, the raw capture remains independently valid.
start_live_localization

# Capture packets with radiotap receiver metadata preserved in PCAPNG while a
# supervised background process applies the validated frequency plan.
log "[*] Capturing packets with $CAPTURE_LINKTYPE to $FILENAME..."
log "[*] Channel-hop log: $HOP_LOG_FILE"
start_channel_hopper
CAPTURE_EXIT=0
sudo timeout "$CAPTURE_DURATION" "$TSHARK_BIN" \
    -i "$CAPTURE_INTERFACE" \
    -I \
    -y "$CAPTURE_LINKTYPE" \
    -w "$CAPTURE_DIR/$FILENAME" || CAPTURE_EXIT=$?

if [ "$CAPTURE_EXIT" -ne 0 ] && [ "$CAPTURE_EXIT" -ne 124 ]; then
    fail "TShark exited unexpectedly with status $CAPTURE_EXIT."
fi

if [ -z "$HOPPER_PID" ] || ! kill -0 "$HOPPER_PID" >/dev/null 2>&1; then
    fail "Channel hopper exited before the capture completed."
fi
if [ -z "$GPS_LOGGER_PID" ] || ! kill -0 "$GPS_LOGGER_PID" >/dev/null 2>&1; then
    fail "GPS logger exited before the capture completed. Review $GPS_STATUS_FILE."
fi
if [ "$LIVE_ENABLED" -eq 1 ]; then
    if [ -z "$LIVE_TSHARK_PID" ] || ! kill -0 "$LIVE_TSHARK_PID" >/dev/null 2>&1; then
        fail "Live wireless observation stream exited before the capture completed."
    fi
    if [ -z "$LIVE_LOCALIZER_PID" ] || ! kill -0 "$LIVE_LOCALIZER_PID" >/dev/null 2>&1; then
        fail "Live localization service exited before the capture completed. Review $LIVE_STATE_FILE."
    fi
fi
stop_channel_hopper
if ! stop_live_localization; then
    fail "Live localization service did not stop cleanly. Review $LIVE_STATE_FILE."
fi
if ! stop_gps_logger; then
    fail "GPS logger did not stop cleanly. Review $GPS_STATUS_FILE."
fi

GPS_SUMMARY="$("$PYTHON_BIN" "$GPS_LOGGER_SCRIPT" validate \
    --input "$GPS_LOG_FILE" \
    --min-mode "$GPS_MIN_MODE" \
    --max-gap-seconds "$GPS_STALE_TIMEOUT_SECONDS")" \
    || fail "Completed telemetry failed validation."
log "[+] Telemetry validation: $GPS_SUMMARY"

# Return the capture interface to managed mode.
restore_managed_mode

# Do not mark the flight complete unless the final file contains RSSI samples.
RSSI_SAMPLE_COUNT="$("$TSHARK_BIN" -r "$CAPTURE_DIR/$FILENAME" -T fields \
    -e "$RSSI_FIELD" 2>/dev/null | grep -Ec -- '-?[0-9]+' || true)"
if [ "$RSSI_SAMPLE_COUNT" -eq 0 ]; then
    fail "Capture completed without any $RSSI_FIELD samples; flight was not marked complete."
fi

log "[+] Capture contains $RSSI_SAMPLE_COUNT RSSI-bearing packets."

# Produce deterministic, map-ready observations only after the radio and GPS
# evidence has passed its independent validation. Packet receipt timestamps and
# telemetry receipt timestamps share the Raspberry Pi's system clock.
MERGE_SUMMARY="$("$PYTHON_BIN" "$MERGE_SCRIPT" merge \
    --pcapng "$CAPTURE_DIR/$FILENAME" \
    --telemetry "$GPS_LOG_FILE" \
    --channels "$HOP_LOG_FILE" \
    --csv-output "$MERGED_CSV_FILE" \
    --geojson-output "$MERGED_GEOJSON_FILE" \
    --flight-id "$FLIGHT_ID" \
    --tshark "$TSHARK_BIN" \
    --min-mode "$GPS_MIN_MODE" \
    --max-time-delta "$MERGE_MAX_TIME_DELTA_SECONDS" \
    --min-usable-rate "$MERGE_MIN_USABLE_RATE")" \
    || fail "Wireless/GPS merge or merged-output validation failed."
log "[+] Wireless/GPS merge validation: $MERGE_SUMMARY"
log "[+] Map-ready CSV: $MERGED_CSV_FILE"
log "[+] Map-ready GeoJSON: $MERGED_GEOJSON_FILE"
if [ "$LIVE_ENABLED" -eq 1 ]; then
    log "[+] Final live-localization state: $LIVE_STATE_FILE"
    log "[+] Fused live observation history: $LIVE_HISTORY_FILE"
fi

if ! ip link show dev "$MANAGEMENT_INTERFACE" >/dev/null 2>&1; then
    fail "Management interface $MANAGEMENT_INTERFACE disappeared during capture."
fi
log "[+] Management interface $MANAGEMENT_INTERFACE remained available."
touch "$LOCK_FILE" || fail "Could not create completion lock $LOCK_FILE."
log "[*] Capture complete. File saved to $CAPTURE_DIR/$FILENAME"

#!/usr/bin/env python3
"""Merge SkyCipher wireless observations with GPSD telemetry."""

from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any, Iterable, Sequence


TELEMETRY_SCHEMA = "skycipher.telemetry.v1"
OBSERVATION_SCHEMA = "skycipher.observations.v1"
ALTITUDE_FIELDS = (("altHAE", "HAE"), ("altMSL", "MSL"), ("alt", "GPSD-alt"))
TSHARK_FIELDS = (
    "frame.number",
    "frame.time_epoch",
    "wlan.fc.type_subtype",
    "wlan.bssid",
    "wlan.ta",
    "wlan.ssid",
    "radiotap.channel.freq",
    "radiotap.dbm_antsignal",
)
CSV_FIELDS = (
    "schema",
    "flight_id",
    "frame_number",
    "packet_time_epoch",
    "packet_time_utc",
    "frame_subtype",
    "bssid",
    "transmitter",
    "ssid",
    "frequency_mhz",
    "rssi_dbm",
    "channel_plan_frequency_mhz",
    "channel_plan_age_seconds",
    "channel_plan_match",
    "telemetry_match",
    "match_method",
    "telemetry_delta_seconds",
    "telemetry_span_seconds",
    "latitude",
    "longitude",
    "altitude_m",
    "altitude_reference",
    "gps_mode",
    "gps_time",
    "gps_received_before_utc",
    "gps_received_after_utc",
    "gps_epx_m",
    "gps_epy_m",
    "gps_epv_m",
    "usable",
    "quality_flags",
)


@dataclass(frozen=True)
class Fix:
    timestamp: float
    received_at_utc: str
    gps_time: str
    lat: float
    lon: float
    altitude: float | None
    altitude_reference: str
    mode: int
    epx: float | None
    epy: float | None
    epv: float | None


@dataclass(frozen=True)
class Hop:
    timestamp: float
    frequency_mhz: int


def optional_float(value: Any) -> float | None:
    """Convert a finite numeric value to float or return ``None``."""
    if value in (None, ""):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def optional_int(value: Any) -> int | None:
    """Convert an exact integer value to int or return ``None``."""
    number = optional_float(value)
    if number is None or not number.is_integer():
        return None
    return int(number)


def parse_iso(value: str) -> float:
    """Parse an offset-aware ISO 8601 timestamp and return Unix seconds."""
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("timestamp must include a UTC offset")
    return parsed.timestamp()


def epoch_to_utc(value: float) -> str:
    """Format Unix seconds as a microsecond-resolution UTC timestamp."""
    return datetime.fromtimestamp(value, timezone.utc).isoformat(timespec="microseconds").replace(
        "+00:00", "Z"
    )


def compact_float(value: float | None, digits: int = 6) -> str:
    """Format an optional float compactly for deterministic text output."""
    if value is None:
        return ""
    return f"{value:.{digits}f}".rstrip("0").rstrip(".")


def select_altitude(message: dict[str, Any]) -> tuple[float | None, str]:
    """Select the preferred GPSD altitude and identify its reference field."""
    for field, reference in ALTITUDE_FIELDS:
        value = optional_float(message.get(field))
        if value is not None:
            return value, reference
    return None, ""


def valid_coordinates(latitude: float, longitude: float) -> bool:
    """Return whether a finite coordinate pair is valid WGS 84 data."""
    return -90.0 <= latitude <= 90.0 and -180.0 <= longitude <= 180.0


def normalize_mac(value: Any) -> str:
    """Normalize a unicast MAC address, or return an empty string if invalid."""
    candidate = str(value or "").strip().split(",", 1)[0].lower()
    parts = candidate.split(":")
    if len(parts) != 6 or any(len(part) != 2 for part in parts):
        return ""
    try:
        octets = bytes(int(part, 16) for part in parts)
    except ValueError:
        return ""
    return candidate if not octets[0] & 1 else ""


def _timestamp_index(
    items: Sequence[Fix] | Sequence[Hop], timestamp: float, *, right: bool = False
) -> int:
    """Bisect sorted timestamped records without allocating a parallel list."""
    low = 0
    high = len(items)
    while low < high:
        middle = (low + high) // 2
        current = items[middle].timestamp
        if current < timestamp or (right and current == timestamp):
            low = middle + 1
        else:
            high = middle
    return low


def load_fixes(path: Path, min_mode: int, time_source: str) -> list[Fix]:
    """Load validated position fixes from versioned telemetry NDJSON."""
    fixes: list[Fix] = []
    with path.open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            try:
                envelope = json.loads(line)
            except json.JSONDecodeError as error:
                raise ValueError(f"telemetry line {line_number}: invalid JSON: {error}") from error
            if not isinstance(envelope, dict) or envelope.get("schema") != TELEMETRY_SCHEMA:
                raise ValueError(f"telemetry line {line_number}: invalid schema")
            message = envelope.get("gpsd")
            if not isinstance(message, dict) or message.get("class") != "TPV":
                continue
            mode = optional_int(message.get("mode"))
            lat = optional_float(message.get("lat"))
            lon = optional_float(message.get("lon"))
            if (
                mode is None
                or mode not in (2, 3)
                or mode < min_mode
                or lat is None
                or lon is None
                or not valid_coordinates(lat, lon)
            ):
                continue
            altitude, altitude_reference = select_altitude(message)
            if min_mode >= 3 and altitude is None:
                continue
            received_at = envelope.get("received_at_utc")
            gps_time = message.get("time", "")
            selected_time = received_at if time_source == "received" else gps_time
            if not isinstance(selected_time, str) or not selected_time:
                continue
            try:
                timestamp = parse_iso(selected_time)
            except ValueError:
                continue
            fixes.append(
                Fix(
                    timestamp=timestamp,
                    received_at_utc=str(received_at or ""),
                    gps_time=str(gps_time or ""),
                    lat=lat,
                    lon=lon,
                    altitude=altitude,
                    altitude_reference=altitude_reference,
                    mode=mode,
                    epx=optional_float(message.get("epx")),
                    epy=optional_float(message.get("epy")),
                    epv=optional_float(message.get("epv")),
                )
            )
    fixes.sort(key=lambda item: item.timestamp)
    if not fixes:
        raise ValueError(f"no mode-{min_mode} fixes with usable timestamps were found")
    return fixes


def load_hops(path: Path | None) -> list[Hop]:
    """Load and chronologically order the optional channel-hop history."""
    if path is None:
        return []
    hops: list[Hop] = []
    with path.open("r", encoding="utf-8", newline="") as handle:
        for line_number, row in enumerate(csv.DictReader(handle), start=2):
            timestamp = row.get("timestamp_utc", "")
            frequency = optional_int(row.get("frequency_mhz"))
            if not timestamp or frequency is None or frequency <= 0:
                raise ValueError(f"channel log line {line_number}: invalid timestamp or frequency")
            try:
                parsed_timestamp = parse_iso(timestamp)
            except ValueError as error:
                raise ValueError(
                    f"channel log line {line_number}: invalid timestamp: {error}"
                ) from error
            hops.append(Hop(parsed_timestamp, frequency))
    hops.sort(key=lambda item: item.timestamp)
    if not hops:
        raise ValueError("channel log contains no hops")
    return hops


def extract_wireless(pcapng: Path, tshark: str) -> list[dict[str, Any]]:
    """Stream beacon and probe-response observations from PCAPNG through TShark."""
    command = [
        tshark,
        "-r",
        str(pcapng),
        "-Y",
        "wlan.fc.type_subtype == 8 || wlan.fc.type_subtype == 5",
        "-T",
        "fields",
        "-E",
        "header=y",
        "-E",
        "separator=,",
        "-E",
        "quote=d",
        "-E",
        "occurrence=f",
    ]
    for field in TSHARK_FIELDS:
        command.extend(("-e", field))
    observations: list[dict[str, Any]] = []
    # Stream stdout so a long capture does not exist twice in memory as both
    # raw CSV text and parsed observations. A disk-backed stderr avoids a pipe
    # deadlock if TShark emits a large warning stream.
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as stderr:
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=stderr,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if process.stdout is None:  # pragma: no cover - guaranteed by PIPE
            process.kill()
            raise RuntimeError("TShark stdout pipe was not created")
        try:
            reader = csv.DictReader(process.stdout)
            if reader.fieldnames is None:
                raise ValueError("TShark returned no field header")
            for row in reader:
                timestamp = optional_float(row.get("frame.time_epoch"))
                if timestamp is None:
                    continue
                observations.append(
                    {
                        "frame_number": row.get("frame.number", ""),
                        "timestamp": timestamp,
                        "frame_subtype": row.get("wlan.fc.type_subtype", ""),
                        "bssid": normalize_mac(row.get("wlan.bssid")),
                        "transmitter": normalize_mac(row.get("wlan.ta")),
                        "ssid": row.get("wlan.ssid", ""),
                        "frequency_mhz": optional_int(
                            row.get("radiotap.channel.freq")
                        ),
                        "rssi_dbm": optional_float(
                            row.get("radiotap.dbm_antsignal")
                        ),
                    }
                )
        except Exception:
            process.kill()
            process.wait()
            raise
        finally:
            process.stdout.close()
        return_code = process.wait()
        if return_code != 0:
            stderr.seek(0)
            detail = stderr.read().strip()
            raise RuntimeError(f"TShark extraction failed: {detail or 'unknown error'}")
    observations.sort(key=lambda item: (item["timestamp"], optional_int(item["frame_number"]) or 0))
    if not observations:
        raise ValueError("no beacon or probe-response observations were extracted")
    return observations


def interpolate_optional(first: float | None, second: float | None, ratio: float) -> float | None:
    """Interpolate optional measurements, falling back to either available value."""
    if first is not None and second is not None:
        return first + (second - first) * ratio
    return first if first is not None else second


def fix_payload(fix: Fix, method: str, delta: float) -> dict[str, Any]:
    """Convert one matched fix into normalized merge fields."""
    return {
        "telemetry_match": True,
        "match_method": method,
        "telemetry_delta_seconds": delta,
        "telemetry_span_seconds": 0.0,
        "latitude": fix.lat,
        "longitude": fix.lon,
        "altitude_m": fix.altitude,
        "altitude_reference": fix.altitude_reference,
        "gps_mode": fix.mode,
        "gps_time": fix.gps_time,
        "gps_received_before_utc": fix.received_at_utc,
        "gps_received_after_utc": fix.received_at_utc,
        "gps_epx_m": fix.epx,
        "gps_epy_m": fix.epy,
        "gps_epv_m": fix.epv,
    }


def match_fix(timestamp: float, fixes: list[Fix], max_delta: float) -> dict[str, Any]:
    """Match a packet time to an exact, interpolated, nearest, or absent GPS fix."""
    index = _timestamp_index(fixes, timestamp)
    before = fixes[index - 1] if index > 0 else None
    after = fixes[index] if index < len(fixes) else None

    if after is not None and after.timestamp == timestamp:
        return fix_payload(after, "exact", 0.0)

    if before is not None and after is not None:
        before_delta = timestamp - before.timestamp
        after_delta = after.timestamp - timestamp
        if before_delta <= max_delta and after_delta <= max_delta:
            span = after.timestamp - before.timestamp
            ratio = before_delta / span if span else 0.0
            altitude_reference = (
                before.altitude_reference
                if before.altitude_reference == after.altitude_reference
                else before.altitude_reference or after.altitude_reference
            )
            return {
                "telemetry_match": True,
                "match_method": "interpolated",
                "telemetry_delta_seconds": min(before_delta, after_delta),
                "telemetry_span_seconds": span,
                "latitude": before.lat + (after.lat - before.lat) * ratio,
                "longitude": before.lon + (after.lon - before.lon) * ratio,
                "altitude_m": interpolate_optional(before.altitude, after.altitude, ratio),
                "altitude_reference": altitude_reference,
                "gps_mode": min(before.mode, after.mode),
                "gps_time": before.gps_time,
                "gps_received_before_utc": before.received_at_utc,
                "gps_received_after_utc": after.received_at_utc,
                "gps_epx_m": interpolate_optional(before.epx, after.epx, ratio),
                "gps_epy_m": interpolate_optional(before.epy, after.epy, ratio),
                "gps_epv_m": interpolate_optional(before.epv, after.epv, ratio),
            }

    candidates = [fix for fix in (before, after) if fix is not None]
    if candidates:
        nearest = min(candidates, key=lambda fix: abs(timestamp - fix.timestamp))
        delta = abs(timestamp - nearest.timestamp)
        if delta <= max_delta:
            return fix_payload(nearest, "nearest", delta)

    return {
        "telemetry_match": False,
        "match_method": "unmatched",
        "telemetry_delta_seconds": None,
        "telemetry_span_seconds": None,
        "latitude": None,
        "longitude": None,
        "altitude_m": None,
        "altitude_reference": "",
        "gps_mode": None,
        "gps_time": "",
        "gps_received_before_utc": before.received_at_utc if before else "",
        "gps_received_after_utc": after.received_at_utc if after else "",
        "gps_epx_m": None,
        "gps_epy_m": None,
        "gps_epv_m": None,
    }


def match_hop(timestamp: float, hops: list[Hop]) -> tuple[int | None, float | None]:
    """Return the most recent planned frequency and its age at packet time."""
    if not hops:
        return None, None
    index = _timestamp_index(hops, timestamp, right=True) - 1
    if index < 0:
        return None, None
    hop = hops[index]
    return hop.frequency_mhz, timestamp - hop.timestamp


def merge_observations(
    observations: Iterable[dict[str, Any]],
    fixes: list[Fix],
    hops: list[Hop],
    max_delta: float,
    flight_id: str,
) -> list[dict[str, str]]:
    """Fuse wireless observations with GPS and channel history into output rows."""
    rows: list[dict[str, str]] = []
    for observation in observations:
        timestamp = float(observation["timestamp"])
        matched = match_fix(timestamp, fixes, max_delta)
        planned_frequency, channel_age = match_hop(timestamp, hops)
        actual_frequency = observation.get("frequency_mhz")
        rssi = observation.get("rssi_dbm")
        flags: list[str] = []
        if not observation.get("bssid"):
            flags.append("missing_bssid")
        if rssi is None:
            flags.append("missing_rssi")
        if actual_frequency is None:
            flags.append("missing_frequency")
        if not matched["telemetry_match"]:
            flags.append("no_telemetry_match")
        if planned_frequency is None and hops:
            flags.append("no_channel_plan_match")
        channel_matches = (
            planned_frequency is not None
            and actual_frequency is not None
            and planned_frequency == actual_frequency
        )
        if planned_frequency is not None and actual_frequency is not None and not channel_matches:
            flags.append("channel_frequency_mismatch")
        usable = not flags or all(flag == "channel_frequency_mismatch" for flag in flags)

        row = {
            "schema": OBSERVATION_SCHEMA,
            "flight_id": flight_id,
            "frame_number": str(observation.get("frame_number", "")),
            "packet_time_epoch": compact_float(timestamp, 6),
            "packet_time_utc": epoch_to_utc(timestamp),
            "frame_subtype": str(observation.get("frame_subtype", "")),
            "bssid": str(observation.get("bssid", "")),
            "transmitter": str(observation.get("transmitter", "")),
            "ssid": str(observation.get("ssid", "")),
            "frequency_mhz": str(actual_frequency or ""),
            "rssi_dbm": compact_float(rssi, 2),
            "channel_plan_frequency_mhz": str(planned_frequency or ""),
            "channel_plan_age_seconds": compact_float(channel_age, 3),
            "channel_plan_match": "true" if channel_matches else "false",
            "telemetry_match": "true" if matched["telemetry_match"] else "false",
            "match_method": str(matched["match_method"]),
            "telemetry_delta_seconds": compact_float(matched["telemetry_delta_seconds"], 3),
            "telemetry_span_seconds": compact_float(matched["telemetry_span_seconds"], 3),
            "latitude": compact_float(matched["latitude"], 8),
            "longitude": compact_float(matched["longitude"], 8),
            "altitude_m": compact_float(matched["altitude_m"], 3),
            "altitude_reference": str(matched["altitude_reference"]),
            "gps_mode": str(matched["gps_mode"] or ""),
            "gps_time": str(matched["gps_time"]),
            "gps_received_before_utc": str(matched["gps_received_before_utc"]),
            "gps_received_after_utc": str(matched["gps_received_after_utc"]),
            "gps_epx_m": compact_float(matched["gps_epx_m"], 3),
            "gps_epy_m": compact_float(matched["gps_epy_m"], 3),
            "gps_epv_m": compact_float(matched["gps_epv_m"], 3),
            "usable": "true" if usable else "false",
            "quality_flags": ";".join(flags),
        }
        rows.append(row)
    return rows


def output_statistics(rows: list[dict[str, str]]) -> dict[str, Any]:
    """Summarize output quality and usable-observation coverage."""
    total = len(rows)
    usable = sum(row["usable"] == "true" for row in rows)
    telemetry_matches = sum(row["telemetry_match"] == "true" for row in rows)
    rssi_records = sum(bool(row["rssi_dbm"]) for row in rows)
    channel_matches = sum(row["channel_plan_match"] == "true" for row in rows)
    return {
        "total_observations": total,
        "usable_observations": usable,
        "usable_rate": usable / total if total else 0.0,
        "telemetry_matches": telemetry_matches,
        "rssi_records": rssi_records,
        "channel_plan_matches": channel_matches,
    }


def atomic_output_path(path: Path) -> Path:
    """Return a temporary sibling path while enforcing overwrite protection."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        raise FileExistsError(f"refusing to overwrite existing output: {path}")
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    if temporary.exists():
        raise FileExistsError(f"temporary output already exists: {temporary}")
    return temporary


def write_outputs(
    rows: list[dict[str, str]],
    csv_path: Path,
    geojson_path: Path,
    flight_id: str,
    source_names: dict[str, str],
    min_usable_rate: float | None = None,
) -> dict[str, Any]:
    """Write and validate CSV and GeoJSON as an all-or-nothing output pair."""
    csv_temp = atomic_output_path(csv_path)
    geojson_temp = atomic_output_path(geojson_path)
    try:
        with csv_temp.open("x", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS, lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
            handle.flush()
            os.fsync(handle.fileno())

        features = []
        for row in rows:
            latitude = optional_float(row["latitude"])
            longitude = optional_float(row["longitude"])
            altitude = optional_float(row["altitude_m"])
            geometry = None
            if latitude is not None and longitude is not None:
                coordinates: list[float] = [longitude, latitude]
                if altitude is not None:
                    coordinates.append(altitude)
                geometry = {"type": "Point", "coordinates": coordinates}
            properties = {
                key: value
                for key, value in row.items()
                if key not in ("latitude", "longitude")
            }
            features.append(
                {
                    "type": "Feature",
                    "id": row["frame_number"],
                    "geometry": geometry,
                    "properties": properties,
                }
            )

        document = {
            "type": "FeatureCollection",
            "schema": OBSERVATION_SCHEMA,
            "flight_id": flight_id,
            "sources": source_names,
            "statistics": output_statistics(rows),
            "features": features,
        }
        with geojson_temp.open("x", encoding="utf-8", newline="\n") as handle:
            json.dump(document, handle, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())

        # Validate the complete temporary pair before publishing either file.
        # This keeps a failed quality gate from leaving outputs that block a
        # corrected rerun through the overwrite protection.
        statistics = validate_outputs(
            csv_temp,
            geojson_temp,
            min_usable_rate if min_usable_rate is not None else 0.0,
        )
        os.replace(csv_temp, csv_path)
        try:
            os.replace(geojson_temp, geojson_path)
        except Exception:
            # The output names were confirmed absent before publication, so
            # removing our just-published CSV safely restores pair atomicity.
            csv_path.unlink(missing_ok=True)
            raise
        return statistics
    except Exception:
        for temporary in (csv_temp, geojson_temp):
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass
        raise


def validate_outputs(csv_path: Path, geojson_path: Path, min_usable_rate: float) -> dict[str, Any]:
    """Cross-check CSV and GeoJSON structure, counts, coordinates, and quality."""
    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames != list(CSV_FIELDS):
            missing = [field for field in CSV_FIELDS if field not in (reader.fieldnames or [])]
            detail = f"; missing: {', '.join(missing)}" if missing else ""
            raise ValueError(f"merged CSV columns are invalid{detail}")
        rows = list(reader)
    if not rows:
        raise ValueError("merged CSV contains no observations")

    for line_number, row in enumerate(rows, start=2):
        if row.get("schema") != OBSERVATION_SCHEMA:
            raise ValueError(f"CSV line {line_number}: invalid schema")
        if row.get("usable") == "true":
            lat = optional_float(row.get("latitude"))
            lon = optional_float(row.get("longitude"))
            rssi = optional_float(row.get("rssi_dbm"))
            if lat is None or lon is None or rssi is None:
                raise ValueError(f"CSV line {line_number}: usable record lacks coordinates or RSSI")
            if not -90 <= lat <= 90 or not -180 <= lon <= 180:
                raise ValueError(f"CSV line {line_number}: coordinates are out of range")

    with geojson_path.open("r", encoding="utf-8") as handle:
        geojson = json.load(handle)
    if geojson.get("type") != "FeatureCollection" or geojson.get("schema") != OBSERVATION_SCHEMA:
        raise ValueError("invalid GeoJSON document or schema")
    features = geojson.get("features")
    if not isinstance(features, list) or len(features) != len(rows):
        raise ValueError("CSV and GeoJSON observation counts differ")

    # Count equality alone can hide a mismatched or partially replaced pair.
    # Verify stable identifiers, schema, and geometry for every observation.
    for index, (row, feature) in enumerate(zip(rows, features), start=1):
        if not isinstance(feature, dict) or feature.get("type") != "Feature":
            raise ValueError(f"GeoJSON feature {index}: invalid feature")
        if str(feature.get("id", "")) != row["frame_number"]:
            raise ValueError(f"GeoJSON feature {index}: frame identity differs from CSV")
        properties = feature.get("properties")
        if not isinstance(properties, dict) or properties.get("schema") != row["schema"]:
            raise ValueError(f"GeoJSON feature {index}: properties are invalid")
        latitude = optional_float(row["latitude"])
        longitude = optional_float(row["longitude"])
        geometry = feature.get("geometry")
        if latitude is None or longitude is None:
            if geometry is not None:
                raise ValueError(f"GeoJSON feature {index}: unmatched row has geometry")
            continue
        if not isinstance(geometry, dict) or geometry.get("type") != "Point":
            raise ValueError(f"GeoJSON feature {index}: point geometry is missing")
        coordinates = geometry.get("coordinates")
        if (
            not isinstance(coordinates, list)
            or len(coordinates) not in (2, 3)
            or optional_float(coordinates[0]) != longitude
            or optional_float(coordinates[1]) != latitude
        ):
            raise ValueError(f"GeoJSON feature {index}: coordinates differ from CSV")

    statistics = output_statistics(rows)
    if statistics["usable_rate"] < min_usable_rate:
        raise ValueError(
            f"usable observation rate {statistics['usable_rate']:.3f} is below {min_usable_rate:.3f}"
        )
    return statistics


def merge_command(args: argparse.Namespace) -> int:
    """Execute extraction, telemetry fusion, publication, and validation."""
    try:
        pcapng = Path(args.pcapng)
        telemetry = Path(args.telemetry)
        channels = Path(args.channels) if args.channels else None
        csv_output = Path(args.csv_output)
        geojson_output = Path(args.geojson_output)
        flight_id = args.flight_id or pcapng.stem
        fixes = load_fixes(telemetry, args.min_mode, args.telemetry_time_source)
        hops = load_hops(channels)
        wireless = extract_wireless(pcapng, args.tshark)
        rows = merge_observations(wireless, fixes, hops, args.max_time_delta, flight_id)
        source_names = {
            "pcapng": pcapng.name,
            "telemetry": telemetry.name,
            "channels": channels.name if channels else "",
            "telemetry_time_source": args.telemetry_time_source,
        }
        statistics = write_outputs(
            rows,
            csv_output,
            geojson_output,
            flight_id,
            source_names,
            min_usable_rate=args.min_usable_rate,
        )
    except (OSError, ValueError, RuntimeError) as error:
        print(f"Flight merge failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps(statistics, separators=(",", ":"), sort_keys=True))
    return 0


def validate_command(args: argparse.Namespace) -> int:
    """Validate existing merged outputs and print a JSON summary."""
    try:
        statistics = validate_outputs(
            Path(args.csv_input), Path(args.geojson_input), args.min_usable_rate
        )
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(f"Merged-output validation failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps(statistics, separators=(",", ":"), sort_keys=True))
    return 0


def positive_float(value: str) -> float:
    """Parse an argparse value that must be a positive finite number."""
    result = float(value)
    if not math.isfinite(result) or result <= 0:
        raise argparse.ArgumentTypeError("must be a positive finite number")
    return result


def rate(value: str) -> float:
    """Parse an argparse fraction constrained from zero through one."""
    result = float(value)
    if not math.isfinite(result) or not 0 <= result <= 1:
        raise argparse.ArgumentTypeError("must be between 0 and 1")
    return result


def min_mode(value: str) -> int:
    """Parse the minimum GPS fix mode, restricted to GPSD modes 2 and 3."""
    result = int(value)
    if result not in (2, 3):
        raise argparse.ArgumentTypeError("must be 2 or 3")
    return result


def build_parser() -> argparse.ArgumentParser:
    """Build merge and validation subcommands for the flight-processing CLI."""
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    merge_parser = subparsers.add_parser("merge", help="merge a completed flight")
    merge_parser.add_argument("--pcapng", required=True)
    merge_parser.add_argument("--telemetry", required=True)
    merge_parser.add_argument("--channels")
    merge_parser.add_argument("--csv-output", required=True)
    merge_parser.add_argument("--geojson-output", required=True)
    merge_parser.add_argument("--flight-id")
    merge_parser.add_argument("--tshark", default="tshark")
    merge_parser.add_argument("--min-mode", type=min_mode, default=3)
    merge_parser.add_argument("--telemetry-time-source", choices=("received", "gps"), default="received")
    merge_parser.add_argument("--max-time-delta", type=positive_float, default=2.0)
    merge_parser.add_argument("--min-usable-rate", type=rate, default=0.95)
    merge_parser.set_defaults(handler=merge_command)

    validate_parser = subparsers.add_parser("validate", help="validate merged outputs")
    validate_parser.add_argument("--csv-input", required=True)
    validate_parser.add_argument("--geojson-input", required=True)
    validate_parser.add_argument("--min-usable-rate", type=rate, default=0.95)
    validate_parser.set_defaults(handler=validate_command)
    return parser


def main() -> int:
    """Parse arguments and dispatch the selected merge operation."""
    args = build_parser().parse_args()
    return args.handler(args)


if __name__ == "__main__":
    raise SystemExit(main())

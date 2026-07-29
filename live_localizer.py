#!/usr/bin/env python3
"""Fuse live Wi-Fi RSSI observations with GPS telemetry and estimate node locations."""

from __future__ import annotations

import argparse
from collections import deque
import csv
from dataclasses import dataclass, field
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import os
from pathlib import Path
import signal
import statistics
import sys
import threading
import time
from typing import Any, Callable
from urllib.parse import urlsplit

import merge_flight


SCHEMA = "skycipher.live.v1"
EARTH_RADIUS_M = 6_371_008.8
HIDDEN_SSID_VALUES = {"", "<missing>", "<hidden>", "<length: 0>"}
TSHARK_LIVE_FIELDS = (
    "frame.number",
    "frame.time_epoch",
    "wlan.fc.type_subtype",
    "wlan.bssid",
    "wlan.ta",
    "wlan.ssid",
    "radiotap.channel.freq",
    "radiotap.dbm_antsignal",
)


def utc_now() -> str:
    """Return the current UTC time in millisecond-resolution ISO 8601 form."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace(
        "+00:00", "Z"
    )


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    """Durably replace a JSON state file without exposing partial content."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, separators=(",", ":"), ensure_ascii=False)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def optional_float(value: Any) -> float | None:
    """Delegate finite optional-float parsing to the merger's shared rules."""
    return merge_flight.optional_float(value)


def optional_int(value: Any) -> int | None:
    """Delegate exact optional-integer parsing to the merger's shared rules."""
    return merge_flight.optional_int(value)


def clean_first(value: Any) -> str:
    """Return the first TShark occurrence while preserving an ordinary SSID."""
    if value is None:
        return ""
    return str(value).strip()


def normalize_bssid(value: Any) -> str:
    """Normalize the first TShark BSSID occurrence as a unicast MAC address."""
    return merge_flight.normalize_mac(clean_first(value))


def parse_live_row(row: dict[str, str]) -> dict[str, Any] | None:
    """Parse one TShark TSV row into a usable management-frame observation."""
    timestamp = optional_float(row.get("frame.time_epoch"))
    rssi = optional_float(row.get("radiotap.dbm_antsignal"))
    frequency = optional_int(row.get("radiotap.channel.freq"))
    bssid = normalize_bssid(row.get("wlan.bssid"))
    if (
        timestamp is None
        or rssi is None
        or frequency is None
        or frequency <= 0
        or not bssid
    ):
        return None
    subtype = clean_first(row.get("wlan.fc.type_subtype"))
    if subtype not in {"5", "8", "0x0005", "0x0008"}:
        return None
    ssid = clean_first(row.get("wlan.ssid"))
    if ssid.lower() in HIDDEN_SSID_VALUES:
        ssid = ""
    return {
        "frame_number": clean_first(row.get("frame.number")),
        "timestamp": timestamp,
        "frame_subtype": subtype,
        "bssid": bssid,
        "transmitter": normalize_bssid(row.get("wlan.ta")),
        "ssid": ssid,
        "frequency_mhz": frequency,
        "rssi_dbm": rssi,
    }


def select_altitude(message: dict[str, Any]) -> tuple[float | None, str]:
    """Select altitude using the same preference order as post-flight merging."""
    return merge_flight.select_altitude(message)


def parse_fix_envelope(envelope: dict[str, Any], min_mode: int) -> merge_flight.Fix | None:
    """Convert a valid telemetry envelope into a timestamped localization fix."""
    if envelope.get("schema") != merge_flight.TELEMETRY_SCHEMA:
        return None
    message = envelope.get("gpsd")
    if not isinstance(message, dict) or message.get("class") != "TPV":
        return None
    mode = optional_int(message.get("mode"))
    lat = optional_float(message.get("lat"))
    lon = optional_float(message.get("lon"))
    received_at = envelope.get("received_at_utc")
    if (
        mode is None
        or mode not in (2, 3)
        or mode < min_mode
        or lat is None
        or lon is None
        or not merge_flight.valid_coordinates(lat, lon)
    ):
        return None
    if not isinstance(received_at, str) or not received_at:
        return None
    altitude, altitude_reference = select_altitude(message)
    if min_mode >= 3 and altitude is None:
        return None
    try:
        timestamp = merge_flight.parse_iso(received_at)
    except ValueError:
        return None
    return merge_flight.Fix(
        timestamp=timestamp,
        received_at_utc=received_at,
        gps_time=str(message.get("time", "") or ""),
        lat=lat,
        lon=lon,
        altitude=altitude,
        altitude_reference=altitude_reference,
        mode=mode,
        epx=optional_float(message.get("epx")),
        epy=optional_float(message.get("epy")),
        epv=optional_float(message.get("epv")),
    )


@dataclass(frozen=True)
class EstimatorConfig:
    cell_size_m: float = 5.0
    min_cells: int = 8
    min_minor_span_m: float = 15.0
    minimum_distance_m: float = 5.0
    assumed_node_altitude_m: float | None = None
    confidence_target_m: float = 10.0
    max_cell_samples: int = 40
    max_estimator_cells: int = 160


@dataclass
class CellAggregate:
    samples: deque[tuple[float, float, float | None, float, float | None]]

    @classmethod
    def create(cls, maximum: int) -> "CellAggregate":
        """Create a cell aggregate with a bounded sample history."""
        return cls(samples=deque(maxlen=maximum))

    def add(
        self,
        x: float,
        y: float,
        altitude: float | None,
        rssi: float,
        gps_error: float | None,
    ) -> None:
        """Add one positioned RSSI sample to this spatial cell."""
        self.samples.append((x, y, altitude, rssi, gps_error))

    def summary(self) -> tuple[float, float, float | None, float, float | None]:
        """Reduce cell samples to mean position and median radio/GPS values."""
        x = statistics.fmean(sample[0] for sample in self.samples)
        y = statistics.fmean(sample[1] for sample in self.samples)
        altitudes = [sample[2] for sample in self.samples if sample[2] is not None]
        altitude = statistics.median(altitudes) if altitudes else None
        rssi = statistics.median(sample[3] for sample in self.samples)
        errors = [sample[4] for sample in self.samples if sample[4] is not None]
        gps_error = statistics.median(errors) if errors else None
        return x, y, altitude, rssi, gps_error


@dataclass
class NodeTracker:
    bssid: str
    cell_size_m: float
    max_cell_samples: int
    cells: dict[tuple[int, int], CellAggregate] = field(default_factory=dict)
    ssid: str = ""
    frequencies: dict[int, int] = field(default_factory=dict)
    sample_count: int = 0
    first_seen_epoch: float = 0.0
    last_seen_epoch: float = 0.0
    last_rssi_dbm: float | None = None
    strongest_rssi_dbm: float | None = None
    dirty: bool = True
    last_estimated_monotonic: float = 0.0
    estimate: dict[str, Any] | None = None

    def add(
        self,
        observation: dict[str, Any],
        x: float,
        y: float,
        altitude: float | None,
        gps_error: float | None,
    ) -> None:
        """Update node metadata and its bounded aggregate for the sample's cell."""
        timestamp = float(observation["timestamp"])
        rssi = float(observation["rssi_dbm"])
        if self.sample_count == 0:
            self.first_seen_epoch = timestamp
        self.last_seen_epoch = timestamp
        self.sample_count += 1
        self.last_rssi_dbm = rssi
        if self.strongest_rssi_dbm is None or rssi > self.strongest_rssi_dbm:
            self.strongest_rssi_dbm = rssi
        ssid = str(observation.get("ssid", ""))
        if ssid:
            self.ssid = ssid
        frequency = int(observation["frequency_mhz"])
        self.frequencies[frequency] = self.frequencies.get(frequency, 0) + 1
        key = (math.floor(x / self.cell_size_m), math.floor(y / self.cell_size_m))
        cell = self.cells.get(key)
        if cell is None:
            cell = CellAggregate.create(self.max_cell_samples)
            self.cells[key] = cell
        cell.add(x, y, altitude, rssi, gps_error)
        self.dirty = True

    def summarized_points(
        self,
    ) -> tuple[
        list[tuple[float, float, float | None, float, float]],
        list[float],
    ]:
        """Return per-cell estimator points and the available GPS error values."""
        points: list[tuple[float, float, float | None, float, float]] = []
        gps_errors: list[float] = []
        for cell in self.cells.values():
            x, y, altitude, rssi, gps_error = cell.summary()
            error = gps_error if gps_error is not None else 8.0
            weight = 1.0 / (1.0 + (error / 10.0) ** 2)
            points.append((x, y, altitude, rssi, weight))
            if gps_error is not None:
                gps_errors.append(abs(gps_error))
        return points, gps_errors

    def points(self) -> list[tuple[float, float, float | None, float, float]]:
        """Return only the summarized estimator points for this node."""
        return self.summarized_points()[0]


def weighted_mean(values: list[float], weights: list[float]) -> float:
    """Calculate a weighted arithmetic mean for parallel value and weight lists."""
    total = sum(weights)
    return sum(value * weight for value, weight in zip(values, weights)) / total


def geometry_spans(
    points: list[tuple[float, float, float | None, float, float]],
) -> tuple[float, float]:
    """Estimate major and minor spatial spans from weighted sample covariance."""
    weights = [point[4] for point in points]
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    mean_x = weighted_mean(xs, weights)
    mean_y = weighted_mean(ys, weights)
    total = sum(weights)
    var_x = sum(weight * (x - mean_x) ** 2 for x, weight in zip(xs, weights)) / total
    var_y = sum(weight * (y - mean_y) ** 2 for y, weight in zip(ys, weights)) / total
    covariance = sum(
        weight * (x - mean_x) * (y - mean_y)
        for x, y, weight in zip(xs, ys, weights)
    ) / total
    trace = var_x + var_y
    discriminant = math.sqrt(max(0.0, (var_x - var_y) ** 2 + 4.0 * covariance**2))
    major = max(0.0, (trace + discriminant) / 2.0)
    minor = max(0.0, (trace - discriminant) / 2.0)
    return 4.0 * math.sqrt(major), 4.0 * math.sqrt(minor)


def preliminary_centroid(
    points: list[tuple[float, float, float | None, float, float]],
) -> tuple[float, float]:
    """Estimate an initial node center biased toward stronger observations."""
    strongest = max(point[3] for point in points)
    weights = [point[4] * math.exp((point[3] - strongest) / 6.0) for point in points]
    return (
        weighted_mean([point[0] for point in points], weights),
        weighted_mean([point[1] for point in points], weights),
    )


def candidate_score(
    points: list[tuple[float, float, float | None, float, float]],
    candidate_x: float,
    candidate_y: float,
    config: EstimatorConfig,
) -> tuple[float, float, float]:
    """Score one candidate location with a robust fitted log-distance model."""
    log_distances: list[float] = []
    rssis: list[float] = []
    weights: list[float] = []
    for x, y, altitude, rssi, weight in points:
        horizontal_squared = (x - candidate_x) ** 2 + (y - candidate_y) ** 2
        vertical = 0.0
        if config.assumed_node_altitude_m is not None and altitude is not None:
            vertical = altitude - config.assumed_node_altitude_m
        distance = max(config.minimum_distance_m, math.sqrt(horizontal_squared + vertical**2))
        log_distances.append(math.log10(distance))
        rssis.append(rssi)
        weights.append(weight)

    mean_log = weighted_mean(log_distances, weights)
    mean_rssi = weighted_mean(rssis, weights)
    denominator = sum(
        weight * (distance - mean_log) ** 2
        for distance, weight in zip(log_distances, weights)
    )
    if denominator <= 1e-9:
        return math.inf, 0.0, 0.0
    slope = sum(
        weight * (distance - mean_log) * (rssi - mean_rssi)
        for distance, rssi, weight in zip(log_distances, rssis, weights)
    ) / denominator
    slope = min(-5.0, max(-60.0, slope))
    intercept = weighted_mean(
        [rssi - slope * distance for rssi, distance in zip(rssis, log_distances)], weights
    )

    huber_delta = 4.0
    loss = 0.0
    total_weight = sum(weights)
    for distance, rssi, weight in zip(log_distances, rssis, weights):
        residual = abs(rssi - (intercept + slope * distance))
        if residual <= huber_delta:
            loss += weight * 0.5 * residual**2
        else:
            loss += weight * huber_delta * (residual - 0.5 * huber_delta)
    robust_rms = math.sqrt(2.0 * loss / total_weight)
    return robust_rms, intercept, -slope / 10.0


def grid_values(low: float, high: float, count: int) -> list[float]:
    """Generate evenly spaced inclusive coordinates for grid search."""
    if count <= 1 or high <= low:
        return [(low + high) / 2.0]
    step = (high - low) / (count - 1)
    return [low + index * step for index in range(count)]


def search_grid(
    points: list[tuple[float, float, float | None, float, float]],
    x_values: list[float],
    y_values: list[float],
    config: EstimatorConfig,
) -> tuple[float, float, float, float, float]:
    """Search candidate coordinates and return the lowest-cost fitted model."""
    best = (math.inf, 0.0, 0.0, 0.0, 0.0)
    for x in x_values:
        for y in y_values:
            score, intercept, exponent = candidate_score(points, x, y, config)
            if score < best[0]:
                best = (score, x, y, intercept, exponent)
    return best


def estimate_node(tracker: NodeTracker, config: EstimatorConfig) -> dict[str, Any]:
    """Estimate node position, model quality, geometry state, and confidence."""
    all_points, gps_errors = tracker.summarized_points()
    points = all_points
    if len(all_points) > config.max_estimator_cells:
        strongest_count = max(1, config.max_estimator_cells // 4)
        strongest = sorted(all_points, key=lambda point: point[3], reverse=True)[:strongest_count]
        strongest_ids = {id(point) for point in strongest}
        spatial = sorted(
            (point for point in all_points if id(point) not in strongest_ids),
            key=lambda point: (point[0], point[1]),
        )
        remaining_slots = config.max_estimator_cells - len(strongest)
        distributed = [
            spatial[min(len(spatial) - 1, math.floor((index + 0.5) * len(spatial) / remaining_slots))]
            for index in range(remaining_slots)
        ]
        points = strongest + distributed
    major_span, minor_span = geometry_spans(points) if len(points) >= 2 else (0.0, 0.0)
    preliminary_x, preliminary_y = preliminary_centroid(points)
    base = {
        "x_m": preliminary_x,
        "y_m": preliminary_y,
        "method": "strongest_weighted_centroid",
        "confidence_radius_m": None,
        "residual_rms_db": None,
        "path_loss_exponent": None,
        "reference_rssi_dbm": None,
        "geometry_major_span_m": major_span,
        "geometry_minor_span_m": minor_span,
    }
    if len(points) < config.min_cells:
        return {
            **base,
            "status": "collecting",
            "reason": f"need {config.min_cells - len(points)} more spatial cells",
        }
    if minor_span < config.min_minor_span_m:
        return {
            **base,
            "status": "geometry_weak",
            "reason": "flight observations do not surround the node estimate",
        }

    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    span = max(max(xs) - min(xs), max(ys) - min(ys), config.cell_size_m * 4.0)
    margin = span * 0.25
    coarse_x = grid_values(min(xs) - margin, max(xs) + margin, 17)
    coarse_y = grid_values(min(ys) - margin, max(ys) + margin, 17)
    coarse = search_grid(points, coarse_x, coarse_y, config)
    coarse_step = max(
        (coarse_x[-1] - coarse_x[0]) / max(1, len(coarse_x) - 1),
        (coarse_y[-1] - coarse_y[0]) / max(1, len(coarse_y) - 1),
    )
    refine_radius = max(config.cell_size_m, coarse_step * 1.5)
    refine_x = grid_values(coarse[1] - refine_radius, coarse[1] + refine_radius, 13)
    refine_y = grid_values(coarse[2] - refine_radius, coarse[2] + refine_radius, 13)
    refined = search_grid(points, refine_x, refine_y, config)
    score, best_x, best_y, intercept, exponent = refined[:5]

    surface_candidates = [
        (candidate_score(points, x, y, config)[0], x, y)
        for x in grid_values(best_x - span / 2.0, best_x + span / 2.0, 17)
        for y in grid_values(best_y - span / 2.0, best_y + span / 2.0, 17)
    ]
    plausible_distances = sorted(
        math.hypot(x - best_x, y - best_y)
        for candidate_cost, x, y in surface_candidates
        if candidate_cost <= score + 1.0
    )
    surface_radius = (
        plausible_distances[math.floor(0.9 * (len(plausible_distances) - 1))]
        if plausible_distances
        else config.cell_size_m
    )
    distances = sorted(
        max(config.minimum_distance_m, math.hypot(point[0] - best_x, point[1] - best_y))
        for point in points
    )
    median_distance = statistics.median(distances)
    safe_exponent = max(0.5, exponent)
    model_radius = median_distance * (
        10.0 ** (min(score, 20.0) / (10.0 * safe_exponent)) - 1.0
    )
    gps_radius = statistics.median(gps_errors) if gps_errors else 8.0
    confidence = math.sqrt(surface_radius**2 + model_radius**2 + gps_radius**2)
    status = "estimate_ready" if confidence <= config.confidence_target_m else "converging"
    return {
        "x_m": best_x,
        "y_m": best_y,
        "method": "robust_log_distance_grid",
        "status": status,
        "reason": "" if status == "estimate_ready" else "confidence radius above target",
        "confidence_radius_m": confidence,
        "residual_rms_db": score,
        "path_loss_exponent": exponent,
        "reference_rssi_dbm": intercept,
        "geometry_major_span_m": major_span,
        "geometry_minor_span_m": minor_span,
    }


class LocalizerEngine:
    def __init__(
        self,
        flight_id: str,
        config: EstimatorConfig,
        max_gps_delta: float,
        max_nodes: int,
        ignored_bssids: set[str],
        history_output: Path,
    ) -> None:
        """Initialize bounded live state and create the append-only history file."""
        self.flight_id = flight_id
        self.config = config
        self.max_gps_delta = max_gps_delta
        self.max_nodes = max_nodes
        self.ignored_bssids = ignored_bssids
        self.history_output = history_output
        self.lock = threading.RLock()
        self.fixes: deque[merge_flight.Fix] = deque(maxlen=600)
        self.track: deque[dict[str, Any]] = deque(maxlen=1200)
        self.nodes: dict[str, NodeTracker] = {}
        self.pending: deque[tuple[float, dict[str, Any]]] = deque()
        self.origin_lat: float | None = None
        self.origin_lon: float | None = None
        self.status = "starting"
        self.started_at_utc = utc_now()
        self.last_fix: merge_flight.Fix | None = None
        self.total_rows = 0
        self.rate_limited_rows = 0
        self.accepted_observations = 0
        self.unmatched_observations = 0
        self.rejected_observations = 0
        self.last_error = ""
        self._history_records_since_sync = 0
        self._history_last_sync = time.monotonic()
        history_output.parent.mkdir(parents=True, exist_ok=True)
        self.history = history_output.open("x", encoding="utf-8", newline="\n")

    def close(self) -> None:
        """Flush, synchronize, and close the live observation history once."""
        with self.lock:
            if self.history.closed:
                return
            self.history.flush()
            os.fsync(self.history.fileno())
            self.history.close()

    def _sync_history_if_due(self) -> None:
        """Bound evidence loss without forcing a disk sync for every frame."""
        now = time.monotonic()
        if (
            self._history_records_since_sync < 100
            and now - self._history_last_sync < 1.0
        ):
            return
        self.history.flush()
        os.fsync(self.history.fileno())
        self._history_records_since_sync = 0
        self._history_last_sync = now

    def add_fix(self, fix: merge_flight.Fix) -> None:
        """Insert a GPS fix in timestamp order and extend the receiver track."""
        with self.lock:
            if self.fixes and fix.timestamp < self.fixes[-1].timestamp:
                combined = list(self.fixes) + [fix]
                combined.sort(key=lambda item: item.timestamp)
                self.fixes = deque(combined[-600:], maxlen=600)
            else:
                self.fixes.append(fix)
            self.last_fix = fix
            if not self.track or fix.timestamp - float(self.track[-1]["timestamp_epoch"]) >= 0.5:
                self.track.append(
                    {
                        "timestamp_epoch": fix.timestamp,
                        "latitude": fix.lat,
                        "longitude": fix.lon,
                        "altitude_m": fix.altitude,
                    }
                )

    def queue_observation(self, observation: dict[str, Any]) -> None:
        """Queue a wireless observation until sufficiently late GPS data arrives."""
        with self.lock:
            self.pending.append((time.monotonic(), observation))

    def note_input_row(self, rate_limited: bool = False) -> None:
        """Count an input row and whether per-BSSID rate limiting suppressed it."""
        with self.lock:
            self.total_rows += 1
            if rate_limited:
                self.rate_limited_rows += 1

    def process_pending(self, delay_seconds: float, flush: bool = False) -> None:
        """Process queued observations after the fusion delay or during final flush."""
        ready: list[dict[str, Any]] = []
        with self.lock:
            now = time.monotonic()
            while self.pending and (flush or now - self.pending[0][0] >= delay_seconds):
                ready.append(self.pending.popleft()[1])
        for observation in ready:
            self.process_observation(observation)

    def _set_origin(self, latitude: float, longitude: float) -> None:
        """Set the local tangent-plane origin once from the first accepted fix."""
        if self.origin_lat is None or self.origin_lon is None:
            self.origin_lat = latitude
            self.origin_lon = longitude

    def to_xy(self, latitude: float, longitude: float) -> tuple[float, float]:
        """Project latitude and longitude into local east/north meter offsets."""
        assert self.origin_lat is not None and self.origin_lon is not None
        x = (
            math.radians(longitude - self.origin_lon)
            * EARTH_RADIUS_M
            * math.cos(math.radians(self.origin_lat))
        )
        y = math.radians(latitude - self.origin_lat) * EARTH_RADIUS_M
        return x, y

    def to_latlon(self, x: float, y: float) -> tuple[float, float]:
        """Convert local meter offsets back to latitude and longitude."""
        assert self.origin_lat is not None and self.origin_lon is not None
        latitude = self.origin_lat + math.degrees(y / EARTH_RADIUS_M)
        longitude = self.origin_lon + math.degrees(
            x / (EARTH_RADIUS_M * math.cos(math.radians(self.origin_lat)))
        )
        return latitude, longitude

    def process_observation(self, observation: dict[str, Any]) -> None:
        """Fuse one observation with GPS, update its node, and append history."""
        with self.lock:
            reason = ""
            bssid = str(observation["bssid"])
            if bssid in self.ignored_bssids:
                reason = "ignored_bssid"
                self.rejected_observations += 1
                matched = None
            else:
                fixes = list(self.fixes)
                matched = merge_flight.match_fix(
                    float(observation["timestamp"]), fixes, self.max_gps_delta
                )
                if not matched["telemetry_match"]:
                    reason = "no_telemetry_match"
                    self.unmatched_observations += 1
                elif bssid not in self.nodes and len(self.nodes) >= self.max_nodes:
                    reason = "node_limit"
                    self.rejected_observations += 1

            accepted = not reason
            if accepted and matched is not None:
                latitude = float(matched["latitude"])
                longitude = float(matched["longitude"])
                self._set_origin(latitude, longitude)
                x, y = self.to_xy(latitude, longitude)
                epx = optional_float(matched.get("gps_epx_m"))
                epy = optional_float(matched.get("gps_epy_m"))
                gps_error = None
                if epx is not None or epy is not None:
                    gps_error = math.hypot(epx or 0.0, epy or 0.0)
                tracker = self.nodes.get(bssid)
                if tracker is None:
                    tracker = NodeTracker(
                        bssid=bssid,
                        cell_size_m=self.config.cell_size_m,
                        max_cell_samples=self.config.max_cell_samples,
                    )
                    self.nodes[bssid] = tracker
                tracker.add(
                    observation,
                    x,
                    y,
                    optional_float(matched.get("altitude_m")),
                    gps_error,
                )
                self.accepted_observations += 1

            history_record = {
                "schema": SCHEMA,
                "flight_id": self.flight_id,
                "recorded_at_utc": utc_now(),
                "accepted": accepted,
                "reason": reason,
                "observation": observation,
                "gps": matched if matched is not None else None,
            }
            self.history.write(
                json.dumps(history_record, separators=(",", ":"), ensure_ascii=False) + "\n"
            )
            self._history_records_since_sync += 1
            self._sync_history_if_due()

    def recompute_due(self, interval_seconds: float, force: bool = False) -> None:
        """Re-estimate dirty nodes whose calculation interval has elapsed."""
        now = time.monotonic()
        with self.lock:
            for tracker in self.nodes.values():
                if not tracker.dirty:
                    continue
                if not force and now - tracker.last_estimated_monotonic < interval_seconds:
                    continue
                tracker.estimate = estimate_node(tracker, self.config)
                tracker.last_estimated_monotonic = now
                tracker.dirty = False

    def snapshot(self) -> dict[str, Any]:
        """Build a thread-safe dashboard snapshot of receiver and node state."""
        with self.lock:
            node_rows: list[dict[str, Any]] = []
            for tracker in self.nodes.values():
                estimate = tracker.estimate or estimate_node(tracker, self.config)
                latitude = None
                longitude = None
                if self.origin_lat is not None and self.origin_lon is not None:
                    latitude, longitude = self.to_latlon(estimate["x_m"], estimate["y_m"])
                frequency = (
                    max(tracker.frequencies, key=tracker.frequencies.get)
                    if tracker.frequencies
                    else None
                )
                node_rows.append(
                    {
                        "bssid": tracker.bssid,
                        "ssid": tracker.ssid,
                        "hidden": not bool(tracker.ssid),
                        "frequency_mhz": frequency,
                        "last_rssi_dbm": tracker.last_rssi_dbm,
                        "strongest_rssi_dbm": tracker.strongest_rssi_dbm,
                        "sample_count": tracker.sample_count,
                        "spatial_cells": len(tracker.cells),
                        "first_seen_utc": merge_flight.epoch_to_utc(tracker.first_seen_epoch),
                        "last_seen_utc": merge_flight.epoch_to_utc(tracker.last_seen_epoch),
                        "latitude": latitude,
                        "longitude": longitude,
                        **{
                            key: value
                            for key, value in estimate.items()
                            if key not in {"x_m", "y_m"}
                        },
                    }
                )
            node_rows.sort(
                key=lambda row: (
                    row["status"] not in {"estimate_ready", "converging"},
                    -(row["last_rssi_dbm"] or -200.0),
                    row["bssid"],
                )
            )
            receiver = None
            if self.last_fix is not None:
                receiver = {
                    "timestamp_utc": self.last_fix.received_at_utc,
                    "latitude": self.last_fix.lat,
                    "longitude": self.last_fix.lon,
                    "altitude_m": self.last_fix.altitude,
                    "gps_mode": self.last_fix.mode,
                    "gps_epx_m": self.last_fix.epx,
                    "gps_epy_m": self.last_fix.epy,
                    "gps_epv_m": self.last_fix.epv,
                }
            return {
                "schema": SCHEMA,
                "flight_id": self.flight_id,
                "status": self.status,
                "started_at_utc": self.started_at_utc,
                "updated_at_utc": utc_now(),
                "last_error": self.last_error,
                "receiver": receiver,
                "track": list(self.track),
                "summary": {
                    "nodes": len(node_rows),
                    "estimates_ready": sum(
                        row["status"] == "estimate_ready" for row in node_rows
                    ),
                    "converging": sum(row["status"] == "converging" for row in node_rows),
                    "input_rows": self.total_rows,
                    "rate_limited_rows": self.rate_limited_rows,
                    "accepted_observations": self.accepted_observations,
                    "unmatched_observations": self.unmatched_observations,
                    "rejected_observations": self.rejected_observations,
                },
                "configuration": {
                    "cell_size_m": self.config.cell_size_m,
                    "minimum_spatial_cells": self.config.min_cells,
                    "minimum_minor_span_m": self.config.min_minor_span_m,
                    "confidence_target_m": self.config.confidence_target_m,
                    "assumed_node_altitude_m": self.config.assumed_node_altitude_m,
                    "max_gps_delta_seconds": self.max_gps_delta,
                    "maximum_active_nodes": self.max_nodes,
                    "maximum_estimator_cells_per_node": self.config.max_estimator_cells,
                },
                "nodes": node_rows,
            }


def follow_lines(
    path: Path,
    stop_event: threading.Event,
    callback: Callable[[str], None],
    error_callback: Callable[[Exception], None],
) -> None:
    """Tail complete appended lines until stopped and report follower failures."""
    try:
        while not stop_event.is_set() and not path.exists():
            stop_event.wait(0.1)
        if stop_event.is_set():
            return
        with path.open("r", encoding="utf-8", newline="") as handle:
            while not stop_event.is_set():
                position = handle.tell()
                line = handle.readline()
                if not line:
                    stop_event.wait(0.1)
                    continue
                if not line.endswith("\n"):
                    handle.seek(position)
                    stop_event.wait(0.05)
                    continue
                if line.strip():
                    callback(line)
    except Exception as error:
        error_callback(error)


def telemetry_callback(engine: LocalizerEngine, min_mode: int) -> Callable[[str], None]:
    """Build a line callback that parses telemetry and feeds valid fixes."""
    def handle(line: str) -> None:
        """Parse one NDJSON telemetry line and add its usable fix."""
        try:
            envelope = json.loads(line)
        except json.JSONDecodeError:
            return
        if isinstance(envelope, dict):
            fix = parse_fix_envelope(envelope, min_mode)
            if fix is not None:
                engine.add_fix(fix)

    return handle


class LiveTsvParser:
    def __init__(self, engine: LocalizerEngine, minimum_interval: float = 0.2) -> None:
        """Initialize TSV header state and per-BSSID sampling watermarks."""
        self.engine = engine
        self.minimum_interval = minimum_interval
        self.fieldnames: list[str] | None = None
        self.last_queued_by_bssid: dict[str, float] = {}

    def __call__(self, line: str) -> None:
        """Consume a TShark TSV header or queue one rate-limited observation."""
        values = next(csv.reader([line], delimiter="\t", quotechar='"'))
        if self.fieldnames is None:
            normalized = [value.strip() for value in values]
            if "frame.time_epoch" not in normalized:
                raise ValueError("live observation stream is missing the TShark header")
            self.fieldnames = normalized
            return
        row = dict(zip(self.fieldnames, values))
        observation = parse_live_row(row)
        if observation is not None:
            bssid = str(observation["bssid"])
            timestamp = float(observation["timestamp"])
            previous = self.last_queued_by_bssid.get(bssid)
            # Treat a repeated or out-of-order timestamp as rate limited. It
            # should never move the watermark backward and open a burst window.
            rate_limited = previous is not None and (
                timestamp <= previous or timestamp - previous < self.minimum_interval
            )
            self.engine.note_input_row(rate_limited=rate_limited)
            if rate_limited:
                return
            self.last_queued_by_bssid[bssid] = timestamp
            self.engine.queue_observation(observation)


def make_handler(engine: LocalizerEngine, dashboard: bytes) -> type[BaseHTTPRequestHandler]:
    """Create an HTTP handler bound to the current engine and dashboard bytes."""
    class Handler(BaseHTTPRequestHandler):
        server_version = "SkyCipherLive/1"

        def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
            """Serve the dashboard, state API, health response, or a 404."""
            path = urlsplit(self.path).path
            if path == "/":
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(dashboard)))
                self.send_header("Cache-Control", "no-store")
                self.send_header(
                    "Content-Security-Policy",
                    "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                    "style-src 'self' 'unsafe-inline'; connect-src 'self'",
                )
                self.end_headers()
                self.wfile.write(dashboard)
                return
            if path in {"/api/state", "/healthz"}:
                payload = engine.snapshot()
                if path == "/healthz":
                    payload = {
                        "schema": SCHEMA,
                        "status": payload["status"],
                        "updated_at_utc": payload["updated_at_utc"],
                        "last_error": payload["last_error"],
                    }
                body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return
            if path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            self.send_error(404)

        def log_message(self, format_string: str, *values: Any) -> None:
            """Suppress default request logging because flight logs are managed elsewhere."""
            return

    return Handler


def run_server(args: argparse.Namespace) -> int:
    """Run file followers, estimator processing, state publication, and HTTP serving."""
    stop_event = threading.Event()
    state_output = Path(args.state_output)
    ready_file = Path(args.ready_file)
    engine = LocalizerEngine(
        flight_id=args.flight_id,
        config=EstimatorConfig(
            cell_size_m=args.cell_size,
            min_cells=args.min_cells,
            min_minor_span_m=args.min_minor_span,
            minimum_distance_m=args.minimum_distance,
            assumed_node_altitude_m=args.assumed_node_altitude,
            confidence_target_m=args.confidence_target,
            max_cell_samples=args.max_cell_samples,
            max_estimator_cells=args.max_estimator_cells,
        ),
        max_gps_delta=args.max_gps_delta,
        max_nodes=args.max_nodes,
        ignored_bssids={normalize_bssid(value) for value in args.ignore_bssid} - {""},
        history_output=Path(args.history_output),
    )

    def request_stop(_signum: int, _frame: Any) -> None:
        """Translate process termination signals into cooperative shutdown."""
        stop_event.set()

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)

    follower_errors: deque[Exception] = deque()

    def report_error(error: Exception) -> None:
        """Capture a follower failure and request coordinated service shutdown."""
        follower_errors.append(error)
        stop_event.set()

    threads = [
        threading.Thread(
            target=follow_lines,
            args=(
                Path(args.telemetry_file),
                stop_event,
                telemetry_callback(engine, args.min_mode),
                report_error,
            ),
            daemon=True,
            name="telemetry-tail",
        ),
        threading.Thread(
            target=follow_lines,
            args=(
                Path(args.observations_file),
                stop_event,
                LiveTsvParser(engine, args.sample_interval),
                report_error,
            ),
            daemon=True,
            name="wireless-tail",
        ),
    ]

    dashboard = Path(args.dashboard).read_bytes()
    httpd: ThreadingHTTPServer | None = None
    try:
        for thread in threads:
            thread.start()
        httpd = ThreadingHTTPServer((args.host, args.port), make_handler(engine, dashboard))
        # A slow dashboard client must not delay shutdown of the flight service.
        httpd.daemon_threads = True
        http_thread = threading.Thread(
            target=httpd.serve_forever, daemon=True, name="dashboard-http"
        )
        http_thread.start()
        engine.status = "running"
        atomic_write_json(
            ready_file,
            {
                "schema": SCHEMA,
                "state": "ready",
                "host": args.host,
                "port": httpd.server_address[1],
                "flight_id": args.flight_id,
                "ready_at_utc": utc_now(),
            },
        )
        last_write = 0.0
        run_started = time.monotonic()
        while not stop_event.wait(0.1):
            engine.process_pending(args.observation_delay)
            engine.recompute_due(args.estimate_interval)
            now = time.monotonic()
            if now - last_write >= args.state_interval:
                atomic_write_json(state_output, engine.snapshot())
                last_write = now
            if args.max_runtime and now - run_started >= args.max_runtime:
                stop_event.set()

        engine.process_pending(args.observation_delay, flush=True)
        engine.recompute_due(args.estimate_interval, force=True)
        if follower_errors:
            raise follower_errors[0]
        engine.status = "stopped"
        atomic_write_json(state_output, engine.snapshot())
        return 0
    except Exception as error:
        engine.status = "failed"
        engine.last_error = str(error)
        try:
            atomic_write_json(state_output, engine.snapshot())
        except Exception:
            pass
        print(f"Live localizer failed: {error}", file=sys.stderr)
        return 1
    finally:
        stop_event.set()
        if httpd is not None:
            httpd.shutdown()
            httpd.server_close()
        for thread in threads:
            thread.join(timeout=2.0)
        try:
            ready_file.unlink(missing_ok=True)
        except OSError:
            pass
        engine.close()


def positive_float(value: str) -> float:
    """Parse an argparse value that must be a positive finite number."""
    parsed = float(value)
    if not math.isfinite(parsed) or parsed <= 0:
        raise argparse.ArgumentTypeError("must be a positive finite number")
    return parsed


def nonnegative_float(value: str) -> float:
    """Parse an argparse value that must be a nonnegative finite number."""
    parsed = float(value)
    if not math.isfinite(parsed) or parsed < 0:
        raise argparse.ArgumentTypeError("must be a nonnegative finite number")
    return parsed


def finite_float(value: str) -> float:
    """Parse an argparse value that must be finite."""
    parsed = float(value)
    if not math.isfinite(parsed):
        raise argparse.ArgumentTypeError("must be finite")
    return parsed


def positive_int(value: str) -> int:
    """Parse an argparse value that must be a positive integer."""
    parsed = int(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be positive")
    return parsed


def port_number(value: str) -> int:
    """Parse an argparse TCP port from zero through 65535."""
    parsed = int(value)
    if parsed < 0 or parsed > 65535:
        raise argparse.ArgumentTypeError("must be between 0 and 65535")
    return parsed


def build_parser() -> argparse.ArgumentParser:
    """Build CLI configuration for the live estimator and dashboard service."""
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    serve = subparsers.add_parser("serve", help="run the live estimator and dashboard")
    serve.add_argument("--observations-file", required=True)
    serve.add_argument("--telemetry-file", required=True)
    serve.add_argument("--state-output", required=True)
    serve.add_argument("--history-output", required=True)
    serve.add_argument("--ready-file", required=True)
    serve.add_argument("--dashboard", required=True)
    serve.add_argument("--flight-id", required=True)
    serve.add_argument("--host", default="0.0.0.0")
    serve.add_argument("--port", type=port_number, default=8080)
    serve.add_argument("--min-mode", choices=(2, 3), type=int, default=3)
    serve.add_argument("--max-gps-delta", type=positive_float, default=2.0)
    serve.add_argument("--observation-delay", type=nonnegative_float, default=1.1)
    serve.add_argument(
        "--sample-interval",
        type=nonnegative_float,
        default=0.2,
        help="minimum seconds between queued observations for the same BSSID",
    )
    serve.add_argument("--state-interval", type=positive_float, default=1.0)
    serve.add_argument(
        "--max-runtime",
        type=nonnegative_float,
        default=0.0,
        help="stop cleanly after this many seconds; zero runs until signaled",
    )
    serve.add_argument("--estimate-interval", type=positive_float, default=2.0)
    serve.add_argument("--cell-size", type=positive_float, default=5.0)
    serve.add_argument("--min-cells", type=positive_int, default=8)
    serve.add_argument("--min-minor-span", type=positive_float, default=15.0)
    serve.add_argument("--minimum-distance", type=positive_float, default=5.0)
    serve.add_argument("--assumed-node-altitude", type=finite_float)
    serve.add_argument("--confidence-target", type=positive_float, default=10.0)
    serve.add_argument("--max-cell-samples", type=positive_int, default=40)
    serve.add_argument("--max-estimator-cells", type=positive_int, default=160)
    serve.add_argument("--max-nodes", type=positive_int, default=64)
    serve.add_argument("--ignore-bssid", action="append", default=[])
    serve.set_defaults(handler=run_server)
    return parser


def main() -> int:
    """Parse arguments and run the configured live-localization operation."""
    args = build_parser().parse_args()
    return args.handler(args)


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Record and validate versioned SkyCipher telemetry from GPSD."""

from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import signal
import socket
import sys
import time
from datetime import datetime, timezone
from typing import Any


SCHEMA = "skycipher.telemetry.v1"
ALTITUDE_FIELDS = ("altHAE", "altMSL", "alt")
MAX_BUFFER_BYTES = 1_048_576
STOP_REQUESTED = False


def utc_now() -> str:
    """Return the current UTC time in millisecond-resolution ISO 8601 form."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace(
        "+00:00", "Z"
    )


def is_number(value: Any) -> bool:
    """Return whether a value is a finite real number but not a Boolean."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def is_integer(value: Any) -> bool:
    """Return whether a value represents an exact integer but not a Boolean."""
    return is_number(value) and float(value).is_integer()


def valid_fix(message: dict[str, Any], min_mode: int) -> bool:
    """Check that a GPSD TPV message contains a usable 2D or 3D position fix."""
    if message.get("class") != "TPV":
        return False
    mode = message.get("mode", 0)
    if not is_integer(mode) or int(mode) not in (2, 3) or int(mode) < min_mode:
        return False
    latitude = message.get("lat")
    longitude = message.get("lon")
    if not is_number(latitude) or not is_number(longitude):
        return False
    if not -90.0 <= float(latitude) <= 90.0 or not -180.0 <= float(longitude) <= 180.0:
        return False
    if min_mode >= 3 and not any(is_number(message.get(name)) for name in ALTITUDE_FIELDS):
        return False
    return True


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    """Durably replace a JSON status file without exposing partial content."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, separators=(",", ":"), ensure_ascii=False)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def request_stop(_signum: int, _frame: Any) -> None:
    """Record that a termination signal requested a clean recorder shutdown."""
    global STOP_REQUESTED
    STOP_REQUESTED = True


def record(args: argparse.Namespace) -> int:
    """Record validated GPSD messages in versioned NDJSON until stopped or failed."""
    global STOP_REQUESTED
    STOP_REQUESTED = False
    output = Path(args.output)
    ready_file = Path(args.ready_file)
    status_file = Path(args.status_file)
    output.parent.mkdir(parents=True, exist_ok=True)

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)

    status: dict[str, Any] = {
        "schema": SCHEMA,
        "state": "starting",
        "updated_at_utc": utc_now(),
        "output": str(output),
        "records": 0,
        "valid_fixes": 0,
        "min_mode": args.min_mode,
    }
    atomic_write_json(status_file, status)

    sequence = 0
    valid_fixes = 0
    last_valid_monotonic: float | None = None
    ready_written = False
    last_status_write = 0.0

    try:
        with socket.create_connection((args.host, args.port), timeout=args.connect_timeout) as sock:
            sock.settimeout(1.0)
            sock.sendall(b'?WATCH={"enable":true,"json":true};\n')
            status.update(state="waiting_for_fix", updated_at_utc=utc_now())
            atomic_write_json(status_file, status)

            with output.open("x", encoding="utf-8", newline="\n") as telemetry:
                buffer = b""
                while not STOP_REQUESTED:
                    try:
                        chunk = sock.recv(65536)
                    except socket.timeout:
                        if (
                            last_valid_monotonic is not None
                            and time.monotonic() - last_valid_monotonic
                            > args.stale_timeout
                        ):
                            raise RuntimeError(
                                f"GPS fix became stale for more than {args.stale_timeout} seconds"
                            )

                        continue

                    if not chunk:
                        raise ConnectionError("GPSD closed the telemetry connection")
                    buffer += chunk
                    if len(buffer) > MAX_BUFFER_BYTES and b"\n" not in buffer:
                        raise RuntimeError("GPSD sent a record larger than the safety limit")

                    while b"\n" in buffer:
                        raw_line, buffer = buffer.split(b"\n", 1)
                        if not raw_line.strip():
                            continue
                        try:
                            message = json.loads(raw_line.decode("utf-8"))
                        except (UnicodeDecodeError, json.JSONDecodeError) as error:
                            print(f"Ignoring malformed GPSD record: {error}", file=sys.stderr)
                            continue
                        if not isinstance(message, dict):
                            continue

                        sequence += 1
                        received_at = utc_now()
                        envelope = {
                            "schema": SCHEMA,
                            "sequence": sequence,
                            "received_at_utc": received_at,
                            "gpsd": message,
                        }
                        telemetry.write(
                            json.dumps(envelope, separators=(",", ":"), ensure_ascii=False)
                            + "\n"
                        )
                        telemetry.flush()
                        if sequence % args.fsync_every == 0:
                            os.fsync(telemetry.fileno())

                        if valid_fix(message, args.min_mode):
                            valid_fixes += 1
                            last_valid_monotonic = time.monotonic()
                            if not ready_written:
                                atomic_write_json(
                                    ready_file,
                                    {
                                        "schema": SCHEMA,
                                        "state": "ready",
                                        "received_at_utc": received_at,
                                        "gps_time": message.get("time"),
                                        "mode": message.get("mode"),
                                        "lat": message.get("lat"),
                                        "lon": message.get("lon"),
                                        "altHAE": message.get("altHAE"),
                                        "altMSL": message.get("altMSL"),
                                        "alt": message.get("alt"),
                                    },
                                )
                                ready_written = True

                        status.update(
                            state="recording" if ready_written else "waiting_for_fix",
                            updated_at_utc=received_at,
                            records=sequence,
                            valid_fixes=valid_fixes,
                            last_class=message.get("class"),
                            last_gps_time=message.get("time"),
                        )
                        now_monotonic = time.monotonic()
                        if now_monotonic - last_status_write >= args.status_interval:
                            atomic_write_json(status_file, status)
                            last_status_write = now_monotonic

                        if (
                            last_valid_monotonic is not None
                            and time.monotonic() - last_valid_monotonic
                            > args.stale_timeout
                        ):
                            raise RuntimeError(
                                f"GPS fix became stale for more than {args.stale_timeout} seconds"
                            )

                        if args.max_records and sequence >= args.max_records:
                            STOP_REQUESTED = True
                            break

                telemetry.flush()
                os.fsync(telemetry.fileno())

        status.update(
            state="stopped",
            updated_at_utc=utc_now(),
            records=sequence,
            valid_fixes=valid_fixes,
        )
        atomic_write_json(status_file, status)
        return 0
    except Exception as error:
        status.update(
            state="failed",
            updated_at_utc=utc_now(),
            records=sequence,
            valid_fixes=valid_fixes,
            error=str(error),
        )
        atomic_write_json(status_file, status)
        print(f"GPS logger failed: {error}", file=sys.stderr)
        return 1


def parse_received_at(value: Any) -> datetime:
    """Parse and validate an aware UTC-compatible receipt timestamp."""
    if not isinstance(value, str):
        raise ValueError("received_at_utc is missing")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("received_at_utc must include a UTC offset")
    return parsed.astimezone(timezone.utc)


def validate_file(path: Path, min_mode: int, max_gap_seconds: float) -> dict[str, Any]:
    """Validate telemetry structure, sequence, fixes, timestamps, and gap limits."""
    records = 0
    valid_fixes = 0
    altitude_fixes = 0
    first_received: datetime | None = None
    last_received: datetime | None = None
    previous_fix: datetime | None = None
    largest_gap = 0.0
    modes: dict[str, int] = {}
    previous_received: datetime | None = None
    previous_sequence = 0

    with path.open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            try:
                envelope = json.loads(line)
            except json.JSONDecodeError as error:
                raise ValueError(f"line {line_number}: invalid JSON: {error}") from error
            if not isinstance(envelope, dict) or envelope.get("schema") != SCHEMA:
                raise ValueError(f"line {line_number}: invalid telemetry schema")
            message = envelope.get("gpsd")
            if not isinstance(message, dict):
                raise ValueError(f"line {line_number}: gpsd object is missing")
            sequence = envelope.get("sequence")
            if not is_integer(sequence) or int(sequence) <= previous_sequence:
                raise ValueError(f"line {line_number}: sequence is missing or out of order")
            previous_sequence = int(sequence)
            received = parse_received_at(envelope.get("received_at_utc"))
            if previous_received is not None and received < previous_received:
                raise ValueError(f"line {line_number}: received timestamp moved backward")
            previous_received = received
            records += 1
            first_received = received if first_received is None else min(first_received, received)
            last_received = received if last_received is None else max(last_received, received)

            mode = message.get("mode")
            if is_number(mode):
                key = str(int(mode))
                modes[key] = modes.get(key, 0) + 1
            if valid_fix(message, min_mode):
                valid_fixes += 1
                if any(is_number(message.get(name)) for name in ALTITUDE_FIELDS):
                    altitude_fixes += 1
                if previous_fix is not None:
                    largest_gap = max(largest_gap, (received - previous_fix).total_seconds())
                previous_fix = received

    if records == 0:
        raise ValueError("telemetry file contains no records")
    if valid_fixes == 0:
        raise ValueError(f"telemetry file contains no valid mode-{min_mode} fixes")
    if largest_gap > max_gap_seconds:
        raise ValueError(
            f"largest valid-fix gap {largest_gap:.3f}s exceeds {max_gap_seconds:.3f}s"
        )

    return {
        "schema": SCHEMA,
        "file": str(path),
        "records": records,
        "valid_fixes": valid_fixes,
        "altitude_fixes": altitude_fixes,
        "mode_counts": modes,
        "first_received_at_utc": first_received.isoformat().replace("+00:00", "Z"),
        "last_received_at_utc": last_received.isoformat().replace("+00:00", "Z"),
        "largest_valid_fix_gap_seconds": round(largest_gap, 3),
    }


def validate(args: argparse.Namespace) -> int:
    """Run telemetry-file validation for the CLI and print its JSON summary."""
    try:
        summary = validate_file(Path(args.input), args.min_mode, args.max_gap_seconds)
    except (OSError, ValueError) as error:
        print(f"Telemetry validation failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps(summary, separators=(",", ":"), sort_keys=True))
    return 0


def positive_int(value: str) -> int:
    """Parse an argparse value that must be a positive integer."""
    result = int(value)
    if result <= 0:
        raise argparse.ArgumentTypeError("must be positive")
    return result


def nonnegative_int(value: str) -> int:
    """Parse an argparse value that must be a nonnegative integer."""
    result = int(value)
    if result < 0:
        raise argparse.ArgumentTypeError("must not be negative")
    return result


def positive_float(value: str) -> float:
    """Parse an argparse value that must be a positive finite number."""
    result = float(value)
    if not math.isfinite(result) or result <= 0:
        raise argparse.ArgumentTypeError("must be a positive finite number")
    return result


def min_mode(value: str) -> int:
    """Parse the minimum GPS fix mode, restricted to GPSD modes 2 and 3."""
    result = int(value)
    if result not in (2, 3):
        raise argparse.ArgumentTypeError("must be 2 or 3")
    return result


def build_parser() -> argparse.ArgumentParser:
    """Build recorder and validator subcommands for the telemetry CLI."""
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    record_parser = subparsers.add_parser("record", help="record GPSD JSON telemetry")
    record_parser.add_argument("--host", default="127.0.0.1")
    record_parser.add_argument("--port", type=positive_int, default=2947)
    record_parser.add_argument("--output", required=True)
    record_parser.add_argument("--ready-file", required=True)
    record_parser.add_argument("--status-file", required=True)
    record_parser.add_argument("--min-mode", type=min_mode, default=3)
    record_parser.add_argument("--connect-timeout", type=positive_float, default=10.0)
    record_parser.add_argument("--stale-timeout", type=positive_float, default=10.0)
    record_parser.add_argument("--fsync-every", type=positive_int, default=10)
    record_parser.add_argument(
        "--status-interval",
        type=positive_float,
        default=1.0,
        help="minimum seconds between durable in-progress status updates",
    )
    record_parser.add_argument(
        "--max-records",
        type=nonnegative_int,
        default=0,
        help="stop after this many records; zero records until interrupted",
    )
    record_parser.set_defaults(handler=record)

    validate_parser = subparsers.add_parser("validate", help="validate a telemetry file")
    validate_parser.add_argument("--input", required=True)
    validate_parser.add_argument("--min-mode", type=min_mode, default=3)
    validate_parser.add_argument("--max-gap-seconds", type=positive_float, default=10.0)
    validate_parser.set_defaults(handler=validate)
    return parser


def main() -> int:
    """Parse arguments and dispatch the selected telemetry operation."""
    args = build_parser().parse_args()
    return args.handler(args)


if __name__ == "__main__":
    raise SystemExit(main())

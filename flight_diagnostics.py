#!/usr/bin/env python3
"""Create durable, machine-readable diagnostics for one SkyCipher attempt."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import socket
import subprocess
import sys
import tempfile
from typing import Any, Iterable


SCHEMA = "skycipher.diagnostics.v1"
EVENT_SCHEMA = "skycipher.diagnostic-event.v1"
FINAL_RESULTS = {"succeeded", "failed", "interrupted"}
EVENT_STATUSES = {"info", "started", "passed", "warning", "failed"}


def utc_now() -> str:
    """Return the current UTC time in millisecond-resolution ISO 8601 form."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace(
        "+00:00", "Z"
    )


def parse_pairs(values: Iterable[str], label: str) -> dict[str, str]:
    """Parse repeated ``NAME=VALUE`` arguments into a validated dictionary."""
    parsed: dict[str, str] = {}
    for value in values:
        key, separator, item = value.partition("=")
        key = key.strip()
        if not separator or not key:
            raise ValueError(f"{label} values must use NAME=VALUE: {value!r}")
        parsed[key] = item
    return parsed


def parse_cleanup(values: Iterable[str]) -> dict[str, str | bool]:
    """Parse cleanup results, converting literal Boolean values when possible."""
    parsed = parse_pairs(values, "cleanup")
    return {
        key: True if value == "true" else False if value == "false" else value
        for key, value in parsed.items()
    }


def atomic_write_json(path: Path, value: dict[str, Any]) -> None:
    """Durably replace a JSON report without exposing a partially written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(value, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_name, path)
    except Exception:
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass
        raise


def append_event(path: Path, event: dict[str, Any]) -> None:
    """Append and synchronize one compact JSON event to the diagnostic stream."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(event, separators=(",", ":"), sort_keys=True) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def load_report(path: Path) -> dict[str, Any]:
    """Load a diagnostic report and reject documents with the wrong schema."""
    with path.open(encoding="utf-8") as handle:
        report = json.load(handle)
    if not isinstance(report, dict) or report.get("schema") != SCHEMA:
        raise ValueError(f"{path} is not a {SCHEMA} report")
    return report


def command_snapshot(
    name: str, arguments: list[str], *, cwd: Path | None = None, timeout: float = 5.0
) -> tuple[str, dict[str, Any]]:
    """Run a bounded diagnostic command and capture availability and output."""
    executable = shutil.which(arguments[0])
    if executable is None:
        return name, {"available": False, "command": arguments}
    try:
        completed = subprocess.run(
            [executable, *arguments[1:]],
            cwd=cwd,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            check=False,
        )
        return name, {
            "available": True,
            "command": arguments,
            "exit_code": completed.returncode,
            "stdout": completed.stdout.strip(),
            "stderr": completed.stderr.strip(),
        }
    except (OSError, subprocess.SubprocessError) as error:
        return name, {
            "available": True,
            "command": arguments,
            "error": str(error),
        }


def collect_environment(
    script_dir: Path,
    tshark_command: str,
    artifact_dir: Path,
    capture_interface: str,
) -> dict[str, Any]:
    """Collect host, radio, service, resource, and source-control diagnostics."""
    os_release = ""
    os_release_path = Path("/etc/os-release")
    if os_release_path.is_file():
        try:
            os_release = os_release_path.read_text(encoding="utf-8", errors="replace")
        except OSError as error:
            os_release = f"unavailable: {error}"

    commands = dict(
        [
            command_snapshot("uname", ["uname", "-a"]),
            command_snapshot("tshark_version", [tshark_command, "--version"]),
            command_snapshot("iw_version", ["iw", "--version"]),
            command_snapshot("ip_version", ["ip", "-Version"]),
            command_snapshot("gpsd_version", ["gpsd", "--version"]),
            command_snapshot("usb_devices", ["lsusb"]),
            command_snapshot("usb_topology", ["lsusb", "-t"]),
            command_snapshot("wireless_interfaces", ["iw", "dev"]),
            command_snapshot("regulatory_domain", ["iw", "reg", "get"]),
            command_snapshot("radio_blocks", ["rfkill", "list"]),
            command_snapshot(
                "network_links", ["ip", "-details", "-statistics", "link", "show"]
            ),
            command_snapshot(
                "capture_driver", ["ethtool", "-i", capture_interface]
            ),
            command_snapshot("disk_usage", ["df", "-h", str(artifact_dir)]),
            command_snapshot("memory", ["free", "-h"]),
            command_snapshot("uptime", ["uptime"]),
            command_snapshot("time_sync", ["timedatectl", "status"]),
            command_snapshot(
                "gpsd_service",
                ["systemctl", "status", "gpsd", "--no-pager", "--lines=50"],
            ),
            command_snapshot(
                "kernel_warnings",
                [
                    "journalctl",
                    "--dmesg",
                    "--boot",
                    "--priority=warning",
                    "--no-pager",
                    "--lines=200",
                ],
            ),
            command_snapshot("pi_throttling", ["vcgencmd", "get_throttled"]),
            command_snapshot("pi_temperature", ["vcgencmd", "measure_temp"]),
            command_snapshot(
                "source_revision",
                ["git", "rev-parse", "--verify", "HEAD"],
                cwd=script_dir,
            ),
            command_snapshot(
                "source_changes", ["git", "status", "--short"], cwd=script_dir
            ),
        ]
    )
    return {
        "hostname": socket.gethostname(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "python_version": platform.python_version(),
        "python_executable": sys.executable,
        "os_release": os_release,
        "commands": commands,
    }


def initial_event(flight_id: str) -> dict[str, Any]:
    """Build the first lifecycle event for a new flight diagnostic report."""
    return {
        "schema": EVENT_SCHEMA,
        "sequence": 1,
        "timestamp_utc": utc_now(),
        "flight_id": flight_id,
        "stage": "startup",
        "status": "started",
        "message": "Diagnostic recording started.",
        "details": {},
    }


def initialize(args: argparse.Namespace) -> int:
    """Create a new report and event stream with an initial environment snapshot."""
    output = Path(args.output)
    events_path = Path(args.events)
    if output.exists():
        raise FileExistsError(f"refusing to overwrite diagnostic report: {output}")
    if events_path.exists():
        raise FileExistsError(f"refusing to overwrite diagnostic events: {events_path}")

    configuration = parse_pairs(args.config, "configuration")
    artifact_dir = Path(args.artifact_dir)
    started_at = utc_now()
    event = initial_event(args.flight_id)
    event["timestamp_utc"] = started_at
    report: dict[str, Any] = {
        "schema": SCHEMA,
        "flight_id": args.flight_id,
        "result": "running",
        "stage": "startup",
        "primary_error": "",
        "exit_code": None,
        "started_at_utc": started_at,
        "updated_at_utc": started_at,
        "ended_at_utc": None,
        "paths": {
            "artifact_directory": str(Path(args.artifact_dir)),
            "source_directory": str(Path(args.script_dir)),
            "diagnostic_log": str(Path(args.log)),
            "diagnostic_events": str(events_path),
            "diagnostic_report": str(output),
        },
        "configuration": configuration,
        "environment_initial": collect_environment(
            Path(args.script_dir),
            args.tshark,
            artifact_dir,
            configuration.get("SKYCIPHER_CAPTURE_INTERFACE", "wlan1"),
        ),
        "checks": [event],
        "cleanup": {},
        "artifacts": [],
    }
    append_event(events_path, event)
    atomic_write_json(output, report)
    return 0


def record_event(args: argparse.Namespace) -> int:
    """Append a stage event and update the durable summary report."""
    if args.status not in EVENT_STATUSES:
        raise ValueError(f"unsupported event status: {args.status}")
    output = Path(args.output)
    events_path = Path(args.events)
    report = load_report(output)
    if report.get("result") != "running":
        raise ValueError("cannot append an event to a finalized diagnostic report")

    checks = report.setdefault("checks", [])
    event = {
        "schema": EVENT_SCHEMA,
        "sequence": len(checks) + 1,
        "timestamp_utc": utc_now(),
        "flight_id": report["flight_id"],
        "stage": args.stage,
        "status": args.status,
        "message": args.message,
        "details": parse_pairs(args.detail, "event detail"),
    }
    append_event(events_path, event)
    checks.append(event)
    report["stage"] = args.stage
    report["updated_at_utc"] = event["timestamp_utc"]
    if args.status == "failed" and not report.get("primary_error"):
        report["primary_error"] = args.message
    atomic_write_json(output, report)
    return 0


def sha256_file(path: Path) -> str:
    """Calculate a file's SHA-256 digest without loading it fully into memory."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def collect_artifacts(report: dict[str, Any], output: Path) -> list[dict[str, Any]]:
    """Inventory one flight's artifacts and hash evidence that should be immutable."""
    artifact_dir = Path(report["paths"]["artifact_directory"])
    flight_id = report["flight_id"]
    log_path = Path(report["paths"]["diagnostic_log"])
    events_path = Path(report["paths"]["diagnostic_events"])
    artifacts: list[dict[str, Any]] = []
    if not artifact_dir.is_dir():
        return artifacts

    for path in sorted(artifact_dir.glob(f"{flight_id}*")):
        if not path.is_file() or path == output:
            continue
        stat = path.stat()
        item: dict[str, Any] = {
            "name": path.name,
            "path": str(path),
            "size_bytes": stat.st_size,
            "modified_at_utc": datetime.fromtimestamp(
                stat.st_mtime, timezone.utc
            ).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        }
        # The log and event stream may still receive the final shell message.
        # Record their size, but hash only immutable flight evidence.
        if path not in {log_path, events_path}:
            try:
                item["sha256"] = sha256_file(path)
            except OSError as error:
                item["hash_error"] = str(error)
        artifacts.append(item)
    return artifacts


def finalize(args: argparse.Namespace) -> int:
    """Finalize a running report with outcome, cleanup, environment, and artifacts."""
    if args.result not in FINAL_RESULTS:
        raise ValueError(f"unsupported final result: {args.result}")
    output = Path(args.output)
    report = load_report(output)
    if report.get("result") != "running":
        raise ValueError("diagnostic report is already finalized")

    ended_at = utc_now()
    report.update(
        result=args.result,
        stage=args.stage,
        primary_error=args.error or report.get("primary_error", ""),
        exit_code=args.exit_code,
        updated_at_utc=ended_at,
        ended_at_utc=ended_at,
        cleanup=parse_cleanup(args.cleanup),
    )
    report["environment_final"] = collect_environment(
        Path(report["paths"]["source_directory"]),
        report["configuration"].get("SKYCIPHER_TSHARK_BIN", "tshark"),
        Path(report["paths"]["artifact_directory"]),
        report["configuration"].get("SKYCIPHER_CAPTURE_INTERFACE", "wlan1"),
    )
    report["artifacts"] = collect_artifacts(report, output)
    atomic_write_json(output, report)
    return 0


def validate_report(path: Path, verify_hashes: bool) -> dict[str, Any]:
    """Validate report structure, artifact presence, and optional evidence hashes."""
    report = load_report(path)
    result = report.get("result")
    if result not in FINAL_RESULTS:
        raise ValueError(f"diagnostic report is not final: {result!r}")
    if not report.get("ended_at_utc"):
        raise ValueError("diagnostic report has no completion timestamp")
    if not isinstance(report.get("checks"), list) or not report["checks"]:
        raise ValueError("diagnostic report contains no checks")

    artifact_count = 0
    missing_artifacts: list[str] = []
    hash_failures: list[str] = []
    for item in report.get("artifacts", []):
        artifact_count += 1
        artifact_path = Path(item["path"])
        if not artifact_path.is_file():
            relocated_path = path.parent / item["name"]
            if relocated_path.is_file():
                artifact_path = relocated_path
        if not artifact_path.is_file():
            missing_artifacts.append(str(artifact_path))
            continue
        if verify_hashes and item.get("sha256"):
            if sha256_file(artifact_path) != item["sha256"]:
                hash_failures.append(str(artifact_path))
    if missing_artifacts:
        raise ValueError(f"missing artifacts: {', '.join(missing_artifacts)}")
    if hash_failures:
        raise ValueError(f"artifact hash mismatch: {', '.join(hash_failures)}")

    return {
        "schema": SCHEMA,
        "flight_id": report["flight_id"],
        "result": result,
        "stage": report["stage"],
        "checks": len(report["checks"]),
        "failed_checks": sum(
            check.get("status") == "failed" for check in report["checks"]
        ),
        "warnings": sum(
            check.get("status") == "warning" for check in report["checks"]
        ),
        "artifacts": artifact_count,
        "hashes_verified": verify_hashes,
    }


def validate_command(args: argparse.Namespace) -> int:
    """Run report validation for the CLI and print a machine-readable summary."""
    try:
        summary = validate_report(Path(args.input), args.verify_hashes)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(f"Diagnostic validation failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps(summary, separators=(",", ":"), sort_keys=True))
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Build the diagnostics command-line interface and its subcommands."""
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    init_parser = subparsers.add_parser("init", help="start one diagnostic report")
    init_parser.add_argument("--output", required=True)
    init_parser.add_argument("--events", required=True)
    init_parser.add_argument("--flight-id", required=True)
    init_parser.add_argument("--artifact-dir", required=True)
    init_parser.add_argument("--log", required=True)
    init_parser.add_argument("--script-dir", required=True)
    init_parser.add_argument("--tshark", default="tshark")
    init_parser.add_argument("--config", action="append", default=[])
    init_parser.set_defaults(handler=initialize)

    event_parser = subparsers.add_parser("event", help="record a diagnostic event")
    event_parser.add_argument("--output", required=True)
    event_parser.add_argument("--events", required=True)
    event_parser.add_argument("--stage", required=True)
    event_parser.add_argument("--status", choices=sorted(EVENT_STATUSES), required=True)
    event_parser.add_argument("--message", required=True)
    event_parser.add_argument("--detail", action="append", default=[])
    event_parser.set_defaults(handler=record_event)

    finalize_parser = subparsers.add_parser(
        "finalize", help="finish a diagnostic report and inventory artifacts"
    )
    finalize_parser.add_argument("--output", required=True)
    finalize_parser.add_argument("--result", choices=sorted(FINAL_RESULTS), required=True)
    finalize_parser.add_argument("--stage", required=True)
    finalize_parser.add_argument("--exit-code", type=int, required=True)
    finalize_parser.add_argument("--error", default="")
    finalize_parser.add_argument("--cleanup", action="append", default=[])
    finalize_parser.set_defaults(handler=finalize)

    validate_parser = subparsers.add_parser(
        "validate", help="validate a completed diagnostic report"
    )
    validate_parser.add_argument("--input", required=True)
    validate_parser.add_argument("--verify-hashes", action="store_true")
    validate_parser.set_defaults(handler=validate_command)
    return parser


def main() -> int:
    """Parse CLI arguments, dispatch the selected operation, and normalize errors."""
    parser = build_parser()
    args = parser.parse_args()
    try:
        return args.handler(args)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(f"Flight diagnostics failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Display raw NMEA lines received from the ESP32 GPS serial bridge."""

from __future__ import annotations

import argparse
import sys


def positive_int(value: str) -> int:
    """Parse an argparse value that must be a positive integer."""
    parsed = int(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be positive")
    return parsed


def build_parser() -> argparse.ArgumentParser:
    """Build CLI options for selecting the serial device and read behavior."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device", default="/dev/serial0")
    parser.add_argument("--baud", type=positive_int, default=115200)
    parser.add_argument("--timeout", type=float, default=1.0)
    return parser


def main() -> int:
    """Open the configured serial port and print decoded NMEA lines until stopped."""
    args = build_parser().parse_args()
    if args.timeout <= 0:
        print("GPS listener failed: --timeout must be positive", file=sys.stderr)
        return 2
    try:
        import serial
    except ImportError:
        print("GPS listener failed: install pyserial first", file=sys.stderr)
        return 1

    print(f"[Pi] Listening on {args.device} at {args.baud} baud. Press Ctrl+C to stop.")
    try:
        with serial.Serial(args.device, args.baud, timeout=args.timeout) as connection:
            while True:
                raw_line = connection.readline()
                if raw_line:
                    print("[GPS]", raw_line.decode("utf-8", errors="replace").strip())
    except KeyboardInterrupt:
        print("\nStopped.")
        return 0
    except (OSError, serial.SerialException) as error:
        print(f"GPS listener failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Convert SRT telemetry blocks into a normalized CSV file."""

from __future__ import annotations

import argparse
import csv
from pathlib import Path
import re
import sys
from typing import Iterator


TIMING_LINE = re.compile(
    r"^(?P<start>\d{2}:\d{2}:\d{2}[,.]\d{3})\s*-->\s*"
    r"(?P<end>\d{2}:\d{2}:\d{2}[,.]\d{3})(?:\s+.*)?$"
)


def iter_cues(content: str) -> Iterator[tuple[str, str, str]]:
    """Yield ``(start, end, telemetry)`` for each well-formed SRT cue."""
    for block in re.split(r"\r?\n[ \t]*\r?\n", content.strip()):
        lines = block.splitlines()
        timing_index = next(
            (index for index, line in enumerate(lines) if TIMING_LINE.match(line.strip())),
            None,
        )
        if timing_index is None:
            continue
        match = TIMING_LINE.match(lines[timing_index].strip())
        assert match is not None
        telemetry = " ".join(" ".join(lines[timing_index + 1 :]).split())
        yield match["start"].replace(".", ","), match["end"].replace(".", ","), telemetry


def convert(input_path: Path, output_path: Path, overwrite: bool = False) -> int:
    """Convert parsed SRT cues to normalized CSV and return the number written."""
    content = input_path.read_text(encoding="utf-8-sig")
    cues = list(iter_cues(content))
    if not cues:
        raise ValueError("input contains no valid SRT cues")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    mode = "w" if overwrite else "x"
    with output_path.open(mode, encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(("start_timestamp", "end_timestamp", "telemetry"))
        writer.writerows(cues)
    return len(cues)


def build_parser() -> argparse.ArgumentParser:
    """Build the SRT-to-CSV command-line interface."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="source .srt file")
    parser.add_argument("output", type=Path, help="destination .csv file")
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="replace an existing destination instead of refusing",
    )
    return parser


def main() -> int:
    """Run conversion from CLI arguments and report user-facing errors."""
    args = build_parser().parse_args()
    try:
        count = convert(args.input, args.output, args.overwrite)
    except (OSError, ValueError) as error:
        print(f"SRT conversion failed: {error}", file=sys.stderr)
        return 1
    print(f"Converted {count} cues to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

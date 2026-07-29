#!/usr/bin/env python3
"""Render the original red SkyCipher HUD treatment over a video."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys


def build_parser() -> argparse.ArgumentParser:
    """Build CLI options for the source, destination, overlay, and codec."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--opacity", type=float, default=0.15)
    parser.add_argument("--codec", default="libx264")
    return parser


def main() -> int:
    """Render the SkyCipher HUD treatment while preserving the source video."""
    args = build_parser().parse_args()
    if not 0.0 <= args.opacity <= 1.0:
        print("Video render failed: --opacity must be between zero and one", file=sys.stderr)
        return 2
    if args.output.exists():
        print(f"Video render failed: refusing to overwrite {args.output}", file=sys.stderr)
        return 1
    args.output.parent.mkdir(parents=True, exist_ok=True)
    try:
        import numpy as np
        from moviepy.editor import ColorClip, CompositeVideoClip, VideoFileClip
    except ImportError:
        print("Video render failed: install the optional media dependencies", file=sys.stderr)
        return 1

    def draw_reticle(get_frame, time_seconds):
        """Tint the reticle area and crosshairs on one decoded video frame."""
        frame = get_frame(time_seconds).copy()
        height, width = frame.shape[:2]
        center_x, center_y = width // 2, height // 2
        radius = max(1, int(min(width, height) * 0.1))
        y_grid, x_grid = np.ogrid[:height, :width]
        circle = (x_grid - center_x) ** 2 + (y_grid - center_y) ** 2 <= radius**2
        frame[circle] = (255, 100, 100)
        frame[max(0, center_y - 1) : center_y + 1, :] = (255, 50, 50)
        frame[:, max(0, center_x - 1) : center_x + 1] = (255, 50, 50)
        return frame

    try:
        with VideoFileClip(str(args.input)) as source:
            reticle = source.fl(draw_reticle)
            overlay = (
                ColorClip(size=source.size, color=(255, 0, 0))
                .set_opacity(args.opacity)
                .set_duration(source.duration)
            )
            composite = CompositeVideoClip((reticle, overlay))
            try:
                composite.write_videofile(str(args.output), codec=args.codec)
            finally:
                composite.close()
                overlay.close()
                reticle.close()
    except (OSError, ValueError) as error:
        print(f"Video render failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

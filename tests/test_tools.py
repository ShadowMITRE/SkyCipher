import csv
from pathlib import Path
import tempfile
import unittest

from tools import srt_to_csv


class SrtConversionTests(unittest.TestCase):
    def test_converts_multiline_cues_and_refuses_overwrite(self):
        """Verify SRT conversion handles multiline cues and protects existing output."""
        source_text = """1
00:00:01,000 --> 00:00:02,500
GPS (40.0, -111.0)
Altitude 1500 m

2
00:00:03.000 --> 00:00:04.000
Signal -48 dBm
"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "telemetry.srt"
            output = root / "telemetry.csv"
            source.write_text(source_text, encoding="utf-8")

            self.assertEqual(srt_to_csv.convert(source, output), 2)
            with output.open(encoding="utf-8", newline="") as handle:
                rows = list(csv.DictReader(handle))
            self.assertEqual(rows[0]["start_timestamp"], "00:00:01,000")
            self.assertEqual(
                rows[0]["telemetry"], "GPS (40.0, -111.0) Altitude 1500 m"
            )
            with self.assertRaises(FileExistsError):
                srt_to_csv.convert(source, output)


if __name__ == "__main__":
    unittest.main()

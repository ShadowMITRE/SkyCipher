import csv
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

import merge_flight


def utc(epoch):
    """Convert a Unix epoch value to the timestamp format used by test fixtures."""
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat().replace("+00:00", "Z")


def fix(epoch, lat, lon, altitude):
    """Build a representative GPS fix envelope for merge tests."""
    timestamp = utc(epoch)
    return merge_flight.Fix(
        timestamp=epoch,
        received_at_utc=timestamp,
        gps_time=timestamp,
        lat=lat,
        lon=lon,
        altitude=altitude,
        altitude_reference="HAE",
        mode=3,
        epx=1.0,
        epy=2.0,
        epv=3.0,
    )


class MatchFixTests(unittest.TestCase):
    def test_interpolates_position_altitude_and_error_estimates(self):
        """Verify observations interpolate position, altitude, and GPS uncertainty."""
        matched = merge_flight.match_fix(
            101.0,
            [fix(100.0, 40.0, -112.0, 100.0), fix(102.0, 42.0, -110.0, 120.0)],
            max_delta=2.0,
        )

        self.assertTrue(matched["telemetry_match"])
        self.assertEqual(matched["match_method"], "interpolated")
        self.assertEqual(matched["latitude"], 41.0)
        self.assertEqual(matched["longitude"], -111.0)
        self.assertEqual(matched["altitude_m"], 110.0)
        self.assertEqual(matched["telemetry_span_seconds"], 2.0)

    def test_rejects_fix_outside_time_bound(self):
        """Verify observations too far from a GPS fix remain unmatched."""
        matched = merge_flight.match_fix(
            110.0,
            [fix(100.0, 40.0, -112.0, 100.0)],
            max_delta=2.0,
        )

        self.assertFalse(matched["telemetry_match"])
        self.assertEqual(matched["match_method"], "unmatched")

    def test_rejects_fractional_integers_and_naive_timestamps(self):
        """Verify input parsing rejects fractional integers and naive timestamps."""
        self.assertIsNone(merge_flight.optional_int("2.5"))
        with self.assertRaisesRegex(ValueError, "UTC offset"):
            merge_flight.parse_iso("2026-07-14T12:00:00")


class ExtractionTests(unittest.TestCase):
    @patch("merge_flight.subprocess.Popen")
    def test_extracts_beacon_fields_with_tshark(self, popen):
        """Verify tshark output is normalized into wireless observation fields."""
        header = ",".join(f'"{field}"' for field in merge_flight.TSHARK_FIELDS)
        row = '"7","100.25","8","AA:BB:CC:DD:EE:FF","AA:BB:CC:DD:EE:FF","Cafe WiFi","2412","-47"'
        process = MagicMock()
        process.stdout = io.StringIO(f"{header}\n{row}\n")
        process.wait.return_value = 0
        popen.return_value = process

        observations = merge_flight.extract_wireless(Path("flight.pcapng"), "tshark")

        self.assertEqual(len(observations), 1)
        self.assertEqual(observations[0]["bssid"], "aa:bb:cc:dd:ee:ff")
        self.assertEqual(observations[0]["frequency_mhz"], 2412)
        self.assertEqual(observations[0]["rssi_dbm"], -47.0)
        command = popen.call_args.args[0]
        self.assertIn("wlan.fc.type_subtype == 8 || wlan.fc.type_subtype == 5", command)
        self.assertIn("radiotap.dbm_antsignal", command)


class OutputTests(unittest.TestCase):
    def test_writes_and_validates_csv_and_geojson(self):
        """Verify merged observations produce valid CSV and GeoJSON artifacts."""
        observations = [
            {
                "frame_number": "1",
                "timestamp": 101.0,
                "frame_subtype": "8",
                "bssid": "aa:bb:cc:dd:ee:ff",
                "transmitter": "aa:bb:cc:dd:ee:ff",
                "ssid": "Test",
                "frequency_mhz": 2412,
                "rssi_dbm": -55.0,
            }
        ]
        rows = merge_flight.merge_observations(
            observations,
            [fix(100.0, 40.0, -112.0, 100.0), fix(102.0, 40.2, -111.8, 102.0)],
            [merge_flight.Hop(100.0, 2412)],
            max_delta=2.0,
            flight_id="flight_test",
        )

        with tempfile.TemporaryDirectory() as directory:
            csv_path = Path(directory) / "observations.csv"
            geojson_path = Path(directory) / "observations.geojson"
            merge_flight.write_outputs(
                rows,
                csv_path,
                geojson_path,
                "flight_test",
                {"pcapng": "flight.pcapng"},
            )
            statistics = merge_flight.validate_outputs(csv_path, geojson_path, 1.0)

            self.assertEqual(statistics["total_observations"], 1)
            self.assertEqual(statistics["usable_rate"], 1.0)
            with csv_path.open(newline="", encoding="utf-8") as handle:
                output_row = next(csv.DictReader(handle))
            self.assertEqual(output_row["latitude"], "40.1")
            self.assertEqual(output_row["altitude_m"], "101")
            with geojson_path.open(encoding="utf-8") as handle:
                geojson = json.load(handle)
            self.assertEqual(geojson["features"][0]["geometry"]["coordinates"], [-111.9, 40.1, 101.0])

    def test_missing_rssi_is_flagged_and_fails_rate_threshold(self):
        """Verify missing RSSI values are flagged and can fail quality thresholds."""
        observations = [
            {
                "frame_number": "1",
                "timestamp": 100.0,
                "frame_subtype": "8",
                "bssid": "aa:bb:cc:dd:ee:ff",
                "transmitter": "aa:bb:cc:dd:ee:ff",
                "ssid": "Test",
                "frequency_mhz": 2412,
                "rssi_dbm": None,
            }
        ]
        rows = merge_flight.merge_observations(
            observations,
            [fix(100.0, 40.0, -112.0, 100.0)],
            [],
            max_delta=2.0,
            flight_id="flight_test",
        )
        self.assertEqual(rows[0]["usable"], "false")
        self.assertIn("missing_rssi", rows[0]["quality_flags"])

        with tempfile.TemporaryDirectory() as directory:
            csv_path = Path(directory) / "observations.csv"
            geojson_path = Path(directory) / "observations.geojson"
            merge_flight.write_outputs(rows, csv_path, geojson_path, "flight_test", {})
            with self.assertRaisesRegex(ValueError, "usable observation rate"):
                merge_flight.validate_outputs(csv_path, geojson_path, 0.95)

    def test_quality_failure_does_not_publish_partial_outputs(self):
        """Verify failed quality checks do not publish partial output artifacts."""
        rows = merge_flight.merge_observations(
            [
                {
                    "frame_number": "1",
                    "timestamp": 100.0,
                    "frame_subtype": "8",
                    "bssid": "aa:bb:cc:dd:ee:ff",
                    "transmitter": "aa:bb:cc:dd:ee:ff",
                    "ssid": "Test",
                    "frequency_mhz": 2412,
                    "rssi_dbm": None,
                }
            ],
            [fix(100.0, 40.0, -112.0, 100.0)],
            [],
            max_delta=2.0,
            flight_id="flight_test",
        )
        with tempfile.TemporaryDirectory() as directory:
            csv_path = Path(directory) / "observations.csv"
            geojson_path = Path(directory) / "observations.geojson"
            with self.assertRaisesRegex(ValueError, "usable observation rate"):
                merge_flight.write_outputs(
                    rows,
                    csv_path,
                    geojson_path,
                    "flight_test",
                    {},
                    min_usable_rate=0.95,
                )
            self.assertFalse(csv_path.exists())
            self.assertFalse(geojson_path.exists())


if __name__ == "__main__":
    unittest.main()

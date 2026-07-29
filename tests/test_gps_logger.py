import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import unittest

import gps_logger


class FixValidationTests(unittest.TestCase):
    def test_mode_3_requires_altitude(self):
        """Verify a three-dimensional GPS fix must include altitude."""
        message = {"class": "TPV", "mode": 3, "lat": 40.0, "lon": -111.0}
        self.assertFalse(gps_logger.valid_fix(message, 3))
        message["altHAE"] = 1500.0
        self.assertTrue(gps_logger.valid_fix(message, 3))

    def test_mode_2_accepts_latitude_and_longitude(self):
        """Verify a two-dimensional fix accepts valid latitude and longitude."""
        message = {"class": "TPV", "mode": 2, "lat": 40.0, "lon": -111.0}
        self.assertTrue(gps_logger.valid_fix(message, 2))

    def test_rejects_invalid_coordinates_and_fractional_mode(self):
        """Verify fix validation rejects invalid coordinates and fractional modes."""
        self.assertFalse(
            gps_logger.valid_fix(
                {"class": "TPV", "mode": 2, "lat": 91.0, "lon": -111.0}, 2
            )
        )
        self.assertFalse(
            gps_logger.valid_fix(
                {"class": "TPV", "mode": 2.5, "lat": 40.0, "lon": -111.0}, 2
            )
        )


class FileValidationTests(unittest.TestCase):
    def test_valid_file_summary(self):
        """Verify validation summarizes a well-formed GPS log."""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "telemetry.ndjson"
            records = [
                {
                    "schema": gps_logger.SCHEMA,
                    "sequence": 1,
                    "received_at_utc": "2026-07-14T12:00:00.000Z",
                    "gpsd": {
                        "class": "TPV",
                        "mode": 3,
                        "lat": 40.0,
                        "lon": -111.0,
                        "altHAE": 1500.0,
                    },
                },
                {
                    "schema": gps_logger.SCHEMA,
                    "sequence": 2,
                    "received_at_utc": "2026-07-14T12:00:01.000Z",
                    "gpsd": {
                        "class": "TPV",
                        "mode": 3,
                        "lat": 40.0001,
                        "lon": -111.0001,
                        "altHAE": 1500.2,
                    },
                },
            ]
            path.write_text(
                "".join(json.dumps(record) + "\n" for record in records),
                encoding="utf-8",
            )
            summary = gps_logger.validate_file(path, min_mode=3, max_gap_seconds=2)
            self.assertEqual(summary["valid_fixes"], 2)
            self.assertEqual(summary["altitude_fixes"], 2)
            self.assertEqual(summary["largest_valid_fix_gap_seconds"], 1.0)

    def test_rejects_excessive_fix_gap(self):
        """Verify validation rejects logs whose consecutive fixes are too far apart."""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "telemetry.ndjson"
            records = []
            for sequence, timestamp in enumerate(
                ("2026-07-14T12:00:00.000Z", "2026-07-14T12:00:20.000Z"),
                start=1,
            ):
                records.append(
                    {
                        "schema": gps_logger.SCHEMA,
                        "sequence": sequence,
                        "received_at_utc": timestamp,
                        "gpsd": {
                            "class": "TPV",
                            "mode": 3,
                            "lat": 40.0,
                            "lon": -111.0,
                            "altMSL": 1400.0,
                        },
                    }
                )
            path.write_text(
                "".join(json.dumps(record) + "\n" for record in records),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "largest valid-fix gap"):
                gps_logger.validate_file(path, min_mode=3, max_gap_seconds=10)

    def test_rejects_naive_or_out_of_order_envelopes(self):
        """Verify validation rejects timezone-naive and nonmonotonic timestamps."""
        base = {
            "schema": gps_logger.SCHEMA,
            "sequence": 1,
            "received_at_utc": "2026-07-14T12:00:00",
            "gpsd": {
                "class": "TPV",
                "mode": 2,
                "lat": 40.0,
                "lon": -111.0,
            },
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "telemetry.ndjson"
            path.write_text(json.dumps(base) + "\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "UTC offset"):
                gps_logger.validate_file(path, min_mode=2, max_gap_seconds=10)

            base["received_at_utc"] = "2026-07-14T12:00:00Z"
            duplicate = {**base, "received_at_utc": "2026-07-14T12:00:01Z"}
            path.write_text(
                json.dumps(base) + "\n" + json.dumps(duplicate) + "\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "sequence"):
                gps_logger.validate_file(path, min_mode=2, max_gap_seconds=10)


class RecordingIntegrationTests(unittest.TestCase):
    def test_records_from_fake_gpsd_server(self):
        """Verify the recorder writes fixes received from a simulated gpsd server."""
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]
        watch_requests = []

        messages = [
            {"class": "VERSION", "release": "test"},
            {
                "class": "TPV",
                "mode": 3,
                "time": "2026-07-14T12:00:00.000Z",
                "lat": 40.0,
                "lon": -111.0,
                "altHAE": 1500.0,
            },
            {
                "class": "TPV",
                "mode": 3,
                "time": "2026-07-14T12:00:01.000Z",
                "lat": 40.0001,
                "lon": -111.0001,
                "altHAE": 1500.2,
            },
        ]

        def serve():
            """Serve a minimal gpsd response stream to the recorder under test."""
            try:
                connection, _address = server.accept()
                with connection:
                    watch_requests.append(connection.recv(4096))
                    payload = "".join(json.dumps(message) + "\n" for message in messages)
                    connection.sendall(payload.encode("utf-8"))
            finally:
                server.close()

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "telemetry.ndjson"
            ready = root / "ready.json"
            status = root / "status.json"
            command = [
                sys.executable,
                str(Path(gps_logger.__file__).resolve()),
                "record",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--output",
                str(output),
                "--ready-file",
                str(ready),
                "--status-file",
                str(status),
                "--min-mode",
                "3",
                "--max-records",
                "3",
            ]
            completed = subprocess.run(command, capture_output=True, text=True, timeout=10)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertTrue(ready.exists())
            self.assertIn(b'?WATCH={"enable":true,"json":true};', watch_requests[0])
            summary = gps_logger.validate_file(output, min_mode=3, max_gap_seconds=10)
            self.assertEqual(summary["records"], 3)
            self.assertEqual(summary["valid_fixes"], 2)

        thread.join(timeout=2)
        self.assertFalse(thread.is_alive())


if __name__ == "__main__":
    unittest.main()

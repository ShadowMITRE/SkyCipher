import math
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.request import urlopen


PROJECT_ROOT = Path(__file__).resolve().parents[1]

import live_localizer
import merge_flight


class LiveRowTests(unittest.TestCase):
    def test_parses_hidden_beacon_by_bssid(self):
        """Verify hidden-network beacon rows are identified by BSSID."""
        row = {
            "frame.number": "12",
            "frame.time_epoch": "100.25",
            "wlan.fc.type_subtype": "8",
            "wlan.bssid": "AA:BB:CC:DD:EE:FF",
            "wlan.ta": "AA:BB:CC:DD:EE:FF",
            "wlan.ssid": "<MISSING>",
            "radiotap.channel.freq": "2412",
            "radiotap.dbm_antsignal": "-53",
        }

        observation = live_localizer.parse_live_row(row)

        self.assertIsNotNone(observation)
        self.assertEqual(observation["bssid"], "aa:bb:cc:dd:ee:ff")
        self.assertEqual(observation["ssid"], "")
        self.assertEqual(observation["rssi_dbm"], -53.0)

    def test_rejects_non_management_frame_and_multicast_bssid(self):
        """Verify parsing ignores non-management frames and multicast BSSIDs."""
        row = {
            "frame.time_epoch": "100.25",
            "wlan.fc.type_subtype": "32",
            "wlan.bssid": "FF:FF:FF:FF:FF:FF",
            "radiotap.channel.freq": "2412",
            "radiotap.dbm_antsignal": "-53",
        }
        self.assertIsNone(live_localizer.parse_live_row(row))

    def test_live_parser_rate_limits_each_bssid(self):
        """Verify live input limits accepted observations independently per BSSID."""
        with tempfile.TemporaryDirectory() as directory:
            engine = live_localizer.LocalizerEngine(
                flight_id="flight_rate",
                config=live_localizer.EstimatorConfig(),
                max_gps_delta=1.0,
                max_nodes=10,
                ignored_bssids=set(),
                history_output=Path(directory) / "history.ndjson",
            )
            try:
                parser = live_localizer.LiveTsvParser(engine, minimum_interval=0.2)
                parser("\t".join(live_localizer.TSHARK_LIVE_FIELDS) + "\n")
                base = [
                    "1",
                    "100.0",
                    "8",
                    "aa:bb:cc:dd:ee:ff",
                    "aa:bb:cc:dd:ee:ff",
                    "Test",
                    "2412",
                    "-47",
                ]
                parser("\t".join(base) + "\n")
                base[1] = "100.1"
                parser("\t".join(base) + "\n")
                base[1] = "99.9"
                parser("\t".join(base) + "\n")
            finally:
                engine.close()

            self.assertEqual(engine.total_rows, 3)
            self.assertEqual(engine.rate_limited_rows, 2)
            self.assertEqual(len(engine.pending), 1)

    def test_rejects_fix_with_out_of_range_coordinates(self):
        """Verify live fix parsing rejects coordinates outside geographic bounds."""
        envelope = {
            "schema": merge_flight.TELEMETRY_SCHEMA,
            "received_at_utc": "2026-07-14T12:00:00Z",
            "gpsd": {
                "class": "TPV",
                "mode": 2,
                "lat": 95.0,
                "lon": -111.0,
            },
        }
        self.assertIsNone(live_localizer.parse_fix_envelope(envelope, min_mode=2))


class EstimatorTests(unittest.TestCase):
    def tracker_with_radial_measurements(self):
        """Build a tracker populated with radial samples around a known node."""
        tracker = live_localizer.NodeTracker(
            bssid="aa:bb:cc:dd:ee:ff", cell_size_m=4.0, max_cell_samples=20
        )
        sequence = 0
        for radius in (15.0, 30.0, 45.0):
            for angle_degrees in range(0, 360, 45):
                sequence += 1
                angle = math.radians(angle_degrees)
                x = radius * math.cos(angle)
                y = radius * math.sin(angle)
                # A stable n=2 path-loss model with small deterministic variation.
                rssi = -35.0 - 20.0 * math.log10(radius) + ((sequence % 3) - 1) * 0.3
                tracker.add(
                    {
                        "timestamp": 100.0 + sequence,
                        "rssi_dbm": rssi,
                        "ssid": "Test node",
                        "frequency_mhz": 2412,
                    },
                    x=x,
                    y=y,
                    altitude=None,
                    gps_error=1.5,
                )
        return tracker

    def test_robust_grid_estimate_finds_known_node(self):
        """Verify grid search estimates a node near its known position."""
        tracker = self.tracker_with_radial_measurements()
        config = live_localizer.EstimatorConfig(
            cell_size_m=4.0,
            min_cells=8,
            min_minor_span_m=15.0,
            confidence_target_m=20.0,
        )

        estimate = live_localizer.estimate_node(tracker, config)

        self.assertEqual(estimate["method"], "robust_log_distance_grid")
        self.assertLess(math.hypot(estimate["x_m"], estimate["y_m"]), 5.0)
        self.assertAlmostEqual(estimate["path_loss_exponent"], 2.0, delta=0.3)
        self.assertGreater(estimate["confidence_radius_m"], 0.0)

    def test_rejects_line_only_geometry(self):
        """Verify collinear receiver samples are reported as weak geometry."""
        tracker = live_localizer.NodeTracker(
            bssid="aa:bb:cc:dd:ee:ff", cell_size_m=4.0, max_cell_samples=20
        )
        for index in range(10):
            tracker.add(
                {
                    "timestamp": 100.0 + index,
                    "rssi_dbm": -45.0 - index,
                    "ssid": "Line",
                    "frequency_mhz": 2412,
                },
                x=index * 5.0,
                y=0.0,
                altitude=None,
                gps_error=2.0,
            )

        estimate = live_localizer.estimate_node(
            tracker,
            live_localizer.EstimatorConfig(min_cells=8, min_minor_span_m=10.0),
        )

        self.assertEqual(estimate["status"], "geometry_weak")
        self.assertIsNone(estimate["confidence_radius_m"])

    def test_estimator_bounds_cells_without_losing_known_node(self):
        """Verify cell limits retain enough observations to estimate the known node."""
        tracker = self.tracker_with_radial_measurements()
        estimate = live_localizer.estimate_node(
            tracker,
            live_localizer.EstimatorConfig(
                cell_size_m=4.0,
                min_cells=8,
                min_minor_span_m=15.0,
                max_estimator_cells=12,
            ),
        )

        self.assertEqual(estimate["method"], "robust_log_distance_grid")
        self.assertLess(math.hypot(estimate["x_m"], estimate["y_m"]), 10.0)


class EngineTests(unittest.TestCase):
    def test_fuses_exact_fix_and_exposes_hidden_node(self):
        """Verify exact fixes fuse with observations and expose hidden nodes."""
        with tempfile.TemporaryDirectory() as directory:
            history = Path(directory) / "history.ndjson"
            engine = live_localizer.LocalizerEngine(
                flight_id="flight_test",
                config=live_localizer.EstimatorConfig(min_cells=2),
                max_gps_delta=1.0,
                max_nodes=10,
                ignored_bssids=set(),
                history_output=history,
            )
            try:
                engine.add_fix(
                    merge_flight.Fix(
                        timestamp=100.0,
                        received_at_utc="1970-01-01T00:01:40Z",
                        gps_time="",
                        lat=40.0,
                        lon=-111.0,
                        altitude=1500.0,
                        altitude_reference="HAE",
                        mode=3,
                        epx=1.0,
                        epy=1.0,
                        epv=2.0,
                    )
                )
                engine.process_observation(
                    {
                        "frame_number": "1",
                        "timestamp": 100.0,
                        "frame_subtype": "8",
                        "bssid": "aa:bb:cc:dd:ee:ff",
                        "transmitter": "aa:bb:cc:dd:ee:ff",
                        "ssid": "",
                        "frequency_mhz": 2412,
                        "rssi_dbm": -45.0,
                    }
                )
                engine.recompute_due(0.0, force=True)
                state = engine.snapshot()
            finally:
                engine.close()

            self.assertEqual(state["summary"]["accepted_observations"], 1)
            self.assertTrue(state["nodes"][0]["hidden"])
            self.assertEqual(state["nodes"][0]["latitude"], 40.0)
            self.assertTrue(history.exists())


class DashboardTests(unittest.TestCase):
    def test_dashboard_has_no_external_runtime_dependencies(self):
        """Verify the bundled dashboard does not require external runtime assets."""
        dashboard = (PROJECT_ROOT / "live_dashboard.html").read_text(encoding="utf-8")
        self.assertNotIn("https://", dashboard)
        self.assertIn("/api/state", dashboard)


class LiveServerIntegrationTests(unittest.TestCase):
    def test_tails_files_serves_api_and_stops_cleanly(self):
        """Verify the service tails inputs, serves state, and shuts down cleanly."""
        now = time.time()
        received_at = datetime.fromtimestamp(now, timezone.utc).isoformat().replace(
            "+00:00", "Z"
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            telemetry = root / "telemetry.ndjson"
            observations = root / "live.tsv"
            state_file = root / "state.json"
            history = root / "history.ndjson"
            ready = root / "ready.json"
            telemetry.write_text(
                json.dumps(
                    {
                        "schema": merge_flight.TELEMETRY_SCHEMA,
                        "sequence": 1,
                        "received_at_utc": received_at,
                        "gpsd": {
                            "class": "TPV",
                            "mode": 3,
                            "lat": 40.0,
                            "lon": -111.0,
                            "altHAE": 1500.0,
                            "epx": 1.0,
                            "epy": 1.0,
                        },
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            observations.write_text(
                "\t".join(live_localizer.TSHARK_LIVE_FIELDS)
                + "\n"
                + "\t".join(
                    (
                        "1",
                        f"{now:.6f}",
                        "8",
                        "aa:bb:cc:dd:ee:ff",
                        "aa:bb:cc:dd:ee:ff",
                        "Test",
                        "2412",
                        "-47",
                    )
                )
                + "\n",
                encoding="utf-8",
            )
            command = [
                sys.executable,
                str(PROJECT_ROOT / "live_localizer.py"),
                "serve",
                "--observations-file",
                str(observations),
                "--telemetry-file",
                str(telemetry),
                "--state-output",
                str(state_file),
                "--history-output",
                str(history),
                "--ready-file",
                str(ready),
                "--dashboard",
                str(PROJECT_ROOT / "live_dashboard.html"),
                "--flight-id",
                "flight_integration",
                "--host",
                "127.0.0.1",
                "--port",
                "0",
                "--observation-delay",
                "0.5",
                "--state-interval",
                "0.1",
                "--max-runtime",
                "2.5",
            ]
            process = subprocess.Popen(
                command,
                cwd=PROJECT_ROOT,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline and not ready.exists():
                    time.sleep(0.05)
                self.assertTrue(ready.exists(), "live service did not create its ready file")
                port = json.loads(ready.read_text(encoding="utf-8"))["port"]
                api_state = None
                while time.monotonic() < deadline:
                    with urlopen(f"http://127.0.0.1:{port}/api/state", timeout=1) as response:
                        api_state = json.load(response)
                    if api_state["summary"]["accepted_observations"] == 1:
                        break
                    time.sleep(0.05)
                self.assertEqual(api_state["summary"]["accepted_observations"], 1)
                stdout, stderr = process.communicate(timeout=5)
                self.assertEqual(process.returncode, 0, stdout + stderr)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.communicate(timeout=2)

            final_state = json.loads(state_file.read_text(encoding="utf-8"))
            self.assertEqual(final_state["status"], "stopped")
            self.assertEqual(final_state["nodes"][0]["bssid"], "aa:bb:cc:dd:ee:ff")


if __name__ == "__main__":
    unittest.main()

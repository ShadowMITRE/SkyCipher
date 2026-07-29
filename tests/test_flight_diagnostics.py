import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import flight_diagnostics


class DiagnosticLifecycleTests(unittest.TestCase):
    def test_records_failure_and_validates_artifact_hashes(self):
        """Verify a failed run records events and validates unchanged artifact hashes."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "flight_test_diagnostics.json"
            events = root / "flight_test_diagnostic_events.ndjson"
            log = root / "flight_test_diagnostics.log"
            evidence = root / "flight_test_telemetry.ndjson"
            log.write_text("flight log\n", encoding="utf-8")
            evidence.write_text('{"fix":1}\n', encoding="utf-8")

            init_args = argparse.Namespace(
                output=str(output),
                events=str(events),
                flight_id="flight_test",
                artifact_dir=str(root),
                log=str(log),
                script_dir=str(root),
                tshark="definitely-not-an-installed-tshark",
                config=["CAPTURE_INTERFACE=wlan1", "GPS_MIN_MODE=3"],
            )
            self.assertEqual(flight_diagnostics.initialize(init_args), 0)

            event_args = argparse.Namespace(
                output=str(output),
                events=str(events),
                stage="gps_preflight",
                status="failed",
                message="No mode-3 GPS fix.",
                detail=["waited_seconds=60"],
            )
            self.assertEqual(flight_diagnostics.record_event(event_args), 0)

            finalize_args = argparse.Namespace(
                output=str(output),
                result="failed",
                stage="gps_preflight",
                exit_code=1,
                error="No mode-3 GPS fix.",
                cleanup=[
                    "capture_interface_restored=true",
                    "processes_stopped=true",
                ],
            )
            self.assertEqual(flight_diagnostics.finalize(finalize_args), 0)

            report = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(report["schema"], flight_diagnostics.SCHEMA)
            self.assertEqual(report["result"], "failed")
            self.assertEqual(report["stage"], "gps_preflight")
            self.assertEqual(report["primary_error"], "No mode-3 GPS fix.")
            self.assertEqual(report["configuration"]["GPS_MIN_MODE"], "3")
            self.assertIs(report["cleanup"]["capture_interface_restored"], True)
            self.assertIn("environment_initial", report)
            self.assertIn("environment_final", report)
            self.assertIn(
                "kernel_warnings", report["environment_final"]["commands"]
            )
            evidence_item = next(
                item
                for item in report["artifacts"]
                if item["name"] == evidence.name
            )
            self.assertEqual(
                evidence_item["sha256"], flight_diagnostics.sha256_file(evidence)
            )

            summary = flight_diagnostics.validate_report(output, verify_hashes=True)
            self.assertEqual(summary["result"], "failed")
            self.assertEqual(summary["failed_checks"], 1)
            self.assertEqual(summary["checks"], 2)

            event_rows = [
                json.loads(line)
                for line in events.read_text(encoding="utf-8").splitlines()
            ]
            self.assertEqual([row["sequence"] for row in event_rows], [1, 2])

            relocated = root / "relocated"
            relocated.mkdir()
            relocated_report = relocated / output.name
            relocated_evidence = relocated / evidence.name
            relocated_report.write_bytes(output.read_bytes())
            relocated_evidence.write_bytes(evidence.read_bytes())
            relocated_summary = flight_diagnostics.validate_report(
                relocated_report, verify_hashes=True
            )
            self.assertEqual(relocated_summary["artifacts"], 3)

    def test_refuses_overwrite_and_detects_evidence_change(self):
        """Verify diagnostics protect existing reports and detect modified evidence."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "flight_test_diagnostics.json"
            events = root / "flight_test_diagnostic_events.ndjson"
            log = root / "flight_test_diagnostics.log"
            evidence = root / "flight_test_capture.pcapng"
            log.write_text("", encoding="utf-8")
            evidence.write_bytes(b"original")
            init_args = argparse.Namespace(
                output=str(output),
                events=str(events),
                flight_id="flight_test",
                artifact_dir=str(root),
                log=str(log),
                script_dir=str(root),
                tshark="not-installed",
                config=[],
            )
            flight_diagnostics.initialize(init_args)
            with self.assertRaises(FileExistsError):
                flight_diagnostics.initialize(init_args)

            finalize_args = argparse.Namespace(
                output=str(output),
                result="succeeded",
                stage="complete",
                exit_code=0,
                error="",
                cleanup=[],
            )
            flight_diagnostics.finalize(finalize_args)
            evidence.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "hash mismatch"):
                flight_diagnostics.validate_report(output, verify_hashes=True)


class FlightScriptDiagnosticTests(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "flight script integration requires Linux paths")
    def test_dependency_failure_creates_a_final_diagnostic_bundle(self):
        """Verify dependency failures still produce a finalized diagnostic bundle."""
        bash = shutil.which("bash")
        if bash is None:
            self.skipTest("bash is not installed")

        project_root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            environment = os.environ.copy()
            environment.update(
                SKYCIPHER_CAPTURE_DIR=str(root),
                SKYCIPHER_LOCK_FILE=str(root / "completion.lock"),
                SKYCIPHER_BOOT_DELAY_SECONDS="0",
                SKYCIPHER_PYTHON_BIN=sys.executable,
                SKYCIPHER_TSHARK_BIN="definitely-not-installed-tshark",
            )
            completed = subprocess.run(
                [bash, str(project_root / "skyscrape.sh")],
                cwd=project_root,
                env=environment,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(completed.returncode, 1, completed.stdout + completed.stderr)

            reports = list(root.glob("flight_*_diagnostics.json"))
            logs = list(root.glob("flight_*_diagnostics.log"))
            events = list(root.glob("flight_*_diagnostic_events.ndjson"))
            self.assertEqual(len(reports), 1)
            self.assertEqual(len(logs), 1)
            self.assertEqual(len(events), 1)

            report = json.loads(reports[0].read_text(encoding="utf-8"))
            self.assertEqual(report["result"], "failed")
            self.assertEqual(report["stage"], "dependency_validation")
            self.assertIn("was not found", report["primary_error"])
            self.assertEqual(report["exit_code"], 1)
            self.assertFalse((root / "completion.lock").exists())
            self.assertIn(
                "definitely-not-installed-tshark",
                logs[0].read_text(encoding="utf-8"),
            )


if __name__ == "__main__":
    unittest.main()

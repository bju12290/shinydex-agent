import json
from pathlib import Path
from tempfile import TemporaryDirectory
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from shinydex_agent.core.reporting import render_probe_report, write_probe_report
from shinydex_agent.core.reporting import render_run_report
from shinydex_agent.core.run_context import RunContext


class ReportingTests(unittest.TestCase):
    def test_write_probe_report(self) -> None:
        with TemporaryDirectory() as temp_dir:
            run_context = RunContext.create(Path(temp_dir))
            summary = {
                "run_id": run_context.run_id,
                "timestamp": "2026-03-01T00:00:00+00:00",
                "probe": {
                    "base_url": "http://127.0.0.1:5000",
                    "platform": "gba",
                    "game_title": "POKEMON FIRE",
                    "game_code": "BPRE",
                    "checksum": "1234",
                    "current_frame": 42,
                    "memory_domains": ["iwram", "wram"],
                },
                "screenshot_path": str(run_context.frames_dir / "probe.png"),
            }

            write_probe_report(run_context, summary)

            self.assertTrue(run_context.summary_path.exists())
            self.assertTrue(run_context.report_path.exists())
            self.assertEqual(
                json.loads(run_context.summary_path.read_text(encoding="utf-8"))["probe"]["platform"],
                "gba",
            )

    def test_render_probe_report_includes_memory_domains(self) -> None:
        summary = {
            "run_id": "run-123",
            "timestamp": "2026-03-01T00:00:00+00:00",
            "probe": {
                "base_url": "http://127.0.0.1:5000",
                "platform": "gba",
                "game_title": None,
                "game_code": None,
                "current_frame": None,
                "memory_domains": ["iwram", "wram"],
            },
        }

        report = render_probe_report(summary)

        self.assertIn("iwram, wram", report)

    def test_render_run_report_includes_last_attempt(self) -> None:
        report = render_run_report(
            {
                "run_id": "run-123",
                "timestamp": "2026-03-01T00:00:00+00:00",
                "status": "failed",
                "method_kind": "soft_reset_starter",
                "game_id": "pokemon_firered_us",
                "attempt_limit": 5,
                "attempt_failure_recovery_limit": 3,
                "attempts_total": 3,
                "attempts_succeeded_total": 2,
                "failed_attempts_total": 1,
                "runtime_seconds": 12.3,
                "attempt_rate_per_min": 9.7,
                "attempt_failure_rate": 0.3333,
                "recoveries_total": 1,
                "consecutive_failed_attempts_max": 1,
                "shiny_found": False,
                "jitter_frames_min": 0,
                "jitter_frames_max": 30,
                "distinct_pid_count": 2,
                "duplicate_pid_count": 0,
                "error_message": "boom",
                "last_attempt": {
                    "attempt": 2,
                    "pid": 123456,
                    "species": 4,
                    "level": 5,
                    "is_shiny": False,
                    "shiny_value": 4387,
                    "jitter_frames": 17,
                },
                "last_failed_attempt": {
                    "attempt": 3,
                    "error_message": "Party slot 1 was not populated within 600 frames.",
                    "jitter_frames": 12,
                    "consecutive_failures": 1,
                    "artifact_path": "runs/run-123/frames/attempt_0003_failure.png",
                    "last_successful_artifact_path": "runs/run-123/frames/attempt_0003_last_successful.png",
                },
            }
        )

        self.assertIn("## Last Attempt", report)
        self.assertIn("Status: failed", report)
        self.assertIn("Error: boom", report)
        self.assertIn("Species ID: 4", report)
        self.assertIn("Jitter frames: 17", report)
        self.assertIn("Distinct PIDs: 2", report)
        self.assertIn("Attempts total: 3", report)
        self.assertIn("Attempts succeeded: 2", report)
        self.assertIn("Attempts failed: 1", report)
        self.assertIn("Attempt failure rate: 0.3333", report)
        self.assertIn("Recoveries total: 1", report)
        self.assertIn("Attempt failure recovery limit: 3", report)
        self.assertIn("## Last Failed Attempt", report)
        self.assertIn("Artifact path: runs/run-123/frames/attempt_0003_failure.png", report)
        self.assertIn(
            "Last successful artifact path: runs/run-123/frames/attempt_0003_last_successful.png",
            report,
        )

from __future__ import annotations

import sys
from datetime import timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import unittest
from datetime import datetime, timedelta

from shinydex_agent.detectors.stuck import StuckDetector


def _dt(offset_seconds: float = 0.0) -> datetime:
    base = datetime(2026, 3, 1, 0, 0, 0, tzinfo=timezone.utc)
    return base + timedelta(seconds=offset_seconds)


class StuckDetectorTests(unittest.TestCase):
    def test_not_stuck_when_frame_advances(self) -> None:
        detector = StuckDetector(timeout_seconds=60.0)
        result = detector.evaluate({"current_frame": 1, "now": _dt(0)})
        self.assertFalse(result["stuck"])

        result = detector.evaluate({"current_frame": 2, "now": _dt(1)})
        self.assertFalse(result["stuck"])

    def test_emulator_disconnected_when_frame_is_none(self) -> None:
        detector = StuckDetector(timeout_seconds=60.0)
        result = detector.evaluate({"current_frame": None, "now": _dt(0)})
        self.assertTrue(result["stuck"])
        self.assertEqual(result["reason"], "emulator_disconnected")

    def test_frame_stall_detected_after_timeout(self) -> None:
        detector = StuckDetector(timeout_seconds=10.0)
        detector.evaluate({"current_frame": 42, "now": _dt(0)})
        # Frame stays the same past timeout.
        result = detector.evaluate({"current_frame": 42, "now": _dt(11)})
        self.assertTrue(result["stuck"])
        self.assertEqual(result["reason"], "emulator_frame_stalled")
        self.assertAlmostEqual(result["details"]["stalled_seconds"], 11.0, places=1)

    def test_frame_stall_not_triggered_before_timeout(self) -> None:
        detector = StuckDetector(timeout_seconds=10.0)
        detector.evaluate({"current_frame": 42, "now": _dt(0)})
        result = detector.evaluate({"current_frame": 42, "now": _dt(9)})
        self.assertFalse(result["stuck"])

    def test_progress_stall_detected_after_timeout(self) -> None:
        detector = StuckDetector(timeout_seconds=10.0)
        # Anchor the progress clock to t=0 so synthetic times work correctly.
        detector.mark_progress(_dt(0))
        # Frame advances on each call (no frame stall), but no further mark_progress.
        detector.evaluate({"current_frame": 1, "now": _dt(1)})
        result = detector.evaluate({"current_frame": 2, "now": _dt(12)})
        self.assertTrue(result["stuck"])
        self.assertEqual(result["reason"], "attempt_progress_stalled")

    def test_mark_progress_resets_progress_clock(self) -> None:
        detector = StuckDetector(timeout_seconds=10.0)
        detector.mark_progress(_dt(0))  # anchor to t=0
        detector.evaluate({"current_frame": 1, "now": _dt(1)})
        # mark_progress at t=5 resets the clock; stall timeout is 10s.
        detector.mark_progress(_dt(5))
        # t=14 is 9s after the reset — within timeout.  Without the reset it
        # would be 14s from t=0, which exceeds the 10s timeout.
        result = detector.evaluate({"current_frame": 2, "now": _dt(14)})
        self.assertFalse(result["stuck"])

    def test_not_stuck_returns_none_reason(self) -> None:
        detector = StuckDetector(timeout_seconds=60.0)
        result = detector.evaluate({"current_frame": 1, "now": _dt(0)})
        self.assertIsNone(result["reason"])
        self.assertEqual(result["details"], {})


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

from datetime import datetime
from typing import Any

from shinydex_agent.detectors.base import Detector
from shinydex_agent.utils.time import utc_now


class StuckDetector(Detector):
    """Stateful detector for emulator disconnect, frame stalls, and attempt progress stalls.

    Call mark_progress() after each successful attempt to reset the progress clock.
    """

    def __init__(self, *, timeout_seconds: float) -> None:
        self.timeout_seconds = timeout_seconds
        now = utc_now()
        self._last_successful_progress_at: datetime = now
        self._last_frame_progress_at: datetime = now
        self._last_observed_frame: int | None = None

    def mark_progress(self, now: datetime | None = None) -> None:
        """Reset the successful-progress clock. Call after each completed attempt.

        Pass ``now`` to override the wall clock (useful in tests).
        """
        self._last_successful_progress_at = now if now is not None else utc_now()

    def evaluate(self, context: dict[str, Any]) -> dict[str, Any]:
        """Evaluate whether the run is stuck.

        context keys:
          current_frame : int | None  — None means emulator is unreachable
          now           : datetime    — optional; defaults to utc_now()

        Returns a dict with:
          stuck   : bool
          reason  : str | None   — "emulator_disconnected" | "emulator_frame_stalled"
                                   | "attempt_progress_stalled" | None
          details : dict
        """
        current_frame: int | None = context.get("current_frame")
        now: datetime = context.get("now") or utc_now()

        if current_frame is None:
            return {"stuck": True, "reason": "emulator_disconnected", "details": {}}

        if self._last_observed_frame is None or current_frame != self._last_observed_frame:
            self._last_observed_frame = current_frame
            self._last_frame_progress_at = now
        else:
            stalled_seconds = (now - self._last_frame_progress_at).total_seconds()
            if stalled_seconds >= self.timeout_seconds:
                return {
                    "stuck": True,
                    "reason": "emulator_frame_stalled",
                    "details": {
                        "current_frame": current_frame,
                        "stalled_seconds": round(stalled_seconds, 3),
                    },
                }

        progress_gap_seconds = (now - self._last_successful_progress_at).total_seconds()
        if progress_gap_seconds >= self.timeout_seconds:
            return {
                "stuck": True,
                "reason": "attempt_progress_stalled",
                "details": {
                    "seconds_since_last_success": round(progress_gap_seconds, 3),
                },
            }

        return {"stuck": False, "reason": None, "details": {}}

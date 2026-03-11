from __future__ import annotations

import json
import shutil
from dataclasses import asdict, dataclass
from pathlib import Path
from time import perf_counter
from typing import Any

from shinydex_agent.config.models import AgentConfig
from shinydex_agent.core.run_context import RunContext
from shinydex_agent.core.timeline import TimelineEvent, append_timeline_event
from shinydex_agent.detectors.stuck import StuckDetector
from shinydex_agent.emulator.base import EmulatorAdapter
from shinydex_agent.emulator.errors import EmulatorCommandError
from shinydex_agent.methods.base import MethodRunner
from shinydex_agent.methods.random_encounter_lua import RandomEncounterLuaClient
from shinydex_agent.utils.time import utc_now


@dataclass(slots=True)
class EncounterAttemptResult:
    attempt: int
    started_at: str
    finished_at: str
    duration_seconds: float
    jitter_frames: int
    pid: int
    species: int
    level: int
    hp: int
    max_hp: int
    personality: int
    ot_id: int
    shiny_value: int
    is_shiny: bool
    caught: bool = False
    catch_throws: int = 0
    catch_ball_id: int = 0


@dataclass(slots=True)
class FailedEncounterAttemptResult:
    attempt: int
    started_at: str
    finished_at: str
    duration_seconds: float
    jitter_frames: int
    consecutive_failures: int
    error_message: str
    artifact_path: str | None = None
    last_successful_artifact_path: str | None = None


class RandomEncounterRunner(MethodRunner):
    def __init__(
        self,
        *,
        config: AgentConfig,
        emulator: EmulatorAdapter,
        run_context: RunContext,
    ) -> None:
        self.config = config
        self.emulator = emulator
        self.run_context = run_context
        self.state_path = config.method.state_path or config.emulator.state_path
        if not config.method.route_actions:
            raise ValueError("random_encounter requires at least one configured route_action.")
        self._attempt_counter = 0
        self._attempts: list[dict[str, Any]] = []
        self._failed_attempts: list[dict[str, Any]] = []
        self._shiny_found = False
        self._shiny_attempt: dict[str, Any] | None = None
        self._recoveries_total = 0
        self._consecutive_failed_attempts = 0
        self._consecutive_failed_attempts_max = 0
        self._high_level_recoveries_total = 0
        self._progress_stalls_total = 0
        self._emulator_disconnects_total = 0
        self._high_level_failures: list[dict[str, Any]] = []
        self._stuck_detector = StuckDetector(
            timeout_seconds=self.config.policy.progress_stall_timeout_seconds
        )
        self._stop_requested = False
        self._last_successful_artifact_path: str | None = None
        self._lua_client = RandomEncounterLuaClient(
            host=self.config.emulator.lua_worker_host,
            port=self.config.emulator.random_encounter_lua_worker_port,
            timeout_seconds=self.config.emulator.lua_worker_timeout_seconds,
        )

    def close(self) -> None:
        self._lua_client.close()

    def _begin_attempt(self) -> tuple[int, Any, float]:
        self._attempt_counter += 1
        started = utc_now()
        timer_start = perf_counter()
        return self._attempt_counter, started, timer_start

    def _run_attempt(
        self,
        *,
        attempt_number: int,
        started,
        timer_start: float,
    ) -> dict[str, Any]:
        observed = self._lua_client.run_attempt(
            config=self.config,
            attempt_number=attempt_number,
        )
        duration_seconds = perf_counter() - timer_start
        finished = utc_now()
        result = EncounterAttemptResult(
            attempt=attempt_number,
            started_at=started.isoformat(),
            finished_at=finished.isoformat(),
            duration_seconds=round(duration_seconds, 3),
            jitter_frames=0,
            pid=observed["pid"],
            species=observed["species"],
            level=observed["level"],
            hp=observed["hp"],
            max_hp=observed["max_hp"],
            personality=observed["personality"],
            ot_id=observed["ot_id"],
            shiny_value=observed["shiny_value"],
            is_shiny=observed["is_shiny"],
            caught=observed.get("caught", False),
            catch_throws=observed.get("catch_throws", 0),
            catch_ball_id=observed.get("catch_ball_id", 0),
        )
        return asdict(result)

    def step(self) -> dict[str, Any]:
        attempt_number, started, timer_start = self._begin_attempt()
        return self._run_attempt(
            attempt_number=attempt_number,
            started=started,
            timer_start=timer_start,
        )

    def run(self) -> dict[str, Any]:
        policy = self.config.policy
        attempt_limit = policy.attempt_limit
        runtime_limit_seconds = (
            policy.runtime_limit_hours * 3600 if policy.runtime_limit_hours is not None else None
        )
        if attempt_limit is None and runtime_limit_seconds is None:
            raise ValueError("random_encounter requires policy.attempt_limit or policy.runtime_limit_hours.")

        self._attempts = []
        self._failed_attempts = []
        self._shiny_found = False
        self._shiny_attempt = None
        self._recoveries_total = 0
        self._consecutive_failed_attempts = 0
        self._consecutive_failed_attempts_max = 0
        self._high_level_recoveries_total = 0
        self._progress_stalls_total = 0
        self._emulator_disconnects_total = 0
        self._high_level_failures = []
        self._stuck_detector = StuckDetector(
            timeout_seconds=policy.progress_stall_timeout_seconds
        )
        self._stop_requested = False
        self._last_successful_artifact_path = None
        run_started = perf_counter()

        while True:
            if attempt_limit is not None and self._attempt_counter >= attempt_limit:
                break
            if runtime_limit_seconds is not None and (perf_counter() - run_started) >= runtime_limit_seconds:
                break
            if self._should_stop():
                break
            if not self._run_health_check():
                continue

            attempt_number, started, timer_start = self._begin_attempt()
            try:
                attempt = self._run_attempt(
                    attempt_number=attempt_number,
                    started=started,
                    timer_start=timer_start,
                )
            except EmulatorCommandError as exc:
                self._consecutive_failed_attempts += 1
                self._consecutive_failed_attempts_max = max(
                    self._consecutive_failed_attempts_max,
                    self._consecutive_failed_attempts,
                )
                failed_attempt = self._build_failed_attempt(
                    attempt_number=attempt_number,
                    started=started,
                    timer_start=timer_start,
                    consecutive_failures=self._consecutive_failed_attempts,
                    error_message=str(exc),
                )
                self._capture_failed_attempt_artifacts(failed_attempt)
                self._failed_attempts.append(failed_attempt)
                append_timeline_event(
                    self.run_context.timeline_path,
                    TimelineEvent(
                        event="attempt_failed",
                        timestamp=utc_now(),
                        details=failed_attempt,
                    ),
                )
                if self._consecutive_failed_attempts > policy.attempt_failure_recovery_limit:
                    append_timeline_event(
                        self.run_context.timeline_path,
                        TimelineEvent(
                            event="attempt_failure_terminal",
                            timestamp=utc_now(),
                            details=failed_attempt,
                        ),
                    )
                    raise EmulatorCommandError(
                        "Exceeded consecutive Lua attempt failure recovery limit "
                        f"({policy.attempt_failure_recovery_limit}) after attempt {attempt_number}: {exc}"
                    ) from exc

                self._recover_after_failed_attempt(attempt_number=attempt_number, error_message=str(exc))
                continue

            self._attempts.append(attempt)
            self._consecutive_failed_attempts = 0
            self._stuck_detector.mark_progress()
            self._capture_last_successful_artifact()
            append_timeline_event(
                self.run_context.timeline_path,
                TimelineEvent(
                    event="attempt_completed",
                    timestamp=utc_now(),
                    details={
                        "attempt": attempt["attempt"],
                        "pid": attempt["pid"],
                        "is_shiny": attempt["is_shiny"],
                    },
                ),
            )

            if self.config.method.capture_encounter_screenshot and attempt_number == 1:
                self.emulator.capture_screenshot(self.run_context.frames_dir / "attempt_0001.png")

            self._maybe_heal(attempt)

            if attempt["is_shiny"]:
                self._shiny_found = True
                self._shiny_attempt = attempt
                if self.config.method.capture_shiny_screenshot:
                    self.emulator.capture_screenshot(
                        self.run_context.frames_dir / f"attempt_{attempt_number:04d}_shiny.png"
                    )
                if self.config.method.catch is not None:
                    append_timeline_event(
                        self.run_context.timeline_path,
                        TimelineEvent(
                            event="shiny_caught" if attempt["caught"] else "shiny_catch_failed",
                            timestamp=utc_now(),
                            details={
                                "attempt": attempt["attempt"],
                                "caught": attempt["caught"],
                                "catch_throws": attempt["catch_throws"],
                                "catch_ball_id": attempt["catch_ball_id"],
                            },
                        ),
                    )
                if policy.stop_on_shiny:
                    break

        return self.result_snapshot()

    def _should_stop(self) -> bool:
        sentinel_path = Path(self.config.storage.root) / "STOP"
        if sentinel_path.exists():
            try:
                sentinel_path.unlink()
            except OSError:
                pass
            self._stop_requested = True
            return True
        return False

    def _run_health_check(self) -> bool:
        now = utc_now()
        frame = self.emulator.current_frame()
        detection = self._stuck_detector.evaluate({"current_frame": frame, "now": now})
        if not detection["stuck"]:
            return True

        reason = detection["reason"]
        details = detection["details"]
        if reason == "emulator_disconnected":
            self._emulator_disconnects_total += 1
            self._recover_after_high_level_failure(
                reason="emulator_disconnected",
                details={
                    "attempt_cursor": self._attempt_counter + 1,
                    "emulator_disconnects_total": self._emulator_disconnects_total,
                },
            )
        elif reason == "emulator_frame_stalled":
            self._progress_stalls_total += 1
            self._recover_after_high_level_failure(
                reason="emulator_frame_stalled",
                details={
                    "attempt_cursor": self._attempt_counter + 1,
                    "current_frame": details["current_frame"],
                    "stalled_seconds": details["stalled_seconds"],
                    "progress_stalls_total": self._progress_stalls_total,
                },
            )
        else:
            self._progress_stalls_total += 1
            self._recover_after_high_level_failure(
                reason="attempt_progress_stalled",
                details={
                    "attempt_cursor": self._attempt_counter + 1,
                    "seconds_since_last_success": details["seconds_since_last_success"],
                    "progress_stalls_total": self._progress_stalls_total,
                },
            )
        return False

    def _recover_after_high_level_failure(self, *, reason: str, details: dict[str, Any]) -> None:
        self._high_level_recoveries_total += 1
        failure = {
            "timestamp": utc_now().isoformat(),
            "reason": reason,
            "recovery_count": self._high_level_recoveries_total,
            "details": details,
        }
        self._capture_high_level_failure_artifacts(failure)
        self._high_level_failures.append(failure)
        self._lua_client.close()
        append_timeline_event(
            self.run_context.timeline_path,
            TimelineEvent(
                event="high_level_recovery",
                timestamp=utc_now(),
                details=failure,
            ),
        )
        if self._high_level_recoveries_total > self.config.policy.high_level_recovery_limit:
            append_timeline_event(
                self.run_context.timeline_path,
                TimelineEvent(
                    event="high_level_recovery_terminal",
                    timestamp=utc_now(),
                    details=failure,
                ),
            )
            raise EmulatorCommandError(
                "Exceeded high-level recovery limit "
                f"({self.config.policy.high_level_recovery_limit}) after {reason}."
            )

    def _capture_high_level_failure_artifacts(self, failure: dict[str, Any]) -> None:
        recovery_count = failure["recovery_count"]
        screenshot_path = self.run_context.frames_dir / f"high_level_failure_{recovery_count:04d}.png"
        try:
            self.emulator.capture_screenshot(screenshot_path)
        except Exception:
            failure["artifact_path"] = None
        else:
            failure["artifact_path"] = str(screenshot_path)

        payload_path = self.run_context.memory_dir / f"high_level_failure_{recovery_count:04d}.json"
        payload = {
            "reason": failure["reason"],
            "timestamp": failure["timestamp"],
            "recovery_count": recovery_count,
            "details": failure["details"],
            "attempts_total": self._attempt_counter,
            "attempts_succeeded_total": len(self._attempts),
            "failed_attempts_total": len(self._failed_attempts),
            "recoveries_total": self._recoveries_total,
            "high_level_recoveries_total": self._high_level_recoveries_total,
        }
        payload_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        failure["diagnostic_path"] = str(payload_path)

    def _build_failed_attempt(
        self,
        *,
        attempt_number: int,
        started,
        timer_start: float,
        consecutive_failures: int,
        error_message: str,
    ) -> dict[str, Any]:
        duration_seconds = perf_counter() - timer_start
        finished = utc_now()
        result = FailedEncounterAttemptResult(
            attempt=attempt_number,
            started_at=started.isoformat(),
            finished_at=finished.isoformat(),
            duration_seconds=round(duration_seconds, 3),
            jitter_frames=0,
            consecutive_failures=consecutive_failures,
            error_message=error_message,
        )
        return asdict(result)

    def _recover_after_failed_attempt(self, *, attempt_number: int, error_message: str) -> None:
        self._recoveries_total += 1
        self._lua_client.close()
        append_timeline_event(
            self.run_context.timeline_path,
            TimelineEvent(
                event="attempt_recovery",
                timestamp=utc_now(),
                details={
                    "attempt": attempt_number,
                    "recovery_count": self._recoveries_total,
                    "consecutive_failures": self._consecutive_failed_attempts,
                    "error_message": error_message,
                },
            ),
        )

    def _capture_last_successful_artifact(self) -> None:
        stable_path = self.run_context.frames_dir / "last_successful.png"
        try:
            self.emulator.capture_screenshot(stable_path)
        except Exception:
            return
        self._last_successful_artifact_path = str(stable_path)

    def _capture_failed_attempt_artifacts(self, failed_attempt: dict[str, Any]) -> None:
        attempt_number = failed_attempt["attempt"]
        artifact_path = self.run_context.frames_dir / f"attempt_{attempt_number:04d}_failure.png"
        try:
            self.emulator.capture_screenshot(artifact_path)
        except Exception:
            failed_attempt["artifact_path"] = None
        else:
            failed_attempt["artifact_path"] = str(artifact_path)
        if self._last_successful_artifact_path is None:
            failed_attempt["last_successful_artifact_path"] = None
            return
        frozen_path = self.run_context.frames_dir / f"attempt_{attempt_number:04d}_last_successful.png"
        try:
            shutil.copyfile(self._last_successful_artifact_path, frozen_path)
        except Exception:
            failed_attempt["last_successful_artifact_path"] = self._last_successful_artifact_path
        else:
            failed_attempt["last_successful_artifact_path"] = str(frozen_path)

    def _maybe_heal(self, attempt: dict[str, Any]) -> None:
        if self.config.method.heal_strategy == "none":
            return
        # "potion" and "pokemon_center" heal strategies are not yet implemented.

    def result_snapshot(self) -> dict[str, Any]:
        attempts = list(self._attempts)
        failed_attempts = list(self._failed_attempts)
        runtime_seconds = round(
            sum(attempt["duration_seconds"] for attempt in attempts)
            + sum(attempt["duration_seconds"] for attempt in failed_attempts),
            3,
        )
        attempts_succeeded_total = len(attempts)
        failed_attempts_total = len(failed_attempts)
        attempts_total = attempts_succeeded_total + failed_attempts_total
        attempt_rate_per_min = (
            round((attempts_succeeded_total / runtime_seconds) * 60, 3) if runtime_seconds else 0.0
        )
        attempt_failure_rate = round(failed_attempts_total / attempts_total, 4) if attempts_total else 0.0
        distinct_pid_count = len({attempt["pid"] for attempt in attempts})
        duplicate_pid_count = attempts_succeeded_total - distinct_pid_count

        return {
            "method_kind": self.config.method.kind,
            "target_label": self.config.method.target_label,
            "party_slot": self.config.method.party_slot,
            "jitter_frames_min": 0,
            "jitter_frames_max": 0,
            "attempts_total": attempts_total,
            "attempts_succeeded_total": attempts_succeeded_total,
            "failed_attempts_total": failed_attempts_total,
            "runtime_seconds": runtime_seconds,
            "attempt_rate_per_min": attempt_rate_per_min,
            "attempt_failure_rate": attempt_failure_rate,
            "recoveries_total": self._recoveries_total,
            "consecutive_failed_attempts_max": self._consecutive_failed_attempts_max,
            "high_level_recoveries_total": self._high_level_recoveries_total,
            "progress_stalls_total": self._progress_stalls_total,
            "emulator_disconnects_total": self._emulator_disconnects_total,
            "distinct_pid_count": distinct_pid_count,
            "duplicate_pid_count": duplicate_pid_count,
            "shiny_found": self._shiny_found,
            "shiny_attempt": self._shiny_attempt,
            "stop_requested": self._stop_requested,
            "attempts": attempts,
            "failed_attempts": failed_attempts,
            "last_failed_attempt": failed_attempts[-1] if failed_attempts else None,
            "last_high_level_failure": self._high_level_failures[-1] if self._high_level_failures else None,
            "high_level_failures": list(self._high_level_failures),
        }

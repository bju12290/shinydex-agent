from __future__ import annotations

import shutil
from dataclasses import asdict, dataclass
import secrets
from time import perf_counter
from typing import Any

from shinydex_agent.config.models import AgentConfig
from shinydex_agent.core.run_context import RunContext
from shinydex_agent.core.timeline import TimelineEvent, append_timeline_event
from shinydex_agent.emulator.base import EmulatorAdapter
from shinydex_agent.emulator.errors import EmulatorCommandError
from shinydex_agent.methods.base import MethodRunner
from shinydex_agent.methods.soft_reset_starter_lua import SoftResetStarterLuaClient
from shinydex_agent.utils.time import utc_now


@dataclass(slots=True)
class StarterAttemptResult:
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


@dataclass(slots=True)
class FailedStarterAttemptResult:
    attempt: int
    started_at: str
    finished_at: str
    duration_seconds: float
    jitter_frames: int
    consecutive_failures: int
    error_message: str
    artifact_path: str | None = None
    last_successful_artifact_path: str | None = None


class SoftResetStarterRunner(MethodRunner):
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
        self._has_soft_reset_action = any(action.kind == "soft_reset" for action in config.method.actions)
        if self.state_path is None and not self._has_soft_reset_action:
            raise ValueError("soft_reset_starter requires method.state_path or emulator.state_path.")
        if not config.method.actions:
            raise ValueError("soft_reset_starter requires at least one configured action.")
        self._attempt_counter = 0
        self._attempts: list[dict[str, Any]] = []
        self._failed_attempts: list[dict[str, Any]] = []
        self._shiny_found = False
        self._shiny_attempt: dict[str, Any] | None = None
        self._recoveries_total = 0
        self._consecutive_failed_attempts = 0
        self._consecutive_failed_attempts_max = 0
        self._last_successful_artifact_path: str | None = None
        self._lua_client = SoftResetStarterLuaClient(
            host=self.config.emulator.lua_worker_host,
            port=self.config.emulator.lua_worker_port,
            timeout_seconds=self.config.emulator.lua_worker_timeout_seconds,
        )

    def close(self) -> None:
        self._lua_client.close()

    def _roll_attempt_jitter(self) -> int:
        minimum = self.config.method.jitter_frames_min
        maximum = self.config.method.jitter_frames_max
        if maximum <= minimum:
            return minimum
        return minimum + secrets.randbelow(maximum - minimum + 1)

    def _begin_attempt(self) -> tuple[int, int, Any, float]:
        self._attempt_counter += 1
        attempt_number = self._attempt_counter
        jitter_frames = self._roll_attempt_jitter()
        started = utc_now()
        timer_start = perf_counter()
        return attempt_number, jitter_frames, started, timer_start

    def _run_attempt(
        self,
        *,
        attempt_number: int,
        jitter_frames: int,
        started,
        timer_start: float,
    ) -> dict[str, Any]:
        observed = self._lua_client.run_attempt(
            config=self.config,
            attempt_number=attempt_number,
            jitter_frames=jitter_frames,
        )
        duration_seconds = perf_counter() - timer_start
        finished = utc_now()
        result = StarterAttemptResult(
            attempt=attempt_number,
            started_at=started.isoformat(),
            finished_at=finished.isoformat(),
            duration_seconds=round(duration_seconds, 3),
            jitter_frames=observed["jitter_frames"],
            pid=observed["pid"],
            species=observed["species"],
            level=observed["level"],
            hp=observed["hp"],
            max_hp=observed["max_hp"],
            personality=observed["personality"],
            ot_id=observed["ot_id"],
            shiny_value=observed["shiny_value"],
            is_shiny=observed["is_shiny"],
        )
        return asdict(result)

    def step(self) -> dict[str, Any]:
        attempt_number, jitter_frames, started, timer_start = self._begin_attempt()
        return self._run_attempt(
            attempt_number=attempt_number,
            jitter_frames=jitter_frames,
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
            raise ValueError("soft_reset_starter requires policy.attempt_limit or policy.runtime_limit_hours.")

        self._attempts = []
        self._failed_attempts = []
        self._shiny_found = False
        self._shiny_attempt = None
        self._recoveries_total = 0
        self._consecutive_failed_attempts = 0
        self._consecutive_failed_attempts_max = 0
        self._last_successful_artifact_path = None
        run_started = perf_counter()

        while True:
            if attempt_limit is not None and self._attempt_counter >= attempt_limit:
                break
            if runtime_limit_seconds is not None and (perf_counter() - run_started) >= runtime_limit_seconds:
                break

            attempt_number, jitter_frames, started, timer_start = self._begin_attempt()
            try:
                attempt = self._run_attempt(
                    attempt_number=attempt_number,
                    jitter_frames=jitter_frames,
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
                    jitter_frames=jitter_frames,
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
            attempt_number = attempt["attempt"]
            self._capture_last_successful_artifact()
            append_timeline_event(
                self.run_context.timeline_path,
                TimelineEvent(
                    event="attempt_completed",
                    timestamp=utc_now(),
                    details={
                        "attempt": attempt_number,
                        "pid": attempt["pid"],
                        "is_shiny": attempt["is_shiny"],
                        "jitter_frames": attempt["jitter_frames"],
                    },
                ),
            )

            if self.config.method.capture_first_attempt and attempt_number == 1:
                self.emulator.capture_screenshot(self.run_context.frames_dir / "attempt_0001.png")

            if attempt["is_shiny"]:
                self._shiny_found = True
                self._shiny_attempt = attempt
                if self.config.method.capture_shiny_screenshot:
                    self.emulator.capture_screenshot(
                        self.run_context.frames_dir / f"attempt_{attempt_number:04d}_shiny.png"
                    )
                if policy.stop_on_shiny:
                    break

        return self.result_snapshot()

    def _build_failed_attempt(
        self,
        *,
        attempt_number: int,
        jitter_frames: int,
        started,
        timer_start: float,
        consecutive_failures: int,
        error_message: str,
    ) -> dict[str, Any]:
        duration_seconds = perf_counter() - timer_start
        finished = utc_now()
        result = FailedStarterAttemptResult(
            attempt=attempt_number,
            started_at=started.isoformat(),
            finished_at=finished.isoformat(),
            duration_seconds=round(duration_seconds, 3),
            jitter_frames=jitter_frames,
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
        frozen_last_successful_path = self.run_context.frames_dir / f"attempt_{attempt_number:04d}_last_successful.png"
        try:
            shutil.copyfile(self._last_successful_artifact_path, frozen_last_successful_path)
        except Exception:
            failed_attempt["last_successful_artifact_path"] = self._last_successful_artifact_path
        else:
            failed_attempt["last_successful_artifact_path"] = str(frozen_last_successful_path)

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
            "jitter_frames_min": self.config.method.jitter_frames_min,
            "jitter_frames_max": self.config.method.jitter_frames_max,
            "attempts_total": attempts_total,
            "attempts_succeeded_total": attempts_succeeded_total,
            "failed_attempts_total": failed_attempts_total,
            "runtime_seconds": runtime_seconds,
            "attempt_rate_per_min": attempt_rate_per_min,
            "attempt_failure_rate": attempt_failure_rate,
            "recoveries_total": self._recoveries_total,
            "consecutive_failed_attempts_max": self._consecutive_failed_attempts_max,
            "distinct_pid_count": distinct_pid_count,
            "duplicate_pid_count": duplicate_pid_count,
            "shiny_found": self._shiny_found,
            "shiny_attempt": self._shiny_attempt,
            "attempts": attempts,
            "failed_attempts": failed_attempts,
            "last_failed_attempt": failed_attempts[-1] if failed_attempts else None,
        }

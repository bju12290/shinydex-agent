from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from shinydex_agent.config.models import AgentConfig
from shinydex_agent.core.artifacts import write_yaml
from shinydex_agent.core.reporting import write_run_report
from shinydex_agent.core.run_context import RunContext
from shinydex_agent.core.timeline import TimelineEvent, append_timeline_event
from shinydex_agent.emulator.mgba_http import MgbaHttpAdapter
from shinydex_agent.methods.base import MethodRunner
from shinydex_agent.methods.random_encounter import RandomEncounterRunner
from shinydex_agent.methods.soft_reset_starter import SoftResetStarterRunner
from shinydex_agent.storage.db import mark_caught, store_attempts, store_run
from shinydex_agent.storage.models import AttemptRecord, RunRecord
from shinydex_agent.utils.hashing import sha256_file
from shinydex_agent.utils.time import utc_now


@dataclass(slots=True)
class Orchestrator:
    config: AgentConfig

    def run(self) -> dict:
        run_context = RunContext.create(Path(self.config.storage.root))
        adapter = MgbaHttpAdapter(base_url=self.config.emulator.base_url)
        started = utc_now()
        active_rom_path = self.config.emulator.rom_path.expanduser().resolve() if self.config.emulator.rom_path else None
        probe = None
        rom_identity = {
            "rom_path": str(active_rom_path) if active_rom_path is not None else None,
            "sha256": None,
            "game_title": None,
            "game_code": None,
            "checksum": None,
        }
        result = self._empty_result()
        status = "failed"
        error_message: str | None = None
        runner: MethodRunner | None = None
        exception_to_raise: Exception | None = None

        try:
            write_yaml(run_context.config_snapshot_path, self.config.model_dump(mode="json"))
            append_timeline_event(
                run_context.timeline_path,
                TimelineEvent(
                    event="run_started",
                    timestamp=started,
                    details={
                        "method_kind": self.config.method.kind,
                        "game_id": self.config.project.game_id,
                    },
                ),
            )
            if self.config.emulator.rom_path is not None:
                adapter.load_rom(self.config.emulator.rom_path)
            probe = adapter.probe()
            rom_identity = {
                "rom_path": str(active_rom_path) if active_rom_path is not None else None,
                "sha256": sha256_file(active_rom_path) if active_rom_path is not None else None,
                "game_title": probe.game_title,
                "game_code": probe.game_code,
                "checksum": probe.checksum,
            }

            if self.config.method.kind == "soft_reset_starter":
                runner_cls: type[MethodRunner] = SoftResetStarterRunner
            elif self.config.method.kind == "random_encounter":
                runner_cls = RandomEncounterRunner
            else:
                raise ValueError(f"Unsupported method kind: {self.config.method.kind!r}")

            runner = runner_cls(
                config=self.config,
                emulator=adapter,
                run_context=run_context,
            )
            result = runner.run()
            if result["shiny_found"]:
                status = "succeeded"
            elif result.get("stop_requested"):
                status = "stopped"
            else:
                status = "completed"
        except KeyboardInterrupt:
            status = "stopped"
            error_message = "Interrupted by user."
            if runner is not None:
                result = runner.result_snapshot()
        except Exception as exc:
            status = "failed"
            error_message = str(exc)
            if runner is not None:
                result = runner.result_snapshot()
            exception_to_raise = exc
        finally:
            if runner is not None:
                runner.close()
            adapter.close()

        finished = utc_now()
        summary = self._build_summary(
            run_context=run_context,
            started=started,
            finished=finished,
            result=result,
            probe=probe,
            rom_identity=rom_identity,
            status=status,
            error_message=error_message,
        )
        append_timeline_event(
            run_context.timeline_path,
            TimelineEvent(
                event=self._timeline_event_name(status),
                timestamp=finished,
                details={
                    "status": status,
                    "attempts_total": result["attempts_total"],
                    "attempts_succeeded_total": result["attempts_succeeded_total"],
                    "failed_attempts_total": result["failed_attempts_total"],
                    "attempt_failure_rate": result["attempt_failure_rate"],
                    "recoveries_total": result["recoveries_total"],
                    "consecutive_failed_attempts_max": result["consecutive_failed_attempts_max"],
                    "high_level_recoveries_total": result["high_level_recoveries_total"],
                    "progress_stalls_total": result["progress_stalls_total"],
                    "emulator_disconnects_total": result["emulator_disconnects_total"],
                    "shiny_found": result["shiny_found"],
                    "error_message": error_message,
                },
            ),
        )
        write_run_report(run_context, summary)
        db_path = Path(self.config.storage.db)
        store_run(
            db_path,
            RunRecord(
                run_id=run_context.run_id,
                status=status,
                started_at=summary["started_at"],
                finished_at=summary["finished_at"],
                game_id=summary["game_id"],
                method_kind=summary["method_kind"],
                target_label=summary["target_label"],
                shiny_found=summary["shiny_found"],
                attempts_total=summary["attempts_total"],
                failed_attempts_total=summary["failed_attempts_total"],
                runtime_seconds=summary["runtime_seconds"],
                attempt_rate_per_min=summary["attempt_rate_per_min"],
                distinct_pid_count=summary["distinct_pid_count"],
                duplicate_pid_count=summary["duplicate_pid_count"],
                high_level_recoveries_total=summary["high_level_recoveries_total"],
                progress_stalls_total=summary["progress_stalls_total"],
                emulator_disconnects_total=summary["emulator_disconnects_total"],
                summary_path=run_context.summary_path,
                report_path=run_context.report_path,
            ),
        )
        store_attempts(
            db_path,
            [
                AttemptRecord(
                    run_id=run_context.run_id,
                    attempt=attempt["attempt"],
                    pid=attempt["pid"],
                    personality=attempt["personality"],
                    ot_id=attempt["ot_id"],
                    shiny_value=attempt["shiny_value"],
                    is_shiny=attempt["is_shiny"],
                    species=attempt["species"],
                    level=attempt["level"],
                    hp=attempt["hp"],
                    max_hp=attempt["max_hp"],
                    jitter_frames=attempt["jitter_frames"],
                    started_at=attempt["started_at"],
                    finished_at=attempt["finished_at"],
                    duration_seconds=attempt["duration_seconds"],
                )
                for attempt in result["attempts"]
            ],
        )
        if summary["shiny_found"] and summary.get("shiny_attempt"):
            attempt = summary["shiny_attempt"]
            # soft_reset_starter results have no "caught" key — the shiny is always kept
            is_caught = attempt.get("caught", True)
            if is_caught:
                mark_caught(
                    db_path,
                    game_id=self.config.project.game_id,
                    species_id=attempt["species"],
                    run_id=run_context.run_id,
                    caught_at=summary["finished_at"],
                )
        if exception_to_raise is not None:
            raise exception_to_raise
        return {"summary": summary, "run_context": run_context}

    def _build_summary(
        self,
        *,
        run_context: RunContext,
        started,
        finished,
        result: dict[str, Any],
        probe,
        rom_identity: dict[str, Any],
        status: str,
        error_message: str | None,
    ) -> dict[str, Any]:
        state_path = self.config.method.state_path or self.config.emulator.state_path
        return {
            "run_id": run_context.run_id,
            "timestamp": finished.isoformat(),
            "started_at": started.isoformat(),
            "finished_at": finished.isoformat(),
            "status": status,
            "error_message": error_message,
            "game_id": self.config.project.game_id,
            "method_kind": result["method_kind"],
            "target_label": result["target_label"],
            "state_path": str(state_path) if state_path is not None else None,
            "config_snapshot_path": str(run_context.config_snapshot_path),
            "emulator_probe": probe.model_dump(mode="json") if probe is not None else None,
            "rom_identity": rom_identity,
            "attempt_limit": self.config.policy.attempt_limit,
            "runtime_limit_hours": self.config.policy.runtime_limit_hours,
            "attempt_failure_recovery_limit": self.config.policy.attempt_failure_recovery_limit,
            "progress_stall_timeout_seconds": self.config.policy.progress_stall_timeout_seconds,
            "high_level_recovery_limit": self.config.policy.high_level_recovery_limit,
            "jitter_frames_min": result["jitter_frames_min"],
            "jitter_frames_max": result["jitter_frames_max"],
            "attempts_total": result["attempts_total"],
            "attempts_succeeded_total": result["attempts_succeeded_total"],
            "failed_attempts_total": result["failed_attempts_total"],
            "runtime_seconds": result["runtime_seconds"],
            "attempt_rate_per_min": result["attempt_rate_per_min"],
            "attempt_failure_rate": result["attempt_failure_rate"],
            "recoveries_total": result["recoveries_total"],
            "consecutive_failed_attempts_max": result["consecutive_failed_attempts_max"],
            "high_level_recoveries_total": result["high_level_recoveries_total"],
            "progress_stalls_total": result["progress_stalls_total"],
            "emulator_disconnects_total": result["emulator_disconnects_total"],
            "distinct_pid_count": result["distinct_pid_count"],
            "duplicate_pid_count": result["duplicate_pid_count"],
            "shiny_found": result["shiny_found"],
            "shiny_attempt": result["shiny_attempt"],
            "last_attempt": result["attempts"][-1] if result["attempts"] else None,
            "last_failed_attempt": result["last_failed_attempt"],
            "last_high_level_failure": result["last_high_level_failure"],
            "failed_attempts": result["failed_attempts"],
            "high_level_failures": result["high_level_failures"],
        }

    def _empty_result(self) -> dict[str, Any]:
        return {
            "method_kind": self.config.method.kind,
            "target_label": self.config.method.target_label,
            "party_slot": self.config.method.party_slot,
            "jitter_frames_min": getattr(self.config.method, "jitter_frames_min", 0),
            "jitter_frames_max": getattr(self.config.method, "jitter_frames_max", 0),
            "attempts_total": 0,
            "attempts_succeeded_total": 0,
            "failed_attempts_total": 0,
            "runtime_seconds": 0.0,
            "attempt_rate_per_min": 0.0,
            "attempt_failure_rate": 0.0,
            "recoveries_total": 0,
            "consecutive_failed_attempts_max": 0,
            "high_level_recoveries_total": 0,
            "progress_stalls_total": 0,
            "emulator_disconnects_total": 0,
            "distinct_pid_count": 0,
            "duplicate_pid_count": 0,
            "shiny_found": False,
            "shiny_attempt": None,
            "stop_requested": False,
            "attempts": [],
            "failed_attempts": [],
            "last_failed_attempt": None,
            "last_high_level_failure": None,
            "high_level_failures": [],
        }

    def _timeline_event_name(self, status: str) -> str:
        if status == "failed":
            return "run_failed"
        if status == "stopped":
            return "run_stopped"
        return "run_completed"

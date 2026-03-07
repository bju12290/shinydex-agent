import json
from pathlib import Path
from tempfile import TemporaryDirectory
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from shinydex_agent.core.orchestrator import Orchestrator
from shinydex_agent.storage.db import list_runs


class _FakeProbe:
    base_url = "http://127.0.0.1:5000"
    game_title = "POKEMON FIRE"
    game_code = "BPRE"
    checksum = "1234"

    def model_dump(self, mode: str = "json") -> dict:
        return {
            "base_url": self.base_url,
            "platform": "gba",
            "game_title": self.game_title,
            "game_code": self.game_code,
            "checksum": self.checksum,
            "current_frame": 42,
            "memory_domains": ["iwram", "wram"],
        }


class _FakeAdapter:
    def __init__(self, *, base_url: str) -> None:
        self.base_url = base_url

    def load_rom(self, rom_path: Path) -> None:
        return None

    def probe(self) -> _FakeProbe:
        return _FakeProbe()

    def close(self) -> None:
        return None


class _StoppedRunner:
    def __init__(self, **kwargs) -> None:
        self._result = {
            "method_kind": "soft_reset_starter",
            "target_label": "Bulbasaur",
            "party_slot": 1,
            "jitter_frames_min": 0,
            "jitter_frames_max": 30,
            "attempts_total": 1,
            "attempts_succeeded_total": 1,
            "failed_attempts_total": 0,
            "runtime_seconds": 12.0,
            "attempt_rate_per_min": 5.0,
            "attempt_failure_rate": 0.0,
            "recoveries_total": 0,
            "consecutive_failed_attempts_max": 0,
            "high_level_recoveries_total": 0,
            "progress_stalls_total": 0,
            "emulator_disconnects_total": 0,
            "distinct_pid_count": 1,
            "duplicate_pid_count": 0,
            "shiny_found": False,
            "shiny_attempt": None,
            "attempts": [
                {
                    "attempt": 1,
                    "pid": 123,
                    "personality": 123,
                    "ot_id": 456,
                    "shiny_value": 789,
                    "is_shiny": False,
                    "species": 1,
                    "level": 5,
                    "hp": 20,
                    "max_hp": 20,
                    "jitter_frames": 7,
                    "started_at": "2026-03-01T00:00:00+00:00",
                    "finished_at": "2026-03-01T00:00:12+00:00",
                    "duration_seconds": 12.0,
                }
            ],
            "failed_attempts": [],
            "last_failed_attempt": None,
            "last_high_level_failure": None,
            "high_level_failures": [],
        }

    def run(self) -> dict:
        raise KeyboardInterrupt()

    def result_snapshot(self) -> dict:
        return self._result

    def close(self) -> None:
        return None


class _FailedRunner:
    def __init__(self, **kwargs) -> None:
        self._result = {
            "method_kind": "soft_reset_starter",
            "target_label": "Bulbasaur",
            "party_slot": 1,
            "jitter_frames_min": 0,
            "jitter_frames_max": 30,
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
            "attempts": [],
            "failed_attempts": [],
            "last_failed_attempt": None,
            "last_high_level_failure": None,
            "high_level_failures": [],
        }

    def run(self) -> dict:
        raise ValueError("boom")

    def result_snapshot(self) -> dict:
        return self._result

    def close(self) -> None:
        return None


class _SentinelStoppedRunner(_StoppedRunner):
    def run(self) -> dict:
        return {**self._result, "stop_requested": True}


class _RandomEncounterRunner(_StoppedRunner):
    """Fake runner for random_encounter dispatch tests."""

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self._result = {**self._result, "method_kind": "random_encounter"}

    def run(self) -> dict:
        return {**self._result, "stop_requested": False}


class _Namespace:
    def __init__(self, **kwargs) -> None:
        for key, value in kwargs.items():
            setattr(self, key, value)


class _FakeConfig:
    def __init__(self, root: Path) -> None:
        self.project = _Namespace(game_id="pokemon_firered_us")
        self.emulator = _Namespace(base_url="http://127.0.0.1:5000", rom_path=None, state_path=None)
        self.method = _Namespace(
            kind="soft_reset_starter",
            target_label="Bulbasaur",
            state_path=None,
            party_slot=1,
            jitter_frames_min=0,
            jitter_frames_max=30,
        )
        self.policy = _Namespace(
            attempt_limit=100,
            runtime_limit_hours=None,
            attempt_failure_recovery_limit=3,
            progress_stall_timeout_seconds=300.0,
            high_level_recovery_limit=3,
        )
        self.storage = _Namespace(root=root, db=root / "runs.db")

    def model_dump(self, mode: str = "json") -> dict:
        return {
            "project": {"game_id": self.project.game_id},
            "emulator": {"base_url": self.emulator.base_url, "rom_path": None, "state_path": None},
            "method": {
                "kind": self.method.kind,
                "target_label": self.method.target_label,
                "state_path": None,
                "party_slot": self.method.party_slot,
                "jitter_frames_min": self.method.jitter_frames_min,
                "jitter_frames_max": self.method.jitter_frames_max,
            },
            "policy": {
                "attempt_limit": self.policy.attempt_limit,
                "runtime_limit_hours": self.policy.runtime_limit_hours,
                "attempt_failure_recovery_limit": self.policy.attempt_failure_recovery_limit,
                "progress_stall_timeout_seconds": self.policy.progress_stall_timeout_seconds,
                "high_level_recovery_limit": self.policy.high_level_recovery_limit,
            },
            "storage": {"root": str(self.storage.root), "db": str(self.storage.db)},
        }


class _FakeREConfig(_FakeConfig):
    """Fake config with method.kind == random_encounter for dispatch tests."""

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.method = _Namespace(
            kind="random_encounter",
            target_label=None,
            state_path=None,
            party_slot=1,
        )

    def model_dump(self, mode: str = "json") -> dict:
        return {
            "project": {"game_id": self.project.game_id},
            "emulator": {"base_url": self.emulator.base_url, "rom_path": None, "state_path": None},
            "method": {
                "kind": "random_encounter",
                "target_label": None,
                "state_path": None,
                "party_slot": self.method.party_slot,
            },
            "policy": {
                "attempt_limit": self.policy.attempt_limit,
                "runtime_limit_hours": self.policy.runtime_limit_hours,
                "attempt_failure_recovery_limit": self.policy.attempt_failure_recovery_limit,
                "progress_stall_timeout_seconds": self.policy.progress_stall_timeout_seconds,
                "high_level_recovery_limit": self.policy.high_level_recovery_limit,
            },
            "storage": {"root": str(self.storage.root), "db": str(self.storage.db)},
        }


class OrchestratorTests(unittest.TestCase):
    def test_run_records_stopped_status_on_interrupt(self) -> None:
        with TemporaryDirectory() as temp_dir:
            config = _FakeConfig(Path(temp_dir))
            with patch("shinydex_agent.core.orchestrator.MgbaHttpAdapter", _FakeAdapter), patch(
                "shinydex_agent.core.orchestrator.SoftResetStarterRunner", _StoppedRunner
            ):
                result = Orchestrator(config=config).run()

            summary = result["summary"]
            self.assertEqual(summary["status"], "stopped")
            self.assertEqual(summary["attempts_total"], 1)
            self.assertEqual(summary["last_attempt"]["pid"], 123)

            runs = list_runs(config.storage.db, limit=5)
            self.assertEqual(runs[0].status, "stopped")
            self.assertEqual(runs[0].attempts_total, 1)

    def test_run_records_failed_status_on_exception(self) -> None:
        with TemporaryDirectory() as temp_dir:
            config = _FakeConfig(Path(temp_dir))
            with patch("shinydex_agent.core.orchestrator.MgbaHttpAdapter", _FakeAdapter), patch(
                "shinydex_agent.core.orchestrator.SoftResetStarterRunner", _FailedRunner
            ):
                with self.assertRaisesRegex(ValueError, "boom"):
                    Orchestrator(config=config).run()

            runs = list_runs(config.storage.db, limit=5)
            self.assertEqual(runs[0].status, "failed")
            self.assertEqual(runs[0].attempts_total, 0)

            summary_path = runs[0].summary_path
            summary = json.loads(summary_path.read_text(encoding="utf-8"))
            self.assertEqual(summary["status"], "failed")
            self.assertEqual(summary["error_message"], "boom")

    def test_run_records_stopped_status_on_sentinel_stop(self) -> None:
        with TemporaryDirectory() as temp_dir:
            config = _FakeConfig(Path(temp_dir))
            with patch("shinydex_agent.core.orchestrator.MgbaHttpAdapter", _FakeAdapter), patch(
                "shinydex_agent.core.orchestrator.SoftResetStarterRunner", _SentinelStoppedRunner
            ):
                result = Orchestrator(config=config).run()

            summary = result["summary"]
            self.assertEqual(summary["status"], "stopped")
            self.assertEqual(summary["attempts_total"], 1)
            self.assertEqual(summary["last_attempt"]["pid"], 123)

            runs = list_runs(config.storage.db, limit=5)
            self.assertEqual(runs[0].status, "stopped")
            self.assertEqual(runs[0].attempts_total, 1)

    def test_dispatches_random_encounter_runner(self) -> None:
        with TemporaryDirectory() as temp_dir:
            config = _FakeREConfig(Path(temp_dir))
            with patch("shinydex_agent.core.orchestrator.MgbaHttpAdapter", _FakeAdapter), patch(
                "shinydex_agent.core.orchestrator.RandomEncounterRunner", _RandomEncounterRunner
            ):
                result = Orchestrator(config=config).run()

            summary = result["summary"]
            self.assertEqual(summary["method_kind"], "random_encounter")
            self.assertEqual(summary["status"], "completed")
            self.assertEqual(summary["attempts_total"], 1)

            runs = list_runs(config.storage.db, limit=5)
            self.assertEqual(runs[0].status, "completed")
            self.assertEqual(runs[0].method_kind, "random_encounter")

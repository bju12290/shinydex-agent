from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from typer.testing import CliRunner

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from shinydex_agent import cli
from shinydex_agent.config.load import load_config
from shinydex_agent.config.merge import merge_config_override
from shinydex_agent.config.models import AgentConfig
from shinydex_agent.core.orchestrator import Orchestrator
from shinydex_agent.storage.db import (
    get_dex_stats,
    get_next_target,
    initialize_db,
    list_dex,
    mark_caught,
    seed_shinydex,
)
from shinydex_agent.storage.models import ShinydexEntry

cli_runner = CliRunner()

PRESET_PATH = ROOT / "presets" / "gen3" / "firered_random_encounter.yaml"
AGENT_YAML = ROOT / "agent.yaml"
SEED_DATA_DIR = ROOT / "data" / "obtainable"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _entry(
    species_id: int = 1,
    pokemon_name: str = "bulbasaur",
    priority: int = 10,
    hunting_method: str = "soft_reset_starter",
    encounter_rate: float = 0.0,
    preset_name: str = "gen3/firered_soft_reset",
    config_override: str | None = None,
    location: str | None = None,
    group_id: str | None = None,
    group_default: bool = True,
) -> ShinydexEntry:
    return ShinydexEntry(
        id=None,
        game_id="pokemon_firered_us",
        species_id=species_id,
        pokemon_name=pokemon_name,
        hunting_method=hunting_method,
        encounter_rate=encounter_rate,
        priority=priority,
        preset_name=preset_name,
        config_override=config_override,
        location=location,
        group_id=group_id,
        group_default=group_default,
        caught=False,
        caught_run_id=None,
        caught_at=None,
    )


# ---------------------------------------------------------------------------
# Storage tests
# ---------------------------------------------------------------------------

class ShinydexStorageTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(self._tmp, ignore_errors=True))
        self.db = Path(self._tmp) / "shinydex_agent.db"

    def _three_entries(self) -> list[ShinydexEntry]:
        return [
            _entry(species_id=1, pokemon_name="bulbasaur", priority=10),
            _entry(species_id=4, pokemon_name="charmander", priority=20),
            _entry(species_id=7, pokemon_name="squirtle", priority=30),
        ]

    def test_seed_creates_entries(self) -> None:
        seed_shinydex(self.db, self._three_entries())
        entries = list_dex(self.db, "pokemon_firered_us")
        self.assertEqual(len(entries), 3)
        self.assertEqual(entries[0].pokemon_name, "bulbasaur")

    def test_seed_is_idempotent(self) -> None:
        entries = self._three_entries()
        seed_shinydex(self.db, entries)
        seed_shinydex(self.db, entries)
        result = list_dex(self.db, "pokemon_firered_us")
        self.assertEqual(len(result), 3)

    def test_seed_preserves_caught(self) -> None:
        seed_shinydex(self.db, self._three_entries())
        mark_caught(
            self.db,
            game_id="pokemon_firered_us",
            species_id=1,
            run_id="run-abc",
            caught_at="2026-03-13T00:00:00+00:00",
        )
        # Re-seed — caught status must survive
        seed_shinydex(self.db, self._three_entries())
        caught = list_dex(self.db, "pokemon_firered_us", caught=True)
        self.assertEqual(len(caught), 1)
        self.assertEqual(caught[0].species_id, 1)

    def test_mark_caught(self) -> None:
        seed_shinydex(self.db, [_entry(species_id=1)])
        mark_caught(
            self.db,
            game_id="pokemon_firered_us",
            species_id=1,
            run_id="run-xyz",
            caught_at="2026-03-13T12:00:00+00:00",
        )
        entries = list_dex(self.db, "pokemon_firered_us")
        self.assertTrue(entries[0].caught)
        self.assertEqual(entries[0].caught_run_id, "run-xyz")
        self.assertEqual(entries[0].caught_at, "2026-03-13T12:00:00+00:00")

    def test_get_next_target_skips_caught(self) -> None:
        seed_shinydex(self.db, self._three_entries())
        mark_caught(
            self.db,
            game_id="pokemon_firered_us",
            species_id=1,
            run_id="run-1",
            caught_at="2026-03-13T00:00:00+00:00",
        )
        target = get_next_target(self.db, "pokemon_firered_us")
        self.assertIsNotNone(target)
        self.assertEqual(target.species_id, 4)

    def test_get_next_target_orders_by_priority(self) -> None:
        # Insert in reverse priority order to confirm SQL ordering
        seed_shinydex(self.db, [
            _entry(species_id=7, pokemon_name="squirtle", priority=30),
            _entry(species_id=4, pokemon_name="charmander", priority=20),
            _entry(species_id=1, pokemon_name="bulbasaur", priority=10),
        ])
        target = get_next_target(self.db, "pokemon_firered_us")
        self.assertEqual(target.species_id, 1)

    def test_get_next_target_none_when_all_caught(self) -> None:
        seed_shinydex(self.db, [_entry(species_id=1)])
        mark_caught(
            self.db,
            game_id="pokemon_firered_us",
            species_id=1,
            run_id="run-1",
            caught_at="2026-03-13T00:00:00+00:00",
        )
        target = get_next_target(self.db, "pokemon_firered_us")
        self.assertIsNone(target)

    def test_get_next_target_returns_none_when_db_missing(self) -> None:
        target = get_next_target(self.db, "pokemon_firered_us")
        self.assertIsNone(target)

    def test_list_dex_filter_caught_true(self) -> None:
        seed_shinydex(self.db, self._three_entries())
        mark_caught(
            self.db,
            game_id="pokemon_firered_us",
            species_id=1,
            run_id="run-1",
            caught_at="2026-03-13T00:00:00+00:00",
        )
        caught = list_dex(self.db, "pokemon_firered_us", caught=True)
        self.assertEqual(len(caught), 1)
        self.assertEqual(caught[0].species_id, 1)

    def test_list_dex_filter_caught_false(self) -> None:
        seed_shinydex(self.db, self._three_entries())
        mark_caught(
            self.db,
            game_id="pokemon_firered_us",
            species_id=1,
            run_id="run-1",
            caught_at="2026-03-13T00:00:00+00:00",
        )
        uncaught = list_dex(self.db, "pokemon_firered_us", caught=False)
        self.assertEqual(len(uncaught), 2)
        species = {e.species_id for e in uncaught}
        self.assertNotIn(1, species)

    def test_get_dex_stats(self) -> None:
        seed_shinydex(self.db, self._three_entries())
        mark_caught(
            self.db,
            game_id="pokemon_firered_us",
            species_id=1,
            run_id="run-1",
            caught_at="2026-03-13T00:00:00+00:00",
        )
        stats = get_dex_stats(self.db, "pokemon_firered_us")
        self.assertEqual(stats["total"], 3)
        self.assertEqual(stats["caught"], 1)
        self.assertEqual(stats["remaining"], 2)

    def test_get_dex_stats_empty_when_db_missing(self) -> None:
        stats = get_dex_stats(self.db, "pokemon_firered_us")
        self.assertEqual(stats["total"], 0)


# ---------------------------------------------------------------------------
# Config merge tests
# ---------------------------------------------------------------------------

class ConfigMergeTests(unittest.TestCase):
    def _base(self) -> AgentConfig:
        return load_config(PRESET_PATH)

    def test_merge_adds_catch_config(self) -> None:
        base = self._base()
        override = json.dumps({
            "method": {
                "catch": {
                    "preferred_balls": ["Ultra Ball"],
                    "max_throw_attempts": 20,
                }
            }
        })
        merged = merge_config_override(base, override)
        self.assertIsNotNone(merged.method.catch)
        self.assertEqual(merged.method.catch.preferred_balls, ["Ultra Ball"])
        self.assertEqual(merged.method.catch.max_throw_attempts, 20)

    def test_merge_overrides_target_label(self) -> None:
        base = self._base()
        override = json.dumps({"method": {"target_label": "Rattata"}})
        merged = merge_config_override(base, override)
        self.assertEqual(merged.method.target_label, "Rattata")

    def test_merge_does_not_mutate_base(self) -> None:
        base = self._base()
        original_label = base.method.target_label
        override = json.dumps({"method": {"target_label": "Ekans"}})
        merge_config_override(base, override)
        self.assertEqual(base.method.target_label, original_label)

    def test_merge_invalid_key_raises(self) -> None:
        from pydantic import ValidationError
        base = self._base()
        override = json.dumps({"method": {"nonexistent_key": True}})
        with self.assertRaises(ValidationError):
            merge_config_override(base, override)


# ---------------------------------------------------------------------------
# Orchestrator caught-hook tests
# ---------------------------------------------------------------------------

class _FakeProbe:
    game_title = "POKEMON FIRE"
    game_code = "BPRE"
    checksum = "1234"

    def model_dump(self, mode: str = "json") -> dict:
        return {
            "base_url": "http://127.0.0.1:5000",
            "platform": "gba",
            "game_title": self.game_title,
            "game_code": self.game_code,
            "checksum": self.checksum,
            "current_frame": 0,
            "memory_domains": [],
        }


class _FakeAdapter:
    def __init__(self, *, base_url: str) -> None:
        pass

    def load_rom(self, rom_path: Path) -> None:
        pass

    def probe(self) -> _FakeProbe:
        return _FakeProbe()

    def close(self) -> None:
        pass


def _base_result(**overrides) -> dict:
    base = {
        "method_kind": "random_encounter",
        "target_label": "Rattata",
        "party_slot": 1,
        "jitter_frames_min": 0,
        "jitter_frames_max": 0,
        "attempts_total": 1,
        "attempts_succeeded_total": 1,
        "failed_attempts_total": 0,
        "runtime_seconds": 10.0,
        "attempt_rate_per_min": 6.0,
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
        "stop_requested": False,
        "attempts": [
            {
                "attempt": 1,
                "pid": 999,
                "personality": 999,
                "ot_id": 1,
                "shiny_value": 0,
                "is_shiny": False,
                "species": 19,
                "level": 3,
                "hp": 15,
                "max_hp": 15,
                "jitter_frames": 0,
                "started_at": "2026-03-13T00:00:00+00:00",
                "finished_at": "2026-03-13T00:00:10+00:00",
                "duration_seconds": 10.0,
                "caught": False,
                "catch_throws": 0,
                "catch_ball_id": 0,
            }
        ],
        "failed_attempts": [],
        "last_failed_attempt": None,
        "last_high_level_failure": None,
        "high_level_failures": [],
    }
    base.update(overrides)
    return base


class _Namespace:
    def __init__(self, **kwargs) -> None:
        for k, v in kwargs.items():
            setattr(self, k, v)


class _FakeConfig:
    def __init__(self, root: Path) -> None:
        self.project = _Namespace(game_id="pokemon_firered_us")
        self.emulator = _Namespace(base_url="http://127.0.0.1:5000", rom_path=None, state_path=None)
        self.method = _Namespace(
            kind="random_encounter",
            target_label=None,
            state_path=None,
            party_slot=1,
        )
        self.policy = _Namespace(
            attempt_limit=1,
            runtime_limit_hours=None,
            attempt_failure_recovery_limit=3,
            progress_stall_timeout_seconds=300.0,
            high_level_recovery_limit=3,
        )
        self.storage = _Namespace(root=root, db=root / "shinydex_agent.db")

    def model_dump(self, mode: str = "json") -> dict:
        return {
            "project": {"game_id": self.project.game_id},
            "emulator": {"base_url": self.emulator.base_url, "rom_path": None, "state_path": None},
            "method": {"kind": "random_encounter", "target_label": None, "state_path": None, "party_slot": 1},
            "policy": {
                "attempt_limit": self.policy.attempt_limit,
                "runtime_limit_hours": None,
                "attempt_failure_recovery_limit": 3,
                "progress_stall_timeout_seconds": 300.0,
                "high_level_recovery_limit": 3,
            },
            "storage": {"root": str(self.storage.root), "db": str(self.storage.db)},
        }


class _ShinyRunner:
    """Fake runner that reports a shiny encounter that was caught."""

    def __init__(self, *, species_id: int = 19, caught: bool = True, include_caught_key: bool = True, **kwargs) -> None:
        shiny_attempt = {
            "attempt": 1,
            "pid": 42,
            "personality": 42,
            "ot_id": 1,
            "shiny_value": 0,
            "is_shiny": True,
            "species": species_id,
            "level": 3,
            "hp": 15,
            "max_hp": 15,
            "jitter_frames": 0,
            "started_at": "2026-03-13T00:00:00+00:00",
            "finished_at": "2026-03-13T00:00:10+00:00",
            "duration_seconds": 10.0,
            "catch_throws": 1,
            "catch_ball_id": 2,
        }
        if include_caught_key:
            shiny_attempt["caught"] = caught
        attempt_list = [{**shiny_attempt, "is_shiny": True}]
        self._result = _base_result(
            shiny_found=True,
            shiny_attempt=shiny_attempt,
            attempts=attempt_list,
        )

    def run(self) -> dict:
        return self._result

    def result_snapshot(self) -> dict:
        return self._result

    def close(self) -> None:
        pass


class OrchestratorCaughtHookTests(unittest.TestCase):
    def _run_orchestrator(self, runner_cls, species_id: int = 19) -> Path:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = _FakeConfig(root)
            seed_shinydex(
                config.storage.db,
                [_entry(species_id=species_id, hunting_method="random_encounter")],
            )
            with (
                patch("shinydex_agent.core.orchestrator.MgbaHttpAdapter", _FakeAdapter),
                patch("shinydex_agent.core.orchestrator.RandomEncounterRunner", runner_cls),
            ):
                Orchestrator(config=config).run()
            entries = list_dex(config.storage.db, "pokemon_firered_us")
            return entries

    def test_orchestrator_marks_caught_on_shiny_caught(self) -> None:
        entries = self._run_orchestrator(
            lambda **kw: _ShinyRunner(species_id=19, caught=True, **kw)
        )
        self.assertTrue(entries[0].caught)
        self.assertIsNotNone(entries[0].caught_run_id)

    def test_orchestrator_skips_mark_when_not_caught(self) -> None:
        entries = self._run_orchestrator(
            lambda **kw: _ShinyRunner(species_id=19, caught=False, **kw)
        )
        self.assertFalse(entries[0].caught)
        self.assertIsNone(entries[0].caught_run_id)

    def test_orchestrator_marks_caught_for_soft_reset_no_caught_key(self) -> None:
        """soft_reset_starter results have no 'caught' key — should default to True."""

        class _SoftResetShinyRunner(_ShinyRunner):
            def __init__(self, **kw):
                super().__init__(species_id=1, caught=True, include_caught_key=False, **kw)
                self._result["method_kind"] = "soft_reset_starter"

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = _FakeConfig(root)
            config.method = _Namespace(
                kind="soft_reset_starter",
                target_label="Bulbasaur",
                state_path=None,
                party_slot=1,
                jitter_frames_min=0,
                jitter_frames_max=30,
            )
            seed_shinydex(
                config.storage.db,
                [_entry(species_id=1, pokemon_name="bulbasaur")],
            )
            with (
                patch("shinydex_agent.core.orchestrator.MgbaHttpAdapter", _FakeAdapter),
                patch("shinydex_agent.core.orchestrator.SoftResetStarterRunner", _SoftResetShinyRunner),
            ):
                Orchestrator(config=config).run()
            entries = list_dex(config.storage.db, "pokemon_firered_us")
            self.assertTrue(entries[0].caught)


# ---------------------------------------------------------------------------
# CLI tests
# ---------------------------------------------------------------------------

class InitDexCliTests(unittest.TestCase):
    def test_init_dex_seeds_entries(self, tmp_path: Path | None = None) -> None:
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "test.db"
            result = cli_runner.invoke(cli.app, [
                "init-dex",
                "--config", str(AGENT_YAML),
                "--db-path", str(db),
                "--data-dir", str(SEED_DATA_DIR),
            ])
            self.assertEqual(result.exit_code, 0, result.output)
            self.assertIn("Seeded", result.output)
            entries = list_dex(db, "pokemon_firered_us")
            self.assertGreater(len(entries), 0)

    def test_init_dex_missing_seed_file_exits_1(self) -> None:
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "test.db"
            result = cli_runner.invoke(cli.app, [
                "init-dex",
                "--config", str(AGENT_YAML),
                "--db-path", str(db),
                "--data-dir", str(Path(tmp) / "no_such_dir"),
            ])
            self.assertEqual(result.exit_code, 1)


class DexStatusCliTests(unittest.TestCase):
    def _seeded_db(self, tmp: str) -> Path:
        db = Path(tmp) / "test.db"
        cli_runner.invoke(cli.app, [
            "init-dex",
            "--config", str(AGENT_YAML),
            "--db-path", str(db),
            "--data-dir", str(SEED_DATA_DIR),
        ])
        return db

    def test_dex_status_text_output(self) -> None:
        with TemporaryDirectory() as tmp:
            db = self._seeded_db(tmp)
            result = cli_runner.invoke(cli.app, [
                "dex-status",
                "--config", str(AGENT_YAML),
                "--db-path", str(db),
            ])
            self.assertEqual(result.exit_code, 0, result.output)
            self.assertIn("Caught:", result.output)
            self.assertIn("Next:", result.output)

    def test_dex_status_json_output(self) -> None:
        with TemporaryDirectory() as tmp:
            db = self._seeded_db(tmp)
            result = cli_runner.invoke(cli.app, [
                "dex-status",
                "--config", str(AGENT_YAML),
                "--db-path", str(db),
                "--json",
            ])
            self.assertEqual(result.exit_code, 0, result.output)
            data = json.loads(result.output)
            self.assertIn("total", data)
            self.assertIn("caught", data)
            self.assertIn("remaining", data)
            self.assertIn("next_target", data)

    def test_dex_status_empty_db_prompts_init(self) -> None:
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "empty.db"
            result = cli_runner.invoke(cli.app, [
                "dex-status",
                "--config", str(AGENT_YAML),
                "--db-path", str(db),
            ])
            self.assertEqual(result.exit_code, 0)
            self.assertIn("init-dex", result.output)


class PlanCliTests(unittest.TestCase):
    def _seeded_db(self, tmp: str) -> Path:
        db = Path(tmp) / "test.db"
        cli_runner.invoke(cli.app, [
            "init-dex",
            "--config", str(AGENT_YAML),
            "--db-path", str(db),
            "--data-dir", str(SEED_DATA_DIR),
        ])
        return db

    def test_plan_text_output(self) -> None:
        with TemporaryDirectory() as tmp:
            db = self._seeded_db(tmp)
            result = cli_runner.invoke(cli.app, [
                "plan",
                "--config", str(AGENT_YAML),
                "--db-path", str(db),
            ])
            self.assertEqual(result.exit_code, 0, result.output)
            self.assertIn("Next target:", result.output)
            self.assertIn("Run with:", result.output)
            self.assertIn("shinydex run", result.output)

    def test_plan_json_output(self) -> None:
        with TemporaryDirectory() as tmp:
            db = self._seeded_db(tmp)
            result = cli_runner.invoke(cli.app, [
                "plan",
                "--config", str(AGENT_YAML),
                "--db-path", str(db),
                "--json",
            ])
            self.assertEqual(result.exit_code, 0, result.output)
            data = json.loads(result.output)
            self.assertIn("species_id", data)
            self.assertIn("pokemon_name", data)
            self.assertIn("suggested_command", data)

    def test_plan_run_fires_orchestrator(self) -> None:
        """--run should call Orchestrator with the merged config."""
        with TemporaryDirectory() as tmp:
            db = self._seeded_db(tmp)

            class _FakeOrchestrator:
                captured_config = None

                def __init__(self, *, config):
                    _FakeOrchestrator.captured_config = config

                def run(self):
                    return {
                        "summary": {
                            "run_id": "run-test",
                            "status": "completed",
                            "shiny_found": False,
                            "attempts_total": 1,
                            "attempt_limit": 1,
                            "runtime_limit_hours": None,
                        },
                        "run_context": type("RC", (), {"run_dir": Path(tmp)})(),
                    }

            with patch("shinydex_agent.cli.Orchestrator", _FakeOrchestrator):
                result = cli_runner.invoke(cli.app, [
                    "plan",
                    "--config", str(AGENT_YAML),
                    "--db-path", str(db),
                    "--run",
                ])

            self.assertEqual(result.exit_code, 0, result.output)
            self.assertIn("Running:", result.output)
            self.assertIsNotNone(_FakeOrchestrator.captured_config)
            # config_override for squirtle (group_default starter) sets target_label
            self.assertEqual(_FakeOrchestrator.captured_config.method.target_label, "Squirtle")

    def test_plan_all_caught_exits_0(self) -> None:
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "test.db"
            seed_shinydex(db, [_entry(species_id=1)])
            mark_caught(
                db,
                game_id="pokemon_firered_us",
                species_id=1,
                run_id="run-done",
                caught_at="2026-03-13T00:00:00+00:00",
            )
            result = cli_runner.invoke(cli.app, [
                "plan",
                "--config", str(AGENT_YAML),
                "--db-path", str(db),
            ])
            self.assertEqual(result.exit_code, 0)
            self.assertIn("All shinies caught", result.output)


if __name__ == "__main__":
    unittest.main()

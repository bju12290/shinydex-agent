from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from shinydex_agent.config.models import AgentConfig, InputActionConfig, RandomEncounterConfig
from shinydex_agent.core.run_context import RunContext
from shinydex_agent.emulator.errors import EmulatorCommandError
from shinydex_agent.methods.random_encounter import RandomEncounterRunner
from shinydex_agent.methods.random_encounter_lua import RandomEncounterLuaClient


def _make_config(attempt_limit: int = 3) -> AgentConfig:
    config = AgentConfig(
        method=RandomEncounterConfig(
            route_actions=[
                InputActionConfig(kind="tap", button="Up", repeat=4),
            ],
            capture_encounter_screenshot=False,
            capture_shiny_screenshot=False,
        )
    )
    config.policy.attempt_limit = attempt_limit
    config.policy.runtime_limit_hours = None
    return config


_FAKE_ENCOUNTER = {
    "pid": 42,
    "species": 23,
    "level": 15,
    "hp": 30,
    "max_hp": 30,
    "personality": 42,
    "ot_id": 12345,
    "shiny_value": 9999,
    "is_shiny": False,
}

_SHINY_ENCOUNTER = {**_FAKE_ENCOUNTER, "shiny_value": 3, "is_shiny": True}


class _FakeEmulator:
    def __init__(self) -> None:
        self._frame = 0

    def current_frame(self) -> int:
        self._frame += 1
        return self._frame

    def capture_screenshot(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fake-png")


class RandomEncounterRunnerTests(unittest.TestCase):
    def test_run_returns_correct_result_keys(self) -> None:
        config = _make_config(attempt_limit=2)
        with TemporaryDirectory() as temp_dir:
            run_context = RunContext.create(Path(temp_dir))
            runner = RandomEncounterRunner(
                config=config,
                emulator=_FakeEmulator(),
                run_context=run_context,
            )
            with patch.object(RandomEncounterLuaClient, "run_attempt", return_value=_FAKE_ENCOUNTER):
                result = runner.run()

        self.assertEqual(result["method_kind"], "random_encounter")
        self.assertEqual(result["attempts_total"], 2)
        self.assertEqual(result["attempts_succeeded_total"], 2)
        self.assertEqual(result["failed_attempts_total"], 0)
        self.assertFalse(result["shiny_found"])
        self.assertIsNone(result["shiny_attempt"])
        self.assertFalse(result["stop_requested"])
        self.assertEqual(result["jitter_frames_min"], 0)
        self.assertEqual(result["jitter_frames_max"], 0)
        self.assertEqual(result["attempts"][0]["pid"], 42)
        self.assertEqual(result["attempts"][0]["jitter_frames"], 0)

    def test_run_stops_on_attempt_limit(self) -> None:
        config = _make_config(attempt_limit=3)
        with TemporaryDirectory() as temp_dir:
            run_context = RunContext.create(Path(temp_dir))
            runner = RandomEncounterRunner(
                config=config,
                emulator=_FakeEmulator(),
                run_context=run_context,
            )
            with patch.object(RandomEncounterLuaClient, "run_attempt", return_value=_FAKE_ENCOUNTER):
                result = runner.run()

        self.assertEqual(result["attempts_total"], 3)

    def test_run_stops_on_sentinel(self) -> None:
        config = _make_config(attempt_limit=100)
        with TemporaryDirectory() as temp_dir:
            run_context = RunContext.create(Path(temp_dir))
            sentinel_path = Path(config.storage.root) / "STOP"
            sentinel_path.parent.mkdir(parents=True, exist_ok=True)
            sentinel_path.write_text("stop", encoding="utf-8")

            runner = RandomEncounterRunner(
                config=config,
                emulator=_FakeEmulator(),
                run_context=run_context,
            )
            with patch.object(RandomEncounterLuaClient, "run_attempt", return_value=_FAKE_ENCOUNTER):
                result = runner.run()

        self.assertTrue(result["stop_requested"])
        self.assertEqual(result["attempts_total"], 0)

    def test_run_stops_on_shiny_when_stop_on_shiny_is_true(self) -> None:
        config = _make_config(attempt_limit=100)
        config.policy.stop_on_shiny = True
        with TemporaryDirectory() as temp_dir:
            run_context = RunContext.create(Path(temp_dir))
            runner = RandomEncounterRunner(
                config=config,
                emulator=_FakeEmulator(),
                run_context=run_context,
            )
            with patch.object(RandomEncounterLuaClient, "run_attempt", return_value=_SHINY_ENCOUNTER):
                result = runner.run()

        self.assertTrue(result["shiny_found"])
        self.assertEqual(result["attempts_total"], 1)
        self.assertIsNotNone(result["shiny_attempt"])

    def test_run_recovers_from_failed_attempt(self) -> None:
        config = _make_config(attempt_limit=2)
        with TemporaryDirectory() as temp_dir:
            run_context = RunContext.create(Path(temp_dir))
            runner = RandomEncounterRunner(
                config=config,
                emulator=_FakeEmulator(),
                run_context=run_context,
            )
            with patch.object(
                RandomEncounterLuaClient,
                "run_attempt",
                side_effect=[
                    EmulatorCommandError("Checkpoint was not satisfied."),
                    _FAKE_ENCOUNTER,
                ],
            ):
                result = runner.run()

        self.assertEqual(result["attempts_total"], 2)
        self.assertEqual(result["attempts_succeeded_total"], 1)
        self.assertEqual(result["failed_attempts_total"], 1)
        self.assertEqual(result["recoveries_total"], 1)
        self.assertIn("Checkpoint was not satisfied", result["last_failed_attempt"]["error_message"])

    def test_requires_route_actions(self) -> None:
        config = AgentConfig(method=RandomEncounterConfig(route_actions=[]))
        with TemporaryDirectory() as temp_dir:
            run_context = RunContext.create(Path(temp_dir))
            with self.assertRaises(ValueError):
                RandomEncounterRunner(
                    config=config,
                    emulator=_FakeEmulator(),
                    run_context=run_context,
                )

    def test_config_max_flee_attempts_default(self) -> None:
        config = RandomEncounterConfig(
            route_actions=[InputActionConfig(kind="tap", button="Up")],
        )
        self.assertEqual(config.max_flee_attempts, 5)

    def test_config_max_flee_attempts_zero_disables_flee(self) -> None:
        config = RandomEncounterConfig(
            route_actions=[InputActionConfig(kind="tap", button="Up")],
            max_flee_attempts=0,
        )
        self.assertEqual(config.max_flee_attempts, 0)

    def test_config_rejects_negative_max_flee_attempts(self) -> None:
        from pydantic import ValidationError
        with self.assertRaises(ValidationError):
            RandomEncounterConfig(
                route_actions=[InputActionConfig(kind="tap", button="Up")],
                max_flee_attempts=-1,
            )

    def test_run_with_flee_config_runs_normally(self) -> None:
        config = _make_config(attempt_limit=3)
        config.method.max_flee_attempts = 5
        with TemporaryDirectory() as temp_dir:
            run_context = RunContext.create(Path(temp_dir))
            runner = RandomEncounterRunner(
                config=config,
                emulator=_FakeEmulator(),
                run_context=run_context,
            )
            with patch.object(RandomEncounterLuaClient, "run_attempt", return_value=_FAKE_ENCOUNTER):
                result = runner.run()

        self.assertEqual(result["attempts_total"], 3)
        self.assertFalse(result["shiny_found"])

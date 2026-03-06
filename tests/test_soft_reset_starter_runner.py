from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from shinydex_agent.config.defaults import build_default_config
from shinydex_agent.core.run_context import RunContext
from shinydex_agent.emulator.errors import EmulatorCommandError
from shinydex_agent.methods.soft_reset_starter import SoftResetStarterRunner
from shinydex_agent.methods.soft_reset_starter_lua import SoftResetStarterLuaClient


class _FakeEmulator:
    def __init__(self) -> None:
        self._frame = 0

    def current_frame(self) -> int:
        self._frame += 1
        return self._frame

    def capture_screenshot(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fake-png")


class SoftResetStarterRunnerTests(unittest.TestCase):
    def test_run_continues_after_emulator_command_error(self) -> None:
        config = build_default_config()
        config.policy.attempt_limit = 2
        config.method.capture_first_attempt = False
        config.method.capture_shiny_screenshot = False

        with TemporaryDirectory() as temp_dir:
            run_context = RunContext.create(Path(temp_dir))
            runner = SoftResetStarterRunner(
                config=config,
                emulator=_FakeEmulator(),
                run_context=run_context,
            )

            with patch.object(
                SoftResetStarterLuaClient,
                "run_attempt",
                side_effect=[
                    EmulatorCommandError("Party slot 1 was not populated within 600 frames."),
                    {
                        "jitter_frames": 9,
                        "pid": 123,
                        "species": 1,
                        "level": 5,
                        "hp": 20,
                        "max_hp": 20,
                        "personality": 123,
                        "ot_id": 456,
                        "shiny_value": 789,
                        "is_shiny": False,
                    },
                ],
            ):
                result = runner.run()

            self.assertEqual(result["attempts_total"], 2)
            self.assertEqual(result["attempts_succeeded_total"], 1)
            self.assertEqual(result["failed_attempts_total"], 1)
            self.assertEqual(result["attempt_failure_rate"], 0.5)
            self.assertEqual(result["recoveries_total"], 1)
            self.assertEqual(result["consecutive_failed_attempts_max"], 1)
            self.assertEqual(result["high_level_recoveries_total"], 0)
            self.assertEqual(result["attempts"][0]["attempt"], 2)
            self.assertEqual(result["failed_attempts"][0]["attempt"], 1)
            self.assertIn("Party slot 1 was not populated", result["last_failed_attempt"]["error_message"])
            self.assertIsNone(result["last_failed_attempt"]["last_successful_artifact_path"])

    def test_run_stops_when_runtime_limit_is_reached(self) -> None:
        config = build_default_config()
        config.policy.attempt_limit = None
        config.policy.runtime_limit_hours = 1 / 3600
        config.method.capture_first_attempt = False
        config.method.capture_shiny_screenshot = False

        with TemporaryDirectory() as temp_dir:
            run_context = RunContext.create(Path(temp_dir))
            runner = SoftResetStarterRunner(
                config=config,
                emulator=_FakeEmulator(),
                run_context=run_context,
            )

            with patch.object(
                SoftResetStarterLuaClient,
                "run_attempt",
                return_value={
                    "jitter_frames": 9,
                    "pid": 123,
                    "species": 1,
                    "level": 5,
                    "hp": 20,
                    "max_hp": 20,
                    "personality": 123,
                    "ot_id": 456,
                    "shiny_value": 789,
                    "is_shiny": False,
                },
            ), patch(
                "shinydex_agent.methods.soft_reset_starter.perf_counter",
                side_effect=[0.0, 0.0, 0.0, 1.0, 1.1],
            ):
                result = runner.run()

            self.assertEqual(result["attempts_total"], 1)
            self.assertEqual(result["attempts_succeeded_total"], 1)
            self.assertEqual(result["failed_attempts_total"], 0)

    def test_run_fails_after_exceeding_recovery_limit(self) -> None:
        config = build_default_config()
        config.policy.attempt_limit = 10
        config.policy.attempt_failure_recovery_limit = 2
        config.method.capture_first_attempt = False
        config.method.capture_shiny_screenshot = False

        with TemporaryDirectory() as temp_dir:
            run_context = RunContext.create(Path(temp_dir))
            runner = SoftResetStarterRunner(
                config=config,
                emulator=_FakeEmulator(),
                run_context=run_context,
            )

            with patch.object(
                SoftResetStarterLuaClient,
                "run_attempt",
                side_effect=[
                    EmulatorCommandError("Party slot 1 was not populated within 600 frames."),
                    EmulatorCommandError("Party slot 1 was not populated within 600 frames."),
                    EmulatorCommandError("Party slot 1 was not populated within 600 frames."),
                ],
            ):
                with self.assertRaisesRegex(EmulatorCommandError, "Exceeded consecutive Lua attempt failure recovery limit"):
                    runner.run()

            snapshot = runner.result_snapshot()
            self.assertEqual(snapshot["attempts_total"], 3)
            self.assertEqual(snapshot["attempts_succeeded_total"], 0)
            self.assertEqual(snapshot["failed_attempts_total"], 3)
            self.assertEqual(snapshot["recoveries_total"], 2)
            self.assertEqual(snapshot["consecutive_failed_attempts_max"], 3)
            self.assertEqual(snapshot["high_level_recoveries_total"], 0)
            self.assertIsNotNone(snapshot["last_failed_attempt"]["artifact_path"])
            self.assertIsNone(snapshot["last_failed_attempt"]["last_successful_artifact_path"])
            self.assertTrue(Path(snapshot["last_failed_attempt"]["artifact_path"]).exists())

    def test_failed_attempt_captures_last_successful_artifact(self) -> None:
        config = build_default_config()
        config.policy.attempt_limit = 2
        config.method.capture_first_attempt = False
        config.method.capture_shiny_screenshot = False

        with TemporaryDirectory() as temp_dir:
            run_context = RunContext.create(Path(temp_dir))
            runner = SoftResetStarterRunner(
                config=config,
                emulator=_FakeEmulator(),
                run_context=run_context,
            )

            with patch.object(
                SoftResetStarterLuaClient,
                "run_attempt",
                side_effect=[
                    {
                        "jitter_frames": 9,
                        "pid": 123,
                        "species": 1,
                        "level": 5,
                        "hp": 20,
                        "max_hp": 20,
                        "personality": 123,
                        "ot_id": 456,
                        "shiny_value": 789,
                        "is_shiny": False,
                    },
                    EmulatorCommandError("Party slot 1 was not populated within 600 frames."),
                ],
            ):
                result = runner.run()

            self.assertEqual(result["attempts_total"], 2)
            self.assertEqual(result["attempts_succeeded_total"], 1)
            self.assertEqual(result["failed_attempts_total"], 1)
            self.assertIsNotNone(result["last_failed_attempt"]["artifact_path"])
            self.assertIsNotNone(result["last_failed_attempt"]["last_successful_artifact_path"])
            self.assertTrue(Path(result["last_failed_attempt"]["artifact_path"]).exists())
            self.assertTrue(Path(result["last_failed_attempt"]["last_successful_artifact_path"]).exists())

    def test_run_fails_after_exceeding_high_level_recovery_limit(self) -> None:
        config = build_default_config()
        config.policy.attempt_limit = 10
        config.policy.high_level_recovery_limit = 1
        config.method.capture_first_attempt = False
        config.method.capture_shiny_screenshot = False

        with TemporaryDirectory() as temp_dir:
            run_context = RunContext.create(Path(temp_dir))

            class _DisconnectedEmulator(_FakeEmulator):
                def current_frame(self) -> int | None:  # type: ignore[override]
                    return None

            runner = SoftResetStarterRunner(
                config=config,
                emulator=_DisconnectedEmulator(),
                run_context=run_context,
            )

            with self.assertRaisesRegex(EmulatorCommandError, "Exceeded high-level recovery limit"):
                runner.run()

            snapshot = runner.result_snapshot()
            self.assertEqual(snapshot["attempts_total"], 0)
            self.assertEqual(snapshot["high_level_recoveries_total"], 2)
            self.assertEqual(snapshot["emulator_disconnects_total"], 2)
            self.assertIsNotNone(snapshot["last_high_level_failure"])
            self.assertEqual(snapshot["last_high_level_failure"]["reason"], "emulator_disconnected")
            self.assertTrue(Path(snapshot["last_high_level_failure"]["diagnostic_path"]).exists())


    def test_run_stops_on_sentinel_file(self) -> None:
        config = build_default_config()
        config.policy.attempt_limit = 100
        config.method.capture_first_attempt = False
        config.method.capture_shiny_screenshot = False

        with TemporaryDirectory() as temp_dir:
            storage_root = Path(temp_dir) / "runs"
            storage_root.mkdir()
            config.storage.root = storage_root  # type: ignore[assignment]
            run_context = RunContext.create(storage_root)
            runner = SoftResetStarterRunner(
                config=config,
                emulator=_FakeEmulator(),
                run_context=run_context,
            )

            attempt_count = 0

            def fake_run_attempt(self, **kwargs):
                nonlocal attempt_count
                attempt_count += 1
                # Write sentinel after first attempt to trigger stop.
                if attempt_count == 1:
                    (storage_root / "STOP").write_text("", encoding="utf-8")
                return {
                    "jitter_frames": 4,
                    "pid": 111,
                    "species": 1,
                    "level": 5,
                    "hp": 20,
                    "max_hp": 20,
                    "personality": 111,
                    "ot_id": 222,
                    "shiny_value": 333,
                    "is_shiny": False,
                }

            with patch.object(SoftResetStarterLuaClient, "run_attempt", fake_run_attempt):
                result = runner.run()

            # Should have stopped after 1 attempt (sentinel written after attempt 1,
            # detected before attempt 2).
            self.assertEqual(result["attempts_succeeded_total"], 1)
            self.assertTrue(result["stop_requested"])
            self.assertFalse(result["shiny_found"])
            # Sentinel should have been deleted.
            self.assertFalse((storage_root / "STOP").exists())


if __name__ == "__main__":
    unittest.main()

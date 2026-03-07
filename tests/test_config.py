from pathlib import Path
from tempfile import TemporaryDirectory
import sys
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from shinydex_agent.config.defaults import build_default_config, render_default_config_yaml
from shinydex_agent.config.load import load_config
from shinydex_agent.config.models import (
    InputActionConfig,
    PolicyConfig,
    RandomEncounterConfig,
    SoftResetStarterConfig,
)


class ConfigTests(unittest.TestCase):
    def test_firered_soft_reset_preset_loads(self) -> None:
        config = load_config(REPO_ROOT / "presets/gen3/firered_soft_reset.yaml")

        self.assertEqual(config.project.game_id, "pokemon_firered_us")
        self.assertEqual(config.method.kind, "soft_reset_starter")
        self.assertEqual(config.policy.runtime_limit_hours, 12.0)

    def test_firered_random_encounter_preset_loads(self) -> None:
        config = load_config(REPO_ROOT / "presets/gen3/firered_random_encounter.yaml")

        self.assertIsInstance(config.method, RandomEncounterConfig)
        self.assertEqual(config.project.game_id, "pokemon_firered_us")
        self.assertEqual(config.method.kind, "random_encounter")
        self.assertEqual(config.policy.runtime_limit_hours, 12.0)
        self.assertGreaterEqual(len(config.method.route_actions), 1)

    def test_random_encounter_config_discriminated_union(self) -> None:
        from shinydex_agent.config.models import AgentConfig
        config = AgentConfig(method=RandomEncounterConfig(
            route_actions=[InputActionConfig(kind="tap", button="Up", repeat=4)],
        ))
        self.assertIsInstance(config.method, RandomEncounterConfig)
        self.assertEqual(config.method.kind, "random_encounter")
        self.assertEqual(config.method.heal_strategy, "none")

    def test_soft_reset_config_still_default(self) -> None:
        from shinydex_agent.config.models import AgentConfig
        config = AgentConfig()
        self.assertIsInstance(config.method, SoftResetStarterConfig)
        self.assertEqual(config.method.kind, "soft_reset_starter")

    def test_default_config_round_trip(self) -> None:
        with TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "agent.yaml"
            config_path.write_text(render_default_config_yaml(build_default_config()), encoding="utf-8")

            loaded = load_config(config_path)

            self.assertEqual(loaded.emulator.adapter, "mgba_http")
            self.assertEqual(loaded.emulator.lua_worker_port, 8765)
            self.assertEqual(loaded.storage.root, Path("runs"))
            self.assertEqual(loaded.method.kind, "soft_reset_starter")
            self.assertEqual(loaded.method.execution_backend, "lua_socket")
            self.assertTrue(loaded.method.soft_reset_includes_menu_sequence)
            self.assertGreaterEqual(len(loaded.method.actions), 1)
            self.assertTrue(loaded.method.auto_advance_until_party)

    def test_action_buttons_are_normalized(self) -> None:
        action = InputActionConfig(kind="hold", button="a", duration_frames=120)

        self.assertEqual(action.button, "A")

    def test_tap_action_defaults_to_short_press(self) -> None:
        action = InputActionConfig(kind="tap", button="A")

        self.assertEqual(action.duration_frames, 2)

    def test_wait_action_rejects_button_fields(self) -> None:
        with self.assertRaises(ValueError):
            InputActionConfig(kind="wait", button="A", duration_frames=120)

    def test_wait_until_requires_checkpoint(self) -> None:
        with self.assertRaises(ValueError):
            InputActionConfig(kind="wait_until", duration_frames=120)

    def test_wait_until_rejects_button_fields(self) -> None:
        with self.assertRaises(ValueError):
            InputActionConfig(kind="wait_until", checkpoint="party_slot_ready", button="A", duration_frames=120)

    def test_soft_reset_action_rejects_buttons(self) -> None:
        with self.assertRaises(ValueError):
            InputActionConfig(kind="soft_reset", button="A")

    def test_tap_until_requires_button(self) -> None:
        with self.assertRaises(ValueError):
            InputActionConfig(kind="tap_until", checkpoint="firered_overworld_ready", duration_frames=1620)

    def test_tap_until_requires_checkpoint(self) -> None:
        with self.assertRaises(ValueError):
            InputActionConfig(kind="tap_until", button="A", duration_frames=1620)

    def test_tap_until_rejects_buttons_list(self) -> None:
        with self.assertRaises(ValueError):
            InputActionConfig(kind="tap_until", buttons=["A", "B"], checkpoint="firered_overworld_ready", duration_frames=1620)

    def test_tap_until_accepts_tap_interval_frames(self) -> None:
        action = InputActionConfig(
            kind="tap_until",
            button="A",
            checkpoint="firered_overworld_ready",
            duration_frames=1620,
            tap_interval_frames=8,
        )
        self.assertEqual(action.tap_interval_frames, 8)
        self.assertEqual(action.button, "A")
        self.assertEqual(action.checkpoint, "firered_overworld_ready")

    def test_tap_interval_frames_minimum(self) -> None:
        with self.assertRaises(ValueError):
            InputActionConfig(kind="tap_until", button="A", checkpoint="firered_overworld_ready", tap_interval_frames=0)

    def test_walk_until_accepts_two_buttons_and_checkpoint(self) -> None:
        action = InputActionConfig(
            kind="walk_until",
            buttons=["Up", "Down"],
            checkpoint="firered_in_wild_battle",
            duration_frames=18000,
            tap_interval_frames=20,
        )
        self.assertEqual(action.buttons, ["Up", "Down"])
        self.assertEqual(action.checkpoint, "firered_in_wild_battle")

    def test_walk_until_rejects_single_button_field(self) -> None:
        with self.assertRaises(ValueError):
            InputActionConfig(kind="walk_until", button="Up", checkpoint="firered_in_wild_battle")

    def test_walk_until_rejects_wrong_button_count(self) -> None:
        with self.assertRaises(ValueError):
            InputActionConfig(kind="walk_until", buttons=["Up"], checkpoint="firered_in_wild_battle")

    def test_walk_until_requires_checkpoint(self) -> None:
        with self.assertRaises(ValueError):
            InputActionConfig(kind="walk_until", buttons=["Up", "Down"])

    def test_jitter_range_rejects_inverted_bounds(self) -> None:
        with self.assertRaises(ValueError):
            SoftResetStarterConfig(jitter_frames_min=10, jitter_frames_max=5)

    def test_runtime_limit_hours_must_be_positive(self) -> None:
        with self.assertRaises(ValueError):
            PolicyConfig(runtime_limit_hours=0)

    def test_progress_stall_timeout_seconds_must_be_positive(self) -> None:
        with self.assertRaises(ValueError):
            PolicyConfig(progress_stall_timeout_seconds=0)

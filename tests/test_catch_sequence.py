"""Tests for shiny catch sequence (Milestone 3)."""
from __future__ import annotations

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from pydantic import ValidationError

from shinydex_agent.config.models import AgentConfig, CatchConfig, InputActionConfig, RandomEncounterConfig
from shinydex_agent.methods.random_encounter_lua import BALL_NAME_TO_ITEM_ID, RandomEncounterLuaClient


# ---------------------------------------------------------------------------
# CatchConfig model validation
# ---------------------------------------------------------------------------

class TestCatchConfig(unittest.TestCase):
    def test_defaults(self) -> None:
        cfg = CatchConfig()
        self.assertEqual(cfg.preferred_balls, ["Ultra Ball", "Great Ball", "Poke Ball"])
        self.assertEqual(cfg.max_throw_attempts, 10)

    def test_custom_balls(self) -> None:
        cfg = CatchConfig(preferred_balls=["Master Ball"], max_throw_attempts=1)
        self.assertEqual(cfg.preferred_balls, ["Master Ball"])
        self.assertEqual(cfg.max_throw_attempts, 1)

    def test_max_throw_attempts_minimum(self) -> None:
        with self.assertRaises(ValidationError):
            CatchConfig(max_throw_attempts=0)

    def test_extra_fields_forbidden(self) -> None:
        with self.assertRaises(ValidationError):
            CatchConfig(unknown_field=True)  # type: ignore[call-arg]


class TestRandomEncounterConfigCatch(unittest.TestCase):
    def test_catch_defaults_to_none(self) -> None:
        cfg = RandomEncounterConfig(
            route_actions=[InputActionConfig(kind="tap", button="Up")]
        )
        self.assertIsNone(cfg.catch)

    def test_catch_set(self) -> None:
        cfg = RandomEncounterConfig(
            route_actions=[InputActionConfig(kind="tap", button="Up")],
            catch=CatchConfig(preferred_balls=["Ultra Ball"], max_throw_attempts=5),
        )
        self.assertIsNotNone(cfg.catch)
        self.assertEqual(cfg.catch.max_throw_attempts, 5)


# ---------------------------------------------------------------------------
# BALL_NAME_TO_ITEM_ID mapping
# ---------------------------------------------------------------------------

class TestBallNameToItemId(unittest.TestCase):
    def test_poke_ball(self) -> None:
        self.assertEqual(BALL_NAME_TO_ITEM_ID["Poke Ball"], 4)

    def test_ultra_ball(self) -> None:
        self.assertEqual(BALL_NAME_TO_ITEM_ID["Ultra Ball"], 2)

    def test_master_ball(self) -> None:
        self.assertEqual(BALL_NAME_TO_ITEM_ID["Master Ball"], 1)

    def test_premier_ball(self) -> None:
        self.assertEqual(BALL_NAME_TO_ITEM_ID["Premier Ball"], 12)


# ---------------------------------------------------------------------------
# _build_attempt_request includes / omits catch fields
# ---------------------------------------------------------------------------

def _make_agent_config(*, catch: CatchConfig | None = None) -> AgentConfig:
    return AgentConfig(
        method=RandomEncounterConfig(
            route_actions=[InputActionConfig(kind="tap", button="Up", repeat=4)],
            catch=catch,
        )
    )


class TestBuildAttemptRequest(unittest.TestCase):
    def _client(self) -> RandomEncounterLuaClient:
        return RandomEncounterLuaClient(host="127.0.0.1", port=8766, timeout_seconds=5.0)

    def test_no_catch_omits_catch_fields(self) -> None:
        config = _make_agent_config(catch=None)
        request = self._client()._build_attempt_request(config=config, attempt_number=1)
        self.assertNotIn("catch_enabled", request)
        self.assertNotIn("catch_preferred_balls", request)
        self.assertNotIn("catch_max_throw_attempts", request)

    def test_catch_includes_catch_fields(self) -> None:
        config = _make_agent_config(
            catch=CatchConfig(
                preferred_balls=["Ultra Ball", "Great Ball", "Poke Ball"],
                max_throw_attempts=7,
            )
        )
        request = self._client()._build_attempt_request(config=config, attempt_number=1)
        self.assertIn("catch_enabled=1", request)
        self.assertIn("catch_max_throw_attempts=7", request)
        # Ultra=2, Great=3, Poke=4 (Gen 3 item IDs, verified 2026-03-11)
        self.assertIn("catch_preferred_balls=2,3,4", request)

    def test_catch_ball_ids_comma_separated(self) -> None:
        config = _make_agent_config(
            catch=CatchConfig(preferred_balls=["Master Ball"], max_throw_attempts=1)
        )
        request = self._client()._build_attempt_request(config=config, attempt_number=1)
        self.assertIn("catch_preferred_balls=1", request)


# ---------------------------------------------------------------------------
# _parse_response handles absent catch fields gracefully
# ---------------------------------------------------------------------------

class TestParseResponse(unittest.TestCase):
    def _base_payload(self) -> str:
        return (
            "RESULT\tstatus=ok\tattempt=1"
            "\tpid=42\tpersonality=42\tot_id=12345"
            "\tshiny_value=3\tis_shiny=1"
            "\tspecies=25\tlevel=5\thp=20\tmax_hp=20"
        )

    def test_parse_without_catch_fields(self) -> None:
        result = RandomEncounterLuaClient._parse_response(self._base_payload())
        self.assertFalse(result["caught"])
        self.assertEqual(result["catch_throws"], 0)
        self.assertEqual(result["catch_ball_id"], 0)

    def test_parse_with_catch_fields_caught(self) -> None:
        payload = self._base_payload() + "\tcaught=1\tcatch_throws=3\tcatch_ball_id=3"
        result = RandomEncounterLuaClient._parse_response(payload)
        self.assertTrue(result["caught"])
        self.assertEqual(result["catch_throws"], 3)
        self.assertEqual(result["catch_ball_id"], 3)

    def test_parse_with_catch_fields_not_caught(self) -> None:
        payload = self._base_payload() + "\tcaught=0\tcatch_throws=10\tcatch_ball_id=2"
        result = RandomEncounterLuaClient._parse_response(payload)
        self.assertFalse(result["caught"])
        self.assertEqual(result["catch_throws"], 10)
        self.assertEqual(result["catch_ball_id"], 2)


if __name__ == "__main__":
    unittest.main()

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from shinydex_agent.config.defaults import build_default_config
from shinydex_agent.config.models import InputActionConfig
from shinydex_agent.emulator.errors import EmulatorCommandError
from shinydex_agent.methods.soft_reset_starter_lua import SoftResetStarterLuaClient


class SoftResetStarterLuaClientTests(unittest.TestCase):
    def test_build_attempt_request_encodes_actions(self) -> None:
        config = build_default_config()
        config.method.actions = [
            InputActionConfig(kind="soft_reset"),
            InputActionConfig(kind="tap", button="A", duration_frames=2),
            InputActionConfig(kind="wait", duration_frames=120),
            InputActionConfig(kind="wait_until", checkpoint="party_slot_ready", duration_frames=600),
            InputActionConfig(kind="hold_many", buttons=["A", "B"], duration_frames=5),
        ]
        client = SoftResetStarterLuaClient(host="127.0.0.1", port=8765, timeout_seconds=30.0)

        request = client._build_attempt_request(config=config, attempt_number=4, jitter_frames=17)

        self.assertIn("ATTEMPT", request)
        self.assertIn("attempt=4", request)
        self.assertIn("jitter_frames=17", request)
        self.assertIn("debug_logging=0", request)
        self.assertIn("soft_reset_includes_menu_sequence=1", request)
        self.assertIn(
            "actions=soft_reset,,,,2,1,20;tap,A,,,2,1,20;wait,,,,120,1,20;"
            "wait_until,,,party_slot_ready,600,1,20;hold_many,,A+B,,5,1,20",
            request,
        )

    def test_encode_tap_until_action(self) -> None:
        config = build_default_config()
        config.method.actions = [
            InputActionConfig(
                kind="tap_until",
                button="A",
                checkpoint="firered_overworld_ready",
                duration_frames=1620,
                tap_interval_frames=8,
            ),
        ]
        client = SoftResetStarterLuaClient(host="127.0.0.1", port=8765, timeout_seconds=30.0)

        request = client._build_attempt_request(config=config, attempt_number=1, jitter_frames=0)

        self.assertIn("tap_until,A,,firered_overworld_ready,1620,1,8", request)

    def test_parse_response(self) -> None:
        client = SoftResetStarterLuaClient(host="127.0.0.1", port=8765, timeout_seconds=30.0)

        response = client._parse_response(
            "RESULT\tstatus=ok\tattempt=1\tpid=1\tpersonality=2\tot_id=3\tshiny_value=4\t"
            "is_shiny=1\tspecies=5\tlevel=6\thp=7\tmax_hp=8\tjitter_frames=9"
        )

        self.assertEqual(response["pid"], 1)
        self.assertTrue(response["is_shiny"])
        self.assertEqual(response["species"], 5)

    def test_parse_response_raises_for_error_status(self) -> None:
        client = SoftResetStarterLuaClient(host="127.0.0.1", port=8765, timeout_seconds=30.0)

        with self.assertRaisesRegex(EmulatorCommandError, "Worker is busy"):
            client._parse_response("RESULT\tstatus=error\tmessage=Worker is busy.")

    def test_run_attempt_uses_send_and_receive(self) -> None:
        client = SoftResetStarterLuaClient(host="127.0.0.1", port=8765, timeout_seconds=30.0)
        config = build_default_config()

        with patch.object(SoftResetStarterLuaClient, "_ensure_connected"), patch.object(
            SoftResetStarterLuaClient, "_send_line"
        ) as send_line, patch.object(
            SoftResetStarterLuaClient,
            "_receive_line",
            return_value=(
                "RESULT\tstatus=ok\tattempt=4\tpid=1\tpersonality=2\tot_id=3\tshiny_value=4\t"
                "is_shiny=1\tspecies=5\tlevel=6\thp=7\tmax_hp=8\tjitter_frames=9"
            ),
        ):
            result = client.run_attempt(config=config, attempt_number=4, jitter_frames=17)

        send_line.assert_called_once()
        self.assertEqual(result["pid"], 1)
        self.assertEqual(result["jitter_frames"], 9)

    def test_ping_uses_status_response(self) -> None:
        client = SoftResetStarterLuaClient(host="127.0.0.1", port=8765, timeout_seconds=30.0)

        with patch.object(SoftResetStarterLuaClient, "_ensure_connected"), patch.object(
            SoftResetStarterLuaClient, "_send_line"
        ) as send_line, patch.object(
            SoftResetStarterLuaClient,
            "_receive_line",
            return_value="RESULT\tstatus=ok\tmessage=pong",
        ):
            client.ping()

        send_line.assert_called_once_with("PING\n")


if __name__ == "__main__":
    unittest.main()

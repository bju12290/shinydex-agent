from __future__ import annotations

from dataclasses import dataclass
import socket
from typing import Any

from shinydex_agent.config.models import AgentConfig, InputActionConfig
from shinydex_agent.emulator.errors import EmulatorCommandError, EmulatorConnectionError


def _hour_hand_frames(attempt_number: int, hour_hand_max_frames: int, minute_hand_max_frames: int) -> int:
    """Return the per-attempt title-screen wait for the hour-hand sweep.

    Advances one step every (minute_hand_max_frames + 1) attempts so that the
    minute hand completes a full 0–56 cycle before the hour hand advances at all.
    This is the odometer pattern: minute = fast inner wheel, hour = slow outer wheel.

    Without this, both counters increment in lockstep (hour=minute=0,1,2,...) for
    the first 57 attempts, and their combined LCG effect cycles with a short period
    (observed: 7) instead of the intended 58,368-position space.

    Hardware timer stride ~18752 ticks/frame; GCD(18752, 65536)=64 → 1024 reachable
    seeds across a 0–1023 frame sweep. Returns 0 when disabled.
    """
    if hour_hand_max_frames <= 0:
        return 0
    minute_cycle = (minute_hand_max_frames + 1) if minute_hand_max_frames > 0 else 1
    return ((attempt_number - 1) // minute_cycle) % (hour_hand_max_frames + 1)


def _minute_hand_frames(attempt_number: int, minute_hand_max_frames: int) -> int:
    """Return the per-attempt idle-wait frame count for the minute-hand sweep.

    Cycles deterministically from 0 to minute_hand_max_frames inclusive, then
    wraps. Each unique value produces a different RNG state at the moment the
    starter selection is made (confirmed: Gen 3 LCG advances during overworld
    idle frames). Returns 0 when minute_hand_max_frames is 0 (disabled).
    """
    if minute_hand_max_frames <= 0:
        return 0
    return (attempt_number - 1) % (minute_hand_max_frames + 1)


@dataclass(slots=True)
class SoftResetStarterLuaClient:
    host: str
    port: int
    timeout_seconds: float
    _connection: socket.socket | None = None

    def run_attempt(self, *, config: AgentConfig, attempt_number: int, jitter_frames: int) -> dict[str, Any]:
        self._ensure_connected()
        request = self._build_attempt_request(
            config=config,
            attempt_number=attempt_number,
            jitter_frames=jitter_frames,
        )
        self._send_line(request)
        return self._parse_response(self._receive_line())

    def ping(self) -> None:
        self._ensure_connected()
        self._send_line("PING\n")
        response = self._parse_status_response(self._receive_line())
        if response.get("status") != "ok" or response.get("message") != "pong":
            raise EmulatorCommandError(f"Unexpected Lua worker ping response: {response}")

    def close(self) -> None:
        if self._connection is None:
            return
        try:
            self._connection.close()
        finally:
            self._connection = None

    def _ensure_connected(self) -> socket.socket:
        if self._connection is not None:
            return self._connection
        try:
            connection = socket.create_connection((self.host, self.port), timeout=self.timeout_seconds)
            connection.settimeout(self.timeout_seconds)
        except OSError as exc:
            raise EmulatorConnectionError(
                f"Failed to reach mGBA Lua worker at {self.host}:{self.port}: {exc}"
            ) from exc
        self._connection = connection
        return connection

    def _send_line(self, request: str) -> None:
        connection = self._ensure_connected()
        try:
            connection.sendall(request.encode("utf-8"))
        except OSError as exc:
            self.close()
            raise EmulatorConnectionError(
                f"Failed to reach mGBA Lua worker at {self.host}:{self.port}: {exc}"
            ) from exc

    def _receive_line(self) -> str:
        connection = self._ensure_connected()
        chunks: list[bytes] = []
        try:
            while True:
                chunk = connection.recv(4096)
                if not chunk:
                    self.close()
                    raise EmulatorCommandError("mGBA Lua worker returned an empty response.")
                chunks.append(chunk)
                if b"\n" in chunk:
                    break
        except OSError as exc:
            self.close()
            raise EmulatorConnectionError(
                f"Failed to reach mGBA Lua worker at {self.host}:{self.port}: {exc}"
            ) from exc

        response = b"".join(chunks).decode("utf-8", errors="strict").strip()
        if not response:
            raise EmulatorCommandError("mGBA Lua worker returned an empty response.")
        return response

    def _build_attempt_request(self, *, config: AgentConfig, attempt_number: int, jitter_frames: int) -> str:
        state_path = config.method.state_path or config.emulator.state_path
        # Only load the savestate on the first attempt. Loading it every attempt
        # restores the hardware timer registers to the same value, which causes the
        # game to seed the RNG with the same value on every cold reboot → duplicate PIDs.
        resolved_state_path = (
            "" if (state_path is None or attempt_number != 1)
            else str(state_path.expanduser().resolve())
        )
        fields = [
            "ATTEMPT",
            f"attempt={attempt_number}",
            f"game_id={config.project.game_id}",
            f"party_slot={config.method.party_slot}",
            f"jitter_frames={jitter_frames}",
            f"hour_hand_frames={_hour_hand_frames(attempt_number, config.method.hour_hand_max_frames, config.method.minute_hand_max_frames) * 13}",
            f"soft_reset_includes_menu_sequence={1 if config.method.soft_reset_includes_menu_sequence else 0}",
            f"auto_advance_until_party={1 if config.method.auto_advance_until_party else 0}",
            f"party_ready_tap_interval_frames={config.method.party_ready_tap_interval_frames}",
            f"party_ready_timeout_frames={config.method.party_ready_timeout_frames}",
            f"pre_party_wait_frames={_minute_hand_frames(attempt_number, config.method.minute_hand_max_frames)}",
            f"debug_logging={1 if config.method.debug_logging else 0}",
            f"state_path={resolved_state_path}",
            f"actions={self._encode_actions(config.method.actions)}",
        ]
        return "\t".join(fields) + "\n"

    @staticmethod
    def _encode_actions(actions: list[InputActionConfig]) -> str:
        encoded_actions: list[str] = []
        for action in actions:
            buttons = "+".join(action.buttons)
            encoded_actions.append(
                ",".join(
                    [
                        action.kind,
                        action.button or "",
                        buttons,
                        action.checkpoint or "",
                        str(action.duration_frames),
                        str(action.repeat),
                        str(action.tap_interval_frames),
                    ]
                )
            )
        return ";".join(encoded_actions)

    @staticmethod
    def _parse_response(response: str) -> dict[str, Any]:
        payload = SoftResetStarterLuaClient._parse_status_response(response)
        status = payload.get("status")
        if status != "ok":
            message = payload.get("message", "Lua worker reported an unknown error.")
            raise EmulatorCommandError(message)

        try:
            return {
                "pid": int(payload["pid"]),
                "personality": int(payload["personality"]),
                "ot_id": int(payload["ot_id"]),
                "shiny_value": int(payload["shiny_value"]),
                "is_shiny": payload["is_shiny"] == "1",
                "species": int(payload["species"]),
                "level": int(payload["level"]),
                "hp": int(payload["hp"]),
                "max_hp": int(payload["max_hp"]),
                "jitter_frames": int(payload["jitter_frames"]),
            }
        except KeyError as exc:
            raise EmulatorCommandError(f"Incomplete Lua worker response: {response}") from exc
        except ValueError as exc:
            raise EmulatorCommandError(f"Invalid Lua worker response: {response}") from exc

    @staticmethod
    def _parse_status_response(response: str) -> dict[str, str]:
        segments = response.split("\t")
        if not segments or segments[0] != "RESULT":
            raise EmulatorCommandError(f"Unrecognized Lua worker response: {response}")

        payload: dict[str, str] = {}
        for segment in segments[1:]:
            if "=" not in segment:
                continue
            key, value = segment.split("=", 1)
            payload[key] = value
        return payload

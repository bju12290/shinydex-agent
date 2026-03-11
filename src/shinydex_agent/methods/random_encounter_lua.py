from __future__ import annotations

from dataclasses import dataclass
import socket
from typing import Any

from shinydex_agent.config.models import AgentConfig, InputActionConfig
from shinydex_agent.emulator.errors import EmulatorCommandError, EmulatorConnectionError

# Gen 3 item IDs — verified 2026-03-11 via mGBA memory scan (FireRed US).
# Master Ball=1, Ultra Ball=2, Great Ball=3, Poke Ball=4 (descending, not ascending).
BALL_NAME_TO_ITEM_ID: dict[str, int] = {
    "Master Ball": 1,
    "Ultra Ball": 2,
    "Great Ball": 3,
    "Poke Ball": 4,
    "Safari Ball": 5,
    "Net Ball": 6,
    "Dive Ball": 7,
    "Nest Ball": 8,
    "Repeat Ball": 9,
    "Timer Ball": 10,
    "Luxury Ball": 11,
    "Premier Ball": 12,
}


@dataclass(slots=True)
class RandomEncounterLuaClient:
    host: str
    port: int
    timeout_seconds: float
    _connection: socket.socket | None = None

    def run_attempt(self, *, config: AgentConfig, attempt_number: int) -> dict[str, Any]:
        self._ensure_connected()
        request = self._build_attempt_request(config=config, attempt_number=attempt_number)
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
                f"Failed to reach mGBA random encounter Lua worker at {self.host}:{self.port}: {exc}"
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
                f"Failed to reach mGBA random encounter Lua worker at {self.host}:{self.port}: {exc}"
            ) from exc

    def _receive_line(self) -> str:
        connection = self._ensure_connected()
        chunks: list[bytes] = []
        try:
            while True:
                chunk = connection.recv(4096)
                if not chunk:
                    self.close()
                    raise EmulatorCommandError("mGBA random encounter Lua worker returned an empty response.")
                chunks.append(chunk)
                if b"\n" in chunk:
                    break
        except OSError as exc:
            self.close()
            raise EmulatorConnectionError(
                f"Failed to reach mGBA random encounter Lua worker at {self.host}:{self.port}: {exc}"
            ) from exc

        response = b"".join(chunks).decode("utf-8", errors="strict").strip()
        if not response:
            raise EmulatorCommandError("mGBA random encounter Lua worker returned an empty response.")
        return response

    def _build_attempt_request(self, *, config: AgentConfig, attempt_number: int) -> str:
        state_path = config.method.state_path or config.emulator.state_path
        fields = [
            "ATTEMPT",
            f"attempt={attempt_number}",
            f"game_id={config.project.game_id}",
            f"party_slot={config.method.party_slot}",
            f"max_steps_per_attempt={config.method.max_steps_per_attempt}",
            f"debug_logging={1 if config.method.debug_logging else 0}",
            f"state_path={'' if state_path is None else str(state_path.expanduser().resolve())}",
            f"max_flee_attempts={config.method.max_flee_attempts}",
            f"flee_hp_threshold={config.method.heal_hp_threshold}",
            f"route_actions={self._encode_actions(config.method.route_actions)}",
            *(
                [
                    f"home_tile_x={config.method.home_tile.x}",
                    f"home_tile_y={config.method.home_tile.y}",
                ]
                if config.method.home_tile is not None
                else []
            ),
            *(
                [
                    "catch_enabled=1",
                    f"catch_max_throw_attempts={config.method.catch.max_throw_attempts}",
                    "catch_preferred_balls=" + ",".join(
                        str(BALL_NAME_TO_ITEM_ID.get(name, 0))
                        for name in config.method.catch.preferred_balls
                    ),
                ]
                if config.method.catch is not None
                else []
            ),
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
        payload = RandomEncounterLuaClient._parse_status_response(response)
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
                "caught": int(payload.get("caught", "0")) == 1,
                "catch_throws": int(payload.get("catch_throws", "0")),
                "catch_ball_id": int(payload.get("catch_ball_id", "0")),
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

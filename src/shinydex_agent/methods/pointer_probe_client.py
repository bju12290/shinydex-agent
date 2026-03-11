from __future__ import annotations

import socket
from dataclasses import dataclass, field
from typing import Any

from shinydex_agent.config.models import AgentConfig
from shinydex_agent.emulator.errors import EmulatorCommandError, EmulatorConnectionError

PROBE_PORT = 8767


@dataclass(slots=True)
class PointerProbeClient:
    host: str
    port: int
    timeout_seconds: float
    _connection: socket.socket | None = field(default=None, repr=False)
    _recv_buf: bytes = field(default=b"", repr=False)

    def run_probe(
        self,
        *,
        config: AgentConfig,
        passes: int = 3,
        scan_iwram: bool = False,
        sample_bmf_intro: bool = False,
    ) -> dict[str, Any]:
        """Run a pointer probe pass sequence.

        Sends a PROBE command derived from *config*, reads SAMPLE lines as
        progress (they are yielded via the returned dict after completion),
        and returns a structured result dict once all passes finish.

        The caller should monitor stderr for live SAMPLE output; this method
        blocks until the RESULT line arrives.

        Returns a dict with keys:
            passes          int     number of passes completed
            checkpoints     dict    name → {stable, cb2, task, proposed_lua}
            samples         list    raw SAMPLE dicts received during the run
            scan_diffs      list    IWRAM addresses that changed between stages
                                    (only populated when scan_iwram=True)
            bmf_transitions list    per-frame gBattleMainFunc changes during the
                                    intro window (only populated when sample_bmf_intro=True)
                                    each entry: {pass, frame_offset, bmf}
        """
        self._ensure_connected()
        request = self._build_probe_request(
            config=config, passes=passes, scan_iwram=scan_iwram, sample_bmf_intro=sample_bmf_intro
        )
        self._send_line(request)
        samples: list[dict[str, str]] = []
        scan_diffs: list[dict[str, str]] = []
        bmf_transitions: list[dict[str, str]] = []
        while True:
            line = self._receive_line()
            kind = line.split("\t", 1)[0]
            if kind == "SAMPLE":
                sample = self._parse_kv(line)
                samples.append(sample)
            elif kind == "SCAN_DIFF":
                scan_diffs.append(self._parse_kv(line))
            elif kind == "BMF_INTRO_TRANS":
                bmf_transitions.append(self._parse_kv(line))
            elif kind == "RESULT":
                payload = self._parse_kv(line)
                if payload.get("status") != "ok":
                    raise EmulatorCommandError(
                        f"Pointer probe error: {payload.get('message', 'unknown error')}"
                    )
                return self._build_result(payload, samples, scan_diffs, bmf_transitions)
            else:
                raise EmulatorCommandError(
                    f"Unexpected probe response line: {line!r}"
                )

    def read_pos(self, *, game_id: str) -> dict[str, Any]:
        """Read the player's current tile coordinates via gSaveBlock1Ptr.

        Returns a dict with keys:
            game_id         str     game_id used for the lookup
            save_block_ptr  int     IWRAM address of the gSaveBlock1Ptr slot
            save_block_base int     resolved gSaveBlock1 address
            x               int     player tile X on current map
            y               int     player tile Y on current map
        """
        self._ensure_connected()
        self._send_line(f"READ_POS\tgame_id={game_id}\n")
        line = self._receive_line()
        payload = self._parse_kv(line)
        if payload.get("status") != "ok":
            raise EmulatorCommandError(
                f"READ_POS error: {payload.get('message', 'unknown error')}"
            )
        return {
            "game_id":         payload.get("game_id", game_id),
            "save_block_ptr":  int(payload["save_block_ptr"], 16),
            "save_block_base": int(payload["save_block_base"], 16),
            "x":               int(payload["x"]),
            "y":               int(payload["y"]),
        }

    def ping(self) -> None:
        self._ensure_connected()
        self._send_line("PING\n")
        line = self._receive_line()
        payload = self._parse_kv(line)
        if payload.get("status") != "ok" or payload.get("message") != "pong":
            raise EmulatorCommandError(f"Unexpected probe ping response: {line!r}")

    def close(self) -> None:
        if self._connection is None:
            return
        try:
            self._connection.close()
        finally:
            self._connection = None
            self._recv_buf = b""

    # ---- internal ----

    def _ensure_connected(self) -> socket.socket:
        if self._connection is not None:
            return self._connection
        try:
            conn = socket.create_connection((self.host, self.port), timeout=self.timeout_seconds)
            conn.settimeout(self.timeout_seconds)
        except OSError as exc:
            raise EmulatorConnectionError(
                f"Failed to reach pointer probe at {self.host}:{self.port}: {exc}"
            ) from exc
        self._connection = conn
        return conn

    def _send_line(self, line: str) -> None:
        conn = self._ensure_connected()
        try:
            conn.sendall(line.encode("utf-8"))
        except OSError as exc:
            self.close()
            raise EmulatorConnectionError(
                f"Failed to reach pointer probe at {self.host}:{self.port}: {exc}"
            ) from exc

    def _receive_line(self) -> str:
        conn = self._ensure_connected()
        try:
            while b"\n" not in self._recv_buf:
                chunk = conn.recv(4096)
                if not chunk:
                    self.close()
                    raise EmulatorCommandError("Pointer probe returned an empty response.")
                self._recv_buf += chunk
        except OSError as exc:
            self.close()
            raise EmulatorConnectionError(
                f"Failed to reach pointer probe at {self.host}:{self.port}: {exc}"
            ) from exc
        nl = self._recv_buf.index(b"\n")
        line = self._recv_buf[:nl]
        self._recv_buf = self._recv_buf[nl + 1:]
        return line.decode("utf-8", errors="strict").strip()

    @staticmethod
    def _parse_kv(line: str) -> dict[str, str]:
        payload: dict[str, str] = {}
        for segment in line.split("\t")[1:]:
            if "=" in segment:
                key, value = segment.split("=", 1)
                payload[key] = value
        return payload

    @staticmethod
    def _build_probe_request(
        *,
        config: AgentConfig,
        passes: int,
        scan_iwram: bool = False,
        sample_bmf_intro: bool = False,
    ) -> str:
        state_path = config.method.state_path or config.emulator.state_path
        fields = [
            "PROBE",
            f"game_id={config.project.game_id}",
            f"passes={passes}",
            f"state_path={'' if state_path is None else str(state_path.expanduser().resolve())}",
            f"route_actions={PointerProbeClient._encode_actions(config.method.route_actions)}",
        ]
        if scan_iwram:
            fields.append("scan_iwram=1")
        if sample_bmf_intro:
            fields.append("sample_bmf_intro=1")
        return "\t".join(fields) + "\n"

    @staticmethod
    def _encode_actions(actions: list) -> str:
        encoded: list[str] = []
        for action in actions:
            buttons = "+".join(action.buttons)
            encoded.append(
                ",".join([
                    action.kind,
                    action.button or "",
                    buttons,
                    action.checkpoint or "",
                    str(action.duration_frames),
                    str(action.repeat),
                    str(action.tap_interval_frames),
                ])
            )
        return ";".join(encoded)

    @staticmethod
    def _build_result(
        payload: dict[str, str],
        samples: list[dict[str, str]],
        scan_diffs: list[dict[str, str]] | None = None,
        bmf_transitions: list[dict[str, str]] | None = None,
    ) -> dict[str, Any]:
        names = [n for n in (payload.get("names") or "").split(",") if n]
        passes = int(payload.get("passes", 0))
        checkpoints: dict[str, Any] = {}
        for name in names:
            cb2_str        = payload.get(f"{name}_cb2", "none")
            task_str       = payload.get(f"{name}_task", "none")
            main_state_str = payload.get(f"{name}_main_state", "none")
            main_flags_str = payload.get(f"{name}_main_flags", "none")
            stable         = payload.get(f"{name}_stable") == "1"
            cb2        = int(cb2_str, 16)        if cb2_str        != "none" else None
            task       = int(task_str, 16)       if task_str       != "none" else None
            main_state = int(main_state_str)     if main_state_str != "none" else None
            main_flags = int(main_flags_str)     if main_flags_str != "none" else None
            checkpoints[name] = {
                "stable":     stable,
                "cb2":        cb2,
                "task":       task,
                "main_state": main_state,
                "main_flags": main_flags,
                "proposed_lua": _generate_lua_stub(name, cb2, task, main_state) if stable and cb2 is not None else None,
            }
        return {
            "passes":          passes,
            "checkpoints":     checkpoints,
            "samples":         samples,
            "scan_diffs":      scan_diffs or [],
            "bmf_transitions": bmf_transitions or [],
        }


def _generate_lua_stub(name: str, cb2: int | None, task: int | None, main_state: int | None = None) -> str:
    if cb2 is None:
        return ""
    cb2_hex  = f"0x{cb2:08X}"
    task_arg = f"0x{task:08X}" if task is not None else "nil"
    if main_state is not None:
        # cb2 alone is insufficient; add gMain.state check for sub-state differentiation.
        return (
            f'  if checkpoint == "{name}" then\n'
            f"    -- cb2={cb2_hex} main_state={main_state}\n"
            f"    return matchesRuntimeState({cb2_hex}, {task_arg})\n"
            f"    -- TODO: also check gMain.state == {main_state} if cb2 is shared with other battle states\n"
            f"  end"
        )
    return (
        f'  if checkpoint == "{name}" then\n'
        f"    return matchesRuntimeState({cb2_hex}, {task_arg})\n"
        f"  end"
    )

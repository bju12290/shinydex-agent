from __future__ import annotations

from pathlib import Path
from time import sleep
from typing import Any

import httpx

from shinydex_agent.emulator.base import EmulatorAdapter, EmulatorProbe
from shinydex_agent.emulator.errors import EmulatorCommandError, EmulatorConnectionError


class ProbeResult(EmulatorProbe):
    pass


class MgbaHttpAdapter(EmulatorAdapter):
    """Thin adapter around a running mGBA-http instance."""

    def __init__(self, base_url: str, *, timeout: float = 5.0, client: httpx.Client | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self._client = client or httpx.Client(base_url=self.base_url, timeout=timeout)
        self._owns_client = client is None

    def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        try:
            response = self._client.request(method, path, **kwargs)
            response.raise_for_status()
        except httpx.RequestError as exc:
            raise EmulatorConnectionError(f"Failed to reach mGBA-http at {self.base_url}: {exc}") from exc
        except httpx.HTTPStatusError as exc:
            raise EmulatorCommandError(
                f"mGBA-http rejected {method} {path} with status {exc.response.status_code}: {exc.response.text.strip()}"
            ) from exc
        return response

    @staticmethod
    def _resolve_local_path(path: Path, *, label: str) -> Path:
        resolved = path.expanduser().resolve()
        if not resolved.exists():
            raise EmulatorCommandError(f"{label} does not exist: {resolved}")
        return resolved

    def _text_or_none(self, method: str, path: str, **kwargs: Any) -> str | None:
        response = self._request(method, path, **kwargs)
        text = response.text.strip()
        return text or None

    def _safe_text(self, method: str, path: str, **kwargs: Any) -> str | None:
        try:
            response = self._client.request(method, path, **kwargs)
            response.raise_for_status()
        except httpx.HTTPError:
            return None
        text = response.text.strip()
        return text or None

    def _safe_int(self, method: str, path: str, **kwargs: Any) -> int | None:
        text = self._safe_text(method, path, **kwargs)
        if text is None:
            return None
        try:
            return int(text)
        except ValueError:
            return None

    def probe(self) -> ProbeResult:
        platform = self._text_or_none("GET", "/core/platform")
        memory_domains_raw = self._safe_text("GET", "/coreadapter/memory")
        return ProbeResult(
            base_url=self.base_url,
            platform=platform,
            game_title=self._safe_text("GET", "/core/getgametitle"),
            game_code=self._safe_text("GET", "/core/getgamecode"),
            checksum=self._safe_text("GET", "/core/checksum"),
            current_frame=self._safe_int("GET", "/core/currentFrame"),
            memory_domains=memory_domains_raw.split(",") if memory_domains_raw else [],
        )

    def current_frame(self) -> int | None:
        return self._safe_int("GET", "/core/currentFrame")

    def reset(self) -> None:
        self._request("POST", "/coreadapter/reset")
        self.step(1)

    def load_rom(self, path: Path) -> None:
        resolved = self._resolve_local_path(path, label="ROM path")
        response = self._request("POST", "/mgba-http/extension/loadfile", params={"path": str(resolved)})
        if response.text.strip().lower() not in {"true", ""}:
            raise EmulatorCommandError(f"ROM load was rejected for {resolved}: {response.text.strip()}")

    def load_state(self, path: Path, flags: int = 0) -> None:
        resolved = self._resolve_local_path(path, label="State path")
        response = self._request("POST", "/core/loadstatefile", params={"path": str(resolved), "flags": flags})
        if response.text.strip().lower() not in {"true", ""}:
            raise EmulatorCommandError(f"State load was rejected for {resolved}: {response.text.strip()}")

    def tap_button(self, button: str) -> None:
        self._request("POST", "/mgba-http/button/hold", params={"button": button, "duration": 2})

    def hold_button(self, button: str, duration_frames: int) -> None:
        self._request("POST", "/mgba-http/button/hold", params={"button": button, "duration": duration_frames})

    def tap_buttons(self, buttons: list[str]) -> None:
        self._request("POST", "/mgba-http/button/holdmany", params={"buttons": buttons, "duration": 2})

    def hold_buttons(self, buttons: list[str], duration_frames: int) -> None:
        self._request("POST", "/mgba-http/button/holdmany", params={"buttons": buttons, "duration": duration_frames})

    def step(self, frames: int = 1) -> None:
        for _ in range(frames):
            self._request("POST", "/core/step")

    def read_u8(self, address: int) -> int:
        response = self._request("GET", "/core/read8", params={"address": hex(address)})
        return int(response.text.strip())

    def read_u16(self, address: int) -> int:
        response = self._request("GET", "/core/read16", params={"address": hex(address)})
        return int(response.text.strip())

    def read_u32(self, address: int) -> int:
        response = self._request("GET", "/core/read32", params={"address": hex(address)})
        return int(response.text.strip())

    def capture_screenshot(self, path: Path) -> None:
        resolved = path.expanduser().resolve()
        resolved.parent.mkdir(parents=True, exist_ok=True)
        self._request("POST", "/core/screenshot", params={"path": str(resolved)})
        for _ in range(5):
            if resolved.exists():
                return
            sleep(0.05)
        raise EmulatorCommandError(f"Screenshot was not written to {resolved}")

    def read_memory_u8(self, memory_domain: str, address: int) -> int:
        response = self._request(
            "GET",
            "/memorydomain/read8",
            params={"memoryDomain": memory_domain, "address": hex(address)},
        )
        return int(response.text.strip())

    def read_memory_range(self, memory_domain: str, address: int, length: int) -> bytes:
        response = self._request(
            "GET",
            "/memorydomain/readrange",
            params={"memoryDomain": memory_domain, "address": hex(address), "length": length},
        )
        raw_values = [item.strip() for item in response.text.strip().split(",") if item.strip()]
        return bytes(int(item, 16) for item in raw_values)

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

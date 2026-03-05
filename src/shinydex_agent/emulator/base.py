from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path

from pydantic import BaseModel, Field


class EmulatorProbe(BaseModel):
    base_url: str | None = None
    platform: str | None = None
    game_title: str | None = None
    game_code: str | None = None
    checksum: str | None = None
    current_frame: int | None = None
    memory_domains: list[str] = Field(default_factory=list)


class EmulatorAdapter(ABC):
    @abstractmethod
    def probe(self) -> EmulatorProbe:
        raise NotImplementedError

    @abstractmethod
    def current_frame(self) -> int | None:
        raise NotImplementedError

    @abstractmethod
    def reset(self) -> None:
        raise NotImplementedError

    @abstractmethod
    def load_rom(self, path: Path) -> None:
        raise NotImplementedError

    @abstractmethod
    def load_state(self, path: Path, flags: int = 0) -> None:
        raise NotImplementedError

    @abstractmethod
    def tap_button(self, button: str) -> None:
        raise NotImplementedError

    @abstractmethod
    def hold_button(self, button: str, duration_frames: int) -> None:
        raise NotImplementedError

    @abstractmethod
    def tap_buttons(self, buttons: list[str]) -> None:
        raise NotImplementedError

    @abstractmethod
    def hold_buttons(self, buttons: list[str], duration_frames: int) -> None:
        raise NotImplementedError

    @abstractmethod
    def step(self, frames: int = 1) -> None:
        raise NotImplementedError

    @abstractmethod
    def read_u8(self, address: int) -> int:
        raise NotImplementedError

    @abstractmethod
    def read_u16(self, address: int) -> int:
        raise NotImplementedError

    @abstractmethod
    def read_u32(self, address: int) -> int:
        raise NotImplementedError

    @abstractmethod
    def read_memory_range(self, memory_domain: str, address: int, length: int) -> bytes:
        raise NotImplementedError

    @abstractmethod
    def capture_screenshot(self, path: Path) -> None:
        raise NotImplementedError

    @abstractmethod
    def close(self) -> None:
        raise NotImplementedError

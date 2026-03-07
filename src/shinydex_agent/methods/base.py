from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class MethodRunner(ABC):
    @abstractmethod
    def step(self) -> dict[str, Any]:
        raise NotImplementedError

    @abstractmethod
    def run(self) -> dict[str, Any]:
        raise NotImplementedError

    @abstractmethod
    def result_snapshot(self) -> dict[str, Any]:
        raise NotImplementedError

    @abstractmethod
    def close(self) -> None:
        raise NotImplementedError

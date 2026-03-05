from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class Detector(ABC):
    @abstractmethod
    def evaluate(self, context: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

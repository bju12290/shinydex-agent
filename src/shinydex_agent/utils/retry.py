from __future__ import annotations

import time
from collections.abc import Callable
from typing import TypeVar

T = TypeVar("T")


def retry(call: Callable[[], T], *, attempts: int, delay_seconds: float) -> T:
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            return call()
        except Exception as exc:  # pragma: no cover - generic helper
            last_error = exc
            if attempt == attempts:
                break
            time.sleep(delay_seconds)
    assert last_error is not None
    raise last_error

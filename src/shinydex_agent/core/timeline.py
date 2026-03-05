from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any


@dataclass(slots=True)
class TimelineEvent:
    event: str
    timestamp: datetime
    details: dict[str, Any] = field(default_factory=dict)


def append_timeline_event(path: Path, event: TimelineEvent) -> None:
    existing: list[dict[str, Any]] = []
    if path.exists():
        existing = json.loads(path.read_text(encoding="utf-8"))
    payload = asdict(event)
    payload["timestamp"] = event.timestamp.isoformat()
    existing.append(payload)
    path.write_text(json.dumps(existing, indent=2), encoding="utf-8")

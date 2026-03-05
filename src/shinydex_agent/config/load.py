from __future__ import annotations

from pathlib import Path

import yaml

from shinydex_agent.config.models import AgentConfig


def load_config(path: Path) -> AgentConfig:
    payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return AgentConfig.model_validate(payload)

from __future__ import annotations

from pathlib import Path

import yaml

from shinydex_agent.config.models import AgentConfig


def load_config(path: Path) -> AgentConfig:
    config_dir = path.resolve().parent
    payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    config = AgentConfig.model_validate(payload)
    # Resolve relative paths against the config file's directory so that
    # relative state_path values work regardless of process CWD.
    if config.emulator.state_path is not None and not config.emulator.state_path.is_absolute():
        config.emulator.state_path = (config_dir / config.emulator.state_path).resolve()
    if config.method.state_path is not None and not config.method.state_path.is_absolute():
        config.method.state_path = (config_dir / config.method.state_path).resolve()
    return config

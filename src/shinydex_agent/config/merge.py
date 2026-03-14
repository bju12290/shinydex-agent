from __future__ import annotations

import json

from shinydex_agent.config.models import AgentConfig


def merge_config_override(base: AgentConfig, override_json: str) -> AgentConfig:
    """Deep-merge a JSON override blob on top of a base AgentConfig.

    Invalid override keys raise a Pydantic ValidationError early via model_validate.
    """
    base_dict = base.model_dump()
    override_dict = json.loads(override_json)
    merged = _deep_merge(base_dict, override_dict)
    return AgentConfig.model_validate(merged)


def _deep_merge(base: dict, override: dict) -> dict:
    result = dict(base)
    for key, value in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result

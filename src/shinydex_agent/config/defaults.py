from __future__ import annotations

from typing import Any

import yaml

from shinydex_agent.config.models import AgentConfig, InputActionConfig, SoftResetStarterConfig


def build_default_config() -> AgentConfig:
    return AgentConfig(
        method=SoftResetStarterConfig(
            actions=[
                InputActionConfig(kind="soft_reset"),
                InputActionConfig(kind="tap", button="A", repeat=6),
                InputActionConfig(kind="wait", duration_frames=90),
            ]
        )
    )


def render_default_config_yaml(config: AgentConfig) -> str:
    payload: dict[str, Any] = config.model_dump(mode="json")
    rendered = yaml.safe_dump(payload, sort_keys=False)
    return (
        "# Example ShinyDex config\n"
        "#\n"
        "# Usage:\n"
        "# 1. Load scripts/mgba/soft_reset_starter_worker.lua in mGBA.\n"
        "# 2. Confirm mGBA-http is running on emulator.base_url.\n"
        "# 3. Optional: run `shinydex probe --verify-lua-worker` before starting a hunt.\n"
        "# 4. Tune method.actions and the built-in menu timings against Lua behavior only.\n"
        "#\n"
        "# Attempt execution is Lua-only. Python orchestrates runs, screenshots, and reporting.\n"
        "# policy.progress_stall_timeout_seconds controls high-level wedge detection when\n"
        "# emulator frame progress stops or no successful attempts are produced for too long.\n"
        "# policy.high_level_recovery_limit bounds reconnect/recovery loops for those events.\n"
        "# `wait_until` may be used when a Lua checkpoint exists. Current checkpoint support:\n"
        "# - party_slot_ready\n"
        "# - firered_intro_input_ready\n"
        "# - firered_soft_reset_copyright_ready\n"
        "# - firered_title_input_ready\n"
        "# - firered_main_menu_input_ready\n"
        "# - firered_overworld_ready\n"
        "# - callback2:0x????????\n"
        "# - task_active:0x????????\n"
        "# With method.debug_logging: true, the Lua worker logs callback/task pointer transitions\n"
        "# so raw callback/task checkpoints can be discovered from a clean run.\n"
        "#\n"
        "# `tap_until` taps a single button at tap_interval_frames frequency until a checkpoint\n"
        "# fires or duration_frames elapses. Requires 'button' and 'checkpoint'.\n"
        "# tap_interval_frames defaults to 20 (frames between taps).\n"
        "# Example:\n"
        "#   - kind: tap_until\n"
        "#     button: A\n"
        "#     checkpoint: firered_overworld_ready\n"
        "#     duration_frames: 1620\n"
        "#     tap_interval_frames: 8\n\n"
        + rendered
    )

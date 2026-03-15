from __future__ import annotations

from pathlib import Path
from typing import Annotated, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class ProjectConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    game_id: str = "pokemon_firered_us"
    display_name: str = "Pokemon FireRed (US)"
    generation: int = 3


class EmulatorConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    adapter: str = "mgba_http"
    base_url: str = "http://127.0.0.1:5000"
    rom_path: Optional[Path] = None
    state_path: Optional[Path] = None
    lua_worker_host: str = "127.0.0.1"
    lua_worker_port: int = Field(default=8765, ge=1, le=65535)
    random_encounter_lua_worker_port: int = Field(default=8766, ge=1, le=65535)
    lua_worker_timeout_seconds: float = Field(default=30.0, gt=0)


class StorageConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    root: Path = Path("runs")
    db: Path = Path("runs/shinydex_agent.db")


class PolicyConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stop_on_shiny: bool = True
    attempt_limit: Optional[int] = 100
    runtime_limit_hours: Optional[float] = Field(default=None, gt=0)
    attempt_failure_recovery_limit: int = Field(default=3, ge=0)
    progress_stall_timeout_seconds: float = Field(default=300.0, gt=0)
    high_level_recovery_limit: int = Field(default=3, ge=0)


class InputActionConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["tap", "tap_many", "hold", "hold_many", "wait", "wait_until", "tap_until", "soft_reset", "walk_until"]
    button: Optional[str] = None
    buttons: list[str] = Field(default_factory=list)
    checkpoint: Optional[str] = None
    duration_frames: int = Field(default=2, ge=1)
    repeat: int = Field(default=1, ge=1)
    tap_interval_frames: int = Field(default=20, ge=1)

    @staticmethod
    def _normalize_button(value: str) -> str:
        canonical = {
            "a": "A",
            "b": "B",
            "l": "L",
            "r": "R",
            "up": "Up",
            "down": "Down",
            "left": "Left",
            "right": "Right",
            "start": "Start",
            "select": "Select",
        }
        normalized = canonical.get(value.strip().lower())
        if normalized is None:
            supported = ", ".join(sorted(canonical.values()))
            raise ValueError(f"Unsupported button '{value}'. Supported buttons: {supported}")
        return normalized

    @field_validator("button")
    @classmethod
    def validate_button(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return value
        return cls._normalize_button(value)

    @field_validator("buttons")
    @classmethod
    def validate_buttons(cls, value: list[str]) -> list[str]:
        return [cls._normalize_button(button) for button in value]

    @model_validator(mode="after")
    def validate_shape(self) -> "InputActionConfig":
        if self.kind in {"tap", "hold"}:
            if self.button is None:
                raise ValueError(f"{self.kind} action requires 'button'.")
            if self.buttons:
                raise ValueError(f"{self.kind} action does not accept 'buttons'.")
        elif self.kind in {"tap_many", "hold_many"}:
            if not self.buttons:
                raise ValueError(f"{self.kind} action requires 'buttons'.")
            if self.button is not None:
                raise ValueError(f"{self.kind} action does not accept 'button'.")
        elif self.kind == "wait":
            if self.button is not None or self.buttons or self.checkpoint is not None:
                raise ValueError("wait action only accepts 'duration_frames' and 'repeat'.")
        elif self.kind == "wait_until":
            if self.button is not None or self.buttons:
                raise ValueError("wait_until action does not accept button fields.")
            if not self.checkpoint:
                raise ValueError("wait_until action requires 'checkpoint'.")
        elif self.kind == "tap_until":
            if self.button is None:
                raise ValueError("tap_until action requires 'button'.")
            if self.buttons:
                raise ValueError("tap_until action does not accept 'buttons'.")
            if not self.checkpoint:
                raise ValueError("tap_until action requires 'checkpoint'.")
        elif self.kind == "soft_reset":
            if self.button is not None or self.buttons or self.checkpoint is not None:
                raise ValueError("soft_reset action does not accept button fields.")
        elif self.kind == "walk_until":
            if self.button is not None:
                raise ValueError("walk_until action does not accept 'button'.")
            if len(self.buttons) != 2:
                raise ValueError("walk_until action requires exactly 2 'buttons' (alternating directions).")
            if not self.checkpoint:
                raise ValueError("walk_until action requires 'checkpoint'.")
        return self


class SoftResetStarterConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["soft_reset_starter"] = "soft_reset_starter"
    execution_backend: Literal["lua_socket"] = "lua_socket"
    soft_reset_includes_menu_sequence: bool = True
    state_path: Optional[Path] = None
    party_slot: int = Field(default=1, ge=1)
    target_label: Optional[str] = None
    actions: list[InputActionConfig] = Field(default_factory=list)
    jitter_frames_min: int = Field(default=0, ge=0)
    jitter_frames_max: int = Field(default=0, ge=0)
    auto_advance_until_party: bool = True
    party_ready_tap_interval_frames: int = Field(default=8, ge=1)
    party_ready_timeout_frames: int = Field(default=600, ge=1)
    hour_hand_max_frames: int = Field(default=0, ge=0)
    minute_hand_max_frames: int = Field(default=0, ge=0)
    capture_first_attempt: bool = True
    capture_shiny_screenshot: bool = True
    debug_logging: bool = False

    @model_validator(mode="after")
    def validate_jitter_range(self) -> "SoftResetStarterConfig":
        if self.jitter_frames_max < self.jitter_frames_min:
            raise ValueError("jitter_frames_max must be greater than or equal to jitter_frames_min.")
        return self


class HomeTileConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    x: int = Field(ge=0)  # tile X coordinate to return to after each encounter or walk timeout
    y: int = Field(ge=0)  # tile Y coordinate to return to after each encounter or walk timeout


class CatchConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    preferred_balls: list[str] = Field(
        default_factory=lambda: ["Ultra Ball", "Great Ball", "Poke Ball"]
    )
    max_throw_attempts: int = Field(default=10, ge=1)


class RandomEncounterConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["random_encounter"] = "random_encounter"
    state_path: Optional[Path] = None
    party_slot: int = Field(default=1, ge=1)
    target_label: Optional[str] = None
    route_actions: list[InputActionConfig] = Field(default_factory=list)
    max_steps_per_attempt: int = Field(default=3600, ge=1)
    max_flee_attempts: int = Field(default=5, ge=0)
    heal_strategy: Literal["none", "potion", "pokemon_center"] = "none"
    heal_hp_threshold: float = Field(default=0.3, gt=0, le=1.0)
    home_tile: Optional[HomeTileConfig] = None
    catch: Optional[CatchConfig] = None
    capture_encounter_screenshot: bool = True
    capture_shiny_screenshot: bool = True
    debug_logging: bool = False


class AgentConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = Field(default=1)
    project: ProjectConfig = Field(default_factory=ProjectConfig)
    emulator: EmulatorConfig = Field(default_factory=EmulatorConfig)
    method: Annotated[
        SoftResetStarterConfig | RandomEncounterConfig,
        Field(discriminator="kind"),
    ] = Field(default_factory=SoftResetStarterConfig)
    storage: StorageConfig = Field(default_factory=StorageConfig)
    policy: PolicyConfig = Field(default_factory=PolicyConfig)

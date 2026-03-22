from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(slots=True)
class RunRecord:
    run_id: str
    status: str
    started_at: str
    finished_at: str
    game_id: str
    method_kind: str
    target_label: str | None
    shiny_found: bool
    attempts_total: int
    failed_attempts_total: int
    runtime_seconds: float
    attempt_rate_per_min: float
    distinct_pid_count: int
    duplicate_pid_count: int
    high_level_recoveries_total: int
    progress_stalls_total: int
    emulator_disconnects_total: int
    summary_path: Path
    report_path: Path


@dataclass(slots=True)
class ShinydexEntry:
    id: int | None
    game_id: str
    species_id: int
    pokemon_name: str
    hunting_method: str
    encounter_rate: float
    priority: int
    preset_name: str
    config_override: str | None  # JSON blob or None
    location: str | None  # named hunt location, e.g. "route_1" — for future planner use
    group_id: str | None  # exclusive-group identifier (e.g. "starter_kanto"); None = ungrouped
    group_default: bool   # True = this is the preferred hunt target within the group (or ungrouped)
    caught: bool
    caught_run_id: str | None
    caught_at: str | None


@dataclass(slots=True)
class AttemptRecord:
    run_id: str
    attempt: int
    pid: int
    personality: int
    ot_id: int
    shiny_value: int
    is_shiny: bool
    species: int
    level: int
    hp: int
    max_hp: int
    jitter_frames: int
    started_at: str
    finished_at: str
    duration_seconds: float

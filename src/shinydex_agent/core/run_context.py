from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from shinydex_agent.utils.time import utc_now


@dataclass(slots=True)
class RunContext:
    run_id: str
    run_dir: Path
    frames_dir: Path
    clips_dir: Path
    memory_dir: Path
    config_snapshot_path: Path
    report_path: Path
    summary_path: Path
    timeline_path: Path

    @classmethod
    def create(cls, root: Path) -> "RunContext":
        run_id = f"{utc_now().strftime('%Y%m%dT%H%M%SZ')}-{uuid4().hex[:8]}"
        run_dir = root / run_id
        frames_dir = run_dir / "frames"
        clips_dir = run_dir / "clips"
        memory_dir = run_dir / "memory"
        for directory in (run_dir, frames_dir, clips_dir, memory_dir):
            directory.mkdir(parents=True, exist_ok=True)

        return cls(
            run_id=run_id,
            run_dir=run_dir,
            frames_dir=frames_dir,
            clips_dir=clips_dir,
            memory_dir=memory_dir,
            config_snapshot_path=run_dir / "config_snapshot.yaml",
            report_path=run_dir / "report.md",
            summary_path=run_dir / "summary.json",
            timeline_path=run_dir / "timeline.json",
        )

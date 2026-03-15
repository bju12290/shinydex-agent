from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from shinydex_agent.storage.db import list_runs
from shinydex_agent.utils.time import utc_now

_TERMINAL_EVENTS = {"run_completed", "run_failed", "run_stopped"}


def read_status(*, workspace: Path, db_path: Path) -> dict[str, Any] | None:
    active = _read_active_run_status(workspace)
    if active is not None:
        return active
    return _read_latest_stored_run_status(db_path)


def _read_active_run_status(workspace: Path) -> dict[str, Any] | None:
    if not workspace.exists():
        return None

    active_runs: list[dict[str, Any]] = []
    for run_dir in workspace.iterdir():
        if not run_dir.is_dir():
            continue
        timeline_path = run_dir / "timeline.json"
        if not timeline_path.exists():
            continue
        run_status = _build_active_status_from_timeline(run_dir, timeline_path)
        if run_status is not None:
            active_runs.append(run_status)

    if not active_runs:
        return None
    return max(active_runs, key=lambda run: run["started_at"])


def _build_active_status_from_timeline(run_dir: Path, timeline_path: Path) -> dict[str, Any] | None:
    try:
        events = json.loads(timeline_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    if not isinstance(events, list) or not events:
        return None

    run_started_event = next((event for event in events if event.get("event") == "run_started"), None)
    if run_started_event is None:
        return None
    if any(event.get("event") in _TERMINAL_EVENTS for event in events):
        return None

    started_at_raw = run_started_event.get("timestamp")
    if not isinstance(started_at_raw, str):
        return None
    started_at = _parse_timestamp(started_at_raw)
    if started_at is None:
        return None

    attempts_succeeded_total = sum(1 for event in events if event.get("event") == "attempt_completed")
    failed_attempts_total = sum(1 for event in events if event.get("event") == "attempt_failed")
    attempts_total = attempts_succeeded_total + failed_attempts_total
    recoveries_total = sum(1 for event in events if event.get("event") == "attempt_recovery")
    runtime_seconds = max((utc_now() - started_at).total_seconds(), 0.0)
    attempt_rate_per_min = round((attempts_succeeded_total / runtime_seconds) * 60, 3) if runtime_seconds else 0.0
    attempt_failure_rate = round(failed_attempts_total / attempts_total, 4) if attempts_total else 0.0

    pids = [
        event.get("details", {}).get("pid")
        for event in events
        if isinstance(event, dict) and event.get("event") == "attempt_completed"
        and event.get("details", {}).get("pid") is not None
    ]
    distinct_pid_count = len(set(pids))
    duplicate_pid_count = len(pids) - distinct_pid_count
    duplicate_pid_rate = round(duplicate_pid_count / len(pids), 4) if pids else 0.0

    last_event = events[-1] if isinstance(events[-1], dict) else {}
    last_state = _format_last_state(last_event)
    method_kind = run_started_event.get("details", {}).get("method_kind")
    game_id = run_started_event.get("details", {}).get("game_id")

    return {
        "source": "active_run",
        "run_id": run_dir.name,
        "status": "running",
        "started_at": started_at_raw,
        "runtime_seconds": round(runtime_seconds, 3),
        "method_kind": method_kind,
        "game_id": game_id,
        "attempts_total": attempts_total,
        "attempts_succeeded_total": attempts_succeeded_total,
        "failed_attempts_total": failed_attempts_total,
        "attempt_failure_rate": attempt_failure_rate,
        "attempt_rate_per_min": attempt_rate_per_min,
        "recoveries_total": recoveries_total,
        "distinct_pid_count": distinct_pid_count,
        "duplicate_pid_count": duplicate_pid_count,
        "duplicate_pid_rate": duplicate_pid_rate,
        "shiny_found": any(
            bool(event.get("details", {}).get("is_shiny"))
            for event in events
            if isinstance(event, dict) and event.get("event") == "attempt_completed"
        ),
        "last_state": last_state,
        "artifacts_dir": str(run_dir),
        "summary_path": str(run_dir / "summary.json"),
        "report_path": str(run_dir / "report.md"),
    }


def _read_latest_stored_run_status(db_path: Path) -> dict[str, Any] | None:
    runs = list_runs(db_path, limit=1)
    if not runs:
        return None
    run = runs[0]
    attempts_succeeded_total = run.attempts_total - run.failed_attempts_total
    attempt_failure_rate = round(run.failed_attempts_total / run.attempts_total, 4) if run.attempts_total else 0.0
    return {
        "source": "latest_run",
        "run_id": run.run_id,
        "status": run.status,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
        "runtime_seconds": run.runtime_seconds,
        "method_kind": run.method_kind,
        "game_id": run.game_id,
        "attempts_total": run.attempts_total,
        "attempts_succeeded_total": attempts_succeeded_total,
        "failed_attempts_total": run.failed_attempts_total,
        "attempt_failure_rate": attempt_failure_rate,
        "attempt_rate_per_min": run.attempt_rate_per_min,
        "recoveries_total": None,
        "distinct_pid_count": run.distinct_pid_count,
        "duplicate_pid_count": run.duplicate_pid_count,
        "duplicate_pid_rate": round(run.duplicate_pid_count / (run.distinct_pid_count + run.duplicate_pid_count), 4) if (run.distinct_pid_count + run.duplicate_pid_count) > 0 else 0.0,
        "shiny_found": run.shiny_found,
        "last_state": f"run_{run.status}",
        "artifacts_dir": str(run.summary_path.parent),
        "summary_path": str(run.summary_path),
        "report_path": str(run.report_path),
    }


def _parse_timestamp(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _format_last_state(event: dict[str, Any]) -> str:
    event_name = event.get("event")
    details = event.get("details", {})
    if event_name == "attempt_completed":
        attempt = details.get("attempt")
        return f"attempt_completed:{attempt}" if attempt is not None else "attempt_completed"
    if event_name == "attempt_failed":
        attempt = details.get("attempt")
        return f"attempt_failed:{attempt}" if attempt is not None else "attempt_failed"
    if event_name == "attempt_recovery":
        attempt = details.get("attempt")
        return f"attempt_recovery:{attempt}" if attempt is not None else "attempt_recovery"
    if isinstance(event_name, str):
        return event_name
    return "unknown"

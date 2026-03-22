from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Iterable

from shinydex_agent.storage.models import AttemptRecord, RunRecord, ShinydexEntry


def _ensure_column(connection: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    existing = {
        row[1]
        for row in connection.execute(f"PRAGMA table_info({table})").fetchall()
    }
    if column in existing:
        return
    connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

def initialize_db(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    try:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS runs (
                run_id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                started_at TEXT NOT NULL,
                finished_at TEXT NOT NULL,
                game_id TEXT NOT NULL,
                method_kind TEXT NOT NULL,
                target_label TEXT,
                shiny_found INTEGER NOT NULL,
                attempts_total INTEGER NOT NULL,
                failed_attempts_total INTEGER NOT NULL DEFAULT 0,
                runtime_seconds REAL NOT NULL,
                attempt_rate_per_min REAL NOT NULL,
                distinct_pid_count INTEGER NOT NULL,
                duplicate_pid_count INTEGER NOT NULL,
                high_level_recoveries_total INTEGER NOT NULL DEFAULT 0,
                progress_stalls_total INTEGER NOT NULL DEFAULT 0,
                emulator_disconnects_total INTEGER NOT NULL DEFAULT 0,
                summary_path TEXT NOT NULL,
                report_path TEXT NOT NULL
            )
            """
        )
        _ensure_column(connection, "runs", "failed_attempts_total", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(connection, "runs", "high_level_recoveries_total", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(connection, "runs", "progress_stalls_total", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(connection, "runs", "emulator_disconnects_total", "INTEGER NOT NULL DEFAULT 0")
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS attempts (
                run_id TEXT NOT NULL,
                attempt INTEGER NOT NULL,
                pid INTEGER NOT NULL,
                personality INTEGER NOT NULL,
                ot_id INTEGER NOT NULL,
                shiny_value INTEGER NOT NULL,
                is_shiny INTEGER NOT NULL,
                species INTEGER NOT NULL,
                level INTEGER NOT NULL,
                hp INTEGER NOT NULL,
                max_hp INTEGER NOT NULL,
                jitter_frames INTEGER NOT NULL,
                started_at TEXT NOT NULL,
                finished_at TEXT NOT NULL,
                duration_seconds REAL NOT NULL,
                PRIMARY KEY (run_id, attempt),
                FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE
            )
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_attempts_run_id_pid
            ON attempts (run_id, pid)
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS shinydex (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                game_id TEXT NOT NULL,
                species_id INTEGER NOT NULL,
                pokemon_name TEXT NOT NULL,
                hunting_method TEXT NOT NULL,
                encounter_rate REAL NOT NULL DEFAULT 0.0,
                priority INTEGER NOT NULL DEFAULT 100,
                preset_name TEXT NOT NULL,
                config_override TEXT,
                location TEXT,
                group_id TEXT,
                group_default INTEGER NOT NULL DEFAULT 1,
                caught INTEGER NOT NULL DEFAULT 0,
                caught_run_id TEXT REFERENCES runs(run_id),
                caught_at TEXT,
                UNIQUE(game_id, species_id)
            )
            """
        )
        _ensure_column(connection, "shinydex", "group_id", "TEXT")
        _ensure_column(connection, "shinydex", "group_default", "INTEGER NOT NULL DEFAULT 1")
        connection.commit()
    finally:
        connection.close()


def _connect(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    return connection


def store_run(path: Path, record: RunRecord) -> None:
    initialize_db(path)
    connection = sqlite3.connect(path)
    try:
        connection.execute(
            """
            INSERT OR REPLACE INTO runs (
                run_id,
                status,
                started_at,
                finished_at,
                game_id,
                method_kind,
                target_label,
                shiny_found,
                attempts_total,
                failed_attempts_total,
                runtime_seconds,
                attempt_rate_per_min,
                distinct_pid_count,
                duplicate_pid_count,
                high_level_recoveries_total,
                progress_stalls_total,
                emulator_disconnects_total,
                summary_path,
                report_path
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record.run_id,
                record.status,
                record.started_at,
                record.finished_at,
                record.game_id,
                record.method_kind,
                record.target_label,
                int(record.shiny_found),
                record.attempts_total,
                record.failed_attempts_total,
                record.runtime_seconds,
                record.attempt_rate_per_min,
                record.distinct_pid_count,
                record.duplicate_pid_count,
                record.high_level_recoveries_total,
                record.progress_stalls_total,
                record.emulator_disconnects_total,
                str(record.summary_path),
                str(record.report_path),
            ),
        )
        connection.commit()
    finally:
        connection.close()


def store_attempts(path: Path, attempts: Iterable[AttemptRecord]) -> None:
    attempts = list(attempts)
    if not attempts:
        return
    initialize_db(path)
    connection = sqlite3.connect(path)
    try:
        run_id = attempts[0].run_id
        connection.execute("DELETE FROM attempts WHERE run_id = ?", (run_id,))
        connection.executemany(
            """
            INSERT INTO attempts (
                run_id,
                attempt,
                pid,
                personality,
                ot_id,
                shiny_value,
                is_shiny,
                species,
                level,
                hp,
                max_hp,
                jitter_frames,
                started_at,
                finished_at,
                duration_seconds
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    attempt.run_id,
                    attempt.attempt,
                    attempt.pid,
                    attempt.personality,
                    attempt.ot_id,
                    attempt.shiny_value,
                    int(attempt.is_shiny),
                    attempt.species,
                    attempt.level,
                    attempt.hp,
                    attempt.max_hp,
                    attempt.jitter_frames,
                    attempt.started_at,
                    attempt.finished_at,
                    attempt.duration_seconds,
                )
                for attempt in attempts
            ],
        )
        connection.commit()
    finally:
        connection.close()


def list_runs(path: Path, *, limit: int = 20) -> list[RunRecord]:
    if not path.exists():
        return []
    initialize_db(path)
    connection = _connect(path)
    try:
        rows = connection.execute(
            """
            SELECT
                run_id,
                status,
                started_at,
                finished_at,
                game_id,
                method_kind,
                target_label,
                shiny_found,
                attempts_total,
                failed_attempts_total,
                runtime_seconds,
                attempt_rate_per_min,
                distinct_pid_count,
                duplicate_pid_count,
                high_level_recoveries_total,
                progress_stalls_total,
                emulator_disconnects_total,
                summary_path,
                report_path
            FROM runs
            ORDER BY started_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [
            RunRecord(
                run_id=row["run_id"],
                status=row["status"],
                started_at=row["started_at"],
                finished_at=row["finished_at"],
                game_id=row["game_id"],
                method_kind=row["method_kind"],
                target_label=row["target_label"],
                shiny_found=bool(row["shiny_found"]),
                attempts_total=row["attempts_total"],
                failed_attempts_total=row["failed_attempts_total"],
                runtime_seconds=row["runtime_seconds"],
                attempt_rate_per_min=row["attempt_rate_per_min"],
                distinct_pid_count=row["distinct_pid_count"],
                duplicate_pid_count=row["duplicate_pid_count"],
                high_level_recoveries_total=row["high_level_recoveries_total"],
                progress_stalls_total=row["progress_stalls_total"],
                emulator_disconnects_total=row["emulator_disconnects_total"],
                summary_path=Path(row["summary_path"]),
                report_path=Path(row["report_path"]),
            )
            for row in rows
        ]
    finally:
        connection.close()


def get_stats(path: Path, *, run_id: str | None = None) -> dict[str, Any]:
    if not path.exists():
        return {
            "runs_total": 0,
            "attempts_total": 0,
            "attempts_succeeded_total": 0,
            "failed_attempts_total": 0,
            "attempt_failure_rate": 0.0,
            "shinies_found": 0,
            "distinct_pid_count": 0,
            "duplicate_pid_count": 0,
            "jitter_frames_min": None,
            "jitter_frames_max": None,
            "jitter_frames_avg": None,
        }
    initialize_db(path)

    connection = _connect(path)
    try:
        if run_id is None:
            run_filter = ""
            run_params: tuple[Any, ...] = ()
            attempt_filter = ""
            attempt_params: tuple[Any, ...] = ()
        else:
            run_filter = "WHERE run_id = ?"
            run_params = (run_id,)
            attempt_filter = "WHERE run_id = ?"
            attempt_params = (run_id,)

        run_row = connection.execute(
            f"""
            SELECT
                COUNT(*) AS runs_total,
                COALESCE(SUM(CASE WHEN shiny_found = 1 THEN 1 ELSE 0 END), 0) AS shinies_found,
                COALESCE(SUM(attempts_total), 0) AS attempts_total_from_runs,
                COALESCE(SUM(failed_attempts_total), 0) AS failed_attempts_total
            FROM runs
            {run_filter}
            """,
            run_params,
        ).fetchone()

        attempt_row = connection.execute(
            f"""
            SELECT
                COUNT(*) AS attempts_total,
                COUNT(DISTINCT pid) AS distinct_pid_count,
                MIN(jitter_frames) AS jitter_frames_min,
                MAX(jitter_frames) AS jitter_frames_max,
                AVG(jitter_frames) AS jitter_frames_avg
            FROM attempts
            {attempt_filter}
            """,
            attempt_params,
        ).fetchone()

        loops_total = attempt_row["attempts_total"] + run_row["failed_attempts_total"]
        stats = {
            "runs_total": run_row["runs_total"],
            "attempts_total": loops_total,
            "attempts_succeeded_total": attempt_row["attempts_total"],
            "failed_attempts_total": run_row["failed_attempts_total"],
            "attempt_failure_rate": round(run_row["failed_attempts_total"] / loops_total, 4) if loops_total else 0.0,
            "shinies_found": run_row["shinies_found"],
            "distinct_pid_count": attempt_row["distinct_pid_count"],
            "duplicate_pid_count": attempt_row["attempts_total"] - attempt_row["distinct_pid_count"],
            "jitter_frames_min": attempt_row["jitter_frames_min"],
            "jitter_frames_max": attempt_row["jitter_frames_max"],
            "jitter_frames_avg": round(attempt_row["jitter_frames_avg"], 3)
            if attempt_row["jitter_frames_avg"] is not None
            else None,
        }

        if run_id is not None:
            run_details = connection.execute(
                """
                SELECT
                    run_id,
                    status,
                    started_at,
                    finished_at,
                    game_id,
                    method_kind,
                    target_label,
                    shiny_found,
                    attempts_total,
                    failed_attempts_total,
                runtime_seconds,
                attempt_rate_per_min,
                distinct_pid_count,
                duplicate_pid_count,
                high_level_recoveries_total,
                progress_stalls_total,
                emulator_disconnects_total,
                summary_path,
                report_path
            FROM runs
                WHERE run_id = ?
                """,
                (run_id,),
            ).fetchone()
            if run_details is not None:
                stats["run"] = {
                    "run_id": run_details["run_id"],
                    "status": run_details["status"],
                    "started_at": run_details["started_at"],
                    "finished_at": run_details["finished_at"],
                    "game_id": run_details["game_id"],
                    "method_kind": run_details["method_kind"],
                    "target_label": run_details["target_label"],
                    "shiny_found": bool(run_details["shiny_found"]),
                    "attempts_total": run_details["attempts_total"],
                    "attempts_succeeded_total": run_details["attempts_total"] - run_details["failed_attempts_total"],
                    "failed_attempts_total": run_details["failed_attempts_total"],
                    "attempt_failure_rate": round(
                        run_details["failed_attempts_total"]
                        / run_details["attempts_total"],
                        4,
                    )
                    if run_details["attempts_total"]
                    else 0.0,
                    "runtime_seconds": run_details["runtime_seconds"],
                    "attempt_rate_per_min": run_details["attempt_rate_per_min"],
                    "distinct_pid_count": run_details["distinct_pid_count"],
                    "duplicate_pid_count": run_details["duplicate_pid_count"],
                    "high_level_recoveries_total": run_details["high_level_recoveries_total"],
                    "progress_stalls_total": run_details["progress_stalls_total"],
                    "emulator_disconnects_total": run_details["emulator_disconnects_total"],
                    "summary_path": run_details["summary_path"],
                    "report_path": run_details["report_path"],
                }
        return stats
    finally:
        connection.close()


def _row_to_shinydex_entry(row: sqlite3.Row) -> ShinydexEntry:
    return ShinydexEntry(
        id=row["id"],
        game_id=row["game_id"],
        species_id=row["species_id"],
        pokemon_name=row["pokemon_name"],
        hunting_method=row["hunting_method"],
        encounter_rate=row["encounter_rate"],
        priority=row["priority"],
        preset_name=row["preset_name"],
        config_override=row["config_override"],
        location=row["location"],
        group_id=row["group_id"],
        group_default=bool(row["group_default"]),
        caught=bool(row["caught"]),
        caught_run_id=row["caught_run_id"],
        caught_at=row["caught_at"],
    )


def seed_shinydex(path: Path, entries: list[ShinydexEntry]) -> None:
    """Seed the shinydex table from a list of entries.

    Uses INSERT OR IGNORE so caught status is never overwritten on re-seed.
    Non-caught fields (preset_name, config_override, priority, encounter_rate)
    are updated for rows that have not yet been caught.
    """
    initialize_db(path)
    connection = sqlite3.connect(path)
    try:
        for entry in entries:
            connection.execute(
                """
                INSERT OR IGNORE INTO shinydex (
                    game_id, species_id, pokemon_name, hunting_method,
                    encounter_rate, priority, preset_name, config_override,
                    location, group_id, group_default, caught, caught_run_id, caught_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, NULL)
                """,
                (
                    entry.game_id,
                    entry.species_id,
                    entry.pokemon_name,
                    entry.hunting_method,
                    entry.encounter_rate,
                    entry.priority,
                    entry.preset_name,
                    entry.config_override,
                    entry.location,
                    entry.group_id,
                    int(entry.group_default),
                ),
            )
            # Update mutable fields for uncaught rows (allows re-seeding with revised config).
            connection.execute(
                """
                UPDATE shinydex
                SET pokemon_name = ?, hunting_method = ?, encounter_rate = ?,
                    priority = ?, preset_name = ?, config_override = ?, location = ?,
                    group_id = ?, group_default = ?
                WHERE game_id = ? AND species_id = ? AND caught = 0
                """,
                (
                    entry.pokemon_name,
                    entry.hunting_method,
                    entry.encounter_rate,
                    entry.priority,
                    entry.preset_name,
                    entry.config_override,
                    entry.location,
                    entry.group_id,
                    int(entry.group_default),
                    entry.game_id,
                    entry.species_id,
                ),
            )
        connection.commit()
    finally:
        connection.close()


def mark_caught(
    path: Path,
    *,
    game_id: str,
    species_id: int,
    run_id: str,
    caught_at: str,
) -> None:
    """Mark a species as caught in the shinydex."""
    initialize_db(path)
    connection = sqlite3.connect(path)
    try:
        connection.execute(
            """
            UPDATE shinydex
            SET caught = 1, caught_run_id = ?, caught_at = ?
            WHERE game_id = ? AND species_id = ?
            """,
            (run_id, caught_at, game_id, species_id),
        )
        connection.commit()
    finally:
        connection.close()


def get_next_target(path: Path, game_id: str) -> ShinydexEntry | None:
    """Return the highest-priority uncaught species for the given game, or None.

    Group-aware: skips non-default group members and skips all members of a group
    once any member of that group has been caught.
    """
    if not path.exists():
        return None
    initialize_db(path)
    connection = _connect(path)
    try:
        row = connection.execute(
            """
            SELECT * FROM shinydex
            WHERE game_id = ? AND caught = 0
              AND group_default = 1
              AND (
                group_id IS NULL
                OR group_id NOT IN (
                  SELECT group_id FROM shinydex
                  WHERE game_id = ? AND group_id IS NOT NULL AND caught = 1
                )
              )
            ORDER BY priority ASC, encounter_rate DESC
            LIMIT 1
            """,
            (game_id, game_id),
        ).fetchone()
        return _row_to_shinydex_entry(row) if row else None
    finally:
        connection.close()


def list_dex(
    path: Path,
    game_id: str,
    *,
    caught: bool | None = None,
) -> list[ShinydexEntry]:
    """List shinydex entries for a game, optionally filtered by caught status."""
    if not path.exists():
        return []
    initialize_db(path)
    connection = _connect(path)
    try:
        if caught is None:
            rows = connection.execute(
                "SELECT * FROM shinydex WHERE game_id = ? ORDER BY priority ASC",
                (game_id,),
            ).fetchall()
        else:
            rows = connection.execute(
                "SELECT * FROM shinydex WHERE game_id = ? AND caught = ? ORDER BY priority ASC",
                (game_id, int(caught)),
            ).fetchall()
        return [_row_to_shinydex_entry(row) for row in rows]
    finally:
        connection.close()


def get_dex_stats(path: Path, game_id: str) -> dict[str, Any]:
    """Return caught/total counts for a game's shinydex."""
    if not path.exists():
        return {"total": 0, "caught": 0, "remaining": 0}
    initialize_db(path)
    connection = _connect(path)
    try:
        row = connection.execute(
            """
            SELECT
                COUNT(*) AS total,
                COALESCE(SUM(caught), 0) AS caught_count
            FROM shinydex
            WHERE game_id = ?
            """,
            (game_id,),
        ).fetchone()
        total = row["total"]
        caught_count = row["caught_count"]
        return {"total": total, "caught": caught_count, "remaining": total - caught_count}
    finally:
        connection.close()

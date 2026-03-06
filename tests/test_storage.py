from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from shinydex_agent.storage.db import get_stats, initialize_db, list_runs, store_attempts, store_run
from shinydex_agent.storage.models import AttemptRecord, RunRecord


class StorageTests(unittest.TestCase):
    def test_store_run_and_attempts(self) -> None:
        temp_dir = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(temp_dir, ignore_errors=True))
        with self.subTest(temp_dir=temp_dir):
            db_path = Path(temp_dir) / "runs.db"
            initialize_db(db_path)
            store_run(
                db_path,
                RunRecord(
                    run_id="run-1",
                    status="completed",
                    started_at="2026-03-01T00:00:00+00:00",
                    finished_at="2026-03-01T01:00:00+00:00",
                    game_id="pokemon_firered_us",
                    method_kind="soft_reset_starter",
                    target_label="Bulbasaur",
                    shiny_found=False,
                    attempts_total=3,
                    failed_attempts_total=1,
                    runtime_seconds=60.0,
                    attempt_rate_per_min=2.0,
                    distinct_pid_count=2,
                    duplicate_pid_count=0,
                    high_level_recoveries_total=1,
                    progress_stalls_total=0,
                    emulator_disconnects_total=1,
                    summary_path=Path(temp_dir) / "summary.json",
                    report_path=Path(temp_dir) / "report.md",
                ),
            )
            store_attempts(
                db_path,
                [
                    AttemptRecord(
                        run_id="run-1",
                        attempt=1,
                        pid=111,
                        personality=111,
                        ot_id=222,
                        shiny_value=333,
                        is_shiny=False,
                        species=1,
                        level=5,
                        hp=20,
                        max_hp=20,
                        jitter_frames=10,
                        started_at="2026-03-01T00:00:00+00:00",
                        finished_at="2026-03-01T00:00:30+00:00",
                        duration_seconds=30.0,
                    ),
                    AttemptRecord(
                        run_id="run-1",
                        attempt=2,
                        pid=112,
                        personality=112,
                        ot_id=222,
                        shiny_value=334,
                        is_shiny=False,
                        species=1,
                        level=5,
                        hp=20,
                        max_hp=20,
                        jitter_frames=11,
                        started_at="2026-03-01T00:00:31+00:00",
                        finished_at="2026-03-01T00:01:00+00:00",
                        duration_seconds=29.0,
                    ),
                ],
            )

            with sqlite3.connect(db_path) as connection:
                run_count = connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
                attempt_count = connection.execute("SELECT COUNT(*) FROM attempts").fetchone()[0]
                stored_pid = connection.execute(
                    "SELECT pid FROM attempts WHERE run_id = ? AND attempt = ?",
                    ("run-1", 2),
                ).fetchone()[0]

            self.assertEqual(run_count, 1)
            self.assertEqual(attempt_count, 2)
            self.assertEqual(stored_pid, 112)

            runs = list_runs(db_path, limit=10)
            stats = get_stats(db_path)
            run_stats = get_stats(db_path, run_id="run-1")

            self.assertEqual(len(runs), 1)
            self.assertEqual(runs[0].run_id, "run-1")
            self.assertEqual(stats["attempts_total"], 3)
            self.assertEqual(stats["attempts_succeeded_total"], 2)
            self.assertEqual(stats["failed_attempts_total"], 1)
            self.assertEqual(stats["attempt_failure_rate"], 0.3333)
            self.assertEqual(stats["distinct_pid_count"], 2)
            self.assertEqual(run_stats["run"]["run_id"], "run-1")
            self.assertEqual(run_stats["run"]["attempts_total"], 3)
            self.assertEqual(run_stats["run"]["attempts_succeeded_total"], 2)
            self.assertEqual(run_stats["run"]["failed_attempts_total"], 1)
            self.assertEqual(run_stats["run"]["high_level_recoveries_total"], 1)
            self.assertEqual(run_stats["run"]["emulator_disconnects_total"], 1)

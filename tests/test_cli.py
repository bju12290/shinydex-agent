from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from shinydex_agent import cli
from shinydex_agent.storage.db import store_run
from shinydex_agent.storage.models import RunRecord


runner = CliRunner()


def test_init_writes_selected_preset(tmp_path: Path) -> None:
    output_path = tmp_path / "agent.yaml"

    result = runner.invoke(cli.app, ["init", "--preset", "firered_soft_reset", "--output", str(output_path)])

    assert result.exit_code == 0
    assert "Wrote starter config" in result.stdout
    assert "game_id: pokemon_firered_us" in output_path.read_text(encoding="utf-8")


def test_init_lists_available_presets() -> None:
    result = runner.invoke(cli.app, ["init", "--list-presets"])

    assert result.exit_code == 0
    assert "firered_soft_reset" in result.stdout


def test_init_fails_for_unknown_preset(tmp_path: Path) -> None:
    output_path = tmp_path / "agent.yaml"

    result = runner.invoke(cli.app, ["init", "--preset", "nonexistent", "--output", str(output_path)])

    assert result.exit_code == 1
    assert "Preset 'nonexistent' was not found." in result.stdout
    assert "firered_soft_reset" in result.stdout
    assert not output_path.exists()


def test_dev_restart_invokes_powershell(monkeypatch) -> None:
    script_path = Path("C:/repo/scripts/dev/restart-mgba-dev.ps1")
    monkeypatch.setattr(cli, "REPO_ROOT", Path("C:/repo"))
    monkeypatch.setattr(cli, "DEV_RESTART_SCRIPT", script_path)
    monkeypatch.setattr(cli.platform, "system", lambda: "Windows")

    calls: list[dict[str, object]] = []

    def fake_exists(self: Path) -> bool:
        return self == script_path

    def fake_run(command: list[str], cwd: Path, check: bool):
        calls.append(
            {
                "command": command,
                "cwd": cwd,
                "check": check,
            }
        )

        class _Result:
            returncode = 0

        return _Result()

    monkeypatch.setattr(Path, "exists", fake_exists)
    monkeypatch.setattr(cli.subprocess, "run", fake_run)

    result = runner.invoke(cli.app, ["dev-restart"])

    assert result.exit_code == 0
    assert calls == [
        {
            "command": [
                "powershell",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(script_path),
            ],
            "cwd": Path("C:/repo"),
            "check": False,
        }
    ]


def test_dev_restart_passes_override_arguments(monkeypatch) -> None:
    script_path = Path("C:/repo/scripts/dev/restart-mgba-dev.ps1")
    monkeypatch.setattr(cli, "REPO_ROOT", Path("C:/repo"))
    monkeypatch.setattr(cli, "DEV_RESTART_SCRIPT", script_path)
    monkeypatch.setattr(cli.platform, "system", lambda: "Windows")

    calls: list[dict[str, object]] = []

    def fake_exists(self: Path) -> bool:
        return self == script_path

    def fake_run(command: list[str], cwd: Path, check: bool):
        calls.append(
            {
                "command": command,
                "cwd": cwd,
                "check": check,
            }
        )

        class _Result:
            returncode = 0

        return _Result()

    monkeypatch.setattr(Path, "exists", fake_exists)
    monkeypatch.setattr(cli.subprocess, "run", fake_run)

    result = runner.invoke(
        cli.app,
        [
            "dev-restart",
            "--rom-path",
            "C:/roms/firered.gba",
            "--state-path",
            "C:/states/start.ss1",
            "--lua-script",
            "C:/repo/scripts/mgba/worker.lua",
            "--lua-script",
            "C:/repo/scripts/mgba/socket.lua",
            "--base-url",
            "http://127.0.0.1:5001",
            "--lua-worker-host",
            "127.0.0.1",
            "--lua-worker-port",
            "9999",
            "--ready-timeout-seconds",
            "45",
            "--no-verify-ready",
        ],
    )

    assert result.exit_code == 0
    assert calls == [
        {
            "command": [
                "powershell",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(script_path),
                "-RomPath",
                str(Path("C:/roms/firered.gba")),
                "-StatePath",
                str(Path("C:/states/start.ss1")),
                "-LuaScriptPath",
                str(Path("C:/repo/scripts/mgba/worker.lua")) + "," + str(Path("C:/repo/scripts/mgba/socket.lua")),
                "-BaseUrl",
                "http://127.0.0.1:5001",
                "-LuaWorkerHost",
                "127.0.0.1",
                "-LuaWorkerPort",
                "9999",
                "-ReadyTimeoutSeconds",
                "45",
                "-NoVerifyReady",
            ],
            "cwd": Path("C:/repo"),
            "check": False,
        }
    ]


def test_status_reports_active_run_from_timeline(tmp_path: Path) -> None:
    workspace = tmp_path / "runs"
    run_dir = workspace / "20260304T010203Z-abc12345"
    run_dir.mkdir(parents=True)
    timeline_path = run_dir / "timeline.json"
    timeline_path.write_text(
        json.dumps(
            [
                {
                    "event": "run_started",
                    "timestamp": "2026-03-04T01:02:03+00:00",
                    "details": {
                        "method_kind": "soft_reset_starter",
                        "game_id": "pokemon_firered_us",
                    },
                },
                {
                    "event": "attempt_completed",
                    "timestamp": "2026-03-04T01:02:10+00:00",
                    "details": {"attempt": 1, "pid": 123, "is_shiny": False, "jitter_frames": 8},
                },
                {
                    "event": "attempt_failed",
                    "timestamp": "2026-03-04T01:02:14+00:00",
                    "details": {"attempt": 2, "error_message": "timeout", "jitter_frames": 4},
                },
                {
                    "event": "attempt_recovery",
                    "timestamp": "2026-03-04T01:02:15+00:00",
                    "details": {"attempt": 2, "recovery_count": 1, "consecutive_failures": 1},
                },
            ]
        ),
        encoding="utf-8",
    )

    result = runner.invoke(
        cli.app,
        ["status", "--workspace", str(workspace), "--db-path", str(tmp_path / "runs.db"), "--json"],
    )

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["source"] == "active_run"
    assert payload["run_id"] == run_dir.name
    assert payload["status"] == "running"
    assert payload["attempts_total"] == 2
    assert payload["attempts_succeeded_total"] == 1
    assert payload["failed_attempts_total"] == 1
    assert payload["recoveries_total"] == 1
    assert payload["last_state"] == "attempt_recovery:2"


def test_status_falls_back_to_latest_stored_run(tmp_path: Path) -> None:
    db_path = tmp_path / "runs.db"
    run_dir = tmp_path / "runs" / "run-1"
    run_dir.mkdir(parents=True)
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
            attempts_total=20,
            failed_attempts_total=5,
            runtime_seconds=100.0,
            attempt_rate_per_min=9.0,
            distinct_pid_count=12,
            duplicate_pid_count=3,
            high_level_recoveries_total=0,
            progress_stalls_total=0,
            emulator_disconnects_total=0,
            summary_path=run_dir / "summary.json",
            report_path=run_dir / "report.md",
        ),
    )

    result = runner.invoke(
        cli.app,
        ["status", "--workspace", str(tmp_path / "empty-runs"), "--db-path", str(db_path), "--json"],
    )

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["source"] == "latest_run"
    assert payload["run_id"] == "run-1"
    assert payload["status"] == "completed"
    assert payload["attempts_total"] == 20
    assert payload["attempts_succeeded_total"] == 15
    assert payload["failed_attempts_total"] == 5


def test_report_rerenders_existing_run(tmp_path: Path) -> None:
    workspace = tmp_path / "runs"
    run_dir = workspace / "20260304T010203Z-abc12345"
    run_dir.mkdir(parents=True)
    summary = {
        "run_id": "20260304T010203Z-abc12345",
        "timestamp": "2026-03-04T01:02:03+00:00",
        "started_at": "2026-03-04T01:02:03+00:00",
        "finished_at": "2026-03-04T01:05:00+00:00",
        "status": "completed",
        "error_message": None,
        "game_id": "pokemon_firered_us",
        "method_kind": "soft_reset_starter",
        "target_label": "Bulbasaur",
        "attempt_limit": 100,
        "attempts_total": 10,
        "runtime_seconds": 60.0,
        "attempt_rate_per_min": 10.0,
        "shiny_found": False,
    }
    (run_dir / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    # Ensure any stale report.md is overwritten.
    (run_dir / "report.md").write_text("old report", encoding="utf-8")

    result = runner.invoke(
        cli.app,
        ["report", "20260304T010203Z-abc12345", "--workspace", str(workspace)],
    )

    assert result.exit_code == 0
    report_text = (run_dir / "report.md").read_text(encoding="utf-8")
    assert "20260304T010203Z-abc12345" in report_text
    assert "soft_reset_starter" in report_text
    assert "old report" not in report_text


def test_report_missing_run_exits_nonzero(tmp_path: Path) -> None:
    workspace = tmp_path / "runs"
    workspace.mkdir()

    result = runner.invoke(
        cli.app,
        ["report", "nonexistent-run-id", "--workspace", str(workspace)],
    )

    assert result.exit_code == 1


def test_report_json_output(tmp_path: Path) -> None:
    workspace = tmp_path / "runs"
    run_dir = workspace / "20260304T010203Z-abc12345"
    run_dir.mkdir(parents=True)
    summary = {
        "run_id": "20260304T010203Z-abc12345",
        "timestamp": "2026-03-04T01:02:03+00:00",
        "started_at": "2026-03-04T01:02:03+00:00",
        "finished_at": "2026-03-04T01:05:00+00:00",
        "status": "completed",
        "game_id": "pokemon_firered_us",
        "method_kind": "soft_reset_starter",
        "shiny_found": False,
        "attempts_total": 5,
        "attempt_limit": 100,
        "runtime_seconds": 30.0,
        "attempt_rate_per_min": 10.0,
    }
    (run_dir / "summary.json").write_text(json.dumps(summary), encoding="utf-8")

    result = runner.invoke(
        cli.app,
        ["report", "20260304T010203Z-abc12345", "--workspace", str(workspace), "--json"],
    )

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["run_id"] == "20260304T010203Z-abc12345"


def test_compare_renders_two_run_ids(tmp_path: Path) -> None:
    workspace = tmp_path / "runs"
    run_a = workspace / "run-a"
    run_b = workspace / "run-b"
    run_a.mkdir(parents=True)
    run_b.mkdir(parents=True)

    (run_a / "summary.json").write_text(
        json.dumps(
            {
                "run_id": "run-a",
                "status": "completed",
                "attempts_total": 10,
                "attempts_succeeded_total": 9,
                "failed_attempts_total": 1,
                "attempt_failure_rate": 0.1,
                "attempt_rate_per_min": 8.0,
                "runtime_seconds": 75.0,
                "shiny_found": False,
                "distinct_pid_count": 9,
                "duplicate_pid_count": 1,
            }
        ),
        encoding="utf-8",
    )
    (run_b / "summary.json").write_text(
        json.dumps(
            {
                "run_id": "run-b",
                "status": "completed",
                "attempts_total": 12,
                "attempts_succeeded_total": 12,
                "failed_attempts_total": 0,
                "attempt_failure_rate": 0.0,
                "attempt_rate_per_min": 9.0,
                "runtime_seconds": 80.0,
                "shiny_found": True,
                "distinct_pid_count": 12,
                "duplicate_pid_count": 0,
            }
        ),
        encoding="utf-8",
    )

    result = runner.invoke(
        cli.app,
        ["compare", "run-a", "run-b", "--workspace", str(workspace)],
    )

    assert result.exit_code == 0
    assert "run-a" in result.stdout
    assert "run-b" in result.stdout


def test_stop_writes_sentinel(tmp_path: Path) -> None:
    workspace = tmp_path / "runs"
    workspace.mkdir()

    result = runner.invoke(cli.app, ["stop", "--workspace", str(workspace)])

    assert result.exit_code == 0
    assert (workspace / "STOP").exists()


def test_stop_creates_workspace_if_missing(tmp_path: Path) -> None:
    workspace = tmp_path / "runs"
    # Do not pre-create workspace — stop should create it.

    result = runner.invoke(cli.app, ["stop", "--workspace", str(workspace)])

    assert result.exit_code == 0
    assert (workspace / "STOP").exists()


def test_status_watch_prints_snapshot_then_exits_on_interrupt(tmp_path: Path, monkeypatch) -> None:
    workspace = tmp_path / "runs"
    run_dir = workspace / "20260304T010203Z-abc12345"
    run_dir.mkdir(parents=True)
    timeline_path = run_dir / "timeline.json"
    timeline_path.write_text(
        json.dumps(
            [
                {
                    "event": "run_started",
                    "timestamp": "2026-03-04T01:02:03+00:00",
                    "details": {
                        "method_kind": "soft_reset_starter",
                        "game_id": "pokemon_firered_us",
                    },
                }
            ]
        ),
        encoding="utf-8",
    )

    def fake_sleep(_seconds: float) -> None:
        raise KeyboardInterrupt()

    monkeypatch.setattr(cli.time, "sleep", fake_sleep)
    result = runner.invoke(
        cli.app,
        [
            "status",
            "--watch",
            "--interval-seconds",
            "0.1",
            "--workspace",
            str(workspace),
            "--db-path",
            str(tmp_path / "runs.db"),
            "--json",
        ],
    )

    assert result.exit_code == 130
    payload = json.loads(result.stdout)
    assert payload["source"] == "active_run"
    assert payload["status"] == "running"


def test_dev_restart_derives_scripts_and_port_from_config(monkeypatch, tmp_path) -> None:
    """--config derives the correct Lua scripts and worker port from an agent config."""
    import sys

    ROOT = Path(__file__).resolve().parents[1]
    SRC = ROOT / "src"
    if str(SRC) not in sys.path:
        sys.path.insert(0, str(SRC))

    script_path = Path("C:/repo/scripts/dev/restart-mgba-dev.ps1")
    repo_root = Path("C:/repo")
    monkeypatch.setattr(cli, "REPO_ROOT", repo_root)
    monkeypatch.setattr(cli, "DEV_RESTART_SCRIPT", script_path)
    monkeypatch.setattr(cli, "_MGBA_SCRIPTS_DIR", repo_root / "scripts" / "mgba")
    monkeypatch.setattr(cli.platform, "system", lambda: "Windows")

    # Write a minimal random_encounter config to a temp file.
    config_file = tmp_path / "agent.yaml"
    config_file.write_text(
        "version: 1\n"
        "method:\n"
        "  kind: random_encounter\n"
        "  route_actions: []\n",
        encoding="utf-8",
    )

    calls: list[list[str]] = []

    def fake_exists(self: Path) -> bool:
        return self == script_path or self == config_file

    def fake_run(command: list[str], cwd: Path, check: bool):
        calls.append(command)

        class _Result:
            returncode = 0

        return _Result()

    monkeypatch.setattr(Path, "exists", fake_exists)
    monkeypatch.setattr(cli.subprocess, "run", fake_run)

    result = runner.invoke(cli.app, ["dev-restart", "--config", str(config_file), "--no-verify-ready"])

    assert result.exit_code == 0, result.output
    assert len(calls) == 1
    command = calls[0]

    # All three workers should be in the comma-separated script list.
    connector = str(repo_root / "scripts" / "mgba" / "mGBASocketServer.lua")
    sr_worker = str(repo_root / "scripts" / "mgba" / "soft_reset_starter_worker.lua")
    re_worker = str(repo_root / "scripts" / "mgba" / "random_encounter_worker.lua")
    lua_script_idx = command.index("-LuaScriptPath")
    assert command[lua_script_idx + 1] == f"{connector},{sr_worker},{re_worker}"

    # Port should be 8766 (random_encounter default).
    port_idx = command.index("-LuaWorkerPort")
    assert command[port_idx + 1] == "8766"

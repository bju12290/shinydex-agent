from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from shinydex_agent import cli


runner = CliRunner()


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

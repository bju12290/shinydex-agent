from __future__ import annotations

import json
import logging
import platform
import subprocess
import sys
import time
from pathlib import Path
from typing import List, Optional

import typer

from shinydex_agent.config.defaults import build_default_config, render_default_config_yaml
from shinydex_agent.config.load import load_config
from shinydex_agent.config.merge import merge_config_override
from shinydex_agent.config.models import AgentConfig
from shinydex_agent.core.orchestrator import Orchestrator
from shinydex_agent.core.reporting import render_compare_report, render_run_report, write_probe_report
from shinydex_agent.core.run_context import RunContext
from shinydex_agent.core.status import read_status
from shinydex_agent.core.timeline import TimelineEvent, append_timeline_event
from shinydex_agent.emulator.errors import EmulatorError
from shinydex_agent.emulator.mgba_http import MgbaHttpAdapter
from shinydex_agent.methods.pointer_probe_client import PointerProbeClient, PROBE_PORT
from shinydex_agent.methods.soft_reset_starter_lua import SoftResetStarterLuaClient
from shinydex_agent.storage.db import get_dex_stats, get_next_target, get_stats, list_runs, seed_shinydex
from shinydex_agent.storage.models import ShinydexEntry
from shinydex_agent.utils.time import utc_now

app = typer.Typer(help="CLI entrypoint for local shiny hunting automation.")

REPO_ROOT = Path(__file__).resolve().parents[2]
DEV_RESTART_SCRIPT = REPO_ROOT / "scripts" / "dev" / "restart-mgba-dev.ps1"
PRESETS_DIR = REPO_ROOT / "presets" / "gen3"


def _available_preset_names() -> list[str]:
    return sorted(path.stem for path in PRESETS_DIR.glob("*.yaml"))


def _write_probe_artifacts(
    *,
    run_context: Optional[RunContext],
    summary: dict,
    screenshot_path: Optional[Path],
) -> None:
    if run_context is None:
        return
    append_timeline_event(
        run_context.timeline_path,
        TimelineEvent(
            event="probe_completed",
            timestamp=utc_now(),
            details={
                "summary_path": str(run_context.summary_path),
                "report_path": str(run_context.report_path),
                "screenshot_path": str(screenshot_path) if screenshot_path else None,
            },
        ),
    )
    write_probe_report(run_context, summary)


def _print_status_snapshot(snapshot: dict, *, json_output: bool) -> None:
    if json_output:
        typer.echo(json.dumps(snapshot, indent=2))
        return

    typer.echo(f"Source: {snapshot['source']}")
    typer.echo(f"Run ID: {snapshot['run_id']}")
    typer.echo(f"Status: {snapshot['status']}")
    if snapshot.get("method_kind"):
        typer.echo(f"Method: {snapshot['method_kind']}")
    if snapshot.get("game_id"):
        typer.echo(f"Game ID: {snapshot['game_id']}")
    typer.echo(f"Attempts total: {snapshot['attempts_total']}")
    typer.echo(f"Attempts succeeded: {snapshot['attempts_succeeded_total']}")
    typer.echo(f"Attempts failed: {snapshot['failed_attempts_total']}")
    typer.echo(f"Attempt failure rate: {snapshot['attempt_failure_rate']}")
    typer.echo(f"Attempt rate per minute: {snapshot['attempt_rate_per_min']}")
    if snapshot.get("recoveries_total") is not None:
        typer.echo(f"Recoveries: {snapshot['recoveries_total']}")
    if snapshot.get("duplicate_pid_count") is not None:
        typer.echo(f"Duplicate PIDs: {snapshot['duplicate_pid_count']} / {snapshot.get('distinct_pid_count', 0) + snapshot['duplicate_pid_count']} ({snapshot['duplicate_pid_rate']:.1%})")
    typer.echo(f"Runtime seconds: {snapshot['runtime_seconds']}")
    typer.echo(f"Shiny found: {snapshot['shiny_found']}")
    typer.echo(f"Last state: {snapshot['last_state']}")
    typer.echo(f"Artifacts: {snapshot['artifacts_dir']}")
    typer.echo(f"Summary: {snapshot['summary_path']}")
    typer.echo(f"Report: {snapshot['report_path']}")


def _build_compare_delta(summary_a: dict, summary_b: dict) -> dict:
    metric_keys = [
        "status",
        "attempts_total",
        "attempts_succeeded_total",
        "failed_attempts_total",
        "attempt_failure_rate",
        "attempt_rate_per_min",
        "runtime_seconds",
        "shiny_found",
        "distinct_pid_count",
        "duplicate_pid_count",
    ]
    delta: dict[str, object] = {}
    for key in metric_keys:
        value_a = summary_a.get(key)
        value_b = summary_b.get(key)
        if isinstance(value_a, bool) and isinstance(value_b, bool):
            delta[key] = {"from": value_a, "to": value_b, "changed": value_a != value_b}
            continue
        if isinstance(value_a, str) and isinstance(value_b, str):
            delta[key] = {"from": value_a, "to": value_b, "changed": value_a != value_b}
            continue
        if isinstance(value_a, (int, float)) and isinstance(value_b, (int, float)):
            delta[key] = round(float(value_b) - float(value_a), 4)
            continue
        delta[key] = {"from": value_a, "to": value_b}
    return delta


_MGBA_SCRIPTS_DIR = REPO_ROOT / "scripts" / "mgba"

# Maps method kind → the Lua worker script filename in scripts/mgba/.
# mGBASocketServer.lua is always prepended automatically; do not list it here.
_METHOD_LUA_WORKER_SCRIPT: dict[str, str] = {
    "soft_reset_starter": "soft_reset_starter_worker.lua",
    "random_encounter": "random_encounter_worker.lua",
}


def _derive_dev_restart_from_config(config: AgentConfig) -> tuple[list[Path], int]:
    """Return (lua_script_paths, lua_worker_port) derived from an AgentConfig.

    Always loads all three workers so both methods are reachable on their
    respective ports regardless of which method the config specifies.
    """
    lua_scripts: list[Path] = [
        _MGBA_SCRIPTS_DIR / "mGBASocketServer.lua",
        _MGBA_SCRIPTS_DIR / "soft_reset_starter_worker.lua",
        _MGBA_SCRIPTS_DIR / "random_encounter_worker.lua",
    ]

    if config.method.kind == "random_encounter":
        port = config.emulator.random_encounter_lua_worker_port
    else:
        port = config.emulator.lua_worker_port

    return lua_scripts, port


def _build_dev_restart_command(
    *,
    script_path: Path,
    rom_path: Optional[Path],
    state_path: Optional[Path],
    lua_script_paths: Optional[List[Path]],
    base_url: Optional[str],
    lua_worker_host: Optional[str],
    lua_worker_port: Optional[int],
    ready_timeout_seconds: Optional[int],
    verify_ready: bool,
) -> list[str]:
    command = [
        "powershell",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script_path),
    ]
    if rom_path is not None:
        command.extend(["-RomPath", str(rom_path)])
    if state_path is not None:
        command.extend(["-StatePath", str(state_path)])
    if lua_script_paths:
        command.extend(["-LuaScriptPath", ",".join(str(p) for p in lua_script_paths)])
    if base_url is not None:
        command.extend(["-BaseUrl", base_url])
    if lua_worker_host is not None:
        command.extend(["-LuaWorkerHost", lua_worker_host])
    if lua_worker_port is not None:
        command.extend(["-LuaWorkerPort", str(lua_worker_port)])
    if ready_timeout_seconds is not None:
        command.extend(["-ReadyTimeoutSeconds", str(ready_timeout_seconds)])
    if not verify_ready:
        command.append("-NoVerifyReady")
    return command


def _restart_mgba(config: AgentConfig) -> None:
    """Restart mGBA with all Lua workers. Windows-only (no-op on other platforms)."""
    if sys.platform != "win32":
        return
    lua_scripts, port = _derive_dev_restart_from_config(config)
    cmd = _build_dev_restart_command(
        script_path=DEV_RESTART_SCRIPT,
        rom_path=None,
        state_path=None,
        lua_script_paths=lua_scripts,
        base_url=None,
        lua_worker_host=None,
        lua_worker_port=port,
        ready_timeout_seconds=None,
        verify_ready=True,
    )
    result = subprocess.run(cmd, capture_output=False)
    if result.returncode != 0:
        typer.echo(f"[warn] mGBA restart exited with code {result.returncode}", err=True)


@app.command()
def init(
    output: Path = typer.Option(Path("agent.yaml"), help="Where to write the starter config."),
    preset: Optional[str] = typer.Option(
        None,
        "--preset",
        help="Copy a preset from presets/gen3/<name>.yaml instead of rendering the default starter config.",
    ),
    list_presets: bool = typer.Option(
        False,
        "--list-presets",
        help="Print the available preset names and exit.",
    ),
    force: bool = typer.Option(False, "--force", help="Overwrite an existing config file."),
) -> None:
    """Write a starter agent config."""

    available_presets = _available_preset_names()
    if list_presets:
        for preset_name in available_presets:
            typer.echo(preset_name)
        return

    if output.exists() and not force:
        raise typer.BadParameter(f"{output} already exists. Pass --force to overwrite it.")

    output.parent.mkdir(parents=True, exist_ok=True)
    if preset is not None:
        preset_path = PRESETS_DIR / f"{preset}.yaml"
        if not preset_path.exists():
            typer.echo(f"Preset '{preset}' was not found.")
            if available_presets:
                typer.echo("Available presets:")
                for preset_name in available_presets:
                    typer.echo(preset_name)
            raise typer.Exit(code=1)
        output.write_text(preset_path.read_text(encoding="utf-8"), encoding="utf-8")
    else:
        output.write_text(render_default_config_yaml(build_default_config()), encoding="utf-8")
    typer.echo(f"Wrote starter config to {output}")


@app.command("dev-restart")
def dev_restart(
    config_path: Optional[Path] = typer.Option(
        None,
        "--config",
        help=(
            "Derive Lua scripts and Lua worker port from an agent config. "
            "Always loads mGBASocketServer.lua plus the method-specific worker. "
            "Explicit flags override config-derived values."
        ),
    ),
    rom_path: Optional[Path] = typer.Option(None, help="Override the ROM path used for the restart."),
    state_path: Optional[Path] = typer.Option(None, help="Override the savestate path used for the restart."),
    lua_script: Optional[List[Path]] = typer.Option(
        None,
        "--lua-script",
        help="Lua script to auto-load after mGBA starts. Repeat to load multiple scripts in order. Overrides --config script list.",
    ),
    base_url: Optional[str] = typer.Option(None, help="Override the mGBA-http base URL used for ready checks."),
    lua_worker_host: Optional[str] = typer.Option(None, help="Override the Lua worker host used for ready checks."),
    lua_worker_port: Optional[int] = typer.Option(
        None,
        min=1,
        max=65535,
        help="Override the Lua worker port used for ready checks.",
    ),
    ready_timeout_seconds: Optional[int] = typer.Option(
        None,
        min=1,
        help="Override the time spent waiting for mGBA-http and the Lua worker to become reachable.",
    ),
    verify_ready: bool = typer.Option(
        True,
        "--verify-ready/--no-verify-ready",
        help="Wait for the HTTP bridge and Lua worker socket before returning.",
    ),
) -> None:
    """Restart the local mGBA dev stack and auto-load the configured Lua scripts.

    The simplest invocation is:

        shinydex dev-restart --config agent.yaml

    This automatically selects the correct Lua worker and port for the configured
    method and always includes the mGBA-http connector (mGBASocketServer.lua).
    The ROM and savestate are taken from the PowerShell script's defaults; the
    Lua worker loads the correct savestate at the start of each attempt.
    """

    if platform.system() != "Windows":
        typer.echo("shinydex dev-restart is only supported on Windows.", err=True)
        raise typer.Exit(code=1)

    if not DEV_RESTART_SCRIPT.exists():
        typer.echo(f"Dev restart script was not found: {DEV_RESTART_SCRIPT}", err=True)
        raise typer.Exit(code=1)

    # Derive Lua scripts and port from config when --config is provided.
    # Explicit CLI flags always win over config-derived values.
    effective_lua_scripts = lua_script or None
    effective_lua_worker_port = lua_worker_port

    if config_path is not None:
        try:
            config = load_config(config_path)
        except Exception as exc:
            typer.echo(f"Failed to load config {config_path}: {exc}", err=True)
            raise typer.Exit(code=1) from exc
        derived_scripts, derived_port = _derive_dev_restart_from_config(config)
        if effective_lua_scripts is None:
            effective_lua_scripts = derived_scripts
        if effective_lua_worker_port is None:
            effective_lua_worker_port = derived_port

    try:
        command = _build_dev_restart_command(
            script_path=DEV_RESTART_SCRIPT,
            rom_path=rom_path,
            state_path=state_path,
            lua_script_paths=effective_lua_scripts,
            base_url=base_url,
            lua_worker_host=lua_worker_host,
            lua_worker_port=effective_lua_worker_port,
            ready_timeout_seconds=ready_timeout_seconds,
            verify_ready=verify_ready,
        )
        result = subprocess.run(
            command,
            cwd=REPO_ROOT,
            check=False,
        )
    except FileNotFoundError as exc:
        typer.echo(f"Failed to launch PowerShell for dev restart: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    if result.returncode != 0:
        raise typer.Exit(code=result.returncode)


@app.command()
def probe(
    base_url: str = typer.Option("http://127.0.0.1:5000", help="Base URL for the mGBA-http server."),
    workspace: Optional[Path] = typer.Option(
        Path("runs"),
        help="Root folder for generated probe artifacts.",
    ),
    rom_path: Optional[Path] = typer.Option(None, help="Optional ROM path to load before probing."),
    state_path: Optional[Path] = typer.Option(None, help="Optional savestate path to load before probing."),
    button: Optional[str] = typer.Option(None, help="Optional button to tap during the probe."),
    hold_frames: int = typer.Option(15, min=1, help="Button hold duration in frames."),
    capture_screenshot: bool = typer.Option(True, help="Capture a screenshot into the run workspace."),
    verify_lua_worker: bool = typer.Option(
        False,
        help="Also verify that the Lua worker socket is reachable and responds to PING.",
    ),
    lua_worker_host: str = typer.Option("127.0.0.1", help="Lua worker host to verify."),
    lua_worker_port: int = typer.Option(8765, min=1, max=65535, help="Lua worker port to verify."),
    lua_worker_timeout_seconds: float = typer.Option(5.0, min=0.1, help="Lua worker probe timeout in seconds."),
    json_output: bool = typer.Option(False, "--json", help="Print the probe summary as JSON."),
) -> None:
    """Probe a running mGBA-http instance and optionally produce a run artifact bundle."""

    adapter = MgbaHttpAdapter(base_url=base_url)
    run_context = RunContext.create(workspace) if workspace else None
    lua_worker_probe: Optional[dict[str, object]] = None

    screenshot_path: Optional[Path] = None
    try:
        if run_context is not None:
            append_timeline_event(
                run_context.timeline_path,
                TimelineEvent(
                    event="probe_started",
                    timestamp=utc_now(),
                    details={"base_url": base_url},
                ),
            )

        if rom_path is not None:
            adapter.load_rom(rom_path)
        if state_path is not None:
            adapter.load_state(state_path)
        if button is not None:
            adapter.hold_button(button, hold_frames)

        probe_result = adapter.probe()
        if verify_lua_worker:
            lua_client = SoftResetStarterLuaClient(
                host=lua_worker_host,
                port=lua_worker_port,
                timeout_seconds=lua_worker_timeout_seconds,
            )
            try:
                lua_client.ping()
            finally:
                lua_client.close()
            lua_worker_probe = {
                "host": lua_worker_host,
                "port": lua_worker_port,
                "status": "ok",
            }

        if capture_screenshot and run_context is not None:
            screenshot_path = run_context.frames_dir / "probe.png"
            adapter.capture_screenshot(screenshot_path)

        summary = {
            "run_id": run_context.run_id if run_context else None,
            "timestamp": utc_now().isoformat(),
            "probe": probe_result.model_dump(mode="json"),
            "rom_path": str(rom_path) if rom_path else None,
            "state_path": str(state_path) if state_path else None,
            "button": button,
            "hold_frames": hold_frames if button else None,
            "screenshot_path": str(screenshot_path) if screenshot_path else None,
            "lua_worker_probe": lua_worker_probe,
        }
    except EmulatorError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1)
    finally:
        adapter.close()

    _write_probe_artifacts(
        run_context=run_context,
        summary=summary,
        screenshot_path=screenshot_path,
    )

    if json_output:
        typer.echo(json.dumps(summary, indent=2))
        return

    typer.echo(f"Connected to {probe_result.base_url}")
    typer.echo(f"Platform: {probe_result.platform or 'unknown'}")
    typer.echo(f"Game title: {probe_result.game_title or 'unavailable'}")
    typer.echo(f"Current frame: {probe_result.current_frame if probe_result.current_frame is not None else 'unavailable'}")
    if lua_worker_probe is not None:
        typer.echo(f"Lua worker: {lua_worker_probe['host']}:{lua_worker_probe['port']} OK")
    if run_context is not None:
        typer.echo(f"Artifacts: {run_context.run_dir}")


_PROBE_SCRIPT = REPO_ROOT / "scripts" / "dev" / "pointer_probe.lua"


@app.command("probe-pointers")
def probe_pointers(
    config_path: Path = typer.Option(Path("agent.yaml"), "--config", help="Agent config to derive game_id, state_path, and route_actions from."),
    passes: int = typer.Option(3, min=1, help="Number of passes to run for stability analysis."),
    auto_restart: bool = typer.Option(
        False,
        "--auto-restart/--no-auto-restart",
        help=(
            "Restart mGBA and load the pointer probe script before connecting. "
            "Equivalent to running: shinydex dev-restart --config ... --lua-script pointer_probe.lua"
        ),
    ),
    probe_host: str = typer.Option("127.0.0.1", help="Pointer probe host."),
    probe_port: int = typer.Option(PROBE_PORT, min=1, max=65535, help="Pointer probe port."),
    connect_timeout_seconds: float = typer.Option(60.0, min=1.0, help="Seconds to wait for the probe to become reachable."),
    scan_iwram: bool = typer.Option(False, "--scan-iwram", help="Scan IWRAM at each sample point to discover battle-function pointer addresses (gBattleMainFunc, etc.)."),
    sample_bmf_intro: bool = typer.Option(False, "--sample-bmf-intro", help="Log every gBattleMainFunc transition during the intro window to find the 'A wild X appeared!' dismissal checkpoint."),
    json_output: bool = typer.Option(False, "--json", help="Print results as JSON (machine-readable for agents)."),
    output: Optional[Path] = typer.Option(None, help="Write results to a JSON file in addition to stdout."),
) -> None:
    """Discover stable gMain.callback2 / task-function addresses for method checkpoints.

    Loads the pointer probe into mGBA (optionally via --auto-restart), runs the method's
    route_actions to trigger encounters, drives the flee sequence, and samples memory at
    each timing boundary. After PASSES passes it prints a stability report and
    copy-pasteable Lua stubs for isCheckpointSatisfied.

    Typical agent workflow:

        shinydex probe-pointers --config agent.yaml --passes 3 --auto-restart --json

    Or two-step (restart separately to inspect mGBA first):

        shinydex dev-restart --config agent.yaml \\
            --lua-script scripts/mgba/mGBASocketServer.lua \\
            --lua-script scripts/dev/pointer_probe.lua \\
            --lua-worker-port 8767
        shinydex probe-pointers --config agent.yaml --passes 3 --json
    """
    try:
        config = load_config(config_path)
    except Exception as exc:
        typer.echo(f"Failed to load config {config_path}: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    if auto_restart:
        if platform.system() != "Windows":
            typer.echo("--auto-restart is only supported on Windows.", err=True)
            raise typer.Exit(code=1)
        if not DEV_RESTART_SCRIPT.exists():
            typer.echo(f"Dev restart script not found: {DEV_RESTART_SCRIPT}", err=True)
            raise typer.Exit(code=1)
        if not _PROBE_SCRIPT.exists():
            typer.echo(f"Pointer probe script not found: {_PROBE_SCRIPT}", err=True)
            raise typer.Exit(code=1)
        connector = _MGBA_SCRIPTS_DIR / "mGBASocketServer.lua"
        lua_scripts = [connector, _PROBE_SCRIPT]
        command = _build_dev_restart_command(
            script_path=DEV_RESTART_SCRIPT,
            rom_path=None,
            state_path=None,
            lua_script_paths=lua_scripts,
            base_url=None,
            lua_worker_host=probe_host,
            lua_worker_port=probe_port,
            ready_timeout_seconds=None,
            verify_ready=True,
        )
        try:
            result = subprocess.run(command, cwd=REPO_ROOT, check=False)
        except FileNotFoundError as exc:
            typer.echo(f"Failed to launch PowerShell for dev restart: {exc}", err=True)
            raise typer.Exit(code=1) from exc
        if result.returncode != 0:
            raise typer.Exit(code=result.returncode)

    client = PointerProbeClient(
        host=probe_host,
        port=probe_port,
        timeout_seconds=connect_timeout_seconds,
    )
    try:
        client.ping()
        result_data = client.run_probe(config=config, passes=passes, scan_iwram=scan_iwram, sample_bmf_intro=sample_bmf_intro)
    except Exception as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1)
    finally:
        client.close()

    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(result_data, indent=2), encoding="utf-8")

    if json_output:
        typer.echo(json.dumps(result_data, indent=2))
        return

    typer.echo(f"Probe complete — {result_data['passes']} passes")
    typer.echo("")
    for name, cp in result_data["checkpoints"].items():
        status = "STABLE" if cp["stable"] else "UNSTABLE"
        cb2_str   = f"0x{cp['cb2']:08X}"  if cp["cb2"]  is not None else "none"
        task_str  = f"0x{cp['task']:08X}" if cp["task"] is not None else "none"
        state_str = str(cp["main_state"]) if cp["main_state"] is not None else "none"
        typer.echo(f"  {name}: {status}  cb2={cb2_str}  task={task_str}  main_state={state_str}")

    typer.echo("")
    typer.echo("Proposed checkpoints (paste into isCheckpointSatisfied):")
    for name, cp in result_data["checkpoints"].items():
        if cp["proposed_lua"]:
            typer.echo(cp["proposed_lua"])

    scan_diffs = result_data.get("scan_diffs") or []
    if scan_diffs:
        typer.echo("")
        typer.echo("IWRAM scan diffs (candidate gBattleMainFunc / battle sub-state pointers):")
        for diff in scan_diffs:
            typer.echo(
                f"  addr={diff.get('addr', '?')}  "
                f"{diff.get('name_a', '?')}={diff.get('val_a', '?')}  "
                f"-> {diff.get('name_b', '?')}={diff.get('val_b', '?')}"
            )

    bmf_transitions = result_data.get("bmf_transitions") or []
    if bmf_transitions:
        typer.echo("")
        typer.echo("gBattleMainFunc transitions during intro window (per pass):")
        for t in bmf_transitions:
            typer.echo(
                f"  pass={t.get('pass', '?')}  frame={t.get('frame', '?')}  bmf={t.get('bmf', '?')}"
            )
        # Identify the last unique BMF seen (stable across passes = candidate checkpoint)
        by_pass: dict[str, list[dict[str, str]]] = {}
        for t in bmf_transitions:
            p = t.get("pass", "?")
            by_pass.setdefault(p, []).append(t)
        last_entries = [ts[-1] for ts in by_pass.values() if ts]
        last_bmfs = [e["bmf"] for e in last_entries]
        last_frames = [int(e.get("frame", 0)) for e in last_entries]
        if last_bmfs and len(set(last_bmfs)) == 1:
            avg_frame = sum(last_frames) // len(last_frames) if last_frames else "?"
            typer.echo(f"\n  Candidate checkpoint (last BMF, stable across all passes): bmf={last_bmfs[0]}")
            typer.echo(f"  Appears at ~frame {avg_frame} of the 300-frame window.")
            typer.echo(f"  Remaining frames after appearance (= buffer needed): ~{300 - avg_frame if isinstance(avg_frame, int) else '?'}")
            typer.echo("  Add to isCheckpointSatisfied in random_encounter_worker.lua:")
            typer.echo(f'    if checkpoint == "firered_battle_text_ready" then')
            typer.echo(f"        local raw = emu:read32(profile.gBattleMainFuncAddr)")
            typer.echo(f"        return normalizePointer(raw) == {last_bmfs[0]}")
            typer.echo(f"    end")
        elif last_bmfs:
            typer.echo(f"\n  WARNING: last BMF varies across passes — not a stable checkpoint: {set(last_bmfs)}")

    if output is not None:
        typer.echo(f"\nResults written to {output}")


@app.command("probe-pos")
def probe_pos(
    config_path: Path = typer.Option(Path("agent.yaml"), "--config", help="Agent config (used for game_id and probe host/port)."),
    probe_host: str = typer.Option("127.0.0.1", help="Pointer probe host."),
    probe_port: int = typer.Option(PROBE_PORT, min=1, max=65535, help="Pointer probe port."),
    connect_timeout_seconds: float = typer.Option(10.0, min=1.0, help="Seconds to wait for the probe."),
    json_output: bool = typer.Option(False, "--json", help="Print result as JSON."),
) -> None:
    """Read the player's current tile coordinates to verify gSaveBlock1Ptr.

    Requires the pointer probe to be loaded in mGBA (see probe-pointers --auto-restart).
    Stand the player somewhere known, run this command, and confirm x/y match the
    tile you expect.

        shinydex probe-pos --config agent.yaml
    """
    try:
        config = load_config(config_path)
    except Exception as exc:
        typer.echo(f"Failed to load config {config_path}: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    client = PointerProbeClient(host=probe_host, port=probe_port, timeout_seconds=connect_timeout_seconds)
    try:
        pos = client.read_pos(game_id=config.project.game_id)
    except Exception as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1)
    finally:
        client.close()

    if json_output:
        typer.echo(json.dumps(pos, indent=2))
        return

    typer.echo(f"game_id:         {pos['game_id']}")
    typer.echo(f"save_block_ptr:  0x{pos['save_block_ptr']:08X}")
    typer.echo(f"save_block_base: 0x{pos['save_block_base']:08X}")
    typer.echo(f"player tile:     x={pos['x']}  y={pos['y']}")


@app.command()
def report(
    run_id: str = typer.Argument(..., help="Run ID to re-render the report for."),
    workspace: Path = typer.Option(Path("runs"), help="Root folder for run artifacts."),
    json_output: bool = typer.Option(False, "--json", help="Print the summary as JSON."),
) -> None:
    """Re-render report.md for a past run from its summary.json."""
    run_dir = workspace / run_id
    summary_path = run_dir / "summary.json"
    report_path = run_dir / "report.md"

    if not summary_path.exists():
        typer.echo(f"No summary found for run {run_id} at {summary_path}", err=True)
        raise typer.Exit(code=1)

    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    report_path.write_text(render_run_report(summary), encoding="utf-8")

    if json_output:
        typer.echo(json.dumps(summary, indent=2))
        return

    typer.echo(f"Report written to {report_path}")


@app.command()
def compare(
    run_id_a: str = typer.Argument(..., help="First run ID to compare."),
    run_id_b: str = typer.Argument(..., help="Second run ID to compare."),
    workspace: Path = typer.Option(Path("runs"), help="Root folder for run artifacts."),
    json_output: bool = typer.Option(False, "--json", help="Print comparison as JSON."),
) -> None:
    """Compare two past runs using their summary.json files."""

    summary_path_a = workspace / run_id_a / "summary.json"
    summary_path_b = workspace / run_id_b / "summary.json"
    if not summary_path_a.exists():
        typer.echo(f"No summary found for run {run_id_a} at {summary_path_a}", err=True)
        raise typer.Exit(code=1)
    if not summary_path_b.exists():
        typer.echo(f"No summary found for run {run_id_b} at {summary_path_b}", err=True)
        raise typer.Exit(code=1)

    summary_a = json.loads(summary_path_a.read_text(encoding="utf-8"))
    summary_b = json.loads(summary_path_b.read_text(encoding="utf-8"))

    if json_output:
        typer.echo(
            json.dumps(
                {
                    "run_a": summary_a,
                    "run_b": summary_b,
                    "delta": _build_compare_delta(summary_a, summary_b),
                },
                indent=2,
            )
        )
        return

    typer.echo(render_compare_report(summary_a, summary_b))


@app.command()
def stop(
    workspace: Path = typer.Option(Path("runs"), help="Runs workspace root where the sentinel will be written."),
) -> None:
    """Request a graceful stop for the currently running hunt."""
    sentinel = workspace / "STOP"
    sentinel.parent.mkdir(parents=True, exist_ok=True)
    sentinel.write_text("", encoding="utf-8")
    typer.echo(f"Stop requested. The running hunt will stop before the next attempt.")
    typer.echo(f"Sentinel: {sentinel}")


@app.command()
def run(
    config: Path = typer.Option(Path("agent.yaml"), help="Path to the agent config."),
    attempt_limit: Optional[int] = typer.Option(
        None,
        min=1,
        help="Override policy.attempt_limit for this run.",
    ),
    json_output: bool = typer.Option(False, "--json", help="Print the run summary as JSON."),
    no_restart: bool = typer.Option(False, "--no-restart", help="Skip mGBA restart before running."),
) -> None:
    """Run one configured hunt."""

    try:
        config = load_config(config)
        if attempt_limit is not None:
            config.policy.attempt_limit = attempt_limit
        if config.method.debug_logging:
            logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
        if not no_restart:
            _restart_mgba(config)
        result = Orchestrator(config=config).run()
    except KeyboardInterrupt:
        raise typer.Exit(code=130)
    except (EmulatorError, ValueError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1)

    summary = result["summary"]
    run_context = result["run_context"]
    if json_output:
        typer.echo(json.dumps(summary, indent=2))
        return

    typer.echo(f"Configured attempts: {summary['attempt_limit']}")
    if summary["runtime_limit_hours"] is not None:
        typer.echo(f"Runtime limit hours: {summary['runtime_limit_hours']}")
    typer.echo(f"Run ID: {summary['run_id']}")
    typer.echo(f"Status: {summary['status']}")
    typer.echo(f"Method: {summary['method_kind']}")
    typer.echo(f"Attempts total: {summary['attempts_total']}")
    typer.echo(f"Attempts succeeded: {summary['attempts_succeeded_total']}")
    typer.echo(f"Attempts failed: {summary['failed_attempts_total']}")
    typer.echo(f"Attempt failure rate: {summary['attempt_failure_rate']}")
    typer.echo(f"Recoveries: {summary['recoveries_total']}")
    typer.echo(f"High-level recoveries: {summary['high_level_recoveries_total']}")
    typer.echo(f"Progress stalls: {summary['progress_stalls_total']}")
    typer.echo(f"Emulator disconnects: {summary['emulator_disconnects_total']}")
    typer.echo(f"Shiny found: {summary['shiny_found']}")
    typer.echo(f"Artifacts: {run_context.run_dir}")
    if summary["status"] == "stopped":
        raise typer.Exit(code=130)


@app.command()
def list(
    db_path: Path = typer.Option(Path("runs/shinydex_agent.db"), help="Path to the run database."),
    limit: int = typer.Option(20, min=1, help="Maximum number of runs to show."),
    json_output: bool = typer.Option(False, "--json", help="Print runs as JSON."),
) -> None:
    """List recent stored runs."""

    runs = list_runs(db_path, limit=limit)
    if json_output:
        typer.echo(
            json.dumps(
                [
                    {
                        "run_id": run.run_id,
                        "status": run.status,
                        "started_at": run.started_at,
                        "finished_at": run.finished_at,
                        "game_id": run.game_id,
                        "method_kind": run.method_kind,
                        "target_label": run.target_label,
                        "shiny_found": run.shiny_found,
                        "attempts_total": run.attempts_total,
                        "attempts_succeeded_total": run.attempts_total - run.failed_attempts_total,
                        "failed_attempts_total": run.failed_attempts_total,
                        "attempt_failure_rate": round(
                            run.failed_attempts_total / run.attempts_total,
                            4,
                        )
                        if run.attempts_total
                        else 0.0,
                        "runtime_seconds": run.runtime_seconds,
                        "attempt_rate_per_min": run.attempt_rate_per_min,
                        "distinct_pid_count": run.distinct_pid_count,
                        "duplicate_pid_count": run.duplicate_pid_count,
                        "high_level_recoveries_total": run.high_level_recoveries_total,
                        "progress_stalls_total": run.progress_stalls_total,
                        "emulator_disconnects_total": run.emulator_disconnects_total,
                        "summary_path": str(run.summary_path),
                        "report_path": str(run.report_path),
                    }
                    for run in runs
                ],
                indent=2,
            )
        )
        return

    if not runs:
        typer.echo(f"No runs found in {db_path}")
        return

    for run in runs:
        typer.echo(
            " | ".join(
                [
                    run.run_id,
                    run.status,
                    run.method_kind,
                    f"shiny={run.shiny_found}",
                    f"attempts={run.attempts_total}",
                    f"successes={run.attempts_total - run.failed_attempts_total}",
                    f"failures={run.failed_attempts_total}",
                    f"dup_pids={run.duplicate_pid_count}",
                    f"hi_recoveries={run.high_level_recoveries_total}",
                    run.started_at,
                ]
            )
        )


@app.command()
def status(
    workspace: Path = typer.Option(Path("runs"), help="Path to the runs workspace root."),
    db_path: Path = typer.Option(Path("runs/shinydex_agent.db"), help="Path to the run database."),
    watch: bool = typer.Option(False, "--watch", help="Refresh status output continuously."),
    interval_seconds: float = typer.Option(
        2.0,
        "--interval-seconds",
        min=0.1,
        help="Refresh interval in seconds when --watch is enabled.",
    ),
    json_output: bool = typer.Option(False, "--json", help="Print status as JSON."),
) -> None:
    """Show active run status or the latest stored run summary."""

    def print_once() -> None:
        snapshot = read_status(workspace=workspace, db_path=db_path)
        if snapshot is None:
            typer.echo(f"No active run found in {workspace} and no stored runs in {db_path}")
            return
        _print_status_snapshot(snapshot, json_output=json_output)

    if not watch:
        print_once()
        return

    try:
        while True:
            print_once()
            time.sleep(interval_seconds)
    except KeyboardInterrupt:
        raise typer.Exit(code=130)


@app.command()
def stats(
    db_path: Path = typer.Option(Path("runs/shinydex_agent.db"), help="Path to the run database."),
    run_id: Optional[str] = typer.Option(None, help="Optional run ID for run-specific stats."),
    json_output: bool = typer.Option(False, "--json", help="Print stats as JSON."),
) -> None:
    """Show aggregate run and PID statistics."""

    summary = get_stats(db_path, run_id=run_id)
    if json_output:
        typer.echo(json.dumps(summary, indent=2))
        return

    if summary["runs_total"] == 0:
        typer.echo(f"No run stats found in {db_path}")
        return

    if "run" in summary:
        run = summary["run"]
        typer.echo(f"Run ID: {run['run_id']}")
        typer.echo(f"Status: {run['status']}")
        typer.echo(f"Method: {run['method_kind']}")
        typer.echo(f"Shiny found: {run['shiny_found']}")
        typer.echo(f"Attempts total: {run['attempts_total']}")
        typer.echo(f"Attempts succeeded: {run['attempts_succeeded_total']}")
        typer.echo(f"Attempts failed: {run['failed_attempts_total']}")
        typer.echo(f"Attempt failure rate: {run['attempt_failure_rate']}")
        typer.echo(f"Duplicate PIDs: {run['duplicate_pid_count']}")
        typer.echo(f"Distinct PIDs: {run['distinct_pid_count']}")
        typer.echo(f"High-level recoveries: {run['high_level_recoveries_total']}")
        typer.echo(f"Progress stalls: {run['progress_stalls_total']}")
        typer.echo(f"Emulator disconnects: {run['emulator_disconnects_total']}")
        typer.echo(f"Summary: {run['summary_path']}")
        typer.echo(f"Report: {run['report_path']}")
        typer.echo(f"Jitter range: {summary['jitter_frames_min']}-{summary['jitter_frames_max']}")
        typer.echo(f"Jitter avg: {summary['jitter_frames_avg']}")
        return

    typer.echo(f"Runs total: {summary['runs_total']}")
    typer.echo(f"Attempts total: {summary['attempts_total']}")
    typer.echo(f"Attempts succeeded total: {summary['attempts_succeeded_total']}")
    typer.echo(f"Attempts failed total: {summary['failed_attempts_total']}")
    typer.echo(f"Attempt failure rate: {summary['attempt_failure_rate']}")
    typer.echo(f"Shinies found: {summary['shinies_found']}")
    typer.echo(f"Distinct PIDs: {summary['distinct_pid_count']}")
    typer.echo(f"Duplicate PIDs: {summary['duplicate_pid_count']}")
    typer.echo(f"Jitter min: {summary['jitter_frames_min']}")
    typer.echo(f"Jitter max: {summary['jitter_frames_max']}")
    typer.echo(f"Jitter avg: {summary['jitter_frames_avg']}")


@app.command("init-dex")
def init_dex(
    config: Path = typer.Option(Path("agent.yaml"), help="Path to the agent config."),
    db_path: Path = typer.Option(Path("runs/shinydex_agent.db"), help="Path to the database."),
    data_dir: Path = typer.Option(Path("data/obtainable"), help="Directory containing seed YAML files."),
) -> None:
    """Seed the shinydex catalog from data/obtainable/<game_id>.yaml."""
    import yaml

    cfg = load_config(config)
    game_id = cfg.project.game_id
    seed_path = data_dir / f"{game_id}.yaml"
    if not seed_path.exists():
        typer.echo(f"Seed file not found: {seed_path}", err=True)
        raise typer.Exit(code=1)

    payload = yaml.safe_load(seed_path.read_text(encoding="utf-8")) or {}
    raw_entries = payload.get("entries", [])
    entries: list[ShinydexEntry] = []
    for e in raw_entries:
        override = e.get("config_override")
        entries.append(
            ShinydexEntry(
                id=None,
                game_id=game_id,
                species_id=e["species_id"],
                pokemon_name=e["pokemon_name"],
                hunting_method=e["hunting_method"],
                encounter_rate=float(e.get("encounter_rate", 0.0)),
                priority=int(e.get("priority", 100)),
                preset_name=e["preset_name"],
                config_override=json.dumps(override) if override else None,
                location=e.get("location") or None,
                group_id=e.get("group_id") or None,
                group_default=bool(e.get("group_default", True)),
                caught=False,
                caught_run_id=None,
                caught_at=None,
            )
        )

    # Validate exclusive groups: each group_id must have exactly one group_default=True entry.
    from collections import defaultdict
    group_defaults: dict[str, list[str]] = defaultdict(lambda: [])
    for entry in entries:
        if entry.group_id is not None:
            if entry.group_default:
                group_defaults[entry.group_id].append(entry.pokemon_name)
    for gid, defaults in group_defaults.items():
        if len(defaults) != 1:
            typer.echo(
                f"Config error: group '{gid}' must have exactly one group_default: true "
                f"(found {len(defaults)}: {defaults})",
                err=True,
            )
            raise typer.Exit(code=1)
    # Also flag groups with members but no default.
    all_group_ids = {e.group_id for e in entries if e.group_id is not None}
    for gid in all_group_ids:
        if gid not in group_defaults:
            members = [e.pokemon_name for e in entries if e.group_id == gid]
            typer.echo(
                f"Config error: group '{gid}' has no group_default: true entry (members: {members})",
                err=True,
            )
            raise typer.Exit(code=1)

    db_path.parent.mkdir(parents=True, exist_ok=True)
    seed_shinydex(db_path, entries)
    typer.echo(f"Seeded {len(entries)} entries for {game_id}.")


@app.command("dex-status")
def dex_status(
    config: Path = typer.Option(Path("agent.yaml"), help="Path to the agent config."),
    db_path: Path = typer.Option(Path("runs/shinydex_agent.db"), help="Path to the database."),
    json_output: bool = typer.Option(False, "--json", help="Print as JSON."),
) -> None:
    """Show caught vs obtainable count and next recommended target."""
    cfg = load_config(config)
    game_id = cfg.project.game_id
    stats = get_dex_stats(db_path, game_id)
    next_target = get_next_target(db_path, game_id)

    if json_output:
        output: dict = dict(stats)
        output["next_target"] = (
            {
                "species_id": next_target.species_id,
                "pokemon_name": next_target.pokemon_name,
                "hunting_method": next_target.hunting_method,
                "preset_name": next_target.preset_name,
                "priority": next_target.priority,
            }
            if next_target
            else None
        )
        typer.echo(json.dumps(output, indent=2))
        return

    if stats["total"] == 0:
        typer.echo(f"No shinydex entries found for {game_id}. Run `shinydex init-dex` first.")
        return

    next_str = (
        f"{next_target.pokemon_name} ({next_target.preset_name})" if next_target else "all caught!"
    )
    typer.echo(f"Caught: {stats['caught']} / {stats['total']}  |  Next: {next_str}")


@app.command()
def plan(
    config: Path = typer.Option(Path("agent.yaml"), help="Path to the agent config."),
    db_path: Path = typer.Option(Path("runs/shinydex_agent.db"), help="Path to the database."),
    run: bool = typer.Option(False, "--run", help="Execute the recommended hunt immediately."),
    json_output: bool = typer.Option(False, "--json", help="Print as JSON."),
    no_restart: bool = typer.Option(False, "--no-restart", help="Skip mGBA restart before running (only applies with --run)."),
) -> None:
    """Print the recommended next hunt target and the command to run it. Pass --run to execute immediately."""
    cfg = load_config(config)
    game_id = cfg.project.game_id
    target = get_next_target(db_path, game_id)

    if target is None:
        typer.echo("All shinies caught!")
        raise typer.Exit(code=0)

    preset_path = REPO_ROOT / "presets" / f"{target.preset_name}.yaml"

    if run:
        merged = load_config(preset_path)
        if target.config_override:
            merged = merge_config_override(merged, target.config_override)
        if not no_restart:
            _restart_mgba(merged)
        typer.echo(f"Running:  {target.pokemon_name} (#{target.species_id})")
        typer.echo(f"Preset:   {preset_path}")
        if target.config_override:
            typer.echo(f"Overrides: {target.config_override}")
        try:
            result = Orchestrator(config=merged).run()
        except KeyboardInterrupt:
            raise typer.Exit(code=130)
        except (EmulatorError, ValueError) as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(code=1)
        summary = result["summary"]
        run_context = result["run_context"]
        if json_output:
            typer.echo(json.dumps(summary, indent=2))
            return
        typer.echo(f"Run ID: {summary['run_id']}")
        typer.echo(f"Status: {summary['status']}")
        typer.echo(f"Shiny found: {summary['shiny_found']}")
        typer.echo(f"Attempts total: {summary['attempts_total']}")
        typer.echo(f"Artifacts: {run_context.run_dir}")
        if summary["status"] == "stopped":
            raise typer.Exit(code=130)
        return

    preset_path_str = f"presets/{target.preset_name}.yaml"
    if json_output:
        typer.echo(
            json.dumps(
                {
                    "species_id": target.species_id,
                    "pokemon_name": target.pokemon_name,
                    "hunting_method": target.hunting_method,
                    "preset_name": target.preset_name,
                    "config_override": json.loads(target.config_override)
                    if target.config_override
                    else None,
                    "priority": target.priority,
                    "encounter_rate": target.encounter_rate,
                    "suggested_command": f"shinydex run --config {preset_path_str}",
                },
                indent=2,
            )
        )
        return

    typer.echo(f"Next target:  {target.pokemon_name} (#{target.species_id})")
    typer.echo(f"Method:       {target.hunting_method}")
    typer.echo(f"Preset:       {preset_path_str}")
    if target.config_override:
        typer.echo(f"Overrides:    {target.config_override}")
    typer.echo(f"Run with:     shinydex run --config {preset_path_str}")


def main() -> None:
    app()


if __name__ == "__main__":
    main()

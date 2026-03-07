# Project Context

> **AGENT INSTRUCTIONS:**
> - Keep entries short and factual — this is a handoff document
> - When starting a new worktree, copy the latest status into "In progress"
> - When finishing a worktree, move completed work to "Just finished" and delete stale worktree entry
> - Never delete previous entries, just add new ones above the most recent entry

---

## Queued Tasks (Codex — Junior Dev delegation)
> Delegated to Codex. I own design and review; Codex owns execution.
> Each task includes files to touch and a verify step. Run `pytest` after every task.

### CT-5: Add preset validation test *(small)*
**File:** `tests/test_config.py`
**Change:** Add a test that calls `load_config(REPO_ROOT / "presets/gen3/firered_soft_reset.yaml")`
and asserts: no exception, `config.project.game_id == "pokemon_firered_us"`,
`config.method.kind == "soft_reset_starter"`, `config.policy.runtime_limit_hours == 12.0`.
**Note:** Resolve `REPO_ROOT` as `Path(__file__).resolve().parents[1]`.

---

### CT-6: `shinydex compare <run_id_a> <run_id_b>` command *(medium)*
**Why:** Listed in design.md as a planned command; infra already exists.
**Files:**
- `src/shinydex_agent/cli.py` — add `compare` command with two positional `run_id` args,
  `--workspace` option (default `runs`), and `--json` flag
- `src/shinydex_agent/core/reporting.py` — add `render_compare_report(summary_a, summary_b) -> str`
  that shows side-by-side deltas for: `status`, `attempts_total`, `attempts_succeeded_total`,
  `failed_attempts_total`, `attempt_failure_rate`, `attempt_rate_per_min`, `runtime_seconds`,
  `shiny_found`, `distinct_pid_count`, `duplicate_pid_count`
- `tests/test_cli.py` — test: two run directories each with a `summary.json`; call
  `shinydex compare <id_a> <id_b>`; verify exit 0 and output contains both run IDs
- `tests/test_reporting.py` — unit test for `render_compare_report`

**Pattern:** `report` command reads one `summary.json`; `compare` reads two and diffs them.
The command prints the rendered comparison to stdout (no file written).
`--json` outputs `{"run_a": <summary_a>, "run_b": <summary_b>, "delta": {...}}`.

---

### CT-7: `shinydex init --preset <name>` flag *(medium)*
**Why:** Makes `shinydex init` useful beyond the blank default config.
**Files:**
- `src/shinydex_agent/cli.py` — add `--preset` option to `init`; if provided, look up
  `REPO_ROOT / "presets" / "gen3" / f"{preset}.yaml"` and copy it to `output` unchanged
  (preserving comments). If preset name not found, print available presets and exit 1.
- Add `--list-presets` flag that prints all YAML filenames in `presets/gen3/` (stems only)
  and exits 0.
- `tests/test_cli.py` — tests: `init --preset firered_soft_reset` writes a file containing
  `game_id: pokemon_firered_us`; `init --list-presets` prints `firered_soft_reset`;
  `init --preset nonexistent` exits 1.

---

### CT-8: Write `env.json` artifact at run start *(medium)*
**Why:** Design doc specifies `runs/<run_id>/env.json`; it's currently never written.
**Files:**
- `src/shinydex_agent/core/run_context.py` — add `env_path: Path` field;
  set to `run_dir / "env.json"` in `RunContext.create()`
- `src/shinydex_agent/core/orchestrator.py` — after `write_yaml(config_snapshot_path, ...)`
  write `env.json` via `write_json(run_context.env_path, {...})`. Contents:
  `platform` (from `platform.system()`), `python_version` (from `platform.python_version()`),
  `shinydex_agent_version` (hardcode `"dev"` for now), `started_at` (ISO string)
- `tests/test_orchestrator.py` — assert `(run_context.run_dir / "env.json").exists()`
  and that it contains `"platform"` key after `Orchestrator.run()`

---

### CT-9: `shinydex list` filters: `--status` and `--shiny-only` *(medium)*
**Why:** With many runs in the DB, filtering is essential UX.
**Files:**
- `src/shinydex_agent/storage/db.py` — add optional `status: str | None = None` and
  `shiny_only: bool = False` params to `list_runs()`; build the `WHERE` clause from them
- `src/shinydex_agent/cli.py` — add `--status TEXT` and `--shiny-only` options to `list`;
  pass them through to `list_runs()`
- `tests/test_storage.py` — tests: store 3 runs with different statuses, filter by
  `status="completed"` returns only matching runs; `shiny_only=True` returns only
  runs with `shiny_found=True`
- `tests/test_cli.py` — test: invoke `list --status completed --json`, verify only
  matching runs appear

---

### CT-10: Add attempt-timing stats to `shinydex stats` *(medium)*
**Why:** `get_stats()` already queries the attempts table for jitter; adding duration is trivial SQL.
**Files:**
- `src/shinydex_agent/storage/db.py` — add `avg_attempt_duration_seconds` (`AVG(duration_seconds)`)
  and `total_runtime_seconds` (`SUM(duration_seconds)`) to the `attempt_row` query in `get_stats()`;
  include them in the returned dict (round to 3 decimal places, return `None` if no attempts)
- `src/shinydex_agent/cli.py` — display the two new fields in `stats` command output
- `tests/test_storage.py` — assert `get_stats()` returns correct `avg_attempt_duration_seconds`
  and `total_runtime_seconds` values after `store_attempts()`

---

## Open Issues (carry forward until resolved)
- worktrees/claude venv not set up with uv (user noted); tests run against main repo venv

## 2026-03-06

**Status:** Completed dev-restart automation update in `worktrees/dev-restart-adjustments`.

**Just finished:**
- Updated `scripts/dev/restart-mgba-dev.ps1` so `shinydex dev-restart` no longer stops at manual Lua loading:
  - resolves shared emulator assets from the main checkout when run from a sparse worktree
  - auto-generates and loads `scripts/dev/_mgba_bootstrap.lua`
  - auto-loads configured Lua scripts into mGBA
  - waits for both `mGBA-http` and the Lua worker socket by default before returning
- Hardened the live Windows automation path after real-stack testing:
  - launches mGBA with the direct invocation path that reliably preserves ROM + savestate startup
  - re-attaches to the real long-lived `mGBA.exe` process instead of trusting the transient launcher PID
  - drives the Scripting window through the prompt + `Run` button instead of waiting for a file-open dialog
  - fixes the ready-check failure caused by a PowerShell `$Host` name collision
  - normalizes the helper success path to return exit code 0
- Added `shinydex dev-restart` CLI overrides in `src/shinydex_agent/cli.py` for:
  - `--rom-path`
  - `--state-path`
  - repeated `--lua-script`
  - `--base-url`
  - `--lua-worker-host`
  - `--lua-worker-port`
  - `--ready-timeout-seconds`
  - `--verify-ready/--no-verify-ready`
- Added CLI tests covering the default PowerShell invocation and override argument pass-through.
- Updated `README.md` and `AGENTS.md` so the documented behavior matches the new automated bootstrap flow.
- Documented that `uv sync --all-extras` is a valid first troubleshooting step for environment/dependency issues and that worktrees should prefer a local synced environment.

**Verification:**
- PowerShell parse check passed for `scripts/dev/restart-mgba-dev.ps1`.
- `..\\..\\.venv\\Scripts\\python.exe -m pytest tests\\test_cli.py --basetemp .\\pytest_tmp_local\\base_full -q`
  - Result: `11 passed`
- Live stack verification passed:
  - `python -m shinydex_agent.cli dev-restart --ready-timeout-seconds 45`
  - `python -m shinydex_agent.cli probe --base-url http://127.0.0.1:5000 --verify-lua-worker --workspace runs --json`
  - Result: FireRed loaded, scripting bootstrap ran, `mGBA-http` responded, and the Lua worker ping returned `ok`
- Note: before a worktree-local `uv sync --all-extras`, the shared `.venv` may import `shinydex_agent` from another checkout.

## 2026-03-06

**Status:** Completed CT-6 in `worktrees/shinydex-init-preset`.

**Just finished:**
- Added `shinydex compare <run_id_a> <run_id_b>` in `src/shinydex_agent/cli.py` with:
  - two positional run IDs
  - `--workspace` option (default `runs`)
  - `--json` output as `{"run_a": ..., "run_b": ..., "delta": ...}`
- Added `render_compare_report(summary_a, summary_b)` in `src/shinydex_agent/core/reporting.py`:
  - side-by-side table for `status`, `attempts_total`, `attempts_succeeded_total`,
    `failed_attempts_total`, `attempt_failure_rate`, `attempt_rate_per_min`,
    `runtime_seconds`, `shiny_found`, `distinct_pid_count`, `duplicate_pid_count`
  - includes per-row delta column.
- Added tests:
  - `tests/test_cli.py::test_compare_renders_two_run_ids`
  - `tests/test_reporting.py::ReportingTests::test_render_compare_report_includes_delta_table`

**Verification:**
- Attempted:
  - `.venv\Scripts\python.exe -m pytest tests\test_reporting.py tests\test_cli.py -q`
  - `.venv\Scripts\python.exe -m pytest tests\test_reporting.py::ReportingTests::test_render_compare_report_includes_delta_table tests\test_cli.py::test_compare_renders_two_run_ids --basetemp .\pytest_tmp_local\base -q`
- Result:
  - CT-6 tests execute, but pytest is not clean in this sandbox due temp/cache permission errors (`WinError 5` on tmp/cache paths).

## 2026-03-06

**Status:** CT-5 completed in `preset-validation-test`.

**Just finished:**
- Added preset validation test in `tests/test_config.py`:
  - loads `REPO_ROOT / "presets/gen3/firered_soft_reset.yaml"`
  - asserts `project.game_id == "pokemon_firered_us"`
  - asserts `method.kind == "soft_reset_starter"`
  - asserts `policy.runtime_limit_hours == 12.0`
- Added `REPO_ROOT = Path(__file__).resolve().parents[1]` in test module for preset path resolution.
- Verification: `..\.venv\Scripts\python.exe -m pytest tests\test_config.py -q` -> `16 passed`.

---

## 2026-03-06

**Status:** Completed CT-4 in `worktrees/orchestrator`.

**Just finished:**
- Added `_SentinelStoppedRunner` to `tests/test_orchestrator.py`.
- Added `test_run_records_stopped_status_on_sentinel_stop` using `_SentinelStoppedRunner`.
- Test asserts both:
  - `summary["status"] == "stopped"`
  - persisted run record status in DB is `"stopped"`.
- Verification:
  - `.venv\Scripts\python.exe -m pytest tests\test_orchestrator.py --ignore-glob=pytest-cache-files-*`
  - Result: `3 passed`.
  - `.venv\Scripts\python.exe -m pytest --ignore-glob=pytest-cache-files-*`
  - Result: `53 passed`.

---

## 2026-03-06

**Status:** Completed CT-1, CT-2, and CT-3 in `worktrees/orchestrator`.

**Just finished:**
- CT-1: Updated `agent.yaml` storage DB path from `runs\runs.db` to `runs/runs.db`.
- CT-2: Exported `StuckDetector` from `src/shinydex_agent/detectors/__init__.py`.
- CT-3: Updated `AGENTS.md` Important commands list to include `shinydex report` and `shinydex stop`.
- Verification:
  - `python -c "from shinydex_agent.detectors import StuckDetector"` exits 0.
  - `pytest` run attempted after each task; currently blocked by environment permission issues (`WinError 5` on temp/cache paths), plus pre-existing unrelated failures in this worktree.

---

## 2026-03-05

**Status:** Milestone 2/3 gap work in `worktrees/claude`.

**Just finished:**
- Added `shinydex report <run_id>` CLI command — re-renders `report.md` from `summary.json`
- Added `shinydex stop` CLI command — writes `runs/STOP` sentinel for graceful stop
- Added sentinel polling to runner (`_should_stop`) with auto-delete on detection
- Added `stop_requested` to runner `result_snapshot()` and orchestrator status logic
- Extracted `StuckDetector` class to `src/shinydex_agent/detectors/stuck.py`
  - Stateful: tracks frame stall, attempt progress stall, emulator disconnect
  - `mark_progress(now=None)` resets the progress clock
  - Runner now delegates health check logic to `StuckDetector`
- Created `presets/gen3/firered_soft_reset.yaml`
- Fixed pre-existing test bug: `test_status_falls_back_to_latest_stored_run` missing 3 `RunRecord` fields
- Suite: `43 passed, 1 subtests passed`

**Active worktrees:**
- `worktrees/claude` (current work; pending merge)

---

## 2026-03-05

**Status:** `high-level-error-handling` merged into `master`; high-level wedge/disconnect handling + Lua worker stability hardening are now in main repo.

**Just finished:**
- Added high-level run-health handling in Python runner:
  - `progress_stall_timeout_seconds`
  - `high_level_recovery_limit`
  - metrics/reporting/storage wiring for:
    - `high_level_recoveries_total`
    - `progress_stalls_total`
    - `emulator_disconnects_total`
- Added high-level diagnostic artifacts on failure/recovery:
  - `runs/<run_id>/memory/high_level_failure_*.json`
  - optional `runs/<run_id>/frames/high_level_failure_*.png`
- Hardened Lua worker socket lifecycle in:
  - `scripts/mgba/soft_reset_starter_worker.lua`
  - protected error raising from global pollution (`raiseError`)
  - improved stale client/server recovery behavior
  - listener stability adjustments across repeated probe/run cycles
- Verified targeted automated suite:
  - `27 passed` (`test_soft_reset_starter_runner`, `test_orchestrator`, `test_reporting`, `test_storage`, `test_config`, `test_cli`)
- Verified functional scenario:
  - forced mGBA-http disconnect during run produced expected terminal high-level recovery failure and diagnostic artifacts.

**Known issues:**
- 

---

## 2026-03-05

**Status:** `project-menu-timing` work merged into `main`; FireRed intro/menu sequence now uses Lua state-driven checkpoints + `tap_until` progression instead of timing-only mashing.

**Just finished:**
- Implemented state-driven FireRed soft-reset menu checkpoints in Lua worker:
  - `firered_intro_input_ready`
  - `firered_soft_reset_copyright_ready` (backward-compatible alias)
  - `firered_title_input_ready`
  - `firered_main_menu_input_ready`
  - existing `firered_overworld_ready` retained
- Integrated prior socket/recovery fixes so Lua worker/client behavior is stable across repeated attempts.
- Updated docs and handoff guidance to standardize future repeatable-sequence architecture across games as:
  - state checkpoint (`wait_until`) gates
  - `tap_until` between checkpoints
  - fixed waits only as bounded fallback
- Resolved merge conflicts in:
  - `scripts/mgba/soft_reset_starter_worker.lua`
  - `src/shinydex_agent/config/defaults.py`

**Known issues:**
- In current `.venv`, `pytest` was not installed at final verification time; import sanity checks passed.

---

## 2026-03-05

**Status:** `shinydex status` implemented in `worktrees/shinydex-status`; pending merge into main repo.

**Just finished:**
- Added `shinydex status` command with:
  - active-run status from `runs/<run_id>/timeline.json`
  - fallback to latest stored run from `runs/runs.db`
  - `--json` output
  - `--watch` + `--interval-seconds` with Ctrl+C exit code 130
- Added status logic module: `src/shinydex_agent/core/status.py`
- Added CLI tests for status and watch behavior in `tests/test_cli.py`

**In progress:**
- Integrating/cherry-picking `worktrees/shinydex-status` changes into main branch.

**Next:**
- Run/confirm full test suite in main repo environment after merge.
- Update README/CLI docs if needed to mention `shinydex status --watch`.

**Known issues:**
- 

**Active worktrees:**
- `worktrees/shinydex-status` (status command work; ready to merge)

---

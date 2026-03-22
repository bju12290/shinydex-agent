# ShinyDex Agent - Design Document

## Resources
  - https://excalidraw.com/

## 1. Purpose
Build a reusable, service-grade *autonomous emulator agent* for Pokémon shiny hunting. The system should provide developer value without requiring “AI magic”: it runs repeatable hunting loops (boot -> load state -> navigate/execute method -> detect outcome -> store -> report), and later can add an agent loop (plan -> act -> verify -> recover -> continue) to pursue an overarching goal: complete a “shinydex” for the chosen game, limited to what is obtainable in that ROM/version.

Implementation direction:

- Initial product focus is **one emulator + one game generation** (fire red ) to keep interfaces stable.
- The orchestration model should remain generic enough to support additional ROMs, emulators, and hunting methods later.
- Game-specific behavior should live in adapters, presets, templates, and “method scripts” rather than a game-specific core.

This design doc intentionally mirrors the structure of the CUDA agent design document to keep your project portfolio cohesive.

## 2. Non-goals (for early versions)

- Not a full shinydex planner across multiple games in early milestones.
- Not online services, cloud inference, or remote distributed hunting (early).
- Not any form of cheating beyond normal emulator capabilities (e.g., do not alter RNG or patch shiny odds).
- Not a ROM acquisition tool; the user supplies legally obtained ROMs and saves.

## 3. Core design principles

1. **Automation first, intelligence second:** useful even with zero LLM.
2. **Receipt-driven:** every claim backed by logs, metrics, and artifacts (frames, memory snapshots, run outputs).
3. **Determinism where possible:** Rely on repeatable scripts and explicit timing controls.
4. **Safe by default:** avoid irreversible actions unless configured (saving, releasing, overwriting save files).
5. **Modular adapters:** emulator and game integration via thin interfaces.
6. **Config-first:** targets/methods defined via config files, not hardcoded loops.
7. **Capability gating:** LLM/planning is optional and only used at the correct layer (macro decisions, not frame-level control).
8. **Lua owns attempt timing:** for Lua-backed methods, Lua is the single source of truth for per-attempt execution order and frame timing; Python handles orchestration, artifacts, and reporting.
9. **State-gated repeatable sequences:** for repeatable intro/menu/navigation flows across supported games, gate each phase with runtime state checkpoints and progress between checkpoints with `tap_until` in Lua.

## 4. Primary user value

- One command to run a reproducible shiny-hunting loop unattended for hours.
- Accurate success detection (shiny or not) with minimal false positives.
- Clean reports and metrics (attempt rate, encounters/hour, shinies found, runtime, error rate).
- Artifacts for debugging (screenshots, short clips, memory snapshots, state transitions).
- Later: an agent layer that selects which obtainable shinies to hunt next and how.

## 5. System overview

The system is an emulator automation runner with plug-in adapters and a persistent run store.

### 5.1 Entry points

- CLI (first-class): start hunts, stop hunts, view run status, export reports.
- HTTP API (optional later): submit hunts remotely, retrieve status and artifacts.

### 5.2 Core components

1. **Orchestrator:** executes pipeline stages and enforces safety rules/gating.
2. **EmulatorAdapter:** launch/attach, input injection, frame capture, speed control, savestate I/O, optional memory reads.
3. **GameAdapter:** game-specific primitives (menu navigation helpers, map identification, encounter parsing, party/box helpers).
4. **MethodRunner:** implements a hunting method loop (soft reset, random encounter, breeding, etc.).
5. **Detectors:** outcome detection (shiny detector, “stuck” detector, battle/menu state detector).
6. **Storage:** artifacts on disk plus metadata in SQLite.
7. **Reporting:** Markdown/JSON summaries; later HTML dashboards.
8. **Planner (later):** optional LLM-driven or rule-based planner to pick next hunts and manage shinydex progress.

## 6. Operational flow (baseline)

### MVP-1: Single-method Shiny Hunter (no LLM)
A tight, deterministic loop for one method in one game.

1. Load config
2. Prepare workspace (run directory)
3. Launch emulator (or attach to existing instance)
4. Load starting savestate (or boot + navigate to a known point)
5. Execute hunting loop for N attempts or until shiny found
6. Detect outcome (shiny vs not)
7. Store artifacts and metadata
8. Generate report

### MVP-2: State awareness (memory reads or robust vision)
Adds:

- Battle/menu state detection (avoid desync)
- Optional emulator memory reads for reliable “truth” signals
- Recovery routines (unstick from menus/dialogs, handle fainting, handle “no balls”)

### MVP-3: Multi-method hunting + navigation primitives
Adds:

- Multiple method runners (soft reset, random encounter, hatch eggs, etc.)
- Minimal navigation primitives (go to location X from a known hub; buy items; heal)
- Shinydex tracking (captured shinies + targets)

### MVP-4: Planner loop (optional LLM)
Adds:

- Objective: “complete obtainable shinydex”
- Strategy selection: pick next target + method based on estimated time, constraints, and progress
- Permissioned tool use for irreversible actions (saving, releasing, overwriting)

## 7. Configuration-first design

### 7.1 Config philosophy

- The core is generic orchestration: start -> act -> detect -> store -> report.
- Emulator specifics belong to the EmulatorAdapter.
- Game specifics belong to the GameAdapter and MethodRunner presets.
- The config should define “what to do” (method, target, stop conditions) and “how safe to be” (policies).
- For Lua-backed methods, input config is interpreted in Lua frame semantics. Python should pass config through rather than maintain a separate attempt executor with different timing behavior.

### 7.2 Proposed config structure (YAML)

`agent.yaml` (conceptual):

- `project`: ROM/game identity and region/version metadata
- `emulator`: which emulator adapter + launch args
- `method`: hunting method definition + loop parameters
- `detectors`: how to detect shiny/outcomes
- `storage`: where to store runs/artifacts
- `policy`: safety boundaries and stop conditions

Example (high-level sketch):

```yaml
version: 1

project:
  game_id: "pokemon_firered_us"
  display_name: "Pokémon FireRed (US)"
  generation: 3

emulator:
  adapter: "bizhawk"         # conceptual
  rom_path: "./roms/firered.gba"
  speed:
    fast_forward: true
    max_multiplier: 8
  video:
    capture_fps: 10
  savestates:
    start_state: "./states/starter_before_choice.State"
    allow_overwrite: false

method:
  kind: "soft_reset_starter"
  target:
    species: "Charmander"
  loop:
    attempts_max: 1000000
    stop_on_shiny: true
    warmup_seconds: 2
  inputs:
    mash_patterns:
      - name: "advance_dialogue"
        sequence: ["A", "A", "A", "A"]
        interval_ms: 80

detectors:
  shiny:
    kind: "memory"            # "memory" or "vision"
    memory:
      strategy: "gen3_pid_tid_sid_xor"
  state:
    kind: "hybrid"
    vision:
      battle_indicator: "templates/battle_ui.png"

storage:
  root: "./runs"
  db: "./runs/runs.db"
  artifacts:
    keep_last_frames: 120
    capture_on:
      - "shiny_found"
      - "error"
      - "stuck"

policy:
  stop_conditions:
    - kind: "time_limit"
      hours: 12
    - kind: "attempt_limit"
      attempts: 250000
  safety:
    never_release_shinies: true
    require_confirmation_for_save_overwrite: true
    allow_autosave: false
```

Notes:

- The config should support both *savestate-first* hunting (recommended for MVP-1) and *boot-from-save* hunting later.
- Detection can start vision-only, but memory-based detection is strongly preferred for reliability where available.
- For repeatable menu/intro/navigation sequences, the default progression architecture is state checkpoint + `tap_until` loops in Lua, not fixed frame waits.

## 8. Data model (what gets stored)

### 8.1 Run record (SQLite)

- `run_id` (uuid)
- `game_id`, `method_kind`, `target_species`
- `status` (queued/running/succeeded/failed/stopped)
- `started_at`, `finished_at`
- emulator metadata (adapter, version, speed settings)
- ROM hash/identity metadata (to prevent mixing incompatible offsets)
- `notes` (free text)

### 8.2 Metrics

For each run:

- `attempts_total` (int)
- `shinies_found` (int)
- `attempt_rate_per_min` (float)
- `runtime_seconds` (int)
- `mean_attempt_ms` (float)
- detection stats: `false_positive_count` / `verification_failures` (if applicable)
- stability stats: stuck recoveries, resets, crashes

### 8.3 Artifacts (filesystem plus index)

Folder layout (example):

```text
runs/
  <run_id>/
    config_snapshot.yaml
    env.json
    emulator.log
    timeline.json                 # state transitions
    frames/
      last_0001.png
      ...
    clips/
      shiny_found.mp4             # optional
    memory/
      snapshot_before.bin         # optional
      snapshot_shiny.bin          # optional
    summary.json
    report.md
```

## 9. Adapter interfaces (conceptual)

Each adapter should return structured results:

- exit code
- stdout/stderr
- wall time
- produced files
- “health” signals (crash, desync, hang detected)

### 9.1 EmulatorAdapter

- `launch()` / `attach()`
- `send_input(buttons, duration_ms)`
- `capture_frame()` / `capture_frames(n, fps)`
- `set_speed(multiplier)` / `toggle_fast_forward(on)`
- `save_state(path)` / `load_state(path)`
- `read_memory(address, length)` (optional)
- `stop()`

### 9.2 GameAdapter

Game-specific helpers that are higher-level than raw input:

- `get_ui_state()` (battle/menu/overworld/transition)
- `get_encounter_info()` (species, level, PID if available)
- `is_shiny()` (if memory-based)
- `navigate_to(marker)` (later, minimal)
- `ensure_resources()` (balls, party health, etc., later)

### 9.3 MethodRunner

- `step()` (one attempt)
- `run_many()` (warmups + N attempts)
- `verify_progress()` (avoid infinite loops)
- `recover()` (escape menus/dialog loops)

For Lua-backed repeatable sequences across games, MethodRunner scripts should implement phase progression as checkpoint -> `tap_until` -> checkpoint loops, with fixed waits used only as bounded fallback padding when no stable state signal exists.

## 10. Reporting

Reports must be readable and comparable.

Minimum report sections:

- What ran (game/method/target/emulator settings/ROM identity)
- Success summary (shiny found? attempts? runtime?)
- Performance summary (attempt rate, stability)
- Failure/recovery notes (stuck recoveries, crashes)
- Artifact list (paths)
- If comparing: delta vs baseline run (optional later)

Outputs:

- `report.md` (human)
- `summary.json` (machine)

## 11. CLI (minimum commands)

- `shinydex init` -> scaffold `agent.yaml` and preset method templates
- `shinydex run` -> execute one hunt run
- `shinydex status` -> show live counters (attempts, runtime, last state)
- `shinydex list` -> show past runs
- `shinydex report <run_id>` -> re-render report
- `shinydex compare <run_id_a> <run_id_b>` -> delta summary (later)
- `shinydex stop` -> request graceful stop (save artifacts, close emulator)

## 12. Failure handling

- Emulator launch failure: mark run failed, store logs, stop.
- Desync / stuck states: attempt recovery N times; if still stuck, fail with artifacts.
- Lua attempt failures: recover up to the configured consecutive-failure limit, then fail the run with artifacts.
- Detector uncertainty: capture additional frames/snapshots and mark attempt as “unverified” rather than claiming success.
- Never silently succeed: always emit status and reason.

## 13. Security, safety, and ethical boundaries

- The system runs local commands and attaches to local emulators: treat configs as trusted in local dev.
- Never download ROMs; require user-supplied legally obtained ROM + saves.
- Avoid irreversible actions by default (saving, overwriting saves, releasing Pokémon).
- Provide an explicit “dangerous operations” toggle for anything that changes the save file.
- If an LLM planner is enabled later: limit it to tool calls with strict validation and an allowlist of actions.

## 14. Implementation roadmap

### Milestone 1 - Baseline hunter (MVP-1) ✓ COMPLETE

- Emulator adapter (launch/attach, input, savestate load, frame capture)
- One method runner: `soft_reset_starter` **or** one simple `random_encounter_loop`
- Shiny detection (vision-based acceptable; memory-based preferred if feasible)
- Artifact storage
- Markdown + JSON report

### Milestone 2 - Run history and stability ✓ COMPLETE

- SQLite run index
- Robust stuck detection + recovery
- Live status output (attempt counters, last known state)

### Milestone 3 - Multi-method support ✓ COMPLETE

- `soft_reset_starter` and `random_encounter` method runners
- Flee-and-continue loop (no loadstate-per-attempt) with checkpoint-driven battle timing
- Shiny catch sequence with bag navigation and Gen 3 ball inventory reads
- Party maintenance helpers (catch, flee, recovery)

### Milestone 4 - Shinydex tracking + planner ✓ COMPLETE

- `data/obtainable/pokemon_firered_us.yaml` — obtainable set with priorities, presets, overrides
- `shinydex init-dex` — seeds shinydex table; idempotent, preserves caught status
- `shinydex dex-status` — caught/total/remaining counts + next target
- `shinydex plan` — group-aware, priority-ordered target selection; `--run` executes hunt immediately
- Orchestrator automatically calls `mark_caught` after a shiny is secured
- Exclusive group support (`group_id` / `group_default`) for starters, fossils, dojo choices
- Per-species `config_override` JSON merged at plan time via `merge_config_override()`

### Milestone 5 - Game progression agent (AI layer)

Broken into three sequential sub-milestones. M5-B depends on M5-A; M5-C depends on both.

#### M5-A: Game State Reader (The Brain)

All memory reads needed to describe current game state in a structured, LLM-ready format:

- Party state — species, HP, PP, status, level per slot
- Inventory — all pockets and quantities
- Battle state — active Pokemon (both sides), available moves, turn context
- World state — current map/location, player position
- Story flags — badges earned, key items obtained, script flags (what areas/targets are accessible)

Output: a structured Python dataclass / serializable dict. No LLM dependency — pure memory reads.

Transport: reads are Lua-side. A `READ_STATE` command is added to the Lua worker and returns
a JSON blob over the existing TCP socket. Memory address knowledge stays co-located with other
game logic. Python parses the response into dataclasses. Do not add parallel memory reads via
mGBA-http.

#### M5-B: Control Primitives (Arms & Legs)

All Lua-side actions the agent can invoke, plus composite maintenance sequences built from them:

- Battle menu: select move, switch Pokemon, use item in battle
- Overworld: walk to coordinates, enter/exit buildings, handle map transitions
- Menu/bag: open bag, select specific item, use item from overworld
- NPC interaction: talk, respond to prompts, handle scripted events
- Maintenance sequences (rule-based, no LLM): navigate to Pokecenter + heal; navigate to shop + buy items

#### M5-C: Agent Decision Loop

Wires Brain → LLM → Arms. Built last — the tool surface must be stable before LLM wiring is added:

- Define the LLM tool surface: callable actions and their schemas
- Plan → act → verify → recover loop
- LLM receives serialized game state (M5-A), returns an action, dispatched to M5-B
- Permissioned irreversible actions (save, release, overwrite)

### Milestone 6 - Multi-game / multi-emulator portability

- Additional emulator adapters
- Additional game adapters (other generations)
- Preset packs for common setups

---

## Working definition

A “run” is an immutable hunting experiment: same config snapshot, emulator settings, ROM identity metadata, artifacts, metrics, and report. The system’s credibility comes from repeatability and receipts.

That definition should hold regardless of emulator, game generation, or hunting method.

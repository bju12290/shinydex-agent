# ShinyDex Agent — Suggested Stack (Web-researched)

This file is a **pragmatic “best stack” recommendation** for building an emulator-driven shiny hunting agent that can later grow into a shinydex-completing planner.

## TL;DR recommendation (for MVP-1)

**Python orchestration + mGBA (GBA) + Lua scripting + mGBA-http bridge**

Why this combo wins for MVP-1:
- mGBA has a **built-in Lua scripting API** and supports **savestate load** and **bus memory reads** directly from scripts.
- mGBA-http exposes (most of) that scripting API over **HTTP**, so your Python code can drive the emulator without weird window automation.
- You can keep the fast/tight loop either in Lua or in Python with a simple REST client.

> Note: mGBA-http explicitly calls out that it is not for frame-perfect manipulation due to network latency; that’s fine for shiny hunting loops, and if you ever *do* need TAS-level precision, you can switch to BizHawk.


## Emulator choice (by generation)

### Gen 3 (GBA) — **mGBA (recommended)**
**Why:** cross-platform, actively maintained, built-in scripting, easy input + memory access, solid savestate support via scripting.

What you get from mGBA scripting:
- key input APIs
- `loadStateFile`, `loadStateSlot` (savestate control)
- `read16`, `read32` (memory/bus reads)  
(see official docs)

**Recommended add-on:** **mGBA-http** (optional but very useful)
- Runs a local HTTP server that maps closely to the mGBA scripting API
- Lets you control mGBA from *any* language via REST
- Comes with `mGBASocketServer.lua` you load inside mGBA

This is the cleanest bridge if you want an LLM or any external process to “press buttons” safely.

### Gen 1 / Gen 2 (GB/GBC) — **PyBoy (recommended for these gens)**
If you want Pokémon Red/Blue/Yellow or Gold/Silver/Crystal specifically, PyBoy is absurdly convenient:
- pure Python emulator with a bot-friendly API
- control inputs, adjust emulation speed, access memory view
- easy to package, test, and run headless-ish compared to GUI-only emulators

### DS (Gen 4/5) — **DeSmuME (possible, but not MVP-friendly)**
DeSmuME can be scripted via Lua, but documentation and “automation ergonomics” are spottier compared to GBA stacks. If DS matters later, treat it as a separate milestone.

### Multi-system + TAS-precision — **BizHawk (strong alternative)**
BizHawk has a very mature Lua environment:
- programmatic controller input (`joypad.set`)
- memory read/write utilities
- savestates and tooling
- widely used in TAS tooling and “TASBot” style projects

BizHawk is a great pick if you want maximal precision and debugging tools, but for a Python-first automation project, mGBA + HTTP bridge is often less friction.


## Recommended MVP-1 target stack

### Platform
- Start on **Windows** (lowest pain for most emulator UIs), but the mGBA + mGBA-http approach is designed to be cross-platform.

### Emulator
- **mGBA 0.10.2+** (Lua scripting supported)
- Optional: **mGBA-http** (self-contained build is available)

### Control interface
Pick one:
1) **Python -> HTTP -> mGBA-http -> Lua -> mGBA** (recommended)
2) **Lua-only loop inside mGBA**, Python only for run orchestration (works, but less flexible for “agent” stuff)

### “Truth” signals
- Preferred: **memory-based shiny detection** (Lua reads relevant values; Python receives verified result)
- Fallback: **vision-based checks** (template match UI states, detect sparkles, etc.)


## Python packages (practical list)

### CLI + UX
- `typer` — clean CLI commands
- `rich` — progress, live status, pretty logs

### Config + validation
- `pydantic` + `pydantic-settings`
- `pyyaml` (if you use YAML configs)

### HTTP + retries (for mGBA-http)
- `httpx` (or `requests`)
- `tenacity` (retry/backoff around emulator hiccups)

### Artifacts (images / clips)
- `Pillow`
- `opencv-python` + `numpy` (template matching / state detection)
- `imageio` + `imageio-ffmpeg` (write clips)  
  - plus system `ffmpeg` installed if needed

### Storage
Pick one:
- simple: built-in `sqlite3` + your own schema
- heavier: `sqlalchemy` + `sqlite`

### Process management
- `psutil` (optional but useful for managing emulator processes and health checks)

### Local LLM (optional, later)
Only needed when you add “planner” behavior.
- “run a local model server”: **Ollama** (use its local HTTP API)
- “embed LLM directly in Python”: `llama-cpp-python` (more setup, more control)


## What to keep in Lua vs Python

### Keep in Lua (fast, close to emulator)
- per-frame key presses
- savestate load / slot management
- memory reads for shiny verification
- simple “are we in battle/menu?” checks based on memory/flags
- repeatable intro/menu/navigation progression using state checkpoints plus `tap_until` between checkpoints

### Keep in Python (agent brain + receipts)
- run orchestration (attempt counters, stop conditions, restarts)
- artifacts and reports (`summary.json`, `report.md`)
- long-horizon planning (MVP-2/3/4)
- integration with local LLM (optional)

For supported games, do not mirror repeatable sequence timing in Python. Keep sequence progression Lua-owned and state-driven with `tap_until`.


## Minimal “MVP-1 stack checklist”

1) mGBA installed, can load your ROM.
2) Lua script running inside mGBA that can:
   - load state
   - press inputs
   - read memory values you need for shiny verification
3) Python runner that can:
   - start a run directory
   - call control endpoints (HTTP) or trigger Lua routines
   - log attempts + runtime + “shiny found” event
   - write `summary.json` + `report.md`


## Sources (starting points)

- mGBA Scripting API (stable): https://mgba.io/docs/scripting.html  
- mGBA Scripting API (dev): https://mgba.io/docs/dev/scripting.html  
- mGBA-http (REST bridge for scripting): https://github.com/nikouu/mGBA-http  
- “Use Any Language to Control mGBA” guide: https://www.nikouusitalo.com/blog/use-any-language-to-control-mgba/  
- PyBoy (GitHub): https://github.com/Baekalfen/PyBoy  
- PyBoy API docs: https://docs.pyboy.dk/  
- BizHawk Lua functions: https://tasvideos.org/Bizhawk/LuaFunctions  
- Example BizHawk Lua input/memory discussion: https://www.twilio.com/en-us/blog/developers/tutorials/building-blocks/how-to-write-lua-scripts-for-video-games-with-the-bizhawk-emulator

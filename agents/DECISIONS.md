# Decisions

- Lua owns attempt execution (timing, inputs, per-attempt result); Python owns orchestration, artifacts, reporting, and storage.
- Config-first: every new behavior is threaded through config → runner → orchestrator → reporting → storage. No hardcoded policy values outside config models.
- No Python attempt executor: all emulator input sequences live in Lua workers, never in Python.
- mGBASocketServer.lua is a required first script in every stack; it provides the HTTP bridge Python uses for screenshots and memory reads.
- Discriminated union on `method.kind` in AgentConfig: adding a new hunting method means a new Pydantic model variant, not a flag.
- Flee-and-continue instead of loadstate-per-attempt for random encounter: preserves RNG advancement and avoids mGBA loadstate overhead.
- Checkpoint-driven flee stages (gBattleMainFunc pointer at 0x03004F84) instead of fixed frame waits: more reliable across frame-rate variation.
- Fixed buffer frames after each checkpoint fire before sending input (30f text, 45f menu, 30f result): checkpoint fires before the screen is actually interactive.
- ROM filename must have no spaces (pokemon_firered_us.gba): PowerShell -File mode cannot reliably quote spaced paths passed from Python subprocess.
- Multiple Lua script paths joined with commas in CLI, split in PS1: PS1 -File mode only binds the first space-separated token to a [string[]]; commas are a safe delimiter.
- StuckDetector extracted to detectors/stuck.py: keeps runner logic clean and makes the state machine independently testable.
- Sentinel file (runs/STOP) for graceful stop: avoids signals, works cross-platform, runner polls and deletes it.
- Relative paths in config (state_path, etc.) resolved against the config file directory, not CWD: presets are portable regardless of where the CLI is invoked from.
- Text-speed FAST assumed throughout all flee timing: buffer values are tuned for FAST; SLOW text would require larger buffers.
- walk_until tap_interval_frames default is 17 (not 20): 20 has LCM(16,20)=80 with walk speed 16f/tile, causing a dropped input every 5 steps. 17 is coprime with 16, pushing the collision to every 17 steps. Any future default must be coprime with 16 (i.e. odd and not a multiple of 8).
- In-Lua position monitoring and home-zone correction for random encounter drift: after each flee, the Lua worker reads player tile coords from FireRed RAM and executes a correction walk back to the configured home zone if outside it. No loadstates, no LLM involvement, no token cost. The LLM's role at hunt-start is to choose a home zone with enough spatial margin to tolerate drift between correction cycles.

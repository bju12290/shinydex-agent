-- firered_utils.lua
-- Shared helpers for FireRed (and compatible Gen 3) mGBA Lua workers.
--
-- Load from a sibling worker with:
--   local _src = debug.getinfo(1, "S").source:gsub("^@", "")
--   local _dir = _src:match("^(.*[/\\])") or ""
--   local FireredUtils = dofile(_dir .. "firered_utils.lua")
--
-- Provides:
--   FireredUtils.appendAction(target, kind, button, buttons, durationFrames, repeatCount)
--   FireredUtils.appendTapUntilAction(target, checkpoint, button, durationFrames, tapIntervalFrames)
--   FireredUtils.appendWaitUntilAction(target, checkpoint, durationFrames)
--   FireredUtils.appendFireRedMenuSequence(target [, _unused [, jitterFrames]])
--     Appends the full reset-navigation sequence to `target`:
--       wait until firered_title_input_ready      (3600f timeout, no inputs)
--       [jitter wait]     tap A once              (seeds gRngValue from TM0)
--       [jitter wait]     tap A until firered_main_menu_input_ready (1200f / 8f interval)
--       [jitter wait]     tap A until firered_overworld_ready    (2400f / 8f interval)
--       [jitter wait]     tap B for 2 frames (dismiss any overworld dialog)
--     jitterFrames: if > 0, inserts math.random(0, jitterFrames) idle frames before
--       the title A-press (affecting TM0 and thus gRngValue seed) and before each
--       subsequent tap group. Seed math.random before calling (see initializeWorker).
--     Call this after emu:reset() to drive the game from the copyright screen back to
--     the overworld without duplicating the state-machine in each worker.

local M = {}

--- Append a generic action to an action list.
function M.appendAction(target, kind, button, buttons, durationFrames, repeatCount)
	table.insert(target, {
		kind = kind,
		button = button,
		buttons = buttons,
		checkpoint = nil,
		durationFrames = durationFrames,
		repeatCount = repeatCount,
	})
end

--- Append a wait_until action: hold no buttons and wait until `checkpoint` fires,
--- aborting after `durationFrames` if the checkpoint is never satisfied.
function M.appendWaitUntilAction(target, checkpoint, durationFrames)
	table.insert(target, {
		kind = "wait_until",
		button = "",
		buttons = {},
		checkpoint = checkpoint,
		tapIntervalFrames = 0,
		durationFrames = durationFrames,
		repeatCount = 1,
	})
end

--- Append a tap_until action: tap `button` every `tapIntervalFrames` until `checkpoint` fires,
--- aborting after `durationFrames` if the checkpoint is never satisfied.
function M.appendTapUntilAction(target, checkpoint, button, durationFrames, tapIntervalFrames)
	table.insert(target, {
		kind = "tap_until",
		button = button,
		buttons = {},
		checkpoint = checkpoint,
		tapIntervalFrames = tapIntervalFrames,
		durationFrames = durationFrames,
		repeatCount = 1,
	})
end

--- Append the full FireRed title → main menu → overworld navigation action sequence.
--- Drive each transition by checkpoint, tolerating swallowed inputs during startup.
--- Designed to follow emu:reset() (copyright screen is the first thing after reset).
---
--- _unused (optional): formerly hourHandFrames for the deterministic 2D PID sweep.
--- Retained in the signature so callers passing a value do not shift jitterFrames.
--- Has no effect; the pre-title jitter below replaces it.
---
--- NOTE: jitter must fire AFTER title_ready, not before. A pre-title wait fires
--- during the BIOS boot phase before FireRed initializes TM0, so it has no effect
--- on the seed. The jitter placed here (after title_ready, before A) shifts TM0
--- randomly at the exact moment FireRed reads it to seed gRngValue.
---
--- jitterFrames (optional): if > 0, inserts math.random(0, jitterFrames) idle frames
--- before the title A-press (randomizing TM0/seed) and before each subsequent tap
--- group. Seed math.random before calling (see initializeWorker).
function M.appendFireRedMenuSequence(target, _unused, jitterFrames)
	jitterFrames = jitterFrames or 0
	local function jitter()
		if jitterFrames > 0 then
			M.appendAction(target, "wait", "", {}, math.random(0, jitterFrames), 1)
		end
	end
	-- Wait for title screen without pressing anything. The checkpoint fires once the
	-- game is ready for input; TM0 is running but gRngValue is not yet seeded.
	M.appendWaitUntilAction(target, "firered_title_input_ready", 3600)
	-- Pre-title jitter: random wait after title_ready and before A-press. TM0 has been
	-- running since game init and advances here. A random wait randomizes TM0 at the
	-- exact frame FireRed seeds gRngValue, giving different seeds each reset.
	jitter()
	-- Single A-press that seeds gRngValue from TM0 and advances to the main menu.
	M.appendAction(target, "tap", "A", {}, 2, 1)
	jitter()
	M.appendTapUntilAction(target, "firered_main_menu_input_ready", "A", 1200, 8)
	jitter()
	M.appendTapUntilAction(target, "firered_overworld_ready", "A", 2400, 8)
	jitter()
	M.appendAction(target, "tap", "B", {}, 2, 1)
end

return M

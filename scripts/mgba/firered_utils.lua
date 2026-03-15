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
--       tap A until firered_title_input_ready     (3600f timeout, 8f interval)
--       [jitter wait]     tap A once              (seeds gRngValue from TM0)
--       [jitter wait]     tap A until firered_main_menu_input_ready (1200f / 8f interval)
--       [jitter wait]     tap A until firered_overworld_ready    (2400f / 8f interval)
--       [jitter wait]     tap B for 2 frames (dismiss any overworld dialog)
--     jitterFrames: if > 0, inserts math.random(0, jitterFrames) idle frames before
--       the title A-press (randomizing TM0/seed) and before each subsequent tap
--       group. Seed math.random before calling (see initializeWorker).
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
--- _unused (optional): formerly hourHandFrames. Retained to avoid shifting jitterFrames
--- in existing callers that pass a value. Has no effect.
---
--- jitterFrames (optional): if > 0, inserts math.random(0, jitterFrames) idle frames
--- once before each checkpoint-driven stage. Applied exactly once per stage, not per
--- button press. Seed math.random before calling (see initializeWorker).
function M.appendFireRedMenuSequence(target, _unused, jitterFrames)
	jitterFrames = jitterFrames or 0
	local function jitter()
		if jitterFrames > 0 then
			M.appendAction(target, "wait", "", {}, math.random(0, jitterFrames), 1)
		end
	end
	-- Tap A through logos/copyright until the title screen is ready for the seed press.
	-- tap_until (not wait_until) is required: the title task data0 needs A input to
	-- advance to state 3; a silent wait stalls indefinitely.
	M.appendTapUntilAction(target, "firered_title_input_ready", "A", 3600, 8)
	-- Jitter randomizes TM0 between title-ready and the actual seed A-press.
	jitter()
	-- Single A-press that seeds gRngValue from TM0 and advances toward the main menu.
	M.appendAction(target, "tap", "A", {}, 2, 1)
	jitter()
	M.appendTapUntilAction(target, "firered_main_menu_input_ready", "A", 1200, 8)
	jitter()
	M.appendTapUntilAction(target, "firered_overworld_ready", "A", 2400, 8)
	jitter()
	M.appendAction(target, "tap", "B", {}, 2, 1)
end

return M

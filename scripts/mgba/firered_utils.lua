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
--   FireredUtils.appendFireRedMenuSequence(target [, jitterFrames])
--     Appends the full reset-navigation sequence to `target`:
--       [jitter wait]  tap A until firered_title_input_ready  (3600f / 8f interval)
--       [jitter wait]  tap A until firered_main_menu_input_ready (1200f / 8f interval)
--       [jitter wait]  tap A until firered_overworld_ready    (2400f / 8f interval)
--       [jitter wait]  tap B for 2 frames (dismiss any overworld dialog)
--     jitterFrames: if > 0, inserts math.random(0, jitterFrames) idle frames before
--     each tap group. Seed math.random before calling (see initializeWorker).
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
--- jitterFrames (optional): if > 0, a random wait in [0, jitterFrames] is inserted
--- before each tap group and after the final B press. Caller must seed math.random
--- before invoking this function (e.g. math.randomseed in initializeWorker) so that
--- per-stage values are independent across attempts and across stages within one attempt.
--- Without this, every stage in a given attempt uses the same wait, which collapses all
--- attempts into ~tap_interval unique seed-setting frames and produces duplicate PIDs.
function M.appendFireRedMenuSequence(target, jitterFrames)
	jitterFrames = jitterFrames or 0
	local function jitter()
		if jitterFrames > 0 then
			M.appendAction(target, "wait", "", {}, math.random(0, jitterFrames), 1)
		end
	end
	jitter()
	M.appendTapUntilAction(target, "firered_title_input_ready", "A", 3600, 8)
	jitter()
	M.appendTapUntilAction(target, "firered_main_menu_input_ready", "A", 1200, 8)
	jitter()
	M.appendTapUntilAction(target, "firered_overworld_ready", "A", 2400, 8)
	jitter()
	M.appendAction(target, "tap", "B", {}, 2, 1)
end

return M

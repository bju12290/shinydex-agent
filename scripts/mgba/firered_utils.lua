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
--   FireredUtils.appendFireRedMenuSequence(target [, hourHandFrames [, jitterFrames]])
--     Appends the full reset-navigation sequence to `target`:
--       [hour-hand wait]  tap A until firered_title_input_ready  (3600f / 8f interval)
--       [jitter wait]     tap A until firered_main_menu_input_ready (1200f / 8f interval)
--       [jitter wait]     tap A until firered_overworld_ready    (2400f / 8f interval)
--       [jitter wait]     tap B for 2 frames (dismiss any overworld dialog)
--     hourHandFrames: exact deterministic idle wait inserted before the title-screen
--       A-press. This is the "hour hand" of the 2D PID sweep — it shifts the TM0 timer
--       value read at title-screen A-press, changing the initial RNG seed. Caller sets
--       this to (attempt - 1) % 1024 for a 1024-position deterministic sweep.
--     jitterFrames: if > 0, inserts math.random(0, jitterFrames) idle frames before
--       each post-title tap group. Seed math.random before calling (see initializeWorker).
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
--- hourHandFrames (optional): exact deterministic idle wait before the title-screen
--- A-press. Controls which TM0 value is sampled when FireRed seeds its RNG, giving
--- 1024 distinct initial seeds across a 0–1023 frame sweep (hardware timer stride
--- is 18752 ticks/frame; GCD(18752, 65536) = 64 → 1024 reachable seeds).
---
--- jitterFrames (optional): if > 0, a random wait in [0, jitterFrames] is inserted
--- before each post-title tap group. Seed math.random before calling.
function M.appendFireRedMenuSequence(target, hourHandFrames, jitterFrames)
	hourHandFrames = hourHandFrames or 0
	jitterFrames = jitterFrames or 0
	local function jitter()
		if jitterFrames > 0 then
			M.appendAction(target, "wait", "", {}, math.random(0, jitterFrames), 1)
		end
	end
	-- Hour hand: deterministic wait before title A-press to shift TM0 → initial seed.
	if hourHandFrames > 0 then
		M.appendAction(target, "wait", "", {}, hourHandFrames, 1)
	end
	M.appendTapUntilAction(target, "firered_title_input_ready", "A", 3600, 8)
	jitter()
	M.appendTapUntilAction(target, "firered_main_menu_input_ready", "A", 1200, 8)
	jitter()
	M.appendTapUntilAction(target, "firered_overworld_ready", "A", 2400, 8)
	jitter()
	M.appendAction(target, "tap", "B", {}, 2, 1)
end

return M

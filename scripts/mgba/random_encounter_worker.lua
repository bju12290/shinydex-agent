-- random_encounter_worker.lua
-- ShinyDex random encounter Lua worker. Listens on port 8766.
-- Protocol: same ATTEMPT/RESULT tab-separated format as soft_reset_starter_worker.lua.
--
-- Flow per attempt:
--   1. Load savestate (if state_path configured).
--   2. Execute route_actions (walk steps, grass tiles).
--      - Use `walk_until` with buttons=[Up,Down] to hold B + alternate directions until
--        `firered_in_wild_battle` fires. Encounter triggers during tile entry, not after.
--   3. After route_actions complete: read wild encounter Pokemon from enemy party.
--   4. Return RESULT with Pokemon data.
--   5. (Savestate is reloaded on next attempt, resetting the game state.)
--
-- Checkpoint: firered_in_wild_battle
--   True when the game is no longer in the overworld callback (battle has started).
--   TODO: verify the exact battle-ready callback for firered_us via debug_logging;
--         current implementation detects "not overworld" as a proxy.
--
-- Enemy party address:
--   PROFILES[game_id].enemyPartyAddress — the address of gEnemyParty in WRAM.
--   Marked TODO for each game; verify via debug_logging + memory inspection.

-- ---------------------------------------------------------------------------
-- TEST FLAGS — set these to true during local testing, revert before merging.
-- ---------------------------------------------------------------------------
-- CATCH_ALL_ENCOUNTERS: when true, the catch sequence runs on every encounter
-- (not just shinies). Lets you test the full bag-navigation + throw flow without
-- needing a shiny. Requires catch_enabled to be sent by Python (i.e. catch: in agent.yaml).
local CATCH_ALL_ENCOUNTERS = false
-- ---------------------------------------------------------------------------

local _src = debug.getinfo(1, "S").source:gsub("^@", "")
local _dir = _src:match("^(.*[/\\])") or ""
local FireredUtils = dofile(_dir .. "firered_utils.lua")

local server = nil
local client = nil
local clientBuffer = ""
local worker = nil
-- Persistent state that survives across ATTEMPT/RESULT cycles.
-- canSkipLoadstate: set true after a successful flee so the next attempt skips the loadstate.
local persistentState = {
	canSkipLoadstate = false,
}
local LOG_PREFIX = "[ShinyDexREWorker] "
local resolvedRuntimeProfiles = {}
local raiseError = _G.error or function(message)
	assert(false, message)
end

local BUTTON_BITS = {
	A = 1,
	B = 2,
	Select = 4,
	Start = 8,
	Right = 16,
	Left = 32,
	Up = 64,
	Down = 128,
	R = 256,
	L = 512
}

local PARTY_MON_SIZE = 100

-- Player party profiles (same as soft_reset_starter_worker.lua).
local PROFILES = {
	pokemon_firered_us = { partyAddress = 0x02024284, partyCountAddress = 0x02024029 },
	pokemon_leafgreen_us = { partyAddress = 0x02024284, partyCountAddress = 0x02024029 },
	pokemon_emerald_us = { partyAddress = 0x020244EC, partyCountAddress = 0x020244E9 },
	pokemon_ruby_us = { partyAddress = 0x03004360, partyCountAddress = 0x03004350 },
	pokemon_sapphire_us = { partyAddress = 0x03004360, partyCountAddress = 0x03004350 },
}

-- Enemy party profiles (gEnemyParty addresses).
-- Verified: gEnemyParty immediately precedes gPlayerParty in WRAM for all Gen 3 games.
-- FireRed/LeafGreen: gEnemyParty = 0x0202402C, gPlayerParty = 0x02024284 (6*100=600 apart).
local ENEMY_PROFILES = {
	pokemon_firered_us = {
		-- Verified via live memory inspection (FireRed US v1.0, AGB-BPRE).
		-- gEnemyParty starts at 0x0202402C; 6 Pokemon * 100 bytes = gPlayerParty at 0x02024284.
		enemyPartyAddress = 0x0202402C,
	},
	pokemon_leafgreen_us = {
		-- Same WRAM layout as FireRed US.
		enemyPartyAddress = 0x0202402C,
	},
	pokemon_emerald_us = {
		-- TODO: confirm gEnemyParty address for pokemon_emerald_us.
		enemyPartyAddress = 0x020246D4,
	},
	pokemon_ruby_us = {
		-- TODO: confirm gEnemyParty address for pokemon_ruby_us.
		enemyPartyAddress = 0x030044C8,
	},
	pokemon_sapphire_us = {
		-- TODO: confirm gEnemyParty address for pokemon_sapphire_us.
		enemyPartyAddress = 0x030044C8,
	},
}

-- Poke Balls pocket layout in gSaveBlock1.
-- Verified 2026-03-11 via mGBA console scan: itemId=1 first appears at gSaveBlock1Base+0x0430.
local POKEBALLS_POCKET_OFFSET = 0x0430
local POKEBALLS_POCKET_SLOTS  = 16
-- Last-used bag pocket index stored in gSaveBlock1 (u8, 1-indexed: 1=Items, 2=KeyItems, 3=PokeBalls, 4=TMHM).
-- Verify: open bag, change pocket, confirm byte at base+0x05C8 changes accordingly.
local LAST_USED_BAG_POCKET_OFFSET = 0x05C8
local BATTLE_BAG_POCKET_COUNT = 4
local POKEBALLS_POCKET_INDEX  = 3  -- 1-indexed

local RUNTIME_PROFILES = {
	pokemon_firered_us = {
		gMainHint = 0x030030F0,
		gTasksHint = 0x03005090,
		iwramStart = 0x03000000,
		iwramEnd = 0x03008000,
		taskCount = 16,
		taskSize = 40,
		-- gBattleMainFunc: COMMON_DATA function pointer that advances the battle state machine.
		-- Discovered empirically via pointer_probe.lua IWRAM scan (2026-03-07).
		-- Changes between every major battle phase; stable across 3 encounters × 3 passes.
		gBattleMainFuncAddr = 0x03004F84,
		-- gSaveBlock1Ptr: IWRAM pointer to gSaveBlock1. pos.x (u16) at offset +0, pos.y (u16) at +2.
		-- Verified 0x03005008 via probe-pos (2026-03-10). Used by home_tile correction.
		gSaveBlock1Ptr = 0x03005008,
	},
}

local SUBSTRUCT_SELECTOR = {
	{0, 1, 2, 3}, {0, 1, 3, 2}, {0, 2, 1, 3}, {0, 3, 1, 2}, {0, 2, 3, 1}, {0, 3, 2, 1},
	{1, 0, 2, 3}, {1, 0, 3, 2}, {2, 0, 1, 3}, {3, 0, 1, 2}, {2, 0, 3, 1}, {3, 0, 2, 1},
	{1, 2, 0, 3}, {1, 3, 0, 2}, {2, 1, 0, 3}, {3, 1, 0, 2}, {2, 3, 0, 1}, {3, 2, 0, 1},
	{1, 2, 3, 0}, {1, 3, 2, 0}, {2, 1, 3, 0}, {3, 1, 2, 0}, {2, 3, 1, 0}, {3, 2, 1, 0}
}

local function trim(value)
	return (value:gsub("^%s+", ""):gsub("%s+$", ""))
end

local function workerLog(message)
	console:log(LOG_PREFIX .. tostring(message))
end

local function debugLog(message)
	if worker ~= nil and worker.debugLogging then
		workerLog(message)
	end
end

local function formatAction(action)
	if action == nil then
		return "<nil>"
	end
	local buttons = {}
	if action.button ~= nil and action.button ~= "" then
		table.insert(buttons, action.button)
	end
	for _, button in ipairs(action.buttons or {}) do
		table.insert(buttons, button)
	end
	local buttonLabel = table.concat(buttons, "+")
	if buttonLabel == "" then
		buttonLabel = "-"
	end
	return (
		tostring(action.kind) ..
		" button=" .. buttonLabel ..
		" checkpoint=" .. tostring(action.checkpoint or "-") ..
		" duration=" .. tostring(action.durationFrames) ..
		" repeat=" .. tostring(action.repeatCount)
	)
end

local function formatHex(value)
	return string.format("0x%08X", value)
end

local function normalizePointer(value)
	if value == nil then
		return nil
	end
	if value >= 0x08000000 and value < 0x0A000000 then
		return value & 0xFFFFFFFE
	end
	return value
end

local function isLikelyCodePointer(value)
	local normalized = normalizePointer(value)
	return normalized ~= nil and normalized >= 0x08000000 and normalized < 0x0A000000
end

local function isValidTaskLink(value, taskCount)
	return value == 0xFE or value == 0xFF or value < taskCount
end

local function scoreTaskArrayCandidate(baseAddress, profile)
	local score = 0
	local activeCount = 0
	local headCount = 0
	for taskIndex = 0, profile.taskCount - 1 do
		local taskAddress = baseAddress + (taskIndex * profile.taskSize)
		local func = normalizePointer(emu:read32(taskAddress))
		local isActive = emu:read8(taskAddress + 4)
		local prev = emu:read8(taskAddress + 5)
		local next = emu:read8(taskAddress + 6)
		local priority = emu:read8(taskAddress + 7)
		if not isLikelyCodePointer(func) then
			return nil
		end
		if isActive > 1 then
			return nil
		end
		if not isValidTaskLink(prev, profile.taskCount) or not isValidTaskLink(next, profile.taskCount) then
			return nil
		end
		if isActive == 1 then
			activeCount = activeCount + 1
			score = score + 6
			if prev == 0xFE then
				headCount = headCount + 1
				score = score + 3
			end
			if next == 0xFF then
				score = score + 2
			end
			if priority ~= 0xFF then
				score = score + 1
			end
		else
			score = score + 1
			if priority == 0xFF then
				score = score + 1
			end
		end
	end
	if activeCount == 0 then
		return nil
	end
	if headCount ~= 1 then
		return nil
	end
	return score
end

local function scoreMainCandidate(baseAddress)
	local pointerOffsets = { 0x000, 0x004, 0x008, 0x00C, 0x010, 0x014, 0x018 }
	local nonZeroPointers = 0
	local score = 0
	for _, offset in ipairs(pointerOffsets) do
		local value = normalizePointer(emu:read32(baseAddress + offset))
		if value ~= 0 then
			if not isLikelyCodePointer(value) then
				return nil
			end
			nonZeroPointers = nonZeroPointers + 1
			score = score + 3
		end
	end
	if nonZeroPointers < 2 then
		return nil
	end

	local keyOffsets = { 0x028, 0x02A, 0x02C, 0x02E, 0x030, 0x036 }
	for _, offset in ipairs(keyOffsets) do
		local value = emu:read16(baseAddress + offset)
		if value > 0x03FF then
			return nil
		end
		score = score + 1
	end

	local watchedKeysPressed = emu:read16(baseAddress + 0x034)
	if watchedKeysPressed > 1 then
		return nil
	end
	score = score + 1

	local state = emu:read8(baseAddress + 0x438)
	if state > 32 then
		return nil
	end
	score = score + 1

	local flags = emu:read8(baseAddress + 0x439)
	if flags > 0x07 then
		return nil
	end
	score = score + 1

	return score
end

local function findBestRuntimeAddress(profile, scorer, hintAddress, spanSize)
	local bestAddress = nil
	local bestScore = nil
	if hintAddress ~= nil then
		local hintedScore = scorer(hintAddress, profile)
		if hintedScore ~= nil then
			bestAddress = hintAddress
			bestScore = hintedScore + 1000
		end
	end
	local scanEnd = profile.iwramEnd - spanSize
	for address = profile.iwramStart, scanEnd, 4 do
		local score = scorer(address, profile)
		if score ~= nil and (bestScore == nil or score > bestScore) then
			bestAddress = address
			bestScore = score
		end
	end
	return bestAddress, bestScore
end

local function resolveRuntimeProfile(gameId)
	local resolved = resolvedRuntimeProfiles[gameId]
	local profile = RUNTIME_PROFILES[gameId]
	if profile == nil then
		return nil
	end
	if resolved ~= nil and
		scoreTaskArrayCandidate(resolved.gTasksAddress, profile) ~= nil and
		scoreMainCandidate(resolved.gMainAddress) ~= nil then
		return resolved
	end

	local gTasksAddress = findBestRuntimeAddress(
		profile,
		scoreTaskArrayCandidate,
		profile.gTasksHint,
		profile.taskCount * profile.taskSize
	)
	if gTasksAddress == nil then
		return nil
	end

	local gMainAddress = findBestRuntimeAddress(
		profile,
		function(address)
			return scoreMainCandidate(address)
		end,
		profile.gMainHint,
		0x43C
	)
	if gMainAddress == nil then
		return nil
	end

	resolved = {
		gMainAddress = gMainAddress,
		gTasksAddress = gTasksAddress,
		taskCount = profile.taskCount,
		taskSize = profile.taskSize,
	}
	resolvedRuntimeProfiles[gameId] = resolved
	return resolved
end

local function readRuntimeSnapshot(gameId)
	local profile = resolveRuntimeProfile(gameId)
	if profile == nil then
		return nil
	end
	local snapshot = {
		gMainAddress = profile.gMainAddress,
		gTasksAddress = profile.gTasksAddress,
		callback2 = normalizePointer(emu:read32(profile.gMainAddress + 4)),
		activeTasks = {},
	}
	for taskIndex = 0, profile.taskCount - 1 do
		local taskAddress = profile.gTasksAddress + (taskIndex * profile.taskSize)
		local isActive = emu:read8(taskAddress + 4)
		if isActive ~= 0 then
			table.insert(snapshot.activeTasks, {
				slot = taskIndex,
				func = normalizePointer(emu:read32(taskAddress)),
				data0 = emu:read16(taskAddress + 8),
				data1 = emu:read16(taskAddress + 10),
			})
		end
	end
	return snapshot
end

local function runtimeSnapshotKey(snapshot)
	if snapshot == nil then
		return "none"
	end
	local taskParts = {}
	for _, task in ipairs(snapshot.activeTasks) do
		table.insert(
			taskParts,
			tostring(task.slot) ..
			":" .. formatHex(task.func) ..
			"(d0=" .. tostring(task.data0) .. ",d1=" .. tostring(task.data1) .. ")"
		)
	end
	return formatHex(snapshot.callback2) .. "|" .. table.concat(taskParts, ",")
end

local function maybeLogRuntimeSnapshot()
	if worker == nil or not worker.debugLogging then
		return
	end
	local snapshot = readRuntimeSnapshot(worker.gameId)
	if snapshot == nil then
		return
	end
	local addressesKey = formatHex(snapshot.gMainAddress) .. "|" .. formatHex(snapshot.gTasksAddress)
	if worker.lastRuntimeAddressesKey ~= addressesKey then
		worker.lastRuntimeAddressesKey = addressesKey
		debugLog(
			"runtime roots gMain=" .. formatHex(snapshot.gMainAddress) ..
			" gTasks=" .. formatHex(snapshot.gTasksAddress)
		)
	end
	local key = runtimeSnapshotKey(snapshot)
	if worker.lastRuntimeSnapshotKey == key then
		return
	end
	worker.lastRuntimeSnapshotKey = key
	local taskParts = {}
	for _, task in ipairs(snapshot.activeTasks) do
		table.insert(
			taskParts,
			tostring(task.slot) ..
			":" .. formatHex(task.func) ..
			"(d0=" .. tostring(task.data0) .. ",d1=" .. tostring(task.data1) .. ")"
		)
	end
	debugLog(
		"frame=" .. tostring(emu:currentFrame()) ..
		" runtime callback2=" .. formatHex(snapshot.callback2) ..
		" active_tasks=[" .. table.concat(taskParts, ",") .. "]"
	)
end

local function parseLine(line)
	local parts = {}
	for part in string.gmatch(line, "[^\t]+") do
		table.insert(parts, part)
	end
	return parts
end

local function parseKV(parts)
	local payload = {}
	for index = 2, #parts do
		local part = parts[index]
		local equals = string.find(part, "=", 1, true)
		if equals then
			local key = string.sub(part, 1, equals - 1)
			local value = string.sub(part, equals + 1)
			payload[key] = value
		end
	end
	return payload
end

local function buttonMask(buttons)
	local mask = 0
	for _, button in ipairs(buttons) do
		local bit = BUTTON_BITS[button]
		if bit then
			mask = mask | bit
		end
	end
	return mask
end

local function appendAction(target, kind, button, buttons, durationFrames, repeatCount)
	table.insert(target, {
		kind = kind,
		button = button,
		buttons = buttons,
		checkpoint = nil,
		durationFrames = durationFrames,
		repeatCount = repeatCount,
	})
end

local function appendWaitUntilAction(target, checkpoint, durationFrames, repeatCount)
	table.insert(target, {
		kind = "wait_until",
		button = "",
		buttons = {},
		checkpoint = checkpoint,
		tapIntervalFrames = 0,
		durationFrames = durationFrames,
		repeatCount = repeatCount,
	})
end

local function appendTapUntilAction(target, checkpoint, button, durationFrames, tapIntervalFrames)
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

local function parseActions(value)
	local actions = {}
	if value == "" then
		return actions
	end
	for encodedAction in string.gmatch(value, "([^;]+)") do
		local fields = {}
		local fieldIndex = 1
		for token in string.gmatch(encodedAction .. ",", "([^,]*),") do
			fields[fieldIndex] = token
			fieldIndex = fieldIndex + 1
		end
		local buttons = {}
		if fields[3] ~= nil and fields[3] ~= "" then
			for button in string.gmatch(fields[3], "([^+]+)") do
				table.insert(buttons, button)
			end
		end
		table.insert(actions, {
			kind = fields[1],
			button = fields[2],
			buttons = buttons,
			checkpoint = fields[4],
			tapIntervalFrames = tonumber(fields[7]) or 0,
			durationFrames = tonumber(fields[5]) or 0,
			repeatCount = tonumber(fields[6]) or 1,
		})
	end
	return actions
end

local function isCheckpointSatisfied(checkpoint)
	if worker == nil then
		return false
	end
	local function matchesRuntimeState(expectedCallback, expectedTask)
		local snapshot = readRuntimeSnapshot(worker.gameId)
		if snapshot == nil then
			return false
		end
		if expectedCallback ~= nil and snapshot.callback2 ~= normalizePointer(expectedCallback) then
			return false
		end
		if expectedTask == nil then
			return true
		end
		local normalizedTask = normalizePointer(expectedTask)
		for _, task in ipairs(snapshot.activeTasks) do
			if task.func == normalizedTask then
				return true
			end
		end
		return false
	end
	local function findActiveTask(snapshot, expectedTask)
		local normalizedTask = normalizePointer(expectedTask)
		for _, task in ipairs(snapshot.activeTasks) do
			if task.func == normalizedTask then
				return task
			end
		end
		return nil
	end
	if checkpoint == "firered_overworld_ready" then
		return matchesRuntimeState(0x080565C8, nil)
	end
	if checkpoint == "firered_in_wild_battle" then
		-- Confirmed battle callback for FireRed US (v1.0, AGB-BPRE).
		-- Discovered via pointer_probe.lua: stable across 3 encounters, 3 passes each.
		-- Previously used a "not overworld" proxy; now checks the exact battle callback.
		return matchesRuntimeState(0x08011114, nil)
	end
	-- Battle sub-state checkpoints via gBattleMainFunc (IWRAM 0x03004F84).
	-- All three battle phases share the same callback2 (0x08011114) and gMain.state=0,
	-- so sub-state differentiation requires reading gBattleMainFunc directly.
	-- Addresses discovered via pointer_probe.lua IWRAM scan (2026-03-07, FireRed US v1.0).
	if checkpoint == "firered_battle_intro_ready" or
	   checkpoint == "firered_battle_action_ready" or
	   checkpoint == "firered_battle_message_ready" then
		local profile = RUNTIME_PROFILES[worker.gameId]
		if profile == nil or profile.gBattleMainFuncAddr == nil then
			return false
		end
		local raw = emu:read32(profile.gBattleMainFuncAddr)
		local bmf = normalizePointer(raw)
		if checkpoint == "firered_battle_intro_ready" then
			return bmf == 0x080136F8
		elseif checkpoint == "firered_battle_action_ready" then
			return bmf == 0x08014054
		else  -- firered_battle_message_ready
			return bmf == 0x08015924
		end
	end
	if checkpoint == "firered_intro_input_ready" then
		local snapshot = readRuntimeSnapshot(worker.gameId)
		if snapshot == nil then
			return false
		end
		if snapshot.callback2 ~= normalizePointer(0x080EC9E8) then
			return false
		end
		local introTask = findActiveTask(snapshot, 0x080ECAC4)
		if introTask ~= nil then
			return true
		end
		return true
	end
	if checkpoint == "firered_title_input_ready" then
		local snapshot = readRuntimeSnapshot(worker.gameId)
		if snapshot == nil then
			return false
		end
		if snapshot.callback2 ~= normalizePointer(0x08078BB0) then
			return false
		end
		local titleTask = findActiveTask(snapshot, 0x08078C38)
		if titleTask ~= nil then
			return titleTask.data0 == 3
		end
		return true
	end
	if checkpoint == "firered_main_menu_input_ready" then
		local snapshot = readRuntimeSnapshot(worker.gameId)
		if snapshot == nil then
			return false
		end
		if snapshot.callback2 ~= normalizePointer(0x0800C2E8) then
			return false
		end
		local menuTask = findActiveTask(snapshot, 0x0800CA68)
		if menuTask ~= nil then
			return menuTask.data0 >= 1 and menuTask.data1 == 0
		end
		return true
	end
	local callbackTarget = string.match(checkpoint, "^callback2:(0[xX]%x+)$")
	if callbackTarget ~= nil then
		local snapshot = readRuntimeSnapshot(worker.gameId)
		if snapshot == nil then
			return false
		end
		return snapshot.callback2 == normalizePointer(tonumber(callbackTarget))
	end
	local taskTarget = string.match(checkpoint, "^task_active:(0[xX]%x+)$")
	if taskTarget ~= nil then
		local snapshot = readRuntimeSnapshot(worker.gameId)
		if snapshot == nil then
			return false
		end
		local normalizedTarget = normalizePointer(tonumber(taskTarget))
		for _, task in ipairs(snapshot.activeTasks) do
			if task.func == normalizedTarget then
				return true
			end
		end
		return false
	end
	raiseError("Unsupported checkpoint " .. tostring(checkpoint))
end

local closeClient

local function beginServer()
	if server ~= nil then
		return
	end
	server = socket.bind("127.0.0.1", 8766)
	if not server then
		console:error("ShinyDex random encounter worker failed to bind to 127.0.0.1:8766")
		return
	end
	server:listen(1)
	server:add("received", function()
		local accepted, err = server:accept()
		if err or not accepted then
			return
		end
		-- Always drain the accept queue. If we already have a client, reject the new
		-- connection immediately so it doesn't stall in the backlog causing future
		-- socket.create_connection calls to time out on the Python side.
		if client ~= nil then
			workerLog("rejectClient (busy) socket=" .. tostring(accepted))
			accepted:close()
			return
		end
		workerLog("acceptClient socket=" .. tostring(accepted))
		client = accepted
		clientBuffer = ""
		client:add("received", function()
			workerLog("socket received callback socket=" .. tostring(client))
		end)
		client:add("error", function(errValue)
			workerLog("socket error callback socket=" .. tostring(client) .. " err=" .. tostring(errValue))
			if errValue ~= socket.ERRORS.AGAIN then
				closeClient()
			end
		end)
	end)
	console:log("ShinyDex random encounter worker listening on 127.0.0.1:8766")
	workerLog("server ready")
end

closeClient = function()
	local hadActiveWorker = worker ~= nil
	if client ~= nil then
		workerLog("closeClient socket=" .. tostring(client))
		client:close()
	end
	client = nil
	clientBuffer = ""
	if hadActiveWorker then
		workerLog("closeClient clearing active worker due to client disconnect")
		worker = nil
		emu:setKeys(0)
	end
end

local function sendResult(fields)
	if client == nil then
		workerLog("sendResult skipped because no persistent client is attached")
		return
	end
	local parts = { "RESULT" }
	for _, field in ipairs(fields) do
		table.insert(parts, field)
	end
	workerLog("sendResult -> " .. table.concat(parts, "\t"))
	client:send(table.concat(parts, "\t") .. "\n")
end

local function readPokemon(address)
	local personality = emu:read32(address)
	local otId = emu:read32(address + 4)
	local key = personality ~ otId
	local order = SUBSTRUCT_SELECTOR[(personality % 24) + 1]
	local substructWords = {}
	local wordIndex = 1
	for _, substructIndex in ipairs(order) do
		for wordOffset = 0, 2 do
			substructWords[wordIndex] = emu:read32(address + 32 + substructIndex * 12 + wordOffset * 4) ~ key
			wordIndex = wordIndex + 1
		end
	end

	local species = substructWords[1] & 0xFFFF
	local trainerId = otId & 0xFFFF
	local secretId = (otId >> 16) & 0xFFFF
	local shinyValue = (personality & 0xFFFF) ~ (personality >> 16) ~ trainerId ~ secretId
	return {
		pid = personality,
		personality = personality,
		otId = otId,
		shinyValue = shinyValue,
		isShiny = shinyValue < 8,
		species = species,
		level = emu:read8(address + 84),
		hp = emu:read16(address + 86),
		maxHp = emu:read16(address + 88),
	}
end

local function readEncounterPokemon(gameId, slot)
	local enemyProfile = ENEMY_PROFILES[gameId]
	if not enemyProfile then
		raiseError("No enemy party profile for game_id " .. tostring(gameId) ..
			". TODO: add enemyPartyAddress to ENEMY_PROFILES.")
	end
	local address = enemyProfile.enemyPartyAddress + (slot - 1) * PARTY_MON_SIZE
	return readPokemon(address)
end

-- Returns (hp, maxHp) for the player's active party slot from WRAM.
-- Returns (nil, nil) if the game profile is not found.
local function readPlayerHp(gameId, partySlot)
	local profile = PROFILES[gameId]
	if not profile then
		return nil, nil
	end
	local address = profile.partyAddress + (partySlot - 1) * PARTY_MON_SIZE
	return emu:read16(address + 86), emu:read16(address + 88)
end

-- Returns (tileX, tileY) for the player's current map position, or (nil, nil) if unavailable.
-- Reads gSaveBlock1.pos via the IWRAM pointer (gSaveBlock1Ptr). pos.x at +0, pos.y at +2 (u16 each).
local function readPlayerTilePos(gameId)
	local profile = RUNTIME_PROFILES[gameId]
	if not profile or not profile.gSaveBlock1Ptr then
		return nil, nil
	end
	local base = emu:read32(profile.gSaveBlock1Ptr)
	if base == 0 then
		return nil, nil
	end
	return emu:read16(base + 0), emu:read16(base + 2)
end

-- Splits a comma-separated string of integers into an array of numbers.
local function parseCatchBalls(value)
	local ids = {}
	if value == nil or value == "" then
		return ids
	end
	for token in string.gmatch(value, "([^,]+)") do
		local n = tonumber(token)
		if n then
			table.insert(ids, n)
		end
	end
	return ids
end

-- Reads the Poke Balls pocket (16 slots × {itemId, quantity}) from gSaveBlock1.
-- Returns array of {itemId, quantity} or nil if unreadable.
local function readPokeBallsPocket(gameId)
	local profile = RUNTIME_PROFILES[gameId]
	if not profile or not profile.gSaveBlock1Ptr then
		return nil
	end
	local base = emu:read32(profile.gSaveBlock1Ptr)
	if base == 0 then
		return nil
	end
	local pocketBase = base + POKEBALLS_POCKET_OFFSET
	local slots = {}
	for i = 0, POKEBALLS_POCKET_SLOTS - 1 do
		local itemId = emu:read16(pocketBase + i * 4)
		local quantity = emu:read16(pocketBase + i * 4 + 2)
		table.insert(slots, { itemId = itemId, quantity = quantity })
	end
	return slots
end

-- Scans the Poke Balls pocket in priority order.
-- Returns (slotIndex_1based, itemId, upPressesFromCancel) for the first matching ball,
-- or (nil, nil, nil) if none found.
--
-- In FireRed's in-battle bag the item cursor starts at Cancel (bottom of list).
-- Only non-empty slots are shown; upPressesFromCancel = totalVisible - visualPos + 1,
-- where visualPos is the 1-based position among non-empty slots (1 = top of list).
--
-- NOTE: Item quantities are XOR-encrypted with the save security key in FireRed, so
-- quantity > 0 is unreliable for detecting empty slots. Item IDs are NOT encrypted —
-- empty slots have itemId=0, occupied slots have their real item ID. Use itemId > 0.
local function findPreferredBall(gameId, preferredIds)
	local slots = readPokeBallsPocket(gameId)
	if slots == nil then
		return nil, nil, nil
	end
	-- Build the visible (non-empty) slot list using itemId > 0, not quantity > 0.
	-- Quantities are XOR-encrypted; empty slots have itemId=0 regardless of encryption.
	local visibleSlots = {}
	for slotIdx, slot in ipairs(slots) do
		if slot.itemId > 0 then
			table.insert(visibleSlots, { slotIdx = slotIdx, itemId = slot.itemId })
		end
	end
	local totalVisible = #visibleSlots
	for _, targetId in ipairs(preferredIds) do
		for visualPos, visible in ipairs(visibleSlots) do
			if visible.itemId == targetId then
				local upPresses = totalVisible - visualPos + 1
				return visible.slotIdx, targetId, upPresses
			end
		end
	end
	return nil, nil, nil
end

-- Reads the last-used bag pocket index (1-indexed) from gSaveBlock1.
-- Returns a value clamped to [1, BATTLE_BAG_POCKET_COUNT]; defaults to 1 on bad reads.
local function readLastUsedBagPocket(gameId)
	local profile = RUNTIME_PROFILES[gameId]
	if not profile or not profile.gSaveBlock1Ptr then
		return 1
	end
	local base = emu:read32(profile.gSaveBlock1Ptr)
	if base == 0 then
		return 1
	end
	local pocket = emu:read8(base + LAST_USED_BAG_POCKET_OFFSET)
	if pocket < 1 or pocket > BATTLE_BAG_POCKET_COUNT then
		return 1
	end
	return pocket
end

-- Sends a RESULT with all Pokemon fields plus catch outcome fields.
-- If caught=true, sets canSkipLoadstate so the next attempt starts from the
-- post-catch overworld instead of reloading the savestate (same as flee).
local function completeWorkerCatch(observed, caught, throws, ballId)
	local attempt = worker and worker.attempt or 0
	workerLog(
		"completeWorkerCatch attempt=" .. tostring(attempt) ..
		" caught=" .. (caught and "1" or "0") ..
		" throws=" .. tostring(throws) ..
		" ballId=" .. tostring(ballId)
	)
	if caught then
		persistentState.canSkipLoadstate = true
	end
	worker = nil
	emu:setKeys(0)
	sendResult({
		"status=ok",
		"attempt=" .. tostring(attempt),
		"pid=" .. observed.pid,
		"personality=" .. observed.personality,
		"ot_id=" .. observed.otId,
		"shiny_value=" .. observed.shinyValue,
		"is_shiny=" .. (observed.isShiny and "1" or "0"),
		"species=" .. observed.species,
		"level=" .. observed.level,
		"hp=" .. observed.hp,
		"max_hp=" .. observed.maxHp,
		"caught=" .. (caught and "1" or "0"),
		"catch_throws=" .. tostring(throws),
		"catch_ball_id=" .. tostring(ballId),
	})
end

local function initializeWorker(payload)
	local rawActions = parseActions(payload.route_actions or "")
	worker = {
		attempt = tonumber(payload.attempt) or 0,
		gameId = payload.game_id,
		partySlot = tonumber(payload.party_slot) or 1,
		maxStepsPerAttempt = tonumber(payload.max_steps_per_attempt) or 3600,
		statePath = payload.state_path or "",
		actions = rawActions,
		actionIndex = 1,
		repeatIndex = 0,
		stage = "prepare",
		stageFramesRemaining = 0,
		stageMask = 0,
		stageCheckpoint = nil,
		stageTapIntervalFrames = 0,
		stageNextTapFrame = 0,
		lastRuntimeAddressesKey = nil,
		lastRuntimeSnapshotKey = nil,
		debugLogging = payload.debug_logging == "1",
		stageWalkDirIndex = 1,
		stageWalkFramesHeld = 0,
		maxFleeAttempts = tonumber(payload.max_flee_attempts) or 5,
		fleeHpThreshold = tonumber(payload.flee_hp_threshold) or 0.3,
		fleeEncountered = nil,
		fleeAttempts = 0,
		fleeNavigated = false,
		recoveryMode = false,  -- true while running post-flee soft-reset menu sequence
		homeTile = (payload.home_tile_x ~= nil and payload.home_tile_x ~= "") and {
			x = tonumber(payload.home_tile_x),
			y = tonumber(payload.home_tile_y),
		} or nil,
		catchEnabled            = payload.catch_enabled == "1",
		catchMaxThrows          = tonumber(payload.catch_max_throw_attempts) or 10,
		catchPreferredBalls     = parseCatchBalls(payload.catch_preferred_balls or ""),
		catchEncountered        = nil,
		catchThrows             = 0,
		catchBallId             = 0,
		catchBallSlot           = -1,
		catchSlotNavOffset      = 0,
		catchPocketNavPresses   = 0,
		catchPocketNavRemaining = 0,
		catchPocketNavPhase     = "press",
		catchSlotNavRemaining   = 0,
		catchNavPhase           = "press",
		stageCatchBTapFrame     = 0,
	}
	workerLog(
		"initializeWorker attempt=" .. tostring(worker.attempt) ..
		" partySlot=" .. tostring(worker.partySlot) ..
		" actions=" .. tostring(#worker.actions)
	)
	if worker.debugLogging then
		for index, action in ipairs(worker.actions) do
			debugLog("action[" .. tostring(index) .. "] " .. formatAction(action))
		end
	end
end

local function failWorker(message)
	local attempt = worker and worker.attempt or 0
	workerLog("failWorker attempt=" .. tostring(attempt) .. " message=" .. tostring(message))
	worker = nil
	emu:setKeys(0)
	sendResult({
		"status=error",
		"attempt=" .. tostring(attempt),
		"message=" .. string.gsub(tostring(message), "[\t\r\n]", " "),
	})
end

local function completeWorker(observed)
	local attempt = worker and worker.attempt or 0
	workerLog(
		"completeWorker attempt=" .. tostring(attempt) ..
		" pid=" .. tostring(observed.pid) ..
		" species=" .. tostring(observed.species) ..
		" shiny=" .. (observed.isShiny and "1" or "0")
	)
	worker = nil
	sendResult({
		"status=ok",
		"attempt=" .. tostring(attempt),
		"pid=" .. observed.pid,
		"personality=" .. observed.personality,
		"ot_id=" .. observed.otId,
		"shiny_value=" .. observed.shinyValue,
		"is_shiny=" .. (observed.isShiny and "1" or "0"),
		"species=" .. observed.species,
		"level=" .. observed.level,
		"hp=" .. observed.hp,
		"max_hp=" .. observed.maxHp,
	})
end

local finishActionRepeat

local function advanceActionState(action)
	if not worker or not action then
		return
	end
	if worker.repeatIndex >= action.repeatCount then
		worker.actionIndex = worker.actionIndex + 1
		worker.repeatIndex = 0
	end
	worker.stage = "next_action"
	worker.stageFramesRemaining = 0
	worker.stageMask = 0
	worker.stageCheckpoint = nil
	worker.stageTapIntervalFrames = 0
	worker.stageNextTapFrame = 0
	worker.stageWalkDirIndex = 1
	worker.stageWalkFramesHeld = 0
end

local function startNextAction()
	if not worker then
		return
	end
	local action = worker.actions[worker.actionIndex]
	if not action then
		-- Recovery actions complete: soft reset navigated back to overworld; finish the attempt.
		if worker.recoveryMode then
			-- Flee soft reset: complete with the non-shiny encounter data.
			debugLog("frame=" .. tostring(emu:currentFrame()) .. " soft reset recovery complete; overworld reached")
			persistentState.canSkipLoadstate = true
			completeWorker(worker.fleeEncountered)
			return
		end
		-- All route_actions complete: read the wild encounter Pokemon.
		debugLog("frame=" .. tostring(emu:currentFrame()) .. " route_actions complete; reading encounter Pokemon")
		local ok, result = pcall(readEncounterPokemon, worker.gameId, worker.partySlot)
		if not ok then
			failWorker("readEncounterPokemon failed: " .. tostring(result))
			return
		end
		if result.level == 0 or result.species == 0 or result.maxHp == 0 then
			failWorker(
				"Encounter data is invalid (level=" .. tostring(result.level) ..
				" species=" .. tostring(result.species) ..
				" maxHp=" .. tostring(result.maxHp) ..
				"); firered_in_wild_battle fired prematurely"
			)
			return
		end
		-- If flee is configured and encounter is not shiny, flee rather than reloading savestate.
		local shouldFlee = worker.maxFleeAttempts > 0 and not result.isShiny
			and not (CATCH_ALL_ENCOUNTERS and worker.catchEnabled)
		if shouldFlee then
			local hp, maxHp = readPlayerHp(worker.gameId, worker.partySlot)
			local hpFraction = (maxHp ~= nil and maxHp > 0) and (hp / maxHp) or 1.0
			if hpFraction <= worker.fleeHpThreshold then
				-- HP too low; fall back to loadstate next attempt.
				debugLog(
					"frame=" .. tostring(emu:currentFrame()) ..
					" HP fraction " .. tostring(hpFraction) .. " <= threshold " ..
					tostring(worker.fleeHpThreshold) .. "; skipping flee"
				)
				shouldFlee = false
			end
		end
		if shouldFlee then
			debugLog("frame=" .. tostring(emu:currentFrame()) .. " non-shiny; beginning flee sequence")
			worker.stage = "flee_text_wait"
			worker.stageFramesRemaining = 300  -- 5s hard wait; firered_battle_intro_ready fires too early to use as checkpoint
			worker.fleeEncountered = result
			worker.fleeAttempts = 0
			worker.fleeNavigated = false
		elseif (result.isShiny or CATCH_ALL_ENCOUNTERS) and worker.catchEnabled then
			-- Shiny + catch configured: attempt to catch the Pokemon.
			-- (CATCH_ALL_ENCOUNTERS=true overrides the shiny requirement for testing.)
			local slotIndex, ballId, upPresses = findPreferredBall(worker.gameId, worker.catchPreferredBalls)
			if slotIndex == nil then
				-- No matching balls in bag. Flee instead of completing immediately — completing here
				-- would fire loadStateFile on the next attempt while still mid-battle (visual "soft reset").
				-- If flee is not configured, complete immediately (will loadstate next attempt; expected edge case).
				workerLog("frame=" .. tostring(emu:currentFrame()) .. " catch: no matching balls in bag (IDs: " .. table.concat(worker.catchPreferredBalls, ",") .. "); falling back to flee")
				if worker.maxFleeAttempts > 0 then
					worker.stage = "flee_text_wait"
					worker.stageFramesRemaining = 300
					worker.fleeEncountered = result
					worker.fleeAttempts = 0
					worker.fleeNavigated = false
				else
					completeWorkerCatch(result, false, 0, 0)
				end
				return
			end
			worker.catchEncountered = result
			worker.catchBallSlot = slotIndex
			worker.catchBallId = ballId
			worker.catchThrows = 0
			-- In-battle bag cursor starts at Cancel (bottom). Navigate Up to reach the ball.
			worker.catchSlotNavOffset = upPresses
			local lastPocket = readLastUsedBagPocket(worker.gameId)
			worker.catchPocketNavPresses = (POKEBALLS_POCKET_INDEX - lastPocket) % BATTLE_BAG_POCKET_COUNT
			debugLog(
				"frame=" .. tostring(emu:currentFrame()) ..
				" shiny: beginning catch sequence" ..
				" ballId=" .. tostring(ballId) ..
				" slot=" .. tostring(slotIndex) ..
				" upPresses=" .. tostring(upPresses) ..
				" pocketNavPresses=" .. tostring(worker.catchPocketNavPresses)
			)
			worker.stage = "catch_text_wait"
			worker.stageFramesRemaining = 300
		else
			completeWorker(result)
		end
		return
	end

	worker.repeatIndex = worker.repeatIndex + 1
	debugLog(
		"frame=" .. tostring(emu:currentFrame()) ..
		" action[" .. tostring(worker.actionIndex) .. "] repeat=" ..
		tostring(worker.repeatIndex) .. "/" .. tostring(action.repeatCount) ..
		" " .. formatAction(action)
	)
	if action.kind == "wait" then
		worker.stage = "wait"
		worker.stageFramesRemaining = action.durationFrames
		worker.stageMask = 0
		worker.stageCheckpoint = nil
	elseif action.kind == "wait_until" then
		worker.stage = "wait_until"
		worker.stageFramesRemaining = action.durationFrames
		worker.stageMask = 0
		worker.stageCheckpoint = action.checkpoint
		worker.stageTapIntervalFrames = 0
		worker.stageNextTapFrame = 0
	elseif action.kind == "tap_until" then
		worker.stage = "tap_until_wait"
		worker.stageFramesRemaining = action.durationFrames
		worker.stageMask = buttonMask({ action.button })
		worker.stageCheckpoint = action.checkpoint
		worker.stageTapIntervalFrames = action.tapIntervalFrames > 0 and action.tapIntervalFrames or 20
		worker.stageNextTapFrame = emu:currentFrame()
	elseif action.kind == "walk_until" then
		-- Hold B + alternate between action.buttons[1] and action.buttons[2] until checkpoint fires.
		-- If home_tile is configured, pass through home_zone_check first to correct drift.
		worker.stageFramesRemaining = action.durationFrames
		worker.stageCheckpoint = action.checkpoint
		worker.stageTapIntervalFrames = action.tapIntervalFrames > 0 and action.tapIntervalFrames or 17
		worker.stageWalkDirIndex = 1
		worker.stageWalkFramesHeld = 0
		worker.stageWalkZoneCheckFrames = 300
		if worker.homeTile then
			worker.stage = "home_zone_check"
			worker.stageCorrectionFramesTotal = 0
		else
			worker.stage = "walk_until"
		end
	else
		local buttons = {}
		if action.button ~= nil and action.button ~= "" then
			table.insert(buttons, action.button)
		end
		for _, button in ipairs(action.buttons or {}) do
			table.insert(buttons, button)
		end
		worker.stage = "press"
		worker.stageFramesRemaining = action.durationFrames
		worker.stageMask = buttonMask(buttons)
		worker.stageCheckpoint = nil
		worker.stageTapIntervalFrames = 0
		worker.stageNextTapFrame = 0
	end
end

finishActionRepeat = function()
	local action = worker.actions[worker.actionIndex]
	advanceActionState(action)
end

local function processWorkerFrame()
	if not worker then
		return
	end

	maybeLogRuntimeSnapshot()

	if worker.stage == "prepare" then
		emu:setKeys(0)
		if persistentState.canSkipLoadstate then
			-- Post-flee or post-catch overworld: skip reset, proceed directly to route_actions.
			debugLog("frame=" .. tostring(emu:currentFrame()) .. " prepare: skipping reset (post-flee/post-catch overworld)")
		else
			-- Soft reset and navigate back to overworld via FireRed menu sequence.
			-- Used for error recovery (faint, HP threshold, failed catch, start of run).
			debugLog("frame=" .. tostring(emu:currentFrame()) .. " prepare: soft reset")
			emu:reset()
			local menuActions = {}
			FireredUtils.appendFireRedMenuSequence(menuActions)
			-- 180-frame stability wait: ensures overworld fully settled before route_actions begin.
			FireredUtils.appendAction(menuActions, "wait", "", {}, 180, 1)
			-- Append original route_actions after menu navigation.
			for _, action in ipairs(worker.actions) do
				table.insert(menuActions, action)
			end
			worker.actions = menuActions
			worker.actionIndex = 1
			worker.repeatIndex = 0
		end
		persistentState.canSkipLoadstate = false
		worker.stage = "next_action"
		return
	end

	if worker.stage == "next_action" then
		startNextAction()
		return
	end

	if worker.stage == "wait" then
		emu:setKeys(0)
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			finishActionRepeat()
		end
		return
	end

	if worker.stage == "wait_until" then
		emu:setKeys(0)
		if isCheckpointSatisfied(worker.stageCheckpoint) then
			debugLog(
				"frame=" .. tostring(emu:currentFrame()) ..
				" wait_until satisfied checkpoint=" .. tostring(worker.stageCheckpoint)
			)
			finishActionRepeat()
			return
		end
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			failWorker(
				"Checkpoint " .. tostring(worker.stageCheckpoint) .. " was not satisfied within " ..
				tostring(worker.actions[worker.actionIndex].durationFrames) .. " frames."
			)
		end
		return
	end

	if worker.stage == "tap_until_tap" then
		emu:setKeys(worker.stageMask)
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			failWorker(
				"Checkpoint " .. tostring(worker.stageCheckpoint) .. " was not satisfied within " ..
				tostring(worker.actions[worker.actionIndex].durationFrames) .. " frames."
			)
			return
		end
		worker.stageTapIntervalFrames = worker.stageTapIntervalFrames - 1
		if worker.stageTapIntervalFrames <= 0 then
			emu:setKeys(0)
			worker.stage = "tap_until_wait"
		end
		return
	end

	if worker.stage == "tap_until_wait" then
		emu:setKeys(0)
		if isCheckpointSatisfied(worker.stageCheckpoint) then
			debugLog(
				"frame=" .. tostring(emu:currentFrame()) ..
				" tap_until satisfied checkpoint=" .. tostring(worker.stageCheckpoint)
			)
			finishActionRepeat()
			return
		end
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			failWorker(
				"Checkpoint " .. tostring(worker.stageCheckpoint) .. " was not satisfied within " ..
				tostring(worker.actions[worker.actionIndex].durationFrames) .. " frames."
			)
			return
		end
		local currentFrame = emu:currentFrame()
		if currentFrame >= worker.stageNextTapFrame then
			worker.stage = "tap_until_tap"
			worker.stageTapIntervalFrames = 2
			worker.stageNextTapFrame = currentFrame + worker.actions[worker.actionIndex].tapIntervalFrames
		end
		return
	end

	if worker.stage == "home_zone_check" then
		-- Read player tile position and decide whether correction is needed.
		-- If position is unreadable, skip correction and resume walk_until.
		local tile = worker.homeTile
		local px, py = readPlayerTilePos(worker.gameId)
		if px == nil then
			debugLog("home_zone_check: position unreadable, skipping correction")
			worker.stageWalkZoneCheckFrames = 300
			worker.stage = "walk_until"
			return
		end
		if px == tile.x and py == tile.y then
			debugLog(
				"frame=" .. tostring(emu:currentFrame()) ..
				" home_zone_check: on home tile px=" .. tostring(px) .. " py=" .. tostring(py)
			)
			worker.stageWalkZoneCheckFrames = 300
			worker.stage = "walk_until"
			return
		end
		-- Not on home tile — determine correction direction (X before Y).
		local corrDir
		if px < tile.x then
			corrDir = "Right"
		elseif px > tile.x then
			corrDir = "Left"
		elseif py < tile.y then
			corrDir = "Down"
		else
			corrDir = "Up"
		end
		-- Guard against runaway correction (e.g. home tile unreachable due to map geometry).
		-- 300 frames ≈ 37 tiles at run speed.
		if worker.stageCorrectionFramesTotal >= 300 then
			failWorker(
				"home_tile correction exceeded 300 frames without reaching tile " ..
				"(home=" .. tostring(tile.x) .. "," .. tostring(tile.y) ..
				" px=" .. tostring(px) .. " py=" .. tostring(py) .. ")"
			)
			return
		end
		debugLog(
			"frame=" .. tostring(emu:currentFrame()) ..
			" home_zone_check: correcting dir=" .. corrDir ..
			" px=" .. tostring(px) .. " py=" .. tostring(py) ..
			" totalCorrFrames=" .. tostring(worker.stageCorrectionFramesTotal)
		)
		worker.stage = "home_zone_correct"
		worker.stageCorrectionDir = corrDir
		worker.stageCorrectionTileFrames = 8  -- one tile at run speed (B held)
		return
	end

	if worker.stage == "home_zone_correct" then
		-- Walk one tile toward home zone at run speed. Check for a wild encounter each frame
		-- (correction path may pass through grass — if a battle starts, process it normally).
		if isCheckpointSatisfied("firered_in_wild_battle") then
			debugLog(
				"frame=" .. tostring(emu:currentFrame()) ..
				" home_zone_correct: wild encounter triggered during correction — proceeding"
			)
			emu:setKeys(0)
			finishActionRepeat()
			return
		end
		local dirBit = BUTTON_BITS[worker.stageCorrectionDir] or 0
		local bBit = BUTTON_BITS["B"]
		emu:setKeys(dirBit | bBit)
		worker.stageCorrectionTileFrames = worker.stageCorrectionTileFrames - 1
		worker.stageCorrectionFramesTotal = worker.stageCorrectionFramesTotal + 1
		if worker.stageCorrectionTileFrames <= 0 then
			emu:setKeys(0)
			worker.stage = "home_zone_check"
		end
		return
	end

	if worker.stage == "walk_until" then
		-- Check encounter checkpoint before pressing keys so we exit cleanly the frame it fires.
		if isCheckpointSatisfied(worker.stageCheckpoint) then
			debugLog(
				"frame=" .. tostring(emu:currentFrame()) ..
				" walk_until satisfied checkpoint=" .. tostring(worker.stageCheckpoint)
			)
			emu:setKeys(0)
			finishActionRepeat()
			return
		end
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			emu:setKeys(0)
			failWorker(
				"Checkpoint " .. tostring(worker.stageCheckpoint) .. " was not satisfied within " ..
				tostring(worker.actions[worker.actionIndex].durationFrames) .. " frames."
			)
			return
		end
		-- Periodic home_tile check: if no encounter for 300 frames and home_tile is configured,
		-- interrupt and correct position before continuing.
		if worker.homeTile then
			worker.stageWalkZoneCheckFrames = worker.stageWalkZoneCheckFrames - 1
			if worker.stageWalkZoneCheckFrames <= 0 then
				debugLog("frame=" .. tostring(emu:currentFrame()) .. " walk_until: periodic home_zone_check")
				emu:setKeys(0)
				worker.stageCorrectionFramesTotal = 0
				worker.stage = "home_zone_check"
				return
			end
		end
		-- Hold B + current alternating direction.
		local walkAction = worker.actions[worker.actionIndex]
		local dirButton = walkAction.buttons[worker.stageWalkDirIndex]
		local dirBit = BUTTON_BITS[dirButton] or 0
		local bBit = BUTTON_BITS["B"]
		emu:setKeys(dirBit | bBit)
		worker.stageWalkFramesHeld = worker.stageWalkFramesHeld + 1
		if worker.stageWalkFramesHeld >= worker.stageTapIntervalFrames then
			worker.stageWalkDirIndex = (worker.stageWalkDirIndex % 2) + 1
			worker.stageWalkFramesHeld = 0
		end
		return
	end

	-- Flee stages: entered after a non-shiny encounter is detected.
	-- Battle sequence in FireRed:
	--   1. "A wild X appeared!" dialog → press A to dismiss
	--   2. Action menu appears (cursor at FIGHT) → Down → Right → RUN → press A
	--   3. If flee blocked: "Can't escape!" + enemy turn → next action menu → press A on RUN
	--
	-- flee_text_wait → flee_text_buffer → flee_text_dismiss → flee_menu_wait → flee_menu_buffer → flee_nav_down → flee_nav_gap1 →
	-- flee_nav_right → flee_nav_gap2 → flee_a_press → flee_result_wait → flee_result_buffer → flee_result_dismiss → flee_overworld_wait →
	-- (retry: flee_retry_wait → flee_a_press)

	if worker.stage == "flee_text_wait" then
		-- Wait for gBattleMainFunc=0x080136F8 (firered_battle_intro_ready), which fires at
		-- ~frame 269 of the battle intro sequence (confirmed via pointer_probe, 3 passes).
		-- After the checkpoint fires, flee_text_buffer adds a 30-frame cushion before A.
		-- 300-frame hard timeout fallback in case the checkpoint never fires.
		emu:setKeys(0)
		if isCheckpointSatisfied("firered_battle_intro_ready") then
			debugLog("frame=" .. tostring(emu:currentFrame()) .. " flee_text_wait: intro_ready satisfied")
			worker.stage = "flee_text_buffer"
			worker.stageFramesRemaining = 30
			return
		end
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			debugLog("frame=" .. tostring(emu:currentFrame()) .. " flee_text_wait: timed out, proceeding")
			worker.stage = "flee_text_dismiss"
			worker.stageFramesRemaining = 8
		end
		return
	end

	if worker.stage == "flee_text_buffer" then
		-- Fixed cushion after firered_battle_intro_ready fires, before pressing A.
		-- Gives the game time to fully render the dialog box and register input.
		emu:setKeys(0)
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			worker.stage = "flee_text_dismiss"
			worker.stageFramesRemaining = 8
		end
		return
	end

	if worker.stage == "flee_text_dismiss" then
		-- Press A to dismiss the "A wild X appeared!" dialog.
		emu:setKeys(BUTTON_BITS["A"])
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			emu:setKeys(0)
			-- Wait for action menu (gBattleMainFunc checkpoint).
			worker.stage = "flee_menu_wait"
			worker.stageFramesRemaining = 600  -- timeout; checkpoint exits early
		end
		return
	end

	if worker.stage == "flee_menu_wait" then
		-- Wait for the battle action menu callback (firered_battle_action_ready,
		-- gBattleMainFunc==0x08014054). This fires during the player pokemon throw
		-- animation, before the cursor is interactive; flee_menu_buffer adds a
		-- 60-frame cushion before navigating. 600-frame hard timeout fallback.
		emu:setKeys(0)
		if isCheckpointSatisfied("firered_battle_action_ready") then
			debugLog("frame=" .. tostring(emu:currentFrame()) .. " flee_menu_wait: action_ready satisfied")
			worker.stage = "flee_menu_buffer"
			worker.stageFramesRemaining = 45
			return
		end
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			debugLog("frame=" .. tostring(emu:currentFrame()) .. " flee_menu_wait: checkpoint timed out, proceeding")
			worker.stage = "flee_nav_down"
			worker.stageFramesRemaining = 8
		end
		return
	end

	if worker.stage == "flee_menu_buffer" then
		-- Fixed cushion after firered_battle_action_ready fires, before navigating.
		-- Covers the remaining player pokemon throw animation frames.
		emu:setKeys(0)
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			-- Navigate cursor from FIGHT (top-left) → Down → POKEMON → Right → RUN.
			worker.stage = "flee_nav_down"
			worker.stageFramesRemaining = 8
		end
		return
	end

	if worker.stage == "flee_nav_down" then
		emu:setKeys(BUTTON_BITS["Down"])
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			emu:setKeys(0)
			worker.stage = "flee_nav_gap1"
			worker.stageFramesRemaining = 8
		end
		return
	end

	if worker.stage == "flee_nav_gap1" then
		emu:setKeys(0)
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			worker.stage = "flee_nav_right"
			worker.stageFramesRemaining = 8
		end
		return
	end

	if worker.stage == "flee_nav_right" then
		emu:setKeys(BUTTON_BITS["Right"])
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			emu:setKeys(0)
			worker.stage = "flee_nav_gap2"
			worker.stageFramesRemaining = 8
		end
		return
	end

	if worker.stage == "flee_nav_gap2" then
		emu:setKeys(0)
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			worker.stage = "flee_a_press"
			worker.stageFramesRemaining = 8
		end
		return
	end

	if worker.stage == "flee_a_press" then
		emu:setKeys(BUTTON_BITS["A"])
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			emu:setKeys(0)
			-- Cursor is at RUN; mark navigated so retries skip Down+Right.
			worker.fleeNavigated = true
			-- Wait for "Got away safely!" or "Can't escape!" to appear.
			worker.stage = "flee_result_wait"
			worker.stageFramesRemaining = 300  -- timeout; checkpoint exits early
		end
		return
	end

	if worker.stage == "flee_result_wait" then
		-- Wait for the flee result message ("Got away safely!" or "Can't escape!") to render.
		-- firered_battle_message_ready fires when gBattleMainFunc==0x08015924, but fires
		-- before the text is dismissable; flee_result_buffer adds a cushion before A.
		emu:setKeys(0)
		if isCheckpointSatisfied("firered_battle_message_ready") then
			debugLog("frame=" .. tostring(emu:currentFrame()) .. " flee_result_wait: message_ready satisfied")
			worker.stage = "flee_result_buffer"
			worker.stageFramesRemaining = 30
			return
		end
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			debugLog("frame=" .. tostring(emu:currentFrame()) .. " flee_result_wait: checkpoint timed out, proceeding")
			worker.stage = "flee_result_dismiss"
			worker.stageFramesRemaining = 8
		end
		return
	end

	if worker.stage == "flee_result_buffer" then
		-- Fixed cushion after firered_battle_message_ready fires, before pressing A.
		emu:setKeys(0)
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			worker.stage = "flee_result_dismiss"
			worker.stageFramesRemaining = 8
		end
		return
	end

	if worker.stage == "flee_result_dismiss" then
		-- Press A to dismiss "Got away safely!" or "Can't escape!".
		emu:setKeys(BUTTON_BITS["A"])
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			emu:setKeys(0)
			worker.stage = "flee_overworld_wait"
			worker.stageFramesRemaining = 300
		end
		return
	end

	if worker.stage == "flee_overworld_wait" then
		emu:setKeys(0)
		-- Flee succeeded: back in overworld.
		if isCheckpointSatisfied("firered_overworld_ready") then
			debugLog("frame=" .. tostring(emu:currentFrame()) .. " flee succeeded; returning to overworld")
			persistentState.canSkipLoadstate = true
			completeWorker(worker.fleeEncountered)
			return
		end
		-- Faint detected: HP is 0.
		local hp = readPlayerHp(worker.gameId, worker.partySlot)
		if hp ~= nil and hp == 0 then
			debugLog("frame=" .. tostring(emu:currentFrame()) .. " flee: player fainted; soft resetting")
			worker.stage = "flee_soft_reset"
			return
		end
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			-- Flee timed out (Pokemon with high Speed blocked escape).
			worker.fleeAttempts = worker.fleeAttempts + 1
			debugLog(
				"frame=" .. tostring(emu:currentFrame()) ..
				" flee attempt " .. tostring(worker.fleeAttempts) .. " timed out"
			)
			if worker.fleeAttempts >= worker.maxFleeAttempts then
				debugLog("frame=" .. tostring(emu:currentFrame()) .. " max flee attempts reached; soft resetting")
				worker.stage = "flee_soft_reset"
				return
			end
			-- Wait for "Can't escape!" message to clear, then retry.
			worker.stage = "flee_retry_wait"
			worker.stageFramesRemaining = 300  -- timeout; checkpoint exits early
		end
		return
	end

	if worker.stage == "flee_retry_wait" then
		-- Wait for "Can't escape!" + enemy turn to resolve and next action menu to appear.
		-- Cursor remembers RUN position between turns in the same battle.
		-- firered_battle_action_ready fires when gBattleMainFunc==0x08014054.
		emu:setKeys(0)
		if isCheckpointSatisfied("firered_battle_action_ready") then
			worker.stage = "flee_a_press"
			worker.stageFramesRemaining = 3
			return
		end
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			debugLog("frame=" .. tostring(emu:currentFrame()) .. " flee_retry_wait: checkpoint timed out, proceeding")
			worker.stage = "flee_a_press"
			worker.stageFramesRemaining = 3
		end
		return
	end

	-- Soft reset recovery: entered when the player faints or flee retries are exhausted.
	-- Calls emu:reset(), swaps the action queue to the shared FireRed menu-navigation sequence
	-- (title → main menu → overworld), and sets recoveryMode so that when actions complete
	-- completeWorker is called instead of reading the enemy party.
	if worker.stage == "flee_soft_reset" then
		emu:setKeys(0)
		debugLog("frame=" .. tostring(emu:currentFrame()) .. " soft reset: calling emu:reset()")
		emu:reset()
		local recoveryActions = {}
		FireredUtils.appendFireRedMenuSequence(recoveryActions)
		-- Stability wait: tap_until firered_overworld_ready may fire on a transient callback
		-- during the Continue loading sequence. 180 frames (3s) ensures the overworld is fully
		-- settled before completeWorker fires and the next attempt's walk_until begins checking.
		FireredUtils.appendAction(recoveryActions, "wait", "", {}, 180, 1)
		worker.actions = recoveryActions
		worker.actionIndex = 1
		worker.repeatIndex = 0
		worker.recoveryMode = true
		worker.stage = "next_action"
		return
	end

	-- Catch stages: entered after a shiny encounter when catch is enabled.
	-- Battle action menu grid: [FIGHT][BAG] / [POKEMON][RUN]. Cursor starts at FIGHT.
	-- BAG = Right once from FIGHT. Bag pocket cursor remembers last-used pocket between openings.

	if worker.stage == "catch_text_wait" then
		-- Wait for "A wild X appeared!" text. Same timing as flee: firered_battle_intro_ready
		-- fires at ~frame 269 of the battle intro. 300-frame hard timeout fallback.
		emu:setKeys(0)
		if isCheckpointSatisfied("firered_battle_intro_ready") then
			debugLog("frame=" .. tostring(emu:currentFrame()) .. " catch_text_wait: intro_ready satisfied")
			worker.stage = "catch_text_buffer"
			worker.stageFramesRemaining = 30
			return
		end
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			debugLog("frame=" .. tostring(emu:currentFrame()) .. " catch_text_wait: timed out, proceeding")
			worker.stage = "catch_text_dismiss"
			worker.stageFramesRemaining = 8
		end
		return
	end

	if worker.stage == "catch_text_buffer" then
		-- Fixed cushion after firered_battle_intro_ready fires, before pressing A.
		emu:setKeys(0)
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			worker.stage = "catch_text_dismiss"
			worker.stageFramesRemaining = 8
		end
		return
	end

	if worker.stage == "catch_text_dismiss" then
		-- Press A to dismiss the "A wild X appeared!" dialog.
		emu:setKeys(BUTTON_BITS["A"])
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			emu:setKeys(0)
			worker.stage = "catch_menu_wait"
			worker.stageFramesRemaining = 600
		end
		return
	end

	if worker.stage == "catch_menu_wait" then
		-- Wait for battle action menu (firered_battle_action_ready). 600-frame timeout fallback.
		emu:setKeys(0)
		if isCheckpointSatisfied("firered_battle_action_ready") then
			debugLog("frame=" .. tostring(emu:currentFrame()) .. " catch_menu_wait: action_ready satisfied")
			worker.stage = "catch_menu_buffer"
			worker.stageFramesRemaining = 45
			return
		end
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			debugLog("frame=" .. tostring(emu:currentFrame()) .. " catch_menu_wait: timed out, proceeding")
			worker.stage = "catch_nav_to_bag"
			worker.stageFramesRemaining = 8
		end
		return
	end

	if worker.stage == "catch_menu_buffer" then
		-- Fixed cushion after action menu is ready, before navigating.
		emu:setKeys(0)
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			worker.stage = "catch_nav_to_bag"
			worker.stageFramesRemaining = 8
		end
		return
	end

	if worker.stage == "catch_nav_to_bag" then
		-- Press Right from FIGHT cursor to reach BAG.
		emu:setKeys(BUTTON_BITS["Right"])
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			emu:setKeys(0)
			worker.stage = "catch_nav_to_bag_gap"
			worker.stageFramesRemaining = 8
		end
		return
	end

	if worker.stage == "catch_nav_to_bag_gap" then
		emu:setKeys(0)
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			worker.stage = "catch_open_bag"
			worker.stageFramesRemaining = 8
		end
		return
	end

	if worker.stage == "catch_open_bag" then
		-- Press A to open the bag (or re-open on retry; cursor is already on BAG).
		emu:setKeys(BUTTON_BITS["A"])
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			emu:setKeys(0)
			worker.stage = "catch_bag_open_wait"
			worker.stageFramesRemaining = 60
		end
		return
	end

	if worker.stage == "catch_bag_open_wait" then
		-- Fixed wait for bag to fully open, then route to pocket nav or slot normalize.
		-- Always normalize cursor to Cancel before navigating Up — handles both fresh opens
		-- (cursor saved in gSaveBlock1 at last position) and retries where the slot index
		-- may have shifted because a ball type ran out and a fallback type is now in use.
		emu:setKeys(0)
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			if worker.catchPocketNavPresses > 0 then
				worker.catchPocketNavRemaining = worker.catchPocketNavPresses
				worker.catchPocketNavPhase = "press"
				worker.stage = "catch_pocket_nav"
				worker.stageFramesRemaining = 8
			else
				worker.catchSlotNavRemaining = POKEBALLS_POCKET_SLOTS + 1
				worker.catchNavPhase = "press"
				worker.stage = "catch_slot_normalize"
				worker.stageFramesRemaining = 8
			end
		end
		return
	end

	if worker.stage == "catch_pocket_nav" then
		-- Navigate to PokeBalls pocket by pressing Right (looped with press+gap phases).
		if worker.catchPocketNavPhase == "press" then
			emu:setKeys(BUTTON_BITS["Right"])
			worker.stageFramesRemaining = worker.stageFramesRemaining - 1
			if worker.stageFramesRemaining <= 0 then
				emu:setKeys(0)
				worker.catchPocketNavRemaining = worker.catchPocketNavRemaining - 1
				worker.catchPocketNavPhase = "gap"
				worker.stageFramesRemaining = 8
			end
		else
			emu:setKeys(0)
			worker.stageFramesRemaining = worker.stageFramesRemaining - 1
			if worker.stageFramesRemaining <= 0 then
				if worker.catchPocketNavRemaining > 0 then
					worker.catchPocketNavPhase = "press"
					worker.stageFramesRemaining = 8
				else
					-- Pocket nav done; normalize slot cursor to Cancel before navigating Up.
					worker.catchSlotNavRemaining = POKEBALLS_POCKET_SLOTS + 1
					worker.catchNavPhase = "press"
					worker.stage = "catch_slot_normalize"
					worker.stageFramesRemaining = 8
				end
			end
		end
		return
	end

	if worker.stage == "catch_slot_normalize" then
		-- Press Down (POKEBALLS_POCKET_SLOTS+1) times to normalize cursor to Cancel.
		-- In-battle bag item list does not wrap; extra Down presses stay at Cancel.
		-- Handles saves where the bag cursor was preserved at the last-thrown ball.
		if worker.catchNavPhase == "press" then
			emu:setKeys(BUTTON_BITS["Down"])
			worker.stageFramesRemaining = worker.stageFramesRemaining - 1
			if worker.stageFramesRemaining <= 0 then
				emu:setKeys(0)
				worker.catchSlotNavRemaining = worker.catchSlotNavRemaining - 1
				worker.catchNavPhase = "gap"
				worker.stageFramesRemaining = 8
			end
		else
			emu:setKeys(0)
			worker.stageFramesRemaining = worker.stageFramesRemaining - 1
			if worker.stageFramesRemaining <= 0 then
				if worker.catchSlotNavRemaining > 0 then
					worker.catchNavPhase = "press"
					worker.stageFramesRemaining = 8
				else
					-- Cursor at Cancel; navigate Up to target ball.
					if worker.catchSlotNavOffset > 0 then
						worker.catchSlotNavRemaining = worker.catchSlotNavOffset
						worker.catchNavPhase = "press"
						worker.stage = "catch_slot_nav"
						worker.stageFramesRemaining = 8
					else
						worker.stage = "catch_select_ball"
						worker.stageFramesRemaining = 8
					end
				end
			end
		end
		return
	end

	if worker.stage == "catch_slot_nav" then
		-- Navigate Up from Cancel to the target ball slot (press+gap loop).
		-- In-battle bag cursor starts at Cancel; each Up press moves one slot toward the top.
		if worker.catchNavPhase == "press" then
			emu:setKeys(BUTTON_BITS["Up"])
			worker.stageFramesRemaining = worker.stageFramesRemaining - 1
			if worker.stageFramesRemaining <= 0 then
				emu:setKeys(0)
				worker.catchSlotNavRemaining = worker.catchSlotNavRemaining - 1
				worker.catchNavPhase = "gap"
				worker.stageFramesRemaining = 8
			end
		else
			emu:setKeys(0)
			worker.stageFramesRemaining = worker.stageFramesRemaining - 1
			if worker.stageFramesRemaining <= 0 then
				if worker.catchSlotNavRemaining > 0 then
					worker.catchNavPhase = "press"
					worker.stageFramesRemaining = 8
				else
					worker.stage = "catch_select_ball"
					worker.stageFramesRemaining = 8
				end
			end
		end
		return
	end

	if worker.stage == "catch_select_ball" then
		-- Press A to highlight the ball (opens the "Use <Ball>? YES / NO" confirmation screen).
		emu:setKeys(BUTTON_BITS["A"])
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			emu:setKeys(0)
			-- Wait for the YES/NO confirmation screen to appear before pressing A again.
			worker.stage = "catch_confirm_buffer"
			worker.stageFramesRemaining = 30
		end
		return
	end

	if worker.stage == "catch_confirm_buffer" then
		-- Fixed wait for "Use <Ball>? YES / NO" screen to appear after selecting the ball.
		emu:setKeys(0)
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			worker.stage = "catch_confirm_yes"
			worker.stageFramesRemaining = 8
		end
		return
	end

	if worker.stage == "catch_confirm_yes" then
		-- Press A to confirm YES on the "Use <Ball>?" screen. Cursor defaults to YES (top).
		emu:setKeys(BUTTON_BITS["A"])
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			emu:setKeys(0)
			worker.catchThrows = worker.catchThrows + 1
			worker.stage = "catch_throw_wait"
			worker.stageFramesRemaining = 600
		end
		return
	end

	if worker.stage == "catch_throw_wait" then
		-- Wait for throw result message (firered_battle_message_ready). 600-frame timeout.
		-- TODO: replace with firered_catch_bag_ready when confirmed via probe pass.
		emu:setKeys(0)
		if isCheckpointSatisfied("firered_battle_message_ready") then
			debugLog("frame=" .. tostring(emu:currentFrame()) .. " catch_throw_wait: message_ready satisfied")
			worker.stage = "catch_throw_buffer"
			worker.stageFramesRemaining = 30
			return
		end
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			debugLog("frame=" .. tostring(emu:currentFrame()) .. " catch_throw_wait: timed out, proceeding")
			worker.stage = "catch_throw_dismiss"
			worker.stageFramesRemaining = 8
		end
		return
	end

	if worker.stage == "catch_throw_buffer" then
		-- Fixed cushion after message_ready fires before pressing A.
		emu:setKeys(0)
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			worker.stage = "catch_throw_dismiss"
			worker.stageFramesRemaining = 8
		end
		return
	end

	if worker.stage == "catch_throw_dismiss" then
		-- Press A to dismiss "Gotcha!" or "Oh no! Broke free!".
		emu:setKeys(BUTTON_BITS["A"])
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			emu:setKeys(0)
			worker.stage = "catch_post_dismiss_wait"
			worker.stageFramesRemaining = 60
			worker.stageCatchBTapFrame = 0
		end
		return
	end

	if worker.stage == "catch_post_dismiss_wait" then
		-- Check outcome: overworld = caught, action menu = broke free, timeout = catch animation still running.
		emu:setKeys(0)
		if isCheckpointSatisfied("firered_overworld_ready") then
			debugLog("frame=" .. tostring(emu:currentFrame()) .. " catch succeeded; back in overworld")
			worker.stage = "catch_overworld_settle"
			worker.stageFramesRemaining = 60
			return
		end
		if isCheckpointSatisfied("firered_battle_action_ready") then
			debugLog("frame=" .. tostring(emu:currentFrame()) .. " catch broke free; action menu ready")
			worker.stage = "catch_broke_free"
			return
		end
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			-- Timeout: likely in catch animation; switch to B-tap loop to dismiss screens.
			debugLog("frame=" .. tostring(emu:currentFrame()) .. " catch_post_dismiss_wait: timeout; entering dismiss flow")
			worker.stage = "catch_dismiss_caught_flow"
			worker.stageFramesRemaining = 1800
			worker.stageCatchBTapFrame = emu:currentFrame()
		end
		return
	end

	if worker.stage == "catch_dismiss_caught_flow" then
		-- Tap B every 30 frames until overworld (caught) or action menu (broke free + wild attacked).
		if isCheckpointSatisfied("firered_overworld_ready") then
			debugLog("frame=" .. tostring(emu:currentFrame()) .. " catch succeeded (dismiss flow)")
			worker.stage = "catch_overworld_settle"
			worker.stageFramesRemaining = 60
			return
		end
		if isCheckpointSatisfied("firered_battle_action_ready") then
			debugLog("frame=" .. tostring(emu:currentFrame()) .. " catch broke free (dismiss flow); action menu ready")
			worker.stage = "catch_broke_free"
			return
		end
		-- Faint edge case: if HP drops to 0, complete as failed catch.
		local hp = readPlayerHp(worker.gameId, worker.partySlot)
		if hp ~= nil and hp == 0 then
			debugLog("frame=" .. tostring(emu:currentFrame()) .. " catch: player fainted during catch; failing")
			completeWorkerCatch(worker.catchEncountered, false, worker.catchThrows, worker.catchBallId)
			return
		end
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			failWorker("catch_dismiss_caught_flow: timed out waiting for overworld after catch")
			return
		end
		local currentFrame = emu:currentFrame()
		if currentFrame >= worker.stageCatchBTapFrame then
			emu:setKeys(BUTTON_BITS["B"])
			worker.stageCatchBTapFrame = currentFrame + 30
		else
			emu:setKeys(0)
		end
		return
	end

	if worker.stage == "catch_overworld_settle" then
		-- Fixed settle wait after catching; complete the attempt.
		emu:setKeys(0)
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			debugLog("frame=" .. tostring(emu:currentFrame()) .. " catch settled; completing attempt")
			completeWorkerCatch(worker.catchEncountered, true, worker.catchThrows, worker.catchBallId)
		end
		return
	end

	if worker.stage == "catch_broke_free" then
		-- Ball broke free. Check if we should retry or give up.
		-- catchThrows was already incremented in catch_select_ball.
		if worker.catchThrows >= worker.catchMaxThrows then
			debugLog("frame=" .. tostring(emu:currentFrame()) .. " catch: max throws reached; giving up")
			completeWorkerCatch(worker.catchEncountered, false, worker.catchThrows, worker.catchBallId)
			return
		end
		-- Re-find preferred ball (inventory may have changed; slot order shifts when a type runs out).
		local slotIndex, ballId, upPresses = findPreferredBall(worker.gameId, worker.catchPreferredBalls)
		if slotIndex == nil then
			debugLog("frame=" .. tostring(emu:currentFrame()) .. " catch: no balls remaining; giving up")
			completeWorkerCatch(worker.catchEncountered, false, worker.catchThrows, worker.catchBallId)
			return
		end
		worker.catchBallSlot = slotIndex
		worker.catchBallId = ballId
		-- Always normalize cursor to Cancel then nav up; slot index may have shifted if the
		-- previous ball type ran out and a fallback type is now selected.
		worker.catchPocketNavPresses = 0
		worker.catchSlotNavOffset = upPresses
		-- Action menu cursor stays on BAG; press A again to re-open bag.
		debugLog(
			"frame=" .. tostring(emu:currentFrame()) ..
			" catch broke free; retrying" ..
			" throw=" .. tostring(worker.catchThrows) ..
			" ballId=" .. tostring(ballId) ..
			" slot=" .. tostring(slotIndex)
		)
		worker.stage = "catch_retry_menu_buffer"
		worker.stageFramesRemaining = 30
		return
	end

	if worker.stage == "catch_retry_menu_buffer" then
		-- Brief buffer before re-opening the bag after a broke-free.
		emu:setKeys(0)
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			worker.stage = "catch_open_bag"
			worker.stageFramesRemaining = 8
		end
		return
	end

	if worker.stage == "press" then
		emu:setKeys(worker.stageMask)
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			emu:setKeys(0)
			finishActionRepeat()
		end
		return
	end
end

local function receiveCommand()
	if client == nil then
		return
	end
	while true do
		local payload, err = client:receive(2048)
		if payload then
			clientBuffer = clientBuffer .. payload
			while true do
				local newlineIndex = string.find(clientBuffer, "\n", 1, true)
				if not newlineIndex then
					break
				end
				local line = trim(string.sub(clientBuffer, 1, newlineIndex - 1))
				clientBuffer = string.sub(clientBuffer, newlineIndex + 1)
				if line ~= "" then
					local parts = parseLine(line)
					local command = parts[1]
					local payloadMap = parseKV(parts)
					workerLog(
						"receiveCommand socket=" .. tostring(client) ..
						" command=" .. tostring(command) ..
						" worker_active=" .. tostring(worker ~= nil)
					)
					if command == "ATTEMPT" then
						if worker ~= nil then
							sendResult({
								"status=error",
								"message=Worker is busy.",
							})
						else
							initializeWorker(payloadMap)
						end
					elseif command == "PING" then
						sendResult({
							"status=ok",
							"message=pong",
						})
					else
						sendResult({
							"status=error",
							"message=Unknown command.",
						})
					end
				end
			end
		else
			if err ~= socket.ERRORS.AGAIN then
				workerLog("receiveCommand socket=" .. tostring(client) .. " err=" .. tostring(err))
				closeClient()
				return
			end
			return
		end
	end
end

local function onFrame()
	if server == nil then
		if client ~= nil then
			workerLog("server missing while client is attached; closing stale client before rebind")
			closeClient()
		end
		beginServer()
	end
	if client ~= nil then
		local ok, receiveErr = pcall(receiveCommand)
		if not ok then
			workerLog("receiveCommand exception=" .. tostring(receiveErr))
			sendResult({
				"status=error",
				"message=receiveCommand exception: " .. string.gsub(tostring(receiveErr), "[\t\r\n]", " "),
			})
		end
	end
	local ok, frameErr = pcall(processWorkerFrame)
	if not ok then
		workerLog("processWorkerFrame exception=" .. tostring(frameErr))
		if worker then
			failWorker(tostring(frameErr))
		end
	end
end

beginServer()
callbacks:add("frame", onFrame)

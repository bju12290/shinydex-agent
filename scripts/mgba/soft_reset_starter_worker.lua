local _src = debug.getinfo(1, "S").source:gsub("^@", "")
local _dir = _src:match("^(.*[/\\])") or ""
local FireredUtils = dofile(_dir .. "firered_utils.lua")

local server = nil
local client = nil
local clientBuffer = ""
local worker = nil
local LOG_PREFIX = "[ShinyDexWorker] "
-- Persists across attempts within the same session. homeTileX/Y is captured once from
-- the savestate on attempt 1 and reused for all subsequent drift corrections.
local persistentState = {
	homeTileX = nil,
	homeTileY = nil,
}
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

local PROFILES = {
	pokemon_firered_us = { partyAddress = 0x02024284, partyCountAddress = 0x02024029 },
	pokemon_leafgreen_us = { partyAddress = 0x02024284, partyCountAddress = 0x02024029 },
	pokemon_emerald_us = { partyAddress = 0x020244EC, partyCountAddress = 0x020244E9 },
	pokemon_ruby_us = { partyAddress = 0x03004360, partyCountAddress = 0x03004350 },
	pokemon_sapphire_us = { partyAddress = 0x03004360, partyCountAddress = 0x03004350 }
}

local RUNTIME_PROFILES = {
	pokemon_firered_us = {
		gMainHint = 0x030030F0,
		gTasksHint = 0x03005090,
		iwramStart = 0x03000000,
		iwramEnd = 0x03008000,
		taskCount = 16,
		taskSize = 40,
		-- gSaveBlock1Ptr: IWRAM pointer to gSaveBlock1. pos.x (u16) at +0, pos.y (u16) at +2.
		-- Verified 0x03005008 via probe-pos (2026-03-10).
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

local appendAction = FireredUtils.appendAction
local appendTapUntilAction = FireredUtils.appendTapUntilAction
local appendFireRedMenuSequence = FireredUtils.appendFireRedMenuSequence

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

local function expandActions(rawActions, jitterFrames, softResetIncludesMenuSequence, gameId, hourHandFrames)
	local actions = {}
	for _, action in ipairs(rawActions) do
		if action.kind == "soft_reset" then
			appendAction(actions, "reset", "", {}, 1, 1)
			if softResetIncludesMenuSequence then
				if gameId == "pokemon_firered_us" then
					-- hourHandFrames: deterministic wait before title A-press (shifts TM0 → seed).
					-- jitterFrames: random per-stage waits after the title press.
					appendFireRedMenuSequence(actions, hourHandFrames, jitterFrames)
				else
					raiseError(
						"soft_reset action with menu sequence is currently implemented only for pokemon_firered_us."
					)
				end
			else
				if jitterFrames > 0 then
					appendAction(actions, "wait", "", {}, jitterFrames, 1)
				end
			end
		else
			if action.kind == "wait_until" then
				appendWaitUntilAction(actions, action.checkpoint, action.durationFrames, action.repeatCount)
			else
				appendAction(actions, action.kind, action.button, action.buttons, action.durationFrames, action.repeatCount)
			end
		end
	end
	return actions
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
	if checkpoint == "party_slot_ready" then
		local profile = PROFILES[worker.gameId]
		if not profile then
			raiseError("Unsupported game_id " .. tostring(worker.gameId))
		end
		local partyCount = emu:read8(profile.partyCountAddress)
		return partyCount >= worker.partySlot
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
		-- Fallback for revision/probe drift: callback gate still allows progression.
		return true
	end
	if checkpoint == "firered_soft_reset_copyright_ready" then
		-- Backward-compatible alias.
		return isCheckpointSatisfied("firered_intro_input_ready")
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
		-- Fallback for revision/probe drift: callback gate still allows progression.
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
		-- Fallback for revision/probe drift: callback gate still allows progression.
		return true
	end
	if checkpoint == "firered_overworld_ready" then
		return matchesRuntimeState(0x080565C8, nil)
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
	server = socket.bind("127.0.0.1", 8765)
	if not server then
		console:error("ShinyDex soft reset worker failed to bind to 127.0.0.1:8765")
		return
	end
	server:listen(0)
	server:add("received", function()
		if client ~= nil then
			return
		end
		local accepted, err = server:accept()
		if err or not accepted then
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
	console:log("ShinyDex soft reset worker listening on 127.0.0.1:8765")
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

local function readPartyPokemon(gameId, slot)
	local profile = PROFILES[gameId]
	if not profile then
		raiseError("Unsupported game_id " .. gameId)
	end
	local partyCount = emu:read8(profile.partyCountAddress)
	if partyCount < slot then
		raiseError("Party slot " .. slot .. " is unavailable; current party count is " .. partyCount .. ".")
	end

	local address = profile.partyAddress + (slot - 1) * PARTY_MON_SIZE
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

local function initializeWorker(payload)
	local jitterFrames = tonumber(payload.jitter_frames) or 0
	local softResetIncludesMenuSequence = payload.soft_reset_includes_menu_sequence == "1"
	if softResetIncludesMenuSequence and payload.game_id ~= "pokemon_firered_us" then
		raiseError(
			"soft_reset action with menu sequence is currently implemented only for pokemon_firered_us."
		)
	end
	-- Seed math.random from the current frame (pre-reset) combined with the attempt
	-- number. The frame counter is not reset until emu:reset() fires later in the
	-- action sequence, so emu:currentFrame() here reflects accumulated wall-clock
	-- variation (Python RTT, processing time) and differs between attempts. This
	-- ensures appendFireRedMenuSequence's per-stage math.random(0, jitterFrames)
	-- calls produce independent values across attempts and across stages.
	if jitterFrames > 0 then
		math.randomseed(emu:currentFrame() + (tonumber(payload.attempt) or 0) * 31337)
	end
	local hourHandFrames = tonumber(payload.hour_hand_frames) or 0
	local prePartyWaitFrames = tonumber(payload.pre_party_wait_frames) or 0
	local rawActions = parseActions(payload.actions or "")
	local actions = expandActions(
		rawActions,
		jitterFrames,
		softResetIncludesMenuSequence,
		payload.game_id,
		hourHandFrames
	)
	-- Minute-hand sweep: N Left→Up turn pairs in the overworld before party selection.
	-- Gen 3 calls Random() on every player direction change (turn-encounter check fires
	-- regardless of tile type; result is just discarded on non-grass tiles). Each pair
	-- produces exactly 2 Random() advances, giving 2N deterministic LCG steps that
	-- shift gRngValue before the starter PID is generated. Player ends facing Up (same
	-- as savestate starting direction). Idle waiting was discarded because Gen 3's LCG
	-- only advances via explicit Random() calls, not by the passage of frames.
	if prePartyWaitFrames > 0 then
		-- Wait for the overworld to become fully interactive after the B-press that
		-- dismisses the journal/transition. Without this buffer the tap inputs fire
		-- during the fade-in and are swallowed before player control is restored.
		appendAction(actions, "wait", "", {}, 180, 1)
		-- 4-frame gap is the empirically verified minimum between directional inputs.
		-- Anything less chains them into a walk command instead of two separate turns.
		for _ = 1, prePartyWaitFrames do
			appendAction(actions, "tap", "Left", {}, 2, 1)
			appendAction(actions, "wait", "", {}, 4, 1)
			appendAction(actions, "tap", "Up", {}, 2, 1)
			appendAction(actions, "wait", "", {}, 4, 1)
		end
	end
	worker = {
		attempt = tonumber(payload.attempt) or 0,
		gameId = payload.game_id,
		partySlot = tonumber(payload.party_slot) or 1,
		jitterFrames = jitterFrames,
		autoAdvanceUntilParty = payload.auto_advance_until_party == "1",
		partyReadyTapIntervalFrames = tonumber(payload.party_ready_tap_interval_frames) or 8,
		partyReadyTimeoutFrames = tonumber(payload.party_ready_timeout_frames) or 600,
		statePath = payload.state_path or "",
		-- Drift correction: enabled whenever turn pairs were injected.
		-- post_turn_check fires after all actions complete, reads the player tile, and
		-- walks back to homeTile if the position shifted during the rotation sequence.
		turnDriftCheckEnabled = prePartyWaitFrames > 0,
		stageCorrectionDir = nil,
		stageCorrectionTileFrames = 0,
		stageCorrectionFramesTotal = 0,
		actions = actions,
		actionIndex = 1,
		repeatIndex = 0,
		stage = "prepare",
		stageFramesRemaining = 0,
		stageMask = 0,
		stageCheckpoint = nil,
		stageTapIntervalFrames = 0,
		stageNextTapFrame = 0,
		partyStartFrame = 0,
		nextPartyTapFrame = 0,
		lastPartyLogFrame = nil,
		lastRuntimeAddressesKey = nil,
		lastRuntimeSnapshotKey = nil,
		debugLogging = payload.debug_logging == "1",
	}
	workerLog(
		"initializeWorker attempt=" .. tostring(worker.attempt) ..
		" jitter=" .. tostring(worker.jitterFrames) ..
		" partySlot=" .. tostring(worker.partySlot) ..
		" actions=" .. tostring(#worker.actions) ..
		" autoAdvance=" .. tostring(worker.autoAdvanceUntilParty)
	)
	if worker.debugLogging then
		for index, action in ipairs(worker.actions) do
			debugLog("expandedAction[" .. tostring(index) .. "] " .. formatAction(action))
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

local function completeWorker(observed, jitterFrames)
	local attempt = worker and worker.attempt or 0
	workerLog(
		"completeWorker attempt=" .. tostring(attempt) ..
		" pid=" .. tostring(observed.pid) ..
		" species=" .. tostring(observed.species) ..
		" shiny=" .. (observed.isShiny and "1" or "0") ..
		" jitter=" .. tostring(jitterFrames)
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
		"jitter_frames=" .. jitterFrames,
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
end

local function startNextAction()
	if not worker then
		return
	end
	local action = worker.actions[worker.actionIndex]
	if not action then
		if worker.turnDriftCheckEnabled then
			debugLog("frame=" .. tostring(emu:currentFrame()) .. " actions complete; entering post_turn_check")
			worker.stage = "post_turn_check"
			worker.stageCorrectionFramesTotal = 0
		elseif worker.autoAdvanceUntilParty then
			debugLog(
				"frame=" .. tostring(emu:currentFrame()) ..
				" entering party_wait timeout=" .. tostring(worker.partyReadyTimeoutFrames) ..
				" tap_interval=" .. tostring(worker.partyReadyTapIntervalFrames)
			)
			worker.stage = "party_wait"
			worker.partyStartFrame = emu:currentFrame()
			worker.nextPartyTapFrame = worker.partyStartFrame
			worker.lastPartyLogFrame = worker.partyStartFrame
			worker.stageFramesRemaining = 0
			worker.stageMask = 0
		else
			debugLog("frame=" .. tostring(emu:currentFrame()) .. " actions complete; reading party immediately")
			local observed = readPartyPokemon(worker.gameId, worker.partySlot)
			completeWorker(observed, worker.jitterFrames)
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
	if action.kind == "reset" then
		advanceActionState(action)
		emu:setKeys(0)
		debugLog("frame=" .. tostring(emu:currentFrame()) .. " emu:reset()")
		emu:reset()
	elseif action.kind == "wait" then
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
		if worker.statePath ~= "" then
			debugLog("frame=" .. tostring(emu:currentFrame()) .. " loadStateFile path=" .. tostring(worker.statePath))
			emu:loadStateFile(worker.statePath)
			-- Capture home tile from the savestate (authoritative position).
			-- Only done once per session; subsequent attempts reuse this value.
			if persistentState.homeTileX == nil then
				local px, py = readPlayerTilePos(worker.gameId)
				if px ~= nil then
					persistentState.homeTileX = px
					persistentState.homeTileY = py
					debugLog("prepare: captured home tile x=" .. px .. " y=" .. py)
				end
			end
		end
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
			debugLog(
				"frame=" .. tostring(emu:currentFrame()) ..
				" wait complete action[" .. tostring(worker.actionIndex) .. "]"
			)
			finishActionRepeat()
		end
		return
	end

	if worker.stage == "wait_until" then
		emu:setKeys(0)
		if isCheckpointSatisfied(worker.stageCheckpoint) then
			debugLog(
				"frame=" .. tostring(emu:currentFrame()) ..
				" wait_until satisfied action[" .. tostring(worker.actionIndex) .. "] checkpoint=" ..
				tostring(worker.stageCheckpoint)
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
				" tap_until satisfied action[" .. tostring(worker.actionIndex) .. "] checkpoint=" ..
				tostring(worker.stageCheckpoint)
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
			debugLog(
				"frame=" .. tostring(currentFrame) ..
				" tap_until press checkpoint=" .. tostring(worker.stageCheckpoint)
			)
			worker.stage = "tap_until_tap"
			worker.stageTapIntervalFrames = 2
			worker.stageNextTapFrame = currentFrame + worker.actions[worker.actionIndex].tapIntervalFrames + math.random(0, worker.jitterFrames)
		end
		return
	end

	if worker.stage == "press" then
		emu:setKeys(worker.stageMask)
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			emu:setKeys(0)
			debugLog(
				"frame=" .. tostring(emu:currentFrame()) ..
				" press complete action[" .. tostring(worker.actionIndex) .. "] mask=" ..
				tostring(worker.stageMask)
			)
			finishActionRepeat()
		end
		return
	end

	if worker.stage == "post_turn_check" then
		emu:setKeys(0)
		local tile = { x = persistentState.homeTileX, y = persistentState.homeTileY }
		if tile.x == nil then
			-- Home tile not captured (no savestate on this run); skip correction.
			debugLog("post_turn_check: home tile unknown, skipping correction")
			worker.stage = "post_turn_face_up"
			worker.stageFramesRemaining = 2
			return
		end
		local px, py = readPlayerTilePos(worker.gameId)
		if px == nil then
			debugLog("post_turn_check: position unreadable, skipping correction")
			worker.stage = "post_turn_face_up"
			worker.stageFramesRemaining = 2
			return
		end
		if px == tile.x and py == tile.y then
			debugLog(
				"frame=" .. tostring(emu:currentFrame()) ..
				" post_turn_check: on home tile px=" .. px .. " py=" .. py
			)
			worker.stage = "post_turn_face_up"
			worker.stageFramesRemaining = 2
			return
		end
		-- Drift detected — walk back toward home tile (X axis first, then Y).
		if worker.stageCorrectionFramesTotal >= 300 then
			failWorker(
				"post_turn drift correction exceeded 300 frames" ..
				" (home=" .. tile.x .. "," .. tile.y ..
				" px=" .. px .. " py=" .. py .. ")"
			)
			return
		end
		local corrDir
		if px < tile.x then corrDir = "Right"
		elseif px > tile.x then corrDir = "Left"
		elseif py < tile.y then corrDir = "Down"
		else corrDir = "Up" end
		debugLog(
			"frame=" .. tostring(emu:currentFrame()) ..
			" post_turn_check: drift detected corrDir=" .. corrDir ..
			" px=" .. px .. " py=" .. py ..
			" totalCorrFrames=" .. worker.stageCorrectionFramesTotal
		)
		worker.stageCorrectionDir = corrDir
		worker.stageCorrectionTileFrames = 8  -- one tile at run speed (B held)
		worker.stage = "post_turn_correct"
		return
	end

	if worker.stage == "post_turn_correct" then
		local dirBit = BUTTON_BITS[worker.stageCorrectionDir] or 0
		local bBit = BUTTON_BITS["B"]
		emu:setKeys(dirBit | bBit)
		worker.stageCorrectionTileFrames = worker.stageCorrectionTileFrames - 1
		worker.stageCorrectionFramesTotal = worker.stageCorrectionFramesTotal + 1
		if worker.stageCorrectionTileFrames <= 0 then
			emu:setKeys(0)
			worker.stage = "post_turn_check"
		end
		return
	end

	if worker.stage == "post_turn_face_up" then
		-- Tap Up to ensure the player is facing the pokeball before party pickup.
		emu:setKeys(BUTTON_BITS["Up"])
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			emu:setKeys(0)
			debugLog("frame=" .. tostring(emu:currentFrame()) .. " post_turn_face_up: done")
			if worker.autoAdvanceUntilParty then
				debugLog(
					"frame=" .. tostring(emu:currentFrame()) ..
					" entering party_wait timeout=" .. tostring(worker.partyReadyTimeoutFrames) ..
					" tap_interval=" .. tostring(worker.partyReadyTapIntervalFrames)
				)
				worker.stage = "party_wait"
				worker.partyStartFrame = emu:currentFrame()
				worker.nextPartyTapFrame = worker.partyStartFrame
				worker.lastPartyLogFrame = worker.partyStartFrame
				worker.stageFramesRemaining = 0
				worker.stageMask = 0
			else
				local observed = readPartyPokemon(worker.gameId, worker.partySlot)
				completeWorker(observed, worker.jitterFrames)
			end
		end
		return
	end

	if worker.stage == "party_tap" then
		emu:setKeys(worker.stageMask)
		worker.stageFramesRemaining = worker.stageFramesRemaining - 1
		if worker.stageFramesRemaining <= 0 then
			emu:setKeys(0)
			debugLog("frame=" .. tostring(emu:currentFrame()) .. " party tap complete")
			worker.stage = "party_wait"
			worker.stageFramesRemaining = 0
			worker.stageMask = 0
		end
		return
	end

	if worker.stage == "party_wait" then
		emu:setKeys(0)
		local profile = PROFILES[worker.gameId]
		if not profile then
			failWorker("Unsupported game_id " .. tostring(worker.gameId))
			return
		end
		local partyCount = emu:read8(profile.partyCountAddress)
		if partyCount >= worker.partySlot then
			debugLog(
				"frame=" .. tostring(emu:currentFrame()) ..
				" party ready count=" .. tostring(partyCount) ..
				" slot=" .. tostring(worker.partySlot)
			)
			local observed = readPartyPokemon(worker.gameId, worker.partySlot)
			completeWorker(observed, worker.jitterFrames)
			return
		end

		local currentFrame = emu:currentFrame()
		if worker.lastPartyLogFrame == nil or (currentFrame - worker.lastPartyLogFrame) >= 60 then
			debugLog(
				"frame=" .. tostring(currentFrame) ..
				" party_wait count=" .. tostring(partyCount) ..
				" elapsed=" .. tostring(currentFrame - worker.partyStartFrame)
			)
			worker.lastPartyLogFrame = currentFrame
		end
		if currentFrame - worker.partyStartFrame >= worker.partyReadyTimeoutFrames then
			failWorker(
				"Party slot " .. worker.partySlot .. " was not populated within " ..
				worker.partyReadyTimeoutFrames .. " frames."
			)
			return
		end
		if currentFrame >= worker.nextPartyTapFrame then
			debugLog("frame=" .. tostring(currentFrame) .. " starting party tap")
			worker.stage = "party_tap"
			worker.stageFramesRemaining = 2
			worker.stageMask = BUTTON_BITS.A
			worker.nextPartyTapFrame = currentFrame + worker.partyReadyTapIntervalFrames + math.random(0, worker.jitterFrames)
		end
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

-- pointer_probe.lua
-- Memory pointer discovery utility for ShinyDex mGBA workers.
-- Committed to scripts/dev/ as a permanent dev tool.
--
-- MODES
--   "monitor"  (default when loaded standalone)
--     Logs every callback2/task-set change with frame number.
--     L+R chord captures a labeled MARK_N snapshot.
--     Human-friendly; no TCP needed.
--
--   "server"   (set PROBE_MODE = "server" or controlled via TCP)
--     Listens on port 8767. Accepts a PROBE command from Python.
--     Runs the method's route_actions to trigger an encounter, then
--     drives the flee sequence, sampling callback2 at each timing
--     boundary. After NUM_PASSES passes, returns a structured
--     RESULT with stability data and proposed Lua stubs.
--
-- PROBE command protocol (server mode):
--   Request:  PROBE\tgame_id=X\tstate_path=X\tpasses=N\troute_actions=...\n
--   Samples:  SAMPLE\tpass=N\tname=X\tcb2=0xHEX\ttask=0xHEX\n  (sent per boundary)
--   Result:   RESULT\tstatus=ok\tpasses=N\tnames=N1,N2\tN1_cb2=0xHEX\tN1_task=0xHEX\tN1_stable=1\t...\n
--   Error:    RESULT\tstatus=error\tmessage=X\n
--
-- Port: 8767  (8765=soft_reset_starter, 8766=random_encounter, 8767=pointer_probe)
--
-- USAGE (agent workflow):
--   shinydex dev-restart --config agent.yaml \
--     --lua-script scripts/mgba/mGBASocketServer.lua \
--     --lua-script scripts/dev/pointer_probe.lua \
--     --lua-worker-port 8767
--   shinydex probe-pointers --config agent.yaml --passes 3

-- ---- Configuration (for monitor mode when loaded standalone) ----

local PROBE_MODE = "server"    -- "monitor" or "server"
local MONITOR_GAME_ID = "pokemon_firered_us"  -- used only in monitor mode

-- ---- Constants ----

local LOG_PREFIX = "[probe] "
local PROBE_PORT = 8767

local BUTTON_BITS = {
    A=1, B=2, Select=4, Start=8, Right=16, Left=32, Up=64, Down=128, R=256, L=512
}

-- Flee stages: name, kind, frames, button (if press), sample_after
-- These mirror the flee stages in random_encounter_worker.lua exactly.
-- Samples are taken at the moment each timer expires (before the next button press).
local FLEE_STAGES = {
    { name="flee_text_wait",    kind="wait",  frames=300, sample="battle_intro_ready", bmfLog=true },
    { name="flee_text_dismiss", kind="press", frames=8,   button="A" },
    { name="flee_menu_wait",    kind="wait",  frames=180, sample="battle_action_ready" },
    { name="flee_nav_down",     kind="press", frames=8,   button="Down" },
    { name="flee_nav_gap1",     kind="wait",  frames=8 },
    { name="flee_nav_right",    kind="press", frames=8,   button="Right" },
    { name="flee_nav_gap2",     kind="wait",  frames=8 },
    { name="flee_a_press",      kind="press", frames=8,   button="A" },
    { name="flee_result_wait",  kind="wait",  frames=60,  sample="battle_message_ready" },
    { name="flee_result_dismiss", kind="press", frames=8, button="A" },
    -- flee_overworld_wait: wait_until firered_overworld_ready (max 600f)
}

-- IWRAM scan range for battle function pointer discovery.
-- COMMON section starts at 0x030030E0 per ld_script.ld; scan from there to end of IWRAM.
-- (0x030030E0 = immediately after gTasks/gMain region; gBattleMainFunc lives in COMMON.)
local IWRAM_SCAN_START = 0x030030E0
local IWRAM_SCAN_END   = 0x03007FFC   -- last 4-byte-aligned address in IWRAM

-- ---- Runtime profiles (same structure as random_encounter_worker.lua) ----

local RUNTIME_PROFILES = {
    pokemon_firered_us = {
        gMainHint  = 0x030030F0,
        gTasksHint = 0x03005090,
        iwramStart = 0x03000000,
        iwramEnd   = 0x03008000,
        taskCount  = 16,
        taskSize   = 40,
        -- gBattleMainFunc: discovered via pointer_probe.lua IWRAM scan (2026-03-07).
        gBattleMainFuncAddr = 0x03004F84,
        -- gSaveBlock1Ptr: IWRAM pointer to gSaveBlock1. pos.x (u16) at +0, pos.y (u16) at +2.
        -- Verified 0x03005008 via probe-pos (2026-03-10).
        gSaveBlock1Ptr = 0x03005008,
    },
}

-- ---- Helpers ----

local function probeLog(msg)
    console:log(LOG_PREFIX .. tostring(msg))
end

local function fmtHex(v)
    if v == nil then return "nil" end
    return string.format("0x%08X", v)
end

local function normalizePointer(v)
    if v == nil then return nil end
    if v >= 0x08000000 and v < 0x0A000000 then
        return v & 0xFFFFFFFE
    end
    return v
end

local function isCodePointer(v)
    local n = normalizePointer(v)
    return n ~= nil and n >= 0x08000000 and n < 0x0A000000
end

local function isValidLink(v, taskCount)
    return v == 0xFE or v == 0xFF or v < taskCount
end

-- Read the current gBattleMainFunc pointer value (normalized). Returns nil if not supported.
local function readBmf(gameId)
    local profile = RUNTIME_PROFILES[gameId]
    if profile == nil or profile.gBattleMainFuncAddr == nil then return nil end
    return normalizePointer(emu:read32(profile.gBattleMainFuncAddr))
end

local function trim(s)
    return (s:gsub("^%s+", ""):gsub("%s+$", ""))
end

local function buttonMask(name)
    return name and BUTTON_BITS[name] or 0
end

-- ---- Runtime resolution ----

local resolvedRuntimes = {}

local function scoreTaskArray(baseAddr, profile)
    local activeCount, headCount, score = 0, 0, 0
    for i = 0, profile.taskCount - 1 do
        local addr = baseAddr + i * profile.taskSize
        local func   = normalizePointer(emu:read32(addr))
        local active = emu:read8(addr + 4)
        local prev   = emu:read8(addr + 5)
        local next   = emu:read8(addr + 6)
        local prio   = emu:read8(addr + 7)
        if not isCodePointer(func) then return nil end
        if active > 1 then return nil end
        if not isValidLink(prev, profile.taskCount) or not isValidLink(next, profile.taskCount) then return nil end
        if active == 1 then
            activeCount = activeCount + 1; score = score + 6
            if prev == 0xFE then headCount = headCount + 1; score = score + 3 end
            if next == 0xFF then score = score + 2 end
            if prio ~= 0xFF then score = score + 1 end
        else
            score = score + 1
            if prio == 0xFF then score = score + 1 end
        end
    end
    if activeCount == 0 or headCount ~= 1 then return nil end
    return score
end

local function scoreMain(baseAddr)
    local nonZero, score = 0, 0
    for _, off in ipairs({0x000,0x004,0x008,0x00C,0x010,0x014,0x018}) do
        local v = normalizePointer(emu:read32(baseAddr + off))
        if v ~= 0 then
            if not isCodePointer(v) then return nil end
            nonZero = nonZero + 1; score = score + 3
        end
    end
    if nonZero < 2 then return nil end
    for _, off in ipairs({0x028,0x02A,0x02C,0x02E,0x030,0x036}) do
        if emu:read16(baseAddr + off) > 0x03FF then return nil end
        score = score + 1
    end
    if emu:read16(baseAddr + 0x034) > 1 then return nil end
    score = score + 1
    if emu:read8(baseAddr + 0x438) > 32 or emu:read8(baseAddr + 0x439) > 0x07 then return nil end
    return score + 2
end

local function findBest(profile, scorer, hint, span)
    local bestAddr, bestScore = nil, nil
    if hint ~= nil then
        local s = scorer(hint, profile)
        if s ~= nil then bestAddr = hint; bestScore = s + 1000 end
    end
    for addr = profile.iwramStart, profile.iwramEnd - span, 4 do
        local s = scorer(addr, profile)
        if s ~= nil and (bestScore == nil or s > bestScore) then bestAddr = addr; bestScore = s end
    end
    return bestAddr
end

local function resolveRuntime(gameId)
    if resolvedRuntimes[gameId] then return resolvedRuntimes[gameId] end
    local profile = RUNTIME_PROFILES[gameId]
    if profile == nil then
        probeLog("ERROR: no RUNTIME_PROFILES entry for game_id=" .. tostring(gameId))
        return nil
    end
    local gTasksAddr = findBest(profile, scoreTaskArray, profile.gTasksHint, profile.taskCount * profile.taskSize)
    if gTasksAddr == nil then probeLog("ERROR: could not locate gTasks"); return nil end
    local gMainAddr = findBest(profile, function(a) return scoreMain(a) end, profile.gMainHint, 0x43C)
    if gMainAddr == nil then probeLog("ERROR: could not locate gMain"); return nil end
    local resolved = { gMainAddr=gMainAddr, gTasksAddr=gTasksAddr, taskCount=profile.taskCount, taskSize=profile.taskSize }
    resolvedRuntimes[gameId] = resolved
    probeLog("runtime resolved: gMain=" .. fmtHex(gMainAddr) .. " gTasks=" .. fmtHex(gTasksAddr))
    return resolved
end

local function readSnapshot(gameId)
    local rt = resolveRuntime(gameId)
    if rt == nil then return nil end
    local snap = {
        cb2         = normalizePointer(emu:read32(rt.gMainAddr + 4)),
        mainState   = emu:read8(rt.gMainAddr + 0x438),   -- gMain.state — sub-state byte
        mainFlags   = emu:read8(rt.gMainAddr + 0x439),   -- gMain.flags
        activeTasks = {},
    }
    for i = 0, rt.taskCount - 1 do
        local addr = rt.gTasksAddr + i * rt.taskSize
        if emu:read8(addr + 4) ~= 0 then
            table.insert(snap.activeTasks, {
                slot = i,
                func = normalizePointer(emu:read32(addr)),
                d0   = emu:read16(addr + 8),
                d1   = emu:read16(addr + 10),
            })
        end
    end
    return snap
end

local function snapshotKey(snap)
    if snap == nil then return "nil" end
    local parts = {}
    for _, t in ipairs(snap.activeTasks) do
        table.insert(parts, t.slot .. ":" .. fmtHex(t.func))
    end
    return fmtHex(snap.cb2) .. "|ms=" .. tostring(snap.mainState) .. "|" .. table.concat(parts, ",")
end

local function fmtSnapshot(snap)
    if snap == nil then return "nil" end
    local tp = {}
    for _, t in ipairs(snap.activeTasks) do
        table.insert(tp, t.slot .. ":" .. fmtHex(t.func) .. "(d0=" .. t.d0 .. ",d1=" .. t.d1 .. ")")
    end
    return "cb2=" .. fmtHex(snap.cb2) ..
        " mainState=" .. tostring(snap.mainState) ..
        " mainFlags=" .. tostring(snap.mainFlags) ..
        " tasks=[" .. table.concat(tp, ", ") .. "]"
end

-- ---- IWRAM scan ----
-- Scan the COMMON region of IWRAM and return a table of {addr → normalized ROM pointer}
-- for every 4-byte slot that contains a valid code pointer.
-- Used to discover gBattleMainFunc and any other battle-phase function pointers.
local function scanIwramPointers()
    local results = {}
    for addr = IWRAM_SCAN_START, IWRAM_SCAN_END, 4 do
        local raw = emu:read32(addr)
        local v = normalizePointer(raw)
        if v ~= nil and isCodePointer(v) then
            results[addr] = v
        end
    end
    return results
end

-- Diff two IWRAM scans; return sorted list of {addr, v1, v2} for slots that changed.
local function diffIwramScans(s1, s2)
    local seen = {}
    local diffs = {}
    for a, v in pairs(s1) do seen[a] = true end
    for a, v in pairs(s2) do seen[a] = true end
    for a, _ in pairs(seen) do
        local v1 = s1[a]
        local v2 = s2[a]
        if v1 ~= v2 then
            table.insert(diffs, { addr=a, v1=v1, v2=v2 })
        end
    end
    table.sort(diffs, function(x, y) return x.addr < y.addr end)
    return diffs
end

-- Given per-stage scan tables (name → list of scan snapshots across passes),
-- return a list of IWRAM addresses that consistently differ between two named stages.
-- "Consistently" = differs in every pass.
local function findStableDiffs(scans, nameA, nameB, numPasses)
    local snapsA = scans[nameA] or {}
    local snapsB = scans[nameB] or {}
    local n = math.min(#snapsA, #snapsB, numPasses)
    if n == 0 then return {} end
    -- Candidates: addresses that differ in pass 1
    local candidates = {}
    local diffs1 = diffIwramScans(snapsA[1], snapsB[1])
    for _, d in ipairs(diffs1) do candidates[d.addr] = true end
    -- Filter: must also differ in every other pass
    for i = 2, n do
        local diffsI = diffIwramScans(snapsA[i], snapsB[i])
        local diffSet = {}
        for _, d in ipairs(diffsI) do diffSet[d.addr] = true end
        for addr, _ in pairs(candidates) do
            if not diffSet[addr] then candidates[addr] = nil end
        end
    end
    local result = {}
    for addr, _ in pairs(candidates) do table.insert(result, addr) end
    table.sort(result)
    return result
end

-- ---- Checkpoint evaluation ----

local function checkpointSatisfied(gameId, name)
    local snap = readSnapshot(gameId)
    if snap == nil then return false end
    if name == "firered_overworld_ready" then
        return snap.cb2 == normalizePointer(0x080565C8)
    end
    if name == "firered_in_wild_battle" then
        return snap.cb2 ~= normalizePointer(0x080565C8)
    end
    probeLog("WARNING: unknown checkpoint: " .. tostring(name))
    return false
end

-- ---- Action parser (same encoding as random_encounter_worker.lua) ----

local function parseActions(value)
    local actions = {}
    if value == nil or value == "" then return actions end
    for encodedAction in string.gmatch(value, "([^;]+)") do
        local fields = {}
        local fi = 1
        for token in string.gmatch(encodedAction .. ",", "([^,]*),") do
            fields[fi] = token; fi = fi + 1
        end
        local buttons = {}
        if fields[3] ~= nil and fields[3] ~= "" then
            for button in string.gmatch(fields[3], "([^+]+)") do
                table.insert(buttons, button)
            end
        end
        table.insert(actions, {
            kind            = fields[1],
            button          = fields[2],
            buttons         = buttons,
            checkpoint      = (fields[4] ~= "" and fields[4]) or nil,
            durationFrames  = tonumber(fields[5]) or 0,
            repeatCount     = tonumber(fields[6]) or 1,
            tapIntervalFrames = tonumber(fields[7]) or 20,
        })
    end
    return actions
end

-- ========== MONITOR MODE ==========

local monitorState = { lastKey=nil, markCount=0, gameId=MONITOR_GAME_ID }

local function monitorFrame()
    local snap = readSnapshot(monitorState.gameId)
    if snap == nil then return end
    local key = snapshotKey(snap)
    if key ~= monitorState.lastKey then
        monitorState.lastKey = key
        probeLog("frame=" .. emu:currentFrame() .. " " .. fmtSnapshot(snap))
    end
    local keys = emu:getKeys()
    if (keys & BUTTON_BITS["L"]) ~= 0 and (keys & BUTTON_BITS["R"]) ~= 0 then
        monitorState.markCount = monitorState.markCount + 1
        probeLog("MARK_" .. monitorState.markCount .. " frame=" .. emu:currentFrame() .. " " .. fmtSnapshot(snap))
    end
end

-- ========== SERVER MODE ==========

local server = nil
local client = nil
local clientBuffer = ""

-- Active probe state
local probe = nil   -- nil when idle

local function sendLine(line)
    if client == nil then return end
    client:send(line .. "\n")
end

local function sendSample(pass, name, snap)
    local taskHex = (snap.activeTasks[1] and fmtHex(snap.activeTasks[1].func)) or "none"
    probeLog("SAMPLE pass=" .. pass .. " name=" .. name .. " " .. fmtSnapshot(snap))
    sendLine(
        "SAMPLE\tpass=" .. pass ..
        "\tname=" .. name ..
        "\tcb2=" .. fmtHex(snap.cb2) ..
        "\ttask=" .. taskHex ..
        "\tmain_state=" .. tostring(snap.mainState) ..
        "\tmain_flags=" .. tostring(snap.mainFlags)
    )
end

local function sendScanDiff(addr, name_a, val_a, name_b, val_b)
    sendLine(
        "SCAN_DIFF\taddr=" .. fmtHex(addr) ..
        "\tname_a=" .. name_a .. "\tval_a=" .. fmtHex(val_a) ..
        "\tname_b=" .. name_b .. "\tval_b=" .. fmtHex(val_b)
    )
end

local function emitScanDiffs(allScans, numPasses)
    -- For each consecutive pair of sample points, find addresses that consistently
    -- hold different ROM pointers. Emit a SCAN_DIFF line per stable difference.
    local stagePairs = {
        { "battle_intro_ready", "battle_action_ready" },
        { "battle_action_ready", "battle_message_ready" },
    }
    for _, pair in ipairs(stagePairs) do
        local nameA, nameB = pair[1], pair[2]
        local stableAddrs = findStableDiffs(allScans, nameA, nameB, numPasses)
        for _, addr in ipairs(stableAddrs) do
            local snapsA = allScans[nameA] or {}
            local snapsB = allScans[nameB] or {}
            local valA = snapsA[1] and snapsA[1][addr]
            local valB = snapsB[1] and snapsB[1][addr]
            if valA ~= nil and valB ~= nil then
                sendScanDiff(addr, nameA, valA, nameB, valB)
                probeLog(
                    "SCAN_DIFF addr=" .. fmtHex(addr) ..
                    " " .. nameA .. "=" .. fmtHex(valA) ..
                    " -> " .. nameB .. "=" .. fmtHex(valB)
                )
            end
        end
    end
end

local function sendResult(fields)
    local parts = { "RESULT" }
    for _, f in ipairs(fields) do table.insert(parts, f) end
    local line = table.concat(parts, "\t")
    probeLog("sendResult -> " .. line)
    sendLine(line)
end

local function sendError(message)
    sendResult({ "status=error", "message=" .. string.gsub(tostring(message), "[\t\r\n]", " ") })
end

local function closeClient()
    if client ~= nil then client:close() end
    client = nil
    clientBuffer = ""
    probe = nil
end

-- ---- Stability analysis ----

-- allSamples: name → list of {cb2, task, mainState, mainFlags}
local function analyzeStability(allSamples, sampleNames)
    local result = {}
    for _, name in ipairs(sampleNames) do
        local snaps = allSamples[name] or {}
        if #snaps == 0 then
            result[name] = { stable=false, cb2=nil, task=nil, mainState=nil, mainFlags=nil }
        else
            local first = snaps[1]
            local stable = true
            for i = 2, #snaps do
                local s = snaps[i]
                if s.cb2 ~= first.cb2 or s.task ~= first.task or
                   s.mainState ~= first.mainState or s.mainFlags ~= first.mainFlags then
                    stable = false; break
                end
            end
            result[name] = {
                stable     = stable,
                cb2        = first.cb2,
                task       = first.task,
                mainState  = first.mainState,
                mainFlags  = first.mainFlags,
            }
        end
    end
    return result
end

local SAMPLE_NAMES = { "battle_intro_ready", "battle_action_ready", "battle_message_ready" }

local function buildResultFields(stability, passes)
    local fields = {
        "status=ok",
        "passes=" .. tostring(passes),
        "names=" .. table.concat(SAMPLE_NAMES, ","),
    }
    for _, name in ipairs(SAMPLE_NAMES) do
        local s = stability[name]
        table.insert(fields, name .. "_cb2="        .. (s.cb2       and fmtHex(s.cb2) or "none"))
        table.insert(fields, name .. "_task="       .. (s.task      and fmtHex(s.task) or "none"))
        table.insert(fields, name .. "_main_state=" .. (s.mainState ~= nil and tostring(s.mainState) or "none"))
        table.insert(fields, name .. "_main_flags=" .. (s.mainFlags ~= nil and tostring(s.mainFlags) or "none"))
        table.insert(fields, name .. "_stable="     .. (s.stable and "1" or "0"))
    end
    return fields
end

-- ---- Probe state machine ----

local function initProbe(payload)
    local routeActions = parseActions(payload.route_actions)
    if #routeActions == 0 then
        sendError("route_actions is required and must include at least one walk_until action")
        return
    end
    probe = {
        gameId      = payload.game_id or "pokemon_firered_us",
        statePath   = payload.state_path or "",
        passes      = tonumber(payload.passes) or 3,
        pass        = 0,
        stage       = "prepare",
        framesLeft  = 0,
        stageMask   = 0,
        walkDirIndex  = 1,
        walkFramesHeld = 0,
        -- route_actions state
        routeActions  = routeActions,
        actionIndex   = 1,
        -- flee stage index (into FLEE_STAGES)
        fleeStageIndex = 0,
        -- samples collected this pass
        allSamples  = {},
        -- IWRAM scan: per-stage list of scan snapshots (addr → ptr) across passes
        scanIwram   = payload.scan_iwram == "1",
        allScans    = {},
        -- count of retry attempts for current pass (flee blocked)
        fleeRetryCount = 0,
        maxFleeRetries = 5,
        -- BMF intro transition logging (enabled by sample_bmf_intro=1)
        bmfLogEnabled    = payload.sample_bmf_intro == "1",
        introBmfLast     = nil,
        introFrameOffset = 0,
    }
    for _, name in ipairs(SAMPLE_NAMES) do
        probe.allSamples[name] = {}
        probe.allScans[name] = {}
    end
    probeLog(
        "probe initialized: game_id=" .. probe.gameId ..
        " passes=" .. probe.passes ..
        " scan_iwram=" .. tostring(probe.scanIwram) ..
        " state_path=" .. probe.statePath
    )
end

local function advanceProbeStage(newStage, framesLeft, mask)
    probe.stage = newStage
    probe.framesLeft = framesLeft or 0
    probe.stageMask = mask or 0
end

local function startFleeStage(index)
    probe.fleeStageIndex = index
    if index == 1 then
        -- Reset per-pass BMF intro tracking at the start of each flee sequence.
        probe.introBmfLast    = nil
        probe.introFrameOffset = 0
    end
    if index > #FLEE_STAGES then
        -- All flee stages done. Now wait for overworld.
        advanceProbeStage("overworld_wait", 600)
        return
    end
    local stage = FLEE_STAGES[index]
    probe.stage = "flee_stage"
    probe.framesLeft = stage.frames
    probe.stageMask = (stage.kind == "press") and buttonMask(stage.button) or 0
end

local function startNextPass()
    probe.pass = probe.pass + 1
    probe.actionIndex = 1
    probe.walkDirIndex = 1
    probe.walkFramesHeld = 0
    probe.fleeRetryCount = 0
    -- Load savestate.
    if probe.statePath ~= "" then
        emu:loadStateFile(probe.statePath)
    end
    emu:setKeys(0)
    -- Wait for overworld to be ready before starting route_actions.
    advanceProbeStage("prepare_wait", 1800)  -- up to 30s for state to load
    probeLog("pass=" .. probe.pass .. " started")
end

local function processProbeFrame()
    if probe == nil then return end

    if probe.stage == "prepare_wait" then
        emu:setKeys(0)
        if checkpointSatisfied(probe.gameId, "firered_overworld_ready") then
            probeLog("pass=" .. probe.pass .. " overworld ready, starting route_actions")
            advanceProbeStage("route_action")
            return
        end
        probe.framesLeft = probe.framesLeft - 1
        if probe.framesLeft <= 0 then
            sendError("Overworld not ready after state load (pass=" .. probe.pass .. ")")
            probe = nil
        end
        return
    end

    if probe.stage == "route_action" then
        local action = probe.routeActions[probe.actionIndex]
        if action == nil then
            sendError("route_actions completed without triggering firered_in_wild_battle")
            probe = nil
            return
        end
        -- Check for encounter trigger first.
        if action.kind == "walk_until" and checkpointSatisfied(probe.gameId, action.checkpoint or "firered_in_wild_battle") then
            emu:setKeys(0)
            probeLog("pass=" .. probe.pass .. " encounter triggered, starting flee sequence")
            startFleeStage(1)
            return
        end
        -- Run the action.
        if action.kind == "walk_until" then
            probe.framesLeft = (probe.framesLeft > 0) and probe.framesLeft or action.durationFrames
            probe.framesLeft = probe.framesLeft - 1
            if probe.framesLeft <= 0 then
                sendError("walk_until timed out waiting for " .. tostring(action.checkpoint))
                probe = nil
                return
            end
            local dirs = action.buttons
            local dirBit = BUTTON_BITS[dirs[probe.walkDirIndex] or ""] or 0
            emu:setKeys(dirBit | BUTTON_BITS["B"])
            probe.walkFramesHeld = probe.walkFramesHeld + 1
            if probe.walkFramesHeld >= (action.tapIntervalFrames > 0 and action.tapIntervalFrames or 20) then
                probe.walkDirIndex = (probe.walkDirIndex % math.max(1, #dirs)) + 1
                probe.walkFramesHeld = 0
            end
        else
            -- Other action kinds (wait, press, etc.) — simplified handling.
            probe.framesLeft = (probe.framesLeft > 0) and probe.framesLeft or action.durationFrames
            if action.kind == "press" then
                emu:setKeys(buttonMask(action.button))
            else
                emu:setKeys(0)
            end
            probe.framesLeft = probe.framesLeft - 1
            if probe.framesLeft <= 0 then
                emu:setKeys(0)
                probe.actionIndex = probe.actionIndex + 1
                probe.framesLeft = 0
            end
        end
        return
    end

    if probe.stage == "flee_stage" then
        local fleeStage = FLEE_STAGES[probe.fleeStageIndex]
        if fleeStage == nil then
            startFleeStage(#FLEE_STAGES + 1)
            return
        end
        if fleeStage.kind == "wait" then
            emu:setKeys(0)
        else
            emu:setKeys(probe.stageMask)
        end
        -- Per-frame BMF transition logging during the intro window.
        if probe.bmfLogEnabled and fleeStage.bmfLog then
            local bmf = readBmf(probe.gameId)
            -- Always count frames so frame_offset is the actual frame number within the window.
            probe.introFrameOffset = probe.introFrameOffset + 1
            if bmf ~= nil and bmf ~= probe.introBmfLast then
                probe.introBmfLast = bmf
                local tline = "BMF_INTRO_TRANS	pass=" .. probe.pass ..
                    "	frame=" .. probe.introFrameOffset ..
                    "	bmf=" .. fmtHex(bmf)
                probeLog(tline)
                sendLine(tline)
            end
        end
        probe.framesLeft = probe.framesLeft - 1
        if probe.framesLeft <= 0 then
            emu:setKeys(0)
            -- Sample if this stage has a sample point.
            if fleeStage.sample then
                local snap = readSnapshot(probe.gameId)
                if snap ~= nil then
                    sendSample(probe.pass, fleeStage.sample, snap)
                    if probe.allSamples[fleeStage.sample] then
                        table.insert(probe.allSamples[fleeStage.sample], {
                            cb2        = snap.cb2,
                            task       = snap.activeTasks[1] and snap.activeTasks[1].func,
                            mainState  = snap.mainState,
                            mainFlags  = snap.mainFlags,
                        })
                    end
                    if probe.scanIwram and probe.allScans[fleeStage.sample] then
                        table.insert(probe.allScans[fleeStage.sample], scanIwramPointers())
                    end
                end
            end
            startFleeStage(probe.fleeStageIndex + 1)
        end
        return
    end

    if probe.stage == "overworld_wait" then
        emu:setKeys(0)
        if checkpointSatisfied(probe.gameId, "firered_overworld_ready") then
            probeLog("pass=" .. probe.pass .. " flee succeeded, overworld reached")
            if probe.pass >= probe.passes then
                -- All passes done. Analyze and send result.
                local stability = analyzeStability(probe.allSamples, SAMPLE_NAMES)
                if probe.scanIwram then
                    emitScanDiffs(probe.allScans, probe.passes)
                end
                sendResult(buildResultFields(stability, probe.passes))
                probe = nil
            else
                startNextPass()
            end
            return
        end
        probe.framesLeft = probe.framesLeft - 1
        if probe.framesLeft <= 0 then
            -- Flee was blocked (Can't escape). Retry this pass.
            probe.fleeRetryCount = probe.fleeRetryCount + 1
            probeLog("pass=" .. probe.pass .. " flee blocked, retry=" .. probe.fleeRetryCount)
            if probe.fleeRetryCount >= probe.maxFleeRetries then
                -- Give up on this encounter; reload state and retry the pass.
                probeLog("pass=" .. probe.pass .. " max flee retries reached; reloading state")
                probe.fleeRetryCount = 0
                startNextPass()
                return
            end
            -- Retry flee: wait a bit then press A on RUN again.
            startFleeStage(#FLEE_STAGES)  -- go back to flee_a_press equivalent
        end
        return
    end
end

-- ---- TCP server ----

local function parseLine(line)
    local parts = {}
    for part in string.gmatch(line, "[^\t]+") do table.insert(parts, part) end
    return parts
end

local function parseKV(parts)
    local payload = {}
    for i = 2, #parts do
        local part = parts[i]
        local eq = string.find(part, "=", 1, true)
        if eq then payload[string.sub(part, 1, eq-1)] = string.sub(part, eq+1) end
    end
    return payload
end

local function receiveCommand()
    if client == nil then return end
    while true do
        local data, err = client:receive(4096)
        if data then
            clientBuffer = clientBuffer .. data
            while true do
                local nl = string.find(clientBuffer, "\n", 1, true)
                if not nl then break end
                local line = trim(string.sub(clientBuffer, 1, nl - 1))
                clientBuffer = string.sub(clientBuffer, nl + 1)
                if line ~= "" then
                    local parts = parseLine(line)
                    local command = parts[1]
                    local payload = parseKV(parts)
                    probeLog("command=" .. tostring(command) .. " probe_active=" .. tostring(probe ~= nil))
                    if command == "PROBE" then
                        if probe ~= nil then
                            sendError("Probe already running.")
                        else
                            initProbe(payload)
                            if probe ~= nil then
                                startNextPass()
                            end
                        end
                    elseif command == "PING" then
                        sendResult({ "status=ok", "message=pong" })
                    elseif command == "READ_POS" then
                        -- Read player tile coords via gSaveBlock1Ptr for the given game_id.
                        -- Returns: RESULT status=ok game_id=X save_block_ptr=0xHEX save_block_base=0xHEX x=N y=N
                        -- Returns: RESULT status=error message=... on failure (unknown game, null pointer).
                        local gameId = payload.game_id or "pokemon_firered_us"
                        local profile = RUNTIME_PROFILES[gameId]
                        if profile == nil or profile.gSaveBlock1Ptr == nil then
                            sendError("No gSaveBlock1Ptr defined for game_id=" .. tostring(gameId))
                        else
                            local ptrAddr = profile.gSaveBlock1Ptr
                            local base = emu:read32(ptrAddr)
                            if base == 0 then
                                sendError(
                                    "gSaveBlock1Ptr at " .. fmtHex(ptrAddr) ..
                                    " resolved to null — wrong address or not in overworld"
                                )
                            else
                                local x = emu:read16(base + 0)
                                local y = emu:read16(base + 2)
                                sendResult({
                                    "status=ok",
                                    "game_id=" .. gameId,
                                    "save_block_ptr=" .. fmtHex(ptrAddr),
                                    "save_block_base=" .. fmtHex(base),
                                    "x=" .. tostring(x),
                                    "y=" .. tostring(y),
                                })
                            end
                        end
                    else
                        sendError("Unknown command: " .. tostring(command))
                    end
                end
            end
        else
            if err ~= socket.ERRORS.AGAIN then
                probeLog("client error=" .. tostring(err) .. "; closing")
                closeClient()
                return
            end
            return
        end
    end
end

local function beginServer()
    if server ~= nil then return end
    server = socket.bind("127.0.0.1", PROBE_PORT)
    if not server then
        probeLog("ERROR: failed to bind on port " .. PROBE_PORT)
        return
    end
    server:listen(1)
    server:add("received", function()
        local accepted, err = server:accept()
        if err or not accepted then return end
        if client ~= nil then accepted:close(); return end
        probeLog("client connected")
        client = accepted
        clientBuffer = ""
        client:add("received", function() end)
        client:add("error", function(e)
            if e ~= socket.ERRORS.AGAIN then closeClient() end
        end)
    end)
    probeLog("server listening on 127.0.0.1:" .. PROBE_PORT)
end

-- ========== FRAME DISPATCH ==========

local function onFrame()
    local ok, err = pcall(function()
        if PROBE_MODE == "monitor" then
            monitorFrame()
            return
        end
        -- Server mode.
        if server == nil then beginServer() end
        if client ~= nil then
            local ok2, err2 = pcall(receiveCommand)
            if not ok2 then
                probeLog("receiveCommand error: " .. tostring(err2))
                sendError("receiveCommand exception: " .. tostring(err2))
                closeClient()
            end
        end
        local ok3, err3 = pcall(processProbeFrame)
        if not ok3 then
            probeLog("processProbeFrame error: " .. tostring(err3))
            sendError("processProbeFrame exception: " .. tostring(err3))
            probe = nil
        end
    end)
    if not ok then
        probeLog("onFrame error: " .. tostring(err))
    end
end

-- ========== INIT ==========

if PROBE_MODE == "monitor" then
    probeLog("monitor mode — game_id=" .. MONITOR_GAME_ID .. " — watching all cb2/task changes")
    probeLog("  L+R chord = manual MARK snapshot")
else
    probeLog("server mode — will listen on 127.0.0.1:" .. PROBE_PORT .. " when frame loop starts")
end

callbacks:add("frame", onFrame)

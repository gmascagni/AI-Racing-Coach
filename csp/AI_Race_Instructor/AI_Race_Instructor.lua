-- AI Race Instructor CSP overlay v5.9.0
-- Universal 3D target racing line, track spline exporter, and adaptive telemetry HUD.
local APP_VERSION = '5.9.0'
local SPLINE_SCHEMA_VERSION = 1

local state, lastRead, readInterval = {}, -10, 0.033
local lineDistance, lineHeight = 240, 0.24
local KMH_TO_MPH = 0.621371
local ENABLE_GHOST_CAR = false -- Disabled to allow Assetto Corsa's native Hotlap ghost car to render without visual overlap
local localLineEnabled = true

local cachedStateFile = nil
local cachedStateDir = nil
local lastDirScan = -10

local lastStateSeq = -1
local lastSessionUid = ''
local lastStateTime = 0
local isStale = false

local nextCmdId = 0
local lastCmdSentId = 0
local pendingLineSyncCmdId = 0
local pendingLineSyncTime = 0

local lastKeyToggle = -10
local lastVoiceToggle = -10
local prevHotkeyDown = false
local lastL2Toggle = -10
local lastR2Toggle = -10
local prevL2 = false
local prevR2 = false

local lastStatusWrite = -10
local lastStatusTrackKey = ''
local lastStatusLineState = nil
local lastStatusDraw3dOk = nil
local lastAbsInAction = nil
local lastTcInAction = nil
local exportedSplineKey = ''
local splineExportPending = false
local lastSplineAttempt = -10
local cachedClosedKey = ''
local cachedIsClosed = true

local draw3dOk = true
local draw3dError = ''
local lastDraw3dError = ''
local quadSupported = true
local updateOk = true
local updateError = ''

-- 120-sample ring buffer for live 60 Hz Load Cell & Direct Drive trace widget
local TRACE_N = 120
local traceBrake = {}
local traceThrottle = {}
local traceSteer = {}
local traceTargetBrake = {}
local traceHead = 0
local traceCount = 0
local traceAccum = 0.0

local btnToggleLine = nil
local btnToggleVoice = nil
local btnToggleMic = nil
if ac and ac.ControlButton then
  local keyL = (ui and ui.KeyIndex and ui.KeyIndex.L) or 76
  pcall(function()
    btnToggleLine = ac.ControlButton('app.AI_Race_Instructor/Toggle Racing Line', {
      keyboard = { key = keyL, ctrl = true }
    })
    btnToggleVoice = ac.ControlButton('app.AI_Race_Instructor/Toggle Voice Coach', {})
    btnToggleMic = ac.ControlButton('app.AI_Race_Instructor/Toggle Live AI Mic', {})
  end)
end

local function trimStr(s)
  if s == nil then return '' end
  return (tostring(s):gsub('^%s+', ''):gsub('%s+$', ''))
end

local function normalizeLayout(layout)
  local l = trimStr(layout)
  if l == '' or l == 'nil' or l:lower() == 'default' then return '' end
  return l
end

local function buildTrackKey(trackId, layoutId)
  local t = trimStr(trackId)
  local l = normalizeLayout(layoutId)
  if t == '' then return '' end
  if l ~= '' then return t .. '__' .. l end
  return t
end

local function round2(v)
  return math.floor(v * 100 + 0.5) / 100
end

local function round3(v)
  return math.floor(v * 1000 + 0.5) / 1000
end

local function isFiniteNumber(v)
  return type(v) == 'number' and v == v and v > -1e12 and v < 1e12
end

local function isFiniteVec3(v)
  return v ~= nil and isFiniteNumber(v.x) and isFiniteNumber(v.y) and isFiniteNumber(v.z)
end

local function normalizeDir(dir)
  if not dir or dir == '' then return nil end
  return dir:gsub('\\', '/')
end

local function getCandidatePaths()
  local paths = {}
  if ac and ac.getFolder and ac.FolderID then
    local okExt, defaultFolder = pcall(ac.getFolder, ac.FolderID.ExtCfgState)
    if okExt and defaultFolder and #defaultFolder > 0 then
      table.insert(paths, normalizeDir(defaultFolder) .. '/lua/app/AI_Race_Instructor/state.json')
    end
    local okDoc, docs = pcall(ac.getFolder, ac.FolderID.Documents)
    if okDoc and docs and #docs > 0 then
      local docPath = normalizeDir(docs) .. '/Assetto Corsa/cfg/extension/state/lua/app/AI_Race_Instructor/state.json'
      if docPath ~= paths[1] then
        table.insert(paths, docPath)
      end
    end
  end
  return paths
end

local function extractDir(filePath)
  if not filePath then return nil end
  local dir = filePath:match('^(.*[/\\])')
  return dir
end

local function findStateFile(forceRescan)
  local now = ui.time()
  if not forceRescan and cachedStateFile and not isStale and io.fileExists(cachedStateFile) and (now - lastDirScan < 2.0) then
    return cachedStateFile
  end

  local candidates = getCandidatePaths()
  if forceRescan or not cachedStateFile or isStale or (now - lastDirScan >= 2.0) then
    lastDirScan = now
    local bestPath = nil
    local bestTs = -1
    local bestSeq = -1
    for _, p in ipairs(candidates) do
      if io.fileExists(p) then
        local raw = io.load(p)
        local ts, seq = -1, -1
        if raw and #raw > 0 then
          local ok, parsed = pcall(JSON.parse, raw)
          if ok and type(parsed) == 'table' then
            ts = tonumber(parsed.timestamp) or (io.lastWriteTime and tonumber(io.lastWriteTime(p))) or 0
            seq = tonumber(parsed.seq) or 0
          end
        end
        if not bestPath or ts > bestTs or (ts == bestTs and seq > bestSeq) then
          bestPath = p
          bestTs = ts
          bestSeq = seq
        end
      end
    end
    if bestPath then
      cachedStateFile = bestPath
      cachedStateDir = extractDir(bestPath)
      return cachedStateFile
    end
  end

  if cachedStateFile and io.fileExists(cachedStateFile) then
    cachedStateDir = extractDir(cachedStateFile)
    return cachedStateFile
  end
  if candidates[1] then
    cachedStateDir = extractDir(candidates[1])
    return candidates[1]
  end
  return nil
end

local function getStateDir()
  if cachedStateDir and #cachedStateDir > 0 then
    return cachedStateDir
  end
  local f = findStateFile(false)
  if f then
    cachedStateDir = extractDir(f)
    if cachedStateDir then return cachedStateDir end
  end
  local candidates = getCandidatePaths()
  return extractDir(candidates[1])
end

local function readState(force)
  local now = ui.time()
  if not force and (now - lastRead) < readInterval then return end
  lastRead = now

  local f = findStateFile(force)
  if not f or not io.fileExists(f) then
    if lastStateTime > 0 and (now - lastStateTime > 2.0) then
      isStale = true
    end
    return
  end

  local raw = io.load(f)
  if not raw or #raw == 0 then return end
  local ok, data = pcall(JSON.parse, raw)
  if ok and type(data) == 'table' then
    local uid = tostring(data.session_uid or '')
    local incomingSeq = tonumber(data.seq)
    local sessionChanged = (uid ~= '' and lastSessionUid ~= '' and uid ~= lastSessionUid)
    local firstSessionUid = (uid ~= '' and lastSessionUid == '')
    local seqReset = (incomingSeq ~= nil and lastStateSeq >= 0 and incomingSeq < lastStateSeq)
    local seqChanged = (incomingSeq == nil) or (incomingSeq ~= lastStateSeq)

    if sessionChanged or seqReset or seqChanged then
      if uid ~= '' then lastSessionUid = uid end
      if incomingSeq ~= nil then lastStateSeq = incomingSeq end
      if sessionChanged or seqReset then
        -- Python restarted while AC stayed open; re-verify spline & status availability
        lastStatusWrite = 0
        if firstSessionUid or sessionChanged then
          exportedSplineKey = ''
        end
      end
      lastStateTime = now
      isStale = false
      state = data

      if data.show_racing_line ~= nil then
        local ackId = tonumber(data.last_cmd_id) or 0
        if pendingLineSyncCmdId > 0 then
          if ackId >= pendingLineSyncCmdId or (now - pendingLineSyncTime > 1.5) then
            pendingLineSyncCmdId = 0
            localLineEnabled = (data.show_racing_line ~= false)
          end
        else
          localLineEnabled = (data.show_racing_line ~= false)
        end
      end
    end
  end

  if lastStateTime > 0 and (now - lastStateTime > 2.0) then
    isStale = true
  end
end

local function colorFor(s)
  if s=='red' then return rgbm(1.0,0.03,0.02,1) end
  if s=='yellow' then return rgbm(1.0,0.78,0.02,1) end
  return rgbm(0.03,1.0,0.12,1)
end

local function darkFor(s)
  if s=='red' then return rgbm(0.28,0.01,0.01,0.94) end
  if s=='yellow' then return rgbm(0.28,0.20,0.00,0.94) end
  return rgbm(0.01,0.25,0.03,0.94)
end

local function clampOrWrapProgress(rawP, closed)
  if not isFiniteNumber(rawP) then return nil end
  if closed then
    return (rawP % 1.0 + 1.0) % 1.0
  end
  if rawP < 0.0 or rawP > 0.9995 then return nil end
  return rawP
end

local function ensureFileDir(path)
  if io and io.createFileDir and path then
    pcall(io.createFileDir, path)
  end
end

local function isTrackClosedNow(sim)
  if not sim or (tonumber(sim.trackLengthM) or 0) < 1 then
    if state.is_closed ~= nil then return state.is_closed ~= false end
    return true
  end
  if ac.hasTrackSpline and not ac.hasTrackSpline() then
    if state.is_closed ~= nil then return state.is_closed ~= false end
    return true
  end
  local trackId = ac.getTrackID and ac.getTrackID() or ''
  local layoutId = ac.getTrackLayout and ac.getTrackLayout() or ''
  local trackLenM = math.max(tonumber(sim.trackLengthM) or 1, 1)
  local key = buildTrackKey(trackId, layoutId) .. '|' .. string.format('%.1f', trackLenM)
  if key == cachedClosedKey then
    return cachedIsClosed
  end

  local closed = true
  local measured = false
  if ac.trackProgressToWorldCoordinate then
    local ok0, p0 = pcall(ac.trackProgressToWorldCoordinate, 0.0)
    local endQ = math.max(0.95, 1.0 - 8.0 / trackLenM)
    local okEnd, pEnd = pcall(ac.trackProgressToWorldCoordinate, endQ)
    if ok0 and okEnd and isFiniteVec3(p0) and isFiniteVec3(pEnd) then
      local gap = (p0 - pEnd):length()
      closed = (gap < 25.0)
      measured = true
    end
  end
  if state.is_closed ~= nil and trackId == '' then
    closed = (state.is_closed ~= false)
  end
  if measured then
    cachedClosedKey = key
    cachedIsClosed = closed
  end
  return closed
end

local function getEffectiveTrackLengthM(sim)
  local stLen = tonumber(state.track_length_m) or 0
  local simLen = (sim and tonumber(sim.trackLengthM)) or 0
  if stLen > 10 then
    if simLen <= 10 or math.abs(stLen - simLen) / simLen < 0.1 then
      return stLen
    end
  end
  if simLen > 10 then return simLen end
  if stLen > 10 then return stLen end
  return math.max(simLen, stLen, 1)
end

local function getAnchorDeltaM(sim, p, closed)
  local anchorP = tonumber(state.anchor_progress)
  if not anchorP or not isFiniteNumber(anchorP) then return 0 end
  local stKey = trimStr(state.track_key)
  if stKey ~= '' and ac and ac.getTrackID then
    local liveKey = buildTrackKey(ac.getTrackID(), ac.getTrackLayout and ac.getTrackLayout() or '')
    if liveKey ~= '' and stKey ~= liveKey then return 0 end
  end
  local trackLenM = getEffectiveTrackLengthM(sim)
  local dp = p - anchorP
  if closed then
    if dp < -0.5 then dp = dp + 1.0 elseif dp > 0.5 then dp = dp - 1.0 end
  end
  local deltaM = dp * trackLenM
  if math.abs(deltaM) > 120.0 then return 0 end
  return deltaM
end

local function getTrackSides(q)
  local leftW, rightW = 5.0, 5.0
  if ac.getTrackAISplineSides then
    local ok, sides = pcall(ac.getTrackAISplineSides, q)
    if ok and sides then
      local lx = tonumber(sides.x) or 0
      local ry = tonumber(sides.y) or 0
      if lx > 1.2 and lx < 30.0 then leftW = lx end
      if ry > 1.2 and ry < 30.0 then rightW = ry end
    end
  end
  return leftW, rightW
end

local function lineColor(meters, delta_m)
  local effMeters = math.max(0, meters + (delta_m or 0))
  local segs = state.line_segments
  if type(segs) == 'table' and #segs > 0 then
    local idx = math.max(1, math.min(#segs, math.floor(effMeters / 4) + 1))
    local v = segs[idx]
    if type(v) == 'table' and v.color then return colorFor(v.color) end
  end

  local dist = tonumber(state.corner_distance) or 0
  local brake = tonumber(state.brake_distance) or 0
  local rem = dist - effMeters
  local delta = tonumber(state.speed_delta) or 0

  -- Overshoot condition: car inside braking zone carrying excess entry speed
  if dist > 0 and dist <= brake and delta > 5 and effMeters <= math.min(60, dist + 20) then
    return colorFor('red')
  end
  if rem < -8 then
    if delta > 14 then return colorFor('red') end
    if delta < -14 and effMeters <= 20 then return colorFor('yellow') end
    return colorFor('green')
  end
  if rem < 0 then
    if delta > 12 then return colorFor('red') end
    if delta > 5 then return colorFor('yellow') end
    return colorFor('green')
  end
  if rem <= brake then
    if dist <= brake then
      if delta > 5 then return colorFor('red') end
      if delta > 1 then return colorFor('yellow') end
      return colorFor('green')
    else
      return colorFor('red')
    end
  end
  if rem <= brake + 35 then return colorFor('yellow') end
  return colorFor('green')
end

local function getCarSpec(car)
  local carId = ''
  if ac.getCarID then
    local okId, cid = pcall(ac.getCarID, 0)
    if okId and cid then carId = trimStr(cid) end
  end
  if carId == '' and car and car.id then
    local okId, cid = pcall(car.id, car)
    if okId and cid then carId = trimStr(cid) end
  end

  local carName = ''
  if ac.getCarName then
    local okName, cname = pcall(ac.getCarName, 0, false)
    if okName and cname then carName = trimStr(cname) end
  end
  if carName == '' and car and car.name then
    local okName, cname = pcall(car.name, car)
    if okName and cname then carName = trimStr(cname) end
  end

  local tyreCompound = ''
  if car and car.tyresName then
    local okT, tn = pcall(car.tyresName, car)
    if okT and tn then tyreCompound = trimStr(tn) end
  end

  local optTemp = 0
  if car and car.wheels then
    local sumT, cntT = 0, 0
    for i = 0, 3 do
      local w = car.wheels[i]
      if w then
        local ot = tonumber(w.tyreOptimumTemperature) or 0
        if ot > 10 and ot < 200 then
          sumT = sumT + ot
          cntT = cntT + 1
        end
      end
    end
    if cntT > 0 then optTemp = round2(sumT / cntT) end
  end

  local physAvail = (car and car.physicsAvailable == true) or false
  local gearCount = (physAvail and tonumber(car.gearCount)) or 0
  local absModes = (physAvail and tonumber(car.absModes)) or 0
  local tcModes = (physAvail and tonumber(car.tractionControlModes)) or 0

  return {
    car_id = carId,
    car_name = carName,
    mass_kg = (car and tonumber(car.mass)) or 0,
    steer_lock_deg = (car and tonumber(car.steerLock)) or 0,
    aabb_w = (car and car.aabbSize and tonumber(car.aabbSize.x)) or 0,
    aabb_h = (car and car.aabbSize and tonumber(car.aabbSize.y)) or 0,
    aabb_l = (car and car.aabbSize and tonumber(car.aabbSize.z)) or 0,
    is_racing_car = (car and car.isRacingCar == true) or false,
    is_open_wheeler = (car and car.isOpenWheeler == true) or false,
    gear_count = gearCount,
    abs_modes = absModes,
    tc_modes = tcModes,
    tyre_compound = tyreCompound,
    tyre_opt_temp = optTemp,
    physics_available = physAvail
  }
end

local function collectLapSplits(sim)
  local splits = {}
  if not sim or not sim.lapSplits then return splits end
  local okCount, count = pcall(function() return #sim.lapSplits end)
  if not okCount or not count or count <= 0 then return splits end
  -- CSP FFI lapSplits uses 0-based indexing; support 1-based tables cleanly too
  local startIdx = (sim.lapSplits[0] ~= nil) and 0 or 1
  local endIdx = (startIdx == 0) and (count - 1) or count
  for i = startIdx, endIdx do
    local sp = tonumber(sim.lapSplits[i])
    if sp and sp > 0.0 and sp < 1.0 then
      table.insert(splits, math.floor(sp * 10000 + 0.5) / 10000)
    end
  end
  return splits
end

local function exportTrackSplineIfNeeded(sim)
  if splineExportPending then return end
  if not sim or (tonumber(sim.trackLengthM) or 0) < 10 then return end
  if ac.hasTrackSpline and not ac.hasTrackSpline() then return end
  if not ac.trackProgressToWorldCoordinate then return end

  local now = ui.time()
  local dir = getStateDir()
  if not dir or #dir == 0 then return end
  local splinePath = dir .. 'track_spline.json'

  local trackId = ac.getTrackID and trimStr(ac.getTrackID()) or ''
  local layoutId = ac.getTrackLayout and normalizeLayout(ac.getTrackLayout()) or ''
  local trackKey = buildTrackKey(trackId, layoutId)
  if trackKey == '' then return end

  local trackLenM = tonumber(sim.trackLengthM) or 0
  local key = trackKey .. '|' .. string.format('%.1f', trackLenM)
  if key == exportedSplineKey and io.fileExists(splinePath) then
    return
  end
  if (now - lastSplineAttempt) < 1.5 then return end
  lastSplineAttempt = now

  local closed = isTrackClosedNow(sim)
  local nSamples = math.max(120, math.min(6000, math.ceil(trackLenM / 4.0)))
  local points = {}
  local sectorNames = {}
  local lastSecName = ''
  local sectorStride = math.max(1, math.floor(nSamples / 120))

  for i = 0, nSamples - 1 do
    local q = closed and (i / nSamples) or math.min(0.99999, i / math.max(nSamples - 1, 1))
    local okV, v = pcall(ac.trackProgressToWorldCoordinate, q)
    if okV and isFiniteVec3(v) then
      local lw, rw = getTrackSides(q)
      table.insert(points, { round3(v.x), round3(v.y), round3(v.z), round2(lw), round2(rw) })
      if ac.getTrackSectorName and (i % sectorStride == 0) then
        local okS, sname = pcall(ac.getTrackSectorName, q)
        if okS and sname then
          local cleanSec = trimStr(sname)
          if cleanSec ~= '' and cleanSec ~= lastSecName then
            lastSecName = cleanSec
            table.insert(sectorNames, { progress = math.floor(q * 10000 + 0.5) / 10000, name = cleanSec })
          end
        end
      end
    end
  end

  if #points < 20 then return end

  local trackName = ac.getTrackName and trimStr(ac.getTrackName()) or trackId
  local payload = {
    schema = SPLINE_SCHEMA_VERSION,
    track_id = trackId,
    layout_id = layoutId,
    track_key = trackKey,
    track_name = trackName,
    length_m = round2(trackLenM),
    is_closed = closed,
    lap_splits = collectLapSplits(sim),
    sector_names = sectorNames,
    points = points
  }

  local okEnc, encoded = pcall(JSON.stringify, payload)
  if not okEnc or not encoded or #encoded < 20 then return end

  ensureFileDir(splinePath)
  if io.saveAsync then
    splineExportPending = true
    io.saveAsync(splinePath, encoded, function(res)
      splineExportPending = false
      -- CSP docs describe io.saveAsync callback as nil (err) or true on success; error string / false on failure
      if res == nil or res == true then
        exportedSplineKey = key
      end
    end, true)
  elseif io.save then
    local okSave, saved = pcall(io.save, splinePath, encoded, true)
    if okSave and saved ~= false then
      exportedSplineKey = key
    end
  end
end

local function writeCspStatus(sim, car, force)
  local now = ui.time()
  local trackId = ac.getTrackID and trimStr(ac.getTrackID()) or ''
  local layoutId = ac.getTrackLayout and normalizeLayout(ac.getTrackLayout()) or ''
  local trackKey = buildTrackKey(trackId, layoutId)
  local lineEnabled = (state.show_racing_line ~= false) and (localLineEnabled ~= false)
  local absAction = false
  local tcAction = false
  if car then
    local okAbs, vAbs = pcall(function() return car.absInAction == true end)
    if okAbs and vAbs then absAction = true end
    local okTc, vTc = pcall(function() return car.tractionControlInAction == true end)
    if okTc and vTc then tcAction = true end
  end

  local changed = force
    or (trackKey ~= lastStatusTrackKey)
    or (lineEnabled ~= lastStatusLineState)
    or (draw3dOk ~= lastStatusDraw3dOk)
    or (draw3dError ~= lastDraw3dError)
    or (absAction ~= lastAbsInAction)
    or (tcAction ~= lastTcInAction)

  if not force and (now - lastStatusWrite) < (changed and 0.05 or 0.5) then return end

  local dir = getStateDir()
  if not dir or #dir == 0 then return end
  lastStatusWrite = now
  lastStatusTrackKey = trackKey
  lastStatusLineState = lineEnabled
  lastStatusDraw3dOk = draw3dOk
  lastDraw3dError = draw3dError
  lastAbsInAction = absAction
  lastTcInAction = tcAction

  local hasSpline = (ac.hasTrackSpline and ac.hasTrackSpline()) and true or false
  local trackLenM = sim and tonumber(sim.trackLengthM) or 0
  local closed = isTrackClosedNow(sim)
  local carSpec = getCarSpec(car)

  local status = {
    lua_version = APP_VERSION,
    state_dir = dir,
    timestamp = (os and os.time and os.time()) or 0,
    track_id = trackId,
    layout_id = layoutId,
    track_key = trackKey,
    track_length_m = round2(trackLenM),
    has_spline = hasSpline,
    is_closed = closed,
    car_id = carSpec.car_id,
    car_spec = carSpec,
    last_seq_seen = lastStateSeq,
    last_cmd_id = lastCmdSentId,
    draw3d_ok = draw3dOk,
    draw3d_error = draw3dError,
    update_ok = updateOk,
    update_error = updateError,
    line_enabled = lineEnabled,
    abs_in_action = absAction,
    tc_in_action = tcAction
  }

  local statusPath = dir .. 'csp_status.json'
  ensureFileDir(statusPath)
  pcall(function()
    if io.save then
      io.save(statusPath, JSON.stringify(status), true)
    end
  end)
end

local function drawGhostCar(g, delta_s)
  if not g or not g.active or not g.x then return end
  local gx, gy, gz = tonumber(g.x) or 0, tonumber(g.y) or 0, tonumber(g.z) or 0
  if math.abs(gx) < 0.1 and math.abs(gz) < 0.1 then return end

  local car = ac.getCar(0)
  if car and car.position then
    local cdx = gx - car.position.x
    local cdz = gz - car.position.z
    if (cdx * cdx + cdz * cdz) > 122500 then return end
  end

  local dx, dz = tonumber(g.dir_x) or 0, tonumber(g.dir_z) or 1
  local mag = math.sqrt(dx * dx + dz * dz)
  if mag < 0.001 then dx, dz = 0, 1 else dx, dz = dx / mag, dz / mag end

  local fwd = vec3(dx, 0, dz)
  local right = vec3(-dz, 0, dx)
  local up = vec3(0, 1, 0)

  local col, colHead, colTail
  if (delta_s or 0) > 0 then
    col = rgbm(0.15, 0.85, 1.0, 0.95)       -- Electric Cyan (Ghost leading)
    colHead = rgbm(0.85, 0.95, 1.0, 1.0)
    colTail = rgbm(1.0, 0.12, 0.12, 1.0)
  else
    col = rgbm(0.95, 0.25, 0.95, 0.95)     -- Neon Magenta/Purple (Player leading)
    colHead = rgbm(1.0, 0.85, 1.0, 1.0)
    colTail = rgbm(1.0, 0.15, 0.2, 1.0)
  end

  local pos = vec3(gx, gy, gz)
  local function pt(r, u, f)
    return pos + right * r + up * u + fwd * f
  end

  local wScale, hScale, lScale = 1.0, 1.0, 1.0
  if car and car.aabbSize then
    local aw = tonumber(car.aabbSize.x) or 0
    local ah = tonumber(car.aabbSize.y) or 0
    local al = tonumber(car.aabbSize.z) or 0
    if aw > 0.6 and aw < 3.5 then wScale = aw / 1.90 end
    if ah > 0.5 and ah < 3.0 then hScale = ah / 1.25 end
    if al > 1.2 and al < 7.0 then lScale = al / 4.30 end
  end

  local hw, r_hw = 0.95 * wScale, 0.65 * wScale
  local f_nose = 2.15 * lScale
  local f_hood = 1.05 * lScale
  local f_roof = 0.25 * lScale
  local f_rear_r = -0.85 * lScale
  local f_rear_w = -1.55 * lScale
  local f_tail = -2.15 * lScale
  local h_ground = 0.15 * hScale
  local h_belt = 0.70 * hScale
  local h_roof = 1.25 * hScale
  local h_wing = 1.05 * hScale

  -- Ground Shadow & Directional Track Chevron
  local gCol = rgbm(col.r * 0.7, col.g * 0.7, col.b * 0.7, 0.6)
  local sh_fl, sh_fr = pt(-hw, 0.03, f_nose), pt( hw, 0.03, f_nose)
  local sh_rl, sh_rr = pt(-hw, 0.03, f_tail), pt( hw, 0.03, f_tail)
  render.debugLine(sh_fl, sh_fr, gCol); render.debugLine(sh_fr, sh_rr, gCol)
  render.debugLine(sh_rr, sh_rl, gCol); render.debugLine(sh_rl, sh_fl, gCol)
  local ch_tip = pt(0, 0.03, f_nose + 0.6 * lScale)
  local ch_l = pt(-hw * 0.7, 0.03, f_nose - 0.4 * lScale)
  local ch_r = pt( hw * 0.7, 0.03, f_nose - 0.4 * lScale)
  render.debugLine(ch_tip, ch_l, col); render.debugLine(ch_tip, ch_r, col)
  render.debugLine(ch_l, pt(0, 0.03, f_nose), col); render.debugLine(ch_r, pt(0, 0.03, f_nose), col)

  -- Lower chassis
  local b_fl, b_fr = pt(-hw, h_ground, f_nose), pt( hw, h_ground, f_nose)
  local b_rl, b_rr = pt(-hw, h_ground, f_tail), pt( hw, h_ground, f_tail)
  render.debugLine(b_fl, b_fr, col); render.debugLine(b_fr, b_rr, col)
  render.debugLine(b_rr, b_rl, col); render.debugLine(b_rl, b_fl, col)

  -- Beltline
  local w_fl, w_fr = pt(-hw, h_belt, f_nose), pt( hw, h_belt, f_nose)
  local w_rl, w_rr = pt(-hw, h_belt, f_tail), pt( hw, h_belt, f_tail)
  render.debugLine(w_fl, w_fr, col); render.debugLine(w_fr, w_rr, col)
  render.debugLine(w_rr, w_rl, col); render.debugLine(w_rl, w_fl, col)

  -- Pillars
  render.debugLine(b_fl, w_fl, col); render.debugLine(b_fr, w_fr, col)
  render.debugLine(b_rl, w_rl, col); render.debugLine(b_rr, w_rr, col)

  -- Cabin / Roof
  local ws_l, ws_r = pt(-r_hw, h_belt, f_hood), pt( r_hw, h_belt, f_hood)
  local rf_fl, rf_fr = pt(-r_hw, h_roof, f_roof), pt( r_hw, h_roof, f_roof)
  local rf_rl, rf_rr = pt(-r_hw, h_roof, f_rear_r), pt( r_hw, h_roof, f_rear_r)
  local rw_l, rw_r = pt(-r_hw, h_belt, f_rear_w), pt( r_hw, h_belt, f_rear_w)
  render.debugLine(ws_l, rf_fl, col); render.debugLine(ws_r, rf_fr, col)
  render.debugLine(rf_fl, rf_fr, col); render.debugLine(ws_l, ws_r, col)
  render.debugLine(rf_fl, rf_rl, col); render.debugLine(rf_fr, rf_rr, col)
  render.debugLine(rf_rl, rf_rr, col)
  render.debugLine(rf_rl, rw_l, col); render.debugLine(rf_rr, rw_r, col)
  render.debugLine(rw_l, rw_r, col)

  -- Wing
  local sp_l, sp_r = pt(-hw * 0.9, h_wing, f_tail), pt(hw * 0.9, h_wing, f_tail)
  local sp_bl, sp_br = pt(-hw * 0.45, h_belt, f_tail + 0.15 * lScale), pt(hw * 0.45, h_belt, f_tail + 0.15 * lScale)
  local sp_ml, sp_mr = pt(-hw * 0.45, h_wing, f_tail), pt(hw * 0.45, h_wing, f_tail)
  render.debugLine(sp_l, sp_r, col)
  render.debugLine(sp_bl, sp_ml, col); render.debugLine(sp_br, sp_mr, col)

  -- Headlights & Taillights
  render.debugLine(pt(-hw * 0.82, h_belt - 0.08 * hScale, f_nose), pt(-hw * 0.35, h_belt - 0.08 * hScale, f_nose), colHead)
  render.debugLine(pt( hw * 0.35, h_belt - 0.08 * hScale, f_nose), pt( hw * 0.82, h_belt - 0.08 * hScale, f_nose), colHead)
  render.debugLine(pt(-hw * 0.82, h_belt - 0.08 * hScale, f_tail), pt( hw * 0.82, h_belt - 0.08 * hScale, f_tail), colTail)

  -- Overhead Beacon & Diamond
  local bBase = pt(0, h_roof, (f_roof + f_rear_r) * 0.5)
  local bTop = bBase + up * 2.0
  render.debugLine(bBase, bTop, col)
  local dR = 0.32
  local dTop, dBot = bTop + up * dR, bTop - up * dR
  local dL, dRgt = bTop - right * dR, bTop + right * dR
  local dF, dB = bTop + fwd * dR, bTop - fwd * dR
  render.debugLine(dTop, dL, col); render.debugLine(dTop, dRgt, col)
  render.debugLine(dTop, dF, col); render.debugLine(dTop, dB, col)
  render.debugLine(dBot, dL, col); render.debugLine(dBot, dRgt, col)
  render.debugLine(dBot, dF, col); render.debugLine(dBot, dB, col)
end

local function drawThresholdBrakingGate(sim, car, p, delta_m, closed)
  local distRaw = tonumber(state.corner_distance or 0)
  local brakeDist = tonumber(state.brake_distance or 0)
  if not distRaw or distRaw <= 0 or not brakeDist or brakeDist <= 8 then return end

  local rawBrake = tonumber(state.brake_marker_dist)
  local remToBrake = (rawBrake ~= nil) and (rawBrake - delta_m) or ((distRaw - delta_m) - brakeDist)
  if remToBrake < -8 or remToBrake > 200 then return end

  local trackLenM = getEffectiveTrackLengthM(sim)
  local qBrake = clampOrWrapProgress(p + remToBrake / trackLenM, closed)
  if not qBrake then return end
  local qNext = clampOrWrapProgress(qBrake + 1.5 / trackLenM, closed) or qBrake

  local vBrake = ac.trackProgressToWorldCoordinate(qBrake)
  local vNext = ac.trackProgressToWorldCoordinate(qNext)
  if not isFiniteVec3(vBrake) or not isFiniteVec3(vNext) then return end

  local fdx = vNext.x - vBrake.x; local fdz = vNext.z - vBrake.z
  local flen = math.sqrt(fdx * fdx + fdz * fdz)
  if flen < 0.001 or flen > 25.0 then return end

  local snx = -fdz / flen; local snz = fdx / flen
  local leftW, rightW = getTrackSides(qBrake)
  local spanL = math.max(2.2, math.min(12.0, rightW))
  local spanR = math.max(2.2, math.min(12.0, leftW))

  local ptL = vec3(vBrake.x - snx * spanL, vBrake.y + 0.14, vBrake.z - snz * spanL)
  local ptR = vec3(vBrake.x + snx * spanR, vBrake.y + 0.14, vBrake.z + snz * spanR)

  local colGate = (remToBrake > 22) and rgbm(1.0, 0.42, 0.04, 0.95) or rgbm(1.0, 0.05, 0.02, 1.0)

  -- Transverse asphalt braking line
  render.debugLine(ptL, ptR, colGate)
  render.debugLine(ptL + vec3(0, 0.05, 0), ptR + vec3(0, 0.05, 0), colGate)
  local fOffset = vec3(fdx / flen * 0.38, 0, fdz / flen * 0.38)
  render.debugLine(ptL + fOffset, ptR + fOffset, colGate)
  render.debugLine(ptL - fOffset, ptR - fOffset, colGate)

  -- 3D Goalposts scaled gently with road width
  local avgSpan = (spanL + spanR) * 0.5
  local postH = math.max(2.0, math.min(3.0, avgSpan * 0.48))
  local topL = ptL + vec3(0, postH, 0)
  local topR = ptR + vec3(0, postH, 0)
  render.debugLine(ptL, topL, colGate)
  render.debugLine(ptR, topR, colGate)
  render.debugLine(topL, topR, rgbm(colGate.r, colGate.g, colGate.b, 0.55))

  -- Top Diamonds
  local dR = 0.30
  local sVec = vec3(snx * dR, 0, snz * dR)
  render.debugLine(topL + vec3(0, dR, 0), topL - sVec, colGate)
  render.debugLine(topL + vec3(0, dR, 0), topL + sVec, colGate)
  render.debugLine(topL - vec3(0, dR, 0), topL - sVec, colGate)
  render.debugLine(topL - vec3(0, dR, 0), topL + sVec, colGate)

  render.debugLine(topR + vec3(0, dR, 0), topR - sVec, colGate)
  render.debugLine(topR + vec3(0, dR, 0), topR + sVec, colGate)
  render.debugLine(topR - vec3(0, dR, 0), topR - sVec, colGate)
  render.debugLine(topR - vec3(0, dR, 0), topR + sVec, colGate)

  if render and render.debugText then
    local midTop = (topL + topR) * 0.5 + vec3(0, 0.35, 0)
    local cNum = state.corner and tonumber(state.corner.number)
    local brkLbl = cNum and string.format('T%d BRAKE', cNum) or 'BRAKE'
    pcall(render.debugText, midTop, brkLbl, colGate, 1.35)
  end
end

local function drawTurnInMarker(sim, car, p, delta_m, closed)
  local corner = state.corner
  if not corner then return end
  local trackLenM = getEffectiveTrackLengthM(sim)
  local qTurn = tonumber(corner.turn_in)
  if qTurn and isFiniteNumber(qTurn) then
    local dp = qTurn - p
    if closed then
      if dp < -0.5 then dp = dp + 1.0 elseif dp > 0.5 then dp = dp - 1.0 end
    end
    local remTi = dp * trackLenM
    if remTi < -8 or remTi > 150 then return end
    qTurn = clampOrWrapProgress(qTurn, closed)
  else
    local distRaw = tonumber(state.corner_distance or 0)
    local dist = distRaw - delta_m
    if dist < -5 or dist > 100 then return end
    qTurn = clampOrWrapProgress(p + dist / trackLenM, closed)
  end
  if not qTurn then return end
  local qNext = clampOrWrapProgress(qTurn + 1.5 / trackLenM, closed) or qTurn

  local vTurn = ac.trackProgressToWorldCoordinate(qTurn)
  local vNext = ac.trackProgressToWorldCoordinate(qNext)
  if not isFiniteVec3(vTurn) or not isFiniteVec3(vNext) then return end

  local fdx = vNext.x - vTurn.x; local fdz = vNext.z - vTurn.z
  local flen = math.sqrt(fdx * fdx + fdz * fdz)
  if flen < 0.001 or flen > 25.0 then return end

  local snx = -fdz / flen; local snz = fdx / flen
  local sideSign = (tostring(corner.direction or ''):upper() == 'RIGHT') and -1.0 or 1.0
  local leftW, rightW = getTrackSides(qTurn)
  local edgeW = (sideSign > 0) and leftW or rightW
  local markerSpan = math.max(2.2, math.min(11.0, edgeW * 0.92))
  local mPos = vec3(vTurn.x + snx * markerSpan * sideSign, vTurn.y + 0.16, vTurn.z + snz * markerSpan * sideSign)

  local tiCol = rgbm(0.08, 0.92, 1.0, 0.95)
  local stemTop = mPos + vec3(0, 1.8, 0)
  render.debugLine(mPos, stemTop, rgbm(0.08, 0.92, 1.0, 0.90))

  local dR = 0.38
  local dTop, dBot = stemTop + vec3(0, dR, 0), stemTop - vec3(0, dR, 0)
  local dL = stemTop - vec3(snx * dR, 0, snz * dR)
  local dRgt = stemTop + vec3(snx * dR, 0, snz * dR)
  local dF = stemTop + vec3(fdx / flen * dR, 0, fdz / flen * dR)
  local dB = stemTop - vec3(fdx / flen * dR, 0, fdz / flen * dR)

  render.debugLine(dTop, dL, tiCol); render.debugLine(dTop, dRgt, tiCol)
  render.debugLine(dTop, dF, tiCol); render.debugLine(dTop, dB, tiCol)
  render.debugLine(dBot, dL, tiCol); render.debugLine(dBot, dRgt, tiCol)
  render.debugLine(dBot, dF, tiCol); render.debugLine(dBot, dB, tiCol)

  -- Apex directional pointer
  local toApex = vec3(-snx * sideSign * 1.1, -0.35, -snz * sideSign * 1.1)
  render.debugLine(stemTop, stemTop + toApex, rgbm(1.0, 0.85, 0.15, 0.95))

  if render and render.debugText then
    local cNum = corner and tonumber(corner.number)
    local tiLbl = cNum and string.format('T%d TURN IN', cNum) or 'TURN IN'
    pcall(render.debugText, stemTop + vec3(0, 0.55, 0), tiLbl, tiCol, 1.2)
  end
end

local function drawExitThrottleGate(sim, car, p, delta_m, closed)
  local corner = state.corner
  if not corner then return end
  local trackLenM = getEffectiveTrackLengthM(sim)
  local qExit = tonumber(corner.exit)
  if not qExit or not isFiniteNumber(qExit) then return end

  local dp = qExit - p
  if closed then
    if dp < -0.5 then dp = dp + 1.0 elseif dp > 0.5 then dp = dp - 1.0 end
  end
  local remExit = dp * trackLenM
  if remExit < -10 or remExit > 165 then return end

  local qPos = clampOrWrapProgress(qExit, closed)
  if not qPos then return end
  local qNext = clampOrWrapProgress(qPos + 1.5 / trackLenM, closed) or qPos

  local vExit = ac.trackProgressToWorldCoordinate(qPos)
  local vNext = ac.trackProgressToWorldCoordinate(qNext)
  if not isFiniteVec3(vExit) or not isFiniteVec3(vNext) then return end

  local fdx = vNext.x - vExit.x; local fdz = vNext.z - vExit.z
  local flen = math.sqrt(fdx * fdx + fdz * fdz)
  if flen < 0.001 or flen > 25.0 then return end

  local fx, fz = fdx / flen, fdz / flen
  local snx, snz = -fz, fx
  local leftW, rightW = getTrackSides(qPos)
  local spanL = math.max(2.2, math.min(12.0, rightW))
  local spanR = math.max(2.2, math.min(12.0, leftW))

  local ptL = vec3(vExit.x - snx * spanL, vExit.y + 0.15, vExit.z - snz * spanL)
  local ptR = vec3(vExit.x + snx * spanR, vExit.y + 0.15, vExit.z + snz * spanR)
  local colGo = rgbm(0.12, 1.0, 0.38, 0.98)

  -- Transverse green acceleration line across asphalt
  render.debugLine(ptL, ptR, colGo)
  render.debugLine(ptL + vec3(0, 0.05, 0), ptR + vec3(0, 0.05, 0), colGo)
  local fOff = vec3(fx * 0.36, 0, fz * 0.36)
  render.debugLine(ptL + fOff, ptR + fOff, colGo)
  render.debugLine(ptL - fOff, ptR - fOff, colGo)

  -- Forward-pointing green throttle chevron on asphalt center
  local mid = vec3(vExit.x, vExit.y + 0.18, vExit.z)
  local chevTip = mid + vec3(fx * 2.4, 0, fz * 2.4)
  local chevL = mid - vec3(snx * 1.4, 0, snz * 1.4)
  local chevR = mid + vec3(snx * 1.4, 0, snz * 1.4)
  render.debugLine(chevL, chevTip, colGo)
  render.debugLine(chevR, chevTip, colGo)

  -- Green 3D Exit Goalposts
  local avgSpan = (spanL + spanR) * 0.5
  local postH = math.max(1.8, math.min(2.7, avgSpan * 0.42))
  local topL = ptL + vec3(0, postH, 0)
  local topR = ptR + vec3(0, postH, 0)
  render.debugLine(ptL, topL, colGo)
  render.debugLine(ptR, topR, colGo)
  render.debugLine(topL, topR, rgbm(0.12, 1.0, 0.38, 0.50))

  if render and render.debugText then
    local midTop = (topL + topR) * 0.5 + vec3(0, 0.35, 0)
    local cNum = corner and tonumber(corner.number)
    local exLbl = cNum and string.format('T%d THROTTLE / EXIT', cNum) or 'THROTTLE / EXIT'
    pcall(render.debugText, midTop, exLbl, colGo, 1.3)
  end
end

local function drawTrackTurnMarkers(sim, car, p, closed)
  local corners = state.track_corners
  if type(corners) ~= 'table' or #corners == 0 then return end
  local trackLenM = getEffectiveTrackLengthM(sim)
  local goldCol = rgbm(1.0, 0.84, 0.25, 0.96)
  for _, cn in ipairs(corners) do
    local qApex = tonumber(cn.apex)
    if qApex and isFiniteNumber(qApex) then
      local dp = qApex - p
      if closed then
        if dp < -0.5 then dp = dp + 1.0 elseif dp > 0.5 then dp = dp - 1.0 end
      end
      local remM = dp * trackLenM
      if remM >= -8 and remM <= 260 then
        local qPos = clampOrWrapProgress(qApex, closed)
        if qPos then
          local qNext = clampOrWrapProgress(qPos + 1.5 / trackLenM, closed) or qPos
          local vA = ac.trackProgressToWorldCoordinate(qPos)
          local vN = ac.trackProgressToWorldCoordinate(qNext)
          if isFiniteVec3(vA) and isFiniteVec3(vN) then
            local fdx = vN.x - vA.x; local fdz = vN.z - vA.z
            local flen = math.sqrt(fdx * fdx + fdz * fdz)
            if flen > 0.001 and flen < 25.0 then
              local snx = -fdz / flen; local snz = fdx / flen
              -- Place marker on the INSIDE apex curb of the turn
              local dirU = tostring(cn.dir or ''):upper()
              local insideSign = (dirU == 'RIGHT') and 1.0 or -1.0
              local leftW, rightW = getTrackSides(qPos)
              local edgeW = (insideSign > 0) and leftW or rightW
              local span = math.max(2.0, math.min(11.0, edgeW * 0.95))
              local base = vec3(vA.x + snx * span * insideSign, vA.y + 0.14, vA.z + snz * span * insideSign)
              local top = base + vec3(0, 2.2, 0)
              render.debugLine(base, top, goldCol)
              -- Small apex chevron pointing inward
              local ptr = vec3(-snx * insideSign * 0.7, -0.35, -snz * insideSign * 0.7)
              render.debugLine(top, top + ptr, goldCol)
              if render and render.debugText then
                local num = tonumber(cn.n) or 0
                local nm = trimStr(cn.name)
                local lbl = (nm ~= '') and string.format('T%d %s (%s)', num, dirU, nm) or string.format('T%d %s', num, dirU)
                pcall(render.debugText, top + vec3(0, 0.45, 0), lbl, goldCol, 1.35)
              end
            end
          end
        end
      end
    end
  end
end

local function setDraw3dDepthMode(mode)
  if render and render.setDepthMode and render.DepthMode and mode ~= nil then
    pcall(render.setDepthMode, mode)
  end
end

function script.draw3D()
  local ok, err = pcall(function()
    readState(false)
    local sim = ac.getSim()
    local car = ac.getCar(0)
    if not sim or not car or (tonumber(sim.trackLengthM) or 0) < 1 or not ac.trackProgressToWorldCoordinate then
      return
    end
    if ac.hasTrackSpline and not ac.hasTrackSpline() then
      return
    end

    pcall(exportTrackSplineIfNeeded, sim)
    pcall(writeCspStatus, sim, car, false)

    local p = tonumber(car.splinePosition) or 0
    local closed = isTrackClosedNow(sim)
    local delta_m = getAnchorDeltaM(sim, p, closed)
    local trackLenM = getEffectiveTrackLengthM(sim)
    local lineEnabled = (state.show_racing_line ~= false) and (localLineEnabled ~= false)

    if render and render.setBlendMode and render.BlendMode and render.BlendMode.AlphaBlend then
      pcall(render.setBlendMode, render.BlendMode.AlphaBlend)
    end
    if render and render.setCullMode and render.CullMode and render.CullMode.None then
      pcall(render.setCullMode, render.CullMode.None)
    end
    if render and render.DepthMode and render.DepthMode.ReadOnlyLessEqual then
      setDraw3dDepthMode(render.DepthMode.ReadOnlyLessEqual)
    end

    if lineEnabled then
      local speedKmh = tonumber(car.speedKmh) or 100
      local lookaheadM = math.max(180, math.min(360, speedKmh * 1.4))
      local drawDist = closed and math.min(lookaheadM, trackLenM * 0.92) or lookaheadM
      drawDist = math.max(40, drawDist)

      local prev = nil
      local meters = 0
      while meters <= drawDist do
        local rawP = p + meters / trackLenM
        local q = clampOrWrapProgress(rawP, closed)
        local hitOpenEnd = false
        if not q and not closed and rawP > 0.9995 then
          q = 0.9995
          hitOpenEnd = true
        end
        if not q then break end

        local okV, rawV = pcall(ac.trackProgressToWorldCoordinate, q)
        if okV and isFiniteVec3(rawV) then
          local v = vec3(rawV.x, rawV.y + lineHeight, rawV.z)
          if prev then
            local c = lineColor(meters, delta_m)
            local dx = v.x - prev.x
            local dy = v.y - prev.y
            local dz = v.z - prev.z
            local dist3d = math.sqrt(dx * dx + dy * dy + dz * dz)
            local len = math.sqrt(dx * dx + dz * dz)
            if dist3d < 25.0 and len > 0.001 then
              local nx = -dz / len * 0.34
              local nz = dx / len * 0.34
              local side = vec3(nx, 0, nz)
              if quadSupported and render and render.quad then
                local ribbonFill = rgbm(c.r, c.g, c.b, 0.34)
                local railCol = rgbm(c.r, c.g, c.b, 0.92)
                local okQuad = pcall(render.quad, prev - side, v - side, v + side, prev + side, ribbonFill)
                if not okQuad then
                  quadSupported = false
                  render.debugLine(prev,v,c)
                end
                render.debugLine(prev + side, v + side, railCol)
                render.debugLine(prev - side, v - side, railCol)
              else
                -- High-visibility, draw-call optimized ribbon: center line + left/right edge rails
                render.debugLine(prev,v,c)
                render.debugLine(prev+side,v+side,c)
                render.debugLine(prev-side,v-side,c)
              end
              prev = vec3(v.x, v.y, v.z)
            else
              -- Break discontinuity across S/F gaps or spline jumps
              prev = vec3(v.x, v.y, v.z)
            end
          else
            prev = vec3(v.x, v.y, v.z)
          end
        end

        if hitOpenEnd then break end
        local step = (meters < 80) and 2.5 or 5.0
        meters = meters + step
      end

      -- Draw 3D Threshold Braking Gate, Turn-In Marker, Exit/Throttle Gate, and On-Track Turn Boards
      drawThresholdBrakingGate(sim, car, p, delta_m, closed)
      drawTurnInMarker(sim, car, p, delta_m, closed)
      drawExitThrottleGate(sim, car, p, delta_m, closed)
      drawTrackTurnMarkers(sim, car, p, closed)
    end

    -- Draw 3D Wireframe Ghost Car of Fastest Lap Reference (if enabled)
    if ENABLE_GHOST_CAR and state.ghost_car and state.ghost_car.active then
      drawGhostCar(state.ghost_car, tonumber(state.ghost_car.delta_s))
    end
  end)

  if render and render.DepthMode and render.DepthMode.ReadOnlyLessEqual then
    setDraw3dDepthMode(render.DepthMode.ReadOnlyLessEqual)
  end

  if ok then
    draw3dOk = true
    draw3dError = ''
  else
    draw3dOk = false
    draw3dError = tostring(err)
  end
end

-- Export aliases so CSP resolves the callback across all naming conventions
script.Draw3D = script.draw3D
draw3D = script.draw3D
Draw3D = script.draw3D

local function getTireTempBounds(car)
  local r = state.tire_temp_range
  if type(r) == 'table' and #r >= 4 then
    local c, ol, oh, h = tonumber(r[1]), tonumber(r[2]), tonumber(r[3]), tonumber(r[4])
    if c and ol and oh and h and ol > 10 and oh > ol and h > oh then
      return c, ol, oh, h
    end
  end
  if car and car.wheels then
    local sumT, cntT = 0, 0
    for i = 0, 3 do
      local w = car.wheels[i]
      if w then
        local ot = tonumber(w.tyreOptimumTemperature) or 0
        if ot > 20 and ot < 180 then
          sumT = sumT + ot
          cntT = cntT + 1
        end
      end
    end
    if cntT > 0 then
      local opt = sumT / cntT
      return opt - 18, opt - 8, opt + 10, opt + 22
    end
  end
  return 70, 70, 95, 103
end

local function tyreColor(temp, bounds)
  local cold, optLow, optHigh, hot = 70, 70, 95, 103
  if type(bounds) == 'table' and #bounds >= 4 then
    cold = tonumber(bounds[1]) or 70
    optLow = tonumber(bounds[2]) or cold
    optHigh = tonumber(bounds[3]) or 95
    hot = tonumber(bounds[4]) or 103
  else
    cold, optLow, optHigh, hot = getTireTempBounds(ac and ac.getCar and ac.getCar(0) or nil)
  end
  if temp < cold then return rgbm(0.2, 0.6, 1.0, 1.0) end      -- Cold Blue
  if temp <= optHigh then return rgbm(0.2, 0.95, 0.35, 1.0) end   -- Optimum Green
  if temp <= hot then return rgbm(1.0, 0.82, 0.2, 1.0) end   -- Warm Yellow
  return rgbm(1.0, 0.2, 0.15, 1.0)                          -- Overheating Red
end

local function drawTyres(pos, temps)
  if not temps or #temps < 4 then return end
  local cold, optLow, optHigh, hot = getTireTempBounds(ac and ac.getCar and ac.getCar(0) or nil)
  local bounds = { cold, optLow, optHigh, hot }
  local tw, th = 32, 16
  local gap = 4
  local coords = {
    vec2(pos.x, pos.y),
    vec2(pos.x + tw + gap, pos.y),
    vec2(pos.x, pos.y + th + gap),
    vec2(pos.x + tw + gap, pos.y + th + gap)
  }
  for i = 1, 4 do
    local t = tonumber(temps[i]) or 0
    local p = coords[i]
    local tc = tyreColor(t, bounds)
    ui.drawRectFilled(p, p + vec2(tw, th), rgbm(0.04, 0.06, 0.08, 0.9), 3)
    ui.drawRect(p, p + vec2(tw, th), tc, 3, 0, 1.2)
    ui.setCursor(p + vec2(2, 0))
    ui.textColored(string.format('%.0f°', t), tc)
  end
end

local function drawTractionCircle(center, g_lat, g_long, g_sum)
  local radius = 23
  local maxG = math.max(0.5, math.min(6.5, tonumber(state.max_g) or 1.25))
  local gRatio = g_sum / maxG

  -- Background dark circle
  if ui.drawCircleFilled then
    ui.drawCircleFilled(center, radius, rgbm(0.02, 0.04, 0.05, 0.88), 24)
  end
  -- Calibrated Peak-G outer boundary
  if ui.drawCircle then
    local boundCol = (gRatio >= 0.85) and rgbm(0.2, 1.0, 0.35, 0.8) or rgbm(0.35, 0.45, 0.55, 0.6)
    ui.drawCircle(center, radius, boundCol, 24, (gRatio >= 0.85) and 2.0 or 1.2)
    ui.drawCircle(center, radius * 0.5, rgbm(0.2, 0.28, 0.35, 0.35), 16, 1.0)
  end
  -- Crosshairs
  if ui.drawLine then
    ui.drawLine(center - vec2(radius, 0), center + vec2(radius, 0), rgbm(0.25, 0.35, 0.45, 0.5), 1)
    ui.drawLine(center - vec2(0, radius), center + vec2(0, radius), rgbm(0.25, 0.35, 0.45, 0.5), 1)
  end

  -- Live G Dot scaled to car's calibrated max_g
  local scale = radius / (maxG * 1.12)
  local dx = g_lat * scale
  local dy = -g_long * scale
  local dist = math.sqrt(dx * dx + dy * dy)
  if dist > radius then
    dx = dx / dist * radius
    dy = dy / dist * radius
  end
  local dotPos = center + vec2(dx, dy)

  local dotCol
  if gRatio >= 0.85 then
    dotCol = rgbm(0.2, 1.0, 0.35, 1.0) -- Peak grip Green
  elseif gRatio >= 0.58 then
    dotCol = rgbm(1.0, 0.85, 0.25, 1.0) -- Medium grip Gold
  else
    dotCol = rgbm(0.4, 0.8, 1.0, 0.9)   -- Low grip Cyan
  end

  if ui.drawCircleFilled then
    ui.drawCircleFilled(dotPos, 4.0, dotCol, 12)
    if ui.drawCircle then
      ui.drawCircle(dotPos, 5.0, rgbm(1, 1, 1, 0.9), 12, 1.0)
    end
  end

  -- Text below circle
  local gTxt = string.format('%.2fG', g_sum)
  ui.setCursor(center + vec2(-18, radius + 2))
  ui.textColored(gTxt, dotCol)
end

local function sendCommand(cmdName, explicitCmdId)
  local dir = getStateDir()
  if dir then
    nextCmdId = nextCmdId + 1
    local cmdId = explicitCmdId or nextCmdId
    lastCmdSentId = cmdId
    local cmdFile = dir .. 'cmd.json'
    ensureFileDir(cmdFile)
    local payload = { cmd = cmdName, cmd_id = cmdId, time = ui.time() }
    pcall(function() io.save(cmdFile, JSON.stringify(payload), true) end)
    return cmdId
  end
  return 0
end

local function triggerLineToggle(now)
  if now - lastKeyToggle < 0.35 then return end
  lastKeyToggle = now
  local curr = (state.show_racing_line ~= false) and (localLineEnabled ~= false)
  localLineEnabled = not curr
  state.show_racing_line = localLineEnabled
  pendingLineSyncTime = now
  pendingLineSyncCmdId = sendCommand('toggle_line')
  if ac.setMessage then
    ac.setMessage('AI Race Instructor', localLineEnabled and 'Optimal Racing Line: ON' or 'Optimal Racing Line: OFF')
  end
end

local function triggerVoiceToggle(now)
  if now - lastVoiceToggle < 0.35 then return end
  lastVoiceToggle = now
  sendCommand('toggle_voice')
  if ac.setMessage then
    ac.setMessage('AI Race Instructor', (state.coaching_enabled == false) and 'Voice Coach: UNMUTED' or 'Voice Coach: MUTED')
  end
end

local lastMicToggle = -10
local function triggerMicToggle(now)
  if now - lastMicToggle < 0.35 then return end
  lastMicToggle = now
  local sentCount = sendCommand('toggle_mic')
  if ac.setMessage then
    if sentCount and sentCount > 0 then
      ac.setMessage('AI Race Instructor', 'Live AI Pit Radio Mic Toggled')
    else
      ac.setMessage('AI Race Instructor', 'Live AI Mic toggle pending (connect app)')
    end
  end
end

local function drawScaledText(txt, pxSize, col, fallbackFont)
  if ui and ui.dwriteText then
    local pushed = false
    if ui.pushDWriteFont then
      pushed = pcall(ui.pushDWriteFont, 'Segoe UI:@System;Weight=Bold')
    end
    local ok = pcall(ui.dwriteText, txt, pxSize, col)
    if pushed and ui.popDWriteFont then
      pcall(ui.popDWriteFont)
    end
    if ok then return end
  end
  local f = fallbackFont or (ui and ui.Font and (ui.Font.Huge or ui.Font.Title))
  if f and ui.pushFont then
    ui.pushFont(f)
    ui.textColored(txt, col)
    ui.popFont()
  else
    ui.textColored(txt, col)
  end
end

local function pushLiveTraceSample(dt)
  local sim = ac and ac.getSim and ac.getSim() or nil
  if sim and sim.isPaused then return end
  local dtVal = tonumber(dt) or 0
  if dtVal > 0 then
    traceAccum = math.min(0.1, traceAccum + dtVal)
    if traceAccum < (1.0 / 60.0) then return end
    traceAccum = traceAccum % (1.0 / 60.0)
  end
  local car = ac and ac.getCar and ac.getCar(0) or nil
  local brk = (car and tonumber(car.brake)) or tonumber(state.brake or 0) or 0
  local thr = (car and tonumber(car.gas)) or tonumber(state.throttle or 0) or 0
  local str = (car and tonumber(car.steer)) or tonumber(state.steer_deg or 0) or 0
  local tBrk = tonumber(state.target_brake_pct or 0) or 0
  traceHead = (traceHead % TRACE_N) + 1
  traceBrake[traceHead] = math.max(0, math.min(1, brk))
  traceThrottle[traceHead] = math.max(0, math.min(1, thr))
  traceSteer[traceHead] = math.max(-1, math.min(1, str / 180.0))
  traceTargetBrake[traceHead] = math.max(0, math.min(1, tBrk))
  if traceCount < TRACE_N then traceCount = traceCount + 1 end
end

local function drawLivePedalTrace(w, h)
  if traceCount < 2 or not ui.drawLine then return end
  local pw, ph = 336, 70
  local px = (w - pw) * 0.5
  local py = h - ph - 20
  ui.drawRectFilled(vec2(px, py), vec2(px + pw, py + ph), rgbm(0.02, 0.03, 0.045, 0.86), 7)
  ui.drawRect(vec2(px, py), vec2(px + pw, py + ph), rgbm(0.32, 0.42, 0.56, 0.55), 7, 0, 1.1)

  -- Midline (0% steer / 50% pedal)
  local midY = py + ph * 0.5
  ui.drawLine(vec2(px + 6, midY), vec2(px + pw - 6, midY), rgbm(0.25, 0.32, 0.42, 0.45), 1.0)

  local plotW = pw - 86
  local plotX = px + 8
  local plotTop = py + 8
  local plotH = ph - 16
  local startIdx = (traceCount < TRACE_N) and 1 or (traceHead + 1)

  local prevB, prevT, prevS, prevTB = nil, nil, nil, nil
  for k = 0, traceCount - 1 do
    local idx = ((startIdx - 1 + k) % TRACE_N) + 1
    local sx = plotX + (k / math.max(1, TRACE_N - 1)) * plotW
    local bv = traceBrake[idx] or 0
    local tv = traceThrottle[idx] or 0
    local sv = traceSteer[idx] or 0
    local tbv = traceTargetBrake[idx] or 0

    local pB = vec2(sx, plotTop + (1 - bv) * plotH)
    local pT = vec2(sx, plotTop + (1 - tv) * plotH)
    local pS = vec2(sx, plotTop + (0.5 - sv * 0.45) * plotH)
    local pTB = vec2(sx, plotTop + (1 - tbv) * plotH)

    if prevB then
      if tbv > 0.05 and (k % 2 == 0) then
        ui.drawLine(prevTB, pTB, rgbm(1.0, 0.78, 0.2, 0.65), 1.2)
      end
      ui.drawLine(prevS, pS, rgbm(0.25, 0.85, 1.0, 0.75), 1.2)
      ui.drawLine(prevT, pT, rgbm(0.22, 0.92, 0.42, 0.95), 1.8)
      ui.drawLine(prevB, pB, rgbm(1.0, 0.25, 0.25, 0.98), 2.0)
    end
    prevB, prevT, prevS, prevTB = pB, pT, pS, pTB
  end

  local curB = (traceBrake[traceHead] or 0) * 100
  local curT = (traceThrottle[traceHead] or 0) * 100
  ui.setCursor(vec2(px + pw - 68, py + 10))
  ui.textColored(string.format('BRK %3.0f%%', curB), rgbm(1.0, 0.35, 0.35, 1.0))
  ui.setCursor(vec2(px + pw - 68, py + 28))
  ui.textColored(string.format('THR %3.0f%%', curT), rgbm(0.25, 0.95, 0.45, 1.0))
  ui.setCursor(vec2(px + pw - 68, py + 46))
  ui.textColored('LOAD CELL', rgbm(0.58, 0.70, 0.84, 0.85))
end

local function drawFfbPod(podX, podY, ffbPct, isClip, stateObj)
  local podW = 148
  local podH = 104
  ui.drawRectFilled(vec2(podX, podY), vec2(podX + podW, podY + podH), rgbm(0.02, 0.03, 0.045, 0.88), 7)
  ui.drawRect(vec2(podX, podY), vec2(podX + podW, podY + podH), isClip and rgbm(1.0, 0.2, 0.2, 0.95) or rgbm(0.32, 0.42, 0.56, 0.55), 7, 0, isClip and 1.8 or 1.0)

  -- Fanatec 8Nm FFB Clipping Meter
  ui.setCursor(vec2(podX + 8, podY + 5))
  ui.textColored(isClip and '8Nm FFB CLIP!' or string.format('8Nm FFB  %.0f%%', math.min(150, ffbPct * 100)), isClip and rgbm(1.0, 0.28, 0.28, 1.0) or rgbm(0.68, 0.82, 0.95, 0.9))
  local barX, barY, barW, barH = podX + 8, podY + 21, podW - 16, 7
  ui.drawRectFilled(vec2(barX, barY), vec2(barX + barW, barY + barH), rgbm(0.08, 0.11, 0.16, 1.0), 3)
  local fillW = math.max(0, math.min(1.0, ffbPct)) * barW
  local barCol = isClip and rgbm(1.0, 0.2, 0.2, 1.0) or ((ffbPct >= 0.82) and rgbm(1.0, 0.78, 0.15, 1.0) or rgbm(0.22, 0.92, 0.45, 1.0))
  if fillW > 1 then
    ui.drawRectFilled(vec2(barX, barY), vec2(barX + fillW, barY + barH), barCol, 3)
  end

  -- Compact Tires + G-G Circle below FFB bar
  drawTyres(vec2(podX + 8, podY + 38), stateObj.tyre_temps)
  drawTractionCircle(vec2(podX + podW - 30, podY + 62), tonumber(stateObj.g_lat or 0) or 0, tonumber(stateObj.g_long or 0) or 0, tonumber(stateObj.g_sum or 0) or 0)
end

function script.inGame()
  readState(false)
  local w = ui.windowWidth()
  local h = ui.windowHeight()
  local boxW = math.min(720, math.max(580, w * 0.50)); local x = (w - boxW) * 0.5; local y = 12
  local boxH = 98
  local status = (state.speed_status or 'GREEN'):upper()
  local colorName = state.color or 'green'; local c = colorFor(colorName)
  local bg = darkFor(colorName)
  local barBg = (colorName == 'red') and bg or rgbm(0.015, 0.02, 0.03, 0.90)

  -- Sleek 4-Row Top Coach Bar (Peripheral-vision friendly, non-overlapping)
  ui.drawRectFilled(vec2(x, y), vec2(x + boxW, y + boxH), barBg, 8)
  ui.drawRectFilled(vec2(x, y), vec2(x + boxW, y + 4), c, 4)
  ui.drawRect(vec2(x, y), vec2(x + boxW, y + boxH), c, 8, 0, 1.8)

  local isKmh = (tostring(state.speed_unit or 'mph'):lower() == 'kmh')
  local spdScale = isKmh and 1.0 or KMH_TO_MPH
  local corner = state.corner
  local curSpd = (tonumber(state.speed) or 0) * spdScale
  if corner then
    local turnLabel = string.format('TURN %d %s', corner.number or 0, (corner.direction or ''):sub(1, 1))
    ui.drawRectFilled(vec2(x + 10, y + 8), vec2(x + 168, y + 42), rgbm(0.08, 0.14, 0.22, 0.95), 5)
    ui.drawRect(vec2(x + 10, y + 8), vec2(x + 168, y + 42), rgbm(1.0, 0.85, 0.25, 0.75), 5, 0, 1.3)
    ui.setCursor(vec2(x + 16, y + 10))
    drawScaledText(turnLabel, 26, rgbm(1.0, 0.92, 0.35, 1.0), ui.Font and (ui.Font.Huge or ui.Font.Title))

    local tgtSpd = (tonumber(state.target_speed) or 0) * spdScale
    local gNum = tonumber(state.target_gear or 0) or 0
    local tgtFmt = isKmh and ((gNum > 0) and 'TARGET %.0f KPH | G%d' or 'TARGET %.0f KPH') or ((gNum > 0) and 'TARGET %.0f MPH | G%d' or 'TARGET %.0f MPH')
    local curFmt = isKmh and '  •  CURRENT %.0f KPH' or '  •  CURRENT %.0f MPH'
    local tgtTxt = (gNum > 0) and string.format(tgtFmt, tgtSpd, gNum) or string.format(tgtFmt, tgtSpd)
    ui.setCursor(vec2(x + 176, y + 16))
    ui.textColored(tgtTxt, c)
    ui.sameLine(); ui.textColored(string.format(curFmt, curSpd), rgbm(0.88, 0.93, 0.98, 0.92))
  else
    ui.setCursor(vec2(x + 14, y + 15))
    local spdPrefix = isKmh and string.format('SPEED: %.0f KPH', curSpd) or string.format('SPEED: %.0f MPH', curSpd)
    if state.track_ready then
      ui.textColored(spdPrefix .. '  •  TRACK READY', rgbm(0.4, 1.0, 0.5, 1))
    elseif isStale then
      ui.textColored(spdPrefix .. '  •  WAITING HEARTBEAT', rgbm(1.0, 0.4, 0.3, 1))
    else
      ui.textColored(spdPrefix .. '  •  ' .. (state.track and 'MAPPING TRACK' or 'WAITING FOR PYTHON APP'), rgbm(1.0, 0.85, 0.2, 1))
    end
  end

  local lineEnabled = (state.show_racing_line ~= false) and (localLineEnabled ~= false)
  ui.setCursor(vec2(x + boxW - 58, y + 12))
  if ui.button and ui.button(lineEnabled and 'LINE' or 'OFF', vec2(46, 20)) then
    triggerLineToggle(ui.time())
  end

  -- Row 2: Corner Strategy + Focus Pill + Peripheral Brake Countdown Bar
  local row2X = x + 12
  if state.corner_strategy == 'EXIT_PRIORITY' then
    ui.setCursor(vec2(row2X, y + 46))
    ui.textColored('[EXIT_PRIORITY]', rgbm(0.25, 1.0, 0.45, 1.0))
    row2X = row2X + 122
  elseif state.corner_strategy == 'SACRIFICE' then
    ui.setCursor(vec2(row2X, y + 46))
    ui.textColored('[SACRIFICE]', rgbm(1.0, 0.82, 0.25, 1.0))
    row2X = row2X + 94
  end
  local focusLbl = trimStr(state.focus_label)
  if focusLbl ~= '' then
    if #focusLbl > 26 then focusLbl = focusLbl:sub(1, 24) .. '..' end
    ui.setCursor(vec2(row2X, y + 46))
    ui.textColored('[' .. focusLbl .. ']', rgbm(0.25, 0.88, 1.0, 1.0))
  end

  local rawBrakeDist = tonumber(state.brake_marker_dist)
  if rawBrakeDist and rawBrakeDist > 0 and rawBrakeDist <= 180 then
    local bpX, bpY, bpW, bpH = x + boxW - 208, y + 47, 196, 10
    local bpFrac = math.max(0.0, math.min(1.0, 1.0 - (rawBrakeDist / 180.0)))
    local bpCol = (rawBrakeDist <= 28) and rgbm(1.0, 0.25, 0.25, 0.98) or ((rawBrakeDist <= 65) and rgbm(1.0, 0.78, 0.18, 0.96) or rgbm(0.25, 0.85, 1.0, 0.92))
    ui.drawRectFilled(vec2(bpX, bpY), vec2(bpX + bpW, bpY + bpH), rgbm(0.07, 0.10, 0.14, 0.95), 3)
    if bpFrac > 0.02 then
      ui.drawRectFilled(vec2(bpX, bpY), vec2(bpX + bpW * bpFrac, bpY + bpH), bpCol, 3)
    end
    ui.setCursor(vec2(bpX + 5, bpY - 1))
    ui.textColored(string.format('BRAKE IN %.0fm', rawBrakeDist), rgbm(1.0, 1.0, 1.0, 0.96))
  end

  -- Row 3: Expanding Live Time Delta Bar (green growing right, red growing left)
  local delta = tonumber(state.lap_delta_s)
  local dbX, dbY, dbW, dbH = x + 12, y + 63, boxW - 24, 6
  ui.drawRectFilled(vec2(dbX, dbY), vec2(dbX + dbW, dbY + dbH), rgbm(0.07, 0.09, 0.13, 0.95), 3)
  local midX = dbX + dbW * 0.5
  ui.drawLine(vec2(midX, dbY - 1), vec2(midX, dbY + dbH + 1), rgbm(0.85, 0.9, 0.98, 0.65), 1.2)
  if delta then
    local frac = math.max(-1.0, math.min(1.0, -delta / 1.5))
    local half = dbW * 0.5
    if frac >= 0 then
      ui.drawRectFilled(vec2(midX, dbY), vec2(midX + half * frac, dbY + dbH), rgbm(0.2, 0.95, 0.42, 0.95), 2)
    else
      ui.drawRectFilled(vec2(midX + half * frac, dbY), vec2(midX, dbY + dbH), rgbm(1.0, 0.28, 0.28, 0.95), 2)
    end
  end

  -- Row 4: Concise 1-line coach instruction + best lap & delta
  ui.setCursor(vec2(x + 12, y + 74))
  local dist = tonumber(state.corner_distance or 0) or 0
  local msgTxt = tostring(state.message or 'Coach ready.')
  local maxMsgChars = math.floor((boxW - 190) / 6.5)
  if #msgTxt > maxMsgChars then msgTxt = msgTxt:sub(1, math.max(12, maxMsgChars - 3)) .. '...' end
  ui.textColored(string.format('%.0fm  |  %s', dist, msgTxt), rgbm(0.92, 0.96, 1.0, 0.95))
  if state.fastest_lap_time and state.fastest_lap_time ~= '--:--.---' then
    ui.setCursor(vec2(x + boxW - 158, y + 74))
    ui.textColored(string.format('BEST %s', tostring(state.fastest_lap_time)), rgbm(0.85, 0.72, 1.0, 0.92))
  end
  if delta then
    ui.setCursor(vec2(x + boxW - 62, y + 74))
    ui.textColored(string.format('%+.2fs', delta), delta <= 0 and rgbm(0.25, 1.0, 0.35, 1) or rgbm(1.0, 0.35, 0.35, 1))
  end

  -- Compact Right Hardware Pod (Fanatec 8Nm FFB Clipping + Tires + G-G Circle)
  local car0 = ac and ac.getCar and ac.getCar(0) or nil
  local ffbLive = (car0 and car0.ffbFinal and math.abs(tonumber(car0.ffbFinal) or 0)) or tonumber(state.ffb_pct or 0) or 0
  local ffbClip = (ffbLive >= 0.96) or (state.ffb_clipping == true)
  drawFfbPod(w - 162, y, ffbLive, ffbClip, state)

  -- Bottom-Center Scrolling Load Cell & Steering Input Trace
  drawLivePedalTrace(w, h)
end

function script.update(dt)
  readState(false)
  pushLiveTraceSample(dt)
  local okUpd, errUpd = pcall(function()
    local now = ui.time()
    local sim = ac.getSim and ac.getSim() or nil
    local car = ac.getCar and ac.getCar(0) or nil

    pcall(exportTrackSplineIfNeeded, sim)
    pcall(writeCspStatus, sim, car, false)

    -- Custom CSP control bindings (supports any steering wheel / button box / keyboard)
    if btnToggleLine and btnToggleLine.pressed and btnToggleLine:pressed() then
      triggerLineToggle(now)
    end
    if btnToggleVoice and btnToggleVoice.pressed and btnToggleVoice:pressed() then
      triggerVoiceToggle(now)
    end
    if btnToggleMic and btnToggleMic.pressed and btnToggleMic:pressed() then
      triggerMicToggle(now)
    end

    -- Edge-triggered Keyboard Hotkey: Ctrl+L or Alt+L toggles optimal racing line
    local hotkeyDown = false
    if ac.isKeyDown and ui.KeyIndex then
      local kL = ui.KeyIndex.L
      local kCtrl = ui.KeyIndex.Control
      local kAlt = ui.KeyIndex.Menu
      local kLAlt = ui.KeyIndex.LeftMenu
      local kRAlt = ui.KeyIndex.RightMenu
      if kL and ac.isKeyDown(kL) then
        local modCtrl = (kCtrl and ac.isKeyDown(kCtrl)) or false
        local modAlt = (kAlt and ac.isKeyDown(kAlt)) or (kLAlt and ac.isKeyDown(kLAlt)) or (kRAlt and ac.isKeyDown(kRAlt)) or false
        hotkeyDown = modCtrl or modAlt
      end
    end
    local hotkeyEdge = hotkeyDown and not prevHotkeyDown
    prevHotkeyDown = hotkeyDown
    if hotkeyEdge then
      triggerLineToggle(now)
    end

    -- Gamepad & Wheel buttons: L2 (Voice Mute/Unmute) and R2 (Optimal Line Toggle)
    local isL2 = false
    local isR2 = false

    -- Rising-edge triggered button detection with D-Pad modifier
    -- (prevents normal accelerator trigger or paddle upshifting from toggling off the line)
    if ac.isGamepadButtonPressed and ac.GamepadButton then
      local mod = ac.isGamepadButtonPressed(0, ac.GamepadButton.DPadDown)
      if mod and ac.isGamepadButtonPressed(0, ac.GamepadButton.L2) then isL2 = true end
      if mod and ac.isGamepadButtonPressed(0, ac.GamepadButton.R2) then isR2 = true end
    end

    if ac.getJoystickCount and ac.isJoystickButtonPressed then
      -- Raw joystick polling disabled to prevent H-pattern shifter or rotary switch collision
    end

    local l2Edge = isL2 and not prevL2
    local r2Edge = isR2 and not prevR2
    prevL2 = isL2
    prevR2 = isR2

    if l2Edge and now - lastL2Toggle > 0.4 then
      lastL2Toggle = now
      triggerVoiceToggle(now)
    end

    if r2Edge and now - lastR2Toggle > 0.4 then
      lastR2Toggle = now
      triggerLineToggle(now)
    end
  end)

  if okUpd then
    updateOk = true
    updateError = ''
  else
    updateOk = false
    updateError = tostring(errUpd)
  end
end

function script.windowMain()
  readState(true)
  local trackId = ac.getTrackID and trimStr(ac.getTrackID()) or ''
  local layoutId = ac.getTrackLayout and normalizeLayout(ac.getTrackLayout()) or ''
  local trackKey = buildTrackKey(trackId, layoutId)
  local carId = (ac.getCarID and ac.getCarID(0)) or ''

  ui.text('AI Race Instructor ' .. APP_VERSION)
  ui.text('Always-on feedback relay + dynamic 3D target line')
  ui.separator()
  local lineEnabled = (state.show_racing_line ~= false) and (localLineEnabled ~= false)
  if ui.button and ui.button(lineEnabled and '3D Racing Line: ON (Click to Hide)' or '3D Racing Line: OFF (Click to Show)') then
    triggerLineToggle(ui.time())
  end
  ui.text('Hotkey: Ctrl+L or Alt+L toggles line (rebind wheel/key below)')
  if btnToggleLine and btnToggleLine.control then
    ui.text('Toggle Racing Line:'); ui.sameLine(); btnToggleLine:control(vec2(170, 22))
  end
  if btnToggleVoice and btnToggleVoice.control then
    ui.text('Toggle Voice Coach:'); ui.sameLine(); btnToggleVoice:control(vec2(170, 22))
  end
  if btnToggleMic and btnToggleMic.control then
    ui.text('Toggle Live AI Mic:'); ui.sameLine(); btnToggleMic:control(vec2(170, 22))
  end
  ui.separator()
  ui.text('Track: ' .. tostring(state.track_key or (trackKey ~= '' and trackKey) or state.track or 'Waiting for Assetto Corsa'))
  if carId ~= '' or state.car_id then
    ui.text('Car: ' .. tostring(state.car_id or carId))
  end
  ui.text('Model: ' .. (state.track_ready and ('READY • ' .. tostring(state.corners or '?') .. ' corners') or 'WAITING'))
  ui.text('Spline Sync: ' .. ((exportedSplineKey ~= '') and 'EXPORTED' or ((ac.hasTrackSpline and ac.hasTrackSpline()) and 'PENDING' or 'NO_AI_SPLINE')))
  if not draw3dOk and draw3dError ~= '' then
    ui.textColored('Draw3D Error: ' .. draw3dError, rgbm(1.0, 0.35, 0.3, 1.0))
  end
  if not updateOk and updateError ~= '' then
    ui.textColored('Update Error: ' .. updateError, rgbm(1.0, 0.35, 0.3, 1.0))
  end
  ui.text('Speed feedback: ' .. tostring(state.speed_status or 'GREEN'))
  if state.speed then
    local isKmhW = (tostring(state.speed_unit or 'mph'):lower() == 'kmh')
    local scW = isKmhW and 1.0 or KMH_TO_MPH
    local curSpdW = (tonumber(state.speed) or 0) * scW
    if state.target_speed then
      local tgtSpdW = (tonumber(state.target_speed) or 0) * scW
      local wFmt = isKmhW and 'Speed: %.0f KPH  •  Target: %.0f KPH (%+.0f KPH)' or 'Speed: %.0f MPH  •  Target: %.0f MPH (%+.0f MPH)'
      ui.text(string.format(wFmt, curSpdW, tgtSpdW, curSpdW - tgtSpdW))
    else
      ui.text(string.format(isKmhW and 'Speed: %.0f KPH' or 'Speed: %.0f MPH', curSpdW))
    end
  end
  if state.corner_strategy then
    ui.text('Corner Strategy: ' .. tostring(state.corner_strategy))
  end
  if state.g_sum then
    ui.text(string.format('G-Force: %.2fG / Max %.2fG (Lat: %+.2f, Long: %+.2f)', tonumber(state.g_sum or 0), tonumber(state.max_g or 1.25), tonumber(state.g_lat or 0), tonumber(state.g_long or 0)))
  end
  if state.tyre_temps and #state.tyre_temps >= 4 then
    ui.text(string.format('Tires: FL %.0f° | FR %.0f° | RL %.0f° | RR %.0f°', state.tyre_temps[1], state.tyre_temps[2], state.tyre_temps[3], state.tyre_temps[4]))
  end
  if state.fastest_lap_time and state.fastest_lap_time ~= '--:--.---' then
    ui.text('Fastest Lap: ' .. tostring(state.fastest_lap_time))
    if state.lap_delta_s then ui.text(string.format('Delta: %+.2fs', tonumber(state.lap_delta_s))) end
  end
  if ENABLE_GHOST_CAR and state.ghost_car and state.ghost_car.active then
    ui.text(string.format('Ghost: %.0fm (%+.2fs)', tonumber(state.ghost_car.dist_m or 0), tonumber(state.ghost_car.delta_s or 0)))
  end
  if state.corner then ui.text(string.format('Next: T%d %s • %.0fm', state.corner.number or 0, state.corner.direction or '', tonumber(state.corner_distance or 0))) end
end

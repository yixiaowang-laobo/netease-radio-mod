--!nonstrict
-- 首次打开电台时自动拨到「网易云电台」（每个游戏会话只做一次）。
--
-- 做法：电台开着（玩家电台 hash != 0）但不是网易云电台（0xF60CF1EA）时，调游戏原生
-- AUDIO::SKIP_RADIO_FORWARD 往前拨，直到拨到网易云电台；拨到后本脚本就收工，之后玩家自己换台不再干预。
--
-- ⚠ 关键：游戏换台有延迟（实测每个台 0.7~2.5 秒，电台 hash 要过一会儿才变）。
--   旧版每 0.12 秒拨一次、并且「hash 回到起点就放弃」，结果拨了 2 次 hash 还没变就误判
--   「轮盘里没有网易云电台」直接放弃了（vise.log: first radio on (A9A65866) → no Custom station on the wheel; gave up）。
--   现在改成：**拨一次 → 等 hash 真的变了再拨下一次**；只有「拨到已经拨过的台」（转了一整圈）
--   或「连续几次拨了没反应」才放弃。
--
-- 只读状态 + 一个游戏原生换台 native（和 radio_pad_all.luau 在原版电台上用的是同一个）。

local CUSTOM_HASH = 0xF60CF1EA
local SETTLE = 0.10           -- 换台成功后等这么久再拨下一次（秒）
local CHANGE_TIMEOUT = 3.0    -- 拨一次后最多等这么久看 hash 变没变（秒，实测换台 0.7~2.5s）
local MAX_STUCK = 4           -- 连续「拨了没反应」几次就放弃（拨台 native 无效时不至于死等）
local MAX_TOTAL = 90.0        -- 整个流程最长秒数（23 个台 × 最慢 2.5s ≈ 60s，留余量）
local MAX_STATIONS = 64       -- 最多拨多少个台（防死循环）

local state = {
    done = false,
    start_hash = nil,
    seen = {},        -- 已经拨到过的台
    n_seen = 0,
    pending = false,  -- 已经拨过一次，正在等 hash 变化
    pending_hash = nil,
    pending_at = 0.0,
    stuck = 0,
    total = 0.0,
    cooldown = 0.0,
    logged_start = false,
}

local function station_hash()
    local ok, h = pcall(vise.native.call, "AUDIO::_GET_PLAYER_RADIO_STATION_HASH", "->u32")
    if ok and type(h) == "number" then
        return h
    end
    return 0
end

local function clock(step)
    -- ⚠ VISE 的 Luau 沙箱没有 os 库，不能用 os.clock 兜底（validate 会报 sandbox-missing-library）。
    local ok, c = pcall(vise.time.clock)
    if ok and type(c) == "number" then
        return c
    end
    state.clock_fallback = (state.clock_fallback or 0.0) + (step or 0.016)
    return state.clock_fallback
end

local function skip()
    pcall(vise.native.call, "AUDIO::SKIP_RADIO_FORWARD", "->")
end

local function finish(msg)
    state.done = true
    pcall(vise.log, "[netease-default] " .. msg)
end

vise.on_tick(function(dt)
    if state.done then
        return
    end
    local step = (type(dt) == "number" and dt > 0 and dt < 0.5) and dt or 0.016
    local now = clock(step)

    local st = station_hash()
    if st == 0 then
        return -- 电台没开：等玩家第一次打开电台
    end
    if st == CUSTOM_HASH then
        finish("station is Custom after " .. tostring(state.n_seen) .. " station(s); done")
        return
    end

    state.total = state.total + step
    if state.total > MAX_TOTAL then
        finish("gave up: over " .. MAX_TOTAL .. "s")
        return
    end
    if state.start_hash == nil then
        state.start_hash = st
        state.seen[st] = true
        state.n_seen = 1
    end

    -- 正在等上一次拨台生效
    if state.pending then
        if st ~= state.pending_hash then
            -- 换台成功
            state.pending = false
            state.stuck = 0
            if state.seen[st] then
                -- 拨回已经拨过的台：转了一整圈，轮盘里没有网易云电台（比如插件被禁用）
                finish("no Custom station on the wheel; gave up after " .. tostring(state.n_seen) .. " station(s)")
                return
            end
            state.seen[st] = true
            state.n_seen = state.n_seen + 1
            state.cooldown = SETTLE
        elseif now - state.pending_at > CHANGE_TIMEOUT then
            -- 拨了没反应：重试几次
            state.stuck = state.stuck + 1
            if state.stuck > MAX_STUCK then
                finish("gave up: station did not change after " .. MAX_STUCK .. " retries")
                return
            end
            skip()
            state.pending_at = now
        end
        return
    end

    if state.cooldown > 0 then
        state.cooldown = state.cooldown - step
        return
    end
    if state.n_seen >= MAX_STATIONS then
        finish("gave up: over " .. MAX_STATIONS .. " stations")
        return
    end

    skip()
    state.pending = true
    state.pending_hash = st
    state.pending_at = now
    if not state.logged_start then
        state.logged_start = true
        pcall(vise.log, "[netease-default] first radio on (" .. string.format("%08X", st)
            .. "): skipping forward to Custom")
    end
end)

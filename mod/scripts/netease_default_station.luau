--!nonstrict
-- 首次打开电台时自动拨到「网易云电台」（每个游戏会话只做一次）。
--
-- 做法：电台开着（玩家电台 hash != 0）但不是网易云电台（0xF60CF1EA）时，
-- 每 0.12 秒调一次游戏原生 AUDIO::SKIP_RADIO_FORWARD 往前拨，直到拨到网易云电台；
-- 拨到后本脚本就收工，之后玩家自己换台不再干预。
-- 拨满一圈回到起始电台（说明轮盘里没有网易云电台，比如插件被禁用）就放弃。
--
-- 只读状态 + 一个游戏原生换台 native（和 radio_pad_all.luau 在原版电台上用的是同一个）。

local CUSTOM_HASH = 0xF60CF1EA
local INTERVAL = 0.12
local MAX_TRIES = 40

local state = {
    done = false,
    tries = 0,
    cooldown = 0.0,
    start_hash = nil,
    logged = false,
}

local function station_hash()
    local ok, h = pcall(vise.native.call, "AUDIO::_GET_PLAYER_RADIO_STATION_HASH", "->u32")
    if ok and type(h) == "number" then
        return h
    end
    return 0
end

vise.on_tick(function(dt)
    if state.done then
        return
    end
    local step = (type(dt) == "number" and dt > 0 and dt < 0.5) and dt or 0.016

    local st = station_hash()
    if st == 0 then
        return -- 电台没开：等玩家第一次打开电台
    end
    if st == CUSTOM_HASH then
        state.done = true
        pcall(vise.log, "[netease-default] station is Custom after " .. tostring(state.tries) .. " skip(s); done")
        return
    end
    if state.start_hash == nil then
        state.start_hash = st
    elseif st == state.start_hash and state.tries >= 2 then
        -- 拨了一整圈又回来了：轮盘里没有网易云电台
        state.done = true
        pcall(vise.log, "[netease-default] no Custom station on the wheel; gave up")
        return
    end

    state.cooldown = state.cooldown - step
    if state.cooldown > 0 then
        return
    end
    state.cooldown = INTERVAL
    state.tries = state.tries + 1
    if state.tries > MAX_TRIES then
        state.done = true
        pcall(vise.log, "[netease-default] gave up after " .. MAX_TRIES .. " tries")
        return
    end
    pcall(vise.native.call, "AUDIO::SKIP_RADIO_FORWARD", "->")
    if not state.logged then
        state.logged = true
        pcall(vise.log, "[netease-default] first radio on (" .. string.format("%08X", st) .. "): skipping forward to Custom")
    end
end)

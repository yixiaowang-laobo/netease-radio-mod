-- 电台轮盘按键增强（所有电台）：X / B = 下一首，十字键上 = 音量加，十字键下 = 音量减
-- 仅对原版电台生效；「网易云电台」（VIP_RADIO_CUSTOM）由 Custom Radio 插件自己处理
-- 触发条件：按住十字键左（电台轮盘打开的代理判定，与插件行为一致）
-- 音量每次 ±0.1（0~1），跨会话记住；原版电台没有"上一首"功能，游戏只提供下一首

local CUSTOM_HASH = 0xF60CF1EA

local volume = 0.5
local last_skip = 0.0
local last_vol = 0.0
local logged_skip = false
local logged_vol = false

local ok1, saved = pcall(vise.storage.get, "volume")
if ok1 and type(saved) == "number" then
    volume = saved
end

local function clamp01(x)
    if x < 0.0 then return 0.0 end
    if x > 1.0 then return 1.0 end
    return x
end

vise.on_tick(function()
    -- 电台轮盘打开的代理判定：按住十字键左
    if not vise.input.pad_is_down("DPAD_LEFT") then return end

    -- 网易云电台交给 Custom Radio 插件，本脚本不重复响应
    local ok, hash = pcall(vise.native.call, "AUDIO::_GET_PLAYER_RADIO_STATION_HASH", "->u32")
    if not ok or type(hash) ~= "number" or hash == 0 or hash == CUSTOM_HASH then return end

    local now = vise.time.clock()

    -- X / B = 下一首
    if (vise.input.pad_just_pressed("X") or vise.input.pad_just_pressed("B")) and now - last_skip > 0.3 then
        last_skip = now
        local ok2 = pcall(vise.native.call, "AUDIO::SKIP_RADIO_FORWARD", "->")
        if not logged_skip then
            logged_skip = true
            vise.log("[radio-pad] SKIP_RADIO_FORWARD -> " .. tostring(ok2))
        end
    end

    -- 十字键上 = 音量加，十字键下 = 音量减（音量是车载电台的实体级设置）
    local up = vise.input.pad_just_pressed("DPAD_UP")
    local dn = vise.input.pad_just_pressed("DPAD_DOWN")
    if (up or dn) and now - last_vol > 0.15 then
        last_vol = now
        local ok3, veh = pcall(vise.native.call, "PLAYER::GET_PLAYERS_LAST_VEHICLE", "->h")
        if ok3 and veh ~= nil and vise.native.handle_valid(veh) then
            volume = clamp01(volume + (up and 0.1 or -0.1))
            pcall(vise.native.call, "AUDIO::_SET_ENTITY_RADIO_VOLUME", "h,f32,b->b", veh, volume, false)
            pcall(vise.storage.set, "volume", volume)
            if not logged_vol then
                logged_vol = true
                vise.log("[radio-pad] volume -> " .. string.format("%.1f", volume))
            end
        end
    end
end)

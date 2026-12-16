--!nonstrict
-- 网易云电台歌词 HUD（VISE Luau / VISE 0.5.2）
--
-- 开关：当前电台是「网易云电台」（电台 hash = 0xF60CF1EA）时，按手柄 Y 打开/关闭歌词；
--       仅限网易云电台——别的电台按 Y 无效。开关状态存 vise.storage 的 lyrics_on（默认开，跨会话记住）。
-- 显示：用 VISE 原生 VISE::_SHOW_OBJECTIVE 把当前句写到游戏原生的任务提示/字幕行
--       （UTF-8 原样显示中文，ms=0 常驻直到清除）；换句/间奏/关歌词/切到别的电台都会替换或清除。
--       （VISE 0.5.2 的 ImGui 自绘文字只带拉丁字形，中文歌词只能走游戏原生文字行。）
-- 数据：tools/lyrics_daemon.py 监听 radio.log，换歌时重写 scripts/lib/netease_lyrics_data.luau；
--       VISE 检测到 require 模块变化后自动重载本脚本，按模块里的 offset 重新计时。

local CUSTOM_HASH = 0xF60CF1EA
local STORAGE_KEY = "lyrics_on"
local FLASH_SECONDS = 1.6
local RETRY_SECONDS = 1.0
local MSG_ON = "歌词：已开启"
local MSG_OFF = "歌词：已关闭"
local MSG_NOLYRIC = "这首歌暂无歌词"

local function load_bool(key, fallback)
    local ok, v = pcall(vise.storage.get, key)
    if ok and type(v) == "boolean" then
        return v
    end
    return fallback
end

local function save_bool(key, v)
    pcall(vise.storage.set, key, v)
end

local show = load_bool(STORAGE_KEY, true)

local data = nil
do
    local ok, mod = pcall(require, "netease_lyrics_data")
    if ok and type(mod) == "table" then
        data = mod
    end
end

local elapsed = 0.0
local on_custom = false
local obj_id = 0          -- 当前占着任务提示行的 id；0 = 没占
local obj_text = ""       -- 当前显示在任务提示行上的文字
local flash_text = ""     -- 开关提示（短暂显示）
local flash_until = 0.0
local retry_at = 0.0
local logged_busy = false
local logged_toggle = false

local function available()
    local ok, v = pcall(function()
        return vise.native.available() and vise.native.resolve("VISE::_SHOW_OBJECTIVE") ~= nil
    end)
    return ok and v == true
end

local function station_hash()
    local ok, h = pcall(vise.native.call, "AUDIO::_GET_PLAYER_RADIO_STATION_HASH", "->u32")
    if ok and type(h) == "number" then
        return h
    end
    return 0
end

-- 按 UTF-8 边界截断到 <= max_bytes 字节（VISE 任务提示行上限 255 字节）
local function utf8_truncate(s, max_bytes)
    if #s <= max_bytes then
        return s
    end
    local last_ok = 0
    local i = 1
    while i <= #s do
        local b = string.byte(s, i)
        local len = 1
        if b >= 0xF0 then
            len = 4
        elseif b >= 0xE0 then
            len = 3
        elseif b >= 0xC0 then
            len = 2
        end
        if i + len - 1 > max_bytes then
            break
        end
        i = i + len
        last_ok = i - 1
    end
    return string.sub(s, 1, last_ok)
end

local function clear_objective()
    if obj_id == 0 then
        return
    end
    local id = obj_id
    obj_id = 0
    obj_text = ""
    pcall(vise.native.call, "VISE::_CLEAR_OBJECTIVE", "u32->b", id)
end

-- 把 text 写到任务提示行；成功返回 true。返回 false 表示该行正被游戏自己的目标占用或 UI 未就绪。
local function set_objective(text)
    if text == "" then
        clear_objective()
        return true
    end
    if obj_id ~= 0 and obj_text == text then
        return true
    end
    if not available() then
        return false
    end
    local clipped = utf8_truncate(text, 255)
    local okb, words = pcall(buffer.create, #clipped + 1)
    if not okb or words == nil then
        return false
    end
    pcall(buffer.writestring, words, 0, clipped)
    local ok, id = pcall(vise.native.call, "VISE::_SHOW_OBJECTIVE", "buf,i32->u32", words, 0)
    if ok and type(id) == "number" and id ~= 0 then
        obj_id = id
        obj_text = clipped
        return true
    end
    obj_id = 0
    obj_text = ""
    return false
end

-- 模块被替换/脚本卸载时，清掉我们占着的任务提示行
pcall(function()
    vise.on_unload(function(reason)
        clear_objective()
    end)
end)

-- 取当前时间点该显示的那句歌词（空串 = 不显示：间奏空行 / 还没到第一句）
local function current_line(t)
    if data == nil or type(data.lines) ~= "table" then
        return ""
    end
    if (tonumber(data.gen) or 0) <= 0 then
        return ""
    end
    local lines = data.lines
    if #lines == 0 then
        if type(data.song) == "string" and data.song ~= "" then
            return MSG_NOLYRIC
        end
        return ""
    end
    local idx = 0
    for i = 1, #lines do
        local e = lines[i]
        if type(e) == "table" and type(e.t) == "number" then
            if e.t <= t then
                idx = i
            else
                break
            end
        end
    end
    if idx <= 0 then
        return ""
    end
    local e = lines[idx]
    if type(e) == "table" and type(e.s) == "string" then
        return e.s
    end
    return ""
end

vise.on_tick(function(dt)
    if type(dt) == "number" and dt > 0 and dt < 0.5 then
        elapsed = elapsed + dt
    else
        elapsed = elapsed + 1.0 / 60.0
    end

    on_custom = station_hash() == CUSTOM_HASH

    -- Y 键开关歌词：只在网易云电台生效
    if on_custom and vise.input.pad_just_pressed("Y") then
        show = not show
        save_bool(STORAGE_KEY, show)
        flash_text = show and MSG_ON or MSG_OFF
        flash_until = elapsed + FLASH_SECONDS
        retry_at = 0.0
        vise.log("[netease-lyrics] toggle -> " .. (show and "on" or "off"))
    end

    -- 不在网易云电台：不显示歌词（并清掉任务提示行）
    if not on_custom then
        flash_text = ""
        clear_objective()
        return
    end

    -- 开关提示短暂优先显示
    if flash_text ~= "" and elapsed < flash_until then
        if elapsed >= retry_at then
            if set_objective(flash_text) then
                retry_at = 0.0
            else
                retry_at = elapsed + RETRY_SECONDS
            end
        end
        return
    end
    flash_text = ""

    if not show then
        clear_objective()
        return
    end

    local t = (tonumber(data and data.offset) or 0.0) + elapsed
    local line = current_line(t)

    if elapsed < retry_at then
        return
    end
    if line == "" then
        clear_objective()
        logged_busy = false
        return
    end
    if set_objective(line) then
        logged_busy = false
    else
        if not logged_busy then
            logged_busy = true
            vise.log("[netease-lyrics] objective line busy or not ready; retrying")
        end
        retry_at = elapsed + RETRY_SECONDS
    end
end)

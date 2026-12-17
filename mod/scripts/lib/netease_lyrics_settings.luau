--!nonstrict
-- 网易云电台歌词「位置 / 大小」设置模块（单独一个模块，供 netease_lyrics.luau require）。
--
-- 负责：
--   1. 歌词版式参数（字号缩放、右/下边距、显示开关）的读写与持久化（vise.storage）；
--      歌词速度偏移（offset）**不跨会话记住，也不跨歌继承**：每次进游戏、以及每次换歌都从 0
--      （原本速度）开始，只对当前这一首歌有效（轮盘打开时 RT = 加快 / LT = 减慢，微调用）。
--   2. 在游戏「设置 → 显示（Display）标签页最末尾」注册一个「歌词」分区
--      （VISE 原生 Game UI：vise.gameui.settings）。
--      ⚠ 原生设置行只支持 bool 开关（kind 只能是 bool/label），所以微调做成「点一下走一档」的开关行：
--        打开某一行 → 走一档 → 下一帧把整组行重建一遍（全部回到关），避免开关卡在「开」。
--      「显示歌词」是真正的开关行，状态跟着歌词脚本走。
--      ⚠ 每个分区最多 8 行（VISE docs/ui/pause-settings.md），本模块只用 7 行。
--   3. 没有 F8 面板：大小和位置只在游戏「设置」里调。
--      键盘只有 INSERT 一个键（开关歌词，由歌词脚本自己轮询），不改字号/位置。
--
-- 用法（netease_lyrics.luau）：
--   local cfg = require("netease_lyrics_settings")
--   cfg.load()            -- 读 storage（字号 / 位置 / 显示开关；速度偏移不读）
--   cfg.tick()            -- 每帧调用：处理「设置行需要重建」
--   cfg.font / cfg.right / cfg.bottom / cfg.offset / cfg.show  -- 直接读

local M = {}

M.KEY_SHOW = "lyrics_on"
M.KEY_FONT = "lyrics_font_scale"
M.KEY_RIGHT = "lyrics_right_frac"
M.KEY_BOTTOM = "lyrics_bottom_frac"

M.FONT_MIN, M.FONT_MAX, M.FONT_STEP = 0.60, 1.60, 0.05
M.RIGHT_MIN, M.RIGHT_MAX, M.RIGHT_STEP = 0.0, 0.50, 0.01
M.BOTTOM_MIN, M.BOTTOM_MAX, M.BOTTOM_STEP = 0.50, 0.98, 0.01
M.OFFSET_MIN, M.OFFSET_MAX, M.OFFSET_STEP = -4.0, 4.0, 0.1

M.show = true       -- 是否显示歌词
M.font = 1.0        -- 字号缩放（1 = 原始大小）
M.right = 0.035     -- 文字块右边缘留白（屏宽比例）
M.bottom = 0.962    -- 文字块底边（屏高比例）
M.offset = 0.0      -- 歌词速度偏移（秒；正 = 歌词提前/加快，负 = 歌词延后/减慢）
                    -- ⚠ 不写 storage（不跨会话记住），且每次换歌都会被 reset_offset 清零：
                    --   只对当前这一首歌有效。

M.dirty = false     -- 设置行需要重建（下一帧 tick 里做，避免在 UI 回调里调原生 UI）
M.registered = false
M.section_id = nil  -- 分区「歌词」
M.rows = {}         -- 已注册的设置行 id
M.row_fail = 0      -- 本次重建中 row_add 失败的行数

local function clamp(x, lo, hi)
    if x < lo then
        return lo
    end
    if x > hi then
        return hi
    end
    return x
end

local function get_num(key, fallback)
    local ok, v = pcall(vise.storage.get, key)
    if ok and type(v) == "number" then
        return v
    end
    return fallback
end

local function get_bool(key, fallback)
    local ok, v = pcall(vise.storage.get, key)
    if ok and type(v) == "boolean" then
        return v
    end
    return fallback
end

function M.load()
    M.show = get_bool(M.KEY_SHOW, true)
    M.font = clamp(get_num(M.KEY_FONT, 1.0), M.FONT_MIN, M.FONT_MAX)
    M.right = clamp(get_num(M.KEY_RIGHT, 0.035), M.RIGHT_MIN, M.RIGHT_MAX)
    M.bottom = clamp(get_num(M.KEY_BOTTOM, 0.962), M.BOTTOM_MIN, M.BOTTOM_MAX)
    -- 速度偏移刻意不读 storage：每首歌都从头播，跨会话记住的偏移没有意义，
    -- 每次进游戏都按歌词原本的速度播（offset = 0）。
    M.offset = 0.0
end

-- 只持久化字号 / 位置 / 显示开关；offset 不写 storage。
function M.save()
    pcall(vise.storage.set, M.KEY_SHOW, M.show)
    pcall(vise.storage.set, M.KEY_FONT, M.font)
    pcall(vise.storage.set, M.KEY_RIGHT, M.right)
    pcall(vise.storage.set, M.KEY_BOTTOM, M.bottom)
end

-- 走一档：what = "font" | "right" | "bottom" | "offset"；dir = +1 / -1
function M.step(what, dir)
    if what == "font" then
        M.font = clamp(M.font + dir * M.FONT_STEP, M.FONT_MIN, M.FONT_MAX)
    elseif what == "right" then
        M.right = clamp(M.right + dir * M.RIGHT_STEP, M.RIGHT_MIN, M.RIGHT_MAX)
    elseif what == "bottom" then
        M.bottom = clamp(M.bottom + dir * M.BOTTOM_STEP, M.BOTTOM_MIN, M.BOTTOM_MAX)
    elseif what == "offset" then
        M.offset = clamp(M.offset + dir * M.OFFSET_STEP, M.OFFSET_MIN, M.OFFSET_MAX)
    else
        return
    end
    M.save()
    M.dirty = true
    pcall(vise.log, string.format("[netease-settings] %s %+d -> font=%.2f right=%.3f bottom=%.3f offset=%+.2f",
        what, dir, M.font, M.right, M.bottom, M.offset))
end

function M.set_show(v)
    M.show = v and true or false
    M.save()
    M.dirty = true
end

-- 换歌时调用：把上次用 RT/LT 调出来的歌词速度偏移清掉，新歌回到原本速度。
-- 偏移本来就不写 storage（不跨会话记住），这里再保证「同一会话内换歌也不继承」。
function M.reset_offset(why)
    if M.offset == 0.0 then
        return
    end
    local old = M.offset
    M.offset = 0.0
    pcall(vise.log, string.format("[netease-settings] offset reset (%s): %+.2f -> 0.00",
        tostring(why or "song change"), old))
end

-- ---------------------------------------------------------------------------
-- 游戏「设置」里的「歌词」分区
--   位置（VISE docs/ui/pause-settings.md）：`settings.section_add(name)` 把分区加在
--   **游戏设置 → 显示（Display）标签页的最末尾**；`settings.row_add(section, label)` 给它加行，
--   **每个分区最多 8 行**（原生从该标签页第一个 bool 行「借」行，满了就扩分区）。
--   本模块只用 7 行（显示歌词 + 字号± + 位置上下左右），不超上限。
--   歌词速度不在设置里：只在轮盘打开时用 RT / LT 微调，且不跨会话记住。
-- ---------------------------------------------------------------------------
local function settings_api()
    local ok, g = pcall(function()
        return vise.gameui
    end)
    if not ok or type(g) ~= "table" then
        return nil
    end
    local ok2, avail = pcall(g.available)
    if not ok2 or avail ~= true then
        return nil
    end
    local s = g.settings
    if type(s) ~= "table" or type(s.section_add) ~= "function" or type(s.row_add) ~= "function" then
        return nil
    end
    return s
end

local function clear_rows(s)
    for _, id in ipairs(M.rows) do
        pcall(s.row_remove, id)
    end
    M.rows = {}
end

local function add_row(s, section_id, label, value, on_change)
    if section_id == nil then
        return nil
    end
    local ok, id = pcall(s.row_add, section_id, label, "bool", value, on_change)
    if ok and type(id) == "number" then
        table.insert(M.rows, id)
        return id
    end
    M.row_fail = (M.row_fail or 0) + 1
    pcall(vise.log, "[netease-settings] row_add failed: " .. tostring(label) .. " (" .. tostring(id) .. ")")
    return nil
end

local function build_rows()
    local s = settings_api()
    if s == nil or M.section_id == nil then
        return
    end
    clear_rows(s)
    M.row_fail = 0
    -- 真正的开关行
    add_row(s, M.section_id, "显示歌词", M.show, function(v)
        M.set_show(v)
    end)
    -- 「点一下走一档」的微调行（下一帧重建回「关」）
    local steps = {
        { "歌词字号 +", "font", 1 },
        { "歌词字号 -", "font", -1 },
        { "歌词位置 上移", "bottom", -1 },
        { "歌词位置 下移", "bottom", 1 },
        { "歌词位置 左移", "right", 1 },
        { "歌词位置 右移", "right", -1 },
    }
    for _, st in ipairs(steps) do
        local label, what, dir = st[1], st[2], st[3]
        add_row(s, M.section_id, label, false, function(v)
            if v then
                M.step(what, dir)
            end
        end)
    end
    pcall(vise.log, string.format("[netease-settings] rows rebuilt (%d, failed %d): font=%.2f right=%.3f bottom=%.3f offset=%+.2f show=%s",
        #M.rows, M.row_fail, M.font, M.right, M.bottom, M.offset, tostring(M.show)))
end

function M.register()
    if M.registered then
        return
    end
    local s = settings_api()
    if s == nil then
        pcall(vise.log, "[netease-settings] native Settings bridge unavailable; 歌词大小/位置暂时无法在设置里调")
        return
    end
    local ok, id = pcall(s.section_add, "歌词")
    if not ok or type(id) ~= "number" then
        pcall(vise.log, "[netease-settings] section_add failed")
        return
    end
    M.section_id = id
    M.registered = true
    build_rows()
end

-- 每帧调用：重建设置行（不能在 UI 回调里直接调原生 UI，所以延到下一帧）
function M.tick()
    if M.dirty then
        M.dirty = false
        build_rows()
    end
end

return M

--!nonstrict
-- 网易云电台歌词「位置 / 大小 / 速度」设置模块（单独一个模块，供 netease_lyrics.luau require）。
--
-- 负责：
--   1. 歌词版式参数（字号缩放、右/下边距、歌词速度偏移、显示开关）的读写与持久化（vise.storage）；
--   2. 在游戏「设置」里注册一个「歌词」分区（VISE 原生 Game UI：vise.gameui.settings）。
--      ⚠ 原生设置行只支持 bool 开关（kind 只能是 bool/label），所以微调做成「点一下走一档」的开关行：
--        打开某一行 → 走一档 → 下一帧把整组行重建一遍（全部回到关），避免开关卡在「开」。
--      「显示歌词」是真正的开关行，状态跟着歌词脚本走。
--   3. 键盘 F8 也能打开/关闭一个 overlay 调整面板（鼠标可拖滑块；overlay 没焦点时滑块点不动，
--      那就用设置页里的开关行）。
--
-- 用法（netease_lyrics.luau）：
--   local cfg = require("netease_lyrics_settings")
--   cfg.load()            -- 读 storage
--   cfg.tick()            -- 每帧调用：处理「设置行需要重建」
--   cfg.font / cfg.right / cfg.bottom / cfg.offset / cfg.show  -- 直接读

local M = {}

M.KEY_SHOW = "lyrics_on"
M.KEY_FONT = "lyrics_font_scale"
M.KEY_RIGHT = "lyrics_right_frac"
M.KEY_BOTTOM = "lyrics_bottom_frac"
M.KEY_OFFSET = "lyrics_offset"

M.FONT_MIN, M.FONT_MAX, M.FONT_STEP = 0.60, 1.60, 0.05
M.OFFSET_MIN, M.OFFSET_MAX, M.OFFSET_STEP = -2.0, 2.0, 0.05
M.RIGHT_MIN, M.RIGHT_MAX, M.RIGHT_STEP = 0.0, 0.50, 0.01
M.BOTTOM_MIN, M.BOTTOM_MAX, M.BOTTOM_STEP = 0.50, 0.98, 0.01

M.show = true       -- 是否显示歌词
M.font = 1.0        -- 字号缩放（1 = 原始大小）
M.right = 0.035     -- 文字块右边缘留白（屏宽比例）
M.bottom = 0.962    -- 文字块底边（屏高比例）
M.offset = 0.0      -- 歌词速度偏移（秒；正 = 歌词提前/加快，负 = 歌词延后/减慢）

M.panel_open = false
M.dirty = false     -- 设置行需要重建（下一帧 tick 里做，避免在 UI 回调里调原生 UI）
M.registered = false
M.section_id = nil
M.rows = {}         -- 已注册的设置行 id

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
    M.offset = clamp(get_num(M.KEY_OFFSET, 0.0), M.OFFSET_MIN, M.OFFSET_MAX)
end

function M.save()
    pcall(vise.storage.set, M.KEY_SHOW, M.show)
    pcall(vise.storage.set, M.KEY_FONT, M.font)
    pcall(vise.storage.set, M.KEY_RIGHT, M.right)
    pcall(vise.storage.set, M.KEY_BOTTOM, M.bottom)
    pcall(vise.storage.set, M.KEY_OFFSET, M.offset)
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

-- ---------------------------------------------------------------------------
-- 游戏「设置」里的「歌词」分区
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

local function add_row(s, label, value, on_change)
    local ok, id = pcall(s.row_add, M.section_id, label, "bool", value, on_change)
    if ok and type(id) == "number" then
        table.insert(M.rows, id)
        return id
    end
    return nil
end

local function build_rows()
    local s = settings_api()
    if s == nil or M.section_id == nil then
        return
    end
    clear_rows(s)
    -- 真正的开关行
    add_row(s, "显示歌词", M.show, function(v)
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
        { "歌词速度 加快", "offset", 1 },
        { "歌词速度 减慢", "offset", -1 },
    }
    for _, st in ipairs(steps) do
        local label, what, dir = st[1], st[2], st[3]
        add_row(s, label, false, function(v)
            if v then
                M.step(what, dir)
            end
        end)
    end
    pcall(vise.log, string.format("[netease-settings] rows rebuilt (%d): font=%.2f right=%.3f bottom=%.3f offset=%+.2f show=%s",
        #M.rows, M.font, M.right, M.bottom, M.offset, tostring(M.show)))
end

function M.register()
    if M.registered then
        return
    end
    local s = settings_api()
    if s == nil then
        pcall(vise.log, "[netease-settings] native Settings bridge unavailable; use F8 panel or LT/RT")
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
    -- F8 开关 overlay 调整面板
    local ok, hit = pcall(vise.input.just_pressed, "F8")
    if ok and hit then
        M.panel_open = not M.panel_open
    end
end

-- overlay 调整面板（鼠标拖滑块；overlay 没有输入焦点时点不动，改用设置页里的开关行）
function M.draw_panel()
    if not M.panel_open then
        return
    end
    local ok = pcall(vise.ui.window, "歌词设置", function()
        local v, changed
        v, changed = vise.ui.checkbox("显示歌词", M.show)
        if changed then
            M.set_show(v)
        end
        vise.ui.separator()
        v, changed = vise.ui.slider_float("字号", M.font, M.FONT_MIN, M.FONT_MAX)
        if changed then
            M.font = clamp(v, M.FONT_MIN, M.FONT_MAX)
            M.save()
            M.dirty = true
        end
        v, changed = vise.ui.slider_float("右边距（越大越靠左）", M.right, M.RIGHT_MIN, M.RIGHT_MAX)
        if changed then
            M.right = clamp(v, M.RIGHT_MIN, M.RIGHT_MAX)
            M.save()
            M.dirty = true
        end
        v, changed = vise.ui.slider_float("底边（越大越靠下）", M.bottom, M.BOTTOM_MIN, M.BOTTOM_MAX)
        if changed then
            M.bottom = clamp(v, M.BOTTOM_MIN, M.BOTTOM_MAX)
            M.save()
            M.dirty = true
        end
        v, changed = vise.ui.slider_float("歌词速度偏移（秒，正=加快）", M.offset, M.OFFSET_MIN, M.OFFSET_MAX)
        if changed then
            M.offset = clamp(v, M.OFFSET_MIN, M.OFFSET_MAX)
            M.save()
            M.dirty = true
        end
        vise.ui.separator()
        if vise.ui.button("恢复默认") then
            M.font, M.right, M.bottom, M.offset = 1.0, 0.035, 0.962, 0.0
            M.save()
            M.dirty = true
        end
        vise.ui.same_line()
        if vise.ui.button("关闭") then
            M.panel_open = false
        end
    end, { w = 420, h = 260 })
    if not ok then
        M.panel_open = false
    end
end

return M

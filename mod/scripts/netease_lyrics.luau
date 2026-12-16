--!nonstrict
-- 网易云电台歌词 HUD v2（VISE Luau / VISE 0.5.2）
--
-- 显示：VISE overlay（ImGui）自绘，固定在屏幕右下角：
--   当前句 = 大字（白字黑边底图，已唱过的部分用 GTA6 粉从左到右扫过，卡拉OK进度），
--   下面一行 = 下一句（小一号、半透明）；左边一条粉→橙渐变强调条，背后一块半透明深色圆角底。
--   歌词文字由 tools/lyrics_daemon.py 用 PIL 预渲染成透明长条 PNG（scripts/lyrics/*.png），
--   本脚本用 draw_image + 染色 + push_clip_rect 裁剪出来（VISE 0.5.2 的 ImGui 字体没有中文字形，
--   所以中文只能走贴图）。
-- 开关：当前电台是「网易云电台」（hash 0xF60CF1EA）时按手柄 Y 打开/关闭，仅限网易云电台；
--       状态存 vise.storage 的 lyrics_on（默认开，跨会话记住）。
-- 数据：scripts/lib/netease_lyrics_data.luau 由 daemon 在换歌时重写（行时间表 + 每行宽度 + 分页）；
--       VISE 检测到 require 模块变化后自动重载本脚本，按模块里的 offset（写入时已播放秒数）续算。

local CUSTOM_HASH = 0xF60CF1EA
local STORAGE_KEY = "lyrics_on"

-- GTA6 主题色：霓虹粉 → 橙（VI 的粉橙渐变 + 白字）
local PINK = { 0.98, 0.26, 0.56 }
local ORANGE = { 1.00, 0.62, 0.25 }

-- 版式（1080p 基准，按 overlay 视口缩放；和 daemon 的 STRIP_* / LINE_H 对应）
local STRIP_SCALE = 0.90       -- 长条像素 → 屏幕像素（× s）
local NEXT_SCALE = 0.62        -- 下一句相对当前句的比例
local UPCOMING_SCALE = 0.80    -- 间奏/未到第一句时预告的下一句比例
local PLACEHOLDER_SCALE = 0.78 -- 「暂无歌词」占位比例
local RIGHT_FRAC = 0.035       -- 右边缘留白（屏宽比例）
local BOTTOM_FRAC = 0.962      -- 文字块底边（屏高比例）
local DIM_ALPHA = 0.34         -- 未唱部分的白色透明度
local NEXT_ALPHA = 0.52
local UPCOMING_ALPHA = 0.46
local PLACEHOLDER_ALPHA = 0.62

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
local logged_draw_fail = false
local logged_hud_err = false

local function station_hash()
    local ok, h = pcall(vise.native.call, "AUDIO::_GET_PLAYER_RADIO_STATION_HASH", "->u32")
    if ok and type(h) == "number" then
        return h
    end
    return 0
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
        vise.log("[netease-lyrics] toggle -> " .. (show and "on" or "off"))
    end
end)

-- ---------------------------------------------------------------------------
-- 绘制辅助
-- ---------------------------------------------------------------------------
local function lerp(a, b, t)
    return a + (b - a) * t
end

local function draw_bar(x, y, w, h)
    local seg = 10
    for i = 0, seg - 1 do
        local t = (i + 0.5) / seg
        local r = lerp(PINK[1], ORANGE[1], t)
        local g = lerp(PINK[2], ORANGE[2], t)
        local b = lerp(PINK[3], ORANGE[3], t)
        local y0 = y + h * i / seg
        local y1 = y + h * (i + 1) / seg
        pcall(vise.ui.draw_rect, x, y0, w, (y1 - y0) + 0.6, r, g, b, 1.0, 1.5)
    end
end

local function draw_rect(x, y, w, h, r, g, b, a, rounding)
    pcall(vise.ui.draw_rect, x, y, w, h, r, g, b, a, rounding)
end

local function draw_img(path, x, y, w, h, r, g, b, a)
    local ok, res = pcall(vise.ui.draw_image, path, x, y, w, h, r, g, b, a)
    if (not ok) or res == false then
        if not logged_draw_fail then
            logged_draw_fail = true
            vise.log("[netease-lyrics] draw_image failed: " .. tostring(path))
        end
        return false
    end
    return true
end

local function clip_push(x, y, w, h)
    pcall(vise.ui.push_clip_rect, x, y, w, h)
end

local function clip_pop()
    pcall(vise.ui.pop_clip_rect)
end

local function line_page(row)
    local per = math.floor(tonumber(data.rows_per_page) or 52)
    if per <= 0 then
        return nil, 0
    end
    local p = math.floor(row / per) + 1
    local pages = data.pages
    if type(pages) ~= "table" then
        return nil, 0
    end
    local path = pages[p]
    if type(path) ~= "string" then
        return nil, 0
    end
    return path, row - (p - 1) * per
end

-- ---------------------------------------------------------------------------
-- HUD
-- ---------------------------------------------------------------------------
local function draw_lyrics()
    if not show or not on_custom then
        return
    end
    if data == nil or (tonumber(data.gen) or 0) <= 0 then
        return
    end
    local okv, sw, sh = pcall(vise.ui.viewport_size)
    if not okv or type(sw) ~= "number" or type(sh) ~= "number" or sw <= 0 or sh <= 0 then
        return
    end
    local lines = data.lines
    if type(lines) ~= "table" or #lines == 0 then
        return
    end

    local s = math.min(sh / 1080.0, sw / 1920.0)
    if s <= 0 then
        s = 1.0
    end

    local nol = data.nol == true
    local t = (tonumber(data.offset) or 0.0) + elapsed

    local idx = 0
    if not nol then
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
    end

    -- cur = 当前句（宽>0 的真实歌词行）；nxt = 下一句；没有 cur 时把 nxt 当预告画
    local cur = nil
    local nxt = nil
    if nol then
        cur = lines[1]
    else
        local c = nil
        if idx >= 1 then
            c = lines[idx]
        end
        if c ~= nil and (tonumber(c.w) or 0) > 0 then
            cur = c
            for i = idx + 1, #lines do
                local e = lines[i]
                if type(e) == "table" and (tonumber(e.w) or 0) > 0 then
                    nxt = e
                    break
                end
            end
        else
            -- 还没到第一句 / 间奏空行：找下一句有字的当预告
            for i = math.max(1, idx), #lines do
                local e = lines[i]
                if type(e) == "table" and (tonumber(e.w) or 0) > 0 then
                    if i > idx or idx == 0 then
                        nxt = e
                    end
                    break
                end
            end
        end
    end
    if cur == nil and nxt == nil then
        return
    end

    local strip_w = tonumber(data.strip_w) or 1560
    local strip_h = tonumber(data.strip_h) or 3536
    local line_h = tonumber(data.line_h) or 68
    local right = sw - sw * RIGHT_FRAC
    local bottom = sh * BOTTOM_FRAC

    -- ---- 情况 A：有当前句，可带下一句 ----
    if cur ~= nil and not nol then
        local ds = STRIP_SCALE * s
        local rowH = line_h * ds
        local stripW = strip_w * ds
        local stripH = strip_h * ds
        local x0 = right - stripW
        local curW = (tonumber(cur.w) or 0) * ds

        local has_nxt = nxt ~= nil
        local ds2 = STRIP_SCALE * NEXT_SCALE * s
        local rowH2 = line_h * ds2
        local stripW2 = strip_w * ds2
        local stripH2 = strip_h * ds2
        local x02 = right - stripW2
        local nxtW = 0
        if has_nxt then
            nxtW = (tonumber(nxt.w) or 0) * ds2
        end

        local gap = 4 * s
        local next_top = 0
        local cur_top = bottom - rowH
        if has_nxt then
            next_top = bottom - rowH2
            cur_top = next_top - gap - rowH
        end

        -- 半透明深色圆角底
        local blockW = math.max(curW, nxtW)
        local padL = 26 * s
        local padR = 18 * s
        local padV = 9 * s
        local back_x = right - blockW - padL
        local back_w = blockW + padL + padR
        local back_y = cur_top - padV
        local back_h = (bottom - cur_top) + padV * 2
        draw_rect(back_x, back_y, back_w, back_h, 0.02, 0.02, 0.04, 0.44, 12 * s)

        -- 左侧粉→橙渐变强调条
        draw_bar(back_x + 8 * s, cur_top + rowH * 0.10, math.max(3.0, 4.5 * s), rowH * 0.80)

        -- 当前句：暗底 + 已唱部分染成 GTA6 粉（从左往右扫）
        local path, row_in = line_page(cur.r)
        if path ~= nil then
            local y_draw = cur_top - row_in * rowH
            clip_push(x0, cur_top - 2 * s, stripW, rowH + 4 * s)
            draw_img(path, x0, y_draw, stripW, stripH, 1, 1, 1, DIM_ALPHA)

            local t0 = tonumber(cur.t) or 0.0
            local t1 = nil
            if idx >= 1 and idx + 1 <= #lines then
                local ne = lines[idx + 1]
                if type(ne) == "table" and type(ne.t) == "number" then
                    t1 = ne.t
                end
            end
            local frac = 1.0
            if t1 ~= nil and t1 > t0 then
                frac = (t - t0) / (t1 - t0)
                if frac < 0 then
                    frac = 0.0
                elseif frac > 1 then
                    frac = 1.0
                end
            end
            if frac > 0.002 and curW > 0 then
                clip_push(right - curW, cur_top - 2 * s, curW * frac, rowH + 4 * s)
                draw_img(path, x0, y_draw, stripW, stripH, PINK[1], PINK[2], PINK[3], 1.0)
                clip_pop()
            end
            clip_pop()
        end

        -- 下一句：小一号、半透明白
        if has_nxt then
            local path2, row_in2 = line_page(nxt.r)
            if path2 ~= nil then
                clip_push(x02, next_top - 2 * s, stripW2, rowH2 + 4 * s)
                draw_img(path2, x02, next_top - row_in2 * rowH2, stripW2, stripH2, 1, 1, 1, NEXT_ALPHA)
                clip_pop()
            end
        end
        return
    end

    -- ---- 情况 B：间奏空行 / 还没到第一句 / 暂无歌词：单行暗色 ----
    if nxt == nil then
        return
    end
    local scale = nol and PLACEHOLDER_SCALE or UPCOMING_SCALE
    local alpha = nol and PLACEHOLDER_ALPHA or UPCOMING_ALPHA
    local ds = STRIP_SCALE * scale * s
    local rowH = line_h * ds
    local stripW = strip_w * ds
    local stripH = strip_h * ds
    local x0 = right - stripW
    local w = (tonumber(nxt.w) or 0) * ds
    local top = bottom - rowH

    local padL = 26 * s
    local padR = 18 * s
    local padV = 8 * s
    local back_x = right - w - padL
    draw_rect(back_x, top - padV, w + padL + padR, rowH + padV * 2, 0.02, 0.02, 0.04, 0.38, 12 * s)

    local path, row_in = line_page(nxt.r)
    if path ~= nil then
        clip_push(x0, top - 2 * s, stripW, rowH + 4 * s)
        draw_img(path, x0, top - row_in * rowH, stripW, stripH, 1, 1, 1, alpha)
        clip_pop()
    end
end

pcall(function()
    vise.ui.on_hud(function()
        local ok, err = pcall(draw_lyrics)
        if not ok and not logged_hud_err then
            logged_hud_err = true
            vise.log("[netease-lyrics] hud error: " .. tostring(err))
        end
    end)
end)

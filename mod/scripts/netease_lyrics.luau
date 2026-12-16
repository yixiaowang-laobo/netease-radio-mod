--!nonstrict
-- 网易云电台歌词 HUD v3（离线版：不需要后台服务）
--
-- 显示：VISE overlay（ImGui）自绘，固定在屏幕右下角：
--   当前句 = 大字（白字黑边底图，已唱过的部分用 GTA6 粉从左到右扫过，卡拉OK进度），
--   下面一行 = 下一句（小一号、半透明）；左边一条粉→橙渐变强调条，背后一块半透明深色圆角底。
--   歌词文字由 tools/lyrics_pregen.py 用 PIL 预渲染成透明长条 PNG（scripts/lyrics/*.png），
--   本脚本用 draw_image + 染色 + push_clip_rect 裁剪出来（VISE 0.5.2 的 ImGui 字体没有中文字形，
--   所以中文只能走贴图）。
-- 歌曲识别：每 0.15s 用 native 读一次当前电台车辆上 Custom Radio 写入的歌曲名/歌手
--   （AUDIO::_FIND_ENTITY_RADIO_SONG_TEXT / _ARTIST_TEXT 给文字标签 hash，
--    再用 VISE::_GET_TEXT_LABEL 把标签读成字符串），按「歌手 - 歌名」查 scripts/lib/netease_lyrics_library.luau；
--   歌名一变就重置计时，按帧累加时间画进度（不依赖任何后台进程）。
-- 数据：scripts/lib/netease_lyrics_library.luau 由 tools/lyrics_pregen.py 预生成（全部歌曲的时间轴 +
--   每行宽度 + 分页 + 查表索引），换歌/换歌单后重新运行预生成（05-预生成歌词.bat / 同步歌单时自动跑）。
-- 开关：当前电台是「网易云电台」（hash 0xF60CF1EA）时按手柄 Y 打开/关闭，仅限网易云电台；
--       状态存 vise.storage 的 lyrics_on（默认开，跨会话记住）。

local CUSTOM_HASH = 0xF60CF1EA
local STORAGE_KEY = "lyrics_on"
local PROBE_INTERVAL = 0.15     -- 歌曲名探测间隔（秒）
local LABEL_BUF_SIZE = 256      -- VISE::_GET_TEXT_LABEL 输出缓冲（最大 255 字节）

-- GTA6 主题色：霓虹粉 → 橙（VI 的粉橙渐变 + 白字）
local PINK = { 0.98, 0.26, 0.56 }
local ORANGE = { 1.00, 0.62, 0.25 }

-- 版式（1080p 基准，按 overlay 视口缩放；和 tools/lyrics_pregen.py 的 STRIP_* / LINE_H 对应）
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

-- 预生成的歌词库（全部歌曲打成一个模块）；没生成过/生成失败时为 nil
local lib = nil
do
    local ok, mod = pcall(require, "netease_lyrics_library")
    if ok and type(mod) == "table" and type(mod.index) == "table" and type(mod.entries) == "table" then
        lib = mod
    end
end

local state = {
    on_custom = false,
    key = nil,          -- 当前歌曲键（"歌手 - 歌名"，没有歌手就是歌名）
    entry = nil,        -- 库里对应的条目（lines / pages / nol）
    entry_idx = 0,
    t = 0.0,            -- 当前歌曲已播放秒数（歌名一变就清零，按帧累加）
    probe = PROBE_INTERVAL,
    draw_fail = false,
    hud_err = false,
    lib_missing = false,
}

local seen_logs = {}
local function log_once(tag, msg)
    if seen_logs[tag] then
        return
    end
    seen_logs[tag] = true
    pcall(vise.log, msg)
end

local function station_hash()
    local ok, h = pcall(vise.native.call, "AUDIO::_GET_PLAYER_RADIO_STATION_HASH", "->u32")
    if ok and type(h) == "number" then
        return h
    end
    return 0
end

local function ncall(target, sig, ...)
    local ok, res = pcall(vise.native.call, target, sig, ...)
    if not ok then
        log_once("nerr:" .. target, "[netease-lyrics] native error " .. tostring(target) .. ": " .. tostring(res))
        return nil
    end
    return res
end

local label_buf = buffer.create(LABEL_BUF_SIZE)

-- 文字标签 hash → 字符串（VISE 用游戏自己的文字表查找；Custom Radio 的文本钩子会把
-- 歌曲/歌手的标签换成它写进去的歌名/歌手；标签不存在/加载不了时返回 ""）
local function read_label(label)
    if type(label) ~= "number" or label == 0 then
        return ""
    end
    local n = ncall("VISE::_GET_TEXT_LABEL", "u32,buf,i32->i32", label, label_buf, LABEL_BUF_SIZE)
    if type(n) ~= "number" or n <= 0 then
        return ""
    end
    local ok, s = pcall(buffer.readstring, label_buf, 0, n)
    if ok and type(s) == "string" then
        return s
    end
    return ""
end

local function current_vehicle()
    local ped = ncall("PLAYER::PLAYER_PED_ID", "->h")
    if type(ped) ~= "string" then
        return nil
    end
    local veh = ncall("PED::GET_VEHICLE_PED_IS_USING", "h,b->h", ped, false)
    if type(veh) ~= "string" then
        return nil
    end
    local ok, valid = pcall(vise.native.handle_valid, veh)
    if ok and valid then
        return veh
    end
    return nil
end

local function lookup(key)
    if lib == nil or type(lib.index) ~= "table" or type(lib.entries) ~= "table" then
        return nil, 0
    end
    local idx = lib.index[key]
    if type(idx) ~= "number" then
        return nil, 0
    end
    local ent = lib.entries[idx]
    if type(ent) ~= "table" then
        return nil, 0
    end
    return ent, idx
end

local function probe_song()
    if lib == nil then
        if not state.lib_missing then
            state.lib_missing = true
            pcall(vise.log, "[netease-lyrics] library missing: run tools/lyrics_pregen.py (05-预生成歌词.bat)")
        end
        return
    end
    local veh = current_vehicle()
    if veh == nil then
        return
    end
    local title = read_label(ncall("AUDIO::_FIND_ENTITY_RADIO_SONG_TEXT", "h->u32", veh))
    if title == "" then
        return
    end
    local artist = read_label(ncall("AUDIO::_FIND_ENTITY_RADIO_ARTIST_TEXT", "h->u32", veh))
    local key = (artist ~= "" and (artist .. " - " .. title)) or title
    if key == state.key then
        return
    end
    state.key = key
    state.t = 0.0
    state.entry, state.entry_idx = lookup(key)
    if state.entry ~= nil then
        pcall(vise.log, "[netease-lyrics] song: " .. key .. " -> entry " .. tostring(state.entry_idx)
            .. " (" .. tostring(#state.entry.lines) .. " lines)")
    else
        pcall(vise.log, "[netease-lyrics] song: " .. key .. " -> not in library")
    end
end

vise.on_tick(function(dt)
    local step
    if type(dt) == "number" and dt > 0 and dt < 0.5 then
        step = dt
    else
        step = 1.0 / 60.0
    end

    state.on_custom = station_hash() == CUSTOM_HASH

    -- Y 键开关歌词：只在网易云电台生效
    if state.on_custom and vise.input.pad_just_pressed("Y") then
        show = not show
        save_bool(STORAGE_KEY, show)
        pcall(vise.log, "[netease-lyrics] toggle -> " .. (show and "on" or "off"))
    end

    -- 只在网易云电台时探测当前歌曲；切走时保留上次的歌与计时（Custom 的引擎自己继续放）
    if state.on_custom then
        state.probe = state.probe + step
        if state.probe >= PROBE_INTERVAL then
            state.probe = 0.0
            local ok, err = pcall(probe_song)
            if not ok then
                log_once("probe", "[netease-lyrics] probe error: " .. tostring(err))
            end
        end
    else
        state.probe = PROBE_INTERVAL
    end

    if state.key ~= nil then
        state.t = state.t + step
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
        if not state.draw_fail then
            state.draw_fail = true
            pcall(vise.log, "[netease-lyrics] draw_image failed: " .. tostring(path))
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

-- 行号 row（0 起）在第几页、页内第几行；路径相对 scripts 目录（lyrics/xxx_p0.png）
local function line_page(ent, row)
    local per = math.floor(tonumber(lib.rows_per_page) or 52)
    if per <= 0 then
        return nil, 0
    end
    local p = math.floor(row / per) + 1
    local pages = ent.pages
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
    if not show or not state.on_custom or lib == nil then
        return
    end
    local ent = state.entry
    if ent == nil then
        return
    end
    local okv, sw, sh = pcall(vise.ui.viewport_size)
    if not okv or type(sw) ~= "number" or type(sh) ~= "number" or sw <= 0 or sh <= 0 then
        return
    end
    local lines = ent.lines
    if type(lines) ~= "table" or #lines == 0 then
        return
    end

    local s = math.min(sh / 1080.0, sw / 1920.0)
    if s <= 0 then
        s = 1.0
    end

    local nol = ent.nol == true
    local t = state.t

    -- 每条行数据是 { 时间秒, 行号, 宽度像素 }（数组下标 1/2/3，模块最小化）
    local idx = 0
    if not nol then
        for i = 1, #lines do
            local e = lines[i]
            if type(e) == "table" and type(e[1]) == "number" then
                if e[1] <= t then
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
        if c ~= nil and (tonumber(c[3]) or 0) > 0 then
            cur = c
            for i = idx + 1, #lines do
                local e = lines[i]
                if type(e) == "table" and (tonumber(e[3]) or 0) > 0 then
                    nxt = e
                    break
                end
            end
        else
            -- 还没到第一句 / 间奏空行：找下一句有字的当预告
            for i = math.max(1, idx), #lines do
                local e = lines[i]
                if type(e) == "table" and (tonumber(e[3]) or 0) > 0 then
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

    local strip_w = tonumber(lib.strip_w) or 1560
    local strip_h = tonumber(lib.strip_h) or 3536
    local line_h = tonumber(lib.line_h) or 68
    local right = sw - sw * RIGHT_FRAC
    local bottom = sh * BOTTOM_FRAC

    -- ---- 情况 A：有当前句，可带下一句 ----
    if cur ~= nil and not nol then
        local ds = STRIP_SCALE * s
        local rowH = line_h * ds
        local stripW = strip_w * ds
        local stripH = strip_h * ds
        local x0 = right - stripW
        local curW = (tonumber(cur[3]) or 0) * ds

        local has_nxt = nxt ~= nil
        local ds2 = STRIP_SCALE * NEXT_SCALE * s
        local rowH2 = line_h * ds2
        local stripW2 = strip_w * ds2
        local stripH2 = strip_h * ds2
        local x02 = right - stripW2
        local nxtW = 0
        if has_nxt then
            nxtW = (tonumber(nxt[3]) or 0) * ds2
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
        local path, row_in = line_page(ent, cur[2])
        if path ~= nil then
            local y_draw = cur_top - row_in * rowH
            clip_push(x0, cur_top - 2 * s, stripW, rowH + 4 * s)
            draw_img(path, x0, y_draw, stripW, stripH, 1, 1, 1, DIM_ALPHA)

            local t0 = tonumber(cur[1]) or 0.0
            local t1 = nil
            if idx >= 1 and idx + 1 <= #lines then
                local ne = lines[idx + 1]
                if type(ne) == "table" and type(ne[1]) == "number" then
                    t1 = ne[1]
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
            local path2, row_in2 = line_page(ent, nxt[2])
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
    local w = (tonumber(nxt[3]) or 0) * ds
    local top = bottom - rowH

    local padL = 26 * s
    local padR = 18 * s
    local padV = 8 * s
    local back_x = right - w - padL
    draw_rect(back_x, top - padV, w + padL + padR, rowH + padV * 2, 0.02, 0.02, 0.04, 0.38, 12 * s)

    local path, row_in = line_page(ent, nxt[2])
    if path ~= nil then
        clip_push(x0, top - 2 * s, stripW, rowH + 4 * s)
        draw_img(path, x0, top - row_in * rowH, stripW, stripH, 1, 1, 1, alpha)
        clip_pop()
    end
end

pcall(function()
    vise.ui.on_hud(function()
        local ok, err = pcall(draw_lyrics)
        if not ok and not state.hud_err then
            state.hud_err = true
            pcall(vise.log, "[netease-lyrics] hud error: " .. tostring(err))
        end
    end)
end)

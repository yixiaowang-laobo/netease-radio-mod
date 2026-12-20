--!nonstrict
-- 网易云电台 · 歌单页（VISE ui_kit，游戏原生风格）
--
-- 打开：**按住十字键左（键盘左方向键）打开电台轮盘、且当前是网易云电台时**，
--       按手柄 START（≡ Menu 键）或键盘 F7 打开歌单；没开轮盘时不响应（START 仍是游戏自带的暂停菜单）。
--       再按一次 START 或 B 关闭。打开后仍会持续屏蔽游戏的暂停菜单（INPUT_FRONTEND_PAUSE）。
-- 列表：按来源分 tab（全部 / 网易云 / QQ / 酷狗 / 本地）；每行「歌名 - 歌手」，选中按 A = 播放这首歌。
--       每页 10 首（1436 首全放一个列表会超出 VISE 的 Luau 执行预算、on_tick 被停掉 → 歌单打不开）；
--       LB/RB 切来源，十字键左/右（键盘 ←/→）翻页，A 播放，B 关闭。
--       歌名显示中文：ui_kit_draw.luau 在游戏字体缺字形时回退到 scripts/lib/netease_cjk_atlas.png
--       （tools/sync_radio.py 生成）；没生成出图集时退回库里的拼音字段 d。
-- 点播：写 VISE storage 的 play_request = 文件名（本脚本的 .data/netease_playlist.json），
--       插件补丁（tools/localize_custom_radio.py 补丁 15）在 worker 主循环每 400ms 读一次，
--       在 files_/order 里命中后设 order_pos + station_gen_++ → 换歌播目标；
--       1.5 秒后清空 play_request（下次点同一首还能触发）。
-- 数据：scripts/lib/netease_playlist.luau（tools/sync_radio.py 的 write_playlist_lib 生成：{ t, a, d, s, f }）。
--       ⚠ require 缓存：同步/删歌后要重启游戏才刷新。

local UI = require("ui_kit")

local CUSTOM_HASH = 0xF60CF1EA
local POLL_INTERVAL = 0.2       -- 电台状态轮询间隔（秒）
local PAGE_SIZE = 10            -- 每页行数（多了会超 Luau 执行预算 / 精灵每帧上限）

-- 中文字形图集在不在（tools/sync_radio.py 生成 netease_cjk_font.luau + netease_cjk_atlas.png）。
-- 在 → 直接显示中文歌名；不在 → 用库里的 d 字段（拼音/ASCII），不然会全是 ?
local cjk_ok = false
do
    local ok, mod = pcall(require, "netease_cjk_font")
    if ok and type(mod) == "table" and type(mod.glyphs) == "table" and #mod.glyphs > 0 then
        cjk_ok = true
    end
end

local function tr(zh, en)
    return cjk_ok and zh or en
end

local SRC_NAME = { netease = tr("网易云", "Netease"), qq = "QQ", kugou = tr("酷狗", "Kugou"),
    ["local"] = tr("本地", "Local"), other = tr("其他", "Other") }
local SRC_ORDER = { "netease", "qq", "kugou", "local", "other" }

local lib = { count = 0, songs = {} }
do
    local ok, mod = pcall(require, "netease_playlist")
    if ok and type(mod) == "table" and type(mod.songs) == "table" then
        lib = mod
    end
end

local function row_text(s)
    if cjk_ok then
        local title = tostring(s.t or "")
        local artists = tostring(s.a or "")
        local text = title
        if artists ~= "" then
            text = title ~= "" and (title .. " - " .. artists) or artists
        end
        if text ~= "" then
            return text
        end
    end
    local disp = tostring(s.d or "")
    if disp ~= "" then
        return disp
    end
    local title = tostring(s.t or "")
    local artists = tostring(s.a or "")
    local text = title
    if artists ~= "" then
        text = title ~= "" and (title .. " - " .. artists) or artists
    end
    text = text:gsub("[^%z\1-\127]", "?")
    if text == "" then
        text = "未知歌曲"
    end
    return text
end

local page_ref = nil

local function play_song(s)
    local fn = tostring(s.f or "")
    if fn == "" then
        pcall(UI.notify, tr("这首歌没有文件名，无法点播", "No filename for this song"), { seconds = 2 })
        return
    end
    pcall(vise.storage.set, "play_request", fn)
    pcall(vise.log, "[netease-playlist] play_request -> " .. fn)
    pcall(vise.timer.after, 1500, function()
        pcall(vise.storage.set, "play_request", "")
    end)
    pcall(UI.notify, tr("正在播放：", "Playing: ") .. row_text(s), { seconds = 2 })
    if page_ref ~= nil then
        UI.close_all()
    end
end

local function page_count(n)
    return math.max(1, math.ceil(n / PAGE_SIZE))
end

local function build_rows(tab)
    local rows = {}
    local total = #tab.songs
    local pages = page_count(total)
    if tab.page < 1 then
        tab.page = 1
    elseif tab.page > pages then
        tab.page = pages
    end
    local start = (tab.page - 1) * PAGE_SIZE + 1
    local stop = math.min(total, start + PAGE_SIZE - 1)
    for i = start, stop do
        local s = tab.songs[i]
        rows[#rows + 1] = UI.action(row_text(s), function()
            play_song(s)
        end)
    end
    if #rows == 0 then
        rows[1] = UI.info(tr("空", "Empty"), tr("歌曲池是空的", "Song pool is empty"))
    end
    return rows
end

local songs = lib.songs or {}
local by_src = {}
for _, s in ipairs(songs) do
    local src = tostring(s.s or "other")
    if SRC_NAME[src] == nil then
        src = "other"
    end
    by_src[src] = by_src[src] or {}
    table.insert(by_src[src], s)
end

local tabs_data = {}
tabs_data[#tabs_data + 1] = { name = tr("全部", "All"), songs = songs, page = 1 }
for _, src in ipairs(SRC_ORDER) do
    local list = by_src[src]
    if list and #list > 0 then
        tabs_data[#tabs_data + 1] = { name = SRC_NAME[src], songs = list, page = 1 }
    end
end

local page_tabs = {}
for i, t in ipairs(tabs_data) do
    page_tabs[i] = { name = t.name, rows = build_rows(t) }
end

local function page_title(tab)
    if cjk_ok then
        return string.format("歌单（%d 首）  %d/%d 页", #tab.songs, tab.page, page_count(#tab.songs))
    end
    return string.format("Playlist (%d songs)  %d/%d", #tab.songs, tab.page, page_count(#tab.songs))
end

local page_hints = cjk_ok
    and { { "accept", "播放" }, { "left", "上一页" }, { "right", "下一页" }, { "tab_left", "切换来源" } }
    or { { "accept", "Play" }, { "left", "Prev" }, { "right", "Next" }, { "tab_left", "Source" } }

local page = UI.page({
    title = page_title(tabs_data[1]),
    tabs = page_tabs,
    hints = page_hints,
})
page_ref = page

local last_tab = 1

local function refresh_rows(tab_idx)
    local tab = tabs_data[tab_idx]
    if tab == nil then
        return
    end
    local list = page:list()
    if list == nil then
        return
    end
    list.rows = build_rows(tab)
    list.selected = 1
    list.first = 1
    if type(list._fix_selection) == "function" then
        pcall(list._fix_selection, list, 1)
    end
    page.title = page_title(tab)
end

-- 不调用 UI.register：它会给 ui_kit 的 Mods 页加一条（中文在 Mods 页显示成 ??），
-- 还会绑定 F10 / 长按 LB + RB 打开 Mods 页 —— 游戏里切换物品按 LB+RB 会误弹该页。
-- 歌单只走自己的入口：电台轮盘打开（按住左键）+ START / F7。

-- ---------------------------------------------------------------------------
-- 电台状态：电台轮盘打开（按住十字键左 / 键盘左方向键）+ 当前是网易云电台
-- ---------------------------------------------------------------------------
local function station_hash()
    local ok, h = pcall(vise.native.call, "AUDIO::_GET_PLAYER_RADIO_STATION_HASH", "->u32")
    if ok and type(h) == "number" then
        return h
    end
    return 0
end

-- 电台轮盘是否打开：按住十字键左（手柄）或左方向键（键盘）。与 netease_lyrics.luau 的 wheel_open 一致
-- （VISE 的 pad_is_down 读的是 SDL3/XInput 手柄，看不到 VODKA 的键盘映射，所以键盘也要判）。
local function wheel_open()
    local okp, pad = pcall(vise.input.pad_is_down, "DPAD_LEFT")
    if okp and pad then
        return true
    end
    local okk, key = pcall(vise.input.is_down, "LEFT")
    if okk and key then
        return true
    end
    return false
end

local radio_ok = false
local check_at = -1.0

local function radio_ready(now)
    -- 轮盘每帧都判（松开左键立刻失效）；电台 hash 0.2s 缓存一次
    if now - check_at >= POLL_INTERVAL then
        check_at = now
        radio_ok = station_hash() == CUSTOM_HASH
    end
    return radio_ok and wheel_open()
end

-- 电台在播 / 歌单开着时，禁掉游戏的暂停菜单（START / Menu）。
-- 两个 control hash（正 / 备用）都禁，三个输入组（0/1/2）都试，尽量在游戏处理前压住。
-- ⚠ PAD::DISABLE_CONTROL_ACTION(padIndex, control, disable) 第三个参数 true 才是「禁用」，
--   false = 不禁用（2026-12-20 实机：以前传 false 等于没禁，翻页照样切台）。
local PAUSE_HASHES = { 0x1F0E4E75, 0x5F9E1F8E }
local function block_pause()
    for _, h in ipairs(PAUSE_HASHES) do
        for _, grp in ipairs({ 0, 1, 2 }) do
            pcall(vise.native.call, "PAD::DISABLE_CONTROL_ACTION", "i32,u32,b->", grp, h, true)
        end
    end
end

-- 歌单开着时禁掉电台轮盘 / 切台控制：十字键左（INPUT_VEH_RADIO_WHEEL）本来是打开电台轮盘、
-- 轮盘里再按左右切台；歌单页用十字键左右翻页时游戏也收到了 → 翻页顺带把歌台切走了。
-- 这些 hash 都是 joaat("INPUT_...")：VEH_RADIO_WHEEL 0x4915AC0A / RADIO_WHEEL_LR 0xF9FA6BC8 /
-- RADIO_WHEEL_UD 0x14C7291D / VEH_NEXT_RADIO 0x22E0F7E7 / VEH_PREV_RADIO 0x9785CE13 /
-- VEH_NEXT_RADIO_TRACK 0xF7FA2DDC / VEH_PREV_RADIO_TRACK 0x0A94C4FF。
-- ui_kit 的 BLOCK 只禁了 NEXT/PREV_RADIO，没禁轮盘本身，所以这里单独补上。
local RADIO_BLOCK = { 0x4915AC0A, 0xF9FA6BC8, 0x14C7291D, 0x22E0F7E7, 0x9785CE13, 0xF7FA2DDC, 0x0A94C4FF }
local function block_radio()
    for _, h in ipairs(RADIO_BLOCK) do
        for _, grp in ipairs({ 0, 1, 2 }) do
            -- 第三参必须是 true（禁用）；false 是不禁用，以前写 false 所以翻页仍会切台
            pcall(vise.native.call, "PAD::DISABLE_CONTROL_ACTION", "i32,u32,b->", grp, h, true)
        end
    end
end

-- 翻页键：十字键左/右（手柄）或 ←/→（键盘），只在歌单开着时响应。
-- 用 just_pressed（不是 is_down）：打开歌单时按住左键开轮盘的那一下不会立刻翻页。
local function page_key()
    local ok_l, pl = pcall(vise.input.pad_just_pressed, "DPAD_LEFT")
    if ok_l and pl then
        return -1
    end
    local ok_r, pr = pcall(vise.input.pad_just_pressed, "DPAD_RIGHT")
    if ok_r and pr then
        return 1
    end
    local ok_kl, kl = pcall(vise.input.just_pressed, "LEFT")
    if ok_kl and kl then
        return -1
    end
    local ok_kr, kr = pcall(vise.input.just_pressed, "RIGHT")
    if ok_kr and kr then
        return 1
    end
    return 0
end

vise.on_tick(function(dt)
    local now = 0.0
    local okc, c = pcall(vise.time.clock)
    if okc and type(c) == "number" then
        now = c
    end
    local ready = radio_ready(now)
    local open = UI.is_open(page)

    -- 电台在播时：START（手柄）/ F7（键盘）开关歌单。没开电台时不响应。
    if ready then
        local ok_s, start = pcall(vise.input.pad_just_pressed, "START")
        if ok_s and start then
            UI.toggle_open(page)
            open = UI.is_open(page)
        end
        local ok_k, f7 = pcall(vise.input.just_pressed, "F7")
        if ok_k and f7 then
            UI.toggle_open(page)
            open = UI.is_open(page)
        end
    end

    if open then
        local tab_idx = page.tab or 1
        local tab = tabs_data[tab_idx]
        local dir = page_key()
        if tab ~= nil and (tab_idx ~= last_tab or dir ~= 0) then
            if tab_idx ~= last_tab then
                last_tab = tab_idx
            end
            if dir ~= 0 then
                local pages = page_count(#tab.songs)
                local np = tab.page + dir
                if np < 1 then
                    np = pages
                elseif np > pages then
                    np = 1
                end
                tab.page = np
            end
            refresh_rows(tab_idx)
        end
    end

    -- 电台在播 或 歌单开着：持续屏蔽游戏暂停菜单（按 START 不会弹游戏菜单）
    if ready or open then
        block_pause()
    end
    -- 歌单开着：禁掉电台轮盘 / 切台（十字键左右只翻页，不切歌台）
    if open then
        block_radio()
    end

    UI.tick(dt)
end)

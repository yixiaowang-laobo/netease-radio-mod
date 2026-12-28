--!nonstrict
-- 云电台 · 歌单页（VISE ui_kit，游戏原生风格）
--
-- 打开：**按住十字键左（键盘左方向键）打开电台轮盘、且当前是云电台时**，
--       按手柄 START（≡ Menu 键）或键盘 F7 打开歌单；没开轮盘时不响应（START 仍是游戏自带的暂停菜单）。
--       再按一次 START 或 B 关闭。打开后仍会持续屏蔽游戏的暂停菜单（INPUT_FRONTEND_PAUSE）。
-- 列表：按来源分 tab（全部 / 网易云 / QQ / 酷狗 / 本地）；每行「歌名 - 歌手」，选中按 A = 播放这首歌。
--       每页 10 首（1436 首全放一个列表会超出 VISE 的 Luau 执行预算、on_tick 被停掉 → 歌单打不开）；
--       LB/RB 切来源，十字键左/右（键盘 ←/→）翻页，A 播放，B 关闭。
--       歌名显示中文：ui_kit_draw.luau 在游戏字体缺字形时回退到 scripts/lib/netease_cjk_atlas.png
--       （tools/sync_radio.py 生成）；没生成出图集时退回库里的拼音字段 d。
-- 点播：写 VISE storage 的 play_request = 文件名（本脚本的 .data/netease_playlist.json），
--       插件补丁（tools/localize_custom_radio.py 补丁 15）Cave A 每 ≤800ms 轮询读一次，
--       在 files_/order 里命中后设 order_pos + station_gen_++ → 换歌播目标；
--       1.5 秒后清空 play_request（用单调递增 play_req_seq 防旧定时器误清新请求）。
--       其它脚本（歌词脚本随机切回兜底）通过 bridge.play_queue 入队，由本脚本按 ≥0.9s 间隔消费写入。
-- 设置：最后一个 tab「设置」提供「正在播放 / 下一首」提示三档开关（1 全部开 / 2 仅轮盘内显示 / 3 全部关闭），
--       持久化在本脚本自己的 storage（hint_mode），并通过 bridge.hint_mode 共享给歌词脚本。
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

-- 操作日志（2026-12-22，Task #28）：歌单页的每次操作（打开/关闭、切来源、翻页、点播、点播被拒）
-- 都带 [HH:MM:SS] 记进 vise.log，面板「导出日志」会把 vise.log 一起导出。
-- vise.log 单条 256 字节上限：超长按 UTF-8 边界截断。
local function clip_bytes(s, maxb)
    s = tostring(s or "")
    if #s <= maxb then return s end
    local i = maxb
    while i > 0 do
        local b = string.byte(s, i + 1)
        if b == nil or b < 0x80 or b >= 0xC0 then break end
        i = i - 1
    end
    return s:sub(1, i) .. "..."
end

local function log_op(msg)
    local ok, t = pcall(vise.time.date, "%H:%M:%S")
    local stamp = (ok and type(t) == "string") and t or "--:--:--"
    pcall(vise.log, clip_bytes(string.format("[%s] [netease-playlist] %s", stamp, tostring(msg or "")), 220))
end

local page_ref = nil

-- 跨脚本共享桥（netease_radio_bridge）：只走内存共享 table，不在这里替别的脚本写 storage。
local bridge = nil
do
    local ok, mod = pcall(require, "netease_radio_bridge")
    if ok and type(mod) == "table" then
        bridge = mod
    end
end

local function clock_now()
    local okc, c = pcall(vise.time.clock)
    if okc and type(c) == "number" then
        return c
    end
    return 0.0
end

local hint_mode = 1
if bridge ~= nil and type(bridge.normalize_hint_mode) == "function" then
    local ok_h, saved_h = pcall(vise.storage.get, "hint_mode")
    if ok_h and saved_h ~= nil then
        hint_mode = bridge.normalize_hint_mode(saved_h)
    else
        hint_mode = bridge.normalize_hint_mode(bridge.hint_mode)
    end
    bridge.hint_mode = hint_mode
end

-- 写 play_request 到本脚本自己的 storage（netease_playlist.json）。
-- play_req_seq 单调递增：连续点两首或队列连续消费时，上一次 1.5s 的旧清空定时器不会误清新歌名。
local play_req_seq = 0
local last_queue_pop_at = -10.0

local function write_play_request(fn, label)
    play_req_seq = play_req_seq + 1
    local seq = play_req_seq
    pcall(vise.storage.set, "play_request", fn)
    pcall(vise.timer.after, 1500, function()
        if seq == play_req_seq then
            pcall(vise.storage.set, "play_request", "")
        end
    end)
    log_op("play_request -> " .. fn .. (label ~= nil and (" (" .. tostring(label) .. ")") or ""))
end

local function play_song(s)
    local fn = tostring(s.f or "")
    if fn == "" then
        log_op("play refused: no filename (" .. row_text(s) .. ")")
        pcall(UI.notify, tr("这首歌没有文件名，无法点播", "No filename for this song"), { seconds = 2 })
        return
    end
    if bridge ~= nil then
        -- 手动点歌优先：记录手动时间（歌词脚本 5 秒内让行），并清掉队列里未消费的自动兜底请求
        bridge.last_manual_play_at = clock_now()
        if type(bridge.clear_play_requests) == "function" then
            bridge.clear_play_requests()
        elseif type(bridge.play_queue) == "table" then
            bridge.play_queue = {}
        end
        last_queue_pop_at = clock_now()
    end
    write_play_request(fn, row_text(s))
    pcall(UI.notify, tr("正在播放：", "Playing: ") .. row_text(s), { seconds = 2 })
    if page_ref ~= nil then
        UI.close_all()
    end
end

local function page_count(n)
    return math.max(1, math.ceil(n / PAGE_SIZE))
end

local hint_row = nil

local function hint_detail_body(m)
    if m == 2 then
        return tr("当前：仅轮盘内显示\n\n只有按住十字键左（或左方向键）打开电台轮盘时，才在控制面板上方显示「正在播放 / 下一首」。正常驾驶时不弹 4 秒提示。\n\n左右方向键 / A / 右摇杆左右：切换档位\nLB / RB：切换标签\n\n注：只开关提示卡，不影响歌词本身，也不影响切歌逻辑。",
            "Now: Radio wheel only.\n\nHint cards appear above the control panel only while the radio wheel is open.\n\nLeft / Right: change option")
    elseif m == 3 then
        return tr("当前：全部关闭\n\n不显示任何「正在播放 / 下一首」提示卡（换歌不弹、轮盘内也不显示）。\n\n左右方向键 / A / 右摇杆左右：切换档位\nLB / RB：切换标签\n\n注：只开关提示卡，不影响歌词本身，也不影响切歌逻辑。",
            "Now: Off.\n\nHint cards are hidden everywhere.\n\nLeft / Right: change option")
    end
    return tr("当前：全部显示（默认）\n\n换歌后在左下角弹出 4 秒「正在播放 / 下一首」，按住左键打开轮盘时也在控制面板上方常显。\n\n左右方向键 / A / 右摇杆左右：切换档位\nLB / RB：切换标签\n\n注：只开关提示卡，不影响歌词本身，也不影响切歌逻辑。",
        "Now: Always show (default).\n\nHint cards appear for 4s on song change and stay visible above the control panel while the radio wheel is open.\n\nLeft / Right: change option")
end

local set_hint_mode

set_hint_mode = function(m)
    hint_mode = (bridge ~= nil and type(bridge.normalize_hint_mode) == "function") and bridge.normalize_hint_mode(m) or 1
    if bridge ~= nil then
        bridge.hint_mode = hint_mode
    end
    pcall(vise.storage.set, "hint_mode", hint_mode)
    if hint_row ~= nil then
        hint_row.index = hint_mode
        if type(hint_row.detail) == "table" then
            hint_row.detail.body = hint_detail_body(hint_mode)
        end
    end
    local labels = (not cjk_ok and bridge ~= nil and bridge.HINT_OPTIONS_EN)
        and bridge.HINT_OPTIONS_EN or { "全部显示", "仅轮盘内显示", "全部关闭" }
    log_op("hint_mode -> " .. hint_mode .. " (" .. tostring(labels[hint_mode] or "") .. ")")
end

local function build_rows(tab)
    if tab ~= nil and tab.settings then
        local opts = (not cjk_ok and bridge ~= nil and bridge.HINT_OPTIONS_EN)
            and bridge.HINT_OPTIONS_EN
            or (bridge ~= nil and bridge.HINT_OPTIONS) or { "全部显示", "仅轮盘内显示", "全部关闭" }
        hint_row = UI.choice(tr("正在播放 / 下一首 提示", "Now / Next hints"), opts, hint_mode, function(_opt, idx)
            set_hint_mode(idx)
        end)
        hint_row.detail = {
            title = tr("正在播放 / 下一首 提示", "Now / Next hints"),
            body = hint_detail_body(hint_mode),
        }
        return { hint_row }
    end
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
-- 最后一个标签：设置（「正在播放 / 下一首」提示三档开关放在 START 歌单菜单里）
tabs_data[#tabs_data + 1] = { name = tr("设置", "Settings"), settings = true, songs = {}, page = 1 }

local page_tabs = {}
for i, t in ipairs(tabs_data) do
    page_tabs[i] = { name = t.name, rows = build_rows(t) }
end

local function page_title(tab)
    if tab ~= nil and tab.settings then
        return tr("歌单 · 设置", "Playlist · Settings")
    end
    if cjk_ok then
        return string.format("歌单（%d 首）  %d/%d 页", #tab.songs, tab.page, page_count(#tab.songs))
    end
    return string.format("Playlist (%d songs)  %d/%d", #tab.songs, tab.page, page_count(#tab.songs))
end

local page_hints = cjk_ok
    and { { "accept", "播放" }, { "btn_rs_left", "上一页" }, { "btn_rs_right", "下一页" }, { "tab_left", "切换来源" } }
    or { { "accept", "Play" }, { "btn_rs_left", "Prev" }, { "btn_rs_right", "Next" }, { "tab_left", "Source" } }
local settings_hints = cjk_ok
    and { { "left", "左右调档" }, { "accept", "切档" }, { "tab_left", "切标签" } }
    or { { "left", "Change" }, { "accept", "Cycle" }, { "tab_left", "Tabs" } }

local page = UI.page({
    title = page_title(tabs_data[1]),
    tabs = page_tabs,
    hints = page_hints,
    -- 页脚操作提示上移 80 单位（1080 高坐标，随分辨率自动缩放）：
    -- 原来贴在底部（约 95% 屏高）会和游戏自己的右下角按键提示（「B 跳舞」等）叠在一起。
    hints_lift = 80,
})
page_ref = page

local last_tab = 1
local last_open = false

local function refresh_rows(tab_idx)
    local tab = tabs_data[tab_idx]
    if tab == nil then
        return
    end
    local t_entry = page.tabs and page.tabs[tab_idx]
    local list = (t_entry and t_entry.list) or page:list()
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
    page.extra_hints = tab.settings and settings_hints or page_hints
end

-- 不调用 UI.register：它会给 ui_kit 的 Mods 页加一条（中文在 Mods 页显示成 ??），
-- 还会绑定 F10 / 长按 LB + RB 打开 Mods 页 —— 游戏里切换物品按 LB+RB 会误弹该页。
-- 歌单只走自己的入口：电台轮盘打开（按住左键）+ START / F7。

-- ---------------------------------------------------------------------------
-- 电台状态：电台轮盘打开（按住十字键左 / 键盘左方向键）+ 当前是云电台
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
-- 2026-12-20 21:22 实机日志定位：按十字键左时 INPUT_GAME_MENU_LEFT (0xAD7FCC5B) /
-- INPUT_FRONTEND_LEFT (0xA65EBAB4) 为 true，紧接着电台就被切走 —— 游戏的电台轮盘走的是
-- 「前端/菜单」方向键，不是上面那组车载电台 control。把三组方向键（game menu / script pad /
-- frontend 的 left/right/up/down）一起禁掉；ui_kit 菜单的按键读取有 vise.input 的 pad / 键盘
-- 兜底（不走 IS_CONTROL_PRESSED），所以歌单翻页、上下选行不受影响。
local NAV_BLOCK = {
    0xAD7FCC5B, 0x1AF81D9E, 0xA65EBAB4, -- left  (game menu / script pad / frontend)
    0x65F9EC5B, 0x82A9B758, 0xDEB34313, -- right
    0x911CB09E, 0x0DC15ADD, 0x6319DB71, -- up
    0x4403F97F, 0xB1DA5574, 0x05CA7C52, -- down
}
local dbg_dis_logged = false
local function block_radio()
    local first = not dbg_dis_logged
    for _, list in ipairs({ RADIO_BLOCK, NAV_BLOCK }) do
        for _, h in ipairs(list) do
            for _, grp in ipairs({ 0, 1, 2 }) do
                -- 第三参必须是 true（禁用）；false 是不禁用，以前写 false 所以翻页仍会切台
                local ok, err = pcall(vise.native.call, "PAD::DISABLE_CONTROL_ACTION", "i32,u32,b->", grp, h, true)
                if first and not ok then
                    pcall(vise.log, "[netease-playlist] dbg disable err: " .. tostring(err))
                end
            end
        end
    end
    if first then
        dbg_dis_logged = true
        pcall(vise.log, "[netease-playlist] dbg block_radio first call ok")
    end
end

-- 诊断（2026-12-20 21:2x：翻页仍切台时定位是 hash 不对还是 DISABLE 没生效）：
-- 歌单打开时每 0.25s 读一次候选 control，按下时把命中的 hash 打进日志。
-- 日志里出现 "dbg pressed: xxx=1" → 该 hash 就是游戏在读的 control；
-- 一个都没有 → 候选 hash 不对（GTA6 换了 control）。
local DBG_HASHES = {
    { "VEH_RADIO_WHEEL", 0x4915AC0A }, { "RADIO_WHEEL_LR", 0xF9FA6BC8 }, { "RADIO_WHEEL_UD", 0x14C7291D },
    { "VEH_NEXT_RADIO", 0x22E0F7E7 }, { "VEH_PREV_RADIO", 0x9785CE13 },
    { "VEH_NEXT_TRACK", 0xF7FA2DDC }, { "VEH_PREV_TRACK", 0x0A94C4FF },
    { "NEXT_RADIO", 0x2C50A1BB }, { "PREV_RADIO", 0xDA8E6051 }, { "RADIO_WHEEL", 0x964B5966 },
    { "VEH_RADIO_WHEEL_LR", 0x8FDF44CF },
    { "GAME_MENU_LEFT", 0xAD7FCC5B }, { "FRONTEND_LEFT", 0xA65EBAB4 },
    { "GAME_MENU_RIGHT", 0x65F9EC5B }, { "FRONTEND_RIGHT", 0xDEB34313 },
}
local dbg_last = -1.0
local function dbg_probe(now)
    if now - dbg_last < 0.25 then
        return
    end
    dbg_last = now
    local hits = {}
    for _, it in ipairs(DBG_HASHES) do
        local okp, pr = pcall(vise.native.call, "PAD::IS_CONTROL_PRESSED", "i32,u32->b", 0, it[2])
        if okp and pr then
            hits[#hits + 1] = it[1]
        end
    end
    if #hits > 0 then
        pcall(vise.log, "[netease-playlist] dbg pressed: " .. table.concat(hits, " "))
    end
end

-- 翻页键：手柄右摇杆左右（RX 轴，推一下翻一页，回中后才算下一次）或键盘 PageUp / PageDown。
-- ⚠ 不能用十字键左右：2026-12-20 21:29 实机确认——GTA6 车载 DpadLeft 是引擎层直接读手柄输入
--   打开电台轮盘/切台的，DISABLE_CONTROL_ACTION 拦不住（禁了 frontend/game menu left 后
--   IS_CONTROL_PRESSED 已经是 false，电台照样被切走；只有左键会切、右键不会）。
--   右摇杆左右在车里只转镜头，不碰电台。
local rx_armed = true
local function page_key()
    local rx = 0.0
    local ok_rx, v = pcall(vise.input.pad_axis, "RX")
    if ok_rx and type(v) == "number" then
        rx = v
    end
    if rx_armed and rx <= -0.6 then
        rx_armed = false
        return -1
    elseif rx_armed and rx >= 0.6 then
        rx_armed = false
        return 1
    elseif rx > -0.3 and rx < 0.3 then
        rx_armed = true
    end
    local ok_kl, kl = pcall(vise.input.just_pressed, "PAGEUP")
    if ok_kl and kl then
        return -1
    end
    local ok_kr, kr = pcall(vise.input.just_pressed, "PAGEDOWN")
    if ok_kr and kr then
        return 1
    end
    return 0
end

log_op("loaded rev 2026-12-20-2130")

local function tab_state(tab_idx)
    local tab = tabs_data[tab_idx or 1]
    if tab == nil then
        return "tab=? page=?"
    end
    if tab.settings then
        return string.format("tab=%s hint_mode=%d", tostring(tab.name), hint_mode)
    end
    return string.format("tab=%s page=%d/%d (%d songs)", tostring(tab.name), tab.page, page_count(#tab.songs), #tab.songs)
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
            log_op("START -> " .. (open and "open " or "close ") .. (open and tab_state(page.tab or 1) or ""))
        end
        local ok_k, f7 = pcall(vise.input.just_pressed, "F7")
        if ok_k and f7 then
            UI.toggle_open(page)
            open = UI.is_open(page)
            log_op("F7 -> " .. (open and "open " or "close ") .. (open and tab_state(page.tab or 1) or ""))
        end
    end

    if open then
        local tab_idx = page.tab or 1
        local tab = tabs_data[tab_idx]
        if tab ~= nil and (tab_idx ~= last_tab or not last_open) then
            if tab_idx ~= last_tab then
                last_tab = tab_idx
                log_op("tab -> " .. tab_state(tab_idx))
            end
            refresh_rows(tab_idx)
        end
        if tab ~= nil then
            local dir = page_key()
            if dir ~= 0 then
                if tab.settings then
                    -- 设置 tab 里右摇杆左/右（或 PageUp/PageDown）直接循环三档，不翻歌曲页
                    local nm = ((hint_mode - 1 + dir) % 3) + 1
                    set_hint_mode(nm)
                else
                    local pages = page_count(#tab.songs)
                    local np = tab.page + dir
                    if np < 1 then
                        np = pages
                    elseif np > pages then
                        np = 1
                    end
                    tab.page = np
                    log_op(string.format("page %s -> %d/%d (%s)", dir > 0 and "next" or "prev", tab.page, pages, tostring(tab.name)))
                    refresh_rows(tab_idx)
                end
            end
        end
    else
        last_tab = -1   -- 关闭后重置：下次打开（哪怕停在设置 tab）也会刷新行、标题和底部按键提示
    end
    last_open = open

    -- 消费歌词脚本放进 bridge 的点播队列（随机切回兜底用），写到本脚本自己的 play_request：
    -- 间隔 ≥0.9s（大于 Cave A 的 800ms 轮询上限）保证每条在写下一条前已被插件读取。
    if bridge ~= nil and type(bridge.play_queue) == "table" and #bridge.play_queue > 0
            and (now - last_queue_pop_at) >= 0.9 then
        local fn = bridge.pop_play_request()
        if type(fn) == "string" and fn ~= "" then
            write_play_request(fn, "bridge queue")
        end
        last_queue_pop_at = now
    end
    if bridge ~= nil then
        bridge.hint_mode = hint_mode
    end

    -- 电台在播 或 歌单开着：持续屏蔽游戏暂停菜单（按 START 不会弹游戏菜单）
    if ready or open then
        block_pause()
    end
    -- 歌单开着：禁掉电台轮盘 / 切台（十字键左右只翻页，不切歌台）
    if open then
        block_radio()
        dbg_probe(now)
    end

    UI.tick(dt)
end)

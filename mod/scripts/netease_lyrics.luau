--!nonstrict
-- 网易云电台歌词 HUD v3（离线版：不需要后台服务）
--
-- 显示：VISE overlay（ImGui）自绘，固定在屏幕右下角：
--   当前句 = 大字（白字黑边底图，已唱过的部分用 GTA6 粉从左到右扫过，卡拉OK进度），
--   下面一行 = 下一句（小一号、半透明）；左边一条粉→橙渐变强调条，背后一块半透明深色圆角底。
--   歌词文字由 tools/lyrics_pregen.py 用 PIL 预渲染成透明长条 PNG（scripts/lyrics/*.png），
--   本脚本用 draw_image + 染色 + push_clip_rect 裁剪出来（VISE 0.5.2 的 ImGui 字体没有中文字形，
--   所以中文只能走贴图）。
-- 歌曲识别：每 0.15s 用 VISE::_GET_TEXT_LABEL 读 Custom Radio 写进游戏文字表的歌名/歌手标签
--   （joaat("9900000+n" + "S"/"A")，n 每换一首 +1；见下方 probe_song 注释），
--   按「歌手 - 歌名」查 scripts/lib/netease_lyrics_library.luau；
--   歌名一变就重置计时，用 vise.time.clock() 的真实时间画进度（不依赖任何后台进程）。
--   进度同步：轮盘打开时手柄 LT/RT 快退/快进由 Custom Radio 插件处理（轻按 ±1s、深按 ±5s、
--   按住每 250ms 一次），本脚本读同一组扳机输入把 state.t 按相同规则步进；
--   游戏暂停（暂停菜单，GET_GAME_TIMER 停走）时冻结计时，恢复后继续。
--   ⚠ 不要定时调用 AUDIO::_FIND_ENTITY_RADIO_SONG_TEXT：会被 Custom Radio 当成「音箱界面
--   正在查询」，让它左下角控制面板/进度条一直收不起来。
--   ⚠ 不要用 AUDIO::_GET_CURRENT_TRACK_TIME 校准进度：实测它返回的秒数不跟着 Custom 电台
--   的歌走（会停在别的值上把歌词锁死）。
-- 数据：scripts/lib/netease_lyrics_library.luau 由 tools/lyrics_pregen.py 预生成（全部歌曲的时间轴 +
--   每行宽度 + 分页 + 查表索引），换歌/换歌单后重新运行预生成（05-预生成歌词.bat / 同步歌单时自动跑）。
-- 开关：当前电台是「网易云电台」（hash 0xF60CF1EA）时按手柄 Y 打开/关闭，仅限网易云电台；
--       状态存 vise.storage 的 lyrics_on（默认开，跨会话记住）。

local CUSTOM_HASH = 0xF60CF1EA
local STORAGE_KEY = "lyrics_on"
local STORAGE_LABEL_KEY = "lyrics_label_id"   -- 上次识别到的歌曲文字标签 id（热重载后直接命中）
local PROBE_INTERVAL = 0.15     -- 歌曲名探测间隔（秒）
local PAUSE_SAME_TICKS = 3      -- MISC::GET_GAME_TIMER 连续这么多个 tick 没变 = 游戏暂停（~0.1-0.15s）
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
    t = 0.0,            -- 当前歌曲已播放秒数（歌名一变就清零，按真实时间累加）
    probe = PROBE_INTERVAL,
    label_id = nil,     -- 当前歌曲文字标签 id（9900000+n）
    label_saved = nil,  -- 上次写进 vise.storage 的标签 id
    scan_idx = 0,       -- 找标签时的线性扫描指针（0..9999）
    last_clock = nil,   -- 上一帧的 vise.time.clock（真实经过时间）
    gt = nil,           -- 上一帧 MISC::GET_GAME_TIMER
    gt_same = 0,        -- 游戏时钟连续没变的 tick 数（判断暂停）
    paused = false,     -- 游戏暂停（暂停菜单/加载）：冻结歌词时间
    seek_logs = 0,      -- 已记录的 seek 日志条数（每次触发记一条，带 rt/lt 原始值，排查用）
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

-- 诊断日志：只在探测结果变化时记一条（最多 20 条）
local dbg_last = ""
local dbg_count = 0
local function dbg(key, msg)
    if key == dbg_last then
        return
    end
    dbg_last = key
    dbg_count = dbg_count + 1
    if dbg_count <= 20 then
        pcall(vise.log, "[netease-lyrics] probe: " .. msg)
    end
end

-- 文字标签 hash → (字符串, 长度)：VISE 用游戏自己的文字表查找；Custom Radio 的文本钩子会把
-- 歌曲/歌手的标签换成它写进去的歌名/歌手；标签不存在/加载不了时返回 ("", n)
local function read_label(label)
    if type(label) ~= "number" or label == 0 then
        return "", -1
    end
    local n = ncall("VISE::_GET_TEXT_LABEL", "u32,buf,i32->i32", label, label_buf, LABEL_BUF_SIZE)
    if type(n) ~= "number" or n <= 0 then
        return "", n
    end
    local ok, s = pcall(buffer.readstring, label_buf, 0, n)
    if ok and type(s) == "string" then
        return s, n
    end
    return "", n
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

-- ---------------------------------------------------------------------------
-- 当前歌曲识别：**不要**每帧/定时调用 AUDIO::_FIND_ENTITY_RADIO_SONG_TEXT——Custom Radio
-- 把「非车辆实体（步行音箱屏）来问歌曲文字」当成音箱界面正在打开的证据（400ms 超时），
-- 我们一调它那些控制面板/进度条就永远收不起来。
-- 改成直接读 Custom Radio 写进游戏文字表的歌名/歌手标签：每换一首歌它把标签设成
-- joaat("9900000+n" + "S") / joaat("9900000+n" + "A")（n 从 0 起每首 +1，模 10000；
-- 见插件 text_hook.cpp 的 text_hook_set_song）。用 VISE::_GET_TEXT_LABEL 按 id 探：
-- 先从上次的 n 往后看几个，没有就从扫描指针线性扫一小段。不进 song_hook，不影响它的 HUD 状态。
local SONG_LABEL_BASE = 9900000
local SONG_LABEL_MOD = 10000
local SONG_SCAN_PER_PROBE = 64
local SONG_HEAD_SCAN = 32       -- 每次找不到时固定先扫 0..31（刚就绪时 n 很小）

-- 上次的标签 id 存进 vise.storage：脚本热重载（同一局游戏）后第一次探测就能命中。
-- ⚠ 游戏重启后插件的 n 会从 0 重新数，旧 id 失效——所以 scan_idx 固定从 0 起，
-- 旧 id 附近找不到时也把 scan_idx 重置回 0，避免从旧偏移一路扫一整圈（10000 个 id ≈ 20 秒）。
do
    local ok, v = pcall(vise.storage.get, STORAGE_LABEL_KEY)
    if ok and type(v) == "number" and v >= SONG_LABEL_BASE and v < SONG_LABEL_BASE + SONG_LABEL_MOD then
        state.label_id = math.floor(v)
        state.label_saved = state.label_id
    end
end

local MOD32 = 4294967296

-- ---------------------------------------------------------------------------
-- 游戏曲目时间（AUDIO::_GET_CURRENT_TRACK_TIME）自动验证
-- ---------------------------------------------------------------------------
-- 如果游戏对网易云电台的 hash 真的返回「Custom 当前歌曲的已播秒数」，那它是最准的时间源
-- （任何来源的 LT/RT/拖动 seek 都会自动跟上）。但它也可能是 0 或别的值，所以不能直接信：
--   1) 先要求 |nt - state.t| <= 3（和当前计时对得上）作为候选；
--   2) 0.5 秒后 nt 必须跟着真实时间涨了差不多 0.5 秒 → 认定有效，之后以 nt 为准（每 0.25s 采样）；
--   3) 有效期间 nt 超过 1.5 秒没变化 → 认定不可信，本曲永久放弃，回到「真实时钟 + LT/RT 模拟」。
-- 切歌时重置重新验证。
local native = { next_at = 0.0, cand_nt = nil, cand_t = 0.0, ok = false, bad = false, last_nt = -1.0, last_t = 0.0 }

local function native_reset()
    native.cand_nt = nil
    native.ok = false
    native.bad = false
    native.last_nt = -1.0
    native.next_at = 0.0
end

local function native_track_time()
    if native.bad then
        return nil
    end
    local ok, v = pcall(vise.native.call, "AUDIO::_GET_CURRENT_TRACK_TIME", "u32->f32", CUSTOM_HASH)
    if not ok then
        native.bad = true
        log_once("ntime_err", "[netease-lyrics] track time native error: " .. tostring(v))
        return nil
    end
    if type(v) == "number" and v > 0.0 and v < 36000.0 then
        return v
    end
    return nil
end

local function sync_native_time(now)
    if native.bad or now < native.next_at then
        return
    end
    native.next_at = now + 0.25
    local nt = native_track_time()
    if nt == nil then
        native.cand_nt = nil
        if native.ok then
            native.ok = false
            native.last_nt = -1.0
        end
        return
    end
    if native.ok then
        if nt == native.last_nt then
            if now - native.last_t > 1.5 then
                native.ok = false
                native.bad = true
                pcall(vise.log, "[netease-lyrics] native track time stalled -> ignored")
            end
            return
        end
        native.last_nt = nt
        native.last_t = now
        state.t = nt
        return
    end
    if native.cand_nt == nil then
        if math.abs(nt - state.t) <= 3.0 then
            native.cand_nt = nt
            native.cand_t = now
        end
        return
    end
    local el = now - native.cand_t
    if el >= 0.5 then
        local diff = math.abs((nt - native.cand_nt) - el)
        if diff <= math.max(0.6, el * 0.45) then
            native.ok = true
            native.last_nt = nt
            native.last_t = now
            state.t = nt
            pcall(vise.log, "[netease-lyrics] native track time verified -> syncing (nt=" .. string.format("%.2f", nt) .. ")")
        else
            native.cand_nt = nil
        end
    end
end
local bit_bxor, bit_lshift, bit_rshift = bit32.bxor, bit32.lshift, bit32.rshift

-- 与游戏 / Custom Radio 相同的 joaat（ASCII 大小写不敏感；这里只用于「数字+S/A」短串）。
-- 用 bit32（VISE 已开放的标准库，uint32 语义）避免 Luau 位运算的符号歧义。
local function joaat(s)
    local h = 0
    for i = 1, #s do
        local c = string.byte(s, i)
        if c >= 65 and c <= 90 then
            c = c + 32
        end
        h = (h + c) % MOD32
        h = (h + bit_lshift(h, 10)) % MOD32
        h = bit_bxor(h, bit_rshift(h, 6))
    end
    h = (h + bit_lshift(h, 3)) % MOD32
    h = bit_bxor(h, bit_rshift(h, 11))
    h = (h + bit_lshift(h, 15)) % MOD32
    return h
end

local function song_label(id, which)
    local s = read_label(joaat(tostring(id) .. which))
    return s
end

local function probe_song()
    if lib == nil then
        if not state.lib_missing then
            state.lib_missing = true
            pcall(vise.log, "[netease-lyrics] library missing: run tools/lyrics_pregen.py (05-预生成歌词.bat)")
        end
        return
    end
    local title, artist, found_id = "", "", nil
    -- 1) 从上次找到的 id 往后看几个（每换一首歌 n+1）
    if state.label_id ~= nil then
        for step = 0, 6 do
            local id = SONG_LABEL_BASE + ((state.label_id - SONG_LABEL_BASE + step) % SONG_LABEL_MOD)
            local t = song_label(id, "S")
            if t ~= "" then
                title, found_id = t, id
                artist = song_label(id, "A")
                break
            end
        end
        if found_id == nil then
            state.label_id = nil
            state.scan_idx = 0
        end
    end
    -- 2) 固定先扫 0..SONG_HEAD_SCAN-1：网易云电台刚就绪时插件把歌曲标签设成 9900000+n（n 从 0 起），
    --    这样第一次探测就能命中。之前只有线性扫描指针——刚打开电台时标签还没写，指针空扫越过 0，
    --    等标签创建后要绕一整圈 10000 个 id（≈23 秒）才扫回 0，表现为「刚开网易云电台按 Y 没反应、
    --    切好几首歌后才有歌词」。
    if found_id == nil then
        for idx = 0, SONG_HEAD_SCAN - 1 do
            local id = SONG_LABEL_BASE + idx
            local t = song_label(id, "S")
            if t ~= "" then
                title, found_id = t, id
                artist = song_label(id, "A")
                break
            end
        end
    end
    -- 3) 还不知道 / 上次的已经失效：从扫描指针线性扫一小段（兜底）
    if found_id == nil then
        for _ = 1, SONG_SCAN_PER_PROBE do
            local idx = state.scan_idx
            state.scan_idx = (idx + 1) % SONG_LABEL_MOD
            local id = SONG_LABEL_BASE + idx
            local t = song_label(id, "S")
            if t ~= "" then
                title, found_id = t, id
                artist = song_label(id, "A")
                break
            end
        end
    end
    if found_id ~= nil then
        state.label_id = found_id
        state.scan_idx = (found_id - SONG_LABEL_BASE + 1) % SONG_LABEL_MOD
        if state.label_saved ~= found_id then
            state.label_saved = found_id
            pcall(vise.storage.set, STORAGE_LABEL_KEY, found_id)
        end
    end
    local dmsg = string.format("id=%s scan=%d t=[%s] a=[%s]", tostring(found_id), state.scan_idx, title, artist)
    dbg(dmsg, dmsg)
    if title == "" then
        return
    end
    local key = (artist ~= "" and (artist .. " - " .. title)) or title
    if key == state.key then
        return
    end
    state.key = key
    state.t = 0.0
    native_reset()
    state.entry, state.entry_idx = lookup(key)
    if state.entry ~= nil then
        pcall(vise.log, "[netease-lyrics] song: " .. key .. " -> entry " .. tostring(state.entry_idx)
            .. " (" .. tostring(#state.entry.lines) .. " lines)")
    else
        pcall(vise.log, "[netease-lyrics] song: " .. key .. " -> not in library")
    end
end

-- ---------------------------------------------------------------------------
-- 进度同步：LT/RT 快退快进（不用 native，删掉了不可靠的 AUDIO::_GET_CURRENT_TRACK_TIME）
-- ---------------------------------------------------------------------------
-- Custom Radio 在轮盘/音箱界面打开时响应 LT/RT（plugin.cpp 的 WheelSeek::poll）：
--   扳机 > 30/255 算按下；轻按 ±1 秒、> 200/255 深按 ±scrub_step_seconds 秒；
--   同方向按住每 250ms 重复一次；轮盘打开前就按着的扳机要先松开才生效（blocked）。
-- 歌词计时是本脚本自己加的，读不到插件内部进度，所以这里按同样的规则把 state.t 一起步进。
local SEEK_REPEAT = 0.25
local SEEK_STEP_SECONDS = 5      -- 与 mod/plugins/gta6-custom-radio/radio.ini 的 scrub_step_seconds 一致
local SEEK_ON = 30 / 255
local SEEK_FULL = 200 / 255

local seek = { blocked_lt = false, blocked_rt = false, dir = 0, repeat_at = 0.0 }

local function seek_update(now, apply)
    local ok_l, lt = pcall(vise.input.pad_axis, "LT")
    local ok_r, rt = pcall(vise.input.pad_axis, "RT")
    if not ok_l or type(lt) ~= "number" then
        lt = 0.0
    end
    if not ok_r or type(rt) ~= "number" then
        rt = 0.0
    end
    local lt_down = lt > SEEK_ON
    local rt_down = rt > SEEK_ON
    local ok_w, wheel = pcall(vise.input.pad_is_down, "DPAD_LEFT")
    if not ok_w then
        wheel = false
    end
    if not (wheel and state.on_custom and apply) then
        -- 轮盘没开（或不在网易云电台 / 暂停）：插件此时不响应，按着的键记为 blocked
        seek.blocked_lt = lt_down
        seek.blocked_rt = rt_down
        seek.dir = 0
        return
    end
    seek.blocked_lt = seek.blocked_lt and lt_down
    seek.blocked_rt = seek.blocked_rt and rt_down
    local p_lt = lt_down and not seek.blocked_lt
    local p_rt = rt_down and not seek.blocked_rt
    local dir = (p_rt and 1 or 0) - (p_lt and 1 or 0)
    if dir == 0 then
        seek.dir = 0
        return
    end
    if dir == seek.dir and now < seek.repeat_at then
        return
    end
    seek.dir = dir
    seek.repeat_at = now + SEEK_REPEAT
    local full = (p_rt and dir > 0 and rt > SEEK_FULL) or (p_lt and dir < 0 and lt > SEEK_FULL)
    local sec = full and SEEK_STEP_SECONDS or 1
    state.t = state.t + dir * sec
    if state.t < 0 then
        state.t = 0.0
    end
    if state.seek_logs < 80 then
        state.seek_logs = state.seek_logs + 1
        pcall(vise.log, string.format("[netease-lyrics] seek %s %ds (rt=%.3f lt=%.3f) t=%.1f",
            dir > 0 and "forward" or "back", sec, rt, lt, state.t))
    end
end

vise.on_tick(function(dt)
    -- 时间基准：MISC::GET_GAME_TIMER（毫秒，真实 1:1；暂停菜单/加载/过场时停走）。
    -- ⚠ 不能用 vise.time.clock() 当墙钟：它是 Luau 的 os.clock（本进程 CPU 时间），
    --   游戏占空比低时走得比真实时间慢 → 歌词越走越慢、LT/RT 的 250ms 重复也变慢（歌词偏慢的原因）。
    --   VISE 的 on_tick 的 dt 也不行（tick 低于 60Hz 时被截断）。两处都只作 fallback。
    local gt = ncall("MISC::GET_GAME_TIMER", "->i32")
    local now = 0.0
    local dt_real = 0.0
    if type(gt) == "number" then
        if state.gt ~= nil and gt ~= state.gt then
            local d = gt - state.gt
            if d < 0 then
                d = d + 4294967296
            end
            dt_real = d / 1000.0
            if dt_real > 2.0 then
                dt_real = 2.0
            end
        end
        if state.gt == nil or gt ~= state.gt then
            state.gt = gt
            state.gt_same = 0
        else
            state.gt_same = state.gt_same + 1
        end
        now = gt / 1000.0
        -- 暂停：游戏时钟连续几个 tick 没变（正常每个 tick 都会前进）——暂停菜单/加载/过场，
        -- 和插件 g_game_paused 一致；期间冻结 state.t、不探测、不响应 LT/RT。
        local paused = state.gt_same >= PAUSE_SAME_TICKS
        if paused ~= state.paused then
            state.paused = paused
            pcall(vise.log, "[netease-lyrics] game " .. (paused and "paused (lyrics frozen)" or "resumed"))
        end
    else
        local okc, c = pcall(vise.time.clock)
        now = (okc and type(c) == "number") and c or 0.0
        dt_real = now - (state.last_clock or now)
        if dt_real < 0 then
            dt_real = 0.0
        elseif dt_real > 0.5 then
            dt_real = 0.5
        end
        state.last_clock = now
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
        if not state.paused then
            state.probe = state.probe + dt_real
            if state.probe >= PROBE_INTERVAL then
                state.probe = 0.0
                local ok, err = pcall(probe_song)
                if not ok then
                    log_once("probe", "[netease-lyrics] probe error: " .. tostring(err))
                end
            end
        end
    else
        state.probe = PROBE_INTERVAL
    end

    if state.key ~= nil then
        if state.paused then
            seek_update(now, false)
        else
            state.t = state.t + dt_real
            seek_update(now, true)
            if state.on_custom then
                sync_native_time(now)
            end
        end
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
    local text_right = tonumber(lib.text_right) or 1548
    local right = sw - sw * RIGHT_FRAC
    local bottom = sh * BOTTOM_FRAC

    -- 文字在长条 PNG 里是右对齐到 text_right（1548），离长条右边缘还有 strip_w - text_right 的空白；
    -- 所以屏幕上文字的右边缘 = 长条左缘 x0 + text_right * 缩放，而不是长条右缘 right。
    -- 染色裁剪和背景底都必须以文字真实边缘为准，否则左边会空出 strip_w - text_right 那一截。
    -- ---- 情况 A：有当前句，可带下一句 ----
    if cur ~= nil and not nol then
        local ds = STRIP_SCALE * s
        local rowH = line_h * ds
        local stripW = strip_w * ds
        local stripH = strip_h * ds
        local x0 = right - stripW
        local curW = (tonumber(cur[3]) or 0) * ds
        local cur_edge = x0 + text_right * ds

        local has_nxt = nxt ~= nil
        local ds2 = STRIP_SCALE * NEXT_SCALE * s
        local rowH2 = line_h * ds2
        local stripW2 = strip_w * ds2
        local stripH2 = strip_h * ds2
        local x02 = right - stripW2
        local nxtW = 0
        local nxt_edge = 0
        if has_nxt then
            nxtW = (tonumber(nxt[3]) or 0) * ds2
            nxt_edge = x02 + text_right * ds2
        end

        local gap = 4 * s
        local next_top = 0
        local cur_top = bottom - rowH
        if has_nxt then
            next_top = bottom - rowH2
            cur_top = next_top - gap - rowH
        end

        -- 半透明深色圆角底（包住两行文字的真实范围）
        local block_left = cur_edge - curW
        local block_right = cur_edge
        if has_nxt then
            block_left = math.min(block_left, nxt_edge - nxtW)
            block_right = math.max(block_right, nxt_edge)
        end
        local blockW = block_right - block_left
        local padL = 26 * s
        local padR = 18 * s
        local padV = 9 * s
        local back_x = block_left - padL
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
                clip_push(cur_edge - curW, cur_top - 2 * s, curW * frac, rowH + 4 * s)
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
    local edge = x0 + text_right * ds
    local top = bottom - rowH

    local padL = 26 * s
    local padR = 18 * s
    local padV = 8 * s
    local back_x = edge - w - padL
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

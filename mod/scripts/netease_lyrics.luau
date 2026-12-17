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
--   歌名一变就重置计时，用 vise.time.clock()（墙钟/单调时钟，1:1 真实时间）画进度（不依赖任何后台进程）。
--   进度同步：快进/快退已整体禁用（asi 补丁 seek_by 入口 ret），歌曲不会再被拖动；
--   **切到网易云电台（离开 >= 3 秒）时插件会随机换一首新歌从头播**（asi 补丁 13：恢复块永远走
--   「换下一首」分支 + 溢出量清零；radio.ini shuffle=1 时选歌前重新洗牌）。
--   歌词不靠「切回那一刻」归零，而是靠 probe 认到的歌曲标签 id：id 变了 = 换了新歌 → t 归零；
--   id 没变 = 切走不足 3 秒、插件没换歌 → 保持 t（⚠ 不能在切回时无条件归零，否则会与歌曲错位）。
--   ⚠ 插件「离开 >= 3 秒」的门槛**不能去掉**：换歌分支不会把 was_playing 置 1，去掉门槛后
--   每轮 worker 循环都会再换一首 → 歌曲不停切换（vise.log 刷 custom-radio: next track）。
--   游戏暂停（暂停菜单/加载/过场：MISC::GET_GAME_TIMER 在墙钟上停走超过 0.5s）时冻结计时。
--   ⚠ 计时不要用 MISC::GET_GAME_TIMER：按住十字键左打开电台轮盘时游戏会减速（时间膨胀），
--   游戏时钟变慢 → 歌词跟着变慢/停住，而歌是正常播的。GET_GAME_TIMER 只用于判断暂停。
--   ⚠ 不要定时调用 AUDIO::_FIND_ENTITY_RADIO_SONG_TEXT：会被 Custom Radio 当成「音箱界面
--   正在查询」，让它左下角控制面板/进度条一直收不起来。
--   ⚠ 不要用 AUDIO::_GET_CURRENT_TRACK_TIME 校准进度：实测它返回的秒数不跟着 Custom 电台
--   的歌走（会停在别的值上把歌词锁死）。
-- 歌词速度微调：呼出电台轮盘（按住十字键左）时 **RT = 加快歌词、LT = 减慢歌词**（每档 ±0.1 秒，
--   范围 ±4 秒）。⚠ **偏移量不跨会话记住，也不跨歌继承**：每次进游戏、以及每次换歌都从 0
--   （歌词原本的速度）开始，只对当前这一首歌有效 —— 每首歌都从头播，上次调出来的偏移对新歌没有意义。
--   左侧控制面板对应两行「加快歌词 RT / 减慢歌词 LT」
--   （radio.ini 的 key_scrub_fwd/back 留空、asi 补丁 9 已撤销 → 面板显示这两行；补丁 8 让 seek_by 直接 ret，
--   所以 LT/RT 不会再拖动歌曲）。偏移量作用在绘制时间上：t + cfg.offset（正 = 歌词提前/加快）。
-- 位置 / 大小：单独一个模块 `scripts/lib/netease_lyrics_settings.luau` 管（storage 持久化 +
--   游戏「设置 → 显示（Display）标签页末尾」的「歌词」分区）；本脚本只读 cfg.font / cfg.right /
--   cfg.bottom / cfg.offset / cfg.show。**没有 F8 面板**：大小和位置只在设置里调；
--   键盘只有 INSERT 一个键（开关歌词），不改字号/位置。
--   字号只是缩放预渲染的 46px 长条 PNG，放大到 1.4 以上会略微发虚。
-- 长度：单行歌词最长不超过屏宽的 MAX_LINE_FRAC（超出的行自动缩小到刚好放下），避免长句铺满屏幕。
-- 数据：scripts/lib/netease_lyrics_library.luau 由 tools/lyrics_pregen.py 预生成（全部歌曲的时间轴 +
--   每行宽度 + 分页 + 查表索引），换歌/换歌单后重新运行预生成（05-预生成歌词.bat / 同步歌单时自动跑）。
-- 开关：当前电台是「网易云电台」（hash 0xF60CF1EA）**且电台轮盘打开时**（按住十字键左 / 键盘左方向键）
--       按手柄 Y 或键盘 INSERT 打开/关闭；状态存 vise.storage 的 lyrics_on（默认开，跨会话记住）。
--       ⚠ 必须要求轮盘打开：手柄 Y 在游戏里是通用键（上下车等），不判轮盘会在正常游玩时误触。
--       INSERT 走 vise.input.just_pressed（VISE 键盘轮询，支持 "INSERT"/"INS" 友好名）。

local CUSTOM_HASH = 0xF60CF1EA
local STORAGE_LABEL_KEY = "lyrics_label_id"   -- 上次识别到的歌曲文字标签 id（热重载后直接命中）
local TOGGLE_KEY = "INSERT"     -- 键盘开关歌词的键（VISE 友好名；"INS" 也行）
local PROBE_INTERVAL = 0.15     -- 完整歌曲名探测间隔（秒）
local PAUSE_STALL = 0.5         -- MISC::GET_GAME_TIMER 在墙钟上停走超过这么久 = 游戏暂停（暂停菜单/加载）
local LABEL_BUF_SIZE = 256      -- VISE::_GET_TEXT_LABEL 输出缓冲（最大 255 字节）
local MAX_DT = 5.0              -- 单帧最多按这么多秒累加（防挂起后一次跳太远；卡顿不再吞时间）
local KEY_REPEAT = 0.22         -- 按住 LT/RT 时每 0.22s 再调一档

-- 「位置 / 大小」设置单独一个模块：负责 storage 持久化 + 游戏「设置 → 显示」里的「歌词」分区。
-- 这里只读它的 cfg.font / cfg.right / cfg.bottom / cfg.offset / cfg.show。
local cfg = nil
do
    local ok, mod = pcall(require, "netease_lyrics_settings")
    if ok and type(mod) == "table" then
        cfg = mod
        pcall(cfg.load)
        pcall(cfg.register)
    end
end
if cfg == nil then
    -- 模块缺失时的兜底（正常不会走到）：只读默认值，保证歌词还能画
    cfg = { show = true, font = 1.0, right = 0.035, bottom = 0.78, offset = 0.0 }
end

-- GTA6 主题色：霓虹粉 → 橙（VI 的粉橙渐变 + 白字）
local PINK = { 0.98, 0.26, 0.56 }
local ORANGE = { 1.00, 0.62, 0.25 }

-- 版式（1080p 基准，按 overlay 视口缩放；和 tools/lyrics_pregen.py 的 STRIP_* / LINE_H 对应）
local STRIP_SCALE = 0.82       -- 长条像素 → 屏幕像素（× s）
local NEXT_SCALE = 0.62        -- 下一句相对当前句的比例
local UPCOMING_SCALE = 0.80    -- 间奏/未到第一句时预告的下一句比例
local PLACEHOLDER_SCALE = 0.78 -- 「暂无歌词」占位比例
local MAX_LINE_FRAC = 0.32     -- 单行歌词最大宽度（屏宽比例）：超出的行自动缩小到刚好放下
local DIM_ALPHA = 0.34         -- 未唱部分的白色透明度
local NEXT_ALPHA = 0.52
local UPCOMING_ALPHA = 0.46
local PLACEHOLDER_ALPHA = 0.62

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
    t = 0.0,            -- 当前歌曲已播放秒数（换歌 / 切回网易云电台时清零，按真实时间累加）
    probe = PROBE_INTERVAL,
    label_id = nil,     -- 当前歌曲文字标签 id（9900000+n）
    label_saved = nil,  -- 上次写进 vise.storage 的标签 id
    song_label = nil,   -- 已识别歌曲的标签 id（判断「还是不是同一首歌」）
    scan_idx = 0,       -- 找标签时的线性扫描指针（0..9999）
    last_clock = nil,   -- 上一帧的 vise.time.clock（真实经过时间）
    gt = nil,           -- 上一帧 MISC::GET_GAME_TIMER（只用来判断暂停）
    gt_at = nil,        -- 游戏时钟最后一次变化时的墙钟时间（vise.time.clock）
    paused = false,     -- 游戏暂停（暂停菜单/加载）：冻结歌词时间
    away_s = 0.0,       -- 不在网易云电台且游戏未暂停的累计秒数
    pending_away = 0.0, -- 切回时还没确认「是不是同一首歌」：离开秒数先挂起，probe 确认后补进 t 或随换歌清零
    font_dir = 0,       -- LT/RT 当前按住方向（-1 减慢 / +1 加快 / 0 无）
    font_at = 0.0,      -- 上次调 LT/RT 的时间（按住时按 KEY_REPEAT 重复）
    toggle_at = 0.0,    -- 上次开关歌词的时间（Y / INSERT 的 0.3s 防抖）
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

-- 电台轮盘是否打开：按住十字键左（手柄）或 左方向键（键盘，VODKA bindings.ini 里 DpadLeft = Left）。
-- 这是本项目统一的「轮盘打开」代理判定（radio_pad_all.luau、LT/RT 歌词速度微调都用它）。
-- ⚠ 手柄和键盘要都判：VISE 的 pad_is_down 读的是 SDL3/XInput 手柄，看不到 VODKA 的键盘映射。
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
        -- 同一首歌：刚切回网易云电台（离开 <3 秒、插件没换歌，歌曲原地继续）→ 把离开秒数补进 t。
        -- 插件 radio_clock=1：离开期间歌曲仍在「走」（位置照样前进），脚本切走时冻结了 t
        -- → 不补的话歌词会比歌慢「离开的秒数」（切回越快越明显）。
        local pend = state.pending_away or 0.0
        if pend > 0.0 then
            state.pending_away = 0.0
            state.t = state.t + pend
            pcall(vise.log, string.format("[netease-lyrics] same song after %.1fs away: t += away -> %.1f", pend, state.t))
        end
        return
    end
    -- 换歌判定用「标签 id」（9900000+n）：id 变了 = 插件换了新歌（切到网易云电台时会换一首新歌从头播）→ t 归零；
    -- id 没变 = 还是同一首歌（脚本热重载后重新识别、或切走不足 3 秒插件没换歌）→ 保持 t 不动。
    -- 切回网易云电台时 on_tick 不再动 t，一切以「插件有没有真的换歌」为准。
    local same_song = (state.song_label ~= nil and found_id == state.song_label)
    state.key = key
    state.song_label = found_id
    if not same_song then
        state.t = 0.0
        state.pending_away = 0.0
        -- 换歌 → 上次用 RT/LT 调出来的歌词速度偏移作废，新歌按原本速度播
        if type(cfg.reset_offset) == "function" then
            pcall(cfg.reset_offset, "song change")
        else
            cfg.offset = 0.0
        end
    end
    state.entry, state.entry_idx = lookup(key)
    if state.entry ~= nil then
        pcall(vise.log, "[netease-lyrics] song: " .. key .. " -> entry " .. tostring(state.entry_idx)
            .. " (" .. tostring(#state.entry.lines) .. " lines)")
    else
        pcall(vise.log, "[netease-lyrics] song: " .. key .. " -> not in library")
    end
end

-- ---------------------------------------------------------------------------
-- 快进/快退已禁用（asi 补丁 8：seek_by 入口 ret），歌曲不会被 LT/RT 或键盘 O/U 拖动；
-- LT/RT 现在归歌词速度微调用（见 on_tick 的「歌词速度微调」段），所以这里不再同步扳机输入。
-- ---------------------------------------------------------------------------

vise.on_tick(function(dt)
    -- 时间基准：vise.time.clock()（墙钟/单调时钟，1:1 真实时间，含等待时间；Windows 下 Luau 的
    --   os.clock 是进程起算的墙钟，不受游戏时间缩放影响）。
    -- ⚠ 不要用 MISC::GET_GAME_TIMER 累加时间：按住十字键左打开电台轮盘时游戏会减速（时间膨胀），
    --   游戏时钟变慢 → 歌词跟着变慢/停住，而歌照样正常播（实测）。它只用来判断「真暂停」。
    --   on_tick 的 dt 在 tick 低于 60Hz 时会被截断，只在 clock 不可用时 fallback。
    local now = 0.0
    local okc, c = pcall(vise.time.clock)
    if okc and type(c) == "number" then
        now = c
    else
        local d = (type(dt) == "number" and dt > 0 and dt < 0.5) and dt or (1.0 / 60.0)
        now = (state.last_clock or 0.0) + d
    end
    local dt_real = now - (state.last_clock or now)
    state.last_clock = now
    if dt_real < 0 then
        dt_real = 0.0
    elseif dt_real > MAX_DT then
        -- ⚠ 旧版钳到 0.5s：任何超过 0.5s 的卡顿（换台/加载/着色器编译）都会让歌词丢时间，
        --   而音频一直在播 → 歌词越走越慢。改成 MAX_DT(5s)，只在真的挂起很久时才截断。
        dt_real = MAX_DT
    end

    -- 电台切换检测：切到网易云电台时插件会换一首新歌从头播（asi 补丁 13；需离开 >= 3 秒才触发，
    -- 门槛是插件原生的，不能去掉——去掉后换歌分支每轮循环重复进入，歌曲会不停切换）。
    -- ⚠ 这里**不要**直接把 t 归零：到底换没换歌以 probe 认到的歌曲标签 id 为准
    --   （id 变了 = 新歌从头播 → probe 里归零；id 没变 = 切走不足 3 秒、歌曲原地继续 →
    --     plugin radio_clock=1 期间歌照走，probe 认到同一首后 t += away，否则歌词偏慢）。
    -- 不在网易云电台时冻结计时并累计 away 秒。
    local on_custom_now = station_hash() == CUSTOM_HASH
    if on_custom_now and not state.on_custom then
        local away = state.away_s or 0.0
        if away > 0.0 then
            -- 先挂起：probe 认到「还是同一首歌」→ t += away（离开 <3 秒插件不换歌、歌曲原地继续，
            -- 但 radio_clock=1 期间歌照走）；认到换歌 → t 归零（pending 一起清掉）。
            state.pending_away = (state.pending_away or 0.0) + away
        end
        pcall(vise.log, string.format("[netease-lyrics] back on Custom after %.1fs away: waiting for song check", away))
        state.away_s = 0.0
    end
    if not on_custom_now and not state.paused then
        state.away_s = (state.away_s or 0.0) + dt_real
    end
    state.on_custom = on_custom_now

    -- 暂停检测：暂停菜单/加载/过场时游戏时钟不再前进；按墙钟算它多久没变过。
    -- 轮盘打开期间游戏可能减速甚至停走（时间膨胀），此时把参考时间刷成现在，不算暂停。
    local gt = ncall("MISC::GET_GAME_TIMER", "->i32")
    if type(gt) == "number" then
        if state.gt == nil or gt ~= state.gt then
            state.gt = gt
            state.gt_at = now
        end
        local ok_w, wheel = pcall(vise.input.pad_is_down, "DPAD_LEFT")
        if ok_w and wheel then
            state.gt_at = now
        end
        local paused = state.gt_at ~= nil and (now - state.gt_at) > PAUSE_STALL
        if paused ~= state.paused then
            state.paused = paused
            pcall(vise.log, "[netease-lyrics] game " .. (paused and "paused (lyrics frozen)" or "resumed"))
        end
    end

    -- 开关歌词：手柄 Y 或键盘 INSERT —— **必须电台轮盘打开时**（网易云电台 + 按住十字键左）。
    --   ⚠ 不能只看 state.on_custom：手柄 Y 在游戏里是通用键（上下车等），不打开电台界面也会按到，
    --     以前不判轮盘 → 开车门/上下车时顺手把歌词关了。现在和 LT/RT 微调一样只在轮盘打开时响应。
    -- 状态交给设置模块，设置页里的「显示歌词」开关同步。
    -- 键盘轮询用 pcall 包住：老版本 VISE 没有 just_pressed 时不能把整个脚本带崩。
    -- 加 0.3s 防抖：手柄 Y 和 INSERT 在同一帧被读到、或某版本 just_pressed 不严格去重时，
    -- 不至于连翻两次（翻两次等于没按）。
    local toggled = false
    if state.on_custom and wheel_open() then
        local hit = false
        local ok_y, y = pcall(vise.input.pad_just_pressed, "Y")
        if ok_y and y then
            hit = true
        else
            local ok_k, down = pcall(vise.input.just_pressed, TOGGLE_KEY)
            if ok_k and down then
                hit = true
            end
        end
        if hit and (now - (state.toggle_at or 0.0) > 0.3) then
            state.toggle_at = now
            toggled = true
        end
    end
    if toggled then
        if type(cfg.set_show) == "function" then
            pcall(cfg.set_show, not cfg.show)
        else
            cfg.show = not cfg.show
        end
        pcall(vise.log, "[netease-lyrics] toggle -> " .. (cfg.show and "on" or "off"))
    end

    -- 歌词速度微调：呼出电台轮盘（按住十字键左）时 RT = 加快歌词、LT = 减慢歌词；
    -- 每档 ±cfg.OFFSET_STEP 秒，按住每 KEY_REPEAT 秒再调一档；
    -- 偏移量**只对当前这首歌有效**（不写 storage，换歌时 probe_song 会调 cfg.reset_offset 清零）。
    -- 只在网易云电台 + 轮盘打开时生效（和左侧控制面板的「加快歌词 RT / 减慢歌词 LT」两行对应）。
    do
        local dir = 0
        if state.on_custom and wheel_open() then
            local okr, rt = pcall(vise.input.pad_is_down, "RT")
            local okl, lt = pcall(vise.input.pad_is_down, "LT")
            if okr and rt then
                dir = 1
            elseif okl and lt then
                dir = -1
            end
        end
        if dir ~= 0 then
            local fire = (dir ~= state.font_dir) or (now - (state.font_at or 0.0) >= KEY_REPEAT)
            if fire then
                state.font_at = now
                if type(cfg.step) == "function" then
                    pcall(cfg.step, "offset", dir)
                end
            end
        end
        state.font_dir = dir
    end

    -- 字号 / 位置只在游戏「设置 → 显示 → 歌词」分区里调（没有 F8 面板；
    -- 键盘 INSERT 只负责开关歌词，不调字号/位置）

    -- 设置模块每帧：处理「设置行需要重建」
    if type(cfg.tick) == "function" then
        pcall(cfg.tick)
    end

    -- 只在网易云电台时探测当前歌曲。
    -- ⚠ 每帧先快速看一眼「下一首」的标签（id+1）：换歌时插件会把标签写成 9900000+n+1，
    --   命中就立刻切歌，把识别延迟从「最多 0.15s」压到「最多 1 个 tick」——
    --   原来这 0.15s 就是「歌词整体偏慢」的固定来源（t 在认出歌的那一刻才归零，而音频已经开始放了）。
    --   没命中才按 PROBE_INTERVAL 做完整探测（含 0..31 与线性扫描兜底）。
    if state.on_custom then
        if not state.paused then
            state.probe = state.probe + dt_real
            local quick = false
            if state.label_id ~= nil and (now - (state.quick_off_at or 0.0)) > 2.0 then
                local nid = SONG_LABEL_BASE + ((state.label_id - SONG_LABEL_BASE + 1) % SONG_LABEL_MOD)
                local okq, s = pcall(song_label, nid, "S")
                quick = okq and s ~= ""
            end
            if quick or state.probe >= PROBE_INTERVAL then
                state.probe = 0.0
                local before = state.key
                local ok, err = pcall(probe_song)
                if not ok then
                    log_once("probe", "[netease-lyrics] probe error: " .. tostring(err))
                elseif quick and state.key == before then
                    -- 快速探测命中但歌没变（残留标签）：先停 2 秒，避免每帧都跑完整探测
                    state.quick_off_at = now
                end
            end
        end
    else
        state.probe = PROBE_INTERVAL
    end

    -- 只在网易云电台且游戏未暂停时累加歌曲时间（切走时冻结）。
    if not state.paused and state.on_custom then
        state.t = state.t + dt_real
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
    if not cfg.show or not state.on_custom or lib == nil then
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
    local t = state.t + (tonumber(cfg.offset) or 0.0)   -- 歌词速度偏移：正=提前/加快，负=延后/减慢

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
    local right = sw - sw * (tonumber(cfg.right) or 0.035)
    local bottom = sh * (tonumber(cfg.bottom) or 0.78)

    -- 文字在长条 PNG 里是右对齐到 text_right（1548），离长条右边缘还有 strip_w - text_right 的空白；
    -- 所以屏幕上文字的右边缘 = 长条左缘 x0 + text_right * 缩放，而不是长条右缘 right。
    -- 染色裁剪和背景底都必须以文字真实边缘为准，否则左边会空出 strip_w - text_right 那一截。
    -- 字号 = cfg.font（只在游戏「设置 → 显示 → 歌词」里调）；单行最长不超过屏宽的 MAX_LINE_FRAC：
    -- 某一行的 宽度像素 × 缩放 超过上限时，只把这一行缩小到刚好放下（不裁字、不换行）。
    local max_line_w = sw * MAX_LINE_FRAC
    local function fit(w_px, base)
        w_px = tonumber(w_px) or 0
        if w_px > 0 then
            local lim = max_line_w / w_px
            if lim < base then
                return lim
            end
        end
        return base
    end
    -- ---- 情况 A：有当前句，可带下一句 ----
    if cur ~= nil and not nol then
        local ds = fit(cur[3], STRIP_SCALE * s * (tonumber(cfg.font) or 1.0))
        local rowH = line_h * ds
        local stripW = strip_w * ds
        local stripH = strip_h * ds
        local x0 = right - stripW
        local curW = (tonumber(cur[3]) or 0) * ds
        local cur_edge = x0 + text_right * ds

        local has_nxt = nxt ~= nil
        local ds2 = fit(has_nxt and nxt[3] or 0, STRIP_SCALE * NEXT_SCALE * s * (tonumber(cfg.font) or 1.0))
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
    local ds = fit(nxt[3], STRIP_SCALE * scale * s * (tonumber(cfg.font) or 1.0))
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

    -- 前奏/间奏里的细进度条：从上一句到下一句之间随时间从左往右填满。长时间只有一句预告时
    -- 也能看出进度在走（不会像卡住不动）。
    if not nol then
        local gap_start = 0.0
        if idx >= 1 and type(lines[idx]) == "table" and type(lines[idx][1]) == "number" then
            gap_start = lines[idx][1]
        end
        local t_next = tonumber(nxt[1]) or 0.0
        local frac = 0.0
        if t_next > gap_start then
            frac = (t - gap_start) / (t_next - gap_start)
            if frac < 0 then
                frac = 0.0
            elseif frac > 1 then
                frac = 1.0
            end
        end
        local bh = math.max(2.0, 3.0 * s)
        local bx = back_x + padL
        local by = top + rowH + padV * 0.45
        draw_rect(bx, by, w, bh, 1.0, 1.0, 1.0, 0.16, bh * 0.5)
        if frac > 0.002 and w > 0 then
            draw_rect(bx, by, math.max(bh, w * frac), bh, PINK[1], PINK[2], PINK[3], 0.95, bh * 0.5)
        end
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

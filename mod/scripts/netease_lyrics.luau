--!nonstrict
-- 云电台歌词 HUD v3（离线版：不需要后台服务）
--
-- 显示：VISE overlay（ImGui）自绘，固定在屏幕右下角：
--   当前句 = 大字（白字黑边底图，已唱过的部分用 GTA6 粉从左到右扫过，卡拉OK进度），
--   下面一行 = 下一句（小一号、半透明）；左边一条粉→橙渐变强调条，背后一块半透明深色圆角底。
--   歌词文字由 tools/lyrics_pregen.py 用 PIL 预渲染成透明长条 PNG（scripts/lyrics/*.png），
--   本脚本用 draw_image + 染色 + push_clip_rect 裁剪出来（VISE 0.5.2 的 ImGui 字体没有中文字形，
--   所以中文只能走贴图）。
-- 歌曲识别：每 0.15s 用 VISE::_GET_TEXT_LABEL 读 Custom Radio 写进游戏文字表的歌名/歌手标签
--   （joaat("9900000+n" + "S"/"A")，n 每换一首 +1；见下方 probe_song 注释），
--   按「歌手 - 歌名」查 scripts/lib/netease_lyrics_index.luau（索引）+ netease_lyrics_sNN.luau（分片，按需 require）；
--   歌名一变就重置计时，用 vise.time.clock()（墙钟/单调时钟，1:1 真实时间）画进度（不依赖任何后台进程）。
--   进度同步：快进/快退已整体禁用（asi 补丁 seek_by 入口 ret），歌曲不会再被拖动；
--   **切到云电台（离开 >= 3 秒）时随机换一首新歌从头播**：asi 补丁 13 让恢复块走「换下一首」分支
--   并清零溢出量，具体随机选歌（避开最近播放）由本脚本纯 Lua 选曲（next_request + bridge 队列）完成，
--   不再依赖 radio.ini shuffle=1（Local Music 分支绕过插件洗牌）。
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
--   **手柄调整模式（2026-12-19，键位不够的解法）**：长按 BACK（View 键）0.8 秒进入/退出，
--   模式中右摇杆 = 移动歌词（推多少走多快，支持斜向），LT = 缩小、RT = 放大字号；
--   必须保持电台界面（云电台 + 电台轮盘打开）；松开轮盘/离开云电台立即自动退出调整。
--   模式中屏蔽游戏控制（ADJUST_BLOCK）并弹一条游戏通知提示；进入时歌词关着会自动打开。
--   键盘只有 INSERT 一个键（开关歌词），不改字号/位置。
--   字号只是缩放预渲染的 46px 长条 PNG，放大到 1.4 以上会略微发虚。
-- 长度：单行歌词最长不超过屏宽的 MAX_LINE_FRAC（超出的行自动缩小到刚好放下），避免长句铺满屏幕。
-- 数据：scripts/lib/netease_lyrics_index.luau + netease_lyrics_sNN.luau 由 tools/lyrics_pregen.py 预生成（全部歌曲的时间轴 +
--   每行宽度 + 分页 + 查表索引），换歌/换歌单后重新运行预生成（05-预生成歌词.bat / 同步歌单时自动跑）。
-- 开关：当前电台是「云电台」（hash 0xF60CF1EA）**且电台轮盘打开时**（按住十字键左 / 键盘左方向键）
--       按手柄 Y 或键盘 INSERT 打开/关闭；状态存 vise.storage 的 lyrics_on（默认开，跨会话记住）。
--       ⚠ 必须要求轮盘打开：手柄 Y 在游戏里是通用键（上下车等），不判轮盘会在正常游玩时误触。
--       INSERT 走 vise.input.just_pressed（VISE 键盘轮询，支持 "INSERT"/"INS" 友好名）。

local CUSTOM_HASH = 0xF60CF1EA
local STORAGE_LABEL_KEY = "lyrics_label_id"   -- 上次识别到的歌曲文字标签 id（热重载后直接命中）
local TOGGLE_KEY = "INSERT"     -- 键盘开关歌词的键（VISE 友好名；"INS" 也行）
local PROBE_INTERVAL = 0.15     -- 完整歌曲名探测间隔（秒）
local PAUSE_STALL = 0.5         -- MISC::GET_GAME_TIMER 在墙钟上停走超过这么久 = 游戏暂停（暂停菜单/加载）
-- 歌词默认提前量（秒）：换歌时插件先开始出声，歌曲标签/probe 稍晚才认到，
-- state.t 从认到那一刻才归零 → 整首歌会固定偏慢一点。所有歌统一提前 0.2s 抵消这段滞后；
-- 轮盘打开时的 RT/LT（cfg.offset，±0.1s/档）仍是在这个基础上再微调。
local LYRIC_LEAD = 0.25
local LABEL_BUF_SIZE = 256      -- VISE::_GET_TEXT_LABEL 输出缓冲（最大 255 字节）
local MAX_DT = 5.0              -- 单帧最多按这么多秒累加（防挂起后一次跳太远；卡顿不再吞时间）
local KEY_REPEAT = 0.22         -- 按住 LT/RT 时每 0.22s 再调一档
local ADJUST_HOLD = 0.8         -- 长按 BACK（View 键）这么久 = 进入/退出「歌词调整模式」
local ADJUST_REPEAT = 0.12      -- 调整模式下按住 LT/RT 调字号时每 0.12s 走一档
local ADJUST_STICK_EXIT = 3.0   -- 调整模式下晃动左摇杆累计这么久 = 自动退出调整模式（兜底；常规松开轮盘即退出）
local ADJUST_STICK_ON = 0.45    -- 左摇杆超过这个幅度算「在动」（带一点滞回，避免抖）
local ADJUST_STICK_OFF = 0.20   -- 低于这个幅度算回中（清累计）
local ADJ_POS_DEAD = 0.20       -- 右摇杆移歌词的内层死区（小于该幅度视为回中，防手柄漂移误动）
local ADJ_POS_SPEED = 0.24      -- 右摇杆推满时每秒钟移动的屏宽/屏高比例（推得越多移动越快，按比例平滑调速）

-- 歌词调整模式里要屏蔽的游戏控制（照抄 ui_kit_game 的 BLOCK，去掉 move——模式中车还能开）。
-- 方向键/扳机在游戏里各有功能（手机 / 电台轮盘 / 角色轮 / 车灯 / 攻击…），不屏蔽的话调歌词会误触。
local ADJUST_BLOCK = {
    0x4CF871D0, -- phone
    0x0F39B3D4, -- radar mode
    0x972F8D1E, -- character wheel
    0xE8342FF2, -- multiplayer info
    0x580C4473, -- HUD special
    0xF1301666, -- vehicle headlight
    0xAC4BD4F1, -- wheel menu
    0xD9D0E1C0, -- jump
    0x8FFC75D6, -- sprint
    0xCEFD9220, -- enter vehicle
    0x07CE1E61, -- attack
    0xF84FA74F, -- aim
    0xB2F377E8, -- melee
    0xE30CD707, -- reload
    0xDE794E3E, -- cover
    0xDB096B85, -- duck
    0x06052D11, -- dive
    0x7DCA9C75, -- talk
    0xB73BCA77, -- context
    0xF19BE385, -- context secondary
    0x9469BE68, -- draw weapon
    0xCEE12B50, -- special ability
    0xD0842EDF, -- next weapon
    0xF78D7337, -- previous weapon
    0x7F8D09B8, -- next camera
    0x9959A6F0, -- look behind
    0xF8982F00, -- lock-on
    0xF63A17F9, 0x26A18F47, 0x09A92B8B, -- lock-on options
    0xF6BB7378, 0x424BD2D2, -- interact
    0xFEFAB9B4, -- vehicle exit
    0x63A0D258, -- horn
    0x65D24C98, -- handbrake
    0x22E0F7E7, 0x9785CE13, -- radio
    0x889A626F, -- vehicle weapon
}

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

-- 跨脚本共享桥（lib/netease_radio_bridge.luau）：歌单菜单「正在播放/下一首」三档开关、
-- 随机切回点播兜底队列、手动点歌让行冷却、避开最近播放的随机选曲。只读写内存，不碰 storage。
local bridge = nil
do
    local ok, mod = pcall(require, "netease_radio_bridge")
    if ok and type(mod) == "table" then
        bridge = mod
    end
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
-- 卡拉OK粉条扫到句尾就停（换气 / 间奏时字幕不动）：
--   预生成的歌词库每行可带第 4 个元素「句尾秒」（逐字歌词：网易云 YRC / 酷狗 KRC 才有；
--   tools/lyrics_pregen.py 的 attach_timed_ends，没有就是走下一行时间戳的老行为）。
--   句尾 = 这一句最后一个字唱完的时间：粉条按 (t-t0)/(句尾-t0) 扫，扫到句尾就停在 100%，
--   换气那几秒不再继续滚（以前的 (t-t0)/(下一行-t0) 会一直滚到下一句开始）。

-- 预生成的歌词库（分片 + 索引）：索引模块小（~100KB），每首歌的歌词行按需 require 所在分片
-- （netease_lyrics_sNN.luau，每片 120 首）。旧版单个 2.3MB 的 netease_lyrics_library.luau 在
-- VISE 里 require 失败（日志 library missing），所以拆开；这里保留旧库兜底。
local lib = nil
do
    local ok, mod = pcall(require, "netease_lyrics_index")
    if ok and type(mod) == "table" and type(mod.index) == "table" then
        lib = mod
    else
        local ok2, mod2 = pcall(require, "netease_lyrics_library")
        if ok2 and type(mod2) == "table" and type(mod2.index) == "table" and type(mod2.entries) == "table" then
            lib = mod2
        end
    end
end

local state = {
    on_custom = false,
    key = nil,          -- 当前歌曲键（"歌手 - 歌名"，没有歌手就是歌名）
    entry = nil,        -- 库里对应的条目（lines / pages / nol）
    entry_idx = 0,
    t = 0.0,            -- 当前歌曲已播放秒数（换歌 / 切回云电台时清零，按真实时间累加）
    probe = PROBE_INTERVAL,
    label_id = nil,     -- 当前歌曲文字标签 id（9900000+n）
    label_saved = nil,  -- 上次写进 vise.storage 的标签 id
    song_label = nil,   -- 已识别歌曲的标签 id（判断「还是不是同一首歌」）
    scan_idx = 0,       -- 找标签时的线性扫描指针（0..9999）
    last_clock = nil,   -- 上一帧的 vise.time.clock（真实经过时间）
    gt = nil,           -- 上一帧 MISC::GET_GAME_TIMER（只用来判断暂停）
    gt_at = nil,        -- 游戏时钟最后一次变化时的墙钟时间（vise.time.clock）
    paused = false,     -- 游戏暂停（暂停菜单/加载）：冻结歌词时间
    away_s = 0.0,       -- 不在云电台且游戏未暂停的累计秒数
    pending_away = 0.0, -- 切回时还没确认「是不是同一首歌」：离开秒数先挂起，probe 确认后补进 t 或随换歌清零
    font_dir = 0,       -- LT/RT 当前按住方向（-1 减慢 / +1 加快 / 0 无）
    font_at = 0.0,      -- 上次调 LT/RT 的时间（按住时按 KEY_REPEAT 重复）
    toggle_at = 0.0,    -- 上次开关歌词的时间（Y / INSERT 的 0.3s 防抖）
    adjust_on = false,  -- 歌词调整模式（轮盘打开时长按 BACK 进入）：右摇杆移动、LT/RT 缩放字号、松开轮盘/B 退出
    back_down = false,  -- BACK 当前是否按住
    back_at = 0.0,      -- BACK 这次按下的开始时间
    back_fired = false, -- 这次长按已经切换过模式（防止一直按住反复切）
    adj_at = 0.0,       -- 调整模式下上次走档的时间（按住重复）
    adj_key = nil,      -- 调整模式下当前按住的键（换键立刻走一档）
    adj_stick_s = 0.0,  -- 调整模式下左摇杆累计晃动秒数（到 ADJUST_STICK_EXIT 自动退出）
    now = 0.0,          -- 本帧的 vise.time.clock（绘制下一首提示用）
    next_sel = nil,     -- 已排好的下一首在歌单库里的下标（nil = 还没排）
    next_png_path = nil, -- 「下一首：…」提示条 PNG（scripts/ 相对路径）
    next_png_w = 0,     -- 提示条 PNG 像素宽（按高 64 缩放）
    now_png_path = nil, -- 「正在播放：…」提示条 PNG（当前歌，scripts/ 相对路径）
    now_png_w = 0,      -- 正在播放条 PNG 像素宽
    next_at = -1.0,     -- 换歌时间（提示显示到 next_at + NEXT_HINT_SECS）
    next_fn = nil,      -- 当前排好的「下一首」文件名（与写入的 next_request 一致）
    cur_fn = nil,       -- 当前歌在歌单库里的文件名（识别到 cur_idx 时更新）
    pending_random = nil, -- 切回云电台后的随机换歌跟踪 { fn, key, ckey, started, pushed, pushed_at }
    boot_random_at = nil, -- 本局首次认出歌曲后的开局随机时间点（nil = 已处理或不触发）
    draw_fail = false,
    hud_err = false,
    lib_missing = false,
    log_step_at = {},     -- 调整模式每档日志的节流（按住连发时 0.5s 最多记一条）：what -> 上次记的时刻
    log_step_pending = {}, -- 节流期间最后一档（what -> 文本），松手后补记
}

-- 操作日志（2026-12-22，Task #28）：进游戏后玩家对歌词的全部操作（开关、调整模式、每档字号/位置/偏移、
-- 换歌、暂停、切台）都带 [HH:MM:SS] 记进 vise.log；面板「导出日志」会把 vise.log 一起导出。
-- vise.log 单条上限 256 字节：超长按 UTF-8 边界截断（不把汉字截成半个）。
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

local function log_op(tag, msg)
    local ok, t = pcall(vise.time.date, "%H:%M:%S")
    local stamp = (ok and type(t) == "string") and t or "--:--:--"
    pcall(vise.log, clip_bytes(string.format("[%s] [netease-lyrics] %s %s", stamp, tag, tostring(msg or "")), 220))
end

-- 调整模式每档（字号 / 位置）与 RT/LT 速度微调每档的日志：按住时每 0.12s / 0.22s 走一档，
-- 每档都记会刷屏；这里首档立刻记一条，按住期间最多每 0.5s 记一条，松手后补记最终值。
-- what = "adjust"（key=up/down/left/right/lt/rt）或 "offset"（key=rt/lt）
-- 节流按 what 分开记（调整模式和速度微调互不影响），松手时才补记 pending。
local function log_cfg_step(what, key, now)
    local txt = string.format("%s %s -> font=%.2f right=%.3f bottom=%.3f offset=%+.2f",
        what, tostring(key), tonumber(cfg.font) or 0, tonumber(cfg.right) or 0,
        tonumber(cfg.bottom) or 0, tonumber(cfg.offset) or 0)
    if now - (state.log_step_at[what] or -10.0) >= 0.5 then
        state.log_step_at[what] = now
        state.log_step_pending[what] = nil
        log_op("key", txt)
    else
        state.log_step_pending[what] = txt
    end
end

local function flush_cfg_step(what)
    -- 松手后补记节流窗口里最后一档（日志里「最后停在哪」是准的）
    local txt = state.log_step_pending[what]
    if txt == nil then
        return
    end
    state.log_step_pending[what] = nil
    log_op("key", txt .. " (final)")
end

local seen_logs = {}
local function log_once(tag, msg)
    if seen_logs[tag] then
        return
    end
    seen_logs[tag] = true
    log_op("once", msg)
end

log_op("loaded", string.format("netease_lyrics loaded: show=%s font=%.2f right=%.3f bottom=%.3f",
    tostring(cfg.show), tonumber(cfg.font) or 0, tonumber(cfg.right) or 0, tonumber(cfg.bottom) or 0))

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
        log_once("nerr:" .. target, "native error " .. tostring(target) .. ": " .. tostring(res))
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
        log_op("probe", msg)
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

-- 分片缓存：shard_no -> 分片表 / false（加载失败，别反复 require）
local shard_cache = {}
local shard_warned = false

local function load_shard(sh)
    local m = shard_cache[sh]
    if m ~= nil then
        return m
    end
    local ok, mod = pcall(require, string.format("netease_lyrics_s%02d", sh))
    if ok and type(mod) == "table" then
        m = mod
    else
        m = false
        if not shard_warned then
            shard_warned = true
            log_op("err", "shard " .. tostring(sh) .. " load failed: " .. tostring(mod))
        end
    end
    shard_cache[sh] = m
    return m
end

-- 歌词行在库里压成一个字符串 "t,row,w;t,row,w,e;..."，查到时解析成数组（只解析当前这首）
-- 第 4 段 e = 句尾秒（逐字歌词才有，老库 / 没有时缺省 0 = 走下一行时间戳的老行为）
local function parse_lines(str)
    local out = {}
    if type(str) ~= "string" then
        return out
    end
    for part in string.gmatch(str, "([^;]+)") do
        local t, r, w = string.match(part, "([^,]+),([^,]+),([^,]+)")
        if t ~= nil then
            local ev = 0
            local e = string.match(part, "^[^,]+,[^,]+,[^,]+,([^,]+)$")
            if e ~= nil then
                ev = tonumber(e) or 0
            end
            out[#out + 1] = { tonumber(t) or 0, tonumber(r) or 0, tonumber(w) or 0, ev }
        end
    end
    return out
end

local _norm_memo = {}   -- key -> 命中的索引 key 或 false（false = 未命中，脚本重载时随内存一起重建）

-- 去首尾空白并折叠连续空白：probe 拿到的 key 若与索引只是空白差异（多空格 / 制表符 / 首尾空格），
-- 精确未命中时用折叠后的结果比对兜底。注意：只处理空白差异，不改变截断长度语义。
local function _norm_ws(s)
    s = tostring(s or ""):gsub("^%s+", ""):gsub("%s+$", "")
    return (s:gsub("%s+", " "))
end

local function lookup(key)
    if lib == nil or type(lib.index) ~= "table" then
        return nil, 0
    end
    local code = lib.index[key]
    local used_key = key
    if type(code) ~= "number" then
        -- 归一化兜底：只在精确未命中时走一次，命中后 memo，之后等价于精确查
        used_key = _norm_memo[key]
        if used_key == nil then
            local nk = _norm_ws(key)
            for k in pairs(lib.index) do
                if type(k) == "string" and _norm_ws(k) == nk then
                    used_key = k
                    break
                end
            end
            _norm_memo[key] = used_key or false
        elseif used_key == false then
            used_key = nil
        end
        if used_key ~= nil then
            code = lib.index[used_key]
        end
    end
    if type(code) ~= "number" then
        return nil, 0
    end
    local ent = nil
    if type(lib.entries) == "table" then
        ent = lib.entries[code]          -- 旧版单文件库（1-based）
    else
        local sh = math.floor(code / 1000)
        local idx = (code % 1000) + 1    -- 分片内 1-based
        local mod = load_shard(sh)
        if mod ~= false then
            ent = mod[idx]
        end
    end
    if type(ent) ~= "table" then
        return nil, 0
    end
    if type(ent.lines) == "string" then
        ent.lines = parse_lines(ent.lines)
    end
    return ent, code
end

-- ---------------------------------------------------------------------------
-- 下一首（队列 + 提示）：插件补丁 15 的钩子 B 在「正常切下一首」（自动播完 / B 下一首）时会读
-- VISE storage 的 next_request（文件名）并优先播它 → 我们排的下一首 = 实际会播的下一首，
-- 提示就不会和随机播放对不上。换歌时随机挑一首（≠ 当前、≠ 上一首排的），写 next_request，
-- 并在 Now Playing 卡片下方显示「下一首：…」小长条 PNG（lyrics_pregen 预生成）。
local plib = { songs = {} }
do
    local ok, mod = pcall(require, "netease_playlist")
    if ok and type(mod) == "table" and type(mod.songs) == "table" then
        plib = mod
    end
end
local next_png = {}
do
    local ok, mod = pcall(require, "netease_next_png")
    if ok and type(mod) == "table" then
        next_png = mod
    end
end
local now_png = {}
do
    local ok, mod = pcall(require, "netease_now_png")
    if ok and type(mod) == "table" then
        now_png = mod
    end
end
local _seed = 12345
do
    local ok, t = pcall(function() return os.time() end)
    if ok and type(t) == "number" then
        _seed = (t % 2147483647) + 17
    end
end
pcall(math.randomseed, _seed)
pcall(vise.storage.set, "next_request", "")   -- 清掉上次会话残留的队列

local NEXT_HINT_SECS = 4.0      -- 提示显示多久（和 Now Playing 卡片 now_playing_seconds 一致）
local NEXT_PNG_H = 64           -- 提示条 PNG 的像素高
local CARD_X = 0.0165           -- radio.ini now_playing_x
local CARD_BOTTOM = 0.695       -- radio.ini now_playing_y（卡片底边）

-- 镜像插件的 cut_text：歌名/歌手超过 24 个字符会截断 + "..."（radio.ini song_max_chars=24），
-- 歌词脚本拿到的 state.key 是截断后的（如 "Little Mix / Charlie Put... - Oops"），
-- 而歌单库是完整标签 → 不按截断形式比就找不到当前歌，可能把当前歌自己排成「下一首」。
local function cut24(str)
    local s = tostring(str or "")
    local chars, i, n = 0, 1, #s
    while i <= n do
        local b = string.byte(s, i)
        if b < 0x80 or b >= 0xC0 then
            if chars == 24 then
                local out = s:sub(1, i - 1)
                out = out:gsub("%s+$", "")
                return out .. "..."
            end
            chars = chars + 1
        end
        i = i + 1
    end
    return s
end

if bridge == nil then
    -- 兜底（lib/netease_radio_bridge.luau 缺失时不影响歌词与原有提示）：同名最小实现
    bridge = { HINT_ALL = 1, HINT_WHEEL = 2, HINT_OFF = 3, hint_mode = 1, MANUAL_COOLDOWN = 5.0, last_manual_play_at = -100.0 }
    function bridge.normalize_hint_mode(v)
        local n = tonumber(v)
        if n == nil then return 1 end
        n = math.floor(n)
        if n < 1 or n > 3 then return 1 end
        return n
    end
    function bridge.hint_visible(mode, wh)
        local m = bridge.normalize_hint_mode(mode)
        if m == 3 then return false end
        if m == 2 then return not not wh end
        return true
    end
    function bridge.match_current_index(songs, key)
        if type(songs) ~= "table" or type(key) ~= "string" or key == "" then return nil end
        for i = 1, #songs do
            local s = songs[i]
            local a, t = tostring(s.a or ""), tostring(s.t or "")
            local k1 = (a ~= "" and (a .. " - " .. t)) or t
            local k2 = (a ~= "" and (cut24(a) .. " - " .. cut24(t))) or cut24(t)
            if k1 == key or k2 == key then return i end
        end
        return nil
    end
    function bridge.pick_random(songs, cur_key, _cur_fn, _avoid, _rng)
        if type(songs) ~= "table" or #songs == 0 then return nil, nil end
        local n = #songs
        local ci = bridge.match_current_index(songs, cur_key)
        for _ = 1, 10 do
            local r = math.random(1, n)
            if r ~= ci then return r, songs[r] end
        end
        local r = math.random(1, n)
        return r, songs[r]
    end
end

-- 最近播放避让（纯内存，最多 60 首）：绝不写进 netease_lyrics.json（Cave B 只读前 1023B 找 next_request）
local recent_list = {}
local recent_set = {}

local function pick_next(now)
    local songs = plib.songs or {}
    local n = #songs
    if n == 0 then
        state.next_sel = nil
        state.next_fn = nil
        state.next_png_path = nil
        return nil, nil
    end
    local cur_idx = bridge.match_current_index(songs, state.key)
    -- 当前歌的「正在播放」条（和下一首提示叠成一组；找不到就只画下一首）
    state.now_png_path = nil
    state.now_png_w = 0
    state.cur_fn = nil
    if cur_idx ~= nil then
        local cs = songs[cur_idx]
        local cfn = tostring(cs and cs.f or "")
        state.cur_fn = (cfn ~= "") and cfn or nil
        local crec = now_png[cfn]
        if type(crec) == "table" and type(crec[1]) == "string" then
            state.now_png_path = crec[1]
            state.now_png_w = tonumber(crec[2]) or 600
        end
        if type(bridge.remember_recent) == "function" and state.cur_fn ~= nil then
            bridge.remember_recent(recent_list, recent_set, state.cur_fn, 60)
        end
    end
    -- 避开当前曲 + 最近播放（最多 60 首）+ 上一轮排过的下一首（曲库够大时）；小曲库自动退避
    local prev_fn = (state.next_sel ~= nil and songs[state.next_sel] ~= nil)
        and tostring(songs[state.next_sel].f or "") or ""
    local avoid = {}
    for fn, v in pairs(recent_set) do
        if v then avoid[fn] = true end
    end
    if prev_fn ~= "" then
        avoid[prev_fn] = true
    end
    local idx, s = bridge.pick_random(songs, state.key, state.cur_fn, avoid, nil)
    if idx == nil or type(s) ~= "table" then
        state.next_sel = nil
        state.next_fn = nil
        state.next_png_path = nil
        state.next_at = -1.0
        return nil, nil
    end
    state.next_sel = idx
    local fn = tostring(s.f or "")
    state.next_fn = (fn ~= "") and fn or nil
    if fn ~= "" then
        pcall(vise.storage.set, "next_request", fn)
    end
    local rec = next_png[fn]
    if type(rec) == "table" and type(rec[1]) == "string" then
        state.next_png_path = rec[1]
        state.next_png_w = tonumber(rec[2]) or 600
        state.next_at = now
    else
        state.next_png_path = nil
        state.next_at = -1.0
    end
    log_op("next", string.format("%s -> %s - %s", fn, tostring(s.t or ""), tostring(s.a or "")))
    return idx, s
end

local function manual_cooldown_active(now)
    local last = tonumber(bridge.last_manual_play_at) or -100.0
    local cd = tonumber(bridge.MANUAL_COOLDOWN) or 5.0
    return (now - last) < cd
end

local function arm_random_switch(now, reason, away)
    local idx, s = pick_next(now)
    if type(s) ~= "table" or tostring(s.f or "") == "" then
        return false
    end
    local fn = tostring(s.f)
    state.pending_random = {
        fn = fn,
        idx = idx,
        key = (type(bridge.song_key) == "function") and bridge.song_key(s) or nil,
        ckey = (type(bridge.song_cut_key) == "function") and bridge.song_cut_key(s) or nil,
        started = now,
        pushed = false,
        pushed_at = 0.0,
    }
    log_op("station", string.format("arm random switch (%s, away=%.1fs) -> %s", tostring(reason), tonumber(away) or 0.0, fn))
    return true
end

local function step_random_switch(now, dt_real)
    -- 开局首次认出歌 1 秒后做一次随机换歌（避开插件字典序第 0 首固定开播）
    if state.boot_random_at ~= nil and state.on_custom and not state.paused and now >= state.boot_random_at then
        state.boot_random_at = nil
        if state.pending_random == nil and not manual_cooldown_active(now) then
            arm_random_switch(now, "boot", 0.0)
        end
    end
    local pr = state.pending_random
    if pr == nil or not state.on_custom then
        return
    end
    if state.paused then
        -- 暂停期间不计时（顺延开始时间和兜底发出时间）
        pr.started = pr.started + dt_real
        if pr.pushed_at and pr.pushed_at > 0 then
            pr.pushed_at = pr.pushed_at + dt_real
        end
        return
    end
    local age = now - pr.started
    -- 玩家刚在歌单手动点了歌 → 让位给手动点播，不抢播
    if manual_cooldown_active(now) and age > 0.5 then
        state.pending_random = nil
        log_op("station", "random switch yielded to manual play")
        return
    end
    -- 已切到目标歌（probe 已把 state.key 更新成目标且 t 归零在 1 秒内）→ 完成
    local matched = (state.key ~= nil)
        and ((pr.key ~= nil and state.key == pr.key) or (pr.ckey ~= nil and state.key == pr.ckey))
    if matched and age >= 0.2 and (state.t or 0.0) < 1.0 then
        state.pending_random = nil
        log_op("station", string.format("random switch ok after %.2fs: %s", age, pr.fn))
        return
    end
    -- 阶段 1（1.2s 内）靠插件切回换歌分支读 next_request（Cave B）；超时未换上走 play_request 兜底
    if not pr.pushed and age >= 1.2 then
        if type(bridge.push_play_request) == "function" and bridge.push_play_request(pr.fn) then
            pr.pushed = true
            pr.pushed_at = now
            log_op("station", "random switch fallback push play_request -> " .. pr.fn)
        else
            -- lib 兜底模式没有点播队列：停止跟踪（next_request 已写好，留给后续正常切歌用）
            state.pending_random = nil
            return
        end
    end
    -- 兜底发出后 4 秒仍未确认换上 → 放弃本轮（不无限重试），重排干净的 next_request 供后续正常切歌
    if pr.pushed and (now - (pr.pushed_at or pr.started)) >= 4.0 then
        state.pending_random = nil
        log_op("station", "random switch timeout, stop retrying")
        pick_next(now)
    end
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
local SONG_HEAD_SCAN = 256      -- 每次找不到时固定先扫 0..255（刚就绪时 n 很小；跨局缓存 id 失效时一次探测也能扫过前 256 个标签）
local probe_interval = PROBE_INTERVAL   -- 完整探测当前间隔（连续找不到时退避 0.15s→0.5s→1.0s，找到即恢复）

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
            log_op("err", "library missing: run tools/lyrics_pregen.py (05-预生成歌词.bat)")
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
    -- 2) 固定先扫 0..SONG_HEAD_SCAN-1：云电台刚就绪时插件把歌曲标签设成 9900000+n（n 从 0 起），
    --    这样第一次探测就能命中。之前只有线性扫描指针——刚打开电台时标签还没写，指针空扫越过 0，
    --    等标签创建后要绕一整圈 10000 个 id（≈23 秒）才扫回 0，表现为「刚开云电台按 Y 没反应、
    --    切好几首歌后才有歌词」。扫描范围 0..255：跨局缓存 id 失效后一次探测可扫过前 256 个标签，
    --    其余编号仍由 ③ 的线性扫描兜底。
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
        -- 同一首歌：刚切回云电台（离开 <3 秒、插件没换歌，歌曲原地继续）→ 把离开秒数补进 t。
        -- 插件 radio_clock=1：离开期间歌曲仍在「走」（位置照样前进），脚本切走时冻结了 t
        -- → 不补的话歌词会比歌慢「离开的秒数」（切回越快越明显）。
        local pend = state.pending_away or 0.0
        if pend > 0.0 then
            state.pending_away = 0.0
            state.t = state.t + pend
            log_op("time", string.format("same song after %.1fs away: t += away -> %.1f", pend, state.t))
        end
        return
    end
    -- 换歌判定用「标签 id」（9900000+n）：id 变了 = 插件换了新歌（切到云电台时会换一首新歌从头播）→ t 归零；
    -- id 没变 = 还是同一首歌（脚本热重载后重新识别、或切走不足 3 秒插件没换歌）→ 保持 t 不动。
    -- 切回云电台时 on_tick 不再动 t，一切以「插件有没有真的换歌」为准。
    local first_known = (state.key == nil)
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
    state.next_sel = nil
    pick_next(state.now or 0.0)
    if first_known and state.boot_random_at == nil and state.pending_random == nil then
        state.boot_random_at = (state.now or 0.0) + 1.0
    end
    state.entry, state.entry_idx = lookup(key)
    if state.entry ~= nil then
        log_op("song", key .. " -> entry " .. tostring(state.entry_idx)
            .. " (" .. tostring(#state.entry.lines) .. " lines)")
    else
        log_op("song", key .. " -> not in library")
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
    state.now = now
    local dt_real = now - (state.last_clock or now)
    state.last_clock = now
    if dt_real < 0 then
        dt_real = 0.0
    elseif dt_real > MAX_DT then
        -- ⚠ 旧版钳到 0.5s：任何超过 0.5s 的卡顿（换台/加载/着色器编译）都会让歌词丢时间，
        --   而音频一直在播 → 歌词越走越慢。改成 MAX_DT(5s)，只在真的挂起很久时才截断。
        dt_real = MAX_DT
    end

    -- 电台切换检测：切到云电台时插件会换一首新歌从头播（asi 补丁 13；需离开 >= 3 秒才触发，
    -- 门槛是插件原生的，不能去掉——去掉后换歌分支每轮循环重复进入，歌曲会不停切换）。
    -- ⚠ 这里**不要**直接把 t 归零：到底换没换歌以 probe 认到的歌曲标签 id 为准
    --   （id 变了 = 新歌从头播 → probe 里归零；id 没变 = 切走不足 3 秒、歌曲原地继续 →
    --     plugin radio_clock=1 期间歌照走，probe 认到同一首后 t += away，否则歌词偏慢）。
    -- 不在云电台时冻结计时并累计 away 秒。
    local on_custom_now = station_hash() == CUSTOM_HASH
    if on_custom_now and not state.on_custom then
        local away = state.away_s or 0.0
        if away > 0.0 then
            -- 先挂起：probe 认到「还是同一首歌」→ t += away（离开 <3 秒插件不换歌、歌曲原地继续，
            -- 但 radio_clock=1 期间歌照走）；认到换歌 → t 归零（pending 一起清掉）。
            state.pending_away = (state.pending_away or 0.0) + away
        end
        log_op("station", string.format("back on Custom after %.1fs away: waiting for song check", away))
        state.away_s = 0.0
        -- 问题 1（玩家反馈：每次切回电台都是同一首 / 播了旧 next_request）：
        -- 离开满 3 秒切回时立刻排一首「非当前 + 避开最近播放」的随机歌写 next_request（覆盖陈旧值），
        -- 并挂 pending_random 在 probe 后核验：1.2s 没换上再经歌单脚本队列发 play_request 强制指定。
        if away >= 3.0 and not state.paused and not manual_cooldown_active(now) and state.pending_random == nil then
            arm_random_switch(now, "resume", away)
        end
    elseif not on_custom_now and state.on_custom then
        -- 切离云电台：取消未完成的随机换歌跟踪，并把 next_request 刷成非当前歌的随机曲，
        -- 避免下次切回时 Cave B 命中几小时前留下的旧 next_request。
        state.pending_random = nil
        if not manual_cooldown_active(now) then
            pick_next(now)
        end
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
            log_op("game", paused and "paused (lyrics frozen)" or "resumed")
        end
    end

    -- 开关歌词：手柄 Y 或键盘 INSERT —— **必须电台轮盘打开时**（云电台 + 按住十字键左）。
    --   ⚠ 不能只看 state.on_custom：手柄 Y 在游戏里是通用键（上下车等），不打开电台界面也会按到，
    --     以前不判轮盘 → 开车门/上下车时顺手把歌词关了。现在和 LT/RT 微调一样只在轮盘打开时响应。
    -- 状态交给设置模块，设置页里的「显示歌词」开关同步。
    -- 键盘轮询用 pcall 包住：老版本 VISE 没有 just_pressed 时不能把整个脚本带崩。
    -- 加 0.3s 防抖：手柄 Y 和 INSERT 在同一帧被读到、或某版本 just_pressed 不严格去重时，
    -- 不至于连翻两次（翻两次等于没按）。
    local toggled = false
    if state.on_custom and not state.adjust_on and wheel_open() then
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
        log_op("toggle", cfg.show and "on" or "off")
    end

    -- 歌词调整模式（长按 BACK 0.8s 进入/退出，前提：始终在电台界面即云电台 + 轮盘打开）：
    --   右摇杆 = 移动歌词（比例调速、支持斜向），LT = 缩小、RT = 放大字号；松开轮盘/离开云电台自动退出，B 也可退出。
    --   进入时若歌词是关的，顺手打开（不然看不到调整效果）。
    --   ⚠ 模式中把 LT/RT 从「速度偏移」拿过来做字号（下面的偏移微调条件带 not state.adjust_on）。
    do
        local ok_b, back = pcall(vise.input.pad_is_down, "BACK")
        local down = ok_b and back == true
        if down then
            if not state.back_down then
                state.back_down = true
                state.back_at = now
                state.back_fired = false
            elseif not state.back_fired and (now - (state.back_at or now)) >= ADJUST_HOLD then
                state.back_fired = true
                -- 退出随时可以；进入必须「打开电台轮盘」（按住十字键左 / 左方向键）+ 云电台
                local allow = state.adjust_on or (state.on_custom and wheel_open())
                if allow then
                    state.adjust_on = not state.adjust_on
                    state.adj_key = nil
                    state.adj_stick_s = 0.0
                    flush_cfg_step("adjust")
                    flush_cfg_step("offset")
                    if state.adjust_on and not cfg.show then
                        if type(cfg.set_show) == "function" then
                            pcall(cfg.set_show, true)
                        else
                            cfg.show = true
                        end
                    end
                    state.adj_acc_r = 0.0
                    state.adj_acc_b = 0.0
                    state.adj_font_key = nil
                    state.adj_font_at = 0.0
                    log_op("adjust", (state.adjust_on and "on" or "off") .. " (hold BACK) " .. string.format(
                        "show=%s font=%.2f right=%.3f bottom=%.3f offset=%+.2f",
                        tostring(cfg.show), tonumber(cfg.font) or 0, tonumber(cfg.right) or 0,
                        tonumber(cfg.bottom) or 0, tonumber(cfg.offset) or 0))
                    pcall(vise.gameui.notice, "tip", "", state.adjust_on
                        and "歌词调整：右摇杆移动 · LT 缩小 / RT 放大 · 松开轮盘或按 B 退出"
                        or "歌词调整结束", nil, state.adjust_on and 6 or 2)
                else
                    state.back_fired = true
                    log_op("adjust", "ignored (hold BACK but radio not playing)")
                end
            end
        else
            state.back_down = false
            state.back_fired = false
        end
    end

    if state.adjust_on then
        local function end_adjust(reason, msg)
            state.adjust_on = false
            state.adj_key = nil
            state.adj_stick_s = 0.0
            state.adj_acc_r = 0.0
            state.adj_acc_b = 0.0
            state.adj_font_key = nil
            state.adj_font_at = 0.0
            flush_cfg_step("adjust")
            flush_cfg_step("adjust_font")
            log_op("adjust", "off (" .. reason .. ")")
            pcall(vise.gameui.notice, "tip", "", msg or "歌词调整结束", nil, 2)
        end

        -- 屏蔽游戏控制（方向键/扳机在游戏里各有功能，不屏蔽会误触）
        -- ⚠ 第三参 true 才是禁用（false = 不禁用，2026-12-20 实机发现以前传 false 没生效）
        for _, h in ipairs(ADJUST_BLOCK) do
            pcall(vise.native.call, "PAD::DISABLE_CONTROL_ACTION", "i32,u32,b->", 0, h, true)
        end
        local ok_exit, exit_b = pcall(vise.input.pad_just_pressed, "B")
        if ok_exit and exit_b then
            end_adjust("B")
        elseif not state.on_custom or not wheel_open() then
            -- 改歌词前提：必须始终在电台界面（云电台 + 电台轮盘打开）。
            -- 松开轮盘键 / 键盘左方向键、切出云电台等任何「不在电台界面」的情况都立即自动退出调整。
            end_adjust("left radio interface", "已离开电台界面，歌词调整结束")
        else
            -- 晃左摇杆累计几秒 → 自动退出调整模式（兜底，防止手柄误拿时出不来）
            do
                local okx, lx = pcall(vise.input.pad_axis, "LX")
                local oky, ly = pcall(vise.input.pad_axis, "LY")
                local ax = (okx and type(lx) == "number") and math.abs(lx) or 0.0
                local ay = (oky and type(ly) == "number") and math.abs(ly) or 0.0
                local mag = math.max(ax, ay)
                if mag >= ADJUST_STICK_ON then
                    state.adj_stick_s = (state.adj_stick_s or 0.0) + dt_real
                elseif mag <= ADJUST_STICK_OFF then
                    state.adj_stick_s = 0.0
                end
            end
            if (state.adj_stick_s or 0.0) >= ADJUST_STICK_EXIT then
                end_adjust("left stick")
            else
                -- 右摇杆移动歌词：连续模拟量比例调速（带死区消除后从 0 线性过渡），支持斜向同时移。
                -- SDK 约定 pad_axis("RX"/"RY")：右推为正、上推为正。
                --   上推 (ry>0) → bottom 减小 = 上移；下推 (ry<0) → bottom 增大 = 下移
                --   右推 (rx>0) → right 减小 = 右移；左推 (rx<0) → right 增大 = 左移
                local function pos_axis(axis_name)
                    local ok, v = pcall(vise.input.pad_axis, axis_name)
                    local raw_v = (ok and type(v) == "number") and v or 0.0
                    local mag = math.abs(raw_v)
                    if mag < ADJ_POS_DEAD then
                        return 0.0
                    end
                    local s = (mag - ADJ_POS_DEAD) / (1.0 - ADJ_POS_DEAD)
                    if s > 1.0 then
                        s = 1.0
                    end
                    return raw_v > 0 and s or -s
                end
                local rx = pos_axis("RX")
                local ry = pos_axis("RY")
                local unit_b = tonumber(cfg.BOTTOM_STEP) or 0.01
                local unit_r = tonumber(cfg.RIGHT_STEP) or 0.01
                state.adj_acc_b = (state.adj_acc_b or 0.0) + (-ry) * ADJ_POS_SPEED * dt_real
                state.adj_acc_r = (state.adj_acc_r or 0.0) + (-rx) * ADJ_POS_SPEED * dt_real
                local log_parts = {}
                local changed = false
                for _ = 1, 8 do
                    local did = false
                    if state.adj_acc_b <= -unit_b then
                        pcall(cfg.step, "bottom", -1)
                        state.adj_acc_b = state.adj_acc_b + unit_b
                        did = true
                        log_parts[#log_parts + 1] = "up"
                    elseif state.adj_acc_b >= unit_b then
                        pcall(cfg.step, "bottom", 1)
                        state.adj_acc_b = state.adj_acc_b - unit_b
                        did = true
                        log_parts[#log_parts + 1] = "down"
                    end
                    if state.adj_acc_r <= -unit_r then
                        pcall(cfg.step, "right", -1)
                        state.adj_acc_r = state.adj_acc_r + unit_r
                        did = true
                        log_parts[#log_parts + 1] = "right"
                    elseif state.adj_acc_r >= unit_r then
                        pcall(cfg.step, "right", 1)
                        state.adj_acc_r = state.adj_acc_r - unit_r
                        did = true
                        log_parts[#log_parts + 1] = "left"
                    end
                    if not did then
                        break
                    end
                    changed = true
                end
                if not changed then
                    flush_cfg_step("adjust")
                elseif #log_parts > 0 then
                    log_cfg_step("adjust", log_parts[1], now)
                end

                -- LT / RT 缩放字号（保留原 0.12s 连续档位手感）
                local ok_t, lt = pcall(vise.input.pad_is_down, "LT")
                local ok_rt, rt = pcall(vise.input.pad_is_down, "RT")
                local fkey = nil
                if ok_t and lt then
                    fkey = "lt"
                elseif ok_rt and rt then
                    fkey = "rt"
                end
                if fkey ~= nil then
                    if fkey ~= state.adj_font_key or (now - (state.adj_font_at or 0.0)) >= ADJUST_REPEAT then
                        state.adj_font_at = now
                        pcall(cfg.step, "font", fkey == "lt" and -1 or 1)
                        log_cfg_step("adjust_font", fkey, now)
                    end
                else
                    flush_cfg_step("adjust_font")
                end
                state.adj_font_key = fkey
            end
        end
    end

    -- 歌词速度微调：呼出电台轮盘（按住十字键左）时 RT = 加快歌词、LT = 减慢歌词；
    -- 每档 ±cfg.OFFSET_STEP 秒，按住每 KEY_REPEAT 秒再调一档；
    -- 偏移量**只对当前这首歌有效**（不写 storage，换歌时 probe_song 会调 cfg.reset_offset 清零）。
    -- 只在云电台 + 轮盘打开时生效（和左侧控制面板的「加快歌词 RT / 减慢歌词 LT」两行对应）。
    do
        local dir = 0
        if state.on_custom and not state.adjust_on and wheel_open() then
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
                log_cfg_step("offset", dir > 0 and "rt" or "lt", now)
            end
        else
            flush_cfg_step("offset")
        end
        state.font_dir = dir
    end

    -- 字号 / 位置只在游戏「设置 → 显示 → 歌词」分区里调（没有 F8 面板；
    -- 键盘 INSERT 只负责开关歌词，不调字号/位置）

    -- 设置模块每帧：处理「设置行需要重建」
    if type(cfg.tick) == "function" then
        pcall(cfg.tick)
    end

    -- 只在云电台时探测当前歌曲。
    -- ⚠ 每帧先快速看一眼「下一首」的标签（id+1）：换歌时插件会把标签写成 9900000+n+1，
    --   命中就立刻切歌，把识别延迟从「最多 0.15s」压到「最多 1 个 tick」——
    --   原来这 0.15s 就是「歌词整体偏慢」的固定来源（t 在认出歌的那一刻才归零，而音频已经开始放了）。
    --   没命中才按 probe_interval 做完整探测（含头扫 0..255 与线性扫描兜底；连续找不到自动退避防 256 空转）。
    if state.on_custom then
        if not state.paused then
            state.probe = state.probe + dt_real
            local quick = false
            if state.label_id ~= nil and (now - (state.quick_off_at or 0.0)) > 2.0 then
                local nid = SONG_LABEL_BASE + ((state.label_id - SONG_LABEL_BASE + 1) % SONG_LABEL_MOD)
                local okq, s = pcall(song_label, nid, "S")
                quick = okq and s ~= ""
            end
            if quick or state.probe >= probe_interval then
                state.probe = 0.0
                local before = state.key
                local ok, err = pcall(probe_song)
                if not ok then
                    log_once("probe", "probe error: " .. tostring(err))
                    probe_interval = 1.0
                elseif quick and state.key == before then
                    -- 快速探测命中但歌没变（残留标签）：先停 2 秒，避免每帧都跑完整探测
                    state.quick_off_at = now
                    probe_interval = PROBE_INTERVAL
                elseif state.label_id ~= nil then
                    -- 已认出当前标签：恢复 0.15s 快扫，后续换歌交给逐 tick 的 quick 快速通道
                    probe_interval = PROBE_INTERVAL
                else
                    -- 连续找不到标签：0.15s → 0.5s → 1.0s 封顶退避；首次探测仍是 256 全速扫，不影响跨局首认速度
                    if probe_interval < 0.5 then
                        probe_interval = 0.5
                    elseif probe_interval < 1.0 then
                        probe_interval = 1.0
                    end
                end
            end
        end
    else
        state.probe = PROBE_INTERVAL
        probe_interval = PROBE_INTERVAL
    end

    -- 只在云电台且游戏未暂停时累加歌曲时间（切走时冻结）。
    if not state.paused and state.on_custom then
        state.t = state.t + dt_real
    end
    -- 热重载 / 首次识别后还没排下一首：补排一次（不等换歌）
    if state.on_custom and state.key ~= nil and state.next_sel == nil then
        pick_next(now)
    end
    -- 随机换歌跟踪（放在 probe_song 之后：用最新识别到的歌名判断是否已切到目标曲）
    local ok_r, err_r = pcall(step_random_switch, now, dt_real)
    if not ok_r then
        state.pending_random = nil
        log_once("rand", "random switch error: " .. tostring(err_r))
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
            log_op("err", "draw_image failed: " .. tostring(path))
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

-- 行号 row（0 起）在第几页、页内第几行；路径相对 scripts 目录（lyrics/xxx_p0.png，旧整页库用）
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

-- 2026-12-25 显存优化：单行小图（line_strips = 1）与旧整页大图库双兼容。
-- 背景：旧版每张页图 1560×3536（未压缩 RGBA 约 21 MB 显存/张），VISE draw_image 按路径缓存且无释放接口，
-- 长时间连续切新歌会导致缓存累积吃显存。新库每行一张小图（约 0.15 MB/张），歌词文本坐标与旧版完全一致。
-- 若玩家刚更新脚本但还没重跑预生成（索引里没有 line_strips），自动走旧页图画法，绝不空白。
local function is_line_strips()
    return lib ~= nil and tonumber(lib.line_strips) == 1
end

-- 返回 path, dx, dy, dw, dh（draw_image 用的屏幕坐标与宽高，与行顶 row_top / 行高 rowH 对齐）。
-- 参数：row 行号（0 起）、line_w 文字像素宽（cur[3]）、row_top 当前句屏幕顶、rowH 当前句屏幕行高、
--       ds 缩放、x0 页图模式左缘、stripW 页图模式宽、stripH 页图模式高、cur_edge 文字右缘屏幕 x。
local function line_draw_rect(ent, row, line_w, row_top, rowH, ds, x0, stripW, stripH, cur_edge)
    if is_line_strips() then
        local pages = ent.pages
        local prefix = (type(pages) == "table") and pages[1] or nil
        if type(prefix) ~= "string" then
            return nil
        end
        local path = tostring(prefix) .. "_l" .. tostring(row) .. ".png"
        local w_px = math.max(48, math.ceil(tonumber(line_w) or 0) + 24)
        local max_w = tonumber(lib.strip_w) or 1560
        if w_px > max_w then
            w_px = max_w
        end
        local dw = w_px * ds
        local pad_r = stripW - (tonumber(lib.text_right) or 1548) * ds   -- = 12 * ds（STRIP_W - TEXT_RIGHT）
        local dx = cur_edge + pad_r - dw
        return path, dx, row_top, dw, rowH
    end
    local path, row_in = line_page(ent, row)
    if path == nil then
        return nil
    end
    return path, x0, row_top - row_in * rowH, stripW, stripH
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
    -- 绘制时间 = 已播秒数 + 默认提前量（抵消换歌识别滞后）+ 单曲微调偏移（正=提前/加快，负=延后/减慢）
    local t = state.t + LYRIC_LEAD + (tonumber(cfg.offset) or 0.0)

    -- 每条行数据是 { 时间秒, 行号, 宽度像素, 句尾秒 }（数组下标 1/2/3/4，模块最小化；第 4 个 0=没有）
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
        local path, dx, dy, dw, dh = line_draw_rect(ent, cur[2], cur[3], cur_top, rowH, ds, x0, stripW, stripH, cur_edge)
        if path ~= nil then
            local clip_x = math.min(dx, cur_edge - curW)
            local clip_r = math.max(dx + dw, cur_edge)
            clip_push(clip_x, cur_top - 2 * s, clip_r - clip_x, rowH + 4 * s)
            draw_img(path, dx, dy, dw, dh, 1, 1, 1, DIM_ALPHA)

            local t0 = tonumber(cur[1]) or 0.0
            -- 句尾：优先用预生成带上的逐字句尾 cur[4]（> t0 才有效）；
            -- 没有（0 / 老库）就回退到下一行时间戳（老行为）。
            local tEnd = tonumber(cur[4]) or 0.0
            if tEnd <= t0 then
                tEnd = nil
                if idx >= 1 and idx + 1 <= #lines then
                    local ne = lines[idx + 1]
                    if type(ne) == "table" and type(ne[1]) == "number" then
                        tEnd = ne[1]
                    end
                end
            end
            local frac = 1.0
            if tEnd ~= nil and tEnd > t0 then
                frac = (t - t0) / (tEnd - t0)
                if frac < 0 then
                    frac = 0.0
                elseif frac > 1 then
                    frac = 1.0
                end
            end
            if frac > 0.002 and curW > 0 then
                clip_push(cur_edge - curW, cur_top - 2 * s, curW * frac, rowH + 4 * s)
                draw_img(path, dx, dy, dw, dh, PINK[1], PINK[2], PINK[3], 1.0)
                clip_pop()
            end
            clip_pop()
        end

        -- 下一句：小一号、半透明白
        if has_nxt then
            local path2, dx2, dy2, dw2, dh2 = line_draw_rect(ent, nxt[2], nxt[3], next_top, rowH2, ds2, x02, stripW2, stripH2, nxt_edge)
            if path2 ~= nil then
                clip_push(dx2, next_top - 2 * s, dw2, rowH2 + 4 * s)
                draw_img(path2, dx2, dy2, dw2, dh2, 1, 1, 1, NEXT_ALPHA)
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

    local path, dx, dy, dw, dh = line_draw_rect(ent, nxt[2], nxt[3], top, rowH, ds, x0, stripW, stripH, edge)
    if path ~= nil then
        clip_push(dx, top - 2 * s, dw, rowH + 4 * s)
        draw_img(path, dx, dy, dw, dh, 1, 1, 1, alpha)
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

-- 插件「云电台控制」面板（overlay 的 controls 卡片）几何，镜像 src/radio_hud.hpp 的 layout()：
--   ctl_px = max(12, round(0.02*sh))；em ≈ 1.24*ctl_px；pad = 0.75em；head_h ≈ 1.28*ctl_px*1.24；
--   row = 1.78em；共 9 行（播放/暂停、下一首、上一首、加快歌词、减慢歌词、音量加、音量减、
--   打开歌单、长按调整歌词）；面板底边 = 0.955*sh → 顶边 = 0.955*sh - panel_h。
--   （之前写死 0.528*sh 在 1580x990 下比面板顶边 0.485*sh 低 → 提示块压在面板上。）
local function panel_top(sh)
    local ctl_px = math.max(12, math.floor(0.02 * sh + 0.5))
    local em = ctl_px * 1.24
    local pad = em * 0.75
    local head_h = ctl_px * 1.28 * 1.24
    local row = em * 1.78
    local panel_h = head_h + pad * 1.55 + row * 9 + pad * 0.55
    return sh * 0.955 - panel_h
end

-- 正在播放 + 下一首 提示块：
--   · 轮盘关闭时：换歌后显示 NEXT_HINT_SECS 秒（末尾 0.5s 淡出），位置在原来「播放中」卡片下方；
--   · 按住左键打开轮盘时：提示块画在控制面板上方（按分辨率算面板顶边）、常显
--     （这样轮盘打开时也能看到当前歌 + 下一首，且不会和面板叠在一起）。
local function draw_hints()
    if not state.on_custom or state.paused then
        return
    end
    -- 问题 3（歌单页「设置」标签里的三档开关，1=全部开 / 2=仅轮盘内显示 / 3=全部关闭）：
    -- hint_mode 由歌单脚本持久化并通过 bridge.hint_mode 共享；只门控提示卡绘制，不动歌词和切歌逻辑。
    local wh = wheel_open()
    if not bridge.hint_visible(bridge.hint_mode, wh) then
        return
    end
    local okv, sw, sh = pcall(vise.ui.viewport_size)
    if not okv or type(sw) ~= "number" or type(sh) ~= "number" or sw <= 0 or sh <= 0 then
        return
    end
    local h = sh * 0.036
    local pad = sh * 0.005
    local gap = sh * 0.004
    local block_h = (h + pad * 2) * 2 + gap
    local a = 1.0
    local top = 0.0
    if wh then
        -- 面板顶边按分辨率算（panel_top），提示块贴在面板上方留 1.2% 间距
        top = panel_top(sh) - sh * 0.012 - block_h
        if top < sh * 0.08 then
            top = sh * 0.08
        end
    else
        local age = (state.now or 0.0) - (state.next_at or -1.0)
        if age < 0 or age > NEXT_HINT_SECS then
            return
        end
        a = math.min(1.0, (NEXT_HINT_SECS - age) / 0.5)
        if a <= 0 then
            return
        end
        -- 下一首条保持在原来卡片下方（CARD_BOTTOM + 0.006）；正在播放条叠在它上面
        top = sh * CARD_BOTTOM + sh * 0.006 - (h + pad * 2 + gap)
    end
    if state.now_png_path == nil and state.next_png_path == nil then
        return
    end
    local x = sw * CARD_X
    local y = top
    local function strip(path, wpx)
        if path == nil then
            return
        end
        local w = h * ((tonumber(wpx) or 600) / NEXT_PNG_H)
        local max_w = sw - x - sw * 0.02      -- 兜底：不超出屏幕右边（PNG 侧已截断到 ≤700px）
        if w > max_w then
            w = max_w
        end
        draw_rect(x, y, w + pad * 0.6, h + pad * 2, 0.09, 0.085, 0.145, 0.86 * a, 0)
        draw_img(path, x + pad * 0.3, y + pad, w, h, 1, 1, 1, a)
        y = y + h + pad * 2 + gap
    end
    strip(state.now_png_path, state.now_png_w)
    strip(state.next_png_path, state.next_png_w)
end

pcall(function()
    vise.ui.on_hud(function()
        local ok, err = pcall(draw_lyrics)
        if not ok and not state.hud_err then
            state.hud_err = true
            log_op("err", "hud error: " .. tostring(err))
        end
        local ok2, err2 = pcall(draw_hints)
        if not ok2 and not state.hud_err then
            state.hud_err = true
            log_op("err", "hint error: " .. tostring(err2))
        end
    end)
end)

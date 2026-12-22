--!nonstrict
-- 电台音量条 / 操作提示（键盘版）
--
-- ===========================================================================
-- 这个脚本解决什么问题
-- ===========================================================================
-- Custom Radio 插件**已经**给键盘绑好了全套键位，按下就能生效（见 radio.ini
-- 第 90-95 / 194-198 行）：
--       key_vol_up      = '='   音量 +
--       key_vol_down    = '-'   音量 -
--       key_next_track  = END   下一首
--       key_prev_track  = HOME  上一首
--       key_next_source = PGDN  下一个音源
--       key_prev_source = PGUP  上一个音源
--       key_pause       = PAUSE 暂停
--
-- 所以「动作层」是完整的。缺的只有**可视化**：
--
--   插件的音量竖条只在「电台轮盘打开 + pad_wheel_vol_up/down 手柄按键」时才绘制。
--   radio.ini 的原注释写得很明确：
--     "volume on the radio wheel: while the wheel is open, the configured buttons
--      change the volume of the station playing ... A vertical bar under the song bar
--      stays on the open wheel for vol_bar_seconds, then fades over 0.5 s."
--   键盘的 key_vol_up/down 是**全局**绑定、不经过轮盘，所以音量数值真的变了，
--   屏幕上却一根条都没有 —— 看起来就像按键没生效。
--
-- 实测证据（radio.log 14:23:31 轮盘打开 → 14:23:51 关闭）：
--   同一时段 "custom-radio: Custom volume 85 / 80 / ... / 25 / ... / 45" 一路在变，
--   说明键盘 = / - 在轮盘内也生效；而这段时间只有 "bar: shown/hidden"
--   （那是 song_bar 歌曲进度条），**没有任何音量条记录** —— 缺口就在这里。
--
-- ===========================================================================
-- 本脚本的职责（刻意做得很窄）
-- ===========================================================================
--   ★ 只补「可视化」，不碰「动作」。
--
--   动作全部交给插件（它是权威，且已经绑好了）。本脚本只做两件事：
--     1. 监听同样的按键，在屏幕上画一根音量条 —— 不需要打开轮盘，按了就显示。
--        位置、高度、停留时长、颜色都跟着 radio.ini 走，和手柄版观感一致。
--     2. 切歌 / 换音源 / 暂停时给一行轻提示，让键鼠玩家知道操作生效了。
--
--   为什么不在脚本里自己调 native 改音量：插件已经在响应同一个键了，本脚本再调
--   一次就是「一次按键走两档」（音量跳变一倍）。这类重复执行是最容易埋进去、
--   又最难查的 bug，所以这里绝不做动作，只做显示。
--
-- ===========================================================================
-- 音量数值从哪来（重要）
-- ===========================================================================
--   音量条必须显示**真实值**，不能自己瞎猜。
--
--   ⚠ 注意（2026-12-17 实测纠正）：插件**不会**把游戏内调的音量写回 radio.ini。
--   证据：一次 35 分钟的会话里音量从 85 一路调到 45（vise.log 有完整记录），
--   但 radio.ini 的 mtime 始终停在会话开始前，volume 仍是 90。
--   也就是说 ini 里的 volume 是**启动默认值**，游戏内调整只存在内存里，
--   退出游戏就丢，下次启动还是从 ini 的 90 开始。
--
--   这对本脚本的影响：模块里的数字代表「每次启动时的音量」，不是「上次玩到多少」。
--   玩家在游戏里调过之后，条会从 ini 值开始、跟着按键走，只要两边 step 一致
--   就不会错位；想让它和「当前实际值」完全对齐，最稳的办法是重开游戏（音量回到
--   ini 值）后再看。以前这里写的「插件实时写回 ini」是错的，已改正。
--
--   ini 仍然是**唯一权威来源**：它是游戏启动时读的那个值，也是键位的来源。
--
--   但 VISE 的 Luau 沙盒**没有文件读取 API**（vise 顶层只有 storage / native /
--   memory / input / ui / gameui，没有 io / fs / read_file），脚本读不到 ini。
--
--   解法沿用项目已有的「预生成模块」模式（和 netease_lyrics_library.luau 一样）：
--     tools/gen_radio_pc_config.py 读 radio.ini → 写 scripts/lib/radio_pc_config.luau
--     → 本脚本 require 它。
--   所以改了 radio.ini 里的音量/键位之后，重跑 09-更新PC音量条配置.bat 就能同步过来。
--
--   如果那个模块缺失或是占位（return nil），本脚本退回下面的 DEFAULTS，
--   功能照常，只是音量百分比从 45% 起算 —— 按几下就和真实值对齐了
--   （插件按 volume_step 走，本脚本用同一个 step）。
--
-- ===========================================================================
-- 键位同步
-- ===========================================================================
--   键位也从生成的配置里读，不在这里写死。这样用户在 radio.ini 里把
--   key_vol_up 改成别的键，本脚本跟着变，不会出现「插件响应 A 键、脚本等 B 键」的错位。

-- ---------------------------------------------------------------------------
-- 兜底默认值：只在 radio_pc_config.luau 缺失/是占位时用到
-- 数值和插件出厂默认一致（radio.ini 第 73 / 94 / 95 / 148 / 150 / 152 行）
-- ---------------------------------------------------------------------------
local DEFAULTS = {
    custom_volume = 45,
    game_volume = 100,
    step = 5,
    bar_seconds = 2.0,
    bar_height = 0.085,
    color = { 0.988, 0.541, 0.706 },   -- radio.ini 的 bar_color=FD8AB4
    keys = {
        vol_up = "=",
        vol_down = "-",
        next_track = "END",
        prev_track = "HOME",
        next_source = "PGDN",
        prev_source = "PGUP",
        pause = "PAUSE",
    },
}

-- 读生成的配置；任何一步失败都退回 DEFAULTS，绝不让脚本因为配置缺失而罢工
local CFG = DEFAULTS
do
    local ok, mod = pcall(require, "radio_pc_config")
    if ok and type(mod) == "table" then
        -- 逐字段合并，而不是整表替换：旧版生成物可能少了新加的字段
        if type(mod.custom_volume) == "number" then CFG.custom_volume = mod.custom_volume end
        if type(mod.game_volume) == "number" then CFG.game_volume = mod.game_volume end
        if type(mod.step) == "number" and mod.step >= 1 then CFG.step = mod.step end
        if type(mod.bar_seconds) == "number" then CFG.bar_seconds = mod.bar_seconds end
        if type(mod.bar_height) == "number" then CFG.bar_height = mod.bar_height end
        if type(mod.color) == "table" and #mod.color >= 3 then CFG.color = mod.color end
        if type(mod.keys) == "table" then
            for k, v in pairs(mod.keys) do
                if type(v) == "string" and v ~= "" then
                    CFG.keys[k] = v
                end
            end
        end
    end
end

local HINT_SECONDS = 1.2
local KEY_REPEAT = 0.12        -- 按住不放的连发间隔（与插件轮盘的响应节奏相当）
local FADE_SECONDS = 0.4

-- 网易云电台在电台轮盘里的 station hash（插件日志 "Custom label F60CF1EA"）。
-- 用来判断「现在听的是不是网易云电台」→ 决定音量条该读 custom_volume 还是 game_volume。
-- 这两个音量在插件里是**两套独立的值**（radio.ini 第 73 / 150 行），混用会让条显示错值。
local CUSTOM_STATION_HASH = 0xF60CF1EA

-- 切歌 / 换音源的小提示必须是英文 ASCII：
-- VISE 0.5.2 的 ImGui 字体没有中文字形（netease_lyrics.luau 里的注释记过这条），
-- draw_text 传中文会画成一排豆腐块。中文含义见 README。
--
-- ⚠ 提示里刻意**带上键名**（"END  NEXT TRACK" 而不只是 "NEXT TRACK"）：
--   插件的轮盘控制面板（radio.ini 的 show_controls=1）显示的是**手柄按键名**
--   （pad_wheel_vol_up=UP / pad_wheel_next_track=B 这些），键鼠玩家照着面板按
--   根本按不出来 —— 面板上没有任何地方告诉他键盘该按哪个键。
--   本脚本的提示是唯一会告诉键鼠玩家的地方，所以必须把键名打出来。
--   这也是「PC 端适配」里最容易被忽略的一环：功能早就通了，但玩家不知道。
local function hint_for(key, label)
    if type(key) ~= "string" or key == "" then
        return label
    end
    return key .. "   " .. label
end

-- ---------------------------------------------------------------------------
-- 状态
-- ---------------------------------------------------------------------------

-- 两个音量各存一份（0.0-1.0），不要共用一个变量：插件里 custom 和 game 是两套值，
-- 共用一个会让「在网易云电台调到 45，切到原版电台又显示 45」这种错值出现。
local vol_custom = CFG.custom_volume / 100.0
local vol_game = CFG.game_volume / 100.0

local bar_until = 0.0          -- 音量条消失时刻（含淡出）
local last_key_at = 0.0        -- 连发节流
local hint_text = nil
local hint_until = 0.0
local on_custom = false        -- 当前是否停在网易云电台
local logged = {}
local vol_log_at = -10.0       -- 音量键操作日志的节流（按住连发时最多每 0.6s 记一条）
local vol_log_last = -1        -- 上次记下的音量档位（没变就不重复记）
local vol_pending = nil        -- 节流期间最后停到的档位，松开时补记

local function clamp01(x)
    if x < 0.0 then return 0.0 end
    if x > 1.0 then return 1.0 end
    return x
end

-- 操作日志（2026-12-22，Task #28）：进游戏后玩家对电台的每个操作都要留痕，方便复盘。
-- vise.log 每行由 VISE 自己加 [INFO]，不带时刻 → 这里自己带 [HH:MM:SS]；
-- 单条最多 256 字节（VISE 的硬限制），超长按 UTF-8 边界截断，避免汉字被截成半个变成乱码。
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
    pcall(vise.log, clip_bytes(string.format("[%s] [radio-pc] %s %s", stamp, tag, tostring(msg or "")), 220))
end

local function log_once(tag, msg)
    if logged[tag] then return end
    logged[tag] = true
    log_op("once", msg)
end

local function is_down(key)
    if type(key) ~= "string" or key == "" then return false end
    local ok, r = pcall(vise.input.is_down, key)
    return ok and r == true
end

local function just_pressed(key)
    if type(key) ~= "string" or key == "" then return false end
    local ok, r = pcall(vise.input.just_pressed, key)
    return ok and r == true
end

local function show_hint(text)
    hint_text = text
    hint_until = vise.time.clock() + HINT_SECONDS
end

-- 现在是不是停在网易云电台？
-- 只用 _GET_PLAYER_RADIO_STATION_HASH：它在任何地方都能调，不需要玩家在车里；
-- 而且插件自己也是靠这个 hash 让 Custom 出现在轮盘上（日志里的 F60CF1EA 就是它）。
--
-- ⚠ 不是每 tick 都查：native.call 有开销，而「当前在哪个台」这个状态变化很慢
--   （玩家切台是手动动作）。0.5s 一次足够，切台后条最多慢半秒换基准值，看不出来。
--   顺带避免在 UI 回调里调 native（那是被禁止的，会抛 pcall 错）。
local STATION_POLL = 0.5
local next_station_poll = 0.0

local function refresh_station(now)
    if now < next_station_poll then
        return
    end
    next_station_poll = now + STATION_POLL
    local ok, hash = pcall(vise.native.call, "AUDIO::_GET_PLAYER_RADIO_STATION_HASH", "->u32")
    if ok and type(hash) == "number" then
        local was = on_custom
        on_custom = (hash == CUSTOM_STATION_HASH)
        if on_custom ~= was then
            -- 切台（进/出网易云电台）也记一条：复盘时能对上「哪一刻在哪个台」
            vol_log_last = -1
            vol_pending = nil
            log_op("station", string.format("-> %s (hash=0x%08X)",
                on_custom and "NetEase Radio (Custom)" or "other station", hash))
        end
    end
end

local function current_volume()
    if on_custom then
        return vol_custom
    end
    return vol_game
end

local function set_current_volume(v)
    v = clamp01(v)
    if on_custom then
        vol_custom = v
    else
        vol_game = v
    end
end

-- ---------------------------------------------------------------------------
-- 输入：只刷新显示，绝不执行动作
-- ---------------------------------------------------------------------------
vise.on_tick(function()
    local now = vise.time.clock()

    -- 定期读一次当前电台：玩家可能在车上随手切台，音量条必须跟着换基准值
    refresh_station(now)

    local up = is_down(CFG.keys.vol_up)
    local dn = is_down(CFG.keys.vol_down)

    -- 音量：按住连续走档。
    -- ⚠ 这里**不能**调 native 改音量 —— 插件已经在响应同一个键（日志证明轮盘内外都生效），
    --   再调一次就变成一次按键走两档。本脚本只把本地估值推进一格，让条跟上插件的实际变化。
    if (up or dn) and now - last_key_at >= KEY_REPEAT then
        last_key_at = now
        local step = CFG.step / 100.0
        set_current_volume(current_volume() + (up and step or -step))
        bar_until = now + math.max(CFG.bar_seconds, 0.5)
        log_once("vol", string.format(
            "音量条已接管键盘显示（每档 %d%%；音量本身仍由插件修改，本脚本不改动作）", CFG.step))
        -- 每次音量操作都记：按住连发时节流 0.6s 记一条；松开时补记最终的档位（见下面的 vol_pending）
        local pct = math.floor(current_volume() * 100.0 + 0.5)
        if pct ~= vol_log_last and (now - vol_log_at >= 0.6) then
            vol_log_at = now
            vol_log_last = pct
            vol_pending = nil
            log_op("key", string.format("%s%s -> %d%% (%s)%s", up and "VOL_UP " or "VOL_DOWN ",
                up and CFG.keys.vol_up or CFG.keys.vol_down, pct,
                on_custom and "custom" or "game", on_custom and "" or " [not on NetEase Radio]"))
        elseif pct ~= vol_log_last then
            -- 节流窗口内：只记下最后停到的档位，等松开再补记（不要把 vol_log_last 提前改掉）
            vol_pending = pct
        end
    elseif not (up or dn) then
        -- 松开后才把最后一次没来得及记的档位补上（保证日志里最后停在多少是准的）。
        -- ⚠ 必须带 not (up or dn)：按住连发时两次 KEY_REPEAT 之间也会走到这里，
        --   不判就会每 0.12s 刷一条，0.6s 节流形同虚设。
        if vol_pending ~= nil and vol_pending ~= vol_log_last then
            vol_log_last = vol_pending
            log_op("key", string.format("VOL -> %d%% (%s)", vol_log_last, on_custom and "custom" or "game"))
        end
        vol_pending = nil
    end

    -- 切歌 / 换音源 / 暂停：只给提示，不执行动作（插件已绑同样的键）
    -- 提示里带上键名，让键鼠玩家知道刚才按的是什么键、下次不用再猜
    if just_pressed(CFG.keys.next_track) then
        show_hint(hint_for(CFG.keys.next_track, "NEXT TRACK"))
        log_op("key", string.format("NEXT_TRACK (%s) on=%s", CFG.keys.next_track, on_custom and "custom" or "game"))
    elseif just_pressed(CFG.keys.prev_track) then
        show_hint(hint_for(CFG.keys.prev_track, "PREV TRACK"))
        log_op("key", string.format("PREV_TRACK (%s) on=%s", CFG.keys.prev_track, on_custom and "custom" or "game"))
    elseif just_pressed(CFG.keys.next_source) then
        show_hint(hint_for(CFG.keys.next_source, "NEXT SOURCE"))
        log_op("key", string.format("NEXT_SOURCE (%s) on=%s", CFG.keys.next_source, on_custom and "custom" or "game"))
    elseif just_pressed(CFG.keys.prev_source) then
        show_hint(hint_for(CFG.keys.prev_source, "PREV SOURCE"))
        log_op("key", string.format("PREV_SOURCE (%s) on=%s", CFG.keys.prev_source, on_custom and "custom" or "game"))
    elseif just_pressed(CFG.keys.pause) then
        show_hint(hint_for(CFG.keys.pause, "PAUSE / RESUME"))
        log_op("key", string.format("PAUSE_RESUME (%s) on=%s", CFG.keys.pause, on_custom and "custom" or "game"))
    end
end)

-- ---------------------------------------------------------------------------
-- 绘制
-- ---------------------------------------------------------------------------
vise.ui.on_hud(function()
    local now = vise.time.clock()
    local okv, sw, sh = pcall(vise.ui.viewport_size)
    if not okv or type(sw) ~= "number" or sw <= 0 or type(sh) ~= "number" or sh <= 0 then
        return
    end

    -- UI 按 1080p 基准缩放：4K 下不放大、720p 下不挤成一团。
    -- 用高度而不是宽度做基准，因为竖条的高度是主要视觉量（16:9 / 21:9 都能对上）。
    local s = sh / 1080.0
    if s <= 0 then s = 1.0 end

    -- ---- 音量条 ----
    -- 位置：屏幕右侧偏下。避开三处已知 HUD：
    --   · 轮盘歌曲进度条 bar_x=0.4350 / bar_y=0.4000（屏幕中间偏左）
    --   · 歌词区 right_frac=0.035 / bottom_frac=0.962（右下角）
    --   · 插件的 "正在播放" 卡片 now_playing_x=0.0165 / y=0.695（左下角）
    -- 右侧中部是干净的。
    local left = bar_until - now
    if left > -FADE_SECONDS then
        local a = 1.0
        if left < 0.0 then
            a = 1.0 + (left / FADE_SECONDS)
            if a < 0.0 then a = 0.0 end
        end

        local vol = current_volume()
        local bar_w = 10.0 * s
        -- 高度用 radio.ini 的 vol_bar_height（占屏幕高度比），和手柄版视觉一致
        local bar_h = sh * math.max(CFG.bar_height, 0.03)
        local x = sw - 56.0 * s
        local y = sh * 0.52

        -- 轨道（黑底 + 圆角，和插件的竖条同风格）
        pcall(vise.ui.draw_rect, x, y, bar_w, bar_h, 0.0, 0.0, 0.0, 0.52 * a, bar_w * 0.5)

        -- 填充：从底部往上长（音量越大越高）
        local fill_h = bar_h * vol
        if fill_h > 0.5 then
            local r, g, b = CFG.color[1], CFG.color[2], CFG.color[3]
            pcall(vise.ui.draw_rect, x, y + (bar_h - fill_h), bar_w, fill_h,
                r, g, b, 0.95 * a, bar_w * 0.5)
        end

        -- 百分比数字放在条左边，右对齐贴住条
        local txt = string.format("%d%%", math.floor(vol * 100.0 + 0.5))
        local tw = 0
        local okm, mw = pcall(vise.ui.measure_text, txt)
        if okm and type(mw) == "number" then
            tw = mw
        end
        pcall(vise.ui.draw_text, x - tw - 10.0 * s, y + bar_h - 12.0 * s, txt,
            1.0, 1.0, 1.0, 0.92 * a)

        -- 标一行小字说明这是哪个音量（Custom = 网易云电台自己的音量，GAME = 原生电台音量）
        local tag = on_custom and "CUSTOM" or "GAME"
        local okt, tgw = pcall(vise.ui.measure_text, tag)
        local tgw2 = (okt and type(tgw) == "number") and tgw or 0
        pcall(vise.ui.draw_text, x - tgw2 - 10.0 * s, y - 16.0 * s, tag,
            0.78, 0.82, 0.90, 0.80 * a)
    end

    -- ---- 切歌 / 换音源提示 ----
    local hleft = hint_until - now
    if hint_text and hleft > -FADE_SECONDS then
        local a = 1.0
        if hleft < 0.0 then
            a = 1.0 + (hleft / FADE_SECONDS)
            if a < 0.0 then a = 0.0 end
        end
        -- 居中小字，避开车名（左下）和雷达（左下/中下）
        local okw2, tw2 = pcall(vise.ui.measure_text, hint_text)
        local w2 = (okw2 and type(tw2) == "number") and tw2 or 0
        pcall(vise.ui.draw_text, sw * 0.5 - w2 * 0.5, sh * 0.80, hint_text,
            1.0, 0.72, 0.42, 0.92 * a)
    end
end)

log_op("ready", string.format(
    "keys: %s/%s=vol %s/%s=prev/next %s/%s=source %s=pause | start Custom %d%% Game %d%% step %d%% (显示由本脚本画，动作全部由插件执行)",
    CFG.keys.vol_up, CFG.keys.vol_down, CFG.keys.prev_track, CFG.keys.next_track,
    CFG.keys.next_source, CFG.keys.prev_source, CFG.keys.pause,
    math.floor(vol_custom * 100.0 + 0.5), math.floor(vol_game * 100.0 + 0.5), CFG.step))

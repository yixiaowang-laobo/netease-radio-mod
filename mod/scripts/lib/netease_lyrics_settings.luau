--!nonstrict
-- 网易云电台歌词「位置 / 大小」设置模块（单独一个模块，供 netease_lyrics.luau require）。
--
-- 负责：
--   1. 歌词版式参数（字号缩放、右/下边距、显示开关）的读写与持久化（vise.storage）；
--      歌词速度偏移（offset）**不跨会话记住，也不跨歌继承**：每次进游戏、以及每次换歌都从 0
--      （原本速度）开始，只对当前这一首歌有效（轮盘打开时 RT = 加快 / LT = 减慢，微调用）。
--   2. 在游戏「设置 → 显示（Display）标签页最末尾」注册一个 Lyrics 分区
--      （VISE 原生 Game UI：vise.gameui.settings）。
--      ⚠ 当前**暂时屏蔽**（M.SETTINGS_UI_ENABLED = false）：游戏「设置 → 显示」页里
--        注册分区后出现带锁的异常行（701 / 9701、51 / 101 之类，VISE 借原生行渲染出错）。
--        先不注册任何分区/行，字号/位置用默认值；等 VISE 侧或注册方式修好再打开。
--      ⚠ 原生设置行只支持 bool 开关（kind 只能是 bool/label），所以微调做成「点一下走一档」的开关行：
--        打开某一行 → 走一档（开关本身留在「开」的位置，不再重建，避免抖动）。
--      「Show lyrics」是真正的开关行，状态跟着歌词脚本走。
--      ⚠ 每个分区最多 8 行（VISE docs/ui/pause-settings.md），本模块用 7 行，且代码里有硬上限保护。
--      ⚠ 分区标题和行标签**必须用英文**：VISE 会把它们当游戏文字表 key 查表，
--        中文查不到条目就渲染成「锁 + / + ‹ ›」的空壳行（这个 bug 已经踩过，见 build_rows 注释）。
--   3. 没有 F8 面板：大小和位置在游戏「设置」里调；手柄上用「歌词调整模式」调：
--      长按 BACK（View 键）0.8 秒进入/退出，模式中 DPAD 移动歌词、LT/RT 缩放字号、B 退出
--      （逻辑在 netease_lyrics.luau；这里只提供 cfg.step("font"|"right"|"bottom", dir) 走档 + 持久化）。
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
M.KEY_LAYOUT_VER = "lyrics_layout_ver"   -- 版式版本：3 = 默认底边 0.78（避开右下角载具信息卡，卡片顶约 0.80）

M.FONT_MIN, M.FONT_MAX, M.FONT_STEP = 0.60, 1.60, 0.05
M.RIGHT_MIN, M.RIGHT_MAX, M.RIGHT_STEP = 0.0, 0.50, 0.01
M.BOTTOM_MIN, M.BOTTOM_MAX, M.BOTTOM_STEP = 0.50, 0.98, 0.01
M.OFFSET_MIN, M.OFFSET_MAX, M.OFFSET_STEP = -4.0, 4.0, 0.1

M.show = true       -- 是否显示歌词
M.font = 1.0        -- 字号缩放（1 = 原始大小）
M.right = 0.035     -- 文字块右边缘留白（屏宽比例）
M.bottom = 0.78     -- 文字块底边（屏高比例）—— 0.78 让出右下角载具信息卡（佩罗/先驱者 + 驾驶权限…，顶约 0.80）
M.offset = 0.0      -- 歌词速度偏移（秒；正 = 歌词提前/加快，负 = 歌词延后/减慢）
                    -- ⚠ 不写 storage（不跨会话记住），且每次换歌都会被 reset_offset 清零：
                    --   只对当前这一首歌有效。

M.dirty = false     -- 设置行需要重建（下一帧 tick 里做，避免在 UI 回调里调原生 UI）
M.registered = false
M.section_id = nil  -- 分区「歌词」
M.rows = {}         -- 已注册的设置行 id
M.row_fail = 0      -- 本次重建中 row_add 失败的行数

-- ⚠ 热重载残留：模块级变量在脚本重载时会跟着重置（M.rows = {}、M.registered = false），
--   但游戏 UI 里上一轮注册的分区和行**不会**消失。于是新实例再 section_add 一次就多一套，
--   旧的那套成了没人管得着的孤儿行 —— 表现就是设置页里冒出一堆没有文字的空行
--   （只剩锁图标 / 斜杠 / 左右箭头，因为它们的绑定已经失效）。
--   解决办法：把注册过的 id 顺手写进 storage，新实例开工第一件事就是把旧 id 全删掉。
M.KEY_SECTION = "lyrics_ui_section"   -- 上一轮注册的分区 id
M.KEY_ROWS = "lyrics_ui_rows"         -- 上一轮注册的行 id 列表（逗号分隔）

-- ⚠ 原生每个分区最多 8 行（VISE docs/ui/pause-settings.md）。
--   这里必须硬保护：超出的行 VISE 会「借」原生行来凑，借出来的行没有我们的标签和绑定，
--   显示成「锁图标 + 斜杠 + 左右箭头」的裸壳 —— 就是那个空行 bug 的来历。
--   历史涨停点：上一版注册了 9 行（多了「歌词速度 加快/减慢」两行），直接越界。
M.MAX_ROWS = 8

-- ⚠ 设置分区开关：false = 不注册「Lyrics」分区（屏蔽游戏「设置 → 显示」页里的异常行）。
--   带锁的「701 / 9701」「51 / 101」两行就是注册分区后 VISE 借原生行渲染出来的异常行。
--   等设置页问题解决后再改回 true。
M.SETTINGS_UI_ENABLED = false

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
    M.bottom = clamp(get_num(M.KEY_BOTTOM, 0.78), M.BOTTOM_MIN, M.BOTTOM_MAX)
    -- 版式 v3 迁移：
    --   v1 默认 0.962（压右下角 HUD）→ v2 默认 0.86 → v3 默认 0.78
    --   v3 原因：右下角「载具信息卡」（佩罗/先驱者 + 驾驶权限/防盗/追踪器，顶边约 0.80 屏高，
    --   骑自行车戴头盔、上车时出现）会压住 0.86 的歌词。
    -- 存的值还是旧默认值（=没被用户调过）就迁到 0.78；用户自己调过的保持不动。
    if get_num(M.KEY_LAYOUT_VER, 1) < 3 then
        local stored_b = get_num(M.KEY_BOTTOM, nil)
        if stored_b == nil or math.abs(stored_b - 0.962) < 1e-6 or math.abs(stored_b - 0.86) < 1e-6 then
            M.bottom = 0.78
            pcall(vise.storage.set, M.KEY_BOTTOM, M.bottom)
        end
        pcall(vise.storage.set, M.KEY_LAYOUT_VER, 3)
    end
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
    -- ⚠ 刻意不设 M.dirty：调一档字号/位置不需要重建设置行（行标签没变），
    --   而重建 = 删掉 7 行再重加 7 行，每按一次就多一次「删不干净就留空行」的机会。
    --   开关复位由 build_rows 里回调自己负责（见下面 on_change 的注释）。
    pcall(vise.log, string.format("[netease-settings] %s %+d -> font=%.2f right=%.3f bottom=%.3f offset=%+.2f",
        what, dir, M.font, M.right, M.bottom, M.offset))
end

function M.set_show(v)
    M.show = v and true or false
    M.save()
    -- 这里也不重建：开关行自身就是「显示歌词」，点它之后原生 UI 会自己反映新状态，
    -- 重建反而会把用户刚点的开关又抹回去。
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
--   **每个分区最多 8 行**（超出会去借原生行，借来的行没有标签 → 空行）。
--   本模块用 7 行（Show lyrics + 字号± + 位置上下左右），不超上限，代码里另有硬保护。
--   ⚠ 标题和标签必须是英文 ASCII：VISE 按文字表 key 查表，中文查不到 → 整行变空壳。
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
        local ok, res, err = pcall(s.row_remove, id)
        if not ok or res == false then
            -- 不再静默吞错：删不掉就必须留痕，否则又变成看不到的孤儿行
            pcall(vise.log, string.format("[netease-settings] row_remove(%s) 失败: %s",
                tostring(id), tostring(ok and err or res)))
        end
    end
    M.rows = {}
end

-- ---------------------------------------------------------------------------
-- 历史 id 清理（热重载残留的唯一解）
-- 上一轮注册的 id 存在 storage 里；本轮启动时先按「行 → 分区」的顺序删干净，再重新注册。
-- 注意顺序：先删行，再删分区（game_ui_native 删分区时会顺带清掉表里记的行，
-- 反过来先删分区会让行 id 失去归属，删不掉）。
-- ---------------------------------------------------------------------------
local function load_prev_rows()
    local ok, v = pcall(vise.storage.get, M.KEY_ROWS)
    if not ok or type(v) ~= "string" or v == "" then
        return {}
    end
    local out = {}
    for part in string.gmatch(v, "[^,]+") do
        local n = tonumber(part)
        if n ~= nil then
            table.insert(out, n)
        end
    end
    return out
end

local function save_prev_ids()
    local parts = {}
    for _, id in ipairs(M.rows) do
        table.insert(parts, tostring(id))
    end
    pcall(vise.storage.set, M.KEY_ROWS, table.concat(parts, ","))
    pcall(vise.storage.set, M.KEY_SECTION, M.section_id)
end

local function purge_prev(s)
    local prev_rows = load_prev_rows()
    local removed = 0
    for _, id in ipairs(prev_rows) do
        local ok, res = pcall(s.row_remove, id)
        if ok and res ~= false then
            removed = removed + 1
        end
    end
    local ok_sec, prev_sec = pcall(vise.storage.get, M.KEY_SECTION)
    if ok_sec and type(prev_sec) == "number" then
        local ok, res = pcall(s.section_remove, prev_sec)
        if ok and res == false then
            pcall(vise.log, "[netease-settings] section_remove(" .. tostring(prev_sec) .. ") 失败（可能已被游戏清掉）")
        end
    end
    pcall(vise.storage.set, M.KEY_ROWS, "")
    pcall(vise.storage.set, M.KEY_SECTION, 0)
    if #prev_rows > 0 then
        pcall(vise.log, string.format("[netease-settings] 清理上一轮的残留：%d 行（成功 %d）",
            #prev_rows, removed))
    end
    return removed
end

local function add_row(s, section_id, label, value, on_change)
    if section_id == nil then
        return nil
    end
    -- 硬上限保护：VISE 只保证每分区 8 行是「我们自己的行」，第 9 行起会去借原生行，
    -- 借来的行没有标签，就是空行的来源。宁可不加，也绝不越界。
    if #M.rows >= M.MAX_ROWS then
        M.row_fail = (M.row_fail or 0) + 1
        pcall(vise.log, string.format(
            "[netease-settings] 已到每分区 %d 行上限，跳过: %s", M.MAX_ROWS, tostring(label)))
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
    if not M.SETTINGS_UI_ENABLED then
        return
    end
    local s = settings_api()
    if s == nil or M.section_id == nil then
        return
    end
    clear_rows(s)
    M.row_fail = 0
    -- ⚠ 标签一律用英文 ASCII。这不是风格问题，是硬机制：
    --   VISE 把 label 字符串转成 32 位 joaat 哈希，再去游戏文字表里查条目
    --   （vise_core.dll 的日志格式就是 `game ui pause row: added id=0x%08X label=0x%08X`）。
    --   而 vise.joaat 是 **ASCII 大小写不敏感** 的 RAGE 哈希：中文 UTF-8 多字节串算出来的
    --   哈希在游戏文字表里根本不存在 → 标签查不到 → 行渲染成空壳。
    --   实测症状（截图 15/19 那一段）：7 行全是「锁图标 + / + ‹ ›」、一个字都没有，
    --   分区标题「歌词」也不显示 —— 因为标题走的是同一条哈希查表路径。
    --   官方示例 game_ui_demo.luau 用的全是英文（"GameUI Demo"），就是同一个道理。
    --   中文含义写在这里的注释和 README 里，游戏内标签保持英文。
    -- 真正的开关行
    add_row(s, M.section_id, "Show lyrics", M.show, function(v)
        M.set_show(v)
    end)
    -- 「点一下走一档」的微调行
    local steps = {
        { "Lyrics font +", "font", 1 },
        { "Lyrics font -", "font", -1 },
        { "Lyrics up", "bottom", -1 },
        { "Lyrics down", "bottom", 1 },
        { "Lyrics left", "right", 1 },
        { "Lyrics right", "right", -1 },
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
    -- 把这一轮登记的行 id 写进 storage：下次热重载时新实例靠它把旧行清掉，不留空行
    save_prev_ids()
end

function M.register()
    if M.registered then
        return
    end
    local s = settings_api()
    if not M.SETTINGS_UI_ENABLED then
        -- 屏蔽：先把上一轮（热重载前）注册过的分区/行清掉，然后不再注册任何东西
        if s ~= nil then
            local ok_purge, purge_err = pcall(purge_prev, s)
            if not ok_purge then
                pcall(vise.log, "[netease-settings] 清理残留时出错: " .. tostring(purge_err))
            end
        end
        M.registered = true   -- 避免每帧重复尝试
        pcall(vise.log, "[netease-settings] settings UI disabled (屏蔽设置页异常行)；字号/位置用默认值")
        return
    end
    if s == nil then
        pcall(vise.log, "[netease-settings] native Settings bridge unavailable; 歌词大小/位置暂时无法在设置里调")
        return
    end
    -- 先清掉上一轮（热重载前那个实例）留下的分区和行，否则每重载一次就多一套孤儿行
    local ok_purge, purge_err = pcall(purge_prev, s)
    if not ok_purge then
        pcall(vise.log, "[netease-settings] 清理残留时出错: " .. tostring(purge_err))
    end
    local ok, id = pcall(s.section_add, "Lyrics")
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

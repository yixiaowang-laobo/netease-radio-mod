-- lib/netease_radio_bridge.luau
-- 歌词脚本（netease_lyrics.luau）与歌单脚本（netease_playlist.luau）之间的纯内存共享桥 + 纯函数工具。
--
-- 为什么必须走 bridge（2026-12-26 实测确认）：
--   VISE 的 vise.storage 按「调用它的脚本」落到 <runner>/scripts/.data/<脚本名>.json；
--   在 lib 模块里调 vise.storage.set 会落进「require 它的那个脚本」的文件里，不能跨脚本写对方文件！
--   因此本模块**绝不调用 vise.storage**，只保存内存共享字段（require 缓存跨脚本共享同一张 table）：
--     · play_request 落盘：只能由 netease_playlist.luau 自己写 netease_playlist.json（Cave A 只读这个文件）；
--       其它脚本要换歌调 bridge.push_play_request(fn) 入队，由歌单脚本 on_tick 按 >=0.9s 间隔逐条消费落盘。
--     · hint_mode 持久化：存在 netease_playlist.luau 自己的 storage（netease_playlist.json）；
--       歌单脚本启动时读出并写 bridge.hint_mode，改动菜单时也同步写 bridge.hint_mode；歌词脚本每帧只读 bridge.hint_mode。
--     · 最近播放列表：只放歌词脚本自己的 Lua 内存（最多 60 首，重启游戏即清空），
--       **绝不写进 netease_lyrics.json** —— Cave B 只读该文件前 1023 字节找 next_request，塞大数组会把 next_request 挤出前 1023B！
-- 本文件只用 Lua 5.1 语法子集，方便用标准 Lua 解释器直接做行为测试。

local M = {}

M.HINT_ALL = 1
M.HINT_WHEEL = 2
M.HINT_OFF = 3

M.HINT_OPTIONS = { "全部显示", "仅轮盘内显示", "全部关闭" }
M.HINT_OPTIONS_EN = { "Always show", "Radio wheel only", "Off" }

-- 当前三档开关值（默认 1 = 全部开；歌单脚本启动时从自己的 storage 读出来覆盖它）
M.hint_mode = 1

function M.normalize_hint_mode(v)
    local n = tonumber(v)
    if n == nil then
        return M.HINT_ALL
    end
    n = math.floor(n)
    if n ~= M.HINT_ALL and n ~= M.HINT_WHEEL and n ~= M.HINT_OFF then
        return M.HINT_ALL
    end
    return n
end

-- 三档语义：
--   1 全部开：换歌后 4 秒提示正常弹 + 轮盘打开时常显
--   2 仅轮盘内显示：不开轮盘时不弹 4 秒提示；按住左键开轮盘时仍在控制面板上方常显
--   3 全部关闭：任何时候都不画「正在播放 / 下一首」提示块（不影响歌词本体与切歌逻辑）
function M.hint_visible(mode, is_wheel_open)
    local m = M.normalize_hint_mode(mode)
    if m == M.HINT_OFF then
        return false
    end
    if m == M.HINT_WHEEL then
        return not not is_wheel_open
    end
    return true
end

-- 跨脚本点播队列：上限 4 条，超出丢最旧保最新（内存有界）
M.play_queue = {}
M.MAX_QUEUE = 4

function M.push_play_request(fn)
    if type(fn) ~= "string" or fn == "" then
        return false
    end
    while #M.play_queue >= M.MAX_QUEUE do
        table.remove(M.play_queue, 1)
    end
    table.insert(M.play_queue, fn)
    return true
end

function M.pop_play_request()
    return table.remove(M.play_queue, 1)
end

function M.clear_play_requests()
    while #M.play_queue > 0 do
        table.remove(M.play_queue, 1)
    end
end

-- 手动点歌让行冷却（秒）：玩家在歌单里手动 A 点歌后 5 秒内，歌词脚本不发起随机换歌，避免覆盖玩家点的歌
M.MANUAL_COOLDOWN = 5.0
M.last_manual_play_at = -100.0

-- 最近播放避让条数上限（只在内存）
M.RECENT_MAX = 60

local function cut_chars(str, maxc)
    local s = tostring(str or "")
    local chars, i, n = 0, 1, #s
    while i <= n do
        local b = string.byte(s, i)
        if b < 0x80 or b >= 0xC0 then
            if chars == maxc then
                local out = string.gsub(s:sub(1, i - 1), "%s+$", "")
                return out .. "..."
            end
            chars = chars + 1
        end
        i = i + 1
    end
    return s
end

M.cut24 = cut_chars

function M.song_key(s)
    if type(s) ~= "table" then
        return ""
    end
    local a = tostring(s.a or "")
    local t = tostring(s.t or "")
    if a ~= "" then
        return a .. " - " .. t
    end
    return t
end

function M.song_cut_key(s)
    if type(s) ~= "table" then
        return ""
    end
    local a = tostring(s.a or "")
    local t = tostring(s.t or "")
    if a ~= "" then
        return cut_chars(a, 24) .. " - " .. cut_chars(t, 24)
    end
    return cut_chars(t, 24)
end

-- 与 probe_song 一致：完整 key 或插件 24 字截断 key 任一匹配即认为当前曲
function M.match_current_index(songs, key)
    if type(songs) ~= "table" or type(key) ~= "string" or key == "" then
        return nil
    end
    for i = 1, #songs do
        local s = songs[i]
        if type(s) == "table" then
            if M.song_key(s) == key or M.song_cut_key(s) == key then
                return i
            end
        end
    end
    return nil
end

-- 把刚播过的文件名记进最近列表（最新在 list[1]；重复出现则提前到最前；超上限从尾部淘汰并清 set）
function M.remember_recent(list, set, fn, limit)
    if type(list) ~= "table" or type(set) ~= "table" or type(fn) ~= "string" or fn == "" then
        return
    end
    local cap = tonumber(limit) or M.RECENT_MAX
    if cap <= 0 then
        return
    end
    for i = #list, 1, -1 do
        if list[i] == fn then
            table.remove(list, i)
        end
    end
    table.insert(list, 1, fn)
    set[fn] = true
    while #list > cap do
        local old = table.remove(list)
        if old ~= nil then
            set[old] = nil
        end
    end
end

-- 随机挑一首（避开当前曲 + avoid_set 里标记的文件名）：
--   第 1 档候选：有文件名 f，不是当前曲（下标 != cur_idx 且 f != cur_fn），且不在 avoid_set 里；
--   第 2 档（池子太小 / 全被避开了）：只排除当前曲（f != cur_fn 且下标 != cur_idx），不再管 avoid_set；
--   第 3 档（池子只有 1 首）：任何有文件名的歌；
--   全空返回 nil, nil。
-- rng 可传 function(a, b) return ... end 便于确定性测试，默认 math.random。
function M.pick_random(songs, cur_key, cur_fn, avoid_set, rng)
    if type(songs) ~= "table" then
        return nil, nil
    end
    local n = #songs
    if n == 0 then
        return nil, nil
    end
    local rf = rng or math.random
    local cur_idx = M.match_current_index(songs, cur_key)
    local fn0 = (type(cur_fn) == "string" and cur_fn ~= "") and cur_fn or nil

    local function collect(relax_avoid, relax_cur)
        local out = {}
        for i = 1, n do
            local s = songs[i]
            if type(s) == "table" and type(s.f) == "string" and s.f ~= "" then
                local ok_cur = true
                if not relax_cur then
                    if cur_idx ~= nil and i == cur_idx then
                        ok_cur = false
                    elseif fn0 ~= nil and s.f == fn0 then
                        ok_cur = false
                    end
                end
                local ok_av = true
                if not relax_avoid and type(avoid_set) == "table" and avoid_set[s.f] then
                    ok_av = false
                end
                if ok_cur and ok_av then
                    out[#out + 1] = i
                end
            end
        end
        return out
    end

    local tiers = { collect(false, false), collect(true, false), collect(true, true) }
    for t = 1, #tiers do
        local c = tiers[t]
        if #c > 0 then
            local k = rf(1, #c)
            if type(k) ~= "number" or k < 1 or k > #c then
                k = 1
            end
            local idx = c[math.floor(k)]
            return idx, songs[idx]
        end
    end
    return nil, nil
end

return M

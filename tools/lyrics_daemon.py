# -*- coding: utf-8 -*-
"""网易云电台歌词同步守护进程（后台运行，无窗口）。

监听 <runner>\\plugins\\gta6-custom-radio\\radio.log：
  * "custom-radio: [Local Music] <艺人> - <歌名>"  → 换歌：取歌词、预渲染歌词长条 PNG、重写数据模块
  * "custom-radio: forward to m:ss"                 → 拖动进度（如有）：更新偏移并重写
歌词来自网易云公开搜索/歌词接口（带本地缓存 lyrics_cache.json，命中不发请求）。
每首歌的歌词用 PIL 渲染成一张透明长条 PNG（白字黑描边，右对齐；每页 rows_per_page 行）：
  <runner>\\scripts\\lyrics\\<id>_p<N>.png
并写数据模块（行时间表 + 每行宽度 + 分页信息）：
  <runner>\\scripts\\lib\\netease_lyrics_data.luau
VISE 的 Luau 脚本 scripts\\netease_lyrics.luau require 该模块；模块一变 VISE 就热重载脚本，
用 draw_image + 染色 + push_clip_rect 在右下角画出当前句（粉色扫过的卡拉OK进度）+ 下一句。
游戏里在「网易云电台」按手柄 Y 开关歌词。

用法：
  python tools\\lyrics_daemon.py                      # 常驻（自动探测所有 runner；单实例）
  python tools\\lyrics_daemon.py --runner "D:\\xxx"   # 只处理指定 runner（可多次）
  python tools\\lyrics_daemon.py --once               # 处理当前状态一次后退出（调试）
  python tools\\lyrics_daemon.py --status             # 打印当前识别到的歌曲并退出
  python tools\\lyrics_daemon.py --prewarm            # 预取歌池全部歌词 + 预渲染长条 PNG 后退出（先别开常驻）
"""
import argparse
import hashlib
import json
import os
import re
import socket
import sys
import time

import requests

try:
    from PIL import Image, ImageDraw, ImageFont
except Exception:  # pragma: no cover - Pillow 缺了也不影响 --status；换歌时自动跳过图片
    Image = ImageDraw = ImageFont = None

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

BASE = "https://music.163.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
CACHE_PATH = os.path.join(HERE, "lyrics_cache.json")
LOG_PATH = os.path.join(HERE, "lyrics_daemon.log")
LOCK_PORT = 47610          # 127.0.0.1 单实例锁
AUDIO_EXTS = (".mp3", ".flac", ".m4a", ".ogg", ".wav", ".wma", ".aac", ".opus")

# ---- 歌词长条 PNG 的版式（改这里要同步改 scripts/netease_lyrics.luau 的显示比例）----
STRIP_W = 1560             # 长条宽度（像素）
LINE_H = 68                # 每行高度（像素）
ROWS_PER_PAGE = 52         # 每张长条最多几行（52*68=3536 高，纹理 1560x3536 < 4096 且 < 16M 像素）
TEXT_RIGHT = 1548          # 文字右边缘 x（右对齐）
FONT_SIZE = 46             # 歌词字号（像素，粗体）
STROKE_W = 3               # 黑色描边宽度
FONT_CANDIDATES = ("msyhbd.ttc", "msyh.ttc", "simhei.ttf")
MSG_NOLYRIC = "这首歌暂无歌词"
_PIL_FONT = None


def strip_id(artist, title):
    return hashlib.sha1((_norm(artist) + "|" + _norm(title)).encode("utf-8")).hexdigest()[:10]


def log(msg):
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


LOG_RE = re.compile(r"^\[(\d\d):(\d\d):(\d\d)\]\s?(.*)$")
SOLO_RE = re.compile(r"custom-radio: \[Local Music\]\s+(.+)$")
SEEK_RE = re.compile(r"custom-radio: forward to (\d+):(\d\d)")
LRC_TAG_ONE = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\]")
LRC_META = re.compile(r"^\[(ti|ar|al|by|offset|kana|re|ve|length):(.*)\]$")
# 歌词开头的制作信息行（作词：xxx / 作曲：xxx 等）不往 HUD 上放
CREDIT_RE = re.compile(
    r"^\s*(作词|作曲|作编曲|编曲|制作人|制作|监制|出品人?|混音|母带|录音|吉他|贝斯|木吉他|电吉他|鼓|键盘|钢琴|"
    r"和声|和声编写|弦乐|发行人?|发行|统筹|企划|营销|封面|设计|策划|OP|SP|词|曲|"
    r"Written by|Composer|Lyricist|Producer|Arranger|Mixing|Mastering)\s*[:：]",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------- 工具
def _norm(s):
    s = (s or "").lower()
    return re.sub(r"[\s\-_/、,，.。!！?？'\"()（）\[\]【】&＆·]+", "", s)


def _lua_str(s):
    s = str(s)
    s = s.replace("\\", "\\\\").replace('"', '\\"')
    s = s.replace("\r", "").replace("\n", "\\n")
    return '"' + s + '"'


def _sec_of_day(lt=None):
    lt = lt or time.localtime()
    return lt.tm_hour * 3600 + lt.tm_min * 60 + lt.tm_sec


def _elapsed_since(ts_sec):
    """日志时间戳(HH:MM:SS) 距现在过了多少秒；异常(跨天/太旧)按 0 处理。"""
    d = (_sec_of_day() - int(ts_sec)) % 86400
    if d > 1200:  # 20 分钟以上视为上一局游戏的旧日志
        return 0.0
    return float(d)


def parse_lrc(text):
    """LRC -> [[t_seconds, text], ...]（按时间排序；保留空行作为间奏/静音标记）。"""
    rows = []
    offset = 0.0
    for raw in (text or "").splitlines():
        raw = raw.strip().lstrip("\ufeff")
        if not raw:
            continue
        m = LRC_META.match(raw)
        if m:
            if m.group(1) == "offset":
                try:
                    offset = int(float(m.group(2).strip())) / 1000.0
                except Exception:
                    pass
            continue
        pos = 0
        tags = []
        while True:
            mm = LRC_TAG_ONE.match(raw[pos:])
            if not mm:
                break
            tags.append(mm)
            pos += mm.end()
        body = raw[pos:].strip()
        if not tags:
            continue
        if body and CREDIT_RE.match(body):
            continue
        for mm in tags:
            t = int(mm.group(1)) * 60.0 + float(mm.group(2)) + offset
            rows.append([round(max(0.0, t), 2), body])
    rows.sort(key=lambda x: x[0])
    return rows


# ---------------------------------------------------------------------- 歌词
class LyricsCache:
    def __init__(self, path=CACHE_PATH):
        self.path = path
        self.data = {}
        try:
            with open(path, "r", encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict):
                self.data = d
        except Exception:
            pass

    def save(self):
        try:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False)
            os.replace(tmp, self.path)
        except Exception:
            pass


def cache_key(artist, title):
    return _norm(artist) + "|" + _norm(title)


def _search_songs(session, title, artist):
    q = (title + " " + artist).strip()
    for path, params in (
        ("/api/search/get", {"s": q, "type": 1, "offset": 0, "limit": 8, "total": "true"}),
        ("/api/cloudsearch/pc", {"s": q, "type": 1, "offset": 0, "limit": 8, "total": "true"}),
    ):
        try:
            r = session.get(BASE + path, params=params, timeout=10)
            d = r.json()
        except Exception:
            continue
        songs = (d.get("result") or {}).get("songs") or []
        if songs:
            return songs
    return []


def _fetch_lrc(session, sid):
    """返回歌词文本；请求失败返回 None。"""
    try:
        r = session.get(BASE + "/api/song/lyric",
                        params={"id": sid, "lv": 1, "kv": 1, "tv": -1,
                                "timestamp": int(time.time() * 1000)}, timeout=10)
        d = r.json()
        return ((d.get("lrc") or {}).get("lyric") or "")
    except Exception:
        return None


def _rank_candidates(songs, title, artist):
    nt, na = _norm(title), _norm(artist)
    both, title_only, rest = [], [], []
    for s in songs:
        sn = _norm(s.get("name") or "")
        sa = _norm("".join((a.get("name") or "") for a in (s.get("artists") or [])))
        if sn == nt and na and (na in sa or sa in na):
            both.append(s)
        elif sn == nt:
            title_only.append(s)
        else:
            rest.append(s)
    # 同名但歌手对不上的也排后面，先不放进来
    return both + title_only + rest


def fetch_lyrics(session, title, artist):
    """返回 (rows, ok)。ok=False 表示搜索/请求失败（不写缓存，下次重试）。"""
    songs = _search_songs(session, title, artist)
    if not songs:
        return [], False
    tried_ok = False
    for s in _rank_candidates(songs, title, artist)[:5]:
        sid = s.get("id")
        if sid is None:
            continue
        lrc = _fetch_lrc(session, str(sid))
        if lrc is None:
            continue
        tried_ok = True
        rows = parse_lrc(lrc)
        if rows:
            return rows, True
    return [], tried_ok


def get_lyrics(session, cache, title, artist):
    key = cache_key(artist, title)
    if key in cache.data:
        rows = cache.data[key]
        return rows if isinstance(rows, list) else []
    rows, ok = fetch_lyrics(session, title, artist)
    if ok:
        cache.data[key] = rows
        cache.save()
    return rows


# ---------------------------------------------------------------------- 长条 PNG
def _pil_font():
    global _PIL_FONT
    if _PIL_FONT is not None:
        return _PIL_FONT
    if ImageFont is None:
        return None
    windir = os.environ.get("WINDIR", "C:/Windows")
    for name in FONT_CANDIDATES:
        fp = os.path.join(windir, "Fonts", name)
        if os.path.exists(fp):
            try:
                _PIL_FONT = ImageFont.truetype(fp, FONT_SIZE)
                return _PIL_FONT
            except Exception:
                pass
    try:
        _PIL_FONT = ImageFont.load_default()
    except Exception:
        _PIL_FONT = None
    return _PIL_FONT


def build_strip(script_dir, artist, title, rows):
    """把一首歌的歌词渲染成 1..N 张长条 PNG（<script_dir>/lyrics/），返回给数据模块用的版式信息。

    rows: [[t, text], ...]（已按时间排序，可能含空串行=间奏）。rows 为空 → 渲染「这首歌暂无歌词」占位行。
    """
    font = _pil_font()
    nol = not rows
    texts = [MSG_NOLYRIC] if nol else [str(s or "") for _, s in rows]
    # 文件名带内容指纹：歌词内容不变就复用同一张图（VISE 的图片缓存按路径命中），变了就换新文件
    sig = hashlib.sha1(json.dumps(texts, ensure_ascii=False).encode("utf-8")).hexdigest()[:8]
    sid = "%s_%s" % (strip_id(artist, title), sig)
    out_dir = os.path.join(script_dir, "lyrics")
    os.makedirs(out_dir, exist_ok=True)
    page_count = max(1, (len(texts) + ROWS_PER_PAGE - 1) // ROWS_PER_PAGE)
    pages = []
    widths = []
    measure = ImageDraw.Draw(Image.new("RGBA", (8, 8), (0, 0, 0, 0))) if Image is not None else None
    for p in range(page_count):
        img = Image.new("RGBA", (STRIP_W, ROWS_PER_PAGE * LINE_H), (0, 0, 0, 0)) if Image is not None else None
        dr = ImageDraw.Draw(img) if img is not None else None
        for k in range(ROWS_PER_PAGE):
            i = p * ROWS_PER_PAGE + k
            if i >= len(texts):
                break
            text = texts[i]
            if not text:
                continue
            w = measure.textlength(text, font=font) if (measure is not None and font is not None) else 0.0
            widths.append((i, float(w)))
            if dr is not None and font is not None:
                dr.text((TEXT_RIGHT, k * LINE_H + LINE_H // 2), text, font=font, anchor="rm",
                        fill=(255, 255, 255, 255), stroke_width=STROKE_W, stroke_fill=(0, 0, 0, 195))
        rel = "lyrics/%s_p%d.png" % (sid, p)
        pages.append(rel)
        fp = os.path.join(script_dir, "lyrics", "%s_p%d.png" % (sid, p))
        if img is not None:
            tmp = fp + ".tmp"
            img.save(tmp, "PNG", compress_level=6)
            os.replace(tmp, fp)
        else:
            open(fp, "wb").close()
    wmap = dict(widths)
    if nol:
        info_lines = [{"t": 0.0, "r": 0, "w": round(wmap.get(0, 0.0), 1)}]
    else:
        info_lines = []
        for i, (t, _s) in enumerate(rows):
            info_lines.append({"t": float(t), "r": i, "w": round(wmap.get(i, 0.0), 1)})
    return {
        "nol": nol,
        "pages": pages,
        "strip_w": STRIP_W,
        "strip_h": ROWS_PER_PAGE * LINE_H,
        "line_h": LINE_H,
        "rows_per_page": ROWS_PER_PAGE,
        "text_right": TEXT_RIGHT,
        "lines": info_lines,
    }


# ---------------------------------------------------------------------- 数据模块
def write_data_module(path, gen, song, artist, offset, info):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    buf = [
        "-- generated by tools/lyrics_daemon.py; do not edit by hand",
        "return {",
        "  gen = %d," % gen,
        "  song = %s," % _lua_str(song),
        "  artist = %s," % _lua_str(artist),
        "  offset = %.2f," % offset,
        "  written = %.3f," % time.time(),
        "  nol = %s," % ("true" if info.get("nol") else "false"),
        "  strip_w = %d," % info["strip_w"],
        "  strip_h = %d," % info["strip_h"],
        "  line_h = %d," % info["line_h"],
        "  rows_per_page = %d," % info["rows_per_page"],
        "  text_right = %d," % info["text_right"],
        "  pages = {",
    ]
    for p in info["pages"]:
        buf.append("    %s," % _lua_str(p))
    buf.append("  },")
    buf.append("  lines = {")
    for ln in info["lines"]:
        buf.append("    { t = %.2f, r = %d, w = %.1f }," % (ln["t"], ln["r"], ln["w"]))
    buf.append("  },")
    buf.append("}")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(buf) + "\n")
    os.replace(tmp, path)


# ---------------------------------------------------------------------- 单个 runner
class Runner:
    def __init__(self, root):
        self.root = root
        self.log_path = os.path.join(root, "plugins", "gta6-custom-radio", "radio.log")
        self.script_dir = os.path.join(root, "scripts")
        self.data_path = os.path.join(self.script_dir, "lib", "netease_lyrics_data.luau")
        self.music_dir = os.path.join(root, "plugins", "gta6-custom-radio", "music")
        self.pos = 0
        self.initialized = False
        self.gen = 0
        self.song = ""
        self.artist = ""
        self.rows = []
        self.info = None
        self.base = 0.0       # 拖动进度时设定的时间点
        self.event_ts = 0     # 最近一次换歌/拖动对应的日志时间戳（当日秒数）
        self.dirty = False

    # ---- 事件解析
    def _on_solo(self, body, ts, session, cache, live):
        text = SOLO_RE.search(body).group(1).strip()
        if " - " in text:
            artist, title = text.rsplit(" - ", 1)
        else:
            artist, title = "", text
        artist = artist.strip()
        title = title.strip()
        self.artist, self.song = artist, title
        try:
            self.rows = get_lyrics(session, cache, title, artist)
        except Exception:
            self.rows = []
        try:
            self.info = build_strip(self.script_dir, artist, title, self.rows)
        except Exception as e:
            log("渲染长条失败: %r" % (e,))
            self.info = None
        log("换歌: %s - %s | 歌词 %d 行" % (artist, title, len(self.rows)))
        if self.info is None:
            return
        self.base = 0.0
        self.event_ts = ts
        self.dirty = True
        if live:
            self.flush()

    def _on_seek(self, body, ts, live):
        m = SEEK_RE.search(body)
        if not m:
            return
        secs = int(m.group(1)) * 60 + int(m.group(2))
        self.base = float(secs)
        self.event_ts = ts
        self.dirty = True
        log("拖动进度: %d 秒" % secs)
        if live:
            self.flush()

    def handle_line(self, raw, session, cache, live=True):
        m = LOG_RE.match(raw)
        if not m:
            return
        ts = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
        body = m.group(4)
        if "custom-radio: [Local Music]" in body:
            self._on_solo(body, ts, session, cache, live)
        elif "custom-radio: forward to " in body:
            self._on_seek(body, ts, live)

    def flush(self):
        if not self.dirty or self.info is None:
            return
        offset = self.base + _elapsed_since(self.event_ts)
        self.gen += 1
        try:
            write_data_module(self.data_path, self.gen, self.song, self.artist,
                              offset, self.info)
            self.dirty = False
        except Exception as e:
            log("写数据模块失败: %r" % (e,))

    # ---- 启动时追上当前状态
    def replay(self, session, cache, max_bytes=512 * 1024):
        try:
            size = os.path.getsize(self.log_path)
        except OSError:
            return
        start = max(0, size - max_bytes)
        with open(self.log_path, "rb") as f:
            f.seek(start)
            chunk = f.read()
        lines = chunk.decode("utf-8", "replace").splitlines()
        if start > 0 and lines:
            lines = lines[1:]  # 丢弃可能被截断的第一行
        for raw in lines:
            self.handle_line(raw, session, cache, live=False)
        if self.dirty:
            self.flush()
        try:
            self.pos = os.path.getsize(self.log_path)
        except OSError:
            self.pos = 0

    # ---- 轮询新增内容
    def poll(self, session, cache):
        try:
            st = os.stat(self.log_path)
        except OSError:
            return
        if not self.initialized:
            self.initialized = True
            self.replay(session, cache)
            return
        if st.st_size < self.pos:
            self.pos = 0  # 日志轮转
        if st.st_size <= self.pos:
            return
        try:
            with open(self.log_path, "rb") as f:
                f.seek(self.pos)
                data = f.read()
            self.pos = self.pos + len(data)
        except OSError:
            return
        for raw in data.decode("utf-8", "replace").splitlines():
            self.handle_line(raw, session, cache, live=True)


# ---------------------------------------------------------------------- 入口
def discover_runners():
    try:
        from nr import discover
        return discover.find_runners(scan=False)
    except Exception:
        return []


def make_session():
    s = requests.Session()
    s.headers.update({"User-Agent": UA, "Referer": BASE + "/"})
    return s


def prewarm(runners, session, cache):
    keys = set()
    for r in runners:
        if not os.path.isdir(r.music_dir):
            continue
        for fn in os.listdir(r.music_dir):
            stem, ext = os.path.splitext(fn)
            if ext.lower() not in AUDIO_EXTS:
                continue
            if " - " in stem:
                title, artist = stem.rsplit(" - ", 1)
            else:
                title, artist = stem, ""
            keys.add((title.strip(), artist.strip()))
    total = len(keys)
    found = 0
    strips = 0
    for i, (title, artist) in enumerate(sorted(keys), 1):
        key = cache_key(artist, title)
        if key in cache.data:
            rows = cache.data[key]
        else:
            rows = get_lyrics(session, cache, title, artist)
        if rows:
            found += 1
        if rows or cache_key(artist, title) in cache.data:
            for r in runners:
                try:
                    build_strip(r.script_dir, artist, title, rows or [])
                    strips += 1
                except Exception as e:
                    print("  渲染失败 %s - %s: %r" % (artist, title, e))
        print("[%3d/%d] %s - %s : %d 行" % (i, total, artist, title, len(rows or [])))
    print("预取完成：%d/%d 首有歌词；已渲染长条 PNG %d 张/次" % (found, total, strips))
    return 0


def main():
    ap = argparse.ArgumentParser(description="网易云电台歌词守护进程")
    ap.add_argument("--runner", action="append", default=[], help="runner 目录（可多次）")
    ap.add_argument("--interval", type=float, default=0.5, help="轮询间隔秒数（默认 0.5）")
    ap.add_argument("--once", action="store_true", help="处理当前状态一次后退出")
    ap.add_argument("--status", action="store_true", help="只打印识别到的歌曲")
    ap.add_argument("--prewarm", action="store_true", help="预取歌池全部歌曲歌词后退出")
    args = ap.parse_args()

    roots = [os.path.abspath(x.strip('"')) for x in args.runner if x.strip()]
    if not roots:
        roots = discover_runners()
    if not roots:
        print("没找到 VODKA runner 目录（可以用 --runner 指定）")
        return 1
    runners = [Runner(r) for r in roots]
    print("歌词守护: 监听 %d 个 runner" % len(runners))
    session = make_session()
    cache = LyricsCache()

    if args.status:
        for r in runners:
            r.replay(session, cache)
            print("%s | %s - %s | 歌词行数 %d" % (r.root, r.artist, r.song, len(r.rows)))
        return 0

    if args.prewarm:
        return prewarm(runners, session, cache)

    lock = None
    if not args.once:
        lock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            lock.bind(("127.0.0.1", LOCK_PORT))
            lock.listen(1)
        except OSError:
            print("歌词守护已在运行（单实例锁被占用），本次退出。")
            return 0

    log("---- 启动，监听 %d 个 runner ----" % len(runners))
    for r in runners:
        print("  -", r.log_path)
        log("   " + r.log_path)

    while True:
        for r in runners:
            try:
                r.poll(session, cache)
            except Exception as e:
                log("poll error: %r" % (e,))
        if args.once:
            return 0
        time.sleep(args.interval)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(0)

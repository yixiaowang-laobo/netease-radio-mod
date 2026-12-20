# -*- coding: utf-8 -*-
"""网易云电台歌词预生成（一次性运行，不需要常驻后台）。

做什么：
  1. 扫描 runner 的音乐目录（plugins\\gta6-custom-radio\\music），读每首歌的音频标签（title / artist，
     和游戏里轮盘显示的一致；读不到标签就按文件名「歌名 - 歌手」）
  2. 歌词：本地缓存 tools\\lyrics_cache.json 命中直接用，没有就查网易云搜索 / 歌词接口
  3. 用 PIL 把每首歌的歌词渲染成透明长条 PNG（白字黑描边、右对齐，每页 52 行）：
       <runner>\\scripts\\lyrics\\<id>_<内容指纹>_p<N>.png
     文件名带内容指纹：歌词没变就直接复用已有图片，不重画
  4. 把全部歌曲的「歌词行时间轴 + 每行宽度 + 分页 + 歌名索引」写成一个 Luau 模块：
       <runner>\\scripts\\lib\\netease_lyrics_index.luau + netease_lyrics_sNN.luau（分片，每片 120 首）
     游戏脚本 scripts\\netease_lyrics.luau 直接 require 这个模块：用 native 读当前歌曲名查表、
     自己按帧计时画卡拉OK进度。不依赖任何后台进程。
  5. 清掉 lyrics 目录里不再被引用的旧 PNG。

什么时候跑：
  * 同步歌单 / 启动游戏+同步时（sync_radio.py 下载完新歌后自动调用）
  * 面板「歌词」页（手动重新生成）
  * 命令行：python tools\\lyrics_pregen.py [--runner D:\\xxx] [--quiet]
"""
import argparse
import hashlib
import json
import os
import re
import sys
import time

import requests

try:
    from PIL import Image, ImageDraw, ImageFont
except Exception:  # pragma: no cover - Pillow 缺了就不渲染图片（游戏里画不出字）
    Image = ImageDraw = ImageFont = None

try:
    from mutagen import File as MutagenFile
except Exception:  # pragma: no cover
    MutagenFile = None

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

BASE = "https://music.163.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
CACHE_PATH = os.path.join(HERE, "lyrics_cache.json")
AUDIO_EXTS = (".mp3", ".flac", ".m4a", ".ogg", ".wav", ".wma", ".aac", ".opus")

# ---------------------------------------------------------------------------
# 并发安全（2026-12-20）：
#   之前两个歌词预生成同时跑（自动同步起的 + 面板手动点的）会抢同一个 `*.png.tmp`，
#   报 PermissionError [WinError 32] 然后整个进程崩掉，歌词库停在旧的 46 首。
#   修法：① 进程锁：同一时刻只允许一个 lyrics_pregen 干活，后来的直接退出（前一个会写完库）；
#         ② 所有临时文件带 PID（`.tmp.<pid>`），绝不共用；
#         ③ 落盘 os.replace 遇到文件被占用（杀软/游戏刚在读）重试十几秒。
# ---------------------------------------------------------------------------
_LOCK_FILE = None


def _acquire_lock():
    global _LOCK_FILE
    import tempfile
    path = os.path.join(tempfile.gettempdir(), "netease_radio_lyrics_pregen.lock")
    try:
        f = open(path, "a+")
        try:
            import msvcrt
            f.seek(0)
            f.write(" ")
            f.flush()
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        except ImportError:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            f.seek(0)
            f.truncate()
            f.write(str(os.getpid()))
            f.flush()
        except Exception:
            pass
        _LOCK_FILE = f
        return True
    except Exception:
        try:
            f.close()
        except Exception:
            pass
        return False


def _tmp_for(path):
    return "%s.%d.tmp" % (path, os.getpid())


def _replace_retry(src, dst, attempts=60, delay=0.2):
    last = None
    for i in range(attempts):
        try:
            os.replace(src, dst)
            return True
        except PermissionError as e:
            last = e
            if i + 1 < attempts:
                time.sleep(delay)
        except OSError as e:
            last = e
            if getattr(e, "winerror", None) in (5, 32, 33) and i + 1 < attempts:
                time.sleep(delay)
                continue
            raise
    raise last
DEFAULT_SONG_MAX_CHARS = 24   # 和 mod/plugins/gta6-custom-radio/radio.ini 的 song_max_chars 一致

# ---- 歌词长条 PNG 的版式（改这里要同步改 scripts/netease_lyrics.luau 的显示比例）----
STRIP_W = 1560             # 长条宽度（像素）
LINE_H = 68                # 每行高度（像素）
ROWS_PER_PAGE = 52         # 每张长条最多几行（52*68=3536 高，纹理 1560x3536 < 4096 且 < 16M 像素）
TEXT_RIGHT = 1548          # 文字右边缘 x（右对齐）
FONT_SIZE = 46             # 歌词字号（像素，粗体）
STROKE_W = 3               # 黑色描边宽度
FONT_CANDIDATES = ("msyhbd.ttc", "msyh.ttc", "simhei.ttf")
MSG_NOLYRIC = "这首歌暂无歌词"
LIB_MAX_BYTES = 256 * 1024  # VISE Luau 默认单模块源码上限（vise.ini [luau] max_source_bytes）


def max_source_bytes(root):
    """读 runner 的 vise.ini [luau] max_source_bytes；没配就用 VISE 默认 256KB。
    歌曲池扩到 500 首时歌词库约 800KB，mod/vise.ini 里已调到 2MB（2097152）。"""
    try:
        with open(os.path.join(root, "vise.ini"), "r", encoding="utf-8", errors="replace") as f:
            sec = ""
            for line in f:
                t = line.strip()
                if t.startswith("[") and t.endswith("]"):
                    sec = t[1:-1].strip().lower()
                elif sec == "luau" and "=" in t:
                    k, v = t.split("=", 1)
                    if k.strip().lower() == "max_source_bytes":
                        return max(64 * 1024, int(v.strip()))
    except Exception:
        pass
    return LIB_MAX_BYTES
_PIL_FONT = None

LRC_TAG_ONE = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\]")
LRC_META = re.compile(r"^\[(ti|ar|al|by|offset|kana|re|ve|length):(.*)\]$")
# 制作名单行（作词/作曲/编曲/制作人/混音/母带/录音/乐器/封面/策划/出品…）一律不往 HUD 上放。
# 网易云 LRC 里常见几种写法，都要覆盖：
#   1) 「职务：人名」—— 作词：xxx、混音工程师 Mixing Engineer：xxx、母带后期处理录音室 Mastering Studio：xxx
#      （冒号前的「头部」含中/英文职务关键词就算制作名单，不管中间夹没夹英文）
#   2) 「职务 + 人名」无冒号 —— 和声 Background Vocals by DT、Strings Arranged by Bill Meyers、
#      Produced by xxx、制作人 陶喆
#   3) 版权行 —— ℗ / © / ISRC / UPC / 「…出品」结尾
CREDIT_ZH_HEAD = re.compile(
    r"^\s*(?:作词|作曲|作编曲|编曲|制作人?|监制|出品人?|发行人?|发行|混音|母带|录音|吉他|贝斯|低音吉他|木吉他|电吉他|"
    r"鼓|键盘|钢琴|钢片琴|弦乐|管弦乐|指挥|和声|和音|伴唱|配唱|词|曲)(?![\u4e00-\u9fff])"
)
CREDIT_ZH_KW = re.compile(
    r"(作词|作曲|作编曲|编曲|制作人|制作助理|制作协力|制作统筹|制作团队|制作和|制作组|制作|监制|出品|发行|"
    r"混音|母带|录音|工作室|鼓手|吉他手|贝斯手|键盘手|演奏|配唱|人声|后期|"
    r"低音吉他|木吉他|电吉他|钢片琴|键盘|钢琴|弦乐编写|弦乐|管弦乐|指挥|和声|和音|伴唱|"
    r"统筹|企划|营销|宣传|封面|设计|策划|艺术指导|视觉|平面|摄影|导演|剪辑|造型|发型|服装|经纪|法务|财务|"
    r"行政|宣发|运营|推广|商务|版权|唱片|厂牌)"
)
CREDIT_EN_KW = re.compile(
    r"\b(produc\w*|compos\w*|lyric\w*|writ\w*|arrang\w*|mixing|mixer|mixed|mastering|mastered|master|"
    r"recording|recorded|recordist|engineer\w*|studio\w*|vocals?|backing|background|guitars?|bass|drums?|"
    r"keys|keyboard\w*|piano|strings?|glockenspiel|conductor|orchestr\w*|production|assistant|coordinator|"
    r"executive|label|publish\w*|copyright|artwork|design\w*|photograph\w*|director|management|marketing|"
    r"promotion|distribution|licen[cs]\w*|isrc|upc|a&r)\b",
    re.IGNORECASE,
)
CREDIT_BY_RE = re.compile(
    r"^\s*(?:"
    r"(?:produced|written|arranged|composed|mixed|mastered|recorded|performed|published|distributed|licensed|"
    r"executive\s+produced)\s+by\b"
    r"|[A-Za-z][A-Za-z &/]{0,30}\b(?:arranged|produced|written|composed|mixed|mastered|recorded)\s+by\b"
    r"|(?:background\s+vocals?|backing\s+vocals?|vocals?|guitars?|bass|drums?|piano|strings|keys)\s+by\b"
    r"|(?:recorded|mixed|mastered|produced)\s+at\b"
    r"|(?:和声|伴唱|配唱|制作|编曲|作词|作曲|混音|母带|录音|演奏|吉他|贝斯|鼓|键盘|钢琴|弦乐)[^:：]{0,40}?\bby\b"
    r"|(?:制作人|编曲|作曲|作词|混音|母带|录音|监制|出品|和声|吉他|贝斯|键盘|钢琴|弦乐|管弦乐|指挥)\s+[^\s:：].{0,30}$"
    r")",
    re.IGNORECASE,
)


def is_credit_line(body):
    """这一行是不是制作名单 / 版权信息（作词作曲、混音母带、录音室、封面策划、出品…）。"""
    s = (body or "").strip()
    if not s:
        return False
    if s[0] in "\u2117\u00a9":          # ℗ ©
        return True
    if re.match(r"^(ISRC|UPC)\b", s, re.IGNORECASE):
        return True
    if re.match(r"^.{0,30}出品$", s):     # 「-某某制作组-出品」「网易云音乐特别企划“…”出品」
        return True
    m = re.match(r"^([^:：]{1,80})[:：]", s)
    if m:
        head = m.group(1)
        if CREDIT_ZH_HEAD.match(head) or CREDIT_ZH_KW.search(head) or CREDIT_EN_KW.search(head):
            return True
    if CREDIT_BY_RE.match(s):
        return True
    return False


# ---------------------------------------------------------------------- 工具
def _norm(s):
    s = (s or "").lower()
    return re.sub(r"[\s\-_/、,，.。!！?？'\"()（）\[\]【】&＆·]+", "", s)


def _lua_str(s):
    s = str(s)
    s = s.replace("\\", "\\\\").replace('"', '\\"')
    s = s.replace("\r", "").replace("\n", "\\n")
    return '"' + s + '"'


def strip_id(artist, title):
    return hashlib.sha1((_norm(artist) + "|" + _norm(title)).encode("utf-8")).hexdigest()[:10]


def cut_text(s, n):
    """镜像 Custom Radio 的 cut_text：超过 n 个字符就截断、去尾部空格、加 "..."。"""
    s = str(s or "")
    if n and n > 0 and len(s) > n:
        s = s[:n].rstrip(" ") + "..."
    return s


# 歌词里混进来的 BOM / 零宽字符（网易云个别歌词行首带 \ufeff，PIL 会画成豆腐块）
_ZW_CHARS = dict.fromkeys(map(ord, "\ufeff\u200b\u200c\u200d\u2060\u00ad"), None)


def clean_lyric_text(s):
    """去掉 BOM / 零宽字符并去掉首尾空白。"""
    return (s or "").translate(_ZW_CHARS).strip()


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
        body = clean_lyric_text(raw[pos:])
        if not tags:
            continue
        if body and is_credit_line(body):
            continue
        for mm in tags:
            t = int(mm.group(1)) * 60.0 + float(mm.group(2)) + offset
            rows.append([round(max(0.0, t), 2), body])
    rows.sort(key=lambda x: x[0])
    return rows


# ---------------------------------------------------------------------- 歌词接口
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
        self.normalize()

    def normalize(self):
        """把缓存里的歌词文本统一清洗（去掉旧缓存里混入的 BOM/零宽字符），有变化就写回。"""
        changed = False
        for k, rows in list(self.data.items()):
            if not isinstance(rows, list):
                continue
            out = []
            for r in rows:
                try:
                    t, txt = float(r[0]), clean_lyric_text(str(r[1]))
                except Exception:
                    changed = True
                    continue
                if txt and is_credit_line(txt):
                    # 旧缓存里混进来的制作名单行：统一过滤掉（新抓的歌词在 parse_lrc 里就滤了）
                    changed = True
                    continue
                if txt != r[1] or len(r) != 2:
                    changed = True
                out.append([r[0], txt])
            if out != rows:
                changed = True
            self.data[k] = out
        if changed:
            self.save()
        return changed

    def save(self):
        try:
            tmp = _tmp_for(self.path)
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False)
            _replace_retry(tmp, self.path, attempts=10, delay=0.1)
        except Exception:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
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


def _artists_text(artists):
    """把 search() 返回的 artists 统一成字符串：网易云原始是 [{"name":...}]，统一接口是 "A / B"。"""
    if isinstance(artists, str):
        return artists
    if isinstance(artists, (list, tuple)):
        parts = []
        for a in artists:
            if isinstance(a, dict):
                parts.append(a.get("name") or "")
            elif a:
                parts.append(str(a))
        return "".join(parts)
    return ""


def _rank_candidates(songs, title, artist):
    nt, na = _norm(title), _norm(artist)
    both, title_only, rest = [], [], []
    for s in songs:
        sn = _norm(s.get("name") or "")
        sa = _norm(_artists_text(s.get("artists")))
        if sn == nt and na and (na in sa or sa in na):
            both.append(s)
        elif sn == nt:
            title_only.append(s)
        else:
            rest.append(s)
    # 同名但歌手对不上的也排后面，先不放进来
    return both + title_only + rest


def _fallback_sources():
    """按顺序给「网易云搜不到/抓不到」的歌兜底：QQ 音乐 → 酷狗音乐（都是公开搜索/歌词接口，不用登录）。

    只在首次真正需要时创建（单例缓存）—— 大多数歌网易云就能抓到，不必白白建两个 Session。
    返回 list[(name, source)]；import 失败（缺依赖/文件）时返回空列表，不影响网易云主路径。
    """
    global _FALLBACK_SOURCES
    if _FALLBACK_SOURCES is not None:
        return _FALLBACK_SOURCES
    out = []
    try:
        from nr.sources import get_source
        for p, label in (("qq", "QQ 音乐"), ("kugou", "酷狗音乐")):
            try:
                out.append((label, get_source(p, "")))
            except Exception:
                continue
    except Exception:
        out = []
    _FALLBACK_SOURCES = out
    return out


_FALLBACK_SOURCES = None


def _fetch_lyrics_from_source(src, title, artist):
    """用某个音源（匿名）搜歌 + 取 LRC，返回 (rows, tried_ok)。

    tried_ok=True 表示「接口确实通、只是这首没歌词」（可以写空缓存，下次不再重抓）；
    False 表示搜索/请求失败（不写缓存，下次重试）。
    """
    q = (title + " " + artist).strip()
    try:
        songs = src.search(q, page=1, limit=8) or []
    except Exception:
        return [], False
    if not songs:
        return [], False
    tried_ok = False
    for s in _rank_candidates(songs, title, artist)[:5]:
        sid = s.get("id")
        if not sid:
            continue
        try:
            lrc = src.lyric(sid)
        except Exception:
            continue
        if lrc is None:
            continue
        tried_ok = True
        rows = parse_lrc(lrc)
        if rows:
            return rows, True
    return [], tried_ok


def fetch_lyrics(session, title, artist):
    """返回 (rows, ok)。ok=False 表示搜索/请求失败（不写缓存，下次重试）。

    顺序：网易云（主）→ QQ 音乐 → 酷狗音乐（兜底，公开接口匿名可用）。
    任何一家「接口通了、只是没歌词」都算 ok=True（写空缓存，避免每次重跑都重复搜）；
    只有全都没连上才 ok=False。
    """
    songs = _search_songs(session, title, artist)
    tried_ok = False
    if songs:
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
    else:
        # 网易云搜索接口本身失败（网络等）—— 先记下来，兜底那两家若也全失败才返回 False
        pass
    for _label, src in _fallback_sources():
        rows, ok = _fetch_lyrics_from_source(src, title, artist)
        if rows:
            return rows, True
        tried_ok = tried_ok or ok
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


def make_session():
    s = requests.Session()
    s.headers.update({"User-Agent": UA, "Referer": BASE + "/"})
    return s


# ---------------------------------------------------------------------- 读歌名 / 歌手
def read_song_tags(path):
    """读音频标签里的 (title, artist)；读不到返回 ("", "")。"""
    if MutagenFile is None:
        return "", ""
    try:
        m = MutagenFile(path)
    except Exception:
        return "", ""
    tags = getattr(m, "tags", None) if m is not None else None
    if not tags:
        return "", ""

    def first(keys):
        for k in keys:
            try:
                v = tags.get(k)
            except Exception:
                v = None
            if v is None:
                continue
            if isinstance(v, (list, tuple)):
                v = v[0] if v else None
            if v is None:
                continue
            s = str(v).strip()
            if s:
                return s
        return ""

    title = first(("TIT2", "title", "\xa9nam"))
    artist = first(("TPE1", "artist", "\xa9ART"))
    return title, artist


def read_song_duration(path):
    """读音频时长（秒）；读不到返回 0.0。歌词脚本靠它判断「离开期间这首歌会不会播完」。"""
    if MutagenFile is None:
        return 0.0
    try:
        m = MutagenFile(path)
    except Exception:
        return 0.0
    info = getattr(m, "info", None) if m is not None else None
    try:
        v = float(getattr(info, "length", 0.0) or 0.0)
    except Exception:
        return 0.0
    return v if v > 0 else 0.0


# 文件名拆分（歌名/歌手）只有一份真源：tools/nr/song_name.py。
# 以前这里和 sync_radio.py 各拷一份、靠注释提醒「必须逐字一致」；现在两边都 import 它，
# 回归测试 tools/test_split_song_name.py 进 CI —— 不会再漂移。
# 这里拆错会导致 sync_radio 登记的歌名和歌词库的查表键对不上（「歌在池里但没歌词」）。
from nr.song_name import split_song_name  # noqa: E402


def read_song_meta(path, fname):
    """返回 (tag_title, tag_artist, file_title, file_artist)。

    文件名规则：sync_radio.track_filename 产出 `歌名 - 歌手.ext`；
    但玩家自己放的文件可能是任意命名，交给 split_song_name 兜。
    标签优先 —— 玩家自己加的歌通常带完整 ID3 标签，那比文件名准得多。
    """
    stem = os.path.splitext(fname)[0]
    ft, fa = split_song_name(stem)
    tt, ta = read_song_tags(path)
    return tt, ta, ft, fa


def make_keys(title, artist, cut_n):
    """歌曲的所有可匹配键：全名 / 截断名（tag 与文件名两套都放进来）。"""
    keys = set()

    def add(a, t):
        a, t = (a or "").strip(), (t or "").strip()
        if not t:
            return
        variants_a = [a] + ([cut_text(a, cut_n)] if cut_n and a else [])
        variants_t = [t] + ([cut_text(t, cut_n)] if cut_n and t else [])
        for va in variants_a:
            for vt in variants_t:
                keys.add((va + " - " + vt) if va else vt)

    add(artist, title)
    return {k for k in keys if k}


def song_max_chars_from_runner(root):
    p = os.path.join(root, "plugins", "gta6-custom-radio", "radio.ini")
    try:
        with open(p, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                m = re.match(r"\s*song_max_chars\s*=\s*(\d+)", line)
                if m:
                    return int(m.group(1))
    except OSError:
        pass
    return DEFAULT_SONG_MAX_CHARS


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


def build_strip(script_dir, artist, title, rows, stats=None):
    """把一首歌的歌词渲染成 1..N 张长条 PNG（<script_dir>/lyrics/），返回给数据模块用的版式信息。

    rows: [[t, text], ...]（已按时间排序，可能含空串行=间奏）。rows 为空 → 渲染「这首歌暂无歌词」占位行。
    图片文件名带内容指纹：内容没变且文件已存在时不重画（直接复用）。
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
    pages = [("lyrics/%s_p%d.png" % (sid, p)) for p in range(page_count)]
    # 所有页都在 → 只需量宽度，不重画
    reuse = all(os.path.exists(os.path.join(script_dir, rel.replace("/", os.sep))) for rel in pages)
    measure = ImageDraw.Draw(Image.new("RGBA", (8, 8), (0, 0, 0, 0))) if Image is not None else None
    widths = {}
    for p in range(page_count):
        img = None
        dr = None
        if not reuse and Image is not None:
            img = Image.new("RGBA", (STRIP_W, ROWS_PER_PAGE * LINE_H), (0, 0, 0, 0))
            dr = ImageDraw.Draw(img)
        for k in range(ROWS_PER_PAGE):
            i = p * ROWS_PER_PAGE + k
            if i >= len(texts):
                break
            text = texts[i]
            if not text:
                continue
            w = measure.textlength(text, font=font) if (measure is not None and font is not None) else 0.0
            widths[i] = float(w)
            if dr is not None and font is not None:
                dr.text((TEXT_RIGHT, k * LINE_H + LINE_H // 2), text, font=font, anchor="rm",
                        fill=(255, 255, 255, 255), stroke_width=STROKE_W, stroke_fill=(0, 0, 0, 195))
        if not reuse:
            fp = os.path.join(script_dir, pages[p].replace("/", os.sep))
            if img is not None:
                tmp = _tmp_for(fp)
                img.save(tmp, "PNG", compress_level=6)
                _replace_retry(tmp, fp)
            else:
                open(fp, "wb").close()
            if stats is not None:
                stats["rendered"] = stats.get("rendered", 0) + 1
    if reuse and stats is not None:
        stats["reused"] = stats.get("reused", 0) + page_count
    if nol:
        info_lines = [{"t": 0.0, "r": 0, "w": round(widths.get(0, 0.0), 1)}]
    else:
        info_lines = [{"t": float(t), "r": i, "w": round(widths.get(i, 0.0), 1)}
                      for i, (t, _s) in enumerate(rows)]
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


# ---------------------------------------------------------------------- 库模块（全歌打包）
LIB_SHARD_SIZE = 120          # 每片多少首（约 100KB；分片按需 require，单模块不超 VISE 上限、也不占太多 VM 内存）
LIB_SHARD_PREFIX = "netease_lyrics_s"


def _lines_pack(lines):
    """把一首歌的 lines 压成一个字符串（"t,row,w;t,row,w;..."）—— 不再生成几万个小表。"""
    return ";".join("%.2f,%d,%.1f" % (ln["t"], ln["r"], ln["w"]) for ln in lines)


def write_library(lib_dir, entries, index, meta=None):
    """写歌词库（分片 + 索引）到 <runner>\\scripts\\lib：
         netease_lyrics_index.luau   索引 + 元数据（小）
         netease_lyrics_sNN.luau     每片 LIB_SHARD_SIZE 首，lines 是一个字符串
       之前是单个 2.3MB 的 netease_lyrics_library.luau —— VISE require 加载失败（library missing）。
       分片后每片 ~100KB，脚本按需 require 当前歌所在那片。返回 (总字节, 单片最大字节)。
    """
    os.makedirs(lib_dir, exist_ok=True)
    meta = meta or {}
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    total = 0
    max_part = 0
    shard_files = []
    n_shards = (len(entries) + LIB_SHARD_SIZE - 1) // LIB_SHARD_SIZE
    for sh in range(n_shards):
        chunk = entries[sh * LIB_SHARD_SIZE:(sh + 1) * LIB_SHARD_SIZE]
        buf = [
            "-- generated by tools/lyrics_pregen.py (shard %d); do not edit by hand" % sh,
            "-- 预生成: %s | 歌曲 %d 首（有歌词 %d 首）" % (stamp, meta.get("songs", 0), meta.get("with_lyrics", 0)),
            "return {",
        ]
        for ent in chunk:
            dur = float(ent.get("dur") or 0.0)
            dur_txt = (" dur = %.2f," % dur) if dur > 0 else ""
            buf.append("  { nol = %s,%s pages = { %s }, lines = %s }," % (
                "true" if ent["nol"] else "false",
                dur_txt,
                ", ".join(_lua_str(p) for p in ent["pages"]),
                _lua_str(_lines_pack(ent["lines"]))))
        buf.append("}")
        text = "\n".join(buf) + "\n"
        fp = os.path.join(lib_dir, "%s%02d.luau" % (LIB_SHARD_PREFIX, sh))
        tmp = _tmp_for(fp)
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        _replace_retry(tmp, fp)
        n = len(text.encode("utf-8"))
        total += n
        max_part = max(max_part, n)
        shard_files.append(os.path.basename(fp))
    # 清掉多余的旧分片（歌变少时）
    try:
        shard_re = re.compile(r"^netease_lyrics_s\d+\.luau$")
        for fn in os.listdir(lib_dir):
            # 只认 netease_lyrics_sNN.luau；不能用 startswith("netease_lyrics_s")——
            # 那会把 netease_lyrics_settings.luau 也当成旧分片删掉！
            if shard_re.match(fn) and fn not in shard_files:
                try:
                    os.remove(os.path.join(lib_dir, fn))
                except OSError:
                    pass
    except OSError:
        pass
    # 索引 + 元数据
    buf = [
        "-- generated by tools/lyrics_pregen.py; do not edit by hand",
        "-- 预生成: %s | 歌曲 %d 首（有歌词 %d 首）| 重新生成: 面板 → 歌词 → 按现有歌曲预生成" % (
            stamp, meta.get("songs", 0), meta.get("with_lyrics", 0)),
        "return {",
        "  strip_w = %d, strip_h = %d, line_h = %d, rows_per_page = %d, text_right = %d," % (
            STRIP_W, ROWS_PER_PAGE * LINE_H, LINE_H, ROWS_PER_PAGE, TEXT_RIGHT),
        "  shard_size = %d, shards = %d, count = %d," % (LIB_SHARD_SIZE, n_shards, len(entries)),
        "  index = {",
    ]
    for k in sorted(index.keys()):
        i0 = index[k] - 1          # 0-based
        code = (i0 // LIB_SHARD_SIZE) * 1000 + (i0 % LIB_SHARD_SIZE)
        buf.append("    [%s] = %d," % (_lua_str(k), code))
    buf += ["  },", "}", ""]
    text = "\n".join(buf)
    fp = os.path.join(lib_dir, "netease_lyrics_index.luau")
    tmp = _tmp_for(fp)
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    _replace_retry(tmp, fp)
    n = len(text.encode("utf-8"))
    total += n
    max_part = max(max_part, n)
    # 旧的单文件库（2.3MB）已经没用了，删掉省空间
    old = os.path.join(lib_dir, "netease_lyrics_library.luau")
    try:
        if os.path.isfile(old):
            os.remove(old)
    except OSError:
        pass
    return total, max_part


# ---------------------------------------------------------------------- 主流程
def discover_runners():
    try:
        from nr import discover
        return discover.find_runners(scan=False)
    except Exception:
        return []


def runner_from_music_dir(d):
    """<runner>\\plugins\\gta6-custom-radio\\music -> <runner>；不像就返回 None。"""
    d = os.path.abspath(d)
    parts = [p.lower() for p in d.replace("/", "\\").split("\\")[-3:]]
    if parts == ["plugins", "gta6-custom-radio", "music"]:
        return os.path.dirname(os.path.dirname(os.path.dirname(d)))
    return None


def scan_pool(root, quiet=False):
    """读 runner 音乐目录，返回歌曲列表（去重后的 dict 列表）。

    每项: {title, artist（查歌词用，标签优先、没标签用文件名）, tt, ta, ft, fa, dur}
    tt/ta = 音频标签里的歌名/歌手（游戏轮盘原生读到的就是它们）；ft/fa = 文件名拆出来的；
    dur = 音频时长（秒），给歌词脚本判断「离开期间歌会不会播完」用。
    """
    music_dir = os.path.join(root, "plugins", "gta6-custom-radio", "music")
    if not os.path.isdir(music_dir):
        return []
    songs = {}
    for fn in sorted(os.listdir(music_dir)):
        if os.path.splitext(fn)[1].lower() not in AUDIO_EXTS:
            continue
        path = os.path.join(music_dir, fn)
        if not os.path.isfile(path):
            continue
        tt, ta, ft, fa = read_song_meta(path, fn)
        title = tt or ft
        artist = ta or fa
        if not title:
            continue
        key = (title, artist)
        if key not in songs:
            songs[key] = {"title": title, "artist": artist, "tt": tt, "ta": ta, "ft": ft, "fa": fa,
                          "dur": read_song_duration(path), "files": [fn]}
        elif fn not in songs[key]["files"]:
            songs[key]["files"].append(fn)
    return [songs[k] for k in sorted(songs.keys())]


def _fuzzy_hit(text, query):
    """模糊匹配（和面板搜索同一套规则）：
    · 空格分词：每个词都要命中（顺序随意，如「晴天 周杰伦」命中「周杰伦|晴天」）；
    · 词内允许跳字（子序列，如「周伦」→「周杰伦」）；
    · 3 字以上且含中文时允许乱序全字命中（如「周杰伦晴天」→「周杰伦|晴天」）。"""
    q = str(query or "").strip().lower()
    if not q:
        return False
    if q == "*":
        return True
    tokens = [t for t in re.split(r"\s+", q) if t]
    if len(tokens) > 1:
        return all(_fuzzy_hit(text, t) for t in tokens)
    t = _norm(text)
    qn = _norm(q)
    if not qn:
        return False
    if qn in t:
        return True
    i = 0
    ok = True
    for ch in qn:
        j = t.find(ch, i)
        if j < 0:
            ok = False
            break
        i = j + len(ch)
    if ok:
        return True
    if len(qn) >= 3 and re.search(r"[\u4e00-\u9fff]", qn):
        pool = list(t)
        for ch in qn:
            if ch in pool:
                pool.remove(ch)
            else:
                return False
        return True
    return False


def _clear_cache_entries(cache, keywords, quiet=False):
    """按关键词清掉歌词缓存条目（模糊匹配，见 _fuzzy_hit）。
    keywords 传 ["*"] 表示全部清空。返回被清掉的 (key, 是否全清)。"""
    kws = [str(k).strip() for k in keywords if k and k.strip()]
    wipe_all = "*" in kws
    if not kws and not wipe_all:
        return []
    dropped = []
    for k in list(cache.data.keys()):
        if wipe_all or any(kw != "*" and _fuzzy_hit(k, kw) for kw in kws):
            dropped.append(k)
            cache.data.pop(k, None)
    if dropped:
        cache.save()
    if not quiet:
        if dropped:
            print("[缓存] 已清除 %d 条歌词缓存（将重新抓取）：" % len(dropped))
            for k in dropped[:30]:
                print("   - %s" % k)
            if len(dropped) > 30:
                print("   ... 共 %d 条" % len(dropped))
        else:
            print("[缓存] 没有匹配到要清除的条目（关键词：%s）" % ", ".join(keywords))
    return dropped


NEXT_H = 64          # 「下一首：…」提示条 PNG 的高度（像素）


HINT_MAX_TEXT_W = 680    # 提示条文字最大像素宽（超出截断加 …；曾出现 5495px 的超宽 PNG →
                         # 贴图加载失败 + 黑底条拉满屏幕）


def _render_hint_png(script_dir, s, prefix, kind):
    """画一张「<prefix><歌名> - <歌手>」小长条 PNG（下一首提示 / 正在播放条用）。
    返回 (相对路径, 宽)；画不出来返回 (None, 0)。文件名按 歌手|歌名 的 hash 复用。
    文字超过 HINT_MAX_TEXT_W 会截断加「…」（PNG 宽 ≤ 700px），不同分辨率都不会撑满屏幕。"""
    title = str(s.get("title") or "").strip()
    artist = str(s.get("artist") or "").strip()
    if not title and not artist:
        return None, 0
    text = prefix + (title if not artist else (title + " - " + artist if title else artist))
    sid = strip_id(artist, title)
    rel = "lyrics/%s_%s.png" % (kind, sid)
    fp = os.path.join(script_dir, rel.replace("/", os.sep))
    font = _pil_font()
    measure = ImageDraw.Draw(Image.new("RGBA", (8, 8), (0, 0, 0, 0))) if Image is not None else None

    def text_w(t):
        if measure is None or font is None:
            return 0.0
        try:
            return measure.textlength(t, font=font)
        except Exception:
            return 0.0

    w = text_w(text)
    if w > HINT_MAX_TEXT_W:
        lo, hi = 0, len(text)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if text_w(text[:mid].rstrip() + "…") <= HINT_MAX_TEXT_W:
                lo = mid
            else:
                hi = mid - 1
        text = text[:lo].rstrip() + "…"
        w = text_w(text)
    width = int(w + 0.999) + 20 if w > 0 else 220
    need_write = not os.path.exists(fp)
    if not need_write and Image is not None:
        try:
            with Image.open(fp) as old_im:
                # 旧缓存（截断规则改之前生成的超宽 PNG）尺寸对不上就重画
                need_write = (old_im.size[0] != width) or (old_im.size[1] != NEXT_H)
        except Exception:
            need_write = True
    if need_write:
        if Image is None or font is None:
            return None, 0
        try:
            img = Image.new("RGBA", (width, NEXT_H), (0, 0, 0, 0))
            dr = ImageDraw.Draw(img)
            dr.text((10, NEXT_H // 2), text, font=font, anchor="lm", fill=(255, 255, 255, 255),
                    stroke_width=3, stroke_fill=(0, 0, 0, 205))
            tmp = _tmp_for(fp)
            img.save(tmp, "PNG", compress_level=6)
            _replace_retry(tmp, fp)
        except Exception:
            return None, 0
    return rel, width


def render_next_png(script_dir, s):
    """「下一首：<歌名> - <歌手>」提示条（换歌后显示在播放中卡片/块下方）。"""
    return _render_hint_png(script_dir, s, "下一首：", "next")


def render_now_png(script_dir, s):
    """「正在播放：<歌名> - <歌手>」条（和下一首提示叠成一组的上面一条）。"""
    return _render_hint_png(script_dir, s, "正在播放：", "now")


def pregen(runner_roots, quiet=False, refetch=None):
    """对每个 runner 生成 lyrics PNG + 歌词库索引/分片（netease_lyrics_index.luau + netease_lyrics_sNN.luau）。返回汇总 dict。
    refetch: 关键词列表，命中这些关键词的歌会先清缓存再重新抓歌词；传 ["*"] 清全部。"""
    runner_roots = [os.path.abspath(r) for r in runner_roots]
    session = make_session()
    cache = LyricsCache()
    if refetch:
        _clear_cache_entries(cache, refetch, quiet=quiet)
    stats = {"rendered": 0, "reused": 0}
    summary = []

    # 先收集所有 runner 的歌（同一首歌可能在多个 runner 里）
    plans = []
    all_keys = {}
    for root in runner_roots:
        pool = scan_pool(root, quiet=quiet)
        cut_n = song_max_chars_from_runner(root)
        plans.append((root, pool, cut_n))
        for s in pool:
            all_keys.setdefault((s["title"], s["artist"]), True)

    # 取歌词（缓存/在线），每首只取一次
    lyrics = {}
    found = 0
    items = sorted(all_keys.keys())
    for i, (title, artist) in enumerate(items, 1):
        key = cache_key(artist, title)
        rows = get_lyrics(session, cache, title, artist)
        known = key in cache.data
        lyrics[(title, artist)] = (rows, known)
        if rows:
            found += 1
        if not quiet:
            print("[%3d/%d] %s - %s : %s" % (
                i, len(items), artist or "?", title,
                ("%d 行" % len(rows)) if rows else ("无歌词" if known else "获取失败（下次重试）")))

    total_songs = 0
    with_lyrics = 0
    for root, pool, cut_n in plans:
        script_dir = os.path.join(root, "scripts")
        entries = []
        index = {}
        ambiguous = set()
        used_png = set()
        next_map = {}
        now_map = {}
        song_n = 0
        song_lyric = 0
        for s in pool:
            title, artist = s["title"], s["artist"]
            nrel, nw = render_next_png(script_dir, s)
            if nrel:
                used_png.add(os.path.basename(nrel))
                for fn in s.get("files", []):
                    next_map[fn] = (nrel, nw)
            orel, ow = render_now_png(script_dir, s)
            if orel:
                used_png.add(os.path.basename(orel))
                for fn in s.get("files", []):
                    now_map[fn] = (orel, ow)
            rows, known = lyrics.get((title, artist), ([], False))
            if not rows and not known:
                continue  # 歌词获取失败（网络等）：这次先不放，下次预生成再试
            info = build_strip(script_dir, artist, title, rows or [], stats=stats)
            info["dur"] = float(s.get("dur") or 0.0)
            entries.append(info)
            idx = len(entries)  # Lua 数组从 1 开始
            for p in info["pages"]:
                used_png.add(os.path.basename(p))
            # 查表键：标签名（游戏里轮盘/卡片上显示的字）+ 文件名两套，再各自加截断后的写法
            key_sets = set()
            if s["tt"]:
                key_sets |= make_keys(s["tt"], s["ta"], cut_n)
            key_sets |= make_keys(s["ft"], s["fa"], cut_n)
            for k in key_sets:
                if k in ambiguous:
                    continue
                if k in index and index[k] != idx:
                    index.pop(k, None)
                    ambiguous.add(k)
                    continue
                index[k] = idx
            song_n += 1
            if rows:
                song_lyric += 1
        lib_dir = os.path.join(script_dir, "lib")
        size, max_part = write_library(lib_dir, entries, index,
                                       {"songs": song_n, "with_lyrics": song_lyric})
        # 下一首提示：文件名 -> { PNG 相对路径, 宽 }（netease_lyrics.luau 的 overlay 提示用）
        npl = ["-- generated by tools/lyrics_pregen.py; do not edit by hand", "return {"]
        for fn in sorted(next_map.keys()):
            rel, w = next_map[fn]
            npl.append("  [%s] = { %s, %d }," % (_lua_str(fn), _lua_str(rel), w))
        npl.append("}")
        npath = os.path.join(lib_dir, "netease_next_png.luau")
        ntmp = _tmp_for(npath)
        with open(ntmp, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(npl) + "\n")
        _replace_retry(ntmp, npath)
        # 正在播放条：文件名 -> { PNG 相对路径, 宽 }（netease_lyrics.luau 的 overlay 用）
        opl = ["-- generated by tools/lyrics_pregen.py; do not edit by hand", "return {"]
        for fn in sorted(now_map.keys()):
            rel, w = now_map[fn]
            opl.append("  [%s] = { %s, %d }," % (_lua_str(fn), _lua_str(rel), w))
        opl.append("}")
        opath = os.path.join(lib_dir, "netease_now_png.luau")
        otmp = _tmp_for(opath)
        with open(otmp, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(opl) + "\n")
        _replace_retry(otmp, opath)
        # 清掉不再被引用的旧 PNG
        lyr_dir = os.path.join(script_dir, "lyrics")
        pruned = 0
        if os.path.isdir(lyr_dir):
            for fn in os.listdir(lyr_dir):
                if fn.lower().endswith(".png") and fn not in used_png:
                    try:
                        os.remove(os.path.join(lyr_dir, fn))
                        pruned += 1
                    except OSError:
                        pass
                elif fn.lower().endswith(".tmp"):
                    try:
                        os.remove(os.path.join(lyr_dir, fn))
                    except OSError:
                        pass
        total_songs += song_n
        with_lyrics += song_lyric
        summary.append((root, song_n, song_lyric, len(used_png), size, pruned, len(index)))
        if not quiet:
            print("  -> %s : %d 首 (%d 首有歌词)，图片 %d 张，library %.0f KB，清掉旧图 %d 张" % (
                root, song_n, song_lyric, len(used_png), size / 1024.0, pruned))
            lim = max_source_bytes(root)
            if max_part > lim:
                print("  [警告] 歌词库单片 %.0f KB 超过 VISE 单模块上限 %d KB（vise.ini [luau] max_source_bytes），"
                      "游戏里可能加载失败" % (max_part / 1024.0, lim // 1024))
    return {
        "songs": total_songs,
        "with_lyrics": with_lyrics,
        "rendered": stats["rendered"],
        "reused": stats["reused"],
        "summary": summary,
    }


def main():
    ap = argparse.ArgumentParser(description="网易云电台歌词预生成（PNG 长条 + 打包成 Luau 库模块）")
    ap.add_argument("--runner", action="append", default=[], help="runner 目录（可多次）")
    ap.add_argument("--quiet", action="store_true", help="只输出最后一行汇总")
    ap.add_argument("--refetch", action="append", default=[], metavar="关键词",
                    help="强制重新抓取：按歌名/歌手关键词清缓存后重抓（可多次）；传 * 清空全部缓存")
    args = ap.parse_args()

    roots = [os.path.abspath(x.strip('"')) for x in args.runner if x.strip()]
    if not roots:
        roots = discover_runners()
    if not roots:
        print("没找到 VODKA runner 目录（可以用 --runner 指定）")
        return 1
    if Image is None:
        print("[警告] 没装 Pillow：歌词 PNG 无法渲染（pip install pillow）")
    if not _acquire_lock():
        print("已有另一个歌词预生成在运行，本次跳过（等它写完歌词库即可）")
        return 0
    t0 = time.time()
    res = pregen(roots, quiet=args.quiet, refetch=args.refetch)
    tail = "预生成完成：%d 首歌（%d 首有歌词）；新渲染图片 %d 张，复用 %d 张；用时 %.1f 秒" % (
        res["songs"], res["with_lyrics"], res["rendered"], res["reused"], time.time() - t0)
    print(tail if args.quiet else ("\n" + tail))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except SystemExit:
        raise
    except Exception:
        # 兜底：玩家在面板里点「歌词」时崩了，不该只看到一屏 traceback。
        # 打可读原因 + 三条最常见自救办法，完整堆栈写进日志便于排查。
        import traceback
        tb = traceback.format_exc()
        try:
            with open(os.path.join(HERE, "lyrics_pregen.log"), "a", encoding="utf-8") as f:
                f.write("\n===== 未捕获异常 =====\n" + tb + "\n")
        except Exception:
            pass
        print()
        print("=" * 60)
        print(" 生成歌词时出错了。")
        print("=" * 60)
        lines = [l for l in tb.strip().splitlines() if l.strip()]
        if lines:
            print(" 原因：" + lines[-1].strip())
            loc = [l.strip() for l in lines if l.strip().startswith("File ")]
            if loc:
                print(" 位置：" + loc[-1])
        print()
        print(" 常见原因和办法：")
        print("   1) 网络不通 / 网易云接口暂时不可用 -> 稍后重试")
        print("   2) 缺 Python 库（pillow 等）      -> 面板 → 工具 → 修复 Python 依赖")
        print("   3) 歌曲文件被占用 / 磁盘满        -> 关掉播放器再试")
        print()
        print(" 详细信息已写入 tools\\lyrics_pregen.log")
        print(" 歌词没生成不影响电台播放，只是游戏里看不到歌词。")
        print("=" * 60)
        print()
        try:
            input(" 按回车键关闭...")
        except Exception:
            pass
        sys.exit(1)

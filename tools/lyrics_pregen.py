# -*- coding: utf-8 -*-
"""网易云电台歌词预生成（一次性运行，不需要常驻后台）。

做什么：
  1. 扫描 runner 的音乐目录（plugins\\gta6-custom-radio\\music），读每首歌的音频标签（title / artist，
     和游戏里轮盘显示的一致；读不到标签就按文件名「歌名 - 歌手」）
  2. 歌词：本地缓存 tools\\lyrics_cache.json 命中直接用（按「音源|歌手|歌名」分键）；
     没有就按歌曲来源音源查歌词（酷狗来源→酷狗、QQ 来源→QQ、网易云来源→网易云，
     找不到再用其它音源兜底）；候选要同名 + 歌手对得上 + 时长接近音频
     每行尽量带「句尾秒」（逐字歌词：同源网易云 YRC / 酷狗 KRC；网易云没 YRC 的用酷狗 KRC 跨源补，带门控），
     游戏里卡拉OK 粉条扫到句尾就停（换气 / 间奏时不再继续滚）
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
import math
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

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

from nr.humanerr import human_err as _human  # noqa: E402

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
STRIP_W = 1560             # 页面右对齐锚点参考宽（像素）；单行小图模式也用它反推文字右缘屏幕坐标
STRIP_RIGHT_PAD = 12        # 文字右缘距图片右边缘像素（与旧版 1560-1548 一致）
LINE_STRIP_MIN_W = 48       # 单行小图最小画布宽（像素）
LINE_STRIP_PAD_X = 24       # 单行小图宽度余量 = ceil(w)+24（左右各留 12px 含描边空间）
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
    if re.match(r"^(?:OP|SP)(?:\s*[/&]\s*(?:OP|SP))?\s*[:：]", s, re.IGNORECASE):
        return True                      # OP：/ SP：/ OP/SP：（版权方 / 代理公司，酷狗/QQ 官方 LRC 常见）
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


def _is_title_line(body, title, artist=None):
    """「歌名 - 歌手 (Jay Chou)」这类标题行（酷狗/QQ 官方 LRC 0 秒处）→ 当元信息过滤。

    只在给了歌名时启用（parse_lrc 传了 title）。正常歌词句不会出现「整句含歌名 + 空格-空格」的结构。
    """
    s = (body or "").strip()
    if not s or len(s) > 60:
        return False
    nt = _norm(title)
    if not nt or nt not in _norm(s):
        return False
    return bool(re.search(r"\s[-–—]\s", s))


def parse_lrc(text, title=None, artist=None):
    """LRC -> [[t_seconds, text], ...]（按时间排序；保留空行作为间奏/静音标记）。

    title/artist 可选：给了就顺带过滤「歌名 - 歌手 (英文名)」标题行（酷狗/QQ 官方 LRC 第一行）。
    """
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
        if body and title and _is_title_line(body, title, artist):
            continue
        for mm in tags:
            t = int(mm.group(1)) * 60.0 + float(mm.group(2)) + offset
            rows.append([round(max(0.0, t), 2), body])
    rows.sort(key=lambda x: x[0])
    return rows


# ---- 逐字句尾（卡拉OK 换气停）：rows 的第三元素是「句尾秒」（0 = 没有）----
TIMED_MATCH_WIN = 0.8      # 逐字行首和 LRC 行首最多差这么多秒（同版本实测 ≤0.5s；YRC 有版本偏移时先 _estimate_off 对齐）
TIMED_MIN_DUR = 0.15       # 逐字句长至少这么久才当句尾（再短视为拆字/标记）
TIMED_OFF_LIMIT = 2.5      # 估版本偏移时只看 |差| ≤ 这么多秒的同文本行
TIMED_CROSS_MIN_LINES = 4  # 跨源补句尾：总非空行至少这么多才试
TIMED_CROSS_NEED_FRAC = 0.20   #   缺句尾的行占非空行 ≥20%（且 ≥4 行）才试
TIMED_CROSS_EFF_FRAC = 0.35    #   新增「有效句尾」（early 停在下一行前）≥35% 非空行才采用


def _norm_timed(s):
    """逐字对齐用的文本归一化：保留中英文数字，去掉一切标点和空白（比 _norm 宽）。"""
    return re.sub(r"[\W_]+", "", str(s or "").lower())


def _row_end(r):
    """取一行的句尾秒（没有 / 无效返回 0.0）。"""
    if len(r) > 2:
        try:
            e = float(r[2] or 0.0)
        except (TypeError, ValueError):
            return 0.0
        return e if e > float(r[0]) + 0.05 else 0.0
    return 0.0


def _estimate_off(rows, timed):
    """估「逐字歌词版本」相对 LRC 的整体偏移（中位数）。
    同歌的 YRC 有时和 LRC 不是同一版本（整体差几秒，如《两只恋人》首行 +6.6s、副歌 +1s）；
    文本相同、|st - t| ≤ TIMED_OFF_LIMIT 的样本取中位数当 off；样本 <3 返回 0。"""
    by = {}
    for st, en, tt in timed or []:
        n = _norm_timed(tt)
        if n:
            by.setdefault(n, []).append(float(st))
    if not by:
        return 0.0
    diffs = []
    for r in rows:
        n = _norm_timed(r[1] if len(r) > 1 else "")
        if not n:
            continue
        t = float(r[0])
        for st in by.get(n, ()):
            d = st - t
            if abs(d) <= TIMED_OFF_LIMIT:
                diffs.append(d)
    if len(diffs) < 3:
        return 0.0
    diffs.sort()
    return diffs[len(diffs) // 2]


def attach_timed_ends(rows, timed, win=TIMED_MATCH_WIN):
    """用逐字歌词 timed=[(行首秒, 句尾秒, 文本), ...] 给 rows 补句尾（返回新 rows）。
    规则：按归一化文本精确匹配；行首对得上 t+off（|差|≤win）才认；句尾 = t + 本行逐字时长；
    钳到下一行时间，且必须 > t+0.05。已有有效句尾的行不覆盖。认不上的行不填（end=0）。
    """
    out = [[r[0], r[1] if len(r) > 1 else "", float(r[2]) if len(r) > 2 and r[2] else 0.0]
           for r in rows]
    if not timed or not out:
        return out
    off = _estimate_off(out, timed)
    by = {}
    for st, en, tt in timed:
        n = _norm_timed(tt)
        if n:
            by.setdefault(n, []).append((float(st), float(en)))
    nrow = len(out)
    for i, r in enumerate(out):
        if _row_end(r) > 0:
            continue
        txt = r[1]
        if not str(txt or "").strip():
            continue
        cands = by.get(_norm_timed(txt))
        if not cands:
            continue
        t = float(r[0])
        target = t + off
        st, en = min(cands, key=lambda c: abs(c[0] - target))
        if abs(st - target) > win:
            continue
        dur = en - st
        if dur < TIMED_MIN_DUR:
            continue
        end_t = t + dur
        if i + 1 < nrow and end_t > float(out[i + 1][0]):
            end_t = float(out[i + 1][0])
        if end_t <= t + 0.05:
            continue
        r[2] = round(end_t, 2)
    return out


def _timed_effective(rows):
    """有「有效句尾」的非空行数：句尾 > 行首+0.05 且明显早于下一行（< 下一行 - 0.3s，
    或者就是最后一行）。贴到下一行的句尾对卡拉OK 停没有意义，不算。"""
    cnt = 0
    nrow = len(rows)
    for i, r in enumerate(rows):
        if not str(r[1] if len(r) > 1 else "").strip():
            continue
        e = _row_end(r)
        if e <= 0:
            continue
        if i + 1 < nrow and e >= float(rows[i + 1][0]) - 0.3:
            continue
        cnt += 1
    return cnt


def _grants_cross_timed(rows):
    """跨源逐字补句尾的门控前条件：非空行 ≥4 且缺句尾的非空行 ≥ max(4, 20% 非空行)。"""
    total = 0
    need = 0
    for r in rows:
        if not str(r[1] if len(r) > 1 else "").strip():
            continue
        total += 1
        if _row_end(r) <= 0:
            need += 1
    if total < TIMED_CROSS_MIN_LINES:
        return False, 0
    return need >= max(4, int(math.ceil(total * TIMED_CROSS_NEED_FRAC))), total


def _attach_cross_timed(rows, timed):
    """跨源补句尾（带门控）：返回补完的 rows 或 None（不采用）。
    只有「新增有效句尾 ≥ max(4, 35% 总非空行)」才采用 —— 版本对不上（如《赤伶》整首偏 4s）
    强行套会把句尾配错，宁可不要（游戏退回旧行为：扫到下一行）。"""
    ok, total = _grants_cross_timed(rows)
    if not ok:
        return None
    before = _timed_effective(rows)
    trial = attach_timed_ends(rows, timed)
    gained = _timed_effective(trial) - before
    if gained < max(4, int(math.ceil(total * TIMED_CROSS_EFF_FRAC))):
        return None
    return trial


# ---------------------------------------------------------------------- 歌词接口
class LyricsCache:
    def __init__(self, path=CACHE_PATH):
        self.path = path
        self._lock = threading.RLock()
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
        """载入时清洗旧缓存：去 BOM/零宽字符 + 滤制作名单行 + 丢弃不再信任的旧格式条目。

        缓存条目只有一种现行形态：dict { v, src, dur, ts, rows: [[t, text, end], ...] }
        （带来源音源 + 音频时长 + 每行句尾秒）。v2 的 [[t, text], ...] 没有句尾、旧版裸数组更
        「不知道从哪个音源来的」（错歌词的来源）—— 一律丢掉，等下次按来源音源重抓
        （v2.1.6 之后首次预生成会全部重抓一遍，顺带把逐字句尾补上）。
        """
        changed = False
        for k, val in list(self.data.items()):
            if not (isinstance(val, dict) and val.get("v") == LYRIC_CACHE_VER
                    and isinstance(val.get("rows"), list)):
                self.data.pop(k, None)
                changed = True
                continue
            rows = val["rows"]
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
                try:
                    end = float(r[2] or 0.0) if len(r) > 2 else 0.0
                except (TypeError, ValueError):
                    end = 0.0
                if end <= t + 0.05:
                    end = 0.0
                end = round(end, 2) if end else 0.0
                if txt != r[1] or len(r) != 3 or (end and end != r[2]):
                    changed = True
                out.append([r[0], txt, end])
            if out != rows:
                changed = True
            val["rows"] = out
        if changed:
            self.save()
        return changed

    def put(self, key, entry):
        """写入一条缓存并落盘（写 + json.dump 都在锁里：并发线程不会撞到 dict 大小变化）。"""
        with self._lock:
            self.data[key] = entry
            self.save()

    def save(self):
        # 并发抓歌词时多个线程都会落盘：同一把锁串行写，临时文件仍带 PID（同进程多线程共用，
        # 写 temp 也在锁里，不会互相踩）
        with self._lock:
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


def cache_key(artist, title, provider="netease"):
    """歌词缓存键：音源前缀 + 规范化歌手 + 规范化歌名（不同音源的歌词各存各的）。"""
    p = str(provider or "netease").strip().lower()
    return p + "|" + _norm(artist) + "|" + _norm(title)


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
        return " / ".join(str(p).strip() for p in parts if str(p).strip())
    return ""


# 歌词从哪找：「从哪个音源导入的歌，就优先从哪个音源找歌词」（来源音源排第一，其余两家兜底）
PROVIDER_ORDER = ("netease", "qq", "kugou")
PROVIDER_LABEL = {"netease": "网易云音乐", "qq": "QQ 音乐", "kugou": "酷狗音乐", "local": "本地"}
LYRIC_CACHE_VER = 3      # 缓存条目格式版本（v3：rows=[t,text,end] 带句尾；v2 没有句尾一并丢弃重抓）


def _provider_order(provider):
    """这首歌查歌词的音源顺序：来源音源优先，其余两家兜底；未知 / 本地文件走默认顺序。"""
    p = str(provider or "").strip().lower()
    if p not in PROVIDER_ORDER:
        return list(PROVIDER_ORDER)
    return [p] + [x for x in PROVIDER_ORDER if x != p]


def _split_artists(s):
    """「A / B、C & D」→ ["A", "B", "C", "D"]。"""
    return [a.strip() for a in re.split(r"\s*[/、,，&＆]\s*", _artists_text(s)) if a.strip()]


def _artist_match(want, got):
    """歌手是否对得上：规范化后，任一位「想要」的歌手和候选任一位相同 / 互相包含。"""
    wl = [_norm(a) for a in _split_artists(want) if _norm(a)]
    gl = [_norm(a) for a in _split_artists(got) if _norm(a)]
    if not wl or not gl:
        return False
    for w in wl:
        for g in gl:
            if w == g or w in g or g in w:
                return True
    return False


def _dur_sec(v):
    """候选时长统一成秒：网易云接口给毫秒（>10000），QQ / 酷狗给秒。"""
    try:
        f = float(v or 0)
    except (TypeError, ValueError):
        return 0.0
    if f <= 0:
        return 0.0
    return f / 1000.0 if f > 10000 else f


def _dur_ok(cand_sec, dur_sec):
    """候选时长和音频时长是否对得上（±max(8s, 4%)）；任一方未知时不当否决项。"""
    if not dur_sec or dur_sec <= 0 or not cand_sec or cand_sec <= 0:
        return True
    return abs(cand_sec - dur_sec) <= max(8.0, dur_sec * 0.04)


def _cand_tier(s, title, artist, dur=0.0):
    """候选可信度分级（越小越可信；只有 0/1/2 会被采用）。

    0 同名 + 歌手对得上 + 时长对得上（或时长未知）
    1 同名 + 歌手对得上，但时长对不上（可能音频时长读不到 / 候选时长标注不准）
    2 同名 + 候选没写歌手 + 时长对得上（歌曲无歌手标签时靠时长认）
    3 同名，但歌手对不上（别人的版本 / 翻唱，如《花海》的「中孝介」日文版、「全网找歌君」翻唱）
    4 不同名，只是歌手对得上
    5 其余
    """
    nt, na = _norm(title), _norm(artist)
    sn = _norm(s.get("name") or "")
    same = bool(nt) and sn == nt
    sa = _artists_text(s.get("artists"))
    if not sa.strip():
        a_state = "unknown"
    elif not na or _artist_match(artist, sa):
        a_state = "ok"
    else:
        a_state = "bad"
    d_ok = _dur_ok(_dur_sec(s.get("duration")), dur)
    if same:
        if a_state == "ok" and d_ok:
            return 0
        if a_state == "ok":
            return 1
        if a_state == "unknown" and d_ok:
            return 2
        return 3
    if a_state == "ok" and na:
        return 4
    return 5


def _rank_candidates(songs, title, artist, dur=0.0):
    """候选排序：先按可信度分级（_cand_tier），同级的按时长和音频的差从小到大。"""
    scored = []
    for i, s in enumerate(songs or []):
        t = _cand_tier(s, title, artist, dur)
        cs = _dur_sec(s.get("duration"))
        diff = abs(cs - dur) if (dur and dur > 0 and cs > 0) else 0.0
        scored.append((t, diff, i, s))
    scored.sort(key=lambda x: (x[0], x[1], x[2]))
    return [s for _, _, _, s in scored]


# 并发抓歌词（2026-12-23）：以前单线程串行 + 全量重抓，533 首要 8 分半。
# 现在每个工作线程各自持有一组 source 实例（requests.Session 不跨线程共用），
# 缓存读写用 LyricsCache._lock 保护；线程数默认 6，可用环境变量 NR_LYRICS_WORKERS 覆盖。
_SOURCE_LOCAL = threading.local()
LYRICS_WORKERS = 6


def _source_for_provider(provider):
    """按音源拿一个 source 实例（公开接口匿名调用，不用登录；同一线程同一音源只建一个 Session）。

    三家的歌词接口匿名都能调（酷狗 krcs/lyrics、QQ fcg_query_lyric、网易云 song/lyric）。
    """
    cache = getattr(_SOURCE_LOCAL, "sources", None)
    if cache is None:
        cache = {}
        _SOURCE_LOCAL.sources = cache
    if provider in cache:
        return cache[provider]
    src = None
    try:
        from nr.sources import get_source
        src = get_source(provider, "")
    except Exception:
        src = None
    cache[provider] = src
    return src


def _fetch_lyrics_from_source(src, title, artist, dur=0.0):
    """用某个音源的 search()/lyric() 搜歌 + 取 LRC，返回 (rows, tried_ok)。

    候选按 _cand_tier 分级取 tier 0/1/2：同名 + 歌手对得上（时长尽量对得上）优先；
    候选没写歌手时，要「同名 + 时长对得上」才认；同名但歌手对不上的（别人的版本 / 翻唱）
    一律不取（以前只按歌名排序，《花海》就拿到了网易云 251s「全网找歌君」翻唱版的错词）。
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
    ranked = _rank_candidates(songs, title, artist, dur)
    cand = []
    for s in ranked[:8]:
        t = _cand_tier(s, title, artist, dur)
        if t <= 2:
            cand.append((t, s))
    tried_ok = False
    for tiers in ((0, 1), (2,)):
        for t, s in cand:
            if t not in tiers:
                continue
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
            rows = parse_lrc(lrc, title, artist)
            if rows:
                return _attach_same_source_timed(src, sid, rows), True
    return [], tried_ok


def _attach_same_source_timed(src, sid, rows):
    """同一音源、同一个 id 的逐字歌词给 rows 附句尾（YRC / KRC 都是同一份歌词的逐字版）：
      · 网易云：同 sid 的 YRC（有版本偏移时 _estimate_off 会对齐）；
      · 酷狗：同候选（id+accesskey）的 KRC（和 LRC 行 100% 对齐）；
      · QQ 音乐：没有（lyric_timed 默认返回 []）。
    取不到 / 异常 / 对不上 -> rows 原样（end=0），不影响主流程。"""
    fn = getattr(src, "lyric_timed", None)
    if not callable(fn):
        return rows
    try:
        timed = fn(sid) or []
    except Exception:
        timed = []
    if not timed:
        return rows
    return attach_timed_ends(rows, timed)


def _fetch_lyrics_from_provider(provider, title, artist, dur=0.0):
    """从指定音源找歌词。返回 (rows, tried_ok)。"""
    src = _source_for_provider(provider)
    if src is None:
        return [], False
    return _fetch_lyrics_from_source(src, title, artist, dur)


def _cand_alt_score(s, title, artist, dur=0.0):
    """同名「其他版本」候选的合适度（越小越合适；_cand_tier == 3 才用）。

    排序键：(时长差, 候选是否写了歌手)。时长对得上 = 最可能是同一首歌的另一份
    歌词（不同歌手标注 / 合唱版 / 翻唱版）；时长未知的排最后（不冒险）；没写歌手
    的排在有歌手标注的后面（信息少，更可能是杂项）。
    """
    cs = _dur_sec(s.get("duration"))
    if dur and dur > 0 and cs > 0:
        diff = abs(cs - dur)
    else:
        diff = 10 ** 6
    a_state = _artists_text(s.get("artists")).strip()
    return (diff, 0 if a_state else 1)


def _fetch_alt_from_source(src, title, artist, dur=0.0, src_provider=""):
    """主路径（tier 0/1/2）全都没歌词时，找「同名其他版本」里最合适的歌词补库。

    只在 _cand_tier == 3（同名、但歌手对不上 / 候选没写歌手且时长对不上）里挑：
      · 要求歌名规范化后完全相同（不要「名字包含」的近似歌，那些多半不是同一首）；
      · 按时长差从小到大排（时长越接近越可能是同一首歌的另一种标注），时长未知排最后；
      · 候选没写歌手的排在有歌手标注的后面（信息少、更可能是杂项）；
      · 取前 3 个候选逐个试 lyric()，第一个解析出非空歌词的就用。
    返回 (rows, alt_info) 或 ([], None)；alt_info = {"name","artists","dur","diff","provider"}，
    diff = -1.0 表示音频时长未知（没法比较）。
    """
    q = (title + " " + artist).strip()
    try:
        songs = src.search(q, page=1, limit=8) or []
    except Exception:
        return [], None
    cands = []
    for i, s in enumerate(songs):
        if _cand_tier(s, title, artist, dur) != 3:
            continue
        # 只接受「歌名完全一样」的版本（规范化后）；tier 3 里也可能混入近似名
        if _norm(s.get("name") or "") != _norm(title):
            continue
        sc = _cand_alt_score(s, title, artist, dur)
        cands.append((sc[0], sc[1], i, s))
    if not cands:
        return [], None
    cands.sort(key=lambda x: (x[0], x[1], x[2]))
    best = None
    for diff, no_artist, _i, s in cands[:3]:
        sid = s.get("id")
        if not sid:
            continue
        try:
            lrc = src.lyric(sid)
        except Exception:
            continue
        if lrc is None:
            continue
        rows = parse_lrc(lrc, title, artist)
        if not rows:
            continue
        info = {
            "name": str(s.get("name") or ""),
            "artists": _artists_text(s.get("artists")),
            "dur": round(_dur_sec(s.get("duration")), 1),
            "diff": round(diff, 1) if diff < 10 ** 5 else -1.0,
            "provider": src_provider,
        }
        best = (rows, info)
        break
    if not best:
        return [], None
    rows, info = best
    if (src_provider or "") == "netease":
        rows = _fill_ends_cross_kugou(rows, title, artist, dur)
    return rows, info


def fetch_lyrics(session, title, artist, provider="netease", dur=0.0, allow_alt=True):
    """返回 (rows, ok, alt)。

    ok=False 表示搜索/请求失败（不写缓存，下次重试）。
    顺序：歌曲来源音源优先（provider：netease / qq / kugou），找不到 / 没歌词时
    其它两家依次兜底。候选必须「同名 + 歌手对得上」（或时长对得上）——
    单纯同名的同名翻唱不再采用（网易云搜不到周杰伦官方版时曾拿「全网找歌君」翻唱版凑数）。
    任何一家「接口通了、只是没歌词」都算 ok=True（写空缓存，避免每次重跑都重复搜）；
    只有全都没连上才 ok=False。
    allow_alt=True：三家主路径都没找到时，再找「同名其他版本」里最合适的歌词补库，
    并在 alt 里带回版本信息（调用方负责提示「歌词来自其他版本，可能有差异」）。
    allow_alt=False：不降级（返回的空结果就是真空，用于「重抓歌词」想强制重跑主路径时）。
    alt=None 表示不是降级来的；alt={"name","artists","dur","diff","provider"} 表示来自其他版本。
    session 参数保留只为兼容老调用，现在内部按音源各自建 source 实例。
    """
    tried_ok = False
    for prov in _provider_order(provider):
        rows, ok = _fetch_lyrics_from_provider(prov, title, artist, dur)
        if rows:
            if prov == "netease":
                rows = _fill_ends_cross_kugou(rows, title, artist, dur)
            return rows, True, None
        tried_ok = tried_ok or ok
    if allow_alt:
        # 主路径（三家）全都没有可信歌词 → 找同名其他版本里最合适的补库（标注差异）
        for prov in _provider_order(provider):
            src = _source_for_provider(prov)
            if src is None:
                continue
            rows, alt = _fetch_alt_from_source(src, title, artist, dur, prov)
            if rows and alt:
                return rows, True, alt
    return [], tried_ok, None


def _fill_ends_cross_kugou(rows, title, artist, dur=0.0):
    """网易云歌词缺句尾时，拿酷狗的 KRC（逐字）跨源补（带门控，见 _attach_cross_timed）。
    网易云没 YRC 的歌不少（30 首里 11 首）；其中有 KRC 的同名同歌手酷狗歌能补上一部分。
    版本对不上的（赤伶整首偏 4s）过不了门控自动放弃。"""
    try:
        ok_need, _total = _grants_cross_timed(rows)
        if not ok_need:
            return rows
        src = _source_for_provider("kugou")
        if src is None:
            return rows
        q = (title + " " + artist).strip()
        songs = src.search(q, page=1, limit=8) or []
        ranked = _rank_candidates(songs, title, artist, dur)
        for s in ranked[:8]:
            if _cand_tier(s, title, artist, dur) > 2:
                continue
            sid = s.get("id")
            if not sid:
                continue
            try:
                timed = src.lyric_timed(sid) or []
            except Exception:
                timed = []
            if not timed:
                continue
            filled = _attach_cross_timed(rows, timed)
            if filled is not None:
                return filled
    except Exception:
        pass
    return rows


def _cache_entry_ok(ent, provider, dur=0.0):
    """缓存条目还能不能用：版本对、来源音源对、音频时长没变（旧版裸数组一律不认）。"""
    if not isinstance(ent, dict):
        return False
    if ent.get("v") != LYRIC_CACHE_VER or str(ent.get("src") or "") != str(provider or ""):
        return False
    try:
        cd = float(ent.get("dur") or 0.0)
    except (TypeError, ValueError):
        cd = 0.0
    if dur and dur > 0 and cd > 0 and not _dur_ok(cd, dur):
        return False
    return isinstance(ent.get("rows"), list)


def get_lyrics_ex(session, cache, title, artist, provider="netease", dur=0.0, allow_alt=True):
    """同 get_lyrics，但把「降级信息」也带回来：返回 (rows, alt, known)。

    rows: 歌词行列表（可能为空）
    alt: None 或 {"name","artists","dur","diff","provider"}（歌词来自同名其他版本，可能有差异）
    known: True = 这首已经有结论（命中缓存 / 接口通了但就是没歌词），下次重跑不用再搜；
           False = 获取失败（网络等），不写缓存、下次重试
    """
    key = cache_key(artist, title, provider)
    ent = cache.data.get(key)
    if _cache_entry_ok(ent, provider, dur):
        alt = ent.get("alt") if isinstance(ent, dict) else None
        return ent["rows"], (alt if isinstance(alt, dict) else None), True
    rows, ok, alt = fetch_lyrics(session, title, artist, provider, dur, allow_alt=allow_alt)
    if ok:
        entry = {
            "v": LYRIC_CACHE_VER,
            "src": str(provider or "netease"),
            "dur": round(float(dur or 0.0), 2),
            "ts": int(time.time()),
            "rows": rows,
        }
        if alt:
            entry["alt"] = alt
        cache.put(key, entry)
        return rows, alt, True
    return [], None, False


def get_lyrics(session, cache, title, artist, provider="netease", dur=0.0):
    """取歌词：命中「同音源 + 同时长 + 当前版本」的缓存直接用，否则按来源音源重新抓并写缓存。"""
    rows, _alt, _known = get_lyrics_ex(session, cache, title, artist, provider, dur, allow_alt=True)
    return rows


# ---- 手动补歌词（2026-12-23）----
# 面板「暂无歌词的歌曲」弹窗里点「补歌词…」导入的 .lrc 存在这里；
# 也可以自己把 .lrc / .txt 丢进来，文件名用「歌名 - 歌手.lrc」或「歌名.lrc」。
# 优先级最高：同一首歌有手动歌词时，不再走缓存 / 联网搜索，直接用文件里的时间轴。
MANUAL_DIR = os.path.join(HERE, "lyrics_manual")
MANUAL_EXTS = (".lrc", ".txt")
_MANUAL_BAD = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')


def manual_filename(title, artist=""):
    """手动歌词文件名：「歌名 - 歌手.lrc」（去掉 Windows 文件名非法字符）。"""
    def clean(s):
        s = _MANUAL_BAD.sub("_", str(s or "")).strip().strip(". ")
        return s[:80].strip()
    t = clean(title) or strip_id(title, artist)
    a = clean(artist)
    return "%s - %s.lrc" % (t, a) if a else "%s.lrc" % t


def save_manual_lyrics(title, artist, text, manual_dir=None):
    """保存一首歌的手动歌词（UTF-8 LRC 文本，要有 [mm:ss] 时间标签）。

    成功返回 {"path", "name", "lines"}；解析不出时间轴抛 ValueError（人话给面板弹窗）。
    """
    title = str(title or "").strip()
    artist = str(artist or "").strip()
    if not title:
        raise ValueError("缺少歌名，无法保存手动歌词")
    text = str(text or "").replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    rows = parse_lrc(text, title, artist)
    if not rows:
        raise ValueError("没识别到歌词时间轴：请选带 [00:12.34] 时间标签的 LRC 歌词文件")
    d = manual_dir or MANUAL_DIR
    os.makedirs(d, exist_ok=True)
    name = manual_filename(title, artist)
    fp = os.path.join(d, name)
    tmp = _tmp_for(fp)
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text.strip() + "\n")
    _replace_retry(tmp, fp)
    return {"path": fp, "name": name, "lines": len(rows)}


def load_manual_lyrics(manual_dir=None):
    """扫描手动歌词目录 → {规范化歌名: [(文件名里的歌手, rows), ...]}。"""
    out = {}
    d = manual_dir or MANUAL_DIR
    try:
        names = sorted(os.listdir(d))
    except OSError:
        return out
    for fn in names:
        if os.path.splitext(fn)[1].lower() not in MANUAL_EXTS:
            continue
        title_f, artist_f = split_song_name(os.path.splitext(fn)[0])
        try:
            with open(os.path.join(d, fn), "r", encoding="utf-8-sig", errors="replace") as f:
                text = f.read()
        except OSError:
            continue
        rows = parse_lrc(text, title_f, artist_f)
        if not rows:
            continue
        nt = _norm(title_f)
        if nt:
            out.setdefault(nt, []).append((artist_f, rows))
    return out


def match_manual_lyrics(index, title, artist):
    """按歌名 + 歌手在手动歌词索引里找：歌手写了的要能对上（任一歌手相同 / 互相包含），
    只有歌名（没写歌手）的文件作为兜底。找不到返回 None。"""
    lst = (index or {}).get(_norm(title))
    if not lst:
        return None
    na = _norm(artist)
    if na:
        for af, rows in lst:
            if (af or "").strip() and _artist_match(artist, af):
                return rows
    for af, rows in lst:
        if not (af or "").strip():
            return rows
    return None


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
from nr.song_name import split_song_name, strip_audio_ext  # noqa: E402


def read_song_meta(path, fname):
    """返回 (tag_title, tag_artist, file_title, file_artist)。

    文件名规则：sync_radio.track_filename 产出 `歌名 - 歌手.ext`；
    但玩家自己放的文件可能是任意命名，交给 split_song_name 兜。
    标签优先 —— 玩家自己加的歌通常带完整 ID3 标签，那比文件名准得多。
    2026-12-23：存量歌名 / 标签尾部带音频扩展名（酷狗云歌单行 name 自带 .mp3 的历史错误写法，
    ID3 TIT2 = 「白日梦醒.mp3」）→ 读出来统一 strip_audio_ext，歌词按干净歌名去搜。
    """
    stem = os.path.splitext(fname)[0]
    ft, fa = split_song_name(stem)
    tt, ta = read_song_tags(path)
    return strip_audio_ext(tt), ta, strip_audio_ext(ft), fa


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


def line_png_width(w):
    """单行小图的画布像素宽（与 netease_lyrics.luau 的 w_px 公式严格一致）。

    注意先按 round(w, 1) 取 1 位小数再 ceil —— 写入 lines 打包字符串的就是 %.1f，
    Luau 侧用 math.ceil(cur[3]) + 24 能算出完全相同的整数像素宽。
    """
    w1 = round(float(w or 0.0), 1)
    return min(STRIP_W, max(LINE_STRIP_MIN_W, int(math.ceil(w1)) + LINE_STRIP_PAD_X))


def build_strip(script_dir, artist, title, rows, stats=None, layout="line"):
    """把一首歌的歌词渲染成 PNG（<script_dir>/lyrics/），返回给数据模块用的版式信息。

    默认 layout="line"（省显存单行小图，2026-12-25）：
      · 每行一张 W_i × LINE_H 的透明小图（W_i≈文字宽+24），单张进显存约 0.1~0.3 MB，
        替代旧版 1560×3536（单张约 21 MB 显存）整页大图，解决长时间听歌 VISE 图片缓存吃显存。
      · 文字仍按右对齐画在 x = W_i - STRIP_RIGHT_PAD、垂直居中 LINE_H//2 —— 与旧页图完全同一字体/描边/行高，
        Luau 只需把图片右缘放在原 cur_edge + 12*ds 处即可让文字落在原屏幕坐标。
      · 返回的 pages = ["lyrics/<sid>"] 存的是「单行文件前缀」，索引头带 line_strips = 1 供脚本识别。
    layout="page" 保留旧整页画法（用于离线像素对齐测试；旧库由 Luau 双兼容兜底显示）。

    rows: [[t, text], ...]（已按时间排序，可能含空串行=间奏）。rows 为空 → 渲染「这首歌暂无歌词」占位行。
    图片文件名带内容与版式指纹：内容与版式都没变且文件已存在时不重画（直接复用）。
    """
    font = _pil_font()
    nol = not rows
    texts = [MSG_NOLYRIC] if nol else [str(r[1] if len(r) > 1 else "") for r in rows]
    tag = "line_strips_v1" if layout == "line" else "page_v1"
    sig = hashlib.sha1((json.dumps(texts, ensure_ascii=False) + "|" + tag).encode("utf-8")).hexdigest()[:8]
    sid = "%s_%s" % (strip_id(artist, title), sig)
    out_dir = os.path.join(script_dir, "lyrics")
    os.makedirs(out_dir, exist_ok=True)
    measure = ImageDraw.Draw(Image.new("RGBA", (8, 8), (0, 0, 0, 0))) if Image is not None else None
    widths = {}
    for i, text in enumerate(texts):
        if text:
            w = measure.textlength(text, font=font) if (measure is not None and font is not None) else 0.0
            widths[i] = float(w)

    if layout == "line":
        pages = ["lyrics/%s" % sid]          # 单行模式下 pages[1] 存前缀，Luau 拼 "_l<row>.png"
        line_rels = ["lyrics/%s_l%d.png" % (sid, i) for i in range(len(texts))]
        reuse = all(os.path.exists(os.path.join(script_dir, rel.replace("/", os.sep))) for rel in line_rels)
        if not reuse:
            for i, text in enumerate(texts):
                fp = os.path.join(script_dir, line_rels[i].replace("/", os.sep))
                if Image is not None:
                    w_img = line_png_width(widths.get(i, 0.0))
                    img = Image.new("RGBA", (w_img, LINE_H), (0, 0, 0, 0))
                    dr = ImageDraw.Draw(img)
                    if text and font is not None:
                        dr.text((w_img - STRIP_RIGHT_PAD, LINE_H // 2), text, font=font, anchor="rm",
                                fill=(255, 255, 255, 255), stroke_width=STROKE_W, stroke_fill=(0, 0, 0, 195))
                    tmp = _tmp_for(fp)
                    img.save(tmp, "PNG", compress_level=6)
                    _replace_retry(tmp, fp)
                else:
                    open(fp, "wb").close()
            if stats is not None:
                stats["rendered"] = stats.get("rendered", 0) + len(texts)
        elif stats is not None:
            stats["reused"] = stats.get("reused", 0) + len(texts)
    else:
        page_count = max(1, (len(texts) + ROWS_PER_PAGE - 1) // ROWS_PER_PAGE)
        pages = [("lyrics/%s_p%d.png" % (sid, p)) for p in range(page_count)]
        reuse = all(os.path.exists(os.path.join(script_dir, rel.replace("/", os.sep))) for rel in pages)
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
                if dr is not None and font is not None and text:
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
        info_lines = [{"t": 0.0, "r": 0, "w": round(widths.get(0, 0.0), 1), "e": 0.0}]
    else:
        info_lines = [{"t": float(r[0]), "r": i, "w": round(widths.get(i, 0.0), 1),
                       "e": round(_row_end(r), 2)}
                      for i, r in enumerate(rows)]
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


def used_png_names(info):
    """返回 build_strip 结果实际对应/引用的 PNG 文件名集合（basename）。

    ⚠ 单行模式的 pages 存的是前缀（lyrics/<sid>，不带 .png），真实文件是
    lyrics/<sid>_l<row>.png；页图模式的 pages 就直接是 .png。
    收尾清理旧图时只能用本集合比对，不能只把 pages 的 basename 塞进去，
    否则会把刚生成的单行小图全部当成旧图删光（v2.5.3 起的线上空歌词 bug）。
    """
    out = set()
    if not isinstance(info, dict):
        return out
    for p in info.get("pages") or []:
        b = os.path.basename(str(p))
        if not b:
            continue
        if b.lower().endswith(".png"):
            out.add(b)
        else:
            for ln in info.get("lines") or []:
                try:
                    out.add("%s_l%d.png" % (b, int(ln.get("r", 0))))
                except (TypeError, ValueError, AttributeError):
                    pass
    return out


def prune_unused_png(lyr_dir, used_png):
    """删除歌词目录里未被本次歌词库引用的旧 PNG 和残留 .tmp，返回删掉的 PNG 张数。"""
    pruned = 0
    if not os.path.isdir(lyr_dir):
        return pruned
    used = used_png or set()
    for fn in os.listdir(lyr_dir):
        if fn.lower().endswith(".png") and fn not in used:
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
    return pruned


# ---------------------------------------------------------------------- 库模块（全歌打包）
LIB_SHARD_SIZE = 120          # 每片多少首（约 100KB；分片按需 require，单模块不超 VISE 上限、也不占太多 VM 内存）
LIB_SHARD_PREFIX = "netease_lyrics_s"


def _lines_pack(lines):
    """把一首歌的 lines 压成一个字符串（"t,row,w,e;t,row,w,e;..."）—— 不再生成几万个小表。
    e = 句尾秒（逐字歌词才有；没有就只写 "t,row,w" 三段，老脚本 / 老数据都认）。"""
    out = []
    for ln in lines:
        e = float(ln.get("e") or 0.0)
        if e > float(ln["t"]) + 0.05:
            out.append("%.2f,%d,%.1f,%.2f" % (ln["t"], ln["r"], ln["w"], e))
        else:
            out.append("%.2f,%d,%.1f" % (ln["t"], ln["r"], ln["w"]))
    return ";".join(out)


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
        "  line_strips = 1, strip_w = %d, strip_h = %d, line_h = %d, rows_per_page = %d, text_right = %d," % (
            STRIP_W, LINE_H, LINE_H, ROWS_PER_PAGE, TEXT_RIGHT),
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


def _state_providers(root):
    """读 <runner>.radio_state.json -> {文件名: 音源}（纯数字=网易云，qq:=QQ，kg:=酷狗，file:=本地）。"""
    out = {}
    try:
        with open(os.path.join(root, ".radio_state.json"), "r", encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        return out
    tracks = d.get("tracks") if isinstance(d, dict) else None
    if not isinstance(tracks, dict):
        return out
    for key, it in tracks.items():
        if not isinstance(it, dict):
            continue
        fn = str(it.get("file") or "")
        if not fn:
            continue
        k = str(key or "")
        if k.startswith("qq:"):
            prov = "qq"
        elif k.startswith("kg:"):
            prov = "kugou"
        elif k.startswith("file:"):
            prov = "local"
        else:
            prov = "netease"
        out[fn] = prov
    return out


def scan_pool(root, quiet=False):
    """读 runner 音乐目录，返回歌曲列表（去重后的 dict 列表）。

    每项: {title, artist（查歌词用，标签优先、没标签用文件名）, tt, ta, ft, fa, dur, provider}
    tt/ta = 音频标签里的歌名/歌手（游戏轮盘原生读到的就是它们）；ft/fa = 文件名拆出来的；
    dur = 音频时长（秒），给歌词脚本判断「离开期间歌会不会播完」用；
    provider = 这首歌从哪个音源导入（读 .radio_state.json 的 key 前缀；读不到为空）。
    """
    music_dir = os.path.join(root, "plugins", "gta6-custom-radio", "music")
    if not os.path.isdir(music_dir):
        return []
    prov_map = _state_providers(root)   # 文件名 -> 来源音源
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
                          "dur": read_song_duration(path), "files": [fn],
                          "provider": prov_map.get(fn, "")}
        else:
            if fn not in songs[key]["files"]:
                songs[key]["files"].append(fn)
            if not songs[key].get("provider") and prov_map.get(fn):
                songs[key]["provider"] = prov_map.get(fn)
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


def pregen(runner_roots, quiet=False, refetch=None, workers=None):
    """对每个 runner 生成 lyrics PNG + 歌词库索引/分片（netease_lyrics_index.luau + netease_lyrics_sNN.luau）。返回汇总 dict。

    workers: 并发抓歌词的线程数（默认 NR_LYRICS_WORKERS 环境变量，否则 LYRICS_WORKERS=6；1 = 老的单线程）。
             只有「缓存没命中要联网搜」的歌才耗时，缓存命中的歌并发下几乎瞬间完成；
             逐首打印行改按「完成顺序」输出，序号仍是 [已完成/总数]。
    quiet=True 不逐首打印进度（但「未找到歌词 / 歌词来自其他版本 / 这次没放进歌词库」三张清单
    和 main 的最后一行汇总照常打印）。
    返回 dict 额外带每首结果：
      results: [{"root","title","artist","provider","state","lines","neff","alt"}]，
               state ∈ lyric（有歌词）/ alt（歌词来自同名其他版本，可能有差异）/ none（确认无歌词）/
                       fail（接口获取失败，下次重试）/ skip（这次没放进歌词库）
      missing: 确认无歌词的歌（已用「暂无歌词」占位放进歌词库；游戏里显示占位）
      alt:     歌词来自同名其他版本（可能有差异）的清单
      skipped: 这次没放进歌词库的歌（获取失败，下次预生成重试）
      pool:    扫到的歌曲总数（去重后 = 面板歌曲池页的数；和 songs 的差 = 没进歌词库的 skipped）
    refetch: 关键词列表，命中这些关键词的歌会先清缓存再重新抓歌词；传 ["*"] 清全部。"""
    runner_roots = [os.path.abspath(r) for r in runner_roots]
    session = make_session()
    cache = LyricsCache()
    if refetch:
        _clear_cache_entries(cache, refetch, quiet=quiet)
    stats = {"rendered": 0, "reused": 0}
    summary = []

    # 先收集所有 runner 的歌（同一首歌可能在多个 runner 里；不同来源音源各算一份）
    plans = []
    all_keys = {}
    for root in runner_roots:
        pool = scan_pool(root, quiet=quiet)
        cut_n = song_max_chars_from_runner(root)
        plans.append((root, pool, cut_n))
        for s in pool:
            k = (s["title"], s["artist"], s.get("provider") or "")
            if k not in all_keys:
                all_keys[k] = float(s.get("dur") or 0.0)
            elif not all_keys[k] and s.get("dur"):
                all_keys[k] = float(s.get("dur") or 0.0)

    # 取歌词（缓存/在线），每首只取一次；来源音源决定去哪个音源找
    lyrics = {}
    found = 0
    missing = []      # 确认无歌词 / 获取失败（游戏里显示「暂无歌词」占位）
    alt_list = []     # 主路径没找到，歌词来自同名其他版本（可能有差异）
    results = []
    items = sorted(all_keys.keys())
    n_items = len(items)
    # 手动补的歌词优先级最高（不读缓存、不联网）
    manual_idx = load_manual_lyrics()
    manual_map = {}
    for it in items:
        mrows = match_manual_lyrics(manual_idx, it[0], it[1])
        if mrows:
            manual_map[it] = mrows
    try:
        n_workers = int(workers) if workers else int(os.environ.get("NR_LYRICS_WORKERS", "") or LYRICS_WORKERS)
    except (TypeError, ValueError):
        n_workers = LYRICS_WORKERS
    n_workers = max(1, min(n_workers, 16))
    done = [0]

    def take(item, rows, alt, known):
        """记录单首结果 + 打一行进度（只在主线程调用；序号 = 已完成首数/总数）。"""
        nonlocal found
        title, artist, provider = item
        rows = rows or []
        lyrics[item] = (rows, known, alt)
        if rows:
            found += 1
        if rows and alt:
            state = "alt"
            alt_list.append({"title": title, "artist": artist, "provider": provider, "alt": alt})
        elif rows:
            state = "lyric"
        elif known:
            state = "none"
            missing.append({"title": title, "artist": artist, "provider": provider, "why": "全网未找到歌词"})
        else:
            state = "fail"
            # 获取失败（网络 / 接口）：这次不放歌词库，进 plans 循环里的 skipped，下次预生成再试
        neff = _timed_effective(rows) if rows else 0
        results.append({"root": "", "title": title, "artist": artist, "provider": provider,
                        "state": state, "lines": len(rows), "neff": neff, "alt": alt})
        done[0] += 1
        if not quiet:
            if rows:
                msg = ("%d 行" % len(rows)) + (("，%d 行带句尾" % neff) if neff else "")
                if item in manual_map:
                    msg = "手动补歌词，" + msg
                if alt:
                    d = alt.get("diff")
                    dtxt = ("时长差 %.0fs" % d) if (d is not None and d >= 0) else "时长未知"
                    msg += " [警告] 主路径没找到，歌词来自同名其他版本：%s - %s（%s，%s），可能有差异" % (
                        alt.get("artists") or "?", alt.get("name") or "?",
                        PROVIDER_LABEL.get(alt.get("provider"), alt.get("provider") or "?"), dtxt)
            else:
                msg = "无歌词（游戏里显示「暂无歌词」）" if known else "获取失败（下次重试）"
            print("[%3d/%d] %s | %s - %s : %s" % (
                done[0], n_items, PROVIDER_LABEL.get(provider, provider or "?"), artist or "?", title, msg),
                flush=True)

    def work(item):
        """抓一首（线程池里跑）：网络异常吞掉当「获取失败」，不让单个异常拖垮整批。"""
        if item in manual_map:
            return item, manual_map[item], None, True
        title, artist, provider = item
        dur = all_keys[item]
        try:
            rows, alt, known = get_lyrics_ex(session, cache, title, artist, provider, dur, allow_alt=True)
        except Exception:
            rows, alt, known = [], None, False
        return item, rows, alt, known

    if n_workers > 1 and n_items > 1:
        with ThreadPoolExecutor(max_workers=n_workers, thread_name_prefix="lyrics") as ex:
            futs = [ex.submit(work, it) for it in items]
            for fut in as_completed(futs):
                take(*fut.result())
    else:
        for it in items:
            take(*work(it))

    total_songs = 0
    with_lyrics = 0
    skipped = []      # 这次没放进歌词库的（获取失败，下次重试）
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
            prov = s.get("provider") or ""
            rows, known, alt = lyrics.get((title, artist, prov), ([], False, None))
            if not rows and not known:
                skipped.append({"title": title, "artist": artist, "provider": prov, "why": "歌词获取失败（下次重试）"})
                results.append({"root": root, "title": title, "artist": artist, "provider": prov,
                                "state": "skip", "lines": 0, "neff": 0, "alt": None})
                if not quiet:
                    print("  [跳过] %s - %s（歌词获取失败，下次预生成再试）" % (artist or "?", title))
                continue  # 歌词获取失败（网络等）：这次先不放，下次预生成再试
            info = build_strip(script_dir, artist, title, rows or [], stats=stats)
            info["dur"] = float(s.get("dur") or 0.0)
            entries.append(info)
            idx = len(entries)  # Lua 数组从 1 开始
            used_png |= used_png_names(info)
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
            for r in reversed(results):
                if r["root"] == "" and r["title"] == title and r["artist"] == artist and r["provider"] == prov:
                    r["root"] = root
                    break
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
        # 清掉不再被引用的旧 PNG（used_png 已含单行模式 pages 前缀展开的 _l<row>.png）
        lyr_dir = os.path.join(script_dir, "lyrics")
        pruned = prune_unused_png(lyr_dir, used_png)
        total_songs += song_n
        with_lyrics += song_lyric
        summary.append((root, song_n, song_lyric, len(used_png), size, pruned, len(index)))
        if not quiet:
            print("  -> %s : 歌词库 %d 首（%d 首有歌词），图片 %d 张，library %.0f KB，清掉旧图 %d 张" % (
                root, song_n, song_lyric, len(used_png), size / 1024.0, pruned))
            lim = max_source_bytes(root)
            if max_part > lim:
                print("  [警告] 歌词库单片 %.0f KB 超过 VISE 单模块上限 %d KB（vise.ini [luau] max_source_bytes），"
                      "游戏里可能加载失败" % (max_part / 1024.0, lim // 1024))
    # 汇总清单：未找到歌词 / 歌词来自其他版本（可能有差异）/ 这次没放进歌词库的
    # —— 要显示在面板「任务输出」里（「每一首处理的结果都要显示在这边」），所以逐首打印出来，
    #    最后一行必须是汇总（sync_radio._run_lyrics_pregen 取最后一行当总结）。
    if alt_list:
        print("")
        print("[警告] 歌词来自同名其他版本（可能有差异）%d 首：" % len(alt_list))
        for x in alt_list:
            a = x.get("alt") or {}
            d = a.get("diff")
            dtxt = ("时长差 %.0fs" % d) if (d is not None and d >= 0) else "时长未知"
            print("   - %s - %s（原版 %s）→ 降级：%s - %s（%s，%s）" % (
                x.get("artist") or "?", x.get("title") or "?",
                PROVIDER_LABEL.get(x.get("provider"), x.get("provider") or "?"),
                a.get("artists") or "?", a.get("name") or "?",
                PROVIDER_LABEL.get(a.get("provider"), a.get("provider") or "?"), dtxt))
    if missing:
        print("")
        print("[提示] 未找到歌词 %d 首（游戏里显示「暂无歌词」占位）：" % len(missing))
        for x in missing:
            print("   - %s - %s（%s）" % (x.get("artist") or "?", x.get("title") or "?", x.get("why") or ""))
    if skipped:
        print("")
        print("[提示] 这次获取失败没放进歌词库 %d 首（下次预生成再试）：" % len(skipped))
        for x in skipped:
            print("   - %s - %s（%s）" % (x.get("artist") or "?", x.get("title") or "?", x.get("why") or ""))
    return {
        "pool": n_items,
        "songs": total_songs,
        "with_lyrics": with_lyrics,
        "rendered": stats["rendered"],
        "reused": stats["reused"],
        "summary": summary,
        "results": results,
        "missing": missing,
        "alt": alt_list,
        "skipped": skipped,
    }


def format_summary(res, elapsed=None):
    """最后一行汇总（面板「任务输出」的最后一行，也是 sync_radio 逐行透传的最后一行）。

    口径（2026-12-22 修「任务输出说 215 首歌、歌曲池却是 244 首」）：
      歌曲池 = 扫到的全部歌（去重后的条数，= 面板歌曲池页看到的数）；
      歌词库 = 真正写进 netease_lyrics_index.luau 的条数（有歌词 + 暂无歌词占位）；
      没进歌词库 = 获取失败、下次预生成再试（skipped）。
    """
    n_pool = int(res.get("pool") or 0)
    n_lib = int(res.get("songs") or 0)
    n_lyr = int(res.get("with_lyrics") or 0)
    n_nol = max(0, n_lib - n_lyr)
    nol_txt = ("，%d 首暂无歌词占位" % n_nol) if n_nol else ""
    if n_pool and n_pool > n_lib:
        tail = "预生成完成：歌曲池 %d 首 → 歌词库 %d 首（%d 首有歌词%s）" % (n_pool, n_lib, n_lyr, nol_txt)
    else:
        tail = "预生成完成：歌曲池 %d 首，歌词库 %d 首（%d 首有歌词%s）" % (n_pool or n_lib, n_lib, n_lyr, nol_txt)
    if res.get("skipped"):
        tail += "，%d 首获取失败没进歌词库（下次预生成再试）" % len(res["skipped"])
    if res.get("alt"):
        tail += "，%d 首歌词来自其他版本（可能有差异）" % len(res["alt"])
    if res.get("missing"):
        tail += "，%d 首未找到歌词（游戏里显示「暂无歌词」）" % len(res["missing"])
    tail += "；新渲染图片 %d 张，复用 %d 张" % (res.get("rendered", 0), res.get("reused", 0))
    if elapsed is not None:
        tail += "；用时 %.1f 秒" % elapsed
    return tail


def main():
    ap = argparse.ArgumentParser(description="网易云电台歌词预生成（PNG 长条 + 打包成 Luau 库模块）")
    ap.add_argument("--runner", action="append", default=[], help="runner 目录（可多次）")
    ap.add_argument("--quiet", action="store_true",
                    help="不逐首打印；仍会打「未找到 / 其他版本」清单和最后一行汇总（给面板任务输出用）")
    ap.add_argument("--refetch", action="append", default=[], metavar="关键词",
                    help="强制重新抓取：按歌名/歌手关键词清缓存后重抓（可多次）；传 * 清空全部缓存")
    ap.add_argument("--workers", type=int, default=0, metavar="N",
                    help="并发抓歌词的线程数（默认 %d，也可用环境变量 NR_LYRICS_WORKERS；1 = 单线程）" % LYRICS_WORKERS)
    args = ap.parse_args()

    roots = [os.path.abspath(x.strip('"')) for x in args.runner if x.strip()]
    if not roots:
        roots = discover_runners()
    if not roots:
        print("没找到 VODKA runner 目录（可以用 --runner 指定）")
        return 1
    if Image is None:
        print("[警告] 缺少 Pillow 组件，歌词图片画不出来：请到面板「工具」页点「一键安装 / 更新」补装（文字歌词不受影响）")
    if not _acquire_lock():
        print("已有另一个歌词预生成在运行，本次跳过（等它写完歌词库即可）")
        return 0
    t0 = time.time()
    res = pregen(roots, quiet=args.quiet, refetch=args.refetch, workers=args.workers or None)
    tail = format_summary(res, time.time() - t0)
    print(tail if args.quiet else ("\n" + tail), flush=True)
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
            print(" 原因：" + _human(lines[-1].strip(), "程序意外中断了"))
            loc = [l.strip() for l in lines if l.strip().startswith("File ")]
            if loc:
                print(" 位置：" + loc[-1])
        print()
        print(" 常见原因和办法：")
        print("   1) 网络不通 / 网易云接口暂时不可用 -> 稍后重试")
        print("   2) 缺 Python 库（pillow 等）      -> 面板 → 工具 → 点「一键安装 / 更新」补装")
        print("   3) 歌曲文件被占用 / 磁盘满        -> 关掉播放器再试")
        print()
        print(" 详细记录已写入 tools\\lyrics_pregen.log（面板「任务输出」页点「导出日志」也会带上）")
        print(" 歌词没生成不影响电台播放，只是游戏里看不到歌词；稍后再点一次「歌词预生成」即可重试。")
        print("=" * 60)
        print()
        try:
            input(" 按回车键关闭...")
        except Exception:
            pass
        sys.exit(1)

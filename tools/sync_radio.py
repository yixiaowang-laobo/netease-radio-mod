# -*- coding: utf-8 -*-
"""把账号歌单里的随机歌曲同步进游戏内「网易云电台」（v2.0 起支持三家音源）。

音源（全局单选一个，存在 runner 下 .radio_prefs.json 的 provider；默认 netease）：
  · netease 网易云音乐（沿用既有 nr/api.py；可扫码登录，也可复用本机 PC 客户端登录态）
  · qq      QQ 音乐（扫码登录 → musickey）
  · kugou   酷狗音乐（扫码登录 → token）
三家都走 tools/nr/sources/ 的统一接口（Source）。
当前音源永久取不到（VIP / 付费 / 无版权 / 不存在）时：先跳过并提示，再自动做一次「跨源兜底」——
只去「玩家已登录的其他平台」按「同名 + 歌手交集 + 时长接近」找同名同歌手的版本下载；
没登录其他平台就停在这一步并明确告知，记进 state["cross_pending"]，
玩家之后登录了其他平台再次同步时，会再自动跨源兜底一次（成功 / 失败都告知）。
（2026-12-22 用户要求；推翻了 2026-12-18「不做跨平台找源」的旧约定。）

游戏内电台 = VISE + GTA6 Custom Radio 插件（<runner>\\plugins\\gta6-custom-radio\\music）。
本脚本负责把账号歌单里随机挑的歌下载成 mp3/flac/m4a/ogg，写成「歌名 - 歌手.ext」并补齐标签，
游戏开着时它会几秒内自动发现新歌（不打断正在播的歌）。
（⚠ 2026-12-21：插件按**文件扩展名**挑解码器，扩展名必须和真实内容一致。Ogg Vorbis 存成
  .ogg 能播；Ogg Opus 插件不认、会被 skipped unreadable。下载后按文件头魔数嗅探真实格式、
  按实际扩展名落盘；历史错格式（如酷狗的「假 .m4a」）由 repair_bad_format_tracks 自动修正。）

状态 key：网易云保持纯数字（老 state 零迁移）；QQ 为 `qq:<songmid>`；酷狗为 `kg:<hash 小写>`。
这样同一个 state 文件里三家互不冲突，seen 也天然按源隔离。

目标目录：默认跟随 VODKA 启动器配置（%APPDATA%\\app.skuza.vodka\\launcher-config.json 的
paths.larpExe 所在目录）+ config.json 的 game_radio.music_dir；两个 runner 目录都装了本 mod 时
两边一起同步（同盘用硬链接不占双份空间）。

用法:
    python sync_radio.py                # 补满歌曲池（默认 30 首）
    python sync_radio.py --count 5      # 只新增 5 首
    python sync_radio.py --all          # 把所选歌单里的歌全部加入（不随机；上限不够自动扩容）
    python sync_radio.py --quiet        # 不输出到控制台（只写 sync_radio.log）
    python sync_radio.py --dry-run      # 只看会下载什么，不落盘
    python sync_radio.py --list         # 查看当前歌曲池
    python sync_radio.py --provider qq  # 切换音源（netease / qq / kugou）
    python sync_radio.py --login qq     # 扫码登录某个音源（不带值 = 当前 provider）
    python sync_radio.py --wipe         # 清空歌曲池（直接删本地音频文件，不保留 removed-music）
"""
import argparse
import hashlib
import json
import logging
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from nr import accounts as A  # noqa: E402
from nr import config as C  # noqa: E402
from nr import prefs as P  # noqa: E402
from nr.humanerr import human_err as _human  # noqa: E402
# 文件名拆分（歌名/歌手）只有一份真源，在 nr/song_name.py；lyrics_pregen.py 也 import 它
from nr.song_name import split_song_name, strip_audio_ext  # noqa: E402,F401
from nr.sources import (  # noqa: E402
    KIND_AUTH, KIND_LABEL, KIND_NETWORK, KIND_NOCOPYRIGHT, KIND_NOTFOUND,
    KIND_OTHER, KIND_RATELIMIT, KIND_RISK, KIND_VIP, PERMANENT_KINDS,
    PROVIDER_META, PROVIDERS, SourceError, err_kind, get_source, is_valid_provider,
    normalize_provider, open_source, provider_name,
)

STATE_NAME = ".radio_state.json"
STATE_SCHEMA = "nr.radio_state.v2"

# 并发同步（2026-12-23）：一首歌 = 取流（1~2 次接口）+ 下载音频（网络 I/O 为主）。
# 串行实测约 1.1 秒/首（938 首要 ~17 分钟）；多个线程各自独立音源实例并发取流+下载。
# 主线程仍独占 state / tracks / seen / 跨源兜底 / 日志落账；下载落盘时文件名与池子去重集合加锁。
# 线程数默认 SYNC_WORKERS（环境变量 NR_SYNC_WORKERS 或命令行 --workers 可调；1 = 老的单线程）。
SYNC_WORKERS = 4
_POOL_LOCK = threading.RLock()    # 保护 pool_files / pool_stems 与最终文件名判定（download_track）

# 2026-12-19：removed-music 设定整体取消 —— 删歌 / 清空歌曲池 / 缩池 / 换血都是直接删本地文件。

# 2026-12-21 修正：游戏内 Custom Radio 按「扩展名」选解码器，扩展名必须和真实内容一致。
#   · Ogg 容器 + Vorbis 编码 → 存成 .ogg 游戏能播（玩家实证：87 个假 .m4a 改名 .ogg 就出声了）；
#   · Ogg 容器 + Opus 编码 → 插件不认（radio.log: skipped unreadable file ...ogg）；
#   · 其他格式（mp3/flac/m4a/wav/aac/wma）按实际内容起名即可。
# 下载后统一用 sniff_audio_bytes() 按文件头魔数定真实格式，不再信音源给的 ext。
AUDIO_EXT_ALIASES = {"mp4": "m4a"}     # ftyp 容器：.mp4 / .m4a 视为同一类

# 状态文件的位置策略（踩过的坑，见 docs/工作流.md「歌曲池状态」一节）：
#   老做法把 sync_state.json 写在 tools\ 里（跟着**包**走）。
#   但发布包是按 git 打包的，而 .gitignore 明确排除了 sync_state.json，
#   于是玩家每装一个新版本（解压到新目录）状态就凭空消失 ——
#   adopt_existing_files() 把 music 里已有的歌全当「新发现的、玩家自己加的」
#   补登记成 adopted=True，而 adopted 被 retire_tracks 硬保护、永不退池。
#   结果：换血永久失效（提示「没有可退的网易云歌曲」）、pool_tracks 上限形同虚设。
#   实测 100 首全部中招，且 --unadopt 因判据缺陷判 0 首，玩家自己也没法救。
#
#   现在跟 upgrade.py 的 .mod_install.json 学：**状态写在 runner 目录**，
#   跟着游戏走、不跟着包走 —— 换包、删包、重装都不影响。
#   tools\sync_state.json 保留为「老版本遗留位置」，只用于一次性迁移读取。
LEGACY_STATE_PATH = os.path.join(C.APP_DIR, "sync_state.json")
STATE_PATH = LEGACY_STATE_PATH          # 运行期由 set_state_dir() 改写

AUDIO_EXTS = (".mp3", ".flac", ".m4a", ".ogg", ".wav", ".mp4", ".aac", ".wma")
_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')

# 采样读取字节数：Ogg 的编解码器标识（\x01vorbis / OpusHead）在第 2 个 Ogg 页里，
# 第一页头 27B + 段表 + 注释页可能隔开几 KB，读 4KB 足够覆盖，读不到时再按 64KB 兜底。
_HEAD_BYTES = 4096


def sniff_audio_bytes(head):
    """按文件头魔数判断音频结构的真实格式（不依赖扩展名）。

    返回：mp3 / flac / wav / m4a / ogg-vorbis / ogg-opus / wma / aac / unknown。
    对 Ogg 区分 ogg-vorbis 与 ogg-opus：游戏插件只认 Vorbis（插件字符串里有
    "vorbis"/"OpusTags" 嗅探，扩展名归一化对 ogg+vorbis→.ogg），Opus 会被
    skipped unreadable 跳过。判定顺序按优先级：
      · fLaC → flac
      · RIFF + WAVE → wav
      · OggS → 在头部找 \x01vorbis（或 "vorbis"）→ ogg-vorbis；找 "OpusHead" → ogg-opus；
        都没有时按 ogg-vorbis（Ogg 容器默认是 Vorbis，插件也会按 .ogg 接受）
      · 偏移 4 处 ftyp → m4a
      · 0x30 26 B2 75 8E 66 CF 11（ASF GUID）→ wma
      · ADTS AAC（0xFFF1/0xFFF9）→ aac
      · ID3 标签 / 0xFFEx MPEG 帧头 → mp3
    不认识返回 "unknown"。
    """
    h = bytes(head or b"")
    if not h:
        return "unknown"
    if h[:4] == b"fLaC":
        return "flac"
    if h[:4] == b"RIFF" and len(h) >= 12 and h[8:12] == b"WAVE":
        return "wav"
    if h[:4] == b"OggS":
        blob = h[:65536]
        if b"\x01vorbis" in blob or (b"vorbis" in blob and b"OpusHead" not in blob):
            return "ogg-vorbis"
        if b"OpusHead" in blob:
            return "ogg-opus"
        return "ogg-vorbis"
    if len(h) >= 12 and h[4:8] == b"ftyp":
        return "m4a"
    if len(h) >= 16 and h[:8] == b"\x30\x26\xb2\x75\x8e\x66\xcf\x11":
        return "wma"
    if len(h) >= 2 and h[0] == 0xFF and (h[1] & 0xF6) == 0xF0:
        return "aac"
    if h[:3] == b"ID3" or (len(h) >= 2 and h[0] == 0xFF and (h[1] & 0xE0) == 0xE0):
        return "mp3"
    return "unknown"


def sniff_audio_file(path):
    """读文件头和 Ogg 第 2 页，返回 sniff_audio_bytes 的判定结果（读文件失败 → "unknown"）。"""
    try:
        with open(path, "rb") as f:
            h = f.read(_HEAD_BYTES)
            kind = sniff_audio_bytes(h)
            # Ogg 的 codec 标识可能在更后面的页里（第 1 页注释块很长时）：64KB 内再试一次
            if h[:4] == b"OggS" and kind == "ogg-vorbis" and b"vorbis" not in h:
                f.seek(0)
                kind = sniff_audio_bytes(f.read(65536))
            return kind
    except Exception:
        return "unknown"


def _ext_from_sniff(kind):
    """sniff 结果 → 规范扩展名（不含点）：ogg-vorbis/ogg-opus 都归到 ogg。"""
    k = str(kind or "unknown").lower()
    if k.startswith("ogg"):
        return "ogg"
    if k in AUDIO_EXT_ALIASES:
        return AUDIO_EXT_ALIASES[k]
    return k


def _ext_playable(kind):
    """游戏插件能不能播这个 sniff 结果：ogg-opus 明确不行，unknown 不保证能播。"""
    return str(kind or "").lower() in ("mp3", "flac", "wav", "m4a", "ogg-vorbis",
                                       "ogg", "wma", "aac")


# --no-lyrics 的全局开关。_run_lyrics_pregen 里统一判断（它有 6 个调用点，
# 在调用点各写 if 一定漏）。main() 解析参数后置位。
NO_LYRICS = False

# 只读模式（--summary / --dry-run）：save_state() 直接跳过，保证「只看不动」。
# 由 main() 解析参数后置位。
READ_ONLY = False


# ---------------------------------------------------------------------- 日志
def setup_log(quiet=False):
    handlers = []
    try:
        handlers.append(logging.FileHandler(os.path.join(C.APP_DIR, "sync_radio.log"), mode="w", encoding="utf-8"))
    except Exception:
        pass
    if not quiet and sys.stdout is not None:
        try:
            handlers.append(logging.StreamHandler(sys.stdout))
        except Exception:
            pass
    if not handlers:
        handlers = [logging.NullHandler()]
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S", handlers=handlers)
    return logging.getLogger("sync")


def _runner_from_music_dir(d):
    """<runner>\\plugins\\gta6-custom-radio\\music -> <runner>；不像就返回 None。"""
    d = os.path.abspath(d)
    parts = [p.lower() for p in d.replace("/", "\\").split("\\")[-3:]]
    if parts == ["plugins", "gta6-custom-radio", "music"]:
        return os.path.dirname(os.path.dirname(os.path.dirname(d)))
    return None


def _skip_song_name(src, sid):
    """跳过日志用：尽量拿到「歌名 - 歌手」（song_url 失败时没有 meta，单独查一次）。

    三家 song_meta 都有缓存，且 song_url 内部先取过 meta —— 跳过时调这里通常命中缓存、
    不额外发请求；真取不到（未登录 / 歌曲不存在 / 网络错）就返回 ""，调用方退回只写 id。
    """
    try:
        m = src.song_meta(sid) or {}
        name = str(m.get("name") or "").strip()
        if not name:
            return ""
        artists = str(m.get("artists") or "").strip()
        return ("%s - %s" % (name, artists)) if artists else name
    except Exception:
        return ""


def _skip_label(src, sid):
    """跳过日志的「歌名 + id」：拿得到名字写 `歌名 - 歌手 [id]`，拿不到就只写 id。"""
    nm = _skip_song_name(src, sid)
    return ("%s [%s]" % (nm, sid)) if nm else str(sid)


# ---------------------------------------------------------------------- 跨源兜底（2026-12-22 新约定）
# 用户 2026-12-22 要求（推翻 2026-12-18「不做跨平台找源」的旧约定）：
#   · 当前音源永久取不到某首歌（VIP / 付费 / 无版权 / 不存在）时：先告知用户（主循环那行「跳过 …（原因）」）；
#   · 然后检查「玩家已登录的其他平台」（网易云 / QQ 音乐 / 酷狗音乐 里除当前音源外的两家）：
#       - 已登录 → 告知「检测到你已登录 XX，自动执行跨源兜底」，按「同名 + 歌手交集 + 时长接近」
#         去搜同名同歌手的版本下载；**成功或失败都明确告知**（哪个平台成功 / 失败原因）；
#       - 没登录 → 停在这一步，明确告知「没有登录 XX 平台」，并把这首歌记进 state["cross_pending"]；
#   · 玩家之后登录了其他平台、再次点同步 → 对 cross_pending 里的歌再自动跨源兜底一次，
#     成功或失败都告知（试过的平台记在 tried 里，之后登录了新的平台还能再试）。
# 只去「已登录」的平台：不在未登录的平台匿名下载（用户明确要求「需要保证他登录了其他平台」）。
# 只对永久不可用（PERMANENT_KINDS）兜底；限流 / 网络 / 风控 / 未登录是临时错误，下次在本源重试。

CROSS_PENDING_KEY = "cross_pending"   # state 里的待跨源重试表：{原 sid: {...}}


def _dur_sec(v):
    """时长统一成秒：网易云给毫秒（>10000），QQ / 酷狗给秒。"""
    try:
        f = float(v or 0)
    except (TypeError, ValueError):
        return 0.0
    if f <= 0:
        return 0.0
    return f / 1000.0 if f > 10000 else f


def _should_record_seen(kind, permanent):
    """跳过一首歌时是否写进 state["seen"]（永久跳过名单）。

    VIP / 会员限制跳过不写 seen：登录态或会员档位变化后必须能再次尝试；
    无版权 / 已下架 / 不存在才按原约定记入 seen（--all 保存歌单仍会重试）。
    """
    return bool(permanent) and kind != KIND_VIP


def _cross_other_providers(current):
    """除当前音源外的两家（跨源兜底的候选平台）。"""
    cur = normalize_provider(current)
    return [p for p in PROVIDERS if p != cur]


def _match_candidates(cands, title, artists, duration=0.0):
    """从某平台的搜索结果里挑「同名 + 歌手对得上 + 时长接近」的候选（按可信度排序）。

    判据偏保守 —— 宁可跨源兜底失败，也不拿翻唱 / 别的版本顶替：
      · 歌名：规范化后**完全相等**（_name_key；「晴天」≠「晴天 (Live)」「晴天remix」）；
      · 歌手：双方都有歌手时，成员集合必须有交集（A / B 与 B / C 对得上，合唱版也行）；
        任一方没写歌手时不当否决项，但排在后面；
      · 时长：双方都已知时必须接近（±max(10 秒, 4%)）；未知不当否决项，但排在后面；
      · 排序：免费优先（fee 不为 1）→ 歌手对得上 → 时长已知且接近 → 时长差小 → 搜索原顺序。
    返回 [候选 dict, ...]，最多留前 4 个给上层逐个试流（同一个平台可能有多个同名版本，付费的先跳过）。
    """
    nt = _name_key(title)
    want_arts = _artist_members(artists)
    want_dur = _dur_sec(duration)
    out = []
    for i, c in enumerate(cands or []):
        if not isinstance(c, dict) or not c.get("id"):
            continue
        if not nt or _name_key(c.get("name")) != nt:
            continue
        sa = _artist_members(c.get("artists"))
        if want_arts and sa:
            if not (want_arts & sa):
                continue
            ar_rank = 0 if want_arts == sa else 1
        else:
            ar_rank = 2
        cs = _dur_sec(c.get("duration"))
        if want_dur and cs:
            diff = abs(cs - want_dur)
            if diff > max(10.0, want_dur * 0.04):
                continue
            dur_rank = 0
        else:
            diff = 10 ** 6
            dur_rank = 1
        fee_rank = 0 if not c.get("fee") else 1
        out.append((fee_rank, ar_rank, dur_rank, diff, i, c))
    out.sort(key=lambda x: (x[0], x[1], x[2], x[3], x[4]))
    return [x[5] for x in out[:4]]


def _cross_probe(prov, cache=None):
    """探测某个音源当前是不是登录着：返回 (src|None, 状态)。

    状态："ok" 登录着 / "none" 从没登录过 / "expired" 有登录态但校验没通过（过期 / 失效）/
    "error" 校验异常。只认 accounts.json（或 config.json 的 account 段）里存了登录态的 ——
    没登录的平台不碰（跨源兜底只走「玩家已登录的其他平台」）。
    """
    prov = normalize_provider(prov)
    if cache is not None and prov in cache:
        return cache[prov]
    res = (None, "none")
    try:
        acc = A.get_account(prov)
    except Exception:
        acc = None
    if acc:
        try:
            src = _make_source(prov)
            info = src.fetch_account()
            res = (src, "ok") if info else (None, "expired")
        except Exception:
            res = (None, "error")
    if cache is not None:
        cache[prov] = res
    return res


def _song_info(src, sid):
    """跨源兜底用：尽量拿当前音源这首歌的歌名 / 歌手 / 时长（song_meta 有缓存，跳过时通常命中）。"""
    try:
        m = src.song_meta(sid) or {}
    except Exception:
        return {}
    return {"name": str(m.get("name") or "").strip(),
            "artists": str(m.get("artists") or "").strip(),
            "duration": m.get("duration") or 0}


def _cross_disp(info, meta=None):
    """「歌名 - 歌手」展示串（优先用目标平台返回的 meta）。"""
    m = meta or info or {}
    name = str(m.get("name") or "").strip()
    artists = str(m.get("artists") or "").strip()
    return ("%s - %s" % (name, artists)) if artists else (name or "?")


class CrossFallback:
    """跨源兜底的执行器（一次同步共用：登录探测缓存、state["cross_pending"] 记录、成功/失败计数）。

    所有告知都走 log.info（面板「任务输出」逐行透传），统一带「[跨源兜底]」前缀方便玩家找。
    probe_fn 可注入（单测用；正常走 _cross_probe）。
    """

    def __init__(self, state, tracks, dirs, log, quality="exhigh", pool_target=None, probe_fn=None):
        self.state = state if isinstance(state, dict) else {}
        self.tracks = tracks if tracks is not None else self.state.setdefault("tracks", {})
        self.dirs = list(dirs or [])
        self.log = log
        self.quality = quality
        self.pool_target = pool_target
        self._probe_fn = probe_fn or _cross_probe
        self.probe_cache = {}
        self.ok_count = 0        # 主循环里跨源成功（新增入池）
        self.fail_count = 0      # 主循环里跨源失败
        self.pending_count = 0   # 主循环里记下的待重试
        self.retry_ok = 0        # 再次同步时 pending 重试成功
        self.retry_fail = 0      # 再次同步时 pending 重试失败
        self._done = set()       # 本次同步已经处理过的 sid（避免同一次同步里重复尝试）

    # ---- 登录探测 / 状态文案 ----
    def probe(self, prov):
        return self._probe_fn(prov, self.probe_cache)

    def other_notes(self, current, skip_ok=True):
        """其他平台的登录情况文案：["QQ 音乐：未登录", "酷狗音乐：登录已失效", ...]（skip_ok 时跳过登录着的）。"""
        notes = []
        for p in _cross_other_providers(current):
            _src, st = self.probe(p)
            if st == "ok":
                if not skip_ok:
                    notes.append("%s：已登录" % provider_name(p))
            elif st == "none":
                notes.append("%s：未登录" % provider_name(p))
            elif st == "expired":
                notes.append("%s：登录已失效" % provider_name(p))
            else:
                notes.append("%s：登录状态校验失败" % provider_name(p))
        return notes

    def logged_providers(self, current=None):
        """当前登录着的其他平台：[(provider, src), ...]（current 给了就排除它）。"""
        out = []
        for p in PROVIDERS:
            if current is not None and p == normalize_provider(current):
                continue
            src, st = self.probe(p)
            if st == "ok" and src is not None:
                out.append((p, src))
        return out

    # ---- pending 表 ----
    def pending(self):
        d = self.state.get(CROSS_PENDING_KEY)
        if not isinstance(d, dict):
            d = {}
            self.state[CROSS_PENDING_KEY] = d
        return d

    def _remember_pending(self, sid, provider, info, kind, tried=None):
        """记进待跨源重试表（tried 里累加这次试过的平台；之后登录了新平台还能再试）。"""
        d = self.pending()
        k = str(sid)
        old = d.get(k)
        old = old if isinstance(old, dict) else {}
        tried0 = [x for x in (old.get("tried") or []) if x in PROVIDERS]
        for t in (tried or []):
            if t in PROVIDERS and t not in tried0:
                tried0.append(t)
        d[k] = {
            "sid": k,
            "provider": normalize_provider(provider),
            "name": str((info or {}).get("name") or "").strip(),
            "artists": str((info or {}).get("artists") or "").strip(),
            "duration": _dur_sec((info or {}).get("duration") or 0) or 0,
            "kind": kind or "",
            "ts": time.time(),
            "tried": tried0,
        }
        # 表太大时丢最旧的（正常不会到这么多，防止异常数据把 state 撑大）
        if len(d) > 300:
            for k2 in sorted(d, key=lambda x: float((d[x] or {}).get("ts") or 0))[:len(d) - 300]:
                d.pop(k2, None)
        save_state(self.state)

    def _drop_pending(self, sid):
        d = self.state.get(CROSS_PENDING_KEY)
        if isinstance(d, dict) and str(sid) in d:
            d.pop(str(sid), None)
            save_state(self.state)

    # ---- 池子扫描（判重复用）----
    def _scan_pool(self):
        pf, ps = set(), set()
        if self.dirs:
            try:
                for fn in os.listdir(self.dirs[0]):
                    if fn.lower().endswith(AUDIO_EXTS):
                        pf.add(fn)
                        ps.add(_stem_key(fn))
            except Exception:
                pass
        return pf, ps

    # ---- 在某个已登录平台上试一首 ----
    def _try_one(self, prov, src, info):
        """在一个已登录平台 src 上给一首歌做跨源兜底：搜同名同歌手 → 逐个候选取流 → 下载入池。"""
        title = str(info.get("name") or "").strip()
        artists = str(info.get("artists") or "").strip()
        try:
            cands = src.search((title + " " + artists).strip(), page=1, limit=10) or []
        except Exception as e:
            return {"ok": False, "provider": prov, "reason": "搜索失败：%s" % _human(e)}
        matched = _match_candidates(cands, title, artists, info.get("duration") or 0)
        if not matched:
            return {"ok": False, "provider": prov, "reason": "没搜到同名同歌手的版本"}
        pf, ps = self._scan_pool()
        last = ""
        for c in matched:
            cid = c.get("id")
            try:
                meta, url = src.song_url(cid, self.quality, play_trial=False)
            except SourceError as e:
                lbl = KIND_LABEL.get(e.kind, "不可播放")
                detail = str(e)
                last = lbl if (not detail or detail == lbl) else ("%s：%s" % (lbl, detail))
                continue
            except Exception as e:
                last = "取流失败：%s" % _human(e)
                continue
            ext0 = (meta.get("ext") or "mp3").lower().lstrip(".")
            if _stem_key(track_filename(meta, ext0)) in ps:
                m2 = {k: v for k, v in meta.items() if not k.startswith("_")}
                return {"ok": True, "provider": prov, "key": cid, "file": "", "meta": m2,
                        "existing": True,
                        "reason": "歌曲池里已有同名同歌手的版本"}
            if not self.dirs:
                return {"ok": False, "provider": prov, "reason": "没有 music 目录可落盘"}
            try:
                fname, ext = download_track(src, cid, meta, url, self.dirs[0], self.dirs[1:],
                                            pf, ps, self.log)
            except _UnplayableAudio as e:
                last = str(e)
                continue
            except Exception as e:
                last = "下载失败：%s" % _human(e)
                continue
            m2 = {k: v for k, v in meta.items() if not k.startswith("_")}
            m2["ext"] = ext
            return {"ok": True, "provider": prov, "key": cid, "file": fname, "meta": m2}
        return {"ok": False, "provider": prov, "reason": last or "匹配到的版本都取不到"}

    def _try_providers(self, pairs, info):
        """依次在多个已登录平台试同一首歌；第一个成功就返回。"""
        reasons = []
        for prov, src in pairs:
            r = self._try_one(prov, src, info)
            if r.get("ok"):
                return r
            reasons.append("%s（%s）" % (provider_name(prov), r.get("reason") or "取不到"))
        return {"ok": False, "reason": "；".join(reasons) or "取不到"}

    def _apply_success(self, sid, provider, info, kind, res):
        """跨源成功：入池 / 清 pending / 记 seen / 告知玩家。

        返回 "added"（新歌入池）/ "existing"（歌曲池里已有同名同歌手，不重复下载）。
        """
        prov = res.get("provider") or ""
        pname = provider_name(prov)
        meta = res.get("meta") or {}
        fname = res.get("file") or ""
        key = res.get("key") or ""
        if fname and key:
            if key not in self.tracks:
                self.tracks[key] = {
                    "file": fname,
                    "title": meta.get("name", ""),
                    "artists": meta.get("artists", ""),
                    "ext": str(meta.get("ext") or "").lower(),
                    "br": meta.get("br", 0),
                    "ts": time.time(),
                    # 记一下「这首歌是从哪首跨源兜底来的」，方便排查（不影响播放 / 歌词）
                    "cross_from": {"provider": normalize_provider(provider), "sid": str(sid), "kind": kind or ""},
                }
            seen = self.state.setdefault("seen", [])
            if key not in seen:
                seen.append(key)
            self.log.info("    [跨源兜底] 成功：已从 %s 下载「%s」，加入歌曲池（%s）", pname,
                          _cross_disp(info, meta), fname)
            self._drop_pending(sid)
            save_state(self.state)
            return "added"
        self.log.info("    [跨源兜底] 成功：%s 有「%s」（歌曲池里已有同名同歌手的版本，不重复下载）",
                      pname, _cross_disp(info, meta))
        self._drop_pending(sid)
        save_state(self.state)
        return "existing"

    # ---- 主循环里本源失败时调用 ----
    def handle_failure(self, sid, provider, info, kind):
        """当前音源永久取不到（VIP / 无版权 / 不存在）时：告知 + 按其他平台登录情况跨源兜底。

        返回：成功（含「池里已有」）返回结果 dict；失败 / 停在未登录这一步返回 None。
        """
        if READ_ONLY:
            # --dry-run / --summary 只读模式：不探测登录、不下载、不写 state（跨源兜底一点不动）
            return None
        if str(sid) in self._done:
            return None
        self._done.add(str(sid))
        info = info or {}
        title = str(info.get("name") or "").strip()
        if not title or title == "?":
            self.log.info("    [跨源兜底] 取不到歌名 / 歌手信息，没法跨源搜索（停在这一步）")
            return None
        logged = self.logged_providers(current=provider)
        if not logged:
            notes = self.other_notes(provider)
            self.log.info("    [跨源兜底] 没有登录其他平台（%s）—— 停在这一步，未执行跨源兜底；"
                          "登录其他平台后再次同步，会自动再试一次", "；".join(notes) or "其他平台都不可用")
            self._remember_pending(sid, provider, info, kind, tried=[])
            self.pending_count += 1
            return None
        pnames = "、".join(provider_name(p) for p, _ in logged)
        self.log.info("    [跨源兜底] 检测到你已登录 %s，自动执行跨源兜底…", pnames)
        res = self._try_providers(logged, info)
        if res.get("ok"):
            res["outcome"] = self._apply_success(sid, provider, info, kind, res)
            self.ok_count += 1
            return res
        self.log.info("    [跨源兜底] 失败：%s 也没取到（%s）；已记下，之后登录新的平台再同步会自动重试",
                      pnames, res.get("reason") or "取不到")
        self._remember_pending(sid, provider, info, kind, tried=[p for p, _ in logged])
        self.pending_count += 1
        self.fail_count += 1
        return None

    # ---- 再次同步时：处理上次待重试 ----
    def retry_pending(self, current=None, max_add=None):
        """再次同步时对 state["cross_pending"] 里的歌再自动跨源兜底一次（成功 / 失败都告知）。

        · 池里已有同名同歌手 / 文件已在盘上 → 清掉 pending，不重复下载；
        · 有「已登录、且之前没试过的其他平台」→ 逐个试一次：成功入池清 pending；失败记进 tried；
        · 没有任何已登录的其他平台（或都已试过 / 池子满了 / 本次新增额度满了）→ 统一提示一行，
          pending 留着等下次。
        max_add：本次还能新增几首（--count / 本次要补的首数）；None = 只看歌曲池上限。
        返回本次成功入池的首数。
        """
        pend = self.state.get(CROSS_PENDING_KEY)
        if not isinstance(pend, dict) or not pend:
            return 0
        if READ_ONLY:
            # 只读模式（--dry-run）：不探测、不下载、不写 state，只报个数量
            self.log.info("跨源兜底待重试：%d 首（预览模式，不实际执行）", len(pend))
            return 0
        # 1) 先清掉已经进池的（可能被 --all / 手动改 / 别的路径补进来了）
        _pf, ps = self._scan_pool()
        dropped = []
        for k, e in list(pend.items()):
            e = e if isinstance(e, dict) else {}
            title, artists = str(e.get("name") or "").strip(), str(e.get("artists") or "").strip()
            if not title:
                dropped.append(k)
                continue
            stem = _stem_key(track_filename({"id": k, "name": title, "artists": artists}, "mp3"))
            if stem in ps:
                dropped.append(k)
                self._done.add(str(k))
        for k in dropped:
            pend.pop(k, None)
        if dropped:
            save_state(self.state)
        if not pend:
            return 0

        names = ["「%s」" % _cross_disp(e if isinstance(e, dict) else {})
                 for e in list(pend.values())[:3]]
        more = " 等" if len(pend) > 3 else ""
        self.log.info("跨源兜底待重试：上次有 %d 首没取到的歌（%s%s）", len(pend), "、".join(names), more)

        logged = self.logged_providers(current=None)   # [(prov, src)] 当前登录着的平台（含当前音源）

        def _others_for(prov):
            """这首歌「原音源以外」且已登录的平台。"""
            return [(p, s) for p, s in logged if p != prov]

        added = 0
        cap_add = None if max_add is None else max(0, int(max_add))
        # ⚠ 不能只看「有没有登录任何平台」：当前音源自己通常就是登录着的，
        #   要排除「原音源自己」才算「登录了其他平台」（否则会误报「都试过了」）
        if not any(_others_for(normalize_provider((e if isinstance(e, dict) else {}).get("provider") or current or ""))
                   for e in pend.values()):
            # 还没登录「原音源以外」的任何平台：仍然停在这一步
            cur = normalize_provider(current) if current else ""
            if not cur:
                for e in pend.values():
                    cur = normalize_provider((e if isinstance(e, dict) else {}).get("provider") or "")
                    if cur:
                        break
            notes = self.other_notes(cur) if cur else []
            self.log.info("  [跨源兜底] 仍然没有登录其他平台（%s）—— 停在这一步，这次没有执行；"
                          "登录其他平台后再次同步会自动再试一次", "；".join(notes) or "其他平台都不可用")
            return 0

        exhausted = []     # 已登录的平台之前都试过了
        no_other = []      # 这首歌的原音源以外一个平台都没登录
        full = []          # 池子满了 / 本次新增额度用完了
        for k, e in list(pend.items()):
            e = e if isinstance(e, dict) else {}
            if str(k) in self._done:
                continue
            prov = normalize_provider(e.get("provider") or current or "")
            tried = [x for x in (e.get("tried") or []) if x in PROVIDERS]
            if not _others_for(prov):
                no_other.append((e, prov))
                continue
            avail = [(p, s) for p, s in logged if p != prov and p not in tried]
            if not avail:
                exhausted.append((e, prov, tried))
                continue
            if cap_add is not None and added >= cap_add:
                full.append(e)
                continue
            if self.pool_target is not None and len(self.tracks) >= int(self.pool_target):
                full.append(e)
                continue
            info = {"name": e.get("name") or "", "artists": e.get("artists") or "",
                    "duration": e.get("duration") or 0}
            pnames = "、".join(provider_name(p) for p, _ in avail)
            self.log.info("  [跨源兜底] 检测到你已登录 %s，自动执行跨源兜底：「%s」…",
                          pnames, _cross_disp(info))
            res = self._try_providers(avail, info)
            self._done.add(str(k))
            if res.get("ok"):
                outcome = self._apply_success(k, prov, info, e.get("kind") or "", res)
                if outcome == "added":
                    added += 1
                    self.retry_ok += 1
            else:
                self.log.info("  [跨源兜底] 失败：「%s」%s 也没取到（%s）；已记下，之后登录新的平台再同步会自动重试",
                              _cross_disp(info), pnames, res.get("reason") or "取不到")
                self._remember_pending(k, prov, info, e.get("kind") or "", tried=[p for p, _ in avail])
                self.retry_fail += 1
        if full:
            if self.pool_target is not None and len(self.tracks) >= int(self.pool_target):
                self.log.info("  [跨源兜底] 还有 %d 首待重试，但歌曲池已满（%d/%d 首）—— 这次没加；"
                              "先删掉不要的歌（腾位置）再同步会自动再试",
                              len(full), len(self.tracks), int(self.pool_target or 0))
            else:
                self.log.info("  [跨源兜底] 还有 %d 首待重试，但本次新增额度已用完（本次补了 %d 首）—— "
                              "下次同步会自动再试", len(full), added)
        if no_other:
            cur0 = normalize_provider(current) if current else no_other[0][1]
            notes = self.other_notes(cur0) if cur0 else []
            self.log.info("  [跨源兜底] 还有 %d 首仍然没有登录其他平台（%s）—— 停在这一步；"
                          "登录其他平台后再次同步会自动再试一次",
                          len(no_other), "；".join(notes) or "其他平台都不可用")
        if exhausted:
            tnames = []
            for _e, _prov, _tr in exhausted:
                for p in _tr:
                    if p not in tnames:
                        tnames.append(p)
            self.log.info("  [跨源兜底] 还有 %d 首：已登录的平台（%s）之前都试过了仍取不到；"
                          "如果你之后登录了新的平台，再次同步会自动再试一次",
                          len(exhausted), "、".join(provider_name(p) for p in tnames) or "其他平台")
        return added

    def _summarize(self):
        """结尾汇总：跨源兜底成功 / 失败各多少、还剩多少首待重试，以及下一步怎么做。"""
        pend = self.state.get(CROSS_PENDING_KEY)
        n_pend = len(pend) if isinstance(pend, dict) else 0
        ok = self.ok_count + self.retry_ok
        bad = self.fail_count + self.retry_fail
        if not (ok or bad or n_pend):
            return
        if ok or bad:
            bits = []
            if ok:
                bits.append("成功 %d 首" % ok + ("（含再次同步重试成功 %d 首）" % self.retry_ok if self.retry_ok else ""))
            if bad:
                bits.append("失败 %d 首" % bad)
            self.log.info("跨源兜底：%s；还有 %d 首待重试", "，".join(bits), n_pend)
        else:
            self.log.info("跨源兜底：还有 %d 首待重试", n_pend)
        if not n_pend:
            return
        notes = []
        for p in PROVIDERS:
            _s, st = self.probe(p)
            if st != "ok":
                notes.append("%s：%s" % (provider_name(p), {
                    "none": "未登录", "expired": "登录已失效",
                }.get(st, "登录状态校验失败")))
        if notes:
            self.log.info("  （还没登录：%s —— 登录后再次点「同步歌单」会自动再兜底一次，成功失败都会提示）",
                          "；".join(notes))
        else:
            self.log.info("  （已登录的平台都试过了仍取不到；之后登录新平台或删掉不要的歌再同步，会自动再试一次）")


def _run_lyrics_pregen(dirs, log):
    """歌池变动后重新预生成歌词（PNG 长条 + scripts\\lib\\netease_lyrics_index.luau + 分片 netease_lyrics_sNN.luau）。
    游戏脚本直接 require 歌词库，不再需要后台服务；失败只记日志，不影响电台播放。

    ⚠ 加了 NO_LYRICS 开关（--no-lyrics）：这里统一拦截，而不是在每个调用点
      各写一个 if —— 那个函数有 6 个调用点（缩池/换血/无新歌/正常结束/未登录/restore），
      漏一个就出现「明明说了不抓歌词，某个分支还是抓了」。
    """
    if NO_LYRICS:
        log.info("歌词预生成：已跳过（这次不抓歌词）")
        return
    script = os.path.join(HERE, "lyrics_pregen.py")
    if not os.path.exists(script):
        return
    roots = []
    for d in dirs:
        r = _runner_from_music_dir(d)
        if r and r not in roots and os.path.isdir(r):
            roots.append(r)
    # 不再加 --quiet：面板「任务输出」要能看到每一首的处理结果（有歌词 / 来自其他版本 /
    # 未找到 / 获取失败），外加「未找到歌词」「歌词来自其他版本」两张清单。
    # 逐行用 log.info 透传（sync_radio.log 也留一份），最后一行仍是「预生成完成：…」汇总。
    cmd = [sys.executable, "-u", script]
    for r in roots:
        cmd += ["--runner", r]
    try:
        log.info("歌词预生成：开始")
        # 子进程输出固定 UTF-8，避免继承了外层的 PYTHONIOENCODING=gbk:replace 后与这里的 utf-8 解码错位
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUNBUFFERED"] = "1"
        # 实时透传（2026-12-23）：以前 subprocess.run(capture_output=True) 要等子进程整个跑完
        # 才一次性吐行，面板「任务输出」几百秒里只停在「开始」；改 Popen 逐行读 + 子进程 -u 无缓冲。
        proc = subprocess.Popen(cmd, cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, encoding="utf-8", errors="replace", bufsize=1, env=env)
        got = 0
        tail = []
        timed_out = False
        deadline = time.time() + 7200
        try:
            for raw in proc.stdout:
                ln = (raw or "").rstrip()
                if not ln.strip():
                    continue
                got += 1
                tail.append(ln.strip())
                if len(tail) > 5:
                    tail.pop(0)
                log.info("  %s", ln.strip())
                if time.time() > deadline and proc.poll() is None:
                    timed_out = True
                    proc.kill()
                    break
        finally:
            try:
                proc.stdout.close()
            except Exception:
                pass
            rc = proc.wait()
        if timed_out:
            log.info("歌词预生成：超过 2 小时未完成，已中止")
        elif got == 0:
            log.info("歌词预生成：退出码 %s", rc)
        elif rc != 0:
            log.info("歌词预生成：退出码 %s；最后输出：%s", rc, tail[-1] if tail else "")
    except Exception as e:
        log.info("歌词预生成失败（不影响电台播放）：%s", _human(e))


# ---------------------------------------------------------------------- 目标目录
def launcher_music_dir():
    """VODKA 启动器实际会跑的 runner 目录里，电台的 music 目录。"""
    try:
        p = os.path.join(os.environ.get("APPDATA", ""), "app.skuza.vodka", "launcher-config.json")
        if os.path.exists(p):
            with open(p, "r", encoding="utf-8") as f:
                c = json.load(f)
            exe = ((c.get("paths") or {}).get("larpExe") or "").strip()
            if exe:
                return os.path.join(os.path.dirname(exe), "plugins", "gta6-custom-radio", "music")
    except Exception:
        pass
    return ""


def resolve_music_dirs(gr):
    cands = []
    if gr.get("follow_launcher", True):
        cands.append(launcher_music_dir())
    cands.append(gr.get("music_dir") or "")
    for d in (gr.get("extra_music_dirs") or []):
        cands.append(d)
    # 自动探测：安装记录 / VODKA 启动器配置 / 包附近找到的所有 runner（适配不同路径）
    try:
        from nr import discover
        for rd in discover.find_runners(scan=False):
            cands.append(os.path.join(rd, "plugins", "gta6-custom-radio", "music"))
    except Exception:
        pass
    out = []
    for c in cands:
        if c and os.path.isdir(c):
            c = os.path.abspath(c)
            if c not in out:
                out.append(c)
    return out


def link_or_copy(src, dst):
    if os.path.exists(dst):
        try:
            os.remove(dst)
        except Exception:
            pass
    try:
        os.link(src, dst)
    except Exception:
        shutil.copy2(src, dst)


# ---------------------------------------------------------------------- 登录态
def try_client_login(src, log):
    """复用本机网易云音乐客户端已登录的会话（免扫码），成功返回账号信息并写进 accounts。

    只在网易云音源上尝试（QQ / 酷狗没有本机客户端 cookie 读取）；是「没扫码但装了客户端」老用户的
    降级路径。写入走 accounts.set_account（accounts.json 为真源，config.json 的 account 段镜像）。
    """
    old = getattr(src, "cookie", "") or ""
    try:
        from nr.client_cookie import read_client_cookie_string
        ck = read_client_cookie_string()
    except Exception as e:
        log.info("读取本机网易云客户端登录态失败：%s", _human(e))
        return None
    if not ck:
        return None
    try:
        src.set_cookie(ck)
        acc = src.fetch_account()
    except Exception as e:
        log.info("校验客户端登录态失败：%s", _human(e))
        acc = None
    if not acc:
        src.set_cookie(old)
        return None
    A.set_account("netease", acc, ck)
    log.info("已复用本机网易云客户端的登录会话：%s (uid=%s, %s)",
             acc.get("nickname", ""), acc.get("uid"), acc.get("vip_label") or "普通用户")
    return acc


def _pick_provider(args, prefs, cfg, log=None):
    """决定本次用哪个音源：--provider > prefs.provider > config.provider > netease。"""
    raw = args.provider
    src = "--provider"
    if not raw:
        raw = prefs.get("provider")
        src = "runner 设置"
    if not raw:
        raw = cfg.get("provider")
        src = "config.json"
    if not raw:
        raw = "netease"
        src = "默认"
    p = normalize_provider(raw)
    if log and str(raw).strip().lower() not in ("", p) and raw != p:
        # 中文别名（网易云/酷狗…）是合法写法，不算「不认识」
        from nr.sources import is_valid_provider
        if not is_valid_provider(raw):
            log.info("[注意] 音源 %s 不认识（来自 %s），已按默认 %s 处理", str(raw)[:40], src, p)
    return p


def _do_login(provider, log, poll_interval=2.0, timeout=300):
    """扫码登录（CLI 用）：终端打印二维码链接 + 轮询状态。成功返回 0，失败 1。"""
    from nr.accounts import qr_login
    p = normalize_provider(provider)
    # 用 accounts 里已有的 cookie 创建 source（QQ / 酷狗 需要保留 mid / 设备信息）；没有就空 cookie
    src = _make_source(p)
    meta = PROVIDER_META.get(p, {})
    log.info("准备扫码登录：%s（%s）", provider_name(p), meta.get("login", ""))

    def on_qr(qr):
        url = qr.get("url") or ""
        img = qr.get("image") or b""
        tmp = ""
        if img:
            try:
                tmp = os.path.join(tempfile.gettempdir(), "nr_login_%s.png" % p)
                with open(tmp, "wb") as f:
                    f.write(img)
            except Exception:
                tmp = ""
        log.info("=" * 62)
        log.info("请用 %s 扫码：", meta.get("login", "手机 App"))
        if tmp:
            log.info("  二维码图片：%s", tmp)
        log.info("  二维码链接：%s", url)
        log.info("  （链接可在手机浏览器打开；或直接在 App 里扫上面的图片）")
        log.info("=" * 62)

    def on_status(st):
        msg = st.get("message") or ""
        if msg:
            log.info("  [扫码] %s", msg)

    res = qr_login(src, p, on_qr=on_qr, on_status=on_status,
                   poll_interval=poll_interval, timeout=timeout)
    if res.get("status") == "success":
        acc = res.get("account") or {}
        log.info("登录成功：%s（uid=%s，%s）", acc.get("nickname", ""), acc.get("uid"),
                 acc.get("vip_label") or "普通用户")
        log.info("登录态已保存：%s", A.accounts_path())
        return 0
    log.info("登录未完成：%s（%s）", res.get("message") or "", res.get("status"))
    return 1


def _make_source(provider):
    """按 accounts 里存的 cookie 创建 source；没有 cookie 时也返回一个空会话的 source。"""
    p = normalize_provider(provider)
    cookie = ""
    try:
        cookie = A.get_cookie(p) or ""
    except Exception:
        cookie = ""
    return open_source(p) if cookie else _empty_source(p)


def _empty_source(provider):
    from nr.sources import get_source
    return get_source(provider, "")


def _try_netease_client(src, log):
    """只有网易云才有「复用本机 PC 客户端登录态」这条路。"""
    if getattr(src, "id", "") != "netease":
        return None
    return try_client_login(src, log)


# ---------------------------------------------------------------------- 状态
def _provider_of_key(key):
    """按 state key 判断来自哪家音源（修复格式时要用对应音源重新取流）。"""
    k = str(key or "")
    if k.startswith("qq:"):
        return "qq"
    if k.startswith("kg:"):
        return "kugou"
    return "netease"


def _sniff_label(kind):
    """sniff 结果 → 给人看的格式名（日志用）。"""
    k = str(kind or "unknown").lower()
    return {"mp3": "MP3", "flac": "FLAC", "wav": "WAV", "m4a": "M4A/MP4", "aac": "AAC",
            "wma": "WMA", "ogg-vorbis": "Ogg Vorbis", "ogg-opus": "Ogg Opus",
            "ogg": "Ogg"}.get(k, k)


class _UnplayableAudio(IOError):
    """下载到的文件按文件头嗅探是游戏插件播不了的格式（如 Ogg Opus）。"""

    def __init__(self, kind):
        super().__init__("文件内容是 %s（游戏播不了）" % _sniff_label(kind))
        self.kind = kind


def _ext_of(fn):
    """文件名扩展名（小写、不带点）。"""
    return os.path.splitext(str(fn or ""))[1].lower().lstrip(".")


def _format_issue(fn, kind):
    """对照「文件名扩展名」和「文件头嗅探结果」，判断这首歌要不要修。

    返回：None（没问题）/ "rename:<ext>"（内容能播、只是扩展名写错，改名即可）/
    "redownload"（内容是游戏播不了的格式，如 Ogg Opus，得重下）。
    unknown（读不出来 / 认不出）一律不动：可能是玩家自己放的特殊文件，别乱改名。
    """
    ext = _ext_of(fn)
    k = str(kind or "unknown").lower()
    if not ext or k == "unknown":
        return None
    if not _ext_playable(k):
        return "redownload"
    real = _ext_from_sniff(k)
    if ext == real:
        return None
    if real == "m4a" and ext in ("m4a", "mp4"):
        return None
    return "rename:" + real


def repair_bad_format_tracks(state, dirs, log, quality="exhigh", dry_run=False):
    """检查并修正歌曲池里「扩展名和真实内容不一致 / 内容游戏播不了」的歌。

    为什么需要（2026-12-21）：游戏内 GTA6 Custom Radio **按扩展名挑解码器**。
    酷狗登录态取流曾返回 Ogg 流、却被按 m4a 落盘成「假 .m4a」→ 插件按 MP4 解码失败 →
    radio.log 刷 "skipped unreadable file ...m4a" → 轮到这些歌就没声。玩家实证：把
    假 .m4a 改名 .ogg 并同步改 .radio_state.json 后全部能播。
    现在的处理：
      · 内容是能播的格式（Ogg Vorbis / mp3 / flac / m4a…）、只是扩展名写错
        → 直接改名 + 改 state（和玩家手动修法一样，不联网）；
      · 内容是 Ogg Opus（插件不认）→ 按音源重下一次，下到能播的格式就替换；
        还是不能播就保留原文件并提示（不静默丢歌）；
      · state key 是 `file:` 开头（玩家自己加的歌）不能重下，只做扩展名修正。
    返回修好的首数；dry_run 只打日志不动文件。
    """
    tracks = state.get("tracks") or {}
    primary = dirs[0] if dirs else ""
    extra_dirs = dirs[1:] if len(dirs) > 1 else []
    bad = []                    # [(sid, it, old_fn, kind, action)]
    for sid, it in list(tracks.items()):
        old_fn = str((it or {}).get("file") or "")
        # 只认纯文件名：被改过的路径（..\ 之类）绝不去 music 目录外找文件
        if not old_fn or os.path.basename(old_fn) != old_fn:
            continue
        path = os.path.join(primary, old_fn)
        if not os.path.isfile(path):
            continue            # 文件不在了交给 prune_missing_tracks 处理
        kind = sniff_audio_file(path)
        act = _format_issue(old_fn, kind)
        if act:
            bad.append((sid, it, old_fn, kind, act))
    if not bad:
        return 0
    log.info("发现 %d 首歌的扩展名和内容对不上 / 内容游戏播不了，自动修正：", len(bad))
    fixed = 0
    src_cache = {}
    for sid, it, old_fn, kind, act in bad:
        old_path = os.path.join(primary, old_fn)
        if act.startswith("rename:"):
            # 内容能播、只是扩展名写错：改名（.ogg 等）并同步 state + 副目录
            new_ext = act.split(":", 1)[1]
            new_fn = os.path.splitext(old_fn)[0] + "." + new_ext
            if (os.path.exists(os.path.join(primary, new_fn))
                    and os.path.normcase(new_fn) != os.path.normcase(old_fn)):
                new_fn = "%s (%s).%s" % (os.path.splitext(old_fn)[0][:66], str(sid)[-4:], new_ext)
            if dry_run:
                log.info("  [dry-run] 改名：%s → %s（内容是 %s，扩展名写错了）",
                         old_fn, new_fn, _sniff_label(kind))
                fixed += 1
                continue
            try:
                dest = os.path.join(primary, new_fn)
                os.replace(old_path, dest)
                for d in extra_dirs:
                    try:
                        old_extra = os.path.join(d, old_fn)
                        if os.path.exists(old_extra):
                            os.remove(old_extra)
                    except Exception as e:
                        log.info("  [警告] 副目录旧文件删不掉 %s：%s（请手动删掉）", old_fn, _human(e))
                    try:
                        link_or_copy(dest, os.path.join(d, new_fn))
                    except Exception as e:
                        log.info("  [警告] 复制到 %s 失败：%s", d, _human(e))
                it.update({"file": new_fn, "ext": new_ext})
                # 玩家自己加的歌 key 是 `file:<旧文件名>`：改名后把 key 也换掉，避免 key 里留着旧扩展名
                if str(sid).startswith("file:") and ("file:" + new_fn) not in tracks:
                    tracks.pop(sid, None)
                    tracks["file:" + new_fn] = it
                fixed += 1
                log.info("  改名：%s → %s（内容是 %s，扩展名写错了）",
                         old_fn, new_fn, _sniff_label(kind))
            except Exception as e:
                log.info("  改名失败 %s：%s（保留原文件）", old_fn, _human(e))
            continue

        # act == "redownload"：内容是游戏播不了的格式（Ogg Opus）→ 按音源重下
        if dry_run:
            log.info("  [dry-run] 重下：%s（内容是 %s，游戏播不了）", old_fn, _sniff_label(kind))
            fixed += 1
            continue
        if str(sid).startswith("file:"):
            log.info("  跳过 %s：内容是 %s（游戏播不了），但这是你自己加的歌，没法自动重下；"
                     "请换成 mp3 / flac / m4a / Ogg Vorbis（.ogg）", old_fn, _sniff_label(kind))
            continue
        part = old_path + ".part"
        try:
            prov = _provider_of_key(sid)
            src = src_cache.get(prov)
            if src is None:
                src = src_cache[prov] = _make_source(prov)
            meta, url = src.song_url(sid, quality=quality, play_trial=False)
            import requests as _requests
            with _requests.get(url, stream=True, timeout=40, headers=src.download_headers()) as r:
                r.raise_for_status()
                with open(part, "wb") as f:
                    for chunk in r.iter_content(64 * 1024):
                        if chunk:
                            f.write(chunk)
            if os.path.getsize(part) < 32 * 1024:
                raise IOError("文件过小")
            new_kind = sniff_audio_file(part)
            if not _ext_playable(new_kind):
                raise _UnplayableAudio(new_kind)
            new_ext = _ext_from_sniff(new_kind)
            fname = track_filename(meta, new_ext)
            # 新文件名如果被别的歌占了，加 sid 后缀避免覆盖
            if fname != old_fn and os.path.exists(os.path.join(primary, fname)):
                fname = "%s (%s).%s" % (os.path.splitext(fname)[0][:66], str(sid)[-4:], new_ext)
            dest = os.path.join(primary, fname)
            write_tags(part, new_ext, meta)
            os.replace(part, dest)
            part = ""
            if old_fn and old_fn != fname:
                try:
                    os.remove(old_path)
                except Exception as e:
                    # 删不掉的话旧坏文件会留在 music 里：下一轮 adopt_existing_files 会把它当成
                    # 玩家自己加的歌重新收进池子（adopted=True 永不退池），游戏里照样刷 unreadable
                    log.info("  [警告] 旧文件删不掉 %s：%s（新文件已就位，请手动删掉旧文件）", old_fn, _human(e))
                for d in extra_dirs:
                    try:
                        old_extra = os.path.join(d, old_fn)
                        if os.path.exists(old_extra):
                            os.remove(old_extra)
                    except Exception as e:
                        log.info("  [警告] 副目录旧文件删不掉 %s：%s（请手动删掉）", old_fn, _human(e))
            for d in extra_dirs:
                try:
                    link_or_copy(dest, os.path.join(d, fname))
                except Exception as e:
                    log.info("  [警告] 复制到 %s 失败：%s", d, _human(e))
            it.update({"file": fname, "ext": new_ext, "br": meta.get("br", 0),
                       "title": meta.get("name", it.get("title", "")),
                       "artists": meta.get("artists", it.get("artists", ""))})
            fixed += 1
            log.info("  重下：%s（%s）→ %s（%s）", old_fn, _sniff_label(kind), fname, _sniff_label(new_kind))
        except Exception as e:
            if part:
                try:
                    if os.path.exists(part):
                        os.remove(part)
                except Exception:
                    pass
            log.info("  修复失败 %s：%s（保留原文件，游戏里可能播不了）", old_fn, _human(e))
    if fixed and not dry_run:
        save_state(state)
    log.info("格式修复完成：%d / %d 首", fixed, len(bad))
    return fixed


def _name_key(s):
    """歌名 / 歌手比较用的归一化键（去空白与常见标点、统一小写）。"""
    return re.sub(r"[\s\-_/、,，.。!！?？'\"()（）\[\]【】&＆·]+", "", str(s or "")).lower()


def _artist_members(s):
    """歌手串 → 成员集合（「A / B」「A、B」得到同一个集合）。"""
    return {_name_key(x) for x in re.split(r"[/、,，&＆]", str(s or "")) if str(x).strip()}


def _is_misnamed(it):
    """state 里这一条是不是「歌名被写成了歌手名」（酷狗双歌手 / 合唱歌曲的旧写法）。

    判据：title 与 artists **整串**归一化后相等（分隔符/顺序差异不算：title=周杰伦、潘儿 /
    artists=周杰伦 / 潘儿 → 键都是「周杰伦潘儿」；title=Vicetone、Cozi / artists=Cozi / Vicetone
    → 成员集合相同）。旧版酷狗把整条歌手串写进歌名，所以是「整串相等」，不是「等于某一位歌手」。
    ⚠ 不能写成「title 是 artists 的任一成员」：`title=零一九零贰 / artists=零一九零贰 / DJ名龙`
    这种歌名-歌手混写是真实歌名（报告 5.2 单独列出的 1 首），不是错名，误判会把它改坏。
    """
    t = str((it or {}).get("title") or "").strip()
    a = str((it or {}).get("artists") or "").strip()
    if not t or not a:
        return False
    kt, ka = _name_key(t), _name_key(a)
    if not kt or not ka:
        return False
    if kt == ka:
        return True
    tm, am = _artist_members(t), _artist_members(a)
    return len(tm) > 1 and tm == am


# 歌名 / 歌手尾部多余的音频扩展名（2026-12-23）：「白日梦醒.mp3」→「白日梦醒」
_EXT_TAIL_RE = re.compile(
    r"^(.*?)(?:\.(?:mp3|flac|m4a|ogg|wav|aac|wma|opus|mp4|ape|alac|wv|tak|dsf|dff|aif|aiff|mka))\s*$",
    re.IGNORECASE,
)


def _clean_ext_name(n):
    """歌名 / 歌手去尾部音频扩展名；整串只有扩展名时返回空串（调用方当「拿不到干净名字」处理）。

    唯一真源是 nr/song_name.py 的 strip_audio_ext；这里多返回空串的分支是为了
    「.mp3 这种只有扩展名的脏数据」不要被写成空歌名。
    """
    s = str(n or "").strip()
    if not s:
        return ""
    m = _EXT_TAIL_RE.match(s)
    if not m:
        return s
    return m.group(1).strip()


def _has_audio_ext_name(it):
    """state 里这一条的歌名是不是带着音频扩展名（「白日梦醒.mp3」这类历史错误写法）。

    2026-12-23 踩坑：酷狗云歌单行的 name 自带 .mp3（「陈小春 - 白日梦醒.mp3」）→ 旧 _row_preview
    没剥扩展名 → 歌名 / 文件 / ID3 TIT2 / state title 全带 .mp3 → 歌词按「白日梦醒mp3」搜不到
    （9 首酷狗歌全部获取失败）。判据只看 title / artists 尾部扩展名。
    """
    it = it or {}
    t = str(it.get("title") or "").strip()
    a = str(it.get("artists") or "").strip()
    return (_clean_ext_name(t) != t) or (bool(a) and _clean_ext_name(a) != a)


def repair_extname_tracks(state, dirs, log, src=None, dry_run=False):
    """修正存量「歌名带音频扩展名」的歌（2026-12-23 报告里 9 首酷狗歌歌词全失败）。

    根因（已在 nr/sources/kugou.py 的 _row_preview / _row_split_name 修掉）：酷狗云歌单行
    name 是「陈小春 - 白日梦醒.mp3」，旧解析没剥 .mp3 → 文件名「白日梦醒.mp3 - 陈小春.mp3」、
    state title=「白日梦醒.mp3」、ID3 TIT2=「白日梦醒.mp3」→ 歌词搜索用「白日梦醒mp3」匹配不上。
    只修歌名（或歌手）尾部确实带音频扩展名的存量，不联网、不猜：
      · 文件名与 state title 去掉尾部扩展名（文件仍按「歌名 - 歌手.ext」命名）；
      · 改标签让游戏轮盘显示干净歌名；同步副目录；更新 state file/title/artists；
      · 新文件名撞车加 (sid) 后缀；dry_run 只打日志不动文件 / 不写 state。
    `src` 保留在签名里只为和 repair_misnamed_tracks 的调用形态一致（本修复不需要联网查歌名）。
    返回修好的首数。
    """
    tracks = state.get("tracks") or {}
    if not tracks:
        return 0
    primary = dirs[0] if dirs else ""
    extra_dirs = dirs[1:] if len(dirs) > 1 else []
    cands = []
    for sid, it in list(tracks.items()):
        if not isinstance(it, dict):
            continue
        old_title = str(it.get("title") or "").strip()
        old_art = str(it.get("artists") or "").strip()
        t2 = _clean_ext_name(old_title)
        a2 = _clean_ext_name(old_art) if old_art else ""
        if (t2 == old_title or not t2) and (not old_art or a2 == old_art):
            continue
        if not t2:
            log.info("  [跳过] %s：歌名只有扩展名，拿不到干净歌名", it.get("file") or sid)
            continue
        fn = str(it.get("file") or "")
        if not fn or os.path.basename(fn) != fn:
            continue
        if not os.path.isfile(os.path.join(primary, fn)):
            continue
        cands.append((sid, it, fn, t2, a2))
    if not cands:
        return 0
    log.info("发现 %d 首歌名带着音频扩展名（酷狗云歌单行 name 自带 .mp3 的旧写法），尝试修正：", len(cands))
    fixed = 0
    for sid, it, old_fn, t2, a2 in cands:
        ext = os.path.splitext(old_fn)[1].lstrip(".").lower() or str(it.get("ext") or "mp3")
        new_fn = track_filename({"id": sid, "name": t2, "artists": a2}, ext)
        if os.path.normcase(new_fn) != os.path.normcase(old_fn) and os.path.exists(os.path.join(primary, new_fn)):
            new_fn = "%s (%s).%s" % (os.path.splitext(new_fn)[0][:66], str(sid)[-4:], ext)
        if os.path.normcase(new_fn) == os.path.normcase(old_fn):
            # 文件名本来就对（理论上不会：旧文件名带 .mp3），只改 state 里的歌名
            if not dry_run:
                it.update({"title": t2})
                if old_art and a2 != old_art:
                    it.update({"artists": a2})
            fixed += 1
            log.info("  改标签：%s（歌名→%s）", old_fn, t2)
            continue
        if dry_run:
            log.info("  [dry-run] 改名：%s → %s（歌名 %s）", old_fn, new_fn, t2)
            fixed += 1
            continue
        old_path = os.path.join(primary, old_fn)
        new_path = os.path.join(primary, new_fn)
        try:
            os.replace(old_path, new_path)
        except Exception as e:
            log.info("  改名失败 %s：%s（保留原文件）", old_fn, _human(e))
            continue
        for d in extra_dirs:
            try:
                old_extra = os.path.join(d, old_fn)
                if os.path.exists(old_extra):
                    os.remove(old_extra)
            except Exception as e:
                log.info("  [警告] 副目录旧文件删不掉 %s：%s（请手动删掉）", old_fn, _human(e))
            try:
                link_or_copy(new_path, os.path.join(d, new_fn))
            except Exception as e:
                log.info("  [警告] 复制到 %s 失败：%s", d, _human(e))
        write_tags(new_path, ext, {"name": t2, "artists": a2, "album": it.get("album") or ""})
        upd = {"file": new_fn, "ext": ext, "title": t2}
        if old_art and a2 != old_art:
            upd["artists"] = a2
        it.update(upd)
        fixed += 1
        log.info("  改名：%s → %s（歌名：%s）", old_fn, new_fn, t2)
    if fixed and not dry_run:
        save_state(state)
    log.info("扩展名修复完成：%d / %d 首", fixed, len(cands))
    return fixed


def repair_misnamed_tracks(state, dirs, log, src=None, quality="exhigh", dry_run=False):
    """修正存量「歌名被写成歌手名」的歌（2026-12-21 报告里 27 首酷狗双歌手歌的存量迁移）。

    根因（已在 nr/sources/kugou.py 的 _row_preview 修掉）：酷狗歌单行 filename 是
    「歌手A、歌手B - 歌名」，旧 _row_preview 把歌手串当歌名 → 下载成「歌手A、歌手B - 歌手A、歌手B.mp3」、
    state 里 title=歌手串、artists=歌手串 → 歌词库按「歌手串」查不到歌词（27 首没歌词）。
    只修酷狗（kg:）里的存量，正确名的来源按顺序：
      1. 歌单行（src._meta_cache —— playlist_info 拉到行就预填了，collect_candidates 一跑就有）；
      2. src.song_meta(sid)（旧接口对新版 hash 可能 errcode 2 → 抛错 → 走第 3 步）；
      3. src.search(「歌手串」) 兜底：按 hash 精确认回原曲（行里只有歌手串时，原曲的 SongName
         往往就带着「歌手串」或歌手名，搜歌手串能把它捞出来，再按 hash 相等确认，不靠猜）。
      4. 都拿不到就跳过（不猜、不瞎改），只记一行日志。
    改名同时改标签、state title/artists/file，并同步副目录（和 repair_bad_format_tracks 同一套做法）。
    返回修好的首数。
    """
    tracks = state.get("tracks") or {}
    if not tracks:
        return 0
    primary = dirs[0] if dirs else ""
    extra_dirs = dirs[1:] if len(dirs) > 1 else []
    cands = []
    for sid, it in list(tracks.items()):
        if not str(sid).startswith("kg:"):
            continue
        if not _is_misnamed(it):
            continue
        fn = str((it or {}).get("file") or "")
        if not fn or os.path.basename(fn) != fn:
            continue
        if not os.path.isfile(os.path.join(primary, fn)):
            continue
        cands.append((sid, it, fn))
    if not cands:
        return 0
    log.info("发现 %d 首歌名被写成了歌手名（酷狗双歌手 / 合唱歌曲旧写法），尝试修正：", len(cands))
    cache = getattr(src, "_meta_cache", None) if src is not None else None
    if not isinstance(cache, dict):
        cache = {}

    def _lookup(sid, it):
        """按优先级找正确歌名：歌单行 → song_meta → 搜歌手串按 hash 认回。都失败返回 (None, 原因)。"""
        h = str(sid)[3:].lower()
        m = cache.get(h)
        if isinstance(m, dict) and m.get("name") and m.get("name") != "?":
            return m, ""
        if src is None:
            return None, "没有音源句柄"
        try:
            return src.song_meta(sid), ""
        except Exception as e:
            why = str(e)
        # 兜底：旧接口认不出 hash 时，用「歌手串」（= 旧的错误歌名）搜歌，按 hash 相等认回原曲。
        # 只认 hash 完全一样的那一条（同一首歌），不拿搜索结果里的别的版本替换。
        try:
            kw = str(it.get("artists") or it.get("title") or "").strip()
            for r in (src.search(kw, page=1, limit=20) or []):
                if str(r.get("id") or "").lower() == str(sid).lower():
                    nm = str(r.get("name") or "").strip()
                    ar = str(r.get("artists") or "").strip()
                    if nm and nm != "?":
                        return {"name": nm, "artists": ar, "album": r.get("album") or ""}, ""
        except Exception:
            pass
        return None, why

    fixed = 0
    for sid, it, old_fn in cands:
        m, why = _lookup(sid, it)
        if not m:
            log.info("  [跳过] %s：查不到正确歌名（%s）", old_fn, why or "没有可用的歌曲信息")
            continue
        t2 = str(m.get("name") or "").strip()
        a2 = str(m.get("artists") or "").strip()
        if not t2 or t2 == "?" or _is_misnamed({"title": t2, "artists": a2}):
            log.info("  [跳过] %s：查到的歌名还是歌手串（%s / %s），不猜", old_fn, t2, a2)
            continue
        if _name_key(t2) == _name_key(it.get("title") or "") and _name_key(a2) == _name_key(it.get("artists") or ""):
            it.update({"title": t2, "artists": a2})
            continue
        ext = os.path.splitext(old_fn)[1].lstrip(".").lower() or str(it.get("ext") or "mp3")
        new_fn = track_filename({"id": sid, "name": t2, "artists": a2}, ext)
        if os.path.normcase(new_fn) != os.path.normcase(old_fn) and os.path.exists(os.path.join(primary, new_fn)):
            new_fn = "%s (%s).%s" % (os.path.splitext(new_fn)[0][:66], str(sid)[-4:], ext)
        if os.path.normcase(new_fn) == os.path.normcase(old_fn):
            # 文件名本来就对（比如「歌手串 - 歌手串」碰巧和期望格式同形），只改 state 里的歌名/歌手
            it.update({"title": t2, "artists": a2})
            fixed += 1
            log.info("  改标签：%s（歌名→%s，歌手→%s）", old_fn, t2, a2 or "?")
            continue
        if dry_run:
            log.info("  [dry-run] 改名：%s → %s（歌手 %s）", old_fn, new_fn, a2 or "?")
            fixed += 1
            continue
        old_path = os.path.join(primary, old_fn)
        new_path = os.path.join(primary, new_fn)
        try:
            os.replace(old_path, new_path)
        except Exception as e:
            log.info("  改名失败 %s：%s（保留原文件）", old_fn, _human(e))
            continue
        for d in extra_dirs:
            try:
                old_extra = os.path.join(d, old_fn)
                if os.path.exists(old_extra):
                    os.remove(old_extra)
            except Exception as e:
                log.info("  [警告] 副目录旧文件删不掉 %s：%s（请手动删掉）", old_fn, _human(e))
            try:
                link_or_copy(new_path, os.path.join(d, new_fn))
            except Exception as e:
                log.info("  [警告] 复制到 %s 失败：%s", d, _human(e))
        write_tags(new_path, ext, {"name": t2, "artists": a2, "album": m.get("album") or ""})
        it.update({"file": new_fn, "ext": ext, "title": t2, "artists": a2})
        fixed += 1
        log.info("  改名：%s → %s（歌手：%s）", old_fn, new_fn, a2 or "?")
    if fixed and not dry_run:
        save_state(state)
    log.info("错名修复完成：%d / %d 首", fixed, len(cands))
    return fixed


def set_state_dir(music_dir):
    """按 music 目录反推 runner，把状态文件定位到 runner 下。

    状态文件必须跟 runner 走（见 STATE_NAME 处的长注释）。music_dir 形如
    ``<runner>\\plugins\\gta6-custom-radio\\music``，用 _runner_from_music_dir
    反推（它还会校验路径形状，不像就返回 None）。
    推断失败（玩家自定义了 music_dir / 目录结构不对）时退回 tools\\ 老位置 ——
    宁可继续用旧位置，也不能因为路径猜错就丢掉玩家的状态。

    顺带做一次性迁移：runner 下没有状态、但 tools\\ 里有老的 sync_state.json
    时，把老的复制过去（**用 copy 不用 move**，老文件留作回滚）。
    """
    global STATE_PATH
    runner = _runner_from_music_dir(music_dir) if music_dir else None
    if not runner or not os.path.isdir(runner):
        STATE_PATH = LEGACY_STATE_PATH
        return STATE_PATH

    target = os.path.join(runner, STATE_NAME)
    if (not os.path.exists(target)) and os.path.isfile(LEGACY_STATE_PATH):
        try:
            shutil.copy2(LEGACY_STATE_PATH, target)
            logging.getLogger("sync").info(
                "[迁移] 歌曲池状态搬到 runner：%s（老文件留在 tools\\ 可回滚）", target)
        except Exception:
            STATE_PATH = LEGACY_STATE_PATH
            return STATE_PATH
    STATE_PATH = target
    return STATE_PATH


def load_state():
    for _try in range(8):
        if not os.path.exists(STATE_PATH):
            break
        try:
            with open(STATE_PATH, "r", encoding="utf-8") as f:
                d = json.load(f)
            if not isinstance(d, dict):
                raise ValueError("state 不是 JSON 对象")
            # schema 版本：老文件没有这个字段，读进来补上，下次 save_state 落盘
            # （只读模式下不会写盘，内存里补上即可）
            d.setdefault("schema", STATE_SCHEMA)
            d.setdefault("tracks", {})
            d.setdefault("seen", [])
            # 跨源兜底待重试表（2026-12-22）：{原 sid: {name, artists, duration, kind, provider, tried, ts}}
            d.setdefault(CROSS_PENDING_KEY, {})
            if not isinstance(d.get(CROSS_PENDING_KEY), dict):
                d[CROSS_PENDING_KEY] = {}
            return d
        except PermissionError:
            # 写入方正在 replace 的瞬间（Windows 文件被占用）→ 稍等再读，别当成「没有 state」返回空池
            time.sleep(0.05)
            continue
        except Exception:
            break
    return {"schema": STATE_SCHEMA, "tracks": {}, "seen": [], CROSS_PENDING_KEY: {}}


def prune_missing_tracks(state, music_dir, log=None):
    """把 state 里「文件已经不在 music 目录」的记录清掉（状态与磁盘对账）。

    为什么必须清：状态文件自 v1.5.2 起放在 runner 下，换包 / 重装不丢（这是好事），
    但玩家手动删歌、整个替换 music 目录、或旧状态残留时，tracks 里会留下「幽灵记录」——
    文件早就不在盘上了，却还算在池子里。后果：
      1. 面板 / --summary 的「歌曲数量」虚高（实测 state 100 首、磁盘只有 30 首）；
      2. `want = pool_target - len(tracks)` 算成 0，同步以为池子已满，永远不会补歌；
      3. 缩池 / 换血的 len(tracks) 判断全部失真。
    只清「文件不在」的条目（不碰磁盘上的文件）；返回清掉的条数。
    """
    tracks = state.get("tracks") or {}
    if not music_dir or not os.path.isdir(music_dir):
        return 0
    gone = []
    for sid, it in list(tracks.items()):
        fn = (it or {}).get("file", "")
        # 只认纯文件名：被改过的路径（..\\ 之类）绝不去 music 目录外找文件
        ok = bool(fn) and os.path.basename(fn) == fn and os.path.isfile(os.path.join(music_dir, fn))
        if not ok:
            gone.append(sid)
    for sid in gone:
        tracks.pop(sid, None)
    if gone and log:
        log.info("[修复] 有 %d 条状态记录的文件已不在 music 目录，已清理（磁盘上的文件不动）", len(gone))
    return len(gone)


def adopt_existing_files(st, music_dir, log=None):
    """把 music 目录里存在、但 state 没登记的音频补登记进 tracks。

    为什么必须补：tracks 不准会导致两个后果——
      1. 缩池判断 len(tracks) > pool_target 失效，池子能无限膨胀；
      2. want = pool_target - len(tracks) 偏大，把已有歌曲再下一遍（重复下载）。
    典型成因：--restore 用 shutil.move 移回文件（保留原 mtime）但没写 state；
             或 state 文件被删/上次运行被强杀；**或玩家自己往 music 里拖了歌**。

    已有登记的一律不动（按 file 字段比对），只补缺的。
    返回补进来的条数。

    ⚠ 关键：本地补登记的歌用 `ts = 现在`，**不是文件 mtime**。
      原因见 retire_tracks 的注释：缩池/换血按 ts 从旧到新退歌。玩家从别处
      拷进来的老歌 mtime 可能是好几年前的，用 mtime 会让它排到最前面，
      下次换血第一个就被搬进 removed-music —— 玩家自己放进去的歌被脚本删掉，
      这是最不能接受的 bug。用「发现它的时刻」当 ts，等价于「它是最新的」，
      要退也只会在网易云自己下的那批里退。
    """
    tracks = st.setdefault("tracks", {})
    if not music_dir or not os.path.isdir(music_dir):
        return 0

    known_files = set(it.get("file", "") for it in tracks.values())
    adopted = 0
    now = time.time()
    for fn in sorted(os.listdir(music_dir)):
        if os.path.splitext(fn)[1].lower() not in AUDIO_EXTS:
            continue
        p = os.path.join(music_dir, fn)
        if not os.path.isfile(p):
            continue
        stem = os.path.splitext(fn)[0]
        # 文件名拆分交给 split_song_name（能吃掉「01. 」序号、「(1)」副本后缀、
        # 「歌名_歌手」「歌手-歌名」这些玩家自己命名的常见写法）
        title, artists = split_song_name(stem)
        key = "file:" + fn          # 合成 key：不冒充真实 song id
        if key in tracks or fn in known_files:
            continue
        tracks[key] = {
            "file": fn,
            "title": title.strip(),
            "artists": artists.strip(),
            "ext": os.path.splitext(fn)[1].lstrip(".").lower(),
            "br": 0,
            # ⚠ 用 now 不用 mtime：玩家的老文件 mtime 可能很早，
            #   用 mtime 会让它变成「最旧的歌」而被换血优先退掉。
            "ts": now,
            "adopted": True,        # 标记：来自本地扫描，非本次下载
        }
        adopted += 1
    if adopted and log:
        log.info("[修复] 有 %d 首歌只在磁盘上、没进同步状态，已补登记（不会重复下载，也不会被换血优先退掉）", adopted)
    return adopted



def _replace_retry(tmp, dst, attempts=30, delay=0.05):
    """os.replace 占用重试（Windows）。

    2026-12-23 实测：同步每下一首歌 save_state 一次，面板每 1.5 秒轮询读 .radio_state.json；
    读取方（open 未带 FILE_SHARE_DELETE）还没关文件的几毫秒里 os.replace 会抛
    PermissionError: [WinError 5] 拒绝访问 → 整个同步崩掉（日志「出错了，同步没有完成」）。
    读取是瞬时的，退避重试约 2 秒基本必过（WinError 5/32/33 都按被占用处理）。
    """
    last = None
    for i in range(attempts):
        try:
            os.replace(tmp, dst)
            return
        except OSError as e:
            if getattr(e, "winerror", None) in (5, 32, 33) or isinstance(e, PermissionError):
                last = e
                time.sleep(delay if i < 10 else delay * 2)
                continue
            raise
    raise last


def save_state(st):
    """把状态写盘。

    READ_ONLY 置位时**直接返回、一个字节都不写**。为什么不靠各调用点自己判断：
    save_state 有 10 个调用点，逐个加 `if not read_only` 一定漏（这轮就漏了
    --summary 头部那个，导致「只看概况」也把 100 首歌标成 adopted 写进磁盘）。
    收口到唯一写盘口，比在每个分支上撒判断可靠。
    """
    if READ_ONLY:
        return
    st["schema"] = STATE_SCHEMA
    # 临时文件名带 pid + 线程号：同步进程与面板（删歌 / 保存设置）同时 save_state 不会抢同一个 .tmp
    tmp = "%s.%d.%d.tmp" % (STATE_PATH, os.getpid(), threading.get_ident())
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False, indent=1)
        _replace_retry(tmp, STATE_PATH)
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        raise
    write_playlist_lib(st)


# 游戏内歌单页读的数据文件（由本模块在每次 save_state 后重写，见 write_playlist_lib）
PLAYLIST_LIB_REL = os.path.join("scripts", "lib", "netease_playlist.luau")
_PLAYLIST_SRC_ORDER = ("netease", "qq", "kugou", "local", "other")
_PLAYLIST_SRC_NAME = {"netease": "网易云", "qq": "QQ", "kugou": "酷狗", "local": "本地", "other": "其他"}


def _playlist_source(key):
    """状态 key → 来源代号（和 panel._song_source 一致）：纯数字=网易云；qq:/kg:/file: 前缀；其余 other。"""
    k = str(key or "")
    if k.startswith("qq:"):
        return "qq"
    if k.startswith("kg:"):
        return "kugou"
    if k.startswith("file:"):
        return "local"
    if k.isdigit():
        return "netease"
    return "other"


def _luau_str(s):
    """Python 字符串 → Lua 字符串字面量（JSON 转义和 Lua 兼容；残留 \\uXXXX 不是 Lua 语法，兜底换空格）。"""
    out = json.dumps(str(s or ""), ensure_ascii=False)
    return re.sub(r"\\u[0-9a-fA-F]{4}", " ", out)


def _ascii_display(text):
    """歌单页显示用的 ASCII 文本：ui_kit 的游戏字体没有中文字形（中文全显示成 ?）。
    中文按拼音转写（pypinyin；没装就丢掉非 ASCII），英文/数字原样保留。"""
    s = str(text or "")
    if not s or all(ord(c) < 128 for c in s):
        return s
    try:
        from pypinyin import lazy_pinyin
        parts = lazy_pinyin(s)
    except Exception:
        parts = list(s)
    out = []
    for part in parts:
        for ch in part:
            o = ord(ch)
            if o < 32 or o == 127:
                out.append(" ")
            elif o < 128:
                out.append(ch)
            elif o >= 0x4E00 and o <= 0x9FFF:
                out.append(ch)  # 没装 pypinyin 时保留中文原样（仍会显示 ?，但至少不丢歌）
    txt = " ".join("".join(out).split())
    return txt or "Track"


# 歌单页中文字形图集（ui_kit_draw.luau 在游戏字体缺字形时回退用它画中文）
CJK_CELL = 40              # 每个字在 40x40 格子里居中
CJK_EM = 34                # PIL 渲染字号
CJK_COLS = 51              # 51x51 = 2601 个格子（2040x2040 像素）
CJK_UI_CHARS = "全部网易云酷狗本地歌单首页播放关闭上一页下下一页来源选择返回正在空未知暂无歌曲按确认操作列表加载中请稍候切换筛选左右翻页第共首"
# 歌单页脚本里新增的界面文案（设置标签 / 三档提示说明等）都要进图集：直接收集脚本里所有非 ASCII 字符，
# 免得以后改字又出现 ? 乱码（2026-12-28 设置标签乱码的根因就是静态表没跟上新文案）。
CJK_UI_SOURCES = (os.path.join("mod", "scripts", "netease_playlist.luau"),)


def _script_ui_chars():
    out = set()
    root = os.path.dirname(HERE)
    for rel in CJK_UI_SOURCES:
        try:
            with open(os.path.join(root, rel), "r", encoding="utf-8", errors="replace") as f:
                for ch in f.read():
                    if ord(ch) > 127:
                        out.add(ch)
        except OSError:
            pass
    return out


def _find_cjk_font():
    windir = os.environ.get("WINDIR") or r"C://Windows"
    for name in ("msyhbd.ttc", "msyh.ttc", "simhei.ttf"):
        fp = os.path.join(windir, "Fonts", name)
        if os.path.isfile(fp):
            return fp
    return None


def write_cjk_atlas(st):
    """生成歌单页中文字形图集（PNG + glyph 表）到 <runner>/scripts/lib：
       netease_cjk_atlas.png / netease_cjk_font.luau
    ui_kit_draw.luau 在游戏字体缺字形时用它回退画中文（VISE 的游戏字体图集 / load_font 都只有拉丁字形）。
    charset 没变就复用已有文件（按 charset hash 判断）。失败 / 没装 Pillow 返回 0（歌单页退回拼音 d 字段）。
    """
    try:
        from PIL import Image, ImageDraw, ImageFont
    except Exception:
        return 0
    try:
        if os.path.basename(STATE_PATH) != STATE_NAME:
            return 0
        runner = os.path.dirname(STATE_PATH)
        lib_dir = os.path.join(runner, "scripts", "lib")
        if not os.path.isdir(lib_dir):
            return 0
        tracks = (st or {}).get("tracks") or {}
        chars = set(CJK_UI_CHARS) | _script_ui_chars()
        for _, it in tracks.items():
            it = it or {}
            for k in ("title", "artists"):
                for ch in str(it.get(k) or ""):
                    if ord(ch) > 127:
                        chars.add(ch)
        chars = sorted(chars)
        sig = hashlib.sha1("".join(chars).encode("utf-8")).hexdigest()[:12]
        font_path = os.path.join(lib_dir, "netease_cjk_font.luau")
        png_path = os.path.join(lib_dir, "netease_cjk_atlas.png")
        if os.path.isfile(font_path) and os.path.isfile(png_path):
            try:
                with open(font_path, "r", encoding="utf-8", errors="replace") as f:
                    head = f.read(200)
                if ("charset: " + sig) in head:
                    return len(chars)
            except Exception:
                pass
        fp = _find_cjk_font()
        if not fp:
            return 0
        max_chars = CJK_COLS * CJK_COLS
        if len(chars) > max_chars:
            chars = chars[:max_chars]
        font = ImageFont.truetype(fp, CJK_EM)
        side = CJK_COLS * CJK_CELL
        img = Image.new("RGBA", (side, side), (0, 0, 0, 0))
        dr = ImageDraw.Draw(img)
        glyphs = []
        for i, ch in enumerate(chars):
            cx = (i % CJK_COLS) * CJK_CELL
            cy = (i // CJK_COLS) * CJK_CELL
            try:
                bbox = font.getbbox(ch)
                w = bbox[2] - bbox[0]
                h = bbox[3] - bbox[1]
                ox = cx + (CJK_CELL - w) // 2 - bbox[0]
                oy = cy + (CJK_CELL - h) // 2 - bbox[1]
                dr.text((ox, oy), ch, font=font, fill=(255, 255, 255, 255))
            except Exception:
                pass
            glyphs.append((ord(ch), cx, cy, CJK_CELL, CJK_CELL, 0, CJK_CELL))
        tmp_png = png_path + ".tmp"
        img.save(tmp_png, "PNG", compress_level=6)
        os.replace(tmp_png, png_path)
        gtxt = ", ".join("%d, %d, %d, %d, %d, %d, %d" % g for g in glyphs)
        text = (
            "-- generated by tools/sync_radio.py; do not edit by hand\n"
            "-- charset: %s | chars: %d | font: %s\n"
            "return {\n"
            '  file = "lib/netease_cjk_atlas.png",\n'
            '  name = "netease_cjk_atlas",\n'
            "  width = %d, height = %d, size = %d, pad = -4,\n"
            "  glyphs = { %s },\n"
            "}\n"
        ) % (sig, len(chars), os.path.basename(fp), side, side, CJK_CELL, gtxt)
        tmp = font_path + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, font_path)
        return len(chars)
    except Exception:
        return 0


def refresh_cjk_atlas_for_runner(runner):
    """按 runner 现有歌池状态重生成中文字形图集（安装 / 升级后调用，补上新界面文案的字）。
    不落盘状态、不改全局 STATE_PATH 之外的任何东西；失败返回 0（保留旧图集或退回英文界面）。"""
    global STATE_PATH, READ_ONLY
    old_path, old_ro = STATE_PATH, READ_ONLY
    try:
        music_dir = os.path.join(runner, "plugins", "gta6-custom-radio", "music")
        set_state_dir(music_dir)
        if os.path.basename(STATE_PATH) != STATE_NAME:
            return 0
        READ_ONLY = False
        st = load_state()
        return write_cjk_atlas(st)
    except Exception:
        return 0
    finally:
        STATE_PATH = old_path
        READ_ONLY = old_ro


def write_playlist_lib(st):
    """把当前歌曲池写成 <runner>/scripts/lib/netease_playlist.luau（游戏内歌单页 require 它）。

    调用时机：save_state() 每次写盘后（同步 / 删歌 / 清空 / 手动拖歌后重新读取都走这里）。
    不写任何失败路径：异常吞掉返回 0，绝不让歌单页的生成拖垮同步。
    state 还是老的 tools/sync_state.json（没找到 runner）或 runner 里还没部署 Mod 时跳过。
    """
    try:
        if os.path.basename(STATE_PATH) != STATE_NAME:
            return 0
        runner = os.path.dirname(STATE_PATH)
        lib_dir = os.path.join(runner, "scripts", "lib")
        if not os.path.isdir(lib_dir):
            return 0
        tracks = (st or {}).get("tracks") or {}
        rows = []
        for key, it in tracks.items():
            it = it or {}
            title = str(it.get("title") or "").strip()
            if not title:
                fn = str(it.get("file") or "")
                title = os.path.splitext(os.path.basename(fn))[0]
            artists = str(it.get("artists") or "").strip()
            fn = str(it.get("file") or "")
            rows.append((float(it.get("ts") or 0), title, artists, _playlist_source(key), fn))
        rows.sort(key=lambda r: r[0])
        counts = {}
        lines = []
        for _, title, artists, src, fn in rows:
            counts[src] = counts.get(src, 0) + 1
            # d = 游戏内显示名（ASCII/拼音；游戏字体没有中文，直接显示中文会全是 ?）
            disp = title if artists == "" else (title + " - " + artists if title else artists)
            disp = _ascii_display(disp)
            lines.append("    { t = %s, a = %s, d = %s, s = %s, f = %s }," % (
                _luau_str(title), _luau_str(artists), _luau_str(disp), _luau_str(src), _luau_str(fn)))
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        summary = " / ".join("%s %d" % (_PLAYLIST_SRC_NAME[k], counts.get(k, 0)) for k in _PLAYLIST_SRC_ORDER)
        text = (
            "-- generated by tools/sync_radio.py; do not edit by hand\n"
            "-- 预生成: %s | 歌曲 %d 首（%s）\n"
            "return {\n"
            "  count = %d,\n"
            "  songs = {\n%s%s\n"
            "  },\n"
            "}\n"
        ) % (stamp, len(rows), summary, len(rows), "\n".join(lines), "\n" if lines else "")
        target = os.path.join(runner, PLAYLIST_LIB_REL)
        tmp = target + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, target)
        write_cjk_atlas(st)
        return len(rows)
    except Exception:
        return 0


# ---------------------------------------------------------------------- 文件名 / 标签
def safe_name(text):
    s = _BAD.sub(" ", str(text or ""))
    s = re.sub(r"\s+", " ", s).strip().strip(".")
    return s.strip()


# split_song_name 已收拢到 nr/song_name.py（唯一真源，lyrics_pregen.py 也 import 它；
# 回归测试 tools/test_split_song_name.py 进 CI）。这里不再保留副本。


def track_filename(meta, ext):
    title = safe_name(meta.get("name") or meta.get("id"))
    artists = re.sub(r"\s*、\s*", "、", safe_name((meta.get("artists") or "").replace("/", "、")))
    base = ("%s - %s" % (title, artists)) if artists else title
    base = base[:70].rstrip(" .-")
    return "%s.%s" % (base or meta["id"], ext)


def _stem_key(fn):
    """把文件名归一成去重指纹：去掉扩展名和 () 后缀，压缩空白、统一小写。"""
    stem = os.path.splitext(os.path.basename(fn))[0]
    stem = re.sub(r"\s*\([0-9a-fA-F]{4}\)$", "", stem)   # 去掉 track_filename 加的 (sid) 后缀
    stem = re.sub(r"\s+", " ", stem).strip().lower()
    return stem


def write_tags(path, ext, meta):
    """给下载的文件写 标题/歌手/专辑 标签，游戏里轮盘就能显示「标题 + 艺人」。"""
    ext = ext.lower()
    try:
        if ext == "mp3":
            from mutagen.id3 import ID3, TIT2, TPE1, TALB
            try:
                tags = ID3(path)
            except Exception:
                tags = ID3()
            for k in ("TIT2", "TPE1", "TALB"):
                if k in tags:
                    del tags[k]
            tags.add(TIT2(encoding=3, text=meta.get("name") or ""))
            if meta.get("artists"):
                tags.add(TPE1(encoding=3, text=meta["artists"]))
            if meta.get("album"):
                tags.add(TALB(encoding=3, text=meta["album"]))
            tags.save(path)
        elif ext == "flac":
            from mutagen.flac import FLAC
            f = FLAC(path)
            f["title"] = meta.get("name") or ""
            if meta.get("artists"):
                f["artist"] = meta["artists"]
            if meta.get("album"):
                f["album"] = meta["album"]
            f.save()
        elif ext in ("m4a", "aac", "mp4"):
            from mutagen.mp4 import MP4
            f = MP4(path)
            f["\xa9nam"] = [meta.get("name") or ""]
            if meta.get("artists"):
                f["\xa9ART"] = [meta["artists"]]
            if meta.get("album"):
                f["\xa9alb"] = [meta["album"]]
            f.save()
        elif ext == "ogg":
            from mutagen.oggvorbis import OggVorbis
            f = OggVorbis(path)
            f["title"] = meta.get("name") or ""
            if meta.get("artists"):
                f["artist"] = meta["artists"]
            f.save()
    except Exception:
        pass  # 标签失败不影响播放：游戏会退回到文件名


def download_track(src, sid, meta, url, primary, extra_dirs, pool_files, pool_stems, log):
    """把一首歌（已拿到直链 url）下载落盘：临时文件 → 嗅探真实格式 → 定文件名 → 写标签 → 同步副目录。

    返回 (fname, ext)（最终落盘的文件名 / 真实扩展名）；同时把文件名加进 pool_files / pool_stems。
    失败直接抛异常（内容游戏播不了 → _UnplayableAudio；网络 / 文件过小 → IOError 等），
    临时 .nr_dl_*.part 一定清掉。
    主循环和跨源兜底（CrossFallback._try_one）共用这一份 —— 两处落盘规则必须完全一致。
    """
    ext = (meta.get("ext") or "mp3").lower().lstrip(".")
    # 先下到临时文件（扩展名用音源 ext 只是占位），下完嗅探真实格式再定最终文件名
    tmp_part = os.path.join(primary, ".nr_dl_%s.part" % hashlib.md5(
        ("%s|%s|%s" % (sid, meta.get("name"), meta.get("artists"))).encode("utf-8")).hexdigest()[:10])
    try:
        # ⚠ 下载用全新的 requests.get（**不带** src.http 的 Cookie）：酷狗 CDN 收到带 token/userid 的
        #   Cookie 会直接 502 Bad Gateway（实测带 Cookie 502、干净请求 200）；
        #   网易云 / QQ 的直链也不需要 cookie，只靠 download_headers 里的 UA / Referer。
        import requests as _requests
        with _requests.get(url, stream=True, timeout=40, headers=src.download_headers()) as r:
            r.raise_for_status()
            with open(tmp_part, "wb") as f:
                for chunk in r.iter_content(64 * 1024):
                    if chunk:
                        f.write(chunk)
        if os.path.getsize(tmp_part) < 32 * 1024:
            raise IOError("文件过小")
        kind = sniff_audio_file(tmp_part)
        if not _ext_playable(kind):
            # 内容游戏播不了（Ogg Opus / 认不出）：不落成假扩展名害玩家「没声」，明确报原因
            raise _UnplayableAudio(kind)
        real_ext = _ext_from_sniff(kind)
        if real_ext != ext:
            log.info("  音源标为 .%s，实际内容是 %s，按 .%s 保存：%s — %s",
                     ext, _sniff_label(kind), real_ext, meta.get("name"), meta.get("artists"))
        with _POOL_LOCK:
            # 并发同步时多首歌同时落盘：最终文件名判定 + replace + 登记池子集合必须原子，
            # 否则两首同名的都会看到「不在 pool_files」→ 后写的覆盖先写的（丢歌）。
            real_fname = track_filename(meta, real_ext)
            if real_fname in pool_files:
                real_fname = "%s (%s).%s" % (os.path.splitext(real_fname)[0][:66], sid[-4:], real_ext)
            dest = os.path.join(primary, real_fname)
            write_tags(tmp_part, real_ext, meta)
            os.replace(tmp_part, dest)
            if pool_files is not None:
                pool_files.add(real_fname)
            if pool_stems is not None:
                pool_stems.add(_stem_key(real_fname))
    except Exception:
        try:
            if os.path.exists(tmp_part):
                os.remove(tmp_part)
        except Exception:
            pass
        raise
    # 同步到副目录（最终文件已就位，读文件复制 / 硬链接互相不冲突）
    for d in extra_dirs:
        try:
            link_or_copy(dest, os.path.join(d, real_fname))
        except Exception as e:
            log.info("  [警告] 复制到 %s 失败：%s", d, _human(e))
    return real_fname, real_ext


# ---------------------------------------------------------------------- 歌单候选
def plan_all_expand(pool_target, tracks, all_ids, seen=None):
    """--all 用：算出「把所选歌单里的歌全部加进来」要不要自动扩容上限。

    返回 (new_pool_target, auto_expanded, n_fresh)：
      · fresh = 还没进池的歌（⚠ --all 是玩家在「歌单来源」点「保存」的明确意图，**不看 seen**：
        之前删掉 / 跳过没版权的歌也重新尝试 —— 能下的重新进池，VIP / 无版权会再次跳过）；
      · 需要装下的总量 = 现有池子 + fresh；超过当前上限就扩到刚好装下（只增不减，不缩池）。
    """
    fresh = [i for i in all_ids if i not in tracks]
    need = len(tracks) + len(fresh)
    if need > pool_target:
        return need, True, len(fresh)
    return pool_target, False, len(fresh)


def _warn_if_pool_short(now_count, pool_target, source_total, log):
    """歌曲池填不满时，给出可以直接照做的三条补救办法。

    为什么需要它：歌单里的歌比 pool_tracks 少时，脚本不会报错、照样退出码 0，
    结尾只有一句「当前歌曲池 20/100 首」，使用者根本不知道该改什么。
    这里把「为什么不够 + 三种改法」讲清楚，并直接指出配置文件位置。
    """
    if now_count >= pool_target:
        return
    log.info("=" * 62)
    log.info("歌曲池没填满：%d/%d 首（你的歌单里一共只有 %d 首可选）",
             now_count, pool_target, source_total)
    log.info("想凑够数量，任选一种（改完重新运行本脚本）：")
    log.info("  1) 多选几个歌单 —— 在面板「歌单来源」里多勾几个（自己的、收藏的都可以）；")
    log.info("     「每日推荐」每天刷新，多同步几次就能攒够")
    log.info("  2) 想用收藏的别人的歌单 —— 编辑 tools\\config.json 的 game_radio.playlists，填歌单链接里的数字 ID")
    log.info("  3) 或者把歌曲池上限改小到和歌单匹配 —— 在面板「歌曲池 → 更多操作」填个数，点「保存上限」")
    log.info("     当前上限 %d 首，歌单里只有 %d 首，可以改成 %d",
             pool_target, source_total, max(1, min(source_total, pool_target)))
    log.info("=" * 62)


def collect_candidates(src, uid, tokens, log):
    """按 tokens 收集候选歌曲 id（三家统一语义，v2.0）。

    tokens 里的每个词：
      · fav        我喜欢的音乐（三家都需要登录）
      · daily      每日推荐（网易云有；QQ 没有→跳过；酷狗有但接口不稳→失败当空）
      · all_mine   我创建的全部歌单
      · 歌单 id    直接取该歌单（网易云纯数字；QQ 是歌单 tid；酷狗是 collection_… 或 list:…）
    返回 (ids, labels)：ids 已去重保序，labels 是给日志看的中文来源名。

    ⚠ 单条 token 失败只记日志继续 —— 比如 QQ 没有「每日推荐」，不该让整个同步失败。
    """
    ids, labels = [], []

    def _add(part_ids, label):
        if part_ids:
            ids.extend(part_ids)
            labels.append(label)

    pls = None
    if any(str(t).strip() in ("fav", "all_mine") for t in tokens):
        try:
            pls = src.user_playlists(uid)
        except SourceError as e:
            log.info("读取账号歌单列表失败: %s（%s）", e, KIND_LABEL.get(e.kind, ""))
            if e.kind == KIND_AUTH:
                raise
            pls = []
    for tok in tokens:
        tok = str(tok).strip()
        if not tok:
            continue
        try:
            if tok == "fav":
                fav = next((p for p in (pls or []) if p.get("kind") == "fav"), None)
                if not fav:
                    log.info("找不到「我喜欢的音乐」歌单（可能未登录或该账号没有）")
                    continue
                info = src.playlist_info(fav["id"])
                _add(info["ids"], "我喜欢的音乐")
            elif tok == "daily":
                _add(src.daily_ids(), "每日推荐")
            elif tok == "all_mine":
                for p in (pls or []):
                    if p.get("kind") != "created":
                        continue
                    info = src.playlist_info(p["id"])
                    _add(info["ids"], p["name"])
            else:
                info = src.playlist_info(tok)
                if not info["ids"]:
                    continue
                _add(info["ids"], info["name"] or ("歌单 " + tok))
        except SourceError as e:
            log.info("歌单 %s 读取失败: %s（%s）", tok, e, KIND_LABEL.get(e.kind, ""))
        except Exception as e:
            log.info("歌单 %s 读取失败：%s", tok, _human(e))
    seen, uniq = set(), []
    for i in ids:
        if i not in seen:
            seen.add(i)
            uniq.append(i)
    return uniq, labels


def resolve_pool(args_pool, prefs, gr, default=30):
    """算出本次沿用的歌曲池上限（--pool 的优先级最高）。

    ⚠ 这里必须用 `is not None` 判断，不能写 `args.pool or prefs.get(...)` ——
      那样 `--pool 0` 会被 falsy 吞掉，退回 prefs 里的旧值（v1.5.4 遗留 bug，v2.0 修）。
      0 / 负数按 POOL_MIN 处理（池子至少 1 首）；超过 POOL_MAX 截到 5000。
    """
    val = None
    if args_pool is not None:
        val = args_pool
    elif prefs.get("pool_tracks") not in (None, ""):
        val = prefs.get("pool_tracks")
    elif gr.get("pool_tracks") not in (None, ""):
        val = gr.get("pool_tracks")
    else:
        val = default
    try:
        n = int(val)
    except Exception:
        n = int(default)
    return max(P.POOL_MIN, min(P.POOL_MAX, n))


def retire_tracks(state, tracks, dirs, n_remove, log, dry_run=False):
    """把最旧的 n_remove 首歌从池里退掉：直接从 music 目录删除本地文件（不再留 removed-music）。

    返回实际退掉的数量。--rotate 换血和「池子超额自动缩池」都走这里。

    ⚠ 两条硬保护，都是为了不碰玩家自己放进去的歌：
      1. `adopted=True` 的歌**永远不退**。这类是玩家手动拖进 music 的，
         脚本没权替他决定去留 —— 哪怕池子超了也不动它。
         （sync_radio 自己下的歌没有 adopted 标记，正常参与换血。）
      2. 排序用 ts 从旧到新，而 adopt_existing_files 给补登记的歌写的是
         「发现时刻」而不是文件 mtime，所以玩家的老文件不会被误判成最旧。
    """
    if n_remove <= 0 or not tracks:
        return 0

    # 只从「脚本自己下的」里挑要退的歌；玩家的歌（adopted）直接排除
    candidates = [(sid, it) for sid, it in tracks.items() if not it.get("adopted")]
    skipped_player = len(tracks) - len(candidates)
    if skipped_player and log:
        log.info("跳过 %d 首玩家自己添加的歌（不参与退池）", skipped_player)

    items = sorted(candidates, key=lambda kv: kv[1].get("ts", 0))
    n_remove = min(n_remove, len(items))
    if n_remove <= 0:
        if skipped_player and log:
            log.info("[注意] 池子里只剩玩家自己的歌了，没有可退的网易云歌曲。")
        return 0

    removed = 0
    for sid, it in items[:n_remove]:
        if not dry_run:
            fn = it.get("file", "")
            # 只接受纯文件名：state 里若是被改过的路径（..\\ 之类），绝不跟着它删 music 目录之外的文件
            if not fn or os.path.basename(fn) != fn:
                continue
            for d in dirs:
                src = os.path.join(d, fn)
                if os.path.exists(src):
                    try:
                        os.remove(src)
                    except Exception:
                        pass
            tracks.pop(sid, None)
        removed += 1
    if removed and not dry_run and log:
        log.info("已把最旧的 %d 首从歌曲池删除（本地文件一并删除）", removed)
    return removed


def remove_tracks(state, keys, dirs, log, dry_run=False):
    """把玩家点名的歌从歌曲池删掉：直接从 music 目录删除本地文件（不再移到 removed-music）。

    和 retire_tracks（按最旧 N 首退池）的区别：
      · 这是**玩家点名删的某一首**，不看 adopted（玩家自己放进去的歌也能删）；
      · 删掉的 id 记进 seen —— 之后「同步歌单（补满）」不会再把它抽回来
        （除非清空已播放记录重新随机）。
    返回实际删掉的数量。
    """
    tracks = state.get("tracks") or {}
    keys = [str(k) for k in (keys or []) if str(k)]
    picked = [(k, tracks[k]) for k in keys if k in tracks]
    if not picked:
        return 0
    removed = 0
    for sid, it in picked:
        fn = it.get("file", "")
        # 只接受纯文件名：state 里若是被改过的路径（..\\ 之类），绝不跟着它删 music 目录之外的文件
        if not fn or os.path.basename(fn) != fn:
            continue
        if dry_run:
            removed += 1
            continue
        for d in dirs:
            src = os.path.join(d, fn)
            if os.path.exists(src):
                try:
                    os.remove(src)
                except Exception:
                    pass
        tracks.pop(sid, None)
        if sid not in (state.get("seen") or []):
            state.setdefault("seen", []).append(sid)
        removed += 1
    if removed and not dry_run:
        log.info("已删除 %d 首歌（本地文件一并删除；同步时不会再抽到它们）", removed)
    return removed


# ---------------------------------------------------------------------- 主流程
# 根目录唯一入口 bat 的名字（玩家双击它打开本地面板；提示文案里统一引用这里）


def wipe_pool(state, dirs, log, dry_run=False):
    """清空歌曲池：直接把 music 目录里的音频文件删掉（不再移到 removed-music），清空 tracks/seen。

    删除后不可恢复；pool_tracks（池子上限）不动 —— 清空只是把池子腾空，上限是玩家自己的设置。
    返回被删掉的音频数（dry_run 时返回「会删掉多少」）。
    """
    tracks = state.setdefault("tracks", {})
    deleted = 0
    for idx, d in enumerate(dirs):
        try:
            names = sorted(os.listdir(d))
        except Exception:
            continue
        for fn in names:
            if os.path.splitext(fn)[1].lower() not in AUDIO_EXTS:
                continue
            src = os.path.join(d, fn)
            if not os.path.isfile(src):
                continue
            if dry_run:
                if idx == 0:
                    deleted += 1
                continue
            try:
                os.remove(src)
                if idx == 0:
                    deleted += 1
            except Exception as e:
                log.info("  删除失败 %s：%s", fn, _human(e))
    if dry_run:
        return deleted
    tracks.clear()
    state["seen"] = []
    state[CROSS_PENDING_KEY] = {}      # 清空歌曲池后，跨源兜底待重试表也一并清掉
    return deleted


def run_sync_pipeline(candidates, tried, want, max_attempts, workers, fetch_one, handle):
    """并发同步调度器（2026-12-23）：按 candidates 顺序提交，最多 workers 首在途，谁先完成谁回调。

    · fetch_one(sid) 在线程池里跑（取流 + 下载落盘：网络 I/O，慢）；
    · handle(result) 始终在主线程串行跑（改 tracks / seen / state、跨源兜底、写日志）——
      状态不用加锁；handle 返回 True 表示「够了 / 该停」（added 达标、余额用完、连续未登录…），
      调度器随即停止提交新歌，已在途的等它们跑完（最多多 workers-1 首，handle 仍会处理）。
    · 失败 / 跳过也会立刻补提交下一首；attempts（实际提交首数）到 max_attempts 后不再提交。
    · tried 集合在主线程里维护（提交前记入，和原串行循环「先 tried.add 再取流」一致）。
    返回 attempts（本次提交了多少首）。
    """
    workers = max(1, int(workers or 1))
    attempts = 0
    added_ok = 0          # 本次已成功（added / dry）的个数（只用于控制提交窗口，不替代 handle 的统计）
    stop = False
    it = iter(candidates)
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="sync") as ex:
        fut2sid = {}

        def fill():
            nonlocal attempts
            while (not stop and len(fut2sid) < workers and attempts < max_attempts
                   and added_ok + len(fut2sid) < want):
                sid = next(it, None)
                if sid is None:
                    return
                if sid in tried:
                    continue
                tried.add(sid)
                attempts += 1
                fut2sid[ex.submit(fetch_one, sid)] = sid

        fill()
        while fut2sid:
            done, _ = wait(list(fut2sid), return_when=FIRST_COMPLETED)
            for fut in done:
                sid = fut2sid.pop(fut)
                try:
                    r = fut.result()
                except Exception as e:
                    r = {"sid": sid, "outcome": "other_error", "err": e}
                if r.get("outcome") in ("added", "dry"):
                    added_ok += 1
                if handle(r):
                    stop = True
                fill()
    return attempts


def main():
    ap = argparse.ArgumentParser(
        description="同步账号歌单到游戏内「网易云电台」（支持 网易云音乐 / QQ 音乐 / 酷狗音乐）")
    ap.add_argument("--count", type=int, default=None, help="最多新增多少首（默认补满歌曲池）")
    ap.add_argument("--all", action="store_true",
                    help="把所选歌单里的歌全部加入歌曲池（不随机；现有上限装不下时自动扩容）")
    ap.add_argument("--quiet", action="store_true", help="不往控制台输出")
    ap.add_argument("--workers", type=int, default=0, metavar="N",
                    help="并发同步线程数（取流 + 下载并发；默认 %d，1 = 单线程）" % SYNC_WORKERS)
    ap.add_argument("--dry-run", action="store_true", help="只看会下载什么，不写文件")
    ap.add_argument("--list", action="store_true", help="列出当前歌曲池")
    ap.add_argument("--summary", action="store_true",
                    help="只看歌曲池概况（数量/占用/最旧最新几首），不逐首列出")
    ap.add_argument("--pool", type=int, default=None,
                    help="覆盖歌曲池数量（写进 runner 下的 .radio_prefs.json，换包/重装不丢；config.json 同步一份）")
    ap.add_argument("--show-pool", action="store_true",
                    help="只输出一个数字 = 当前应沿用的歌曲池上限（给面板的默认值用，不写任何文件）")
    ap.add_argument("--provider", default=None, metavar="P",
                    help="音源：netease（网易云）/ qq（QQ 音乐）/ kugou（酷狗音乐）；给了就切换并记住")
    ap.add_argument("--login", nargs="?", const="", default=None, metavar="P",
                    help="扫码登录某个音源（不带值 = 当前 provider）；不需要 music 目录")
    ap.add_argument("--wipe", action="store_true",
                    help="清空歌曲池：直接删除 music 里的音频文件（不可恢复），清空状态")
    ap.add_argument("--remove", default=None, metavar="KEY",
                    help="把指定歌曲从歌曲池删掉（直接删本地文件；多个用逗号分隔）。"
                         "面板「歌曲池 → 删除」走这个")
    ap.add_argument("--rotate", type=int, nargs="?", const=-1, default=None, metavar="N",
                    help="换血：退掉最旧的 N 首，再从歌单补同样多的新歌（只取和现有池子不重复的）。"
                         "不带数字 = 用当前 pool_tracks 的数量（面板「换一批」就是这么调的）")
    ap.add_argument("--source", default=None,
                    help="换血时从哪里找歌：fav（我喜欢的音乐）/ daily / all_mine / 歌单ID，"
                         "多个用逗号分隔。不填 = 用设置里的 playlists")
    ap.add_argument("--yes", action="store_true", help="不询问，直接执行（缩池 / --wipe 等）")
    ap.add_argument("--no-lyrics", action="store_true",
                    help="不同步/不预生成歌词（只维护歌曲文件）")
    ap.add_argument("--lyrics-only", action="store_true",
                    help="只按 music 目录里现有的文件重跑歌词预生成，不下载、不动歌单、"
                         "不需要登录。玩家自己往 music 里加了歌就用这个")
    ap.add_argument("--unadopt", action="store_true",
                    help="维护用：把「早期版本误标成 adopted 的网易云歌曲」清掉 adopted 标记，"
                         "让它们重新参与换血。老版本（state 里还没有真实 song id 时）会把脚本"
                         "自己下的歌也标成 adopted，导致可退候选变少。新装用户用不到这个。")
    args = ap.parse_args()
    # --show-pool 的 stdout 必须只有那个数字（面板用 subprocess 取），日志只进文件
    log = setup_log(args.quiet or args.show_pool)

    # 置位 --no-lyrics（_run_lyrics_pregen 里统一拦截，见那里的注释）
    global NO_LYRICS, READ_ONLY
    NO_LYRICS = bool(args.no_lyrics)
    READ_ONLY = bool(args.summary or args.dry_run or args.show_pool)

    # --provider / --login 的显式取值不认识就直接报错退出（不静默回默认，免得以为切过去了）
    if args.provider is not None and not is_valid_provider(args.provider):
        log.error("[错误] 不认识的音源「%s」；可选：netease（网易云）/ qq（QQ 音乐）/ kugou（酷狗音乐）",
                  str(args.provider)[:40])
        return 2
    if args.login is not None and args.login.strip() and not is_valid_provider(args.login):
        log.error("[错误] --login 不认识的音源「%s」；可选：netease（网易云）/ qq（QQ 音乐）/ kugou（酷狗音乐）",
                  str(args.login)[:40])
        return 2

    cfg = C.load_config()
    gr = cfg.get("game_radio") or {}
    dirs = resolve_music_dirs(gr)

    # ---- --login：扫码登录（不需要 music 目录、不需要 state、不需要已有登录态）
    if args.login is not None:
        cur = {}
        if dirs:
            _r = _runner_from_music_dir(dirs[0])
            if _r and os.path.isdir(_r):
                try:
                    cur = P.load_prefs(_r)
                except Exception:
                    cur = {}
        if args.login.strip():
            p = normalize_provider(args.login)
        else:
            p = _pick_provider(args, cur, cfg, log)
        return _do_login(p, log)

    if not dirs:
        if args.show_pool:
            print(resolve_pool(args.pool, {}, gr, 30))
            return 0
        log.info("找不到游戏电台 music 目录（follow_launcher=%s，配置=%s）",
                 gr.get("follow_launcher", True), gr.get("music_dir"))
        log.info("请确认 VISE + GTA6 Custom Radio 已装好（面板「工具」→「一键安装 / 更新」）")
        return 1
    primary, extra_dirs = dirs[0], dirs[1:]
    # 状态文件跟着 runner 走（必须在 load_state() 之前定位，否则读的还是老位置）
    set_state_dir(primary)
    state = load_state()
    tracks = state["tracks"]

    # 玩家设置（provider / pool_tracks / playlists / quality）也跟 runner 走：
    # 读 runner 下的 .radio_prefs.json，没有就回退到 config.json 的 game_radio.*
    # （config.json 是跟包走的，新版本解压到新目录后它的 pool_tracks 会回到 30）
    runner = _runner_from_music_dir(primary)
    if runner and not os.path.isdir(runner):
        runner = None
    prefs = P.load_prefs(runner) if runner else {}

    def _eff_pool():
        # 必须走 resolve_pool：--pool 0 不能被 `or` 吞掉（v2.0 修）
        return resolve_pool(args.pool, prefs, gr, 30)

    # 跨源兜底执行器（2026-12-22）：一次同步共用一个实例（登录探测缓存 / pending 表 / 成功失败计数都在这）
    fb = CrossFallback(state, tracks, dirs, log,
                       quality=prefs.get("quality") or gr.get("quality") or cfg.get("quality") or "exhigh",
                       pool_target=len(tracks) if len(tracks) > _eff_pool() else _eff_pool())

    # ---- 音源：--provider > runner 设置 > config.json > netease
    provider = _pick_provider(args, prefs, cfg, log)
    if not READ_ONLY and args.provider is not None:
        if runner and prefs.get("provider") != provider:
            try:
                prefs = dict(prefs)
                prefs["provider"] = provider
                _pby = prefs.get("playlists_by_provider")
                if isinstance(_pby, dict) and isinstance(_pby.get(provider), list) and _pby[provider]:
                    prefs["playlists"] = list(_pby[provider])   # 每个音源各自的歌单来源
                P.save_prefs(runner, prefs)
            except Exception as e:
                log.info("保存音源设置失败（不影响本次同步）：%s", _human(e))
        if args.provider is not None:
            try:
                if cfg.get("provider") != provider:
                    cfg["provider"] = provider
                    C.save_config(cfg)
                log.info("音源已切换为：%s（%s）", provider_name(provider), provider)
            except Exception as e:
                log.info("保存音源设置失败（不影响本次同步）：%s", _human(e))

    # 存量错名修复（2026-12-22）：旧版酷狗双歌手歌的歌名被写成歌手串（「歌手A、歌手B - 歌手A、歌手B.mp3」），
    # 歌词按错误歌名搜不到。只做一次（--lyrics-only / 同步歌单 / 池满提前返回前都走这里），
    # 只拿已保存登录态查（歌单行缓存 → song_meta → 搜歌手串按 hash 认回），拿不到就跳过，不猜。
    _repair_done = [False]

    def _repair_names():
        if _repair_done[0] or READ_ONLY:
            return
        _repair_done[0] = True
        try:
            _q = prefs.get("quality") or gr.get("quality") or cfg.get("quality") or "exhigh"
            # 错名的是酷狗歌（kg:）→ 固定用酷狗源查（有已保存的酷狗登录态就带上，没有也能匿名
            # 查 getSongInfo / search）；当前音源是网易云/QQ 时也不影响
            _kcookie = ""
            try:
                _kcookie = A.get_cookie("kugou") or ""
            except Exception:
                _kcookie = ""
            _ksrc = get_source("kugou", _kcookie)
            repair_misnamed_tracks(state, dirs, log, src=_ksrc, quality=_q, dry_run=False)
        except Exception as e:
            log.info("错名修复跳过（出错）：%s", _human(e))
        try:
            # 2026-12-23：歌名带音频扩展名（酷狗云歌单行 name 自带 .mp3）→ 不联网，直接去后缀改名/改标签/改 state
            repair_extname_tracks(state, dirs, log, dry_run=False)
        except Exception as e:
            log.info("扩展名修复跳过（出错）：%s", _human(e))

    if args.show_pool:
        # 给面板的「默认值」：沿用现有池子。
        # 上限、state 里登记数、盘上实际音频数三者取大 —— 保证「不改数量」不会缩池。
        try:
            n_disk = sum(1 for f in os.listdir(primary) if f.lower().endswith(AUDIO_EXTS))
        except Exception:
            n_disk = 0
        print(max(_eff_pool(), len(tracks), n_disk))
        return 0

    # ---- --lyrics-only：只按现有文件重抓歌词（玩家自己加歌的主路径）
    # 不下载、不碰 song pool、不需要登录。adopt 仍要跑，这样新加的歌
    # 既会进 state（不会被当无主文件），又能被歌词预生成扫到。
    if args.lyrics_only:
        adopted = adopt_existing_files(state, primary, log)
        if adopted:
            save_state(state)
        # 先修存量错名（改回正确歌名/歌手），改完这一轮歌词预生成就能按正确歌名找到歌词
        _repair_names()
        log.info("只重抓歌词：按 %s 里现有的 %d 个音频文件跑一遍",
                 primary, len([f for f in os.listdir(primary)
                              if f.lower().endswith(AUDIO_EXTS)]))
        _run_lyrics_pregen(dirs, log)
        return 0

    # ---- --unadopt：维护用。清掉早期版本「把脚本自己下的歌也标成 adopted」留下的标记。
    #
    # 为什么需要：adopted 的歌被 retire_tracks 硬保护（永不退池）。老版本的 state 里
    # 没有真实 song id，adopt_existing_files 只能用 "file:"+文件名 合成 key，于是
    # 连脚本自己下载的歌也变成了 adopted，可退候选就少了一大截。
    #
    # 判据（两条同时满足才清）：
    #   1. 文件名严格等于 `歌名 - 歌手` 或 `歌名`（track_filename 的产出格式）。
    #      玩家拖进来的文件很少正好长这样 —— 常见的是「01. 歌名」「歌名(1)」「歌名_歌手」。
    #   2. ts 落在一次「批量写入」里：要么与其他记录 ts 完全相同，要么间隔 <= 30 秒。
    #      玩家手动拖歌不会有这种密集节奏。
    #
    # ⚠ 踩过的坑：早期判据写的是 `if t2 != ts and 0 < abs(t2 - ts) <= 30`，
    #   用 `t2 != ts` 把「时间戳完全相同」给排除掉了 —— 恰恰排除了最典型的批量特征。
    #   adopt_existing_files() 里 `now = time.time()` 只算**一次**，一趟扫描补登记
    #   多少首，这些歌的 ts 就**完全一样**。于是 100 首补登记的歌被判成
    #   「时间上孤立、可能确实是玩家单独放的」，--unadopt 输出「0 首」，
    #   换血从此永远没有可退候选（retire_tracks 把 adopted 全部硬保护）。
    #   现在改成：同 ts 出现 >= 2 次即为批量；否则再看 30 秒邻域。
    # 建议先加 --dry-run 看一眼会清哪些。
    if args.unadopt:
        mine = [(k, it) for k, it in tracks.items() if it.get("adopted")]
        if not mine:
            log.info("没有 adopted 标记的歌，不需要处理")
            return 0
        times = sorted(it.get("ts", 0) for _, it in mine)
        # round 到毫秒：JSON 往返会带来浮点尾数差异，不同批次写同一时刻也可能差 1e-7
        time_counts = {}
        for t in times:
            k2 = round(t, 3)
            time_counts[k2] = time_counts.get(k2, 0) + 1

        def _in_burst(ts):
            # 同一时刻写入的多条 —— 一次扫描批量补登记的指纹
            if time_counts.get(round(ts, 3), 0) >= 2:
                return True
            # 间隔 30 秒内的连续写入 —— 批量下载的指纹
            for t2 in times:
                if 0 < abs(t2 - ts) <= 30:
                    return True
            return False

        targets = []
        for k, it in mine:
            fn = it.get("file", "")
            stem = os.path.splitext(fn)[0]
            title = (it.get("title") or "").strip()
            artists = (it.get("artists") or "").strip()
            expect = ("%s - %s" % (title, artists)) if artists else title
            if stem != expect:
                continue          # 文件名不是我们的格式 -> 大概率是玩家自己命名的，保留
            if not _in_burst(it.get("ts", 0)):
                continue          # 时间上孤立 -> 可能确实是玩家单独放的，保留
            targets.append(k)
        log.info("adopted 共 %d 首，其中判定为「脚本自己下的、被误标」的有 %d 首",
                 len(mine), len(targets))
        if args.dry_run:
            for k in targets:
                log.info("  [dry-run] 将清标记: %s", tracks[k].get("file"))
            log.info("预览模式：没有实际修改。")
            return 0
        for k in targets:
            tracks[k].pop("adopted", None)
        save_state(state)
        log.info("已清掉 %d 首的 adopted 标记，它们重新参与换血"
                 "（下次换歌可能会被删掉）", len(targets))
        return 0

    # ---- --remove：把点名的歌从歌曲池删掉（直接删本地文件，不再留 removed-music）
    # 面板「歌曲池 → 删除」直接调 remove_tracks()，命令行这个入口给脚本/测试用。
    # 和 --wipe 一样：非交互没 --yes 不执行；--dry-run 只预览。
    if args.remove:
        keys = [t.strip() for t in str(args.remove).split(",") if t.strip()]
        if not keys:
            log.info("[错误] --remove 需要歌曲 key（多个用逗号分隔）")
            return 2
        if not args.dry_run and not args.yes:
            if sys.stdin is not None and hasattr(sys.stdin, "isatty") and sys.stdin.isatty():
                log.info("将把 %d 首歌从歌曲池删除（本地文件一并删除，不可恢复）", len(keys))
                try:
                    ans = input("  确认删除？[y/N] ").strip().lower()
                except Exception:
                    ans = ""
                if ans not in ("y", "yes"):
                    log.info("已取消删除")
                    return 0
            else:
                log.info("[注意] --remove 是非交互运行：需要加 --yes 才会真的删除（--dry-run 只预览）")
                return 1
        n = remove_tracks(state, keys, dirs, log, dry_run=args.dry_run)
        if args.dry_run:
            log.info("[dry-run] 将删除 %d 首，没有实际修改", n)
            return 0
        if not n:
            log.info("歌曲池里没有这些歌：%s", ", ".join(keys))
            return 1
        save_state(state)
        return 0

    # ---- --wipe：清空歌曲池（直接删本地音频文件，不再留 removed-music）
    # 和缩池一样：把歌移出池子必须有玩家明确的同意 —— 交互式会问一句 y/N（默认 N），
    # 非交互（后台/管道）没 --yes 不执行；--dry-run 只预览。
    if args.wipe:
        n_before = len(tracks)
        if not args.dry_run and not args.yes:
            if sys.stdin is not None and hasattr(sys.stdin, "isatty") and sys.stdin.isatty():
                log.info("将清空歌曲池：直接删除 %s 里的音频（%d 首，不可恢复）",
                         primary, n_before)
                try:
                    ans = input("  确认清空？[y/N] ").strip().lower()
                except Exception:
                    ans = ""
                if ans not in ("y", "yes"):
                    log.info("已取消清空")
                    return 0
            else:
                log.info("[注意] --wipe 是非交互运行：需要加 --yes 才会真的清空（--dry-run 只预览）")
                return 1
        moved = wipe_pool(state, dirs, log, dry_run=args.dry_run)
        if args.dry_run:
            log.info("预览：会清空 %d 首音频和播放记录，没有实际修改", moved)
            return 0
        save_state(state)
        log.info("歌曲池已清空：删除了 %d 首歌的本地文件；池子上限仍是 %d 首", moved, _eff_pool())
        log.info("想重新补歌：面板「歌曲池」→ 点「同步歌单」，或在「歌曲池」→「歌单来源」里勾选新歌单再保存")
        _run_lyrics_pregen(dirs, log)
        return 0

    # 把「磁盘上有、state 没登记」的歌补进 tracks（state 被删过的、手动拖进来的都属这类），
    # 否则 want 会按 0 基数算，把已经存在的歌再下一遍。
    #
    # ⚠ 注意这段会对 --summary / --dry-run 也生效（补登记到内存，summary 才能算对数量），
    #   但落盘由 save_state() 里的 READ_ONLY 开关统一拦住 —— 只读模式一个字节都不写。
    #   踩过的坑见 save_state() 与 READ_ONLY 的注释。
    if dirs:
        # 先清掉文件已不在的幽灵记录（否则数量虚高、want 算成 0 永不补歌），
        # 再把磁盘上多出来的文件补登记；落盘由 save_state() 的 READ_ONLY 开关统一拦住。
        pruned = prune_missing_tracks(state, dirs[0], log)
        adopted = adopt_existing_files(state, dirs[0], log)
        if pruned or adopted:
            save_state(state)

    # ---- --summary（给面板「歌曲池」页用：只说结论，不刷屏）
    if args.summary:
        cap = _eff_pool()
        items = sorted(tracks.items(), key=lambda kv: kv[1].get("ts", 0))
        # 占用空间按磁盘上实际存在的音频文件算（和面板「歌曲池概况」同一口径）；
        # 只累加 state 里还在盘上的文件，state 与磁盘不一致时会少算（实测 305MB 显示成 11MB）。
        total_mb = 0.0
        try:
            for fn in os.listdir(primary):
                if fn.lower().endswith(AUDIO_EXTS):
                    try:
                        total_mb += os.path.getsize(os.path.join(primary, fn)) / 1048576.0
                    except Exception:
                        pass
        except Exception:
            pass
        print("  当前位置：%s" % primary)
        # 只标出「自己加的」有多少，配额仍按总量算（否则 want 会算错，见缩池注释）
        n_mine_s = sum(1 for it in tracks.values() if it.get("adopted"))
        print("  歌曲数量：%d 首（上限 %d 首）" % (len(tracks), cap))
        if n_mine_s:
            print("  其中 %d 首是补登记/你自己加的（换血时不会被退掉）" % n_mine_s)
        print("  占用空间：%.0f MB" % total_mb)
        if items:
            first = items[0][1].get("file", "")
            last = items[-1][1].get("file", "")
            print("  最旧的一首：%s" % first)
            print("  最新的一首：%s" % last)
        return 0

    # ---- --list
    if args.list:
        print("目标目录（共 %d 个）：" % len(dirs))
        for d in dirs:
            print("  -", d)
        items = sorted(tracks.items(), key=lambda kv: kv[1].get("ts", 0))
        print("歌曲池 %d 首：" % len(items))
        for sid, it in items:
            fn = it.get("file", "")
            flags = []
            for i, d in enumerate(dirs):
                tag = "主" if i == 0 else "副"
                # 用中文而不是 ✓/✗：GBK 编不出这两个符号，bat 控制台里会变成 "?"
                flags.append(tag + ("有" if os.path.exists(os.path.join(d, fn)) else "缺"))
            print("  %s  %s  [%s]" % (time.strftime("%m-%d %H:%M", time.localtime(it.get("ts", 0))), fn, ",".join(flags)))
        return 0

    # ---- 清理状态里已不存在的文件（比如在游戏里把歌删了 / 手动从 music 移走了）
    for sid in list(tracks):
        fn = tracks[sid].get("file", "")
        if not fn or not os.path.exists(os.path.join(primary, fn)):
            tracks.pop(sid, None)

    # ---- 把主目录里已有、副目录缺的歌补齐（硬链接/复制）
    fixed = 0
    for it in tracks.values():
        fn = it.get("file", "")
        src_path = os.path.join(primary, fn)
        if not os.path.exists(src_path):
            continue
        for d in extra_dirs:
            dst = os.path.join(d, fn)
            if not os.path.exists(dst):
                try:
                    link_or_copy(src_path, dst)
                    fixed += 1
                except Exception as be:
                    log.info("  [警告] 复制到 %s 失败：%s", d, _human(be))
    if fixed:
        log.info("副目录补齐 %d 个文件", fixed)

    # ---- 格式修复：池里扩展名和真实内容对不上（如酷狗 Ogg 流被存成假 .m4a → 插件
    #      skipped unreadable）/ 内容是 Ogg Opus（插件不认）的歌，按真实格式改名或重下。
    #      放在「歌曲已满跳过同步」之前：池子满员时点同步也能把坏格式修好。
    if not args.summary and not args.list and not args.show_pool:
        try:
            _q = prefs.get("quality") or gr.get("quality") or cfg.get("quality") or "exhigh"
            repair_bad_format_tracks(state, dirs, log, quality=_q, dry_run=args.dry_run)
        except Exception as e:
            log.info("格式修复跳过（出错）：%s", _human(e))
        # 存量错名修复（旧版酷狗双歌手歌名=歌手串）：放在池满提前返回之前，池满点同步也能修好
        _repair_names()

    # ---- 「缺啥补啥」：池子已经正好满员、又没要求换血 / 改上限 / 预览 —— 直接跳过，
    #      不联网、不拉歌单（一键安装里重复跑的时候就是秒过，只顺手补一下歌词）。
    if (args.rotate is None and args.count is None and args.pool is None and not args.all
            and not args.dry_run and len(tracks) == _eff_pool()):
        log.info("歌曲已满 %d 首（上限 %d 首），没有要补的歌，跳过同步。",
                 len(tracks), _eff_pool())
        # 池子虽然满了，上次跨源兜底没取到、记在 cross_pending 里的歌还是要再兜一次
        # （玩家登录了其他平台后再次点同步 → 走这里；池子满了就提示先腾位置）
        fb.retry_pending(current=provider)
        save_state(state)
        _run_lyrics_pregen(dirs, log)
        return 0

    # ---- 登录态（按音源：netease / qq / kugou）
    pname = provider_name(provider)
    src = _make_source(provider)
    acc = None
    try:
        acc = src.fetch_account()
    except Exception as e:
        log.info("校验登录态失败：%s", _human(e))
        acc = None
    if not acc:
        try:
            acc = _try_netease_client(src, log)
        except Exception as e:
            log.info("读取客户端登录态失败：%s", _human(e))
    if not acc:
        if provider == "netease":
            log.info("未登录/登录失效：请先在本机登录网易云音乐 PC 客户端，"
                     "或在面板「账号与音源」里扫码登录")
        else:
            log.info("未登录/登录失效：%s 需要扫码登录（在面板「账号与音源」里扫码）", pname)
        # ⚠ 关键：不能直接返回。玩家自己往 music 里拖的歌不需要登录也能抓歌词
        #   （歌词走的是公开搜索接口，不用账号）。这里是「启动游戏」那条路最常走进来的
        #   分支 —— 很多人根本不登录客户端，就在手动管理音乐文件夹。直接 return
        #   会让他们的歌永远没有歌词，而脚本却什么都不说。
        # 当前音源没登录时：如果玩家登录了别的平台，上次没取到的歌也可以先兜底一次
        fb.retry_pending(current=provider)
        save_state(state)
        if args.no_lyrics:
            return 1
        log.info("先给音乐文件夹里现有的歌跑一遍歌词预生成（不需要登录）...")
        _run_lyrics_pregen(dirs, log)
        log.info("歌词已按现有文件更新。想从%s歌单补新歌，才需要先登录。", pname)
        return 1
    uid = acc["uid"]

    # ---- 歌单候选
    # --source 优先：换血时想指定「就从我喜欢的音乐里找」，不受设置影响的临时覆盖。
    if args.source:
        playlists = [t.strip() for t in str(args.source).split(",") if t.strip()]
    else:
        # 每个音源各自的歌单来源（面板「歌单来源」按音源分别保存）；老配置没有这份就沿用 playlists
        _pby = prefs.get("playlists_by_provider")
        _mine = _pby.get(provider) if isinstance(_pby, dict) else None
        playlists = (_mine if isinstance(_mine, list) and _mine else None) or \
            prefs.get("playlists") or gr.get("playlists") or cfg.get("playlists") or ["fav"]
    try:
        all_ids, labels = collect_candidates(src, uid, playlists, log)
    except SourceError as e:
        if e.kind == KIND_AUTH:
            log.info("登录已失效（%s）：请在面板「账号与音源」里重新扫码登录", pname)
            return 1
        raise
    if not all_ids:
        log.info("歌单里没有歌曲")
        return 1
    src_label = " + ".join(labels[:3]) + (" 等" if len(labels) > 3 else "")

    pool_target = _eff_pool()
    quality = prefs.get("quality") or gr.get("quality") or cfg.get("quality") or "exhigh"

    # ---- --all：把所选歌单里的歌全部加入歌曲池；现有上限装不下时自动扩容
    auto_expanded = False
    if args.all:
        _new_target, auto_expanded, _n_fresh = plan_all_expand(
            pool_target, tracks, all_ids, set(state.get("seen") or []))
        if auto_expanded:
            log.info("自动扩容：歌曲池上限 %d → %d 首（要装下所选歌单里全部 %d 首可加的新歌）",
                     pool_target, _new_target, _n_fresh)
            pool_target = _new_target
            fb.pool_target = _new_target     # 跨源兜底也按新上限判断「池子满没满」
        else:
            log.info("所选歌单可加的新歌 %d 首，现有上限 %d 首够用（现有 %d 首）",
                     _n_fresh, pool_target, len(tracks))

    # 迁移落盘：runner 下还没有 prefs（首次升级上来）或没有 pool_tracks 字段时，
    # 把本次沿用的上限写进 .radio_prefs.json —— 以后换包/重装/换目录都不会再回到 30。
    # （READ_ONLY 时不写：--summary/--dry-run/--show-pool 一个字节都不动。）
    if (not READ_ONLY) and runner and prefs.get("pool_tracks") != pool_target:
        try:
            prefs = dict(prefs)
            prefs["pool_tracks"] = pool_target
            P.save_prefs(runner, prefs)
        except Exception as e:
            log.info("保存设置失败（不影响本次同步）：%s", _human(e))

    # 命令行明确给了 --pool：写回 runner 的 .radio_prefs.json（真源）并同步一份到 config.json
    # （老版本 / 文档里仍看 config.json 的 game_radio.pool_tracks）。
    if args.pool is not None or (auto_expanded and not READ_ONLY):
        try:
            if int(prefs.get("pool_tracks") or 0) != pool_target:
                prefs = dict(prefs)
                prefs["pool_tracks"] = pool_target
                if runner:
                    P.save_prefs(runner, prefs)
            if int(gr.get("pool_tracks") or 0) != pool_target:
                gr["pool_tracks"] = pool_target
                cfg["game_radio"] = gr
                C.save_config(cfg)
            if auto_expanded:
                log.info("歌曲池上限已自动扩容并保存：%d 首（换包 / 重装不丢）", pool_target)
            else:
                log.info("歌曲池上限已保存：%d 首（换包 / 重装不丢）", pool_target)
        except Exception as e:
            log.info("保存歌曲池上限失败（不影响本次同步）：%s", _human(e))

    # ---- 先缩池（多了把最旧的从歌曲池删掉：本地文件一并删除）
    #
    # ⚠ 这里用 len(tracks)（总量）而不是「只数下载的」，是刻意的：
    #   游戏里能播的总量就是 pool_target，玩家自己加的歌**要算在总量里**。
    #   如果让 adopted 的歌不占配额，want 会变成 (pool_target - 少数几首)，
    #   脚本就会去下载一大批新歌把池子撑爆 —— 试过一次，40 首下载 + 61 首
    #   补登记，want 算成 60，差点下 60 首。
    #
    #   所以：总量按 pool_target 控制不变；但 retire_tracks 内部只从「非 adopted」
    #   里挑退的歌，玩家的歌永远不动。玩家加 5 首 → 总量 105 → 退 5 首旧的
    #   → 总量回到 100。这个行为是合理的（游戏总共就播 100 首），而且退掉的都能找回。
    #
    # 2026-12-18 加护栏：缩池（把歌移出池子）必须玩家明确同意 ——
    #   · --yes 直接执行（面板/脚本里明确要缩的场景）
    #   · 交互式控制台会问一句 y/N，默认 N
    #   · 非交互（--quiet 后台 / 管道）不缩池，只记日志 —— 绝不静默缩池
    n_mine = sum(1 for it in tracks.values() if it.get("adopted"))
    if n_mine:
        log.info("池子构成：%d 首自动下载 + %d 首补登记/你自己加的（后者不会被退）",
                 len(tracks) - n_mine, n_mine)
    if len(tracks) > pool_target:
        n_remove = len(tracks) - pool_target
        ok_shrink = bool(args.dry_run or args.yes)
        if not ok_shrink:
            if sys.stdin is not None and hasattr(sys.stdin, "isatty") and sys.stdin.isatty():
                log.info("歌曲数量 %d 首超过上限 %d 首：将把最旧的 %d 首从歌曲池删除（本地文件一并删除）。",
                         len(tracks), pool_target, n_remove)
                try:
                    ans = input("  确认缩池？[y/N] ").strip().lower()
                except Exception:
                    ans = ""
                ok_shrink = ans in ("y", "yes")
            else:
                log.info("[注意] 歌曲数量 %d 首超过上限 %d 首，但当前是非交互运行：不自动缩池。"
                         "（交互运行会先询问；想缩就加 --yes）",
                         len(tracks), pool_target)
        if ok_shrink:
            log.info("歌曲超过上限 %d 首，把最旧的 %d 首从歌曲池删除（本地文件一并删除）",
                     pool_target, n_remove)
            retired = retire_tracks(state, tracks, dirs, n_remove, log, dry_run=args.dry_run)
            if retired < n_remove and not args.dry_run:
                log.info("[注意] 实际只退了 %d 首：剩下 %d 首里没有可退的了"
                         "（你自己加的歌不参与退池）。想缩到 %d 首就自己从 music 里移走几首。",
                         retired, n_remove - retired, pool_target)
        else:
            log.info("已取消缩池：保留现有 %d 首，本次不缩池（上限仍是 %d 首）", len(tracks), pool_target)
            pool_target = len(tracks)
            fb.pool_target = pool_target

    # ---- 先把候选池算出来（换血要先知道「有没有新歌可补」，不能先退旧歌再发现补不回来）
    fb.pool_target = pool_target
    seen = set(state.get("seen") or [])
    in_pool = set(tracks)
    pool_files = set()
    pool_stems = set()          # 存量歌曲的「歌名-歌手」指纹，用于兜底去重
    for fn in os.listdir(primary):
        if fn.lower().endswith(AUDIO_EXTS):
            pool_files.add(fn)
            pool_stems.add(_stem_key(fn))
    fresh = [i for i in all_ids if i not in seen and i not in in_pool]
    if args.all:
        # --all（歌单来源点「保存」）：所选歌单里的歌全部加入 —— 不看 seen，
        # 之前删掉 / 跳过没版权的也重新尝试（能下的重新进池，VIP 会再次跳过）
        fresh = [i for i in all_ids if i not in in_pool]
    if not fresh:
        # 情况 A：歌单里的歌全都已经在池里了 —— 这时候清空 seen 也拿不到新歌，
        # 旧版会打印「清空已播记录重新随机」但其实什么也加不进去，容易让人以为脚本坏了。
        if len(in_pool) >= len(all_ids):
            log.info("歌单里共 %d 首，全部都已经在池里了（池子 %d/%d 首），没有新歌可加。",
                     len(all_ids), len(tracks), pool_target)
            if not args.all:
                _warn_if_pool_short(len(tracks), pool_target, len(all_ids), log)
            state["seen"] = []
            fb.retry_pending(current=provider)
            save_state(state)
            _run_lyrics_pregen(dirs, log)
            return 0
        # 情况 B：还有没进池的歌，只是都被 seen 拉黑了 —— 清空已播记录重新随机
        log.info("歌单里 %d 首都已经导出过一轮，清空已播记录重新随机", len(all_ids))
        state["seen"] = []
        seen = set()
        fresh = [i for i in all_ids if i not in in_pool]

    # ---- 换血：池子满的时候想换一批歌（面板「换一批」走的这条路）
    # 关键约束：退多少必须由「真有多少新歌可补」决定。否则歌单已被掏空时，
    # 退了 20 首却补不回来，池子会净缩水 —— 那比不换更糟。
    dry_retired = 0          # dry-run 下虚拟退掉的歌数（不真删文件，只为让 want 算对）
    if args.rotate is not None:
        # --rotate 不带数字（const=-1）= 换「当前默认数量」那么多首，也就是 pool_tracks
        n_want = pool_target if args.rotate < 0 else max(0, int(args.rotate))
        n_rotate = min(n_want, len(tracks), len(fresh))
        if n_rotate < n_want:
            log.info("[注意] 想换 %d 首，但新歌只有 %d 首可补（池子 %d 首），本次只换 %d 首。",
                     n_want, len(fresh), len(tracks), n_rotate)
        if n_rotate <= 0:
            if not tracks:
                log.info("池子是空的，没有旧歌可退，这一轮直接补新歌。")
            else:
                log.info("没有新歌可换（歌单里的歌基本都在池里了）。")
                _warn_if_pool_short(len(tracks), pool_target, len(all_ids), log)
                fb.retry_pending(current=provider)
                save_state(state)
                _run_lyrics_pregen(dirs, log)
                return 0
        elif args.dry_run:
            log.info("[dry-run] 会把最旧的 %d 首退掉，再补 %d 首新歌", n_rotate, n_rotate)
            # dry-run 下 retire_tracks 不会真删，tracks 长度不变；这里记一个虚拟退掉数，
            # 让下面的 want 计算和真实执行时一致，否则会误报「池子已满」。
            dry_retired = n_rotate
        else:
            log.info("换血：退掉最旧的 %d 首（从歌曲池删除，本地文件一并删除）", n_rotate)
            retire_tracks(state, tracks, dirs, n_rotate, log)
            fb.pool_target = pool_target
            save_state(state)

    # ---- 计算还要加几首
    # ⚠ 用 len(tracks)（总量），和上面缩池一致。别改成只数非 adopted ——
    #   那样 want 会偏大，脚本会下载一大批新歌把池子撑爆（见缩池处的注释）。
    if args.all:
        want = len(fresh)
    elif args.count is None:
        want = pool_target - (len(tracks) - dry_retired)
    else:
        want = max(0, args.count)
    if want <= 0:
        log.info("歌曲已满 %d 首（上限 %d 首），没有要补的歌。"
                 "想换歌：在面板「歌曲池」删掉不想要的，再重新运行本脚本补新歌；"
                 "想扩容：先在面板「歌曲池 → 更多操作」改上限，再重新运行本脚本。",
                 pool_target, pool_target)
        fb.retry_pending(current=provider, max_add=0)
        save_state(state)
        _run_lyrics_pregen(dirs, log)
        return 0

    # 候选池比目标还小：这一轮注定填不满，提前说一声（完整的补救办法在结尾统一给）
    if len(fresh) < want:
        log.info("[注意] 可加的歌只有 %d 首，比需要的 %d 首少，这一轮填不满歌曲池。",
                 len(fresh), want)
    random.shuffle(fresh)
    candidates = fresh

    log.info("账号: %s | 音源: %s | 来源: %s（%d 首可选）| 歌曲池: %d 首 | 本次要加: %d 首 | 同步目录: %d 个",
             acc.get("nickname", ""), pname, src_label, len(candidates), pool_target, want, len(dirs))
    for d in dirs:
        log.info("   -> %s", d)

    added, failed = 0, 0
    tried = set()
    attempts = 0
    skip_counts = {}        # kind -> 次数（结尾汇总「为什么跳过」）
    vip_detail_counts = {}  # VIP 细分（2026-12-24）："vip"/"digital_album"/"trial" -> 次数
    auth_streak = 0
    max_attempts = max(60, want * 6)
    # 批量预取候选歌曲的元数据（一次几十首），避免逐首查询触发接口限流。
    # QQ / 酷狗的 prefetch_metas 是 no-op（返回 0），不报错。
    try:
        got = src.prefetch_metas(candidates[:max_attempts])
        if got:
            log.info("  已批量预取 %d 首歌曲元数据", got)
    except Exception as e:
        log.info("  元数据批量预取失败（将逐首查询）：%s", _human(e))
    # ---- 并发取流 + 下载（2026-12-23）：工作线程各自独立音源实例；主线程串行落账 ----
    # 老版本串行 938 首约 17 分钟（约 1.1 秒/首），瓶颈是每首的取流接口 + 音频下载网络 I/O。
    try:
        n_workers = int(args.workers or 0) or int(os.environ.get("NR_SYNC_WORKERS", "") or SYNC_WORKERS)
    except (TypeError, ValueError):
        n_workers = SYNC_WORKERS
    n_workers = max(1, min(n_workers, 8))
    if args.dry_run:
        n_workers = 1                         # dry-run 只打日志：保持顺序输出
    _tls = threading.local()
    inflight_stems = set()                    # 在途下载的「歌名-歌手」指纹（防同批重复下同一首）

    def _worker_src():
        """工作线程用的音源实例：1 线程直接复用 src；多线程每个线程一个（requests.Session
        不能跨线程共用）。网易云的元数据缓存（prefetch_metas 预取的那批）共享给工作实例，
        避免每首再单独查一次 song/detail 触发限流。"""
        if n_workers <= 1:
            return src
        s = getattr(_tls, "src", None)
        if s is None:
            s = get_source(provider, getattr(src, "cookie", "") or "")
            try:
                if hasattr(src, "api") and hasattr(s, "api") and hasattr(src.api, "_meta_cache"):
                    s.api._meta_cache = src.api._meta_cache
                if hasattr(src, "api") and hasattr(s, "api") and getattr(src.api, "_vip_label", ""):
                    s.api._vip_label = src.api._vip_label
            except Exception:
                pass
            _tls.src = s
        return s

    def _fetch_download(sid):
        """工作线程里跑一首：取流 → 判重 → 下载落盘（只读共享状态；池子集合用 _POOL_LOCK 保护）。"""
        s = _worker_src()
        try:
            meta, url = s.song_url(sid, quality, play_trial=False)
        except SourceError as e:
            return {"sid": sid, "outcome": "source_error", "kind": e.kind,
                    "detail": str(getattr(e, "detail_kind", "") or ""),
                    "permanent": bool(getattr(e, "permanent", False)), "err": e}
        except Exception as e:
            return {"sid": sid, "outcome": "other_error", "err": e}
        time.sleep(0.12)  # 轻微节流，降低取流接口被限流的概率（每线程各自计）
        # 2026-12-21：音源给的 ext 不可信（酷狗曾把 Ogg 流标成 m4a）。先按音源 ext 预判文件名
        # 做「已存在」去重；真实格式等下载完 sniff_audio_file(part) 嗅探文件头再定。
        ext = (meta.get("ext") or "mp3").lower().lstrip(".")
        fname = track_filename(meta, ext)
        stem = _stem_key(fname)
        with _POOL_LOCK:
            dup = stem in pool_stems or stem in inflight_stems
            if not dup:
                inflight_stems.add(stem)
        if dup:
            return {"sid": sid, "outcome": "exists", "meta": meta, "ext": ext}
        try:
            if args.dry_run:
                return {"sid": sid, "outcome": "dry", "meta": meta, "ext": ext}
            # 下载落盘（临时文件 → 按文件头嗅探真实格式 → 定文件名 → 写标签 → 同步副目录）走 download_track，
            # 和跨源兜底共用同一份逻辑（2026-12-22 抽出）。
            fname, ext = download_track(s, sid, meta, url, primary, extra_dirs,
                                        pool_files, pool_stems, log)
        except _UnplayableAudio as e:
            return {"sid": sid, "outcome": "unplayable", "meta": meta, "ext": ext, "err": e}
        except Exception as e:
            return {"sid": sid, "outcome": "dl_error", "meta": meta, "ext": ext, "err": e}
        finally:
            with _POOL_LOCK:
                inflight_stems.discard(stem)
        return {"sid": sid, "outcome": "added", "meta": meta, "fname": fname, "ext": ext}

    def _handle_sync_result(r):
        """主线程串行处理一首的结果（和原串行循环逐条等价）；返回 True = 停止再提交新歌。"""
        nonlocal added, failed, auth_streak
        sid = r.get("sid")
        oc = r.get("outcome")
        if oc == "source_error":
            failed += 1
            e = r.get("err")
            k = r.get("kind") or getattr(e, "kind", KIND_OTHER)
            skip_counts[k] = skip_counts.get(k, 0) + 1
            # VIP 细分（2026-12-24）：数字专辑 / 只有试听 / 普通 VIP 限制分开计数（汇总分列展示用）
            if k == KIND_VIP:
                d = r.get("detail") or getattr(e, "detail_kind", "") or "vip"
                vip_detail_counts[d] = vip_detail_counts.get(d, 0) + 1
            label = KIND_LABEL.get(k, "不可播放")
            detail = str(e) if e is not None else ""
            log.info("  跳过 %s（%s%s）", _skip_label(src, sid), label,
                     ("：" + detail) if detail and detail != label else "")
            # 只有「无版权 / 不存在」才记进 seen；VIP / 会员限制不记 seen ——
            # 否则玩家开会员前或 cookie 失效时跳过的歌会被永久拉黑，开通会员后正常同步不再重试。
            permanent = bool(r.get("permanent"))
            if _should_record_seen(k, permanent) and sid not in seen:
                seen.add(sid)
                state["seen"].append(sid)
            # 2026-12-22 跨源兜底：当前音源永久取不到（VIP / 无版权 / 不存在）→
            # 先跳过并提示（上面那行），再检查「已登录的其他平台」自动跨源兜底一次（成功/失败都告知）；
            # 没登录其他平台就停在这一步并明确告知（记进 cross_pending，下次同步再自动试）。
            if permanent and not args.dry_run:
                info = _song_info(src, sid)
                res = fb.handle_failure(sid, provider, info, k)
                if res and res.get("outcome") == "added":
                    added += 1
                    failed -= 1      # 跨源兜底补回来了，不算「跳过/失败」
                    # 同步撤掉刚才计入的跳过 / VIP 细分计数，避免汇总把已跨源补回的歌又算成跳过
                    if skip_counts.get(k, 0) > 0:
                        skip_counts[k] -= 1
                    if k == KIND_VIP and vip_detail_counts.get(d, 0) > 0:
                        vip_detail_counts[d] -= 1
                    if added >= want:
                        # 本次要加的都齐了，不再继续抽本源候选（pending 的等下次或结尾 retry）
                        return True
            if k == KIND_RATELIMIT:
                time.sleep(1.5)
            if k == KIND_AUTH:
                auth_streak += 1
                if auth_streak >= 3:
                    log.info("  连续 %d 首都提示未登录/登录失效，停止本轮（重新登录后再同步）", auth_streak)
                    return True
            else:
                auth_streak = 0
            return False
        if oc == "other_error":
            failed += 1
            skip_counts[KIND_OTHER] = skip_counts.get(KIND_OTHER, 0) + 1
            log.info("  跳过 %s（取流失败：%s）", _skip_label(src, sid), _human(r.get("err")))
            return False
        auth_streak = 0
        meta = r.get("meta") or {}
        ext = r.get("ext") or (meta.get("ext") or "mp3").lower().lstrip(".")
        if oc == "exists":
            # 兜底去重：磁盘上已有同一首歌（归一化「歌名 - 歌手」相同）就不再下一遍。
            log.info("  已存在，跳过：%s — %s", meta.get("name"), meta.get("artists"))
            if sid not in seen:
                seen.add(sid)
                state["seen"].append(sid)
            return False
        if oc == "dry":
            log.info("  [dry-run] %s — %s  (%s, %s)", meta.get("name"), meta.get("artists"), ext, meta.get("br"))
            added += 1
            return added >= want
        if oc == "unplayable":
            # 下载成功但内容是游戏播不了的格式（如 Ogg Opus）：不是网络/限流错，
            # 别记进 seen（下次还能重试到别的档位），在跳过原因里单独计数提示
            skip_counts[KIND_OTHER] = skip_counts.get(KIND_OTHER, 0) + 1
            log.info("  跳过 %s — %s：%s（换一首）", meta.get("name"), meta.get("artists"), r.get("err"))
            return False
        if oc == "dl_error":
            failed += 1
            log.info("  下载失败 %s — %s：%s", meta.get("name"), meta.get("artists"), _human(r.get("err")))
            return False
        # oc == "added"
        fname = r.get("fname") or ""
        added += 1
        tracks[sid] = {"file": fname, "title": meta.get("name", ""), "artists": meta.get("artists", ""),
                       "ext": ext, "br": meta.get("br", 0), "ts": time.time()}
        if sid not in seen:
            seen.add(sid)
            state["seen"].append(sid)
        save_state(state)
        log.info("  + %s  (%s, %d kbps)", fname, ext, int((meta.get("br") or 0) / 1000))
        return added >= want

    attempts = run_sync_pipeline(candidates, tried, want, max_attempts, n_workers,
                                 _fetch_download, _handle_sync_result)

    # ---- 跨源兜底：上次没取到、记在 state["cross_pending"] 里的歌，这次再自动兜一次
    #（玩家登录了新平台 / 删了歌腾出位置后再次点同步 → 走这里；成功失败都告知）
    fb.pool_target = pool_target
    _retry_left = max(0, want - added) + max(0, pool_target - len(tracks))
    fb.retry_pending(current=provider, max_add=_retry_left)
    save_state(state)
    total_mb = 0.0
    for it in tracks.values():
        try:
            total_mb += os.path.getsize(os.path.join(primary, it.get("file", ""))) / 1048576.0
        except Exception:
            pass
    # 统计里额外提一句「自己加的」有多少，方便玩家理解自己的歌在哪
    n_mine_end = sum(1 for it in tracks.values() if it.get("adopted"))
    extra = ("（其中 %d 首是你自己加的）" % n_mine_end) if n_mine_end else ""
    log.info("完成：新增 %d 首，跳过/失败 %d 首；当前歌曲池 %d/%d 首%s，占 %.0f MB",
             added, failed, len(tracks), pool_target, extra, total_mb)
    # 跳过原因汇总
    if skip_counts:
        parts = ["%s %d 首" % (KIND_LABEL.get(k, k), n)
                 for k, n in sorted(skip_counts.items(), key=lambda kv: -kv[1]) if n > 0]
        if parts:
            log.info("跳过原因（不含跨源兜底已补回的）：%s", "；".join(parts))
        if skip_counts.get(KIND_VIP, 0) > 0:
            # VIP 细分（2026-12-24）：报当前音源平台名 + 账号档位 + 分列计数（跨源已补回的已扣除）
            vip_label = ""
            try:
                _acc2 = src.fetch_account() or {}
                vip_label = str(_acc2.get("vip_label") or "")
            except Exception:
                vip_label = ""
            if vip_label:
                src_name = str(getattr(src, "name", "") or pname or "").strip()
                log.info("  当前%s账号会员：%s；如大量歌跳过，先确认会员在有效期内、档位与歌的权益匹配",
                         src_name, vip_label)
            det = vip_detail_counts
            det_parts = []
            if det.get("digital_album"):
                det_parts.append("数字专辑 / 单独售卖 %d 首（任何会员都不含，需在 %s 单独购买）"
                                 % (det["digital_album"], pname))
            if det.get("trial"):
                det_parts.append("只有试听片段 %d 首（版权方未开放全曲，会员也一样）" % det["trial"])
            if det.get("vip"):
                det_parts.append("普通 VIP / 版权或档位限制 %d 首" % det["vip"])
            for line in det_parts:
                log.info("  其中：%s", line)
            if provider == "kugou":
                log.info("  （酷狗：付费单曲 / 数字专辑 VIP 会员也不含，需在酷狗单独购买；其余会员曲需豪华VIP / 音乐包）")
    # 跨源兜底汇总（2026-12-22）：当前音源取不到的歌已自动去「已登录的其他平台」兜底过，
    # 成功 / 失败 / 卡在「没登录其他平台」都明确告知玩家
    fb._summarize()
    # 池子还是没满 —— 说明可选歌曲不够（或大量被跳过），给出补救办法（--all 时不是按上限填，不提示）
    if not args.all:
        _warn_if_pool_short(len(tracks), pool_target, len(all_ids), log)
    _run_lyrics_pregen(dirs, log)
    log.info("游戏里：上车打开电台轮选「网易云电台」；暂停菜单 → Custom Radio Settings 可改音量等")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except SystemExit:
        raise
    except Exception:
        # 兜底：这是给普通玩家双击用的工具，崩了不能只甩一大段 traceback 给人看。
        # 打印可读的原因 + 落在哪一行（写进日志便于排查），再给三条最常见的自救办法。
        # 注意 SystemExit 要原样抛出（main 里用 return 1 表示失败，不是异常）。
        import traceback
        tb = traceback.format_exc()
        try:
            with open(os.path.join(HERE, "sync_radio.log"), "a", encoding="utf-8") as f:
                f.write("\n===== 未捕获异常 =====\n" + tb + "\n")
        except Exception:
            pass
        print()
        print("=" * 60)
        print(" 出错了，同步没有完成。")
        print("=" * 60)
        # 只打印最后两行（异常类型 + 消息）和出错位置，不糊满屏
        lines = [l for l in tb.strip().splitlines() if l.strip()]
        if lines:
            print(" 原因：" + _human(lines[-1].strip(), "程序意外中断了"))
            loc = [l.strip() for l in lines if l.strip().startswith("File ")]
            if loc:
                print(" 位置：" + loc[-1])
        print()
        print(" 常见原因和办法：")
        print("   1) 网络不通 / 音源接口暂时不可用 -> 稍后重试，或换网络环境")
        print("   2) 没登录 / 登录失效              -> 双击 GTA6云电台.exe 打开面板，在「账号与音源」里扫码登录")
        print("   3) 缺 Python 库                  -> 双击 GTA6云电台.exe 打开面板，在「工具」里点「一键安装 / 更新」")
        print()
        print(" 详细记录已写入 tools\\sync_radio.log（面板「任务输出」页也能点「导出日志」一起导出）")
        print("=" * 60)
        print()
        try:
            input(" 按回车键关闭...")
        except Exception:
            pass
        sys.exit(1)

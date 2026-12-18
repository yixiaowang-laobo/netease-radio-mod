# -*- coding: utf-8 -*-
"""把账号歌单里的随机歌曲同步进游戏内「网易云电台」（v1.6.0 起支持三家音源）。

音源（全局单选一个，存在 runner 下 .radio_prefs.json 的 provider；默认 netease）：
  · netease 网易云音乐（沿用既有 nr/api.py；可扫码登录，也可复用本机 PC 客户端登录态）
  · qq      QQ 音乐（扫码登录 → musickey）
  · kugou   酷狗音乐（扫码登录 → token）
三家都走 tools/nr/sources/ 的统一接口（Source）；VIP/付费歌跳过并提示，不做跨平台找源。

游戏内电台 = VISE + GTA6 Custom Radio 插件（<runner>\\plugins\\gta6-custom-radio\\music）。
本脚本负责把账号歌单里随机挑的歌下载成 mp3/flac/ogg，写成「歌名 - 歌手.ext」并补齐 ID3/标签，
游戏开着时它会几秒内自动发现新歌（不打断正在播的歌）。

状态 key：网易云保持纯数字（老 state 零迁移）；QQ 为 `qq:<songmid>`；酷狗为 `kg:<hash 小写>`。
这样同一个 state 文件里三家互不冲突，seen 也天然按源隔离。

目标目录：默认跟随 VODKA 启动器配置（%APPDATA%\\app.skuza.vodka\\launcher-config.json 的
paths.larpExe 所在目录）+ config.json 的 game_radio.music_dir；两个 runner 目录都装了本 mod 时
两边一起同步（同盘用硬链接不占双份空间）。

用法:
    python sync_radio.py                # 补满歌曲池（默认 30 首）
    python sync_radio.py --count 5      # 只新增 5 首
    python sync_radio.py --quiet        # 不输出到控制台（只写 sync_radio.log）
    python sync_radio.py --dry-run      # 只看会下载什么，不落盘
    python sync_radio.py --list         # 查看当前歌曲池
    python sync_radio.py --restore NAME # 把 removed-music 里被游戏内移除的歌移回（NAME 可省略=全部）
    python sync_radio.py --provider qq  # 切换音源（netease / qq / kugou）
    python sync_radio.py --login qq     # 扫码登录某个音源（不带值 = 当前 provider）
    python sync_radio.py --wipe         # 清空歌曲池（移到 removed-music，可 --restore 找回）
"""
import argparse
import json
import logging
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from nr import accounts as A  # noqa: E402
from nr import config as C  # noqa: E402
from nr import prefs as P  # noqa: E402
# 文件名拆分（歌名/歌手）只有一份真源，在 nr/song_name.py；lyrics_pregen.py 也 import 它
from nr.song_name import split_song_name  # noqa: E402,F401
from nr.sources import (  # noqa: E402
    KIND_AUTH, KIND_LABEL, KIND_NETWORK, KIND_NOCOPYRIGHT, KIND_NOTFOUND,
    KIND_OTHER, KIND_RATELIMIT, KIND_RISK, KIND_VIP, PERMANENT_KINDS,
    PROVIDER_META, SourceError, err_kind, is_valid_provider, normalize_provider,
    open_source, provider_name,
)

STATE_NAME = ".radio_state.json"
STATE_SCHEMA = "nr.radio_state.v2"

# removed-music 保留最近多少批 tray-*（--keep-trays 可改，0 = 不自动清理）。
# 每批 = 一次换血/缩池移走的那批歌，通常 30 首 ≈ 200~300 MB；不设上限会无限涨。
# 清理只删最旧的批次，最近 KEEP_TRAYS 批永远能 --restore 找回。
KEEP_TRAYS = 10

# 每次退池时，被退歌曲的完整记录（sid -> {file,title,artists,ts,...}）写进 tray 目录的
# 这个文件里。--restore 靠它把状态**原样**还原，而不是让 adopt_existing_files
# 把找回来的歌当「玩家新加的」重新登记（那会打上永不退池的 adopted 标记、ts 也变成现在）。
RETIRED_MANIFEST = "_retired.json"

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


def _run_lyrics_pregen(dirs, log):
    """歌池变动后重新预生成歌词（PNG 长条 + scripts\\lib\\netease_lyrics_library.luau）。
    游戏脚本直接 require 歌词库，不再需要后台服务；失败只记日志，不影响电台播放。

    ⚠ 加了 NO_LYRICS 开关（--no-lyrics）：这里统一拦截，而不是在每个调用点
      各写一个 if —— 那个函数有 6 个调用点（缩池/换血/无新歌/正常结束/未登录/restore），
      漏一个就出现「明明说了不抓歌词，某个分支还是抓了」。
    """
    if NO_LYRICS:
        log.info("歌词预生成：已跳过（--no-lyrics）")
        return
    script = os.path.join(HERE, "lyrics_pregen.py")
    if not os.path.exists(script):
        return
    roots = []
    for d in dirs:
        r = _runner_from_music_dir(d)
        if r and r not in roots and os.path.isdir(r):
            roots.append(r)
    cmd = [sys.executable, script, "--quiet"]
    for r in roots:
        cmd += ["--runner", r]
    try:
        log.info("歌词预生成：开始")
        # 子进程输出固定 UTF-8，避免继承了外层的 PYTHONIOENCODING=gbk:replace 后与这里的 utf-8 解码错位
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        r = subprocess.run(cmd, cwd=HERE, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=1800, env=env)
        tail = [ln.strip() for ln in (r.stdout or "").splitlines() if ln.strip()]
        log.info("歌词预生成：%s", tail[-1] if tail else ("退出码 %s" % r.returncode))
        if r.returncode != 0 and (r.stderr or "").strip():
            log.info("歌词预生成 stderr: %s", r.stderr.strip()[-300:])
    except Exception as e:
        log.info("歌词预生成失败（不影响电台播放）: %r", e)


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
        log.info("读取本机网易云客户端登录态失败: %s", e)
        return None
    if not ck:
        return None
    try:
        src.set_cookie(ck)
        acc = src.fetch_account()
    except Exception as e:
        log.info("校验客户端登录态失败: %r", e)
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
            log.info("[注意] 音源 %r 不认识（来自 %s），已按默认 %s 处理", raw, src, p)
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
def _restore_from_manifest(tray_dir, st, log=None):
    """按 tray 目录里的退池清单，把状态**原样**还原回去。

    为什么需要：retire_tracks 退一首歌就把 tracks 里的记录 pop 掉了。--restore
    只把文件搬回来、不管 state，于是这些歌在状态里查不到 → 走 adopt_existing_files
    补登记成 adopted=True（永不退池 + ts 变成「现在」+ title/artists 重算）。
    表现就是「找回来的歌再也换不掉，而且排序全乱」。

    现在退池时把记录写成 tray\\_retired.json；恢复时照着它还原 sid、ts、title、
    artists 等全部字段，文件和状态都回到退池前的那一刻。

    没有清单（老版本退的批次）时静默跳过 —— 那种情况仍走补登记兜底，
    至少不会重复下载。返回还原条数。
    """
    p = os.path.join(tray_dir, RETIRED_MANIFEST)
    if not os.path.isfile(p):
        return 0
    try:
        with open(p, "r", encoding="utf-8") as f:
            recs = json.load(f)
    except Exception:
        return 0
    if not isinstance(recs, dict):
        return 0

    tracks = st.setdefault("tracks", {})
    n = 0
    for sid, it in recs.items():
        if not isinstance(it, dict):
            continue
        fn = it.get("file", "")
        if not fn:
            continue
        old = tracks.get(sid)
        # 已在状态里、且不是补登记来的 -> 以现有为准（这份清单可能是老的，
        # 别拿过期记录盖掉玩家后来重新下载的同一首）
        if isinstance(old, dict) and not old.get("adopted"):
            continue
        # ⚠ 关键：如果这条是被 adopt_existing_files **抢先**补登记成 adopted=True 的，
        #   必须用清单记录覆盖它 —— 清单才是退池前的真实记录（原 ts、原歌名、
        #   没有 adopted 标记）。
        #   踩过的坑：adopt_existing_files 在 --restore 分支之前就跑了（见 main 里
        #   那段注释），把刚搬回来的文件当「无主文件」补登记；而这里原来写的是
        #   `if sid in tracks: continue`，于是清单永远盖不过那份假记录，
        #   玩家看到「还原了 70 首」但实际 tracks 里躺着 70 条 adopted=True。
        tracks[sid] = it
        n += 1
    if n and log:
        log.info("[还原] 按退池清单恢复了 %d 首歌的状态记录（ts/歌名原样，不标 adopted）", n)
    return n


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
    if os.path.exists(STATE_PATH):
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
            return d
        except Exception:
            pass
    return {"schema": STATE_SCHEMA, "tracks": {}, "seen": []}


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
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)
    os.replace(tmp, STATE_PATH)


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


# ---------------------------------------------------------------------- 歌单候选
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
    log.info("想凑够数量，任选一种（改完再双击 %s → 歌曲池 → 同步歌单）：", ENTRY_BAT)
    log.info("  1) 扩大歌单来源 —— 在面板「歌单来源」里多勾几个歌单，")
    log.info("     或把 tools\\config.json 里 game_radio.playlists 改成：")
    log.info('       ["fav", "daily", "all_mine"]')
    log.info("     fav=我喜欢的音乐  daily=每日推荐(~30 首，每天刷新，跑几次就攒够)")
    log.info("     all_mine=你自己建的全部歌单（不含收藏别人的）")
    log.info("  2) 想用收藏的别人的歌单 —— 把它的歌单 ID 加进同一个列表，例如：")
    log.info('       ["fav", "daily", "123456789"]')
    log.info("     （歌单 ID 是歌单链接里 id= 后面那串；QQ / 酷狗 可在面板「歌单来源」直接勾选）")
    log.info("  3) 或者把数量改小到和你歌单匹配 —— 在面板「歌曲池」把上限填小（等价 --pool N）")
    log.info("     当前上限是 %d，歌单里只有 %d 首，可以改成 %d",
             pool_target, source_total, max(1, min(source_total, pool_target)))
    log.info("=" * 62)


def collect_candidates(src, uid, tokens, log):
    """按 tokens 收集候选歌曲 id（三家统一语义，v1.6.0）。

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
            log.info("歌单 %s 读取异常: %r", tok, e)
    seen, uniq = set(), []
    for i in ids:
        if i not in seen:
            seen.add(i)
            uniq.append(i)
    return uniq, labels


def resolve_pool(args_pool, prefs, gr, default=30):
    """算出本次沿用的歌曲池上限（--pool 的优先级最高）。

    ⚠ 这里必须用 `is not None` 判断，不能写 `args.pool or prefs.get(...)` ——
      那样 `--pool 0` 会被 falsy 吞掉，退回 prefs 里的旧值（v1.5.4 遗留 bug，v1.6.0 修）。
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
    """把最旧的 n_remove 首歌从池里退掉（移到 removed-music，不硬删，可用 --restore 找回）。

    返回实际退掉的数量。--rotate 换血和「池子超额自动缩池」都走这里，
    保证两条路径的文件搬移行为完全一致（不会一边删一边留）。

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

    removed_root = os.path.join(os.path.dirname(dirs[0]), "removed-music")
    tray = os.path.join(removed_root, "tray-" + time.strftime("%Y%m%d-%H%M%S"))
    # 同一秒内退两批（先缩池再换血）会撞名：第二批的 _retired.json 会盖掉第一批的清单。
    # 撞名时加序号，--restore-latest 按名字排序仍能拿到最新那批。
    if os.path.isdir(tray):
        i = 2
        while os.path.isdir("%s-%d" % (tray, i)):
            i += 1
        tray = "%s-%d" % (tray, i)
    removed = 0
    retired_records = {}
    for sid, it in items[:n_remove]:
        if not dry_run:
            fn = it.get("file", "")
            # 只接受纯文件名：state 里若是被改过的路径（..\\ 之类），绝不跟着它移/删 music 目录之外的文件
            if not fn or os.path.basename(fn) != fn:
                continue
            for d in dirs:
                src = os.path.join(d, fn)
                if not os.path.exists(src):
                    continue
                try:
                    os.makedirs(tray, exist_ok=True)
                    shutil.move(src, os.path.join(tray, os.path.basename(src)))
                except Exception:
                    try:
                        os.remove(src)
                    except Exception:
                        pass
            # ⚠ 退池前把整条记录存进 tray 里的清单，别让它跟着 tracks.pop 一起消失。
            #   原实现是直接 pop，于是 --restore 找回文件后 state 里查不到任何信息，
            #   只能走 adopt_existing_files 补登记成 adopted=True —— 找回来的歌立刻被
            #   打上「玩家自己加的、永不退池」的标记，换血候选凭空少一批，而且
            #   原来的 ts / title / artists 全丢了（ts 变成「现在」，排序也乱了）。
            retired_records[sid] = it
            tracks.pop(sid, None)
        removed += 1
    # 清单落在 tray 目录里：跟被退的歌放一起，--restore 时对着它还原
    if retired_records and not dry_run:
        try:
            os.makedirs(tray, exist_ok=True)
            with open(os.path.join(tray, RETIRED_MANIFEST), "w", encoding="utf-8") as f:
                json.dump(retired_records, f, ensure_ascii=False, indent=1)
        except Exception:
            pass
    if removed and not dry_run:
        log.info("已把最旧的 %d 首移到 removed-music（可用 --restore 找回）", removed)
    return removed


def prune_trays(removed_root, log=None, keep=None):
    """只保留最近 keep 批 tray-*，更旧的整批删掉。返回 (删掉的批数, 删掉的字节数)。

    removed-music 不设上限会无限涨（本机实测 10 批 = 3.2 GB）。清理只删最旧的批次，
    最近 keep 批永远能 --restore 找回；keep<=0 表示不清理（--keep-trays 0）。
    """
    if keep is None:
        keep = KEEP_TRAYS
    if keep is None or keep <= 0 or not os.path.isdir(removed_root):
        return 0, 0
    trays = sorted(n for n in os.listdir(removed_root)
                   if n.startswith("tray-") and os.path.isdir(os.path.join(removed_root, n)))
    # 名字是 tray-YYYYmmdd-HHMMSS（+ 可选 -序号），字典序 = 时间序
    old = trays[:-keep] if len(trays) > keep else []
    n_del, bytes_del = 0, 0
    for name in old:
        p = os.path.join(removed_root, name)
        try:
            for root, _d, files in os.walk(p):
                for f in files:
                    try:
                        bytes_del += os.path.getsize(os.path.join(root, f))
                    except Exception:
                        pass
            shutil.rmtree(p)
            n_del += 1
        except Exception:
            pass
    if n_del and log:
        log.info("removed-music 清理：删掉最旧的 %d 批（释放 %.0f MB），保留最近 %d 批",
                 n_del, bytes_del / 1048576.0, keep)
    return n_del, bytes_del


def removed_stats(removed_root, audio_exts=AUDIO_EXTS):
    """统计 removed-music 占用：返回 (tray 批数, 音频首数, 总字节数)。"""
    if not os.path.isdir(removed_root):
        return 0, 0, 0
    n_tray, n_audio, total = 0, 0, 0
    try:
        for name in os.listdir(removed_root):
            p = os.path.join(removed_root, name)
            if os.path.isdir(p) and name.startswith("tray-"):
                n_tray += 1
        for root, _d, files in os.walk(removed_root):
            for f in files:
                try:
                    total += os.path.getsize(os.path.join(root, f))
                except Exception:
                    pass
                if f.lower().endswith(audio_exts):
                    n_audio += 1
    except Exception:
        pass
    return n_tray, n_audio, total


# ---------------------------------------------------------------------- 主流程
# 根目录唯一入口 bat 的名字（玩家双击它打开本地面板；提示文案里统一引用这里）
ENTRY_BAT = "网易云电台.bat"


def wipe_pool(state, dirs, log, dry_run=False):
    """清空歌曲池：把 music 目录里的音频移到 removed-music/tray-<时间>，清空 tracks/seen。

    不硬删：被移走的文件 + 它们原来的状态记录（_retired.json）都留在 tray 里，
    之后 --restore / --restore-latest 能原样找回（ts / 歌名 / 不标 adopted）。
    pool_tracks（池子上限）不动 —— 清空只是把池子腾空，上限是玩家自己的设置。
    返回被移走的音频数（dry_run 时返回「会移走多少」）。
    """
    tracks = state.setdefault("tracks", {})
    primary = dirs[0]
    removed_root = os.path.join(os.path.dirname(primary), "removed-music")
    tray = os.path.join(removed_root, "tray-" + time.strftime("%Y%m%d-%H%M%S"))
    if os.path.isdir(tray):
        i = 2
        while os.path.isdir("%s-%d" % (tray, i)):
            i += 1
        tray = "%s-%d" % (tray, i)

    # state 里登记的 sid -> file（只接受纯文件名，防被改过的路径带出 music 目录）
    by_file = {}
    for sid, it in tracks.items():
        fn = it.get("file", "")
        if fn and os.path.basename(fn) == fn:
            by_file.setdefault(fn, []).append(sid)

    moved_files = set()
    moved = 0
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
                    moved_files.add(fn)
                    moved += 1
                continue
            try:
                os.makedirs(tray, exist_ok=True)
                dst = os.path.join(tray, fn)
                if os.path.exists(dst):
                    # 副目录里的同名文件（硬链接 / 副本）：tray 里已经有一份，删掉这份即可
                    os.remove(src)
                else:
                    shutil.move(src, dst)
                if idx == 0:
                    moved_files.add(fn)
                    moved += 1
            except Exception as e:
                log.info("  清理失败 %s: %r", fn, e)
    if dry_run:
        return moved

    records = {}
    for fn in moved_files:
        for sid in by_file.get(fn, []):
            records[sid] = tracks[sid]
    if records:
        try:
            os.makedirs(tray, exist_ok=True)
            with open(os.path.join(tray, RETIRED_MANIFEST), "w", encoding="utf-8") as f:
                json.dump(records, f, ensure_ascii=False, indent=1)
        except Exception:
            pass
    tracks.clear()
    state["seen"] = []
    return moved


def main():
    ap = argparse.ArgumentParser(
        description="同步账号歌单到游戏内「网易云电台」（支持 网易云音乐 / QQ 音乐 / 酷狗音乐）")
    ap.add_argument("--count", type=int, default=None, help="最多新增多少首（默认补满歌曲池）")
    ap.add_argument("--quiet", action="store_true", help="不往控制台输出")
    ap.add_argument("--dry-run", action="store_true", help="只看会下载什么，不写文件")
    ap.add_argument("--list", action="store_true", help="列出当前歌曲池")
    ap.add_argument("--summary", action="store_true",
                    help="只看歌曲池概况（数量/占用/最旧最新几首），不逐首列出")
    ap.add_argument("--restore", nargs="?", const="*", default=None, help="把 removed-music 里的歌移回 music")
    ap.add_argument("--restore-latest", action="store_true",
                    help="只找回最近一次换掉/退掉的那一批歌（推荐，不会把池子撑爆）")
    ap.add_argument("--pool", type=int, default=None,
                    help="覆盖歌曲池数量（写进 runner 下的 .radio_prefs.json，换包/重装不丢；config.json 同步一份）")
    ap.add_argument("--show-pool", action="store_true",
                    help="只输出一个数字 = 当前应沿用的歌曲池上限（给面板的默认值用，不写任何文件）")
    ap.add_argument("--provider", default=None, metavar="P",
                    help="音源：netease（网易云）/ qq（QQ 音乐）/ kugou（酷狗音乐）；给了就切换并记住")
    ap.add_argument("--login", nargs="?", const="", default=None, metavar="P",
                    help="扫码登录某个音源（不带值 = 当前 provider）；不需要 music 目录")
    ap.add_argument("--wipe", action="store_true",
                    help="清空歌曲池：把 music 里的音频移到 removed-music（可 --restore 找回），清空状态")
    ap.add_argument("--keep-trays", type=int, default=None, metavar="K",
                    help="removed-music 只保留最近 K 批 tray（默认 %d，0=不自动清理）" % KEEP_TRAYS)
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
        log.error("[错误] 不认识的音源 %r；可选：netease（网易云）/ qq（QQ 音乐）/ kugou（酷狗音乐）",
                  args.provider)
        return 2
    if args.login is not None and args.login.strip() and not is_valid_provider(args.login):
        log.error("[错误] --login 不认识的音源 %r；可选：netease / qq / kugou", args.login)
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
        log.info("请确认 VISE + GTA6 Custom Radio 已安装，或检查 config.json 的 game_radio.music_dir")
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
    keep_trays = args.keep_trays if args.keep_trays is not None else KEEP_TRAYS

    def _eff_pool():
        # 必须走 resolve_pool：--pool 0 不能被 `or` 吞掉（v1.6.0 修）
        return resolve_pool(args.pool, prefs, gr, 30)

    # ---- 音源：--provider > runner 设置 > config.json > netease
    provider = _pick_provider(args, prefs, cfg, log)
    if not READ_ONLY and args.provider is not None:
        if runner and prefs.get("provider") != provider:
            try:
                prefs = dict(prefs)
                prefs["provider"] = provider
                P.save_prefs(runner, prefs)
            except Exception as e:
                log.info("写入 runner 音源设置失败（不影响本次同步）: %r", e)
        if args.provider is not None:
            try:
                if cfg.get("provider") != provider:
                    cfg["provider"] = provider
                    C.save_config(cfg)
                log.info("音源已切换为：%s（%s）", provider_name(provider), provider)
            except Exception as e:
                log.info("写入 config.json 音源设置失败（不影响本次同步）: %r", e)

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
            log.info("dry-run：没有实际修改。去掉 --dry-run 才会写盘。")
            return 0
        for k in targets:
            tracks[k].pop("adopted", None)
        save_state(state)
        log.info("已清掉 %d 首的 adopted 标记，它们重新参与换血"
                 "（下次换歌可能会被退到 removed-music）", len(targets))
        return 0

    # ---- --wipe：清空歌曲池（不硬删：移到 removed-music，可 --restore 找回）
    # 和缩池一样：把歌移出池子必须有玩家明确的同意 —— 交互式会问一句 y/N（默认 N），
    # 非交互（后台/管道）没 --yes 不执行；--dry-run 只预览。
    if args.wipe:
        n_before = len(tracks)
        if not args.dry_run and not args.yes:
            if sys.stdin is not None and hasattr(sys.stdin, "isatty") and sys.stdin.isatty():
                log.info("将清空歌曲池：把 %s 里的音频（状态里登记 %d 首）移到 removed-music（可用 --restore 找回）",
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
            log.info("[dry-run] 会清空 %d 首音频 + 清空状态记录（seen 也清空），没有实际修改", moved)
            return 0
        save_state(state)
        prune_trays(os.path.join(os.path.dirname(primary), "removed-music"), log, keep_trays)
        log.info("歌曲池已清空：%d 首移到 removed-music（可 --restore 找回）；池子上限仍是 %d 首",
                 moved, _eff_pool())
        log.info("想重新补歌：再同步一次即可（面板 → 歌曲池 → 同步歌单）")
        _run_lyrics_pregen(dirs, log)
        return 0

    # 把「磁盘上有、state 没登记」的歌补进 tracks（--restore 恢复过的、state 被删过的都属这类），
    # 否则 want 会按 0 基数算，把已经存在的歌再下一遍。
    #
    # ⚠ 注意这段会对 --summary / --dry-run 也生效（补登记到内存，summary 才能算对数量），
    #   但落盘由 save_state() 里的 READ_ONLY 开关统一拦住 —— 只读模式一个字节都不写。
    #   踩过的坑见 save_state() 与 READ_ONLY 的注释。
    #
    # ⚠ --restore 时**跳过**补登记，交给 restore 分支自己处理（按 tray 里的退池清单还原）。
    #   为什么：补登记会抢先把刚搬回来/还没搬的文件标成 adopted=True，而 adopted 是
    #   「玩家自己加的、永不退池」的硬保护标记 —— 找回来的歌立刻变成退不掉的，
    #   换血候选凭空少一批。清单还原能拿到原 ts / 原歌名，语义正确得多。
    if dirs and not (args.restore is not None or args.restore_latest):
        if adopt_existing_files(state, dirs[0], log):
            save_state(state)

    # ---- --summary（给面板「歌曲池」页用：只说结论，不刷屏）
    if args.summary:
        cap = _eff_pool()
        items = sorted(tracks.items(), key=lambda kv: kv[1].get("ts", 0))
        total_mb = 0.0
        for _sid, it in items:
            try:
                total_mb += os.path.getsize(os.path.join(primary, it.get("file", ""))) / 1048576.0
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
        # removed-music 占用（不设上限会无限涨：每批换血 ≈ 200~300 MB）
        rm = os.path.join(os.path.dirname(primary), "removed-music")
        n_tray, n_removed, rm_bytes = removed_stats(rm)
        print("  removed-music 里可找回：%d 首（%d 批，共 %.0f MB）" % (n_removed, n_tray, rm_bytes / 1048576.0))
        if n_tray > keep_trays:
            print("    ⚠ 已超过保留上限 %d 批；下次换血/缩池会自动清理最旧的 %d 批"
                  "（也可手动删最旧的 tray-* 目录）" % (keep_trays, n_tray - keep_trays))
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

    # ---- --restore（每个电台目录各自恢复）
    if args.restore is not None or args.restore_latest:
        # 找回会让池子变大，先算清楚会超出多少，并提示（除非明确 --yes）
        pool_cap = _eff_pool()
        total = 0
        for d in dirs:
            removed_dir = os.path.join(os.path.dirname(d), "removed-music")
            if not os.path.isdir(removed_dir):
                continue
            # --restore-latest：只找回「最近一次」换掉/退掉的那一批（tray-YYYYmmdd-HHMMSS 目录里最新的）
            if args.restore_latest:
                trays = sorted(
                    (os.path.join(removed_dir, n) for n in os.listdir(removed_dir)
                     if n.startswith("tray-") and os.path.isdir(os.path.join(removed_dir, n))),
                    reverse=True)
                if not trays:
                    log.info("removed-music 里没有可找回的批次")
                    continue
                roots = [(trays[0], [], sorted(os.listdir(trays[0])))]
                log.info("找回最近一批：%s", os.path.basename(trays[0]))
            else:
                roots = os.walk(removed_dir)
            for root, _dirs, files in roots:
                for fn in files:
                    if not fn.lower().endswith(AUDIO_EXTS):
                        continue
                    if args.restore not in (None, "*") and args.restore.lower() not in fn.lower():
                        continue
                    dst = os.path.join(d, fn)
                    if not os.path.exists(dst):
                        try:
                            shutil.move(os.path.join(root, fn), dst)
                            total += 1
                            log.info("恢复: %s", fn)
                        except Exception as e:
                            log.info("  恢复失败 %s: %r", fn, e)
                # 文件搬完之后再还原状态：清单里的记录只对「文件确实回到 music」的歌生效，
                # 顺序反过来会写出「状态有、文件没有」的鬼记录（下次又被清掉）。
                _restore_from_manifest(root, state, log)
        log.info("恢复了 %d 个文件到 music", total)
        # 恢复完把磁盘上多出来的文件补登记进 state，避免下次又当「无主文件」重复下载。
        # ⚠ 这里必须无条件 save_state()：清单还原出来的记录（_restore_from_manifest）
        #   不走 adopt_existing_files（那些文件已经登记在案），adopt 返回 0 时若
        #   只在 `if adopted:` 里保存，刚还原的 70 条记录就丢了 —— 实测踩到过：
        #   清单提示「还原了 70 首」，tracks 却仍是 30。
        adopted_now = adopt_existing_files(state, primary, log)
        save_state(state)
        if adopted_now:
            log.info("（其中 %d 首是清单里没有的新文件，已补登记）", adopted_now)
        if total and len(tracks) > pool_cap:
            log.info("[注意] 现在池子里有 %d 首，超过配置的 %d 首。"
                     "下次同步会自动把最旧的 %d 首再移回 removed-music（面板 → 歌曲池 → 同步歌单）。",
                     len(tracks), pool_cap, len(tracks) - pool_cap)
        _run_lyrics_pregen(dirs, log)
        return 0

    # ---- 清理状态里已不存在的文件（比如游戏内移除到 removed-music 的）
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
                    log.info("  [警告] 复制到 %s 失败: %r", d, be)
    if fixed:
        log.info("副目录补齐 %d 个文件", fixed)

    # ---- 登录态（按音源：netease / qq / kugou）
    pname = provider_name(provider)
    src = _make_source(provider)
    acc = None
    try:
        acc = src.fetch_account()
    except Exception as e:
        log.info("校验登录态失败: %r", e)
        acc = None
    if not acc:
        try:
            acc = _try_netease_client(src, log)
        except Exception as e:
            log.info("读取客户端登录态失败: %r", e)
    if not acc:
        if provider == "netease":
            log.info("未登录/登录失效：请先在本机登录网易云音乐 PC 客户端，"
                     "或在面板里扫码登录（双击 %s → 账号与音源；命令行：sync_radio.py --login netease）",
                     ENTRY_BAT)
        else:
            log.info("未登录/登录失效：%s 需要扫码登录（双击 %s → 账号与音源；命令行：sync_radio.py --login %s）",
                     pname, ENTRY_BAT, provider)
        # ⚠ 关键：不能直接返回。玩家自己往 music 里拖的歌不需要登录也能抓歌词
        #   （歌词走的是公开搜索接口，不用账号）。这里是「启动游戏」那条路最常走进来的
        #   分支 —— 很多人根本不登录客户端，就在手动管理音乐文件夹。直接 return
        #   会让他们的歌永远没有歌词，而脚本却什么都不说。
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
        playlists = prefs.get("playlists") or gr.get("playlists") or cfg.get("playlists") or ["fav"]
    try:
        all_ids, labels = collect_candidates(src, uid, playlists, log)
    except SourceError as e:
        if e.kind == KIND_AUTH:
            log.info("登录已失效（%s）：请在面板里重新扫码登录，或命令行：sync_radio.py --login %s",
                     pname, provider)
            return 1
        raise
    if not all_ids:
        log.info("歌单里没有歌曲")
        return 1
    src_label = " + ".join(labels[:3]) + (" 等" if len(labels) > 3 else "")

    pool_target = _eff_pool()
    quality = prefs.get("quality") or gr.get("quality") or cfg.get("quality") or "exhigh"

    # 迁移落盘：runner 下还没有 prefs（首次升级上来）或没有 pool_tracks 字段时，
    # 把本次沿用的上限写进 .radio_prefs.json —— 以后换包/重装/换目录都不会再回到 30。
    # （READ_ONLY 时不写：--summary/--dry-run/--show-pool 一个字节都不动。）
    if (not READ_ONLY) and runner and prefs.get("pool_tracks") != pool_target:
        try:
            prefs = dict(prefs)
            prefs["pool_tracks"] = pool_target
            P.save_prefs(runner, prefs)
        except Exception as e:
            log.info("写入 runner 设置失败（不影响本次同步）: %r", e)

    # 命令行明确给了 --pool：写回 runner 的 .radio_prefs.json（真源）并同步一份到 config.json
    # （老版本 / 文档里仍看 config.json 的 game_radio.pool_tracks）。
    if args.pool is not None:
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
            log.info("歌曲池上限已保存：%d 首（runner 下 .radio_prefs.json，换包/重装不丢）", pool_target)
        except Exception as e:
            log.info("保存 pool_tracks 失败（不影响本次同步）: %r", e)

    # ---- 先缩池（多了把最旧的移到 removed-music，不硬删，可用 --restore 找回）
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
                log.info("歌曲数量 %d 首超过上限 %d 首：将把最旧的 %d 首移到 removed-music（可 --restore 找回）。",
                         len(tracks), pool_target, n_remove)
                try:
                    ans = input("  确认缩池？[y/N] ").strip().lower()
                except Exception:
                    ans = ""
                ok_shrink = ans in ("y", "yes")
            else:
                log.info("[注意] 歌曲数量 %d 首超过上限 %d 首，但当前是非交互运行：不自动缩池。"
                         "（交互运行会先询问；想缩就在面板里点「同步歌单」或加 --yes）",
                         len(tracks), pool_target)
        if ok_shrink:
            log.info("歌曲超过上限 %d 首，把最旧的 %d 首移到 removed-music（可用 --restore 找回）",
                     pool_target, n_remove)
            retired = retire_tracks(state, tracks, dirs, n_remove, log, dry_run=args.dry_run)
            if retired < n_remove and not args.dry_run:
                log.info("[注意] 实际只退了 %d 首：剩下 %d 首里没有可退的了"
                         "（你自己加的歌不参与退池）。想缩到 %d 首就自己从 music 里移走几首。",
                         retired, n_remove - retired, pool_target)
            if not args.dry_run:
                prune_trays(os.path.join(os.path.dirname(primary), "removed-music"), log,
                            args.keep_trays if args.keep_trays is not None else KEEP_TRAYS)
        else:
            log.info("已取消缩池：保留现有 %d 首，本次不缩池（上限仍是 %d 首）", len(tracks), pool_target)
            pool_target = len(tracks)

    # ---- 先把候选池算出来（换血要先知道「有没有新歌可补」，不能先退旧歌再发现补不回来）
    seen = set(state.get("seen") or [])
    in_pool = set(tracks)
    pool_files = set()
    pool_stems = set()          # 存量歌曲的「歌名-歌手」指纹，用于兜底去重
    for fn in os.listdir(primary):
        if fn.lower().endswith(AUDIO_EXTS):
            pool_files.add(fn)
            pool_stems.add(_stem_key(fn))
    fresh = [i for i in all_ids if i not in seen and i not in in_pool]
    if not fresh:
        # 情况 A：歌单里的歌全都已经在池里了 —— 这时候清空 seen 也拿不到新歌，
        # 旧版会打印「清空已播记录重新随机」但其实什么也加不进去，容易让人以为脚本坏了。
        if len(in_pool) >= len(all_ids):
            log.info("歌单里共 %d 首，全部都已经在池里了（池子 %d/%d 首），没有新歌可加。",
                     len(all_ids), len(tracks), pool_target)
            _warn_if_pool_short(len(tracks), pool_target, len(all_ids), log)
            state["seen"] = []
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
                save_state(state)
                _run_lyrics_pregen(dirs, log)
                return 0
        elif args.dry_run:
            log.info("[dry-run] 会把最旧的 %d 首退掉，再补 %d 首新歌", n_rotate, n_rotate)
            # dry-run 下 retire_tracks 不会真删，tracks 长度不变；这里记一个虚拟退掉数，
            # 让下面的 want 计算和真实执行时一致，否则会误报「池子已满」。
            dry_retired = n_rotate
        else:
            log.info("换血：退掉最旧的 %d 首（移到 removed-music，可 --restore 找回）", n_rotate)
            retire_tracks(state, tracks, dirs, n_rotate, log)
            save_state(state)
            prune_trays(os.path.join(os.path.dirname(primary), "removed-music"), log,
                        args.keep_trays if args.keep_trays is not None else KEEP_TRAYS)

    # ---- 计算还要加几首
    # ⚠ 用 len(tracks)（总量），和上面缩池一致。别改成只数非 adopted ——
    #   那样 want 会偏大，脚本会下载一大批新歌把池子撑爆（见缩池处的注释）。
    want = (pool_target - (len(tracks) - dry_retired)) if args.count is None else max(0, args.count)
    if want <= 0:
        log.info("歌曲已满 %d 首。想换一批歌就在面板里点「换一批」；"
                 "想扩容就改歌曲池上限（或加 --pool 新数量；上限存在 runner 下的 "
                 ".radio_prefs.json，tools\\config.json 的 game_radio.pool_tracks 只是新装默认值）",
                 pool_target)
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
    auth_streak = 0
    max_attempts = max(60, want * 6)
    # 批量预取候选歌曲的元数据（一次几十首），避免逐首查询触发接口限流。
    # QQ / 酷狗的 prefetch_metas 是 no-op（返回 0），不报错。
    try:
        got = src.prefetch_metas(candidates[:max_attempts])
        if got:
            log.info("  已批量预取 %d 首歌曲元数据", got)
    except Exception as e:
        log.info("  元数据批量预取失败（将逐首查询）: %r", e)
    for sid in candidates:
        if added >= want or attempts >= max_attempts:
            break
        if sid in tried:
            continue
        tried.add(sid)
        attempts += 1
        try:
            meta, url = src.song_url(sid, quality, play_trial=False)
        except SourceError as e:
            failed += 1
            k = e.kind
            skip_counts[k] = skip_counts.get(k, 0) + 1
            label = KIND_LABEL.get(k, "不可播放")
            detail = str(e)
            log.info("  跳过 %s（%s%s）", sid, label,
                     ("：" + detail) if detail and detail != label else "")
            # 只有永久不可用（VIP / 无版权 / 不存在）才记进 seen；限流/网络/风控/未登录不能拉黑
            if e.permanent and sid not in seen:
                seen.add(sid)
                state["seen"].append(sid)
            if k == KIND_RATELIMIT:
                time.sleep(1.5)
            if k == KIND_AUTH:
                auth_streak += 1
                if auth_streak >= 3:
                    log.info("  连续 %d 首都提示未登录/登录失效，停止本轮（重新登录后再同步）", auth_streak)
                    break
            else:
                auth_streak = 0
            continue
        except Exception as e:
            failed += 1
            skip_counts[KIND_OTHER] = skip_counts.get(KIND_OTHER, 0) + 1
            log.info("  跳过 %s（取流异常: %r）", sid, e)
            continue
        auth_streak = 0
        time.sleep(0.12)  # 轻微节流，降低取流接口被限流的概率
        ext = (meta.get("ext") or "mp3").lower()
        fname = track_filename(meta, ext)

        # 兜底去重：磁盘上已有同一首歌（归一化「歌名 - 歌手」相同）就不再下一遍。
        # 否则 fname 冲突时会被改名成 "xxx (sid).ext" 存成第二份，池子悄悄膨胀。
        if _stem_key(fname) in pool_stems:
            log.info("  已存在，跳过：%s — %s", meta.get("name"), meta.get("artists"))
            if sid not in seen:
                seen.add(sid)
                state["seen"].append(sid)
            continue

        if fname in pool_files:
            fname = "%s (%s).%s" % (os.path.splitext(fname)[0][:66], sid[-4:], ext)
        dest = os.path.join(primary, fname)
        if args.dry_run:
            log.info("  [dry-run] %s — %s  (%s, %s)", meta.get("name"), meta.get("artists"), ext, meta.get("br"))
            added += 1
            continue
        part = dest + ".part"
        try:
            with src.http.get(url, stream=True, timeout=40, headers=src.download_headers()) as r:
                r.raise_for_status()
                with open(part, "wb") as f:
                    for chunk in r.iter_content(64 * 1024):
                        if chunk:
                            f.write(chunk)
            if os.path.getsize(part) < 32 * 1024:
                raise IOError("文件过小")
            write_tags(part, ext, meta)
            os.replace(part, dest)
        except Exception as e:
            try:
                if os.path.exists(part):
                    os.remove(part)
            except Exception:
                pass
            failed += 1
            log.info("  下载失败 %s — %s: %r", meta.get("name"), meta.get("artists"), e)
            continue
        # 同步到副目录
        for d in extra_dirs:
            try:
                link_or_copy(dest, os.path.join(d, fname))
            except Exception as e:
                log.info("  [警告] 复制到 %s 失败: %r", d, e)
        added += 1
        tracks[sid] = {"file": fname, "title": meta.get("name", ""), "artists": meta.get("artists", ""),
                       "ext": ext, "br": meta.get("br", 0), "ts": time.time()}
        pool_files.add(fname)
        pool_stems.add(_stem_key(fname))
        if sid not in seen:
            seen.add(sid)
            state["seen"].append(sid)
        save_state(state)
        log.info("  + %s  (%s, %d kbps)", fname, ext, int((meta.get("br") or 0) / 1000))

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
    # 跳过原因汇总：VIP / 付费 明确提示（不做跨平台找源）
    if skip_counts:
        parts = ["%s %d 首" % (KIND_LABEL.get(k, k), n)
                 for k, n in sorted(skip_counts.items(), key=lambda kv: -kv[1])]
        log.info("跳过原因：%s", "；".join(parts))
        if skip_counts.get(KIND_VIP):
            log.info("  （VIP / 付费歌不做跨平台找源，直接跳过；想听可以在对应平台客户端里听）")
    # 池子还是没满 —— 说明可选歌曲不够（或大量被跳过），给出补救办法
    _warn_if_pool_short(len(tracks), pool_target, len(all_ids), log)
    # 结尾再提一句 removed-music 占用（超上限时提醒下次会自动清最旧的）
    _n_tray, _n_rm, _rm_bytes = removed_stats(os.path.join(os.path.dirname(primary), "removed-music"))
    if _n_tray:
        log.info("removed-music：%d 批 / %d 首 / %.0f MB（保留最近 %d 批，可用 --restore 找回）",
                 _n_tray, _n_rm, _rm_bytes / 1048576.0, keep_trays)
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
            print(" 原因：" + lines[-1].strip())
            loc = [l.strip() for l in lines if l.strip().startswith("File ")]
            if loc:
                print(" 位置：" + loc[-1])
        print()
        print(" 常见原因和办法：")
        print("   1) 网络不通 / 音源接口暂时不可用 -> 稍后重试，或换网络环境")
        print("   2) 没登录 / 登录失效              -> 双击 %s 打开面板，在「账号与音源」里扫码登录" % ENTRY_BAT)
        print("   3) 缺 Python 库                  -> 双击 %s 打开面板，在「工具」里修复依赖" % ENTRY_BAT)
        print()
        print(" 详细信息已写入 tools\\sync_radio.log")
        print("=" * 60)
        print()
        try:
            input(" 按回车键关闭...")
        except Exception:
            pass
        sys.exit(1)

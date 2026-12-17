# -*- coding: utf-8 -*-
"""把网易云账号歌单里的随机歌曲同步进游戏内「网易云电台」。

游戏内电台 = VISE + GTA6 Custom Radio 插件（<runner>\\plugins\\gta6-custom-radio\\music）。
本脚本负责把账号歌单里随机挑的歌下载成 mp3/flac，写成「歌名 - 歌手.ext」并补齐 ID3/标签，
游戏开着时它会几秒内自动发现新歌（不打断正在播的歌）。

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
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from nr import config as C  # noqa: E402
from nr.api import ApiError, NetEase, RateLimitError  # noqa: E402

STATE_PATH = os.path.join(C.APP_DIR, "sync_state.json")
AUDIO_EXTS = (".mp3", ".flac", ".m4a", ".ogg", ".wav", ".mp4", ".aac", ".wma")
_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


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
    游戏脚本直接 require 歌词库，不再需要后台服务；失败只记日志，不影响电台播放。"""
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
def try_client_login(cfg, api, log):
    """复用本机网易云音乐客户端已登录的会话（免扫码），成功返回账号信息。

    这里是独立实现，不依赖外挂 HUD 版 netease_radio.py；
    因此分发给别人时只需要 requests / mutagen / cryptography 三个依赖。
    """
    old = cfg["account"].get("cookie", "")
    try:
        from nr.client_cookie import read_client_cookie_string
        ck = read_client_cookie_string()
    except Exception as e:
        log.info("读取本机网易云客户端登录态失败: %s", e)
        return None
    if not ck:
        return None
    try:
        api.set_cookie(ck)
        acc = api.fetch_account()
    except Exception as e:
        log.info("校验客户端登录态失败: %r", e)
        acc = None
    if not acc:
        api.set_cookie(old)
        return None
    cfg["account"].update(acc)
    cfg["account"]["cookie"] = ck
    C.save_config(cfg)
    log.info("已复用本机网易云客户端的登录会话：%s (uid=%s, %s)",
             acc.get("nickname", ""), acc.get("uid"), acc.get("vip_label") or "普通用户")
    return acc


# ---------------------------------------------------------------------- 状态
def load_state():
    if os.path.exists(STATE_PATH):
        try:
            with open(STATE_PATH, "r", encoding="utf-8") as f:
                d = json.load(f)
            d.setdefault("tracks", {})
            d.setdefault("seen", [])
            return d
        except Exception:
            pass
    return {"tracks": {}, "seen": []}


def adopt_existing_files(st, music_dir, log=None):
    """把 music 目录里存在、但 state 没登记的音频补登记进 tracks。

    为什么必须补：tracks 不准会导致两个后果——
      1. 缩池判断 len(tracks) > pool_target 失效，池子能无限膨胀；
      2. want = pool_target - len(tracks) 偏大，把已有歌曲再下一遍（重复下载）。
    典型成因：--restore 用 shutil.move 移回文件（保留原 mtime）但没写 state；
             或 state 文件被删/上次运行被强杀。

    已有登记的一律不动（按 file 字段比对），只补缺的。
    返回补进来的条数。
    """
    tracks = st.setdefault("tracks", {})
    if not music_dir or not os.path.isdir(music_dir):
        return 0

    known_files = set(it.get("file", "") for it in tracks.values())
    adopted = 0
    for fn in sorted(os.listdir(music_dir)):
        if os.path.splitext(fn)[1].lower() not in AUDIO_EXTS:
            continue
        p = os.path.join(music_dir, fn)
        if not os.path.isfile(p):
            continue
        stem = os.path.splitext(fn)[0]
        if " - " in stem:
            title, artists = stem.rsplit(" - ", 1)
        else:
            title, artists = stem, ""
        key = "file:" + fn          # 合成 key：不冒充真实 song id
        if key in tracks or fn in known_files:
            continue
        try:
            mtime = os.path.getmtime(p)
        except Exception:
            mtime = time.time()
        tracks[key] = {
            "file": fn,
            "title": title.strip(),
            "artists": artists.strip(),
            "ext": os.path.splitext(fn)[1].lstrip(".").lower(),
            "br": 0,
            "ts": mtime,
            "adopted": True,        # 标记：来自本地扫描，非本次下载
        }
        adopted += 1
    if adopted and log:
        log.info("[修复] 有 %d 首歌只在磁盘上、没进同步状态，已补登记（不会重复下载）", adopted)
    return adopted


def save_state(st):
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)
    os.replace(tmp, STATE_PATH)


# ---------------------------------------------------------------------- 文件名 / 标签
def safe_name(text):
    s = _BAD.sub(" ", str(text or ""))
    s = re.sub(r"\s+", " ", s).strip().strip(".")
    return s.strip()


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
    log.info("想凑够数量，任选一种（改完再双击 02-同步歌单.bat）：")
    log.info("  1) 扩大歌单来源 —— 把 tools\\config.json 里 game_radio.playlists 改成：")
    log.info('       ["fav", "daily", "all_mine"]')
    log.info("     fav=我喜欢的音乐  daily=每日推荐(~30 首，每天刷新，跑几次就攒够)")
    log.info("     all_mine=你自己建的全部歌单（不含收藏别人的）")
    log.info("  2) 想用收藏的别人的歌单 —— 把它的歌单 ID 加进同一个列表，例如：")
    log.info('       ["fav", "daily", "123456789"]')
    log.info("     （歌单 ID 是网易云歌单链接里 id= 后面那串数字）")
    log.info("  3) 或者把数量改小到和你歌单匹配 —— 同一个文件里 game_radio.pool_tracks 改小")
    log.info("     当前是 %d，歌单里只有 %d 首，可以改成 %d",
             pool_target, source_total, max(1, min(source_total, pool_target)))
    log.info("=" * 62)


def collect_candidates(api, uid, tokens, log):
    pls = api.user_playlists(uid)
    mine = [p for p in pls if p.get("creator_id") == uid]
    fav = next((p for p in mine if p["name"].endswith("喜欢的音乐")), None) or (mine[0] if mine else None)
    ids, labels = [], []
    for tok in tokens:
        tok = str(tok).strip()
        if not tok:
            continue
        try:
            if tok == "fav":
                if not fav:
                    raise ApiError("找不到「我喜欢的音乐」歌单")
                info = api.playlist_info(fav["id"])
                ids += info["ids"]
                labels.append("我喜欢的音乐")
            elif tok == "daily":
                d = api.recommend_ids()
                if d:
                    ids += d
                    labels.append("每日推荐")
            elif tok == "all_mine":
                for p in mine:
                    info = api.playlist_info(p["id"])
                    ids += info["ids"]
                    labels.append(p["name"])
            else:
                info = api.playlist_info(tok)
                if not info["ids"]:
                    continue
                ids += info["ids"]
                labels.append(info["name"] or ("歌单 " + tok))
        except ApiError as e:
            log.info("歌单 %s 读取失败: %s", tok, e)
    seen, uniq = set(), []
    for i in ids:
        if i not in seen:
            seen.add(i)
            uniq.append(i)
    return uniq, labels


def retire_tracks(state, tracks, dirs, n_remove, log, dry_run=False):
    """把最旧的 n_remove 首歌从池里退掉（移到 removed-music，不硬删，可用 --restore 找回）。

    返回实际退掉的数量。--rotate 换血和「池子超额自动缩池」都走这里，
    保证两条路径的文件搬移行为完全一致（不会一边删一边留）。
    """
    if n_remove <= 0 or not tracks:
        return 0
    items = sorted(tracks.items(), key=lambda kv: kv[1].get("ts", 0))
    n_remove = min(n_remove, len(items))
    tray = os.path.join(os.path.dirname(dirs[0]), "removed-music",
                        "tray-" + time.strftime("%Y%m%d-%H%M%S"))
    removed = 0
    for sid, it in items[:n_remove]:
        if not dry_run:
            for d in dirs:
                src = os.path.join(d, it.get("file", ""))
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
            tracks.pop(sid, None)
        removed += 1
    if removed and not dry_run:
        log.info("已把最旧的 %d 首移到 removed-music（可用 --restore 找回）", removed)
    return removed


# ---------------------------------------------------------------------- 主流程
def main():
    ap = argparse.ArgumentParser(description="同步网易云账号歌单到游戏内网易云电台")
    ap.add_argument("--count", type=int, default=None, help="最多新增多少首（默认补满歌曲池）")
    ap.add_argument("--quiet", action="store_true", help="不往控制台输出")
    ap.add_argument("--dry-run", action="store_true", help="只看会下载什么，不写文件")
    ap.add_argument("--list", action="store_true", help="列出当前歌曲池")
    ap.add_argument("--summary", action="store_true",
                    help="只看歌曲池概况（数量/占用/最旧最新几首），不逐首列出")
    ap.add_argument("--restore", nargs="?", const="*", default=None, help="把 removed-music 里的歌移回 music")
    ap.add_argument("--restore-latest", action="store_true",
                    help="只找回最近一次换掉/退掉的那一批歌（推荐，不会把池子撑爆）")
    ap.add_argument("--pool", type=int, default=None, help="覆盖歌曲池数量并写回 config.json（之后 02 同步也按这个数）")
    ap.add_argument("--rotate", type=int, nargs="?", const=-1, default=None, metavar="N",
                    help="换血：退掉最旧的 N 首，再从歌单补同样多的新歌（只取和现有池子不重复的）。"
                         "不带数字 = 用当前 pool_tracks 的数量（一键更新歌单就是这么调的）")
    ap.add_argument("--source", default=None,
                    help="换血时从哪里找歌：fav（我喜欢的音乐）/ daily / all_mine / 歌单ID，"
                         "多个用逗号分隔。不填 = 用 config 里的 playlists")
    ap.add_argument("--yes", action="store_true", help="不询问，直接执行")
    args = ap.parse_args()
    log = setup_log(args.quiet)

    cfg = C.load_config()
    gr = cfg.get("game_radio") or {}
    dirs = resolve_music_dirs(gr)
    if not dirs:
        log.info("找不到游戏电台 music 目录（follow_launcher=%s，配置=%s）",
                 gr.get("follow_launcher", True), gr.get("music_dir"))
        log.info("请确认 VISE + GTA6 Custom Radio 已安装，或检查 config.json 的 game_radio.music_dir")
        return 1
    primary, extra_dirs = dirs[0], dirs[1:]
    state = load_state()
    tracks = state["tracks"]

    # 把「磁盘上有、state 没登记」的歌补进 tracks（--restore 恢复过的、state 被删过的都属这类），
    # 否则 want 会按 0 基数算，把已经存在的歌再下一遍。
    if dirs:
        if adopt_existing_files(state, dirs[0], log):
            save_state(state)

    # ---- --summary（给 07-更新歌单.bat 用：只说结论，不刷屏）
    if args.summary:
        gr0 = cfg.get("game_radio") or {}
        cap = int(args.pool or gr0.get("pool_tracks") or 30)
        items = sorted(tracks.items(), key=lambda kv: kv[1].get("ts", 0))
        total_mb = 0.0
        for _sid, it in items:
            try:
                total_mb += os.path.getsize(os.path.join(primary, it.get("file", ""))) / 1048576.0
            except Exception:
                pass
        print("  当前位置：%s" % primary)
        print("  歌曲数量：%d 首（配置上限 %d 首）" % (len(tracks), cap))
        print("  占用空间：%.0f MB" % total_mb)
        if items:
            first = items[0][1].get("file", "")
            last = items[-1][1].get("file", "")
            print("  最旧的一首：%s" % first)
            print("  最新的一首：%s" % last)
        # removed-music 里还有多少可找回的
        rm = os.path.join(os.path.dirname(primary), "removed-music")
        n_removed = 0
        if os.path.isdir(rm):
            for root, _d, fs in os.walk(rm):
                n_removed += sum(1 for f in fs if f.lower().endswith(AUDIO_EXTS))
        print("  removed-music 里可找回：%d 首" % n_removed)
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
        pool_cap = int(args.pool or gr.get("pool_tracks") or 30)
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
        log.info("恢复了 %d 个文件到 music", total)
        # 恢复完把磁盘上多出来的文件补登记进 state，避免下次又当「无主文件」重复下载
        if adopt_existing_files(state, primary, log):
            save_state(state)
        if total and len(tracks) > pool_cap:
            log.info("[注意] 现在池子里有 %d 首，超过配置的 %d 首。"
                     "下次双击 02-同步歌单.bat 会自动把最旧的 %d 首再移回 removed-music。",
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
        src = os.path.join(primary, fn)
        if not os.path.exists(src):
            continue
        for d in extra_dirs:
            dst = os.path.join(d, fn)
            if not os.path.exists(dst):
                try:
                    link_or_copy(src, dst)
                    fixed += 1
                except Exception as be:
                    log.info("  [警告] 复制到 %s 失败: %r", d, be)
    if fixed:
        log.info("副目录补齐 %d 个文件", fixed)

    # ---- 登录态
    api = NetEase(cfg["account"].get("cookie", ""))
    acc = None
    try:
        acc = api.fetch_account()
    except Exception:
        acc = None
    if not acc:
        try:
            acc = try_client_login(cfg, api, log)
        except Exception as e:
            log.info("读取客户端登录态失败: %r", e)
    if not acc:
        log.info("未登录/登录失效：请先在本机登录网易云音乐 PC 客户端，再重新运行本脚本")
        return 1
    uid = acc["uid"]

    # ---- 歌单候选
    # --source 优先：换血时想指定「就从我喜欢的音乐里找」，不受 config 影响的临时覆盖。
    if args.source:
        playlists = [t.strip() for t in str(args.source).split(",") if t.strip()]
    else:
        playlists = gr.get("playlists") or cfg.get("playlists") or ["fav"]
    all_ids, labels = collect_candidates(api, uid, playlists, log)
    if not all_ids:
        log.info("歌单里没有歌曲")
        return 1
    src_label = " + ".join(labels[:3]) + (" 等" if len(labels) > 3 else "")

    pool_target = int(args.pool or gr.get("pool_tracks") or 30)
    quality = gr.get("quality") or cfg.get("quality") or "exhigh"

    # 命令行明确给了 --pool：写回 config.json，避免下次直接双击 02（不带 --pool）时按旧数量把歌缩掉
    if args.pool is not None:
        try:
            if int(gr.get("pool_tracks") or 0) != pool_target:
                gr["pool_tracks"] = pool_target
                cfg["game_radio"] = gr
                C.save_config(cfg)
                log.info("歌曲池数量已写回 config.json：pool_tracks=%d", pool_target)
        except Exception as e:
            log.info("写回 pool_tracks 失败（不影响本次同步）: %r", e)

    # ---- 先缩池（多了把最旧的移到 removed-music，不硬删，可用 --restore 找回）
    if len(tracks) > pool_target:
        n_remove = len(tracks) - pool_target
        log.info("歌曲池超出 %d 首，把最旧的 %d 首移到 removed-music（可用 --restore 找回）",
                 pool_target, n_remove)
        retire_tracks(state, tracks, dirs, n_remove, log, dry_run=args.dry_run)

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
            log.info("歌单里共 %d 首，全部都已经在歌曲池里了（池子 %d/%d 首），没有新歌可加。",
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

    # ---- 换血：池子满的时候想换一批歌（「07-更新歌单」走的这条路）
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

    # ---- 计算还要加几首
    want = (pool_target - (len(tracks) - dry_retired)) if args.count is None else max(0, args.count)
    if want <= 0:
        log.info("歌曲池已满（%d/%d 首）。想换一批歌就双击 07-更新歌单.bat；"
                 "想扩容就把 tools\\config.json 的 game_radio.pool_tracks 改大"
                 "（或命令行 --pool 新数量）后再双击 02-同步歌单.bat", len(tracks), pool_target)
        save_state(state)
        _run_lyrics_pregen(dirs, log)
        return 0


    # 候选池比目标还小：这一轮注定填不满，提前说一声（完整的补救办法在结尾统一给）
    if len(fresh) < want:
        log.info("[注意] 可加的歌只有 %d 首，比需要的 %d 首少，这一轮填不满歌曲池。",
                 len(fresh), want)
    random.shuffle(fresh)
    candidates = fresh

    log.info("账号: %s | 来源: %s（%d 首可选）| 歌曲池: %d 首 | 本次要加: %d 首 | 同步目录: %d 个",
             acc.get("nickname", ""), src_label, len(candidates), pool_target, want, len(dirs))
    for d in dirs:
        log.info("   -> %s", d)

    added, failed = 0, 0
    tried = set()
    attempts = 0
    max_attempts = max(60, want * 6)
    # 批量预取候选歌曲的元数据（一次几十首），避免逐首查询触发接口限流
    try:
        got = api.prefetch_metas(candidates[:max_attempts])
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
            meta, url = api.song_url(sid, quality, play_trial=False)
        except RateLimitError as e:
            failed += 1
            log.info("  限流跳过 %s (%s)（不记入 seen，下次会重试）", sid, e)
            time.sleep(1.5)
            continue
        except ApiError as e:
            failed += 1
            msg = str(e)
            log.info("  跳过 %s (%s)", sid, msg)
            # 只把永久不可用（下架/无版权/VIP）记入 seen；限流/网络问题不能拉黑
            if "限流" not in msg and "频繁" not in msg and any(
                    k in msg for k in ("不存在", "已下架", "无版权", "不可播放", "VIP", "试听")):
                if sid not in seen:
                    seen.add(sid)
                    state["seen"].append(sid)
            continue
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
            with api.http.get(url, stream=True, timeout=40, headers={"Referer": "https://music.163.com/"}) as r:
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
    log.info("完成：新增 %d 首，跳过/失败 %d 首；当前歌曲池 %d/%d 首，占 %.0f MB",
             added, failed, len(tracks), pool_target, total_mb)
    # 池子还是没满 —— 说明可选歌曲不够（或大量被跳过），给出补救办法
    _warn_if_pool_short(len(tracks), pool_target, len(all_ids), log)
    _run_lyrics_pregen(dirs, log)
    log.info("游戏里：上车打开电台轮选「网易云电台」；暂停菜单 → Custom Radio Settings 可改音量等")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)

# -*- coding: utf-8 -*-
"""网易云电台 Mod 本地面板（v1.6.0）：所有操作收进一个网页，根目录只留 1 个总入口 bat。

为什么做成网页面板（2026-12-18 用户决定，方案 C）：
  · 以前根目录 11 个 bat（01~10 + 一键安装），玩家要记住「哪个是干嘛的」，还要在 cmd 里
    敲数字选菜单；歌词/歌单/找回/扩容各自一个窗口，互相看不到状态。
  · 现在只留 `网易云电台.bat` → 启动本文件 → 浏览器打开 http://127.0.0.1:<随机端口>/，
    5 个页签：账号与音源 / 歌单来源 / 歌曲池 / 歌词 / 工具。
  · 只用 Python 标准库（http.server）—— 不引入 Flask 之类的依赖；页面内联在下面 HTML 里，
    完全离线可用（不引 CDN）。

安全：
  · 只监听 127.0.0.1（外网访问不到）；
  · 所有写操作（POST）要带 X-NR-Token 头（页面内嵌的随机 token），防别的网页 CSRF 打本地端口；
  · 真正的动作都是白名单（JOB_ACTIONS），参数做类型/范围校验，不拼接 shell 命令（subprocess 传 argv 列表）。

用法：
    python tools\\panel.py                 # 启动并打开浏览器
    python tools\\panel.py --no-browser    # 不自动开浏览器（只打印地址）
    python tools\\panel.py --port 8790     # 固定端口
"""
import argparse
import base64
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from nr import accounts as A  # noqa: E402
from nr import config as C  # noqa: E402
from nr import prefs as P  # noqa: E402
from nr.sources import (  # noqa: E402
    PROVIDER_META, PROVIDERS, SourceError, get_source, is_valid_provider,
    normalize_provider, provider_name,
)

import sync_radio as S  # noqa: E402

VERSION = "1.6.0"
TOKEN = secrets.token_urlsafe(18)
JOB_LOCK = threading.Lock()
JOB = {"id": 0, "name": "", "lines": [], "running": False, "done": True, "code": None}
LOGIN_LOCK = threading.Lock()
LOGIN = {"seq": 0, "provider": None, "status": "idle", "message": "", "qr": None,
         "running": False, "done": True, "account": None, "result": None, "stop": False}
LOGIN_THREAD = None

# 质量选项（展示名 -> prefs.quality 的值）
QUALITIES = [("standard", "标准 128k"), ("higher", "较高 192k"), ("exhigh", "极高 320k"),
             ("lossless", "无损 FLAC")]

# pip 依赖：4 个必需的 + qrcode（二维码图片，可选）
PIP_PKGS = ["requests", "mutagen", "cryptography", "pillow", "qrcode"]
PIP_MIRRORS = ["https://mirrors.cloud.tencent.com/pypi/simple/",
               "https://pypi.tuna.tsinghua.edu.cn/simple/"]


# ---------------------------------------------------------------------- 环境上下文
def _ctx():
    """读当前配置/runner/prefs/provider（每次请求现读，保证改了立刻生效）。"""
    cfg = C.load_config()
    gr = cfg.get("game_radio") or {}
    dirs = S.resolve_music_dirs(gr)
    primary = dirs[0] if dirs else ""
    runner = S._runner_from_music_dir(primary) if primary else None
    if runner and not os.path.isdir(runner):
        runner = None
    prefs = P.load_prefs(runner) if runner else {}
    raw = prefs.get("provider") or cfg.get("provider") or "netease"
    provider = normalize_provider(raw)
    return cfg, gr, dirs, primary, runner, prefs, provider


def _runners():
    try:
        from nr import discover
        return discover.find_runners(scan=False)
    except Exception:
        return []


def _pool_info(cfg, gr, dirs, primary, runner, prefs):
    if not primary:
        return None
    S.set_state_dir(primary)
    try:
        st = S.load_state()
    except Exception:
        st = {"tracks": {}, "seen": []}
    tracks = st.get("tracks") or {}
    cap = S.resolve_pool(None, prefs, gr, 30)
    total_mb = 0.0
    for it in tracks.values():
        try:
            total_mb += os.path.getsize(os.path.join(primary, it.get("file", ""))) / 1048576.0
        except Exception:
            pass
    try:
        disk = sum(1 for f in os.listdir(primary) if f.lower().endswith(S.AUDIO_EXTS))
    except Exception:
        disk = 0
    items = sorted(tracks.items(), key=lambda kv: kv[1].get("ts", 0))
    rm = os.path.join(os.path.dirname(primary), "removed-music")
    n_tray, n_removed, rm_bytes = S.removed_stats(rm)
    return {
        "count": len(tracks),
        "disk": disk,
        "cap": cap,
        "mine": sum(1 for it in tracks.values() if it.get("adopted")),
        "mb": round(total_mb, 1),
        "oldest": items[0][1].get("file", "") if items else "",
        "newest": items[-1][1].get("file", "") if items else "",
        "removed_trays": n_tray,
        "removed_count": n_removed,
        "removed_mb": round(rm_bytes / 1048576.0, 1),
    }


def _lyrics_info():
    cache_n = 0
    cp = os.path.join(HERE, "lyrics_cache.json")
    try:
        with open(cp, "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            cache_n = len(d)
    except Exception:
        cache_n = 0
    libs = []
    for rd in _runners():
        lib = os.path.join(rd, "scripts", "lib", "netease_lyrics_library.luau")
        lyr = os.path.join(rd, "scripts", "lyrics")
        size = os.path.getsize(lib) if os.path.isfile(lib) else 0
        png = 0
        if os.path.isdir(lyr):
            try:
                png = sum(1 for f in os.listdir(lyr) if f.lower().endswith(".png"))
            except Exception:
                png = 0
        libs.append({"root": rd, "lib_bytes": size, "png": png})
    return {"cache": cache_n, "libs": libs}


def _job_brief():
    with JOB_LOCK:
        return {"id": JOB["id"], "name": JOB["name"], "running": JOB["running"],
                "done": JOB["done"], "code": JOB["code"]}


def _public_account(acc):
    if not acc:
        return None
    return {"uid": acc.get("uid", ""), "nickname": acc.get("nickname", ""),
            "vip": bool(acc.get("vip")), "vip_label": acc.get("vip_label", ""),
            "updated": acc.get("updated", "")}


def api_state():
    cfg, gr, dirs, primary, runner, prefs, provider = _ctx()
    accounts = {}
    try:
        raw = A.list_accounts()
    except Exception:
        raw = {}
    for p, acc in raw.items():
        accounts[p] = _public_account(acc)
    runners = _runners()
    installed = any(os.path.isdir(os.path.join(rd, "plugins", "gta6-custom-radio")) for rd in runners)
    return {
        "version": VERSION,
        "provider": provider,
        "provider_name": provider_name(provider),
        "providers": [{"id": p, "name": PROVIDER_META[p]["name"],
                       "login": PROVIDER_META[p]["login"], "prefix": PROVIDER_META[p]["prefix"]}
                      for p in PROVIDERS],
        "accounts": accounts,
        "prefs": {"pool_tracks": prefs.get("pool_tracks"),
                  "playlists": prefs.get("playlists") or gr.get("playlists") or cfg.get("playlists") or ["fav"],
                  "quality": prefs.get("quality") or gr.get("quality") or cfg.get("quality") or "exhigh"},
        "qualities": QUALITIES,
        "runners": runners,
        "music_dir": primary,
        "installed": installed,
        "has_runner": bool(runners),
        "deps_ok": _has_imports(),
        "pool": _pool_info(cfg, gr, dirs, primary, runner, prefs),
        "job": _job_brief(),
    }


def _save_settings(provider=None, quality=None, playlists=None):
    cfg, gr, dirs, primary, runner, prefs, cur = _ctx()
    pr = dict(prefs)
    changed = []
    if provider is not None:
        if not is_valid_provider(provider):
            raise ValueError("不认识的音源：%r" % (provider,))
        p = normalize_provider(provider)
        pr["provider"] = p
        cfg["provider"] = p
        changed.append("音源 → %s" % provider_name(p))
    if quality is not None:
        q = str(quality).strip().lower()
        if q not in [x[0] for x in QUALITIES]:
            raise ValueError("不认识的音质：%r" % (quality,))
        pr["quality"] = q
        gr["quality"] = q
        cfg["game_radio"] = gr
        cfg["quality"] = q
        changed.append("音质 → %s" % q)
    if playlists is not None:
        if not isinstance(playlists, list):
            raise ValueError("playlists 必须是列表")
        clean = []
        for t in playlists:
            t = str(t).strip()
            if t and t not in clean:
                clean.append(t)
        if not clean:
            raise ValueError("至少选一个歌单来源")
        pr["playlists"] = clean
        gr["playlists"] = clean
        cfg["game_radio"] = gr
        cfg["playlists"] = clean
        changed.append("歌单来源 → %d 项" % len(clean))
    if runner:
        P.save_prefs(runner, pr)
    C.save_config(cfg)
    return changed


# ---------------------------------------------------------------------- 登录（扫码）
def _login_worker(seq, provider):
    src = get_source(provider, "")
    try:
        qr = src.login_qr()
    except Exception as e:
        with LOGIN_LOCK:
            if LOGIN["seq"] == seq:
                LOGIN.update({"status": "error", "message": "获取二维码失败：%s" % e,
                              "running": False, "done": True})
        return

    def on_qr(q):
        img = q.get("image") or b""
        data = ""
        if img:
            try:
                data = "data:image/png;base64," + base64.b64encode(img).decode("ascii")
            except Exception:
                data = ""
        with LOGIN_LOCK:
            if LOGIN["seq"] == seq:
                LOGIN["qr"] = {"url": q.get("url") or "", "image": data,
                               "expires": q.get("expires") or 300}
                LOGIN["status"] = "waiting"
                LOGIN["message"] = "请用 %s 扫码" % PROVIDER_META.get(provider, {}).get("login", "手机 App")

    def on_status(st):
        with LOGIN_LOCK:
            if LOGIN["seq"] == seq:
                LOGIN["status"] = st.get("status") or "waiting"
                LOGIN["message"] = st.get("message") or ""

    def stop():
        with LOGIN_LOCK:
            return bool(LOGIN["stop"]) or LOGIN["seq"] != seq

    try:
        res = A.qr_login(src, provider, on_qr=on_qr, on_status=on_status, stop=stop,
                         poll_interval=2.0, timeout=300)
    except Exception as e:
        res = {"status": "error", "message": "登录异常：%r" % (e,), "account": None}
    with LOGIN_LOCK:
        if LOGIN["seq"] == seq:
            LOGIN["result"] = res
            LOGIN["status"] = res.get("status") or "error"
            LOGIN["message"] = res.get("message") or ""
            LOGIN["account"] = res.get("account")
            LOGIN["running"] = False
            LOGIN["done"] = True


def login_start(provider):
    global LOGIN_THREAD
    if not is_valid_provider(provider):
        return False, "不认识的音源：%r" % (provider,)
    p = normalize_provider(provider)
    with LOGIN_LOCK:
        if LOGIN["running"]:
            return False, "已有登录流程在进行中（%s），请先等它结束或取消" % LOGIN["provider"]
        LOGIN.update({"seq": LOGIN["seq"] + 1, "provider": p, "status": "starting",
                      "message": "正在获取二维码…", "qr": None, "running": True,
                      "done": False, "account": None, "result": None, "stop": False})
        seq = LOGIN["seq"]
    t = threading.Thread(target=_login_worker, args=(seq, p), daemon=True)
    LOGIN_THREAD = t
    t.start()
    return True, ""


def login_state():
    with LOGIN_LOCK:
        d = dict(LOGIN)
    d.pop("stop", None)
    return d


def login_cancel():
    with LOGIN_LOCK:
        LOGIN["stop"] = True
        LOGIN["seq"] += 1
        LOGIN["running"] = False
        LOGIN["done"] = True
        LOGIN["status"] = "stopped"
        LOGIN["message"] = "已取消"
    return True


# ---------------------------------------------------------------------- 任务（子进程）
def _env_utf8():
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8:replace"
    env["PYTHONUTF8"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    return env


def _append_job_line(jid, line):
    with JOB_LOCK:
        if JOB["id"] == jid:
            JOB["lines"].append(line)
            if len(JOB["lines"]) > 6000:
                del JOB["lines"][:1000]


def _job_worker(jid, steps):
    final = 0
    for title, argv, allow_fail in steps:
        _append_job_line(jid, "▶ " + title)
        try:
            p = subprocess.Popen(argv, cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 stdin=subprocess.DEVNULL, env=_env_utf8(), text=True,
                                 encoding="utf-8", errors="replace", bufsize=1)
        except Exception as e:
            _append_job_line(jid, "[错误] 启动失败：%r" % (e,))
            final = 1
            break
        for line in p.stdout:
            _append_job_line(jid, line.rstrip("\r\n"))
        rc = p.wait()
        if rc != 0:
            if allow_fail:
                _append_job_line(jid, "[提示] 这一步没成功（退出码 %d），继续下一步" % rc)
            else:
                _append_job_line(jid, "[失败] 退出码 %d" % rc)
                final = rc
                break
    _append_job_line(jid, "■ 完成（退出码 %d）" % final if final == 0 else "■ 结束：有步骤失败（退出码 %d）" % final)
    _DEPS_CACHE["ok"] = None
    with JOB_LOCK:
        if JOB["id"] == jid:
            JOB["running"] = False
            JOB["done"] = True
            JOB["code"] = final


def job_snapshot(since=0):
    with JOB_LOCK:
        lines = JOB["lines"][since:] if since >= 0 else JOB["lines"]
        return {"id": JOB["id"], "name": JOB["name"], "running": JOB["running"],
                "done": JOB["done"], "code": JOB["code"], "total": len(JOB["lines"]),
                "lines": lines}


def start_job(name, steps):
    with JOB_LOCK:
        if JOB["running"]:
            return False, "已有任务在运行：%s" % JOB["name"], 0
        JOB.update({"id": JOB["id"] + 1, "name": name, "lines": [], "running": True,
                    "done": False, "code": None})
        jid = JOB["id"]
    threading.Thread(target=_job_worker, args=(jid, steps), daemon=True).start()
    return True, "", jid


def _py(*args):
    return [sys.executable] + list(args)


def _deps_missing():
    r = subprocess.run(_py("-c", "import requests, mutagen, cryptography, PIL"), cwd=HERE,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return r.returncode != 0


def _pip_steps():
    """pip 安装步骤：腾讯云镜像失败再换清华源。"""
    out = []
    for m in PIP_MIRRORS:
        out.append(("安装 Python 依赖（%s）" % ("腾讯云" if "tencent" in m else "清华"),
                    _py("-m", "pip", "install", "--disable-pip-version-check", "-q") + PIP_PKGS + ["-i", m],
                    True))
    return out


_DEPS_CACHE = {"t": 0.0, "ok": None}


def _has_imports(force=False):
    """依赖是否齐全（带 8 秒缓存：/api/state 每几秒被轮询一次，不能每次都起子进程）。"""
    now = time.time()
    if not force and _DEPS_CACHE["ok"] is not None and now - _DEPS_CACHE["t"] < 8:
        return _DEPS_CACHE["ok"]
    r = subprocess.run(_py("-c", "import requests, mutagen, cryptography, PIL"), cwd=HERE,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    _DEPS_CACHE["t"] = now
    _DEPS_CACHE["ok"] = (r.returncode == 0)
    return _DEPS_CACHE["ok"]


# 这些动作要跑 sync_radio / lyrics_pregen / gen_radio_pc_config，缺依赖会直接报错 ——
# 缺了就先自动补装（一次 pip），玩家不用先想起去点「修复依赖」。
NEED_DEPS = {"sync", "dry-run", "rotate", "resize", "restore-latest", "restore-all",
             "wipe", "lyrics", "lyrics-refetch", "lyrics-refetch-all", "pc-config", "launch"}


def build_job(action, params):
    """白名单动作 → [(标题, argv, allow_fail)]。参数在这里做校验（不接受任意命令）。"""
    params = params or {}
    if action in NEED_DEPS and not _has_imports(force=True):
        name, steps = _build_job(action, params)
        return name + "（先补装依赖）", _pip_steps() + steps
    return _build_job(action, params)


def _build_job(action, params):
    params = params or {}
    pool_arg = params.get("pool")
    kw = str(params.get("keyword") or "").strip()
    if action == "install":
        return "安装 / 更新 Mod", [("部署 Mod 到 VODKA runner", _py("install_mod.py", "--yes"), False)]
    if action == "deps":
        return "安装 Python 依赖", _pip_steps()
    if action == "sync":
        return "同步歌单（补满歌曲池）", [("同步歌单 + 预生成歌词", _py("sync_radio.py", "--yes"), False)]
    if action == "dry-run":
        return "预览（不下载、不改文件）", [("预览本次会下载什么", _py("sync_radio.py", "--dry-run"), False)]
    if action == "rotate":
        steps = []
        n = params.get("n")
        if n is not None:
            n = int(n)
            if n < 0 or n > 5000:
                raise ValueError("换血数量超出范围（0~5000）")
            steps.append(("换一批（退掉最旧 %d 首，补 %d 首新歌）" % (n, n),
                          _py("sync_radio.py", "--rotate", str(n), "--yes"), False))
        else:
            steps.append(("换一批（按当前歌曲池上限换血）",
                          _py("sync_radio.py", "--rotate", "--yes"), False))
        return "换一批新歌", steps
    if action == "resize":
        if pool_arg is None:
            raise ValueError("缺少数量")
        n = int(pool_arg)
        if n < P.POOL_MIN or n > P.POOL_MAX:
            raise ValueError("数量必须在 %d~%d 之间" % (P.POOL_MIN, P.POOL_MAX))
        return "改歌曲池上限为 %d 首" % n, [
            ("保存上限为 %d 首并同步" % n, _py("sync_radio.py", "--pool", str(n), "--yes"), False)]
    if action == "restore-latest":
        return "找回最近一批歌", [("从 removed-music 找回最近一批", _py("sync_radio.py", "--restore-latest"), False)]
    if action == "restore-all":
        return "找回全部已移走的歌", [("从 removed-music 全部找回", _py("sync_radio.py", "--restore"), False)]
    if action == "wipe":
        return "清空歌曲池", [("把 music 里的音频移到 removed-music（可找回）",
                              _py("sync_radio.py", "--wipe", "--yes"), False)]
    if action == "lyrics":
        return "预生成歌词（按现有文件）", [("按 music 现有文件重跑歌词预生成",
                                      _py("sync_radio.py", "--lyrics-only"), False)]
    if action == "lyrics-refetch":
        if not kw:
            raise ValueError("请输入要重抓的歌名 / 歌手关键词")
        if len(kw) > 80:
            raise ValueError("关键词太长")
        return "重抓歌词：%s" % kw, [("重抓包含「%s」的歌词" % kw,
                                   _py("lyrics_pregen.py", "--refetch", kw), False)]
    if action == "lyrics-refetch-all":
        return "清空歌词缓存并全部重抓", [("清空缓存 + 重新抓取全部歌词",
                                       _py("lyrics_pregen.py", "--refetch", "*"), False)]
    if action == "pc-config":
        return "生成 PC 音量条配置", [("读 radio.ini 生成 radio_pc_config.luau",
                                     _py("gen_radio_pc_config.py"), False)]
    if action == "launch":
        return "启动游戏（后台同步 + VODKA）", [("后台同步歌单并拉起 VODKA 启动器",
                                             _py("start_game.py"), False)]
    if action == "first-install":
        steps = []
        if not _has_imports():
            steps += _pip_steps()
        steps.append(("部署 Mod 到 VODKA runner", _py("install_mod.py", "--yes"), False))
        steps.append(("同步歌单 + 预生成歌词（未登录会跳过下载，只处理歌词）",
                      _py("sync_radio.py", "--yes"), True))
        steps.append(("生成 PC 音量条配置", _py("gen_radio_pc_config.py"), True))
        return "一键安装", steps
    raise ValueError("未知操作：%r" % (action,))


# ---------------------------------------------------------------------- 日志 / 文件夹
LOG_FILES = ("sync_radio.log", "lyrics_pregen.log")


def tail_log(name, lines=200):
    if name not in LOG_FILES:
        raise ValueError("不认识的日志文件")
    p = os.path.join(HERE, name)
    if not os.path.isfile(p):
        return ""
    try:
        with open(p, "r", encoding="utf-8", errors="replace") as f:
            data = f.read().splitlines()
        return "\n".join(data[-lines:])
    except Exception as e:
        return "读取失败：%r" % (e,)


def open_folder(which):
    cfg, gr, dirs, primary, runner, prefs, provider = _ctx()
    if which == "music":
        target = primary
    elif which == "removed":
        target = os.path.join(os.path.dirname(primary), "removed-music") if primary else ""
    else:
        target = ""
    if not target or not os.path.isdir(target):
        return False, "目录不存在：%s" % (target or "(未找到 music 目录)")
    try:
        os.startfile(target)  # noqa: S606  (Windows 专用，打开资源管理器)
        return True, ""
    except Exception as e:
        return False, "打开失败：%r" % (e,)


# ---------------------------------------------------------------------- 歌单
def api_playlists():
    cfg, gr, dirs, primary, runner, prefs, provider = _ctx()
    selected = prefs.get("playlists") or gr.get("playlists") or cfg.get("playlists") or ["fav"]
    out = {"provider": provider, "provider_name": provider_name(provider),
           "selected": list(selected), "playlists": [], "error": "", "daily": provider != "qq"}
    acc = A.get_account(provider)
    if not acc:
        out["error"] = "还没登录 %s —— 请先到「账号与音源」页扫码登录" % provider_name(provider)
        return out
    try:
        src = get_source(provider, acc.get("cookie", ""))
        info = src.fetch_account()
        if not info:
            out["error"] = "登录已失效，请重新扫码登录"
            return out
        pls = src.user_playlists(info.get("uid"))
        out["playlists"] = [{"id": str(p.get("id")), "name": p.get("name") or "(未命名)",
                             "count": int(p.get("count") or 0), "kind": p.get("kind") or "created"}
                            for p in pls]
        out["account"] = _public_account({**acc, **info})
    except SourceError as e:
        out["error"] = "读取歌单失败：%s" % e
    except Exception as e:
        out["error"] = "读取歌单异常：%r" % (e,)
    return out


# ---------------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    server_version = "NRPanel/" + VERSION

    def log_message(self, fmt, *args):  # 安静点：不往控制台刷访问日志
        pass

    # ---- 工具 ----
    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > 1024 * 1024:
            return {}
        raw = self.rfile.read(n)
        try:
            d = json.loads(raw.decode("utf-8"))
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}

    def _check_token(self):
        return self.headers.get("X-NR-Token", "") == TOKEN

    # ---- GET ----
    def do_GET(self):
        u = urlparse(self.path)
        path = u.path
        qs = parse_qs(u.query)
        try:
            if path == "/" or path == "/index.html":
                self._send(200, HTML.replace("__TOKEN__", TOKEN).replace("__VERSION__", VERSION),
                           "text/html; charset=utf-8")
                return
            if path == "/api/ping":
                self._json({"ok": True, "app": "nr-panel", "version": VERSION})
                return
            if path == "/api/state":
                self._json(api_state())
                return
            if path == "/api/login/state":
                self._json(login_state())
                return
            if path == "/api/playlists":
                self._json(api_playlists())
                return
            if path == "/api/lyrics-info":
                self._json(_lyrics_info())
                return
            if path == "/api/job":
                try:
                    since = int((qs.get("since") or ["0"])[0])
                except Exception:
                    since = 0
                self._json(job_snapshot(max(0, since)))
                return
            if path == "/api/log":
                name = (qs.get("name") or ["sync_radio.log"])[0]
                try:
                    self._json({"name": name, "text": tail_log(name)})
                except ValueError as e:
                    self._json({"error": str(e)}, 400)
                return
            self._json({"error": "not found"}, 404)
        except Exception as e:
            self._json({"error": "服务端异常：%r" % (e,)}, 500)

    # ---- POST ----
    def do_POST(self):
        u = urlparse(self.path)
        path = u.path
        if not self._check_token():
            self._json({"error": "token 不匹配（请从面板页面操作）"}, 403)
            return
        body = self._body()
        try:
            if path == "/api/settings":
                changed = _save_settings(provider=body.get("provider"), quality=body.get("quality"))
                self._json({"ok": True, "changed": changed})
                return
            if path == "/api/playlists":
                changed = _save_settings(playlists=body.get("playlists"))
                self._json({"ok": True, "changed": changed})
                return
            if path == "/api/login/start":
                ok, err = login_start(body.get("provider") or "")
                self._json({"ok": ok, "error": err}, 200 if ok else 409)
                return
            if path == "/api/login/cancel":
                login_cancel()
                self._json({"ok": True})
                return
            if path == "/api/account/logout":
                p = body.get("provider")
                if not is_valid_provider(p):
                    self._json({"error": "不认识的音源"}, 400)
                    return
                A.clear_account(normalize_provider(p))
                self._json({"ok": True})
                return
            if path == "/api/job/start":
                action = str(body.get("action") or "")
                try:
                    name, steps = build_job(action, body.get("params") or {})
                except ValueError as e:
                    self._json({"error": str(e)}, 400)
                    return
                ok, err, jid = start_job(name, steps)
                self._json({"ok": ok, "error": err, "id": jid, "name": name}, 200 if ok else 409)
                return
            if path == "/api/open":
                ok, err = open_folder(str(body.get("which") or ""))
                self._json({"ok": ok, "error": err}, 200 if ok else 400)
                return
            self._json({"error": "not found"}, 404)
        except ValueError as e:
            self._json({"error": str(e)}, 400)
        except Exception as e:
            self._json({"error": "服务端异常：%r" % (e,)}, 500)


# ---------------------------------------------------------------------- 页面
HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>网易云电台</title>
<style>
:root{
  --bg:#f3f4f7; --card:#ffffff; --line:#e5e7eb; --text:#1b1f24; --muted:#6b7280;
  --accent:#3b6ef5; --accent-2:#eef3ff; --danger:#dc2626; --ok:#16a34a; --warn:#b45309;
  --netease:#e23b3b; --qq:#1fae6b; --kugou:#2b7fff;
  --radius:14px;
}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);
  font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  font-size:14px;line-height:1.55}
header{position:sticky;top:0;z-index:10;background:rgba(255,255,255,.92);backdrop-filter:blur(8px);
  border-bottom:1px solid var(--line);padding:12px 22px;display:flex;align-items:center;gap:12px}
header h1{font-size:17px;margin:0;font-weight:650;letter-spacing:.3px}
.badge{font-size:12px;color:var(--muted);border:1px solid var(--line);border-radius:999px;padding:1px 9px}
.spacer{flex:1}
.chip{display:inline-flex;align-items:center;gap:6px;font-size:13px;padding:4px 11px;border-radius:999px;
  background:var(--accent-2);color:#1e3a8a;border:1px solid #dbe4ff}
.chip.dot::before{content:"";width:8px;height:8px;border-radius:50%;background:var(--accent)}
.chip.p-netease{background:#fdecec;border-color:#f8c9c9;color:#9b1c1c}
.chip.p-netease.dot::before{background:var(--netease)}
.chip.p-qq{background:#e8f8f0;border-color:#bfe9d5;color:#11633c}
.chip.p-qq.dot::before{background:var(--qq)}
.chip.p-kugou{background:#e9f2ff;border-color:#c6dcff;color:#14428f}
.chip.p-kugou.dot::before{background:var(--kugou)}
nav{display:flex;gap:4px;padding:10px 22px 0;flex-wrap:wrap}
nav button{border:0;background:transparent;padding:9px 16px;border-radius:10px 10px 0 0;font-size:14px;
  cursor:pointer;color:var(--muted);font-family:inherit}
nav button:hover{background:#e9ebf1}
nav button.on{background:var(--card);color:var(--text);font-weight:600;box-shadow:0 -1px 0 var(--line) inset}
main{padding:0 22px 40px}
.card{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);padding:18px 20px;
  margin-top:14px;box-shadow:0 1px 2px rgba(16,24,40,.04)}
.card h2{font-size:15px;margin:0 0 10px;font-weight:650}
.card h3{font-size:13px;margin:14px 0 6px;color:var(--muted);font-weight:600;text-transform:none}
.muted{color:var(--muted)}
.small{font-size:12px}
.row{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.btn{border:1px solid var(--line);background:#fff;color:var(--text);padding:7px 14px;border-radius:9px;
  cursor:pointer;font-size:13px;font-family:inherit}
.btn:hover{background:#f7f8fa}
.btn.primary{background:var(--accent);border-color:var(--accent);color:#fff}
.btn.primary:hover{filter:brightness(.95)}
.btn.danger{color:var(--danger);border-color:#f3c4c4}
.btn.danger:hover{background:#fef2f2}
.btn:disabled{opacity:.45;cursor:not-allowed}
.providers{display:grid;grid-template-columns:repeat(auto-fit,minmax(250px,1fr));gap:14px}
.prov{border:1px solid var(--line);border-radius:12px;padding:14px 16px;background:#fff;position:relative}
.prov.cur{border-color:var(--accent);box-shadow:0 0 0 3px var(--accent-2)}
.prov .name{font-weight:650;font-size:15px;display:flex;align-items:center;gap:8px}
.prov .dot{width:9px;height:9px;border-radius:50%}
.prov .meta{margin:8px 0 10px;font-size:13px}
.prov .tag{font-size:11px;padding:1px 7px;border-radius:6px;background:#f1f3f7;color:var(--muted);margin-left:6px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:12px}
.stat{background:#f8f9fb;border:1px solid var(--line);border-radius:11px;padding:11px 13px}
.stat .k{font-size:12px;color:var(--muted)}
.stat .v{font-size:19px;font-weight:650;margin-top:2px}
.stat .v small{font-size:12px;font-weight:400;color:var(--muted)}
.plist{max-height:360px;overflow:auto;border:1px solid var(--line);border-radius:10px;padding:4px 6px;background:#fff}
.plist label{display:flex;align-items:center;gap:8px;padding:7px 8px;border-radius:7px;cursor:pointer}
.plist label:hover{background:#f5f7fb}
.plist .cnt{margin-left:auto;color:var(--muted);font-size:12px}
.plist .kind{font-size:11px;color:var(--muted);border:1px solid var(--line);border-radius:5px;padding:0 5px}
input[type=text],input[type=number],select{border:1px solid var(--line);border-radius:8px;padding:7px 10px;
  font-size:13px;font-family:inherit;background:#fff;color:var(--text)}
input[type=number]{width:96px}
textarea{width:100%;border:1px solid var(--line);border-radius:8px;padding:8px 10px;font-size:12px;
  font-family:ui-monospace,Consolas,monospace;background:#fff}
pre#joblog{background:#0f172a;color:#dbe4f0;border-radius:10px;padding:12px 14px;font-size:12px;
  font-family:ui-monospace,Consolas,"Courier New",monospace;max-height:300px;overflow:auto;white-space:pre-wrap;
  margin:0;line-height:1.5}
pre#logview{background:#0f172a;color:#dbe4f0;border-radius:10px;padding:12px 14px;font-size:12px;
  font-family:ui-monospace,Consolas,"Courier New",monospace;max-height:320px;overflow:auto;white-space:pre-wrap;margin:0}
.modal{position:fixed;inset:0;background:rgba(15,23,42,.45);display:none;align-items:center;justify-content:center;z-index:50}
.modal.on{display:flex}
.modal .box{background:#fff;border-radius:16px;padding:22px 24px;width:min(420px,92vw);text-align:center;
  box-shadow:0 20px 50px rgba(15,23,42,.25)}
.modal img{width:220px;height:220px;image-rendering:pixelated;border:1px solid var(--line);border-radius:10px;
  background:#fff}
.modal .qurl{word-break:break-all;font-size:12px;color:var(--muted);margin-top:8px}
.modal .st{margin:10px 0 4px;font-size:14px;font-weight:600}
.banner{background:#fff7ed;border:1px solid #fed7aa;color:#9a3412;border-radius:12px;padding:12px 16px;
  margin-top:14px;display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.toast{position:fixed;left:50%;bottom:26px;transform:translateX(-50%);background:#111827;color:#fff;
  padding:9px 18px;border-radius:999px;font-size:13px;opacity:0;transition:opacity .2s;pointer-events:none;z-index:99}
.toast.on{opacity:.92}
.hide{display:none !important}
hr.sep{border:0;border-top:1px solid var(--line);margin:16px 0}
.ok{color:var(--ok)} .bad{color:var(--danger)} .warn{color:var(--warn)}
</style>
</head>
<body>
<header>
  <h1>网易云电台</h1><span class="badge">v__VERSION__</span>
  <div class="spacer"></div>
  <span class="chip dot" id="h-provider">—</span>
  <span class="chip" id="h-account">未登录</span>
  <button class="btn" onclick="refresh()">刷新</button>
</header>
<nav>
  <button data-tab="accounts" class="on" onclick="go('accounts')">账号与音源</button>
  <button data-tab="playlists" onclick="go('playlists')">歌单来源</button>
  <button data-tab="pool" onclick="go('pool')">歌曲池</button>
  <button data-tab="lyrics" onclick="go('lyrics')">歌词</button>
  <button data-tab="tools" onclick="go('tools')">工具</button>
</nav>
<main>
  <div id="banner"></div>

  <!-- 账号与音源 -->
  <section id="tab-accounts">
    <div class="card">
      <h2>音源（三选一，全局生效）</h2>
      <p class="muted small" style="margin-top:-4px">三家都支持账号扫码登录。VIP / 付费歌会跳过并提示，不会跨平台找源。切换音源不会丢另一家的登录态。</p>
      <div class="providers" id="prov-list"></div>
    </div>
    <div class="card">
      <h2>说明</h2>
      <ul class="muted small" style="margin:0;padding-left:18px">
        <li>网易云：除了扫码，还能自动复用本机「网易云音乐 PC 客户端」已登录的会话（装了客户端并登录即可，不用扫码）。</li>
        <li>QQ 音乐 / 酷狗音乐：必须扫码登录一次，登录态保存在 <code>%APPDATA%\NetEaseRadio\accounts.json</code>，换包/重装不丢。</li>
        <li>扫码后状态会自动刷新；二维码过期点「扫码登录」重新生成。</li>
      </ul>
    </div>
  </section>

  <!-- 歌单来源 -->
  <section id="tab-playlists" class="hide">
    <div class="card">
      <div class="row" style="justify-content:space-between">
        <h2 style="margin:0">从哪些歌单里选歌</h2>
        <div class="row">
          <button class="btn" onclick="loadPlaylists()">重新读取</button>
          <button class="btn primary" onclick="savePlaylists()">保存</button>
        </div>
      </div>
      <p class="muted small">勾选的来源会被「同步歌单」用来挑歌；同步时按顺序去重合并。至少保留一个。</p>
      <div id="pl-status" class="muted small"></div>
      <div class="plist" id="pl-list" style="margin-top:8px"></div>
      <h3>手动添加歌单 ID（逗号分隔）</h3>
      <div class="row">
        <input type="text" id="pl-manual" placeholder="例如 123456789" style="flex:1;min-width:200px">
        <button class="btn" onclick="addManual()">添加</button>
      </div>
      <p class="muted small">歌单 ID 在歌单链接里：网易云是 <code>id=</code> 后面那串数字；QQ 是歌单页地址里的数字；酷狗是 <code>collection_…</code> 或列表 id。</p>
    </div>
  </section>

  <!-- 歌曲池 -->
  <section id="tab-pool" class="hide">
    <div class="card">
      <div class="row" style="justify-content:space-between">
        <h2 style="margin:0">歌曲池概况</h2>
        <span class="muted small" id="pool-path"></span>
      </div>
      <div class="grid" id="pool-stats" style="margin-top:12px"></div>
      <div class="row" style="margin-top:14px">
        <span class="muted small">音质</span>
        <select id="quality" onchange="setQuality(this.value)"></select>
      </div>
    </div>
    <div class="card">
      <h2>操作</h2>
      <div class="row">
        <button class="btn primary" onclick="job('sync')">同步歌单（补满）</button>
        <button class="btn" onclick="job('rotate')">换一批（按上限换血）</button>
        <button class="btn" onclick="job('dry-run')">预览（不下载）</button>
        <button class="btn" onclick="job('restore-latest')">找回最近一批</button>
        <button class="btn" onclick="job('restore-all')">找回全部</button>
      </div>
      <hr class="sep">
      <div class="row">
        <span class="muted small">歌曲池上限</span>
        <input type="number" id="pool-n" min="1" max="5000" step="1">
        <button class="btn" onclick="resizePool()">改上限并同步</button>
        <span class="muted small">上限存在 runner 下的 <code>.radio_prefs.json</code>，换包/重装不丢。</span>
      </div>
      <hr class="sep">
      <div class="row">
        <button class="btn danger" onclick="wipePool()">清空歌曲池</button>
        <span class="muted small">不硬删：音频移到 <code>removed-music</code>，之后可「找回最近一批」原样找回。</span>
      </div>
    </div>
    <div class="card">
      <div class="row" style="justify-content:space-between">
        <h2 style="margin:0">任务输出</h2>
        <span class="muted small" id="job-name"></span>
      </div>
      <pre id="joblog" style="margin-top:10px">（还没有运行任务）</pre>
    </div>
  </section>

  <!-- 歌词 -->
  <section id="tab-lyrics" class="hide">
    <div class="card">
      <h2>歌词</h2>
      <p class="muted small">歌词按「歌名 + 歌手」匹配，三家音源依次兜底（网易云 → QQ 音乐 → 酷狗音乐，都用公开接口，不用登录）。</p>
      <div class="grid" id="lyr-stats" style="margin-top:10px"></div>
      <div class="row" style="margin-top:14px">
        <button class="btn primary" onclick="job('lyrics')">按现有歌曲预生成</button>
        <button class="btn" onclick="job('lyrics-refetch-all')">清空缓存并全部重抓</button>
      </div>
      <hr class="sep">
      <div class="row">
        <span class="muted small">重抓指定歌词</span>
        <input type="text" id="lyr-kw" placeholder="歌名或歌手关键词" style="flex:1;min-width:200px">
        <button class="btn" onclick="refetchLyrics()">重抓</button>
      </div>
      <p class="muted small">只在歌词不对 / 缺失时用。你往 music 里自己加的歌曲，点「按现有歌曲预生成」即可被抓到。</p>
    </div>
    <div class="card">
      <div class="row" style="justify-content:space-between">
        <h2 style="margin:0">任务输出</h2>
        <span class="muted small" id="job-name-2"></span>
      </div>
      <pre id="joblog-2" style="margin-top:10px">（还没有运行任务）</pre>
    </div>
  </section>

  <!-- 工具 -->
  <section id="tab-tools" class="hide">
    <div class="card">
      <h2>安装与启动</h2>
      <div class="row">
        <button class="btn primary" onclick="job('first-install')">一键安装 / 更新</button>
        <button class="btn" onclick="job('install')">只部署 Mod 到 VODKA</button>
        <button class="btn" onclick="job('pc-config')">生成 PC 音量条配置</button>
        <button class="btn" onclick="job('launch')">启动游戏（后台同步 + VODKA）</button>
      </div>
      <p class="muted small">「一键安装」= 装依赖 → 部署 Mod → 同步歌单 → 生成音量条配置（首次装用这个）。日常进游戏点「启动游戏」即可。</p>
      <hr class="sep">
      <h3>依赖</h3>
      <div class="row">
        <button class="btn" onclick="job('deps')">修复 Python 依赖</button>
        <span class="muted small">安装 requests / mutagen / cryptography / pillow / qrcode</span>
      </div>
    </div>
    <div class="card">
      <h2>文件夹与日志</h2>
      <div class="row">
        <button class="btn" onclick="openDir('music')">打开 music 文件夹</button>
        <button class="btn" onclick="openDir('removed')">打开 removed-music</button>
        <select id="log-sel">
          <option value="sync_radio.log">sync_radio.log</option>
          <option value="lyrics_pregen.log">lyrics_pregen.log</option>
        </select>
        <button class="btn" onclick="loadLog()">查看日志</button>
      </div>
      <pre id="logview" style="margin-top:10px">（点「查看日志」）</pre>
    </div>
    <div class="card">
      <h2>环境</h2>
      <div id="env-info" class="muted small"></div>
    </div>
    <div class="card">
      <div class="row" style="justify-content:space-between">
        <h2 style="margin:0">任务输出</h2>
        <span class="muted small" id="job-name-3"></span>
      </div>
      <pre id="joblog-3" style="margin-top:10px">（还没有运行任务）</pre>
    </div>
  </section>
</main>

<div class="modal" id="qr-modal">
  <div class="box">
    <div class="st" id="qr-title">扫码登录</div>
    <img id="qr-img" alt="二维码" style="display:none">
    <div id="qr-noimg" class="muted small hide">这个音源没有返回二维码图片，请用手机打开下面的链接扫码/授权。</div>
    <div class="qurl" id="qr-url"></div>
    <div class="st" id="qr-status" style="font-size:13px;font-weight:500"></div>
    <div class="row" style="justify-content:center;margin-top:12px">
      <button class="btn" onclick="cancelLogin()">取消</button>
      <button class="btn primary" onclick="closeQr()">关闭</button>
    </div>
  </div>
</div>
<div class="toast" id="toast"></div>

<script>
const TOKEN = "__TOKEN__";
const $ = (s) => document.querySelector(s);
let ST = null, TAB = "accounts", PL = null, LOGIN = null, JOB_OFFSET = 0, JOB_ID = -1, LOGIN_POLL = null, JOB_POLL = null;

function toast(msg, ms) {
  const t = $("#toast"); t.textContent = msg; t.classList.add("on");
  clearTimeout(t._h); t._h = setTimeout(() => t.classList.remove("on"), ms || 2200);
}
async function api(path, opts) {
  opts = opts || {};
  const headers = {"X-NR-Token": TOKEN};
  let body;
  if (opts.body !== undefined) { headers["Content-Type"] = "application/json"; body = JSON.stringify(opts.body); }
  const r = await fetch(path, {method: opts.method || "GET", headers, body});
  let j = {};
  try { j = await r.json(); } catch (e) {}
  if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
  return j;
}
function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
}
function fmtTime(s) { return s ? String(s).replace("T", " ") : ""; }

async function refresh() {
  try { ST = await api("/api/state"); } catch (e) { toast("读取状态失败：" + e.message); return; }
  renderHeader(); renderBanner(); renderAccounts(); renderPool(); renderEnv();
  if (TAB === "lyrics") loadLyricsInfo();
}
function renderHeader() {
  const p = ST.provider;
  const hp = $("#h-provider");
  hp.className = "chip dot p-" + p;
  hp.textContent = ST.provider_name;
  const acc = (ST.accounts || {})[p];
  $("#h-account").textContent = acc ? (acc.nickname || ("UID " + acc.uid)) : "未登录";
}
function renderBanner() {
  const b = $("#banner");
  if (!ST.has_runner) {
    b.innerHTML = '<div class="banner"><b>还没找到 VODKA runner 目录</b><span class="muted small">先装好 VODKA 启动器；找不到会自动扫描磁盘，也可以看 AI安装指令.md 用命令行 --target 指定。</span>' +
      '<button class="btn primary" onclick="job(\'first-install\')">一键安装</button></div>';
  } else if (!ST.installed) {
    b.innerHTML = '<div class="banner"><b>检测到 VODKA，但还没部署 Mod</b><span class="muted small">点右侧「一键安装」= 装依赖 + 部署 Mod + 同步歌单 + 生成音量条配置。</span>' +
      '<button class="btn primary" onclick="job(\'first-install\')">一键安装</button></div>';
  } else { b.innerHTML = ""; }
}
function renderAccounts() {
  const box = $("#prov-list"); let h = "";
  for (const p of ST.providers) {
    const acc = (ST.accounts || {})[p.id];
    const cur = ST.provider === p.id;
    const color = {netease: "var(--netease)", qq: "var(--qq)", kugou: "var(--kugou)"}[p.id] || "var(--accent)";
    h += '<div class="prov' + (cur ? " cur" : "") + '">';
    h += '<div class="name"><span class="dot" style="background:' + color + '"></span>' + esc(p.name) +
         (cur ? '<span class="tag">当前音源</span>' : '') + '</div>';
    h += '<div class="meta">' + (acc
      ? '<span class="ok">已登录</span> · ' + esc(acc.nickname || "?") + ' <span class="muted">UID ' + esc(acc.uid) + '</span>' +
        (acc.vip_label ? ' <span class="tag">' + esc(acc.vip_label) + '</span>' : '') +
        (acc.updated ? '<div class="muted small">更新于 ' + esc(acc.updated) + '</div>' : '')
      : '<span class="muted">未登录</span> <span class="muted small">· ' + esc(p.login) + '</span>') + '</div>';
    h += '<div class="row">';
    if (!cur) h += '<button class="btn primary" onclick="setProvider(\'' + p.id + '\')">切换为当前音源</button>';
    h += '<button class="btn" onclick="startLogin(\'' + p.id + '\')">' + (acc ? "重新扫码登录" : "扫码登录") + '</button>';
    if (acc) h += '<button class="btn danger" onclick="logout(\'' + p.id + '\')">退出登录</button>';
    h += '</div></div>';
  }
  box.innerHTML = h;
}
async function setProvider(p) {
  try { const r = await api("/api/settings", {method: "POST", body: {provider: p}}); toast("已切换：" + r.changed.join("，")); await refresh(); }
  catch (e) { toast("切换失败：" + e.message); }
}
async function logout(p) {
  if (!confirm("确定退出 " + p + " 的登录？下次需要重新扫码。")) return;
  try { await api("/api/account/logout", {method: "POST", body: {provider: p}}); toast("已退出登录"); await refresh(); }
  catch (e) { toast("失败：" + e.message); }
}

/* ---- 扫码登录 ---- */
async function startLogin(p) {
  try { await api("/api/login/start", {method: "POST", body: {provider: p}}); }
  catch (e) { toast(e.message); return; }
  $("#qr-modal").classList.add("on");
  $("#qr-title").textContent = "扫码登录 · " + (ST.providers.find(x => x.id === p) || {}).name;
  $("#qr-img").style.display = "none"; $("#qr-noimg").classList.add("hide");
  $("#qr-url").textContent = ""; $("#qr-status").textContent = "正在获取二维码…";
  clearInterval(LOGIN_POLL);
  LOGIN_POLL = setInterval(pollLogin, 1200);
  pollLogin();
}
async function pollLogin() {
  let st;
  try { st = await api("/api/login/state"); } catch (e) { return; }
  LOGIN = st;
  $("#qr-status").textContent = st.message || st.status || "";
  if (st.qr) {
    if (st.qr.image) { $("#qr-img").src = st.qr.image; $("#qr-img").style.display = "block"; }
    else { $("#qr-noimg").classList.remove("hide"); }
    $("#qr-url").textContent = st.qr.url || "";
  }
  if (st.done) {
    clearInterval(LOGIN_POLL); LOGIN_POLL = null;
    if (st.status === "success") {
      toast("登录成功：" + ((st.account || {}).nickname || ""));
      closeQr(); await refresh();
      if (TAB === "playlists") loadPlaylists();
    } else if (st.status !== "stopped") {
      $("#qr-status").textContent = "登录未完成：" + (st.message || st.status);
    } else {
      closeQr();
    }
  }
}
async function cancelLogin() {
  try { await api("/api/login/cancel", {method: "POST", body: {}}); } catch (e) {}
  clearInterval(LOGIN_POLL); LOGIN_POLL = null; closeQr();
}
function closeQr() { $("#qr-modal").classList.remove("on"); clearInterval(LOGIN_POLL); LOGIN_POLL = null; }

/* ---- 歌单来源 ---- */
async function loadPlaylists() {
  const box = $("#pl-list"); box.innerHTML = '<div class="muted small" style="padding:10px">正在读取歌单…</div>';
  $("#pl-status").textContent = "";
  try { PL = await api("/api/playlists"); } catch (e) { box.innerHTML = ""; $("#pl-status").textContent = e.message; return; }
  if (PL.error) {
    box.innerHTML = '<div class="muted small" style="padding:10px">' + esc(PL.error) + '</div>';
    renderManualOnly(); return;
  }
  const sel = new Set(PL.selected || []);
  const rows = [];
  rows.push({v: "fav", n: "我喜欢的音乐", c: "", k: "收藏"});
  if (PL.daily) rows.push({v: "daily", n: "每日推荐", c: "", k: "推荐"});
  const kindName = {fav: "喜欢", created: "我创建", collected: "收藏"};
  for (const p of PL.playlists) rows.push({v: p.id, n: p.name, c: p.count, k: kindName[p.kind] || p.kind});
  const known = new Set(rows.map(r => r.v));
  for (const t of (PL.selected || [])) if (!known.has(t)) rows.push({v: t, n: t, c: "", k: "手动"});
  let h = "";
  for (const r of rows) {
    h += '<label><input type="checkbox" class="pl-cb" value="' + esc(r.v) + '"' + (sel.has(r.v) ? " checked" : "") + '>' +
         '<span>' + esc(r.n) + '</span><span class="kind">' + esc(r.k) + '</span>' +
         (r.c !== "" ? '<span class="cnt">' + esc(r.c) + ' 首</span>' : '<span class="cnt"></span>') + '</label>';
  }
  box.innerHTML = h;
  $("#pl-manual").value = "";
  $("#pl-status").textContent = "当前音源：" + PL.provider_name + "；共 " + (PL.playlists || []).length + " 个歌单";
}
function renderManualOnly() {
  const sel = PL ? (PL.selected || []) : [];
  $("#pl-list").innerHTML = sel.map(t => '<label><input type="checkbox" class="pl-cb" value="' + esc(t) + '" checked><span>' + esc(t) + '</span></label>').join("");
}
function addManual() {
  const raw = $("#pl-manual").value.trim(); if (!raw) return;
  const parts = raw.split(/[,，\s]+/).map(s => s.trim()).filter(Boolean);
  const box = $("#pl-list");
  for (const t of parts) {
    if ([...box.querySelectorAll(".pl-cb")].some(c => c.value === t)) continue;
    const l = document.createElement("label");
    l.innerHTML = '<input type="checkbox" class="pl-cb" value="' + esc(t) + '" checked><span>' + esc(t) + '</span><span class="kind">手动</span><span class="cnt"></span>';
    box.appendChild(l);
  }
  $("#pl-manual").value = "";
}
async function savePlaylists() {
  const vals = [...document.querySelectorAll(".pl-cb:checked")].map(c => c.value);
  if (!vals.length) { toast("至少选一个歌单来源"); return; }
  try { const r = await api("/api/playlists", {method: "POST", body: {playlists: vals}}); toast("已保存：" + r.changed.join("，")); await refresh(); }
  catch (e) { toast("保存失败：" + e.message); }
}

/* ---- 歌曲池 ---- */
function renderPool() {
  const p = ST.pool;
  if (!p) { $("#pool-stats").innerHTML = '<div class="muted small">还没找到 music 目录</div>'; return; }
  $("#pool-path").textContent = ST.music_dir || "";
  const items = [
    ["歌曲数量", p.count + ' <small>/ ' + p.cap + ' 首</small>'],
    ["磁盘音频", p.disk + ' <small>首</small>'],
    ["占用空间", p.mb + ' <small>MB</small>'],
    ["自己加的", p.mine + ' <small>首（不参与换血）</small>'],
    ["可找回", p.removed_count + ' <small>首 / ' + p.removed_trays + ' 批</small>'],
    ["removed-music", p.removed_mb + ' <small>MB</small>'],
  ];
  $("#pool-stats").innerHTML = items.map(x => '<div class="stat"><div class="k">' + x[0] + '</div><div class="v">' + x[1] + '</div></div>').join("");
  const sel = $("#quality");
  if (!sel.options.length) {
    sel.innerHTML = (ST.qualities || []).map(q => '<option value="' + q[0] + '">' + q[1] + '</option>').join("");
  }
  sel.value = (ST.prefs && ST.prefs.quality) || "exhigh";
  const pn = $("#pool-n");
  if (document.activeElement !== pn) pn.value = p.cap;
  $("#job-name").textContent = ST.job && ST.job.running ? ("运行中：" + ST.job.name) : "";
}
async function setQuality(q) {
  try { await api("/api/settings", {method: "POST", body: {quality: q}}); toast("音质已设为 " + q); await refresh(); }
  catch (e) { toast("设置失败：" + e.message); }
}
function resizePool() {
  const n = parseInt($("#pool-n").value, 10);
  if (!(n >= 1 && n <= 5000)) { toast("数量必须在 1~5000 之间"); return; }
  const cur = ST.pool ? ST.pool.count : 0;
  if (n < cur && !confirm("新上限 " + n + " 小于当前 " + cur + " 首，会把最旧的 " + (cur - n) + " 首移到 removed-music（可找回）。继续？")) return;
  job("resize", {pool: n});
}
function wipePool() {
  if (!confirm("确定清空歌曲池？\n\nmusic 里的音频会移到 removed-music（不硬删，可用「找回最近一批」找回），同时清空已播放记录。")) return;
  job("wipe");
}

/* ---- 歌词 ---- */
async function loadLyricsInfo() {
  let li;
  try { li = await api("/api/lyrics-info"); } catch (e) { return; }
  let h = '<div class="stat"><div class="k">歌词缓存</div><div class="v">' + li.cache + ' <small>首</small></div></div>';
  for (const r of (li.libs || [])) {
    h += '<div class="stat"><div class="k">' + esc(r.root) + '</div><div class="v">' + (r.lib_bytes ? (r.lib_bytes / 1024).toFixed(0) + ' <small>KB 库</small>' : '<small>未生成</small>') +
         ' · ' + r.png + ' <small>张图</small></div></div>';
  }
  $("#lyr-stats").innerHTML = h;
}
function refetchLyrics() {
  const kw = $("#lyr-kw").value.trim();
  if (!kw) { toast("请输入歌名或歌手关键词"); return; }
  job("lyrics-refetch", {keyword: kw});
}

/* ---- 工具 ---- */
function renderEnv() {
  const el = $("#env-info");
  const lines = [];
  lines.push("版本：v" + ST.version);
  lines.push("VODKA runner：" + ((ST.runners || []).join("；") || "（未找到）"));
  lines.push("music 目录：" + (ST.music_dir || "（未找到）"));
  lines.push("Python：" + "（面板进程）");
  el.innerHTML = lines.map(esc).join("<br>");
}
async function openDir(which) {
  try { await api("/api/open", {method: "POST", body: {which}}); }
  catch (e) { toast(e.message); }
}
async function loadLog() {
  const name = $("#log-sel").value;
  try {
    const r = await api("/api/log?name=" + encodeURIComponent(name));
    $("#logview").textContent = r.text || "（空）";
    $("#logview").scrollTop = $("#logview").scrollHeight;
  } catch (e) { toast(e.message); }
}

/* ---- 任务 ---- */
async function job(action, params) {
  if (action === "sync" && ST && ST.pool && ST.pool.count > ST.pool.cap) {
    if (!confirm("当前 " + ST.pool.count + " 首超过上限 " + ST.pool.cap + " 首，同步会先把最旧的 " + (ST.pool.count - ST.pool.cap) + " 首移到 removed-music（可找回）。继续？")) return;
  }
  if (action === "rotate") {
    if (!confirm("换一批：把最旧的若干首移到 removed-music，再从歌单补同样多的新歌（可找回）。继续？")) return;
  }
  if (action === "restore-all") {
    if (!confirm("把 removed-music 里的歌全部搬回 music（可能让池子超过上限）。继续？")) return;
  }
  try {
    const r = await api("/api/job/start", {method: "POST", body: {action, params: params || {}}});
    JOB_ID = r.id; JOB_OFFSET = 0;
    setJobLogs("（" + r.name + " 启动中…）\n");
    clearInterval(JOB_POLL); JOB_POLL = setInterval(pollJob, 600); pollJob();
  } catch (e) { toast(e.message, 3500); }
}
function setJobLogs(text) {
  for (const id of ["#joblog", "#joblog-2", "#joblog-3"]) {
    const el = document.querySelector(id); if (el) { el.textContent = text; el.scrollTop = el.scrollHeight; }
  }
  const nm = "运行中";
  for (const id of ["#job-name", "#job-name-2", "#job-name-3"]) { const el = document.querySelector(id); if (el) el.textContent = nm; }
}
async function pollJob() {
  let j;
  try { j = await api("/api/job?since=" + JOB_OFFSET); } catch (e) { return; }
  if (j.id !== JOB_ID) { clearInterval(JOB_POLL); JOB_POLL = null; return; }
  if (j.lines && j.lines.length) {
    JOB_OFFSET = j.total;
    for (const id of ["#joblog", "#joblog-2", "#joblog-3"]) {
      const el = document.querySelector(id); if (!el) continue;
      if (el.textContent.indexOf("启动中…") >= 0 || el.textContent.indexOf("还没有运行任务") >= 0) el.textContent = "";
      el.textContent += j.lines.join("\n") + "\n";
      el.scrollTop = el.scrollHeight;
    }
  }
  for (const id of ["#job-name", "#job-name-2", "#job-name-3"]) {
    const el = document.querySelector(id);
    if (el) el.textContent = (j.running ? "运行中：" : "最近：") + j.name + (j.running ? "" : (j.code === 0 ? "（成功）" : "（失败，退出码 " + j.code + "）"));
  }
  if (j.done) {
    clearInterval(JOB_POLL); JOB_POLL = null;
    toast(j.code === 0 ? ("完成：" + j.name) : ("没成功：" + j.name + "（退出码 " + j.code + "）"), 4000);
    await refresh();
    if (TAB === "lyrics") loadLyricsInfo();
    if (TAB === "playlists") loadPlaylists();
  }
}

/* ---- 页签 ---- */
function go(tab) {
  TAB = tab;
  for (const b of document.querySelectorAll("nav button")) b.classList.toggle("on", b.dataset.tab === tab);
  for (const s of document.querySelectorAll("section")) s.classList.toggle("hide", s.id !== "tab-" + tab);
  if (tab === "playlists") loadPlaylists();
  if (tab === "lyrics") loadLyricsInfo();
  if (tab === "tools") renderEnv();
  if (tab === "pool") { const j = document.querySelector("#joblog"); if (j) j.scrollTop = j.scrollHeight; }
}
document.querySelectorAll(".modal").forEach(m => m.addEventListener("click", e => { if (e.target === m) closeQr(); }));
document.addEventListener("keydown", e => { if (e.key === "Escape") closeQr(); });
refresh();
setInterval(() => { if (!JOB_POLL && document.visibilityState === "visible") refresh(); }, 6000);
</script>
</body>
</html>
"""


# ---------------------------------------------------------------------- 入口
def _existing_panel():
    """上次启动的 panel 还在吗？返回 URL 或 ""。"""
    p = os.path.join(os.environ.get("TEMP") or os.environ.get("TMP") or ".",
                     "nr_panel_url.txt")
    if not os.path.isfile(p):
        return ""
    try:
        with open(p, "r", encoding="utf-8") as f:
            url = f.read().strip()
        if not url:
            return ""
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with op.open(url.rstrip("/") + "/api/ping", timeout=0.8) as r:
            d = json.loads(r.read().decode("utf-8"))
        if d.get("app") == "nr-panel":
            return url
    except Exception:
        pass
    return ""


def _write_url_file(url):
    try:
        p = os.path.join(os.environ.get("TEMP") or os.environ.get("TMP") or ".", "nr_panel_url.txt")
        with open(p, "w", encoding="utf-8") as f:
            f.write(url)
    except Exception:
        pass


def _port_free(port):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", port))
        return True
    except Exception:
        return False
    finally:
        try:
            s.close()
        except Exception:
            pass


def main():
    ap = argparse.ArgumentParser(description="网易云电台 Mod 本地面板")
    ap.add_argument("--port", type=int, default=0, help="监听端口（默认随机；固定端口被占用会退回随机）")
    ap.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    args = ap.parse_args()

    # 已经开着一个面板 → 直接打开那个地址（双击 bat 两次不会开出两个）
    old = _existing_panel()
    if old:
        print("面板已在运行：" + old)
        if not args.no_browser:
            try:
                webbrowser.open(old)
            except Exception:
                pass
        return 0

    port = args.port if (args.port and _port_free(args.port)) else 0
    try:
        httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except Exception as e:
        print("[错误] 启动面板失败：%r" % (e,))
        return 1
    httpd.daemon_threads = True
    url = "http://127.0.0.1:%d/" % httpd.server_address[1]
    _write_url_file(url)
    print("=" * 60)
    print(" 网易云电台 Mod v%s - 本地面板" % VERSION)
    print(" 地址：" + url)
    print(" 关闭这个窗口（或按 Ctrl+C）即可退出面板")
    print("=" * 60)
    if not args.no_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        try:
            httpd.server_close()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)

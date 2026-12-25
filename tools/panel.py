# -*- coding: utf-8 -*-
"""GTA6云电台 Mod 本地面板（v2.0）：所有操作收进一个独立桌面窗口（+ 托盘），根目录只留 1 个总入口 bat。

为什么做成桌面面板（2026-12-18 用户决定，参考 Foundation Sunshine 的布局）：
  · 以前根目录 11 个 bat（01~10 + 一键安装），玩家要记住「哪个是干嘛的」，还要在 cmd 里
    敲数字选菜单；歌词/歌单/找回/扩容各自一个窗口，互相看不到状态。
  · 现在只留 `网易云电台.bat` → 启动本文件 → 弹出独立窗口（pywebview / 系统自带 WebView2，
    无边框 + 自绘顶栏），右下角托盘图标（关窗收进托盘，双击 bat 再唤起）；界面是 Apple 浅色风：
    左侧栏 + 顶栏搜索 + 卡片式设置行，5 个页签：账号与音源 / 歌单来源 / 歌曲池 / 歌词 / 工具。
  · 页面逻辑仍是内联 HTML/CSS/JS（不引 CDN、离线可用），由本地 http.server（只绑 127.0.0.1）提供；
    WebView2 / pywebview 不可用时自动回退浏览器打开（`--browser` 强制浏览器，`--no-browser` 只起服务）。
  · 依赖：标准库 + pywebview / pystray（首次启动自动 pip 安装，腾讯云 → 清华源；约几 MB）。

安全：
  · 只监听 127.0.0.1（外网访问不到）；
  · 所有写操作（POST）要带 X-NR-Token 头（页面内嵌的随机 token），防别的网页 CSRF 打本地端口；
  · 真正的动作都是白名单（JOB_ACTIONS），参数做类型/范围校验，不拼接 shell 命令（subprocess 传 argv 列表）。

用法：
    python tools\\panel.py                 # 启动独立窗口 + 托盘（缺 pywebview 自动装，失败回退浏览器）
    python tools\\panel.py --browser       # 强制用浏览器打开
    python tools\\panel.py --no-browser    # 只起本地服务（不打开窗口 / 浏览器）
    python tools\\panel.py --port 8790     # 固定端口
"""
import argparse
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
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
from nr import humanerr as HE  # noqa: E402
from nr.sources import (  # noqa: E402
    PROVIDER_META, PROVIDERS, SourceError, get_source, is_valid_provider,
    normalize_provider, provider_name,
)

import sync_radio as S  # noqa: E402
from nr import updater as U  # noqa: E402
from nr import upgrade as UP  # noqa: E402

VERSION = "2.5.4"
TOKEN = secrets.token_urlsafe(18)
ROOT = os.path.dirname(HERE)   # 面板安装目录根（tools 的上一级）：自动更新覆盖的就是这里
# 面板里允许打开的外链（固定常量，前端只能传 key，不能传任意 URL）
EXT_URLS = {
    "github": "https://github.com/yixiaowang-laobo/netease-radio-mod",
    "releases": "https://github.com/yixiaowang-laobo/netease-radio-mod/releases/latest",
    "support": "https://afdian.com/a/yixiaowang196",   # 支持作者（爱发电）
}
UPDATE_LOCK = threading.Lock()
JOB_LOCK = threading.Lock()
JOB = {"id": 0, "name": "", "lines": [], "running": False, "done": True, "code": None}
# 面板直接操作记录（不走后台任务的：删歌 / 改音质 / 保存歌单来源 / 切换音源 / 登录 / 退出登录…），
# 任务输出页会把它们接在最近一次任务输出后面显示（带时间戳的 [操作] 行）。
OPLOG_LOCK = threading.Lock()
OPLOG = []
_PANEL_LOG_LOCK = threading.Lock()


def _panel_log_path():
    """面板运行日志：%APPDATA%\\NetEaseRadio\\panel.log（隐私文件，不入库、不随包分发）。

    为什么另外落盘：任务输出页的 OPLOG / 前端异常都只在内存里，面板一关就没了（报告里
    「23:24 原始导入的逐条日志被 23:34 的歌词重抓任务覆盖、且面板不写磁盘」就是这么丢的）。
    这里把操作记录 / 接口异常 / 任务起止 / 游戏日志 / 前端脚本异常统一追加到 panel.log，
    重启后仍能复查；任务输出页「导出日志」会把它一起打包。
    """
    try:
        base = os.path.dirname(A.accounts_path())
    except Exception:
        base = os.path.join(os.path.expanduser("~"), ".netease_radio")
    return os.path.join(base, "panel.log")


def _plog_write(kind, msg):
    """往 panel.log 追加一行：`YYYY-MM-DD HH:MM:SS [类别] 内容`。永不抛异常。"""
    try:
        line = "%s [%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), kind, str(msg).replace("\r\n", "\n").replace("\r", "\n"))
        with _PANEL_LOG_LOCK:
            p = _panel_log_path()
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "a", encoding="utf-8") as f:
                f.write(line)
    except Exception:
        pass


def oplog(msg):
    text = str(msg)
    line = time.strftime("%H:%M:%S ") + "[操作] " + text
    with OPLOG_LOCK:
        OPLOG.append(line)
        if len(OPLOG) > 300:
            del OPLOG[:100]
    _plog_write("操作", text)
    return line


def oplog_snapshot():
    with OPLOG_LOCK:
        return list(OPLOG)


# ---------------------------------------------------------------------- 面板 UI 偏好（跨端口 / 重启记住）
# 为什么不能只靠浏览器 localStorage：面板每次启动绑随机端口，origin（含端口）变了 localStorage 就空了 ——
# 快捷操作 / 主题 / 列表排版 / 「下次不再提示」每次重开都会被重置。
# 改存到和 accounts.json 同目录的 panel_ui.json（%APPDATA%\NetEaseRadio），换包 / 重装 / 换端口都不丢。
UI_LOCK = threading.Lock()
UI_NAME = "panel_ui.json"
UI_SCHEMA = "nr.panel_ui.v1"
UI_DEFAULT = {"quickActions": ["playlists", "launch", "music"], "customApps": [], "theme": "", "poolView": "grid", "noask": {}}
CUSTOM_APP_MAX = 12
APP_ID_RE = re.compile(r"^app[0-9a-f]{4,12}$")
APP_EXTS = (".exe", ".lnk", ".bat", ".cmd", ".com")


def _ui_path():
    try:
        return os.path.join(os.path.dirname(A.accounts_path()), UI_NAME)
    except Exception:
        return os.path.join(os.path.expanduser("~"), ".netease_radio", UI_NAME)


def _clean_custom_apps(v):
    """自定义启动软件（存 panel_ui.json 的 customApps）：[{"id","name","path"}]。"""
    if not isinstance(v, list):
        raise ValueError("customApps 必须是列表")
    out, seen = [], set()
    for x in v:
        if not isinstance(x, dict):
            continue
        aid = str(x.get("id") or "").strip()
        name = str(x.get("name") or "").strip()[:40]
        path = str(x.get("path") or "").strip()[:1000]
        if not aid or not APP_ID_RE.match(aid) or aid in seen:
            continue
        if not name or not path:
            continue
        seen.add(aid)
        out.append({"id": aid, "name": name, "path": path})
        if len(out) >= CUSTOM_APP_MAX:
            break
    return out


def _clean_quick_actions(v):
    """校验快捷操作列表（最多 6 个，去重）。

    「一键安装 / 更新」是首启引导 / 设置里的动作，不再作为快捷操作选项
    （2026-12-22 用户要求从快捷方式列表去掉）；旧 panel_ui.json 里残留的也直接丢掉。
    """
    if not isinstance(v, list):
        raise ValueError("quickActions 必须是列表")
    out = []
    for x in v:
        x = str(x).strip()
        if x == "install":
            continue
        if not x or len(x) > 32:
            continue
        if x not in out:
            out.append(x)
    if len(out) > 6:
        raise ValueError("快捷操作最多 6 个")
    return out


def load_ui():
    d = {"schema": UI_SCHEMA, "updated": ""}
    for k, v in UI_DEFAULT.items():
        d[k] = v.copy() if isinstance(v, (list, dict)) else v
    try:
        with open(_ui_path(), "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            if isinstance(raw.get("quickActions"), list):
                d["quickActions"] = _clean_quick_actions(raw["quickActions"])
            if isinstance(raw.get("customApps"), list):
                try:
                    d["customApps"] = _clean_custom_apps(raw["customApps"])
                except Exception:
                    pass
            if raw.get("theme") in ("dark", "light"):
                d["theme"] = raw["theme"]
            if raw.get("poolView") in ("grid", "list"):
                d["poolView"] = raw["poolView"]
            if isinstance(raw.get("noask"), dict):
                na = {}
                for k, v in raw["noask"].items():
                    k = str(k)[:80]
                    if k and v and len(na) < 50:
                        na[k] = 1
                d["noask"] = na
    except Exception:
        pass
    # 引用了已被删除的自定义软件的快捷操作直接丢掉（否则快捷栏会空出一格）
    ids = {a["id"] for a in d.get("customApps") or []}
    d["quickActions"] = [x for x in d["quickActions"] if (not x.startswith("app:")) or x[4:] in ids]
    return d


def _persist_ui(cur):
    """把内存里的 UI 偏好原子写回 panel_ui.json（调用方需已持有 UI_LOCK 或单线程）。"""
    cur["schema"] = UI_SCHEMA
    cur["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
    path = _ui_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cur, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except Exception as e:
        raise ValueError("保存界面设置失败：%s" % HE.human_err(e))
    return cur


def save_ui(patch):
    patch = patch if isinstance(patch, dict) else {}
    with UI_LOCK:
        cur = load_ui()
        if "customApps" in patch:
            cur["customApps"] = _clean_custom_apps(patch["customApps"])
        if "quickActions" in patch:
            q = _clean_quick_actions(patch["quickActions"])
            ids = {a["id"] for a in cur.get("customApps") or []}
            cur["quickActions"] = [x for x in q if (not x.startswith("app:")) or x[4:] in ids]
        if "theme" in patch:
            th = str(patch.get("theme") or "")
            if th not in ("dark", "light", ""):
                raise ValueError("theme 只能是 dark / light")
            cur["theme"] = th
        if "poolView" in patch:
            pv = str(patch.get("poolView") or "")
            if pv not in ("grid", "list"):
                raise ValueError("poolView 只能是 grid / list")
            cur["poolView"] = pv
        if "noask" in patch:
            raw = patch.get("noask")
            if not isinstance(raw, dict):
                raise ValueError("noask 必须是对象")
            na = {}
            for k, v in raw.items():
                k = str(k)[:80]
                if k and v and len(na) < 50:
                    na[k] = 1
            cur["noask"] = na
        return _persist_ui(cur)


# ---------------------------------------------------------------------- 自定义启动本地软件
def _normalize_app_path(raw):
    """校验并规范化用户选的软件路径（只支持本地程序 / 快捷方式，且文件必须存在）。"""
    p = str(raw or "").strip().strip('"').strip("'")
    if not p:
        raise ValueError("请填写软件路径（可以从桌面列表选，或粘贴完整路径）")
    p = os.path.expandvars(os.path.expanduser(p))
    if not os.path.isabs(p):
        raise ValueError("请填写完整路径（例如 C:\\Users\\你\\Desktop\\软件.exe / .lnk）")
    p = os.path.abspath(p)
    if os.path.splitext(p)[1].lower() not in APP_EXTS:
        raise ValueError("只支持本地程序或快捷方式（.exe / .lnk / .bat / .cmd / .com）")
    if not os.path.isfile(p):
        raise ValueError("找不到这个文件，请检查路径是否正确")
    return p


def _desktop_dirs():
    """桌面目录（当前用户桌面 + 公共桌面）；优先 Windows Known Folder，兼容重定向 / OneDrive 桌面。"""
    dirs = []
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(260)
        for csidl in (0x10, 0x19):   # CSIDL_DESKTOPDIRECTORY / CSIDL_COMMON_DESKTOPDIRECTORY
            if ctypes.windll.shell32.SHGetFolderPathW(None, csidl, None, 0, buf) == 0 and buf.value:
                dirs.append(buf.value)
    except Exception:
        pass
    home = os.path.expanduser("~")
    if home:
        dirs.append(os.path.join(home, "Desktop"))
    pub = os.environ.get("PUBLIC") or ""
    if pub:
        dirs.append(os.path.join(pub, "Desktop"))
    out, seen = [], set()
    for d in dirs:
        try:
            k = os.path.normcase(os.path.abspath(d))
        except Exception:
            continue
        if k and k not in seen and os.path.isdir(d):
            seen.add(k)
            out.append(d)
    return out


def _desktop_apps():
    """扫描桌面上的程序 / 快捷方式（.exe/.lnk/.bat/.cmd/.com），给「添加自定义软件」直接选。"""
    out, seen = [], set()
    for d in _desktop_dirs():
        try:
            with os.scandir(d) as it:
                for e in it:
                    try:
                        if not e.is_file():
                            continue
                    except OSError:
                        continue
                    ext = os.path.splitext(e.name)[1].lower()
                    if ext not in APP_EXTS:
                        continue
                    p = os.path.abspath(e.path)
                    key = os.path.normcase(p)
                    if key in seen:
                        continue
                    seen.add(key)
                    nm = os.path.splitext(e.name)[0].strip() or e.name
                    out.append({"name": nm, "path": p})
                    if len(out) >= 80:
                        break
        except OSError:
            continue
    out.sort(key=lambda x: x["name"].lower())
    return out


def api_apps_list():
    ui = load_ui()
    return {"apps": ui.get("customApps") or [], "desktop": _desktop_apps()}


def api_app_save(body):
    """新增 / 修改自定义软件（id 为空新增）；返回 {ok, app, apps}。"""
    body = body if isinstance(body, dict) else {}
    aid = str(body.get("id") or "").strip()
    path = _normalize_app_path(body.get("path"))
    name = str(body.get("name") or "").strip()[:40] or os.path.splitext(os.path.basename(path))[0][:40]
    if not name:
        raise ValueError("请填写软件名称")
    with UI_LOCK:
        cur = load_ui()
        apps = [dict(a) for a in (cur.get("customApps") or [])]
        if aid:
            target = next((a for a in apps if a["id"] == aid), None)
            if target is None:
                raise ValueError("这个自定义软件已不存在，请刷新后重试")
            target["name"] = name
            target["path"] = path
            app = target
            oplog("已修改自定义软件：%s" % name)
        else:
            if len(apps) >= CUSTOM_APP_MAX:
                raise ValueError("自定义软件最多 %d 个，先删掉不用的再添加" % CUSTOM_APP_MAX)
            aid = "app" + secrets.token_hex(3)
            while any(a["id"] == aid for a in apps):
                aid = "app" + secrets.token_hex(3)
            app = {"id": aid, "name": name, "path": path}
            apps.append(app)
            oplog("已添加自定义软件：%s" % name)
        cur["customApps"] = apps
        _persist_ui(cur)
        return {"ok": True, "app": app, "apps": apps}


def api_app_delete(body):
    """删除一个自定义软件（只删快捷方式配置，不动软件本身），并清掉快捷栏里对它的引用。"""
    aid = str((body or {}).get("id") or "").strip()
    if not aid:
        raise ValueError("缺少软件标识")
    with UI_LOCK:
        cur = load_ui()
        apps = cur.get("customApps") or []
        left = [a for a in apps if a["id"] != aid]
        if len(left) == len(apps):
            raise ValueError("这个自定义软件已不存在，请刷新后重试")
        cur["customApps"] = left
        cur["quickActions"] = [x for x in cur.get("quickActions", []) if x != "app:" + aid]
        _persist_ui(cur)
        oplog("已删除自定义软件（快捷方式）：%s" % next((a.get("name") for a in apps if a["id"] == aid), aid))
        return {"ok": True, "apps": left, "quickActions": cur["quickActions"]}


def api_app_launch(body):
    """启动一个已保存在 panel_ui.json 里的自定义软件（只认 id，不接受请求里临时传路径）。"""
    aid = str((body or {}).get("id") or "").strip()
    app = next((a for a in (load_ui().get("customApps") or []) if a["id"] == aid), None)
    if app is None:
        return {"ok": False, "error": "没找到这个自定义软件，可能已被删除"}
    name, path = app.get("name") or "", app.get("path") or ""
    if os.path.splitext(path)[1].lower() not in APP_EXTS:
        return {"ok": False, "error": "「%s」的路径不是可启动的程序或快捷方式，请重新编辑" % name}
    if not os.path.isfile(path):
        _plog_write("操作", "启动自定义软件失败（文件不存在）：%s" % name)
        return {"ok": False, "error": "找不到「%s」的文件，可能被移动或删除了：请在「自定义」里重新选路径" % name}
    starter = getattr(os, "startfile", None)
    if starter is None:
        return {"ok": False, "error": "当前系统不支持直接启动本地程序"}
    try:
        try:
            starter(path, "open", "", os.path.dirname(path))
        except TypeError:
            starter(path, "open")
        oplog("已启动自定义软件：%s" % name)
        return {"ok": True, "name": name}
    except Exception as e:
        _plog_write("操作", "启动自定义软件失败：%s（%s）" % (name, HE.human_err(e)))
        return {"ok": False, "error": "启动「%s」失败：%s" % (name, HE.human_err(e))}


def ui_json_for_html():
    try:
        return json.dumps(load_ui(), ensure_ascii=False).replace("</", "<\\/")
    except Exception:
        return "{}"


LOGIN_LOCK = threading.Lock()
LOGIN = {"seq": 0, "provider": None, "mode": "", "status": "idle", "message": "", "qr": None,
         "running": False, "done": True, "account": None, "result": None, "stop": False}
LOGIN_THREAD = None

# 质量选项（展示名 -> prefs.quality 的值）
QUALITIES = [("standard", "标准 128k"), ("higher", "较高 192k"), ("exhigh", "极高 320k"),
             ("lossless", "无损 FLAC")]

# pip 依赖：4 个必需的 + qrcode（二维码图片，可选）
PIP_PKGS = ["requests", "mutagen", "cryptography", "pillow", "qrcode", "pywebview", "pystray", "pypinyin"]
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
    # 状态与磁盘对账（只在内存里，不写盘）：文件已不在的幽灵记录清掉、磁盘上多出来的补登记。
    # 不这样做的话：state 里的旧记录让「歌曲数量」虚高（实测 100 首而磁盘只有 30 首），
    # 而「占用空间」只累加 state 里还在盘上的那 1 首（11.3MB）—— 三个数互相打架。
    S.prune_missing_tracks(st, primary)
    S.adopt_existing_files(st, primary)
    tracks = st.get("tracks") or {}
    cap = S.resolve_pool(None, prefs, gr, 30)
    try:
        disk_files = [f for f in os.listdir(primary) if f.lower().endswith(S.AUDIO_EXTS)]
    except Exception:
        disk_files = []
    total_mb = 0.0
    for fn in disk_files:
        try:
            total_mb += os.path.getsize(os.path.join(primary, fn)) / 1048576.0
        except Exception:
            pass
    disk = len(disk_files)
    items = sorted(tracks.items(), key=lambda kv: kv[1].get("ts", 0))
    src_counts = {"netease": 0, "qq": 0, "kugou": 0, "local": 0}
    for sid in tracks:
        sc = _song_source(sid)
        if sc in src_counts:
            src_counts[sc] += 1
    return {
        "sources": src_counts,
        "count": len(tracks),
        "disk": disk,
        "cap": cap,
        "mine": sum(1 for it in tracks.values() if it.get("adopted")),
        "mb": round(total_mb, 1),
        "oldest": items[0][1].get("file", "") if items else "",
        "newest": items[-1][1].get("file", "") if items else "",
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
    pool = with_lyrics = 0
    legacy_layout = False
    for rd in _runners():
        lib_dir = os.path.join(rd, "scripts", "lib")
        idx_lib = os.path.join(lib_dir, "netease_lyrics_index.luau")
        old_lib = os.path.join(lib_dir, "netease_lyrics_library.luau")
        lib = idx_lib if os.path.isfile(idx_lib) else old_lib
        lyr = os.path.join(rd, "scripts", "lyrics")
        size = 0
        if os.path.isfile(idx_lib):
            size = os.path.getsize(idx_lib)
            try:
                for fn in os.listdir(lib_dir):
                    if fn.startswith("netease_lyrics_s") and fn.endswith(".luau"):
                        size += os.path.getsize(os.path.join(lib_dir, fn))
            except Exception:
                pass
        elif os.path.isfile(old_lib):
            size = os.path.getsize(old_lib)
        png = 0
        if os.path.isdir(lyr):
            try:
                png = sum(1 for f in os.listdir(lyr) if f.lower().endswith(".png") and not f.startswith("next_"))
            except Exception:
                png = 0
        # 当前歌曲池的真实口径：歌词库头部写着「歌曲 N 首（有歌词 M 首）」；
        # lyrics_cache.json 是历史累计（含已删掉的歌，实测 134 vs 池子 35），不能当「歌词数量」显示
        n_pool = n_lyr = 0
        is_line_strips = False
        if size:
            try:
                with open(lib, "r", encoding="utf-8", errors="replace") as f:
                    head = f.read(600)
                m = re.search(r"歌曲\s*(\d+)\s*首（有歌词\s*(\d+)\s*首）", head)
                if m:
                    n_pool, n_lyr = int(m.group(1)), int(m.group(2))
                is_line_strips = bool(re.search(r"\bline_strips\s*=\s*1\b", head))
            except Exception:
                pass
        # 2026-12-25 显存优化：旧整页大图库（无 line_strips = 1）需要重跑一次预生成切到单行小图；
        # 前端检测到 legacy_layout 会弹一次提示框，点确定直接跳转到「设置 → 歌词」的预生成按钮。
        if os.path.isfile(idx_lib) and not is_line_strips:
            legacy_layout = True
        # 当前歌曲池 = music 目录里的真实音频数（库头部的「歌曲 N 首」只反映上次生成歌词时的池子，
        # 歌单来源加入新歌后它不会自己变 —— 所以分母必须数磁盘，不然概览/歌词页会显示 46 / 46 假象）
        n_disk = 0
        try:
            music_dir = os.path.join(rd, "plugins", "gta6-custom-radio", "music")
            n_disk = sum(1 for f in os.listdir(music_dir) if f.lower().endswith(S.AUDIO_EXTS))
        except Exception:
            n_disk = 0
        pool = max(pool, n_disk or n_pool)
        with_lyrics = max(with_lyrics, n_lyr)
        libs.append({"root": rd, "lib_bytes": size, "png": png, "line_strips": 1 if is_line_strips else 0})
    return {"cache": cache_n, "pool": pool, "with_lyrics": with_lyrics, "libs": libs,
            "legacy_layout": legacy_layout}


# 纯音乐 / 无歌词标题特征：这些歌本身就没有词，不算「缺歌词」
_INHERENT_NOLYRIC_RE = re.compile(
    r"纯音乐|纯音|伴奏|无人声|无歌词|纯配乐|\binstrumental\b|\(inst\.?\)|\binst\.?\b|"
    r"piano\s*solo|钢琴独奏|\bbgm\b|\bkaraoke\b|off\s*vocal",
    re.I,
)


def _is_inherently_nolyric(title, artist):
    """判断一首歌是否「本身就没有歌词」——只看标题 / 歌手特征（纯音乐 / 伴奏 / instrumental…）。

    2026-12-23 修：以前还会把 lyrics_cache.json 里 rows 为空的歌都当成「平台确认无词 → 本身无词」
    而排除，结果「方大同 - 哪怕 [Live 08]」这种平台搜到歌、只是没收录歌词的也一起被排除 →
    歌词页显示 52 / 52 全就绪，日志里却写着「未找到歌词 2 首」。空缓存只能说明「没搜到歌词」，
    不是「这首歌本身没词」；要不要列进缺歌词清单，以标题特征为准，与 lyrics_pregen 的 missing 对齐。
    """
    return bool(_INHERENT_NOLYRIC_RE.search(title or "") or _INHERENT_NOLYRIC_RE.search(artist or ""))


def _lyrics_missing():
    """当前歌曲池里「本该有歌词却没找到」的歌（游戏里显示「暂无歌词」占位，或压根没进歌词库）。

    口径与 lyrics_pregen.py 完全一致：scan_pool 扫 music 目录 → make_keys 生成查表键 →
    歌词库 index 定位分片条目 → 分片 nol 标记判断有/无歌词。
    另外排除「本身无歌词」的纯音乐（只看标题 / 歌手特征，不拿空缓存猜），避免误报。
    返回 {"songs", "count"}。
    """
    out = {"songs": [], "count": 0}
    try:
        import lyrics_pregen as LP
    except Exception:
        return out
    seen = set()
    for rd in _runners():
        lib_dir = os.path.join(rd, "scripts", "lib")
        idx_lib = os.path.join(lib_dir, "netease_lyrics_index.luau")
        if not os.path.isfile(idx_lib):
            continue
        try:
            pool = LP.scan_pool(rd, quiet=True)
            cut = LP.song_max_chars_from_runner(rd)
            idx = {}
            with open(idx_lib, encoding="utf-8", errors="replace") as f:
                for m in re.finditer(r'\["(.+)"\]\s*=\s*(\d+)', f.read()):
                    idx[m.group(1)] = int(m.group(2))
            nol = {}
            for sh in range(64):
                fp = os.path.join(lib_dir, "%s%02d.luau" % (LP.LIB_SHARD_PREFIX, sh))
                if not os.path.isfile(fp):
                    break
                k = 0
                with open(fp, encoding="utf-8", errors="replace") as f:
                    for ln in f:
                        if ln.strip().startswith("{ nol ="):
                            i0 = sh * LP.LIB_SHARD_SIZE + k
                            code = (i0 // LP.LIB_SHARD_SIZE) * 1000 + (i0 % LP.LIB_SHARD_SIZE)
                            nol[code] = "nol = true" in ln
                            k += 1
            for s in pool:
                keys = LP.make_keys(s["tt"], s["ta"], cut) | LP.make_keys(s["ft"], s["fa"], cut)
                codes = {idx[k] for k in keys if k in idx}
                if not codes:
                    why = "未进歌词库"
                elif all(nol.get(c, True) for c in codes):
                    why = "暂无歌词"
                else:
                    continue
                sig = (s["title"], s["artist"])
                if sig in seen:
                    continue
                seen.add(sig)
                if _is_inherently_nolyric(s["title"], s["artist"]):
                    continue
                out["songs"].append({"title": s["title"], "artist": s["artist"], "why": why})
        except Exception:
            continue
    out["count"] = len(out["songs"])
    return out


def _decode_lyric_bytes(data):
    """LRC 文件字节 → 文本：UTF-8（带/不带 BOM）优先，其次 GB18030（Windows 网上下来的老文件常见）。"""
    if not data:
        return ""
    if data.startswith(b"\xff\xfe") or data.startswith(b"\xfe\xff"):
        try:
            return data.decode("utf-16")
        except Exception:
            pass
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return data.decode(enc)
        except Exception:
            continue
    return data.decode("utf-8", errors="replace")


def api_save_manual_lyrics(body):
    """POST /api/lyrics/manual：保存玩家选的 LRC 到 tools/lyrics_manual（手动补歌词）。

    body: {title, artist, filename, data_b64}（文件原始字节 base64，UTF-8 / GBK 都认）或 {text}
    返回 {ok, name, lines, path} 或 {error}。
    """
    body = body or {}
    title = str(body.get("title") or "").strip()
    artist = str(body.get("artist") or "").strip()
    if not title:
        return {"error": "缺少歌名，无法保存"}
    b64 = body.get("data_b64")
    if isinstance(b64, str) and b64.strip():
        try:
            data = base64.b64decode(b64.strip().encode("ascii"), validate=False)
        except Exception:
            return {"error": "歌词文件读取失败（内容不是有效的文件数据）"}
        if len(data) > 512 * 1024:
            return {"error": "歌词文件太大了（超过 512 KB），请确认选的是歌词文件"}
        text = _decode_lyric_bytes(data)
    else:
        text = str(body.get("text") or "")
    if not text.strip():
        return {"error": "歌词文件是空的"}
    try:
        import lyrics_pregen as LP
        r = LP.save_manual_lyrics(title, artist, text)
    except ValueError as e:
        return {"error": str(e)}
    except Exception as e:
        return {"error": "保存手动歌词失败：%s" % HE.human_err(e)}
    oplog("手动补歌词：《%s》%s（%d 行）" % (title, (" - " + artist) if artist else "", r["lines"]))
    return {"ok": True, "name": r["name"], "lines": r["lines"], "path": r["path"]}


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


def _refresh_vip_labels(raw):
    """会员档位快照自动刷新（2026-12-25）。

    面板「账号与音源」显示的是登录时存进 accounts.json 的 vip_label 快照——档位细分
    改版 / 会员升级后快照就过期（本机实测：SVIP 账号一直显示「黑胶VIP」）。
    这里在面板读账号列表时对「已登录」的音源轻量重查一次真实档位（fetch_account
    只调一个轻接口），变了就写回 accounts.json，面板与取流报错文案用的都是新档位。
    节流：每个 provider 至少间隔 10 分钟才真正发请求；失败/未登录静默跳过。
    """
    import time as _t
    now = _t.time()
    for p, acc in list((raw or {}).items()):
        if not acc or not acc.get("cookie"):
            continue
        last = _VIP_REFRESH_AT.get(p) or 0
        if now - last < 600:
            continue
        _VIP_REFRESH_AT[p] = now
        try:
            src = get_source(p, cookie=acc.get("cookie") or "")
            fresh = src.fetch_account()
            if not fresh:
                continue
            old_label = str(acc.get("vip_label") or "")
            new_label = str(fresh.get("vip_label") or "")
            if new_label and new_label != old_label:
                merged = dict(acc)
                merged["vip"] = bool(fresh.get("vip"))
                merged["vip_label"] = new_label
                A.set_account(p, merged, acc.get("cookie") or "")
                raw[p] = merged
                _plog_write("登录", "%s 会员档位刷新：%s → %s"
                            % (provider_name(p), old_label or "（空）", new_label))
        except Exception:
            pass


_VIP_REFRESH_AT = {}   # provider -> 上次实际发请求的 monotonic 时间（节流 10 分钟）


def api_state():
    cfg, gr, dirs, primary, runner, prefs, provider = _ctx()
    accounts = {}
    try:
        raw = A.list_accounts()
    except Exception:
        raw = {}
    _refresh_vip_labels(raw)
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
                  "playlists": _selected_playlists(prefs, gr, cfg, provider),
                  "quality": prefs.get("quality") or gr.get("quality") or cfg.get("quality") or "exhigh"},
        "qualities": QUALITIES,
        "runners": runners,
        "music_dir": primary,
        "python": "%d.%d.%d" % sys.version_info[:3],
        "installed": installed,
        "has_runner": bool(runners),
        "deps_ok": _has_imports(),
        "client_cookie": client_cookie_status(),
        "pool": _pool_info(cfg, gr, dirs, primary, runner, prefs),
        "ui": load_ui(),
        "job": _job_brief(),
        "dev_leftovers": _dev_leftovers(),   # 旧版留下的开发侧目录（面板「一键清理」弹窗用）
        "cleanup": _cleanup_scan(),          # 工具页「一键清理」可清理的残留（只读扫描）
        "notes": _ext_notes_text(VERSION),   # 本版更新说明要点（每版强制引导弹窗用；只读展示）
    }


# ---------------------------------------------------------------------- 旧版开发目录残留（清理）
def _dev_leftovers():
    """所有 runner 里旧版留下的开发侧目录：[{"runner","rel","n"}...]。"""
    out = []
    for d in _runners():
        try:
            for rel, n in UP.find_leftovers(d):
                out.append({"runner": d, "rel": rel, "n": n})
        except Exception:
            continue
    return out


def api_dev_cleanup(body=None):
    """清理旧版留下的开发侧目录（docs / sdk / tools / mods / scripts/examples）。

    只删 nr/layout.py 的 MOD_DEV_DIRS 里那几项；profiles 是 VISE 运行时必需，永远不碰。
    返回 {"ok", "removed": [{"runner","rel","n"}], "failed": [{"runner","rel","error"}], "left": [...]}。
    """
    with JOB_LOCK:
        if JOB.get("running"):
            return {"ok": False, "error": "正在执行「%s」，等它跑完再清理" % (JOB.get("name") or "后台任务")}
    removed, failed = [], []
    for d in _runners():
        try:
            rm, fl = UP.clean_leftovers(d)
        except Exception as e:
            failed.append({"runner": d, "rel": "", "error": HE.human_err(e)})
            continue
        for rel, n in rm:
            removed.append({"runner": d, "rel": rel, "n": n})
        for rel, err in fl:
            failed.append({"runner": d, "rel": rel, "error": err})
    if removed:
        oplog("已清理旧版开发目录：%s（共 %d 个文件）" % ("、".join(x["rel"] for x in removed), sum(x["n"] for x in removed)))
    else:
        _plog_write("操作", "清理旧版开发目录：没有可清理的（失败 %d 项）" % len(failed))
    return {"ok": True, "removed": removed, "failed": failed, "left": _dev_leftovers()}


# ---------------------------------------------------------------------- 工具页「一键清理」
# 2026-12-23 用户要求「工具里加个一键清理吧」：把旧版 / 运行留下的垃圾一次清掉。
# 清理范围：删歌回收站 removed-music、旧配置备份 .mod_backup、更新前旧程序备份 update_backup、
# 旧版开发目录（docs / sdk / tools / mods / scripts/examples）、Python 缓存 __pycache__、
# %TEMP% 里本产品留下的临时文件（nr_update_* / nr_login_*.png / 临时 Cookie 副本）。
# 安全边界：只删 _cleanup_plan() 里明确列出的目标，且每个目标必须落在允许的根目录
# （runner / tools / AppData / %TEMP%）里面，符号链接 / 联接点一律跳过；绝不碰 music 歌曲、
# 歌词库、profiles、账号登录态、设置与日志；后台任务运行中或正在自动更新时拒绝执行。
_CLEANUP_TEMP_NAMES = ("_netease_radio_cookies_tmp.sqlite",)


def _cleanup_is_link(p):
    try:
        isj = getattr(os.path, "isjunction", None)
        return os.path.islink(p) or (isj is not None and bool(isj(p)))
    except Exception:
        return False


def _cleanup_size(path):
    """(文件数, 字节数)：目录递归统计；不跟随符号链接 / 联接点，读不到的跳过。"""
    if not path:
        return 0, 0
    try:
        if _cleanup_is_link(path):
            return 0, 0
        if os.path.isfile(path):
            return 1, os.path.getsize(path)
        if not os.path.isdir(path):
            return 0, 0
        files, total = 0, 0
        for dp, dns, fns in os.walk(path):
            dns[:] = [d for d in dns if not _cleanup_is_link(os.path.join(dp, d))]
            for fn in fns:
                fp = os.path.join(dp, fn)
                try:
                    if _cleanup_is_link(fp):
                        continue
                    total += os.path.getsize(fp)
                    files += 1
                except OSError:
                    continue
        return files, total
    except Exception:
        return 0, 0


def _cleanup_guard(path, root):
    """校验要删的路径在允许的根目录里面（且不是根目录本身 / 不是链接）；不通过抛 ValueError。"""
    ap = os.path.abspath(path)
    ar = os.path.abspath(root)
    if _cleanup_is_link(ap):
        raise ValueError("是符号链接 / 联接点，已跳过")
    try:
        same = os.path.normcase(ap) == os.path.normcase(ar)
        inside = (not same) and (os.path.commonpath([ar, ap]) == ar)
    except ValueError:
        inside = False
    if not inside:
        raise ValueError("路径不在允许清理的目录里，已跳过")
    return ap


def _fmt_bytes(n):
    try:
        n = float(n or 0)
    except Exception:
        n = 0.0
    if n >= 1024 ** 3:
        return ("%.2f" % (n / (1024 ** 3))).rstrip("0").rstrip(".") + " GB"
    if n >= 1024 ** 2:
        return "%.1f MB" % (n / (1024 ** 2))
    if n >= 1024:
        return "%.0f KB" % (n / 1024)
    return "%d B" % int(n)


def _cleanup_plan():
    """扫描当前可清理的残留。每项：{id,name,desc,files,bytes,targets:[(待删路径, 允许根)]}。"""
    items = []
    runners = _runners()

    def _add(pid, name, desc, targets):
        files, size, real = 0, 0, []
        for p, root in targets:
            try:
                if not os.path.exists(p) or _cleanup_is_link(p):
                    continue
            except Exception:
                continue
            n, b = _cleanup_size(p)
            files += n
            size += b
            real.append((p, root))
        if real and (files or size):
            items.append({"id": pid, "name": name, "desc": desc,
                          "files": files, "bytes": size, "targets": real})

    rm_targets, bk_targets, dev_targets = [], [], []
    for rd in runners:
        p_rm = os.path.join(rd, "plugins", "gta6-custom-radio", "removed-music")
        if os.path.exists(p_rm):
            rm_targets.append((p_rm, rd))
        p_bk = os.path.join(rd, ".mod_backup")
        if os.path.exists(p_bk):
            bk_targets.append((p_bk, rd))
        try:
            for rel, _n in UP.find_leftovers(rd):
                if rel == "profiles":
                    continue
                dev_targets.append((os.path.join(rd, rel.replace("/", os.sep)), rd))
        except Exception:
            continue
    _add("removed_music", "删歌回收站（removed-music）",
         "以前删歌留下的音频文件，删除后不可恢复", rm_targets)
    _add("mod_backup", "旧配置备份（.mod_backup）",
         "安装 / 更新前自动备份的旧配置（vise.ini、radio.ini 等），清理不影响当前设置", bk_targets)

    try:
        app_dir = os.path.dirname(A.accounts_path())
    except Exception:
        app_dir = ""
    if app_dir:
        _add("update_backup", "更新前旧程序备份（update_backup）",
             "自动更新前备份的被替换旧程序文件", [(os.path.join(app_dir, "update_backup"), app_dir)])

    _add("dev_leftovers", "旧版开发目录",
         "旧版留在 VODKA 目录里的 docs / sdk / tools / mods / scripts/examples（游戏不会加载它们）",
         dev_targets)

    py_targets = []
    try:
        for dp, dns, _fns in os.walk(HERE):
            if os.path.basename(dp).lower() == "__pycache__":
                py_targets.append((dp, HERE))
                dns[:] = []
    except Exception:
        pass
    _add("pycache", "Python 缓存（__pycache__）",
         "Python 运行时自动生成的编译缓存，删了会自动重建", py_targets)

    tmp_targets = []
    try:
        tdir = tempfile.gettempdir()
        if tdir and os.path.isdir(tdir):
            for nm in os.listdir(tdir):
                low = nm.lower()
                if (low.startswith("nr_update_")
                        or (low.startswith("nr_login_") and low.endswith(".png"))
                        or low in _CLEANUP_TEMP_NAMES):
                    tmp_targets.append((os.path.join(tdir, nm), tdir))
    except Exception:
        pass
    _add("temp", "临时文件（%TEMP%）",
         "更新 / 扫码登录留下的临时文件（nr_update_*、nr_login_*.png、临时 Cookie 副本）", tmp_targets)
    return items


def _cleanup_scan():
    """前端扫描用：不含内部路径 / 清理目标，只返回明细与合计。"""
    items = []
    for it in _cleanup_plan():
        items.append({"id": it["id"], "name": it["name"], "desc": it["desc"],
                      "files": it["files"], "bytes": it["bytes"]})
    return {"items": items,
            "total_files": sum(x["files"] for x in items),
            "total_bytes": sum(x["bytes"] for x in items)}


def api_cleanup(body=None):
    """工具页「一键清理」：删掉 _cleanup_plan() 里的全部残留，返回清理结果与剩余项。"""
    with JOB_LOCK:
        if JOB.get("running"):
            return {"ok": False, "error": "正在执行「%s」，等它跑完再清理" % (JOB.get("name") or "后台任务")}
    with UPDATE_LOCK:
        if UPDATE.get("installing"):
            return {"ok": False, "error": "正在更新，等它更新完再清理"}
    removed, failed = [], []
    for it in _cleanup_plan():
        got_files, got_bytes, errs = 0, 0, []
        for path, root in it.get("targets") or []:
            try:
                if not os.path.exists(path):
                    continue
                ap = _cleanup_guard(path, root)
                n, b = _cleanup_size(ap)
                if os.path.isdir(ap):
                    shutil.rmtree(ap)
                else:
                    os.remove(ap)
                got_files += n
                got_bytes += b
            except Exception as e:
                errs.append(HE.human_err(e))
        if got_files or got_bytes:
            removed.append({"id": it["id"], "name": it["name"],
                            "files": got_files, "bytes": got_bytes})
        if errs:
            failed.append({"id": it["id"], "name": it["name"], "error": errs[0]})
    freed = sum(x["bytes"] for x in removed)
    if removed:
        oplog("一键清理：清理 %d 项（%s），释放 %s" % (
            len(removed), "、".join(x["name"] for x in removed), _fmt_bytes(freed)))
    else:
        _plog_write("操作", "一键清理：没有可清理的（失败 %d 项）" % len(failed))
    return {"ok": True, "removed": removed, "failed": failed,
            "freed_bytes": freed, "left": _cleanup_scan()}


# ---------------------------------------------------------------------- 自动更新 / 外链
# 更新清单和安装包只从 GitHub Releases（HTTPS）取，校验 SHA256 后安全覆盖安装目录（tools 的上一级）。
# 安全细节（域名白名单 / zip slip / 隐私文件不覆盖 / 回滚）都在 nr/updater.py，那里有离线单测。
UPDATE = {"checking": False, "check": None, "installing": False, "install": None}
_NOTES_CACHE = {"key": "", "text": ""}


def _ext_notes_text(version):
    """读安装目录里更新包自带的「更新说明.txt」（只给玩家看，不执行）；版本对不上返回空。

    开发机上没有包根的 更新说明.txt 时，退回读仓库里的 release-notes/更新说明_v<版本>.txt（同样只读展示）。
    """
    try:
        p = os.path.join(ROOT, "更新说明.txt")
        if not os.path.isfile(p):
            p = os.path.join(ROOT, "release-notes", "更新说明_v%s.txt" % version)
        if not os.path.isfile(p):
            return ""
        st = os.stat(p)
        key = "%s|%s|%s" % (p, st.st_mtime_ns, st.st_size)
        if _NOTES_CACHE.get("key") == key:
            return _NOTES_CACHE.get("text") or ""
        if st.st_size > 30000:
            return ""
        with open(p, "r", encoding="utf-8", errors="replace") as f:
            txt = f.read().strip()
        m = re.search(r"(?m)^版本：v([\d.]+)", txt)
        if m and str(m.group(1)) != str(version):
            txt = ""
        txt = txt[:4000]
        _NOTES_CACHE["key"] = key
        _NOTES_CACHE["text"] = txt
        return txt
    except Exception:
        return ""


def _changelog_text():
    """完整更新日志（玩家向）：只读展示，不执行。

    纯净包根目录有「更新日志.txt」；开发仓库里在 release-notes/更新日志.txt。
    找不到返回空串（前端提示去发布页看）。
    """
    try:
        for rel in ("更新日志.txt", os.path.join("release-notes", "更新日志.txt")):
            p = os.path.join(ROOT, rel)
            if not os.path.isfile(p):
                continue
            if os.path.getsize(p) > 120000:
                continue
            with open(p, "r", encoding="utf-8", errors="replace") as f:
                txt = f.read().replace("\r\n", "\n").strip()
            if txt:
                return txt
    except Exception:
        pass
    return ""


def api_update_status():
    """更新小部件轮询用：当前版本 + 最近一次检查结果 + 安装进度（不含任何敏感信息）。

    files（每个文件的 sha256 清单）只留在后端给安装线程用，不回给前端（每 0.5s 轮询一次，没必要传）。
    """
    with UPDATE_LOCK:
        ck = UPDATE["check"]
        if isinstance(ck, dict) and "files" in ck:
            ck = {k: v for k, v in ck.items() if k != "files"}
        return {"current": VERSION, "checking": UPDATE["checking"],
                "check": ck, "installing": UPDATE["installing"],
                "install": UPDATE["install"], "notes": _ext_notes_text(VERSION)}


def update_check_async():
    """后台检查更新（不阻塞页面）：结果写进 UPDATE，前端轮询 /api/update/status 拿。"""
    with UPDATE_LOCK:
        if UPDATE["checking"]:
            return {"ok": True, "busy": True, "check": UPDATE["check"]}
        if UPDATE["installing"]:
            return {"ok": False, "error": "正在更新，等它完成"}
        UPDATE["checking"] = True
        UPDATE["check"] = None

    def _work():
        r = U.check_update(VERSION)
        r["checked_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        if r.get("ok"):
            if r.get("newer"):
                _plog_write("更新", "发现新版本 v%s（当前 v%s）" % (r.get("version"), VERSION))
            else:
                _plog_write("更新", "检查更新：已是最新（v%s）" % VERSION)
        else:
            _plog_write("更新", "检查更新失败：%s" % r.get("error", "?"))
        with UPDATE_LOCK:
            UPDATE["check"] = r
            UPDATE["checking"] = False

    threading.Thread(target=_work, daemon=True).start()
    return {"ok": True, "started": True}


def update_install_async(body):
    """一键更新：只接受「刚检查到的新版本」，后台线程下载 → 校验 → 覆盖 → 重启面板。"""
    body = body if isinstance(body, dict) else {}
    with UPDATE_LOCK:
        ck = dict(UPDATE.get("check") or {})
        installing = UPDATE["installing"]
    if installing:
        return {"ok": False, "error": "正在更新，请稍等…"}
    if not (ck.get("ok") and ck.get("newer")):
        return {"ok": False, "error": "还没有检查到新版本，请先点「检查更新」"}
    ver = str(body.get("version") or "").strip()
    if ver != ck.get("version"):
        return {"ok": False, "error": "更新清单有变化，请重新点「检查更新」"}
    with JOB_LOCK:
        if JOB.get("running"):
            return {"ok": False, "error": "正在执行「%s」，等它跑完再更新" % (JOB.get("name") or "后台任务")}
    with UPDATE_LOCK:
        if UPDATE["installing"]:
            return {"ok": False, "error": "正在更新，请稍等…"}
        UPDATE["installing"] = True
        UPDATE["install"] = {"state": "download", "text": "正在准备下载…", "pct": 0, "error": "",
                             "version": ck.get("version"), "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    _plog_write("更新", "开始更新：v%s -> v%s" % (VERSION, ck.get("version")))
    threading.Thread(target=_update_install_worker, args=(ck,), daemon=True).start()
    return {"ok": True, "started": True}


def _update_set(**kw):
    with UPDATE_LOCK:
        d = dict(UPDATE.get("install") or {})
        d.update(kw)
        UPDATE["install"] = d


def _update_backup_dir(tmp):
    """更新前旧文件的备份目录：%APPDATA%\\NetEaseRadio\\update_backup\\<时间戳>（拿不到就退回临时目录）。"""
    try:
        d = os.path.join(os.path.dirname(A.accounts_path()), "update_backup",
                         time.strftime("%Y%m%d-%H%M%S"))
        os.makedirs(d, exist_ok=True)
        return d
    except Exception:
        d = os.path.join(tmp, "backup")
        os.makedirs(d, exist_ok=True)
        return d


def _remove_quiet(path):
    try:
        if path and os.path.isfile(path):
            os.remove(path)
    except Exception:
        pass


def _update_cache_dir(tmp):
    """下载缓存目录（跨次点击保留 .part 供断点续传）：%APPDATA%\\NetEaseRadio\\update_cache。

    按版本 + sha 前缀命名压缩包，避免不同版本共用同一个 .part；顺手清理 7 天前的旧缓存。
    目录拿不到时退回临时目录 tmp（调用方传入，保证总有可用路径）。
    """
    try:
        d = os.path.join(os.path.dirname(A.accounts_path()), "update_cache")
        os.makedirs(d, exist_ok=True)
        cutoff = time.time() - 7 * 86400
        for fn in os.listdir(d):
            fp = os.path.join(d, fn)
            try:
                if os.path.isfile(fp) and os.path.getmtime(fp) < cutoff:
                    os.remove(fp)
            except Exception:
                pass
        return d
    except Exception:
        return tmp


def _try_delta_install(ck, tmp, backup_dir, cache_dir=""):
    """优先走增量更新：按清单 files 对比本地哈希，只下真正变化的文件。

    返回 install_tree 的结果；任何不适合增量的情况一律抛异常，由调用方回退完整包。
    全程只写临时目录，最后一步 install_tree 才写安装目录（带备份与回滚）。
    """
    _update_set(state="download", text="正在对比本地文件，准备增量更新…", pct=0)
    plan = U.plan_delta(ck.get("files"), ROOT)
    _plog_write("更新", "增量对比：共 %d 个文件，一致 %d 个，需更新 %d 个"
                % (ck.get("file_count") or len(ck.get("files") or {}), plan.get("same", 0),
                   len(plan.get("needed") or [])))
    if not plan.get("needed"):
        # 本地文件已经和最新清单一致：不用再下也不用重装
        _plog_write("更新", "增量检查：本地文件已与 v%s 清单一致，无需覆盖" % ck.get("version"))
        return {"installed": 0, "backed_up": 0}
    patch_mb = float((ck.get("patch") or {}).get("size") or 0) / 1048576.0

    def _dprog(done, total):
        total = total or (ck.get("patch") or {}).get("size") or 0
        pct = min(100, int(done * 100 / total)) if total else 0
        _update_set(pct=pct, text="正在下载更新文件（%d%%，增量包约 %.1f MB）…" % (pct, patch_mb))

    _update_set(state="download", pct=0,
                text="正在下载增量更新（约 %.1f MB）…" % patch_mb)
    dzip_path = os.path.join(cache_dir or tmp, "delta_v%s_%s.zip" % (
        ck.get("version") or "", str((ck.get("patch") or {}).get("sha256") or "")[:12]))
    dres = U.download_delta(ck, plan["needed"], os.path.join(tmp, "delta"),
                            dzip_path, progress=_dprog)
    # 增量包已完整下载并抽出暂存文件 → 清掉完整增量 zip（失败留下的 .part 不删，下次接着下）
    _remove_quiet(dzip_path)
    top = dres["top"]
    pkg_ver = U.read_package_version(top)
    if not pkg_ver:
        raise U.UpdateError("增量更新里读不到版本号")
    if pkg_ver != ck.get("version"):
        raise U.UpdateError("安装包里的版本（v%s）和更新清单（v%s）对不上，已取消" % (pkg_ver, ck.get("version")))
    _update_set(state="install", text="正在写入 %d 个变动文件…" % dres.get("count", 0), pct=100)
    res = U.install_tree(top, ROOT, backup_dir)
    _plog_write("更新", "增量完成：覆盖 %d 个文件（Range 补 %d 个），本地一致跳过 %d 个，增量包 %.2f MB"
                % (res.get("installed", 0), dres.get("range_files", 0), plan.get("same", 0),
                   (dres.get("patch_size") or 0) / 1048576.0))
    return res


def _update_install_worker(ck):
    tmp = ""
    try:
        tmp = tempfile.mkdtemp(prefix="nr_update_")
        backup_dir = _update_backup_dir(tmp)
        cache_dir = _update_cache_dir(tmp)
        res = None
        if ck.get("files") and ck.get("patch"):
            try:
                res = _try_delta_install(ck, tmp, backup_dir, cache_dir=cache_dir)
            except Exception as ed:
                msg_d = str(ed) if isinstance(ed, U.UpdateError) else U._friendly(ed)
                _plog_write("更新", "增量更新未走通（%s），自动改用完整安装包" % msg_d)
                res = None
        if res is None:
            zpath = os.path.join(cache_dir, "v%s_%s.zip" % (
                ck.get("version") or "", str(ck.get("sha256") or "")[:12]))
            _update_set(state="download", text="正在下载安装包（%.1f MB）…" % float(ck.get("size_mb") or 0), pct=0)

            def _prog(done, total):
                total = total or ck.get("size") or 0
                if total:
                    pct = min(100, int(done * 100 / total))
                    _update_set(pct=pct, text="正在下载安装包（%d%%）…" % pct)

            U.download_zip(ck["zip_url"], zpath, ck["sha256"], ck.get("size") or 0, progress=_prog)
            _update_set(state="verify", text="正在校验安装包…", pct=100)
            U.verify_zip(zpath, ck["sha256"])
            _update_set(state="extract", text="正在解压…")
            top = U.extract_zip(zpath, os.path.join(tmp, "ex"))
            pkg_ver = U.read_package_version(top)
            if not pkg_ver:
                raise U.UpdateError("安装包里读不到版本号，已取消")
            if pkg_ver != ck.get("version"):
                raise U.UpdateError("安装包里的版本（v%s）和更新清单（v%s）对不上，已取消" % (pkg_ver, ck.get("version")))
            _update_set(state="install", text="正在写入新版本文件…")
            res = U.install_tree(top, ROOT, backup_dir)
            _remove_quiet(zpath)   # 完整包已装好，清掉完整 zip（续传用的 .part 此时已被原子改名）
        _plog_write("更新", "已写入 v%s：覆盖 %d 个文件（备份 %d 个）→ %s"
                    % (ck.get("version"), res.get("installed", 0), res.get("backed_up", 0), backup_dir))
        _update_set(state="done", text="更新完成，正在重新打开面板…", pct=100)
        with UPDATE_LOCK:
            UPDATE["check"] = None
        if _relaunch_panel():
            return
        _update_set(state="done", text="更新完成，请关掉面板后重新双击「GTA6云电台.exe」", pct=100)
        with UPDATE_LOCK:
            UPDATE["installing"] = False
    except Exception as e:
        msg = str(e) if isinstance(e, U.UpdateError) else U._friendly(e)
        _plog_write("更新", "更新失败：%s" % msg)
        _update_set(state="error", text="", error=msg)
        with UPDATE_LOCK:
            UPDATE["installing"] = False
    finally:
        try:
            if tmp and os.path.isdir(tmp):
                shutil.rmtree(tmp, ignore_errors=True)
        except Exception:
            pass


def _relaunch_panel():
    """更新完成后重新打开面板：先把新面板拉起来（--after-update 跳过「已有面板」检测），再退出当前进程。"""
    try:
        if getattr(sys, "frozen", False):
            argv = [sys.executable] + sys.argv[1:] + ["--after-update"]
        else:
            argv = [sys.executable, os.path.abspath(__file__)] + sys.argv[1:] + ["--after-update"]
        kw = {"cwd": HERE, "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
              "stderr": subprocess.DEVNULL, "close_fds": True}
        if os.name == "nt":
            kw["creationflags"] = 0x08000000 | 0x01000000   # CREATE_NO_WINDOW | CREATE_BREAKAWAY_FROM_JOB
        try:
            subprocess.Popen(argv, **kw)
        except Exception:
            kw.pop("creationflags", None)
            subprocess.Popen(argv, **kw)
    except Exception as e:
        _plog_write("更新", "重新打开面板失败：%s" % HE.human_err(e))
        return False

    def _bye():
        time.sleep(1.2)   # 给新面板一点启动时间
        _plog_write("更新", "更新完成，旧面板退出")
        try:
            _quit_desktop()
        except Exception:
            pass
        try:
            # 主线程可能停在 main() 的 while True（--no-browser / --browser / 无桌面窗口回退），
            # 所以直接结束整个进程（httpd 线程是 daemon，跟着一起退）
            os._exit(0)
        except Exception:
            pass

    threading.Thread(target=_bye, daemon=True).start()
    return True


def open_ext_url(key):
    """打开固定外链（只认 EXT_URLS 里的 key；地址是常量，前端不能传任意 URL）。"""
    key = str(key or "").strip()
    if key not in EXT_URLS:
        return False, "无法打开这个链接（链接标识不对）"
    url = str(EXT_URLS.get(key) or "").strip()
    if not url:
        return False, "这个链接暂时还没配置，请稍后再试"
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        return False, "这个链接地址无效，暂时打不开"
    try:
        webbrowser.open(url)
        _plog_write("操作", "打开外链：%s" % key)
        return True, ""
    except Exception as e:
        return False, "打不开链接：%s" % HE.human_err(e)


def api_overview():
    """概览/歌词页实时刷新用的轻量接口：只回计数（歌曲池、歌词库、来源分布、当前任务），
    不返回歌曲列表（1436 首的完整列表太重，不能每 1~2 秒拉一次）。"""
    cfg, gr, dirs, primary, runner, prefs, provider = _ctx()
    return {
        "pool": _pool_info(cfg, gr, dirs, primary, runner, prefs),
        "lyrics": _lyrics_info(),
        "job": _job_brief(),
    }


def _save_settings(provider=None, quality=None, playlists=None, pool_tracks=None):
    cfg, gr, dirs, primary, runner, prefs, cur = _ctx()
    pr = dict(prefs)
    changed = []
    pby = _playlists_by_provider(prefs, gr, cfg, cur)
    target = cur
    if provider is not None:
        if not is_valid_provider(provider):
            raise ValueError("不支持这个音源，请刷新面板后重新选择")
        target = normalize_provider(provider)
        pr["provider"] = target
        cfg["provider"] = target
        changed.append("音源 → %s" % provider_name(target))
    if quality is not None:
        q = str(quality).strip().lower()
        if q not in [x[0] for x in QUALITIES]:
            raise ValueError("不支持这个音质，请刷新面板后重新选择")
        pr["quality"] = q
        gr["quality"] = q
        cfg["game_radio"] = gr
        cfg["quality"] = q
        changed.append("音质 → %s" % dict(QUALITIES).get(q, q))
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
        pby[target] = clean
        changed.append("歌单来源 → %d 项（%s）" % (len(clean), provider_name(target)))
    if provider is not None or playlists is not None:
        # 当前音源的歌单来源 = 它自己那一份（每个音源各自记住自己的歌单，互不串）；
        # 同时把这份镜像到 playlists 字段，兼容只读 prefs.playlists 的老逻辑（sync_radio / 安装器回填）。
        chosen = list(pby.get(target) or _PL_DEFAULT.get(target, ["fav"]))
        pby[target] = chosen
        pr["provider"] = target
        pr["playlists"] = chosen
        pr["playlists_by_provider"] = pby
        gr["playlists"] = chosen
        cfg["provider"] = target
        cfg["playlists"] = chosen
        cfg["game_radio"] = gr
    if pool_tracks is not None:
        try:
            n = int(pool_tracks)
        except Exception:
            raise ValueError("歌曲池上限必须是数字")
        if n < P.POOL_MIN or n > P.POOL_MAX:
            raise ValueError("数量必须在 %d~%d 之间" % (P.POOL_MIN, P.POOL_MAX))
        pr["pool_tracks"] = n
        gr["pool_tracks"] = n
        cfg["game_radio"] = gr
        changed.append("歌曲池上限 → %d 首" % n)
    if runner:
        P.save_prefs(runner, pr)
    C.save_config(cfg)
    if changed:
        oplog("设置已保存：" + "；".join(changed))
    else:
        _plog_write("设置", "保存设置：内容没有变化")
    return changed


# ---------------------------------------------------------------------- 登录（扫码）
def _browser_login_worker(seq, provider="netease"):
    """真实浏览器登录：弹独立浏览器窗口让玩家正常登录，CDP 读 MUSIC_U（绕开扫码 8821 风控）。"""
    def stop():
        with LOGIN_LOCK:
            return bool(LOGIN["stop"]) or LOGIN["seq"] != seq

    def on_status(st):
        last = LOGIN.get("message")
        with LOGIN_LOCK:
            if LOGIN["seq"] == seq:
                LOGIN["status"] = st.get("status") or "waiting"
                LOGIN["message"] = st.get("message") or ""
        msg = st.get("message") or ""
        if msg and msg != last:
            _plog_write("登录", "%s 浏览器登录：%s" % (provider_name(provider), msg))

    try:
        from nr import browser_login as BL
        res = BL.browser_login(on_status=on_status, stop=stop, timeout=300)
    except Exception as e:
        human = _dep_err_text(e)
        res = {"status": "error", "message": human if human else ("浏览器登录失败：%s" % HE.human_err(e)),
               "account": None, "auth": None}
    if res.get("status") == "success":
        acc = res.get("account") or {}
        ck = (res.get("auth") or {}).get("cookie") or ""
        try:
            A.set_account("netease", acc, ck)
        except Exception as e:
            res = {"status": "error", "message": "登录成功但保存登录态失败：%s" % HE.human_err(e),
                   "account": None, "auth": None}
    with LOGIN_LOCK:
        if LOGIN["seq"] == seq:
            LOGIN["result"] = res
            LOGIN["status"] = res.get("status") or "error"
            LOGIN["message"] = res.get("message") or ""
            LOGIN["account"] = res.get("account")
            LOGIN["running"] = False
            LOGIN["done"] = True
    if res.get("status") == "success":
        acc = res.get("account") or {}
        oplog("登录成功：%s（%s，浏览器登录）" % (acc.get("nickname") or "已登录", provider_name(provider)))
    else:
        _plog_write("登录", "%s 浏览器登录未完成：%s（status=%s）"
                    % (provider_name(provider), res.get("message") or "", res.get("status") or ""))


def _login_worker(seq, provider, mode=""):
    # 登录硬门禁（线程内二次把关）：即使绕过 login_start 或依赖状态在启动瞬间变化，
    # 也先确保依赖齐全再碰登录接口；补装失败明确置 error，绝不带病扫码/开浏览器。
    if not _ensure_core_deps("登录依赖自检"):
        with LOGIN_LOCK:
            if LOGIN["seq"] == seq:
                LOGIN.update({"status": "error", "message": DEP_ERR_TEXT,
                              "running": False, "done": True})
        return
    if provider == "netease" and mode == "browser":
        _browser_login_worker(seq, provider)
        return
    try:
        src = get_source(provider, "")
        qr = src.login_qr(mode) if (mode and provider == "qq") else src.login_qr()
    except Exception as e:
        human = _dep_err_text(e)
        msg = human if human else ("获取登录二维码失败：%s" % HE.human_err(e))
        with LOGIN_LOCK:
            if LOGIN["seq"] == seq:
                LOGIN.update({"status": "error", "message": msg,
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
        last = LOGIN.get("message")
        with LOGIN_LOCK:
            if LOGIN["seq"] == seq:
                LOGIN["status"] = st.get("status") or "waiting"
                LOGIN["message"] = st.get("message") or ""
        msg = st.get("message") or ""
        if msg and msg != last and st.get("status") not in ("waiting", "success"):
            _plog_write("登录", "%s：%s" % (provider_name(provider), msg))

    def stop():
        with LOGIN_LOCK:
            return bool(LOGIN["stop"]) or LOGIN["seq"] != seq

    try:
        res = A.qr_login(src, provider, on_qr=on_qr, on_status=on_status, stop=stop,
                         poll_interval=2.0, timeout=300, mode=(mode if provider == "qq" else None))
    except Exception as e:
        human = _dep_err_text(e)
        res = {"status": "error", "message": human if human else ("登录出错了：%s" % HE.human_err(e)),
               "account": None}
    with LOGIN_LOCK:
        if LOGIN["seq"] == seq:
            LOGIN["result"] = res
            LOGIN["status"] = res.get("status") or "error"
            LOGIN["message"] = res.get("message") or ""
            LOGIN["account"] = res.get("account")
            LOGIN["running"] = False
            LOGIN["done"] = True
    if res.get("status") == "success":
        acc = res.get("account") or {}
        oplog("登录成功：%s（%s）" % (acc.get("nickname") or "已登录", provider_name(provider)))
    else:
        _plog_write("登录", "%s 扫码登录未完成：%s（status=%s）"
                    % (provider_name(provider), res.get("message") or "", res.get("status") or ""))


def login_start(provider, mode=""):
    global LOGIN_THREAD
    if not is_valid_provider(provider):
        return False, "不支持这个音源，请重新选择"
    p = normalize_provider(provider)
    if not _ensure_core_deps("获取登录二维码"):
        return False, DEP_ERR_TEXT
    mode = str(mode or "")
    if p == "qq":
        if mode not in ("", "qq", "qqmusic"):
            mode = "qq"
    elif p == "netease":
        mode = "browser" if mode == "browser" else ""
    else:
        mode = ""
    with LOGIN_LOCK:
        # 上一次扫码还没结束（换了音源 / 直接关了弹窗 / 二维码过期没关）就直接作废它，
        # 让新登录总能开始：seq + 1 后旧线程的 stop() 会返回 True 自行退出，回调也因
        # seq 不匹配写不进状态。以前这里是报「已有登录流程在进行中」把玩家卡死。
        LOGIN["stop"] = True
        LOGIN.update({"seq": LOGIN["seq"] + 1, "provider": p, "mode": mode, "status": "starting",
                      "message": "正在打开浏览器…" if mode == "browser" else "正在获取二维码…",
                      "qr": None, "running": True,
                      "done": False, "account": None, "result": None, "stop": False})
        seq = LOGIN["seq"]
    t = threading.Thread(target=_login_worker, args=(seq, p, mode), daemon=True)
    t.start()
    LOGIN_THREAD = t
    oplog("开始%s登录：%s" % ("浏览器" if mode == "browser" else "扫码", provider_name(p)))
    return True, ""


def login_state():
    with LOGIN_LOCK:
        t = LOGIN_THREAD
        # 兜底：worker 线程意外没了但状态还是 running → 别让登录流程一直卡着
        if LOGIN["running"] and t is not None and not t.is_alive():
            LOGIN.update({"running": False, "done": True, "status": "error",
                          "message": "登录流程异常中断，请重新扫码"})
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
    _plog_write("登录", "已取消扫码登录")
    return True


def _client_cookie_error_text(e, cli_dir=""):
    """把 read_client_cookie_string 的异常翻译成玩家看得懂、知道下一步怎么做的提示。

    - 「未找到网易云客户端数据目录」= 这台机器没装客户端 / 装了但没登录过（没有 webapp* 数据目录）
      → 原样抛出来是一串 C:\\Users\\...\\webapp91x64 路径，玩家看不懂（2026-12-22 截图：
      每次任务输出末尾都有这条 [异常]）。
    - 「客户端 Cookie 里没有 MUSIC_U」= 装了没登录 / 登录已过期。
    - DPAPI 解密失败 = 换了 Windows 账号或客户端版本变了，cookie 解不开，重登即可。
    """
    s = str(e or "")
    d = cli_dir or ""
    if "未找到网易云客户端数据目录" in s:
        return ("没找到本机网易云音乐 PC 客户端的数据目录%s：请先安装并打开「网易云音乐」客户端、"
                "登录账号后再点「复用本机客户端」；不想装客户端就直接扫码登录。"
                % (("（检查过 %s）" % d) if d else ""))
    if "没有 MUSIC_U" in s:
        return "本机网易云音乐 PC 客户端还没登录（Cookie 里没有登录态）：先在客户端里登录，或直接扫码登录。"
    if "DPAPI" in s:
        return "本机网易云客户端的登录态解不开（可能换过 Windows 账号或客户端版本）：重启客户端重新登录一次，或直接扫码登录。"
    return ""


def client_cookie_status():
    """本机网易云 PC 客户端数据目录的探测结果（给面板显示「能不能点复用本机客户端」）。"""
    la = os.environ.get("LOCALAPPDATA") or os.path.expandvars(r"%LOCALAPPDATA%")
    root = os.path.join(la, "Netease", "CloudMusic")
    d = ""
    found = False
    try:
        from nr import client_cookie as CC
        d = CC.default_client_dir()
        found = bool(CC._is_client_data_dir(d))
    except Exception:
        pass
    return {"dir": d, "root": root, "exists": os.path.isdir(root), "found": found}


def login_client_cookie(provider="netease"):
    """复用本机网易云音乐 PC 客户端登录态（扫码被风控 8821 时的兜底）。

    返回 (True, {"account": acc}) 或 (False, 错误文案)。
    失败也写 panel.log（[客户端] 类别），别让玩家截图里只有一句看不懂的路径。
    """
    p = normalize_provider(provider or "netease")
    if p != "netease":
        return False, "只有网易云音乐支持复用本机客户端登录"
    if not _ensure_core_deps("复用本机网易云客户端"):
        return False, DEP_ERR_TEXT
    cli = client_cookie_status()
    try:
        from nr.client_cookie import read_client_cookie_string
        ck = read_client_cookie_string()
    except Exception as e:
        human = _dep_err_text(e)
        if human:
            _plog_write("客户端", "复用本机网易云客户端失败（缺依赖）：%s" % (e,))
            return False, human
        msg = _client_cookie_error_text(e, cli.get("dir") or "") or ("读取本机网易云客户端登录态失败：%s" % (e,))
        _plog_write("客户端", "复用本机网易云客户端失败：%s（数据目录=%s，已找到=%s，%s 存在=%s）"
                    % (e, cli.get("dir") or "?", "是" if cli.get("found") else "否",
                       cli.get("root") or "?", "是" if cli.get("exists") else "否"))
        return False, msg
    if not ck:
        _plog_write("客户端", "复用本机网易云客户端失败：读到的 Cookie 为空")
        return False, "没找到本机网易云音乐 PC 客户端的登录态：请先打开客户端并登录，再试一次"
    try:
        acc = get_source("netease", ck).fetch_account()
    except Exception as e:
        human = _dep_err_text(e)
        if human:
            return False, human
        _plog_write("客户端", "校验本机网易云客户端登录态失败：%s" % HE.human_err(e))
        return False, "校验本机网易云客户端登录态失败：%s（检查网络，或在客户端里重新登录后再试）" % HE.human_err(e)
    if not acc:
        _plog_write("客户端", "本机网易云客户端登录态已失效（fetch_account 为空）")
        return False, "本机网易云客户端的登录态已失效：请在客户端里重新登录后再试"
    A.set_account("netease", acc, ck)
    oplog("已复用本机网易云客户端登录态：%s（%s）" %
          (acc.get("nickname") or "已登录", acc.get("vip_label") or "普通用户"))
    return True, {"account": acc}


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
    t0 = time.time()
    with JOB_LOCK:
        jname = JOB["name"] if JOB["id"] == jid else ""
    _plog_write("任务", "开始：%s%s" % (jname or "?", ("（%s）" % _fmt_argv(steps[0][1])) if steps else ""))
    for title, argv, allow_fail in steps:
        _append_job_line(jid, "▶ " + title)
        _plog_write("任务", "  ▶ %s | %s" % (title, _fmt_argv(argv)))
        try:
            p = subprocess.Popen(argv, cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 stdin=subprocess.DEVNULL, env=_env_utf8(), text=True,
                                 encoding="utf-8", errors="replace", bufsize=1)
        except Exception as e:
            _append_job_line(jid, "[错误] 启动失败：%s" % HE.human_err(e))
            final = 1
            break
        for line in p.stdout:
            _append_job_line(jid, line.rstrip("\r\n"))
        rc = p.wait()
        _plog_write("任务", "  ← %s 退出码 %d" % (title, rc))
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
    _plog_write("任务", "结束：%s 退出码 %d，用时 %.1f 秒" % (jname or "?", final, time.time() - t0))


def job_snapshot(since=0):
    with JOB_LOCK:
        lines = JOB["lines"][since:] if since >= 0 else JOB["lines"]
        return {"id": JOB["id"], "name": JOB["name"], "running": JOB["running"],
                "done": JOB["done"], "code": JOB["code"], "total": len(JOB["lines"]),
                "lines": lines}


def start_job(name, steps):
    with JOB_LOCK:
        if JOB["running"]:
            msg = "已有任务在运行：%s" % JOB["name"]
            _plog_write("任务", "拒绝启动「%s」：%s" % (name, msg))
            return False, msg, 0
        JOB.update({"id": JOB["id"] + 1, "name": name, "lines": [], "running": True,
                    "done": False, "code": None})
        jid = JOB["id"]
    threading.Thread(target=_job_worker, args=(jid, steps), daemon=True).start()
    return True, "", jid


def clear_job_lines():
    """清空任务输出：清掉最近一次任务在内存里的输出 / 操作记录，并往 panel.log 记一笔。"""
    with JOB_LOCK:
        was = JOB["name"] if (JOB["done"] and JOB["name"]) else ""
        JOB["lines"] = []
    with OPLOG_LOCK:
        OPLOG[:] = []
    _plog_write("任务", "已清除任务输出" + (("（%s）" % was) if was else ""))
    return True


def _py(*args):
    return [sys.executable] + list(args)


def _fmt_argv(argv):
    """命令参数 → 一行可读文本（写 panel.log 用：只留脚本名和参数，不带 python 解释器全路径）。"""
    try:
        parts = [str(x) for x in (argv or [])]
        if len(parts) >= 2 and os.path.basename(parts[0]).lower().startswith("python"):
            parts = parts[1:]
        return " ".join(parts)
    except Exception:
        return "?"


# 核心依赖唯一真源：模块名 → pip 包名。
# 除登录/读 cookie 必需 4 件套外，含 sync_radio 写歌词排序用到的 pypinyin
# （以前 _has_imports 只查 4 个包，pypinyin 缺失时 deps_ok 仍显示 True、同步跑到一半才炸）。
_CORE_DEPS = (("requests", "requests"), ("mutagen", "mutagen"), ("cryptography", "cryptography"),
              ("PIL", "pillow"), ("pypinyin", "pypinyin"))
_CORE_IMPORT_CHECK = "import " + ", ".join(m for m, _ in _CORE_DEPS)


def _probe_core_imports():
    r = subprocess.run(_py("-c", _CORE_IMPORT_CHECK), cwd=HERE,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return r.returncode == 0


def _deps_missing():
    return not _probe_core_imports()


def _pip_cmd(mirror, pkgs):
    return _py("-m", "pip", "install", "--disable-pip-version-check", "-q") + list(pkgs) + ["-i", mirror]


def _pip_steps():
    """pip 安装步骤：腾讯云镜像失败再换清华源。

    2026-12-21 修：每条镜像先单独装 setuptools 再装其余包。pywebview 依赖
    proxy_tools（只有 sdist），pip 构建它要 import setuptools.build_meta：
    正常 Python（python.org 安装）里 pip 的 build isolation 会自动补 setuptools，
    但像本机这种精简/嵌入版 Python（带 ._pth、会忽略 PYTHONPATH）隔离环境注入
    不进去，缺 setuptools 就 BackendUnavailable、整条安装失败。必须先单装
    setuptools（两条命令不能合并：合并时 pip 先解析依赖、后装包，构建
    proxy_tools 时主环境还没有 setuptools）。对正常 Python 只是多一条无害命令。
    """
    out = []
    for m in PIP_MIRRORS:
        tag = "腾讯云" if "tencent" in m else "清华"
        out.append(("安装 setuptools（%s）" % tag, _pip_cmd(m, ["setuptools"]), True))
        out.append(("安装 Python 依赖（%s）" % tag, _pip_cmd(m, PIP_PKGS), True))
    return out


_DEPS_CACHE = {"t": 0.0, "ok": None, "core": {"t": 0.0, "ok": None}}


def _has_imports(force=False):
    """依赖是否齐全（带 8 秒缓存：/api/state 每几秒被轮询一次，不能每次都起子进程）。"""
    now = time.time()
    if not force and _DEPS_CACHE["ok"] is not None and now - _DEPS_CACHE["t"] < 8:
        return _DEPS_CACHE["ok"]
    _DEPS_CACHE["t"] = now
    _DEPS_CACHE["ok"] = _probe_core_imports()
    return _DEPS_CACHE["ok"]


# 缺 Python 依赖时给玩家看的人话（不把 No module named 'xxx' 原文甩到 toast）
# 即时入口补装这几样：requests、mutagen、cryptography、PIL —— 正好是 _has_imports / deps_ok
# 判齐全的那 4 个包，补完 deps_ok 立刻变 true，不会出现「登录能用了但横幅还说缺依赖」。
# 不整包 PIP_PKGS（含 qrcode / pywebview / pystray / pypinyin，后者还要走 sdist 构建、慢又容易失败）——
# 够用就行，剩下的留给「一键安装 / 更新」。mutagen 纯 Python、cryptography 带 Rust 轮子，正常 Python 秒装。
CORE_PKGS = [pip_name for _mod, pip_name in _CORE_DEPS]
DEP_ERR_TEXT = "缺少 Python 依赖，请点一键安装"
_DEPS_FIX_LOCK = threading.Lock()


def _deps_need_fix():
    """即时入口用：核心包（requests / mutagen / cryptography / PIL）是否缺。带 8 秒缓存。"""
    now = time.time()
    ck = _DEPS_CACHE["core"]
    if ck["ok"] is not None and now - ck["t"] < 8:
        return not ck["ok"]
    ck["t"] = now
    ck["ok"] = _probe_core_imports()
    return not ck["ok"]


def _ensure_core_deps(reason=""):
    """即时入口缺依赖时同步补装（腾讯云 → 清华）；成功返回 True，失败 False。

    2026-12-21 玩家截图：toast「读取本机网易云客户端登录态失败：No module named
    'cryptography'」——缺依赖时登录 / 读歌单这些点击入口没走自动补装。这里加锁
    串行、拿锁后先复查（并发点击只装一次）；时间上限 150s，失败给
    「缺少 Python 依赖，请点一键安装」人话提示，不把 No module named 原文甩给玩家。
    """
    if not _deps_need_fix():
        return True
    with _DEPS_FIX_LOCK:
        if not _deps_need_fix():
            return True
        if reason:
            oplog("缺少 Python 依赖，正在自动补装（%s）…" % reason)
        ok = False
        for m in PIP_MIRRORS:
            # 先补 setuptools 再装核心包（精简/嵌入版 Python 缺 setuptools 时
            # 带 sdist 依赖的包会 BackendUnavailable 整条失败，同 _ensure_gui / _pip_steps）
            for pkgs in (["setuptools"], CORE_PKGS):
                try:
                    r = subprocess.run(_pip_cmd(m, pkgs), cwd=HERE, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=150)
                except Exception:
                    r = None
                if r is None or r.returncode != 0:
                    break
            else:
                _DEPS_CACHE["t"] = 0.0          # 让 _has_imports / api_state 的 deps_ok 立刻重查
                _DEPS_CACHE["ok"] = None
                _DEPS_CACHE["core"]["t"] = 0.0
                _DEPS_CACHE["core"]["ok"] = None
                if not _deps_need_fix():
                    ok = True
                    break
        _DEPS_CACHE["t"] = 0.0
        _DEPS_CACHE["ok"] = None
        _DEPS_CACHE["core"]["t"] = 0.0
        _DEPS_CACHE["core"]["ok"] = None
        if not ok:
            ok = not _deps_need_fix()
        if reason:
            oplog("Python 依赖已补齐" if ok else
                  "Python 依赖自动补装失败 —— 请到「工具 → 一键安装 / 更新」重试（检查网络）")
        return ok


def _dep_err_text(e):
    """异常是不是「缺 Python 依赖」（ImportError / No module named 'xxx'）。

    是 → 返回人话 DEP_ERR_TEXT；不是 → 返回 ""。
    2026-12-21：玩家截图 toast「读取本机网易云客户端登录态失败：No module named
    'cryptography'」——原文是给开发看的，玩家看不懂也不知道怎么办。
    """
    if isinstance(e, ImportError):
        return DEP_ERR_TEXT
    s = str(e or "")
    if "No module named" in s or "ModuleNotFoundError" in s:
        return DEP_ERR_TEXT
    return ""


# 这些动作要跑 sync_radio / lyrics_pregen / gen_radio_pc_config，缺依赖会直接报错 ——
# 缺了就先自动补装（一次 pip），玩家不用先想起去点「修复依赖」。
NEED_DEPS = {"sync", "sync-all", "wipe", "lyrics", "lyrics-refetch", "lyrics-refetch-all", "lyrics-progress"}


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
    if action == "sync":
        return "同步歌单（补满歌曲池）", [("同步歌单 + 预生成歌词", _py("sync_radio.py", "--yes"), False)]
    if action == "sync-all":
        return "把所选歌单的歌加入歌曲池", [
            ("把所选歌单的歌加入歌曲池（自动扩容）",
             _py("sync_radio.py", "--all", "--yes"), False)]
    if action == "wipe":
        return "清空歌曲池", [("删除 music 里的全部音频文件（不可恢复）",
                              _py("sync_radio.py", "--wipe", "--yes"), False)]
    if action == "lyrics":
        # 走 sync_radio --lyrics-only（先 adopt 现有文件再跑歌词预生成）：每首结果逐行进任务输出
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
    if action == "lyrics-progress":
        # 和 lyrics 一样走 sync_radio --lyrics-only（先 adopt 现有文件）；sync_radio 已不传 --quiet，
        # lyrics_pregen 会逐首打印 `[ i/n] 音源 | 歌手 - 歌名 : N 行`，逐行进任务输出。
        return "预生成歌词（逐首显示结果）", [("按 music 现有文件逐首重跑歌词预生成",
                                               _py("sync_radio.py", "--lyrics-only"), False)]
    if action == "launch":
        return "启动游戏（VODKA）", [("拉起 VODKA 启动器",
                                    _py("start_game.py"), False)]
    if action == "first-install":
        steps = []
        if not _has_imports(force=True):
            steps += _pip_steps()
        steps.append(("部署 / 更新 Mod 到 VODKA 启动器（只复制新增或有变化的文件）",
                      _py("install_mod.py", "--yes"), False))
        steps.append(("生成 PC 音量条配置（radio.ini 没改过会跳过）",
                      _py("gen_radio_pc_config.py"), True))
        return "一键安装 / 更新（缺啥补啥）", steps
    raise ValueError("面板不认识这个操作，请刷新页面后再试")


# ---------------------------------------------------------------------- 日志 / 文件夹
LOG_FILES = ("panel.log", "sync_radio.log", "lyrics_pregen.log", "vise.log")
LOG_NOTE = {
    "panel.log": "面板操作记录（登录、删歌、改音质、保存歌单、任务起止、接口异常、游戏日志）",
    "sync_radio.log": "同步 / 下载歌单记录",
    "lyrics_pregen.log": "歌词生成出错时的记录（正常跑完不写这个日志）",
    "vise.log": "游戏内 Mod 运行日志（进游戏后点过的键、电台操作都在这里）",
}
# 日志文件不存在时给玩家的说明（不是报错：没生成/没出错本来就是正常的）
_LOG_MISSING_NOTE = {
    "lyrics_pregen.log": "（没有记录）歌词预生成正常跑完不会写这个日志，只有出错崩溃时才会生成 —— 这次没有出错，这里没内容是正常的。",
    "panel.log": "（还没有面板操作记录：面板刚启动或还没产生记录时是正常的）",
    "sync_radio.log": "（还没有同步记录：点一次「同步歌单」或「一键安装 / 更新」后才会生成）",
    "vise.log": "（还没有游戏日志：进游戏运行过电台后才会生成）",
}


def _log_missing_note(src):
    nm = os.path.basename(str(src or "")).lower()
    return _LOG_MISSING_NOTE.get(nm, "（这个日志文件还没生成）")


def log_path(name):
    """日志名 → 绝对路径。panel.log 在 AppData；vise.log 在 VODKA runner 根目录；其余在 tools/。"""
    if name not in LOG_FILES:
        raise ValueError("不认识的日志文件")
    if name == "panel.log":
        return _panel_log_path()
    if name == "vise.log":
        roots = _runners()
        for rd in roots:
            p = os.path.join(rd, "vise.log")
            if os.path.isfile(p):
                return p
        if roots:
            return os.path.join(roots[0], "vise.log")
        return ""
    return os.path.join(HERE, name)


def _read_log_tail(name, lines=200):
    p = log_path(name)
    if not p or not os.path.isfile(p):
        return ""
    try:
        with open(p, "r", encoding="utf-8", errors="replace") as f:
            data = f.read().splitlines()
        return "\n".join(data[-lines:])
    except Exception as e:
        return "（读不了这个日志：%s）" % HE.human_err(e)


def tail_log(name, lines=200):
    if name not in LOG_FILES:
        raise ValueError("不认识的日志文件")
    return _read_log_tail(name, lines)


def _export_window_lines(src, max_lines=3000):
    """从日志文件里取最近一次会话/任务的行（必须有边界，导出包不能把整个日志都塞进去）。

    panel.log 按「开始任务 / 面板启动 / 清除」分段；sync_radio.log 是按任务整体重写的（mode="w"）；
    lyrics_pregen.log 是追加的，没有天然边界 → 按时间戳只留离「现在」最近 2 小时的，
    没有带时间戳的行时退回最后 max_lines 行。
    """
    try:
        with open(src, "r", encoding="utf-8", errors="replace") as f:
            data = f.read().splitlines()
    except Exception as e:
        if HE.is_missing(e):
            return _log_missing_note(src)
        return "（读不了这个日志：%s）" % HE.human_err(e)
    if not data:
        return "（日志文件是空的，这次还没有记录）"
    if src.endswith("panel.log"):
        start = 0
        for i, ln in enumerate(data):
            if " [启动] " in ln or " [任务] 开始：" in ln or " [任务] 已清除任务输出" in ln:
                start = i
        out = data[start:]
    elif src.endswith("lyrics_pregen.log"):
        import datetime as _dt
        cutoff = (_dt.datetime.now() - _dt.timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S")
        ts = [i for i, ln in enumerate(data) if re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} ", ln)]
        if ts:
            keep = [i for i in ts if data[i][:19] >= cutoff]
            start = keep[0] if keep else ts[-1]
            out = data[max(0, start - 5):]
        else:
            out = data[-max_lines:]
    else:
        out = data
    return "\n".join(out[-max_lines:])


def open_folder(which):
    cfg, gr, dirs, primary, runner, prefs, provider = _ctx()
    if which == "music":
        target = primary
    else:
        target = ""
    if not target or not os.path.isdir(target):
        _plog_write("操作", "打开 %s 文件夹失败：目录不存在 %s" % (which or "?", target or ""))
        if which == "music":
            return False, "还没找到 music 目录：先点一次「一键安装 / 更新」，或到「设置 › 工具」里确认安装位置"
        return False, "这个文件夹还没找到，请先完成安装后再试"
    try:
        os.startfile(target)  # noqa: S606  (Windows 专用，打开资源管理器)
        _plog_write("操作", "打开 %s 文件夹：%s" % (which or "?", target))
        return True, ""
    except Exception as e:
        _plog_write("操作", "打开 %s 文件夹失败：%s" % (which or "?", HE.human_err(e)))
        return False, "打不开文件夹：%s" % HE.human_err(e)


# ---------------------------------------------------------------------- 歌单
# 每个音源各自记住自己的歌单来源（网易云 / QQ / 酷狗 的歌单 ID 互不通用：
# 酷狗是 collection_…、QQ 是 tid、网易云是数字，串在一起只会变成「当前账号无」的僵尸项）。
# 第一次用某个音源 → 给它默认值（网易云沿用老默认 fav + daily，QQ / 酷狗默认只勾「我喜欢」）。
_PL_DEFAULT = {"netease": ["fav", "daily"], "qq": ["fav"], "kugou": ["fav"]}


def _playlists_by_provider(prefs, gr, cfg, current):
    """{provider: [tokens]}：按音源分开存的歌单来源；老配置只有一份 playlists，归当前音源。"""
    raw = prefs.get("playlists_by_provider")
    pby = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            if not is_valid_provider(k) or not isinstance(v, list):
                continue
            items = [str(x).strip() for x in v if str(x).strip()]
            if items:
                pby[normalize_provider(k)] = items
    legacy = prefs.get("playlists") or gr.get("playlists") or cfg.get("playlists")
    if current not in pby and isinstance(legacy, list) and legacy:
        items = [str(x).strip() for x in legacy if str(x).strip()]
        if items:
            pby[current] = items
    return pby


def _selected_playlists(prefs, gr, cfg, current, view=None):
    """某个音源当前勾选的歌单来源；没配置过的音源给默认值（不会把别的音源的歌单 ID 串过来）。"""
    view = normalize_provider(view) if view else current
    pby = _playlists_by_provider(prefs, gr, cfg, current)
    if pby.get(view):
        return list(pby[view])
    if view == current:
        legacy = prefs.get("playlists") or gr.get("playlists") or cfg.get("playlists") or ["fav"]
        items = [str(x).strip() for x in legacy if str(x).strip()]
        if items:
            return items
    return list(_PL_DEFAULT.get(view, ["fav"]))


def _view_provider(raw, fallback):
    """面板传进来的「正在查看哪个音源」（?provider=…）；不合法就用当前音源。"""
    return normalize_provider(raw) if (raw and is_valid_provider(raw)) else fallback


def api_playlists(view_provider=None):
    """读取某个音源的歌单列表（view_provider 不传 = 当前音源；面板里切换音源时传它预览）。"""
    cfg, gr, dirs, primary, runner, prefs, provider = _ctx()
    p = _view_provider(view_provider, provider)
    selected = _selected_playlists(prefs, gr, cfg, provider, p)
    out = {"provider": p, "provider_name": provider_name(p), "current": provider,
           "selected": list(selected), "playlists": [], "error": "", "need_login": False,
           "daily": p != "qq"}
    acc = A.get_account(p)
    if not acc:
        out["error"] = "还没登录 %s —— 请先到「账号与音源」页扫码登录" % provider_name(p)
        out["need_login"] = True
        return out
    if not _ensure_core_deps("读取歌单"):
        out["error"] = DEP_ERR_TEXT
        return out
    try:
        src = get_source(p, acc.get("cookie", ""))
        info = src.fetch_account()
        if not info:
            out["error"] = "登录已失效，请重新扫码登录"
            return out
        pls = src.user_playlists(info.get("uid"))
        out["playlists"] = [{"id": str(x.get("id")), "name": x.get("name") or "(未命名)",
                             "count": int(x.get("count") or 0), "kind": x.get("kind") or "created"}
                            for x in pls]
        out["account"] = _public_account({**acc, **info})
    except SourceError as e:
        human = _dep_err_text(e)
        out["error"] = human if human else ("读取歌单失败：%s" % HE.human_err(e))
    except Exception as e:
        human = _dep_err_text(e)
        out["error"] = human if human else ("读取歌单失败：%s" % HE.human_err(e))
    return out


_PL_SONGS_CACHE = {}       # (provider, uid, pid) -> (ts, {songs,count,truncated})
_PL_SONGS_TTL = 120
_PL_SONGS_MAX = 500        # 歌单预览最多返回 500 首（再多前端也看不完，还拖慢加载）


def api_playlist_songs(pid, view_provider=None):
    """歌单内歌曲预览（面板「歌单来源」展开用）：只要歌名/歌手，不取流、不下载。

    pid 支持 fav（我喜欢的音乐）/ daily（每日推荐）/ 具体歌单 id。
    view_provider 不传 = 当前音源；面板里预览别的音源时传它。
    结果按 (音源, 账号, pid) 缓存 120 秒 —— 展开又收起不会反复打接口。
    """
    cfg, gr, dirs, primary, runner, prefs, provider = _ctx()
    p = _view_provider(view_provider, provider)
    pid = str(pid or "").strip()
    out = {"pid": pid, "provider": p, "songs": [], "count": 0, "truncated": False, "error": ""}
    if not pid:
        out["error"] = "缺少歌单 ID"
        return out
    acc = A.get_account(p)
    if not acc:
        out["error"] = "还没登录 %s —— 请先到「账号与音源」页扫码登录" % provider_name(p)
        return out
    if not _ensure_core_deps("读取歌单歌曲"):
        out["error"] = DEP_ERR_TEXT
        return out
    key = (p, str(acc.get("uid") or ""), pid)
    now = time.time()
    cached = _PL_SONGS_CACHE.get(key)
    if cached and now - cached[0] < _PL_SONGS_TTL:
        out.update(cached[1])
        return out
    try:
        src = get_source(p, acc.get("cookie", ""))
        info = src.fetch_account()
        if not info:
            out["error"] = "登录已失效，请重新扫码登录"
            return out
        songs = src.playlist_songs(pid) or []
        norm = []
        for s in songs:
            if not isinstance(s, dict):
                continue
            norm.append({"name": str(s.get("name") or "").strip(),
                         "artists": str(s.get("artists") or "").strip()})
        total = len(norm)
        if total > _PL_SONGS_MAX:
            norm = norm[:_PL_SONGS_MAX]
            out["truncated"] = True
        out["songs"] = norm
        out["count"] = total
        _PL_SONGS_CACHE[key] = (now, {"songs": norm, "count": total, "truncated": out["truncated"]})
    except SourceError as e:
        human = _dep_err_text(e)
        out["error"] = human if human else ("读取歌单歌曲失败：%s" % HE.human_err(e))
    except Exception as e:
        human = _dep_err_text(e)
        out["error"] = human if human else ("读取歌单歌曲失败：%s" % HE.human_err(e))
    return out


def _song_source(key):
    """状态 key → 来源音源：qq: / kg: 前缀；file: 是玩家自己加的；其余（纯数字）是网易云。"""
    k = str(key or "")
    if k.startswith("qq:"):
        return "qq"
    if k.startswith("kg:"):
        return "kugou"
    if k.startswith("file:"):
        return "local"
    return "netease"


AUTO_LYRICS_LOCK = threading.Lock()
AUTO_LYRICS_PENDING = {"n": 0}


def _maybe_start_auto_lyrics():
    """尝试启动自动补歌词任务（不丢触发）：启动成功才清空待补计数；任务占用被拒则留到下次轮询重试。"""
    with AUTO_LYRICS_LOCK:
        n = AUTO_LYRICS_PENDING["n"]
        if n <= 0:
            return False
        ok_j, msg_j, _jid = start_job(
            "自动补歌词（发现手动添加的歌曲）",
            [("按 music 现有文件重跑歌词预生成",
              _py("sync_radio.py", "--lyrics-only"), False)])
        if ok_j:
            AUTO_LYRICS_PENDING["n"] = 0
            oplog("检测到手动添加的歌曲，已自动开始补歌词")
            return True
        _plog_write("任务", "自动补歌词稍后自动重试：%s" % msg_j)
        return False


def api_pool_songs():
    """歌曲池里已入库的歌（面板「歌曲池」列表用）：歌名/歌手/来源音源/大小/是否自己加的。"""
    cfg, gr, dirs, primary, runner, prefs, provider = _ctx()
    out = {"songs": [], "count": 0, "error": ""}
    if not primary:
        out["error"] = "还没找到 music 目录：先点一次「一键安装 / 更新」"
        return out
    S.set_state_dir(primary)
    try:
        st = S.load_state()
    except Exception:
        st = {"tracks": {}, "seen": []}
    # 对账（清幽灵记录、补登记磁盘文件）；有变化才写盘（save_state 会顺带重写游戏内歌单库）
    try:
        changed = S.prune_missing_tracks(st, primary) > 0
        adopted = S.adopt_existing_files(st, primary)
        changed = (adopted > 0) or changed
        if changed:
            S.save_state(st)
        # 2026-12-24：补登记了新文件（玩家手动拖进 music 的歌）→ 歌词库 / now·next PNG
        # 快照里还没有它们。先记进 AUTO_LYRICS_PENDING 再尝试启动：若当前有任务在跑被拒，
        # 待补计数不会丢，下次轮询 / 任务结束后还会继续尝试直到成功启动。
        if adopted > 0:
            with AUTO_LYRICS_LOCK:
                AUTO_LYRICS_PENDING["n"] += adopted
        _maybe_start_auto_lyrics()
    except Exception:
        pass
    tracks = st.get("tracks") or {}
    rows = []
    for sid, it in tracks.items():
        fn = str(it.get("file") or "")
        mb = 0.0
        try:
            mb = round(os.path.getsize(os.path.join(primary, fn)) / 1048576.0, 1)
        except Exception:
            pass
        rows.append({
            "key": str(sid),
            "title": str(it.get("title") or "").strip() or os.path.splitext(fn)[0],
            "artists": str(it.get("artists") or "").strip(),
            "source": _song_source(sid),
            "file": fn,
            "mb": mb,
            "ts": float(it.get("ts") or 0),
            "adopted": bool(it.get("adopted")),
        })
    rows.sort(key=lambda r: r["ts"], reverse=True)   # 最新入库的排最前
    out["songs"] = rows
    out["count"] = len(rows)
    return out


class _OpLog:
    """面板直接调用 sync_radio 函数时用的轻量日志（写 panel.log，不碰 sync_radio.log）。

    以前写 tools/panel_ops.log —— 在 tools 目录里（安装目录可能只读 / 换包就丢），
    现在统一进 %APPDATA%\\NetEaseRadio\\panel.log（[面板] 类别）。
    """

    def __init__(self, path=None):
        self._path = _panel_log_path()

    def info(self, fmt, *args):
        try:
            msg = fmt % args if args else str(fmt)
            _plog_write("面板", msg)
        except Exception:
            pass

    warning = error = debug = info


def api_clientlog(body):
    """前端脚本异常 / 接口报错落盘（写 panel.log，[脚本] 类别）。永不抛异常。"""
    body = body if isinstance(body, dict) else {}
    msg = str(body.get("msg") or "").strip()[:1000]
    where = str(body.get("where") or "").strip()[:200]
    if msg:
        _plog_write("脚本", msg + (("（%s）" % where) if where else ""))
    return True


def api_detail(kind=""):
    """面板「查看位置与环境」弹窗用的详细数据（路径、版本、检测时间）。"""
    cfg, gr, dirs, primary, runner, prefs, provider = _ctx()
    out = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "version": VERSION,
           "kind": str(kind or ""), "client_cookie": client_cookie_status()}
    try:
        out["dirs"] = {
            "tools": HERE,
            "appdata": os.path.dirname(A.accounts_path()),
            "panel_log": _panel_log_path(),
            "music": primary or "",
            "runner": runner or "",
            "runners": _runners(),
            "logs": {n: (log_path(n) or "") for n in LOG_FILES},
        }
    except Exception as e:
        out["error"] = HE.human_err(e)
    return out


def _reveal_path(path):
    """在资源管理器里打开 path 所在目录（导出日志后自动打开）。失败静默返回 False。"""
    try:
        d = os.path.dirname(os.path.abspath(path))
        if d and os.path.isdir(d):
            os.startfile(d)  # noqa: S606  (Windows 专用)
            return True
    except Exception:
        pass
    return False


def api_log_export(body):
    """把「任务输出」+ 最近一次会话的相关日志打包成一份文本报告（面板「导出日志」按钮）。

    导出内容：任务输出（前端传上来的全部行，含本地异常/操作记录）+ 后端任务输出 + 操作记录 +
    panel.log（最近一次启动以来的分段）/ sync_radio.log / lyrics_pregen.log / vise.log（游戏日志）。
    保存到 E:\\GTA6导出（存在时）→ 桌面 → AppData 三选一；返回 {"ok","path","name","bytes"}。
    """
    body = body if isinstance(body, dict) else {}
    stamp = time.strftime("%Y%m%d-%H%M%S")
    lines_ui = body.get("lines")
    lines_ui = [str(x) for x in lines_ui[-6000:]] if isinstance(lines_ui, list) else []
    ops_ui = body.get("ops")
    ops_ui = [str(x) for x in ops_ui[-500:]] if isinstance(ops_ui, list) else []
    try:
        snap = job_snapshot(-1)
    except Exception:
        snap = {}
    try:
        if not lines_ui:
            lines_ui = list(snap.get("lines") or [])[-6000:]
        if not ops_ui:
            ops_ui = oplog_snapshot()[-500:]
    except Exception:
        pass
    try:
        _, _, _, primary, _, _, prov = _ctx()
        prov_name = provider_name(prov)
    except Exception:
        primary, prov, prov_name = "", "", ""
    jn = snap.get("name") or ""
    if jn:
        if snap.get("running"):
            jstat = "运行中"
        elif snap.get("code") == 0:
            jstat = "已完成（退出码 0）"
        else:
            jstat = "失败（退出码 %s）" % (snap.get("code"),)
    else:
        jstat = "（还没有运行过任务）"
    parts = [
        "GTA6云电台 · 任务输出导出",
        "生成时间：%s" % time.strftime("%Y-%m-%d %H:%M:%S"),
        "面板版本：%s" % VERSION,
        "当前音源：%s%s" % (prov_name or "—", ("（%s）" % prov) if prov else ""),
        "music 目录：%s" % (primary or "（还没找到，先点一次「一键安装 / 更新」）"),
        "最近一次任务：%s · %s" % (jn or "（无）", jstat),
        "说明：本次导出是导出那一刻的快照；之前导出的旧文件各自保留在保存目录里。",
        "=" * 72,
        "",
        "【任务输出】",
        "=" * 72,
        "\n".join(lines_ui) if lines_ui else "（这次任务还没有输出）",
        "",
    ]
    if ops_ui:
        parts += ["【操作记录】", "=" * 72, "\n".join(ops_ui), ""]
    for nm, tail in (("panel.log", 3000), ("sync_radio.log", 3000), ("lyrics_pregen.log", 3000), ("vise.log", 1500)):
        try:
            src = log_path(nm)
            txt = _export_window_lines(src, tail) if src else _log_missing_note(nm)
            parts += ["【%s】%s" % (nm, ("（%s）" % src) if src else ""), "=" * 72, txt, ""]
        except Exception as e:
            parts += ["【%s】" % nm, "（读不了这个日志：%s）" % HE.human_err(e), ""]
    report = "\n".join(parts) + "\n"
    data = report.encode("utf-8", "replace")
    fname = "任务输出_%s.txt" % stamp
    # 选保存位置：E:\GTA6导出（存在时）→ 桌面 → AppData
    cands = []
    try:
        if os.path.isdir("E:\\"):
            cands.append(os.path.join("E:\\GTA6导出", fname))
    except Exception:
        pass
    try:
        cands.append(os.path.join(os.path.expanduser("~"), "Desktop", fname))
    except Exception:
        pass
    try:
        cands.append(os.path.join(os.path.dirname(_panel_log_path()), "exports", fname))
    except Exception:
        pass
    last_err = ""
    for p in cands:
        try:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8", newline="\r\n") as f:
                f.write(report)
            _plog_write("导出", "已导出任务输出：%s（%d 字节）" % (p, len(data)))
            opened = _reveal_path(p)   # 导出成功后自动打开保存目录
            return {"ok": True, "path": p, "name": os.path.basename(p), "bytes": len(data),
                    "lines": len(lines_ui), "opened": bool(opened)}
        except Exception as e:
            last_err = HE.human_err(e)
            continue
    return {"ok": False, "error": "导出失败：保存位置都写不进去（%s）。检查磁盘空间和文件夹权限后再试" % (last_err or "没有可用的保存位置")}


def api_pool_delete(body):
    """单曲删除：把这首歌从歌曲池删掉（直接删本地文件；同步时不会再抽到它）。"""
    key = str((body or {}).get("key") or "").strip()
    if not key:
        return {"ok": False, "error": "缺少歌曲标识"}
    with JOB_LOCK:
        if JOB.get("running"):
            msg = "正在执行「%s」，等它跑完再删" % (JOB.get("name") or "后台任务")
            _plog_write("操作", "拒绝删除 1 首 %s：%s" % (key, msg))
            return {"ok": False, "error": msg}
    cfg, gr, dirs, primary, runner, prefs, provider = _ctx()
    if not primary:
        return {"ok": False, "error": "还没找到 music 目录：先点一次「一键安装 / 更新」"}
    S.set_state_dir(primary)
    try:
        st = S.load_state()
    except Exception as e:
        return {"ok": False, "error": "读取歌曲池状态失败：%s" % HE.human_err(e)}
    # 先对账（清幽灵记录、补登记磁盘文件），避免删到幽灵记录 / 找不到文件
    try:
        S.prune_missing_tracks(st, primary)
        S.adopt_existing_files(st, primary)
    except Exception:
        pass
    tracks = st.get("tracks") or {}
    it = tracks.get(key)
    if not it:
        _plog_write("操作", "删除失败：%s 不在歌曲池里（可能刚被同步删掉了）" % key)
        return {"ok": False, "error": "这首歌不在歌曲池里（可能刚被同步删掉了）"}
    title = str(it.get("title") or "").strip() or os.path.splitext(str(it.get("file") or ""))[0]
    log = _OpLog()
    n = S.remove_tracks(st, [key], dirs, log)
    if not n:
        _plog_write("操作", "删除失败（文件记录异常）：%s" % key)
        return {"ok": False, "error": "删除失败（文件记录异常）"}
    try:
        S.save_state(st)
    except Exception as e:
        return {"ok": False, "error": "保存歌曲池状态失败：%s" % HE.human_err(e)}
    log.info("面板删除：%s (%s)", title, key)
    oplog("已删除 1 首：%s" % title)
    return {"ok": True, "removed": n, "key": key, "title": title}


def api_pool_delete_batch(body):
    """批量删除：一次把多首歌从歌曲池删掉（直接删本地文件；单次读写状态）。"""
    keys = (body or {}).get("keys")
    if not isinstance(keys, list):
        return {"ok": False, "error": "缺少歌曲列表"}
    keys = [str(k).strip() for k in keys if str(k).strip()]
    if not keys:
        return {"ok": False, "error": "没有选中任何歌曲"}
    if len(keys) > 1000:
        return {"ok": False, "error": "一次最多删除 1000 首"}
    with JOB_LOCK:
        if JOB.get("running"):
            msg = "正在执行「%s」，等它跑完再删" % (JOB.get("name") or "后台任务")
            _plog_write("操作", "拒绝批量删除 %d 首：%s" % (len(keys), msg))
            return {"ok": False, "error": msg}
    cfg, gr, dirs, primary, runner, prefs, provider = _ctx()
    if not primary:
        return {"ok": False, "error": "还没找到 music 目录：先点一次「一键安装 / 更新」"}
    S.set_state_dir(primary)
    try:
        st = S.load_state()
    except Exception as e:
        return {"ok": False, "error": "读取歌曲池状态失败：%s" % HE.human_err(e)}
    try:
        S.prune_missing_tracks(st, primary)
        S.adopt_existing_files(st, primary)
    except Exception:
        pass
    tracks = st.get("tracks") or {}
    valid = [k for k in keys if k in tracks]
    if not valid:
        _plog_write("操作", "批量删除失败：选中的 %d 首都不在歌曲池里" % len(keys))
        return {"ok": False, "error": "选中的歌都不在歌曲池里（可能刚被同步删掉了）"}
    names = []
    for k in valid[:6]:
        it = tracks.get(k) or {}
        nm = str(it.get("title") or "").strip() or os.path.splitext(str(it.get("file") or ""))[0]
        ar = str(it.get("artists") or "").strip()
        names.append(nm + (" - " + ar if ar else ""))
    log = _OpLog()
    n = S.remove_tracks(st, valid, dirs, log)
    if not n:
        return {"ok": False, "error": "删除失败（文件记录异常）"}
    try:
        S.save_state(st)
    except Exception as e:
        return {"ok": False, "error": "保存歌曲池状态失败：%s" % HE.human_err(e)}
    log.info("面板批量删除：%d 首 (%s)", n, ", ".join(valid[:20]))
    more = (" 等 %d 首" % n) if n > len(names) else ""
    oplog("已删除 %d 首：%s%s" % (n, "、".join(names), more))
    return {"ok": True, "removed": n, "count": len(valid), "skipped": len(keys) - len(valid)}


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
        # 本地服务加固：禁止浏览器把响应猜成别的类型 / 不把面板地址带给外站 / 不允许被外站 iframe 嵌套
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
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
        # 常量时间比较（别用 == ：逐字节比较会泄露前缀匹配长度）
        return hmac.compare_digest(self.headers.get("X-NR-Token", "") or "", TOKEN)

    def _host_ok(self):
        """只接受本机 Host（127.0.0.1:<端口> / localhost:<端口> / [::1]:<端口>）。

        防 DNS rebinding：恶意网页把自己的域名解析到 127.0.0.1 后，浏览器发来的 Host 是恶意域名，
        这里直接拒掉；面板只监听 127.0.0.1，所以合法访问的 Host 一定带本机名和端口。
        """
        host = (self.headers.get("Host") or "").strip().lower()
        if not host:
            return False
        try:
            port = str(self.server.server_address[1])
        except Exception:
            return False
        names = ("127.0.0.1", "localhost", "[::1]")
        if host in tuple("%s:%s" % (n, port) for n in names):
            return True
        return port == "80" and host in names

    # ---- GET ----
    def do_GET(self):
        u = urlparse(self.path)
        path = u.path
        qs = parse_qs(u.query)
        if not self._host_ok():
            self._json({"error": "面板只接受本机访问，请在本机直接打开面板"}, 403)
            return
        try:
            if path == "/" or path == "/index.html":
                page = (HTML.replace("__TOKEN__", TOKEN).replace("__VERSION__", VERSION)
                        .replace("__UI_JSON__", ui_json_for_html()))
                self._send(200, page, "text/html; charset=utf-8")
                return
            if path == "/api/ping":
                self._json({"ok": True, "app": "nr-panel", "version": VERSION})
                return
            if path == "/api/show":
                # 双击 bat 第二次 / 托盘唤起：把已在运行的窗口叫到前台（浏览器模式下返回 desktop=False）
                w = DESKTOP.get("win")
                if w is not None:
                    _show_desktop_window()
                self._json({"ok": True, "desktop": w is not None})
                return
            # 除首页 / ping / show 外，所有接口都要带 X-NR-Token（前端 api() 每个请求都带）。
            # 首页必须免 token：token 本身就写在页面里；ping / show 是启动器判「面板已在运行」用的。
            if path.startswith("/api/") and not self._check_token():
                self._json({"error": "安全校验没通过，请刷新面板页面后再试"}, 403)
                return
            if path == "/api/update/status":
                self._json(api_update_status())
                return
            if path == "/api/state":
                self._json(api_state())
                return
            if path == "/api/overview":
                self._json(api_overview())
                return
            if path == "/api/login/state":
                self._json(login_state())
                return
            if path == "/api/playlists":
                self._json(api_playlists((qs.get("provider") or [""])[0] or None))
                return
            if path == "/api/playlist_songs":
                pid = (qs.get("pid") or [""])[0]
                self._json(api_playlist_songs(pid, (qs.get("provider") or [""])[0] or None))
                return
            if path == "/api/pool_songs":
                self._json(api_pool_songs())
                return
            if path == "/api/lyrics-info":
                self._json(_lyrics_info())
                return
            if path == "/api/lyrics-missing":
                self._json(_lyrics_missing())
                return
            if path == "/api/client-cookie":
                self._json(client_cookie_status())
                return
            if path == "/api/detail":
                self._json(api_detail((qs.get("kind") or [""])[0]))
                return
            if path == "/api/job":
                try:
                    since = int((qs.get("since") or ["0"])[0])
                except Exception:
                    since = 0
                snap = job_snapshot(max(0, since))
                snap["ops"] = oplog_snapshot()
                self._json(snap)
                return
            if path == "/api/changelog":
                self._json({"version": VERSION, "text": _changelog_text() or _ext_notes_text(VERSION)})
                return
            if path == "/api/apps":
                self._json(api_apps_list())
                return
            if path == "/api/log":
                name = (qs.get("name") or ["sync_radio.log"])[0]
                try:
                    self._json({"name": name, "text": tail_log(name)})
                except ValueError as e:
                    self._json({"error": str(e)}, 400)
                return
            self._json({"error": "面板没有这个接口（可能版本不一致，重启面板后再试）"}, 404)
        except Exception as e:
            self._json({"error": "面板内部出错了：%s（重试一次；还不行请导出日志）" % HE.human_err(e)}, 500)

    # ---- POST ----
    def do_POST(self):
        u = urlparse(self.path)
        path = u.path
        if not self._host_ok():
            self._json({"error": "面板只接受本机访问，请在本机直接打开面板"}, 403)
            return
        if not self._check_token():
            self._json({"error": "安全校验没通过，请刷新面板页面后再试"}, 403)
            return
        body = self._body()
        try:
            if path == "/api/settings":
                changed = _save_settings(provider=body.get("provider"), quality=body.get("quality"),
                                         pool_tracks=body.get("pool_tracks"))
                self._json({"ok": True, "changed": changed})
                return
            if path == "/api/playlists":
                # 带 provider = 在「歌单来源」里切了音源：保存这份歌单并把它设为当前音源（同步按当前音源走）
                changed = _save_settings(provider=(body.get("provider") or None),
                                         playlists=body.get("playlists"))
                self._json({"ok": True, "changed": changed})
                return
            if path == "/api/ui":
                ui = save_ui(body)
                self._json({"ok": True, "ui": ui})
                return
            if path == "/api/pool/delete":
                r = api_pool_delete(body)
                self._json(r, 200 if r.get("ok") else 400)
                return
            if path == "/api/pool/delete_batch":
                r = api_pool_delete_batch(body)
                self._json(r, 200 if r.get("ok") else 400)
                return
            if path == "/api/login/start":
                ok, err = login_start(body.get("provider") or "", body.get("mode") or "")
                self._json({"ok": ok, "error": err}, 200 if ok else 409)
                return
            if path == "/api/login/cancel":
                login_cancel()
                self._json({"ok": True})
                return
            if path == "/api/login/client":
                ok, r = login_client_cookie(body.get("provider") or "netease")
                if ok:
                    self._json({"ok": True, "account": r.get("account")})
                else:
                    self._json({"error": r}, 400)
                return
            if path == "/api/account/logout":
                p = body.get("provider")
                if not is_valid_provider(p):
                    self._json({"error": "不支持这个音源，请重新选择"}, 400)
                    return
                A.clear_account(normalize_provider(p))
                oplog("已退出登录：%s" % provider_name(normalize_provider(p)))
                self._json({"ok": True})
                return
            if path == "/api/job/clear":
                self._json({"ok": clear_job_lines()})
                return
            if path == "/api/log/export":
                r = api_log_export(body)
                self._json(r, 200 if r.get("ok") else 500)
                return
            if path == "/api/lyrics/manual":
                r = api_save_manual_lyrics(body)
                self._json(r, 200 if r.get("ok") else 400)
                return
            if path == "/api/dev/cleanup":
                r = api_dev_cleanup(body)
                self._json(r, 200 if r.get("ok") else 409)
                return
            if path == "/api/cleanup":
                r = api_cleanup(body)
                self._json(r, 200 if r.get("ok") else 409)
                return
            if path == "/api/clientlog":
                api_clientlog(body)
                self._json({"ok": True})
                return
            if path == "/api/job/start":
                action = str(body.get("action") or "")
                try:
                    name, steps = build_job(action, body.get("params") or {})
                except ValueError as e:
                    _plog_write("任务", "启动被拒（参数不对）：%s → %s" % (str(action or "")[:40], HE.human_err(e)))
                    self._json({"error": str(e), "code": "bad_request"}, 400)
                    return
                ok, err, jid = start_job(name, steps)
                self._json({"ok": ok, "error": err, "id": jid, "name": name,
                            "code": "" if ok else "busy"}, 200 if ok else 409)
                return
            if path == "/api/open":
                ok, err = open_folder(str(body.get("which") or ""))
                self._json({"ok": ok, "error": err}, 200 if ok else 400)
                return
            if path == "/api/open_url":
                ok, err = open_ext_url(body.get("key"))
                self._json({"ok": ok, "error": err}, 200 if ok else 400)
                return
            if path == "/api/apps/save":
                self._json(api_app_save(body))
                return
            if path == "/api/apps/delete":
                self._json(api_app_delete(body))
                return
            if path == "/api/apps/launch":
                r = api_app_launch(body)
                self._json(r, 200 if r.get("ok") else 400)
                return
            if path == "/api/update/check":
                self._json(update_check_async())
                return
            if path == "/api/update/install":
                r = update_install_async(body)
                self._json(r, 200 if r.get("ok") else 409)
                return
            self._json({"error": "面板没有这个接口（可能版本不一致，重启面板后再试）"}, 404)
        except ValueError as e:
            self._json({"error": str(e)}, 400)
        except Exception as e:
            self._json({"error": "面板内部出错了：%s（重试一次；还不行请导出日志）" % HE.human_err(e)}, 500)


# ---------------------------------------------------------------------- 页面
HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<meta name="color-scheme" content="light dark">
<title>GTA6云电台</title>
<style>
/* ======================================================================
   设计语言：全面对齐 Foundation Sunshine（Material 3 Expressive）
   · 浅色：淡紫蓝极光底 + 圆角左上角浅色内容面板 + 白色大圆角卡 + 粉/蓝/紫 tinted 卡
   · 深色：默认跟随系统，左下角按钮可手动切换并记住选择（服务端 panel_ui.json，跨重启生效）
   · 动效：spring 曲线 / 页面进入 / 卡片逐个弹出 / 按下胶囊形变 / 分段选中 pop
   ====================================================================== */
:root{
  color-scheme: light dark;
  --font:"Segoe UI Variable Text","Segoe UI","Microsoft YaHei UI","Microsoft YaHei",system-ui,-apple-system,"PingFang SC",sans-serif;
  --font-num:"Segoe UI Variable Display","Segoe UI","Microsoft YaHei UI",sans-serif;
  --font-mono:ui-monospace,"Cascadia Code","SFMono-Regular",Consolas,monospace;
  --text:#1e2a4a; --text-2:#49537a; --muted:#6f7396; --faint:#9a9cc0;
  --panel:rgba(247,244,255,.74); --panel-line:rgba(255,255,255,.66);
  --card:rgba(255,255,255,.80); --card-2:rgba(255,255,255,.55); --card-solid:#fbf9ff;
  --line:rgba(88,92,150,.12); --line2:rgba(88,92,150,.22);
  --primary:#3f4fe6; --primary-2:#5563ff; --on-primary:#ffffff;
  --primary-soft:#dcd8fc; --on-primary-soft:#1b1c58; --primary-tint:rgba(63,79,230,.10);
  --pink:#f6d6e6; --pink-2:#fde8f2; --on-pink:#5a2140;
  --blue:#d5e0ff; --blue-2:#e7edff; --on-blue:#1c2c6b;
  --purple:#e6deff; --on-purple:#2b1f5e;
  --amber:#fbecc8; --on-amber:#6b4a00;
  --danger:#c0353b; --danger-soft:#fde8e8;
  --ok:#0f8a54; --ok-soft:#dcf5e9; --warn:#9a6a00;
  --mint:#c9f0df; --mint-2:#e3f8ef; --on-mint:#12452f;
  --netease:#e23b3b; --qq:#1fae6b; --kugou:#2b7fff; --local:#c9971c;
  --inverse-surface:#1d2138; --inverse-on-surface:#f2f0ff;
  --shadow:0 16px 40px rgba(62,70,140,.10),0 2px 6px rgba(62,70,140,.05);
  --shadow-sm:0 4px 14px rgba(62,70,140,.07);
  --r-xl:28px; --r-lg:22px; --r-md:16px; --r-sm:12px;
  --m-spring-fast-spatial:linear(0, 0.0193, 0.0709, 0.1457, 0.2359, 0.3348, 0.4369, 0.5376, 0.6335, 0.7221, 0.8017, 0.8713, 0.9305, 0.9794, 1.0184, 1.0482, 1.0697, 1.0839, 1.0919, 1.0947, 1.0934, 1.089, 1.0821, 1.0738, 1.0645, 1.0548, 1.0452, 1.0361, 1.0275, 1.0199, 1.0131, 1.0074, 1.0026, 0.9988, 0.9958, 0.9937, 0.9922, 0.9914, 0.991, 0.9911, 0.9915, 0.9921, 0.9929, 0.9938, 0.9947, 0.9956, 0.9965, 0.9973, 1);
  --m-spring-fast-spatial-duration:348ms;
  --m-spring-default-spatial:linear(0, 0.0128, 0.0468, 0.0961, 0.1561, 0.2226, 0.2925, 0.3634, 0.4332, 0.5005, 0.5642, 0.6237, 0.6784, 0.7281, 0.7728, 0.8126, 0.8477, 0.8782, 0.9045, 0.927, 0.946, 0.9619, 0.975, 0.9856, 0.9941, 1.0007, 1.0057, 1.0095, 1.0121, 1.0138, 1.0148, 1.0151, 1.0151, 1.0146, 1.0139, 1.0131, 1.0121, 1.011, 1.01, 1.0089, 1.0079, 1.0069, 1.006, 1.0051, 1.0043, 1.0036, 1.003, 1.0025, 1);
  --m-spring-default-spatial-duration:412ms;
  --m-spring-slow-spatial:linear(0, 0.0128, 0.0468, 0.0962, 0.1561, 0.2226, 0.2926, 0.3635, 0.4333, 0.5006, 0.5643, 0.6238, 0.6785, 0.7282, 0.7729, 0.8127, 0.8477, 0.8783, 0.9046, 0.9271, 0.9461, 0.962, 0.975, 0.9856, 0.9941, 1.0007, 1.0058, 1.0095, 1.0121, 1.0138, 1.0148, 1.0151, 1.0151, 1.0146, 1.0139, 1.0131, 1.0121, 1.011, 1.01, 1.0089, 1.0079, 1.0069, 1.006, 1.0051, 1.0043, 1.0036, 1.003, 1.0025, 1);
  --m-spring-slow-spatial-duration:568ms;
  --m-spring-fast-effects:linear(0, 0.014, 0.0498, 0.1, 0.1589, 0.2224, 0.2875, 0.352, 0.4143, 0.4735, 0.5289, 0.5802, 0.6272, 0.6701, 0.7088, 0.7437, 0.7749, 0.8028, 0.8275, 0.8494, 0.8687, 0.8858, 0.9007, 0.9138, 0.9253, 0.9353, 0.9441, 0.9517, 0.9583, 0.964, 0.969, 0.9733, 0.977, 0.9802, 0.983, 0.9854, 0.9875, 0.9893, 0.9908, 0.9921, 0.9933, 0.9942, 0.9951, 0.9958, 0.9964, 0.9969, 0.9974, 0.9977, 1);
  --m-spring-fast-effects-duration:138ms;
  --m-spring-default-effects:linear(0, 0.0139, 0.0495, 0.0994, 0.1581, 0.2214, 0.2863, 0.3506, 0.4128, 0.4718, 0.5272, 0.5784, 0.6255, 0.6684, 0.7072, 0.7421, 0.7734, 0.8013, 0.8262, 0.8482, 0.8676, 0.8847, 0.8998, 0.913, 0.9245, 0.9346, 0.9434, 0.9511, 0.9577, 0.9635, 0.9686, 0.9729, 0.9767, 0.9799, 0.9827, 0.9852, 0.9873, 0.9891, 0.9906, 0.992, 0.9931, 0.9941, 0.995, 0.9957, 0.9963, 0.9968, 0.9973, 0.9977, 1);
  --m-spring-default-effects-duration:212ms;
  --m-spring-slow-effects:linear(0, 0.0139, 0.0496, 0.0995, 0.1583, 0.2216, 0.2865, 0.3509, 0.4131, 0.4722, 0.5275, 0.5788, 0.6258, 0.6687, 0.7075, 0.7424, 0.7737, 0.8016, 0.8264, 0.8484, 0.8678, 0.8849, 0.8999, 0.9131, 0.9247, 0.9347, 0.9435, 0.9512, 0.9578, 0.9636, 0.9686, 0.973, 0.9767, 0.98, 0.9828, 0.9852, 0.9873, 0.9891, 0.9907, 0.992, 0.9931, 0.9941, 0.995, 0.9957, 0.9963, 0.9969, 0.9973, 0.9977, 1);
  --m-spring-slow-effects-duration:300ms;
}
@supports not (transition-timing-function: linear(0, 1)){
  :root{
    --m-spring-fast-spatial:cubic-bezier(0.356,0.994,0.001,1.181);
    --m-spring-default-spatial:cubic-bezier(0.245,0.261,0.071,1.216);
    --m-spring-slow-spatial:cubic-bezier(0.245,0.261,0.071,1.216);
    --m-spring-fast-effects:cubic-bezier(0.35,0.603,0.048,0.931);
    --m-spring-default-effects:cubic-bezier(0.35,0.6,0.05,0.934);
    --m-spring-slow-effects:cubic-bezier(0.35,0.6,0.05,0.936);
  }
}
:root[data-theme="dark"]{
    color-scheme:dark;
    --text:#e9e6fb; --text-2:#c3c0dd; --muted:#9d9ab8; --faint:#7c7a99;
    --panel:rgba(27,26,42,.80); --panel-line:rgba(255,255,255,.07);
    --card:rgba(36,35,54,.86); --card-2:rgba(46,45,70,.66); --card-solid:#242336;
    --line:rgba(255,255,255,.08); --line2:rgba(255,255,255,.16);
    --primary:#b9bfff; --primary-2:#cfd3ff; --on-primary:#1a2178;
    --primary-soft:#343560; --on-primary-soft:#dfe0ff; --primary-tint:rgba(185,191,255,.12);
    --pink:#3b2937; --pink-2:#483241; --on-pink:#ffd9ea;
    --blue:#232a4d; --blue-2:#2b335d; --on-blue:#dfe6ff;
    --purple:#2e2848; --on-purple:#e6dcff;
    --amber:#3d3320; --on-amber:#ffe1a6;
    --danger:#ff8a80; --danger-soft:#3a2224;
    --ok:#7fe0b0; --ok-soft:#1d3a2e; --warn:#ffcf70;
    --mint:#1e3a31; --mint-2:#254940; --on-mint:#d6f7e7;
    --netease:#ff7b72; --qq:#5fd39b; --kugou:#7fb2ff; --local:#ffcf70;
    --inverse-surface:#e9e6fb; --inverse-on-surface:#1b1c2e;
    --shadow:0 18px 44px rgba(0,0,0,.36),0 2px 6px rgba(0,0,0,.25);
    --shadow-sm:0 4px 14px rgba(0,0,0,.24);
}
*{box-sizing:border-box}
html,body{height:100%}
body{margin:0;background:#e6e0f8;color:var(--text);font:400 14px/1.55 var(--font);overflow:hidden;
  -webkit-font-smoothing:antialiased;text-rendering:optimizeLegibility}
button,input,select,textarea{font-family:inherit}
::selection{background:rgba(63,79,230,.20)}
:root[data-theme="dark"] body{background:#14131f}
/* ---------- 极光壁纸 ---------- */
.aurora{position:fixed;inset:0;z-index:0;pointer-events:none;
  background:
    radial-gradient(900px 620px at 6% -12%, rgba(150,142,255,.58), transparent 62%),
    radial-gradient(760px 540px at 97% -4%, rgba(255,188,212,.46), transparent 60%),
    radial-gradient(860px 620px at 72% 112%, rgba(148,178,255,.48), transparent 62%),
    linear-gradient(135deg,#e9e3fb 0%,#f1ebfd 46%,#e6e9fb 100%)}
@media (prefers-color-scheme: dark){
  /* 仅在「跟随系统」（没有 data-theme）时生效；手动切过主题后由 :root[data-theme] 接管 */
  :root:not([data-theme]) .aurora{background:
    radial-gradient(900px 620px at 6% -12%, rgba(92,78,180,.40), transparent 62%),
    radial-gradient(760px 540px at 97% -4%, rgba(150,80,130,.26), transparent 60%),
    radial-gradient(860px 620px at 72% 112%, rgba(60,90,190,.30), transparent 62%),
    linear-gradient(135deg,#151426 0%,#1a1729 50%,#141625 100%)}
}
:root[data-theme="dark"] .aurora{background:
  radial-gradient(900px 620px at 6% -12%, rgba(92,78,180,.40), transparent 62%),
  radial-gradient(760px 540px at 97% -4%, rgba(150,80,130,.26), transparent 60%),
  radial-gradient(860px 620px at 72% 112%, rgba(60,90,190,.30), transparent 62%),
  linear-gradient(135deg,#151426 0%,#1a1729 50%,#141625 100%)}
:root:not([data-theme]) body{background:#e6e0f8}
@media (prefers-color-scheme: dark){ :root:not([data-theme]) body{background:#14131f} }
.app{position:relative;z-index:1;display:flex;flex-direction:column;height:100vh}
/* ---------- 顶栏 caption ---------- */
.caption{position:relative;z-index:40;display:flex;align-items:center;gap:10px;height:52px;padding:0 8px 0 16px;flex-shrink:0;user-select:none;
  background:color-mix(in srgb, var(--panel) 55%, transparent);
  backdrop-filter:blur(18px) saturate(1.2);-webkit-backdrop-filter:blur(18px) saturate(1.2)}
.cap-left{display:flex;align-items:center;gap:9px;min-width:0}
.logo{width:28px;height:28px;border-radius:9px;flex-shrink:0;display:grid;place-items:center;
  background:linear-gradient(140deg,#5a6bff 0%,#7a63ff 55%,#9a6bff 100%);box-shadow:0 4px 12px rgba(90,107,255,.36)}
.logo svg{width:16px;height:16px}
.app-name{font-size:14.5px;font-weight:600;letter-spacing:.1px;white-space:nowrap}
.ver{font-size:11px;color:var(--muted);font-weight:500;border:1px solid var(--line2);border-radius:999px;padding:1px 7px;white-space:nowrap}
/* 顶栏版本号旁的更新小部件（自动检查 / 一键更新） */
.upd-wrap{position:relative}
.upd-chip{display:inline-flex;align-items:center;gap:5px;height:24px;padding:0 9px;border-radius:999px;border:1px solid var(--line2);
  background:var(--card-2);color:var(--text-2);font:500 11.5px/1 var(--font);cursor:pointer;white-space:nowrap;
  transition:background .15s,border-color .15s,color .15s}
.upd-chip:hover{background:var(--card)}
.upd-chip svg{width:12px;height:12px;flex:none}
.upd-chip.spin svg{animation:upd-spin 1s linear infinite}
.upd-chip.new{color:var(--primary);border-color:color-mix(in srgb, var(--primary) 45%, transparent);background:var(--primary-tint);font-weight:600}
.upd-chip.err{color:var(--danger)}
@keyframes upd-spin{to{transform:rotate(360deg)}}
.upd-drop{position:absolute;left:-8px;top:32px;width:min(320px,86vw);padding:12px 14px;border-radius:18px;background:var(--card-solid);
  border:1px solid var(--line);box-shadow:var(--shadow);z-index:85;display:none;text-align:left}
.upd-drop.on{display:block;animation:m-pop-in .18s var(--m-spring-default-spatial) both}
.upd-drop .ud-t{font-size:13px;font-weight:600;color:var(--text)}
.upd-drop .ud-s{font-size:12px;color:var(--muted);line-height:1.65;margin-top:5px;white-space:pre-line;max-height:150px;overflow:auto}
.upd-drop .ud-err{color:var(--danger)}
.upd-drop .ud-row{display:flex;gap:8px;justify-content:flex-end;margin-top:10px;flex-wrap:wrap}
.upd-bar{height:6px;border-radius:999px;background:var(--line);overflow:hidden;margin-top:9px}
.upd-bar i{display:block;height:100%;width:0;background:var(--primary);transition:width .2s}
/* 斜切徽章：GitHub 项目仓库 */
.ver-badges{display:flex;align-items:center;gap:7px;margin-left:3px}
.badge{position:relative;display:inline-flex;align-items:center;height:24px;padding:0 10px;border:0;border-radius:6px;
  transform:skewX(-12deg);cursor:pointer;font:600 11px/1 var(--font);white-space:nowrap;overflow:hidden;
  box-shadow:0 2px 6px rgba(62,70,140,.16);transition:transform .15s,box-shadow .15s,filter .15s}
.badge:hover{transform:skewX(-12deg) translateY(-1px);box-shadow:0 4px 12px rgba(62,70,140,.24)}
.badge:active{transform:skewX(-12deg) scale(.97)}
.badge > span{display:inline-flex;align-items:center;gap:5px;transform:skewX(12deg)}
.badge svg{width:13px;height:13px;flex:none}
.badge.gh{background:linear-gradient(135deg,#6c4cf5 0%,#8a5cff 100%);color:#fff}
.cap-drag{flex:1;height:40px;min-width:14px}
.cap-search{position:relative;flex:0 1 340px;min-width:170px}
.cap-search input[type=text]{width:100%;height:38px;border-radius:19px;border:1px solid var(--panel-line);
  background:var(--card-2);padding:0 60px 0 38px;font-size:13px;color:var(--text);outline:none;
  box-shadow:0 2px 10px rgba(62,70,140,.05);transition:box-shadow .18s,border-color .18s,background .18s}
.cap-search input[type=text]::placeholder{color:var(--faint)}
.cap-search input[type=text]:focus{background:var(--card);border-color:color-mix(in srgb, var(--primary) 55%, transparent);box-shadow:0 0 0 3px var(--primary-tint)}
.cap-search .s-ico{position:absolute;left:13px;top:50%;transform:translateY(-50%);width:15px;height:15px;color:var(--faint);pointer-events:none}
.cap-search .kbd{position:absolute;right:11px;top:50%;transform:translateY(-50%);font-size:10.5px;color:var(--faint);
  border:1px solid var(--line2);border-radius:7px;padding:1px 5px;pointer-events:none;background:var(--card-2)}
.search-drop{position:absolute;left:0;right:0;top:44px;background:var(--card-solid);backdrop-filter:blur(20px);
  border-radius:20px;box-shadow:0 18px 44px rgba(30,40,110,.20);border:1px solid var(--panel-line);
  padding:6px;display:none;z-index:40;max-height:300px;overflow:auto;animation:m-pop-in 220ms var(--m-spring-default-spatial) backwards}
.search-drop.on{display:block}
.search-drop button{display:flex;width:100%;align-items:center;gap:8px;border:0;background:transparent;text-align:left;
  padding:9px 12px;border-radius:14px;font-size:13px;cursor:pointer;color:var(--text);font-family:inherit}
.search-drop button:hover,.search-drop button.act{background:var(--primary-soft);color:var(--on-primary-soft)}
.search-drop .sd-tag{margin-left:auto;font-size:11px;color:var(--muted)}
.cap-right{display:flex;align-items:center;gap:6px}
.status-chip{display:inline-flex;align-items:center;gap:6px;font-size:12.5px;font-weight:500;height:34px;padding:0 12px;border-radius:17px;
  background:var(--card-2);color:var(--text-2);border:1px solid var(--panel-line);white-space:nowrap;transition:background .15s}
.status-chip .dot{width:8px;height:8px;border-radius:50%;background:var(--primary);flex:none}
.status-chip.p-netease .dot{background:var(--netease)} .status-chip.p-qq .dot{background:var(--qq)} .status-chip.p-kugou .dot{background:var(--kugou)}
.status-chip.p-netease{color:var(--netease)} .status-chip.p-qq{color:var(--qq)} .status-chip.p-kugou{color:var(--kugou)}
.status-chip.off{color:var(--muted)}
.cap-prov{position:relative}
button.status-chip{cursor:pointer;font-family:inherit;transition:background .15s,border-color .15s}
button.status-chip:hover{background:var(--card);border-color:var(--line2)}
.status-chip .caret{width:11px;height:11px;flex:none;opacity:.75;margin-left:-1px}
.prov-drop{position:absolute;right:0;top:40px;min-width:248px;padding:6px;border-radius:16px;background:var(--card-solid);
  border:1px solid var(--line);box-shadow:var(--shadow);z-index:80;display:none}
.prov-drop.on{display:block;animation:m-pop-in .18s var(--m-spring-default-spatial) both}
.prov-drop .pitem{display:flex;align-items:center;gap:9px;width:100%;padding:8px 10px;border:0;border-radius:11px;background:transparent;
  color:var(--text);font:500 13px/1.3 var(--font);cursor:pointer;text-align:left}
.prov-drop .pitem:hover{background:var(--card-2)}
.prov-drop .pitem .dot{width:8px;height:8px;border-radius:50%;flex:none;background:var(--primary)}
.prov-drop .pitem.p-netease .dot{background:var(--netease)} .prov-drop .pitem.p-qq .dot{background:var(--qq)} .prov-drop .pitem.p-kugou .dot{background:var(--kugou)}
.prov-drop .pitem .pn{font-weight:600;white-space:nowrap}
.prov-drop .pitem .ps{margin-left:auto;font-size:11.5px;color:var(--muted);max-width:120px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.prov-drop .pitem .ps.ok{color:var(--ok)}
.prov-drop .pitem .tick{width:14px;height:14px;flex:none;color:var(--primary)}
.prov-drop .psep{height:1px;background:var(--line);margin:5px 4px}
.prov-drop .pmanage{display:block;width:100%;padding:7px 10px;border:0;border-radius:10px;background:transparent;color:var(--primary);
  font:500 12.5px/1.3 var(--font);cursor:pointer;text-align:left}
.prov-drop .pmanage:hover{background:var(--primary-tint)}
.win-ctl{display:none;align-items:center;gap:2px;margin-left:6px}
body.desktop .win-ctl{display:flex}
.wbtn{width:38px;height:32px;border:0;background:transparent;border-radius:16px;display:grid;place-items:center;color:var(--text-2);cursor:pointer;
  transition:background-color var(--m-spring-default-effects-duration) var(--m-spring-default-effects),border-radius var(--m-spring-fast-spatial-duration) var(--m-spring-fast-spatial),color .15s}
.wbtn:hover{background:color-mix(in srgb, var(--text) 8%, transparent)}
.wbtn:active{border-radius:11px}
.wbtn.close:hover{background:#e5484d;color:#fff}
.wbtn svg{width:13px;height:13px}
/* ---------- 主体：左侧导航栏 + 圆角内容面板 ---------- */
.body{display:flex;flex:1;min-height:0;position:relative}
.rail{width:196px;flex-shrink:0;display:flex;flex-direction:column;padding:12px 12px 12px 14px;min-height:0}
.rail-nav{display:flex;flex-direction:column;gap:6px}
.nav-item{display:flex;align-items:center;gap:12px;height:46px;padding:0 16px;border:0;border-radius:23px;background:transparent;
  color:var(--text-2);font:500 14px/1 var(--font);cursor:pointer;text-align:left;
  transition:background-color var(--m-spring-default-effects-duration) var(--m-spring-default-effects),
    border-radius var(--m-spring-fast-spatial-duration) var(--m-spring-fast-spatial),color var(--m-spring-default-effects-duration) var(--m-spring-default-effects)}
.nav-item svg{width:20px;height:20px;flex:none}
.nav-item:hover{background:color-mix(in srgb, var(--card) 62%, transparent)}
.nav-item:active{border-radius:16px}
.nav-item.on{background:var(--primary-soft);color:var(--on-primary-soft);font-weight:600}
.nav-item.on svg{color:var(--primary)}
.rail-foot{margin-top:auto;display:flex;align-items:center;gap:4px;padding:12px 6px 2px;border-top:1px solid var(--line)}
.rail-ico{width:38px;height:38px;border-radius:19px;border:0;background:transparent;color:var(--text-2);display:grid;place-items:center;cursor:pointer;
  transition:background-color var(--m-spring-default-effects-duration) var(--m-spring-default-effects),border-radius var(--m-spring-fast-spatial-duration) var(--m-spring-fast-spatial)}
.rail-ico:hover{background:color-mix(in srgb, var(--card) 62%, transparent)}
.rail-ico:active{border-radius:13px}
.rail-ico.on{background:var(--primary-soft);color:var(--on-primary-soft)}
.rail-ico svg{width:19px;height:19px}
.main{flex:1;min-width:0;margin:0;background:var(--panel);backdrop-filter:blur(26px) saturate(1.25);-webkit-backdrop-filter:blur(26px) saturate(1.25);
  border-top-left-radius:28px;border-top:1px solid var(--panel-line);border-left:1px solid var(--panel-line);
  overflow-y:auto;padding:20px 30px 28px 30px;position:relative}
/* 全站隐藏滚动条（滚轮 / 触控板照常滚）：不再出现一根根「进度条」 */
*{scrollbar-width:none;-ms-overflow-style:none}
*::-webkit-scrollbar{display:none;width:0;height:0}
/* 歌曲池：页面本身不滚，整页只留「歌曲列表」一个滚动区（避免页面 + 列表两条滚动条） */
.main.pool-lock{overflow:hidden;display:flex;flex-direction:column}
.main.pool-lock #tab-pool{flex:1;min-height:0;display:flex;flex-direction:column}
.main.pool-lock #tab-pool .page-col{flex:1;min-height:0;display:flex;flex-direction:column}
.main.pool-lock #tab-pool .page-col > *{flex:none}
.main.pool-lock #tab-pool .pool-list-card{flex:1;min-height:0;display:flex;flex-direction:column;margin-bottom:12px}
.main.pool-lock #pool-songs-wrap{flex:1;min-height:0;display:flex;flex-direction:column}
.main.pool-lock .songs{flex:1;min-height:100px;max-height:none;overflow-y:auto}
.main.pool-lock #tab-pool .page-head{padding-bottom:8px}
.main.pool-lock #tab-pool .pool-list-card{padding:14px 18px}
/* 任务输出（左侧导航里的独立页面）：页面本身不滚，只让日志区滚动 */
.main.jobs-lock{overflow:hidden;display:flex;flex-direction:column}
.main.jobs-lock #tab-jobs{flex:1;min-height:0;display:flex;flex-direction:column}
.main.jobs-lock #tab-jobs .page-col{flex:1;min-height:0;display:flex;flex-direction:column}
.main.jobs-lock #tab-jobs .page-col > *{flex:none}
.main.jobs-lock #tab-jobs #job-card{flex:1;min-height:0;display:flex;flex-direction:column;margin-bottom:12px}
.main.jobs-lock #tab-jobs #joblog{flex:1;min-height:120px;max-height:none;overflow-y:auto}
.job-head{display:flex;align-items:center;gap:11px;flex:none}
.job-head .gt{font-size:14px;font-weight:600}
.job-head .gs{font-size:12px;color:var(--muted);margin-top:2px}
.jdot{width:9px;height:9px;border-radius:50%;background:var(--faint);flex:none}
.jdot.run{background:var(--primary);animation:jpulse 1.2s ease-in-out infinite}
.jdot.ok{background:var(--ok)}
.jdot.bad{background:var(--danger)}
@keyframes jpulse{0%,100%{opacity:1}50%{opacity:.35}}
.nav-item .nav-dot{margin-left:auto;width:8px;height:8px;border-radius:50%;background:var(--faint);flex:none;display:none}
.nav-item .nav-dot.on{display:block}
.nav-item .nav-dot.run{background:var(--primary);animation:jpulse 1.2s ease-in-out infinite}
.nav-item .nav-dot.ok{background:var(--ok)}
.nav-item .nav-dot.bad{background:var(--danger)}
/* 右下角任务状态提示：自动淡入淡出（不用手动关），点一下跳到任务输出页 */
.jobpill{position:fixed;right:22px;bottom:26px;z-index:72;display:inline-flex;align-items:center;gap:8px;height:38px;padding:0 16px;
  border-radius:19px;border:1px solid var(--line);background:var(--card-solid);color:var(--text);font:500 12.5px/1 var(--font);
  box-shadow:var(--shadow-sm);cursor:pointer;opacity:0;transform:translateY(12px) scale(.96);pointer-events:none;
  transition:opacity .28s ease,transform var(--m-spring-default-spatial-duration,412ms) var(--m-spring-default-spatial,ease),box-shadow .18s}
.jobpill.on{opacity:1;transform:none;pointer-events:auto}
.jobpill:hover{box-shadow:var(--shadow)}
.jobpill .jp-label{font-weight:600}
.jobpill.run .jp-label{color:var(--primary)}
.jobpill.ok .jp-label{color:var(--ok)}
.jobpill.bad .jp-label{color:var(--danger)}
.jobpill .jp-text{color:var(--muted);max-width:52vw;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
/* ---------- 页头 ---------- */
.page-head{padding:0 2px 12px}
.page-head h1{margin:0;font:500 28px/36px var(--font);letter-spacing:.1px;color:var(--text)}
.page-head p{margin:4px 0 0;font-size:13px;color:var(--muted);line-height:1.6;max-width:840px}
.page-head b{color:var(--text);font-weight:600}
.ph-row{display:flex;justify-content:space-between;align-items:flex-start;gap:16px}
.path-chip{font-size:11px;color:var(--muted);background:var(--card-2);border:1px solid var(--line);border-radius:12px;padding:5px 10px;
  max-width:46%;text-align:right;word-break:break-all;line-height:1.5;flex:none;font-family:var(--font-mono)}
/* ---------- 通用卡片 / 文本 ---------- */
.card{background:var(--card);border:1px solid var(--panel-line);border-radius:var(--r-xl);padding:18px 22px;margin-bottom:14px;
  box-shadow:var(--shadow-sm);backdrop-filter:blur(16px) saturate(1.1);-webkit-backdrop-filter:blur(16px) saturate(1.1)}
.card h2{font:600 15px/1.4 var(--font);margin:0 0 4px}
.card .sub{font-size:12.5px;color:var(--muted);margin:0 0 12px;line-height:1.6}
.card h3{font:600 12.5px/1.4 var(--font);margin:14px 0 6px;color:var(--muted)}
.muted{color:var(--muted)} .small{font-size:12px} .faint{color:var(--faint)}
.row{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.spacer{flex:1}
.ok{color:var(--ok)} .bad{color:var(--danger)} .warn{color:var(--warn)}
hr.sep{border:0;border-top:1px solid var(--line);margin:14px 0}
.hide{display:none !important}
/* ---------- 按钮 ---------- */
.btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;height:38px;padding:0 18px;border-radius:19px;
  border:1px solid var(--line2);background:var(--card);color:var(--text);font:500 13px/1 var(--font);cursor:pointer;white-space:nowrap;
  transition:background-color var(--m-spring-default-effects-duration) var(--m-spring-default-effects),
    border-radius var(--m-spring-fast-spatial-duration) var(--m-spring-fast-spatial),
    box-shadow var(--m-spring-default-effects-duration) var(--m-spring-default-effects),filter .15s}
.btn:hover{background:color-mix(in srgb, var(--card) 72%, var(--primary-soft));box-shadow:0 4px 12px rgba(62,70,140,.10)}
.btn:active{border-radius:13px;transform:scale(.99)}
.btn svg{width:16px;height:16px;flex:none}
.btn.primary{background:var(--primary);border-color:transparent;color:var(--on-primary);box-shadow:0 6px 16px rgba(63,79,230,.26);font-weight:600}
.btn.primary:hover{filter:brightness(1.06);background:var(--primary)}
.btn.tonal{background:var(--primary-soft);border-color:transparent;color:var(--on-primary-soft)}
.btn.tonal:hover{filter:brightness(1.03);background:var(--primary-soft)}
.btn.danger{color:var(--danger);border-color:color-mix(in srgb, var(--danger) 30%, transparent);background:var(--danger-soft)}
.btn.danger:hover{filter:brightness(1.02);background:var(--danger-soft)}
.btn.danger.solid{background:var(--danger);color:#fff;border-color:transparent;box-shadow:0 6px 16px rgba(192,53,59,.24)}
.btn.sm{height:32px;padding:0 13px;font-size:12.5px;border-radius:16px}
.btn.xs{height:28px;padding:0 11px;font-size:11.5px;border-radius:14px}
.btn:disabled{opacity:.45;cursor:not-allowed}
.link-btn{border:0;background:transparent;padding:0;color:var(--primary);font:500 12.5px/1.5 var(--font);cursor:pointer;text-align:left;
  text-decoration:underline;text-underline-offset:3px;text-decoration-thickness:1px}
.link-btn:hover{filter:brightness(1.1)}
/* ---------- 圆形图标气泡（Sunshine 的 lead 图标） ---------- */
.ico-bubble{width:40px;height:40px;border-radius:50%;display:grid;place-items:center;flex:none;background:var(--primary-soft);color:var(--on-primary-soft)}
.ico-bubble svg{width:19px;height:19px}
.ico-bubble.sm{width:30px;height:30px}
.ico-bubble.sm svg{width:15px;height:15px}
.ico-bubble.blueb{background:var(--blue);color:var(--on-blue)}
.ico-bubble.pinkb{background:var(--pink);color:var(--on-pink)}
.ico-bubble.mintb{background:var(--ok-soft);color:var(--ok)}
.ico-bubble.dangerb{background:var(--danger-soft);color:var(--danger)}
/* ---------- 概览 Dashboard ---------- */
/* 方案 A：五卡按内容分列宽（歌曲池最宽、当前音源次之、来源分布略宽），不再 12 列等分导致折行 */
.dash{display:grid;grid-template-columns:1.75fr 1.4fr 1fr 1fr 1.15fr;gap:12px;margin-bottom:10px}
.dcard{position:relative;min-width:0;min-height:250px;display:flex;flex-direction:column;padding:20px 22px;
  background:var(--card);border:1px solid var(--panel-line);border-radius:var(--r-xl);box-shadow:var(--shadow-sm);overflow:hidden;
  backdrop-filter:blur(16px) saturate(1.1);-webkit-backdrop-filter:blur(16px) saturate(1.1)}
.dcard.hero{min-height:250px;background:linear-gradient(150deg,var(--blue-2),var(--purple));border-color:transparent;color:var(--on-blue)}
.dcard.pink{background:linear-gradient(150deg,var(--pink-2),var(--pink));border-color:transparent;color:var(--on-pink)}
.dcard.blue{background:linear-gradient(150deg,var(--blue-2),var(--blue));border-color:transparent;color:var(--on-blue)}
/* 非 hero / 来源分布三张统计卡：标题一律顶部对齐（与来源分布标题同一水平线），内容自上而下排列 */
.dcard:not(.hero):not(.blue){justify-content:flex-start}
.dcard.pink .ico-bubble,.dcard.blue .ico-bubble,.dcard.hero .ico-bubble{background:color-mix(in srgb, currentColor 12%, transparent);color:inherit}
.dlabel{display:flex;align-items:center;gap:8px;font:500 12.5px/1.3 var(--font);color:var(--muted)}
.dcard.pink .dlabel,.dcard.blue .dlabel,.dcard.hero .dlabel{color:inherit;opacity:.82}
.dval{font:700 28px/1.25 var(--font-num);margin-top:18px;letter-spacing:-.2px;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
.dval.sm{font-size:18px;margin-top:10px}
.dsub{font-size:12.5px;color:var(--muted);margin-top:6px;line-height:1.5;overflow-wrap:anywhere}
.dcard.pink .dsub,.dcard.blue .dsub,.dcard.hero .dsub{color:inherit;opacity:.82}
.dcard .link-btn{margin-top:auto;padding-top:8px;color:inherit;opacity:.9}
.hero-top{display:flex;align-items:flex-start;justify-content:space-between;gap:10px}
.hero-badge{display:inline-flex;align-items:center;gap:7px;font:500 12.5px/1.3 var(--font);opacity:.92}
.hero-badge .ico-bubble{background:color-mix(in srgb, currentColor 12%, transparent);color:inherit}
.dot-status{width:8px;height:8px;border-radius:50%;background:#1fa971;box-shadow:0 0 0 3px rgba(31,169,113,.20);flex:none}
.dot-status.warn{background:#d99a1c;box-shadow:0 0 0 3px rgba(217,154,28,.20)}
.round-btn{width:44px;height:44px;border-radius:50%;border:0;flex:none;display:grid;place-items:center;cursor:pointer;
  background:var(--primary);color:var(--on-primary);box-shadow:0 8px 18px rgba(63,79,230,.30);
  transition:transform var(--m-spring-fast-spatial-duration) var(--m-spring-fast-spatial),
    border-radius var(--m-spring-fast-spatial-duration) var(--m-spring-fast-spatial),filter .15s}
.round-btn:hover{filter:brightness(1.07);transform:translateY(-1px)}
.round-btn:active{border-radius:16px;transform:none}
.round-btn svg{width:20px;height:20px}
.hero-label{margin-top:12px;font-size:13px;opacity:.75}
.hero-num{font:700 46px/1.08 var(--font-num);letter-spacing:-.8px;margin-top:2px;font-variant-numeric:tabular-nums}
.hero-num small{font-size:15px;font-weight:500;opacity:.72;letter-spacing:0}
.hero-sub{margin-top:6px;font-size:13px;opacity:.86}
.hero-chips{margin-top:auto;padding-top:10px;display:flex;gap:6px;flex-wrap:wrap}
.mini-chip{font-size:11.5px;font-weight:500;padding:4px 10px;border-radius:999px;background:color-mix(in srgb, currentColor 9%, transparent)}
.srcbar{display:flex;height:11px;border-radius:999px;overflow:hidden;background:color-mix(in srgb, currentColor 13%, transparent);margin-top:18px}
.srcbar i{display:block;height:100%;min-width:0}
.srclegend{display:flex;flex-direction:column;gap:2px;margin-top:10px;padding-top:0;font-size:11.5px;line-height:1.45}
.srclegend span{display:flex;align-items:center;gap:5px;white-space:nowrap}
.srclegend b{margin-left:auto;font-weight:600;font-variant-numeric:tabular-nums}
.srclegend i{width:8px;height:8px;border-radius:50%;display:inline-block;flex:none}
/* 当前音源副标：状态胶囊（已登录 / VIP / 未登录 + 去登录） */
.ov-pills{display:flex;align-items:center;flex-wrap:wrap;gap:6px;margin-top:11px}
.ov-pill{display:inline-flex;align-items:center;gap:5px;padding:4px 10px;border-radius:999px;line-height:1.35;
  font-size:11.5px;font-weight:600;white-space:nowrap;background:color-mix(in srgb, currentColor 12%, transparent)}
.ov-pill i{width:6px;height:6px;border-radius:50%;background:currentColor;opacity:.55;flex:none}
.ov-pill.ok i{background:#1fa971;opacity:1}
.ov-pill.warn i{background:#d99a1c;opacity:1}
.ov-plink{border:0;padding:0 2px;background:transparent;color:inherit;font:600 12px/1.4 var(--font);cursor:pointer;
  text-decoration:underline;text-underline-offset:3px;text-decoration-thickness:1px;opacity:.9}
.ov-plink:hover{opacity:1;filter:brightness(1.1)}
#ov-prov-sub{margin-top:0;opacity:1}
.ov-acct{margin-top:14px;padding-top:0;font-size:12px;line-height:1.4;opacity:.78;color:inherit;
  white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ov-acct:empty{display:none}
/* 快捷操作条（可自定义，最多 6 个） */
.quickbar-wrap{flex:none;position:relative;z-index:35;padding:0 14px 8px 14px}
.quickbar-wrap .quickbar{margin-bottom:0}
.quickbar{position:relative;display:flex;align-items:center;flex-wrap:wrap;gap:8px;padding:8px;margin-bottom:10px;background:var(--card);border:1px solid var(--panel-line);
  border-radius:var(--r-xl);box-shadow:var(--shadow-sm)}
.qbar-items{display:flex;align-items:center;flex-wrap:wrap;gap:8px;min-width:0;flex:1}
.qbtn{display:inline-flex;align-items:center;gap:7px;height:40px;max-width:210px;padding:0 16px;border:0;border-radius:21px;
  background:var(--primary-soft);color:var(--on-primary-soft);font:500 13px/1 var(--font);cursor:pointer;white-space:nowrap;
  overflow:hidden;text-overflow:ellipsis;flex:none;
  transition:background-color var(--m-spring-default-effects-duration) var(--m-spring-default-effects),
    border-radius var(--m-spring-fast-spatial-duration) var(--m-spring-fast-spatial),box-shadow .18s,filter .15s}
.qbtn svg{width:17px;height:17px;flex:none}
.qbtn > span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0;line-height:1.5;padding:1px 0}
.qbtn:hover{filter:brightness(1.03);box-shadow:0 4px 12px rgba(62,70,140,.12)}
.qbtn:active{border-radius:14px}
.qbtn.primary{background:var(--primary);color:var(--on-primary);box-shadow:0 6px 16px rgba(63,79,230,.26);font-weight:600}
.qbtn.primary:hover{filter:brightness(1.06)}
.qbar-label{display:inline-flex;align-items:center;gap:6px;height:40px;padding:0 10px 0 8px;font:600 13px/1 var(--font);color:var(--text-2);white-space:nowrap;user-select:none}
.qbar-label svg{width:16px;height:16px;flex:none;color:var(--primary)}
/* 自定义编辑态：每个胶囊右上角减号 + 末尾「添加」胶囊 + 下拉选动作 */
.qbar-edit{display:inline-flex;align-items:center;gap:6px;height:32px;padding:0 12px;margin-left:auto;border:1px solid var(--line2);border-radius:16px;
  background:transparent;color:var(--text-2);font:500 12px/1 var(--font);cursor:pointer;flex:none;white-space:nowrap;
  transition:background-color var(--m-spring-default-effects-duration) var(--m-spring-default-effects),border-radius var(--m-spring-fast-spatial-duration) var(--m-spring-fast-spatial),color .15s}
.qbar-edit:hover{background:var(--card-2);color:var(--text)}
.qbar-edit:active{border-radius:11px}
.qbar-edit svg{width:13px;height:13px;flex:none}
.qbar-edit.on{background:var(--primary);border-color:transparent;color:var(--on-primary)}
.qbar-item{position:relative;display:inline-flex;flex:none;max-width:210px}
.quickbar.editing .qbtn{padding-right:28px}
.qbar-x{position:absolute;top:-6px;right:-6px;width:20px;height:20px;border-radius:50%;border:2px solid var(--card-solid);background:#e5484d;color:#fff;
  display:grid;place-items:center;cursor:pointer;padding:0;box-shadow:0 2px 6px rgba(0,0,0,.22);z-index:2}
.qbar-x svg{width:10px;height:10px}
.qbar-x:hover{filter:brightness(1.08)}
.qbar-add{display:inline-flex;align-items:center;gap:6px;height:40px;padding:0 16px;border:1.5px dashed var(--line2);border-radius:21px;
  background:transparent;color:var(--text-2);font:500 13px/1 var(--font);cursor:pointer;white-space:nowrap;flex:none}
.qbar-add:hover{border-color:var(--primary);color:var(--primary);background:var(--primary-tint)}
.qbar-add svg{width:15px;height:15px;flex:none}
.qbar-add[disabled]{opacity:.45;cursor:not-allowed}
.qbar-add[disabled]:hover{border-color:var(--line2);color:var(--text-2);background:transparent}
.qbar-drop{position:absolute;right:8px;top:56px;min-width:230px;max-height:300px;overflow:auto;padding:6px;border-radius:16px;background:var(--card-solid);
  border:1px solid var(--line);box-shadow:var(--shadow);z-index:80;display:none}
.qbar-drop.on{display:block;animation:m-pop-in .18s var(--m-spring-default-spatial) both}
.qbar-drop button{display:flex;align-items:center;gap:9px;width:100%;padding:8px 10px;border:0;border-radius:11px;background:transparent;color:var(--text);
  font:500 13px/1.3 var(--font);cursor:pointer;text-align:left;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.qbar-drop button:hover{background:var(--primary-tint)}
.qbar-drop button svg{width:16px;height:16px;flex:none;color:var(--primary)}
.qbar-drop .qbar-drop-tip{padding:7px 10px;font-size:11.5px;color:var(--muted)}
.qbar-drop .qbar-sep{height:1px;background:var(--line);margin:5px 6px}
.qbar-drop button.qbar-manage{color:var(--primary);font-weight:500}
/* 概览第二行（方案 A）：左「最近动态」卡（上次任务 + 公告入口两行），右 2×2 快捷入口 tiles */
.dash2{display:grid;grid-template-columns:1.75fr 1fr;gap:12px;margin-bottom:10px;align-items:stretch}
.dash2 .card{margin-bottom:0;padding:15px 20px;min-width:0;display:flex;flex-direction:column}
.dash2 .tiles{grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}
.mrow{display:flex;align-items:flex-start;gap:12px;padding:11px 0;border-top:1px solid var(--line)}
/* 紧跟标题的首行不要分割线（用 h2 + .mrow，避免 :first-of-type 把按钮行误判成首行） */
h2 + .mrow{border-top:0;padding-top:10px}
.mrow .gt{font-size:14.5px;font-weight:600;line-height:1.4}
.mrow .gs{font-size:12.5px;color:var(--muted);margin-top:2px;line-height:1.55;overflow-wrap:anywhere}
.mono{font-family:var(--font-mono);font-size:11.5px}
/* 最近动态第二行 = 公告入口（整行可点 → openNotice） */
.mrow-btn{width:100%;margin:0;border-left:0;border-right:0;border-bottom:0;background:transparent;color:inherit;font:inherit;text-align:left;
  cursor:pointer;align-items:center;transition:color .15s;padding:13px 0 11px}
.mrow-btn .mrow-tx{flex:1;min-width:0;display:flex;flex-direction:column}
.mrow-btn .gt,.mrow-btn .gs{display:block}
.mrow-btn .mgo{flex:none;display:flex;align-items:center;color:var(--faint);transition:transform .16s,color .15s}
.mrow-btn .mgo svg{width:16px;height:16px}
.mrow-btn:hover .gt{color:var(--primary)}
.mrow-btn:hover .mgo{color:var(--primary);transform:translateX(2px)}
.mrow-btn:active .gt{opacity:.75}
.mrow .ico-bubble.sm{width:36px;height:36px}
.mrow .ico-bubble.sm svg{width:18px;height:18px}
/* 底部快捷入口 tiles */
.tiles{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px}
.tile .tile-tx{display:flex;flex-direction:column;min-width:0;text-align:left}
/* ---------- 关于页（参考 Moonlight 的信息层级，非对称 bento 布局） ---------- */
.about-col{max-width:960px;margin:0 auto;padding-bottom:8px}
.about-col .page-head{padding-bottom:12px}
.about-top{display:grid;grid-template-columns:minmax(0,1.55fr) minmax(0,1fr);gap:14px;margin-bottom:14px}
.about-brand{position:relative;overflow:hidden;display:flex;flex-direction:column;justify-content:space-between;gap:14px;padding:22px 24px;border-radius:28px;
  background:var(--card);border:1px solid var(--panel-line);box-shadow:var(--shadow-sm)}
.about-brand::before{content:"";position:absolute;right:-70px;top:-90px;width:260px;height:260px;border-radius:50%;pointer-events:none;
  background:radial-gradient(closest-side,rgba(122,99,255,.16),transparent)}
.about-brand > *{position:relative;z-index:1}
.brand-main{display:flex;align-items:center;gap:15px}
.about-mark{width:64px;height:64px;border-radius:20px;flex:none;display:grid;place-items:center;color:#fff;
  background:linear-gradient(140deg,#5a6bff 0%,#7a63ff 55%,#9a6bff 100%);box-shadow:0 10px 22px rgba(90,107,255,.3)}
.about-mark svg{width:30px;height:30px}
.brand-title{display:flex;align-items:center;gap:9px;flex-wrap:wrap}
.brand-name{font:600 25px/1.25 var(--font);letter-spacing:.2px;color:var(--text)}
.brand-ver{font-size:11px;font-weight:600;color:var(--primary);background:var(--primary-tint);border:1px solid color-mix(in srgb,var(--primary) 18%, transparent);
  border-radius:999px;padding:1px 8px;line-height:1.6}
.brand-tag{font-size:13px;font-weight:500;color:var(--primary);margin-top:3px;line-height:1.5}
.brand-desc{font-size:12.5px;color:var(--muted);line-height:1.7;max-width:46em}
.brand-foot{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.brand-meta{font-size:11.5px;color:var(--faint);letter-spacing:.1px}
.brand-deco{position:absolute;right:-42px;bottom:-48px;width:190px;height:190px;color:var(--primary);opacity:.34;pointer-events:none;z-index:0}
.about-upd{display:inline-flex;align-items:center}
.about-upd-main{display:inline-flex;align-items:center;gap:7px;height:36px;padding:0 16px;border:0;border-radius:12px;background:var(--primary);color:var(--on-primary);
  cursor:pointer;font:600 12.5px/1 var(--font);font-family:inherit;box-shadow:0 6px 16px rgba(63,79,230,.24);
  transition:filter .15s,transform .15s,border-radius var(--m-spring-fast-spatial-duration) var(--m-spring-fast-spatial)}
.about-upd-main svg{width:16px;height:16px;flex:none}
.about-upd-main:hover{filter:brightness(1.07)}
.about-upd-main:active{transform:scale(.97);border-radius:16px}
.about-upd-main:disabled{opacity:.6;cursor:default}
.about-side{display:flex;flex-direction:column;gap:14px}
.about-action{flex:1;display:flex;align-items:center;gap:12px;padding:14px 16px;border:0;border-radius:24px;text-align:left;cursor:pointer;font-family:inherit;color:inherit;
  transition:transform var(--m-spring-fast-spatial-duration) var(--m-spring-fast-spatial),
    box-shadow var(--m-spring-default-effects-duration) var(--m-spring-default-effects)}
.about-action:hover{transform:translateY(-2px);box-shadow:var(--shadow)}
.about-action:active{transform:scale(.985)}
.about-action.blue{background:linear-gradient(145deg,var(--blue-2),var(--blue));color:var(--on-blue)}
.about-action.pink{background:linear-gradient(145deg,var(--pink-2),var(--pink));color:var(--on-pink)}
.about-action .aa-ico{width:42px;height:42px;border-radius:14px;flex:none;display:grid;place-items:center;color:#fff;box-shadow:0 6px 14px rgba(30,35,90,.14)}
.about-action .aa-ico svg{width:21px;height:21px}
.about-action.blue .aa-ico{background:linear-gradient(145deg,#4f8cff,#2f5bff)}
.about-action.pink .aa-ico{background:linear-gradient(145deg,#ff6b8a,#ef3d68)}
.about-action .aa-txt{flex:1;min-width:0}
.about-action .aa-txt b{display:block;font:600 14.5px/1.35 var(--font)}
.about-action .aa-txt small{display:block;font-size:11.5px;opacity:.72;margin-top:1px;line-height:1.45;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.about-action .aa-go{width:16px;height:16px;flex:none;opacity:.6}
.about-mid{display:grid;grid-template-columns:minmax(0,1.08fr) minmax(0,1fr);gap:14px;margin-bottom:4px}
.about-panel{background:var(--card);border:1px solid var(--panel-line);border-radius:24px;box-shadow:var(--shadow-sm);padding:14px 18px 12px;min-width:0}
.panel-eyebrow{font:600 11.5px/1.4 var(--font);color:var(--muted);letter-spacing:.4px;padding:0 4px 6px}
.about-info-list .grow{padding:9px 4px;gap:11px}
.about-info-list .grow + .grow{border-top:1px solid var(--line)}
.about-info .about-ico{width:34px;height:34px;border-radius:12px;background:var(--primary-tint);color:var(--primary)}
.about-info .about-ico svg{width:17px;height:17px}
.about-info .gt{font-size:13.5px}
.about-info .gs{font-size:12px}
.about-info .ico-btn{width:32px;height:32px;border-radius:50%;border:0;background:transparent;color:var(--muted);display:grid;place-items:center;cursor:pointer;
  transition:background .15s,color .15s,border-radius var(--m-spring-fast-spatial-duration) var(--m-spring-fast-spatial)}
.about-info .ico-btn:hover{background:var(--primary-tint);color:var(--primary)}
.about-info .ico-btn:active{border-radius:11px}
.about-info .ico-btn svg{width:16px;height:16px}
.about-projects .proj-row{display:flex;align-items:center;gap:11px;width:100%;padding:9px 4px;border:0;background:transparent;color:var(--text);font-family:inherit;text-align:left;cursor:pointer;
  border-radius:12px;transition:background .15s}
.about-projects .proj-row:hover{background:var(--primary-tint)}
.about-projects .proj-row + .proj-row{border-top:1px solid var(--line)}
.about-projects .proj-row .about-ico{width:34px;height:34px;border-radius:12px;background:var(--primary-tint);color:var(--primary)}
.about-projects .proj-row .about-ico svg{width:17px;height:17px}
.proj-main{flex:1;min-width:0}
.proj-t{display:block;font-size:13.5px;font-weight:600;line-height:1.4}
.proj-s{display:block;font-size:12px;color:var(--muted);margin-top:1px;line-height:1.45;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.proj-row .go-ico{width:15px;height:15px;color:var(--faint);flex:none}
.about-env{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
.env-card{display:flex;align-items:flex-start;gap:11px;padding:13px 16px;background:var(--card);border:1px solid var(--panel-line);border-radius:20px;box-shadow:var(--shadow-sm);min-width:0}
.env-card .about-ico{width:32px;height:32px;border-radius:11px;background:var(--primary-tint);color:var(--primary);display:grid;place-items:center;flex:none}
.env-card .about-ico svg{width:16px;height:16px}
.env-main{flex:1;min-width:0}
.env-k{font-size:11.5px;color:var(--muted);line-height:1.4}
.env-v{font-size:13px;font-weight:600;line-height:1.45;margin-top:1px;overflow-wrap:anywhere;color:var(--text)}
.env-s{font-size:11.5px;color:var(--muted);line-height:1.5;margin-top:1px;overflow-wrap:anywhere}
@media (max-width:820px){.about-top,.about-mid{grid-template-columns:1fr}.about-env{grid-template-columns:1fr}}
.tile{display:flex;flex-direction:column;align-items:center;text-align:center;gap:5px;padding:15px 14px 13px;border:1px solid var(--panel-line);
  border-radius:var(--r-xl);background:var(--card);color:var(--text);cursor:pointer;box-shadow:var(--shadow-sm);font-family:inherit;
  transition:transform var(--m-spring-fast-spatial-duration) var(--m-spring-fast-spatial),
    background-color var(--m-spring-default-effects-duration) var(--m-spring-default-effects),
    box-shadow var(--m-spring-default-effects-duration) var(--m-spring-default-effects)}
.tile:hover{transform:translateY(-2px);background:color-mix(in srgb, var(--card) 78%, var(--primary-soft));box-shadow:var(--shadow)}
.tile:active{transform:scale(.985)}
.tile .ico-bubble{width:46px;height:46px;margin-bottom:3px}
.tile .ico-bubble svg{width:22px;height:22px}
.tile b{font-size:14.5px;font-weight:600;line-height:1.4}
.tile small{font-size:12px;color:var(--muted);line-height:1.5}
.tile.hact{align-items:flex-start;text-align:left;cursor:default;padding:16px 16px 14px;height:100%}
.tile.hact:hover{transform:none;box-shadow:var(--shadow-sm);background:var(--card)}
.tile.hact .ico-bubble{margin-bottom:8px}
.tile.hact b{font-size:14px}
.tile.hact small{flex:1 1 auto;margin-bottom:14px}
.tile.hact .btn{margin-top:0;align-self:flex-start}
.tile.pink{background:linear-gradient(150deg,var(--pink-2),var(--pink));border-color:transparent;color:var(--on-pink)}
.tile.blue{background:linear-gradient(150deg,var(--blue-2),var(--blue));border-color:transparent;color:var(--on-blue)}
.tile.mint{background:linear-gradient(150deg,var(--mint-2),var(--mint));border-color:transparent;color:var(--on-mint)}
.tile.pink .ico-bubble,.tile.blue .ico-bubble,.tile.mint .ico-bubble{background:color-mix(in srgb, currentColor 12%, transparent);color:inherit}
.tile.pink small,.tile.blue small,.tile.mint small{color:inherit;opacity:.82}
.tile.pink:hover,.tile.blue:hover,.tile.mint:hover{box-shadow:var(--shadow-sm);transform:none}
.tile.pink:hover{background:linear-gradient(150deg,var(--pink-2),var(--pink))}
.tile.blue:hover{background:linear-gradient(150deg,var(--blue-2),var(--blue))}
.tile.mint:hover{background:linear-gradient(150deg,var(--mint-2),var(--mint))}
/* 工具页三张卡铺满整行（默认 3 列；<1120px 走通用 .tiles 折 2 列） */
#sub-tools .tiles{grid-template-columns:repeat(3,minmax(0,1fr))}
@media (max-width:1120px){#sub-tools .tiles{grid-template-columns:repeat(2,minmax(0,1fr))}}
/* ---------- 概览页：方案 A 紧凑排版（五卡分列宽 + 左动态右 2×2 入口；默认窗口不滚动，小窗自然滚动） ---------- */
#tab-overview .page-head{padding-bottom:8px}
#tab-overview .page-head h1{font-size:24px;line-height:30px}
#tab-overview .page-head p{margin-top:2px;font-size:12px;line-height:1.5}
#tab-overview .dash{margin-bottom:10px}
#tab-overview .dash2{margin-bottom:0}
#tab-overview .dash2 .card{padding:18px 24px 16px;justify-content:center}
#tab-overview .dash2 h2{font-size:15px;margin-bottom:10px}
#tab-overview .mrow{padding:11px 0}
#tab-overview h2 + .mrow{padding-top:10px}
#tab-overview .mrow-btn{padding:13px 0 11px}
#tab-overview .dash2 .tiles{gap:12px}
#tab-overview .dash2 .tile{flex-direction:row;align-items:center;justify-content:flex-start;text-align:left;gap:11px;padding:13px 12px;min-height:114px;width:100%}
#tab-overview .dash2 .tile .ico-bubble{width:40px;height:40px;margin-bottom:0;flex:none}
#tab-overview .dash2 .tile .ico-bubble svg{width:22px;height:22px}
#tab-overview .dash2 .tile b{font-size:14.5px;line-height:1.35}
#tab-overview .dash2 .tile small{font-size:12px;line-height:1.4;margin-top:1px;white-space:normal;overflow-wrap:anywhere;max-width:100%}
#tab-overview .dash2 .tile .tile-tx{flex:1;min-width:0;text-align:left}
/* ---------- 歌词页「有歌词」统计卡右上角：缺歌词小标签（主题紫蓝胶囊） ---------- */
.lyr-warn-tag{position:absolute;top:9px;right:10px;display:inline-flex;align-items:center;gap:4px;
  padding:3px 9px;border:1px solid color-mix(in srgb, var(--primary) 28%, transparent);border-radius:999px;
  background:var(--primary-soft);color:var(--on-primary-soft);cursor:pointer;font:600 10.5px/1.3 var(--font);white-space:nowrap;
  box-shadow:0 2px 6px color-mix(in srgb, var(--primary) 14%, transparent);
  transition:transform .16s,box-shadow .16s}
.lyr-warn-tag:hover{transform:translateY(-1px);box-shadow:0 4px 12px color-mix(in srgb, var(--primary) 24%, transparent)}
.lyr-warn-tag:active{transform:scale(.97)}
.lyr-warn-tag svg{width:12px;height:12px;flex:none;color:var(--primary)}
.lyr-warn-tag.hide{display:none}
/* ---------- 统计卡（歌曲池 / 歌词） ---------- */
.stats{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:10px;margin-bottom:14px}
.stat{background:var(--card);border:1px solid var(--panel-line);border-radius:var(--r-lg);padding:12px 14px;box-shadow:var(--shadow-sm);
  min-height:78px;display:flex;flex-direction:column;justify-content:space-between}
.stat .k{font-size:11.5px;color:var(--muted);font-weight:500;line-height:1.4}
.stat .v{font:700 20px/1.2 var(--font-num);margin-top:6px;font-variant-numeric:tabular-nums;letter-spacing:-.2px}
.stat .v small{font-size:11px;font-weight:500;color:var(--muted);letter-spacing:0}
.stat-lyr{position:relative}
#lyr-stats{grid-template-columns:repeat(auto-fit,minmax(170px,1fr))}
/* ---------- 设置 Hub（二级导航 + 内容） ---------- */
.settings-wrap{display:flex;gap:22px;align-items:flex-start}
.subnav{width:268px;flex-shrink:0;display:flex;flex-direction:column;gap:10px;position:sticky;top:0}
.sub-item{display:flex;align-items:center;gap:12px;text-align:left;padding:12px 14px;border-radius:24px;border:1px solid var(--panel-line);
  background:var(--card);cursor:pointer;font-family:inherit;color:var(--text);box-shadow:var(--shadow-sm);
  transition:background-color var(--m-spring-default-effects-duration) var(--m-spring-default-effects),
    transform var(--m-spring-fast-spatial-duration) var(--m-spring-fast-spatial),box-shadow .18s}
.sub-item:hover{background:color-mix(in srgb, var(--card) 78%, var(--primary-soft));box-shadow:var(--shadow)}
.sub-item:active{transform:scale(.988)}
.sub-item .ico-bubble{width:44px;height:44px}
.sub-item .ico-bubble svg{width:21px;height:21px}
.sub-item .sub-txt{display:flex;flex-direction:column;min-width:0}
.sub-item b{font-size:14px;font-weight:600;line-height:1.35}
.sub-item small{font-size:11.5px;color:var(--muted);margin-top:1px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.sub-item.on{background:var(--primary-soft);border-color:transparent;color:var(--on-primary-soft)}
.sub-item.on .ico-bubble{background:var(--primary);color:var(--on-primary)}
.sub-item.on small{color:color-mix(in srgb, var(--on-primary-soft) 72%, transparent)}
.subcontent{flex:1;min-width:0}
/* 设置分组卡（MGroup / MItem 风格） */
.group{background:var(--card);border:1px solid var(--panel-line);border-radius:var(--r-xl);box-shadow:var(--shadow-sm);overflow:hidden;margin-bottom:14px}
.grow{display:flex;align-items:center;gap:14px;padding:14px 18px}
.grow + .grow{border-top:1px solid var(--line)}
.grow .gmain{flex:1;min-width:0}
.grow .gt{font-size:14px;font-weight:600;line-height:1.4;display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.grow .gs{font-size:12.5px;color:var(--muted);margin-top:2px;line-height:1.55;overflow-wrap:anywhere}
.grow .gtrail{margin-left:auto;display:flex;align-items:center;gap:8px;flex:none;flex-wrap:wrap;justify-content:flex-end}
.grow.cur{background:color-mix(in srgb, var(--primary-soft) 42%, transparent)}
.grow .tag{font-size:10.5px;font-weight:600;padding:1px 8px;border-radius:999px;background:var(--primary);color:var(--on-primary);letter-spacing:.1px}
.grow .tag.soft{background:var(--primary-soft);color:var(--on-primary-soft)}
.grow .tag.ok{background:var(--ok-soft);color:var(--ok)}
.sec-title{font:600 12.5px/1.4 var(--font);color:var(--muted);margin:16px 4px 8px;letter-spacing:.2px}
.group-head{display:flex;justify-content:space-between;align-items:flex-start;gap:14px;padding:16px 20px 4px;flex-wrap:wrap}
.group-head .gt{font-size:15px;font-weight:600}
.group-head .gs{font-size:12.5px;color:var(--muted);margin-top:3px;line-height:1.6;max-width:640px}
.group-pad{padding:14px 20px 18px}
/* ---------- 歌单 / 歌曲列表 ---------- */
.pl-src{display:flex;align-items:center;gap:7px;flex-wrap:wrap;margin-top:10px}
.pl-src .lbl{font-size:12px;color:var(--muted);margin-right:1px}
.pl-src button{display:inline-flex;align-items:center;gap:6px;height:32px;padding:0 12px;border:1px solid var(--line);border-radius:16px;background:var(--card);color:var(--text-2);font:500 12.5px/1 var(--font);cursor:pointer;white-space:nowrap;transition:background .15s,border-color .15s,color .15s}
.pl-src button:hover{background:var(--card-2)}
.pl-src button .dot{width:8px;height:8px;border-radius:50%;flex:none;background:var(--muted)}
.pl-src button.p-netease .dot{background:var(--netease)}
.pl-src button.p-qq .dot{background:var(--qq)}
.pl-src button.p-kugou .dot{background:var(--kugou)}
.pl-src button.on{border-color:var(--primary);background:var(--primary-tint);color:var(--primary);font-weight:600}
.pl-src button .tagx{font-size:10.5px;font-weight:500;color:var(--muted)}
.pl-src button.on .tagx{color:inherit;opacity:.78}
.plist{margin-top:10px;border-radius:20px;background:var(--card-2);border:1px solid var(--line);padding:6px;max-height:420px;overflow:auto}
.pl-search{width:100%;margin-top:8px}
.plist .plrow{display:flex;align-items:center;gap:2px;border-radius:16px;transition:background .15s}
.plist .plrow:hover{background:color-mix(in srgb, var(--card) 72%, transparent)}
.plist .plmain{display:flex;align-items:center;gap:10px;padding:9px 10px;border-radius:14px;cursor:pointer;font-size:13.5px;flex:1;min-width:0}
.plist .plmain .nm{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-weight:500}
.plist input[type=checkbox]{accent-color:var(--primary);width:16px;height:16px;flex:none;cursor:pointer}
.plist .cnt{margin-left:auto;color:var(--muted);font-size:12px;flex:none;font-variant-numeric:tabular-nums}
.plist .kind{font-size:10.5px;color:var(--on-primary-soft);background:var(--primary-tint);border-radius:999px;padding:1px 8px;flex:none;font-weight:500}
.plist .kind.warn{background:color-mix(in srgb, var(--warn) 16%, transparent);color:var(--warn)}
.plist .plrow.stale{background:color-mix(in srgb, var(--warn) 7%, transparent)}
.plist .plrow.stale .plmain .nm{color:var(--warn)}
.plist .pl-stale{flex:none;margin-right:8px;font-size:11.5px;color:var(--warn);white-space:nowrap}
.plist .pl-exp{flex:none;display:inline-flex;align-items:center;gap:4px;height:30px;padding:0 12px;border:0;background:var(--primary-soft);
  color:var(--on-primary-soft);cursor:pointer;border-radius:15px;font:500 12px/1 var(--font);margin-right:4px;
  transition:border-radius var(--m-spring-fast-spatial-duration) var(--m-spring-fast-spatial),background-color var(--m-spring-default-effects-duration) var(--m-spring-default-effects),filter .15s}
.plist .pl-exp:hover{filter:brightness(1.03)}
.plist .pl-exp:active{border-radius:10px}
.plist .pl-exp .arr{display:inline-block;font-size:11px;transition:transform var(--m-spring-fast-spatial-duration) var(--m-spring-fast-spatial)}
.plist .pl-exp.open{background:var(--primary);color:var(--on-primary)}
.plist .pl-exp.open .arr{transform:rotate(90deg)}
.plist .plsongs{display:none;margin:0 10px 8px 36px;padding:4px 0 6px;border-top:1px dashed var(--line2)}
.plist .plsongs.on{display:block}
.plist .plsong{display:flex;gap:8px;align-items:baseline;padding:4px 6px;font-size:12.5px;border-radius:8px}
.plist .plsong:hover{background:color-mix(in srgb, var(--card) 72%, transparent)}
.plist .plsong .no{flex:none;width:22px;text-align:right;color:var(--muted);font-size:11px;font-variant-numeric:tabular-nums}
.plist .plsong .nm{color:var(--text);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:52%}
.plist .plsong .ar{color:var(--muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1}
.plist .pls-tip{padding:6px 8px;font-size:12px;color:var(--muted)}
.plist .pls-tip.err{color:var(--danger)}
.songs{margin-top:10px;border-radius:20px;background:var(--card-2);border:1px solid var(--line);padding:6px;max-height:480px;overflow:auto}
.songrow{display:flex;align-items:center;gap:12px;padding:8px 10px;border-radius:16px;transition:background .15s}
.songrow:hover{background:color-mix(in srgb, var(--card) 72%, transparent)}
.songrow .scover{width:38px;height:38px;border-radius:12px;flex:none;display:grid;place-items:center;background:var(--primary-soft);color:var(--on-primary-soft)}
.selbar{display:flex;align-items:center;flex-wrap:wrap;gap:6px 10px;margin-top:6px;padding:0 4px;min-height:22px}
.selbar .selall{display:inline-flex;align-items:center;gap:6px;font-size:12.5px;color:var(--text-2);cursor:pointer;user-select:none}
.selbar input[type=checkbox],.songrow input[type=checkbox]{width:16px;height:16px;accent-color:var(--primary);cursor:pointer;margin:0;flex:none}
.selbar #pool-selcount{flex:1 1 100px;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.selbar-btns{display:flex;align-items:center;gap:8px;margin-left:auto;flex:none}
label.songrow{cursor:pointer;user-select:none}
.songrow .scb-cb{flex:none}
.songrow.sel{background:var(--primary-tint)}
.songrow.sel .stitle{font-weight:600}
.songrow .scover svg{width:18px;height:18px}
.songrow .smain{flex:1;min-width:0}
.songrow .stitle{font-size:13.5px;font-weight:500;color:var(--text);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.songrow .smeta{font-size:11.5px;color:var(--muted);margin-top:2px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.songrow .src{display:inline-block;font-size:10.5px;padding:0 7px;border-radius:999px;margin-left:5px;vertical-align:1px;font-weight:500;background:var(--primary-tint)}
.songrow .src-netease{color:var(--netease)} .songrow .src-qq{color:var(--qq)} .songrow .src-kugou{color:var(--kugou)} .songrow .src-local{color:var(--local)}
/* ---------- 提示块 / 折叠 ---------- */
.pnote{margin-top:12px;padding:12px 16px;border-radius:18px;background:var(--primary-tint);border:1px solid color-mix(in srgb, var(--primary) 16%, transparent);
  font-size:12.5px;color:var(--text);line-height:1.7}
.pnote b{font-weight:600}
.pnote ul{margin:4px 0 4px 18px;padding:0}
.pnote li{margin:1px 0}
.pnote code{font-size:11.5px;font-family:var(--font-mono);background:var(--card-2);border:1px solid var(--line);border-radius:6px;padding:0 5px}
details.fold{margin-top:8px;border-top:1px solid var(--line);padding-top:6px}
details.fold + details.fold{margin-top:6px}
details.fold > summary{cursor:pointer;font:500 13px/1.4 var(--font);color:var(--text-2);list-style:none;display:flex;align-items:center;gap:8px;
  padding:2px 2px;border-radius:10px;user-select:none}
details.fold > summary::-webkit-details-marker{display:none}
details.fold > summary::before{content:"";width:6px;height:6px;border-right:2px solid currentColor;border-bottom:2px solid currentColor;
  transform:rotate(-45deg);transition:transform var(--m-spring-fast-spatial-duration) var(--m-spring-fast-spatial);margin-right:2px;flex:none}
details.fold[open] > summary::before{transform:rotate(45deg)}
details.fold > summary:hover{color:var(--text)}
details.fold .grow{padding:12px 2px}
details.fold .grow + .grow{border-top:1px solid var(--line)}
/* ---------- 表单 / 分段 ---------- */
input[type=text],input[type=number],select{height:38px;border:1px solid var(--line2);border-radius:19px;padding:0 14px;font-size:13px;
  background:var(--card);color:var(--text);outline:none;font-family:var(--font);transition:border-color .15s,box-shadow .15s,background .15s}
input[type=text]:focus,input[type=number]:focus,select:focus{border-color:var(--primary);box-shadow:0 0 0 3px var(--primary-tint)}
input[type=number]{width:96px}
select{padding-right:30px;cursor:pointer}
.seg{display:inline-flex;align-items:center;background:color-mix(in srgb, var(--primary-soft) 58%, transparent);border-radius:999px;padding:4px;gap:2px;flex-wrap:nowrap}
.seg button{border:0;background:transparent;height:32px;padding:0 15px;border-radius:16px;font:500 12.5px/1 var(--font);color:var(--text-2);cursor:pointer;white-space:nowrap;flex:none;
  transition:background-color var(--m-spring-default-effects-duration) var(--m-spring-default-effects),color var(--m-spring-default-effects-duration) var(--m-spring-default-effects)}
.seg button:hover{color:var(--text)}
.seg button.on{background:var(--primary);color:var(--on-primary);box-shadow:0 4px 12px rgba(63,79,230,.25);animation:m-seg-pop 280ms var(--m-spring-fast-spatial)}
.seg.sm{padding:3px}
.seg.sm button{height:28px;padding:0 11px;font-size:12px;border-radius:14px}
.songs.grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:6px;align-content:start}
.songs.grid > .muted{grid-column:1/-1}
.sync-hint{display:inline-flex;align-items:center;gap:6px;font-size:12.5px;color:var(--primary);font-weight:500}
/* 歌曲列表卡片顶部：标题行 + 搜索/来源行（窄窗口换行也整齐） */
.pool-head{display:flex;align-items:center;justify-content:space-between;gap:8px 12px;flex-wrap:wrap}
.pool-title{display:flex;align-items:center;gap:6px 10px;flex-wrap:wrap;min-width:0}
.pool-title h2{margin:0}
.pool-head-tools{display:flex;align-items:center;gap:8px;flex:none;margin-left:auto}
.pool-tools{display:flex;align-items:center;gap:8px;margin-top:10px;flex-wrap:wrap}
.pool-tools #pool-search{flex:1 1 170px;min-width:130px;width:auto}
.pool-tools .seg{flex:none;max-width:100%;overflow-x:auto;scrollbar-width:none}
.pool-tools .seg::-webkit-scrollbar{display:none}
.sync-hint .jdot{width:8px;height:8px}
.pool-empty{display:flex;flex-direction:column;align-items:center;gap:8px;padding:26px 16px;text-align:center}
.pool-empty .pe-t{font:600 14px/1.4 var(--font);color:var(--text)}
.pool-empty .pe-s{font-size:12.5px;color:var(--muted);line-height:1.7;max-width:540px}
.pool-empty .row{justify-content:center;margin-top:4px}
.songs.grid > .pool-empty{grid-column:1/-1}
.songs.grid .songrow{padding:7px 9px;gap:8px;border:1px solid var(--line);border-radius:12px;background:var(--card)}
.songs.grid .scover{width:30px;height:30px;border-radius:9px}
.songs.grid .scover svg{width:15px;height:15px}
.songs.grid .stitle{font-size:12.5px}
.songs.grid .smeta{font-size:11px;margin-top:1px}
.songs.grid .songrow input[type=checkbox]{width:14px;height:14px}
.pool-bar{gap:10px}
.qlabel{font-size:12.5px;font-weight:600;color:var(--text-2);margin-left:4px}
.qhint{margin-left:auto;font-size:11.5px;color:var(--muted)}
.card.tight{padding:14px 20px}
.card.tight details.fold:first-of-type{margin-top:10px}
/* ---------- 日志 / 环境 ---------- */
pre#joblog,pre#logview{background:var(--card-2);border:1px solid var(--line);color:var(--text);border-radius:18px;padding:13px 16px;
  font-size:12px;font-family:var(--font-mono);max-height:300px;overflow:auto;white-space:pre-wrap;margin:10px 0 0;line-height:1.6}
pre#logview{max-height:320px}
/* 任务输出按内容分色：步骤 / 成功 / 提示 / 失败 / 异常 / 跳过 / 时间戳 */
pre#joblog .jl{color:var(--text)}
pre#joblog .jl-ts{color:var(--faint);margin-right:2px}
pre#joblog .jl.step{color:var(--primary);font-weight:600}
pre#joblog .jl.ok{color:var(--ok)}
pre#joblog .jl.warn{color:var(--warn)}
pre#joblog .jl.err{color:var(--danger);font-weight:500}
pre#joblog .jl.bug{color:var(--danger);font-weight:600;background:var(--danger-soft);border-radius:6px;padding:1px 5px}
pre#joblog .jl.op{color:var(--ok)}
pre#joblog .jl.dim{color:var(--muted)}
.job-legend{margin-left:auto;display:flex;align-items:center;gap:12px;flex-wrap:wrap;flex:none;font-size:11.5px;color:var(--muted)}
.job-legend span{display:inline-flex;align-items:center;gap:5px;white-space:nowrap}
.job-legend span::before{content:"";width:8px;height:8px;border-radius:50%;background:currentColor;flex:none}
.job-legend .lg.step{color:var(--primary)}
.job-legend .lg.ok{color:var(--ok)}
.job-legend .lg.warn{color:var(--warn)}
.job-legend .lg.err{color:var(--danger)}
.job-tools{display:flex;align-items:center;gap:6px;flex:none;margin-left:2px}
@media (max-width:900px){.job-legend{display:none}}
#env-info{font-size:12.5px;color:var(--muted);line-height:1.8;overflow-wrap:anywhere}
/* ---------- 提示横幅 ---------- */
.banner{display:flex;align-items:center;gap:12px;flex-wrap:wrap;background:var(--amber);color:var(--on-amber);border-radius:22px;
  padding:12px 18px;margin-bottom:14px;font-size:13px;box-shadow:var(--shadow-sm)}
.banner b{font-weight:600}
.banner .btn{margin-left:auto}
/* ---------- 弹窗 ---------- */
.modal{position:fixed;inset:0;background:color-mix(in srgb, #0b0c1a 42%, transparent);display:none;align-items:center;justify-content:center;z-index:50;padding:20px}
.modal.on{display:flex}
.modal .box{background:var(--card-solid);color:var(--text);border-radius:28px;padding:26px 28px;width:min(440px,92vw);text-align:center;
  box-shadow:0 30px 80px rgba(20,25,70,.30);animation:m-pop-in var(--m-spring-default-spatial-duration) var(--m-spring-default-spatial) backwards}
.modal img{width:216px;height:216px;image-rendering:pixelated;border:1px solid var(--line);border-radius:20px;background:#fff;padding:8px;box-sizing:border-box}
.modal .qurl{word-break:break-all;font-size:11.5px;color:var(--muted);margin-top:8px}
.modal .st{margin:10px 0 4px;font-size:15px;font-weight:600}
.modal .cbox{width:min(380px,92vw);padding:24px 26px 22px;border-radius:28px}
.modal .ibox{width:min(420px,92vw);padding:24px 26px 22px;border-radius:28px}
.iico{width:48px;height:48px;margin:0 auto 10px;border-radius:50%;display:flex;align-items:center;justify-content:center;background:var(--primary-tint);color:var(--primary)}
.iico svg{width:24px;height:24px}
.modal .idesc{font-size:12.5px;color:var(--muted);line-height:1.65;margin-top:4px;text-align:center}
.im-steps{margin-top:12px;background:var(--card-2);border:1px solid var(--line);border-radius:16px;padding:10px 14px;text-align:left}
.im-steps .im-dot{display:inline-block;width:6px;height:6px;border-radius:50%;background:var(--primary);margin:0 8px 0 2px;vertical-align:middle}
.im-steps > div{font-size:12.5px;line-height:2;color:var(--text)}
.modal .imnote{font-size:12px;color:var(--muted);line-height:1.6;margin-top:8px;text-align:center}
.cico{width:48px;height:48px;margin:0 auto 10px;border-radius:50%;display:flex;align-items:center;justify-content:center;background:var(--danger-soft);color:var(--danger)}
.cico svg{width:23px;height:23px}
.modal .cname{font-size:14px;font-weight:600;margin:2px 0 6px;word-break:break-all;color:var(--text)}
.modal .cdesc{font-size:12.5px;color:var(--muted);line-height:1.65}
.cchk{display:inline-flex;align-items:center;gap:7px;margin-top:14px;font-size:12.5px;color:var(--muted);cursor:pointer;user-select:none}
.cchk input{accent-color:var(--primary);width:15px;height:15px;cursor:pointer}
.modal .hbox{width:min(520px,92vw);text-align:left;padding:24px 26px 22px}
.modal .hbox .st{margin:0 0 4px;font-size:17px}
.help-list{display:flex;flex-direction:column;gap:10px;margin-top:14px;max-height:62vh;overflow:auto;padding-right:2px}
.hrow{background:var(--card-2);border:1px solid var(--line);border-radius:16px;padding:10px 14px}
.hrow b{display:block;font-size:13.5px;font-weight:600}
.hrow span{display:block;font-size:12.5px;color:var(--muted);margin-top:2px;line-height:1.65}
.modal .lbox{width:min(600px,92vw)}
.modal .lbox pre#logview{margin-top:12px;max-height:44vh}
.modal .lbox .lnote{margin:8px 0 0;font-size:12px;color:var(--muted);line-height:1.65}
.modal .vbox{width:min(600px,92vw);text-align:left;padding:24px 26px 22px}
.modal .vbox .st{margin:0 0 4px;font-size:17px}
.modal .vbox .vnote{margin-top:10px;max-height:56vh;overflow:auto;font-size:12.5px;line-height:1.8;color:var(--text);white-space:pre-wrap;word-break:break-word;background:var(--card-2);border:1px solid var(--line);border-radius:16px;padding:12px 14px;text-align:left}
.modal .abox{width:min(560px,92vw);text-align:left;padding:24px 26px 22px;max-height:88vh;overflow:auto}
.modal .abox .st{margin:0 0 4px;font-size:17px}
.abox .ca-lead{font-size:12.5px;color:var(--muted);line-height:1.65}
.abox .ca-list{margin-top:12px;display:flex;flex-direction:column;gap:6px}
.abox .ca-item{display:flex;align-items:center;gap:8px;padding:8px 10px;border:1px solid var(--line);border-radius:14px;background:var(--card-2)}
.abox .ca-item .ci-main{flex:1;min-width:0}
.abox .ca-item .ci-name{font-size:13px;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.abox .ca-item .ci-path{font-size:11.5px;color:var(--muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.abox .ca-form{margin-top:12px;padding-top:10px;border-top:1px solid var(--line)}
.abox .ca-lbl{display:block;font-size:12px;color:var(--muted);margin:8px 0 4px}
.abox input[type=text],.abox select{width:100%}
.abox .ca-err{min-height:18px;font-size:12px;color:var(--danger);margin-top:6px}
.modal .dvlist{margin-top:10px;max-height:40vh;overflow:auto}
/* 工具页「一键清理」弹窗：可清理项列表（名称 + 说明 + 文件数 / 大小） */
.cllist{margin-top:12px;max-height:42vh;overflow:auto;display:flex;flex-direction:column;gap:8px;text-align:left}
.clrow{display:flex;align-items:flex-start;gap:10px;padding:10px 12px;border:1px solid var(--line);border-radius:16px;background:var(--card-2)}
.clrow .cl-dot{flex:none;width:8px;height:8px;border-radius:50%;background:var(--ok);margin-top:6px}
.clrow .cl-main{flex:1;min-width:0}
.clrow .cl-name{font-size:13px;font-weight:600;line-height:1.45;color:var(--text)}
.clrow .cl-desc{font-size:11.5px;line-height:1.55;color:var(--muted);margin-top:1px}
.clrow .cl-size{flex:none;font-size:12px;font-weight:600;line-height:1.5;color:var(--text);text-align:right;white-space:nowrap}
.clrow .cl-size small{display:block;font-weight:400;font-size:11px;color:var(--muted)}
.cllist .cldone{font-size:12.5px;color:var(--muted);line-height:1.7;text-align:center;padding:14px 6px}
.modal .clcancel{font-size:11.5px;color:var(--muted);line-height:1.6;margin-top:8px;text-align:center}
.modal .plbox{width:min(580px,94vw);text-align:left;padding:22px 24px 20px;max-height:88vh;display:flex;flex-direction:column}
.modal .plbox .st{margin:0;font-size:17px}
.plbox-head{display:flex;align-items:center;justify-content:space-between;gap:10px}
.modal .plbox .plist{margin-top:10px;max-height:44vh;flex:1;min-height:120px}
.modal .plbox .plnote{margin:8px 0 0;font-size:12px;color:var(--muted);line-height:1.65}
/* ---------- 公告详情弹窗（仿 Moonlight 公告页） ---------- */
.modal .nbox{width:min(560px,94vw);text-align:left;padding:0;overflow:hidden;max-height:88vh}
.n-banner{height:150px;background:
  radial-gradient(circle at 18% 30%, rgba(255,95,120,.9), transparent 48%),
  radial-gradient(circle at 42% 70%, rgba(90,160,255,.92), transparent 55%),
  radial-gradient(circle at 72% 25%, rgba(60,225,190,.85), transparent 50%),
  radial-gradient(circle at 92% 80%, rgba(190,100,240,.9), transparent 55%),
  linear-gradient(120deg,#e86a8a,#5b8ff9 45%,#3ed1b0 72%,#a95be8)}
.n-body{padding:22px 26px 24px}
.n-title{margin:0 0 8px;font-size:20px;font-weight:650;color:var(--text);line-height:1.35}
.n-tag{display:inline-flex;align-items:center;height:22px;padding:0 9px;border-radius:7px;font-size:11px;font-weight:600;
  background:var(--primary-tint);color:var(--primary);margin-bottom:14px}
.n-text{font-size:13.5px;line-height:1.85;color:var(--text-2);white-space:pre-wrap}
.n-text a{color:var(--primary);text-decoration:underline;text-underline-offset:2px;cursor:pointer}
.n-link{display:inline-block;margin-top:6px;font-size:13px;color:var(--primary);text-decoration:underline;text-underline-offset:2px;
  background:none;border:0;padding:0;cursor:pointer}
.n-actions{display:flex;flex-wrap:wrap;gap:10px;margin-top:18px}
/* 缺歌词歌曲清单 */
.missing-list{margin-top:14px;max-height:46vh;overflow:auto;display:flex;flex-direction:column;gap:8px}
.missing-row{display:flex;align-items:center;gap:10px;padding:10px 13px;border-radius:13px;background:var(--card-2);border:1px solid var(--line)}
.missing-row .mr-why{flex:none;font-size:11px;font-weight:600;padding:3px 8px;border-radius:7px;background:var(--amber);color:var(--on-amber)}
.missing-row .mr-name{flex:1;min-width:0;font-size:13px;color:var(--text);line-height:1.45;overflow-wrap:anywhere}
.missing-row .mr-name small{display:block;color:var(--muted);font-size:11.5px;margin-top:1px}
.missing-row .mr-add{flex:none}
/* ---------- Toast（snackbar） ---------- */
.toast{position:fixed;left:50%;bottom:26px;transform:translate(-50%,16px) scale(.96);background:var(--inverse-surface);color:var(--inverse-on-surface);
  padding:11px 20px;border-radius:16px;font-size:13px;opacity:0;pointer-events:none;z-index:99;max-width:80vw;
  box-shadow:0 16px 40px rgba(0,0,0,.28);
  transition:opacity .2s,transform var(--m-spring-default-spatial-duration) var(--m-spring-default-spatial)}
.toast.on{opacity:.96;transform:translate(-50%,0) scale(1)}
.resize-grip{display:none;position:fixed;right:0;bottom:0;width:18px;height:18px;z-index:60;cursor:nwse-resize}
body.desktop .resize-grip{display:block}
body.desktop.maxed .resize-grip{display:none}
/* ---------- 动效（对齐 Sunshine：页面进入 / 逐个升起 / 卡片弹出） ---------- */
@keyframes m-page-in{from{opacity:0;transform:scale(.985)}}
@keyframes m-reveal-rise{from{transform:translateY(14px) scale(.992)}to{transform:none}}
@keyframes m-reveal-fade{from{opacity:0}to{opacity:1}}
@keyframes m-reveal-pop{from{transform:scale(.94)}to{transform:none}}
@keyframes m-seg-pop{0%{transform:scale(.9,.94)}100%{transform:none}}
@keyframes m-pop-in{from{opacity:0;transform:translateY(12px) scale(.9)}}
.tab:not(.hide) .page-col{animation:m-page-in 210ms cubic-bezier(.05,.7,.1,1) backwards}
.page-col > *{animation:m-reveal-rise var(--m-spring-default-spatial-duration,412ms) var(--m-spring-default-spatial,ease) backwards,
  m-reveal-fade var(--m-spring-default-effects-duration,212ms) var(--m-spring-default-effects,ease) backwards;
  animation-delay:calc(var(--i,0) * 28ms)}
.page-col > *:nth-child(1){--i:0}.page-col > *:nth-child(2){--i:1}.page-col > *:nth-child(3){--i:2}.page-col > *:nth-child(4){--i:3}
.page-col > *:nth-child(5){--i:4}.page-col > *:nth-child(6){--i:5}.page-col > *:nth-child(7){--i:6}.page-col > *:nth-child(8){--i:7}
.dash > *,.tiles > *,.stats > *,.subnav > *{animation:m-reveal-pop var(--m-spring-default-spatial-duration,412ms) var(--m-spring-default-spatial,ease) backwards,
  m-reveal-fade var(--m-spring-default-effects-duration,212ms) var(--m-spring-default-effects,ease) backwards;
  animation-delay:calc(var(--i,0) * 28ms + 60ms)}
.dash > *:nth-child(1),.tiles > *:nth-child(1),.stats > *:nth-child(1),.subnav > *:nth-child(1){--i:0}
.dash > *:nth-child(2),.tiles > *:nth-child(2),.stats > *:nth-child(2),.subnav > *:nth-child(2){--i:1}
.dash > *:nth-child(3),.tiles > *:nth-child(3),.stats > *:nth-child(3),.subnav > *:nth-child(3){--i:2}
.dash > *:nth-child(4),.tiles > *:nth-child(4),.stats > *:nth-child(4),.subnav > *:nth-child(4){--i:3}
.dash > *:nth-child(5),.stats > *:nth-child(5){--i:4}
.dash > *:nth-child(6),.stats > *:nth-child(6){--i:5}
.subpage:not(.hide) > *{animation:m-reveal-rise var(--m-spring-default-spatial-duration,412ms) var(--m-spring-default-spatial,ease) backwards,
  m-reveal-fade var(--m-spring-default-effects-duration,212ms) var(--m-spring-default-effects,ease) backwards;
  animation-delay:calc(var(--i,0) * 28ms)}
.subpage:not(.hide) > *:nth-child(1){--i:0}.subpage:not(.hide) > *:nth-child(2){--i:1}
.subpage:not(.hide) > *:nth-child(3){--i:2}.subpage:not(.hide) > *:nth-child(4){--i:3}
.subpage:not(.hide) > *:nth-child(5){--i:4}.subpage:not(.hide) > *:nth-child(6){--i:5}
.subpage:not(.hide) > *:nth-child(7){--i:6}.subpage:not(.hide) > *:nth-child(8){--i:7}
@media (prefers-reduced-motion: reduce){
  *,*::before,*::after{animation-duration:.01ms !important;animation-iteration-count:1 !important;transition:none !important}
}
/* ---------- 窄窗口 ---------- */
@media (max-width:1120px){
  .rail{width:170px;padding-left:10px;padding-right:8px}
  .nav-item{padding:0 13px;gap:10px;font-size:13.5px}
  .main{padding:20px 22px 32px 22px}
  .dash{grid-template-columns:1.6fr 1.3fr 1fr 1fr}
  .dcard,.dcard.hero{min-height:0}
  .dcard.blue{grid-column:1/-1;min-height:0;flex-direction:row;align-items:center;gap:12px;flex-wrap:wrap}
  .dcard.blue .srcbar{flex:1 1 180px;margin-top:0}
  .dcard.blue .srclegend{flex-direction:row;flex-wrap:wrap;gap:2px 14px;margin-top:0;padding-top:0}
  .dash2{grid-template-columns:1fr}
  #tab-overview .dash2 .card{justify-content:flex-start;padding:14px 20px 12px}
  #tab-overview .dash2 .tile{min-height:84px}
  .settings-wrap{gap:16px}
  .subnav{width:232px}
  .stats{grid-template-columns:repeat(3,minmax(0,1fr))}
  .path-chip{max-width:40%}
  .cap-search{flex-basis:230px}
  .ver-badges{gap:4px}
  .tiles{grid-template-columns:repeat(2,minmax(0,1fr))}
  .qhint{display:none}
  .songs.grid{grid-template-columns:repeat(2,minmax(0,1fr))}
}
@media (max-width:980px){
  .rail{width:64px;padding:12px 8px}
  .nav-item{justify-content:center;padding:0;gap:0}
  .nav-item span{display:none}
  .rail-foot{justify-content:center;flex-direction:column}
  .settings-wrap{flex-direction:column}
  .subnav{width:100%;flex-direction:row;position:static;flex-wrap:wrap}
  .sub-item{flex:1;min-width:150px}
}
</style>
</head>
<body>
<div class="aurora"></div>
<div class="app">
  <header class="caption">
    <div class="cap-left">
      <div class="logo" aria-hidden="true">
        <svg viewBox="0 0 24 24" fill="none"><path d="M9 18V6.5l9-2v11" stroke="#fff" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/><circle cx="6.8" cy="18" r="2.6" fill="#fff"/><circle cx="15.8" cy="15.5" r="2.6" fill="#fff"/></svg>
      </div>
      <span class="app-name">GTA6云电台</span>
      <span class="ver">v__VERSION__</span>
      <div class="upd-wrap">
        <button class="upd-chip" id="upd-chip" onclick="updToggle(event)" title="检查更新 / 一键更新到最新版">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 11a8 8 0 1 0-2.3 6.3"/><path d="M20 5v6h-6"/></svg>
          <span id="upd-chip-t">检查更新</span>
        </button>
        <div class="upd-drop" id="upd-drop"></div>
      </div>
      <div class="ver-badges">
        <button class="badge gh" onclick="openExt('github')" title="项目 GitHub 仓库（yixiaowang-laobo/netease-radio-mod）">
          <span><svg viewBox="0 0 16 16" fill="currentColor"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.01 8.01 0 0 0 16 8c0-4.42-3.58-8-8-8z"/></svg>GitHub</span>
        </button>
      </div>
    </div>
    <div class="cap-drag pywebview-drag-region"></div>
    <div class="cap-search">
      <svg class="s-ico" viewBox="0 0 24 24" fill="none"><circle cx="11" cy="11" r="7" stroke="currentColor" stroke-width="2"/><path d="m20 20-3.5-3.5" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>
      <input type="text" id="search" placeholder="搜索设置、页面、操作…" autocomplete="off">
      <span class="kbd">Ctrl K</span>
      <div class="search-drop" id="search-drop"></div>
    </div>
    <div class="cap-drag pywebview-drag-region"></div>
    <div class="cap-right">
      <div class="cap-prov">
        <button class="status-chip" id="h-provider" title="切换音源 / 账号" onclick="toggleProvDrop(event)"><span class="dot"></span><span id="h-provider-t">—</span><svg class="caret" viewBox="0 0 12 12" fill="none"><path d="m3 4.5 3 3 3-3" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg></button>
        <div class="prov-drop" id="prov-drop"></div>
      </div>
      <button class="status-chip off" id="h-account" title="点击登录 / 管理账号" onclick="loginFromHeader()">未登录</button>
      <div class="win-ctl">
        <button class="wbtn" id="win-min" title="最小化" onclick="winMin()"><svg viewBox="0 0 12 12"><path d="M2 6h8" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></svg></button>
        <button class="wbtn" id="win-max" title="最大化 / 还原" onclick="winMax()"><svg viewBox="0 0 12 12"><rect x="2" y="2" width="8" height="8" rx="1.2" fill="none" stroke="currentColor" stroke-width="1.4"/></svg></button>
        <button class="wbtn close" title="收进托盘" onclick="winClose()"><svg viewBox="0 0 12 12"><path d="m2.5 2.5 7 7m0-7-7 7" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></svg></button>
      </div>
    </div>
  </header>
  <div class="quickbar-wrap">
    <div class="quickbar" id="quickbar">
      <span class="qbar-label"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M13 2.5 5 13.5h5.5L10 21.5l8-11h-5.5z"/></svg>快捷操作</span>
      <div class="qbar-items" id="qbar-items"></div>
      <button class="qbar-edit" id="qbar-edit" onclick="toggleQbarEdit()" title="自定义快捷操作（最多 6 个）">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 20h4l10.5-10.5a2.1 2.1 0 0 0-3-3L5 17v3Z"/></svg><span id="qbar-edit-t">自定义</span>
      </button>
      <div class="qbar-drop" id="qbar-drop"></div>
    </div>
  </div>
  <div class="body">
    <aside class="rail">
      <nav class="rail-nav">
        <button class="nav-item on" data-tab="overview" onclick="go('overview')">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 10.5 12 4l8 6.5V20a1 1 0 0 1-1 1h-4.5v-6h-5v6H5a1 1 0 0 1-1-1z"/></svg>
          <span>概览</span>
        </button>
        <button class="nav-item" data-tab="pool" onclick="go('pool')">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3 4 7l8 4 8-4-8-4Z"/><path d="m4 12 8 4 8-4M4 17l8 4 8-4"/></svg>
          <span>歌曲池</span>
        </button>
        <button class="nav-item" data-tab="jobs" onclick="go('jobs')">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M5 6h14M5 10h14M5 14h9M5 18h6"/></svg>
          <span>任务输出</span>
          <span class="nav-dot" id="nav-job-dot"></span>
        </button>
        <button class="nav-item" data-tab="settings" onclick="go('settings')">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7h10M18 7h2M4 17h2M10 17h10"/><circle cx="16" cy="7" r="2.2"/><circle cx="8" cy="17" r="2.2"/></svg>
          <span>设置</span>
        </button>
        <button class="nav-item" data-tab="about" onclick="go('about')">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M12 11v5.5"/><circle cx="12" cy="7.8" r="1" fill="currentColor" stroke="none"/></svg>
          <span>关于</span>
        </button>
      </nav>
      <div class="rail-foot">
        <button class="rail-ico" id="about-btn" title="关于" onclick="go('about')">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M12 11v5.5"/><circle cx="12" cy="7.8" r="1" fill="currentColor" stroke="none"/></svg>
        </button>
        <button class="rail-ico" id="theme-btn" title="切换到深色" onclick="toggleTheme()">
          <svg id="ico-moon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M20.5 14.2A8.5 8.5 0 0 1 9.8 3.5a8.5 8.5 0 1 0 10.7 10.7z"/></svg>
          <svg id="ico-sun" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" style="display:none"><circle cx="12" cy="12" r="4.2"/><path d="M12 2.5v2.2M12 19.3v2.2M4.6 4.6l1.6 1.6M17.8 17.8l1.6 1.6M2.5 12h2.2M19.3 12h2.2M4.6 19.4l1.6-1.6M17.8 6.2l1.6-1.6"/></svg>
        </button>
        <button class="rail-ico" title="支持作者" onclick="openExt('support')">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 9h13v6a4 4 0 0 1-4 4H8a4 4 0 0 1-4-4z"/><path d="M17 10h1.5a2.5 2.5 0 0 1 0 5H17"/><path d="M8 4.5c0 1 .8 1.3.8 2.2M12 4.5c0 1 .8 1.3.8 2.2"/></svg>
        </button>
      </div>
    </aside>
    <main class="main" id="main">
      <div id="banner"></div>

      <!-- ==================== 概览 ==================== -->
      <section id="tab-overview" class="tab">
        <div class="page-col">
          <div class="page-head">
            <h1>概览</h1>
            <p>歌曲池、音源与最近动态一眼看完；下面的快捷操作直接执行。</p>
          </div>
          <div class="dash" id="dash">
            <div class="dcard hero">
              <div class="hero-top">
                <span class="hero-badge"><span class="ico-bubble sm"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M9 18V6.5l9-2v11"/><circle cx="6.8" cy="18" r="2.6"/><circle cx="15.8" cy="15.5" r="2.6"/></svg></span><span class="dot-status" id="ov-dot"></span><span id="ov-status">本机</span></span>
              </div>
              <div class="hero-label">歌曲池</div>
              <div class="hero-num" id="ov-hero-num">— <small>首</small></div>
              <div class="hero-sub" id="ov-hero-sub">正在读取…</div>
              <div class="hero-chips" id="ov-hero-chips"></div>
            </div>
            <div class="dcard pink">
              <div class="dlabel"><span class="ico-bubble sm"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3v10.5"/><circle cx="8.5" cy="16" r="3.2"/><path d="M12 7.5 18 6v8"/><circle cx="15.2" cy="14.2" r="2.8"/></svg></span>当前音源</div>
              <div class="dval" id="ov-prov">—</div>
              <div class="dsub" id="ov-prov-sub">—</div>
              <div class="ov-acct" id="ov-prov-acct"></div>
            </div>
            <div class="dcard" id="ov-lyrics-card">
              <div class="dlabel"><span class="ico-bubble sm"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M5 6h14M5 11h10M5 16h8"/><circle cx="17" cy="17" r="2"/><path d="M19 17v-5"/></svg></span>有歌词</div>
              <div class="dval" id="ov-lyrics">—</div>
              <div class="dsub" id="ov-lyrics-sub">—</div>
            </div>
            <div class="dcard">
              <div class="dlabel"><span class="ico-bubble sm"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="4" y="5" width="16" height="14" rx="3"/><path d="M8 12h8M8 16h5"/></svg></span>占用空间</div>
              <div class="dval" id="ov-space">—</div>
              <div class="dsub" id="ov-space-sub">—</div>
            </div>
            <div class="dcard blue">
              <div class="dlabel"><span class="ico-bubble sm"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M5 19V11M10 19V6M15 19v-5M20 19V9"/></svg></span>来源分布</div>
              <div class="srcbar" id="ov-srcbar"></div>
              <div class="srclegend" id="ov-srclegend"></div>
            </div>
          </div>
          <div class="dash2">
            <div class="card">
              <h2>最近动态</h2>
              <div class="mrow">
                <span class="ico-bubble sm"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="8"/><path d="M12 7v5l3 2"/></svg></span>
                <div><div class="gt" id="ov-job-t">还没有运行过任务</div><div class="gs" id="ov-job-s"></div></div>
              </div>
              <button class="mrow mrow-btn" onclick="openNotice()" title="查看公告：开源与免费声明">
                <span class="ico-bubble sm"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m12 2 1.9 2.3 2.9-.8.6 3 2.9.8-1 2.8 1.9 2.3-2.4 1.8.1 3-3 .2-1.4 2.7-2.5-1.6-2.5 1.6-1.4-2.7-3-.2.1-3L2.8 12.4l1.9-2.3-1-2.8 2.9-.8.6-3 2.9.8Z"/><path d="M9.5 14.5v-4l4.5-1.2v4"/><circle cx="8.4" cy="14.6" r="1.5"/><circle cx="12.9" cy="13.4" r="1.5"/></svg></span>
                <span class="mrow-tx"><span class="gt">公告</span><span class="gs">开源与免费声明</span></span>
                <span class="mgo"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m9 6 6 6-6 6"/></svg></span>
              </button>
            </div>
            <div class="tiles">
              <button class="tile" onclick="go('settings','playlists')" title="歌单来源：勾选歌单、看歌（保存即全部加入歌曲池）">
                <span class="ico-bubble"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7h11M4 12h11M4 17h7"/><circle cx="18.5" cy="16" r="2.5"/><path d="M21 16V8"/></svg></span>
                <span class="tile-tx"><b>歌单来源</b><small>勾选歌单</small></span>
              </button>
              <button class="tile" onclick="go('settings','lyrics')" title="歌词：预生成、重抓、看歌词库状态">
                <span class="ico-bubble"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M5 6h14M5 11h10M5 16h8"/><circle cx="17" cy="17" r="2"/><path d="M19 17v-5"/></svg></span>
                <span class="tile-tx"><b>歌词</b><small>预生成、重抓</small></span>
              </button>
              <button class="tile" onclick="go('settings','tools')" title="工具：安装、启动、清理">
                <span class="ico-bubble"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M14.5 6.5a4 4 0 0 0-5.4 5.4L4 17l3 3 5.1-5.1a4 4 0 0 0 5.4-5.4l-2.3 2.3-2.5-2.5 2.3-2.3Z"/></svg></span>
                <span class="tile-tx"><b>工具</b><small>安装、启动、清理</small></span>
              </button>
              <button class="tile" onclick="openHelp()" title="帮助：常见问题与使用说明">
                <span class="ico-bubble"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="8.5"/><path d="M9.6 9.3a2.5 2.5 0 1 1 3.5 2.3c-.7.3-1.1.9-1.1 1.6v.3"/><circle cx="12" cy="16.6" r=".6" fill="currentColor" stroke="none"/></svg></span>
                <span class="tile-tx"><b>帮助</b><small>常见问题</small></span>
              </button>
            </div>
          </div>
        </div>
      </section>

      <!-- ==================== 歌曲池 ==================== -->
      <section id="tab-pool" class="tab hide">
        <div class="page-col">
          <div class="page-head">
            <div class="ph-row">
              <div>
                <h1>歌曲池</h1>
                <p>音频在 VODKA 的 music 目录。<b>补完歌不用退游戏</b>——新歌放进 music 后几秒内，游戏里的电台就能切到。</p>
              </div>
              <span class="path-chip" id="pool-path"></span>
            </div>
          </div>
          <div class="card tight">
            <div class="row pool-bar">
              <button class="btn tonal" onclick="openPlModal()" title="设置从哪些歌单挑歌（在当前页弹出窗口，不跳转）"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7h11M4 12h11M4 17h7"/><circle cx="18.5" cy="16" r="2.5"/><path d="M21 16V8"/></svg>歌单来源</button>
              <span class="qlabel">音质</span>
              <div class="seg" id="quality-seg"></div>
              <span class="qhint">下载新歌时使用的音质</span>
            </div>
            <details class="fold">
              <summary>更多操作（清空歌曲池）</summary>
              <div class="grow">
                <span class="ico-bubble dangerb"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"/></svg></span>
                <div class="gmain"><div class="gt">清空歌曲池</div><div class="gs">直接删除 music 里的全部音频文件（不可恢复），并清空播放记录</div></div>
                <div class="gtrail"><button class="btn danger sm" onclick="wipePool()">清空歌曲池</button></div>
              </div>
            </details>
          </div>
          <div class="card pool-list-card">
            <div class="pool-head">
              <div class="pool-title">
                <h2>歌曲列表</h2>
                <div class="sync-hint" id="pool-sync-hint" style="display:none"><span class="jdot run"></span><span id="pool-sync-text">正在同步歌曲…</span></div>
              </div>
              <div class="pool-head-tools">
                <div class="seg sm" id="pool-view-seg" title="切换歌曲列表的显示排版">
                  <button data-view="list" onclick="setPoolView('list')">列表</button>
                  <button data-view="grid" onclick="setPoolView('grid')">网格</button>
                </div>
                <button class="btn sm" id="pool-reload-btn" onclick="reloadPoolSongs()" title="重新扫描 music 文件夹（手动拖歌进来后点一下）">重新读取</button>
              </div>
            </div>
            <div id="pool-songs-wrap">
              <div class="pool-tools">
                <input type="text" id="pool-search" placeholder="搜索歌名 / 歌手（支持模糊、空格多词）" oninput="renderPoolSongs()">
                <div class="seg" id="pool-src-seg"></div>
              </div>
              <div class="selbar" id="pool-selbar">
                <label class="selall"><input type="checkbox" id="pool-selall" onchange="togglePoolSelAll(this)"><span>全选</span></label>
                <span class="muted small" id="pool-selcount">点歌或勾选复选框可多选</span>
                <div class="selbar-btns">
                  <button class="btn xs danger" id="pool-selbtn" onclick="deletePoolSongs()" style="display:none">批量删除</button>
                  <button class="btn xs" id="pool-selclear" onclick="clearPoolSel()" style="display:none">取消选择</button>
                </div>
              </div>
              <div class="songs" id="pool-songs"><div class="muted small" style="padding:10px">正在读取歌曲…</div></div>
            </div>
          </div>
        </div>
      </section>

      <!-- ==================== 任务输出 ==================== -->
      <section id="tab-jobs" class="tab hide">
        <div class="page-col">
          <div class="page-head">
            <h1>任务输出</h1>
            <p>任务输出与操作记录（收起再打开仍在）。「清除输出」只清本页；「导出日志」把任务输出、操作记录和面板 / 同步 / 歌词 / 游戏日志存为文本快照。</p>
          </div>
          <div class="card" id="job-card">
            <div class="job-head">
              <span class="jdot" id="job-dot"></span>
              <div>
                <div class="gt" id="job-title">还没有运行过任务</div>
                <div class="gs" id="job-sub"></div>
              </div>
              <div class="job-legend"><span class="lg step">步骤</span><span class="lg ok">成功</span><span class="lg warn">提示</span><span class="lg err">失败 / 异常</span></div>
              <div class="job-tools">
                <button class="btn xs" id="job-clear-btn" onclick="clearJobOutput()" title="清除当前显示的任务输出（不改日志文件）">清除输出</button>
                <button class="btn xs tonal" id="job-export-btn" onclick="exportJobLog()" title="导出任务输出 + 操作记录 + 面板/同步/歌词/游戏日志">导出日志</button>
              </div>
            </div>
            <pre id="joblog"><span class="jl dim">（还没有运行任务）</span></pre>
          </div>
        </div>
      </section>

      <!-- ==================== 关于（参考 Sunshine 帮助与关于） ==================== -->
      <section id="tab-about" class="tab hide">
        <div class="page-col about-col">
          <div class="page-head">
            <h1>关于</h1>
            <p>版本、更新与运行环境。</p>
          </div>
          <div class="about-top">
            <div class="about-brand">
              <div class="brand-main">
                <div class="about-mark" aria-hidden="true">
                  <svg viewBox="0 0 24 24" fill="none"><path d="M9 18V6.5l9-2v11" stroke="#fff" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/><circle cx="6.8" cy="18" r="2.6" fill="#fff"/><circle cx="15.8" cy="15.5" r="2.6" fill="#fff"/></svg>
                </div>
                <div>
                  <div class="brand-title"><span class="brand-name">GTA6云电台</span><span class="brand-ver">v__VERSION__</span></div>
                  <div class="brand-tag">把喜欢的歌，随身携带</div>
                </div>
              </div>
              <div class="brand-desc">多音源同步、逐字滚动歌词、离线歌词库 —— 把「我喜欢的音乐」变成游戏里的云电台。</div>
              <div class="brand-foot">
                <div class="about-upd">
                  <button class="about-upd-main" id="about-upd-main" onclick="aboutUpdGo()" title="检查更新 / 一键更新到最新版">
                    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 4v10M8 10l4 4 4-4M5 19h14"/></svg>
                    <span id="about-upd-t">v__VERSION__ · 检查更新</span>
                  </button>
                </div>
                <span class="brand-meta">GTA6 1.0.2.1 · VODKA · AGPL-3.0</span>
              </div>
              <svg class="brand-deco" viewBox="0 0 200 200" fill="none" aria-hidden="true">
                <circle cx="100" cy="100" r="86" stroke="currentColor" stroke-width="1.4"/>
                <circle cx="100" cy="100" r="62" stroke="currentColor" stroke-width="1.4"/>
                <circle cx="100" cy="100" r="38" stroke="currentColor" stroke-width="1.4"/>
              </svg>
            </div>
            <div class="about-side">
              <button class="about-action blue" onclick="openExt('github')" title="打开项目 GitHub 仓库主页">
                <span class="aa-ico"><svg viewBox="0 0 16 16" fill="currentColor"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.01 8.01 0 0 0 16 8c0-4.42-3.58-8-8-8z"/></svg></span>
                <span class="aa-txt"><b>GitHub 仓库</b><small>github.com/yixiaowang-laobo/netease-radio-mod</small></span>
                <svg class="aa-go" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M7 17 17 7M9 7h8v8"/></svg>
              </button>
              <button class="about-action pink" onclick="openChangelog()" title="查看完整更新日志">
                <span class="aa-ico"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M7 4h7l4 4v11a1 1 0 0 1-1 1H7a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1Z"/><path d="M14 4v4h4M9 12h6M9 16h4"/></svg></span>
                <span class="aa-txt"><b>更新日志</b><small>看看每个版本更新了什么</small></span>
                <svg class="aa-go" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12h14M13 6l6 6-6 6"/></svg>
              </button>
            </div>
          </div>
          <div class="about-mid">
            <div class="about-panel about-info">
              <div class="panel-eyebrow">面板信息</div>
              <div class="about-info-list">
                <div class="grow">
                  <span class="ico-bubble about-ico"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M12 11v5.5"/><circle cx="12" cy="7.8" r="1" fill="currentColor" stroke="none"/></svg></span>
                  <div class="gmain"><div class="gt">版本</div><div class="gs" id="about-ver-line">v__VERSION__ · GTA6 云电台 Mod</div></div>
                  <div class="gtrail"><button class="ico-btn" onclick="copyAboutVersion()" title="复制版本号" aria-label="复制版本号"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="8" y="8" width="11" height="12" rx="2.5"/><path d="M16 8V6.5A2.5 2.5 0 0 0 13.5 4h-6A2.5 2.5 0 0 0 5 6.5v8A2.5 2.5 0 0 0 7.5 17H8"/></svg></button></div>
                </div>
                <div class="grow">
                  <span class="ico-bubble about-ico"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M14.5 6.5a4 4 0 0 0-5.4 5.4L4 17l3 3 5.1-5.1a4 4 0 0 0 5.4-5.4l-2.3 2.3-2.5-2.5 2.3-2.3Z"/></svg></span>
                  <div class="gmain"><div class="gt">构建详情</div><div class="gs" id="about-build-line">GTA6 电台自定义 Mod · Python —</div></div>
                </div>
                <div class="grow">
                  <span class="ico-bubble about-ico"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="4.2"/><path d="M12 2.5v2.2M12 19.3v2.2M4.6 4.6l1.6 1.6M17.8 17.8l1.6 1.6M2.5 12h2.2M19.3 12h2.2M4.6 19.4l1.6-1.6M17.8 6.2l1.6-1.6"/></svg></span>
                  <div class="gmain"><div class="gt">界面主题</div><div class="gs">浅色 / 深色外观，手动切换后会记住。</div></div>
                  <div class="gtrail"><div class="seg sm" id="about-theme-seg">
                    <button type="button" data-th="light" onclick="setThemeChoice('light')">浅色</button>
                    <button type="button" data-th="dark" onclick="setThemeChoice('dark')">深色</button>
                  </div></div>
                </div>
              </div>
            </div>
            <div class="about-panel about-projects">
              <div class="panel-eyebrow">帮助与项目</div>
              <button class="proj-row" onclick="openHelp()">
                <span class="ico-bubble about-ico"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M9.6 9.2a2.5 2.5 0 1 1 3.7 2.2c-.8.5-1.3 1-1.3 1.9"/><circle cx="12" cy="16.6" r=".9" fill="currentColor" stroke="none"/></svg></span>
                <span class="proj-main"><span class="proj-t">帮助与说明</span><span class="proj-s">常见问题、联网说明与使用注意事项</span></span>
                <svg class="go-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m9 6 6 6-6 6"/></svg>
              </button>
              <button class="proj-row" onclick="openLogs()">
                <span class="ico-bubble about-ico"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M5 6h14M5 10h14M5 14h9M5 18h6"/></svg></span>
                <span class="proj-main"><span class="proj-t">日志与文件夹</span><span class="proj-s">同步 / 歌词 / 游戏日志 · 打开 music 文件夹</span></span>
                <svg class="go-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m9 6 6 6-6 6"/></svg>
              </button>
              <button class="proj-row" onclick="openExt('releases')">
                <span class="ico-bubble about-ico"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 4v10M8 10l4 4 4-4M5 19h14"/></svg></span>
                <span class="proj-main"><span class="proj-t">发布页</span><span class="proj-s">GitHub Releases · 查看全部版本 / 手动下载安装包</span></span>
                <svg class="go-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M7 17 17 7M9 7h8v8"/></svg>
              </button>
              <button class="proj-row" onclick="openExt('support')">
                <span class="ico-bubble about-ico"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 9h13v6a4 4 0 0 1-4 4H8a4 4 0 0 1-4-4z"/><path d="M17 10h1.5a2.5 2.5 0 0 1 0 5H17"/><path d="M8 4.5c0 1 .8 1.3.8 2.2M12 4.5c0 1 .8 1.3.8 2.2"/></svg></span>
                <span class="proj-main"><span class="proj-t">支持作者</span><span class="proj-s">爱发电 · afdian.com/a/yixiaowang196</span></span>
                <svg class="go-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M7 17 17 7M9 7h8v8"/></svg>
              </button>
            </div>
          </div>
          <div class="sec-title">运行环境</div>
          <div class="about-env" id="about-env"></div>
        </div>
      </section>

      <!-- ==================== 设置（二级导航 + 内容） ==================== -->
      <section id="tab-settings" class="tab hide">
        <div class="settings-wrap">
          <aside class="subnav" id="subnav">
            <button class="sub-item on" data-sub="accounts" onclick="go('settings','accounts')">
              <span class="ico-bubble"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="8" r="4"/><path d="M4.5 20c1.2-3.6 4-5.5 7.5-5.5s6.3 1.9 7.5 5.5"/></svg></span>
              <span class="sub-txt"><b>账号与音源</b><small>登录、切换音源</small></span>
            </button>
            <button class="sub-item" data-sub="playlists" onclick="go('settings','playlists')">
              <span class="ico-bubble"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7h11M4 12h11M4 17h7"/><circle cx="18.5" cy="16" r="2.5"/><path d="M21 16V8"/></svg></span>
              <span class="sub-txt"><b>歌单来源</b><small>勾选歌单、看歌</small></span>
            </button>
            <button class="sub-item" data-sub="lyrics" onclick="go('settings','lyrics')">
              <span class="ico-bubble"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M5 6h14M5 11h10M5 16h8"/><circle cx="17" cy="17" r="2"/><path d="M19 17v-5"/></svg></span>
              <span class="sub-txt"><b>歌词</b><small>预生成、重抓</small></span>
            </button>
            <button class="sub-item" data-sub="tools" onclick="go('settings','tools')">
              <span class="ico-bubble"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M14.5 6.5a4 4 0 0 0-5.4 5.4L4 17l3 3 5.1-5.1a4 4 0 0 0 5.4-5.4l-2.3 2.3-2.5-2.5 2.3-2.3Z"/></svg></span>
              <span class="sub-txt"><b>工具</b><small>安装、启动、清理</small></span>
            </button>
          </aside>
          <div class="subcontent">
            <div class="page-head">
              <h1 id="sub-title">账号与音源</h1>
              <p id="sub-desc">选择音源并登录账号；三家任选其一，全局生效</p>
            </div>

            <!-- 账号与音源 -->
            <div id="sub-accounts" class="subpage">
              <div class="sec-title">音源</div>
              <div class="group" id="prov-list"></div>
              <div class="pnote">
                <b>说明</b>
                <ul>
                  <li><b>网易云音乐</b>：除了扫码，还能自动复用本机「网易云音乐 PC 客户端」已登录的会话（装了客户端并登录即可，不用扫码）。</li>
                  <li><b>QQ 音乐 / 酷狗音乐</b>：必须扫码登录一次，登录态保存在本机（换包 / 重装不丢）。</li>
                  <li><b>登录用来做什么</b>：读你的歌单 + 取音频流（下载到本机）。只在本机保存登录信息，不存账号密码；点「退出登录」就删掉这家的登录态。</li>
                  <li><b>切换音源之后</b>：「歌单来源 / 同步」都按当前音源走，每个音源各自记住自己的歌单来源；歌曲池里已经下好的歌不受影响（歌曲列表带来源徽标，可按音源筛选）。</li>
                </ul>
              </div>
            </div>

            <!-- 歌单来源 -->
            <div id="sub-playlists" class="subpage hide">
              <div class="group">
                <div class="group-head">
                  <div>
                    <div class="gt">从哪些歌单里选歌</div>
                  </div>
                  <div class="row">
                    <button class="btn tonal sm" onclick="loadPlaylists(true)">重新读取</button>
                    <button class="btn primary sm" onclick="savePlaylists()">保存</button>
                  </div>
                </div>
                <div class="group-pad" style="padding-top:6px">
                  <div class="pl-src" id="pl-src"></div>
                  <div id="pl-status" class="muted small"></div>
                  <input type="text" id="pl-search" class="pl-search" placeholder="搜索歌单名称（支持模糊）…" oninput="applyPlFilter('pl')">
                  <div class="plist" id="pl-list"></div>
                </div>
              </div>
            </div>

            <!-- 歌词 -->
            <div id="sub-lyrics" class="subpage hide">
              <div class="stats" id="lyr-stats"></div>
              <p class="muted small" id="lyr-cache-note" style="margin:-4px 2px 12px"></p>
              <div class="card">
                <h2>歌词预生成</h2>
                <p class="sub">按「歌名 + 歌手」匹配，优先用歌曲来源音源、其余兜底；核对歌手和时长，过滤版权 / 标题行。</p>
                <div class="row">
                  <button class="btn primary" id="pregen-lyrics-btn" onclick="job('lyrics')">按现有歌曲预生成</button>
                  <button class="btn tonal" onclick="job('lyrics-refetch-all')">清空缓存并全部重抓</button>
                </div>
                <hr class="sep">
                <h3 style="margin-top:0">重抓指定歌词</h3>
                <div class="row">
                  <input type="text" id="lyr-kw" placeholder="歌名或歌手关键词" style="flex:1;min-width:200px">
                  <button class="btn tonal" onclick="refetchLyrics()">重抓</button>
                </div>
                <p class="muted small" style="margin:8px 0 0">某首歌歌词不对 / 缺失时用（支持模糊搜索）。</p>
              </div>
            </div>

            <!-- 工具 -->
            <div id="sub-tools" class="subpage hide">
              <div class="tiles" style="margin-bottom:14px">
                <div class="tile hact pink">
                  <span class="ico-bubble"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 4v10M8 10l4 4 4-4M5 19h14"/></svg></span>
                  <b>一键安装 / 更新</b><small>缺啥补啥：依赖 → Mod → 音量条配置，已是最新会跳过</small>
                  <button class="btn primary sm" onclick="job('first-install')">一键安装 / 更新</button>
                </div>
                <div class="tile hact blue">
                  <span class="ico-bubble"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M7 5.5v13l11-6.5-11-6.5Z"/></svg></span>
                  <b>启动游戏</b><small>拉起 VODKA 启动器</small>
                  <button class="btn primary sm" onclick="job('launch')">启动游戏</button>
                </div>
                <div class="tile hact mint">
                  <span class="ico-bubble"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M5 7h14M9 7V4.5h6V7M7 7l1 12.5h8L17 7M10 11v5M14 11v5"/></svg></span>
                  <b>一键清理</b><small id="tools-cln-sub">清理删歌回收站、旧备份、缓存等残留</small>
                  <button class="btn primary sm" onclick="openCleanup()">一键清理</button>
                </div>
              </div>
              <div class="pnote">
                <b>说明</b>
                <ul>
                  <li><b>一键安装 / 更新</b>：缺 Python 依赖才装、Mod 文件有变化才复制、<code>radio.ini</code> 改过才重新生成音量条配置；已是最新就跳过。</li>
                  <li><b>启动游戏</b>：直接拉起 VODKA 启动器。</li>
                  <li><b>一键清理</b>：先弹窗列出能清的残留和大小，确认后一次删掉 —— 删歌回收站（<code>removed-music</code>）、旧配置备份（<code>.mod_backup</code>）、更新前旧程序备份、旧版开发目录、Python 缓存 <code>__pycache__</code>、临时文件；<b>不会动</b> music 里的歌、歌词库、profiles、账号、设置和日志。</li>
                </ul>
              </div>
            </div>
          </div>
        </div>
      </section>
    </main>
  </div>
</div>
<div class="resize-grip" id="resize-grip"></div>

<div class="modal" id="qr-modal">
  <div class="box">
    <div class="st" id="qr-title">扫码登录</div>
    <div id="qr-choose" class="row" style="justify-content:center;gap:10px;margin:14px 0;display:none">
      <button class="btn primary" onclick="startLogin('qq','qq')">用 QQ 扫码</button>
      <button class="btn tonal" onclick="startLogin('qq','qqmusic')">用 QQ音乐 App 扫码</button>
    </div>
    <img id="qr-img" alt="二维码" style="display:none">
    <div id="qr-noimg" class="muted small hide">这个音源没有返回二维码图片，请用手机打开下面的链接扫码/授权。</div>
    <div class="qurl" id="qr-url"></div>
    <div class="st" id="qr-status" style="font-size:13px;font-weight:500"></div>
    <div class="row" id="qr-switch" style="justify-content:center;margin-top:8px;display:none">
      <button class="btn tonal sm" onclick="switchQqMode()">切换扫码方式</button>
    </div>
    <div class="row" style="justify-content:center;margin-top:12px">
      <button class="btn tonal" id="qr-refresh" onclick="refreshLogin()" style="display:none">刷新二维码</button>
      <button class="btn primary" id="qr-browser" onclick="startLogin('netease','browser')" style="display:none" title="扫码被风控 8821 时用：弹真实浏览器窗口正常登录，自动保存登录态">用浏览器登录</button>
      <button class="btn tonal" id="qr-client" onclick="clientLoginFromModal()" style="display:none">复用本机客户端登录</button>
      <button class="btn tonal" onclick="cancelLogin()">取消</button>
      <button class="btn primary" onclick="closeQr()">关闭</button>
    </div>
  </div>
</div>
<div class="modal" id="confirm-modal">
  <div class="box cbox">
    <div class="cico"><svg viewBox="0 0 24 24" fill="none"><path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v6M14 11v6" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg></div>
    <div class="st" id="cf-title">删除这首歌？</div>
    <div class="cname" id="cf-name"></div>
    <div class="cdesc" id="cf-desc"></div>
    <label class="cchk"><input type="checkbox" id="cf-noask"><span>下次不再提示</span></label>
    <div class="row" style="justify-content:center;margin-top:14px">
      <button class="btn tonal" id="cf-cancel" onclick="cfClose(false)">取消</button>
      <button class="btn danger solid" id="cf-ok" onclick="cfClose(true)">删除</button>
    </div>
  </div>
</div>
<!-- 旧版开发目录残留（docs / sdk / tools / mods / scripts/examples）：弹窗一键清理 -->
<div class="modal" id="dev-modal">
  <div class="box ibox">
    <div class="iico"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v6M14 11v6"/></svg></div>
    <div class="st">旧版留下了一些开发用目录</div>
    <div class="idesc" id="dv-lead">不影响使用，想清理可以一键删掉：</div>
    <div class="im-steps dvlist" id="dv-list"></div>
    <div class="imnote">这些是 VISE 的示例 / 文档 / 开发工具，游戏不会加载它们；一键清理只删这些目录，<b>不会动</b> VISE 运行必需的 profiles、脚本和插件。</div>
    <label class="cchk"><input type="checkbox" id="dv-noask"><span>以后不再提示</span></label>
    <div class="row" style="justify-content:center;margin-top:14px">
      <button class="btn tonal" onclick="closeDevModal(false)">先不清理</button>
      <button class="btn primary" onclick="devCleanup()">一键清理</button>
    </div>
  </div>
</div>
<!-- 工具页「一键清理」：列出可清理残留（名称 + 文件数 / 大小），确认后一次删掉 -->
<div class="modal" id="cleanup-modal">
  <div class="box ibox">
    <div class="iico"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M5 7h14M9 7V4.5h6V7M7 7l1 12.5h8L17 7M10 11v5M14 11v5"/></svg></div>
    <div class="st">一键清理残留</div>
    <div class="idesc" id="cl-lead">先扫描一下能清什么…</div>
    <div class="cllist" id="cl-list"><div class="cldone">正在扫描…</div></div>
    <div class="imnote">清理只删上面列出的残留，<b>不会动</b> music 里的歌、歌词库、profiles、登录账号、设置和日志；删掉的音频文件不可恢复。</div>
    <div class="row" style="justify-content:center;margin-top:14px">
      <button class="btn tonal" onclick="closeCleanup()">取消</button>
      <button class="btn primary" id="cl-ok" onclick="doCleanup()">一键清理</button>
    </div>
  </div>
</div>
<div class="modal" id="help-modal">
  <div class="box hbox">
    <div class="st">帮助与说明</div>
    <div class="help-list">
      <div class="hrow"><b>哪些操作需要联网</b><span>扫码登录、读歌单 / 看歌、抓歌词要联网；其余本地。</span></div>
      <div class="hrow"><b>删掉的歌能找回吗</b><span>不能，都是直接删除本地音频文件（不可恢复）。</span></div>
      <div class="hrow"><b>登录态</b><span>只在本机保存，不存账号密码，换包 / 重装不丢。</span></div>
      <div class="hrow"><b>需要联网装东西时</b><span>缺 Python 依赖自动补装（腾讯云 → 清华源）：同步、登录、读歌单时都会先补装；装不上会提示点「一键安装」。缺 Python 由「一键安装」引导下载。</span></div>
    </div>
    <div class="row" style="justify-content:center;margin-top:14px">
      <button class="btn primary" onclick="closeHelp()">知道了</button>
    </div>
  </div>
</div>
<div class="modal" id="logs-modal">
  <div class="box hbox lbox">
    <div class="st">文件夹与日志</div>
    <div class="row" style="margin-top:12px">
      <button class="btn tonal sm" onclick="openDir('music')">打开 music 文件夹</button>
    </div>
    <div class="row" style="margin-top:10px">
      <select id="log-sel" onchange="loadLog()">
        <option value="panel.log">panel.log（面板操作记录）</option>
        <option value="sync_radio.log">sync_radio.log（同步记录）</option>
        <option value="lyrics_pregen.log">lyrics_pregen.log（歌词生成出错时的记录）</option>
        <option value="vise.log">vise.log（游戏内 Mod 日志）</option>
      </select>
      <button class="btn sm" onclick="loadLog()">刷新日志</button>
    </div>
    <pre id="logview">正在读取…</pre>
    <p class="lnote">music = 游戏里电台播放的歌（自己拖进去也行，会自动登记）；panel.log = 面板操作记录（登录、删歌、改音质、任务起止、接口异常），sync_radio.log = 同步记录，lyrics_pregen.log = 歌词生成出错时才写的记录（正常为空，没内容是好事），vise.log = 进游戏后电台按键 / 歌词 / 播放操作。完整导出用「任务输出」页的「导出日志」。</p>
    <div class="row" style="justify-content:center;margin-top:14px">
      <button class="btn primary" onclick="closeLogs()">知道了</button>
    </div>
  </div>
</div>
<div class="modal" id="pl-modal">
  <div class="box plbox">
    <div class="plbox-head">
      <div class="st">歌单来源</div>
      <button class="btn tonal sm" onclick="loadPlaylists(true, 'plm')">重新读取</button>
    </div>
    <div class="pl-src" id="plm-src"></div>
    <div id="plm-status" class="muted small" style="margin-top:6px"></div>
    <input type="text" id="plm-search" class="pl-search" placeholder="搜索歌单名称（支持模糊）…" oninput="applyPlFilter('plm')">
    <div class="plist" id="plm-list"></div>
    <div class="row" style="justify-content:center;margin-top:14px">
      <button class="btn tonal" onclick="closePlModal()">取消</button>
      <button class="btn primary" onclick="savePlaylists('plm', true)">保存</button>
    </div>
  </div>
</div>
<div class="modal" id="install-modal">
  <div class="box ibox">
    <div class="iico"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 4v10M8 10l4 4 4-4M5 19h14"/></svg></div>
    <div class="st" id="im-title">首次使用先「一键安装」</div>
    <div class="idesc" id="im-lead"></div>
    <div class="im-steps" id="im-steps"></div>
    <div class="imnote" id="im-note"></div>
    <div class="row" style="justify-content:center;margin-top:16px">
      <button class="btn tonal" id="im-later" onclick="closeInstallPrompt()">稍后再说</button>
      <button class="btn primary" id="im-ok" onclick="installPromptGo()">一键安装</button>
    </div>
  </div>
</div>
<!-- 首次使用引导（登录提醒 / 导入歌单提醒）：只在第一次用的时候弹，后续打开不弹（记在 panel_ui.json 的 noask 里） -->
<div class="modal" id="guide-modal">
  <div class="box ibox">
    <div class="iico" id="gd-ico"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="8" r="4"/><path d="M4.5 20c1.2-3.6 4-5.5 7.5-5.5s6.3 1.9 7.5 5.5"/></svg></div>
    <div class="st" id="gd-title"></div>
    <div class="idesc" id="gd-lead"></div>
    <div class="im-steps" id="gd-steps"></div>
    <div class="imnote" id="gd-note"></div>
    <div class="row" style="justify-content:center;margin-top:16px">
      <button class="btn tonal" id="gd-later" onclick="closeGuide(false)">以后再说</button>
      <button class="btn primary" id="gd-ok" onclick="guideGo()">去登录</button>
    </div>
  </div>
</div>
<!-- 完整更新说明（本版更新弹窗点「查看完整更新说明」→ 本地直接看完整说明，不跳外站；没带说明才去发布页） -->
<div class="modal" id="ver-modal">
  <div class="box hbox vbox">
    <div class="st" id="ver-title">本版更新说明</div>
    <div class="vnote" id="ver-body"></div>
    <div class="row" style="justify-content:center;margin-top:14px">
      <button class="btn tonal" onclick="openExt('releases')">去发布页看</button>
      <button class="btn primary" onclick="closeVerNotes()">知道了</button>
    </div>
  </div>
</div>
<!-- 完整更新日志（关于页「更新日志」→ 本地看全部版本记录，不跳外站） -->
<div class="modal" id="changelog-modal">
  <div class="box hbox vbox">
    <div class="st">更新日志</div>
    <div class="vnote" id="changelog-body">正在读取…</div>
    <div class="row" style="justify-content:center;margin-top:14px">
      <button class="btn tonal" onclick="openExt('releases')">去发布页看</button>
      <button class="btn primary" onclick="closeChangelog()">知道了</button>
    </div>
  </div>
</div>
<!-- 公告详情（概览「公告」入口 → 开源与免费声明） -->
<div class="modal" id="notice-modal">
  <div class="box nbox">
    <div class="n-banner"></div>
    <div class="n-body">
      <h2 class="n-title">开源与免费声明</h2>
      <span class="n-tag">公告</span>
      <div class="n-text">GTA6云电台 Mod 是开源、免费的项目（AGPL-3.0 协议），代码全部公开在 GitHub。在本协议下，任何人都可以查看、学习和二次开发源码；修改或分发（包括打包成自己的版本）必须同样以 AGPL-3.0 开源、保留原作者署名，不能闭源倒卖或去掉署名。

本项目未授权任何个人、商家或自媒体账号售卖；如果你是付费购买的，请立即申请退款。

欢迎去 GitHub 看源码、提 issue 或点 Star。</div>
      <button class="n-link" onclick="openExt('github')">GitHub</button>
      <div class="n-actions">
        <button class="btn primary" onclick="openExt('support')"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" style="width:14px;height:14px"><path d="M14 4h6v6M20 4l-9 9"/><path d="M19 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1h5"/></svg>打开</button>
        <button class="btn tonal" onclick="closeNotice()">关闭</button>
      </div>
    </div>
  </div>
</div>
<!-- 歌词页：暂无歌词歌曲清单 -->
<div class="modal" id="missing-modal">
  <div class="box nbox">
    <div class="n-body">
      <h2 class="n-title">暂无歌词的歌曲</h2>
      <div class="n-text" id="missing-desc">下面这些歌在三个平台都没找到匹配歌词，游戏里显示「暂无歌词」占位；纯音乐、伴奏等本身无词的已排除。可点右侧「补歌词…」选这首歌的 .lrc 文件（带 [00:12.34] 时间标签），保存后自动重建歌词库。</div>
      <div class="missing-list" id="missing-list"></div>
      <div class="n-actions">
        <button class="btn tonal" onclick="closeMissing()">关闭</button>
      </div>
    </div>
  </div>
</div>
<!-- 自定义启动本地软件（快捷操作 → 添加 / 管理自定义软件…） -->
<div class="modal" id="capp-modal">
  <div class="box abox">
    <div class="st" id="ca-title">自定义软件</div>
    <div class="ca-lead">把本机软件（含桌面快捷方式）加进「快捷操作」。只保存路径，不移动 / 修改软件。</div>
    <div class="ca-list" id="ca-list"></div>
    <div class="ca-form">
      <label class="ca-lbl" for="ca-desktop">从桌面软件选（可选）</label>
      <select id="ca-desktop" onchange="caDesktopPick()"><option value="">— 选择桌面上的软件 —</option></select>
      <label class="ca-lbl" for="ca-name">显示名称</label>
      <input type="text" id="ca-name" placeholder="例如：Firefox" maxlength="40">
      <label class="ca-lbl" for="ca-path">软件路径（.exe / .lnk / .bat / .cmd）</label>
      <input type="text" id="ca-path" placeholder="例如 C:\Users\你\Desktop\Firefox.exe" maxlength="1000">
      <div class="row" style="margin-top:8px">
        <button class="btn tonal sm" onclick="caBrowse()">浏览…</button>
        <span class="muted small" id="ca-browse-note"></span>
      </div>
    </div>
    <div class="ca-err" id="ca-err"></div>
    <div class="row" style="justify-content:center;margin-top:14px">
      <button class="btn tonal" onclick="closeAppModal()">取消</button>
      <button class="btn primary" id="ca-save-btn" onclick="caSave()">保存</button>
    </div>
  </div>
</div>
<button class="jobpill" id="jobpill" onclick="jobPillGo()" title="查看任务输出">
  <span class="jdot" id="jobpill-dot"></span><span class="jp-label">任务输出</span><span class="jp-text" id="jobpill-text"></span>
</button>
<div class="toast" id="toast"></div>

<script>
const TOKEN = "__TOKEN__";
const UI0 = __UI_JSON__;
function saveUi(patch) {
  try { api("/api/ui", {method: "POST", body: patch}).catch(() => {}); } catch (e) {}
}

/* ---- 模糊搜索（全站搜索框共用） ----
   · 忽略大小写与常见标点（· - _ , 。 括号 引号 等）；
   · 空格分词：每个词都要命中（顺序随意，如「晴天 周杰伦」命中「晴天 - 周杰伦」）；
   · 词内允许跳字（子序列，如「周伦」→「周杰伦」）；
   · 兜底：3 个字以上且含中文时，只要查询里的字在文本里都有就命中（顺序不限，如「周杰伦晴天」→「晴天 - 周杰伦」）。
   返回分数：>=0 命中（越大越靠前），-1 不命中。 */
function fuzzyScore(text, query) {
  const clean = (x) => String(x == null ? "" : x).toLowerCase()
    .replace(/[·•\-_—–,，.。!！?？'"“”‘’()（）\[\]【】《》<>]/g, "");
  const raw = String(text == null ? "" : text).toLowerCase();
  const q = clean(query).trim();
  if (!q) return 0;
  const t = clean(raw);
  const tokens = q.split(/\s+/).filter(Boolean);
  if (t.indexOf(q) >= 0) return 1000 - t.indexOf(q);
  if (tokens.length > 1) {
    let total = 0;
    for (const tk of tokens) {
      const sc = fuzzyScore(raw, tk);
      if (sc < 0) return -1;
      total += sc;
    }
    return Math.floor(total / tokens.length * 0.9);
  }
  const t2 = t.replace(/\s+/g, ""), q2 = q.replace(/\s+/g, "");
  if (t2.indexOf(q2) >= 0) return 900 - t2.indexOf(q2);
  // 子序列（按顺序跳字）
  let i = 0, gap = 0, last = -1;
  for (const ch of q2) {
    const j = t2.indexOf(ch, i);
    if (j < 0) { gap = -1; break; }
    if (last >= 0) gap += (j - last - 1);
    last = j; i = j + ch.length;
  }
  if (gap >= 0) return 600 - Math.min(gap, 200);
  // 兜底：查询里的字在文本里都有（顺序不限）
  if (q2.length >= 3 && /[\u4e00-\u9fff]/.test(q2)) {
    const pool = t2.split("");
    let ok = true;
    for (const ch of q2) {
      const idx = pool.indexOf(ch);
      if (idx < 0) { ok = false; break; }
      pool.splice(idx, 1);
    }
    if (ok) return 300;
  }
  return -1;
}
function fuzzyMatch(text, query) { return fuzzyScore(text, query) >= 0; }
const $ = (s) => document.querySelector(s);
let ST = null, TAB = "overview", SUB = "accounts", PL = null, LOGIN = null, JOB_OFFSET = 0, JOB_ID = -1, LOGIN_POLL = null, JOB_POLL = null, LOGIN_MODE = "";
let PL_VIEW = "", PL_VIEW_BASE = "";   // 「歌单来源」正在查看的音源 / 当时面板的当前音源（切了当前音源就回到它）
// 最近一次「已看过结果」的任务 id（导航上的绿 / 红点 = 未读结果，进过任务输出页就消）
let POOL_LIVE_N = 0;   // 同步中在歌曲池页每隔几次轮询刷一次列表
let JOB_SEEN_ID = -1;
try { JOB_SEEN_ID = Number(sessionStorage.getItem("nr.jobSeen") || -1); } catch (e) {}
let OV = null, OV_PS = null, OV_LI = null;   // 概览用的缓存（OV = /api/overview 轻量统计；OV_PS/OV_LI 旧缓存兜底）

const SUB_META = {
  accounts: ["账号与音源", "选择音源并登录账号；三家任选其一，全局生效"],
  playlists: ["歌单来源", "从哪些歌单里挑歌；同步时按顺序去重合并"],
  lyrics: ["歌词", "离线歌词预生成；按来源音源优先查找，其余兜底"],
  tools: ["工具", "一键安装 / 更新、启动游戏、一键清理"]
};
const SEARCH = [
  {t: "overview", n: "概览", k: "概览 总览 状态 歌曲池 音源 快捷操作 自定义 启动 歌单来源 最近动态 帮助"},
  {t: "pool", n: "歌曲池", k: "歌曲池 歌曲列表 音质 清空 删除 网格 列表"},
  {t: "jobs", n: "任务输出", k: "任务输出 输出 日志 运行 进度 同步 安装 更新 歌词 成功 失败"},
  {t: "settings", sub: "accounts", n: "账号与音源", k: "账号 音源 登录 扫码 网易云 QQ 音乐 酷狗 退出 切换"},
  {t: "settings", sub: "playlists", n: "歌单来源", k: "歌单 来源 我喜欢 每日推荐 保存 看歌 加入歌曲池 扩容"},
  {t: "settings", sub: "lyrics", n: "歌词", k: "歌词 预生成 重抓 缓存 清空缓存"},
  {t: "settings", sub: "tools", n: "工具", k: "工具 安装 更新 部署 启动游戏 一键清理 清理 垃圾 缓存 备份 音量条 依赖"},
  {t: "about", n: "关于", k: "关于 版本 环境 目录 Python 依赖 帮助 说明 日志 文件夹 同步日志 歌词日志 打开 music"}
];

function toast(msg, ms) {
  const t = $("#toast"); t.textContent = msg; t.classList.add("on");
  clearTimeout(t._h); t._h = setTimeout(() => t.classList.remove("on"), ms || 2200);
}
/* 提示拼接用：后端已经给了完整人话时不再重复加前缀；空消息给兜底，不把 undefined / 英文异常甩给玩家 */
function _msg(e, fallback) {
  let m = "";
  if (e) m = (typeof e === "string") ? e : (e.message || e.msg || "");
  m = String(m == null ? "" : m).trim();
  return m || fallback || "操作没成功，请重试一次";
}
function _toastErr(prefix, e, fallback, ms) {
  const m = _msg(e, fallback);
  toast(m.indexOf(prefix) === 0 ? m : (prefix + m), ms || 2200);
}
async function api(path, opts) {
  opts = opts || {};
  const headers = {"X-NR-Token": TOKEN};
  let body;
  if (opts.body !== undefined) { headers["Content-Type"] = "application/json"; body = JSON.stringify(opts.body); }
  let r;
  try { r = await fetch(path, {method: opts.method || "GET", headers, body}); }
  catch (e) {
    // 连不上本地面板：多半是面板被关了 / 正在重启 —— 给玩家能看懂的话，详细原因记进日志
    reportBug("连不上面板服务：" + (e && e.message ? e.message : e));
    const err = new Error("连不上面板服务：面板可能被关闭或正在重启，请重新打开「GTA6云电台」后再试");
    err._reported = true;
    throw err;
  }
  let j = {};
  try { j = await r.json(); } catch (e) {}
  if (!r.ok) {
    const msg = j.error || (r.status === 403 ? "安全校验没通过，请刷新面板页面后再试"
      : r.status === 404 ? "面板没有这个接口（可能版本不一致，重启面板后再试）"
      : r.status >= 500 ? "面板内部出错了（" + r.status + "），重试一次；还不行请导出日志"
      : "面板返回了意外的结果（" + r.status + "），请重试一次");
    const err = new Error(msg);
    err._reported = true;   // 调用方自己会 toast / 提示，别让 unhandledrejection 再记一遍
    // 业务拒绝（400/409：参数不对、已有任务在运行、歌曲不在池里、没登录…）是操作被拒，
    // 不是脚本异常 —— 只 throw 让调用方 toast，不再往任务输出里塞一条永久的 [异常]
    // （2026-12-22 截图：每次任务跑完末尾都挂着两条 /api/login/client、/api/job/start 的 [异常]）。
    if (!(r.status === 400 || r.status === 409)) {
      reportBug("接口 " + path + " 出错：" + msg);
    }
    throw err;
  }
  return j;
}
function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
}
function fmtTime(s) { return s ? String(s).replace("T", " ") : ""; }
function fmtMB(mb) {
  mb = Number(mb || 0);
  if (mb >= 1024) return (mb / 1024).toFixed(mb >= 10240 ? 0 : 1) + " GB";
  return mb.toFixed(mb >= 100 ? 0 : 1) + " MB";
}

async function refresh(force) {
  try { ST = await api("/api/state"); } catch (e) { _toastErr("读取状态失败：", e, "请重新打开面板后再试"); return; }
  renderHeader(); renderBanner(); renderAccounts(); renderPool(); renderEnv();
  renderPlSources("pl"); renderPlSources("plm");
  if (ST.job && ST.job.running && !JOB_POLL) attachJob();
  if (TAB === "overview") { renderOverview(); loadOverview(); }
  if (TAB === "settings" && SUB === "lyrics") loadLyricsInfo();
  maybeFirstRunPrompt();
  maybeGuide("login");   // 装好 / 一键安装完成后：第一次用提醒登录；登录后提醒去歌曲池导入歌单
  maybeVersionGuide();   // 每版强制弹一次的「本版更新」弹窗（对所有用户，含已登录 / 池里有歌的老用户）
  maybeDevLeftovers();   // 旧版留下开发用目录（docs/sdk/tools…）→ 弹窗一键清理（每会话一次，可「不再提示」）
  _renderToolsCln();     // 工具页「一键清理」副标：可清理大小 / 文件数
  maybeAutoUpdCheck();   // 启动后自动检查一次更新（每会话一次，后台查不阻塞）
}
/* ---- 首次启动提示：还没装好（没部署 Mod / 缺 Python 依赖）→ 弹窗引导先点「一键安装」 ---- */
let FR_PROMPTED = false;    // 本次会话已经提示过（关掉后 / 轮询 refresh 不再弹）
function maybeFirstRunPrompt() {
  if (!ST || FR_PROMPTED) return;
  if (ST.job && ST.job.running) return;               // 正在跑一键安装 → 别来打扰
  if (ST.installed && ST.deps_ok) { FR_PROMPTED = true; return; }   // 已部署且依赖齐全 → 不用提示
  FR_PROMPTED = true;
  const m = $("#install-modal"); if (!m) return;
  const nr = !ST.has_runner, ni = !ST.installed, nd = !ST.deps_ok;
  // 弹窗文案按实际状态拼（VODKA 没找到 / 没部署 Mod / 缺依赖 三选一 + 缺啥）
  const lead = nr ? "先装好 VODKA 启动器（目录里有 vodka.exe），再点下面的一键安装。找不到会自动扫描磁盘。"
    : (ni ? "检测到 VODKA，但还没部署 Mod。点「一键安装」会依次：装 Python 依赖 → 部署 Mod → 生成音量条配置。"
          : "运行组件还没装齐。点「一键安装」会自动补装缺失的 Python 依赖。");
  // 只列「一键安装 / 更新」真会跑、且当前确实缺的步骤（别写完不干的活）
  const steps = [];
  if (ni) {
    if (nd) steps.push('<div><span class="im-dot"></span>安装 Python 依赖（requests / mutagen / cryptography / pillow）</div>');
    steps.push('<div><span class="im-dot"></span>部署 / 更新 Mod 到 VODKA 启动器</div>');
    steps.push('<div><span class="im-dot"></span>生成 PC 音量条配置（radio.ini 没改过会跳过）</div>');
  } else if (nd) {
    steps.push('<div><span class="im-dot"></span>安装 Python 依赖（requests / mutagen / cryptography / pillow）</div>');
    steps.push('<div><span class="im-dot"></span>部署 / 更新 Mod（已是最新会跳过）</div>');
    steps.push('<div><span class="im-dot"></span>生成 PC 音量条配置（radio.ini 没改过会跳过）</div>');
  }
  $("#im-title").textContent = "首次使用先「一键安装」";
  $("#im-lead").textContent = lead;
  $("#im-steps").innerHTML = steps.join("");
  const note = $("#im-note");
  note.style.display = nr ? "" : "none";
  note.textContent = nr ? "前提：GTA6 本体和 VODKA 启动器已装好（找不到时可把 AI安装指令.md 发给 AI 帮你装）。" : "";
  const lb = $("#im-later"); if (lb) lb.textContent = (nr || ni) ? "稍后再说" : "知道了";
  m.classList.add("on");
}
function closeInstallPrompt() { const m = $("#install-modal"); if (m) m.classList.remove("on"); }
function installPromptGo() { closeInstallPrompt(); job("first-install"); }
/* ---- 首次使用引导：登录提醒 → 导入歌单提醒 ----
   只在第一次用的时候弹（装好 / 一键安装完成后提醒登录；登录成功后提醒去歌曲池导入歌单），
   点「去…」跳对应页面；「以后再说」/ 遮罩 / Esc 也记为已提示 —— 都写进 panel_ui.json 的 noask，
   后续打开面板不再弹（next 下次换端口 / 重装也不丢）。 */
const GUIDE = {kind: ""};
const GUIDE_SEEN = {};   // 本次会话已经处理过的（避免 6 秒轮询重复写盘）
function _guideKey(k) { return k === "pool" ? "guide_pool" : "guide_login"; }
/* ---- 每版强制弹一次：本版更新说明（所有用户都弹，不看旧的 noask；只按版本号记一次） ---- */
const VER_GUIDE_SEEN = {};
function _verGuideKey() { return "guide_ver_" + String((ST && ST.version) || "").replace(/[^0-9.]/g, ""); }
function _verGuideMark() {
  const key = _verGuideKey();
  if (UI_NOASK[key] === 1) return;
  UI_NOASK[key] = 1;
  saveUi({noask: UI_NOASK});
}
function maybeVersionGuide() {
  if (!ST) return;
  if (GUIDE.kind) return;
  if (ST.job && ST.job.running) return;
  const im = $("#install-modal"); if (im && im.classList.contains("on")) return;
  const qr = $("#qr-modal"); if (qr && qr.classList.contains("on")) return;
  const key = _verGuideKey();
  if (UI_NOASK[key] === 1) return;
  if (VER_GUIDE_SEEN[key]) return;
  VER_GUIDE_SEEN[key] = 1;
  _openVerGuide();
}
function _verNotesSteps() {
  const raw = String((ST && ST.notes) || "").replace(/\r/g, "");
  if (!raw) return [];
  // 优先取「【这一版更新了什么】」到下一个【…】之间的条目；没有就取全文里像要点的行
  let seg = raw;
  const m = /【这一版更新了什么】([\s\S]*?)(?=\n【|$)/.exec(raw);
  if (m && m[1].trim()) seg = m[1];
  const out = [];
  for (const ln of seg.split("\n")) {
    const t = ln.trim();
    if (!t) continue;
    if (/^[=\-]{4,}$/.test(t)) continue;
    if (/^GTA6云电台 Mod/.test(t) || /^版本：/.test(t) || /^适用：/.test(t)) continue;
    if (/^【/.test(t)) continue;
    out.push(t);
    if (out.length >= 8) break;
  }
  return out;
}
function _openVerGuide() {
  const m = $("#guide-modal"); if (!m) return;
  GUIDE.kind = "ver";
  const v = (ST && ST.version) || "";
  $("#gd-ico").innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9z"/><path d="M18.5 15.5l.7 1.8 1.8.7-1.8.7-.7 1.8-.7-1.8-1.8-.7 1.8-.7z"/></svg>';
  $("#gd-title").textContent = "已更新到 v" + v;
  $("#gd-lead").textContent = "本版更新要点（每版只弹这一次，点「知道了」开始使用）：";
  const steps = _verNotesSteps();
  $("#gd-steps").innerHTML = (steps.length ? steps : ["本版有一些改进和小修复。"])
    .map(t => '<div><span class="im-dot"></span>' + esc(t) + '</div>').join("");
  $("#gd-note").textContent = "点「查看完整更新说明」看本版完整说明；更新说明只展示、不会执行任何东西。";
  $("#gd-ok").textContent = "知道了";
  $("#gd-later").textContent = "查看完整更新说明";
  // 注意：版本弹窗两个按钮的语义和登录/歌单引导相反 —— 主按钮「知道了」只关闭，
  // 次按钮「查看完整更新说明」才打开发布页（之前接反了：点它只是关掉弹窗，看着像页面消失）
  $("#gd-ok").onclick = _verGuideOk;
  $("#gd-later").onclick = _verGuideMore;
  m.classList.add("on");
}
function _verGuideOk() {
  const k = _guideClose();
  if (k !== "ver") return;
  _verGuideMark();
}
function _verGuideMore() {
  const k = _guideClose();
  if (k !== "ver") return;
  _verGuideMark();
  openVerNotes();
}
/* ---- 完整更新说明（本地直接看，不用跳外站；这个版本没带说明才去发布页） ---- */
function openVerNotes() {
  const m = $("#ver-modal"); if (!m) return;
  const raw = String((ST && ST.notes) || "").replace(/\r/g, "").trim();
  if (!raw) { toast("这个版本没带更新说明，帮你打开 GitHub 发布页", 3500); openExt("releases"); return; }
  const v = (ST && ST.version) || "";
  $("#ver-title").textContent = "已更新到 v" + v + " · 完整更新说明";
  const b = $("#ver-body");
  b.textContent = raw;
  b.scrollTop = 0;
  m.classList.add("on");
}
function closeVerNotes() { const m = $("#ver-modal"); if (m) m.classList.remove("on"); }
/* ---- 完整更新日志（关于页「更新日志」）---- */
function openChangelog() {
  const m = $("#changelog-modal"); if (!m) return;
  const b = $("#changelog-body");
  b.textContent = "正在读取…";
  m.classList.add("on");
  api("/api/changelog").then(r => {
    const raw = String((r && r.text) || "").replace(/\r/g, "").trim();
    b.textContent = raw || "这个版本没带更新日志，可以点「去发布页看」。";
    b.scrollTop = 0;
  }).catch(e => { b.textContent = "读取更新日志失败：" + _msg(e, "请稍后再试"); });
}
function closeChangelog() { const m = $("#changelog-modal"); if (m) m.classList.remove("on"); }
/* ---- 公告详情（概览「公告」入口）---- */
function openNotice() { const m = $("#notice-modal"); if (m) m.classList.add("on"); }
function closeNotice() { const m = $("#notice-modal"); if (m) m.classList.remove("on"); }
/* ---- 缺歌词歌曲清单（歌词页警示按钮）---- */
let MISSING_LYRICS = [], MISSING_LOADED = false;
/* 最近一次新鲜的歌词统计（/api/overview 的 lyrics 或 /api/lyrics-info，谁后到算谁）。
   2026-12-23 踩坑：歌词页的「有歌词」被 _refreshLyricsOk 拿旧的 OV / OV_LI 覆写（池子还停在
   旧歌词库的 30 首）→ 页面显示「当前歌曲池 52 首」却「有歌词 21 / 30 首」。现在口径数字只认这里。 */
let LYR_INFO = null;
function _noteLyricsInfo(li) {
  if (!li) return;
  // 池子或歌词库变了 → 旧的缺歌词清单作废（等 loadMissingLyrics 拉新的，别拿旧条数凑数）
  if (LYR_INFO && (li.pool !== LYR_INFO.pool || li.with_lyrics !== LYR_INFO.with_lyrics)) MISSING_LOADED = false;
  LYR_INFO = li;
}
/* 「有歌词」展示口径：歌曲池里排除「本该有歌词却找不到」的曲目后均为就绪
   （纯音乐等本身无词的已排除在 MISSING_LYRICS 外，不算缺歌词）；
   这样 245 / 246 与右上角「⚠ 1 首」完全自洽。加载前先用歌词库真实有词数兜底。 */
function _okLyrics(pool, li) {
  if (MISSING_LOADED && pool != null) return Math.max(0, pool - MISSING_LYRICS.length);
  return li && li.with_lyrics != null ? li.with_lyrics : null;
}
/* 手动补歌词：让玩家选一个 .lrc 文件 → 后端存到 tools\lyrics_manual → 自动重跑歌词预生成 */
function importManualLyrics(title, artist) {
  const inp = document.createElement("input");
  inp.type = "file";
  inp.accept = ".lrc,.txt,text/plain";
  inp.style.display = "none";
  inp.onchange = () => {
    const f = inp.files && inp.files[0];
    document.body.removeChild(inp);
    if (!f) return;
    if (f.size > 512 * 1024) { toast("歌词文件太大了（超过 512 KB）", 3500); return; }
    const rd = new FileReader();
    rd.onload = async () => {
      try {
        const bytes = new Uint8Array(rd.result);
        let bin = "";
        for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
        const r = await api("/api/lyrics/manual", {method: "POST", body: {title, artist, data_b64: btoa(bin)}});
        toast("已保存《" + title + "》歌词（" + r.lines + " 行），正在重建歌词库…", 5000);
        closeMissing();
        job("lyrics");
      } catch (e) {
        _toastErr("补歌词失败：", e, "请确认选的是带 [00:12.34] 时间标签的 .lrc 歌词文件", 6000);
      }
    };
    rd.onerror = () => toast("读取歌词文件失败，请重试", 3500);
    rd.readAsArrayBuffer(f);
  };
  document.body.appendChild(inp);
  inp.click();
}
function openMissingLyrics() {
  const m = $("#missing-modal");
  const list = $("#missing-list");
  if (list) {
    list.innerHTML = (MISSING_LYRICS || []).map(s =>
      '<div class="missing-row"><span class="mr-why">' + esc(s.why || "暂无歌词") + '</span>' +
      '<span class="mr-name">' + esc(s.title || "未命名") + (s.artist ? '<small>' + esc(s.artist) + '</small>' : '') + '</span>' +
      '<button class="btn tonal sm mr-add" data-t="' + esc(s.title || "") + '" data-a="' + esc(s.artist || "") + '"' +
      ' onclick="importManualLyrics(this.dataset.t, this.dataset.a)">补歌词…</button></div>'
    ).join("");
  }
  if (m) m.classList.add("on");
}
function closeMissing() { const m = $("#missing-modal"); if (m) m.classList.remove("on"); }
async function loadMissingLyrics() {
  let r;
  try { r = await api("/api/lyrics-missing"); } catch (e) { return; }
  MISSING_LYRICS = (r && r.songs) || [];
  MISSING_LOADED = true;
  const n = MISSING_LYRICS.length;
  const btn = $("#lyr-missing-btn");
  if (btn) btn.classList.toggle("hide", n === 0);
  const t = $("#lyr-missing-title");
  if (t) t.textContent = n + " 首";
  if (btn) btn.title = n + " 首歌暂无歌词 · 点击查看具体歌名";
  // 「有歌词」口径与缺歌词清单同步刷新（概览卡片 + 歌词页统计卡）
  _refreshLyricsOk();
}
function _refreshLyricsOk() {
  // 用最新一份歌词统计（LYR_INFO），不要回退到可能过期的 OV / OV_LI（会写出「21 / 30 首」这种旧数）
  const li = LYR_INFO || (OV && OV.lyrics) || OV_LI || {};
  const pool = li.pool != null ? li.pool : ((ST && ST.pool && ST.pool.disk) || 0);
  const ok = _okLyrics(pool, li);
  const set = (id, txt) => { const e = document.getElementById(id); if (e) e.textContent = txt; };
  if (ok != null && pool) {
    set("ov-lyrics", ok + " / " + pool);
    set("ov-lyrics-sub", ok >= pool ? "全部就绪" : (pool - ok) + " 首暂无歌词");
    const v = $("#lyr-ok-val"); if (v) v.innerHTML = ok + ' <small>/ ' + pool + ' 首</small>';
    const chips = $("#ov-hero-chips");
    if (chips && ST) chips.innerHTML = '<span class="mini-chip">' + esc(ST.provider_name) + '</span>' +
      '<span class="mini-chip">有歌词 ' + ok + '</span>' +
      '<span class="mini-chip">v' + esc(ST.version) + '</span>';
  }
}
function _guideMark(k) {
  const key = _guideKey(k);
  if (UI_NOASK[key] === 1) return;
  UI_NOASK[key] = 1;
  saveUi({noask: UI_NOASK});
}
function _guideLoggedIn() { return !!(ST && ST.accounts && Object.keys(ST.accounts).some(k => ST.accounts[k])); }
function maybeGuide(kind) {
  if (!ST) return;
  if (ST.job && ST.job.running) return;                       // 任务在跑 → 等它完
  if (GUIDE.kind) return;                                      // 已经开着一个引导弹窗
  const im = $("#install-modal"); if (im && im.classList.contains("on")) return;
  const qr = $("#qr-modal"); if (qr && qr.classList.contains("on")) return;
  if (kind === "login") {
    if (UI_NOASK["guide_login"] === 1) { maybeGuide("pool"); return; }
    if (_guideLoggedIn()) {
      if (!GUIDE_SEEN.login) { GUIDE_SEEN.login = 1; _guideMark("login"); }
      maybeGuide("pool"); return;
    }
    if (GUIDE_SEEN.login) return;                              // 本次会话已经弹过 / 处理过
    if (!(ST.installed && ST.deps_ok)) return;                 // 还没装好 → 先走「一键安装」弹窗
    _openGuide("login");
    return;
  }
  if (kind === "pool") {
    if (UI_NOASK["guide_pool"] === 1) return;
    const n = (ST.pool && ST.pool.count) || 0;
    if (n > 0) { if (!GUIDE_SEEN.pool) { GUIDE_SEEN.pool = 1; _guideMark("pool"); } return; }   // 池里已经有歌 → 不用提醒
    if (GUIDE_SEEN.pool) return;
    if (!_guideLoggedIn()) return;                              // 还没登录 → 先等登录提醒
    if (!(ST.installed && ST.deps_ok)) return;
    _openGuide("pool");
  }
}
function _openGuide(kind) {
  const m = $("#guide-modal"); if (!m) return;
  GUIDE.kind = kind;
  if (kind === "login") {
    $("#gd-ico").innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="8" r="4"/><path d="M4.5 20c1.2-3.6 4-5.5 7.5-5.5s6.3 1.9 7.5 5.5"/></svg>';
    $("#gd-title").textContent = "下一步：登录音乐账号";
    $("#gd-lead").textContent = "还没登录任何音源。登录后才能读取你的歌单，把歌下载进歌曲池。";
    $("#gd-steps").innerHTML =
      '<div><span class="im-dot"></span>点下面「去登录」跳到「账号与音源」页面</div>' +
      '<div><span class="im-dot"></span>三家任选其一：扫码登录（网易云装了 PC 客户端还能免扫码）</div>' +
      '<div><span class="im-dot"></span>登录成功后会自动提醒下一步：导入歌单</div>';
    $("#gd-note").textContent = "登录信息只保存在本机，不存账号密码；点「退出登录」就删掉。";
    $("#gd-ok").textContent = "去登录";
    $("#gd-later").textContent = "以后再说（不再提示）";
  } else {
    $("#gd-ico").innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7a2 2 0 0 1 2-2h4l2 2h6a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2z"/><path d="M12 11v5M9.5 13.5h5"/></svg>';
    $("#gd-title").textContent = "下一步：导入歌单";
    $("#gd-lead").textContent = "登录好了，但歌曲池还是空的。导入歌单后，歌单里的歌会下载进歌曲池，游戏里才听得到。";
    $("#gd-steps").innerHTML =
      '<div><span class="im-dot"></span>点下面「去歌曲池」跳到歌曲池页面</div>' +
      '<div><span class="im-dot"></span>点「歌单来源」，勾选歌单后点「保存」</div>' +
      '<div><span class="im-dot"></span>保存后自动把所选歌单的歌加入歌曲池</div>';
    $("#gd-note").textContent = "只提醒这一次；以后在「歌曲池 → 歌单来源」里随时能再加歌。";
    $("#gd-ok").textContent = "去歌曲池";
    $("#gd-later").textContent = "以后再说（不再提示）";
  }
  // 登录 / 歌单引导用原来的按钮语义（主按钮=去登录/去歌曲池，次按钮=以后再说）
  $("#gd-ok").onclick = guideGo;
  $("#gd-later").onclick = closeGuide;
  m.classList.add("on");
}
function _guideClose() {
  const m = $("#guide-modal"); if (m) m.classList.remove("on");
  const k = GUIDE.kind; GUIDE.kind = "";
  return k;
}
function closeGuide() {
  // 「以后再说」/ 遮罩 / Esc：不算完成，但记下 noask → 后续打开不再弹
  const k = _guideClose();
  if (!k) return;
  if (k === "ver") { _verGuideMark(); return; }
  GUIDE_SEEN[k === "pool" ? "pool" : "login"] = 1;
  _guideMark(k);
}
function guideGo() {
  const k = _guideClose();
  if (!k) return;
  if (k === "ver") { _verGuideMark(); return; }
  GUIDE_SEEN[k === "pool" ? "pool" : "login"] = 1;
  _guideMark(k);
  if (k === "login") {
    go("settings", "accounts");
    toast("选一个音源登录（扫码 / 复用本机客户端）");
  } else {
    go("pool");
    toast("点「歌单来源」勾选歌单，保存后自动加入歌曲池");
  }
}
/* ---- 外链（GitHub / 发布页 / 支持作者）：只传 key，URL 是后端固定常量 ---- */
async function openExt(key) {
  try {
    const r = await api("/api/open_url", {method: "POST", body: {key}});
    if (!r.ok) toast(r.error || "打不开链接，请稍后再试", 3000);
  } catch (e) { toast(_msg(e, "打不开链接，请检查默认浏览器设置后再试"), 3000); }
}

/* ---- 顶栏版本号旁：检查更新 / 一键更新小部件 ---- */
let UPD = {checking: false, check: null, installing: false, install: null, open: false, poll: null, auto: false};
function _updChip() {
  const c = $("#upd-chip"), t = $("#upd-chip-t");
  if (!c || !t) return;
  c.classList.remove("spin", "new", "err");
  const ins = UPD.installing ? (UPD.install || {}) : null;
  const ck = UPD.check || {};
  if (ins) {
    c.classList.add("spin");
    t.textContent = ins.state === "done" ? "更新完成" : ("更新中 " + (ins.pct || 0) + "%");
  } else if (UPD.checking) {
    c.classList.add("spin"); t.textContent = "检查中…";
  } else if (UPD.check && ck.ok && ck.newer) {
    c.classList.add("new"); t.textContent = "发现 v" + ck.version;
  } else if (UPD.check && ck.ok) {
    t.textContent = "已是最新";
  } else if (UPD.check && !ck.ok) {
    c.classList.add("err"); t.textContent = "检查失败";
  } else {
    t.textContent = "检查更新";
  }
}
function _renderAboutUpd() {
  const t = $("#about-upd-t"), btn = $("#about-upd-main");
  if (!t) return;
  const cur = (ST && ST.version) || "";
  const ck = UPD.check || {};
  const ins = UPD.installing ? (UPD.install || {}) : null;
  let label = "v" + cur + " · 检查更新";
  if (ins) label = ins.state === "done" ? "更新完成" : ("正在更新 " + (ins.pct || 0) + "%");
  else if (UPD.checking) label = "正在检查更新…";
  else if (UPD.check && ck.ok && ck.newer) label = "发现新版 v" + ck.version + " · 立即更新";
  else if (UPD.check && ck.ok) label = "v" + cur + " · 已是最新";
  t.textContent = label;
  if (btn) btn.disabled = !!(UPD.checking || UPD.installing);
}
function aboutUpdGo() {
  if (UPD.checking || UPD.installing) return;
  const ck = UPD.check || {};
  if (UPD.check && ck.ok && ck.newer && ck.version) { updInstall(ck.version); return; }
  updCheck(true);
}
function renderUpd() {
  _updChip();
  _renderAboutUpd();
  if (UPD.open) renderUpdDrop();
}
function updToggle(ev) {
  if (ev && ev.stopPropagation) ev.stopPropagation();
  UPD.open = !UPD.open;
  const d = $("#upd-drop"); if (d) d.classList.toggle("on", UPD.open);
  if (UPD.open) {
    renderUpdDrop();
    if (!UPD.checking && !UPD.installing && !UPD.check) updCheck(false);
  }
}
function updClose() {
  UPD.open = false;
  const d = $("#upd-drop"); if (d) d.classList.remove("on");
}
async function updCheck(manual) {
  if (UPD.checking || UPD.installing) return;
  UPD.checking = true; UPD.check = null; UPD.install = null;
  renderUpd();
  try {
    const r = await api("/api/update/check", {method: "POST", body: {}});
    if (r && r.busy) { UPD.checking = false; updPollStart(); return; }
    updPollStart();
  } catch (e) {
    UPD.checking = false;
    UPD.check = {ok: false, error: e.message || "检查更新失败"};
    renderUpd();
    if (manual) toast(_msg(UPD.check.error, "检查更新失败，请稍后再试"), 3500);
  }
}
async function maybeAutoUpdCheck() {
  // 启动后自动检查一次（每次打开面板只查一次；失败不打扰用户）
  if (UPD.auto) return;
  if (!ST || !ST.version) return;
  if (UPD.checking || UPD.installing || UPD.check) return;
  UPD.auto = true;
  // 刷新页面 / 重开面板：先接上后端已有的检查结果或正在跑的更新，不重复发检查请求
  try {
    const st = await api("/api/update/status");
    if (st && (st.checking || st.installing || st.check)) {
      UPD.checking = !!st.checking;
      UPD.check = st.check || null;
      UPD.installing = !!st.installing;
      UPD.install = st.install || null;
      renderUpd();
      if (UPD.checking || UPD.installing) updPollStart();
      return;
    }
  } catch (e) {}
  updCheck(false);
}
function updPollStart() {
  clearInterval(UPD.poll);
  UPD.poll = setInterval(updPoll, 500);
  updPoll();
}
async function updPoll() {
  let st;
  try { st = await api("/api/update/status"); } catch (e) { return; }
  const wasInstalling = UPD.installing;
  UPD.checking = !!st.checking;
  UPD.check = st.check || UPD.check;
  UPD.installing = !!st.installing;
  // 只有「本次 / 正在更新」才跟随后端的安装进度（避免上次失败的旧记录在下次检查时又弹一次 toast）
  if (UPD.installing || wasInstalling) UPD.install = st.install || UPD.install;
  if (!UPD.checking && !UPD.installing) { clearInterval(UPD.poll); UPD.poll = null; }
  renderUpd();
  const ins = UPD.install || {};
  if (UPD.installing || wasInstalling) {
    if (ins.state === "done" && !UPD._doneToast) {
      UPD._doneToast = true;
      toast(ins.text || "更新完成", 5000);
    }
    if (!UPD.installing && ins.state === "error" && UPD._errShown !== ins.at) {
      UPD._errShown = ins.at;
      _toastErr("更新失败：", ins.error, "请稍后再试，或到 GitHub 发布页手动下载", 6000);
    }
  }
}
async function updInstall(ver) {
  const ck = UPD.check || {};
  const ok = await confirmDialog({
    title: "更新到 v" + ver + "？",
    name: "当前 v" + ((ST && ST.version) || "") + " → v" + ver,
    desc: "会优先增量更新（只下变化的文件，通常只要几 MB，失败自动改用完整安装包），逐个校验 SHA256 后再覆盖程序文件；账号、设置、歌曲池、歌词都不会动。更新完面板会自动重新打开。",
    okText: "立即更新",
  });
  if (!ok) return;
  try {
    const r = await api("/api/update/install", {method: "POST", body: {version: ver}});
    if (!r.ok) { toast(r.error || "更新没能启动，请稍后再试", 4000); return; }
    UPD.installing = true; UPD._doneToast = false; UPD._errShown = null;
    UPD.install = {state: "download", text: "正在准备下载…", pct: 0, version: ver};
    renderUpd();
    updPollStart();
  } catch (e) { toast(_msg(e, "更新没能启动，请稍后再试"), 4000); }
}
function renderUpdDrop() {
  const d = $("#upd-drop"); if (!d) return;
  const cur = (ST && ST.version) || "";
  const ins = UPD.installing ? (UPD.install || {}) : null;
  const ck = UPD.check || {};
  let h = "";
  if (ins) {
    const st = ins.state || "";
    h += '<div class="ud-t">正在更新到 v' + esc(ins.version || "") + '</div>';
    h += '<div class="ud-s">' + esc(ins.text || "正在处理…") + '</div>';
    h += '<div class="upd-bar"><i style="width:' + Math.max(0, Math.min(100, ins.pct || 0)) + '%"></i></div>';
    if (st === "done") h += '<div class="ud-row"><button class="btn tonal sm" onclick="updClose()">关闭</button></div>';
    else h += '<div class="ud-s" style="margin-top:8px">账号、设置、歌曲池、歌词不会动；更新完面板会自动重新打开。</div>';
  } else if (UPD.checking) {
    h += '<div class="ud-t">正在检查更新…</div><div class="ud-s">正在从 GitHub 读取最新版本信息</div>';
  } else if (UPD.check && ck.ok && ck.newer) {
    h += '<div class="ud-t">发现新版本 v' + esc(ck.version) + '</div>';
    h += '<div class="ud-s">当前 v' + esc(cur) + ' → v' + esc(ck.version) + (ck.patch_size_mb ? ' · 增量更新约 ' + ck.patch_size_mb + ' MB（整包 ' + ck.size_mb + ' MB）' : (ck.size_mb ? ' · 安装包 ' + ck.size_mb + ' MB' : '')) + '</div>';
    if (ck.notes) h += '<div class="ud-s">' + esc(ck.notes.slice(0, 600)) + '</div>';
    h += '<div class="ud-row"><button class="btn tonal sm" onclick="updClose()">稍后</button>' +
         '<button class="btn primary sm" onclick="updInstall(\'' + esc(ck.version) + '\')">立即更新</button></div>';
  } else if (UPD.check && ck.ok) {
    h += '<div class="ud-t">已是最新版本</div>';
    h += '<div class="ud-s">当前 v' + esc(cur) + (ck.checked_at ? '（' + esc(ck.checked_at) + ' 检查）' : '') + '</div>';
    h += '<div class="ud-row"><button class="btn tonal sm" onclick="openExt(\'releases\')">发布页</button>' +
         '<button class="btn primary sm" onclick="updCheck(true)">重新检查</button></div>';
  } else if (UPD.check && !ck.ok) {
    h += '<div class="ud-t">检查更新失败</div>';
    h += '<div class="ud-s ud-err">' + esc(ck.error || "未知原因") + '</div>';
    h += '<div class="ud-row"><button class="btn tonal sm" onclick="updClose()">关闭</button>' +
         '<button class="btn primary sm" onclick="updCheck(true)">重试</button></div>';
  } else {
    h += '<div class="ud-t">检查更新</div><div class="ud-s">当前 v' + esc(cur) + '</div>' +
         '<div class="ud-row"><button class="btn primary sm" onclick="updCheck(true)">立即检查</button></div>';
  }
  d.innerHTML = h;
}

function renderHeader() {
  const p = ST.provider;
  const hp = $("#h-provider");
  hp.className = "status-chip p-" + p;
  const t = $("#h-provider-t"); if (t) t.textContent = ST.provider_name;
  const acc = (ST.accounts || {})[p];
  const ha = $("#h-account");
  ha.textContent = acc ? (acc.nickname || ("UID " + acc.uid)) : "未登录";
  ha.className = "status-chip" + (acc ? "" : " off");
}
function renderBanner() {
  const b = $("#banner");
  if (!ST.has_runner) {
    b.innerHTML = '<div class="banner"><b>还没找到 VODKA 启动器目录</b><span class="muted small">先装好 VODKA 启动器；找不到会自动扫描磁盘（也可以把 AI安装指令.md 丢给 AI 帮你装）。</span>' +
      '<button class="btn primary sm" onclick="job(\'first-install\')">一键安装</button></div>';
  } else if (!ST.installed) {
    b.innerHTML = '<div class="banner"><b>检测到 VODKA，但还没部署 Mod</b><span class="muted small">点右侧「一键安装」= 装依赖 + 部署 Mod + 生成音量条配置。</span>' +
      '<button class="btn primary sm" onclick="job(\'first-install\')">一键安装</button></div>';
  } else if (!ST.deps_ok) {
    b.innerHTML = '<div class="banner"><b>缺少 Python 依赖</b><span class="muted small">同步、登录、读歌单会自动补装；装不上就点右侧「一键安装」重试。</span>' +
      '<button class="btn primary sm" onclick="job(\'first-install\')">一键安装</button></div>';
  } else { b.innerHTML = ""; }
}
function renderAccounts() {
  const box = $("#prov-list"); if (!box) return;
  let h = "";
  for (const p of ST.providers) {
    const acc = (ST.accounts || {})[p.id];
    const cur = ST.provider === p.id;
    h += '<div class="grow' + (cur ? " cur" : "") + '">';
    h += '<span class="ico-bubble" style="background:color-mix(in srgb, var(--' + p.id + ') 16%, transparent);color:var(--' + p.id + ')"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3v10.5"/><circle cx="8.5" cy="16" r="3.2"/><path d="M12 7.5 18 6v8"/><circle cx="15.2" cy="14.2" r="2.8"/></svg></span>';
    h += '<div class="gmain"><div class="gt">' + esc(p.name) + (cur ? '<span class="tag">当前音源</span>' : '') + '</div>';
    if (acc) {
      // 账号行只显示「已登录 · 昵称 + VIP 标签」：不显示 UID，也不显示「更新于」时间（用户要求）
      h += '<div class="gs"><span class="ok">已登录</span> · ' + esc(acc.nickname || "?") +
           (acc.vip_label ? ' <span class="tag soft">' + esc(acc.vip_label) + '</span>' : '') + '</div>';
    } else {
      h += '<div class="gs"><span class="muted">未登录</span> · ' + esc(p.login) + '</div>';
    }
    h += '</div><div class="gtrail">';
    if (!cur) h += '<button class="btn tonal sm" onclick="setProvider(\'' + p.id + '\')">切换为当前音源</button>';
    // 已登录只留「退出登录」：想重新登录 / 换账号就退出后再扫码；未登录才给登录入口
    if (acc) {
      h += '<button class="btn danger sm" onclick="logout(\'' + p.id + '\')">退出登录</button>';
    } else {
      if (p.id === "netease") {
        // 本机没装 / 没登录过网易云 PC 客户端（没有 webapp* 数据目录）→ 按钮灰掉并说明原因，
        // 别让玩家点了再吃一条看不懂的「未找到客户端数据目录」错（2026-12-22 截图）
        const cc = ST.client_cookie || {};
        const ck = cc.found
          ? '复用本机网易云音乐 PC 客户端的登录态（扫码被风控时用）'
          : '没检测到本机网易云音乐 PC 客户端';
        h += '<button class="btn tonal sm" onclick="clientLogin(\'netease\')" title="' + esc(ck) + '"' +
             (cc.found === false ? ' style="opacity:.55"' : '') + '>复用本机客户端</button>';
      }
      h += '<button class="btn sm" onclick="startLogin(\'' + p.id + '\')">扫码登录</button>';
    }
    h += '</div></div>';
  }
  box.innerHTML = h;
}
function toggleProvDrop(ev) {
  if (ev) ev.stopPropagation();
  const d = $("#prov-drop"); if (!d) return;
  if (d.classList.contains("on")) { d.classList.remove("on"); return; }
  renderProvDrop();
  d.classList.add("on");
}
function closeProvDrop() { const d = $("#prov-drop"); if (d) d.classList.remove("on"); }
function renderProvDrop() {
  const d = $("#prov-drop"); if (!d) return;
  const cur = ST.provider;
  const accs = ST.accounts || {};
  let h = "";
  for (const p of (ST.providers || [])) {
    const acc = accs[p.id];
    const isCur = p.id === cur;
    h += '<button class="pitem p-' + p.id + '" onclick="pickProvider(\'' + p.id + '\')">' +
         '<span class="dot"></span><span class="pn">' + esc(p.name) + '</span>' +
         '<span class="ps' + (acc ? ' ok' : '') + '">' + (acc ? esc(acc.nickname || ("UID " + acc.uid)) : "未登录") + '</span>' +
         (isCur ? '<svg class="tick" viewBox="0 0 16 16" fill="none"><path d="m3.5 8.5 3 3 6-7" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>' : '') +
         '</button>';
  }
  h += '<div class="psep"></div><button class="pmanage" onclick="closeProvDrop();go(\'settings\',\'accounts\')">管理账号 / 扫码登录 →</button>';
  d.innerHTML = h;
}
async function pickProvider(p) {
  closeProvDrop();
  if (p === ST.provider) return;
  await setProvider(p);
}
async function setProvider(p) {
  try { const r = await api("/api/settings", {method: "POST", body: {provider: p}}); toast("已切换：" + r.changed.join("，")); await refresh(); }
  catch (e) { _toastErr("切换失败：", e, "请重试一次"); }
}
async function logout(p) {
  const pn = ((ST && ST.providers) || []).find(x => x.id === p);
  const ok = await confirmDialog({
    title: "退出登录？",
    name: pn ? pn.name : p,
    desc: "只删除本机保存的登录态，下次要用得重新扫码登录（歌单和已下载的歌不受影响）。",
    okText: "退出登录",
  });
  if (!ok) return;
  try { await api("/api/account/logout", {method: "POST", body: {provider: p}}); toast("已退出登录"); await refresh(); }
  catch (e) { _toastErr("操作失败：", e, "请重试一次"); }
}

/* ---- 扫码登录 ---- */
/* 顶栏「未登录」：跳到账号页，并直接弹出当前音源的扫码登录（已登录就只跳转管理页） */
function loginFromHeader() {
  go('settings', 'accounts');
  const p = (ST && ST.provider) || 'netease';
  const acc = ((ST && ST.accounts) || {})[p];
  if (!acc) startLogin(p);
}
function qqModeLabel(mode) { return mode === "qqmusic" ? "QQ音乐 App 扫码" : "QQ 扫码"; }
function depWaitHint() {
  // 依赖没装齐时后端会先同步补装（可能几秒~几十秒），先提示一下免得玩家以为卡住了
  if (ST && ST.deps_ok === false) toast("缺少 Python 依赖，正在自动补装，请稍候…", 8000);
}
async function startLogin(p, mode) {
  // QQ 音乐支持两种扫码：手机 QQ（默认）和 QQ 音乐 App；没指定就先让玩家选
  if (p === "qq" && !mode) {
    LOGIN = null; LOGIN_MODE = "";
    clearInterval(LOGIN_POLL); LOGIN_POLL = null;
    $("#qr-modal").classList.add("on");
    $("#qr-title").textContent = "扫码登录 · QQ 音乐";
    $("#qr-choose").style.display = "flex";
    $("#qr-switch").style.display = "none";
    const rf0 = $("#qr-refresh"); if (rf0) rf0.style.display = "none";
    const qc0 = $("#qr-client"); if (qc0) qc0.style.display = "none";
    const qb0 = $("#qr-browser"); if (qb0) qb0.style.display = "none";
    $("#qr-img").style.display = "none"; $("#qr-noimg").classList.add("hide");
    $("#qr-url").textContent = ""; $("#qr-status").textContent = "选择扫码方式";
    return;
  }
  depWaitHint();
  try { await api("/api/login/start", {method: "POST", body: {provider: p, mode: mode || ""}}); }
  catch (e) { toast(_msg(e, "登录没能开始，请重试一次")); return; }
  LOGIN = null; LOGIN_MODE = mode || "";
  $("#qr-modal").classList.add("on");
  $("#qr-choose").style.display = "none";
  $("#qr-title").textContent = (mode === "browser" ? "浏览器登录 · " : "扫码登录 · ") + ((ST && ST.providers || []).find(x => x.id === p) || {}).name + (p === "qq" ? "（" + qqModeLabel(mode) + "）" : "");
  $("#qr-img").style.display = "none"; $("#qr-noimg").classList.add("hide");
  $("#qr-url").textContent = ""; $("#qr-status").textContent = mode === "browser" ? "正在打开浏览器窗口…" : "正在获取二维码…";
  const rf = $("#qr-refresh"); if (rf) rf.style.display = "none";
  const qc = $("#qr-client"); if (qc) qc.style.display = "none";
  const qb = $("#qr-browser"); if (qb) qb.style.display = "none";
  const sw = $("#qr-switch");
  if (sw) {
    sw.style.display = (p === "qq") ? "flex" : "none";
    const sb = sw.querySelector("button");
    if (sb) sb.textContent = (mode === "qqmusic") ? "改用 手机 QQ 扫码" : "改用 QQ音乐 App 扫码";
  }
  clearInterval(LOGIN_POLL);
  LOGIN_POLL = setInterval(pollLogin, 1200);
  pollLogin();
}
function switchQqMode() {
  startLogin("qq", LOGIN_MODE === "qqmusic" ? "qq" : "qqmusic");
}
function refreshLogin() {
  const p = (LOGIN && LOGIN.provider) || (ST && ST.provider) || 'netease';
  startLogin(p, p === "qq" ? (LOGIN_MODE || "qq") : "");
}
async function clientLogin(p, fromModal) {
  depWaitHint();
  try {
    const r = await api("/api/login/client", {method: "POST", body: {provider: p || "netease"}});
    toast("登录成功：" + ((r.account || {}).nickname || ""));
    if (LOGIN) LOGIN.running = false;
    closeQr(); await refresh();
    if (TAB === "settings" && SUB === "playlists") loadPlaylists();
    maybeGuide("pool");
  } catch (e) { toast(_msg(e, "登录失败，请重试一次"), 4000); }
}
function clientLoginFromModal() {
  const p = (LOGIN && LOGIN.provider) || (ST && ST.provider) || "netease";
  clientLogin(p, true);
}
async function pollLogin() {
  let st;
  try { st = await api("/api/login/state"); } catch (e) { return; }
  LOGIN = st;
  $("#qr-status").textContent = st.message || st.status || "";
  if (st.qr) {
    if (st.qr.image) { $("#qr-img").src = st.qr.image; $("#qr-img").style.display = "block"; $("#qr-noimg").classList.add("hide"); }
    else { $("#qr-img").style.display = "none"; $("#qr-noimg").classList.remove("hide"); }
    $("#qr-url").textContent = st.qr.url || "";
  }
  const rf = $("#qr-refresh");
  if (rf) rf.style.display = (st.done && st.status !== "success" && st.status !== "stopped") ? "" : "none";
  const qc = $("#qr-client");
  if (qc) qc.style.display = (st.done && st.status !== "success" && st.status !== "stopped" && st.provider === "netease") ? "" : "none";
  const qb = $("#qr-browser");
  if (qb) qb.style.display = (st.provider === "netease" && st.status !== "success" && !(st.running && st.mode === "browser")) ? "" : "none";
  if (st.done) {
    clearInterval(LOGIN_POLL); LOGIN_POLL = null;
    if (st.status === "success") {
      toast("登录成功：" + ((st.account || {}).nickname || ""));
      closeQr(); await refresh();
      if (TAB === "settings" && SUB === "playlists") loadPlaylists();
      maybeGuide("pool");
    } else if (st.status !== "stopped") {
      $("#qr-status").textContent = "登录未完成：" + (st.message || "请重新获取二维码再试一次");
    } else {
      closeQr();
    }
  }
}
async function cancelLogin() {
  try { await api("/api/login/cancel", {method: "POST", body: {}}); } catch (e) {}
  if (LOGIN) LOGIN.running = false;
  clearInterval(LOGIN_POLL); LOGIN_POLL = null; closeQr();
}
function closeQr() {
  $("#qr-modal").classList.remove("on");
  clearInterval(LOGIN_POLL); LOGIN_POLL = null;
  // 关弹窗 = 放弃这次扫码：通知后端取消，别让旧登录流程占着（不然换音源登录会被挡住）
  if (LOGIN && LOGIN.running) {
    LOGIN.running = false;
    try { api("/api/login/cancel", {method: "POST", body: {}}).catch(() => {}); } catch (e) {}
  }
}

/* ---- 概览 ---- */
async function loadOverview() {
  try { OV = await api("/api/overview"); } catch (e) { /* 保留上次数据 */ }
  if (OV && OV.lyrics) _noteLyricsInfo(OV.lyrics);
  renderOverview();
  loadMissingLyrics();
}
function renderOverview() {
  if (!ST) return;
  const p = (OV && OV.pool) || ST.pool || {};
  const el = (id) => document.getElementById(id);
  const set = (id, txt) => { const e = el(id); if (e) e.textContent = txt; };
  const installed = !!ST.installed, hasRunner = !!ST.has_runner;
  const dot = el("ov-dot"); if (dot) dot.classList.toggle("warn", !installed);
  set("ov-status", !hasRunner ? "未找到 VODKA" : (installed ? "已部署 · 运行中" : "未部署 Mod"));
  const hn = el("ov-hero-num");
  if (hn) hn.innerHTML = (p.count != null ? p.count : "—") + ' <small>首</small>';
  set("ov-hero-sub", p.count != null ? ("磁盘 " + p.disk + " 首 · 占用 " + fmtMB(p.mb) + (p.mine ? " · 自己加的 " + p.mine + " 首" : "")) : "还没找到 music 目录");
  const li = LYR_INFO || (OV && OV.lyrics) || OV_LI || {};
  const lpool = li.pool != null ? li.pool : (p.disk || 0);
  const ok0 = _okLyrics(lpool, li);
  const chips = el("ov-hero-chips");
  if (chips) {
    chips.innerHTML = '<span class="mini-chip">' + esc(ST.provider_name) + '</span>' +
      '<span class="mini-chip">有歌词 ' + (ok0 != null ? ok0 : "—") + '</span>' +
      '<span class="mini-chip">v' + esc(ST.version) + '</span>';
  }
  set("ov-prov", ST.provider_name || "—");
  const acc = (ST.accounts || {})[ST.provider];
  // 当前音源副标：状态胶囊（已登录 / VIP / 未登录 + 去登录），不再把 UID·昵称拼成长句折行
  const psub = el("ov-prov-sub");
  if (psub) {
    if (acc) {
      psub.innerHTML = '<span class="ov-pills"><span class="ov-pill ok"><i></i>已登录</span>' +
        (acc.vip_label ? '<span class="ov-pill">' + esc(acc.vip_label) + '</span>' : '') + '</span>';
    } else {
      psub.innerHTML = '<span class="ov-pills"><span class="ov-pill warn"><i></i>未登录</span>' +
        '<button class="ov-plink" onclick="go(\'settings\',\'accounts\')">去登录 →</button></span>';
    }
  }
  const pacct = el("ov-prov-acct");
  if (pacct) pacct.textContent = acc ? (acc.nickname || "") : "";
  set("ov-lyrics", (ok0 != null ? ok0 : "—") + " / " + lpool);
  const _running = !!(((OV && OV.job) || ST.job || {}).running);
  set("ov-lyrics-sub", ok0 != null ? (ok0 >= lpool && lpool ? "全部就绪" : (MISSING_LOADED ? (lpool - ok0) + " 首暂无歌词" : (_running ? "正在处理中…" : "可在歌词页预生成"))) : "正在读取歌词库…");
  set("ov-space", fmtMB(p.mb));
  set("ov-space-sub", (p.count != null ? p.count : (p.disk != null ? p.disk : "—")) + " 首音频");
  const bar = el("ov-srcbar"), leg = el("ov-srclegend");
  if (bar && leg) {
    let cnt = null;
    const osrc = (OV && ((OV.pool && OV.pool.sources) || OV.sources)) || null;
    if (osrc) {
      cnt = {netease: 0, qq: 0, kugou: 0, local: 0};
      for (const k of Object.keys(cnt)) cnt[k] = Number(osrc[k] || 0);
    } else {
      const songs = (OV_PS && OV_PS.songs) || [];
      cnt = {netease: 0, qq: 0, kugou: 0, local: 0};
      for (const s of songs) { if (cnt[s.source] != null) cnt[s.source]++; }
    }
    const total = cnt.netease + cnt.qq + cnt.kugou + cnt.local;
    const meta = [["netease", "网易云", "var(--netease)"], ["qq", "QQ 音乐", "var(--qq)"], ["kugou", "酷狗", "var(--kugou)"], ["local", "自己加的", "var(--local)"]];
    // 堆叠条只画有歌的来源；图例固定列出全部 4 个音源（含 0，用户要求每个音源数量都显示）
    bar.innerHTML = total ? meta.filter(x => cnt[x[0]] > 0).map(x => '<i style="width:' + (cnt[x[0]] / total * 100).toFixed(2) + '%;background:' + x[2] + '"></i>').join("") : "";
    leg.innerHTML = meta.map(x => '<span><i style="background:' + x[2] + '"></i>' + x[1] + '<b>' + cnt[x[0]] + '</b></span>').join("");
  }
  const job = (OV && OV.job) || ST.job || {};
  const jt = el("ov-job-t"), js = el("ov-job-s");
  if (job.name) {
    if (job.running) { if (jt) jt.textContent = "正在运行：" + job.name; if (js) js.textContent = "进度可在左侧「任务输出」里看，完成后这里会更新"; }
    else { if (jt) jt.textContent = "上次任务：" + job.name + (job.code === 0 ? " · 成功" : " · 失败（退出码 " + job.code + "）"); if (js) js.textContent = "完整输出可在左侧「任务输出」里看"; }
  } else { if (jt) jt.textContent = "还没有运行过任务"; if (js) js.textContent = ""; }
}

/* ---- 歌单来源 ---- */
let PL_SONGS = {};   // 缓存 key（音源:pid）-> {loading} | {error} | {songs,count,truncated}（同页展开缓存，不重复请求）
let PL_OPEN = new Set();
function pidKey(pid) { return String(pid).replace(/[^a-zA-Z0-9_-]/g, "_"); }
function plCk(pid) { return (PL_VIEW || (PL && PL.provider) || "") + ":" + pid; }

function plEls(pfx) {
  return {
    list: document.getElementById(pfx + "-list"),
    status: document.getElementById(pfx + "-status"),
  };
}
/* 音源切换条：直接在「歌单来源」里切换要看哪个音源的歌单（不用先跑去「账号与音源」页） */
function renderPlSources(pfx) {
  const box = document.getElementById(pfx + "-src");
  if (!box) return;
  const cur = (ST && ST.provider) || "";
  const view = PL_VIEW || cur;
  const accs = (ST && ST.accounts) || {};
  const provs = (ST && ST.providers) || [];
  // 状态没变就不重绘（refresh 每 6 秒一次，别让按钮在鼠标下被替换掉）
  const sig = cur + "|" + view + "|" + provs.map(p => p.id + "=" + (accs[p.id] ? (accs[p.id].nickname || accs[p.id].uid || "1") : "")).join(",");
  if (box.dataset.sig === sig) return;
  box.dataset.sig = sig;
  let h = '<span class="lbl">音源</span>';
  for (const p of provs) {
    const acc = accs[p.id];
    h += '<button class="p-' + p.id + (p.id === view ? " on" : "") + '" onclick="switchPlView(\'' + p.id + '\',\'' + pfx + '\')"' +
         ' title="' + esc(acc ? ("已登录：" + (acc.nickname || ("UID " + acc.uid))) : "还没登录") + '">' +
         '<span class="dot"></span>' + esc(p.name) +
         (p.id === cur ? '<span class="tagx">当前</span>' : '') +
         (acc ? '' : '<span class="tagx">未登录</span>') +
         '</button>';
  }
  box.innerHTML = h;
}
async function switchPlView(p, pfx) {
  pfx = pfx || "pl";
  if (p === (PL_VIEW || "")) return;
  PL_VIEW = p;
  PL_SONGS = {}; PL_OPEN = new Set();
  const si = document.getElementById(pfx + "-search"); if (si) si.value = "";
  renderPlSources(pfx);
  await loadPlaylists(false, pfx);
}
/* 打开页面 / 弹窗时回到「当前音源」；保存后当前音源变了也回到它 */
function plResetView() { PL_VIEW = (ST && ST.provider) || ""; PL_VIEW_BASE = PL_VIEW; }
function plGoLogin(p, pfx) {
  if (pfx === "plm") closePlModal();
  go("settings", "accounts");
  startLogin(p);
}

function plRowHtml(r, sel, pfx) {
  const key = pfx + "-" + pidKey(r.pid);
  const on = sel.has(r.v) || (r.aliases || []).some(a => sel.has(a));
  // stale = 之前选的歌单 ID 在当前账号的歌单列表里找不到（多半是切换账号 / 音源前选的）
  const tip = r.stale ? ' title="当前账号的歌单里找不到它（可能是切换账号 / 音源前选的）；不需要的话取消勾选再保存"' : "";
  return '<div class="plrow' + (r.stale ? " stale" : "") + '"' + tip + '>' +
    '<label class="plmain"><input type="checkbox" class="pl-cb" value="' + esc(r.v) + '"' + (on ? " checked" : "") + '>' +
    '<span class="nm">' + esc(r.n) + '</span><span class="kind' + (r.stale ? " warn" : "") + '">' + esc(r.k) + '</span>' +
    (r.c !== "" ? '<span class="cnt">' + esc(r.c) + ' 首</span>' : '<span class="cnt"></span>') + '</label>' +
    (r.stale ? '<span class="pl-stale">当前账号无</span>' :
      '<button class="pl-exp" title="看看里面有哪些歌" data-pid="' + esc(r.pid) + '" data-key="' + esc(key) + '" onclick="togglePlSongs(this)"><span class="arr">▸</span><span class="lbl">看歌</span></button>') +
    '</div>' +
    (r.stale ? '' : '<div class="plsongs" id="pls-' + esc(key) + '"></div>');
}

function renderPlaylistRows(pfx) {
  const e = plEls(pfx);
  if (!e.list) return;
  const sel = new Set(PL.selected || []);
  const kindName = {fav: "喜欢", created: "我创建", collected: "收藏"};
  const pls = PL.playlists || [];
  const rows = [];
  // 后端返回的 fav 歌单（「我喜欢」）自带真实 id + 数量：用它，不再硬编码插一行 ——
  // 否则 QQ 下会同时出现「我喜欢的音乐（无数量）」+「我喜欢 46 首」两条重复。
  // 勾选值仍用 "fav"（和配置里的写法一致）；别名带上真实 id，兼容之前存过 id 的选择。
  const fav = pls.find(p => p.kind === "fav");
  if (fav) rows.push({v: "fav", pid: "fav", n: fav.name || "我喜欢的音乐", c: fav.count, k: "喜欢", aliases: [String(fav.id)]});
  else rows.push({v: "fav", pid: "fav", n: "我喜欢的音乐", c: "", k: "收藏"});
  if (PL.daily) rows.push({v: "daily", pid: "daily", n: "每日推荐", c: "", k: "推荐"});
  for (const p of pls) {
    if (p === fav) continue;
    rows.push({v: p.id, pid: p.id, n: p.name, c: p.count, k: kindName[p.kind] || p.kind});
  }
  const known = new Set(rows.map(r => r.v));
  let stale = 0;
  for (const t of (PL.selected || [])) {
    if (known.has(t)) continue;
    rows.push({v: t, pid: t, n: t, c: "", k: "其他账号", stale: true});
    stale++;
  }
  PL._stale = stale;
  e.list.innerHTML = rows.map(r => plRowHtml(r, sel, pfx)).join("");
  // 重新渲染后恢复展开状态
  for (const key of PL_OPEN) {
    if (key.indexOf(pfx + "-") !== 0) continue;
    const w = document.getElementById("pls-" + key);
    if (!w) continue;
    w.classList.add("on");
    const b = w.previousElementSibling && w.previousElementSibling.querySelector(".pl-exp");
    if (b) setExpBtn(b, true);
    const pid = b && b.dataset.pid;
    if (pid && PL_SONGS[plCk(pid)]) renderPlSongs(plCk(pid), key);
  }
}

function setExpBtn(btn, on) {
  if (!btn) return;
  btn.classList.toggle("open", on);
  const lbl = btn.querySelector(".lbl");
  if (lbl) lbl.textContent = on ? "收起" : "看歌";
}

/* 歌单搜索：按歌单名过滤（只隐藏行，不删 DOM —— 勾选 / 看歌展开状态不丢） */
function applyPlFilter(pfx) {
  pfx = pfx || "pl";
  const box = document.getElementById(pfx + "-list");
  if (!box) return;
  const inp = document.getElementById(pfx + "-search");
  const q = ((inp && inp.value) || "").trim();
  let shown = 0;
  for (const row of box.querySelectorAll(".plrow")) {
    const nm = (row.querySelector(".nm") || {}).textContent || "";
    const hit = !q || fuzzyMatch(nm, q);
    row.style.display = hit ? "" : "none";
    const songs = row.nextElementSibling;
    if (songs && songs.classList && songs.classList.contains("plsongs")) songs.style.display = hit ? "" : "none";
    if (hit) shown++;
  }
  let tip = box.querySelector(".pl-empty");
  if (q && !shown) {
    if (!tip) { tip = document.createElement("div"); tip.className = "pl-empty muted small"; tip.style.padding = "10px"; box.appendChild(tip); }
    tip.textContent = "没有匹配「" + q + "」的歌单";
  } else if (tip) tip.remove();
}

async function loadPlaylists(force, pfx) {
  pfx = pfx || "pl";
  if (force) {
    PL_SONGS = {}; PL_OPEN = new Set();
    const si = document.getElementById(pfx + "-search"); if (si) si.value = "";
  }
  const e = plEls(pfx);
  if (!e.list) return;
  const curProv = (ST && ST.provider) || "";
  // 面板当前音源变了（顶栏切换 / 保存时切换）→ 回到当前音源，不留在上次预览的音源上
  if (!PL_VIEW || PL_VIEW_BASE !== curProv) { PL_VIEW = curProv; PL_VIEW_BASE = curProv; }
  renderPlSources(pfx);
  e.list.innerHTML = '<div class="muted small" style="padding:10px">正在读取歌单…</div>';
  e.status.textContent = "";
  const q = PL_VIEW ? ("?provider=" + encodeURIComponent(PL_VIEW)) : "";
  depWaitHint();
  try { PL = await api("/api/playlists" + q); } catch (err) { e.list.innerHTML = ""; e.status.textContent = err.message; return; }
  if (PL && PL.provider) PL_VIEW = PL.provider;
  if (!PL_VIEW_BASE) PL_VIEW_BASE = PL.current || curProv;   // 首屏 ST 还没到时用接口返回的当前音源兜底
  renderPlSources(pfx);
  if (PL.error) {
    // 错误显示在列表上方（#pl-status）—— 原来写进 box 又被 renderManualOnly() 立刻覆盖，玩家看不到原因
    const acc = ((ST && ST.accounts) || {})[PL.provider];
    e.status.innerHTML = esc(PL.error) + (acc ? "" :
      ' <button class="btn tonal sm" onclick="plGoLogin(\'' + esc(PL.provider) + '\',\'' + pfx + '\')">去登录</button>');
    renderManualOnly(pfx); return;
  }
  renderPlaylistRows(pfx);
  applyPlFilter(pfx);
  const staleTip = PL._stale ? '；<span class="warn">另有 ' + PL._stale + ' 个之前选的歌单当前账号找不到（已标黄）</span>' : '';
  const swTip = (PL.provider !== (PL.current || curProv)) ? '；<span class="warn">保存后当前音源会切换为 ' + esc(PL.provider_name) + '</span>' : '';
  e.status.innerHTML = esc("正在查看：" + PL.provider_name + "；共 " + (PL.playlists || []).length + " 个歌单") + staleTip + swTip;
}

async function togglePlSongs(btn) {
  const pid = btn.dataset.pid, key = btn.dataset.key;
  const wrap = document.getElementById("pls-" + key);
  if (!wrap) return;
  if (PL_OPEN.has(key)) {
    PL_OPEN.delete(key); wrap.classList.remove("on"); setExpBtn(btn, false); return;
  }
  PL_OPEN.add(key); wrap.classList.add("on"); setExpBtn(btn, true);
  const ck = plCk(pid);
  if (PL_SONGS[ck]) { renderPlSongs(ck, key); return; }
  PL_SONGS[ck] = {loading: true};
  renderPlSongs(ck, key);
  const prov = PL_VIEW || (PL && PL.provider) || "";
  try {
    const r = await api("/api/playlist_songs?pid=" + encodeURIComponent(pid) + (prov ? "&provider=" + encodeURIComponent(prov) : ""));
    PL_SONGS[ck] = r.error ? {error: r.error} : {songs: r.songs || [], count: r.count || 0, truncated: !!r.truncated};
  } catch (err) { PL_SONGS[ck] = {error: err.message}; }
  renderPlSongs(ck, key);
}

function renderPlSongs(ck, key) {
  const wrap = document.getElementById("pls-" + key);
  if (!wrap) return;
  const st = PL_SONGS[ck] || {loading: true};
  if (st.loading) { wrap.innerHTML = '<div class="pls-tip">正在读取歌单里的歌…</div>'; return; }
  if (st.error) { wrap.innerHTML = '<div class="pls-tip err">' + esc(st.error) + '</div>'; return; }
  const songs = st.songs || [];
  if (!songs.length) { wrap.innerHTML = '<div class="pls-tip">这个歌单是空的</div>'; return; }
  let h = songs.map((s, i) => '<div class="plsong"><span class="no">' + (i + 1) + '</span>' +
    '<span class="nm">' + esc(s.name || "（未命名）") + '</span><span class="ar">' + esc(s.artists || "") + '</span></div>').join("");
  if (st.truncated) h += '<div class="pls-tip">歌单太长，只显示前 ' + songs.length + ' 首（共 ' + st.count + ' 首）</div>';
  wrap.innerHTML = h;
}

function renderManualOnly(pfx) {
  const e = plEls(pfx);
  if (!e.list) return;
  const sel = PL ? (PL.selected || []) : [];
  const nm = {fav: "我喜欢的音乐", daily: "每日推荐", all_mine: "我创建的全部歌单"};
  e.list.innerHTML = sel.map(t => '<div class="plrow"><label class="plmain"><input type="checkbox" class="pl-cb" value="' + esc(t) + '" checked><span class="nm">' + esc(nm[t] || t) + '</span></label></div>').join("");
}
async function savePlaylists(pfx, closeAfter) {
  pfx = pfx || "pl";
  const box = document.getElementById(pfx + "-list");
  const vals = box ? [...box.querySelectorAll(".pl-cb:checked")].map(c => c.value) : [];
  if (!vals.length) { toast("至少选一个歌单来源"); return; }
  if (PL && PL.error) { toast(PL.error); return; }
  const curProv = (ST && ST.provider) || "";
  const prov = PL_VIEW || (PL && PL.provider) || curProv;
  try {
    const body = {playlists: vals};
    if (prov && prov !== curProv) body.provider = prov;   // 只有真的切了音源才带上 provider
    const r = await api("/api/playlists", {method: "POST", body: body});
    toast("已保存：" + r.changed.join("，") + "；正在把所选歌单的歌加入歌曲池…");
    await refresh();
    if (closeAfter) closePlModal();
    if (!closeAfter && TAB === "settings" && SUB === "playlists") loadPlaylists(false, pfx);
    job("sync-all", null, {stay: true});
  } catch (err) { _toastErr("保存失败：", err, "请重试一次"); }
}

/* ---- 歌单来源弹窗（歌曲池里点「歌单来源」直接弹出，不跳页面） ---- */
function openPlModal() {
  const m = $("#pl-modal"); if (!m) return;
  m.classList.add("on");
  plResetView();
  loadPlaylists(false, "plm");
}
function closePlModal() { const m = $("#pl-modal"); if (m) m.classList.remove("on"); }

/* ---- 歌曲池 ---- */
let POOL_SONGS = null;   // /api/pool_songs 的结果（歌曲池里已入库的歌）
let POOL_SEL = new Set();   // 歌曲列表里勾选的 key（批量删除用）
let QUALITY_SIG = "", LYR_SIG = "";   // 数据没变不重绘（否则 6 秒轮询会让卡片/分段反复重播动画）
let POOL_SRC = "all";    // 来源筛选：all / netease / qq / kugou / local
const SRC_NAME = {netease: "网易云", qq: "QQ 音乐", kugou: "酷狗", local: "自己加的"};

// 歌曲列表显示排版：列表（带封面）/ 网格（默认，一屏更多歌）；记住上次选择（服务端 panel_ui.json）
let POOL_VIEW = UI0.poolView === "list" ? "list" : "grid";
function applyPoolView() {
  const seg = $("#pool-view-seg");
  if (seg) for (const b of seg.querySelectorAll("button")) b.classList.toggle("on", b.dataset.view === POOL_VIEW);
  const box = $("#pool-songs");
  if (box) box.classList.toggle("grid", POOL_VIEW === "grid");
}
function setPoolView(v) { POOL_VIEW = v === "grid" ? "grid" : "list"; saveUi({poolView: POOL_VIEW}); applyPoolView(); }

async function loadPoolSongs() {
  const box = $("#pool-songs");
  if (!box) return;
  if (!POOL_SONGS) box.innerHTML = '<div class="muted small" style="padding:10px">正在读取歌曲…</div>';
  try { POOL_SONGS = await api("/api/pool_songs"); }
  catch (e) { POOL_SONGS = {songs: [], count: 0, error: e.message}; }
  renderPoolSourceSeg();
  renderPoolSongs();
}
/* 手动「重新读取」：重新扫描 music 目录 + 歌曲记录，并给出结果提示 */
async function reloadPoolSongs() {
  const b = $("#pool-reload-btn");
  if (b) { b.disabled = true; b.textContent = "读取中…"; }
  await loadPoolSongs();
  if (b) { b.disabled = false; b.textContent = "重新读取"; }
  if (POOL_SONGS && POOL_SONGS.error) toast(_msg(POOL_SONGS.error, "读取歌曲池失败，请重试一次"), 3500);
  else toast("已重新读取：歌曲池共 " + ((POOL_SONGS && POOL_SONGS.count) || 0) + " 首");
}

function renderPoolSourceSeg() {
  const seg = $("#pool-src-seg");
  if (!seg || !POOL_SONGS) return;
  const songs = POOL_SONGS.songs || [];
  const cnt = {all: songs.length};
  for (const s of songs) cnt[s.source] = (cnt[s.source] || 0) + 1;
  const items = [["all", "全部"], ["netease", "网易云"], ["qq", "QQ 音乐"], ["kugou", "酷狗"], ["local", "自己加的"]]
    .filter(x => x[0] === "all" || cnt[x[0]]);
  if (!items.some(x => x[0] === POOL_SRC)) POOL_SRC = "all";
  seg.innerHTML = items.map(x => '<button class="' + (POOL_SRC === x[0] ? "on" : "") + '" onclick="setPoolSrc(\'' + x[0] + '\')">' +
    x[1] + ' ' + (cnt[x[0]] || 0) + '</button>').join("");
}

function setPoolSrc(s) { POOL_SRC = s; renderPoolSourceSeg(); renderPoolSongs(); }

let POOL_VISIBLE = [];   // 当前筛选 / 搜索后看到的歌（全选只作用于这些）
function _poolFiltered() {
  const q = (($("#pool-search") || {}).value || "").trim();
  const all = (POOL_SONGS && POOL_SONGS.songs) || [];
  const list = all.filter(s => POOL_SRC === "all" || s.source === POOL_SRC);
  if (!q) return list;
  const scored = [];
  for (const s of list) {
    const sc = Math.max(
      fuzzyScore(s.title || "", q),
      fuzzyScore((s.title || "") + " " + (s.artists || ""), q),
      fuzzyScore(s.artists || "", q) - 20
    );
    if (sc >= 0) scored.push([sc, s]);
  }
  scored.sort((a, b) => b[0] - a[0]);
  return scored.map(x => x[1]);
}
function updatePoolSelUi() {
  const all = (POOL_SONGS && POOL_SONGS.songs) || [];
  const keys = new Set(all.map(s => s.key));
  for (const k of [...POOL_SEL]) if (!keys.has(k)) POOL_SEL.delete(k);   // 已不在池里的清掉
  const vis = POOL_VISIBLE || [];
  const visSel = vis.filter(s => POOL_SEL.has(s.key)).length;
  const cb = $("#pool-selall");
  if (cb) {
    cb.disabled = !vis.length;
    cb.checked = vis.length > 0 && visSel === vis.length;
    cb.indeterminate = visSel > 0 && visSel < vis.length;
  }
  const cnt = $("#pool-selcount");
  if (cnt) cnt.textContent = POOL_SEL.size ? ("已选 " + POOL_SEL.size + " 首" + (POOL_SEL.size !== visSel ? "（当前列表 " + visSel + " 首）" : "")) : "点歌或勾选复选框可多选";
  const b = $("#pool-selbtn");
  if (b) { b.disabled = false; b.style.display = POOL_SEL.size ? "" : "none"; b.textContent = "批量删除（" + POOL_SEL.size + "）"; }
  const c = $("#pool-selclear");
  if (c) c.style.display = POOL_SEL.size ? "" : "none";
}
function togglePoolSel(cb) {
  const k = cb.dataset.key;
  if (cb.checked) POOL_SEL.add(k); else POOL_SEL.delete(k);
  const row = cb.closest(".songrow"); if (row) row.classList.toggle("sel", cb.checked);
  updatePoolSelUi();
}
function togglePoolSelAll(cb) {
  for (const s of (POOL_VISIBLE || [])) { if (cb.checked) POOL_SEL.add(s.key); else POOL_SEL.delete(s.key); }
  renderPoolSongs();
}
function clearPoolSel() { POOL_SEL.clear(); renderPoolSongs(); }
function renderPoolSongs() {
  const box = $("#pool-songs");
  if (!box || !POOL_SONGS) return;
  applyPoolView();
  if (POOL_SONGS.error) { box.innerHTML = '<div class="muted small" style="padding:10px">' + esc(POOL_SONGS.error) + '</div>'; updatePoolSelUi(); return; }
  const all = POOL_SONGS.songs || [];
  const songs = _poolFiltered();
  POOL_VISIBLE = songs;
  updatePoolSelUi();
  if (!songs.length) {
    if (all.length) {
      box.innerHTML = '<div class="muted small" style="padding:10px">没有匹配的歌曲</div>';
    } else {
      box.innerHTML = '<div class="pool-empty">' +
        '<div class="pe-t">歌曲池是空的</div>' +
        '<div class="row"><button class="btn primary sm" onclick="openPlModal()">去歌单来源</button>' +
        '<button class="btn tonal sm" onclick="openDir(\'music\')">打开 music 文件夹</button></div>' +
        '</div>';
    }
    return;
  }
  box.innerHTML = songs.map(s => {
    const on = POOL_SEL.has(s.key);
    return '<label class="songrow' + (on ? " sel" : "") + '" title="点击选中 / 取消">' +
      '<input type="checkbox" class="scb-cb" data-key="' + esc(s.key) + '"' + (on ? " checked" : "") + ' onchange="togglePoolSel(this)">' +
      '<div class="scover"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M9 18V6.5l9-2v11"/><circle cx="6.8" cy="18" r="2.6"/><circle cx="15.8" cy="15.5" r="2.6"/></svg></div><div class="smain">' +
      '<div class="stitle">' + esc(s.title || "（未命名）") + '</div>' +
      '<div class="smeta">' + esc(s.artists || "未知歌手") +
      '<span class="src src-' + esc(s.source) + '">' + esc(SRC_NAME[s.source] || s.source) + '</span>' +
      (s.mb ? ' · ' + s.mb + ' MB' : '') + '</div></div></label>';
  }).join("");
}
async function deletePoolSongs() {
  const keys = [...POOL_SEL];
  if (!keys.length) { toast("先勾选要删除的歌"); return; }
  const ok = await confirmDialog({
    title: "删除选中的 " + keys.length + " 首歌？",
    name: keys.length <= 3 ? keys.map(k => { const s = (POOL_SONGS.songs || []).find(x => x.key === k); return s ? (s.title + (s.artists ? " - " + s.artists : "")) : k; }).join("\n") : "",
    desc: "会直接删除本地音频文件（不可恢复）。",
    okText: "删除 " + keys.length + " 首",
  });
  if (!ok) return;
  const b = $("#pool-selbtn");
  if (b) { b.disabled = true; b.textContent = "删除中…"; }
  try {
    const r = await api("/api/pool/delete_batch", {method: "POST", body: {keys: keys}});
    toast("已删除 " + (r.count || keys.length) + " 首" + (r.skipped ? "（" + r.skipped + " 首已不在池里）" : ""));
    POOL_SEL.clear();
    await Promise.all([loadPoolSongs(), refresh()]);
  } catch (e) {
    _toastErr("批量删除失败：", e, "请重试一次", 3500);
    updatePoolSelUi();
  }
}

/* ---- 快捷操作（概览）：用户可自定义放哪些，最多 6 个；存服务端 panel_ui.json（跨端口/重启记住） ---- */
const QA_MAX = 6;
const QA_SVG = {
  playlists: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7h11M4 12h11M4 17h7"/><circle cx="18.5" cy="16" r="2.5"/><path d="M21 16V8"/></svg>',
  launch: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M7 5.5v13l11-6.5-11-6.5Z"/></svg>',
  music: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7a2 2 0 0 1 2-2h4l2 2h6a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2z"/></svg>',
  pool: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3 4 7l8 4 8-4-8-4Z"/><path d="m4 12 8 4 8-4M4 17l8 4 8-4"/></svg>',
  jobs: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M5 6h14M5 10h14M5 14h9M5 18h6"/></svg>',
  lyrics: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M5 6h14M5 11h10M5 16h8"/><circle cx="17" cy="17" r="2"/><path d="M19 17v-5"/></svg>',
  accounts: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="8" r="4"/><path d="M4.5 20c1.2-3.6 4-5.5 7.5-5.5s6.3 1.9 7.5 5.5"/></svg>',
  tools: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M14.5 6.5a4 4 0 0 0-5.4 5.4L4 17l3 3 5.1-5.1a4 4 0 0 0 5.4-5.4l-2.3 2.3-2.5-2.5 2.3-2.3Z"/></svg>',
  logs: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M5 6h14M5 10h14M5 14h9M5 18h6"/></svg>',
  app: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><rect x="3.5" y="5" width="17" height="12" rx="2.5"/><path d="M9 20h6M12 17v3"/></svg>',
  theme: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M20.5 14.2A8.5 8.5 0 0 1 9.8 3.5a8.5 8.5 0 1 0 10.7 10.7z"/></svg>',
  about: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M12 11v5.5"/><circle cx="12" cy="7.8" r="1" fill="currentColor" stroke="none"/></svg>'
};
const QA_DEFS = [
  {id: "playlists", label: "歌单来源", run: "go('settings','playlists')"},
  {id: "launch", label: "启动游戏", run: "job('launch')"},
  {id: "music", label: "打开 music 文件夹", run: "openDir('music')"},
  {id: "pool", label: "歌曲池", run: "go('pool')"},
  {id: "jobs", label: "任务输出", run: "go('jobs')"},
  {id: "lyrics", label: "歌词", run: "go('settings','lyrics')"},
  {id: "accounts", label: "账号与音源", run: "go('settings','accounts')"},
  {id: "tools", label: "工具", run: "go('settings','tools')"},
  {id: "logs", label: "日志与文件夹", run: "openLogs()"},
  {id: "theme", label: "切换深色 / 浅色", run: "toggleTheme()"},
  {id: "about", label: "关于", run: "go('about')"}
];
const QA_DEFAULT = ["playlists", "launch", "music"];
let QA_LIST = QA_DEFAULT.slice();
let QA_EDIT = false;
let APP_LIST = (Array.isArray(UI0.customApps) ? UI0.customApps : []).filter(a => a && a.id && a.name && a.path);
let CA_EDIT = "", CA_DESKTOP = [];
if (Array.isArray(UI0.quickActions)) {
  const seen = new Set();
  QA_LIST = UI0.quickActions.filter(x => { if (!qaDef(x) || seen.has(x)) return false; seen.add(x); return true; }).slice(0, QA_MAX);
}
function qaAllDefs() {
  const out = QA_DEFS.slice();
  APP_LIST.forEach(a => out.push({id: "app:" + a.id, label: a.name, run: "launchApp('" + a.id + "')", custom: true}));
  return out;
}
function qaDef(id) {
  if (String(id).indexOf("app:") === 0) {
    const aid = String(id).slice(4);
    const a = APP_LIST.find(x => x.id === aid);
    return a ? {id: "app:" + a.id, label: a.name, run: "launchApp('" + a.id + "')", custom: true} : null;
  }
  return QA_DEFS.find(d => d.id === id);
}
function qaSvg(id) { return String(id).indexOf("app:") === 0 ? QA_SVG.app : (QA_SVG[id] || ""); }
function qaSave() { saveUi({quickActions: QA_LIST}); }
function qaCloseDrop() { const d = $("#qbar-drop"); if (d) { d.classList.remove("on"); d.innerHTML = ""; } }
function renderQaDrop() {
  const d = $("#qbar-drop"); if (!d) return;
  const left = qaAllDefs().filter(x => !QA_LIST.includes(x.id));
  let h = left.length
    ? left.map(x => '<button onclick="qaAdd(\'' + x.id + '\')">' + qaSvg(x.id) + '<span>' + esc(x.label) + '</span></button>').join("")
    : '<div class="qbar-drop-tip">所有快捷操作都已经放上去了</div>';
  h += '<div class="qbar-sep"></div><button class="qbar-manage" onclick="openAppModal()">' + QA_SVG.app + '<span>添加 / 管理自定义软件…</span></button>';
  d.innerHTML = h;
}
function renderQuickbar() {
  const box = $("#qbar-items"); if (!box) return;
  const bar = $("#quickbar"); if (bar) bar.classList.toggle("editing", QA_EDIT);
  const eb = $("#qbar-edit"), et = $("#qbar-edit-t");
  if (eb) eb.classList.toggle("on", QA_EDIT);
  if (et) et.textContent = QA_EDIT ? "完成" : "自定义";
  let h = "";
  QA_LIST.forEach((id, i) => {
    const d = qaDef(id); if (!d) return;
    h += '<span class="qbar-item"><button class="qbtn' + (i === 0 ? " primary" : "") + '" onclick="' + d.run + '" title="' + esc(d.label) + '">' + qaSvg(d.id) + '<span>' + esc(d.label) + '</span></button>' +
      (QA_EDIT ? '<button class="qbar-x" title="移除" onclick="qaRemove(\'' + d.id + '\')"><svg viewBox="0 0 12 12"><path d="M2.5 6h7" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg></button>' : '') +
      '</span>';
  });
  if (QA_EDIT) {
    const full = QA_LIST.length >= QA_MAX;
    h += '<button class="qbar-add" onclick="qaToggleDrop()"' + (full ? ' disabled title="最多 ' + QA_MAX + ' 个，先移除一个再添加"' : '') + '>' +
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M12 5v14M5 12h14"/></svg>' + (full ? "最多 " + QA_MAX + " 个" : "添加") + '</button>';
  }
  box.innerHTML = h;
  const d = $("#qbar-drop");
  if (!QA_EDIT) qaCloseDrop();
  else if (d && d.classList.contains("on")) renderQaDrop();
}
function qaRemove(id) {
  QA_LIST = QA_LIST.filter(x => x !== id);
  qaSave(); renderQuickbar();
  const d = $("#qbar-drop"); if (d && d.classList.contains("on")) renderQaDrop();
}
function qaAdd(id) {
  if (QA_LIST.length >= QA_MAX || QA_LIST.includes(id)) return;
  QA_LIST.push(id); qaSave(); renderQuickbar();
  if (QA_LIST.length >= QA_MAX) qaCloseDrop(); else renderQaDrop();
}
function qaToggleDrop() {
  const d = $("#qbar-drop"); if (!d) return;
  if (d.classList.contains("on")) { qaCloseDrop(); return; }
  if (QA_LIST.length >= QA_MAX) { toast("最多放 " + QA_MAX + " 个快捷操作，先移除一个再添加"); return; }
  renderQaDrop(); d.classList.add("on");
}
function toggleQbarEdit() {
  QA_EDIT = !QA_EDIT;
  if (!QA_EDIT) qaCloseDrop();
  renderQuickbar();
}
/* ---- 自定义启动本地软件（快捷操作 → 添加 / 管理自定义软件…）---- */
async function launchApp(id) {
  try {
    const r = await api("/api/apps/launch", {method: "POST", body: {id}});
    if (r && r.name) toast("正在启动：" + r.name, 2200);
  } catch (e) { toast(_msg(e, "启动失败，请检查软件路径是否还在"), 4000); }
}
function caErr(msg) { const e = $("#ca-err"); if (e) e.textContent = msg || ""; }
function renderAppList() {
  const box = $("#ca-list"); if (!box) return;
  if (!APP_LIST.length) { box.innerHTML = '<div class="muted small">还没有自定义软件，在下面添加一个（可以从桌面软件里选）。</div>'; return; }
  box.innerHTML = APP_LIST.map(a =>
    '<div class="ca-item"><div class="ci-main"><div class="ci-name">' + esc(a.name) + '</div>' +
    '<div class="ci-path" title="' + esc(a.path) + '">' + esc(a.path) + '</div></div>' +
    '<button class="btn tonal sm" onclick="caEdit(\'' + a.id + '\')">编辑</button>' +
    '<button class="btn sm" onclick="caDelete(\'' + a.id + '\')">删除</button></div>').join("");
}
function renderDesktopPick() {
  const sel = $("#ca-desktop"); if (!sel) return;
  sel.innerHTML = '<option value="">— 选择桌面上的软件 —</option>' +
    CA_DESKTOP.map((a, i) => '<option value="' + i + '">' + esc(a.name) + '</option>').join("");
}
function caDesktopPick() {
  const sel = $("#ca-desktop"); if (!sel) return;
  const i = parseInt(sel.value, 10);
  const a = Number.isFinite(i) ? CA_DESKTOP[i] : null;
  if (!a) return;
  caErr("");
  const p = $("#ca-path");
  if (p) p.value = a.path;
  const n = $("#ca-name");
  if (n && (!n.value.trim() || CA_EDIT)) n.value = a.name;
}
function caResetForm() {
  CA_EDIT = ""; caErr("");
  const n = $("#ca-name"), p = $("#ca-path"), t = $("#ca-title"), b = $("#ca-save-btn"), d = $("#ca-desktop");
  if (n) n.value = "";
  if (p) p.value = "";
  if (t) t.textContent = "自定义软件";
  if (b) { b.textContent = "保存"; b.disabled = false; }
  if (d) d.value = "";
}
function openAppModal() {
  qaCloseDrop();
  const m = $("#capp-modal"); if (!m) return;
  caResetForm();
  const note = $("#ca-browse-note");
  if (note) note.textContent = (window.pywebview && window.pywebview.api && window.pywebview.api.pick_app)
    ? "可以浏览任意位置，或直接粘贴完整路径" : "当前是浏览器模式：从上面桌面列表选，或直接粘贴完整路径";
  m.classList.add("on");
  loadApps();
}
function closeAppModal() { const m = $("#capp-modal"); if (m) m.classList.remove("on"); }
async function loadApps() {
  try {
    const r = await api("/api/apps");
    APP_LIST = (r && r.apps) || [];
    CA_DESKTOP = (r && r.desktop) || [];
    renderAppList(); renderDesktopPick(); renderQuickbar();
  } catch (e) { caErr(_msg(e, "读取自定义软件列表失败，请稍后再试")); }
}
function caEdit(id) {
  const a = APP_LIST.find(x => x.id === id); if (!a) return;
  CA_EDIT = id; caErr("");
  $("#ca-title").textContent = "编辑自定义软件";
  $("#ca-save-btn").textContent = "保存修改";
  $("#ca-name").value = a.name || "";
  $("#ca-path").value = a.path || "";
  $("#ca-name").focus();
}
async function caDelete(id) {
  const a = APP_LIST.find(x => x.id === id); if (!a) return;
  const ok = await confirmDialog({title: "删除这个自定义软件？", name: a.name, desc: "只从面板移除快捷方式，不会删除软件本身。", okText: "删除"});
  if (!ok) return;
  try {
    const r = await api("/api/apps/delete", {method: "POST", body: {id}});
    APP_LIST = (r && r.apps) || [];
    if (r && Array.isArray(r.quickActions)) QA_LIST = r.quickActions.filter(x => qaDef(x));
    if (CA_EDIT === id) caResetForm();
    await loadApps();
    toast("已删除自定义软件：" + a.name);
  } catch (e) { caErr(_msg(e, "删除失败，请稍后再试")); }
}
async function caBrowse() {
  const apiObj = window.pywebview && window.pywebview.api;
  if (!apiObj || !apiObj.pick_app) { toast("当前窗口不支持浏览文件：从上面的桌面列表选，或直接粘贴完整路径"); return; }
  try {
    const p = await apiObj.pick_app();
    if (!p) return;
    caErr("");
    $("#ca-path").value = p;
    if (!$("#ca-name").value.trim()) {
      const base = String(p).split(/[\\/]/).pop() || "";
      $("#ca-name").value = base.replace(/\.[^.]+$/, "").slice(0, 40);
    }
  } catch (e) { toast("没有选到文件，可以直接粘贴完整路径"); }
}
async function caSave() {
  const name = ($("#ca-name").value || "").trim();
  const path = ($("#ca-path").value || "").trim();
  if (!path) { caErr("请先填写软件路径，或从桌面软件里选一个"); return; }
  caErr("");
  const wasEdit = !!CA_EDIT;
  const btn = $("#ca-save-btn");
  if (btn) { btn.disabled = true; btn.textContent = "保存中…"; }
  try {
    const r = await api("/api/apps/save", {method: "POST", body: {id: CA_EDIT || "", name, path}});
    APP_LIST = (r && r.apps) || APP_LIST;
    const app = r && r.app;
    let added = false;
    if (app && !wasEdit && !QA_LIST.includes("app:" + app.id) && QA_LIST.length < QA_MAX) {
      QA_LIST.push("app:" + app.id); qaSave(); added = true;
    }
    renderQuickbar();
    toast(wasEdit ? "已保存修改" : (added ? "已添加并放到快捷操作" : "已保存（快捷操作已满，可在「自定义」里替换）"));
    closeAppModal();
  } catch (e) {
    caErr(_msg(e, "保存失败，请检查路径和名称"));
    if (btn) { btn.disabled = false; btn.textContent = wasEdit ? "保存修改" : "保存"; }
  }
}

/* ---- 页面内确认弹窗（替代原生 confirm：没有「127.0.0.1 显示」标题，可勾选不再提示） ---- */
let CF_RESOLVE = null;
let UI_NOASK = Object.assign({}, UI0.noask || {});
function confirmDialog(opt) {
  opt = opt || {};
  const noask = opt.noAskKey || "";
  if (noask && UI_NOASK[noask] === 1) return Promise.resolve(true);
  const m = $("#confirm-modal");
  m.dataset.key = noask;
  $("#cf-title").textContent = opt.title || "确认";
  $("#cf-name").textContent = opt.name || "";
  $("#cf-name").style.display = opt.name ? "" : "none";
  $("#cf-desc").textContent = opt.desc || "";
  $("#cf-ok").textContent = opt.okText || "确定";
  $("#cf-cancel").textContent = opt.cancelText || "取消";
  const chk = $("#cf-noask");
  chk.checked = false;
  chk.parentElement.style.display = noask ? "" : "none";
  m.classList.add("on");
  return new Promise(res => { CF_RESOLVE = res; });
}
function cfClose(ok) {
  const m = $("#confirm-modal");
  const key = m.dataset.key || "";
  if (ok && key && $("#cf-noask").checked) {
    UI_NOASK[key] = 1;
    saveUi({noask: UI_NOASK});
  }
  m.classList.remove("on");
  const r = CF_RESOLVE; CF_RESOLVE = null;
  if (r) r(!!ok);
}

function renderPool() {
  const p = ST.pool;
  if (!p) return;
  const pp = $("#pool-path"); if (pp) pp.textContent = ST.music_dir || "";
  const seg = $("#quality-seg");
  if (seg) {
    const cur = (ST.prefs && ST.prefs.quality) || "exhigh";
    const qsig = cur + "|" + JSON.stringify(ST.qualities || []);
    if (qsig !== QUALITY_SIG) {
      QUALITY_SIG = qsig;
      seg.innerHTML = (ST.qualities || []).map(q => '<button class="' + (q[0] === cur ? "on" : "") + '" onclick="setQuality(\'' + q[0] + '\')">' + esc(q[1]) + '</button>').join("");
    }
  }
  if (!JOB_POLL) updateJobUI(ST.job);
}
async function setQuality(q) {
  try { await api("/api/settings", {method: "POST", body: {quality: q}}); toast("音质已设为 " + q); await refresh(); }
  catch (e) { _toastErr("设置失败：", e, "请重试一次"); }
}
async function wipePool() {
  const p = ST && ST.pool ? ST.pool : {};
  const cnt = p.count || 0;
  const ok = await confirmDialog({
    title: "清空歌曲池？",
    name: cnt ? (cnt + " 首" + (p.mb != null ? " · " + fmtMB(p.mb) : "")) : "",
    desc: "会直接删除 music 里的全部音频文件（不可恢复），并清空播放记录。",
    okText: "清空歌曲池",
  });
  if (!ok) return;
  job("wipe", null, {stay: true});
}

/* ---- 歌词 ---- */
async function loadLyricsInfo() {
  let li;
  try { li = await api("/api/lyrics-info"); } catch (e) { return; }
  _noteLyricsInfo(li);
  const box = $("#lyr-stats"); if (!box) return;
  const lsig = JSON.stringify(li);
  if (lsig === LYR_SIG) {
    // 2026-12-23：数据没变不重绘，但缺歌词清单 / 「有歌词」口径仍要跟上——
    // 旧代码这里直接 return，一旦 MISSING_LOADED 被重置或还没加载过就再也不刷新了
    if (!MISSING_LOADED) loadMissingLyrics();
    return;
  }
  LYR_SIG = lsig;
  const ok = _okLyrics(li.pool, li);
  let h = '<div class="stat"><div class="k">当前歌曲池</div><div class="v">' + li.pool + ' <small>首</small></div></div>';
  h += '<div class="stat stat-lyr"><button class="lyr-warn-tag hide" id="lyr-missing-btn" onclick="openMissingLyrics()" title="点击查看暂无歌词的歌曲">' +
       '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/><path d="M12 9v4"/><circle cx="12" cy="17" r=".8" fill="currentColor" stroke="none"/></svg><span id="lyr-missing-title">无歌词</span></button>' +
       '<div class="k">有歌词</div><div class="v" id="lyr-ok-val">' + (ok != null ? ok : li.with_lyrics) + ' <small>/ ' + li.pool + ' 首</small></div></div>';
  for (const r of (li.libs || [])) {
    const base = String(r.root || "").split(/[\\/]/).filter(Boolean).pop() || "歌词库";
    h += '<div class="stat" title="' + esc(r.root) + '"><div class="k">歌词库（' + esc(base) + '）</div><div class="v">' + (r.lib_bytes ? (r.lib_bytes / 1024).toFixed(0) + ' <small>KB 库</small>' : '<small>未生成</small>') +
         ' · ' + r.png + ' <small>张图</small></div></div>';
  }
  box.innerHTML = h;
  const note = $("#lyr-cache-note");
  if (note) note.textContent = "歌词缓存（历史累计）：" + li.cache + " 首";
  _refreshLyricsOk();
  loadMissingLyrics();
}
function refetchLyrics() {
  const kw = $("#lyr-kw").value.trim();
  if (!kw) { toast("请输入歌名或歌手关键词"); return; }
  job("lyrics-refetch", {keyword: kw});
}

/* ---- 工具 ---- */
function _ico(svg) { return '<span class="ico-bubble">' + svg + '</span>'; }
function renderEnv() {
  if (!ST) return;
  const vline = $("#about-ver-line");
  if (vline) vline.textContent = "v" + (ST.version || "—") + " · GTA6 云电台 Mod";
  const bline = $("#about-build-line");
  if (bline) bline.textContent = "GTA6 电台自定义 Mod · Python " + (ST.python || "—") + " · " + (ST.deps_ok ? "依赖齐全" : "缺少部分依赖");
  const acc = (ST.accounts || {})[ST.provider];
  const pool = ST.pool || {};
  const env = $("#about-env");
  if (env) {
    const ico = (s) => '<span class="ico-bubble about-ico">' + s + '</span>';
    const cards = [
      [ico('<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3v10.5"/><circle cx="8.5" cy="16" r="3.2"/><path d="M12 7.5 18 6v8"/><circle cx="15.2" cy="14.2" r="2.8"/></svg>'),
        '当前音源', esc(ST.provider_name || "—"),
        acc ? ('已登录 · ' + esc(acc.nickname || ("UID " + acc.uid))) : '未登录（在设置 › 账号与音源里登录）'],
      [ico('<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7a2 2 0 0 1 2-2h4l2 2h6a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2z"/></svg>'),
        'music 目录', esc(ST.music_dir || "（未找到）"),
        pool.count != null ? (pool.count + " 首" + (pool.mb != null ? " · " + pool.mb + " MB" : "")) : '尚未读取歌曲池'],
      [ico('<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 6h16v12H4zM8 10h8M8 14h5"/></svg>'),
        'VODKA 启动器目录', esc((ST.runners || []).join("；") || "（未找到）"), 'GTA6 1.0.2.1 运行环境'],
      [ico('<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M8 6 3 12l5 6M16 6l5 6-5 6M13.5 4l-3 16"/></svg>'),
        'Python 环境', 'Python ' + esc(ST.python || "—"),
        ST.deps_ok ? '依赖齐全（requests / mutagen / cryptography / pillow）' : '缺少部分依赖 —— 到「设置 › 工具」点「一键安装 / 更新」会自动补装']
    ];
    env.innerHTML = cards.map(c => '<div class="env-card">' + c[0] + '<div class="env-main"><div class="env-k">' + c[1] +
      '</div><div class="env-v">' + c[2] + '</div><div class="env-s">' + c[3] + '</div></div></div>').join("");
  }
  _renderAboutUpd();
  _syncAboutTheme();
}
function copyAboutVersion() {
  const v = "v" + ((ST && ST.version) || "");
  const ok = () => toast("已复制版本号：" + v, 1800);
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(v).then(ok, () => toast("复制失败，当前版本：" + v, 2500));
      return;
    }
  } catch (e) {}
  toast("当前版本：" + v, 2500);
}
async function openDir(which) {
  try { await api("/api/open", {method: "POST", body: {which}}); }
  catch (e) { toast(_msg(e, "打不开文件夹，请稍后再试")); }
}
// 日志为空时的说明（lyrics_pregen.log 只有出错时才会写，没内容是正常的）
const LOG_EMPTY = {
  "panel.log": "（还没有面板操作记录：面板刚启动或还没操作过时是正常的）",
  "sync_radio.log": "（还没有同步记录：点一次「同步歌单」或「一键安装 / 更新」后才会生成）",
  "lyrics_pregen.log": "（没有记录）歌词预生成正常跑完不会写这个日志，只有出错崩溃时才会生成 —— 这次没有出错，这里没内容是正常的。",
  "vise.log": "（还没有游戏日志：进游戏运行过电台后才会生成）"
};
async function loadLog() {
  const sel = $("#log-sel"), view = $("#logview");
  if (!sel || !view) return;
  const name = sel.value;
  try {
    const r = await api("/api/log?name=" + encodeURIComponent(name));
    view.textContent = r.text || LOG_EMPTY[name] || "（这个日志还没有内容）";
    view.scrollTop = view.scrollHeight;
  } catch (e) { toast(_msg(e, "读取日志失败，请稍后再试")); }
}

/* ---- 右下角任务状态提示（自动淡入淡出；点一下进任务输出页） ---- */
let JOBPILL_T = null;
function showJobPill(state, text, ms) {
  const el = $("#jobpill"); if (!el) return;
  el.className = "jobpill on" + (state ? " " + state : "");
  const dot = $("#jobpill-dot"); if (dot) dot.className = "jdot" + (state ? " " + state : "");
  const tx = $("#jobpill-text"); if (tx) tx.textContent = text || "";
  clearTimeout(JOBPILL_T);
  JOBPILL_T = setTimeout(hideJobPill, ms || 4500);
}
function hideJobPill() {
  clearTimeout(JOBPILL_T); JOBPILL_T = null;
  const el = $("#jobpill"); if (el) el.classList.remove("on");
}
function jobPillGo() { hideJobPill(); go("jobs"); }

/* ---- 任务 ---- */
async function job(action, params, opts) {
  opts = opts || {};
  try {
    const r = await api("/api/job/start", {method: "POST", body: {action, params: params || {}}});
    JOB_ID = r.id; JOB_OFFSET = 0;
    LOCAL_LINES.length = 0;   // 上次的本地异常不跟到新任务里来（旧版本会让末尾永远挂着一条 [异常]）
    updateJobUI({name: r.name, running: true});
    setJobLogs("（" + r.name + " 启动中…）\n");
    clearInterval(JOB_POLL); JOB_POLL = setInterval(pollJob, 600); pollJob();
    if (!opts.stay) go("jobs");
    showJobPill("run", r.name + " · 运行中", 4000);
  } catch (e) { toast(_msg(e, "任务没能启动，请重试一次"), 3500); }
}
function setJobLogs(text) {
  JOB_LOG_LINES.length = 0;
  OPS_LINES.length = 0;
  const el = $("#joblog");
  if (el) { el.innerHTML = '<span class="jl dim">' + esc(text) + '</span>'; el.scrollTop = el.scrollHeight; }
}
/* 清除当前输出：只清显示（+ 后端内存里的任务行 / 操作记录），不改任何日志文件。
   运行中不允许清（清了也马上又刷出来）；清完 JOB_OFFSET 归零，轮询会从新位置接着读。 */
async function clearJobOutput() {
  if (ST && ST.job && ST.job.running) { toast("任务正在运行，等它跑完再清除"); return; }
  try { await api("/api/job/clear", {method: "POST", body: {}}); } catch (e) { toast(_msg(e, "没能清除当前输出，请重试一次"), 3500); return; }
  JOB_LOG_LINES.length = 0; OPS_LINES.length = 0; LOCAL_LINES.length = 0;
  JOB_OFFSET = 0;
  const el = $("#joblog");
  if (el) el.innerHTML = '<span class="jl dim">（已清除当前输出；日志文件里的记录还在，可以用「导出日志」复查）</span>';
  toast("已清除当前输出");
}
/* 导出日志：把任务输出 + 操作记录 + panel.log / sync_radio.log / lyrics_pregen.log / vise.log
   打包成一份文本，后端保存到 E:\\GTA6导出（存在时）→ 桌面 → AppData，并返回路径。 */
async function exportJobLog() {
  const btn = $("#job-export-btn");
  if (btn) { btn.disabled = true; btn.textContent = "导出中…"; }
  try {
    const r = await api("/api/log/export", {method: "POST", body: {
      lines: JOB_LOG_LINES.slice(-6000), ops: OPS_LINES.slice(-500),
      page: TAB + (SUB ? "/" + SUB : ""),
    }});
    if (r.opened === false) toast("已导出到：" + r.path + "（" + r.lines + " 行）· 没能自动打开所在文件夹，请手动打开", 7000);
    else toast("已导出并打开所在目录：" + r.path + "（" + r.lines + " 行）", 6000);
  } catch (e) { _toastErr("导出失败：", e, "请检查磁盘空间后再试", 5000); }
  finally { if (btn) { btn.disabled = false; btn.textContent = "导出日志"; } }
}
/* 任务输出分色：按行内容归类（步骤 / 操作 / 成功 / 提示 / 失败 / 异常 / 跳过 / 分隔线），时间戳弱化显示 */
const JOB_LOG_LINES = [];   // 当前显示在页面上的行（前端缓存）
const OPS_LINES = [];       // 面板直接操作记录（后端 OPLOG：删歌 / 改音质 / 保存歌单 / 登录…）
const LOCAL_LINES = [];     // 面板自己记的异常行（接口报错 / 脚本报错），重绘时追加在任务输出后面
const BUG_SEEN = {text: "", t: 0};
function jobLineHtml(line) {
  const s = String(line == null ? "" : line);
  let ts = "", rest = s;
  const m = /^(\d{2}:\d{2}:\d{2})\s(.*)$/.exec(s);
  if (m) { ts = m[1]; rest = m[2]; }
  const t = rest.trim();
  let cls = "";
  if (/^▶\s/.test(t)) cls = "step";
  else if (/^■\s/.test(t)) cls = /退出码 0/.test(t) ? "ok" : "err";
  else if (/^\[异常\]/.test(t)) cls = "bug";
  else if (/^\[操作\]/.test(t)) cls = "op";
  else if (/^\[错误\]|^\[失败\]/.test(t)) cls = "err";
  else if (/^\[提示\]|^\[注意\]/.test(t)) cls = "warn";
  else if (/Traceback|Exception|Error\b|错误|失败|出错了|没成功|无法|不存在|超时|未完成/.test(t)) cls = "err";
  else if (/⚠|没填满|警告|可能未登录/.test(t)) cls = "warn";
  else if (/完成|成功|已同步|已保存|已就绪|已复用|已切换|已把|已删除|已设为|✓/.test(t)) cls = "ok";
  else if (/跳过|^[=\-]{8,}$/.test(t)) cls = "dim";
  return '<span class="jl' + (cls ? " " + cls : "") + '">' + (ts ? '<span class="jl-ts">' + ts + '</span> ' : "") + esc(rest) + '</span>';
}
function renderJobLog(lines, placeholder) {
  const el = $("#joblog"); if (!el) return;
  JOB_LOG_LINES.length = 0;
  const all = (lines || []).slice();
  if (all.length || OPS_LINES.length || LOCAL_LINES.length) {
    JOB_LOG_LINES.push(...all, ...OPS_LINES, ...LOCAL_LINES);
    el.innerHTML = JOB_LOG_LINES.map(jobLineHtml).join("\n");
  } else {
    el.innerHTML = '<span class="jl dim">' + esc(placeholder || "（还没有运行任务）") + '</span>';
  }
  el.scrollTop = el.scrollHeight;
}
function appendJobLog(lines) {
  const el = $("#joblog"); if (!el || !lines || !lines.length) return;
  // 占位行（「（任务启动中…）」/「（已清除…）」）不在 JOB_LOG_LINES 里：缓存为空 = 页面上只有占位行，先清掉它。
  // ⚠ 不能按「页面上有没有非 dim 行」判断：全是 [跳过]/分隔线这种 dim 行时会被误判为空、历史被整段清掉。
  const empty = JOB_LOG_LINES.length === 0;
  JOB_LOG_LINES.push(...lines);
  if (empty) el.innerHTML = "";
  el.insertAdjacentHTML("beforeend", (empty ? "" : "\n") + lines.map(jobLineHtml).join("\n"));
  el.scrollTop = el.scrollHeight;
}
function _hhmmss() {
  const d = new Date(), p = (n) => String(n).padStart(2, "0");
  return p(d.getHours()) + ":" + p(d.getMinutes()) + ":" + p(d.getSeconds());
}
function reportBug(msg) {
  const text = String(msg == null ? "" : msg).trim();
  if (!text) return;
  const now = Date.now();
  if (text === BUG_SEEN.text && now - BUG_SEEN.t < 10000) return;   // 同样的报错 10 秒内不重复记
  BUG_SEEN.text = text; BUG_SEEN.t = now;
  const line = _hhmmss() + " [异常] " + text;   // 带时间戳：复查时能和 panel.log / 任务输出对上
  if (LOCAL_LINES.length >= 200) LOCAL_LINES.shift();
  LOCAL_LINES.push(line);
  appendJobLog([line]);
  // 同时落盘（panel.log [脚本] 类别），面板关了 / 重启了也还在
  try { fetch("/api/clientlog", {method: "POST", headers: {"X-NR-Token": TOKEN, "Content-Type": "application/json"},
    body: JSON.stringify({msg: text, where: location.hash || ""})}).catch(() => {}); } catch (e) {}
}
window.addEventListener("error", (e) => {
  const m = (e && (e.message || (e.error && e.error.message))) || "未知错误";
  reportBug("脚本出错：" + m + (e && e.lineno ? "（第 " + e.lineno + " 行）" : ""));
});
window.addEventListener("unhandledrejection", (e) => {
  const r = e && e.reason;
  if (r && r._reported) return;
  reportBug("脚本出错：" + ((r && r.message) || r || "未知错误"));
});
function updateJobUI(j) {
  updatePoolSyncHint(j);
  const has = !!(j && j.name);
  const cls = !has ? "" : (j.running ? " run" : (j.code === 0 ? " ok" : " bad"));
  const dot = $("#job-dot");
  if (dot) {
    // 卡片上的点只在运行中显示（蓝色脉冲）；完成 / 失败后副标题文字已说明，不再留永远不灭的绿点
    dot.className = "jdot" + (has && j.running ? " run" : "");
    dot.style.display = (has && j.running) ? "" : "none";
  }
  const nd = $("#nav-job-dot");
  if (nd) {
    // 导航上的点 = 未读结果：运行中蓝色脉冲；完成 / 失败后绿 / 红点，进「任务输出」页看过一次就消失
    let show = false;
    if (has) {
      if (j.running) show = TAB !== "jobs";
      else show = TAB !== "jobs" && j.id !== JOB_SEEN_ID;
    }
    nd.className = "nav-dot" + (show ? " on" + cls : "");
  }
  const ti = $("#job-title"), sub = $("#job-sub");
  if (!ti || !sub) return;
  if (!has) {
    ti.textContent = "还没有运行过任务";
    sub.textContent = "";
  } else if (j.running) {
    ti.textContent = j.name;
    sub.textContent = "运行中…（可以切到别的页面，完成后会提示）";
  } else if (j.code === 0) {
    ti.textContent = j.name;
    sub.textContent = "最近一次任务 · 已完成";
  } else {
    ti.textContent = j.name;
    sub.textContent = "最近一次任务 · 没成功" + (j.code != null ? "（退出码 " + j.code + "）" : "");
  }
}
function updatePoolSyncHint(j) {
  const el = $("#pool-sync-hint"); if (!el) return;
  const on = !!(j && j.running && j.name);
  el.style.display = on ? "" : "none";
  if (on) {
    const tx = $("#pool-sync-text");
    if (tx) {
      const nm = String(j.name || "任务");
      if (/同步|歌单/.test(nm)) {
        const n = (POOL_SONGS && POOL_SONGS.songs) ? POOL_SONGS.songs.length : 0;
        tx.textContent = "正在同步歌曲（已加入 " + n + " 首，完成后自动刷新）…";
      } else {
        tx.textContent = "正在执行：" + nm + "（完成后自动刷新）…";
      }
    }
  }
}
function markJobSeen(j) {
  j = j || {};
  const id = (j.id != null ? j.id : JOB_ID);
  if (id > 0 && id !== JOB_SEEN_ID) {
    JOB_SEEN_ID = id;
    try { sessionStorage.setItem("nr.jobSeen", String(id)); } catch (e) {}
  }
  updateJobUI(j);
}
async function attachJob() {
  let j;
  try { j = await api("/api/job?since=0"); } catch (e) { return; }
  JOB_ID = j.id; JOB_OFFSET = j.total;
  OPS_LINES.length = 0;
  if (Array.isArray(j.ops)) OPS_LINES.push(...j.ops);
  if (TAB === "jobs" && !j.running && j.id > 0) markJobSeen(j); else updateJobUI(j);
  renderJobLog(j.lines || [], j.name ? "（这个任务还没有输出）" : "（还没有运行任务）");
  if (j.running && !JOB_POLL) {
    clearInterval(JOB_POLL); JOB_POLL = setInterval(pollJob, 600);
    if (TAB !== "jobs") showJobPill("run", j.name + " · 运行中", 4000);
  }
}
async function pollJob() {
  let j;
  try { j = await api("/api/job?since=" + JOB_OFFSET); } catch (e) { return; }
  if (j.id !== JOB_ID) { clearInterval(JOB_POLL); JOB_POLL = null; return; }
  if (j.lines && j.lines.length) {
    JOB_OFFSET = j.total;
    appendJobLog(j.lines);
  }
  if (Array.isArray(j.ops) && j.ops.length !== OPS_LINES.length) {
    const add = j.ops.slice(OPS_LINES.length);
    OPS_LINES.length = 0; OPS_LINES.push(...j.ops);
    if (add.length) appendJobLog(add);
  }
  updateJobUI(j);
  if (j.running && TAB === "pool") {
    POOL_LIVE_N += 1;
    if (POOL_LIVE_N % 5 === 0) loadPoolSongs();
  } else {
    POOL_LIVE_N = 0;
  }
  if (j.done && TAB === "jobs" && j.id > 0) markJobSeen(j);
  if (j.done) {
    clearInterval(JOB_POLL); JOB_POLL = null;
    const el = $("#joblog");
    if (el && !JOB_LOG_LINES.length && el.textContent.indexOf("启动中…") >= 0) el.innerHTML = '<span class="jl dim">（这个任务没有输出）</span>';
    showJobPill(j.code === 0 ? "ok" : "bad", j.name + (j.code === 0 ? " · 完成" : " · 失败（退出码 " + j.code + "）"), j.code === 0 ? 5000 : 9000);
    await refresh();
    if (TAB === "overview") loadOverview();
    if (TAB === "settings" && SUB === "lyrics") loadLyricsInfo();
    if (TAB === "settings" && SUB === "playlists") loadPlaylists();
    if (TAB === "pool") loadPoolSongs();
  }
}

/* ---- 导航（概览 / 歌曲池 / 设置[二级：账号与音源 / 歌单来源 / 歌词 / 工具]） ---- */
function go(tab, sub) {
  // 兼容旧页签名 / 旧 hash（#accounts #playlists #lyrics #tools → 设置里的二级页）
  if (["accounts", "playlists", "lyrics", "tools"].includes(tab)) { sub = tab; tab = "settings"; }
  if (tab === "settings") { SUB = sub || SUB || "accounts"; }
  TAB = tab;
  for (const b of document.querySelectorAll(".nav-item")) b.classList.toggle("on", b.dataset.tab === tab);
  { const ab = $("#about-btn"); if (ab) ab.classList.toggle("on", tab === "about"); }
  for (const s of document.querySelectorAll("section.tab")) s.classList.toggle("hide", s.id !== "tab-" + tab);
  if (tab === "settings") {
    for (const b of document.querySelectorAll(".sub-item")) b.classList.toggle("on", b.dataset.sub === SUB);
    for (const p of document.querySelectorAll(".subpage")) p.classList.toggle("hide", p.id !== "sub-" + SUB);
    const meta = SUB_META[SUB] || ["", ""];
    const st = $("#sub-title"), sd = $("#sub-desc");
    if (st) st.textContent = meta[0];
    if (sd) sd.textContent = meta[1];
    if (SUB === "playlists") { plResetView(); loadPlaylists(); }
    if (SUB === "lyrics") loadLyricsInfo();
  }
  const m = $("#main"); if (m) m.scrollTop = 0;
  if (tab === "overview") { renderOverview(); loadOverview(); }
  const mn = $("#main");
  if (mn) { mn.classList.toggle("pool-lock", tab === "pool"); mn.classList.toggle("jobs-lock", tab === "jobs"); }
  if (tab === "pool") { loadPoolSongs(); }
  if (tab === "jobs") {
    if (!JOB_POLL) attachJob();
    if (ST && ST.job && ST.job.id > 0 && !ST.job.running) markJobSeen(ST.job);
  }
  if (tab === "about") renderEnv();
  hideSearch();
  try { history.replaceState(null, "", "#" + (tab === "settings" ? SUB : tab)); } catch (e) {}
}

/* ---- 帮助弹窗 ---- */
/* ---- 旧版开发目录残留：弹窗一键清理（docs / sdk / tools / mods / scripts/examples） ---- */
const DEV_LEFT_SEEN = {sig: ""};
function _devLeftHtml(ls) {
  return (ls || []).map(x => '<div><span class="im-dot"></span>' + esc(x.rel) + '（' + (x.n || 0) + ' 个文件）</div>').join("");
}
function maybeDevLeftovers() {
  const m = $("#dev-modal"); if (!m) return;
  const ls = (ST && ST.dev_leftovers) || [];
  if (!ls.length) return;
  if (UI_NOASK["dev_leftover"] === 1) return;
  if (GUIDE.kind) return;                                     // 正在弹首次引导 / 版本弹窗 → 等它关掉
  if ($("#guide-modal").classList.contains("on")) return;
  if ($("#install-modal").classList.contains("on")) return;   // 首启安装弹窗开着 → 等它关掉
  if ($("#qr-modal").classList.contains("on")) return;
  if (ST.job && ST.job.running) return;                       // 任务在跑 → 等它完
  const sig = JSON.stringify(ls);
  if (DEV_LEFT_SEEN.sig === sig) return;                      // 本次会话已经弹过
  DEV_LEFT_SEEN.sig = sig;
  const n = ls.reduce((a, x) => a + (x.n || 0), 0);
  $("#dv-lead").textContent = "不影响使用，想清理可以一键删掉（共 " + n + " 个文件）：";
  $("#dv-list").innerHTML = _devLeftHtml(ls);
  const chk = $("#dv-noask"); if (chk) chk.checked = false;
  m.classList.add("on");
}
function closeDevModal(silent) {
  const m = $("#dev-modal"); if (m) m.classList.remove("on");
  const chk = $("#dv-noask");
  if (!silent && chk && chk.checked) {
    UI_NOASK["dev_leftover"] = 1;
    saveUi({noask: UI_NOASK});
  }
}
async function devCleanup() {
  const m = $("#dev-modal"); if (m) m.classList.remove("on");
  const chk = $("#dv-noask");
  if (chk && chk.checked) { UI_NOASK["dev_leftover"] = 1; saveUi({noask: UI_NOASK}); }
  try {
    const r = await api("/api/dev/cleanup", {method: "POST", body: {}});
    const rm = r.removed || [], fl = r.failed || [];
    const n = rm.reduce((a, x) => a + (x.n || 0), 0);
    if (rm.length && !fl.length) toast("已清理 " + rm.length + " 个旧版开发目录（" + n + " 个文件）", 5000);
    else if (rm.length) toast("已清理 " + rm.length + " 个目录，另有 " + fl.length + " 个没删掉：" + (fl[0].rel || "") + "（" + (fl[0].error || "") + "）", 7000);
    else if (fl.length) toast("没清理掉：" + (fl[0].rel || "") + "（" + (fl[0].error || "") + "）", 6000);
    else toast("没有需要清理的旧版开发目录");
    DEV_LEFT_SEEN.sig = "";
    await refresh();
  } catch (e) { _toastErr("清理失败：", e, "请重试一次", 5000); }
}
/* ---- 工具页「一键清理」：弹窗列明细（名称 + 文件数 / 大小），确认后删并 toast 释放空间 ---- */
let CL_BUSY = false;
function _fmtSize(b) {
  b = Number(b || 0);
  if (b >= 1073741824) return (b / 1073741824).toFixed(b >= 10737418240 ? 0 : 1) + " GB";
  if (b >= 1048576) return (b / 1048576).toFixed(1) + " MB";
  if (b >= 1024) return Math.round(b / 1024) + " KB";
  return Math.round(b) + " B";
}
function _clRows(items) {
  return (items || []).map(x => '<div class="clrow"><span class="cl-dot"></span><div class="cl-main"><div class="cl-name">' + esc(x.name) + '</div><div class="cl-desc">' + esc(x.desc) + '</div></div><div class="cl-size">' + _fmtSize(x.bytes) + '<small>' + (x.files || 0) + ' 个文件</small></div></div>').join("");
}
function _clRender(scan, preferItems) {
  const cl = (scan && scan.items) || [];
  const list = $("#cl-list"), lead = $("#cl-lead"), ok = $("#cl-ok");
  const use = preferItems || cl;
  if (!use.length) {
    if (lead) lead.textContent = "没有需要清理的残留，很干净";
    if (list) list.innerHTML = '<div class="cldone">暂无可清理项</div>';
    if (ok) ok.disabled = true;
    return;
  }
  const files = use.reduce((a, x) => a + (x.files || 0), 0);
  const bytes = use.reduce((a, x) => a + (x.bytes || 0), 0);
  if (lead) lead.textContent = "这些是旧版本 / 运行留下的残留，确认后一次删掉（共 " + files + " 个文件 · " + _fmtSize(bytes) + "）：";
  if (list) list.innerHTML = _clRows(use);
  if (ok) ok.disabled = false;
}
function _clScan() { return (ST && ST.cleanup) || null; }
function _renderToolsCln() {
  const el = $("#tools-cln-sub"), c = _clScan();
  if (!el) return;
  if (c && (c.total_bytes || 0) > 0) el.textContent = "可清理 " + _fmtSize(c.total_bytes) + "（" + (c.total_files || 0) + " 个文件）";
  else el.textContent = "清理删歌回收站、旧备份、缓存等残留";
}
async function openCleanup() {
  const m = $("#cleanup-modal"); if (!m) return;
  _clRender(_clScan());
  m.classList.add("on");
  try { const r = await api("/api/state"); ST = r; _renderToolsCln(); _clRender(_clScan()); }
  catch (e) {
    const lead = $("#cl-lead"), ok = $("#cl-ok");
    if (lead) lead.textContent = "扫描失败，可以先关掉再试一次";
    if (ok) ok.disabled = true;
  }
}
function closeCleanup() { const m = $("#cleanup-modal"); if (m) m.classList.remove("on"); }
async function doCleanup() {
  if (CL_BUSY) return;
  CL_BUSY = true;
  const okBtn = $("#cl-ok"); if (okBtn) okBtn.disabled = true;
  try {
    const r = await api("/api/cleanup", {method: "POST", body: {}});
    const rm = r.removed || [], fl = r.failed || [];
    if (rm.length && !fl.length) toast("已清理 " + rm.length + " 项，释放 " + _fmtSize(r.freed_bytes) + "（" + rm.reduce((a, x) => a + (x.files || 0), 0) + " 个文件）", 6000);
    else if (rm.length) toast("已清理 " + rm.length + " 项，释放 " + _fmtSize(r.freed_bytes) + "；另有 " + fl.length + " 项没删掉：" + (fl[0].name || "") + "（" + (fl[0].error || "") + "）", 7000);
    else if (fl.length) toast("没清理掉：" + (fl[0].name || "") + "（" + (fl[0].error || "") + "）", 6000);
    else toast("没有需要清理的残留");
    closeCleanup();
    await refresh();
    _renderToolsCln();
  } catch (e) { _toastErr("清理失败：", e, "请重试一次", 5000); }
  finally { CL_BUSY = false; if (okBtn) okBtn.disabled = false; }
}
function openHelp() { const m = $("#help-modal"); if (m) m.classList.add("on"); }
function closeHelp() { const m = $("#help-modal"); if (m) m.classList.remove("on"); }

/* ---- 日志与文件夹弹窗 ---- */
function openLogs() {
  const m = $("#logs-modal"); if (!m) return;
  m.classList.add("on");
  loadLog();
}
function closeLogs() { const m = $("#logs-modal"); if (m) m.classList.remove("on"); }

/* ---- 搜索（页面 / 操作快速跳转） ---- */
let SEARCH_IDX = -1;
function renderSearch() {
  const q = ($("#search").value || "").trim().toLowerCase();
  const drop = $("#search-drop");
  if (!q) { drop.classList.remove("on"); drop.innerHTML = ""; SEARCH_IDX = -1; return; }
  const hits = SEARCH.map(x => ({x, s: Math.max(fuzzyScore(x.n, q), fuzzyScore(x.k, q), fuzzyScore(x.n + " " + x.k, q) - 10)}))
    .filter(o => o.s >= 0).sort((a, b) => b.s - a.s).slice(0, 7).map(o => o.x);
  if (!hits.length) { drop.innerHTML = '<div class="muted small" style="padding:8px 10px">没有找到匹配的页面或操作</div>'; drop.classList.add("on"); SEARCH_IDX = -1; return; }
  SEARCH_IDX = 0;
  drop.innerHTML = hits.map((x, i) => '<button data-tab="' + x.t + '" data-sub="' + (x.sub || "") + '" class="' + (i === SEARCH_IDX ? "act" : "") + '" onmousedown="pickSearch(this.dataset.tab, this.dataset.sub)"><span>' + esc(x.n) + '</span><span class="sd-tag">跳转</span></button>').join("");
  drop.classList.add("on");
}
function pickSearch(t, sub) { $("#search").value = ""; hideSearch(); go(t, sub || undefined); }
function hideSearch() { const d = $("#search-drop"); if (d) { d.classList.remove("on"); d.innerHTML = ""; } SEARCH_IDX = -1; }

/* ---- 桌面窗口（pywebview）---- */
let WIN_MAXED = false;
function desktopReady() {
  if (document.body.classList.contains("desktop")) return;
  if (!(window.pywebview && window.pywebview.api)) return;
  document.body.classList.add("desktop");
  for (const z of document.querySelectorAll(".pywebview-drag-region")) z.addEventListener("dblclick", () => winMax());
  const grip = $("#resize-grip");
  if (grip) grip.addEventListener("mousedown", (e) => {
    e.preventDefault();
    const sx = e.screenX, sy = e.screenY;
    const w0 = window.innerWidth, h0 = window.innerHeight;
    let raf = 0, nw = w0, nh = h0;
    const mv = (ev) => {
      nw = Math.max(1024, w0 + ev.screenX - sx);
      nh = Math.max(680, h0 + ev.screenY - sy);
      if (!raf) raf = requestAnimationFrame(() => { raf = 0; try { window.pywebview.api.resize_to(nw, nh); } catch (e) {} });
    };
    const up = () => { window.removeEventListener("mousemove", mv); window.removeEventListener("mouseup", up); };
    window.addEventListener("mousemove", mv);
    window.addEventListener("mouseup", up);
  });
}
function winMin() { try { window.pywebview.api.minimize(); } catch (e) {} }
async function winMax() {
  try {
    const r = await window.pywebview.api.toggle_maximize();
    WIN_MAXED = !!r;
    document.body.classList.toggle("maxed", WIN_MAXED);
  } catch (e) {}
}
function winClose() { try { window.pywebview.api.hide(); } catch (e) {} }
function quitApp() {
  confirmDialog({
    title: "退出面板？",
    desc: "托盘图标也会消失，下次双击「GTA6云电台.exe」重新打开（正在跑的同步 / 下载任务会被中断）。",
    okText: "退出",
  }).then(ok => { if (!ok) return; try { window.pywebview.api.quit(); } catch (e) {} });
}
if (window.pywebview && window.pywebview.api) desktopReady();
else window.addEventListener("pywebviewready", desktopReady);
setTimeout(desktopReady, 900);

document.querySelectorAll(".modal").forEach(m => m.addEventListener("click", e => {
  if (e.target !== m) return;
  if (m.id === "install-modal") closeInstallPrompt();
  else if (m.id === "confirm-modal") cfClose(false);
  else if (m.id === "help-modal") closeHelp();
  else if (m.id === "logs-modal") closeLogs();
  else if (m.id === "pl-modal") closePlModal();
  else if (m.id === "guide-modal") closeGuide();
  else if (m.id === "ver-modal") closeVerNotes();
  else if (m.id === "changelog-modal") closeChangelog();
  else if (m.id === "notice-modal") closeNotice();
  else if (m.id === "missing-modal") closeMissing();
  else if (m.id === "capp-modal") closeAppModal();
  else if (m.id === "dev-modal") closeDevModal(true);
  else if (m.id === "cleanup-modal") closeCleanup();
  else closeQr();
}));
document.addEventListener("click", e => {
  const w = document.querySelector(".cap-prov");
  if (w && !w.contains(e.target)) closeProvDrop();
  const uw = document.querySelector(".upd-wrap");
  if (uw && !uw.contains(e.target)) updClose();
  const qd = $("#qbar-drop");
  if (qd && qd.classList.contains("on") && !qd.contains(e.target) && !(e.target.closest && e.target.closest(".qbar-add"))) qaCloseDrop();
});
document.addEventListener("keydown", e => {
  if (e.key === "Escape") {
    closeProvDrop();
    updClose();
    qaCloseDrop();
    if ($("#ver-modal").classList.contains("on")) closeVerNotes();
    else if ($("#changelog-modal").classList.contains("on")) closeChangelog();
    else if ($("#notice-modal").classList.contains("on")) closeNotice();
    else if ($("#missing-modal").classList.contains("on")) closeMissing();
    else if ($("#capp-modal").classList.contains("on")) closeAppModal();
    else if ($("#dev-modal").classList.contains("on")) closeDevModal(true);
    else if ($("#cleanup-modal").classList.contains("on")) closeCleanup();
    else if ($("#install-modal").classList.contains("on")) closeInstallPrompt();
    else if ($("#guide-modal").classList.contains("on")) closeGuide();
    else if ($("#confirm-modal").classList.contains("on")) cfClose(false);
    else if ($("#help-modal").classList.contains("on")) closeHelp();
    else if ($("#logs-modal").classList.contains("on")) closeLogs();
    else if ($("#pl-modal").classList.contains("on")) closePlModal();
    else if ($("#guide-modal").classList.contains("on")) closeGuide();
    else closeQr();
    hideSearch();
  }
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
    e.preventDefault();
    const s = $("#search"); if (s) { s.focus(); s.select(); }
  }
  if (e.key === "Enter" && document.activeElement === $("#search")) {
    const b = document.querySelector("#search-drop button");
    if (b) pickSearch(b.dataset.tab, b.dataset.sub);
  }
});
const si = $("#search");
if (si) {
  si.addEventListener("input", renderSearch);
  si.addEventListener("blur", () => setTimeout(hideSearch, 150));
}
/* ---- 深色 / 浅色主题切换（默认跟随系统；点左下角按钮后记住选择，存服务端 panel_ui.json） ---- */
let UI_THEME = (UI0.theme === "dark" || UI0.theme === "light") ? UI0.theme : "";
function _sysDark() { try { return window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches; } catch (e) { return false; } }
function _curTheme() {
  if (UI_THEME === "dark" || UI_THEME === "light") return UI_THEME;
  return _sysDark() ? "dark" : "light";
}
function applyTheme() {
  const th = _curTheme();
  document.documentElement.setAttribute("data-theme", th);
  const moon = document.getElementById("ico-moon"), sun = document.getElementById("ico-sun"), btn = document.getElementById("theme-btn");
  if (moon) moon.style.display = th === "dark" ? "none" : "";
  if (sun) sun.style.display = th === "dark" ? "" : "none";
  if (btn) btn.title = th === "dark" ? "切换到浅色" : "切换到深色";
  _syncAboutTheme();
}
function _syncAboutTheme() {
  const seg = $("#about-theme-seg"); if (!seg) return;
  const th = _curTheme();
  for (const b of seg.querySelectorAll("button")) b.classList.toggle("on", (b.dataset.th || "") === th);
}
function setThemeChoice(th) {
  if (th !== "light" && th !== "dark") return;
  if (UI_THEME === th) { _syncAboutTheme(); return; }
  UI_THEME = th;
  saveUi({theme: th});
  applyTheme();
  toast(th === "dark" ? "已切换到深色模式" : "已切换到浅色模式");
}
function toggleTheme() {
  const next = _curTheme() === "dark" ? "light" : "dark";
  UI_THEME = next;
  saveUi({theme: next});
  applyTheme();
  toast(next === "dark" ? "已切换到深色模式" : "已切换到浅色模式");
}
try {
  if (window.matchMedia) window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => {
    if (!UI_THEME) applyTheme();
  });
} catch (e) {}
applyTheme();

const _h0 = (location.hash || "").replace("#", "");
if (_h0 === "pool" || _h0 === "overview" || _h0 === "about" || _h0 === "jobs") go(_h0);
else if (_h0 === "logs") { go("about"); openLogs(); }
else if (_h0 === "settings") go("settings");
else if (SUB_META[_h0]) go("settings", _h0);
else go("overview");
/* 旧歌词库（整页大图）省显存升级提示：每次打开面板最多弹一次，避开其他启动弹窗不叠罗汉 */
let _lyrVramPrompted = false;
function checkLyrVramPrompt(tries) {
  if (_lyrVramPrompted) return;
  tries = tries || 0;
  if (Array.from(document.querySelectorAll(".modal.on")).length > 0) {
    if (tries < 12) setTimeout(() => checkLyrVramPrompt(tries + 1), 4000);
    return;
  }
  _lyrVramPrompted = true;
  api("/api/lyrics-info").then(r => {
    if (!r || !r.legacy_layout) return;
    return confirmDialog({
      title: "省显存歌词图升级提醒",
      name: "检测到当前还是旧版歌词大图库",
      desc: "新版已把歌词改成省显存的单行小图（歌词内容与屏幕位置不变，长时间连续听歌更不容易攒显存）。点「去预生成」会直接跳转到「设置 → 歌词」的预生成按钮处；再点一下「按现有歌曲预生成」即可自动转换（歌词文本走本地缓存，不用重新下载歌曲，完成后旧大图自动清理）。转换后重进一次游戏或切歌即可生效。",
      okText: "去预生成",
      cancelText: "稍后再说"
    }).then(ok => {
      if (!ok) return;
      go("settings", "lyrics");
      setTimeout(() => {
        const b = document.getElementById("pregen-lyrics-btn");
        if (b) {
          b.scrollIntoView({behavior: "smooth", block: "center"});
          b.style.boxShadow = "0 0 0 4px rgba(249, 66, 143, 0.65)";
          b.focus();
          setTimeout(() => { b.style.boxShadow = ""; }, 7000);
        }
        toast("点一下「按现有歌曲预生成」即可切换为省显存单行小图", 6500);
      }, 300);
    });
  }).catch(() => {});
}
setTimeout(() => checkLyrVramPrompt(0), 1800);

applyPoolView();
renderQuickbar();
refresh();
setInterval(() => { if (!JOB_POLL && document.visibilityState === "visible") refresh(); }, 6000);
// 实时刷新：概览 / 歌词页的统计（歌曲池、有歌词、来源分布、歌词库大小）不靠整页刷新，
// 每 1.5 秒拉一次轻量 /api/overview 或 /api/lyrics-info；同步/下载/歌词生成期间数字会跟着变。
setInterval(() => {
  if (document.visibilityState !== "visible") return;
  if (TAB === "overview") loadOverview();
  else if (TAB === "settings" && SUB === "lyrics") loadLyricsInfo();
}, 1500);
</script>
</body>
</html>
"""


# ---------------------------------------------------------------------- 桌面窗口（pywebview + 托盘）
DESKTOP = {"win": None, "tray": None, "maximized": False, "quitting": False}
GUI_PKGS = ["pywebview", "pystray"]


def _ensure_gui():
    """确保桌面窗口依赖（pywebview / pystray）可用；缺了自动 pip 装（腾讯云 → 清华）。

    2026-12-21 修：装 GUI 包之前先单独装 setuptools。pywebview 依赖的 proxy_tools
    只有 sdist，pip 构建它要 import setuptools.build_meta；正常 Python 下 pip 的
    build isolation 会自动补 setuptools，但本机这种精简/嵌入版 Python（带 ._pth、
    会忽略 PYTHONPATH）隔离环境不生效，缺 setuptools 就 BackendUnavailable →
    桌面窗口组件装不上 → 回退浏览器（用户看到的就是「怎么是个网页」）。
    两条 pip 分开跑：合并时 pip 先解析依赖、后装包，构建 proxy_tools 时主环境
    还没装 setuptools，照样失败。
    """
    try:
        import webview  # noqa: F401
        import pystray  # noqa: F401
        return True
    except Exception:
        pass
    print("首次启动：正在安装桌面窗口组件（pywebview / pystray，约几 MB）……")
    for m in PIP_MIRRORS:
        try:
            subprocess.run(_pip_cmd(m, ["setuptools"]), cwd=HERE)
            r = subprocess.run(_pip_cmd(m, GUI_PKGS), cwd=HERE)
        except Exception:
            continue
        if r.returncode == 0:
            break
    try:
        import webview  # noqa: F401
        import pystray  # noqa: F401
        return True
    except Exception:
        return False


class PanelApi:
    """暴露给页面的窗口控制（JS：window.pywebview.api.*）。"""

    def minimize(self):
        w = DESKTOP.get("win")
        if w is not None:
            try:
                w.minimize()
            except Exception:
                pass

    def toggle_maximize(self):
        w = DESKTOP.get("win")
        if w is None:
            return False
        try:
            if DESKTOP.get("maximized"):
                w.restore()
                DESKTOP["maximized"] = False
            else:
                # 无边框窗口直接 maximize 会盖住任务栏：先设 MaximizedBounds = 工作区（WinForms）
                try:
                    from webview.platforms import winforms as _wf
                    form = _wf.BrowserView.instances.get(w.uid)
                    if form is not None:
                        form.MaximizedBounds = _wf.WinForms.Screen.FromControl(form).WorkingArea
                except Exception:
                    pass
                w.maximize()
                DESKTOP["maximized"] = True
        except Exception:
            pass
        return bool(DESKTOP.get("maximized"))

    def hide(self):
        w = DESKTOP.get("win")
        if w is not None:
            try:
                w.hide()
            except Exception:
                pass

    def quit(self):
        _quit_desktop()

    def resize_to(self, width, height):
        w = DESKTOP.get("win")
        if w is None:
            return
        try:
            width = max(980, min(5000, int(width)))
            height = max(640, min(4000, int(height)))
            w.resize(width, height)
        except Exception:
            pass

    def pick_app(self):
        """「浏览…」选本地程序 / 快捷方式：pywebview 原生文件对话框，只返回路径字符串。"""
        w = DESKTOP.get("win")
        if w is None:
            return ""
        try:
            import webview
            dlg = getattr(getattr(webview, "FileDialog", None), "OPEN", None)
            if dlg is None:
                dlg = getattr(webview, "OPEN_DIALOG", 10)
            res = w.create_file_dialog(dlg, file_types=("程序或快捷方式 (*.exe;*.lnk;*.bat;*.cmd)", "所有文件 (*.*)"))
            if isinstance(res, (list, tuple)):
                res = res[0] if res else ""
            return str(res or "")
        except Exception:
            return ""


def _tray_image():
    """托盘 / 任务栏图标：渐变圆角方块 + 白色音符（和顶栏 logo 一致）。"""
    try:
        from PIL import Image, ImageDraw
    except Exception:
        return None
    size = 64
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    grad = Image.new("RGBA", (size, size))
    px = grad.load()
    for y in range(size):
        for x in range(size):
            t = (x + y) / float(2 * size - 2)
            px[x, y] = (int(90 + (154 - 90) * t), int(107 + (99 - 107) * t), 255, 255)
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle((2, 2, size - 3, size - 3), radius=16, fill=255)
    im.paste(grad, (0, 0), mask)
    d = ImageDraw.Draw(im)
    d.ellipse((14, 38, 27, 51), fill=(255, 255, 255, 255))
    d.ellipse((35, 33, 48, 46), fill=(255, 255, 255, 255))
    d.rectangle((23, 22, 27, 44), fill=(255, 255, 255, 255))
    d.rectangle((44, 17, 48, 39), fill=(255, 255, 255, 255))
    d.polygon([(23, 22), (48, 16), (48, 22), (23, 28)], fill=(255, 255, 255, 255))
    return im


def _show_desktop_window():
    w = DESKTOP.get("win")
    if w is None:
        return
    try:
        w.show()
    except Exception:
        pass


def _quit_desktop():
    DESKTOP["quitting"] = True
    tray = DESKTOP.get("tray")
    if tray is not None:
        try:
            tray.stop()
        except Exception:
            pass
    w = DESKTOP.get("win")
    if w is not None:
        try:
            w.destroy()
        except Exception:
            pass


def _tray_thread():
    """右下角托盘图标：打开面板 / 退出（后台 daemon 线程）。"""
    try:
        import pystray
        from pystray import Menu, MenuItem
        img = _tray_image()
        if img is None:
            return

        def _open(icon, item):
            _show_desktop_window()

        def _quit(icon, item):
            _quit_desktop()

        icon = pystray.Icon("netease-radio-panel", img, "GTA6云电台", menu=Menu(
            MenuItem("打开面板", _open, default=True),
            MenuItem("退出", _quit),
        ))
        DESKTOP["tray"] = icon
        icon.run()
    except Exception as e:
        print("[提示] 托盘图标不可用（不影响窗口）：%s" % HE.human_err(e))


def _hide_own_console():
    """双击 bat 启动时独占的控制台窗口，在窗口出来后自动隐藏；从已有终端运行则不动。"""
    try:
        import ctypes
        k32 = ctypes.windll.kernel32
        u32 = ctypes.windll.user32
        hwnd = k32.GetConsoleWindow()
        if not hwnd:
            return
        buf = (ctypes.c_uint32 * 4)()
        n = k32.GetConsoleProcessList(buf, 4)
        if n <= 1:  # 只有本进程 → 双击 bat 开的专用控制台
            u32.ShowWindow(hwnd, 0)
    except Exception:
        pass


def _run_desktop(url):
    """在独立窗口（无边框 + 自绘顶栏）里跑面板，配右下角托盘。正常退出返回 True。"""
    if not _ensure_gui():
        print("[提示] 桌面窗口组件不可用，改用浏览器打开面板")
        return False
    try:
        import webview
    except Exception:
        return False
    api = PanelApi()
    try:
        win = webview.create_window(
            "GTA6云电台 v%s" % VERSION, url,
            width=1300, height=848, min_size=(1024, 680),   # 无边框窗口带阴影边（实测外框比请求小 ~14x38），1300x848 扣完内容区约 1286x810（=1280x800 级）
            frameless=True, easy_drag=False, shadow=True,
            background_color="#E9E4FB",
            js_api=api, confirm_close=False,
        )
    except Exception as e:
        print("[提示] 桌面窗口创建失败：%s" % HE.human_err(e))
        return False
    if win is None:
        return False
    DESKTOP["win"] = win

    def _on_closing():
        if DESKTOP.get("quitting"):
            return True
        # 点 × / Alt+F4 → 收进托盘，不退出
        try:
            win.hide()
        except Exception:
            pass
        return False

    def _on_shown():
        _hide_own_console()

    win.events.closing += _on_closing
    win.events.shown += _on_shown

    def _after_start():
        threading.Thread(target=_tray_thread, daemon=True).start()

    # 任务栏图标：光设 Form.Icon 还不够 —— Windows 11 会把没有 AppUserModelID 的窗口按
    # pythonw.exe 归成一组、按钮图标用 pythonw 的 Python 图标。显式声明自己的 AppUserModelID，
    # 任务栏才会单独成组并用下面 icon= 设的窗口图标（和 exe / 托盘同一份蓝紫音符）。
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("GTA6Radio.Panel")
    except Exception:
        pass
    # 窗口图标 = tools/panel.ico（和 exe、托盘同一份）：不传的话任务栏/Alt-Tab 会显示 pythonw 的 Python 图标
    ico = os.path.join(HERE, "panel.ico")
    try:
        webview.start(_after_start, gui="edgechromium", icon=ico if os.path.isfile(ico) else None)
    except Exception as e:
        print("[提示] 桌面窗口启动失败：%s，改用浏览器打开" % HE.human_err(e))
        DESKTOP["win"] = None
        return False
    return True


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
    ap = argparse.ArgumentParser(description="GTA6云电台 Mod 本地面板")
    ap.add_argument("--port", type=int, default=0, help="监听端口（默认随机；固定端口被占用会退回随机）")
    ap.add_argument("--no-browser", action="store_true", help="只起本地服务，不打开窗口 / 浏览器（调试用）")
    ap.add_argument("--browser", action="store_true", help="强制用浏览器打开（不启动独立窗口）")
    ap.add_argument("--after-update", action="store_true", help="自动更新后重新拉起（跳过「已有面板」检测）")
    args = ap.parse_args()

    # 已经开着一个面板 → 唤起已有窗口（双击 bat 两次不会开出两个）
    # --after-update：旧面板还没退干净，新面板直接起自己的（不唤起旧窗口）
    old = "" if args.after_update else _existing_panel()
    if old:
        print("面板已在运行：" + old)
        shown = False
        try:
            op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with op.open(old.rstrip("/") + "/api/show", timeout=1.5) as r:
                d = json.loads(r.read().decode("utf-8"))
            shown = bool(d.get("desktop"))
        except Exception:
            pass
        if not shown and not args.no_browser:
            try:
                webbrowser.open(old)
            except Exception:
                pass
        return 0

    port = args.port if (args.port and _port_free(args.port)) else 0
    try:
        httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except Exception as e:
        print("[错误] 启动面板失败：%s" % HE.human_err(e))
        return 1
    httpd.daemon_threads = True
    url = "http://127.0.0.1:%d/" % httpd.server_address[1]
    _write_url_file(url)
    _plog_write("启动", "面板 v%s 启动：%s（tools=%s）" % (VERSION, url, HERE))
    print("=" * 60)
    print(" GTA6云电台 Mod v%s - 本地面板" % VERSION)
    print(" 地址：" + url)
    print(" 关窗会收进右下角托盘；托盘右键「退出」或关掉这个窗口即可退出")
    print("=" * 60)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        if args.no_browser:
            while True:
                time.sleep(0.5)
        elif args.browser:
            try:
                webbrowser.open(url)
            except Exception:
                pass
            while True:
                time.sleep(0.5)
        else:
            ok = _run_desktop(url)
            if not ok:
                try:
                    webbrowser.open(url)
                except Exception:
                    pass
                while True:
                    time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            httpd.shutdown()
        except Exception:
            pass
        try:
            httpd.server_close()
        except Exception:
            pass
    return 0


def _fatal_report(tb):
    """pythonw（无控制台）下启动失败也要让人看到：写 panel_error.log + 弹窗。"""
    try:
        with open(os.path.join(HERE, "panel_error.log"), "w", encoding="utf-8") as f:
            f.write(tb)
    except Exception:
        pass
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, "GTA6云电台面板启动失败：\n\n" + tb[-700:], "GTA6云电台", 0x10)
    except Exception:
        pass


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except KeyboardInterrupt:
        sys.exit(130)
    except BaseException:
        import traceback
        _fatal_report(traceback.format_exc())
        sys.exit(1)

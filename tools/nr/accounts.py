# -*- coding: utf-8 -*-
"""多音源账号（登录态）存储：%APPDATA%\\NetEaseRadio\\accounts.json。

为什么单独放一份、而不是塞进 tools\\config.json：
  · config.json 跟着**包**走（.gitignore 排除，按 git 打包），玩家换新版本/换目录就丢；
    账号是玩家资产，必须放在跟包无关的机器级位置（%APPDATA%），换包、重装、删包都不丢；
  · 三家音源各存各的 cookie（网易云 / QQ 音乐 / 酷狗音乐），全局单选一个 provider，
    切换 provider 不需要重新登录（登录态一直留着）。

文件结构：
  {
    "schema": "nr.accounts.v1",
    "updated": "2026-12-18 17:00:00",
    "provider": "netease",                 // 上次用的音源（仅记录，真源是 runner 的 prefs）
    "accounts": {
      "netease": {"cookie": "...", "uid": 123456, "nickname": "...", "vip": true, "vip_label": "黑胶VIP", "updated": "..."},
      "qq":      {"cookie": "...", "uid": "12345", ...},
      "kugou":   {"cookie": "...", "uid": "12345", ...}
    }
  }

兼容：网易云老用户 tools\\config.json 里已有 account.cookie —— get_cookie("netease") 会
回退读 config.json；登录成功写 accounts.json 时也顺手镜像一份到 config.json 的 account 段
（老版本脚本 / 文档仍看 config.json 的 account）。
"""
import json
import os
import time

from . import config as C
from .humanerr import human_err
from .sources import normalize_provider

ACCOUNTS_SCHEMA = "nr.accounts.v1"
ACCOUNTS_NAME = "accounts.json"
APP_FOLDER = "NetEaseRadio"


def _base_dir():
    """%APPDATA%\\NetEaseRadio（拿不到 APPDATA 就退到用户目录下 .netease_radio）。

    NR_ACCOUNTS_DIR 环境变量可覆盖（单测用；正常玩家不会设）。
    """
    override = (os.environ.get("NR_ACCOUNTS_DIR") or "").strip()
    if override:
        return override
    base = os.environ.get("APPDATA") or ""
    if base and os.path.isdir(base):
        return os.path.join(base, APP_FOLDER)
    return os.path.join(os.path.expanduser("~"), "." + APP_FOLDER.lower())


def accounts_path():
    return os.path.join(_base_dir(), ACCOUNTS_NAME)


def _empty():
    return {"schema": ACCOUNTS_SCHEMA, "updated": "", "provider": "", "accounts": {}}


def load_accounts():
    p = accounts_path()
    d = _empty()
    if os.path.isfile(p):
        try:
            with open(p, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                d.update({k: v for k, v in raw.items() if k != "accounts"})
                if isinstance(raw.get("accounts"), dict):
                    d["accounts"] = raw["accounts"]
        except Exception:
            pass
    d["schema"] = ACCOUNTS_SCHEMA
    if not isinstance(d.get("accounts"), dict):
        d["accounts"] = {}
    return d


def save_accounts(d):
    p = accounts_path()
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        d = dict(d or {})
        d["schema"] = ACCOUNTS_SCHEMA
        d["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=2)
        os.replace(tmp, p)
        return True
    except Exception:
        return False


def get_account(provider):
    """返回该音源的账号信息 dict（含 cookie），没有返回 None。"""
    p = normalize_provider(provider)
    acc = load_accounts()["accounts"].get(p)
    if isinstance(acc, dict) and (acc.get("cookie") or acc.get("uid")):
        return dict(acc)
    if p == "netease":
        # 兼容老用户：config.json 的 account 段
        try:
            cfg = C.load_config()
            a = cfg.get("account") or {}
            if a.get("cookie"):
                return {"cookie": a.get("cookie", ""), "uid": a.get("uid", 0),
                        "nickname": a.get("nickname", ""), "vip": bool(a.get("vip")),
                        "vip_label": a.get("vip_label", "")}
        except Exception:
            pass
    return None


def get_cookie(provider):
    acc = get_account(provider)
    return (acc or {}).get("cookie", "") or ""


def set_account(provider, account, cookie=None):
    """保存登录态。account 来自 source.fetch_account() 或 login_poll() 的 account 字段。"""
    p = normalize_provider(provider)
    d = load_accounts()
    acc = dict(account or {})
    if cookie is not None:
        acc["cookie"] = cookie
    acc.setdefault("cookie", "")
    acc.setdefault("uid", acc.get("uid", ""))
    acc.setdefault("nickname", "")
    acc.setdefault("vip", False)
    acc.setdefault("vip_label", "")
    acc["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
    d["accounts"][p] = acc
    d["provider"] = p
    ok = save_accounts(d)
    if p == "netease":
        # 镜像到 config.json 的 account 段（老脚本/文档仍看那里）
        try:
            cfg = C.load_config()
            a = cfg.setdefault("account", {})
            a["cookie"] = acc.get("cookie", "")
            a["uid"] = acc.get("uid", 0)
            a["nickname"] = acc.get("nickname", "")
            a["vip"] = bool(acc.get("vip"))
            a["vip_label"] = acc.get("vip_label", "")
            C.save_config(cfg)
        except Exception:
            pass
    return ok


def clear_account(provider):
    p = normalize_provider(provider)
    d = load_accounts()
    if p in d["accounts"]:
        d["accounts"].pop(p, None)
        save_accounts(d)
    if p == "netease":
        try:
            cfg = C.load_config()
            a = cfg.setdefault("account", {})
            a.update({"cookie": "", "uid": 0, "nickname": "", "vip": False, "vip_label": ""})
            C.save_config(cfg)
        except Exception:
            pass


def list_accounts():
    """返回 {provider: account dict}（不含 cookie 也可以，给面板展示用）。"""
    d = load_accounts()
    out = {}
    for p in ("netease", "qq", "kugou"):
        a = get_account(p)
        if a:
            out[p] = a
    return out


def qr_login(source, provider, on_qr=None, on_status=None, stop=None,
             poll_interval=2.0, timeout=300, mode=None):
    """通用扫码登录流程（CLI 与网页面板共用）。

    source      : Source 实例（netease/qq/kugou）
    provider    : "netease" / "qq" / "kugou"
    on_qr(qr)   : 拿到二维码时回调（qr = {"key","image","url","expires"}）
    on_status(st): 每次轮询状态变化时回调（st = {"status","message"}）
    stop()      : 返回 True 时提前结束（面板关页面 / Ctrl+C 等）
    返回 {"status": "success"|"expired"|"error"|"timeout"|"stopped",
          "message":..., "account": {...}|None}
    """
    p = normalize_provider(provider)
    # 每次扫码前清掉上一次的登录会话：QQ 的 login_poll 复用 self 的 _cookies / _qr_sig，
    # 酷狗复用 _qr_mid / _cookies —— 不重置的话第二次扫码会带着旧会话，轮询结果不可信。
    for fn in ("reset_login", "clear_login"):
        f = getattr(source, fn, None)
        if callable(f):
            try:
                f()
            except Exception:
                pass
            break
    try:
        if mode and p == "qq":
            qr = source.login_qr(mode)   # QQ 音乐：mode="qq"（手机 QQ 扫码）/ "qqmusic"（QQ 音乐 App 扫码）
        else:
            qr = source.login_qr()
    except Exception as e:
        return {"status": "error", "message": human_err(e, "获取登录二维码失败，请重试一次"), "account": None}
    if on_qr:
        try:
            on_qr(qr)
        except Exception:
            pass
    key = qr.get("key") or ""
    expires = float(qr.get("expires") or 300)
    deadline = time.time() + min(timeout, expires + 10)
    last = None
    last_change = time.time()
    while time.time() < deadline:
        if stop and stop():
            return {"status": "stopped", "message": "已取消", "account": None}
        try:
            st = source.login_poll(key)
        except Exception as e:
            st = {"status": "error", "message": "查询扫码结果失败：%s" % human_err(e)}
        s = st.get("status")
        if s != last:
            last = s
            last_change = time.time()
            if on_status:
                try:
                    on_status(st)
                except Exception:
                    pass
        if s == "success":
            acc = st.get("account") or {}
            auth = st.get("auth") or {}
            cookie = auth.get("cookie") or getattr(source, "cookie", "") or ""
            set_account(p, acc, cookie)
            return {"status": "success", "message": st.get("message") or "登录成功",
                    "account": acc}
        if s in ("expired", "error"):
            return {"status": s, "message": st.get("message") or "", "account": None}
        # 状态一直不变且超时（二维码一般 2~5 分钟过期，过期会由 status=expired 返回）
        if time.time() - last_change > expires + 15:
            return {"status": "timeout", "message": "二维码已过期，请刷新", "account": None}
        time.sleep(poll_interval)
    return {"status": "timeout", "message": "等待扫码超时，请刷新二维码", "account": None}

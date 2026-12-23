# -*- coding: utf-8 -*-
"""真实浏览器登录（网易云扫码被风控 8821 时的可靠路线）。

为什么需要它：
  · 网易云对「程序化的扫码登录」有账号级风控：手机确认后会返回 8821，换协议 / UA / 参数都绕不过
    （2026-12-23 实测截图：面板扫码弹窗提示「网易云拦截了扫码登录（风控 8821）」）。
  · 真实浏览器窗口里正常登录（扫码 / 手机号 / 密码都行）不会被风控拦；登录凭证 MUSIC_U 是
    HttpOnly Cookie，页面 JS 读不到，但浏览器自己的 DevTools 协议（CDP）可以读全部 Cookie。

流程：
  1. 找本机 Edge / Chrome，用临时用户目录 + 随机调试端口拉起一个独立窗口，打开 music.163.com；
  2. 连上 CDP（自带极简 WebSocket 客户端，不依赖第三方库），每 2 秒读一次浏览器 Cookie；
  3. 看到 MUSIC_U 后调网易云账号接口校验（拿到昵称 / UID / VIP），成功就关窗并返回 Cookie；
  4. 用户自己关窗 / 超时 / 取消 → 返回失败，不写任何登录态。

只依赖标准库 + requests；不碰用户自己正在用的浏览器配置（独立临时目录，结束即删）。
"""
import base64
import hashlib
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
LOGIN_URL = "https://music.163.com/"


# ---------------------------------------------------------------------- 找浏览器
def find_browser():
    """本机可用的 Chromium 内核浏览器路径（优先 Edge，其次 Chrome）；找不到返回 ""。"""
    cands = []
    env = os.environ.get("NR_BROWSER_EXE") or ""
    if env.strip():
        cands.append(env.strip().strip('"'))
    if os.name == "nt":
        roots = []
        for k, default in (("PROGRAMFILES(X86)", r"C:\Program Files (x86)"),
                           ("PROGRAMFILES", r"C:\Program Files"),
                           ("LOCALAPPDATA", "")):
            v = os.environ.get(k) or default
            if v and v not in roots:
                roots.append(v)
        for r in roots:
            cands.append(os.path.join(r, "Microsoft", "Edge", "Application", "msedge.exe"))
            cands.append(os.path.join(r, "Google", "Chrome", "Application", "chrome.exe"))
        for name in ("msedge.exe", "chrome.exe"):
            w = shutil.which(name)
            if w:
                cands.append(w)
    elif sys.platform == "darwin":
        cands += [
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
        ]
    else:
        for name in ("microsoft-edge", "microsoft-edge-stable", "google-chrome",
                     "google-chrome-stable", "chromium", "chromium-browser"):
            w = shutil.which(name)
            if w:
                cands.append(w)
    for p in cands:
        try:
            if p and os.path.isfile(p):
                return p
        except Exception:
            pass
    return ""


# ---------------------------------------------------------------------- 极简 CDP WebSocket 客户端
class _CDPError(Exception):
    pass


class _CDP:
    """只做一件事：连上 Chrome DevTools 的 WebSocket，发 JSON-RPC 请求、收响应。
    实现 RFC6455 最小子集（客户端必须掩码；服务端帧不掩码；处理 ping / close）。"""

    def __init__(self, ws_url, timeout=10):
        u = urllib.parse.urlparse(ws_url)
        if u.scheme != "ws" or not u.hostname:
            raise _CDPError("调试地址无效：%s" % ws_url[:60])
        port = u.port or 80
        path = u.path or "/"
        if u.query:
            path += "?" + u.query
        self.sock = socket.create_connection((u.hostname, port), timeout=timeout)
        self.sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            "GET %s HTTP/1.1\r\n"
            "Host: %s:%d\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            "Sec-WebSocket-Key: %s\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            "\r\n"
        ) % (path, u.hostname, port, key)
        self.sock.sendall(req.encode("ascii"))
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise _CDPError("浏览器调试端口拒绝连接")
            buf += chunk
            if len(buf) > 65536:
                raise _CDPError("浏览器调试端口响应异常")
        head = buf.split(b"\r\n\r\n", 1)[0].decode("latin-1", "replace")
        if " 101 " not in head.split("\r\n")[0] + " ":
            raise _CDPError("浏览器调试端口握手失败：%s" % head.split("\r\n")[0][:80])
        self._rest = buf.split(b"\r\n\r\n", 1)[1]
        self._id = 0
        self.closed = False

    def _send_frame(self, opcode, payload):
        mask = os.urandom(4)
        n = len(payload)
        if n < 126:
            hdr = struct.pack("!BB", 0x80 | opcode, 0x80 | n)
        elif n < 65536:
            hdr = struct.pack("!BBH", 0x80 | opcode, 0x80 | 126, n)
        else:
            hdr = struct.pack("!BBQ", 0x80 | opcode, 0x80 | 127, n)
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        self.sock.sendall(hdr + mask + masked)

    def _read_exact(self, n):
        out = b""
        if self._rest:
            take = self._rest[:n]
            self._rest = self._rest[len(take):]
            out += take
        while len(out) < n:
            chunk = self.sock.recv(n - len(out))
            if not chunk:
                raise EOFError("浏览器调试连接已断开")
            out += chunk
        return out

    def _read_message(self):
        parts = []
        while True:
            h = self._read_exact(2)
            fin = bool(h[0] & 0x80)
            opcode = h[0] & 0x0F
            masked = bool(h[1] & 0x80)
            ln = h[1] & 0x7F
            if ln == 126:
                ln = struct.unpack("!H", self._read_exact(2))[0]
            elif ln == 127:
                ln = struct.unpack("!Q", self._read_exact(8))[0]
            mask = self._read_exact(4) if masked else None
            payload = self._read_exact(ln) if ln else b""
            if mask:
                payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
            if opcode == 0x9:          # ping → pong
                try:
                    self._send_frame(0xA, payload)
                except Exception:
                    pass
                continue
            if opcode == 0xA:          # pong
                continue
            if opcode == 0x8:          # close
                raise EOFError("浏览器调试连接已关闭")
            parts.append(payload)
            if fin:
                return b"".join(parts).decode("utf-8", "replace")

    def call(self, method, params=None, timeout=10):
        self._id += 1
        rid = self._id
        self.sock.settimeout(timeout)
        self._send_frame(0x1, json.dumps({"id": rid, "method": method, "params": params or {}}).encode("utf-8"))
        deadline = time.time() + timeout
        while True:
            if time.time() > deadline:
                raise _CDPError("浏览器调试请求超时（%s）" % method)
            try:
                msg = json.loads(self._read_message())
            except socket.timeout:
                raise _CDPError("浏览器调试请求超时（%s）" % method)
            if msg.get("id") != rid:
                continue           # 事件 / 其他响应
            if "error" in msg:
                err = msg.get("error") or {}
                raise _CDPError(str(err.get("message") or err))
            return msg.get("result") or {}

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            self._send_frame(0x8, b"")
        except Exception:
            pass
        try:
            self.sock.close()
        except Exception:
            pass


# ---------------------------------------------------------------------- Cookie 读取 / 拼装
def _cookie_header(cookies):
    """从 CDP cookies 里挑出网易云相关 Cookie，拼成请求头（同名去重：域名越具体 / 路径越长越优先）。"""
    best = {}
    for c in cookies or []:
        name = str(c.get("name") or "")
        if not name:
            continue
        dom_raw = str(c.get("domain") or "").lower()
        if not (dom_raw in ("163.com", ".163.com") or dom_raw == "music.163.com"
                or dom_raw.endswith(".music.163.com")):
            continue
        value = str(c.get("value") or "")
        if not value:
            continue
        path = str(c.get("path") or "/")
        spec = 2 if dom_raw in ("music.163.com", ".music.163.com") else 1
        if dom_raw.startswith("."):
            spec -= 0.25
        try:
            exp = float(c.get("expires") or 0)
        except (TypeError, ValueError):
            exp = 0.0
        score = (spec, len(path), exp)
        if name not in best or score > best[name][0]:
            best[name] = (score, value)
    return "; ".join("%s=%s" % (k, v) for k, (_, v) in best.items())


def _get_cookies(cdp):
    try:
        res = cdp.call("Storage.getCookies", {}, timeout=8)
    except Exception:
        res = cdp.call("Network.getAllCookies", {}, timeout=8)
    return res.get("cookies") or []


def validate_cookie(cookie):
    """用取到的 Cookie 调网易云账号接口校验；成功返回账号 dict，否则 None。"""
    try:
        from nr.sources import get_source
        return get_source("netease", cookie).fetch_account()
    except Exception:
        return None


# ---------------------------------------------------------------------- 主流程
def browser_login(on_status=None, stop=None, timeout=300, poll_interval=2.0, url=LOGIN_URL):
    """打开真实浏览器让玩家正常登录网易云 → 抓到 MUSIC_U 校验并返回。

    返回 {"status": "success"/"error"/"stopped", "message": str, "account": dict|None,
          "auth": {"cookie": str, "uid": ..., "nickname": ...} | None}
    """
    def tell(msg):
        if on_status:
            try:
                on_status({"status": "waiting", "message": msg})
            except Exception:
                pass

    def stopped():
        try:
            return bool(stop and stop())
        except Exception:
            return False

    exe = find_browser()
    if not exe:
        return {"status": "error", "account": None, "auth": None,
                "message": "没找到 Edge / Chrome 浏览器：请安装浏览器，或点「复用本机客户端登录」"}
    prof = tempfile.mkdtemp(prefix="nr_login_")
    proc = None
    cdp = None
    try:
        args = [
            exe,
            "--user-data-dir=" + prof,
            "--remote-debugging-port=0",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-sync",
            "--disable-features=msEdgeFirstRunExperience,Translate",
            "--new-window",
            url,
        ]
        proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        port_file = os.path.join(prof, "DevToolsActivePort")
        port = 0
        t_wait = time.time() + 25
        while time.time() < t_wait:
            if stopped():
                return {"status": "stopped", "message": "已取消", "account": None, "auth": None}
            if os.path.isfile(port_file):
                try:
                    with open(port_file, "r", encoding="utf-8", errors="replace") as f:
                        for line in f:
                            line = line.strip()
                            if line.isdigit():
                                port = int(line)
                                break
                    if port:
                        break
                except Exception:
                    pass
            time.sleep(0.25)
        if not port:
            return {"status": "error", "account": None, "auth": None,
                    "message": "浏览器没能启动（可能被安全软件拦截，或本机浏览器不支持调试登录）"}
        # 读浏览器级调试地址
        ws_url = ""
        try:
            op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with op.open("http://127.0.0.1:%d/json/version" % port, timeout=4) as r:
                ws_url = json.loads(r.read().decode("utf-8")).get("webSocketDebuggerUrl") or ""
        except Exception:
            pass
        if not ws_url:
            with open(port_file, "r", encoding="utf-8", errors="replace") as f:
                lines = [x.strip() for x in f.read().splitlines() if x.strip()]
            if len(lines) >= 2:
                ws_url = "ws://127.0.0.1:%d%s" % (port, lines[1])
        if not ws_url:
            return {"status": "error", "account": None, "auth": None,
                    "message": "浏览器调试端口没开起来，请关掉弹出的浏览器窗口后重试"}
        cdp = _CDP(ws_url, timeout=8)
        tell("请在弹出的浏览器窗口里登录网易云音乐（扫码 / 手机号 / 密码都行）…")
        deadline = time.time() + max(30, int(timeout or 300))
        bad_cookie_hits = 0
        closed_hits = 0
        while time.time() < deadline:
            if stopped():
                return {"status": "stopped", "message": "已取消", "account": None, "auth": None}
            ended = proc.poll() is not None
            ck = ""
            try:
                cookies = _get_cookies(cdp)
                ck = _cookie_header(cookies)
            except Exception:
                if ended:
                    closed_hits += 1
                    if closed_hits >= 2:
                        return {"status": "error", "account": None, "auth": None,
                                "message": "登录窗口已关闭（还没登录成功，请重试）"}
            if "MUSIC_U=" in ck:
                acc = validate_cookie(ck)
                if acc:
                    return {"status": "success", "message": "登录成功", "account": acc,
                            "auth": {"cookie": ck, "uid": acc.get("uid"), "nickname": acc.get("nickname", "")}}
                bad_cookie_hits += 1
                if bad_cookie_hits >= 6:
                    return {"status": "error", "account": None, "auth": None,
                            "message": "浏览器里已登录，但校验网易云账号失败：请刷新浏览器页面再登录一次"}
            elif ended:
                closed_hits += 1
                if closed_hits >= 3:
                    return {"status": "error", "account": None, "auth": None,
                            "message": "登录窗口已关闭（还没登录成功，请重试）"}
            # 分段睡，取消能马上生效
            step = min(0.25, max(0.05, poll_interval))
            end_sleep = time.time() + poll_interval
            while time.time() < end_sleep:
                if stopped():
                    return {"status": "stopped", "message": "已取消", "account": None, "auth": None}
                time.sleep(step)
        return {"status": "error", "account": None, "auth": None,
                "message": "等了 5 分钟还没登录成功，已关闭登录窗口（再点一次可重来）"}
    except Exception as e:
        return {"status": "error", "account": None, "auth": None,
                "message": "浏览器登录失败：%s" % (str(e) or e.__class__.__name__)}
    finally:
        if cdp is not None:
            try:
                cdp.call("Browser.close", {}, timeout=3)
            except Exception:
                pass
            try:
                cdp.close()
            except Exception:
                pass
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except Exception:
                        proc.kill()
            except Exception:
                pass
            if os.name == "nt":
                try:
                    subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                except Exception:
                    pass
        try:
            shutil.rmtree(prof, ignore_errors=True)
        except Exception:
            pass

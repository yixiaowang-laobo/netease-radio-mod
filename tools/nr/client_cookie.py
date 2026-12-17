# -*- coding: utf-8 -*-
"""复用本机网易云音乐客户端已登录的会话。

原理：客户端内嵌浏览器把 .music.163.com 的 Cookie 存在
%LOCALAPPDATA%\\Netease\\CloudMusic\\webapp91x64\\Cookies (Chromium SQLite)，
用 Chromium os_crypt 加密（v10: AES-256-GCM，密钥经 Windows DPAPI 保护，
存放在同目录的 LocalPrefs.json -> os_crypt.encrypted_key）。
这里只在本机、当前用户下解密并读取，用于读出自己账号的歌单/取流。
"""
import base64
import ctypes
import ctypes.wintypes as w
import hashlib
import json
import os
import shutil
import sqlite3
import tempfile

_PRIORITY = ["MUSIC_U", "MUSIC_A_T", "MUSIC_R_T", "MUSIC_R_U", "NMTID", "__csrf",
             "WEVNSM", "WNMCID", "os", "appver", "deviceId", "mode", "channel", "osver",
             "clientSign"]


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", w.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _dpapi_unprotect(blob):
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buf = ctypes.create_string_buffer(blob, len(blob))
    inn = _DATA_BLOB(len(blob), buf)
    out = _DATA_BLOB()
    if not crypt32.CryptUnprotectData(ctypes.byref(inn), None, None, None, None, 0, ctypes.byref(out)):
        raise OSError("DPAPI 解密失败 (err=%d)" % ctypes.GetLastError())
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(out.pbData)


def default_client_dir():
    """定位网易云客户端的内嵌浏览器数据目录。

    默认是 %LOCALAPPDATA%\\Netease\\CloudMusic\\webapp91x64，
    但客户端版本 / 32 位系统下目录名可能是 webapp91x32 等，
    所以这里做一次兜底：扫 CloudMusic 下的 webapp*，取真正同时含
    Cookies + LocalPrefs.json 的那个（优先 64 位、优先数字大的版本）。
    """
    la = os.environ.get("LOCALAPPDATA") or os.path.expandvars(r"%LOCALAPPDATA%")
    root = os.path.join(la, "Netease", "CloudMusic")

    # 1) 优先按常规名找
    for name in ("webapp91x64", "webapp91x32"):
        d = os.path.join(root, name)
        if _is_client_data_dir(d):
            return d

    # 2) 兜底：扫 webapp*，按 "64 位优先 + 名字倒序" 挑第一个有效的
    try:
        cands = [n for n in os.listdir(root) if n.lower().startswith("webapp")]
    except OSError:
        cands = []
    cands.sort(key=lambda n: ("x64" in n.lower(), n), reverse=True)
    for n in cands:
        d = os.path.join(root, n)
        if _is_client_data_dir(d):
            return d

    # 3) 都没找到：仍返回常规路径，让调用方抛出带路径的原始错误
    return os.path.join(root, "webapp91x64")


def _is_client_data_dir(d):
    """该目录是否是有效的客户端数据目录（Cookies 与 LocalPrefs.json 都在）。"""
    try:
        return (os.path.exists(os.path.join(d, "Cookies"))
                and os.path.exists(os.path.join(d, "LocalPrefs.json")))
    except OSError:
        return False


def read_client_cookies(client_dir=None):
    """返回 {name: value}，读取失败抛异常。"""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    d = client_dir or default_client_dir()
    cookies_file = os.path.join(d, "Cookies")
    prefs_file = os.path.join(d, "LocalPrefs.json")
    if not (os.path.exists(cookies_file) and os.path.exists(prefs_file)):
        raise RuntimeError("未找到网易云客户端数据目录: %s" % d)

    with open(prefs_file, "r", encoding="utf-8") as f:
        prefs = json.load(f)
    enc_key = base64.b64decode(prefs["os_crypt"]["encrypted_key"])
    if enc_key[:5] != b"DPAPI":
        raise RuntimeError("未知的 os_crypt 密钥格式")
    key = _dpapi_unprotect(enc_key[5:])
    aes = AESGCM(key)

    tmp = os.path.join(tempfile.gettempdir(), "_netease_radio_cookies_tmp.sqlite")
    shutil.copy2(cookies_file, tmp)
    con = sqlite3.connect(tmp)
    try:
        cur = con.cursor()
        cur.execute("select host_key, name, value, encrypted_value from cookies "
                    "where host_key like '%music.163.com' order by expires_utc desc")
        out = {}
        for host, name, val, enc in cur.fetchall():
            if name in out:
                continue
            if val:
                out[name] = val
                continue
            if enc[:3] in (b"v10", b"v11"):
                try:
                    pt = aes.decrypt(enc[3:15], enc[15:], None)
                except Exception:
                    continue
                # Chrome 130+ 在明文前拼了 32 字节 host 哈希
                if len(pt) > 32 and pt[:32] == hashlib.sha256(host.encode()).digest():
                    pt = pt[32:]
                out[name] = pt.decode("utf-8", "replace")
        return out
    finally:
        con.close()
        try:
            os.remove(tmp)
        except Exception:
            pass


def read_client_cookie_string(client_dir=None):
    ck = read_client_cookies(client_dir)
    if not ck.get("MUSIC_U"):
        raise RuntimeError("客户端 Cookie 里没有 MUSIC_U（客户端未登录）")
    parts = ["%s=%s" % (k, ck[k]) for k in _PRIORITY if k in ck]
    parts += ["%s=%s" % (k, v) for k, v in ck.items() if k not in _PRIORITY]
    return "; ".join(parts)

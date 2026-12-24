# -*- coding: utf-8 -*-
"""QQ 音乐 App 扫码登录：原生二维码 + MQTT over WebSocket 推送（纯标准库）。

QQ 音乐 App 的「扫一扫」登录不走 HTTP 轮询：
  1. POST musicu.fcg / music.login.LoginServer.CreateQRCode → qrcodeID + PNG 二维码；
  2. 连 wss://mu.y.qq.com/ws/handshake（子协议 mqtt，MQTT 5.0），CONNECT（带 tmeAppID /
     hashTag 等 user properties）→ SUBSCRIBE management.qrcode_login/{qrcodeID}；
  3. App 扫码 / 确认后服务端 PUBLISH 推送：scanned / cookies / canceled / timeout / loginFailed。

参考：yakult-green-tea/qq-music-api src/services/auth/{bootstrap,mqtt,qrDrivers}.ts。
WebSocket 与 MQTT 包都是手写的最小实现（socket + ssl），不引第三方依赖。
"""
import base64
import datetime
import hashlib
import json
import os
import random
import socket
import ssl
import struct
import time

import requests

from .humanerr import human_err

UA_APP = "QQMusic 14090008(android 15)"
MUSICU_URL = "https://u.y.qq.com/cgi-bin/musicu.fcg"
MQTT_HOST = "mu.y.qq.com"
MQTT_PATH = "/ws/handshake"


class QqMqttError(Exception):
    pass


# ---------------------------------------------------------------------- 安卓设备身份 + QIMEI（登录与会员取流共用）
ANDROID_CT = 11
ANDROID_CV = 14090008
ANDROID_VER_NAME = "14.9.0.8"
ANDROID_CHID = "10003505"
QIMEI_URL = "https://api.tencentmusic.com/tme/trpc/proxy"
_QIMEI_SECRET = "ZdJqM15EeO2zWc08"
_QIMEI_APP_KEY = "0AND0HD6FE4HY80F"
_QIMEI_RSA_N = int(
    "c4231830a2eb5fc2827170641e79d80fec51bda9a22e4b4ab37d1f205a4ae44d928cda25879f66a3429051663312a12"
    "7faf8a246bdaaf63918417e90d7c95b5908aa6a2d0f852e4a6770294a548ac1c2fe8f1f252fb826f4ac86ab9a00e7ce4"
    "7d002a56e7c4b51eb889acc60ca6adbc9f72e81f4d31b1dd7464805264530ab1d", 16)


def _md5_hex(*parts):
    return hashlib.md5("".join(str(x) for x in parts).encode("utf-8")).hexdigest()


def _rand_hex(n):
    return "".join(random.choice("0123456789abcdef") for _ in range(n))


def _rand_digits(n):
    return "".join(random.choice("0123456789") for _ in range(n))


def _rand_imei():
    ds = [int(c) for c in _rand_digits(14)]
    s = 0
    for i, d in enumerate(ds):
        if i % 2 == 1:
            d = d * 2 - 9 if d * 2 > 9 else d * 2
        s += d
    ds.append((10 - (s % 10)) % 10)
    return "".join(str(x) for x in ds)


def _aes_cbc_encrypt_b64(data, key):
    from cryptography.hazmat.primitives import padding as sympad
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    p = sympad.PKCS7(128).padder()
    d = p.update(data) + p.finalize()
    enc = Cipher(algorithms.AES(key), modes.CBC(key)).encryptor()
    ct = enc.update(d) + enc.finalize()
    return base64.b64encode(ct).decode("ascii")


def _rsa_pkcs1_b64(msg, n=_QIMEI_RSA_N):
    """RSAES-PKCS1-v1_5 公钥加密（纯大整数模幂 + 非零随机填充，不依赖第三方 RSA 库）。"""
    k = 128
    plen = k - len(msg) - 3
    if plen < 8:
        raise QqMqttError("设备指纹密钥封装长度异常")
    pad = bytearray()
    while len(pad) < plen:
        pad.extend(b for b in os.urandom(plen - len(pad)) if b != 0)
    block = bytes([0, 2]) + bytes(pad[:plen]) + b"\x00" + msg
    out = pow(int.from_bytes(block, "big"), 65537, n).to_bytes(k, "big")
    return base64.b64encode(out).decode("ascii")


def credential_music_id(cred):
    """凭据对应的账号 ID：微信账号 musicid 常为占位 0，真值在 str_musicid。"""
    cred = cred or {}
    sid = str(cred.get("str_musicid") or "").strip()
    rid = str(cred.get("musicid") or "").strip()
    return (sid if sid and sid != "0" else "") or (rid if rid and rid != "0" else "") or sid or rid


def credential_cookie_header(cred):
    """上游带凭据 RPC 使用的 Cookie 头（安卓通道标准格式）。"""
    mid = credential_music_id(cred)
    key = str((cred or {}).get("musickey") or "")
    return "uin=%s; qqmusic_uin=%s; qm_keyst=%s; qqmusic_key=%s" % (mid, mid, key, key)


class AndroidDevice:
    """QQ 音乐安卓客户端设备身份：QIMEI + 会话 uid/sid + 统一 comm 构造。

    上游强制要求「取码」和「Login 换票」是同一台设备（openUdid / rom / QIMEI / session uid/sid
    都要一致），否则换票回 code=1000（凭据不被接受）。
    """

    def __init__(self, **saved):
        self.display = saved.get("display") or ("QMAPI.%s.001" % _rand_digits(6))
        self.product = saved.get("product") or "iarim"
        self.device = saved.get("device") or "sagit"
        self.board = saved.get("board") or "eomam"
        self.model = saved.get("model") or "MI 6"
        self.fingerprint = saved.get("fingerprint") or (
            "xiaomi/iarim/sagit:10/eomam.200122.001/%s:user/release-keys" % _rand_digits(7))
        self.proc_version = saved.get("proc_version") or (
            "Linux 5.4.0-54-generic-%s (android-build@google.com)" % _rand_hex(8))
        self.imei = saved.get("imei") or _rand_imei()
        self.brand = saved.get("brand") or "Xiaomi"
        self.android_id = saved.get("android_id") or _rand_hex(16)
        self.open_udid = saved.get("open_udid") or _rand_hex(32)
        self.os_release = saved.get("os_release") or "10"
        self.sdk = int(saved.get("sdk") or 29)
        self.qimei = saved.get("qimei") or ""
        self.qimei36 = saved.get("qimei36") or ""
        self.session_uid = str(saved.get("session_uid") or "")
        self.session_sid = str(saved.get("session_sid") or "")

    @property
    def ua(self):
        return "QQMusic %s(android %s)" % (ANDROID_CV, self.os_release)

    def comm(self, cred=None, overrides=None):
        c = {
            "ct": ANDROID_CT, "cv": ANDROID_CV, "v": ANDROID_CV, "chid": ANDROID_CHID,
            "tmeAppID": "qqmusic", "QIMEI": self.qimei or "", "QIMEI36": self.qimei36 or "",
            "OpenUDID": self.open_udid, "udid": self.open_udid, "OpenUDID2": self.open_udid,
            "aid": self.android_id, "os_ver": self.os_release, "phonetype": self.model,
            "devicelevel": str(self.sdk), "newdevicelevel": str(self.sdk), "rom": self.fingerprint,
        }
        if self.session_uid:
            c["uid"] = self.session_uid
        if self.session_sid:
            c["sid"] = self.session_sid
        if cred:
            c.update({"qq": credential_music_id(cred), "authst": str(cred.get("musickey") or ""),
                      "tmeLoginType": int(cred.get("loginType") or 2)})
        if overrides:
            c.update(overrides)
        return c

    def post_musicu(self, module, method, param, cred=None, overrides=None, timeout=15):
        """发一条安卓身份 musicu RPC（req_0 形态）；返回 (global_code, upstream_code, data, sub)。

        网络/解析异常抛 QqMqttError（带原始异常人话）。
        """
        body = {"comm": self.comm(cred, overrides),
                "req_0": {"module": module, "method": method, "param": param}}
        headers = {"Content-Type": "application/json", "User-Agent": self.ua}
        if cred:
            headers["Cookie"] = credential_cookie_header(cred)
        try:
            r = requests.post(MUSICU_URL, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                              headers=headers, timeout=timeout)
            j = r.json()
        except Exception as e:
            raise QqMqttError("QQ 音乐接口请求失败：%s" % human_err(e))
        sub = j.get("req_0") or {}
        d = sub.get("data") if isinstance(sub.get("data"), dict) else {}
        try:
            gc = int(j.get("code") or 0)
        except (TypeError, ValueError):
            gc = -1
        try:
            uc = int(sub.get("code")) if sub.get("code") is not None else -1
        except (TypeError, ValueError):
            uc = -1
        return gc, uc, d, sub

    def ensure_qimei(self, force=False):
        """向腾讯设备服务申请真实 QIMEI / QIMEI36（24h 内复用缓存）。"""
        if not force and self.qimei and self.qimei36:
            return True
        now = time.time()
        ts = int(now)
        crypt_key = _rand_hex(16)
        nonce = _rand_hex(16)
        key_bytes = crypt_key.encode("utf-8")
        enc_key = _rsa_pkcs1_b64(key_bytes)

        month = datetime.datetime.fromtimestamp(now, datetime.timezone.utc).strftime("%Y-%m") + "-01"
        first, second = _rand_digits(6), _rand_digits(9)
        dated = {1, 2, 13, 14, 17, 18, 21, 22, 25, 26, 29, 30, 33, 34, 37, 38}
        fields = []
        for k in range(1, 41):
            if k in dated:
                fields.append("k%d:%s%s.%s" % (k, month, first, second))
            elif k == 3:
                fields.append("k3:0000000000000000")
            elif k == 4:
                fields.append("k4:" + _rand_hex(16).replace("0", "1"))
            else:
                fields.append("k%d:%d" % (k, random.randint(0, 9999)))
        beacon = ";".join(fields) + ";"
        uptime = datetime.datetime.fromtimestamp(
            now - random.randint(0, 14400), datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        reserved = {
            "harmony": "0", "clone": "0", "containe": "",
            "oz": "UhYmelwouA+V2nPWbOvLTgN2/m8jwGB+yUB5v9tysQg=",
            "oo": "Xecjt+9S1+f8Pz2VLSxgpw==",
            "kelong": "0", "uptimes": uptime, "multiUser": "0", "bod": self.brand,
            "dv": self.device, "firstLevel": "", "manufact": self.brand, "name": self.model,
            "host": "se.infra", "kernel": self.proc_version,
        }
        payload = {
            "androidId": self.android_id, "platformId": 1, "appKey": _QIMEI_APP_KEY,
            "appVersion": ANDROID_VER_NAME, "beaconIdSrc": beacon, "brand": self.brand,
            "channelId": ANDROID_CHID, "cid": "", "imei": self.imei, "imsi": "", "mac": "",
            "model": self.model, "networkType": "unknown", "oaid": "",
            "osVersion": "Android %s,level %s" % (self.os_release, self.sdk),
            "qimei": "", "qimei36": "", "sdkVersion": "1.2.13.6", "targetSdkVersion": "33",
            "audit": "", "userId": "{}", "packageId": "com.tencent.qqmusic", "deviceType": "Phone",
            "sdkName": "", "reserved": json.dumps(reserved, separators=(",", ":")),
        }
        pt = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        try:
            enc_payload = _aes_cbc_encrypt_b64(pt, key_bytes)
        except ImportError as e:
            raise QqMqttError("缺少 cryptography 依赖，无法初始化登录设备：%s" % e)
        extra = json.dumps({"appKey": _QIMEI_APP_KEY}, separators=(",", ":"))
        headers = {
            "Host": "api.tencentmusic.com", "method": "GetQimei",
            "service": "trpc.tme_datasvr.qimeiproxy.QimeiProxy", "appid": "qimei_qq_android",
            "sign": _md5_hex("qimei_qq_androidpzAuCmaFAaFaHrdakPjLIEqKrGnSOOvH", ts),
            "user-agent": "QQMusic", "timestamp": str(ts), "Content-Type": "application/json",
        }
        body = {"app": 0, "os": 1, "qimeiParams": {
            "key": enc_key, "params": enc_payload, "time": str(ts), "nonce": nonce,
            "sign": _md5_hex(enc_key, enc_payload, ts * 1000, nonce, _QIMEI_SECRET, extra),
            "extra": extra}}
        try:
            r = requests.post(QIMEI_URL, data=json.dumps(body).encode("utf-8"),
                              headers=headers, timeout=15)
            outer = r.json()
            inner = outer.get("data") if isinstance(outer.get("data"), dict) else json.loads(outer.get("data") or "{}")
            d = inner.get("data") or {}
        except Exception as e:
            raise QqMqttError("申请登录设备指纹失败（网络异常）：%s" % human_err(e))
        if not d.get("q16") or not d.get("q36"):
            raise QqMqttError("申请登录设备指纹被拒绝（outer=%s inner=%s）" % (outer.get("code"), inner.get("code")))
        self.qimei = str(d["q16"])
        self.qimei36 = str(d["q36"])
        return True

    def refresh_session(self):
        """GetSession 获取 session uid/sid，放进后续 comm（与取码/换票同设备绑定）。"""
        gc, uc, d, sub = self.post_musicu("music.getSession.session", "GetSession",
                                         {"uid": self.session_uid or "", "vkey": 0, "caller": 0})
        sess = d.get("session") or {}
        if gc != 0 or uc != 0 or not sess.get("uid") or not sess.get("sid"):
            raise QqMqttError("QQ 登录会话初始化失败（code=%s），请稍后重试" % uc)
        self.session_uid = str(sess["uid"])
        self.session_sid = str(sess["sid"])
        return self.session_uid, self.session_sid


def bootstrap_android_device():
    dev = AndroidDevice()
    dev.ensure_qimei()
    dev.refresh_session()
    return dev


# ---------------------------------------------------------------------- 二维码创建
def create_qr(device=None):
    """调 musicu CreateQRCode 生成 QQ 音乐扫码二维码（带完整安卓 comm + 真 QIMEI + session uid/sid）。

    取码与后续 Login 换票必须共用同一个 device（同一套 openUdid / QIMEI / uid / sid），
    否则换票被上游以 code=1000 拒绝。参数保留 param.ct=11, cv=14090008、comm.ct=23, cv=0 的
    上游标准组合：实测返回 webConf 非空（手机端确认页标题/提示正常，不白屏）。
    """
    dev = device if device is not None else bootstrap_android_device()
    try:
        gc, uc, d, req = dev.post_musicu(
            "music.login.LoginServer", "CreateQRCode",
            {"tmeAppID": "qqmusic", "ct": ANDROID_CT, "cv": ANDROID_CV},
            overrides={"ct": 23, "cv": 0})
    except QqMqttError as e:
        raise QqMqttError("获取 QQ 音乐扫码二维码失败：%s" % e)
    qid = str(d.get("qrcodeID") or "")
    img_s = str(d.get("qrcode") or "")
    if not qid or "," not in img_s:
        raise QqMqttError("QQ 音乐没有返回登录二维码（接口返回 code=%s），请稍后重试" % uc)
    try:
        img = base64.b64decode(img_s.split(",", 1)[1])
    except Exception:
        img = b""
    if not img.startswith(b"\x89PNG"):
        raise QqMqttError("QQ 音乐返回的二维码图片有问题，请刷新二维码重试")
    return {"qrcode_id": qid, "image": img, "expires": int(d.get("expiresIn") or 300), "device": dev}


# ---------------------------------------------------------------------- MQTT 编码
def _varint(n):
    out = bytearray()
    while True:
        d = n % 128
        n //= 128
        if n > 0:
            d |= 0x80
        out.append(d)
        if n == 0:
            return bytes(out)


def _dec_varint(buf, off=0):
    mult, val = 1, 0
    for i in range(4):
        if off + i >= len(buf):
            return None
        d = buf[off + i]
        val += (d & 0x7F) * mult
        if not (d & 0x80):
            return val, i + 1
        mult *= 128
    raise QqMqttError("扫码通道数据异常，请刷新二维码重试")


def _u8(s):
    b = s.encode("utf-8")
    return struct.pack(">H", len(b)) + b


def _read_u8(buf, off):
    if off + 2 > len(buf):
        raise QqMqttError("扫码通道数据不完整，请刷新二维码重试")
    ln = struct.unpack(">H", buf[off:off + 2])[0]
    start = off + 2
    end = start + ln
    if end > len(buf):
        raise QqMqttError("扫码通道数据不完整，请刷新二维码重试")
    return buf[start:end].decode("utf-8", "replace"), end


def _props(auth_method, items):
    chunks = bytearray()
    if auth_method:
        chunks += b"\x15" + _u8(auth_method)
    for k, v in items:
        chunks += b"\x26" + _u8(k) + _u8(v)
    return _varint(len(chunks)) + bytes(chunks)


def _packet(header, body):
    return bytes([header]) + _varint(len(body)) + body


def _parse_props(buf, off):
    """解析 MQTT 5 properties：返回 (user_props, other_props, next_offset)。"""
    res = _dec_varint(buf, off)
    if not res:
        raise QqMqttError("扫码通道数据不完整，请刷新二维码重试")
    length, n = res
    cur = off + n
    end = cur + length
    user, other = {}, {}
    while cur < end:
        pid = buf[cur]
        cur += 1
        if pid == 0x26:
            k, cur = _read_u8(buf, cur)
            v, cur = _read_u8(buf, cur)
            user[k] = v
        elif pid in (0x1C, 0x1F, 0x15, 0x03, 0x08, 0x12, 0x1A):
            v, cur = _read_u8(buf, cur)
            other[pid] = v
        elif pid in (0x13, 0x21, 0x22, 0x23):
            cur += 2
        elif pid in (0x02, 0x11, 0x18, 0x27):
            cur += 4
        elif pid in (0x01, 0x17, 0x19, 0x24, 0x25, 0x28, 0x29, 0x2A):
            cur += 1
        elif pid in (0x09, 0x16):
            if cur + 2 > len(buf):
                raise QqMqttError("扫码通道数据不完整，请刷新二维码重试")
            ln = struct.unpack(">H", buf[cur:cur + 2])[0]
            cur += 2 + ln
        elif pid == 0x0B:
            r = _dec_varint(buf, cur)
            if not r:
                raise QqMqttError("扫码通道数据不完整，请刷新二维码重试")
            cur += r[1]
        else:
            raise QqMqttError("扫码通道协议不兼容，请刷新二维码重试")
    return user, other, end


def _parse_connack(pkt):
    rem = _dec_varint(pkt, 1)
    if not rem:
        raise QqMqttError("扫码通道握手没完成，请刷新二维码重试")
    off = 1 + rem[1]
    reason = pkt[off + 1] if off + 1 < len(pkt) else 0x80
    user, other, _ = _parse_props(pkt, off + 2)
    return reason, user, other


def _parse_publish(pkt):
    rem = _dec_varint(pkt, 1)
    if not rem:
        raise QqMqttError("扫码通道消息不完整，请刷新二维码重试")
    cur = 1 + rem[1]
    _topic, cur = _read_u8(pkt, cur)
    if ((pkt[0] >> 1) & 0x03) > 0:
        cur += 2
    user, _other, cur = _parse_props(pkt, cur)
    raw = pkt[cur:]
    try:
        payload = json.loads(raw.decode("utf-8")) if raw else {}
    except Exception:
        payload = {}
    return user.get("type") or "", payload


# ---------------------------------------------------------------------- WebSocket
class _WebSocket:
    """最小 WebSocket 客户端（wss，二进制帧，客户端掩码）。"""

    def __init__(self, url, protocol="mqtt", timeout=15):
        rest = url.split("://", 1)[1]
        hostport, _, path = rest.partition("/")
        host, _, port = hostport.partition(":")
        port = int(port or 443)
        try:
            raw = socket.create_connection((host, port), timeout=timeout)
            ctx = ssl.create_default_context()
            self.sock = ctx.wrap_socket(raw, server_hostname=host)
        except Exception as e:
            raise QqMqttError("连接 QQ 音乐扫码服务器失败：%s" % human_err(e))
        self.sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = ("GET /%s HTTP/1.1\r\nHost: %s\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
               "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n"
               "Sec-WebSocket-Protocol: %s\r\n\r\n" % (path, hostport, key, protocol))
        try:
            self.sock.sendall(req.encode("ascii"))
            buf = b""
            while b"\r\n\r\n" not in buf:
                chunk = self.sock.recv(4096)
                if not chunk:
                    raise QqMqttError("QQ 音乐扫码服务器关闭了连接，请稍后重试")
                buf += chunk
        except QqMqttError:
            raise
        except Exception as e:
            raise QqMqttError("连接 QQ 音乐扫码服务器失败：%s" % human_err(e))
        head, _, rest2 = buf.partition(b"\r\n\r\n")
        if b" 101 " not in head.split(b"\r\n")[0]:
            raise QqMqttError("QQ 音乐扫码服务器拒绝了连接，请稍后重试")
        self.buf = rest2

    def settimeout(self, t):
        self.sock.settimeout(t)

    def _read(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise QqMqttError("QQ 音乐扫码连接断开了，请刷新二维码重试")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def send(self, data):
        mask = os.urandom(4)
        hdr = bytearray([0x82])  # FIN + binary
        n = len(data)
        if n < 126:
            hdr.append(0x80 | n)
        elif n < 65536:
            hdr.append(0x80 | 126)
            hdr += struct.pack(">H", n)
        else:
            hdr.append(0x80 | 127)
            hdr += struct.pack(">Q", n)
        hdr += mask
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        self.sock.sendall(bytes(hdr) + masked)

    def recv(self):
        """读一条完整消息（自动回 ping、拼 continuation 帧）。超时抛 socket.timeout。"""
        buf = b""
        while True:
            b1, b2 = self._read(2)
            fin = bool(b1 & 0x80)
            op = b1 & 0x0F
            n = b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            masked = bool(b2 & 0x80)
            mask = self._read(4) if masked else b""
            data = self._read(n)
            if masked:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            if op == 0x9:      # ping → pong
                try:
                    self.sock.sendall(bytes([0x8A, 0x80]) + os.urandom(4))
                except Exception:
                    pass
                continue
            if op == 0xA:      # pong
                continue
            if op == 0x8:      # close
                raise QqMqttError("QQ 音乐扫码连接断开了，请刷新二维码重试")
            if op in (0x0, 0x1, 0x2):
                buf += data
                if fin:
                    return buf

    def close(self):
        try:
            self.sock.close()
        except Exception:
            pass


# ---------------------------------------------------------------------- MQTT 会话
def _redirect_path(path, reference):
    parts = path.rstrip("/").split("/")
    if ":" in parts[-1]:
        parts[-1] = reference
    else:
        parts.append(reference)
    return "/".join(parts)


class MobileQrSession:
    """一个 QQ 音乐 App 扫码会话：建连 + 订阅 + 收取推送事件。"""

    def __init__(self, qrcode_id):
        self.qid = qrcode_id
        self.ws = None
        self.ready = False
        self.last_ping = 0.0
        self.closed = False
        self._packets = []

    # ---- 建连 ----
    def connect(self):
        if self.ready:
            return
        path = MQTT_PATH
        for attempt in range(4):
            ws = _WebSocket("wss://%s%s" % (MQTT_HOST, path), "mqtt", timeout=15)
            client_id = "%d%04d" % (int(time.time() * 1000), random.randint(0, 9999))
            conn_body = (_u8("MQTT") + b"\x05\x02" + struct.pack(">H", 45)
                         + _props("pass", [("tmeAppID", "qqmusic"), ("business", "management"),
                                           ("hashTag", self.qid), ("clientTag", "management.user"),
                                           ("userID", self.qid)])
                         + _u8(client_id))
            ws.send(_packet(0x10, conn_body))
            pkt = ws.recv()
            if (pkt[0] >> 4) != 2:
                ws.close()
                raise QqMqttError("扫码通道握手异常，请刷新二维码重试")
            reason, _user, other = _parse_connack(pkt)
            if reason == 0:
                sub_body = (b"\x00\x01"
                            + _props(None, [("authorization", "tmelogin"), ("pubsub", "unicast")])
                            + _u8("management.qrcode_login/" + self.qid) + b"\x00")
                ws.send(_packet(0x82, sub_body))
                # 等 SUBACK（中间可能有别的包）
                deadline = time.time() + 10
                while time.time() < deadline:
                    ws.settimeout(max(0.2, deadline - time.time()))
                    p = ws.recv()
                    kind = p[0] >> 4
                    if kind == 9:      # SUBACK
                        if (p[-1] if p else 0x80) >= 0x80:
                            ws.close()
                            raise QqMqttError("扫码通道订阅被拒绝，请刷新二维码重试")
                        ws.settimeout(1.0)
                        self.ws = ws
                        self.ready = True
                        self.last_ping = time.time()
                        return
                    if kind == 3:
                        self._packets.append(p)
                ws.close()
                raise QqMqttError("扫码通道连接超时，请刷新二维码重试")
            # 重定向（0x9c / 0x9d）
            ref = other.get(0x1C) or ""
            ws.close()
            if reason in (0x9C, 0x9D) and ref and attempt < 3:
                path = _redirect_path(path, ref)
                continue
            raise QqMqttError("扫码通道握手被拒绝，请刷新二维码重试")

    # ---- 收事件 ----
    def poll(self, timeout=1.0):
        """收取推送事件；返回 {"type": ..., "payload": ...}，超时无事件返回 {"type": "waiting"}。"""
        if self.closed:
            return {"type": "waiting"}
        try:
            self.connect()
        except Exception as e:
            self.close()
            return {"type": "error", "message": str(e)}
        deadline = time.time() + max(0.1, timeout)
        while True:
            if self._packets:
                pkt = self._packets.pop(0)
                if (pkt[0] >> 4) == 3:
                    try:
                        typ, payload = _parse_publish(pkt)
                    except Exception:
                        continue
                    if typ:
                        return {"type": typ, "payload": payload}
            now = time.time()
            if now >= deadline:
                break
            if now - self.last_ping >= 25:
                try:
                    self.ws.send(b"\xC0\x00")
                    self.last_ping = now
                except Exception:
                    self.close()
                    return {"type": "error", "message": "QQ 音乐扫码连接断开了，请刷新二维码重试"}
            wait = min(0.3, max(0.05, deadline - now))
            try:
                self.ws.settimeout(wait)
                pkt = self.ws.recv()
                self._packets.append(pkt)
            except socket.timeout:
                continue
            except Exception as e:
                self.close()
                return {"type": "error", "message": "QQ 音乐扫码连接断开了：%s" % human_err(e)}
        return {"type": "waiting"}

    def close(self):
        self.closed = True
        self.ready = False
        if self.ws is not None:
            try:
                self.ws.close()
            except Exception:
                pass
            self.ws = None

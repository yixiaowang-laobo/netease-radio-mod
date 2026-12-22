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


# ---------------------------------------------------------------------- 二维码创建
def create_qr():
    """调 musicu CreateQRCode 生成 QQ 音乐 App 扫码二维码（匿名可用）。"""
    # ct=19 = QQ音乐 PC 端：服务端会带上 webConf（标题/扫码提示），App 扫出来的确认页才正常；
    # ct=23/cv=0（参考实现写法）返回的 webConf 为空，App 扫码会白屏（2026-12-20 实测）。
    body = {
        "comm": {},
        "req_0": {"module": "music.login.LoginServer", "method": "CreateQRCode",
                  "param": {"tmeAppID": "qqmusic", "ct": 19, "cv": 0}},
    }
    try:
        r = requests.post(MUSICU_URL, data=json.dumps(body).encode("utf-8"),
                          headers={"User-Agent": UA_APP, "Content-Type": "application/json",
                                   "Referer": "https://y.qq.com/"}, timeout=15)
        j = r.json()
    except Exception as e:
        raise QqMqttError("获取 QQ 音乐扫码二维码失败：%s" % human_err(e))
    req = j.get("req_0") or j.get("req") or {}
    d = req.get("data") or {}
    qid = str(d.get("qrcodeID") or "")
    img_s = str(d.get("qrcode") or "")
    if not qid or "," not in img_s:
        raise QqMqttError("QQ 音乐没有返回登录二维码（接口返回 code=%s），请稍后重试" % req.get("code"))
    try:
        img = base64.b64decode(img_s.split(",", 1)[1])
    except Exception:
        img = b""
    if not img.startswith(b"\x89PNG"):
        raise QqMqttError("QQ 音乐返回的二维码图片有问题，请刷新二维码重试")
    return {"qrcode_id": qid, "image": img, "expires": int(d.get("expiresIn") or 300)}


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

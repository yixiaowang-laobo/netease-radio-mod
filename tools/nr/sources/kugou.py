# -*- coding: utf-8 -*-
"""酷狗音乐适配层：扫码登录（/v2/qrcode + /v2/get_userinfo_qrcode）、
我的歌单（云歌单加密协议）、公开歌单歌曲、取流（trackercdn / v5/url）、歌词、搜索。

参考实现：MakcRe/KuGouMusicApi（util/helper.js 签名、util/request.js 云协议、module/*.js）。
接口实测（2026-12-18）：
  · 匿名：搜歌 /v2/search/song、搜歌单 /v1/search/special、公开歌单歌曲
    /pubsongs/v2/get_other_list_file_nofilt、单曲详情 m.kugou.com getSongInfo、
    免费歌 trackercdn /i/v2（key=md5(hash+"kgcloudv2")）、歌词 krcs/lyrics
  · 付费歌：trackercdn status=2 → 按 VIP 跳过并提示
  · 云歌单（我的歌单 / 自建歌单歌曲）：AES-128-CBC + RSA 的加密协议，假 token 返回 20006
    （协议本身已通，真实结构待真机验证）
  · /v5/url 匿名返回 20028（SSA）→ 登录后能否通待真机验证
"""
import base64
import hashlib
import json
import os
import random
import re
import time
from urllib.parse import unquote

import requests

from .base import (
    KIND_AUTH, KIND_NETWORK, KIND_NOCOPYRIGHT, KIND_NOTFOUND, KIND_OTHER,
    KIND_RATELIMIT, KIND_RISK, KIND_VIP, Source, SourceError, make_key, strip_prefix,
)
from ..song_name import split_song_name

UA_WEB = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36")
UA_ANDROID = "Android15-1070-11083-46-0-DiscoveryDRADProtocol-wifi"

APPID = 1005
CLIENTVER = 20489
SRCAPPID = 2919
PREFIX = "kg:"
SOURCE_ID = "kugou"

SALT_WEB = "NVPh5oo715z5DIWAeQlhMDsWXXQV4hwt"
SALT_A = "OIlwieks28dk2k092lksi2UIkp"
SALT_SIGNKEY = "57ae12eb6890223e355ccfcb74edf70d"

# 云歌单协议 RSA 公钥（1024 位，SPKI DER base64）
RSA_PUBLIC_B64 = (
    "MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQDIAG7QOELSYoIJvTFJhMpe1s/gbjDJX51HBNnEl5HX"
    "qTW6lQ7LC8jr9fWZTwusknp+sVGzwd40MwP6U5yDE27M/X1+UR4tvOGOqp94TJtQ1EPnWGWXngpeIW5G"
    "xoQGao1rmYWAu6oi1z9XkChrsUdC6DJE5E221wf/4WLFxwAtRQIDAQAB"
)

# 错误码分类（酷狗 status=0 / error_code 非 0）
_AUTH_CODES = (20006, 20010, 20017, 20018, 20020, 20021)
_RISK_CODES = (20028, 30020)


def md5(s):
    if isinstance(s, str):
        s = s.encode("utf-8")
    return hashlib.md5(s).hexdigest()


def _sign_str(v):
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False, separators=(",", ":"))
    return str(v)


def sign_web(params, data=""):
    """Web 签名：md5(SALT_WEB + 排序后的 k=v 拼接 + 请求体 + SALT_WEB)。"""
    ps = "".join("%s=%s" % (k, params[k]) for k in sorted(params))
    return md5(SALT_WEB + ps + (data or "") + SALT_WEB)


def sign_android(params, data=""):
    """Android 签名：md5(SALT_A + 排序后的 k=v 拼接（对象先 JSON.stringify）+ 请求体 + SALT_A)。"""
    ps = "".join("%s=%s" % (k, _sign_str(params[k])) for k in sorted(params))
    return md5(SALT_A + ps + (data or "") + SALT_A)


def sign_key(h, mid, userid, appid=APPID):
    """请求密钥签名：md5(hash + 盐 + appid + mid + userid)。"""
    return md5("%s%s%s%s%s" % (h, SALT_SIGNKEY, appid, mid, userid or 0))


def sign_params_key(data, appid=APPID, clientver=CLIENTVER):
    """参数密钥签名：md5(appid + 盐 + clientver + data)。"""
    return md5("%s%s%s%s" % (appid, SALT_A, clientver, data))


def _der_ints(der):
    """极简 DER 扫描：取出所有 INTEGER 的整数值（够用于解析 SPKI 里的 n/e）。"""
    out = []
    i = 0
    n = len(der)
    while i < n:
        if der[i] != 0x02:
            i += 1
            continue
        i += 1
        if i >= n:
            break
        ln = der[i]
        i += 1
        if ln & 0x80:
            nb = ln & 0x7F
            ln = int.from_bytes(der[i:i + nb], "big")
            i += nb
        val = int.from_bytes(der[i:i + ln], "big")
        i += ln
        out.append(val)
    return out


def _rsa_pub():
    der = base64.b64decode(RSA_PUBLIC_B64)
    vals = [v for v in _der_ints(der) if v > 1]
    # 1024 位模数 + e=65537
    n = max(vals)
    e = next((v for v in vals if v != n and v < 1 << 32), 65537)
    return n, e


def _rsa_raw_hex(plain, n=None, e=None):
    """Raw RSA（无填充：明文左对齐、后面补 0 到 key 长度，hex 小写）。

    酷狗 `/v3/get_my_info` 的 `p` 字段用它（参考实现的 cryptoRSAEncrypt），
    和云歌单的 `rsaEncrypt2`（PKCS#1 v1.5 + 大写 hex）**不是一回事**：
    实测拿 PKCS#1 去调 get_my_info 一直返回 20006（被当成登录失效）；
    换 raw RSA 后立刻通过。大小写也敏感：hex 大写会 20006，必须小写。
    """
    if n is None or e is None:
        n, e = _rsa_pub()
    k = (n.bit_length() + 7) // 8
    if len(plain) > k:
        raise SourceError("RSA 明文过长", KIND_OTHER)
    m = int.from_bytes(plain + b"\x00" * (k - len(plain)), "big")
    return pow(m, e, n).to_bytes(k, "big").hex()


def _rsa_pkcs1_hex(plain, n=None, e=None):
    """RSAES-PKCS1-V1_5 加密 → 大写 hex。"""
    if n is None or e is None:
        n, e = _rsa_pub()
    k = (n.bit_length() + 7) // 8
    if len(plain) > k - 11:
        raise SourceError("RSA 明文过长", KIND_OTHER)
    ps_len = k - len(plain) - 3
    ps = bytearray()
    while len(ps) < ps_len:
        b = os.urandom(1)[0]
        if b:
            ps.append(b)
    em = b"\x00\x02" + bytes(ps) + b"\x00" + plain
    c = pow(int.from_bytes(em, "big"), e, n)
    return c.to_bytes(k, "big").hex().upper()


def _aes_cbc_encrypt(data, key, iv):
    from cryptography.hazmat.primitives import padding as sympad
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    p = sympad.PKCS7(128).padder()
    d = p.update(data) + p.finalize()
    c = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    return c.update(d) + c.finalize()


def _aes_cbc_decrypt(data, key, iv):
    from cryptography.hazmat.primitives import padding as sympad
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    c = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    d = c.update(data) + c.finalize()
    u = sympad.PKCS7(128).unpadder()
    return u.update(d) + u.finalize()


def _cookie_dict(text):
    out = {}
    for part in str(text or "").split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            k = k.strip()
            if k:
                out[k] = v.strip()
    return out


def _cookie_str(d):
    return "; ".join("%s=%s" % (k, d[k]) for k in sorted(d) if str(d[k]).strip())


class KugouSource(Source):
    id = SOURCE_ID
    name = "酷狗音乐"
    prefix = PREFIX
    default_quality = "exhigh"

    def __init__(self, cookie=""):
        self.http = requests.Session()
        self._cookies = _cookie_dict(cookie)
        self._mid = self._cookies.get("mid") or self._cookies.get("KUGOU_API_MID") or md5(str(random.random()))
        self._dfid = self._cookies.get("dfid") or "-"
        self._meta_cache = {}
        self._list_index = {}
        self._qr_mid = ""
        self._sync_cookie()

    # ---------------- cookie / 登录态 ----------------
    def _sync_cookie(self):
        parts = []
        for k in ("token", "userid", "vip_type", "vip_token", "dfid", "t1"):
            if self._cookies.get(k):
                parts.append("%s=%s" % (k, self._cookies[k]))
        parts.append("kg_mid=%s" % self._mid)
        self.http.headers["Cookie"] = "; ".join(parts)

    def set_cookie(self, cookie):
        self._cookies = _cookie_dict(cookie)
        if self._cookies.get("mid"):
            self._mid = self._cookies["mid"]
        if self._cookies.get("dfid"):
            self._dfid = self._cookies["dfid"]
        self._sync_cookie()

    def reset_login(self):
        """开始新一轮扫码前清掉上一次的扫码会话（不动 accounts.json 里已保存的登录态）。"""
        self._cookies = {}
        self._qr_mid = ""
        self._sync_cookie()

    @property
    def cookie(self):
        d = dict(self._cookies)
        d["mid"] = self._mid
        return _cookie_str(d)

    @property
    def userid(self):
        try:
            return int(self._cookies.get("userid") or 0)
        except Exception:
            return 0

    @property
    def token(self):
        return self._cookies.get("token") or ""

    def _logged_in(self):
        return bool(self.token and self.userid)

    # ---------------- 底层请求 ----------------
    def _base_params(self, mid=None):
        return {"dfid": self._dfid, "mid": mid or self._mid, "uuid": "-",
                "appid": APPID, "clientver": CLIENTVER,
                "clienttime": int(time.time())}

    def _base_headers(self, mid=None, ct=None):
        return {"dfid": self._dfid, "clienttime": str(ct or int(time.time())),
                "mid": mid or self._mid, "kg-rc": "1", "kg-thash": "5d816a0",
                "kg-rec": "1", "kg-rf": "B9EDA08A64250DEFFBCADDEE00F8F25F",
                "User-Agent": UA_ANDROID}

    def _request(self, method, path, params=None, data=None, headers=None,
                 base="https://gateway.kugou.com", encrypt="android", timeout=15,
                 sign_key_hash=None, mid=None, no_sign=False, dfid=None):
        p = self._base_params(mid=mid)
        if dfid:
            p["dfid"] = dfid
        if self.token:
            p["token"] = self.token
        if self.userid:
            p["userid"] = self.userid
        if params:
            p.update(params)
        ds = ""
        if data is not None:
            ds = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        # ⚠ key 必须在 signature 之前算：参考 request.js 的顺序是 encryptKey → 序列化 → signature，
        #   所以 signature 里包含 key 字段（顺序反了服务端报 err signature，实测）
        if sign_key_hash:
            p["key"] = sign_key(sign_key_hash, p.get("mid") or self._mid,
                                p.get("userid") or 0, p.get("appid") or APPID)
        if not no_sign:
            if encrypt == "web":
                p["signature"] = sign_web(p, ds)
            else:
                p["signature"] = sign_android(p, ds)
        h = self._base_headers(mid=mid, ct=p["clienttime"])
        if dfid:
            h["dfid"] = dfid
        if headers:
            h.update(headers)
        url = base.rstrip("/") + path
        try:
            if method.upper() == "GET":
                r = self.http.get(url, params=p, headers=h, timeout=timeout)
            else:
                if data is not None and "Content-Type" not in h:
                    h["Content-Type"] = "application/json"
                r = self.http.post(url, params=p, data=(ds.encode("utf-8") if ds else b""),
                                   headers=h, timeout=timeout)
        except Exception as e:
            raise SourceError("酷狗接口请求失败: %r" % (e,), KIND_NETWORK)
        return self._parse(r)

    def _parse(self, r):
        ssa = r.headers.get("ssa-code") or r.headers.get("SSA-CODE") or ""
        try:
            j = r.json()
        except Exception:
            raise SourceError("酷狗接口返回非 JSON (HTTP %s)" % r.status_code, KIND_NETWORK)
        st = j.get("status")
        ec = j.get("error_code") or j.get("errcode") or 0
        if st == 1 or (st is None and not ec):
            return j
        if ec in _AUTH_CODES or ssa:
            raise SourceError("酷狗需要登录或登录已失效（error_code=%s）" % (ec or ssa), KIND_AUTH)
        if ec in _RISK_CODES or ssa:
            raise SourceError("酷狗风控/需要验证（error_code=%s）" % ec, KIND_RISK)
        if ec == 200103:
            raise SourceError("酷狗该功能需要登录（error_code=%s）" % ec, KIND_AUTH)
        if not ec and st:
            # status 非 0 但没有 error_code：是业务状态而不是接口错误
            # （如 /tracker/v5/url 返回 status=2 = 需要 VIP/付费，没有 url）——
            # 交给上层按 status 判断（参考实现也只在 status===0 或 error_code 非 0 时算失败）
            return j
        msg = j.get("error") or j.get("errmsg") or j.get("msg") or ("error_code=%s" % ec)
        raise SourceError("酷狗接口失败: %s" % msg, KIND_OTHER)

    def _cloud_post(self, path, data, timeout=15):
        """云歌单服务（cloudlist.service.kugou.com）加密协议：AES-128-CBC 体 + RSA 会话串 p。"""
        alphabet = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
        aes = "".join(random.choice(alphabet) for _ in range(6))
        h = md5(aes)
        k, iv = h[:16].encode("utf-8"), h[16:32].encode("utf-8")
        ct = int(time.time())
        key = md5("%s%s%s%d" % (APPID, SALT_A, CLIENTVER, ct)).lower()
        try:
            # 和参考实现 JSON.stringify 一样不带空格（compact separators）——带空格的明文服务端解不出
            p = _rsa_pkcs1_hex(json.dumps({"aes": aes, "uid": self.userid,
                                           "token": self.token},
                                          separators=(",", ":")).encode("utf-8"))
        except SourceError:
            raise
        except Exception as e:
            raise SourceError("酷狗云歌单 RSA 加密失败: %r" % (e,), KIND_NETWORK)
        params = {"appid": APPID, "clientver": CLIENTVER, "mid": self._mid,
                  "clienttime": ct, "key": key, "dfid": self._dfid, "p": p}
        try:
            body = _aes_cbc_encrypt(json.dumps(data, ensure_ascii=False,
                                               separators=(",", ":")).encode("utf-8"), k, iv)
        except Exception as e:
            raise SourceError("酷狗云歌单 AES 加密失败: %r" % (e,), KIND_NETWORK)
        headers = {"x-router": "cloudlist.service.kugou.com", "dfid": self._dfid,
                   "clienttime": str(ct), "mid": self._mid, "kg-rc": "1",
                   "kg-thash": "5d816a0", "kg-rec": "1",
                   "kg-rf": "B9EDA08A64250DEFFBCADDEE00F8F25F",
                   "Content-Type": "application/json;charset=utf-8",
                   "User-Agent": UA_ANDROID}
        try:
            r = self.http.post("https://gateway.kugou.com" + path, params=params,
                               data=body, headers=headers, timeout=timeout)
        except Exception as e:
            raise SourceError("酷狗云歌单请求失败: %r" % (e,), KIND_NETWORK)
        raw = r.content
        text = ""
        try:
            text = _aes_cbc_decrypt(raw, k, iv).decode("utf-8")
        except Exception:
            text = ""
        if not text:
            try:
                text = raw.decode("utf-8")
            except Exception:
                text = ""
        try:
            j = json.loads(text)
        except Exception:
            raise SourceError("酷狗云歌单响应无法解析", KIND_NETWORK)
        st = j.get("status")
        ec = j.get("error_code") or j.get("errcode") or 0
        if st == 1 or (st is None and not ec):
            return j
        if ec in _AUTH_CODES:
            raise SourceError("酷狗登录已失效（error_code=%s）" % ec, KIND_AUTH)
        if ec in _RISK_CODES:
            raise SourceError("酷狗风控/需要验证（error_code=%s）" % ec, KIND_RISK)
        raise SourceError("酷狗云歌单失败: %s" % (j.get("error") or j.get("errmsg") or ("error_code=%s" % ec)), KIND_OTHER)

    # ---------------- 登录 ----------------
    def login_qr(self):
        try:
            mid = md5(str(random.random()))
            self._qr_mid = mid
            p = self._base_params(mid=mid)
            p.update({"appid": 1014, "type": 1, "plat": 4,
                      "qrcode_txt": "https://h5.kugou.com/apps/loginQRCode/html/index.html?appid=%d&" % APPID,
                      "srcappid": SRCAPPID})
            p["signature"] = sign_web(p)
            r = requests.get("https://login-user.kugou.com/v2/qrcode", params=p, timeout=15,
                             headers={"User-Agent": UA_WEB})
            j = r.json()
        except Exception as e:
            raise SourceError("获取酷狗登录二维码失败: %r" % (e,), KIND_NETWORK)
        d = j.get("data") or {}
        key = d.get("qrcode") or ""
        img = b""
        b64 = d.get("qrcode_img") or ""
        if b64:
            m = re.search(r"base64,([A-Za-z0-9+/=]+)", b64)
            if m:
                try:
                    img = base64.b64decode(m.group(1))
                except Exception:
                    img = b""
        if not key:
            raise SourceError("酷狗登录二维码缺少 qrcode key（%s）" % (j.get("error_code") or j.get("status")), KIND_NETWORK)
        return {"key": key, "image": img,
                "url": "https://h5.kugou.com/apps/loginQRCode/html/index.html?qrcode=" + key,
                "expires": 300, "_mid": mid}

    def login_poll(self, key):
        try:
            mid = self._qr_mid or self._mid
            p = self._base_params(mid=mid)
            p.update({"plat": 4, "appid": APPID, "srcappid": SRCAPPID,
                      "qrcode": key, "dev": "-"})
            p["signature"] = sign_web(p)
            r = requests.get("https://login-user.kugou.com/v2/get_userinfo_qrcode",
                             params=p, timeout=15, headers={"User-Agent": UA_WEB})
            j = r.json()
        except Exception as e:
            return {"status": "error", "message": "轮询失败: %r" % (e,)}
        d = j.get("data") or {}
        st = d.get("status")
        if st == 1:
            return {"status": "waiting", "message": "请用酷狗音乐 App 扫码"}
        if st == 2:
            return {"status": "scanned", "message": "已扫码，请在手机上确认"}
        if st == 0:
            return {"status": "expired", "message": "二维码已过期，请刷新"}
        if st == 4:
            token = d.get("token") or ""
            uid = d.get("userid") or ""
            if not token:
                return {"status": "error", "message": "酷狗登录成功但未返回 token"}
            self._cookies.update({"token": str(token), "userid": str(uid), "mid": mid})
            self._mid = mid
            if d.get("vip_type") is not None:
                self._cookies["vip_type"] = str(d.get("vip_type"))
            if d.get("vip_token"):
                self._cookies["vip_token"] = str(d.get("vip_token"))
            self._sync_cookie()
            acc = self.fetch_account()
            if not acc:
                acc = {"uid": str(uid), "nickname": "酷狗用户 %s" % uid, "vip": False, "vip_label": ""}
            return {"status": "success", "message": "登录成功", "account": acc,
                    "auth": {"cookie": self.cookie, "uid": acc["uid"], "nickname": acc["nickname"]}}
        return {"status": "error", "message": d.get("msg") or ("未知状态 status=%s" % st)}

    def fetch_account(self):
        if not self._logged_in():
            return None
        ct = int(time.time())
        try:
            p = _rsa_raw_hex(json.dumps({"token": self.token, "clienttime": ct},
                                        separators=(",", ":")).encode("utf-8"))
        except Exception:
            p = ""
        try:
            j = self._request("POST", "/v3/get_my_info",
                              params={"plat": 1},
                              data={"visit_time": ct, "usertype": 1, "p": p,
                                    "userid": self.userid},
                              headers={"x-router": "usercenter.kugou.com"})
            d = j.get("data") or {}
            nick = (d.get("nickname") or d.get("nick_name") or d.get("user_name")
                    or d.get("username") or "")
            vip = bool(int(d.get("vip_type") or self._cookies.get("vip_type") or 0))
            return {"uid": str(d.get("userid") or self.userid),
                    "nickname": nick or ("酷狗用户 %s" % self.userid),
                    "vip": vip, "vip_label": "VIP" if vip else ""}
        except SourceError as e:
            if e.kind == KIND_AUTH:
                return None
            # 网络/风控：登录态还在，昵称退化为本地信息
            return {"uid": str(self.userid), "nickname": "酷狗用户 %s" % self.userid,
                    "vip": bool(int(self._cookies.get("vip_type") or 0)),
                    "vip_label": "VIP" if int(self._cookies.get("vip_type") or 0) else ""}
        except Exception:
            return {"uid": str(self.userid), "nickname": "酷狗用户 %s" % self.userid,
                    "vip": False, "vip_label": ""}

    # ---------------- 歌单 ----------------
    def user_playlists(self, uid):
        if not self._logged_in():
            raise SourceError("未登录酷狗音乐", KIND_AUTH)
        # ⚠ 用普通 android 签名请求（_request），**不是** _cloud_post 的 AES+RSA 云协议：
        #   参考实现里 /v7/get_all_list 就是普通网关请求 + x-router: cloudlist.service.kugou.com；
        #   走云协议会返回 20006（被当成登录失效，实测）。
        j = self._request("POST", "/v7/get_all_list",
                          params={"plat": 1, "userid": self.userid, "token": self.token},
                          data={"userid": self.userid, "token": self.token,
                                "total_ver": 979, "type": 2, "page": 1, "pagesize": 100},
                          headers={"x-router": "cloudlist.service.kugou.com"})
        data = j.get("data") or {}
        rows = data.get("info") or data.get("list") or data.get("lists") or []
        if isinstance(rows, dict):
            rows = rows.get("info") or []
        out = []
        for x in rows:
            if not isinstance(x, dict):
                continue
            gid = x.get("global_collection_id") or x.get("global_collection") or ""
            lid = x.get("list_id") or x.get("listid") or 0
            name = x.get("name") or x.get("list_name") or ""
            cnt = x.get("count") or x.get("song_count") or 0
            is_def = int(x.get("is_def") or 0)
            list_type = int(x.get("list_type") if x.get("list_type") is not None else x.get("type") or 0)
            if is_def == 2 or str(name) in ("我喜欢", "我喜欢的音乐"):
                kind = "fav"
            elif list_type == 1:
                kind = "collected"
            else:
                kind = "created"
            pid = gid or ("list:%s:%s" % (lid, list_type))
            try:
                cnt = int(cnt)
            except Exception:
                cnt = 0
            out.append({"id": str(pid), "name": str(name), "count": cnt, "kind": kind,
                        "_list_id": lid, "_list_type": list_type, "_gid": gid})
            self._list_index[str(pid)] = {"list_id": lid, "list_type": list_type,
                                          "gid": gid, "name": str(name)}
        out.sort(key=lambda p: (0 if p["kind"] == "fav" else 1))
        return out

    def _songs_from_rows(self, rows):
        ids = []
        for s in rows:
            if not isinstance(s, dict):
                continue
            h = s.get("hash") or s.get("FileHash") or ""
            if h:
                ids.append(make_key(PREFIX, str(h).lower()))
        return ids

    def _public_list(self, gid, pagesize=300, max_pages=40, rows_out=None):
        """公开/收藏歌单歌曲：/pubsongs/v2/get_other_list_file_nofilt（不带 x-router）。

        rows_out 传 list 时把原始歌曲行也收集进去（面板预览要拿歌名/歌手，不想再逐首查详情）。
        """
        ids = []
        name = ""
        total = 0
        begin = 0
        for _ in range(max_pages):
            j = self._request("GET", "/pubsongs/v2/get_other_list_file_nofilt",
                              params={"area_code": 1, "begin_idx": begin, "plat": 1,
                                      "type": 1, "mode": 1, "personal_switch": 1,
                                      "extend_fields": "abtags,hot_cmt,popularization",
                                      "pagesize": pagesize, "global_collection_id": gid})
            d = j.get("data") or {}
            if not name:
                li = d.get("list_info") or {}
                name = li.get("list_name") or li.get("name") or ""
            try:
                total = int(d.get("count") or 0)
            except Exception:
                total = 0
            songs = d.get("songs") or []
            if rows_out is not None:
                rows_out.extend(songs)
            ids.extend(self._songs_from_rows(songs))
            if not songs or len(songs) < pagesize:
                break
            begin += len(songs)
            if total and begin >= total:
                break
        return ids, name, total

    def _cloud_list_tracks(self, list_id, list_type, token=None, rows_out=None):
        ids = []
        page = 1
        pagesize = 300
        while page <= 40:
            # 同 user_playlists：普通 android 签名请求，不用云协议（参考 playlist_track_all_new.js）
            j = self._request("POST", "/v4/get_list_all_file_v3",
                              data={"listid": list_id, "userid": self.userid,
                                    "type": int(list_type or 0), "page": page,
                                    "pagesize": pagesize, "area_code": 1,
                                    "allplatform": 1, "show_cover": 1,
                                    "token": self.token},
                              headers={"x-router": "cloudlist.service.kugou.com"})
            data = j.get("data") or {}
            rows = data.get("info") or data.get("songs") or data.get("list") or []
            if isinstance(rows, dict):
                rows = rows.get("info") or []
            if not rows:
                break
            if rows_out is not None:
                rows_out.extend(rows)
            ids.extend(self._songs_from_rows(rows))
            try:
                total = int(data.get("count") or data.get("total") or 0)
            except Exception:
                total = 0
            if len(rows) < pagesize or (total and len(ids) >= total):
                break
            page += 1
        return ids

    def playlist_info(self, pid):
        pid = str(pid)
        info = self._list_index.get(pid) or {}
        ids = []
        name = info.get("name", "")
        gid = info.get("gid") or (pid if pid.startswith("collection_") else "")
        lid = info.get("list_id") or 0
        ltype = info.get("list_type") or 0
        # 自己的云歌单先走云接口（能读私有歌单）；云接口被风控（SSA-CODE / 20028，实测
        # get_list_all_file_v3 经常触发）或没有 listid 时退回公开接口（用 global_collection_id
        # 读 —— 实测「我喜欢」用公开接口也能读到）。公开接口也失败才抛原错误。
        err = None
        rows = []
        if lid and self._logged_in():
            try:
                ids = self._cloud_list_tracks(lid, ltype, rows_out=rows)
            except SourceError as e:
                err = e
                ids = []
                rows = []
        if not ids and gid:
            try:
                ids, nm, total = self._public_list(gid, rows_out=rows)
                if nm and not name:
                    name = nm
            except SourceError:
                if err:
                    raise err
                raise
        elif not ids and not gid and lid and self._logged_in():
            ids = self._cloud_list_tracks(lid, ltype, rows_out=rows)
        # 歌单行自带歌名/歌手/album_id/audio_id → 预填 meta 缓存（2026-12-20：玩家歌单里
        # 有些 hash 旧接口 getSongInfo 不认，返回「请求参数无效」；有行缓存就不用逐首查，
        # song_url 也能拿 album_id/audio_id 走登录态 /tracker/v5/url）
        for s in rows:
            self._cache_row_meta(s)
        return {"id": pid, "name": name, "count": len(ids), "ids": ids}

    def _row_preview(self, s):
        """酷狗歌单行 → {"id","name","artists"}；各接口字段名不统一，做多路兜底。

        公开歌单行：name = "歌手 - 歌名"（如「禾一一 - 北京没有你」），singerinfo = [{"name": ...}]；
        云歌单行：songname / singername / filename 等字段。歌手名优先从 singerinfo / singername 拿，
        歌名再从 name/filename 里去掉「歌手 - 」前缀。
        """
        if not isinstance(s, dict):
            return None
        h = s.get("hash") or s.get("FileHash") or ""
        if not h:
            return None
        name = str(s.get("songname") or s.get("song_name") or s.get("audio_name") or "").strip()
        artist = str(s.get("singername") or s.get("author_name") or "").strip()
        if not artist and isinstance(s.get("singerinfo"), list):
            artist = " / ".join(str(x.get("name") or "") for x in s["singerinfo"]
                                if isinstance(x, dict) and x.get("name"))
        if not name:
            fn = str(s.get("filename") or s.get("file_name") or s.get("name") or "").strip()
            if fn:
                if artist and fn.startswith(artist + " - "):
                    name = fn[len(artist) + 3:].strip()
                else:
                    t, a = split_song_name(fn)
                    name = t or fn
                    artist = artist or a
        return {"id": make_key(PREFIX, str(h).lower()), "name": name, "artists": artist}

    def _cache_row_meta(self, s):
        """歌单行 → 预填 _meta_cache（不逐首调 getSongInfo）。

        2026-12-20：玩家歌单 254 首只进 97 首，150 首报「酷狗歌曲不存在或已下架」——
        实测那些 hash 在旧接口 getSongInfo.php 返回 `{"errcode":2,"error":"请求参数无效"}`、
        tracker 返回 Bad hash，但酷狗 web 接口认（is_publish:1），歌是存在的（新版曲库 hash）。
        歌单行本身自带歌名/歌手/album_id/audio_id → 预填缓存，song_meta 命中就不查旧接口，
        song_url 也能拿 album_id/audio_id 走登录态 /tracker/v5/url。
        """
        if not isinstance(s, dict):
            return
        h = str(s.get("hash") or s.get("FileHash") or "").strip().lower()
        if not h or h in self._meta_cache:
            return
        p = self._row_preview(s)
        if not p or not p.get("name"):
            return
        dur = 0
        for k in ("duration", "timelen", "time_length", "duration_ms"):
            v = s.get(k)
            if v:
                try:
                    f = float(v)
                    dur = int(f / 1000) if f > 10000 else int(f)
                    break
                except Exception:
                    pass
        try:
            priv = int(s.get("privilege") or 0)
        except Exception:
            priv = 0
        pay = 1 if priv >= 10 else 0
        album_id = s.get("album_id") or 0
        audio_id = (s.get("audio_id") or s.get("mixsongid") or s.get("add_mixsongid")
                    or s.get("album_audio_id") or 0)
        self._meta_cache[h] = {
            "id": make_key(PREFIX, h), "name": p.get("name") or "?", "artists": p.get("artists") or "",
            "duration": dur, "album": "", "pic": "", "fee": pay,
            "_hash": h, "_pay": pay,
            "_hashes": {"128": h, "320": s.get("320hash") or "", "sq": s.get("sqhash") or ""},
            "_album_id": album_id, "_audio_id": audio_id,
            "_status": s.get("status"), "_row": True,
        }

    def _search_alt(self, h, meta):
        """hash 旧接口不认时的兜底：按「歌名 歌手」搜索，找同名 + 歌手有交集 + 时长接近的条目。"""
        name = str(meta.get("name") or "").strip()
        artists = str(meta.get("artists") or "").strip()
        if not name or name == "?":
            return None
        q = (name + " " + artists).strip()
        try:
            j = self._request("GET", "/v2/search/song",
                              params={"keyword": q, "page": 1, "pagesize": 10,
                                      "platform": "AndroidFilter", "iscorrection": 1,
                                      "privilegefilter": 0, "area_code": 1, "dopicfull": 1},
                              headers={"x-router": "complexsearch.kugou.com"})
        except Exception:
            return None
        lists = (j.get("data") or {}).get("lists") or []

        def norm(x):
            return re.sub(r"[\s\-_/（）()【】\[\]·.,，。!！?？&'\"、]+", "", str(x or "")).lower()

        want_n = norm(name)
        want_a = norm(artists)
        want_dur = int(meta.get("duration") or 0)
        want_arts = set(x.strip() for x in re.split(r"[/、,，&]", str(artists or "")) if x.strip())
        cands = []
        for s in lists:
            h2 = str(s.get("FileHash") or "").strip().lower()
            if not h2 or h2 == h:
                continue
            n2 = norm(s.get("SongName"))
            a2 = norm(s.get("SingerName"))
            if not n2:
                continue
            if n2 != want_n and want_n not in n2 and n2 not in want_n:
                continue
            if want_a and a2 and want_a not in a2 and a2 not in want_a:
                names2 = set(x.strip() for x in re.split(r"[/、,，&]", str(s.get("SingerName") or "")) if x.strip())
                if not (want_arts & names2):
                    continue
            try:
                dur2 = int(float(s.get("Duration") or 0))
            except Exception:
                dur2 = 0
            # 时长差 ≤10s 优先（同一版本），没有时长达标的再退而取第一个同名同歌手
            dur_ok = (not want_dur) or (not dur2) or abs(dur2 - want_dur) <= 10
            cands.append((0 if dur_ok else 1, s, h2, dur2))
        if not cands:
            return None
        cands.sort(key=lambda x: x[0])
        _, s, h2, dur2 = cands[0]
        try:
            priv = int(s.get("Privilege") or 0)
        except Exception:
            priv = 0
        pay = 1 if priv >= 10 else 0
        m2 = {"id": make_key(PREFIX, h2), "name": str(s.get("SongName") or name),
              "artists": str(s.get("SingerName") or artists).replace("、", " / "),
              "duration": dur2 or want_dur, "album": "", "pic": "", "fee": pay,
              "_hash": h2, "_pay": pay, "_hashes": {"128": h2, "320": "", "sq": ""},
              "_album_id": s.get("AlbumID") or 0,
              "_audio_id": s.get("MixSongID") or s.get("AlbumAudioID") or 0,
              "_status": None, "_alt": True}
        self._meta_cache[h2] = m2
        return h2, m2

    def playlist_songs(self, pid):
        """歌单内歌曲（面板预览）：从歌单行直接拿歌名/歌手，不逐首查详情（那要 N 次请求）。

        分支与 playlist_info 一致：自己的云歌单优先云协议（能读私有歌单），否则公开接口；
        fav / daily 走特殊歌单。行里没有歌名时 name 为空，面板只显示占位。
        """
        pid = str(pid or "").strip()
        if pid == "daily":
            if not self._logged_in():
                return []
            try:
                j = self._request("POST", "/everyday_song_recommend",
                                  params={"platform": "ios"},
                                  headers={"x-router": "everydayrec.service.kugou.com"},
                                  data={})
            except Exception:
                return []
            d = j.get("data")
            rows = d if isinstance(d, list) else (
                (d or {}).get("song_list") or (d or {}).get("info") or (d or {}).get("list") or [])
            return [p for p in (self._row_preview(s) for s in rows) if p]
        if pid == "fav":
            if not self._logged_in():
                raise SourceError("未登录酷狗音乐", KIND_AUTH)
            pls = self.user_playlists(self.userid)
            fav = next((p for p in pls if p.get("kind") == "fav"), None)
            if not fav:
                raise SourceError("找不到「我喜欢」歌单", KIND_NOTFOUND)
            return self.playlist_songs(fav["id"])
        info = self._list_index.get(pid) or {}
        rows = []
        gid = info.get("gid") or (pid if pid.startswith("collection_") else "")
        lid = info.get("list_id") or 0
        ltype = info.get("list_type") or 0
        err = None
        if lid and self._logged_in():
            try:
                self._cloud_list_tracks(lid, ltype, rows_out=rows)
            except SourceError as e:
                err = e
                rows = []
        if not rows and gid:
            try:
                self._public_list(gid, rows_out=rows)
            except SourceError:
                if err:
                    raise err
                raise
        elif not rows and not gid and lid and self._logged_in():
            self._cloud_list_tracks(lid, ltype, rows_out=rows)
        out, seen = [], set()
        for s in rows:
            self._cache_row_meta(s)
            p = self._row_preview(s)
            if p and p["id"] not in seen:
                seen.add(p["id"])
                out.append(p)
        return out

    def fav_ids(self):
        if not self._logged_in():
            raise SourceError("未登录酷狗音乐", KIND_AUTH)
        pls = self.user_playlists(self.userid)
        fav = next((p for p in pls if p.get("kind") == "fav"), None)
        if not fav:
            raise SourceError("找不到「我喜欢」歌单", KIND_NOTFOUND)
        ids = self.playlist_info(fav["id"])["ids"]
        if not ids:
            raise SourceError("「我喜欢」歌单为空或读取失败", KIND_NOTFOUND)
        return ids

    def daily_ids(self):
        """每日推荐：需要登录；接口不稳定时返回 []（不阻塞同步）。"""
        if not self._logged_in():
            return []
        try:
            j = self._request("POST", "/everyday_song_recommend",
                              params={"platform": "ios"},
                              headers={"x-router": "everydayrec.service.kugou.com"},
                              data={})
        except Exception:
            return []
        d = j.get("data")
        rows = []
        if isinstance(d, list):
            rows = d
        elif isinstance(d, dict):
            rows = d.get("song_list") or d.get("info") or d.get("list") or []
        return self._songs_from_rows(rows)

    # ---------------- 歌曲 ----------------
    def song_meta(self, sid):
        h = strip_prefix(sid, PREFIX).lower()
        if h in self._meta_cache:
            return dict(self._meta_cache[h])
        try:
            r = self.http.get("https://m.kugou.com/app/i/getSongInfo.php",
                              params={"cmd": "playInfo", "hash": h},
                              headers={"User-Agent": UA_WEB}, timeout=15)
            j = r.json()
        except Exception as e:
            raise SourceError("获取酷狗歌曲信息失败: %r" % (e,), KIND_NETWORK)
        if not j.get("songName") and not j.get("fileName"):
            # 2026-12-20：旧接口对新版曲库 hash 返回 {"errcode":2,"error":"请求参数无效"}
            # （酷狗 web 接口认这个 hash、歌是存在的）→ 不能当「已下架」永久拉黑（KIND_OTHER 不记 seen）
            if j.get("errcode") == 2 or "参数无效" in str(j.get("error") or ""):
                raise SourceError("酷狗旧接口不认这个 hash（%s）" % (j.get("error") or "errcode 2"), KIND_OTHER)
            raise SourceError("酷狗歌曲不存在或已下架", KIND_NOTFOUND)
        artist = j.get("singerName") or j.get("author_name") or ""
        artists = " / ".join(x for x in str(artist).split("、") if x)
        img = j.get("album_img") or j.get("imgUrl") or ""
        if img:
            img = img.replace("{size}", "400")
        try:
            duration = int(float(j.get("timeLength") or 0))
        except Exception:
            duration = 0
        pay = 0
        if j.get("status") == 0 or str(j.get("error") or "").find("付费") >= 0:
            pay = 1
        if int(j.get("pay_type") or 0) >= 3 or int(j.get("privilege") or 0) >= 10:
            pay = 1
        extra = j.get("extra") or {}
        m = {"id": make_key(PREFIX, h),
             "name": j.get("songName") or j.get("fileName") or "?",
             "artists": artists,
             "duration": duration,
             "album": "",
             "pic": img,
             "fee": pay,
             "_hash": h,
             "_pay": pay,
             "_hashes": {"128": extra.get("128hash") or h,
                         "320": extra.get("320hash") or "",
                         "sq": extra.get("sqhash") or ""},
             "_album_id": j.get("albumid") or j.get("req_albumid") or 0,
             "_audio_id": j.get("album_audio_id") or j.get("audio_id") or 0,
             "_status": j.get("status")}
        self._meta_cache[h] = m
        return dict(m)

    def _tracker_url(self, h, br="hq"):
        """trackercdn /i/v2 取流：免费歌 status=1 有 url，付费歌 status=2。"""
        key = md5(h.lower() + "kgcloudv2")
        try:
            r = self.http.get("http://trackercdn.kugou.com/i/v2/",
                              params={"key": key, "hash": h.lower(), "br": br,
                                      "appid": APPID, "pid": 2, "cmd": 25,
                                      "behavior": "play"},
                              headers={"User-Agent": UA_ANDROID}, timeout=15)
            j = r.json()
        except Exception as e:
            raise SourceError("酷狗取流失败: %r" % (e,), KIND_NETWORK)
        st = j.get("status")
        if st == 1:
            urls = j.get("url") or []
            if urls:
                return {"url": urls[0], "ext": j.get("extName") or "mp3",
                        "br": int(j.get("bitRate") or 128000),
                        "size": int(j.get("fileSize") or 0)}
        return {"status": st}

    def _v5_url(self, h, meta):
        """登录后的 /tracker/v5/url（匿名返回 20028 SSA；登录后可用）。

        参数/签名照参考 song_url_auth.js：路径是 /tracker/v5/url、**不带 signature**
        （notSign）、只带 key=signKey(hash, mid, userid, appid)；dfid 用随机 24 位
        （参考里 cookie 没 dfid 时也这么干）。之前用 /v5/url + signature 一直 err signature。
        """
        if not self._logged_in():
            return ""
        dfid = "".join(random.choice("0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ")
                       for _ in range(24))
        try:
            j = self._request("GET", "/tracker/v5/url",
                              params={"album_id": int(meta.get("_album_id") or 0),
                                      "area_code": 1, "module": "",
                                      "hash": h.lower(), "need_m": 0,
                                      "ssa_flag": "is_fromtrack", "version": 11430,
                                      "open_time": 0, "ptype": 0, "need_ogg": 1,
                                      "page_id": 151369488, "auth": "", "mtype": 0,
                                      "quality": "128",
                                      "album_audio_id": int(meta.get("_audio_id") or 0),
                                      "behavior": "play", "pid": 2, "module_id": 51,
                                      "cmd": 26, "pidversion": 3001,
                                      "ppage_id": "463467626,350369493,788954147",
                                      "clientver": 11561, "cdnBackup": 1},
                              sign_key_hash=h, dfid=dfid)
        except SourceError as e:
            if e.kind == KIND_RISK:
                raise SourceError("酷狗要求二次验证（SSA），暂时取不到播放地址", KIND_RISK)
            raise
        data = j.get("data") or {}
        urls = data.get("url") or j.get("url") or []
        if isinstance(urls, str):
            urls = [urls]
        for u in urls:
            if u:
                ext = data.get("extName") or ("mp3" if ".mp3" in str(u) else "m4a")
                return {"url": u, "ext": ext,
                        "br": int(data.get("bitRate") or 128000), "size": 0}
        return ""

    def song_url(self, sid, quality=None, play_trial=False):
        h = strip_prefix(sid, PREFIX).lower()
        meta = self.song_meta(h)
        info = self._tracker_url(h)
        if not info.get("url") and self._logged_in():
            # trackercdn 不给：已登录试 /v5/url（需要 meta 里行缓存带来的 album_id / album_audio_id）
            try:
                v5 = self._v5_url(h, meta)
                if v5:
                    info = v5
            except SourceError as e:
                if e.kind == KIND_RISK and not meta.get("_pay"):
                    raise SourceError("酷狗风控/需要验证（SSA），该歌曲暂时取不到", KIND_RISK)
                if e.kind == KIND_RISK:
                    raise SourceError("需要 VIP / 付费（酷狗音乐）", KIND_VIP)
                if e.kind not in (KIND_OTHER,):
                    raise
                # KIND_OTHER（illegal hash 等）→ 下面用搜索兜底
        if not info.get("url"):
            # 兜底（2026-12-20）：hash 旧接口不认（getSongInfo 请求参数无效 / tracker Bad hash）
            # → 按「歌名 歌手」搜索匹配到有效 hash 再取流（歌单行缓存的 meta 里有歌名/歌手）
            alt = self._search_alt(h, meta)
            if alt is not None:
                h2, meta2 = alt
                info2 = self._tracker_url(h2)
                if not info2.get("url") and self._logged_in():
                    try:
                        v5b = self._v5_url(h2, meta2)
                        if v5b:
                            info2 = v5b
                    except SourceError:
                        pass
                if info2.get("url"):
                    info, h, meta = info2, h2, meta2
        if not info.get("url"):
            if meta.get("_pay") or info.get("status") == 2:
                raise SourceError("需要 VIP / 付费（酷狗音乐）", KIND_VIP)
            raise SourceError("无版权 / 不可播放（酷狗音乐）", KIND_NOCOPYRIGHT)
        m = {k: v for k, v in meta.items() if not k.startswith("_")}
        m["ext"] = info.get("ext") or "mp3"
        m["br"] = info.get("br") or 128000
        return m, info["url"]

    def download_headers(self):
        return {"User-Agent": UA_ANDROID}

    def lyric(self, sid):
        h = strip_prefix(sid, PREFIX).lower()
        try:
            r = self.http.get("http://krcs.kugou.com/search",
                              params={"ver": 1, "man": "yes", "client": "mobi",
                                      "keyword": "", "duration": "", "hash": h},
                              headers={"User-Agent": UA_WEB}, timeout=12)
            j = r.json()
            cands = j.get("candidates") or []
            if not cands:
                return ""
            c = cands[0]
            r2 = self.http.get("https://lyrics.kugou.com/download",
                               params={"ver": 1, "client": "pc", "id": c.get("id"),
                                       "accesskey": c.get("accesskey"), "fmt": "lrc",
                                       "charset": "utf8"},
                               headers={"User-Agent": UA_WEB}, timeout=12)
            j2 = r2.json()
            content = j2.get("content") or ""
            if not content:
                return ""
            return base64.b64decode(content).decode("utf-8", "replace")
        except Exception:
            return ""

    def search(self, keyword, page=1, limit=10):
        try:
            j = self._request("GET", "/v2/search/song",
                              params={"keyword": keyword, "page": page,
                                      "pagesize": min(max(int(limit), 1), 30),
                                      "platform": "AndroidFilter", "iscorrection": 1,
                                      "privilegefilter": 0, "area_code": 1,
                                      "dopicfull": 1},
                              headers={"x-router": "complexsearch.kugou.com"})
        except Exception:
            return []
        out = []
        for s in (j.get("data") or {}).get("lists") or []:
            h = s.get("FileHash") or ""
            if not h:
                continue
            singers = str(s.get("SingerName") or "").replace("、", " / ")
            try:
                dur = int(float(s.get("Duration") or 0))
            except Exception:
                dur = 0
            pay = 1 if (int(s.get("Privilege") or 0) >= 10 or int(s.get("PayType") or 0) >= 3) else 0
            out.append({"id": make_key(PREFIX, h.lower()),
                        "name": s.get("SongName") or "",
                        "artists": singers, "duration": dur,
                        "album": "", "fee": pay})
        return out

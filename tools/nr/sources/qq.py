# -*- coding: utf-8 -*-
"""QQ 音乐适配层：扫码登录（ptqrshow/ptqrlogin → OAuth → QQLogin 换 musickey）、
我的歌单、歌单歌曲、取流（UrlGetVkey）、歌词、搜索。

参考实现：kendu76/dsh-music-player lib/qq.js（纯 QQ 扫码链路）。
接口实测（2026-12-18）：
  · 匿名：搜索 client_search_cp / 歌词 fcg_query_lyric_new.fcg / 公开歌单 CgiGetDiss /
    歌曲详情 get_song_detail_yqq / 免费歌 UrlGetVkey（O801 ogg / M500 mp3 / C400 m4a 可下）
  · 付费歌：purl 为空 → 按 VIP 跳过并提示
  · 需登录：GetPlaylistByUin（我的歌单）、CgiGetDiss dirid=201（我喜欢）
"""
import json
import random
import re
import time
from urllib.parse import quote, unquote

import requests

from ..humanerr import human_err
from .base import (
    KIND_AUTH, KIND_NETWORK, KIND_NOCOPYRIGHT, KIND_NOTFOUND, KIND_OTHER,
    KIND_RATELIMIT, KIND_VIP, Source, SourceError, make_key, strip_prefix,
)

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36")
PREFIX = "qq:"
SOURCE_ID = "qq"

# 取流前缀链：按音质优先。O801=ogg(约192k) / M500=mp3(128k) / C400=m4a(128k) / AI00·Q001·F000=flac
# ⚠ 仍然不取 O801（ogg），但原因 2026-12-21 修正：游戏插件按「扩展名」选解码器，
#   Ogg Vorbis 存成 .ogg 是能播的；不可靠的是 QQ 的 O801 曾因老版本按其它扩展名落盘 /
#   未按内容定名而在 radio.log 刷 "skipped unreadable"（且 Ogg Opus 插件不认）。
#   链里继续只要 flac / mp3 / m4a —— 这三种扩展名最稳，不需要依赖 Ogg 解码。
#   （media_mid 取不到 mp3/m4a 时会自动退回用 songmid 再取一次，见 song_url。）
PREFIX_CHAIN = {
    "lossless": [("AI00", "flac"), ("Q001", "flac"), ("F000", "flac"),
                 ("M500", "mp3"), ("C400", "m4a")],
    "exhigh": [("M500", "mp3"), ("C400", "m4a")],
    "higher": [("M500", "mp3"), ("C400", "m4a")],
    "standard": [("M500", "mp3"), ("C400", "m4a")],
}

STREAM_BASE = "https://ws.stream.qqmusic.qq.com/"


def hash33(s):
    """QQ ptqrtoken：h = h*33 + ord(c)，取 31 位。"""
    h = 0
    for ch in str(s or ""):
        h = ((h << 5) + h + ord(ch)) & 0x7FFFFFFF
    return h


def qq_gtk(s):
    """QQ 音乐 g_tk（CSRF）：seed 5381，h += (h<<5)+ord(c)，取 31 位。"""
    h = 5381
    for ch in str(s or ""):
        h += (h << 5) + ord(ch)
    return h & 0x7FFFFFFF


def parse_ptui(text):
    """解析 ptuiCB('66','0','','0','二维码未失效。', '') → (code, redirect, msg)。"""
    vals = re.findall(r"'([^']*)'", str(text or ""))
    code = vals[0] if len(vals) > 0 else ""
    redirect = vals[2] if len(vals) > 2 else ""
    msg = vals[4] if len(vals) > 4 else ""
    return code, redirect, msg


def _cookie_str(cookies):
    return "; ".join("%s=%s" % (k, cookies[k]) for k in sorted(cookies) if str(cookies[k]).strip())


def _cookie_dict(text):
    out = {}
    for part in str(text or "").split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            k = k.strip()
            if k:
                out[k] = v.strip()
    return out


def _set_cookies(session, resp):
    """把 Set-Cookie 收进 dict（空值删除标记不覆盖已有真实值）。"""
    out = {}
    for c in resp.raw.headers.getlist("Set-Cookie") if hasattr(resp.raw, "headers") else []:
        p = c.split(";")[0]
        if "=" not in p:
            continue
        k, v = p.split("=", 1)
        k, v = k.strip(), v.strip()
        if v == "" and out.get(k):
            continue
        out[k] = v
    return out


class QQSource(Source):
    id = SOURCE_ID
    name = "QQ 音乐"
    prefix = PREFIX
    default_quality = "exhigh"

    def __init__(self, cookie=""):
        self.http = requests.Session()
        self.http.headers.update({"User-Agent": UA, "Referer": "https://y.qq.com/",
                                  "Accept": "*/*"})
        self._meta_cache = {}
        self._cookies = _cookie_dict(cookie)
        self._qr_mode = "qq"        # "qq" = 手机 QQ 扫码（ptqrshow）；"qqmusic" = QQ 音乐 App 扫码（MQTT）
        self._qr_qid = ""
        self._qr_mqtt = None
        self._sync_cookie()

    # ---------------- cookie / 登录态 ----------------
    def _sync_cookie(self):
        ck = _cookie_str(self._cookies)
        if ck:
            self.http.headers["Cookie"] = ck
        else:
            self.http.headers.pop("Cookie", None)

    def set_cookie(self, cookie):
        self._cookies = _cookie_dict(cookie)
        self._sync_cookie()

    def _close_qr_mqtt(self):
        if self._qr_mqtt is not None:
            try:
                self._qr_mqtt.close()
            except Exception:
                pass
            self._qr_mqtt = None

    def reset_login(self):
        """开始新一轮扫码前清掉上一次的扫码会话（不动 accounts.json 里已保存的登录态）。"""
        self._cookies = {}
        self._qr_sig = ""
        self._qr_mode = "qq"
        self._qr_qid = ""
        self._close_qr_mqtt()
        self._sync_cookie()

    @property
    def cookie(self):
        return _cookie_str(self._cookies)

    def _auth(self):
        c = self._cookies
        uin = c.get("uin") or c.get("musicid") or c.get("ptui_loginuin") or ""
        uin = str(uin).lstrip("o") if uin else ""
        key = c.get("qqmusic_key") or c.get("qm_keyst") or c.get("musickey") or c.get("p_skey") or ""
        if not key:
            return None
        login_type = c.get("tmeLoginType") or ("1" if key.startswith("W_X") else "2")
        return {"uin": uin, "musickey": key, "loginType": str(login_type),
                "encrypt_uin": c.get("encrypt_uin") or c.get("encuin") or ""}

    def _authed_comm(self):
        a = self._auth()
        comm = {"ct": 11, "cv": 14090008, "v": 14090008, "format": "json",
                "inCharset": "utf-8", "outCharset": "utf-8", "notice": 0,
                "platform": "yqq.json", "needNewCode": 1, "tmeAppID": "qqmusic"}
        if a:
            comm.update({"uid": a["uin"], "qq": a["uin"], "loginUin": a["uin"],
                         "authst": a["musickey"], "tmeLoginType": a["loginType"]})
        return comm

    # ---------------- 底层请求 ----------------
    def _post_musicu(self, body, timeout=15):
        try:
            r = self.http.post("https://u.y.qq.com/cgi-bin/musicu.fcg",
                               data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                               headers={"Content-Type": "application/json",
                                        "Referer": "https://y.qq.com/"},
                               timeout=timeout)
            return r.json()
        except Exception as e:
            raise SourceError("QQ 音乐接口请求失败：%s" % human_err(e), KIND_NETWORK)

    # ---------------- 登录 ----------------
    def login_qr(self, mode="qq"):
        """扫码登录：mode="qq" 手机 QQ 扫码（ptqrshow）；mode="qqmusic" QQ 音乐 App 扫码（MQTT）。

        返回 {"key", "image", "url", "expires"}；qqmusic 模式 key 是 qrcodeID，没有 url。
        """
        mode = "qqmusic" if str(mode or "").lower() in ("qqmusic", "qq_music", "mobile", "app") else "qq"
        self._qr_mode = mode
        self._close_qr_mqtt()
        if mode == "qqmusic":
            from ..qq_mqtt import create_qr
            try:
                q = create_qr()
            except Exception as e:
                raise SourceError("获取 QQ 音乐扫码二维码失败：%s" % human_err(e), KIND_NETWORK)
            self._qr_qid = q["qrcode_id"]
            return {"key": q["qrcode_id"], "image": q["image"], "url": "",
                    "expires": q.get("expires") or 300}
        try:
            s = requests.Session()
            s.headers.update({"User-Agent": UA})
            p = {"appid": "716027609", "e": "2", "l": "M", "s": "3", "d": "72",
                 "v": "4", "t": "%.16f" % random.random(), "daid": "383",
                 "pt_3rd_aid": "100497308"}
            r = s.get("https://ssl.ptlogin2.qq.com/ptqrshow", params=p,
                      headers={"Referer": "https://y.qq.com/"}, timeout=15)
            if r.status_code != 200 or len(r.content) < 50:
                raise SourceError("获取 QQ 登录二维码失败（HTTP %s），请稍后重试" % r.status_code, KIND_NETWORK)
            qrsig = ""
            for c in s.cookies:
                if c.name == "qrsig":
                    qrsig = c.value
            if not qrsig:
                qrsig = r.cookies.get("qrsig", "")
            if not qrsig:
                raise SourceError("QQ 登录二维码不完整，请刷新二维码重试", KIND_NETWORK)
            self._qr_sig = qrsig
            return {"key": qrsig, "image": r.content,
                    "url": "https://ssl.ptlogin2.qq.com/ptqrshow?appid=716027609&daid=383",
                    "expires": 120}
        except SourceError:
            raise
        except Exception as e:
            raise SourceError("获取 QQ 登录二维码失败：%s" % human_err(e), KIND_NETWORK)

    def login_poll(self, key):
        if self._qr_mode == "qqmusic":
            return self._login_poll_mobile(key)
        qrsig = str(key or getattr(self, "_qr_sig", "") or "")
        if not qrsig:
            return {"status": "error", "message": "二维码信息丢失了，请刷新二维码"}
        try:
            p = {"u1": "https://graph.qq.com/oauth2.0/login_jump",
                 "ptqrtoken": str(hash33(qrsig)), "ptredirect": "100",
                 "h": "1", "t": "1", "g": "1", "from_ui": "1", "ptlang": "2052",
                 "action": "0-0-%d" % int(time.time() * 1000),
                 "js_ver": "21072115", "js_type": "1", "login_sig": "",
                 "pt_uistyle": "40", "aid": "716027609", "daid": "383",
                 "pt_3rd_aid": "100497308", "has_onekey": "1", "pttype": "1",
                 "service": "ptqrlogin", "nodirect": "0"}
            s = requests.Session()
            s.headers.update({"User-Agent": UA})
            r = s.get("https://ssl.ptlogin2.qq.com/ptqrlogin", params=p,
                      headers={"Referer": "https://xui.ptlogin2.qq.com/",
                               "Cookie": "qrsig=" + qrsig}, timeout=15)
            code, redirect, msg = parse_ptui(r.text)
        except Exception as e:
            return {"status": "error", "message": "查询扫码结果失败：%s" % human_err(e)}
        if code == "66":
            return {"status": "waiting", "message": "请用 QQ 手机版扫码"}
        if code == "67":
            return {"status": "scanned", "message": "已扫码，请在手机上确认"}
        if code == "65":
            return {"status": "expired", "message": "二维码已过期，请刷新"}
        if code != "0":
            return {"status": "error", "message": msg or "扫码没成功，请刷新二维码重试"}
        # 成功：跟随跳转收集 cookie → OAuth 拿 code → QQLogin 换 musickey
        try:
            cookies = _cookie_dict("; ".join(
                "%s=%s" % (c.name, c.value) for c in s.cookies))
            cookies.update(_set_cookies(s, r))
            if redirect:
                cookies = self._follow_redirects(redirect, cookies)
            cookies = self._exchange_musickey(cookies, redirect)
            self._cookies = cookies
            self._sync_cookie()
            acc = self.fetch_account()
            if not acc:
                return {"status": "error", "message": "扫码成功但未拿到 QQ 音乐登录态（musickey）"}
            return {"status": "success", "message": "登录成功", "account": acc,
                    "auth": {"cookie": self.cookie, "uid": acc["uid"],
                             "nickname": acc["nickname"]}}
        except Exception as e:
            return {"status": "error", "message": "换取 QQ 音乐登录态失败：%s" % human_err(e)}

    def _login_poll_mobile(self, key):
        """QQ 音乐 App 扫码：从 MQTT 推送事件取状态，成功时用 Login 换最终 musickey。"""
        qid = self._qr_qid or str(key or "")
        if not qid:
            return {"status": "error", "message": "二维码信息丢失了，请刷新二维码"}
        if self._qr_mqtt is None:
            from ..qq_mqtt import MobileQrSession
            self._qr_mqtt = MobileQrSession(qid)
        ev = self._qr_mqtt.poll(1.0)
        typ = ev.get("type")
        if typ == "scanned":
            return {"status": "scanned", "message": "已扫码，请在 QQ音乐 App 中确认"}
        if typ == "timeout":
            self._close_qr_mqtt()
            return {"status": "expired", "message": "二维码已过期，请刷新"}
        if typ in ("canceled", "loginFailed"):
            self._close_qr_mqtt()
            return {"status": "error", "message": "QQ 音乐扫码被取消或失败，请刷新二维码重试"}
        if typ == "error":
            self._close_qr_mqtt()
            return {"status": "error", "message": ev.get("message") or "连接 QQ 音乐扫码服务器失败，请刷新二维码重试"}
        if typ == "cookies":
            try:
                return self._finish_mobile_login(qid, ev.get("payload") or {})
            except Exception as e:
                self._close_qr_mqtt()
                return {"status": "error", "message": "换取 QQ 音乐登录态失败：%s" % human_err(e)}
        return {"status": "waiting", "message": "请用 QQ音乐 App 扫码"}

    def _finish_mobile_login(self, qid, payload):
        """MQTT cookies 事件 → music.login.LoginServer/Login 换 musickey → 写登录态。"""
        cookies_obj = payload.get("cookies") if isinstance(payload, dict) else {}
        cookies_obj = cookies_obj if isinstance(cookies_obj, dict) else {}

        def _val(x):
            return x.get("value") if isinstance(x, dict) else x

        musicid = str(_val(cookies_obj.get("qqmusic_uin")) or "")
        mqtt_token = str(_val(cookies_obj.get("qqmusic_key")) or "")
        login_type = str(_val(cookies_obj.get("tmeLoginType")) or "6")
        if not musicid or not mqtt_token:
            raise SourceError("扫码成功但没拿到 QQ 音乐凭证", KIND_AUTH)
        comm = {"ct": 11, "cv": 14090008, "v": 14090008, "format": "json",
                "inCharset": "utf-8", "outCharset": "utf-8", "notice": 0,
                "platform": "yqq.json", "needNewCode": 1, "tmeAppID": "qqmusic",
                "tmeLoginType": 6}
        mid_param = int(musicid) if musicid.isdigit() else musicid
        body = {"comm": comm,
                "req": {"module": "music.login.LoginServer", "method": "Login",
                        "param": {"musicid": mid_param, "qrCodeID": qid, "token": mqtt_token}}}
        data = {}
        try:
            j = self._post_musicu(body)
            req = j.get("req") or {}
            if j.get("code") in (0, None) and req.get("code") in (0, None):
                data = req.get("data") or {}
        except Exception:
            data = {}
        if not data:
            # 换票失败时退回 MQTT 推送的 token（部分账号可直接用）
            data = {"musicid": musicid, "musickey": mqtt_token, "loginType": login_type}
        key = data.get("musickey") or data.get("music_key") or data.get("qqmusic_key") or mqtt_token
        mid = str(data.get("musicid") or data.get("str_musicid") or musicid)
        cookies = {"uin": mid, "musicid": mid, "musickey": key,
                   "qqmusic_key": key, "qm_keyst": key,
                   "tmeLoginType": str(data.get("loginType") or login_type or 6)}
        for k in ("openid", "refresh_token", "access_token", "unionid", "str_musicid",
                  "encrypt_uin", "refresh_key"):
            if data.get(k):
                cookies[k] = str(data[k])
        self._cookies = cookies
        self._sync_cookie()
        acc = self.fetch_account()
        if not acc:
            raise SourceError("扫码成功但未拿到 QQ 音乐登录态", KIND_AUTH)
        self._close_qr_mqtt()
        return {"status": "success", "message": "登录成功", "account": acc,
                "auth": {"cookie": self.cookie, "uid": acc["uid"], "nickname": acc["nickname"]}}

    def _follow_redirects(self, url, cookies, max_hops=8):
        cur = url
        referer = "https://y.qq.com/"
        s = requests.Session()
        s.headers.update({"User-Agent": UA})
        for _ in range(max_hops):
            if not cur:
                break
            try:
                r = s.get(cur, headers={"Referer": referer, "Cookie": _cookie_str(cookies)},
                          allow_redirects=False, timeout=15)
            except Exception:
                break
            for c in r.cookies:
                if c.value or not cookies.get(c.name):
                    cookies[c.name] = c.value
            loc = r.headers.get("Location") or ""
            if not loc or not (300 <= r.status_code < 400):
                break
            cur = requests.compat.urljoin(cur, loc)
            referer = cur
        return cookies

    def _exchange_musickey(self, cookies, redirect_url):
        """QQ 扫码拿到的只是 QQ 网页 cookie；要换 QQ 音乐 musickey 需两步：
        graph.qq.com/oauth2.0/authorize 拿 code → musicu.fcg QQLogin。"""
        if cookies.get("qqmusic_key") or cookies.get("qm_keyst") or cookies.get("musickey"):
            return cookies
        gtk_src = (cookies.get("p_skey") or cookies.get("skey") or cookies.get("p_lskey")
                   or cookies.get("lskey") or cookies.get("qqmusic_key") or "")
        oauth = "https://graph.qq.com/oauth2.0/authorize"
        oauth_redirect = "https://y.qq.com/portal/wx_redirect.html?login_type=1&surl=https://y.qq.com/"
        form = {"response_type": "code", "client_id": "100497308",
                "redirect_uri": oauth_redirect, "scope": "all", "state": "state",
                "switch": "", "from_ptlogin": "1", "src": "1", "update_auth": "1",
                "openapi": "80901010_1030", "g_tk": str(qq_gtk(gtk_src)),
                "auth_time": str(int(time.time() * 1000)),
                "ui": "DFEC5395-9E69-4D3E-96A6-300BB770874D"}
        s = requests.Session()
        s.headers.update({"User-Agent": UA})
        r = s.post(oauth, data=form, allow_redirects=False, timeout=15,
                   headers={"Referer": "https://xui.ptlogin2.qq.com/",
                            "Content-Type": "application/x-www-form-urlencoded",
                            "Cookie": _cookie_str(cookies)})
        for c in r.cookies:
            cookies[c.name] = c.value
        loc = r.headers.get("Location") or ""
        m = re.search(r"[?&]code=([^&]+)", loc)
        if not m:
            m = re.search(r"code%3D([^&]+)", loc)
        if not m:
            raise SourceError("QQ 授权没有完成（没拿到登录凭证），请重新扫码", KIND_AUTH)
        code = unquote(m.group(1))
        body = {"comm": {"g_tk": 5381, "platform": "yqq", "ct": 24, "cv": 0},
                "req": {"module": "QQConnectLogin.LoginServer", "method": "QQLogin",
                        "param": {"code": code}}}
        r2 = s.post("https://u.y.qq.com/cgi-bin/musicu.fcg",
                    data=json.dumps(body).encode("utf-8"),
                    headers={"Referer": "https://y.qq.com/portal/wx_redirect.html?login_type=1&surl=https://y.qq.com/",
                             "Origin": "https://y.qq.com",
                             "Content-Type": "application/x-www-form-urlencoded",
                             "Cookie": _cookie_str(cookies)}, timeout=15)
        for c in r2.cookies:
            cookies[c.name] = c.value
        try:
            j = r2.json()
        except Exception:
            raise SourceError("QQ 登录接口返回了看不懂的内容，请稍后重试", KIND_NETWORK)
        if j.get("code") not in (0, None) or (j.get("req") or {}).get("code") not in (0, None):
            msg = ((j.get("req") or {}).get("message") or (j.get("req") or {}).get("msg")
                   or j.get("message") or "code=%s" % j.get("code"))
            raise SourceError("QQ 登录失败：%s" % msg, KIND_AUTH)
        data = (j.get("req") or {}).get("data") or {}
        key = data.get("musickey") or data.get("music_key") or data.get("qqmusic_key") or ""
        if key:
            cookies["musickey"] = key
            cookies["qqmusic_key"] = key
            cookies["qm_keyst"] = key
        mid = data.get("musicid") or data.get("uin") or data.get("userid") or ""
        if mid and not cookies.get("uin"):
            cookies["uin"] = str(mid)
        if data.get("refresh_key"):
            cookies["refresh_key"] = data["refresh_key"]
        if data.get("refresh_token"):
            cookies["refresh_token"] = data["refresh_token"]
        if data.get("encrypt_uin"):
            cookies["encrypt_uin"] = data["encrypt_uin"]
        # 2026-12-24：登录响应里带会员信息就记下来（vipType：1=豪华绿钻 2=普通绿钻 3=绿钻豪华版），
        # fetch_account 的 vip_label 细分要用；没有就不写（保持旧登录态兼容）。
        vt = data.get("vipType") or data.get("vip_type")
        if vt is not None:
            try:
                cookies["vip_type"] = str(int(vt))
            except (TypeError, ValueError):
                pass
        if data.get("vip") is not None:
            cookies["is_vip"] = "1" if data.get("vip") else ""
        return cookies

    def fetch_account(self):
        """QQ 音乐没有便宜可靠的登录态探测接口（GetLoginUserInfo 对有效会话也返回 500003，
        见参考实现注释）——这里只做本地判断：有 musickey 就认为已登录，昵称从 cookie 取。

        2026-12-24：会员档位细分（vip_type：1=豪华绿钻 2=普通绿钻 3=绿钻豪华版，
        认不出的非 0 值按「绿钻会员」显示；扫码响应里带 vipType 时自动记录）。
        """
        a = self._auth()
        if not a:
            return None
        nick = (self._cookies.get("qq_nickname") or self._cookies.get("nick")
                or self._cookies.get("nickname") or "")
        vip, label = self._vip_info()
        return {"uid": a["uin"], "nickname": nick or ("QQ " + str(a["uin"]) if a["uin"] else "QQ 用户"),
                "vip": vip, "vip_label": label}

    def _vip_info(self):
        """返回 (是否会员, 档位文案)：vt 未知但旧 cookie 有 vip/is_vip 时仍算会员并给兜底标签。"""
        try:
            vt = int(self._cookies.get("vip_type") or 0)
        except (TypeError, ValueError):
            vt = 0
        vip = bool(vt) or bool(self._cookies.get("vip") or self._cookies.get("is_vip"))
        label = {1: "豪华绿钻", 2: "普通绿钻", 3: "绿钻豪华版"}.get(vt) or (
            "绿钻会员" if vt else ("绿钻VIP" if vip else ""))
        return vip, label

    # ---------------- 歌单 ----------------
    def user_playlists(self, uid):
        a = self._auth()
        if not a:
            raise SourceError("未登录 QQ 音乐", KIND_AUTH)
        comm = self._authed_comm()
        body = {"comm": comm,
                "req_0": {"module": "music.musicasset.PlaylistBaseRead",
                          "method": "GetPlaylistByUin",
                          "param": {"uin": str(a["uin"])}}}
        j = self._post_musicu(body)
        res = j.get("req_0") or {}
        if int(res.get("code") or 0) != 0:
            msg = res.get("message") or res.get("msg") or ("code %s" % res.get("code"))
            if "登录" in str(msg) or str(res.get("code")) in ("80030", "10006"):
                raise SourceError("读取 QQ 歌单失败（登录可能失效，重新扫码试试）：%s" % msg, KIND_AUTH)
            raise SourceError("读取 QQ 歌单失败：%s" % msg, KIND_OTHER)
        out = []
        for x in (res.get("data") or {}).get("v_playlist") or []:
            if not x.get("tid") or not x.get("dirName"):
                continue
            dir_id = int(x.get("dirId") or 0)
            out.append({"id": str(x.get("tid")), "name": x.get("dirName", ""),
                        "count": int(x.get("songNum") or 0),
                        "kind": "fav" if dir_id == 201 else "created",
                        "dir_id": dir_id})
        out.sort(key=lambda p: (0 if p["kind"] == "fav" else 1))
        return out

    def _diss_songs(self, disstid, dirid, song_begin=0, song_num=300):
        comm = self._authed_comm()
        param = {"disstid": int(disstid), "dirid": int(dirid), "tag": True,
                 "song_begin": song_begin, "song_num": song_num,
                 "userinfo": True, "orderlist": True}
        a = self._auth()
        if dirid == 201 and a:
            param["enc_host_uin"] = a.get("encrypt_uin") or a["uin"]
        body = {"comm": comm,
                "req_0": {"module": "music.srfDissInfo.DissInfo",
                          "method": "CgiGetDiss", "param": param}}
        j = self._post_musicu(body)
        res = j.get("req_0") or {}
        if int(res.get("code") or 0) != 0:
            raise SourceError("读取歌单失败：%s" % (res.get("message") or res.get("msg") or res.get("code")),
                              KIND_AUTH if int(res.get("code") or 0) in (10004, 80030) else KIND_OTHER)
        data = res.get("data") or {}
        return data.get("songlist") or [], data

    def playlist_info(self, pid):
        songs, data = self._diss_songs(pid, 0, 0, 300)
        ids = []
        for s in songs:
            mid = s.get("mid") or s.get("songmid")
            if mid:
                ids.append(make_key(PREFIX, mid))
        return {"id": str(pid), "name": data.get("dissname", ""),
                "count": data.get("total_song_num") or len(ids), "ids": ids}

    def playlist_songs(self, pid):
        """歌单内歌曲（面板预览）：CgiGetDiss 的 songlist 自带 name/singer/mid，一次请求就够。"""
        pid = str(pid or "").strip()
        if pid == "fav":
            # 「我喜欢」特殊歌单：disstid=0 + dirid=201（和 fav_ids 同一条路）
            songs, _data = self._diss_songs(0, 201, 0, 300)
        else:
            # 实测「我喜欢」歌单的 tid 直接当 disstid 也能拿到（46 首），不用再查 dirid
            songs, _data = self._diss_songs(pid, 0, 0, 300)
        out = []
        for s in songs or []:
            mid = s.get("mid") or s.get("songmid")
            if not mid:
                continue
            singers = s.get("singer") or []
            artists = " / ".join(
                str(x.get("name") or x.get("title") or "") for x in singers
                if isinstance(x, dict) and (x.get("name") or x.get("title")))
            out.append({"id": make_key(PREFIX, mid),
                        "name": str(s.get("name") or s.get("title") or ""),
                        "artists": artists})
        return out

    def fav_ids(self):
        if not self._auth():
            raise SourceError("未登录 QQ 音乐", KIND_AUTH)
        songs, _ = self._diss_songs(0, 201, 0, 300)
        ids = [make_key(PREFIX, s.get("mid") or s.get("songmid"))
               for s in songs if (s.get("mid") or s.get("songmid"))]
        if not ids:
            raise SourceError("读取「我喜欢」为空", KIND_NOTFOUND)
        return ids

    def daily_ids(self):
        """QQ 音乐没有每日推荐（等价物是「猜你喜欢」需要登录且接口常变）→ 返回 []。"""
        return []

    # ---------------- 歌曲 ----------------
    def _track_info(self, mid):
        j = self._post_musicu({"comm": {"ct": 24, "cv": 0},
                               "req": {"module": "music.pf_song_detail_svr",
                                       "method": "get_song_detail_yqq",
                                       "param": {"song_mid": mid}}})
        req = j.get("req") or {}
        ti = (req.get("data") or {}).get("track_info") or {}
        if not ti:
            raise SourceError("QQ 歌曲不存在或已下架", KIND_NOTFOUND)
        return ti

    @staticmethod
    def _meta_from_track(ti):
        singers = ti.get("singer") or []
        album = ti.get("album") or {}
        pay = ti.get("pay") or {}
        return {"id": make_key(PREFIX, ti.get("mid") or ""),
                "name": ti.get("name") or "?",
                "artists": " / ".join(s.get("name", "") for s in singers if s.get("name")),
                "duration": int(ti.get("interval") or 0),
                "album": album.get("name", ""),
                "pic": "",
                "fee": pay.get("pay_play"),
                # 2026-12-24 VIP 细分：QQ 的 pay 对象字段（仅内部用，下划线前缀不写进标签）
                #   pay_play=1 需要付费/会员才能播；pay_track_price=1 单曲付费（数字专辑类）；
                #   pay_download=1 付费下载。pay_track_price 优先按「数字专辑/单曲购买」提示。
                "_pay_play": pay.get("pay_play") or 0,
                "_pay_track_price": pay.get("pay_track_price") or 0,
                "_pay_download": pay.get("pay_download") or 0}

    def song_meta(self, sid):
        mid = strip_prefix(sid, PREFIX)
        if mid in self._meta_cache:
            return dict(self._meta_cache[mid])
        ti = self._track_info(mid)
        m = self._meta_from_track(ti)
        m["_media_mid"] = (ti.get("file") or {}).get("media_mid") or mid
        self._meta_cache[mid] = m
        return dict(m)

    def prefetch_metas(self, ids, chunk=60):
        # QQ 没有批量详情接口（CgiGetDiss 一次能拿 300 首，但只对歌单内歌曲）
        return 0

    def _vkey(self, mid, prefixes):
        filenames = ["%s%s%s.%s" % (p, mid, mid, ext) for p, ext in prefixes]
        body = {"comm": {"cv": 4747474, "ct": 24, "format": "json",
                         "inCharset": "utf-8", "outCharset": "utf-8", "notice": 0,
                         "platform": "yqq.json", "needNewCode": 1, "uin": 0},
                "req_1": {"module": "music.vkey.GetVkey", "method": "UrlGetVkey",
                          "param": {"guid": str(random.randint(10 ** 9, 10 ** 10 - 1)),
                                    "songmid": [mid], "songtype": [0], "uin": "0",
                                    "loginflag": 1, "platform": "20",
                                    "filename": filenames}}}
        j = self._post_musicu(body)
        infos = ((j.get("req_1") or {}).get("data") or {}).get("midurlinfo") or []
        by_name = {x.get("filename"): x for x in infos if isinstance(x, dict)}
        for p, ext in prefixes:
            fn = "%s%s%s.%s" % (p, mid, mid, ext)
            info = by_name.get(fn) or {}
            purl = info.get("purl") or ""
            if purl:
                return purl, ext, p
        return "", "", ""

    def song_url(self, sid, quality=None, play_trial=False):
        mid = strip_prefix(sid, PREFIX)
        meta = self.song_meta(mid)
        media_mid = meta.get("_media_mid") or mid
        q = str(quality or self.default_quality)
        chain = PREFIX_CHAIN.get(q, PREFIX_CHAIN["exhigh"])
        purl, ext, pre = self._vkey(media_mid, chain)
        if not purl and media_mid != mid:
            purl, ext, pre = self._vkey(mid, chain)
        if not purl:
            # 取不到流：细分权益（2026-12-24，回应「有会员还导不进」）——
            #   单曲付费（pay_track_price=1）= 数字专辑类，任何绿钻都不含，需单独购买；
            #   pay_play=1 = 绿钻会员歌：登录了会员还取不到就说「当前档位不含（版权方限制）」；
            #   其余按无版权。
            vip, label = self._vip_info()
            who = ("（当前账号：%s）" % label) if label else "（当前账号未检测到绿钻会员）"
            if int(meta.get("_pay_track_price") or 0) == 1:
                raise SourceError("QQ 音乐：单曲付费 / 数字专辑歌曲，任何绿钻会员都不含，需单独购买 %s" % who,
                                  KIND_VIP, detail_kind="digital_album")
            if int(meta.get("_pay_play") or 0) == 1:
                if vip:
                    # 已确认是会员但仍取不到流：属于版权/权益限制或接口波动，不是「只有试听片段」
                    raise SourceError("QQ 音乐：当前 %s 取不到这首歌（版权方限制或权益未覆盖）"
                                      % (label or "绿钻VIP"), KIND_VIP, detail_kind="vip")
                raise SourceError("QQ 音乐：需要绿钻会员（此歌不开会员取不到） %s" % who, KIND_VIP)
            raise SourceError("无版权 / 不可播放（QQ 音乐）", KIND_NOCOPYRIGHT)
        m = {k: v for k, v in meta.items() if not k.startswith("_")}
        m["ext"] = ext
        m["br"] = {"flac": 900000, "ogg": 192000, "m4a": 128000, "mp3": 128000}.get(ext, 128000)
        return m, STREAM_BASE + purl

    def download_headers(self):
        return {"Referer": "https://y.qq.com/", "User-Agent": UA}

    def lyric(self, sid):
        mid = strip_prefix(sid, PREFIX)
        try:
            r = self.http.get("https://c.y.qq.com/lyric/fcgi-bin/fcg_query_lyric_new.fcg",
                              params={"songmid": mid, "format": "json", "nobase64": "1",
                                      "g_tk": "5381", "loginUin": "0", "hostUin": "0",
                                      "inCharset": "utf8", "outCharset": "utf-8",
                                      "notice": "0", "platform": "yqq.json",
                                      "needNewCode": "0"},
                              headers={"Referer": "https://y.qq.com/"}, timeout=12)
            j = r.json()
            return j.get("lyric") or "" if j.get("retcode") == 0 else ""
        except Exception:
            return ""

    def search(self, keyword, page=1, limit=10):
        try:
            r = self.http.get("https://c.y.qq.com/soso/fcgi-bin/client_search_cp",
                              params={"w": keyword, "format": "json", "p": page,
                                      "n": min(limit, 60), "t": 0, "cr": 1},
                              headers={"Referer": "https://y.qq.com/"}, timeout=12)
            j = r.json()
            out = []
            for s in ((j.get("data") or {}).get("song") or {}).get("list") or []:
                out.append({"id": make_key(PREFIX, s.get("songmid")),
                            "name": s.get("songname", ""),
                            "artists": " / ".join(x.get("name", "") for x in (s.get("singer") or [])),
                            "duration": int(s.get("interval") or 0),
                            "album": s.get("albumname", "")})
            return out
        except Exception:
            return []

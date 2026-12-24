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
import uuid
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
# 2026-12-24 取流修正（上游 playbackFiles 实测）：
#   完整未加密文件只用 C400(m4a) / M500(128k mp3) / M800(320k mp3) / F000(flac)，
#   不碰 F0M0/O4M0 等加密容器，也不把 AI00 臻品母带放首位；exhigh 对应「极高 320k」→ 先试 M800。
#   文件名必须是两段：prefix + songmid + media_mid + ext（只写一段 CDN 会 403）。
PREFIX_CHAIN = {
    "lossless": [("F000", "flac"), ("M800", "mp3"), ("M500", "mp3"), ("C400", "m4a")],
    "exhigh": [("M800", "mp3"), ("M500", "mp3"), ("C400", "m4a")],
    "higher": [("M500", "mp3"), ("C400", "m4a"), ("M800", "mp3")],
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


def _parse_qq_vip_map(im, curtime):
    """把 SRFVipQuery_V2 的 infoMap[uin] 解析成 (vip, label)。

    实测字段（2026-12-24 豪华绿钻账号）：
      iVipFlag=1 绿钻有效；iSuperVip=1 为豪华绿钻（超级会员）；
      sOverDateTime / superEndTime 是 'YYYY-MM-DD HH:MM:SS' 到期时间，curtime 是服务端当前秒时间戳。
    """
    im = im if isinstance(im, dict) else {}

    def _i(v):
        try:
            return int(v or 0)
        except (TypeError, ValueError):
            return 0

    now_s = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(int(curtime or time.time())))

    def _active(end_val):
        s = str(end_val or "").strip()
        return (not s) or (s > now_s)

    end = im.get("sOverDateTime") or im.get("sOverDate")
    vip = bool(_i(im.get("iVipFlag"))) and _active(end)
    svip = bool(_i(im.get("iSuperVip"))) and _active(im.get("superEndTime") or end)
    label = "豪华绿钻" if (vip and svip) else ("绿钻会员" if vip else "")
    return vip, label


def _purl_valid(purl, prefix, ext):
    """校验返回的 purl 文件名是否真是我们要的未加密完整音频（防假链接 / 加密文件）。"""
    name = str(purl or "").split("?", 1)[0]
    if not name or "/" in name:
        name = name.rsplit("/", 1)[-1]
    want_ext = "." + str(ext or "").lower().lstrip(".")
    if not name.lower().endswith(want_ext):
        return False
    return name.startswith(prefix)


def _stream_url_from_sip(purl, sips):
    """按上游返回的 sip 拼完整播放 URL，强制 https；sip 缺省用兼容域名兜底。"""
    sips = [str(s) for s in (sips or []) if s]
    base = next((s for s in sips if not s.startswith("http://ws")), None) or (
        sips[0] if sips else "https://sjy6.stream.qqmusic.qq.com/")
    base = base.replace("http://", "https://", 1)
    if not base.endswith("/"):
        base += "/"
    return base + str(purl or "").lstrip("/")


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
        self._qr_dev = None          # QQ 音乐 App 扫码本次的安卓设备身份（取码与换票必须同一台）
        self._acc_cache = None       # (timestamp, account_dict) fetch_account 短期缓存
        self._vip_cache = None       # (vip_bool, label) 本会话内已查询到的会员结果
        self._vkey_diag = {}         # 最近一次取流的上游返回码摘要（用于区分无权限/版权/网络）
        self._sync_cookie()

    # ---------------- cookie / 登录态 ----------------
    def _sync_cookie(self):
        # HTTP 请求头只允许 latin-1：中文昵称等仅作本地缓存持久化在 .cookie 字符串里，
        # 绝不能直接塞进 HTTP Cookie 头（否则后续所有请求 UnicodeEncodeError）。
        # 也不把本地缓存标记字段发给 QQ 服务器。
        parts = []
        for k, v in sorted(self._cookies.items()):
            s = str(v or "").strip()
            if not s or k in ("qq_nickname", "vip_label_cache"):
                continue
            if all(32 <= ord(ch) < 127 for ch in k) and all(32 <= ord(ch) < 127 for ch in s):
                parts.append("%s=%s" % (k, s))
        ck = "; ".join(parts)
        if ck:
            self.http.headers["Cookie"] = ck
        else:
            self.http.headers.pop("Cookie", None)

    def set_cookie(self, cookie):
        self._cookies = _cookie_dict(cookie)
        self._acc_cache = None
        self._vip_cache = None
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
            lt = a.get("loginType") or "2"
            comm.update({"uin": a["uin"], "uid": a["uin"], "qq": a["uin"], "loginUin": a["uin"],
                         "authst": a["musickey"], "tmeLoginType": int(lt) if str(lt).isdigit() else lt})
        return comm

    # ---------------- 安卓凭据请求（真实登录会话下的取流 / 会员查询共用） ----------------
    def _login_type_num(self):
        a = self._auth() or {}
        try:
            return int(a.get("loginType") or 2)
        except (TypeError, ValueError):
            return 2

    def _cred_dict(self):
        a = self._auth() or {}
        mid = a.get("uin") or self._cookies.get("str_musicid") or ""
        return {"musicid": mid, "str_musicid": str(self._cookies.get("str_musicid") or mid),
                "musickey": a.get("musickey") or "", "loginType": self._login_type_num()}

    def _device_from_cookies(self):
        """从持久化 cookie 还原同一台安卓设备（多线程 worker 实例共享同一设备身份）。"""
        from .. import qq_mqtt as QM
        c = self._cookies
        saved = {
            "open_udid": c.get("open_udid") or "",
            "android_id": c.get("d_aid") or "",
            "qimei": c.get("qimei") or "",
            "qimei36": c.get("qimei36") or "",
            "session_uid": c.get("s_uid") or "",
            "session_sid": c.get("s_sid") or "",
            "os_release": c.get("d_osver") or "10",
        }
        dev = QM.AndroidDevice(**saved)
        # 把设备标识写回 _cookies（.cookie 字符串随之带上，子线程 worker 实例可一致还原）
        self._cookies.update({
            "open_udid": dev.open_udid, "d_aid": dev.android_id,
            "qimei": dev.qimei, "qimei36": dev.qimei36,
            "s_uid": dev.session_uid, "s_sid": dev.session_sid, "d_osver": dev.os_release,
        })
        return dev

    def _call_android(self, module, method, param, timeout=15):
        from ..qq_mqtt import QqMqttError
        cred = self._cred_dict()
        dev = self._device_from_cookies()
        try:
            gc, uc, d, sub = dev.post_musicu(module, method, param, cred=cred, timeout=timeout)
        except QqMqttError as e:
            raise SourceError(str(e), KIND_NETWORK)
        return gc, uc, d, sub

    def _call_web_musicu(self, body, timeout=15):
        """官方网页播放器身份的 musicu 调用（备援取流用：凭证走 Cookie，comm 不带 authst）。"""
        from ..qq_mqtt import credential_cookie_header
        a = self._auth()
        if not a:
            raise SourceError("未登录 QQ 音乐", KIND_AUTH)
        mid = str(self._cookies.get("str_musicid") or a["uin"])
        key = a.get("musickey") or ""
        gtk = qq_gtk(key)
        comm = {"ct": 24, "cv": 4747474, "platform": "yqq.json", "format": "json",
                "inCharset": "utf-8", "outCharset": "utf-8", "notice": 0, "needNewCode": 1,
                "uin": mid, "g_tk": gtk, "g_tk_new_20200303": gtk}
        b = dict(body)
        b["comm"] = comm
        try:
            r = self.http.post("https://u.y.qq.com/cgi-bin/musicu.fcg",
                               data=json.dumps(b, ensure_ascii=False).encode("utf-8"),
                               headers={"Content-Type": "application/json;charset=UTF-8",
                                        "Cookie": credential_cookie_header(self._cred_dict())},
                               timeout=timeout)
            j = r.json()
        except Exception as e:
            raise SourceError("QQ 音乐网页取流请求失败：%s" % human_err(e), KIND_NETWORK)
        return j

    def _apply_credential_cookies(self, data, login_type, device=None):
        """把 Login/QQLogin 返回的凭据完整映射为可持久化、可续期的会话 cookie。"""
        data = data or {}
        key = str(data.get("musickey") or data.get("music_key") or data.get("qqmusic_key") or "").strip()
        if not key:
            raise SourceError("QQ 音乐登录返回缺少 musickey", KIND_AUTH)
        smid = str(data.get("str_musicid") or "").strip()
        rid = str(data.get("musicid") or data.get("uin") or "").strip()
        mid = (smid if smid and smid != "0" else "") or (rid if rid and rid != "0" else "") or str(self._cookies.get("musicid") or "")
        lt = int(data.get("loginType") or login_type or 2)
        c = {
            "uin": mid, "musicid": mid, "str_musicid": str(smid or mid),
            "musickey": key, "qqmusic_key": key, "qm_keyst": key,
            "tmeLoginType": str(lt),
        }
        # 续期与私有歌单必需字段（上游 login.py / authenticatedReads.ts 字段名）
        for src_k, dst_k in (("openid", "openid"), ("refresh_token", "refresh_token"),
                             ("encrypt_refresh_token", "refresh_token"),
                             ("access_token", "access_token"), ("unionid", "unionid"),
                             ("refresh_key", "refresh_key"), ("encryptUin", "encrypt_uin"),
                             ("encrypt_uin", "encrypt_uin")):
            v = data.get(src_k)
            if v and (dst_k not in c):
                c[dst_k] = str(v)
            elif v:
                c[dst_k] = str(v)
        # 微信账号（loginType=1）补充网页端字段
        if lt == 1:
            c["login_type"] = "2"
            c["wxuin"] = mid
        else:
            c["login_type"] = "1"
        # 保留登录过程收集到的其他有用 cookie（如 p_skey / ptcz），但剔除旧会话残留的冲突键
        merged = dict(self._cookies)
        for k in ("uin", "p_uin", "qqmusic_uin", "musicid", "str_musicid", "musickey", "qqmusic_key",
                  "qm_keyst", "tmeLoginType", "vip_type", "is_vip", "vip_label_cache"):
            merged.pop(k, None)
        merged.update(c)
        self._cookies = merged
        self._acc_cache = None
        self._vip_cache = None
        if device is not None:
            self._qr_dev = device
            self._device_from_cookies_write(device)
        self._sync_cookie()

    def _device_from_cookies_write(self, dev):
        self._cookies.update({
            "open_udid": dev.open_udid, "d_aid": dev.android_id,
            "qimei": dev.qimei, "qimei36": dev.qimei36,
            "s_uid": dev.session_uid, "s_sid": dev.session_sid, "d_osver": dev.os_release,
        })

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
            self._qr_dev = q.get("device")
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
        """MQTT cookies 事件 → Login 换正式 musickey → GetLoginUserInfo 真验证 → 写登录态。

        2026-12-24 根因修复：以前用浏览器 UA + 网页 comm 调 Login 换票，上游因缺真 QIMEI 和
        安卓会话直接回 code=1000；失败后代码「静默退回」把一次性 MQTT token 当正式 musickey
        存下来并报「登录成功」——后续所有请求实际都是匿名游客（VIP 显示无会员、会员曲 104003）。
        现在：
          1. 取码与换票共用同一台安卓 device（含真 QIMEI 和 GetSession uid/sid）+ 安卓 UA；
          2. 换票失败时的兜底 token 必须先通过 GetLoginUserInfo 验证才接受，否则报错，绝不假登录；
          3. 最终统一由 fetch_account 再校验一次，通过才返回 success。
        """
        from ..qq_mqtt import QqMqttError, bootstrap_android_device
        cookies_obj = payload.get("cookies") if isinstance(payload, dict) else {}
        cookies_obj = cookies_obj if isinstance(cookies_obj, dict) else {}

        def _val(x):
            v = x.get("value") if isinstance(x, dict) else x
            return "" if v is None else str(v)

        musicid = _val(cookies_obj.get("qqmusic_uin")).strip()
        mqtt_token = _val(cookies_obj.get("qqmusic_key")).strip()
        lt_mqtt = _val(cookies_obj.get("tmeLoginType")).strip()
        if not musicid or not mqtt_token or not qid:
            raise SourceError("扫码成功但没拿到 QQ 音乐凭证", KIND_AUTH)

        dev = self._qr_dev or bootstrap_android_device()
        # 上游口径：QQ音乐 App 通道 loginType 非微信（MQTT 回调 1）时先按 6 换票，正式类型以回包为准
        lt_acct = 1 if lt_mqtt == "1" else 6
        mid_param = int(musicid) if (musicid.isdigit() and len(musicid) <= 19) else musicid

        cred = None
        ex_uc = -1
        try:
            gc, uc, d, sub = dev.post_musicu(
                "music.login.LoginServer", "Login",
                {"musicid": mid_param, "qrCodeID": qid, "token": mqtt_token},
                overrides={"tmeLoginType": 6})
            ex_uc = uc
            if gc == 0 and uc == 0 and d.get("musickey"):
                cred = dict(d)
                cred.setdefault("loginType", int(d.get("loginType") or lt_acct))
        except QqMqttError:
            pass

        if cred is None:
            # 兜底：MQTT token 本身有时就是 musickey —— 必须过 GetLoginUserInfo 才算数
            direct = {"musicid": musicid, "str_musicid": musicid,
                      "musickey": mqtt_token, "loginType": lt_acct}
            try:
                gc2, uc2, _d2, _s2 = dev.post_musicu(
                    "music.UserInfo.userInfoServer", "GetLoginUserInfo", {}, cred=direct)
                if gc2 == 0 and uc2 == 0:
                    cred = direct
            except QqMqttError:
                pass

        if cred is None:
            raise SourceError("QQ 音乐登录换票未通过（接口码 %s），请重新扫码（建议用 QQ音乐 App 扫码）"
                              % ex_uc, KIND_AUTH)

        lt_final = int(cred.get("loginType") or lt_acct)
        self._apply_credential_cookies(cred, lt_final, device=dev)
        acc = self.fetch_account()
        if not acc:
            raise SourceError("QQ 音乐登录态校验未通过，请重新扫码", KIND_AUTH)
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
        body = {"comm": {"g_tk": qq_gtk(gtk_src), "platform": "yqq.json", "ct": 24,
                         "cv": 4747474, "format": "json", "tmeLoginType": 2},
                "req_0": {"module": "QQConnectLogin.LoginServer", "method": "QQLogin",
                          "param": {"code": code}}}
        r2 = s.post("https://u.y.qq.com/cgi-bin/musicu.fcg",
                    data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                    headers={"Referer": "https://y.qq.com/portal/wx_redirect.html?login_type=1&surl=https://y.qq.com/",
                             "Origin": "https://y.qq.com",
                             "Content-Type": "application/json;charset=UTF-8",
                             "Cookie": _cookie_str(cookies)}, timeout=15)
        for c in r2.cookies:
            cookies[c.name] = c.value
        try:
            j = r2.json()
        except Exception:
            raise SourceError("QQ 登录接口返回了看不懂的内容，请稍后重试", KIND_NETWORK)
        req_j = j.get("req_0") or j.get("req") or {}
        if j.get("code") not in (0, None) or req_j.get("code") not in (0, None):
            msg = (req_j.get("message") or req_j.get("msg")
                   or j.get("message") or "code=%s" % j.get("code"))
            raise SourceError("QQ 登录失败：%s" % msg, KIND_AUTH)
        data = req_j.get("data") or {}
        if not data.get("musickey"):
            raise SourceError("QQ 登录换票未返回 musickey，请重新扫码", KIND_AUTH)
        self._cookies = dict(cookies)
        self._apply_credential_cookies(data, int(data.get("loginType") or 2),
                                       device=self._device_from_cookies())
        # 保留 OAuth 原始 cookie 里的 p_skey 等供 g_tk / 兼容接口使用（已在 merged 里）
        return self._cookies

    def _call_web_user_rpc(self, module, method, param):
        """以官方网页 comm 身份调用用户/会员 RPC（给网页 QQLogin 凭据或非 QIMEI 会话兜底）。"""
        a = self._auth()
        if not a:
            raise SourceError("未登录 QQ 音乐", KIND_AUTH)
        mid = str(self._cookies.get("str_musicid") or a["uin"])
        gtk = qq_gtk(a.get("musickey") or "")
        body = {"comm": {"ct": 24, "cv": 4747474, "platform": "yqq.json", "format": "json",
                         "inCharset": "utf-8", "outCharset": "utf-8", "notice": 0, "needNewCode": 1,
                         "uin": mid, "g_tk": gtk, "g_tk_new_20200303": gtk,
                         "qq": mid, "authst": a.get("musickey") or "",
                         "tmeLoginType": self._login_type_num()},
                "req_0": {"module": module, "method": method, "param": param}}
        j = self._post_musicu(body)
        sub = j.get("req_0") or {}
        try:
            uc = int(sub.get("code"))
        except (TypeError, ValueError):
            uc = -1
        return (uc, sub.get("data") if isinstance(sub.get("data"), dict) else {})

    def _probe_login_user(self):
        """用服务端 GetLoginUserInfo 验证会话真伪并读昵称。

        返回 (status, data)：'ok' 有效 / 'auth' 上游明确报凭据失效（1000/104400/104401）/
        'net' 网络或临时错误（不把一次网络抖动当成登出）。安卓/网页两种身份各试一次。
        """
        codes = []
        net_err = 0
        try:
            gc, uc, d, _sub = self._call_android(
                "music.UserInfo.userInfoServer", "GetLoginUserInfo", {})
            codes.append(uc)
            if gc == 0 and uc == 0:
                return "ok", d
        except SourceError:
            net_err += 1
        try:
            uc2, d2 = self._call_web_user_rpc("music.UserInfo.userInfoServer", "GetLoginUserInfo", {})
            codes.append(uc2)
            if uc2 == 0:
                return "ok", d2
        except SourceError:
            net_err += 1
        if any(c in (1000, 104400, 104401) for c in codes):
            return "auth", {}
        return "net", {}

    def _query_vip(self):
        """查绿钻会员状态与档位（SRFVipQuery_V2）；网络或接口异常返回 None（不覆盖已知缓存）。"""
        a = self._auth() or {}
        uid = str(self._cookies.get("str_musicid") or a.get("uin") or "")
        if not uid:
            return None
        data = None
        try:
            gc, uc, d, _sub = self._call_android(
                "userInfo.VipQueryServer", "SRFVipQuery_V2", {"uin_list": [uid]})
            if gc == 0 and uc == 0 and (d.get("infoMap") or {}):
                data = d
        except SourceError:
            pass
        if data is None:
            try:
                uc2, d2 = self._call_web_user_rpc(
                    "userInfo.VipQueryServer", "SRFVipQuery_V2", {"uin_list": [uid]})
                if uc2 == 0 and (d2.get("infoMap") or {}):
                    data = d2
            except SourceError:
                pass
        if data is None:
            return None
        try:
            cur = int(data.get("curtime") or time.time())
        except (TypeError, ValueError):
            cur = int(time.time())
        im = (data.get("infoMap") or {}).get(uid)
        if not isinstance(im, dict) or not im:
            return None
        return _parse_qq_vip_map(im, cur)

    def _refresh_credential(self):
        """musickey 过期时用 refresh_key 静默续期（上游 login.py refreshLogin 参数契约）。"""
        c = self._cookies
        if not (c.get("refresh_key") or c.get("refresh_token")):
            return False
        a = self._auth()
        if not a:
            return False
        param = {
            "openid": str(c.get("openid") or ""),
            "refresh_token": str(c.get("refresh_token") or ""),
            "str_musicid": str(c.get("str_musicid") or a["uin"]),
            "musickey": a.get("musickey") or "",
            "unionid": str(c.get("unionid") or ""),
            "refresh_key": str(c.get("refresh_key") or ""),
            "loginMode": 2,
        }
        from ..qq_mqtt import QqMqttError
        try:
            gc, uc, d, _sub = self._device_from_cookies().post_musicu(
                "music.login.LoginServer", "Login", param, cred=self._cred_dict(),
                overrides={"tmeLoginType": self._login_type_num()})
        except QqMqttError:
            return False
        key = d.get("musickey") if (gc == 0 and uc == 0) else None
        if not key:
            return False
        for src_k in ("musickey", "refresh_key", "refresh_token", "access_token", "openid", "unionid"):
            if d.get(src_k):
                c[src_k] = str(d[src_k])
        c["qqmusic_key"] = c["musickey"]
        c["qm_keyst"] = c["musickey"]
        if d.get("loginType"):
            c["tmeLoginType"] = str(d.get("loginType"))
        self._acc_cache = None
        self._vip_cache = None
        self._sync_cookie()
        return True

    def fetch_account(self):
        """校验 QQ 音乐登录态（GetLoginUserInfo）并查询会员档位（SRFVipQuery_V2）。

        2026-12-24 修复「开了豪华绿钻却提示无会员 / 失效会话假登录」：
          · 不再只看本地 cookie 有 musickey 就当登录成功——服务端明确拒绝（1000/104400/104401）
            且续期失败后返回 None（未登录）；
          · 昵称取 info.nick（上游实测返回在 info 下）；
          · 会员按 iVipFlag + sOverDateTime 判有效，iSuperVip 判豪华绿钻；
          · 网络异常时不误登出，回退本地缓存。
        """
        a = self._auth()
        if not a:
            return None
        if self._acc_cache and time.time() - self._acc_cache[0] < 30:
            return dict(self._acc_cache[1])
        st, d = self._probe_login_user()
        if st == "auth":
            if self._refresh_credential():
                st, d = self._probe_login_user()
            if st == "auth":
                self._vip_cache = (False, "")
                return None
        nick = (self._cookies.get("qq_nickname") or self._cookies.get("nick")
                or self._cookies.get("nickname") or "")
        vip, label = self._vip_info()
        if st == "ok":
            info = d.get("info") or d.get("Info") or {}
            if isinstance(info, dict):
                nick = (info.get("nick") or info.get("Nick") or info.get("nickname")
                        or info.get("NickName") or nick)
            vq = self._query_vip()
            if vq is not None:
                vip, label = vq
                self._vip_cache = (vip, label)
                # 同步进 cookie 字符串，让 sync 工作线程新建的 QQSource(cookie) 也继承会员结果
                self._cookies["is_vip"] = "1" if vip else ""
                self._cookies["vip_label_cache"] = label
            if nick:
                self._cookies["qq_nickname"] = str(nick)
            self._sync_cookie()
        acc = {"uid": a["uin"], "nickname": nick or ("QQ " + str(a["uin"]) if a["uin"] else "QQ 用户"),
               "vip": bool(vip), "vip_label": label}
        if st == "ok":
            self._acc_cache = (time.time(), acc)
        else:
            self._acc_cache = None   # 网络兜底的本地结果不缓存，下次继续尝试真实校验
        return dict(acc)

    def _vip_info(self):
        """返回 (是否会员, 档位文案)：优先用已查到的会员结果；离线回退缓存 cookie。"""
        if self._vip_cache is not None:
            return self._vip_cache
        cached_label = self._cookies.get("vip_label_cache") or ""
        if self._cookies.get("is_vip") and cached_label:
            return True, cached_label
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
                # 2026-12-24 实机字段核对（track_info.pay）：
                #   pay_play=1 绿钻会员可播（note: 会员曲也常标 price_track=200 单曲售价，但会员可直接听！）；
                #   price_track / price_album 是标价（分），pay_status=1 表示已购买。
                # 保留 _pay_track_price 兼容旧测试/调用；真正判定「单独购买专辑」由 song_url 结合
                # _pay_play / _price_track / _pay_status 和实际上游 result 码判断，不凭标价一刀切。
                "_pay_play": pay.get("pay_play") or 0,
                "_pay_track_price": pay.get("pay_track_price") or 0,
                "_price_track": pay.get("price_track") or 0,
                "_price_album": pay.get("price_album") or 0,
                "_pay_status": pay.get("pay_status") or 0,
                "_pay_month": pay.get("pay_month") or 0,
                "_pay_download": pay.get("pay_download") or pay.get("pay_down") or 0}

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

    def _vkey(self, mid, media_mid, prefixes):
        """取 QQ 完整音频 URL：安卓身份 UrlGetVkey 主路径 + 官方网页播放器身份备援。

        返回 (完整URL, ext, 前缀)；拿不到返回 ("", "", "")。
        文件名严格用两段 `prefix + songmid + media_mid + ext`（上游 playbackFiles.ts：
        只送一段虽然可能返回 purl，但 CDN 下载会 403）。
        """
        mmedia = str(media_mid or mid)
        uin_str = str((self._auth() or {}).get("uin") or "0")
        guid = uuid.uuid4().hex
        diag = {"had_net_err": False, "got_api": False, "results": []}
        self._vkey_diag = diag

        # 去重保序，最多 4 个候选前缀（正常第 1 个就命中）
        chain = []
        for p, e in prefixes:
            if (p, e) not in chain:
                chain.append((p, e))
        chain = chain[:4]

        # 1) 安卓身份（带 QIMEI / qq / authst / tmeLoginType + Cookie）
        for pre, ext in chain:
            fn = "%s%s%s.%s" % (pre, mid, mmedia, ext)
            param = {"filename": [fn], "guid": guid, "songmid": [mid], "songtype": [0],
                     "uin": uin_str, "ctx": 0}
            try:
                gc, uc, d, _sub = self._call_android("music.vkey.GetVkey", "UrlGetVkey", param)
            except SourceError:
                diag["had_net_err"] = True
                continue
            if uc in (1000, 104400, 104401):
                raise SourceError("QQ 音乐登录已失效，请重新扫码登录", KIND_AUTH)
            diag["got_api"] = True
            infos = d.get("midurlinfo") or []
            for x in infos:
                if not isinstance(x, dict):
                    continue
                diag["results"].append((x.get("result"), x.get("pneedbuy") or 0, x.get("isbuy") or 0))
            for x in infos:
                if not isinstance(x, dict):
                    continue
                if x.get("songmid") and str(x.get("songmid")) != mid:
                    continue
                purl = x.get("purl") or ""
                if purl and _purl_valid(purl, pre, ext):
                    return _stream_url_from_sip(purl, d.get("sip")), ext, pre

        # 2) 备援：官方网页播放器身份（上游实测同一会员账号 App 身份被挡的歌网页播放器能放全曲）
        if self._auth():
            for pre, ext in chain:
                fn = "%s%s%s.%s" % (pre, mid, mmedia, ext)
                body = {"req_0": {"module": "music.vkey.GetVkey", "method": "UrlGetVkey",
                                  "param": {"filename": [fn], "guid": guid, "songmid": [mid],
                                            "songtype": [0], "uin": uin_str, "loginflag": 1,
                                            "platform": "20"}}}
                try:
                    j = self._call_web_musicu(body)
                except SourceError:
                    diag["had_net_err"] = True
                    continue
                req0 = j.get("req_0") or {}
                uc = req0.get("code")
                if uc in (1000, 104400, 104401):
                    raise SourceError("QQ 音乐登录已失效，请重新扫码登录", KIND_AUTH)
                d = req0.get("data") or {}
                diag["got_api"] = True
                infos = d.get("midurlinfo") or []
                for x in infos:
                    if not isinstance(x, dict):
                        continue
                    diag["results"].append((x.get("result"), x.get("pneedbuy") or 0, x.get("isbuy") or 0))
                for x in infos:
                    if not isinstance(x, dict):
                        continue
                    if x.get("songmid") and str(x.get("songmid")) != mid:
                        continue
                    purl = x.get("purl") or ""
                    if purl and _purl_valid(purl, pre, ext):
                        return _stream_url_from_sip(purl, d.get("sip")), ext, pre

        return "", "", ""

    def song_url(self, sid, quality=None, play_trial=False):
        mid = strip_prefix(sid, PREFIX)
        meta = self.song_meta(mid)
        media_mid = meta.get("_media_mid") or mid
        q = str(quality or self.default_quality)
        chain = PREFIX_CHAIN.get(q, PREFIX_CHAIN["exhigh"])
        url, ext, pre = self._vkey(mid, media_mid, chain)
        if not url and media_mid != mid:
            url, ext, pre = self._vkey(mid, mid, chain)
        if not url:
            diag = self._vkey_diag or {}
            # 纯网络故障不能误报成「无版权 / VIP 永久跳过」触发跨源换源和 seen 拉黑
            if diag and diag.get("had_net_err") and not diag.get("got_api"):
                raise SourceError("QQ 音乐取流网络失败，请稍后重试", KIND_NETWORK)
            vip, label = self._vip_info()
            who = ("（当前账号：%s）" % label) if label else "（当前账号未检测到绿钻会员）"
            pt_price = int(meta.get("_pay_track_price") or 0)
            real_price = int(meta.get("_price_track") or 0)
            bought = int(meta.get("_pay_status") or 0) == 1
            pay_play = int(meta.get("_pay_play") or 0)
            # 真「任何会员都不含」只在未单独购买且明确不是会员畅听曲时认定；会员曲标价 200 分不代表要买
            if (pt_price == 1 or (real_price > 0 and not pay_play)) and not bought:
                raise SourceError("QQ 音乐：单曲付费 / 数字专辑歌曲，任何绿钻会员都不含，需单独购买 %s" % who,
                                  KIND_VIP, detail_kind="digital_album")
            if pay_play == 1 or pt_price == 1:
                if vip:
                    raise SourceError("QQ 音乐：当前 %s 仍未返回完整流（版权方/地区或客户端权益限制）"
                                      % (label or "绿钻VIP"), KIND_VIP, detail_kind="vip")
                raise SourceError("QQ 音乐：需要绿钻会员（此歌不开会员取不到） %s" % who, KIND_VIP)
            raise SourceError("无版权 / 不可播放（QQ 音乐）", KIND_NOCOPYRIGHT)
        m = {k: v for k, v in meta.items() if not k.startswith("_")}
        m["ext"] = ext
        m["br"] = {"flac": 900000, "ogg": 192000, "m4a": 128000, "mp3": (320000 if pre == "M800" else 128000)}.get(ext, 128000)
        return m, url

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

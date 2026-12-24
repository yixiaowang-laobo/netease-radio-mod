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
import html
import json
import os
import random
import re
import time
import uuid
import zlib
from urllib.parse import unquote

import requests

from ..humanerr import human_err
from .base import (
    KIND_AUTH, KIND_NETWORK, KIND_NOCOPYRIGHT, KIND_NOTFOUND, KIND_OTHER,
    KIND_RATELIMIT, KIND_RISK, KIND_VIP, Source, SourceError, make_key, strip_prefix,
)
from ..song_name import split_song_name, strip_audio_ext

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
SALT_SIGNKEY_V6 = "185672dd44712f60bb1736df5a377e82"
QR_APPID_CREATE = 1001   # 出码用 Android 型 appid（网页型 1014 签发的 token 在网关业务面受限）

# 云歌单协议 RSA 公钥（1024 位，SPKI DER base64）
RSA_PUBLIC_B64 = (
    "MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQDIAG7QOELSYoIJvTFJhMpe1s/gbjDJX51HBNnEl5HX"
    "qTW6lQ7LC8jr9fWZTwusknp+sVGzwd40MwP6U5yDE27M/X1+UR4tvOGOqp94TJtQ1EPnWGWXngpeIW5G"
    "xoQGao1rmYWAu6oi1z9XkChrsUdC6DJE5E221wf/4WLFxwAtRQIDAQAB"
)

# 错误码分类（酷狗 status=0 / error_code 非 0）
_AUTH_CODES = (20006, 20010, 20017, 20018, 20020, 20021)
_RISK_CODES = (20028, 30020)

# 面板 / sync_radio 的音质档位（standard/higher/exhigh/lossless）→ 酷狗 /tracker/v5/url 的 quality 参数。
# 酷狗取值（参考 KuGouMusicApi song_url.js）：128 / 320 / flac / high（高品无损，需会员）/
# super / viper_*。面板「标准 128k」→ 128、「较高 192k」→ 128（酷狗无 192 档，取 128）、
# 「极高 320k」→ 320、「无损 FLAC」→ flac（v5 不认 flac 时 v6 的多档列表里也带 flac）。
# 也接受旧写法 hq / sq / 128 / 320。
KG_QUALITY_MAP = {
    "standard": "128", "higher": "128", "exhigh": "320", "lossless": "flac",
    "hq": "320", "sq": "flac", "128": "128", "320": "320", "flac": "flac",
}


# 酷狗 KRC 逐字歌词（卡拉OK 时间戳）——句子「真正唱完」的时刻从这里来：
#   [行首 ms,行时长 ms]<字 offset ms,字时长 ms,0>字<...>...
#   行首 = LRC 行首时间戳（同一候选 id 的 LRC/KRC 实测 1299/1299 行对得上），
#   末字 offset+dur = 实际唱完（句尾），换气/间奏期间卡拉OK 进度就停在这里。
KRC_KEY = bytes([0x40, 0x47, 0x61, 0x77, 0x5E, 0x32, 0x74, 0x47,
                 0x51, 0x36, 0x31, 0x2D, 0xCE, 0xD2, 0x6E, 0x69])
KRC_LINE_RE = re.compile(r"^\[(\d+),(\d+)\](.*)$")
KRC_WORD_RE = re.compile(r"<(\d+),(\d+),\d+>")


def krc_decrypt(content):
    """酷狗 KRC 内容（base64）→ 明文文本：base64 解 → 去掉前 4 字节 → 逐字节 XOR KRC_KEY → zlib。"""
    try:
        raw = base64.b64decode(content or "")[4:]
        if not raw:
            return ""
        buf = bytearray(len(raw))
        for i, b in enumerate(raw):
            buf[i] = b ^ KRC_KEY[i % 16]
        return zlib.decompress(bytes(buf)).decode("utf-8", "replace")
    except Exception:
        return ""


def parse_krc(text):
    """KRC 文本 → [(行首秒, 句尾秒, 文本)]（已去 HTML 实体；空行 / 无法解析的行跳过）。

    句尾 = 行首 + 本行最后一个字/词段的 offset+dur（实测 花海 27.25→32.96、125.58→129.59）。
    """
    out = []
    for ln in (text or "").splitlines():
        m = KRC_LINE_RE.match(ln.strip())
        if not m:
            continue
        st = int(m.group(1)) / 1000.0
        parts = KRC_WORD_RE.split(m.group(3))
        if len(parts) < 4:
            continue
        words = []
        for k in range(1, len(parts) - 2, 3):
            try:
                words.append((int(parts[k]), int(parts[k + 1]), parts[k + 2]))
            except ValueError:
                continue
        if not words:
            continue
        txt = html.unescape("".join(w[2] for w in words)).replace("\u3000", " ")
        txt = txt.strip()
        if not txt:
            continue
        end = st + max(w[0] + w[1] for w in words) / 1000.0
        out.append((round(st, 2), round(end, 2), txt))
    return out


def map_quality(quality):
    """把统一音质档位映射成酷狗 quality 参数；不认识的一律 128（默认档）。"""
    return KG_QUALITY_MAP.get(str(quality or "").strip().lower(), "128")


# 扩展名判定（2026-12-21）：以前 `extName` 缺失或 url 不含 .mp3 时一律兜底成 "m4a"，
# 酷狗登录态返回 Ogg 流时就落成了「假 .m4a」→ 游戏插件按扩展名选解码器直接 skipped unreadable。
# 现在只认服务端 extName / URL 后缀，认不出就给空串，交给 sync_radio 按文件头嗅探真实格式。
def pick_ext(ext_name="", url=""):
    """从酷狗返回的 extName / URL 路径猜扩展名；认不出返回空串（不再盲猜 m4a）。"""
    e = str(ext_name or "").strip().lower().lstrip(".")
    if e == "mp4":
        e = "m4a"
    if e in ("mp3", "flac", "m4a", "ogg", "wav", "aac", "wma", "opus"):
        return e
    path = str(url or "").split("?", 1)[0].split("#", 1)[0].lower()
    for cand in ("mp3", "flac", "m4a", "ogg", "wav", "aac", "wma", "opus"):
        if path.endswith("." + cand):
            return cand
    return ""


def md5(s):
    if isinstance(s, str):
        s = s.encode("utf-8")
    return hashlib.md5(s).hexdigest()


# 歌手串里的多位歌手分隔符（酷狗 songname 用「、」，singerinfo 拼成「 / 」，还有「,，&」等写法）。
# 2026-12-21 踩坑：公开歌单行 filename 是「歌手A、歌手B - 歌名」，artist 从 singerinfo 拼成
# 「歌手A / 歌手B」——分隔符写法不同，以前 fn.startswith(artist + " - ") 永远不命中，
# 退到 split_song_name(fn)（只认「歌名 - 歌手」方向）→ 把「歌手A、歌手B」当成歌名，
# 27 首双歌手/合唱歌下载时歌名被写成歌手名（state title=歌手串、文件「歌手串 - 歌手串.mp3」），
# 歌词也因此搜不到。方向判断按「成员集合」比，不按分隔符字面。
_ARTIST_SPLIT_RE = re.compile(r"\s*[/、,，&＆]\s*")


def _artist_members(s):
    """歌手串 → 归一化成员集合（去空白、统一小写；「A / B」「A、B」得到同一个集合）。"""
    return {re.sub(r"\s+", "", x).lower() for x in _ARTIST_SPLIT_RE.split(str(s or "")) if x.strip()}


def _row_split_name(fn, artist=""):
    """歌单行的「文件名 / name」+ 已知歌手 → (歌名, 歌手)。

    酷狗行有两种方向：歌手侧（「歌手A、歌手B - 歌名」）和歌名侧（「歌名 - 歌手」）。
      · 已知 artist 时：分隔符左边（去掉分隔符差异后）的成员集合 == artist 成员集合
        （或左边每一项都在 artist 成员里）→ 判为「歌手 - 歌名」，右边就是歌名；
      · 否则照旧走 split_song_name（「歌名 - 歌手」方向），artist 为空时才用它拆出的歌手。
    返回 (name, artist_or_empty)；name 为空串表示 fn 拆不出东西。
    2026-12-23：酷狗云歌单行的 name 自带 .mp3（「陈小春 - 白日梦醒.mp3」「一生的所有.mp3 - 赫铭.mp3」），
    歌名、歌手两侧都去掉尾部音频扩展名（strip_audio_ext）—— 否则歌名成了「白日梦醒.mp3」，
    歌词按「白日梦醒mp3」搜不到（9 首酷狗歌全部获取失败）。
    """
    fn = str(fn or "").strip()
    if not fn:
        return "", ""
    m = re.split(r"\s+[-–—]\s+", fn, maxsplit=1)
    if len(m) == 2 and m[0].strip() and m[1].strip():
        left, right = m[0].strip(), m[1].strip()
        am = _artist_members(artist)
        lm = _artist_members(left)
        if am and lm and (lm == am or lm <= am):
            # 左边整串就是歌手（或歌手的一部分）→ 方向是「歌手 - 歌名」
            return strip_audio_ext(right), strip_audio_ext(artist)
        if not artist:
            t, a = split_song_name(fn)
            return strip_audio_ext(t or fn), strip_audio_ext(a)
        # 左边不像歌手：按「歌名 - 歌手」处理（已知 artist 不被拆出的歌手上限覆盖）
        return strip_audio_ext(left), ""
    if not artist:
        t, a = split_song_name(fn)
        return strip_audio_ext(t or fn), strip_audio_ext(a)
    return strip_audio_ext(fn), ""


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


def _rsa_pkcs1_hex(plain, n=None, e=None, upper=True):
    """RSAES-PKCS1-V1_5 加密 → hex（默认大写；设备注册接口要小写）。"""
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
    h = c.to_bytes(k, "big").hex()
    return h.upper() if upper else h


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


def _kx_aes_seal(obj):
    """设备注册用 AES 密封：随机 6 位短盐，AES-128-CBC(JSON) → base64；密钥派生自 md5(seed)。"""
    alphabet = "abcdefghijklmnopqrstuvwxyz0123456789"
    seed = "".join(random.choice(alphabet) for _ in range(6))
    digest = md5(seed)
    key, iv = digest[:16].encode("utf-8"), digest[16:32].encode("utf-8")
    pt = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return seed, base64.b64encode(_aes_cbc_encrypt(pt, key, iv)).decode("ascii")


def _kx_aes_unseal(raw, seed):
    """解开设备注册接口回传的 AES 密封应答（raw bytes）。"""
    digest = md5(seed)
    key, iv = digest[:16].encode("utf-8"), digest[16:32].encode("utf-8")
    return json.loads(_aes_cbc_decrypt(raw, key, iv).decode("utf-8"))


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
        # 设备身份：GUID → mid（md5 转十进制大数）；dfid 由 /risk/v3/r_register_dev 注册得到。
        # 酷狗把 token 和出码设备绑定，三者要持久化在登录态里（2026-12-20 修复 VIP 取流）。
        self._guid = self._cookies.get("guid") or str(uuid.uuid4())
        mid0 = str(self._cookies.get("mid") or self._cookies.get("KUGOU_API_MID") or "")
        if not mid0.isdigit():
            mid0 = str(int(md5(self._guid), 16))
        self._mid = mid0
        self._dfid = self._cookies.get("dfid") or "-"
        self._meta_cache = {}
        self._list_index = {}
        self._qr_mid = ""
        self._v5_status = None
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
        if self._cookies.get("guid"):
            self._guid = self._cookies["guid"]
        if str(self._cookies.get("mid") or "").isdigit():
            self._mid = str(self._cookies["mid"])
        if self._cookies.get("dfid"):
            self._dfid = self._cookies["dfid"]
        self._sync_cookie()

    def reset_login(self):
        """开始新一轮扫码前清掉上一次的扫码会话（不动 accounts.json 里已保存的登录态），
        并换一套新的设备身份（guid/mid/dfid 在 login_qr 里注册）。"""
        self._cookies = {}
        self._qr_mid = ""
        self._guid = str(uuid.uuid4())
        self._mid = str(int(md5(self._guid), 16))
        self._dfid = "-"
        self._sync_cookie()

    @property
    def cookie(self):
        d = dict(self._cookies)
        d["mid"] = self._mid
        d["guid"] = self._guid
        d["dfid"] = self._dfid
        return _cookie_str(d)

    @property
    def vip_type(self):
        try:
            return int(self._cookies.get("vip_type") or 0)
        except Exception:
            return 0

    def vip_label(self):
        """酷狗会员档位文案（2026-12-24 细分，解决「我有会员为什么取不了」）。

        vip_type 参考值：0=普通账号；1=普通会员；2=豪华VIP；5=音乐包（不同时期接口
        数值有出入，这里只做「豪华档 / 普通档 / 音乐包」三档区分，认不出就按普通会员）。
        """
        vt = self.vip_type
        try:
            svip_lv = int(self._cookies.get("svip_level") or 0)
        except (TypeError, ValueError):
            svip_lv = 0
        # 实机核对（get_my_info）：部分账号豪华会员 vip_type=6，SVIP 等级看 svip_level=1
        if vt == 2 or svip_lv > 0:
            return "豪华VIP"
        if vt == 5:
            return "音乐包"
        if vt or svip_lv:
            return "VIP会员"
        return ""

    @property
    def vip_token(self):
        return self._cookies.get("vip_token") or ""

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
            raise SourceError("酷狗接口请求失败：%s" % human_err(e), KIND_NETWORK)
        return self._parse(r)

    def _parse(self, r):
        ssa = r.headers.get("ssa-code") or r.headers.get("SSA-CODE") or ""
        try:
            j = r.json()
        except Exception:
            raise SourceError("酷狗接口返回了看不懂的内容（HTTP %s），请稍后重试" % r.status_code, KIND_NETWORK)
        st = j.get("status")
        ec = j.get("error_code") or j.get("errcode") or 0
        if st == 1 or (st is None and not ec):
            return j
        if ec in _AUTH_CODES or ssa:
            raise SourceError("酷狗需要登录或登录已失效（error_code=%s），请重新扫码登录" % (ec or ssa), KIND_AUTH)
        if ec in _RISK_CODES or ssa:
            raise SourceError("酷狗要求验证（error_code=%s），稍后再试或重新登录" % ec, KIND_RISK)
        if ec == 200103:
            raise SourceError("这个功能需要先登录酷狗（error_code=%s）" % ec, KIND_AUTH)
        if not ec and st:
            # status 非 0 但没有 error_code：是业务状态而不是接口错误
            # （如 /tracker/v5/url 返回 status=2 = 需要 VIP/付费，没有 url）——
            # 交给上层按 status 判断（参考实现也只在 status===0 或 error_code 非 0 时算失败）
            return j
        msg = j.get("error") or j.get("errmsg") or j.get("msg") or ("error_code=%s" % ec)
        raise SourceError("酷狗接口失败：%s" % msg, KIND_OTHER)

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
            raise SourceError("读取酷狗云歌单失败（加密出错）：%s" % human_err(e), KIND_NETWORK)
        params = {"appid": APPID, "clientver": CLIENTVER, "mid": self._mid,
                  "clienttime": ct, "key": key, "dfid": self._dfid, "p": p}
        try:
            body = _aes_cbc_encrypt(json.dumps(data, ensure_ascii=False,
                                               separators=(",", ":")).encode("utf-8"), k, iv)
        except Exception as e:
            raise SourceError("读取酷狗云歌单失败（加密出错）：%s" % human_err(e), KIND_NETWORK)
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
            raise SourceError("酷狗云歌单请求失败：%s" % human_err(e), KIND_NETWORK)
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
            raise SourceError("酷狗云歌单返回了看不懂的内容，请稍后重试", KIND_NETWORK)
        st = j.get("status")
        ec = j.get("error_code") or j.get("errcode") or 0
        if st == 1 or (st is None and not ec):
            return j
        if ec in _AUTH_CODES:
            raise SourceError("酷狗登录已失效（error_code=%s），请重新扫码登录" % ec, KIND_AUTH)
        if ec in _RISK_CODES:
            raise SourceError("酷狗要求验证（error_code=%s），稍后再试或重新登录" % ec, KIND_RISK)
        raise SourceError("酷狗云歌单失败：%s" % (j.get("error") or j.get("errmsg") or ("error_code=%s" % ec)), KIND_OTHER)

    # ---------------- 登录 ----------------
    def register_device(self, force=False):
        """调 userservice /risk/v3/r_register_dev 注册设备，拿真实 dfid。

        酷狗把 token 和出码时的设备（dfid/mid）绑定：没注册 dfid 就出码，拿到的 token 在取流
        （/tracker/v5/url、/v6/priv_url）会撞 20028「本次请求需要验证」，云歌单撞 20017。
        参考 MakcRe/KuGouMusicApi module/register_dev.js + dsh-music-player registerDevice。
        """
        if not force and self._dfid and self._dfid != "-":
            return self._dfid
        data_map = {
            "availableRamSize": 4983533568, "availableRomSize": 48114719, "availableSDSize": 48114717,
            "basebandVer": "", "batteryLevel": 100, "batteryStatus": 3, "brand": "Redmi",
            "buildSerial": "unknown", "device": "marble", "imei": self._guid, "imsi": "",
            "manufacturer": "Xiaomi", "uuid": self._guid,
            "accelerometer": False, "accelerometerValue": "", "gravity": False, "gravityValue": "",
            "gyroscope": False, "gyroscopeValue": "", "light": False, "lightValue": "",
            "magnetic": False, "magneticValue": "", "orientation": False, "orientationValue": "",
            "pressure": False, "pressureValue": "", "step_counter": False, "step_counterValue": "",
            "temperature": False, "temperatureValue": "",
        }
        seed, body = _kx_aes_seal(data_map)
        p = _rsa_pkcs1_hex(json.dumps({"aes": seed, "uid": self.userid or 0, "token": self.token or ""},
                                      ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
                           upper=False)
        ct = int(time.time())
        params = {"dfid": self._dfid or "-", "mid": self._mid, "uuid": "-", "appid": APPID,
                  "clientver": CLIENTVER, "clienttime": ct, "part": "1", "platid": "1", "p": p}
        if self.token:
            params["token"] = self.token
        if self.userid:
            params["userid"] = self.userid
        params["signature"] = sign_android(params, body)
        headers = {"dfid": self._dfid or "-", "clienttime": str(ct), "mid": self._mid,
                   "kg-rc": "1", "kg-thash": "5d816a0", "kg-rec": "1",
                   "kg-rf": "B9EDA08A64250DEFFBCADDEE00F8F25F",
                   "User-Agent": UA_ANDROID, "Content-Type": "text/plain"}
        try:
            r = self.http.post("https://userservice.kugou.com/risk/v3/r_register_dev",
                               params=params, data=body.encode("utf-8"), headers=headers, timeout=15)
            j = _kx_aes_unseal(r.content, seed)
        except Exception as e:
            raise SourceError("酷狗设备注册失败：%s" % human_err(e), KIND_NETWORK)
        dfid = ((j or {}).get("data") or {}).get("dfid") or ""
        if j.get("status") != 1 or not dfid:
            raise SourceError("酷狗设备注册失败（%s），请稍后重试" % (j.get("error") or j.get("status")), KIND_OTHER)
        self._dfid = str(dfid)
        self._cookies["dfid"] = self._dfid
        self._cookies["mid"] = self._mid
        self._cookies["guid"] = self._guid
        self._sync_cookie()
        return self._dfid

    def login_qr(self):
        try:
            self.register_device()
        except Exception:
            pass  # 注册失败仍可出码（免费曲可用）；VIP 取流可能受限
        try:
            mid = self._mid
            self._qr_mid = mid
            p = self._base_params(mid=mid)
            p.update({"appid": QR_APPID_CREATE, "type": 1, "plat": 4,
                      "qrcode_txt": "https://h5.kugou.com/apps/loginQRCode/html/index.html?appid=%d&" % APPID,
                      "srcappid": SRCAPPID})
            p["signature"] = sign_web(p)
            r = requests.get("https://login-user.kugou.com/v2/qrcode", params=p, timeout=15,
                             headers={"User-Agent": UA_WEB})
            j = r.json()
        except Exception as e:
            raise SourceError("获取酷狗登录二维码失败：%s" % human_err(e), KIND_NETWORK)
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
            raise SourceError("酷狗登录二维码不完整（%s），请刷新二维码重试" % (j.get("error_code") or j.get("status")), KIND_NETWORK)
        return {"key": key, "image": img,
                "url": "https://h5.kugou.com/apps/loginQRCode/html/index.html?qrcode=" + key,
                "expires": 300, "_mid": mid}

    def refresh_login_token(self):
        """扫码成功后调 /v5/login_by_token：换标准作用域 token，并拿到 vip_type / vip_token / t1。

        扫码拿到的只是登录 token；会员取流（v6）和会员状态判断要标准 token + vip_token。
        失败返回 False（保留原 token），不影响登录。
        """
        if not self._logged_in():
            return False
        import string as _string

        def _aes_hex(obj, key, iv):
            pt = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            return _aes_cbc_encrypt(pt, key.encode("utf-8"), iv.encode("utf-8")).hex()

        now_ms = int(time.time() * 1000)
        p3 = _aes_hex({"clienttime": now_ms // 1000, "token": self.token},
                      "90b8382a1bb4ccdcf063102053fd75b8", "f063102053fd75b8")
        temp_key = "".join(random.choice(_string.ascii_lowercase + _string.digits)
                           for _ in range(16))
        enc_key = md5(temp_key)[:32]
        enc_iv = enc_key[-16:]
        params_str = _aes_hex({}, enc_key, enc_iv)
        pk = _rsa_raw_hex(json.dumps({"clienttime_ms": now_ms, "key": temp_key},
                                     separators=(",", ":")).encode("utf-8"))
        body = {"dfid": self._dfid or "-", "p3": p3, "plat": 1, "t1": 0, "t2": 0,
                "t3": "MCwwLDAsMCwwLDAsMCwwLDA=", "pk": pk, "params": params_str,
                "userid": self.userid, "clienttime_ms": now_ms}
        ct = int(time.time())
        params = {"dfid": self._dfid or "-", "mid": self._mid, "uuid": "-", "appid": APPID,
                  "clientver": CLIENTVER, "clienttime": ct, "token": self.token,
                  "userid": self.userid}
        ds = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
        params["signature"] = sign_android(params, ds)
        headers = self._base_headers(ct=ct)
        headers["Content-Type"] = "application/json"
        try:
            r = self.http.post("http://login.user.kugou.com/v5/login_by_token",
                               params=params, data=ds.encode("utf-8"), headers=headers, timeout=15)
            j = r.json()
        except Exception:
            return False
        if j.get("status") != 1:
            return False
        d = j.get("data") or {}
        secu = d.get("secu_params") or ""
        if secu:
            try:
                obj = json.loads(_aes_cbc_decrypt(bytes.fromhex(secu), enc_key.encode("utf-8"),
                                                  enc_iv.encode("utf-8")).decode("utf-8"))
                if isinstance(obj, dict) and obj.get("token"):
                    self._cookies["token"] = str(obj["token"])
            except Exception:
                pass
        if d.get("vip_type") is not None:
            self._cookies["vip_type"] = str(d.get("vip_type") or 0)
        if d.get("vip_token"):
            self._cookies["vip_token"] = str(d.get("vip_token"))
        if d.get("t1"):
            self._cookies["t1"] = str(d.get("t1"))
        self._sync_cookie()
        return True

    def login_poll(self, key):
        try:
            mid = self._qr_mid or self._mid
            p = self._base_params(mid=mid)
            p.update({"plat": 4, "appid": APPID, "srcappid": SRCAPPID, "qrcode": key})
            p["signature"] = sign_web(p)
            r = requests.get("https://login-user.kugou.com/v2/get_userinfo_qrcode",
                             params=p, timeout=15, headers={"User-Agent": UA_WEB})
            j = r.json()
        except Exception as e:
            return {"status": "error", "message": "查询扫码结果失败：%s" % human_err(e)}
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
                return {"status": "error", "message": "酷狗登录成功但没拿到登录凭证，请重新扫码"}
            self._cookies.update({"token": str(token), "userid": str(uid), "mid": mid})
            self._mid = mid
            if d.get("dfid"):
                self._dfid = str(d.get("dfid"))
            if d.get("vip_type") is not None:
                self._cookies["vip_type"] = str(d.get("vip_type"))
            if d.get("vip_token"):
                self._cookies["vip_token"] = str(d.get("vip_token"))
            self._cookies["dfid"] = self._dfid
            self._cookies["mid"] = self._mid
            self._cookies["guid"] = self._guid
            self._sync_cookie()
            try:
                self.refresh_login_token()   # 换标准 token + 拿 vip_type / vip_token / t1
            except Exception:
                pass
            acc = self.fetch_account()
            if not acc:
                acc = {"uid": str(uid), "nickname": "酷狗用户 %s" % uid, "vip": False, "vip_label": ""}
            return {"status": "success", "message": "登录成功", "account": acc,
                    "auth": {"cookie": self.cookie, "uid": acc["uid"], "nickname": acc["nickname"]}}
        return {"status": "error", "message": d.get("msg") or "扫码没成功，请刷新二维码重试"}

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
            if d.get("vip_type") is not None:
                self._cookies["vip_type"] = str(d.get("vip_type") or 0)
            if d.get("svip_level") is not None:
                self._cookies["svip_level"] = str(d.get("svip_level") or 0)
            vip = bool(int(d.get("vip_type") or self._cookies.get("vip_type") or 0))
            return {"uid": str(d.get("userid") or self.userid),
                    "nickname": nick or ("酷狗用户 %s" % self.userid),
                    "vip": vip, "vip_label": self.vip_label()}
        except SourceError as e:
            if e.kind == KIND_AUTH:
                return None
            # 网络/风控：登录态还在，昵称退化为本地信息
            return {"uid": str(self.userid), "nickname": "酷狗用户 %s" % self.userid,
                    "vip": bool(int(self._cookies.get("vip_type") or 0)),
                    "vip_label": self.vip_label()}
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

        公开歌单行：name = "歌手A、歌手B - 歌名"（如「禾一一 - 北京没有你」），singerinfo = [{"name": ...}]；
        云歌单行：songname / singername / filename 等字段。歌手名优先从 singerinfo / singername 拿，
        歌名再从 name/filename 里按「歌手 - 歌名」方向去掉歌手前缀（方向判断见 _row_split_name）。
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
                nm, ar = _row_split_name(fn, artist)
                name = nm or strip_audio_ext(fn)
                if not artist and ar:
                    artist = ar
            elif artist:
                # 2026-12-21：酷狗行有时 songname / filename 全空、只有 singerinfo / singername + hash
                # （报告里「零一九零贰 / DJ名龙」那首就是：title 被写成歌手，artists 也全是歌手）。
                # 这种情况歌名确实拿不到：留空让上层走 song_meta / _search_alt 补，别硬把歌手当歌名。
                pass
        # 2026-12-23：songname / audio_name 有时也带 .mp3（云歌单行），统一兜底去扩展名
        name = strip_audio_ext(name)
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
            pay_type = int(s.get("pay_type") or 0)
            fail_process = int(s.get("fail_process") or 0)
        except Exception:
            priv = pay_type = fail_process = 0
        pay = 1 if (priv >= 10 or pay_type >= 3) else 0
        album_id = s.get("album_id") or 0
        audio_id = (s.get("audio_id") or s.get("mixsongid") or s.get("add_mixsongid")
                    or s.get("album_audio_id") or 0)
        self._meta_cache[h] = {
            "id": make_key(PREFIX, h), "name": p.get("name") or "?", "artists": p.get("artists") or "",
            "duration": dur, "album": "", "pic": "", "fee": pay,
            "_hash": h, "_pay": pay,
            "_hashes": {"128": h, "320": s.get("320hash") or "", "sq": s.get("sqhash") or ""},
            "_album_id": album_id, "_audio_id": audio_id,
            "_privilege": priv, "_pay_type": pay_type, "_fail_process": fail_process,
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
            # 严格同名（不做子串包含匹配：防止把「可不可以 (1.1x版)」当「可不可以」换掉原曲）
            if not n2 or n2 != want_n:
                continue
            # 双方都有歌手时必须交集匹配
            names2 = set(x.strip() for x in re.split(r"[/、,，&]", str(s.get("SingerName") or "")) if x.strip())
            if want_arts and names2 and not (want_arts & names2):
                continue
            try:
                dur2 = int(float(s.get("Duration") or 0))
            except Exception:
                dur2 = 0
            # 时长必须接近（双方时长已知时强制校验，不再退而选时长不符的版本）
            if want_dur and dur2 and abs(dur2 - want_dur) > max(10.0, want_dur * 0.04):
                continue
            cands.append((0, s, h2, dur2))
        if not cands:
            return None
        _, s, h2, dur2 = cands[0]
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
            raise SourceError("「我喜欢」歌单是空的或读取失败", KIND_NOTFOUND)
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
            raise SourceError("获取酷狗歌曲信息失败：%s" % human_err(e), KIND_NETWORK)
        if not j.get("songName") and not j.get("fileName"):
            # 2026-12-20：旧接口对新版曲库 hash 返回 {"errcode":2,"error":"请求参数无效"}
            # （酷狗 web 接口认这个 hash、歌是存在的）→ 不能当「已下架」永久拉黑（KIND_OTHER 不记 seen）
            if j.get("errcode") == 2 or "参数无效" in str(j.get("error") or ""):
                raise SourceError("酷狗旧接口不认这首歌（%s）" % (j.get("error") or "errcode 2"), KIND_OTHER)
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
        try:
            priv = int(j.get("privilege") or 0)
            pay_type = int(j.get("pay_type") or 0)
            fail_process = int(j.get("fail_process") or 0)
        except Exception:
            priv = pay_type = fail_process = 0
        pay = 0
        if j.get("status") == 0 or str(j.get("error") or "").find("付费") >= 0:
            pay = 1
        if pay_type >= 3 or priv >= 10:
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
             "_privilege": priv, "_pay_type": pay_type, "_fail_process": fail_process,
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
            raise SourceError("酷狗取流失败：%s" % human_err(e), KIND_NETWORK)
        st = j.get("status")
        if st == 1:
            urls = j.get("url") or []
            if urls:
                return {"url": urls[0], "ext": pick_ext(j.get("extName"), urls[0]),
                        "br": int(j.get("bitRate") or 128000),
                        "size": int(j.get("fileSize") or 0)}
        return {"status": st}

    def _v5_url(self, h, meta, quality="128", album_id=None, audio_id=None):
        """登录后的 /tracker/v5/url。

        2026-12-20 修复：dfid 必须用注册设备拿到的真实 dfid（以前每次随机 24 位，
        服务端按 20028 风控处理）；album_id / album_audio_id 先按 meta 里的真实值试，
        不行再用 0（参考实现：歌单行里的 id 有时和 hash 错配，会取到别的歌）。
        2026-12-21 修复：去掉 params 里的 `need_ogg: 1` —— 酷狗登录态带它请求会返回
        Ogg 流（就是玩家反馈「酷狗下载的歌进游戏没声音」的源头：Ogg 流被按 m4a 落盘，
        插件按扩展名选解码器直接 skipped unreadable）。现在走默认流（mp3/m4a/flac）。
        """
        if not self._logged_in():
            return ""
        dfid = self._dfid if (self._dfid and self._dfid != "-") else "".join(
            random.choice("0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ")
            for _ in range(24))
        aid = int(meta.get("_album_id") or 0) if album_id is None else int(album_id)
        auid = int(meta.get("_audio_id") or 0) if audio_id is None else int(audio_id)
        try:
            j = self._request("GET", "/tracker/v5/url",
                              params={"album_id": aid,
                                      "area_code": 1, "module": "",
                                      "hash": h.lower(), "need_m": 0,
                                      "ssa_flag": "is_fromtrack", "version": 11430,
                                      "open_time": 0, "ptype": 0,
                                      "page_id": 151369488, "auth": "", "mtype": 0,
                                      "quality": str(quality),
                                      "album_audio_id": auid,
                                      "behavior": "play", "pid": 2, "module_id": 51,
                                      "cmd": 26, "pidversion": 3001,
                                      "ppage_id": "463467626,350369493,788954147",
                                      "clientver": 11561, "cdnBackup": 1, "IsFreePart": 0},
                              sign_key_hash=h, dfid=dfid)
        except SourceError as e:
            if e.kind == KIND_RISK:
                raise SourceError("酷狗要求验证（20028）：登录状态和设备对不上，或请求太频繁，稍后再试", KIND_RISK)
            raise
        self._v5_status = j.get("status")
        data = j.get("data") or {}
        urls = data.get("url") or j.get("url") or []
        if isinstance(urls, str):
            urls = [urls]
        for u in urls:
            if u:
                # 不再盲猜 m4a：extName 没有、URL 也看不出后缀 → 空串，由 sync 嗅探真实格式
                ext = pick_ext(data.get("extName"), u)
                return {"url": u, "ext": ext,
                        "br": int(data.get("bitRate") or data.get("bitrate") or 128000), "size": 0}
        return ""

    def _v5_any(self, h, meta, q):
        """按 v5 取流：先传映射后的档位 q，取不到再退 128（免费歌不一定有 320/flac，
        不退的话会从「以前 128 能下」变成取不到）；album_id/audio_id 再兜底 0/0。
        status=3（付费单曲，任何会员都不含）时直接放弃，不再换档位重复请求；
        status=2（VIP 限制）在已登录会员账号下可能是 album_id/audio_id 错配导致，仍允许走完 0/0 兜底。"""
        buy_only = int((meta or {}).get("_pay_type") or 0) >= 3 or int((meta or {}).get("_privilege") or 0) == 5
        v5 = self._v5_url(h, meta, quality=q)
        if v5:
            return v5
        # 只有元数据明确是付费单曲才在 status=3 早停；纯 status=3 可能是版权渠道或 album_id 参数错配
        if self._v5_status == 3 and buy_only:
            return ""
        if q != "128":
            v5 = self._v5_url(h, meta, quality="128")
            if v5:
                return v5
            if self._v5_status == 3 and buy_only:
                return ""
        v5 = self._v5_url(h, meta, quality=q, album_id=0, audio_id=0)
        if v5:
            return v5
        if q != "128":
            v5 = self._v5_url(h, meta, quality="128", album_id=0, audio_id=0)
        return v5

    def _v6_url(self, h, meta, quality=None):
        """VIP 兜底：POST /v6/priv_url（一次报多档音质，带 vip_token / vip_type）。

        2026-12-21：接受 quality 参数（统一档位 → map_quality），把最想要的那档排到
        qualities 最前面（以前固定写死 128 在首位）；ext 用 pick_ext，不再盲猜 m4a。
        """
        if not self._logged_in():
            return ""
        mid = self._mid
        userid = self.userid
        key = md5("%s%s%s%s%s" % (h.lower(), SALT_SIGNKEY_V6, APPID, mid, userid))
        want = map_quality(quality) if quality else "128"
        quals = ["128", "320", "flac", "high", "multitrack",
                 "viper_atmos", "viper_tape", "viper_clear", "super"]
        if want in quals:
            quals = [want] + [q for q in quals if q != want]
        body = {
            "area_code": "1", "behavior": "play",
            "qualities": quals,
            "resource": {"album_audio_id": int(meta.get("_audio_id") or 0),
                         "collect_list_id": "3", "collect_time": int(time.time() * 1000),
                         "hash": h.lower(), "id": 0, "page_id": 1, "type": "audio"},
            "token": self.token,
            "tracker_param": {"all_m": 1, "auth": "", "is_free_part": 0, "key": key,
                              "module_id": 0, "need_climax": 0, "need_xcdn": 1,
                              "open_time": "", "pid": "411", "pidversion": "3001",
                              "priv_vip_type": "6", "viptoken": self.vip_token},
            "userid": str(userid), "vip": self.vip_type,
        }
        try:
            j = self._request("POST", "/v6/priv_url", data=body,
                              headers={"x-router": "tracker.kugou.com"},
                              base="http://tracker.kugou.com")
        except SourceError:
            return ""
        entries = j.get("data") if isinstance(j.get("data"), list) else []
        for e in entries:
            if not isinstance(e, dict):
                continue
            # 明确拒绝高潮片段 / 试听片段（is_free_part=1），不能把片段当全曲入池
            if e.get("is_free_part") or e.get("free_part") or e.get("isFreePart"):
                continue
            urls = (e.get("url") or e.get("play_url") or e.get("backupUrl")
                    or e.get("backup_url") or [])
            if isinstance(urls, str):
                urls = [urls]
            for u in urls:
                if isinstance(u, str) and u.startswith("http"):
                    br = int(e.get("bitrate") or 0)
                    if not br:
                        kbps = int(e.get("kbps") or 0)
                        br = kbps * 1000 if kbps else 128000
                    return {"url": u, "ext": pick_ext(e.get("extName"), u),
                            "br": br, "size": int(e.get("filesize") or 0)}
        return ""

    def _raise_url_error(self, meta, info):
        """取不到播放地址时给玩家说清楚「是什么权益」——别一句「需要 VIP」糊弄已开会员的人。

        2026-12-24：提示带上当前账号的会员档位（豪华VIP / 普通会员 / 音乐包），
        并把「付费单曲 / 数字专辑」从普通 VIP 限制里单独拆出来。
        """
        if not self._logged_in():
            if meta.get("_pay") or (info or {}).get("status") == 2:
                raise SourceError("酷狗：会员/付费歌曲需要先登录酷狗账号", KIND_VIP)
            raise SourceError("无版权 / 不可播放（酷狗音乐）", KIND_NOCOPYRIGHT)
        pay_type = int(meta.get("_pay_type") or 0)
        priv = int(meta.get("_privilege") or 0)
        st = getattr(self, "_v5_status", None)
        label = self.vip_label()
        who = ("（当前账号：%s）" % label) if label else "（当前账号未检测到会员）"
        if pay_type >= 3 or priv == 5:
            raise SourceError("酷狗：付费单曲 / 数字专辑，任何会员都不含，需在酷狗单独购买 %s" % who, KIND_VIP,
                              detail_kind="digital_album")
        if self.vip_type:
            # 注意：这里不是「只有试听片段」，不能标 detail_kind="trial"（否则汇总会误报成只有试听片段）
            raise SourceError("酷狗：当前 %s 档位不含这首歌（版权方限制或需更高权益） %s"
                              % (label or "会员", who), KIND_VIP, detail_kind="vip")
        raise SourceError("酷狗：需要酷狗会员（豪华VIP / 音乐包）才能播放 %s" % who, KIND_VIP)

    def song_url(self, sid, quality=None, play_trial=False):
        h = strip_prefix(sid, PREFIX).lower()
        meta = self.song_meta(h)
        self._v5_status = None
        # 2026-12-21：以前 song_url 收了 quality 却从不往下传（v5 永远 quality="128"）。
        # 现在映射成酷狗档位，传给 v5 / v6；v5 的 need_ogg 也已去掉（不再返回 Ogg 流）。
        _q = map_quality(quality if quality is not None else self.default_quality)
        info = self._tracker_url(h)
        risk = False
        if not info.get("url") and self._logged_in():
            # 1) v5：先带 meta 里的 album_id/album_audio_id，不行再用 0/0（防歌单行 id 错配取错歌）
            v5 = ""
            try:
                v5 = self._v5_any(h, meta, _q)
            except SourceError as e:
                if e.kind == KIND_RISK:
                    risk = True
                elif e.kind != KIND_OTHER:
                    raise
            if v5:
                info = v5
            else:
                # 2) v6：带 vip_token 的多档取流（VIP 曲兜底）
                v6 = self._v6_url(h, meta, quality=quality)
                if v6:
                    info = v6
        if not info.get("url"):
            # 3) 搜索兜底：旧接口不认的 hash / VIP 歌有免费替代版本（同名 + 歌手交集 + 时长接近）
            alt = self._search_alt(h, meta)
            if alt is not None:
                h2, meta2 = alt
                info2 = self._tracker_url(h2)
                if not info2.get("url") and self._logged_in():
                    try:
                        v5b = self._v5_any(h2, meta2, _q)
                    except SourceError:
                        v5b = ""
                    info2 = v5b or self._v6_url(h2, meta2, quality=quality) or info2
                if isinstance(info2, dict) and info2.get("url"):
                    info, h, meta = info2, h2, meta2
        if not info.get("url"):
            if risk:
                raise SourceError("酷狗拦截了请求（20028）：登录状态和设备对不上，请退出登录后重新扫码", KIND_RISK)
            self._raise_url_error(meta, info)
        m = {k: v for k, v in meta.items() if not k.startswith("_")}
        # ext 可能是空串（服务端没标、URL 也看不出后缀）→ 交给 sync_radio 按文件头嗅探真实格式
        m["ext"] = str(info.get("ext") or "").lower()
        m["br"] = info.get("br") or 128000
        return m, info["url"]

    def download_headers(self):
        return {"User-Agent": UA_ANDROID}

    def _lyric_candidate(self, sid):
        """按歌曲 hash 查酷狗歌词候选，返回 krcs 的第一个候选（含 id / accesskey）；查不到返回 None。"""
        h = strip_prefix(sid, PREFIX).lower()
        r = self.http.get("http://krcs.kugou.com/search",
                          params={"ver": 1, "man": "yes", "client": "mobi",
                                  "keyword": "", "duration": "", "hash": h},
                          headers={"User-Agent": UA_WEB}, timeout=12)
        j = r.json()
        cands = j.get("candidates") or []
        return cands[0] if cands else None

    def _lyric_download(self, c, fmt):
        """用同一候选（id + accesskey）下载 fmt 指定的歌词内容；失败返回 None。"""
        try:
            r2 = self.http.get("https://lyrics.kugou.com/download",
                               params={"ver": 1, "client": "pc", "id": c.get("id"),
                                       "accesskey": c.get("accesskey"), "fmt": fmt,
                                       "charset": "utf8"},
                               headers={"User-Agent": UA_WEB}, timeout=12)
            j2 = r2.json()
            return j2.get("content") or None
        except Exception:
            return None

    def lyric(self, sid):
        try:
            c = self._lyric_candidate(sid)
            if not c:
                return ""
            content = self._lyric_download(c, "lrc")
            if not content:
                return ""
            return base64.b64decode(content).decode("utf-8", "replace")
        except Exception:
            return ""

    def lyric_timed(self, sid):
        """取逐字歌词（KRC）→ [(行首秒, 句尾秒, 文本)]；取不到返回 []。

        KRC 与 LRC 来自同一候选（同一 id + accesskey），实测行首/文本逐行对得上
        （1000 行级样本 100%），所以句尾可以按行首直接对回 LRC 的行。
        """
        try:
            c = self._lyric_candidate(sid)
            if not c:
                return []
            content = self._lyric_download(c, "krc")
            if not content:
                return []
            return parse_krc(krc_decrypt(content))
        except Exception:
            return []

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

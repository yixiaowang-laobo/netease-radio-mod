# -*- coding: utf-8 -*-
"""网易云音乐接口封装：扫码登录、歌单、歌曲信息、取播放地址。"""
import base64
import json
import random
import time

import requests

BASE = "https://music.163.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
QUALITY_CHAIN = ["exhigh", "lossless", "higher", "standard"]

# weapi 公开协议常量（与官方网页版前端一致；不是任何个人密钥）
_WEAPI_NONCE = "0CoJUm6Qyw8W8jud"
_WEAPI_IV = b"0102030405060708"
_WEAPI_N = int(
    "00e0b509f6259df8642dbc35662901477df22677ec152b5ff68ace615bb7b725152b3ab17a876aea8a5aa76d2e417"
    "629ec4ee341f56135fccf695280104e0312ecbda92557c93870114af6c9d05c4f7f0c3685b7a46bee255932575cce"
    "10b424d813cfe4875d3e82047b97ddef52741d546b8e289dc6935b3ece0462db0a22b8e7", 16)


def _aes_cbc_b64(text, key_str):
    from cryptography.hazmat.primitives import padding as sympad
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    p = sympad.PKCS7(128).padder()
    data = text.encode("utf-8")
    d = p.update(data) + p.finalize()
    enc = Cipher(algorithms.AES(key_str.encode("utf-8")), modes.CBC(_WEAPI_IV)).encryptor()
    return base64.b64encode(enc.update(d) + enc.finalize()).decode("ascii")


def weapi_encrypt(params, csrf="", rand_key=None):
    """weapi 双层 AES + RSA 参数封装（独立纯函数，便于离线确定性测试）。"""
    body = dict(params or {})
    body["csrf_token"] = csrf or ""
    text = json.dumps(body, separators=(",", ":"), ensure_ascii=False)
    s1 = _aes_cbc_b64(text, _WEAPI_NONCE)
    key2 = rand_key or "".join(
        random.choice("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")
        for _ in range(16))
    enc_text = _aes_cbc_b64(s1, key2)
    rsa_int = pow(int.from_bytes(key2[::-1].encode("utf-8"), "big"), 65537, _WEAPI_N)
    return {"params": enc_text, "encSecKey": format(rsa_int, "x").zfill(256)}


class ApiError(Exception):
    pass


class RateLimitError(ApiError):
    """接口限流（code 405/429 操作频繁）：可重试，不是歌曲本身的问题。"""
    pass


class NetEase:
    def __init__(self, cookie=""):
        self.http = requests.Session()
        self.http.headers.update({"User-Agent": UA, "Referer": BASE + "/", "Accept": "*/*"})
        self._meta_cache = {}
        self._vip_label = ""    # 当前账号会员档位文案（fetch_account 时更新，取流报错带档位用）
        if cookie:
            self.set_cookie(cookie)

    # ---------------- 基础 ----------------
    def set_cookie(self, cookie):
        """设置登录 Cookie，并补齐 os=pc / appver（缺失时网易容易把会员按网页低权益/试听处理）。"""
        c = (cookie or "").strip()
        if c:
            parts = [p.strip() for p in c.split(";") if "=" in p]
            keys = {p.split("=", 1)[0].strip().lower() for p in parts}
            if "os" not in keys:
                parts.append("os=pc")
            if "appver" not in keys:
                parts.append("appver=2.10.13")
            c = "; ".join(parts)
        self.http.headers["Cookie"] = c

    @property
    def cookie(self):
        return self.http.headers.get("Cookie", "")

    def _json(self, path, params=None, data=None, timeout=12):
        """GET(params) 或 POST(data)；遇到限流（code 405/429/操作频繁）或网络抖动自动退避重试。"""
        last = None
        for attempt in range(5):
            try:
                if data is None:
                    r = self.http.get(BASE + path, params=params, timeout=timeout)
                else:
                    r = self.http.post(BASE + path, params=params, data=data, timeout=timeout)
                d = r.json()
            except Exception as e:
                last = e
                time.sleep(0.6 * (attempt + 1))
                continue
            code = d.get("code")
            msg = str(d.get("message") or d.get("msg") or "")
            if code in (405, 429) or "操作频繁" in msg:
                last = RateLimitError("接口限流（%s，code=%s %s），稍后再试" % (path, code, msg.strip()))
                time.sleep(1.5 * (attempt + 1))
                continue
            return d
        if isinstance(last, ApiError):
            raise last
        raise ApiError("网络请求失败（%s）：%s" % (path, last))

    # ---------------- 登录 ----------------
    def qr_unikey(self):
        d = self._json("/api/login/qrcode/unikey", {"type": 1, "timestamp": int(time.time() * 1000)})
        if d.get("code") != 200 or not d.get("unikey"):
            raise ApiError("获取登录二维码失败：%s" % (d.get("message") or "接口返回 code=%s" % d.get("code")))
        return d["unikey"]

    def qr_poll(self, key):
        return self._json("/api/login/qrcode/client/login",
                          {"key": key, "type": 1, "timestamp": int(time.time() * 1000)})

    def fetch_account(self):
        d = self._json("/api/nuser/account/get", {"timestamp": int(time.time() * 1000)})
        prof = d.get("profile") or {}
        if not prof:
            return None
        # 2026-12-24 会员档位细分（vipType 参考值：0=普通账号 10=普通黑胶 11=学生黑胶
        # 12=黑胶买一送一 13=黑胶SVIP（含音乐包） 21=听书卡 22=黑胶SVIP·年卡赠听书），
        # 认不出的非 0 值按「黑胶会员」兜底，不再一律显示「黑胶VIP」。
        # 2026-12-25 补：110=新版黑胶SVIP（黑胶VIP+音乐包组合，实测本机 SVIP 账号
        # profile.vipType=110 且 vip/info 里 associator 与 musicPackage 同时有效）——
        # 之前错兜底成「黑胶VIP」。
        # 2026-12-25 档位表整表修订：profile.vipType 实测还有 110=黑胶SVIP（黑胶+音乐包
        # 组合，老表错兜底成「黑胶VIP」）；13/22 同为 SVIP 系。非 0 认不出按「黑胶会员」兜底。
        vt = prof.get("vipType") or 0
        label = {10: "黑胶VIP", 11: "学生黑胶", 12: "黑胶VIP（买一送一）", 110: "黑胶SVIP",
                 13: "黑胶SVIP", 21: "听书卡", 22: "黑胶SVIP（赠听书）"}.get(vt, "黑胶VIP" if vt else "")
        self._vip_label = label    # 缓存档位：song_url 报错文案要带（「黑胶VIP也不含」时知道是谁的黑胶）
        return {"uid": prof.get("userId"), "nickname": prof.get("nickname", ""),
                "vip": vt != 0, "vip_label": label}

    # ---------------- 数据 ----------------
    def user_playlists(self, uid):
        d = self._json("/api/user/playlist",
                       {"uid": uid, "limit": 200, "offset": 0, "timestamp": int(time.time() * 1000)})
        out = []
        for p in d.get("playlist") or []:
            out.append({
                "id": str(p["id"]),
                "name": p.get("name", ""),
                "count": p.get("trackCount", 0),
                "creator_id": (p.get("creator") or {}).get("userId"),
                "subscribed": bool(p.get("subscribed")),
            })
        return out

    def playlist_info(self, pid):
        d = self._json("/api/v6/playlist/detail",
                       {"id": pid, "n": 1, "s": 0, "timestamp": int(time.time() * 1000)})
        pl = d.get("playlist") or {}
        ids = [str(t.get("id")) for t in (pl.get("trackIds") or []) if t.get("id")]
        return {"id": str(pid), "name": pl.get("name", ""), "count": pl.get("trackCount", len(ids)), "ids": ids}

    def recommend_ids(self):
        """每日推荐的歌曲 id。

        注意：老的 /api/recommend/songs 已废弃（返回 404 {"code":404}），
        必须用 /api/v2/discovery/recommend/songs。
        它的结构是 data.dailySongs（同时顶层还有个 recommend 数组，内容等价），
        这里优先取 data.dailySongs，取不到再退回 recommend。
        """
        d = self._json("/api/v2/discovery/recommend/songs",
                       {"timestamp": int(time.time() * 1000)})
        songs = (d.get("data") or {}).get("dailySongs") or d.get("recommend") or []
        return [str(s["id"]) for s in songs if s.get("id")]

    @staticmethod
    def _parse_v3(s):
        """解析 /api/v3/song/detail 的歌曲对象（字段为 ar / al / dt）。"""
        artists = s.get("ar") or s.get("artists") or []
        album = s.get("al") or s.get("album") or {}
        return {
            "id": str(s.get("id")),
            "name": s.get("name", "?"),
            "artists": " / ".join(a.get("name", "") for a in artists if a.get("name")),
            "duration": int(s.get("dt") or s.get("duration") or 0),
            "album": album.get("name", ""),
            "pic": album.get("picUrl") or "",
            "fee": s.get("fee"),
        }

    def prefetch_metas(self, ids, chunk=60):
        """批量预取歌曲元数据（POST /api/v3/song/detail，一次多首），结果进元数据缓存。
        旧版 GET /api/song/detail 单首查询很容易触发 405 限流，不要再逐首调它。"""
        todo = []
        for i in ids:
            i = str(i)
            if i not in self._meta_cache and i not in todo:
                todo.append(i)
        got = 0
        for k in range(0, len(todo), chunk):
            part = todo[k:k + chunk]
            d = self._json("/api/v3/song/detail",
                           data={"c": json.dumps([{"id": int(x)} for x in part])})
            for s in (d.get("songs") or []):
                m = self._parse_v3(s)
                if m["id"] and m["id"] != "None":
                    self._meta_cache[m["id"]] = m
                    got += 1
            time.sleep(0.2)
        return got

    def song_meta(self, sid):
        sid = str(sid)
        if sid in self._meta_cache:
            return self._meta_cache[sid]
        d = self._json("/api/v3/song/detail", data={"c": json.dumps([{"id": int(sid)}])})
        songs = d.get("songs") or []
        if not songs:
            raise ApiError("歌曲不存在或已下架")
        m = self._parse_v3(songs[0])
        self._meta_cache[sid] = m
        return m

    def _weapi_post(self, path, params):
        """POST weapi 加密接口；限流抛 RateLimitError，网络失败抛 ApiError。"""
        csrf = ""
        for p in (self.cookie or "").split(";"):
            if p.strip().startswith("__csrf="):
                csrf = p.strip().split("=", 1)[1]
                break
        body = weapi_encrypt(params, csrf)
        last = None
        for attempt in range(3):
            try:
                r = self.http.post(BASE + path, data=body,
                                   headers={"Content-Type": "application/x-www-form-urlencoded"},
                                   timeout=12)
                d = r.json()
            except Exception as e:
                last = e
                time.sleep(0.5 * (attempt + 1))
                continue
            code = d.get("code")
            msg = str(d.get("message") or d.get("msg") or "")
            if code in (405, 429) or "操作频繁" in msg:
                raise RateLimitError("接口限流（code=%s），稍后再试" % code)
            return d
        raise ApiError("网络请求失败（weapi）：%s" % last)

    def _fetch_url_level(self, sid, lv, encode_type):
        """按音质拉取播放地址：优先 weapi（官方 song_url_v1 通道），网络失败回退裸 /api。"""
        params = {"ids": json.dumps([int(sid)]), "level": lv, "encodeType": encode_type,
                  "timestamp": int(time.time() * 1000)}
        try:
            return self._weapi_post("/weapi/song/enhance/player/url/v1", params)
        except RateLimitError:
            raise
        except Exception:
            # 回退旧裸 /api 通道（cookie 已含 os=pc/appver，实机同样可用）
            return self._json("/api/song/enhance/player/url/v1", data=params)

    def song_url(self, sid, quality="exhigh", play_trial=False):
        """解析一首歌的可播放地址，返回 (meta, url)。不可播时抛 ApiError（带 .kind / .detail_kind）。

        2026-12-24 深夜 VIP 取流根因修复（基于实机黑胶账号 + song/detail 权益字段核对）：
          · fee=8 是「会员曲」（黑胶账号 pl=999000/payed=1，实测可播全曲 320k/FLAC），不是数字专辑！
            只有 fee=4（购买专辑且未购买）才算 digital_album；此前把 fee=8 误当数字专辑导致大量误报；
          · 主通道改 weapi 加密 /weapi/song/enhance/player/url/v1，lossless 档位带 encodeType=flac；
            失败回退链 exhigh→lossless→higher→standard（exhigh 只给试听时也尝试无损流）；
          · 错误 kind 显式分类（不靠中文文案猜）：风控 -460 → risk（临时）；空 data / 网络错误 →
            network（临时，不永久拉黑、不乱跨源）；明确无版权/404 → nocopyright；会员/单独购买 → vip。
        """
        sid = str(sid)
        meta = self.song_meta(sid)
        fee = None
        try:
            fee = int(meta.get("fee")) if meta.get("fee") is not None else None
        except (TypeError, ValueError):
            fee = None
        levels = []
        for lv in [quality] + QUALITY_CHAIN:
            if lv and lv not in levels:
                levels.append(lv)
        last_reason = "暂时取不到播放地址"
        last_kind = "network"
        last_detail = "vip"
        for lv in levels:
            enc = "flac" if lv in ("lossless", "hires") else "mp3"
            try:
                d = self._fetch_url_level(sid, lv, enc)
            except RateLimitError:
                raise
            except ApiError as e:
                last_reason = str(e) or "取流网络请求失败"
                last_kind = "network"
                last_detail = "vip"
                break  # 网络层失败不再连续烧其余档位加重限流
            top_code = d.get("code")
            d_msg = str(d.get("message") or d.get("msg") or "")
            arr = d.get("data") or []
            if top_code == -460 or "风险" in d_msg or "网络环境" in d_msg:
                last_reason = "网易云风控提示网络环境异常（code=-460），请稍后重试"
                last_kind = "risk"
                last_detail = "vip"
                continue
            if not arr:
                last_reason = d_msg or "取流接口暂未返回数据（code=%s），请稍后重试" % top_code
                last_kind = "network"
                last_detail = "vip"
                continue
            x = arr[0] or {}
            url = x.get("url")
            trial = x.get("freeTrialInfo")
            who = ("（当前账号：%s）" % self._vip_label) if self._vip_label else "（当前账号未检测到黑胶会员）"
            is_vip_track = fee in (1, 8) or x.get("fee") == 1 or x.get("code") == -110

            if trial and not play_trial:
                if fee == 4 and not self._vip_label:
                    last_reason = "购买专辑/单独售卖歌曲，未购买只能试听 %s" % who
                    last_kind = "vip"
                    last_detail = "digital_album"
                elif fee == 4 and self._vip_label:
                    last_reason = "购买专辑/数字单曲，会员也只给试听片段（需单独购买） %s" % who
                    last_kind = "vip"
                    last_detail = "digital_album"
                elif self._vip_label:
                    last_reason = "当前 %s 账号仍只返回试听片段（版权方全曲限制）" % self._vip_label
                    last_kind = "vip"
                    last_detail = "trial"
                elif is_vip_track:
                    last_reason = "这是黑胶会员曲，未开通会员只给到试听片段 %s" % who
                    last_kind = "vip"
                    last_detail = "vip"
                else:
                    last_reason = "版权方仅开放试听片段（未开放完整试听）"
                    last_kind = "vip"
                    last_detail = "trial"
                continue

            if url:
                m = dict(meta)
                m["br"] = x.get("br") or 0
                typ = str(x.get("type") or "").upper()
                ext = {"FLAC": "flac", "MP3": "mp3", "AAC": "m4a", "M4A": "m4a", "OGG": "ogg", "WAV": "wav"}.get(typ)
                if not ext:
                    path = url.split("?")[0].lower()
                    for e in (".flac", ".mp3", ".m4a", ".aac", ".ogg", ".wav"):
                        if path.endswith(e):
                            ext = e[1:]
                            break
                m["ext"] = ext or "mp3"
                if trial:
                    m["trial"] = True
                if url.startswith("http://"):
                    url = "https://" + url[len("http://"):]
                return m, url

            x_msg = str(x.get("message") or x.get("msg") or "")
            x_code = x.get("code")
            if fee == 4:
                last_reason = "数字专辑 / 购买专辑，任何黑胶会员都不含，需在网易云 App 单独购买 %s" % who
                last_kind = "vip"
                last_detail = "digital_album"
            elif is_vip_track:
                if self._vip_label:
                    last_reason = "当前 %s 未返回可播全曲流（版权方限制或接口波动）" % self._vip_label
                else:
                    last_reason = "需要黑胶 VIP（会员曲）%s" % who
                last_kind = "vip"
                last_detail = "vip"
            elif x_code == 404 or top_code == 404 or "无版权" in x_msg or "下架" in x_msg:
                last_reason = x_msg or "无版权 / 已下架"
                last_kind = "nocopyright"
                last_detail = "vip"
            elif "VIP" in x_msg or "会员" in x_msg:
                last_reason = x_msg
                last_kind = "vip"
                last_detail = "vip"
            else:
                last_reason = x_msg or "暂时取不到播放地址（code=%s）" % x_code
                last_kind = "network"
                last_detail = "vip"
        e = ApiError(last_reason)
        e.kind = last_kind
        e.detail_kind = last_detail
        raise e

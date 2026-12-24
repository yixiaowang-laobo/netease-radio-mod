# -*- coding: utf-8 -*-
"""网易云音乐接口封装：扫码登录、歌单、歌曲信息、取播放地址。"""
import json
import time

import requests

BASE = "https://music.163.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
QUALITY_CHAIN = ["exhigh", "higher", "standard"]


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
        self.http.headers["Cookie"] = cookie or ""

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
        vt = prof.get("vipType") or 0
        label = {10: "黑胶VIP", 11: "学生黑胶", 12: "黑胶VIP（买一送一）",
                 13: "黑胶SVIP", 21: "听书卡", 22: "黑胶SVIP（赠听书）"}.get(vt, "黑胶会员" if vt else "")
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

    def song_url(self, sid, quality="exhigh", play_trial=False):
        """解析一首歌的可播放地址，返回 (meta, url)。不可播时抛 ApiError(原因)。

        2026-12-24 细分跳过原因（解决「我有会员为什么还不行」）：
          · fee=8 / fee=4 → 数字专辑 / 购买专辑（单独售卖，任何会员都不含，必须在 App 内单独购买）；
          · 只有试听片段（freeTrialInfo）→ 明确提示「会员也只给试听」（部分版权方
            连黑胶会员也不放全曲），不再笼统说「需要黑胶 VIP」；
        子类型写进异常的 detail_kind（"digital_album" / "trial" / "vip"），
        同步汇总按它分列计数；kind 仍是 vip，跨源兜底 / seen 行为不变。
        """
        sid = str(sid)
        meta = self.song_meta(sid)
        # fee: 0=免费 1=VIP 4=购买专辑 8=数字专辑/单独售卖（4/8 优先于 1 判断）
        fee = None
        try:
            fee = int(meta.get("fee")) if meta.get("fee") is not None else None
        except (TypeError, ValueError):
            fee = None
        levels = [quality] + [q for q in QUALITY_CHAIN if q != quality]
        last_reason = "无可用音源"
        last_detail = "vip"
        for lv in levels:
            d = self._json("/api/song/enhance/player/url/v1",
                           {"ids": json.dumps([int(sid)]), "level": lv, "encodeType": "mp3",
                            "timestamp": int(time.time() * 1000)})
            arr = d.get("data") or []
            if not arr:
                continue
            x = arr[0]
            url = x.get("url")
            trial = x.get("freeTrialInfo")
            if not url:
                who = ("（当前账号：%s）" % self._vip_label) if self._vip_label else "（当前账号未检测到黑胶会员）"
                if fee in (4, 8):
                    last_reason = "数字专辑 / 单独售卖，任何黑胶会员都不含，需在网易云 App 内单独购买 %s" % who
                    last_detail = "digital_album"
                elif x.get("fee") == 1 or x.get("code") == -110:
                    last_reason = "需要黑胶 VIP %s" % who
                    last_detail = "vip"
                else:
                    last_reason = x.get("message") or "无版权 / 不可播放"
                    last_detail = "vip"
                continue
            if trial and not play_trial:
                if fee in (4, 8):
                    last_reason = "数字专辑歌曲，会员也只有试听片段（需单独购买后才有全曲） %s" % (
                        ("（当前账号：%s）" % self._vip_label) if self._vip_label else "")
                    last_detail = "digital_album"
                else:
                    last_reason = "会员也只有试听片段（版权方未开放全曲，需单独购买） %s" % (
                        ("（当前账号：%s）" % self._vip_label) if self._vip_label else "")
                    last_detail = "trial"
                continue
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
            return m, url
        e = ApiError(last_reason)
        e.detail_kind = last_detail
        raise e

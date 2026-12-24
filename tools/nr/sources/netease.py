# -*- coding: utf-8 -*-
"""网易云音乐适配层：包装既有 nr/api.py 的 NetEase，补上扫码登录 / 搜索 / 歌词。"""
import io
import re
import time

from .base import (
    KIND_AUTH, KIND_NETWORK, KIND_NOCOPYRIGHT, KIND_NOTFOUND, KIND_OTHER,
    KIND_RATELIMIT, KIND_RISK, KIND_VIP, Source, SourceError, make_key,
)
from ..api import ApiError, NetEase, RateLimitError
from ..humanerr import human_err

PREFIX = ""          # 网易云保持纯数字 id（老 state 零迁移）
SOURCE_ID = "netease"

QUALITY_MAP = {
    "standard": "standard",
    "higher": "higher",
    "exhigh": "exhigh",
    "lossless": "lossless",
    "hq": "exhigh",
    "sq": "lossless",
    "128": "standard",
    "320": "exhigh",
}


def _qr_png(text):
    """把文本渲染成二维码 PNG；优先用 qrcode 库，没装就用内置的纯 Python 编码器兜底。

    以前 qrcode 没装就直接返回 None（面板只显示链接、没有二维码图）——老版本升级上来的
    机器都缺 qrcode（pip 只在缺基础依赖时才跑），所以这里必须自带兜底。
    """
    try:
        import qrcode
        img = qrcode.make(text)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()
    except Exception:
        pass
    try:
        from ..qr_mini import make_png
        return make_png(text)
    except Exception:
        return None


YRC_LINE_RE = re.compile(r"^\[(\d+),(\d+)\](.*)$")
YRC_WORD_RE = re.compile(r"\((\d+),(\d+),\d+\)")


def parse_yrc(text):
    """网易云 YRC（逐字歌词）→ [(行首秒, 句尾秒, 文本)]。

    YRC 行格式：`[行首ms,时长ms](字开始ms,字时长ms,0)字(…)…`。
    注意每个字的时间戳是**绝对毫秒**（不是相对行首）；句尾 = 最后一个字的结束时间
    （绝对开始 + 时长）÷ 1000。空行 / 拆不出字的行跳过（没有时返回 []）。
    """
    out = []
    for raw in (text or "").splitlines():
        raw = raw.strip()
        m = YRC_LINE_RE.match(raw)
        if not m:
            continue
        st = int(m.group(1)) / 1000.0
        parts = YRC_WORD_RE.split(m.group(3))
        words = []
        for k in range(1, len(parts) - 2, 3):
            try:
                words.append((int(parts[k]), int(parts[k + 1]), parts[k + 2]))
            except ValueError:
                continue
        if not words:
            continue
        txt = "".join(w[2] for w in words).strip()
        if not txt:
            continue
        end = (words[-1][0] + words[-1][1]) / 1000.0
        out.append((round(st, 2), round(end, 2), txt))
    return out


def _cookie_from_session(http):
    parts = []
    for c in http.cookies:
        if c.name and c.value:
            parts.append("%s=%s" % (c.name, c.value))
    return "; ".join(parts)


def _kind_from_message(msg):
    m = str(msg or "")
    if "限流" in m or "频繁" in m:
        return KIND_RATELIMIT
    if "VIP" in m or "试听" in m or "会员" in m:
        return KIND_VIP
    if "不存在" in m or "下架" in m:
        return KIND_NOTFOUND
    if "无版权" in m or "不可播放" in m or "无可用音源" in m:
        return KIND_NOCOPYRIGHT
    if "登录" in m or "cookie" in m.lower():
        return KIND_AUTH
    if "网络" in m or "请求失败" in m:
        return KIND_NETWORK
    return KIND_OTHER


def _detail_from_message(msg):
    """从报错文案里取 VIP 细分子类型（跟 api.song_url 的文案对应；认不出按普通 VIP）。"""
    m = str(msg or "")
    if "数字专辑" in m or "单独售卖" in m:
        return "digital_album"
    # 先判试听：试听文案里常带「（需单独购买后才有全曲）」，若先判「单独购买」会把试听误归成数字专辑
    if "试听" in m:
        return "trial"
    if "单独购买" in m:
        return "digital_album"
    return "vip"


class NetEaseSource(Source):
    id = SOURCE_ID
    name = "网易云音乐"
    prefix = PREFIX
    default_quality = "exhigh"

    def __init__(self, cookie=""):
        self.api = NetEase(cookie or "")

    # ---- 登录态 ----
    def set_cookie(self, cookie):
        self.api.set_cookie(cookie or "")

    @property
    def cookie(self):
        return self.api.cookie

    @property
    def http(self):
        """底层 requests.Session（sync_radio 下载音频时复用，带 UA/Referer）。"""
        return self.api.http

    def reset_login(self):
        """开始新一轮扫码前清掉上一次的登录 cookie（不动 accounts.json 里已保存的登录态）。"""
        self.api.set_cookie("")

    def fetch_account(self):
        try:
            acc = self.api.fetch_account()
        except Exception:
            return None
        if not acc:
            return None
        return {"uid": acc.get("uid"), "nickname": acc.get("nickname", ""),
                "vip": bool(acc.get("vip")), "vip_label": acc.get("vip_label", "")}

    def login_qr(self):
        try:
            key = self.api.qr_unikey()
        except Exception as e:
            raise SourceError("获取网易云登录二维码失败：%s" % human_err(e), KIND_NETWORK)
        url = "https://music.163.com/login?codekey=" + key
        img = _qr_png(url)
        if img is None:
            # 没装 qrcode：二维码接口本身能返回 base64 图吗？不能，这里退化为 None（面板用链接）
            img = b""
        return {"key": key, "image": img, "url": url, "expires": 300}

    def login_poll(self, key):
        try:
            d = self.api.qr_poll(key)
        except RateLimitError as e:
            return {"status": "error", "message": str(e)}
        except Exception as e:
            return {"status": "error", "message": "查询扫码结果失败：%s" % human_err(e)}
        code = d.get("code")
        if code == 800:
            return {"status": "expired", "message": "二维码已过期，请刷新"}
        if code == 801:
            return {"status": "waiting", "message": "请用网易云音乐 App 扫码"}
        if code == 802:
            return {"status": "scanned", "message": "已扫码，请在手机上确认"}
        if code == 803:
            ck = _cookie_from_session(self.api.http)
            self.api.set_cookie(ck)
            acc = self.fetch_account()
            if not acc:
                return {"status": "error", "message": "登录成功但读取账号失败"}
            return {"status": "success", "message": "登录成功", "account": acc,
                    "auth": {"cookie": ck, "uid": acc["uid"], "nickname": acc["nickname"]}}
        if code == 8821:
            # 账号级风控：手机确认了但服务端拒绝签发 MUSIC_U（换协议/UA 都绕不过）
            return {"status": "error",
                    "message": "网易云拦截了扫码登录（风控 8821）：请点「用浏览器登录」（推荐，真实浏览器里登录不会被拦），或点「复用本机客户端登录」"}
        return {"status": "error", "message": d.get("message") or "扫码没成功，请刷新二维码重试"}

    # ---- 歌单 ----
    def user_playlists(self, uid):
        out = []
        for p in self.api.user_playlists(uid):
            creator = p.get("creator_id")
            is_fav = bool(str(p.get("name", "")).endswith("喜欢的音乐")) and (creator == uid or creator is None)
            kind = "fav" if is_fav else ("collected" if p.get("subscribed") else "created")
            out.append({"id": str(p["id"]), "name": p.get("name", ""),
                        "count": int(p.get("count") or 0), "kind": kind})
        # 「我喜欢的音乐」排最前，其余按原顺序
        out.sort(key=lambda x: (0 if x["kind"] == "fav" else 1))
        return out

    def playlist_info(self, pid):
        try:
            info = self.api.playlist_info(str(pid))
        except ApiError as e:
            raise SourceError(human_err(e), _kind_from_message(e))
        ids = [make_key(PREFIX, i) for i in info.get("ids") or []]
        return {"id": str(pid), "name": info.get("name", ""), "count": info.get("count", len(ids)), "ids": ids}

    def playlist_songs(self, pid):
        """歌单内歌曲（面板预览）：先批量 /api/v3/song/detail 预取，再逐首取元数据（命中缓存）。

        prefetch_metas 一次 60 首、间隔 0.2s；100 首的歌单约 2 批请求，比逐首 song_meta 快得多，
        也不会像老接口那样被 405 限流。
        """
        pid = str(pid or "").strip()
        if pid == "fav":
            ids = self.fav_ids()
        elif pid == "daily":
            ids = self.daily_ids()
        else:
            ids = self.playlist_info(pid).get("ids") or []
        raw = [str(i) for i in ids]
        try:
            self.api.prefetch_metas(raw)
        except Exception:
            pass
        out = []
        for sid in raw:
            try:
                m = self.song_meta(sid) or {}
                out.append({"id": sid, "name": m.get("name", "") or "", "artists": m.get("artists", "") or ""})
            except Exception:
                out.append({"id": sid, "name": "", "artists": ""})
        return out

    def fav_ids(self):
        acc = self.fetch_account()
        if not acc:
            raise SourceError("未登录网易云", KIND_AUTH)
        pls = self.user_playlists(acc["uid"])
        fav = next((p for p in pls if p["kind"] == "fav"), None)
        if not fav:
            raise SourceError("找不到「我喜欢的音乐」歌单", KIND_NOTFOUND)
        return self.playlist_info(fav["id"])["ids"]

    def daily_ids(self):
        try:
            return [make_key(PREFIX, i) for i in self.api.recommend_ids()]
        except ApiError as e:
            raise SourceError(human_err(e), _kind_from_message(e))

    # ---- 歌曲 ----
    def prefetch_metas(self, ids, chunk=60):
        raw = [str(i) for i in ids]
        return self.api.prefetch_metas(raw, chunk=chunk)

    def song_meta(self, sid):
        raw = str(sid)
        try:
            m = self.api.song_meta(raw)
        except ApiError as e:
            raise SourceError(human_err(e), _kind_from_message(e))
        m = dict(m)
        m["id"] = make_key(PREFIX, raw)
        return m

    def song_url(self, sid, quality=None, play_trial=False):
        raw = str(sid)
        q = QUALITY_MAP.get(str(quality or self.default_quality), self.default_quality)
        try:
            meta, url = self.api.song_url(raw, q, play_trial=play_trial)
        except RateLimitError as e:
            raise SourceError(human_err(e), KIND_RATELIMIT)
        except ApiError as e:
            # 优先采用 api.song_url 显式写上的 kind（避免风控/空返回/网络错被文案猜成永久无版权）；
            # 没有显式 kind 时才回退文案归类。
            explicit_kind = getattr(e, "kind", "") or ""
            valid_kinds = (KIND_AUTH, KIND_NETWORK, KIND_NOCOPYRIGHT, KIND_NOTFOUND,
                           KIND_RATELIMIT, KIND_RISK, KIND_VIP, KIND_OTHER)
            kind = explicit_kind if explicit_kind in valid_kinds else _kind_from_message(e)
            if kind == KIND_RATELIMIT:
                raise SourceError(human_err(e), KIND_RATELIMIT)
            raise SourceError(human_err(e), kind,
                              detail_kind=getattr(e, "detail_kind", "") or _detail_from_message(str(e)))
        m = dict(meta)
        m["id"] = make_key(PREFIX, raw)
        return m, url

    def download_headers(self):
        return {"Referer": "https://music.163.com/"}

    def lyric(self, sid):
        raw = str(sid)
        try:
            d = self.api._json("/api/song/lyric",
                               {"id": raw, "lv": 1, "kv": 1, "tv": -1,
                                "timestamp": int(time.time() * 1000)})
        except Exception:
            return ""
        return ((d.get("lrc") or {}).get("lyric") or "")

    def lyric_timed(self, sid):
        """逐字歌词（YRC）→ [(行首秒, 句尾秒, 文本)]；这首歌没有 / 请求失败返回 []。

        和 lyric() 同一个接口，多要 yv/ytv/yrv=1：网易云对有逐字歌词的歌返回 `yrc.lyric`
        （并非每首都有；句尾 = 最后一个字的结束时间）。注意：同首歌的 YRC 和 LRC 偶尔不是
        同一版本（整体偏移几秒、个别行文案不同），对齐 / 偏移校验在 lyrics_pregen.py 里做。
        """
        raw = str(sid)
        try:
            d = self.api._json("/api/song/lyric",
                               {"id": raw, "lv": 1, "kv": 1, "tv": -1,
                                "yv": 1, "ytv": 1, "yrv": 1,
                                "timestamp": int(time.time() * 1000)})
        except Exception:
            return []
        return parse_yrc((d.get("yrc") or {}).get("lyric") or "")

    def search(self, keyword, page=1, limit=10):
        try:
            d = self.api._json("/api/cloudsearch/pc",
                               {"s": keyword, "type": 1, "offset": (page - 1) * limit,
                                "limit": limit, "total": "true"})
        except Exception:
            try:
                d = self.api._json("/api/search/get",
                                   {"s": keyword, "type": 1, "offset": (page - 1) * limit,
                                    "limit": limit, "total": "true"})
            except Exception:
                return []
        songs = (d.get("result") or {}).get("songs") or []
        out = []
        for s in songs:
            ar = s.get("ar") or s.get("artists") or []
            out.append({
                "id": make_key(PREFIX, s.get("id")),
                "name": s.get("name", ""),
                "artists": " / ".join(a.get("name", "") for a in ar if a.get("name")),
                "duration": int(s.get("dt") or s.get("duration") or 0),
                "album": (s.get("al") or s.get("album") or {}).get("name", ""),
            })
        return out

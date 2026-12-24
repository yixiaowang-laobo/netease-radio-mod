# -*- coding: utf-8 -*-
"""多音源适配层的统一接口与异常分类。

设计目标（方案 C）：
  · 三家（网易云 / QQ 音乐 / 酷狗音乐）对外只暴露同一组方法，sync_radio.py 与 panel.py
    不再关心各家接口差异；
  · 「跳过并提示」需要一个能区分原因的异常：VIP / 无版权 / 需登录 / 风控 / 网络。
    永久不可用（vip / nocopyright / notfound）才会被写进 state["seen"]，
    风控 / 网络 / 需登录 是临时性的，不能拉黑歌曲（下次还要重试）。
  · 跨源兜底（用户 2026-12-22 明确，推翻 2026-12-18「不做跨平台找源」的旧约定）：
    当前音源永久取不到（PERMANENT_KINDS：VIP / 无版权 / 不存在）时，先告知用户，
    再只在「用户已登录的其他平台」里自动跨源兜底一次（同名 + 歌手对得上 + 时长接近）；
    没登录其他平台就停在这一步并明确告知「没有登录 XX 平台」，记进 state["cross_pending"]，
    用户登录其他平台后再次同步会再自动兜底一次，成功或失败都告知用户。
    只对永久不可用兜底；临时性错误（限流 / 网络 / 风控 / 未登录）仍在本源下次重试。

状态 key（state["tracks"] 的键）约定：
  · 网易云：保持纯数字 song id（老版本 state 零迁移）
  · QQ 音乐：`qq:<songmid>`
  · 酷狗音乐：`kg:<hash 小写>`
  这样同一个 state 文件里三家互不冲突，`seen` 也天然按源隔离。
"""

# 永久不可用（写进 seen，下次不再重试）
KIND_VIP = "vip"
KIND_NOCOPYRIGHT = "nocopyright"
KIND_NOTFOUND = "notfound"
# 临时性（不写 seen，下次重试）
KIND_AUTH = "auth"        # 未登录 / 登录失效
KIND_RISK = "risk"        # 风控 / 验证码 / SSA
KIND_NETWORK = "network"  # 网络 / 接口异常
KIND_RATELIMIT = "ratelimit"
KIND_OTHER = "other"

PERMANENT_KINDS = (KIND_VIP, KIND_NOCOPYRIGHT, KIND_NOTFOUND)

# 给玩家看的提示文案（「跳过并提示」）
KIND_LABEL = {
    KIND_VIP: "需要 VIP / 付费",
    KIND_NOCOPYRIGHT: "无版权 / 已下架",
    KIND_NOTFOUND: "歌曲不存在",
    KIND_AUTH: "未登录 / 登录失效",
    KIND_RISK: "平台风控 / 需要验证",
    KIND_NETWORK: "网络 / 接口异常",
    KIND_RATELIMIT: "请求太频繁（稍后重试）",
    KIND_OTHER: "不可播放",
}


class SourceError(Exception):
    """音源层的统一异常。kind 见上面常量；permanent 由 kind 决定。

    detail_kind（2026-12-24，可选）：同一 kind 下的细分原因，只用于结尾汇总分列展示，
    不参与 permanent 判断 / seen / 跨源兜底——现在只有 KIND_VIP 在用：
      "vip"           普通 VIP/付费限制
      "digital_album" 数字专辑 / 单独售卖（任何会员都不含）
      "trial"         只有试听片段（会员也拿不到全曲）
    读不到就当 "vip"。
    """

    def __init__(self, message="", kind=KIND_OTHER, detail_kind=""):
        super().__init__(message)
        self.kind = kind
        self.detail_kind = detail_kind or ("vip" if kind == KIND_VIP else "")

    @property
    def permanent(self):
        return self.kind in PERMANENT_KINDS

    def __str__(self):
        return super().__str__()


def err_kind(e):
    """从任意异常里取 kind（非 SourceError 一律按 other 处理）。"""
    return getattr(e, "kind", KIND_OTHER) if isinstance(e, SourceError) else KIND_OTHER


class Source:
    """三家共用的接口约定（子类实现）。"""

    id = ""            # "netease" / "qq" / "kugou"
    name = ""          # 展示名
    default_quality = "exhigh"

    # ---- 登录 ----
    def login_qr(self):
        """生成登录二维码：返回 {"key":..., "image": <PNG bytes>, "url": <扫码/授权链接>}。"""
        raise NotImplementedError

    def login_poll(self, key):
        """轮询扫码状态：返回 {"status": waiting|scanned|expired|success|error,
        "message":..., "account": {..}|None, "auth": {..}|None}。"""
        raise NotImplementedError

    def fetch_account(self):
        """校验当前登录态并返回 {"uid","nickname","vip","vip_label"}；未登录/失效返回 None。"""
        raise NotImplementedError

    # ---- 歌单 ----
    def user_playlists(self, uid):
        """返回 [{"id","name","count","kind"}]；kind: fav / created / collected。"""
        raise NotImplementedError

    def playlist_info(self, pid):
        """返回 {"id","name","count","ids":[...]}；ids 是状态 key 用的 id。"""
        raise NotImplementedError

    def fav_ids(self):
        """「我喜欢的音乐」歌曲 id 列表（需要登录）。"""
        raise NotImplementedError

    def daily_ids(self):
        """每日推荐 id 列表；该平台没有就返回 []。"""
        return []

    def playlist_songs(self, pid):
        """歌单内歌曲（面板预览用）：[{"id","name","artists"}]，只给歌名/歌手，不取流。

        pid 支持 "fav"（我喜欢的音乐）/ "daily"（每日推荐）/ 歌单 id。
        默认实现 = playlist_info + prefetch_metas + song_meta 兜底；
        QQ / 酷狗有能一次拿到歌名歌手的批量接口，各自覆写（更快、少请求）。
        单首元数据取不到时保留占位（name 为空），不让整张歌单预览失败。
        """
        pid = str(pid or "").strip()
        if pid == "fav":
            ids = self.fav_ids()
        elif pid == "daily":
            ids = self.daily_ids()
        else:
            ids = self.playlist_info(pid).get("ids") or []
        ids = [str(i) for i in ids]
        try:
            self.prefetch_metas(ids)
        except Exception:
            pass
        out = []
        for sid in ids:
            try:
                m = self.song_meta(sid) or {}
                out.append({"id": sid, "name": m.get("name", "") or "", "artists": m.get("artists", "") or ""})
            except Exception:
                out.append({"id": sid, "name": "", "artists": ""})
        return out

    # ---- 歌曲 ----
    def prefetch_metas(self, ids, chunk=60):
        """批量预取元数据到缓存（不支持的平台可以 no-op）。"""
        return 0

    def song_meta(self, sid):
        """{"id","name","artists","duration","album","pic","fee"}（id 为状态 key 用 id）。"""
        raise NotImplementedError

    def song_url(self, sid, quality=None, play_trial=False):
        """返回 (meta, url)；不可播抛 SourceError(kind=...)。"""
        raise NotImplementedError

    def download_headers(self):
        """下载音频时需要的额外请求头（Referer / UA 等）。"""
        return {}

    def lyric(self, sid):
        """按 id 取 LRC 文本；取不到返回 ""。"""
        return ""

    def lyric_timed(self, sid):
        """逐字歌词 → [(行首秒, 句尾秒, 文本)]；没有逐字歌词 / 取不到返回 []（默认没有）。

        有逐字歌词的平台：网易云（YRC，`netease.py::lyric_timed`）、酷狗（KRC，
        `kugou.py::lyric_timed`，和 LRC 同一候选）。QQ 音乐没有可取的逐字歌词（QRC 拿不到）。
        给 lyrics_pregen.py 补每行的「句尾秒」，卡拉 OK 粉条扫到句尾就停（换气时不继续滚）。
        """
        return []

    def search(self, keyword, page=1, limit=10):
        """搜索歌曲：[{"id","name","artists","duration","album"}]。"""
        return []


def strip_prefix(sid, prefix):
    """去掉 `qq:` / `kg:` 前缀（id 本身就是 key 时容错）。"""
    s = str(sid or "")
    if s.lower().startswith(prefix.lower()):
        return s[len(prefix):]
    return s


def make_key(prefix, raw_id):
    """统一生成状态 key；网易云前缀为空（保持纯数字）。"""
    raw = str(raw_id)
    if not prefix:
        return raw
    if raw.lower().startswith(prefix.lower()):
        return raw
    return prefix + raw

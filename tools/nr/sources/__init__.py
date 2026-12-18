# -*- coding: utf-8 -*-
"""多音源适配层入口：按 provider 创建对应音源实例。

provider 取值：
  · "netease" 网易云音乐（默认，兼容老配置）
  · "qq"      QQ 音乐
  · "kugou"   酷狗音乐

用法：
    from nr.sources import get_source, provider_name
    src = get_source("qq", cookie="...")
    meta, url = src.song_url("qq:0039MnYb0qxYhV")
"""
from .base import (  # noqa: F401
    KIND_AUTH, KIND_LABEL, KIND_NETWORK, KIND_NOCOPYRIGHT, KIND_NOTFOUND,
    KIND_OTHER, KIND_RATELIMIT, KIND_RISK, KIND_VIP, PERMANENT_KINDS,
    Source, SourceError, err_kind, make_key, strip_prefix,
)

PROVIDERS = ("netease", "qq", "kugou")
DEFAULT_PROVIDER = "netease"

# provider -> (展示名, 状态 key 前缀, 主页/登录入口)
PROVIDER_META = {
    "netease": {"name": "网易云音乐", "prefix": "", "login": "网易云音乐 App 扫码"},
    "qq": {"name": "QQ 音乐", "prefix": "qq:", "login": "QQ 手机版扫码"},
    "kugou": {"name": "酷狗音乐", "prefix": "kg:", "login": "酷狗音乐 App 扫码"},
}


# 各种写法 → 规范 provider（小写比较）。normalize_provider 与 is_valid_provider 共用一份，
# 避免「不认识的值静默变成 netease」和「中文别名不被认」两套逻辑漂移。
_ALIASES = {
    "netease": "netease", "neteasemusic": "netease", "网易": "netease", "网易云": "netease",
    "网易云音乐": "netease", "163": "netease", "ncm": "netease",
    "qq": "qq", "qqmusic": "qq", "qq音乐": "qq", "qq 音乐": "qq", "qq_music": "qq",
    "kugou": "kugou", "kg": "kugou", "酷狗": "kugou", "酷狗音乐": "kugou",
}


def normalize_provider(name):
    """把各种写法（None / 空 / 中文 / 大小写）归一到 PROVIDERS 里的值；不认识返回默认。"""
    s = str(name or "").strip().lower()
    if not s:
        return DEFAULT_PROVIDER
    return _ALIASES.get(s, DEFAULT_PROVIDER)


def is_valid_provider(name):
    """name 是不是一个能认出来的音源写法（用于 --provider 校验：不认识就报错，别静默回默认）。"""
    return str(name or "").strip().lower() in _ALIASES


def provider_name(provider):
    return PROVIDER_META.get(normalize_provider(provider), PROVIDER_META["netease"])["name"]


def provider_prefix(provider):
    return PROVIDER_META.get(normalize_provider(provider), PROVIDER_META["netease"])["prefix"]


def get_source(provider, cookie=""):
    """创建音源实例（cookie 可选；不传则未登录）。"""
    p = normalize_provider(provider)
    if p == "qq":
        from .qq import QQSource
        return QQSource(cookie or "")
    if p == "kugou":
        from .kugou import KugouSource
        return KugouSource(cookie or "")
    from .netease import NetEaseSource
    return NetEaseSource(cookie or "")


def open_source(provider):
    """按 accounts 里存的登录态创建音源（延迟 import 避免循环依赖）。"""
    p = normalize_provider(provider)
    cookie = ""
    try:
        from ..accounts import get_cookie
        cookie = get_cookie(p) or ""
    except Exception:
        cookie = ""
    return get_source(p, cookie)


__all__ = [
    "PROVIDERS", "DEFAULT_PROVIDER", "PROVIDER_META",
    "normalize_provider", "is_valid_provider", "provider_name", "provider_prefix",
    "get_source", "open_source",
    "Source", "SourceError", "err_kind", "make_key", "strip_prefix",
    "KIND_VIP", "KIND_NOCOPYRIGHT", "KIND_NOTFOUND", "KIND_AUTH", "KIND_RISK",
    "KIND_NETWORK", "KIND_RATELIMIT", "KIND_OTHER", "PERMANENT_KINDS", "KIND_LABEL",
]

# -*- coding: utf-8 -*-
"""把异常翻译成玩家能看懂的一句话。

所有面向玩家的提示（面板 toast、任务输出、导出日志、日志弹窗空态、
同步/歌词/安装脚本的兜底提示、音源登录报错）都走这里：
不把原始异常用 %r / repr 丢给玩家，也不暴露 FileNotFoundError 这类英文类名。

纯标准库、不 import requests（CI 最小环境也能跑），兼容 Python 3.8+。
"""

import errno
import re
import socket
import ssl

DEFAULT_TEXT = "操作没成功，请重试一次"

# 字符串里出现这些英文片段时，按对应原因翻译（有些异常被包了一层，只剩文字）
_ERR_PREFIX = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception|Exit|Interrupt)\s*:\s*")
_ERRNO_PREFIX = re.compile(r"^\[Errno -?\d+\]\s*")
_SPACES = re.compile(r"\s+")

_TEXT_NOT_FOUND = "没找到文件（可能还没生成，或者已经被移走了）"
_TEXT_PERM = "文件被占用或没有权限，关掉占用它的程序后再试"
_TEXT_DISK_FULL = "磁盘空间满了，先清理磁盘再试"
_TEXT_TIMEOUT = "网络超时了，检查网络或代理后重试"
_TEXT_NETWORK = "连不上网络，检查网络后重试"
_TEXT_SSL = "连不上服务器（安全连接失败），检查网络或代理后重试"
_TEXT_PROXY = "代理连接失败，检查代理设置后再试"
_TEXT_IMPORT = "缺少 Python 依赖，请到面板「工具」页点「一键安装 / 更新」补装"


def _classes(e):
    """异常类的所有祖先类名（不 import 第三方库也能认出 requests 的异常）。"""
    try:
        return set(c.__name__ for c in type(e).__mro__)
    except Exception:
        return set()


def _one_line(text, limit=120):
    """压成一行并截断，去掉英文异常前缀，绝不带换行/traceback。"""
    try:
        s = "%s" % (text,)
    except Exception:
        return ""
    s = _ERR_PREFIX.sub("", s.strip())
    s = _ERRNO_PREFIX.sub("", s).strip()
    s = _SPACES.sub(" ", s).strip()
    if len(s) > limit:
        s = s[: max(1, limit - 1)].rstrip() + "…"
    return s


def _http_text(code):
    if code == 404:
        return "没找到对应的内容（HTTP 404）：可能还没发布，或者链接已经失效"
    if code in (401, 407):
        return "登录状态失效了（HTTP %d），重新登录后再试" % code
    if code in (403, 429):
        return "服务器暂时限制了访问（HTTP %d），稍后再试" % code
    if 500 <= code <= 599:
        return "服务器暂时出错了（HTTP %d），稍后再试" % code
    return "服务器返回了错误（HTTP %d），稍后再试" % code


def _winerror(e):
    try:
        return int(getattr(e, "winerror", 0) or 0)
    except Exception:
        return 0


def _errno(e):
    try:
        return int(getattr(e, "errno", 0) or 0)
    except Exception:
        return 0


def is_missing(e):
    """是不是「文件/目录不存在」这一类（FileNotFoundError / errno 2 / WinError 2、3）。"""
    try:
        if isinstance(e, FileNotFoundError):
            return True
        if isinstance(e, NotADirectoryError):
            return False
        if _errno(e) == errno.ENOENT:
            return True
        if _winerror(e) in (2, 3):
            return True
        s = ("%s" % (e,)).lower()
        return "no such file or directory" in s or "cannot find the file" in s
    except Exception:
        return False


def human_err(e, default=DEFAULT_TEXT):
    """把异常（或一段错误文字）变成一句玩家看得懂的中文。

    - 永远返回非空字符串，绝不抛异常，绝不包含 %r / repr / traceback；
    - 认得出的原因给固定人话，认不出的用原文（压成一行、截断 120 字）；
    - 原文为空时返回 default。
    """
    if e is None:
        return default
    if isinstance(e, str):
        raw = e.strip()
        if not raw:
            return default
    else:
        try:
            raw = ("%s" % (e,)).strip()
        except Exception:
            raw = ""
    low = raw.lower()
    names = _classes(e) if not isinstance(e, str) else set()
    we = _winerror(e)
    en = _errno(e)

    # 1) HTTP 状态（urllib.error.HTTPError 这类带 code 属性的异常）
    if not isinstance(e, str) and "HTTPError" in names:
        try:
            code = int(getattr(e, "code", 0) or 0)
        except Exception:
            code = 0
        if code >= 400:
            return _http_text(code)

    # 2) 依赖缺失
    if "ModuleNotFoundError" in names or "ImportError" in names or "no module named" in low:
        return _TEXT_IMPORT

    # 3) 超时（先于通用 OSError / 网络判断）
    if (
        "TimeoutError" in names
        or "Timeout" in names
        or "ReadTimeout" in names
        or "ConnectTimeout" in names
        or isinstance(e, socket.timeout)
        or we in (10060, 10061, 10065)
        or en == errno.ETIMEDOUT
        or "timed out" in low
        or "timeout" in low
    ):
        return _TEXT_TIMEOUT

    # 4) 文件不存在
    if is_missing(e) or "NoSuchFile" in names:
        return _TEXT_NOT_FOUND

    # 5) 权限 / 文件被占用
    if (
        "PermissionError" in names
        or isinstance(e, PermissionError)
        or we in (5, 32, 33)
        or en in (errno.EACCES, errno.EPERM, errno.EBUSY, errno.EROFS)
        or "permission denied" in low
        or "access is denied" in low
        or "being used by another process" in low
    ):
        return _TEXT_PERM

    # 6) 磁盘满
    if (
        we == 112
        or en == errno.ENOSPC
        or "no space left on device" in low
        or "disk full" in low
        or "not enough space" in low
    ):
        return _TEXT_DISK_FULL

    # 7) 代理 / SSL
    if "ProxyError" in names:
        return _TEXT_PROXY
    if "SSLError" in names or isinstance(e, ssl.SSLError) or "certificate verify failed" in low or "ssl:" in low:
        return _TEXT_SSL

    # 8) 连接不上
    if (
        "ConnectionError" in names
        or isinstance(e, ConnectionError)
        or isinstance(e, socket.gaierror)
        or we in (10051, 10054, 11001)
        or en in (errno.ECONNREFUSED, errno.ECONNRESET, errno.EHOSTUNREACH, errno.ENETUNREACH, errno.EPIPE)
        or "connection refused" in low
        or "connection reset" in low
        or "connection aborted" in low
        or "max retries exceeded" in low
        or "getaddrinfo failed" in low
        or "name or service not known" in low
        or "remote end closed connection" in low
        or "failed to establish a new connection" in low
    ):
        return _TEXT_NETWORK

    # 9) 兜底：只给压平后的原文，空则用 default
    s = _one_line(raw)
    return s if s else default


# 语义化别名（供不同模块按习惯调用）
friendly_exc = human_err
friendly = human_err

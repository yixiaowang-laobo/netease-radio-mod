# -*- coding: utf-8 -*-
"""自动更新（v2.3 起，v2.5 起增量更新 + 断点续传）：
检查 GitHub Releases 上的 update.json → 优先只下差异文件（增量包）→ 校验 → 安全覆盖安装。

增量更新原理（v2.5）：
  · update.json 比旧版多两个字段：
      files —— {包内相对路径: [sha256, 原始大小, zip 内压缩大小]}，覆盖包里全部文件（含 SHA256SUMS.txt）
      patch —— 增量包 {url, sha256, size}（或 None）。增量包里放的是「每个小于阈值的小文件 + 包内 SHA256SUMS」，
               平铺相对路径（不带顶层目录），不带任何需要对比历史版本才能算出来的差分补丁。
  · 更新器先拿本地文件 sha256 和 files 对比，列出真正要换的文件 needed；
    若 needed 全部都在增量包里（本地版本落后很多、缺了增量包没收的大文件就会不满足）→ 只下增量包（1~3 MB），
    从里面抽出 needed 的文件逐个校验 sha256/size 后写入；缺任何一个文件 / 校验不过 → 抛 UpdateError，由调用方
    回退到完整 zip（30+ MB）走原来的 verify_zip + extract_zip + install_tree 流程。
  · 旧清单没有 files / patch 字段时自动退回完整 zip 下载，完全向后兼容。

安全要求（公开仓库前审计 🔴4 / SECURITY.md，增量更新同样适用）：
  · 清单和安装包只从 HTTPS 的 GitHub 官方域名取（域名白名单，重定向也校验）
  · 清单字段严格校验：版本号 ^\\d+\\.\\d+(\\.\\d+)?$、只接受比当前更高的版本；files 路径逐个做安全校验
  · 完整 zip 双重校验：清单里的 sha256 + 包内 SHA256SUMS.txt 逐条校验；
    增量 zip 外层校验 sha256，抽出的每个文件再按清单里的 sha256 + 大小逐个校验，不通过就不安装
  · 解压防路径穿越（zip slip）：拒绝绝对路径 / 盘符 / .. / 符号链接 / 重复条目
  · 覆盖只写包内列出的文件；隐私 / 本机文件（config.json 等）永不覆盖；
    %APPDATA%\\NetEaseRadio（账号 / 设置）和 runner 里的歌曲 / 歌词 / 状态完全不动
  · 覆盖前把将被替换的文件备份到 backup_dir，中途失败自动回滚（增量与完整包共用 install_tree）
  · 任何失败都转成人话（不把堆栈丢给玩家）
"""
import hashlib
import http.client
import json
import os
import re
import shutil
import socket
import time
import urllib.error
import urllib.request
import zipfile
from urllib.parse import urlparse

from .upgrade import is_newer, version_key  # noqa: F401  (version_key 供调用方/测试复用)

MANIFEST_URL = "https://github.com/yixiaowang-laobo/netease-radio-mod/releases/latest/download/update.json"
RELEASE_PAGE = "https://github.com/yixiaowang-laobo/netease-radio-mod/releases/latest"
# 兜底通道：github.com 连不上时改走 api.github.com 取最新 Release 的资产（国内网络常见）
API_RELEASE_URL = "https://api.github.com/repos/yixiaowang-laobo/netease-radio-mod/releases/latest"
# 只允许 GitHub 官方域名（release 资产会 302 到 objects.githubusercontent.com）
ALLOWED_HOSTS = frozenset({
    "github.com",
    "api.github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
})
MAX_MANIFEST_BYTES = 256 * 1024
MAX_ZIP_BYTES = 600 * 1024 * 1024
MAX_MANIFEST_FILES = 5000
VERSION_RE = re.compile(r"^\d+\.\d+(\.\d+)?$")
SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
SUMS_NAME = "SHA256SUMS.txt"
RETRY_PAUSE = 0.4   # 下载重试间隔基数（秒）；测试里可设 0 加速

# 增量包的体积阈值：压缩后不超过这个大小的文件统统放进增量包（详见 build_patch_zip）
PATCH_SMALL_COMP_BYTES = 256 * 1024

# 永不覆盖的隐私 / 本机文件（与 check_repo / make_clean_pkg / make_release 的名单保持同一组 10 个名字）
PROTECT_NAMES = frozenset({
    "config.json", "accounts.json", "runner_paths.json", "sync_state.json",
    "lyrics_cache.json", "sync_radio.log", "launcher_path.txt", "radio_state.json",
    "radio_prefs.json", "panel_ui.json",
})


class UpdateError(Exception):
    """更新失败（消息已经是给玩家看的人话）。"""


class _RetryableUpdate(UpdateError):
    """下载过程中「重试一次可能就好」的错误（不完整 / 校验失败等），调用方按次数重试。"""


def _is_rate_limited(e):
    """是不是「匿名访问次数用完」：GitHub 对匿名请求按出口 IP 每小时限 60 次，打满返回 403（带限额头）。"""
    if not isinstance(e, urllib.error.HTTPError):
        return False
    if e.code == 429:
        return True
    if e.code != 403:
        return False
    hdrs = getattr(e, "headers", None) or {}
    try:
        if str(hdrs.get("X-RateLimit-Remaining", "")).strip() == "0":
            return True
    except Exception:
        pass
    fp = getattr(e, "fp", None)
    if fp is not None:
        try:
            raw = e.read(8192) or b""
            txt = raw.decode("utf-8", "replace").lower()
            return "rate limit" in txt or "api rate limit exceeded" in txt
        except Exception:
            return False
    return False


def _friendly(e):
    """异常 → 人话。"""
    if isinstance(e, UpdateError):
        return str(e)
    if isinstance(e, urllib.error.HTTPError):
        if e.code == 404:
            return "还没找到更新文件（HTTP 404）：可能这个版本还没发布，或仓库还没公开"
        if _is_rate_limited(e):
            return ("GitHub 的匿名查询次数暂时用完了（HTTP %d，每个网络出口每小时限 60 次），"
                    "等十几分钟再试；急着更新可以到 GitHub 发布页手动下载" % e.code)
        if e.code in (403, 429):
            return "GitHub 暂时限制了访问（HTTP %d），稍后再试" % e.code
        return "GitHub 返回错误（HTTP %d），稍后再试" % e.code
    if isinstance(e, urllib.error.URLError):
        reason = getattr(e, "reason", None)
        if "timed out" in str(reason).lower() or isinstance(reason, TimeoutError):
            return "连 GitHub 超时了（检查网络或代理后再试）"
        return "连不上 GitHub（检查网络或代理后再试）"
    if isinstance(e, TimeoutError) or isinstance(e, socket.timeout) or "timed out" in str(e).lower():
        return "连 GitHub 超时了（检查网络或代理后再试）"
    if isinstance(e, (http.client.HTTPException, ConnectionError)):
        return "下载中途断开了（网络不太稳），点「重试」会从上次下到的地方接着下"
    if isinstance(e, OSError) and getattr(e, "errno", None) == 28:
        return "磁盘空间不足，更新已取消"
    s = str(e).strip()
    return "更新失败：%s" % (s[:160] or e.__class__.__name__)


def _check_url(url, what="更新地址"):
    """只放行 https + GitHub 官方域名。"""
    u = urlparse(str(url or "").strip())
    if u.scheme != "https":
        raise UpdateError("%s不是 HTTPS，已拒绝" % what)
    host = (u.hostname or "").lower()
    if host not in ALLOWED_HOSTS:
        raise UpdateError("%s不是 GitHub 官方域名（%s），已拒绝" % (what, host or "?"))
    return u.geturl()


class _CheckedRedirect(urllib.request.HTTPRedirectHandler):
    """跟随重定向之前先校验新地址（防止被 302 到别的站）。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_url(newurl, "跳转地址")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _default_opener():
    return urllib.request.build_opener(_CheckedRedirect())


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _parse_files_index(raw):
    """清单 files：{包内相对路径: [sha256, size, csize]}。没有该字段 → {}（老清单，走完整包）。"""
    if raw is None:
        return {}
    if not isinstance(raw, dict) or len(raw) > MAX_MANIFEST_FILES:
        raise UpdateError("更新清单里的文件清单格式不对，已拒绝")
    out = {}
    for k, v in raw.items():
        if not isinstance(k, str):
            raise UpdateError("更新清单里有非字符串的文件路径，已拒绝")
        rel = _safe_member(k)
        if rel is None or rel != k.replace("\\", "/") or rel != k:
            raise UpdateError("更新清单里的文件路径不安全（%r），已拒绝" % (k[:60],))
        parts = rel.split("/")
        if any(p in ("", ".", "..") or p.rstrip(". ") != p for p in parts):
            raise UpdateError("更新清单里的文件路径不规范（%r），已拒绝" % (k[:60],))
        if not isinstance(v, (list, tuple)) or len(v) != 3:
            raise UpdateError("更新清单里的文件条目不对（%s），已拒绝" % rel)
        sha = str(v[0] or "").strip().lower()
        if not SHA256_RE.match(sha):
            raise UpdateError("更新清单里 %s 的 SHA256 不合法" % rel)
        size, csize = v[1], v[2]
        if not _is_int(size) or not _is_int(csize) or size < 0 or csize < 0:
            raise UpdateError("更新清单里 %s 的大小不对" % rel)
        if size > MAX_ZIP_BYTES or csize > MAX_ZIP_BYTES:
            raise UpdateError("更新清单里 %s 太大，已拒绝" % rel)
        out[rel] = (sha, size, csize)
    return out


def _parse_patch(raw, files):
    """清单 patch：增量包 {url, sha256, size}；没有返回 None。有 patch 必须有 files。"""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise UpdateError("更新清单里的增量包信息不对，已拒绝")
    if not files:
        raise UpdateError("更新清单里有增量包但没有文件清单，已拒绝")
    url = _check_url(raw.get("url"), "增量包地址")
    sha = str(raw.get("sha256") or "").strip().lower()
    if not SHA256_RE.match(sha):
        raise UpdateError("更新清单里增量包的 SHA256 不合法")
    size = raw.get("size")
    if not _is_int(size) or size <= 0 or size > MAX_ZIP_BYTES:
        raise UpdateError("更新清单里增量包的大小不合法")
    return {"url": url, "sha256": sha, "size": size}


def parse_manifest(raw, current):
    """校验 update.json 内容并和当前版本比较；不合法直接抛 UpdateError。

    向后兼容：v2.4 及更早的清单没有 files / patch → 解析后 files={} / patch=None，
    面板自动走完整 zip 下载。有 files / patch 的清单严格校验，坏数据直接拒绝（不悄悄忽略）。
    """
    if not isinstance(raw, dict):
        raise UpdateError("更新清单格式不对（不是对象）")
    ver = str(raw.get("version") or "").strip()
    if not VERSION_RE.match(ver):
        raise UpdateError("更新清单里的版本号不合法（%r）" % (ver[:20],))
    cur = str(current or "").strip()
    if not VERSION_RE.match(cur):
        # 读不到当前版本就不升级（宁可不更新，也不乱装）
        raise UpdateError("读不到当前版本号，已取消更新检查")
    zip_url = _check_url(raw.get("zip_url"), "安装包地址")
    sha = str(raw.get("sha256") or "").strip().lower()
    if not SHA256_RE.match(sha):
        raise UpdateError("更新清单里的 SHA256 不合法")
    try:
        size = int(raw.get("size") or 0)
    except Exception:
        size = 0
    if size <= 0 or size > MAX_ZIP_BYTES:
        raise UpdateError("更新清单里的安装包大小不合法")
    page = str(raw.get("page_url") or RELEASE_PAGE).strip()
    try:
        _check_url(page, "发布页地址")
    except UpdateError:
        page = RELEASE_PAGE
    files = _parse_files_index(raw.get("files"))
    patch = _parse_patch(raw.get("patch"), files)
    return {
        "version": ver,
        "zip_url": zip_url,
        "sha256": sha,
        "size": size,
        "size_mb": round(size / 1048576.0, 1),
        "notes": str(raw.get("notes") or "").strip()[:4000],
        "published_at": str(raw.get("published_at") or "")[:40],
        "page_url": page,
        "files": files,
        "patch": patch,
        "file_count": len(files),
        "patch_size_mb": round(patch["size"] / 1048576.0, 1) if patch else 0.0,
        "current": cur,
        "newer": is_newer(ver, cur),
    }


def _is_net_down(e):
    """是不是「连不上 / 超时」这类换条通道就可能好的错。

    4xx 业务错误一般不兜底；但匿名限额用完的 403 / 429（rate limit）也换条通道再试一次，
    实在不行才把人话错误交给玩家。
    """
    if isinstance(e, urllib.error.HTTPError):
        return _is_rate_limited(e) or e.code >= 500 or e.code == 429
    if isinstance(e, http.client.HTTPException):
        return True
    return isinstance(e, (urllib.error.URLError, TimeoutError, socket.timeout, ConnectionError, OSError))


def _api_latest_release(op, timeout):
    """用 GitHub REST API 取最新 Release（api.github.com 比 github.com 稳定）。"""
    req = urllib.request.Request(API_RELEASE_URL, headers={
        "User-Agent": "NetEaseRadio-Updater",
        "Accept": "application/vnd.github+json",
    })
    with op.open(req, timeout=timeout) as r:
        data = r.read(MAX_MANIFEST_BYTES * 8 + 1)
    if len(data) > MAX_MANIFEST_BYTES * 8:
        raise UpdateError("GitHub 接口返回过大，已拒绝")
    try:
        rel = json.loads(data.decode("utf-8-sig"))
    except Exception:
        raise UpdateError("GitHub 接口返回格式不对")
    if not isinstance(rel, dict) or not isinstance(rel.get("assets"), list):
        raise UpdateError("GitHub 接口返回格式不对")
    return rel


def _api_asset(rel, name):
    """从 Release 资产里按文件名找资产（可能没有）。"""
    for a in rel.get("assets") or []:
        if isinstance(a, dict) and str(a.get("name") or "") == name:
            url = _check_url(a.get("url"), "资产地址")
            return url
    return ""


def _api_asset_bytes(op, url, timeout, limit):
    """按资产的 API 地址取内容（Accept: application/octet-stream 会 302 到 release-assets）。"""
    req = urllib.request.Request(url, headers={
        "User-Agent": "NetEaseRadio-Updater",
        "Accept": "application/octet-stream",
    })
    with op.open(req, timeout=timeout) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise UpdateError("下载内容太大，已拒绝")
    return data


def _fetch_manifest_via_api(op, timeout):
    """兜底：从 API 的最新 Release 里取 update.json，返回解析后的清单对象。"""
    rel = _api_latest_release(op, timeout)
    asset_url = _api_asset(rel, "update.json")
    if not asset_url:
        raise UpdateError("最新 Release 里没有 update.json")
    data = _api_asset_bytes(op, asset_url, timeout, MAX_MANIFEST_BYTES)
    try:
        raw = json.loads(data.decode("utf-8-sig"))
    except Exception:
        raise UpdateError("更新清单格式不对（不是有效 JSON）")
    return raw


def check_update(current, opener=None, timeout=8):
    """请求更新清单并比较版本。github.com 连不上时自动改走 api.github.com 兜底。"""
    raw = None
    primary_err = None
    try:
        op = opener or _default_opener()
        try:
            req = urllib.request.Request(MANIFEST_URL, headers={
                "User-Agent": "NetEaseRadio-Updater/%s" % (current or "?"),
                "Accept": "application/json",
            })
            # 主通道最多等 5 秒：github.com 在国内经常卡住，超时就尽快换 API 兜底
            with op.open(req, timeout=min(float(timeout or 8), 5.0)) as r:
                data = r.read(MAX_MANIFEST_BYTES + 1)
            if len(data) > MAX_MANIFEST_BYTES:
                raise UpdateError("更新清单太大，已拒绝")
            try:
                raw = json.loads(data.decode("utf-8-sig"))
            except Exception:
                raise UpdateError("更新清单格式不对（不是有效 JSON）")
        except Exception as e1:
            primary_err = e1
            if not _is_net_down(e1):
                raise
            # github.com 连不上 → 用 api.github.com 再试一次（仍是 GitHub 官方域名）
            raw = _fetch_manifest_via_api(op, max(float(timeout or 8), 10))
        out = parse_manifest(raw, current)
        out["ok"] = True
        return out
    except Exception as e:
        # 主通道超时、API 兜底又撞上匿名限额时，优先把「限额用完」这个真正原因告诉玩家
        if isinstance(e, urllib.error.HTTPError) and _is_rate_limited(e):
            err = e
        else:
            err = primary_err if primary_err is not None and not isinstance(e, UpdateError) else e
        return {"ok": False, "error": _friendly(err), "current": current}


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _remove_file(path):
    try:
        if os.path.isfile(path):
            os.remove(path)
    except Exception:
        pass


def _resp_status(r):
    st = getattr(r, "status", None)
    if st is None and hasattr(r, "getcode"):
        try:
            st = r.getcode()
        except Exception:
            st = None
    try:
        return int(st)
    except Exception:
        return 0


def _header(r, name):
    hdrs = getattr(r, "headers", None) or {}
    try:
        return str(hdrs.get(name, "") or "")
    except Exception:
        return ""


def _download_once(op, url, accept, dest_path, expect_sha256, expect_size, timeout, progress):
    """下载一次到 dest_path 旁边的 .part 文件（可断点续传）+ 大小/SHA256 校验。

    · 已有 .part 时先发 Range: bytes=<已下载字节数>- 请求接着下（服务器回 206 才追加；
      服务器忽略 Range 回 200 就从头重写，避免把两段数据拼在一起）
    · 没下完（长度不够）或 SHA 对不上时抛 _RetryableUpdate，由 download_zip 决定重试或换通道；
      长度不够时保留 .part 供下一次续传，SHA 不对则删掉 .part 从头重下
    · 全部通过才原子改名为 dest_path，并删除 .part
    """
    part = dest_path + ".part"
    start = os.path.getsize(part) if os.path.isfile(part) else 0
    if expect_size and start >= int(expect_size):
        _remove_file(part)
        start = 0
    headers = {"User-Agent": "NetEaseRadio-Updater", "Accept-Encoding": "identity"}
    if accept:
        headers["Accept"] = accept
    if start > 0:
        headers["Range"] = "bytes=%d-" % start
    req = urllib.request.Request(url, headers=headers)
    status = 0
    crange = ""
    written = start
    mode = "wb"
    if start > 0:
        # 先开连接拿到状态码再决定 append 还是重写
        r = op.open(req, timeout=timeout)
        status = _resp_status(r)
        crange = _header(r, "Content-Range")
        ok_resume = (status == 206)
        if ok_resume and crange:
            m = re.match(r"bytes\s+(\d+)-", crange.strip().lower())
            if m and int(m.group(1)) != start:
                ok_resume = False
        if ok_resume:
            mode = "ab"
        else:
            start = 0
            written = 0
        resp_cm = r
    else:
        resp_cm = op.open(req, timeout=timeout)
        status = _resp_status(resp_cm)
        crange = _header(resp_cm, "Content-Range")

    try:
        with resp_cm as r, open(part, mode) as f:
            while True:
                chunk = r.read(64 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                if written > MAX_ZIP_BYTES:
                    raise UpdateError("安装包太大（超过 %d MB），已中止" % (MAX_ZIP_BYTES // 1048576))
                f.write(chunk)
                if progress:
                    try:
                        progress(written, expect_size)
                    except Exception:
                        pass
    except Exception:
        # 网络中断：已写入 .part 的部分留着，下次从这个位置接着下
        raise

    if expect_size and written != int(expect_size):
        if written > int(expect_size):
            _remove_file(part)
        raise _RetryableUpdate("安装包没下载完整（应为 %d 字节，实际 %d 字节），请重试"
                               % (int(expect_size), written))
    # 分块读进了 .part，统一按文件字节算哈希（断点续传场景也能保证整文件校验）
    h = hashlib.sha256()
    with open(part, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    if h.hexdigest() != expect_sha256:
        _remove_file(part)
        raise _RetryableUpdate("安装包校验失败（SHA256 对不上），已删除，请重试")
    os.replace(part, dest_path)
    return dest_path


def _should_retry(e):
    if isinstance(e, _RetryableUpdate):
        return True
    if isinstance(e, urllib.error.HTTPError):
        return _is_net_down(e)
    if isinstance(e, UpdateError):
        return False   # 域名/参数/超大包等主动拒绝不重试
    if isinstance(e, OSError) and getattr(e, "errno", None) == 28:
        return False   # 磁盘满重试没用
    return _is_net_down(e)


def _download_with_retries(op, url, accept, dest_path, expect_sha256, expect_size, timeout, progress, tries):
    last = None
    for i in range(max(1, tries)):
        try:
            return _download_once(op, url, accept, dest_path, expect_sha256, expect_size, timeout, progress)
        except Exception as e:
            last = e
            if not _should_retry(e) or i == max(1, tries) - 1:
                raise
            pause = min(RETRY_PAUSE * (i + 1), 3.0)
            if pause > 0:
                time.sleep(pause)
    raise last


def download_zip(url, dest_path, expect_sha256, expect_size=0, opener=None, timeout=30, progress=None, tries=3):
    """下载安装包并校验大小 + SHA256：断点续传 + 自动重试；主站下不动时走 api.github.com 资产地址兜底。

    网络中断 / 超时等重试耗尽后保留 .part（下次调用接着续传）；SHA 不符或超长的坏数据由
    _download_once 立即删掉重下，不会把坏数据续传成完整包。dest_path 仅在完整校验通过后才原子改名。
    """
    url = _check_url(url, "安装包地址")
    expect_sha256 = str(expect_sha256 or "").strip().lower()
    if not SHA256_RE.match(expect_sha256):
        raise UpdateError("安装包的 SHA256 不合法，已取消")
    op = opener or _default_opener()
    tries = max(1, int(tries or 1))
    timeout = float(timeout or 30)
    try:
        try:
            return _download_with_retries(op, url, "", dest_path, expect_sha256, expect_size, timeout, progress, tries)
        except Exception as e1:
            if not _is_net_down(e1):
                raise
            # 主通道断/超时 → 走 API 找同名资产，从 release-assets 重新下（校验不变）
            try:
                name = os.path.basename(urlparse(url).path)
                rel = _api_latest_release(op, max(timeout, 10))
                asset_url = _api_asset(rel, name)
            except Exception as ea:
                # API 兜底自身挂了（常见是匿名限额用完）：直接报 API 这个更能说明问题的错
                if isinstance(ea, urllib.error.HTTPError) or isinstance(ea, UpdateError):
                    raise ea
                raise e1
            if not asset_url:
                raise e1
            # 换通道后从头下（不同 CDN 文件内容一致，但避免半截数据拼接的边界情况）
            _remove_file(dest_path + ".part")
            return _download_with_retries(op, asset_url, "application/octet-stream", dest_path,
                                          expect_sha256, expect_size, max(timeout, 10), progress, tries)
    except Exception as e:
        _remove_file(dest_path)
        # 保留 .part 供下一次 download_zip 调用继续断点续传（SHA 不符 / 超长的 .part 已在 _download_once 删除）
        if isinstance(e, UpdateError):
            raise
        raise UpdateError(_friendly(e))


def _safe_member(name):
    """zip 条目名 → 安全的相对路径（/ 分隔）；有穿越 / 盘符 / 绝对路径 / 非法段就返回 None。"""
    if not name or "\x00" in name:
        return None
    n = str(name).replace("\\", "/")
    if n.startswith("/") or re.match(r"^[A-Za-z]:", n):
        return None
    parts = [p for p in n.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return None
    for p in parts:
        if p.rstrip(". ") == "":   # Windows 上 "." ".." "..." "a " 这类尾名会被吞掉
            return None
    return "/".join(parts)


def verify_zip(zip_path, expect_sha256):
    """校验安装包：文件 sha256、zip 完整性、路径安全、包内 SHA256SUMS.txt 逐条一致、顶层唯一。"""
    got = sha256_file(zip_path)
    if got.lower() != str(expect_sha256 or "").strip().lower():
        raise UpdateError("安装包校验失败（SHA256 对不上），已取消")
    try:
        zf = zipfile.ZipFile(zip_path)
    except Exception:
        raise UpdateError("安装包不是有效的 zip 文件，已取消")
    with zf:
        bad = zf.testzip()
        if bad is not None:
            raise UpdateError("安装包损坏（CRC 校验失败：%s），请重试" % bad)
        members = {}
        for info in zf.infolist():
            if info.is_dir():
                continue
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                raise UpdateError("安装包里含符号链接（%s），已拒绝" % info.filename)
            rel = _safe_member(info.filename)
            if rel is None:
                raise UpdateError("安装包里含不安全的路径（%r），已拒绝" % (info.filename[:80],))
            if rel in members:
                raise UpdateError("安装包里有重复文件（%s），已拒绝" % rel)
            members[rel] = info
        tops = {rel.split("/", 1)[0] for rel in members}
        if len(tops) != 1:
            raise UpdateError("安装包顶层目录不唯一，已拒绝")
        top = next(iter(tops))
        sums_rel = top + "/" + SUMS_NAME
        if sums_rel not in members:
            raise UpdateError("安装包里缺少 %s，无法校验文件完整性，已拒绝" % SUMS_NAME)
        listed = {}
        for ln in zf.read(members[sums_rel]).decode("utf-8", "replace").splitlines():
            if "  " in ln:
                h, p = ln.split("  ", 1)
                p = p.strip()
                if p:
                    listed[p] = h.strip().lower()
        if not listed:
            raise UpdateError("安装包里的 %s 是空的，已拒绝" % SUMS_NAME)
        actual = {rel[len(top) + 1:] for rel in members if rel != sums_rel}
        missing = sorted(set(listed) - actual)
        extra = sorted(actual - set(listed))
        if missing:
            raise UpdateError("安装包不完整（缺少 %d 个文件：%s）" % (len(missing), ", ".join(missing[:3])))
        if extra:
            raise UpdateError("安装包里有多余的未登记文件（%s），已拒绝" % ", ".join(extra[:3]))
        for rel, h in listed.items():
            if rel == SUMS_NAME:
                continue
            real = hashlib.sha256(zf.read(members[top + "/" + rel])).hexdigest()
            if real != h:
                raise UpdateError("安装包文件校验失败（%s 和 SHA256SUMS.txt 对不上），已取消" % rel)
        return {"top": top, "files": len(listed), "sha256": got}


def extract_zip(zip_path, dest_dir):
    """安全解压到 dest_dir，返回顶层目录绝对路径（逐个条目校验路径，不走 extractall）。"""
    dest_root = os.path.abspath(dest_dir)
    os.makedirs(dest_root, exist_ok=True)
    top = None
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            rel = _safe_member(info.filename)
            if rel is None:
                raise UpdateError("安装包里含不安全的路径（%r），已拒绝" % (info.filename[:80],))
            parts = rel.split("/")
            if top is None:
                top = parts[0]
            elif parts[0] != top:
                raise UpdateError("安装包顶层目录不唯一，已拒绝")
            target = os.path.abspath(os.path.join(dest_root, *parts))
            if not target.startswith(dest_root + os.sep):
                raise UpdateError("安装包里有越界路径（%r），已拒绝" % info.filename[:80])
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst, 1024 * 1024)
    if not top:
        raise UpdateError("安装包是空的，已取消")
    top_dir = os.path.join(dest_root, top)
    if not os.path.isdir(top_dir):
        raise UpdateError("安装包解压后结构不对，已取消")
    return top_dir


def read_package_version(top_dir):
    """读更新包里的版本号（tools/install_mod.py 的 VERSION）；读不到返回 ""。"""
    p = os.path.join(top_dir, "tools", "install_mod.py")
    try:
        with open(p, "r", encoding="utf-8", errors="replace") as f:
            txt = f.read()
    except Exception:
        return ""
    m = re.search(r'(?m)^VERSION\s*=\s*"([\d.]+)"', txt)
    return m.group(1) if m else ""


def _copy_replace(src, dst):
    """先写临时文件再原子替换（避免写一半断电留下半个文件）。"""
    tmp = dst + ".nr_new"
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
    except Exception:
        try:
            if os.path.isfile(tmp):
                os.remove(tmp)
        except Exception:
            pass
        raise


def install_tree(src_top, target_root, backup_dir=""):
    """把解压出来的新版本覆盖到安装目录。

    · 只写包内列出的文件（不删任何旧文件）
    · 隐私 / 本机文件（PROTECT_NAMES）跳过，永不覆盖
    · 覆盖前把旧文件备份到 backup_dir；中途失败自动回滚
    · 目标目录含 .git（开发者直接从仓库运行面板）时拒绝覆盖，防污染工作区
    """
    src_top = os.path.abspath(src_top)
    target_root = os.path.abspath(target_root)
    if not os.path.isdir(src_top) or not os.path.isdir(target_root):
        raise UpdateError("安装目录不存在，已取消")
    if os.path.isdir(os.path.join(target_root, ".git")):
        raise UpdateError("当前面板运行在 git 源码仓库里，不能用安装包直接覆盖（请用 git pull 更新代码，或下载安装版面板）")
    if os.path.abspath(os.path.join(src_top, "tools")) == os.path.abspath(os.path.join(target_root, "tools")):
        raise UpdateError("更新包和安装目录是同一个地方，已取消")
    plan = []
    for dp, dns, fns in os.walk(src_top):
        dns[:] = [d for d in dns if d != "__pycache__"]
        for fn in sorted(fns):
            full = os.path.join(dp, fn)
            rel = os.path.relpath(full, src_top).replace(os.sep, "/")
            parts = rel.split("/")
            if any(p in ("..", "") for p in parts):
                continue
            if parts[-1].lstrip(".").lower() in PROTECT_NAMES:
                continue
            plan.append((rel, full))
    if not plan:
        raise UpdateError("更新包里没有可安装的文件，已取消")
    done = []   # (dst, backup or "")
    try:
        for rel, full in plan:
            dst = os.path.join(target_root, *rel.split("/"))
            if not os.path.abspath(dst).startswith(target_root + os.sep):
                raise UpdateError("更新包里有越界路径（%s），已取消" % rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            bak = ""
            if os.path.isfile(dst) and backup_dir:
                bak = os.path.join(backup_dir, *rel.split("/"))
                os.makedirs(os.path.dirname(bak), exist_ok=True)
                shutil.copy2(dst, bak)
            _copy_replace(full, dst)
            done.append((dst, bak))
    except Exception as e:
        for dst, bak in reversed(done):
            try:
                if bak and os.path.isfile(bak):
                    shutil.copy2(bak, dst)
                elif os.path.isfile(dst):
                    os.remove(dst)
            except Exception:
                pass
        if isinstance(e, UpdateError):
            raise UpdateError(str(e) + "（已回滚到更新前的文件）")
        raise UpdateError("写入更新文件失败（%s），已回滚到更新前的文件" % _friendly(e))
    # 清掉旧字节码缓存（下次启动自动重新编译）
    for sub in ("tools/__pycache__", "tools/nr/__pycache__", "tools/nr/sources/__pycache__"):
        try:
            shutil.rmtree(os.path.join(target_root, *sub.split("/")), ignore_errors=True)
        except Exception:
            pass
    return {"installed": len(done), "backed_up": sum(1 for _, b in done if b)}
# ---------------------------------------------------------------- 增量更新（v2.5）

def _is_protected_rel(rel):
    return rel.split("/")[-1].lstrip(".").lower() in PROTECT_NAMES


def plan_delta(files, target_root):
    """对比本地安装目录和清单 files，列出真正需要下载的文件。

    files: parse_manifest 出来的 dict（rel -> (sha256, size, csize)）。
    本地文件不存在、大小不一致、sha256 不一致、或读不了 → 都放进 needed。
    隐私 / 本机文件（PROTECT_NAMES）永不覆盖，直接跳过。
    返回 {"needed": [...], "same": n, "skipped": n, "need_bytes": 待下原始字节数}。
    """
    if not isinstance(files, dict) or not files:
        raise UpdateError("更新清单里没有文件清单，增量更新不可用")
    root = os.path.abspath(str(target_root or ""))
    if not root or not os.path.isdir(root):
        raise UpdateError("安装目录不存在，增量更新不可用")
    needed, same, skipped, need_bytes = [], 0, 0, 0
    for rel, entry in sorted(files.items()):
        r = _safe_member(rel)
        if r is None or r != rel or not isinstance(entry, (list, tuple)) or len(entry) != 3:
            raise UpdateError("更新清单里的文件清单不合法，增量更新不可用")
        if _is_protected_rel(r):
            skipped += 1
            continue
        sha, size = entry[0], entry[1]
        dst = os.path.join(root, *r.split("/"))
        ok = False
        try:
            if os.path.isfile(dst) and os.path.getsize(dst) == size:
                ok = (sha256_file(dst) == sha)
        except Exception:
            ok = False
        if ok:
            same += 1
        else:
            needed.append(r)
            need_bytes += int(size)
    return {"needed": needed, "same": same, "skipped": skipped, "need_bytes": need_bytes}


class _RangeUnsupported(UpdateError):
    """服务器不支持 HTTP Range（回 200 整包）——只能走完整包下载。"""


RANGE_CACHE_MIN = 256 * 1024


def _fetch_range_once(op, url, accept, start, end, timeout):
    """拉取 [start, end]（闭区间）字节并严格核对 206 / Content-Range；返回 bytes。"""
    headers = {"User-Agent": "NetEaseRadio-Updater", "Accept-Encoding": "identity",
               "Range": "bytes=%d-%d" % (start, end)}
    if accept:
        headers["Accept"] = accept
    req = urllib.request.Request(url, headers=headers)
    with op.open(req, timeout=timeout) as r:
        status = _resp_status(r)
        cr = _header(r, "Content-Range")
        if status != 206:
            if status == 200:
                raise _RangeUnsupported("服务器不支持断点范围下载")
            raise UpdateError("范围下载返回了意外的状态（HTTP %d）" % status)
        if cr:
            m = re.match(r"bytes\s+(\d+)-(\d+)/(\d+|\*)", cr.strip().lower())
            if not m or int(m.group(1)) != start or int(m.group(2)) != end:
                raise UpdateError("服务器返回的数据范围不对（Content-Range: %s）" % cr[:60])
        want = end - start + 1
        buf = bytearray()
        while len(buf) < want:
            chunk = r.read(min(64 * 1024, want - len(buf)))
            if not chunk:
                break
            buf.extend(chunk)
        if len(buf) != want:
            raise _RetryableUpdate("范围下载不完整（应为 %d 字节，实际 %d 字节）" % (want, len(buf)))
        return bytes(buf)


def _fetch_range(op, url, accept, start, end, timeout, tries=3):
    last = None
    for i in range(max(1, tries)):
        try:
            return _fetch_range_once(op, url, accept, start, end, timeout)
        except Exception as e:
            last = e
            if isinstance(e, _RangeUnsupported):
                raise
            if not _should_retry(e) or i == max(1, tries) - 1:
                raise
            pause = min(RETRY_PAUSE * (i + 1), 3.0)
            if pause > 0:
                time.sleep(pause)
    raise last


class _RemoteZipStream:
    """给 zipfile 用的「只读远端文件流」：每次 read 用 Range 请求对应字节区间，带小缓存避免碎请求。

    只实现 zipfile 用到的最小接口：seek / tell / read / seekable / readable / close。
    所有数据只读进内存，不落盘；zipfile 解压出来的每个文件还要再按清单 sha256 + size 校验。
    """

    def __init__(self, opener, url, size, timeout, accept="", progress=None, budget=None):
        self.op = opener
        self.url = url
        self.size = int(size)
        self.timeout = timeout
        self.accept = accept
        self.progress = progress
        self.budget = budget          # [已读取压缩字节数, 预算上限]
        self.pos = 0
        self.cache_start = -1
        self.cache = b""

    def seekable(self):
        return True

    def readable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, offset, whence=0):
        if whence == 0:
            np = offset
        elif whence == 1:
            np = self.pos + offset
        elif whence == 2:
            np = self.size + offset
        else:
            raise ValueError("bad whence")
        if np < 0:
            np = 0
        self.pos = np
        return self.pos

    def close(self):
        self.cache = b""

    def read(self, n=-1):
        if n is None or n < 0:
            n = self.size - self.pos
        if n == 0 or self.pos >= self.size:
            return b""
        n = min(int(n), self.size - self.pos)
        end = self.pos + n
        cs, cc = self.cache_start, self.cache
        if cs >= 0 and cs <= self.pos and end <= cs + len(cc):
            off = self.pos - cs
            self.pos = end
            return cc[off:off + n]
        fetch_end = min(self.size, max(end, self.pos + RANGE_CACHE_MIN))
        data = _fetch_range(self.op, self.url, self.accept, self.pos, fetch_end - 1, self.timeout)
        if self.budget is not None:
            self.budget[0] += len(data)
            if self.budget[0] > self.budget[1]:
                raise UpdateError("增量下载流量超出预期（超过预算），已中止，改用完整安装包")
            if self.progress:
                try:
                    self.progress(self.budget[0])
                except Exception:
                    pass
        self.cache_start, self.cache = self.pos, data
        off = self.pos - self.cache_start
        self.pos = end
        return data[off:off + n]


def _remote_zip_urls(zip_url, manifest, opener, timeout):
    """远端按范围读取用的地址列表：先主站 zip_url，再 API 资产地址（能取到才加）。"""
    urls = [zip_url]
    try:
        rel = _api_latest_release(opener, max(timeout, 10))
        name = os.path.basename(urlparse(zip_url).path)
        au = _api_asset(rel, name)
        if au:
            urls.append(au)
    except Exception:
        pass
    return urls


def _write_staged_file(dest_root, rel, data, sha, size):
    if len(data) != size or hashlib.sha256(data).hexdigest() != sha:
        raise UpdateError("文件校验失败（%s 和清单对不上），已中止" % rel)
    dst = os.path.abspath(os.path.join(dest_root, *rel.split("/")))
    if not dst.startswith(dest_root + os.sep):
        raise UpdateError("更新包里有越界路径（%s），已拒绝" % rel)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmpf = dst + ".nr_new"
    with open(tmpf, "wb") as f:
        f.write(data)
    os.replace(tmpf, dst)


def download_delta(manifest, needed, dest_dir, zip_path, opener=None, timeout=30, progress=None):
    """下载增量所需文件到 dest_dir（临时「待安装树」，不在安装目录里写任何东西）：

      1. 下载增量包（复用 download_zip 的续传 / 重试 / API 兜底）→ 抽出 needed 里增量包有的文件；
      2. 若还有 needed 不在增量包里（比如本地是 2.1.5 老版本，个别大文件如 .asi 也和现在不同）：
         用 HTTP Range 直接从完整 zip 里只读那几个文件的压缩区间，解压后按清单 sha256 校验——
         这样老玩家也不用下 30 MB 整包；服务器不支持 Range 或读取失败 → 抛 UpdateError，由调用方
         回退完整包（回退完整包时才下载 30+ MB）。

    返回 {"top", "count", "patch_size", "range_files", "names"}。抛出的都是 UpdateError。
    """
    files = manifest.get("files") or {}
    patch = manifest.get("patch")
    if not files or not patch:
        raise UpdateError("更新清单不支持增量更新")
    needed = sorted(set(str(x) for x in (needed or [])))
    if not needed:
        raise UpdateError("没有需要下载的差异文件")
    clean_needed = []
    for rel in needed:
        r = _safe_member(rel)
        if r is None or r != rel or r not in files:
            raise UpdateError("增量更新请求了不在清单里的文件（%s），已取消" % rel)
        clean_needed.append(r)
    zip_path = os.path.abspath(zip_path)
    # 进度估算：增量包字节 + 估算需要的远端压缩字节（只用于进度条显示）
    total_est = int(patch.get("size") or 0)

    def _prog(done, _tot=None):
        if progress:
            try:
                progress(min(done, total_est) if total_est else done, total_est)
            except Exception:
                pass

    download_zip(patch["url"], zip_path, patch["sha256"], patch.get("size") or 0,
                 opener=opener, timeout=timeout, progress=_prog)
    dest_root = os.path.abspath(dest_dir)
    os.makedirs(dest_root, exist_ok=True)
    written = []
    try:
        zf = zipfile.ZipFile(zip_path)
    except Exception:
        raise UpdateError("增量包不是有效的 zip 文件")
    with zf:
        bad = zf.testzip()
        if bad is not None:
            raise UpdateError("增量包损坏（%s）" % bad)
        members = {}
        for info in zf.infolist():
            if info.is_dir():
                continue
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                raise UpdateError("增量包里含符号链接（%s），已拒绝" % info.filename)
            rel = _safe_member(info.filename)
            if rel is None or rel != info.filename.replace("\\", "/"):
                raise UpdateError("增量包里含不安全的路径（%r），已拒绝" % (info.filename[:80],))
            if rel in members:
                raise UpdateError("增量包里有重复文件（%s），已拒绝" % rel)
            if rel not in files:
                raise UpdateError("增量包里有未登记的文件（%s），已拒绝" % rel)
            members[rel] = info
        for rel in clean_needed:
            if rel not in members:
                continue
            sha, size, _c = files[rel]
            _write_staged_file(dest_root, rel, zf.read(members[rel]), sha, size)
            written.append(rel)

    missing = [r for r in clean_needed if r not in members]
    range_count = 0
    if missing:
        # 增量包没覆盖的大文件 → 用 Range 从远端完整 zip 里按文件抽（只下这几 MB 的压缩数据）
        op = opener or _default_opener()
        zip_url = _check_url(manifest.get("zip_url"), "安装包地址")
        est_remote = sum(int(files[r][2] or 0) for r in missing)
        base_done = int(patch.get("size") or 0)
        total_est = base_done + max(est_remote, 1)
        budget = [0, max(int(total_est * 3) + 8 * 1024 * 1024, 32 * 1024 * 1024)]

        def _rprog(done, _t=None):
            if progress:
                try:
                    progress(min(base_done + done, total_est), total_est)
                except Exception:
                    pass

        last_err = None
        urls = _remote_zip_urls(zip_url, manifest, op, float(timeout))
        for u in urls:
            u = _check_url(u, "安装包地址")
            stream = None
            try:
                accept = "application/octet-stream" if "api.github.com" in urlparse(u).netloc.lower() else ""
                budget[0] = 0
                stream = _RemoteZipStream(op, u, manifest.get("size") or 0, float(timeout),
                                          accept=accept, progress=_rprog, budget=budget)
                rzf = zipfile.ZipFile(stream)
                with rzf:
                    # 顶层目录 + 包内相对路径 → ZipInfo（只收路径安全的条目；重名取第一个并靠 sha 校验）
                    by_rel = {}
                    for cand in rzf.infolist():
                        if cand.is_dir():
                            continue
                        cname = cand.filename.replace("\\", "/")
                        if _safe_member(cname) != cname or "/" not in cname:
                            continue
                        rel_part = cname.split("/", 1)[1]
                        by_rel.setdefault(rel_part, cand)
                    got = 0
                    for rel in missing:
                        sha, size, _c = files[rel]
                        info = by_rel.get(rel)
                        if info is None or info.file_size != size or size > MAX_ZIP_BYTES:
                            raise UpdateError("完整包里找不到可校验的文件（%s），改用完整更新" % rel)
                        data = rzf.read(info)
                        _write_staged_file(dest_root, rel, data, sha, size)
                        got += 1
                    range_count = got
                last_err = None
                break
            except _RangeUnsupported as e:
                last_err = e
                break   # 服务器不支持 Range，换 API 域名也白搭，直接回退完整包
            except Exception as e:
                last_err = e
            finally:
                if stream is not None:
                    stream.close()
        if last_err is not None or range_count != len(missing):
            if isinstance(last_err, _RangeUnsupported):
                raise UpdateError("当前网络/服务器不支持按范围取文件，增量包又没覆盖全部变动文件")
            if isinstance(last_err, UpdateError):
                raise last_err
            raise UpdateError("补充下载剩余变动文件失败（%s）" % _friendly(last_err))

    return {"top": dest_root, "count": len(written) + range_count, "patch_size": os.path.getsize(zip_path),
            "range_files": range_count, "names": sorted(set(written + (missing if range_count else [])))}

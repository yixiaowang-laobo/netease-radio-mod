# -*- coding: utf-8 -*-
"""自动更新（v2.3）：检查 GitHub Releases 上的 update.json → 下载 zip → 校验 → 安全覆盖安装。

安全要求（公开仓库前审计 🔴4 / SECURITY.md）：
  · 清单和安装包只从 HTTPS 的 GitHub 官方域名取（域名白名单，重定向也校验）
  · 清单字段严格校验：版本号 ^\\d+\\.\\d+(\\.\\d+)?$、只接受比当前更高的版本
  · zip 双重校验：清单里的 sha256 + 包内 SHA256SUMS.txt 逐条校验
  · 解压防路径穿越（zip slip）：拒绝绝对路径 / 盘符 / .. / 符号链接 / 重复条目
  · 覆盖只写包内列出的文件；隐私 / 本机文件（config.json 等）永不覆盖；
    %APPDATA%\\NetEaseRadio（账号 / 设置）和 runner 里的歌曲 / 歌词 / 状态完全不动
  · 覆盖前把将被替换的文件备份到 backup_dir，中途失败自动回滚
  · 任何失败都转成人话（不把堆栈丢给玩家）
"""
import hashlib
import json
import os
import re
import shutil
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
VERSION_RE = re.compile(r"^\d+\.\d+(\.\d+)?$")
SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
SUMS_NAME = "SHA256SUMS.txt"

# 永不覆盖的隐私 / 本机文件（和 .gitignore / check_repo / make_clean_pkg 的隐私名单一致）
PROTECT_NAMES = frozenset({
    "config.json", "accounts.json", "runner_paths.json", "sync_state.json",
    "lyrics_cache.json", "sync_radio.log", "launcher_path.txt", "radio_state.json",
    "panel_ui.json",
})


class UpdateError(Exception):
    """更新失败（消息已经是给玩家看的人话）。"""


def _friendly(e):
    """异常 → 人话。"""
    if isinstance(e, UpdateError):
        return str(e)
    if isinstance(e, urllib.error.HTTPError):
        if e.code == 404:
            return "还没找到更新文件（HTTP 404）：可能这个版本还没发布，或仓库还没公开"
        if e.code in (403, 429):
            return "GitHub 暂时限制了访问（HTTP %d），稍后再试" % e.code
        return "GitHub 返回错误（HTTP %d），稍后再试" % e.code
    if isinstance(e, urllib.error.URLError):
        reason = getattr(e, "reason", None)
        if "timed out" in str(reason).lower() or isinstance(reason, TimeoutError):
            return "连 GitHub 超时了（检查网络或代理后再试）"
        return "连不上 GitHub（检查网络或代理后再试）"
    if isinstance(e, TimeoutError) or "timed out" in str(e).lower():
        return "连 GitHub 超时了（检查网络或代理后再试）"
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


def parse_manifest(raw, current):
    """校验 update.json 内容并和当前版本比较；不合法直接抛 UpdateError。"""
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
    return {
        "version": ver,
        "zip_url": zip_url,
        "sha256": sha,
        "size": size,
        "size_mb": round(size / 1048576.0, 1),
        "notes": str(raw.get("notes") or "").strip()[:4000],
        "published_at": str(raw.get("published_at") or "")[:40],
        "page_url": page,
        "current": cur,
        "newer": is_newer(ver, cur),
    }


def _is_net_down(e):
    """是不是「连不上 / 超时」这类换条通道就可能好的错（4xx 业务错误不兜底）。"""
    if isinstance(e, urllib.error.HTTPError):
        return e.code >= 500 or e.code == 429
    return isinstance(e, (urllib.error.URLError, TimeoutError, OSError))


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
        err = primary_err if primary_err is not None and not isinstance(e, UpdateError) else e
        return {"ok": False, "error": _friendly(err), "current": current}


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _download_once(op, url, accept, dest_path, expect_sha256, expect_size, timeout, progress):
    """单次流式下载 + 大小/SHA256 校验；失败抛异常（调用方可换通道重试）。"""
    h = hashlib.sha256()
    total = 0
    headers = {"User-Agent": "NetEaseRadio-Updater"}
    if accept:
        headers["Accept"] = accept
    req = urllib.request.Request(url, headers=headers)
    with op.open(req, timeout=timeout) as r, open(dest_path, "wb") as f:
        while True:
            chunk = r.read(64 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_ZIP_BYTES:
                raise UpdateError("安装包太大（超过 %d MB），已中止" % (MAX_ZIP_BYTES // 1048576))
            h.update(chunk)
            f.write(chunk)
            if progress:
                try:
                    progress(total, expect_size)
                except Exception:
                    pass
    if expect_size and total != int(expect_size):
        raise UpdateError("安装包没下载完整（应为 %d 字节，实际 %d 字节），请重试" % (int(expect_size), total))
    if h.hexdigest() != expect_sha256:
        raise UpdateError("安装包校验失败（SHA256 对不上），已删除，请重试")
    return dest_path


def download_zip(url, dest_path, expect_sha256, expect_size=0, opener=None, timeout=20, progress=None):
    """下载安装包并校验大小 + SHA256；github.com 下不动时改用 api.github.com 资产地址兜底。"""
    url = _check_url(url, "安装包地址")
    expect_sha256 = str(expect_sha256 or "").strip().lower()
    if not SHA256_RE.match(expect_sha256):
        raise UpdateError("安装包的 SHA256 不合法，已取消")
    op = opener or _default_opener()
    try:
        try:
            return _download_once(op, url, "", dest_path, expect_sha256, expect_size, timeout, progress)
        except Exception as e1:
            if not _is_net_down(e1):
                raise
            # 主通道断/超时 → 走 API 找同名资产，从 release-assets 重新下（校验不变）
            name = os.path.basename(urlparse(url).path)
            rel = _api_latest_release(op, max(float(timeout or 20), 10))
            asset_url = _api_asset(rel, name)
            if not asset_url:
                raise e1
            return _download_once(op, asset_url, "application/octet-stream", dest_path,
                                  expect_sha256, expect_size, timeout, progress)
    except Exception as e:
        try:
            if os.path.isfile(dest_path):
                os.remove(dest_path)
        except Exception:
            pass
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
    """
    src_top = os.path.abspath(src_top)
    target_root = os.path.abspath(target_root)
    if not os.path.isdir(src_top) or not os.path.isdir(target_root):
        raise UpdateError("安装目录不存在，已取消")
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

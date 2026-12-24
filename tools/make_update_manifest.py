# -*- coding: utf-8 -*-
"""发布辅助（只给 .github/workflows/release.yml 用，不进纯净版）：生成 update.json。

update.json 是面板「检查更新 / 一键更新」读的清单（tools/nr/updater.py 的 MANIFEST_URL）：
  https://github.com/<repo>/releases/latest/download/update.json

清单字段（与 nr/updater.py 的 parse_manifest 严格对应）：
  version       版本号，如 "2.3"（不带 v）
  zip_url       纯净版 zip 的下载地址（release 资产，必须是 https://github.com/...）
  sha256        整个 zip 的 SHA256（下载后校验，也用于 zip 内 SHA256SUMS.txt 的自检）
  size          zip 字节数
  notes         更新说明纯文本（面板弹窗展示，截断到 4000 字）
  published_at  发布时间（YYYY-MM-DD）
  page_url      发布页（https://github.com/<repo>/releases/latest）
  files         {包内相对路径: [sha256, 原始大小, zip 内压缩大小]}（含 SHA256SUMS.txt）——增量更新对比本地用
  patch         增量包 {"url", "sha256", "size"}（或 None，--no-patch 时不发增量包）

增量包是什么（v2.5）：
  · 从纯净版 zip 里抽出「压缩后 ≤ 阈值（默认 256KB）」的小文件，以**平铺相对路径**写进一个小 zip
    （不带顶层目录、不含目录条目），内容不变的大件（custom-index.lsix 18.6MB、GTA6云电台.exe 7.2MB 等）
    不进增量包；小文件跨版本积累也顶多 2 MB 出头，老版本用户也能用增量。
  · 更新器先按 files 对比本地哈希算出 needed：needed 都在增量包里 → 只下增量包；
    否则（本次改了大文件且玩家本地的大文件是旧的）自动回退下载完整 zip。

用法（在仓库根）：
    python tools\\make_update_manifest.py --zip dist/NetEaseRadio_v2.5_clean.zip \\
        --asset NetEaseRadio_v2.5_clean.zip --out dist/update.json \\
        --patch dist/NetEaseRadio_v2.5_delta.zip --patch-asset NetEaseRadio_v2.5_delta.zip
"""
import argparse
import hashlib
import json
import os
import re
import sys
import zipfile
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
from nr import updater as U  # noqa: E402

ROOT = os.path.dirname(HERE)
RELEASE_NOTES_DIR = os.path.join(ROOT, "release-notes")
DEFAULT_REPO = "yixiaowang-laobo/netease-radio-mod"
ASSET_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def read_version():
    p = os.path.join(ROOT, "tools", "install_mod.py")
    with open(p, "rb") as f:
        text = f.read().decode("utf-8", "replace")
    m = re.search(r'^VERSION\s*=\s*"([\d.]+)"', text, re.M)
    if not m:
        raise SystemExit("[错误] 读不到 tools/install_mod.py 的 VERSION")
    return m.group(1)


def find_notes(version):
    p = os.path.join(RELEASE_NOTES_DIR, "更新说明_v%s.txt" % version)
    return p if os.path.isfile(p) else ""


def default_patch_name(asset):
    a = str(asset or "")
    if a.lower().endswith("_clean.zip"):
        return a[:-len("_clean.zip")] + "_delta.zip"
    if a.lower().endswith(".zip"):
        return a[:-4] + "_delta.zip"
    return a + "_delta.zip"


def _zip_rel_entries(zf):
    """校验并列出 zip 里的 (rel, ZipInfo)；顶层目录不唯一 / 符号链接 / 非法路径直接报错。"""
    names = [i for i in zf.infolist() if not i.is_dir()]
    tops = {i.filename.replace("\\", "/").split("/", 1)[0] for i in names}
    if len(tops) != 1:
        raise SystemExit("[错误] 安装包顶层目录不唯一，无法生成文件清单")
    top = next(iter(tops))
    out = []
    for i in names:
        fn = i.filename.replace("\\", "/")
        rel = fn[len(top) + 1:] if fn.startswith(top + "/") else ""
        mode = (i.external_attr >> 16) & 0o170000
        if mode == 0o120000:
            raise SystemExit("[错误] 安装包含符号链接，拒绝生成清单：%s" % rel)
        if not rel or U._safe_member(rel) != rel:
            raise SystemExit("[错误] 安装包里含非法条目：%s" % i.filename)
        out.append((rel, i))
    return out


def _is_keep_rel(rel):
    return rel.split("/")[-1].lstrip(".").lower() not in U.PROTECT_NAMES


def build_files_index(zip_path):
    """生成 files 索引 {rel: [sha256, size, compress_size]}（含 SHA256SUMS.txt，跳过隐私文件）。"""
    files = {}
    with zipfile.ZipFile(zip_path) as zf:
        for rel, info in _zip_rel_entries(zf):
            if not _is_keep_rel(rel):
                continue
            data = zf.read(info)
            files[rel] = [hashlib.sha256(data).hexdigest(), len(data), info.compress_size]
    return files


def build_patch_zip(zip_path, out_path, small_max=U.PATCH_SMALL_COMP_BYTES):
    """从纯净版 zip 生成增量包：只放压缩后 <= small_max 的小文件（平铺相对路径，不带顶层目录）。

    返回 (out_path, sha256, size, count)。空增量包报错。
    """
    items = []
    with zipfile.ZipFile(zip_path) as src:
        picked = [(rel, info) for rel, info in _zip_rel_entries(src)
                  if _is_keep_rel(rel) and (info.compress_size <= small_max or rel == U.SUMS_NAME)]
        if not picked:
            raise SystemExit("[错误] 增量包里没有任何文件，请检查 --small-max")
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as dst:
            for rel, info in sorted(picked, key=lambda x: x[0]):
                dst.writestr(rel, src.read(info))
                items.append(rel)
    sha = U.sha256_file(out_path)
    return out_path, sha, os.path.getsize(out_path), len(items)


def build_manifest(zip_path, version, asset, repo=DEFAULT_REPO, notes_path="", notes_max=4000, today="",
                   patch_path="", patch_asset="", small_max=U.PATCH_SMALL_COMP_BYTES, include_patch=True):
    """校验 zip（并生成增量包）返回清单 dict（update.json 本身不写盘，增量包写到 patch_path）。不合法抛 SystemExit。"""
    if not re.fullmatch(r"\d+\.\d+(\.\d+)?", str(version or "")):
        raise SystemExit("[错误] 版本号不合法：%r" % (version,))
    if not ASSET_RE.match(str(asset or "")):
        raise SystemExit("[错误] 资产文件名只能是 ASCII 字母数字 . _ -（避免 URL 编码问题）：%r" % (asset,))
    if not os.path.isfile(zip_path):
        raise SystemExit("[错误] 找不到安装包：%s" % zip_path)
    size = os.path.getsize(zip_path)
    if size <= 0 or size > U.MAX_ZIP_BYTES:
        raise SystemExit("[错误] 安装包大小不合法：%d 字节" % size)
    sha = U.sha256_file(zip_path)
    # 用更新器自己的校验逻辑把 zip 再过一遍（包内 SHA256SUMS.txt 必须逐条一致、路径安全）
    try:
        U.verify_zip(zip_path, sha)
    except U.UpdateError as e:
        raise SystemExit("[错误] 安装包自检没过：%s" % e)
    files = build_files_index(zip_path)
    if not files:
        raise SystemExit("[错误] 安装包里文件清单为空，已拒绝")
    patch_info = None
    if include_patch:
        if not patch_path:
            patch_path = os.path.join(os.path.dirname(os.path.abspath(zip_path)), default_patch_name(asset))
        patch_asset = patch_asset or os.path.basename(patch_path)
        if not ASSET_RE.match(str(patch_asset or "")):
            raise SystemExit("[错误] 增量包资产名只能是 ASCII 字母数字 . _ -：%r" % (patch_asset,))
        if patch_asset == asset:
            raise SystemExit("[错误] 增量包资产名不能和完整安装包同名")
        try:
            _pp, psha, psize, _cnt = build_patch_zip(zip_path, patch_path, small_max=small_max)
        except SystemExit:
            raise
        except Exception as e:
            raise SystemExit("[错误] 生成增量包失败：%s" % e)
        patch_info = {
            "url": "https://github.com/%s/releases/download/v%s/%s" % (repo, version, patch_asset),
            "sha256": psha,
            "size": psize,
        }
    if not notes_path:
        notes_path = find_notes(version)
    notes = ""
    if notes_path:
        if not os.path.isfile(notes_path):
            raise SystemExit("[错误] 找不到更新说明：%s" % notes_path)
        with open(notes_path, "r", encoding="utf-8", errors="replace") as f:
            txt = f.read().replace("\r\n", "\n").replace("\r", "\n").strip()
        m = re.search(r"(?m)^版本：v([\d.]+)", txt)
        if m and str(m.group(1)) != str(version):
            raise SystemExit("[错误] 更新说明里的版本（v%s）和要发布的版本（v%s）对不上：%s"
                             % (m.group(1), version, notes_path))
        notes = txt[:int(notes_max)]
    tag = "v%s" % version
    manifest = {
        "version": str(version),
        "zip_url": "https://github.com/%s/releases/download/%s/%s" % (repo, tag, asset),
        "sha256": sha,
        "size": size,
        "notes": notes,
        "published_at": today or datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "page_url": "https://github.com/%s/releases/latest" % repo,
        "files": files,
        "patch": patch_info,
    }
    # 自检：生成的清单必须能被更新器解析成「比旧版本新」，且带 files 时增量入口可用
    try:
        parsed = U.parse_manifest(manifest, "0.0")
    except U.UpdateError as e:
        raise SystemExit("[错误] 生成的清单过不了更新器校验：%s" % e)
    if not parsed.get("newer"):
        raise SystemExit("[错误] 生成的清单版本不比 0.0 新？")
    if include_patch and not (parsed.get("patch") and parsed.get("files")):
        raise SystemExit("[错误] 生成的清单增量信息不完整")
    raw_len = len(json.dumps(manifest, ensure_ascii=False).encode("utf-8"))
    if raw_len > U.MAX_MANIFEST_BYTES:
        raise SystemExit("[错误] update.json 太大（%d 字节），超过更新器上限" % raw_len)
    return manifest


def main():
    ap = argparse.ArgumentParser(description="生成自动更新清单 update.json 与增量包（只给 release workflow 用）")
    ap.add_argument("--zip", required=True, help="纯净版安装包路径")
    ap.add_argument("--asset", default="", help="发布到 Release 的资产文件名（默认取 zip 的 basename）")
    ap.add_argument("--out", default="", help="输出 update.json 路径（默认与 zip 同目录）")
    ap.add_argument("--version", default="", help="版本号（默认读 tools/install_mod.py 的 VERSION）")
    ap.add_argument("--repo", default=DEFAULT_REPO, help="GitHub 仓库 owner/name")
    ap.add_argument("--notes", default="", help="更新说明 txt（默认 release-notes/更新说明_v<版本>.txt）")
    ap.add_argument("--notes-max", type=int, default=4000, help="notes 最多保留多少字（默认 4000）")
    ap.add_argument("--date", default="", help="published_at（默认今天，UTC）")
    ap.add_argument("--patch", default="", help="输出增量包路径（默认与 zip 同目录，文件名 *_delta.zip）")
    ap.add_argument("--patch-asset", default="", help="增量包发布到 Release 的资产名（默认取 --patch 的 basename）")
    ap.add_argument("--small-max", type=int, default=U.PATCH_SMALL_COMP_BYTES,
                    help="放进增量包的单文件最大压缩字节数（默认 262144）")
    ap.add_argument("--no-patch", action="store_true", help="只生成完整包清单（不带 files/patch）")
    args = ap.parse_args()

    zip_path = os.path.abspath(args.zip)
    asset = args.asset or os.path.basename(zip_path)
    ver = args.version or read_version()
    patch_path = os.path.abspath(args.patch) if args.patch else os.path.join(
        os.path.dirname(zip_path), default_patch_name(asset))
    m = build_manifest(zip_path, ver, asset, repo=args.repo, notes_path=args.notes,
                       notes_max=args.notes_max, today=args.date,
                       patch_path=patch_path, patch_asset=args.patch_asset or os.path.basename(patch_path),
                       small_max=args.small_max, include_patch=not args.no_patch)
    out = os.path.abspath(args.out) if args.out else os.path.join(os.path.dirname(zip_path), "update.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        json.dump(m, f, ensure_ascii=False, indent=2)
        f.write("\n")
    print("=" * 60)
    print("[update.json] -> %s" % out)
    print("       版本 v%s | zip %s | %.2f MB" % (m["version"], asset, m["size"] / 1048576.0))
    print("       sha256 %s" % m["sha256"])
    print("       zip_url %s" % m["zip_url"])
    print("       notes %d 字" % len(m["notes"]))
    print("       files  %d 个文件已写入清单" % len(m["files"]))
    if m.get("patch"):
        print("       patch  %s | %.2f MB（增量包，更新器只下差异文件）"
              % (m["patch"]["url"], m["patch"]["size"] / 1048576.0))
    return 0


if __name__ == "__main__":
    sys.exit(main())

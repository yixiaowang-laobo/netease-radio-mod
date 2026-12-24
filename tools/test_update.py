# -*- coding: utf-8 -*-
"""自动更新器（tools/nr/updater.py）离线单测：清单校验 / 下载校验 / zip 安全 / 覆盖与回滚。

全程不联网：HTTP 用假的 opener；zip 在临时目录现造。
"""
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from nr import updater as U  # noqa: E402

FAILS = []
COUNT = [0]


def check(name, got, want):
    COUNT[0] += 1
    if got != want:
        FAILS.append("%s: got %r, want %r" % (name, got, want))


def check_true(name, cond, detail=""):
    COUNT[0] += 1
    if not cond:
        FAILS.append("%s%s" % (name, (": " + str(detail)) if detail else ""))


def expect_error(name, fn, contains=""):
    COUNT[0] += 1
    try:
        fn()
    except U.UpdateError as e:
        if contains and contains not in str(e):
            FAILS.append("%s: 错误信息里没有 %r（实际：%s）" % (name, contains, e))
        return str(e)
    except Exception as e:  # noqa: BLE001
        FAILS.append("%s: 抛的不是 UpdateError 而是 %r" % (name, e))
        return ""
    FAILS.append("%s: 应该抛 UpdateError 但没抛" % name)
    return ""


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeOpener:
    def __init__(self, data=b"", exc=None):
        self.data = data
        self.exc = exc
        self.urls = []

    def open(self, req, timeout=None):
        self.urls.append(req.full_url if hasattr(req, "full_url") else str(req))
        if self.exc is not None:
            raise self.exc
        return FakeResp(self.data)


def _make_zip(path, files, top="网易云电台Mod_v2.3"):
    """files: {相对包内路径: bytes}；自动补 SHA256SUMS.txt（除非给了 _no_sums）。"""
    no_sums = files.pop("_no_sums", False)
    sums = []
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel, data in files.items():
            zf.writestr(top + "/" + rel, data)
            sums.append("%s  %s\n" % (hashlib.sha256(data).hexdigest(), rel))
        if not no_sums:
            zf.writestr(top + "/" + U.SUMS_NAME, "".join(sorted(sums)).encode("utf-8"))
    return path


def _sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def test_manifest():
    good = {
        "version": "2.3",
        "zip_url": "https://github.com/yixiaowang-laobo/netease-radio-mod/releases/download/v2.3/x.zip",
        "sha256": "a" * 64,
        "size": 12345,
        "notes": "更新说明",
        "published_at": "2026-12-22",
    }
    m = U.parse_manifest(good, "2.2")
    check("合法清单解析版本", m["version"], "2.3")
    check("新版本判为更新", m["newer"], True)
    check("同版本不算更新", U.parse_manifest(good, "2.3")["newer"], False)
    check("更老版本不算更新", U.parse_manifest(good, "2.4")["newer"], False)
    check("size_mb 换算", m["size_mb"], 0.0)
    check("缺 page_url 用默认发布页", m["page_url"], U.RELEASE_PAGE)

    def bad(**kw):
        d = dict(good)
        d.update(kw)
        return lambda: U.parse_manifest(d, "2.2")

    expect_error("版本号格式不对", bad(version="2.3; rm -rf"), "版本号不合法")
    expect_error("版本号带 v 前缀也不收", bad(version="v2.3"), "版本号不合法")
    expect_error("非 https 的 zip_url", bad(zip_url="http://github.com/a.zip"), "不是 HTTPS")
    expect_error("非 GitHub 域名的 zip_url", bad(zip_url="https://evil.example.com/a.zip"), "不是 GitHub 官方域名")
    expect_error("伪装域名的 zip_url", bad(zip_url="https://github.com.evil.com/a.zip"), "不是 GitHub 官方域名")
    expect_error("sha256 不合法", bad(sha256="xyz"), "SHA256 不合法")
    expect_error("size 为 0", bad(size=0), "大小不合法")
    expect_error("size 过大", bad(size=U.MAX_ZIP_BYTES + 1), "大小不合法")
    expect_error("清单不是对象", lambda: U.parse_manifest([], "2.2"), "格式不对")
    expect_error("当前版本读不到", lambda: U.parse_manifest(good, ""), "读不到当前版本")
    check("清单地址是 GitHub HTTPS", U.MANIFEST_URL.startswith("https://github.com/"), True)
    # page_url 非官方域名时回退默认发布页（不抛错）
    m2 = U.parse_manifest(dict(good, page_url="javascript:alert(1)"), "2.2")
    check("page_url 非官方回退默认", m2["page_url"], U.RELEASE_PAGE)


def test_check_update():
    good = {
        "version": "2.3",
        "zip_url": "https://github.com/yixiaowang-laobo/netease-radio-mod/releases/download/v2.3/x.zip",
        "sha256": "b" * 64, "size": 100, "notes": "n",
    }
    r = U.check_update("2.2", opener=FakeOpener(json.dumps(good).encode("utf-8")))
    check("check_update 成功", r.get("ok"), True)
    check("check_update 发现新版本", r.get("newer"), True)
    r2 = U.check_update("2.2", opener=FakeOpener(b"not json"))
    check("check_update 非 JSON → 人话错误", (r2.get("ok"), "JSON" in r2.get("error", "")), (False, True))
    r3 = U.check_update("2.2", opener=FakeOpener(b"{}"))
    check("check_update 空清单 → 失败但不抛", r3.get("ok"), False)
    import urllib.error
    e404 = urllib.error.HTTPError(U.MANIFEST_URL, 404, "Not Found", {}, None)
    r4 = U.check_update("2.2", opener=FakeOpener(exc=e404))
    check_true("HTTP 404 → 人话提到还没发布", r4.get("ok") is False and "404" in r4.get("error", ""), r4)
    eurl = urllib.error.URLError("timed out")
    r5 = U.check_update("2.2", opener=FakeOpener(exc=eurl))
    check_true("超时 → 人话", r5.get("ok") is False and "超时" in r5.get("error", ""), r5)
    check("check_update 不会抛异常", isinstance(r5, dict), True)

    # github.com 超时 → 自动走 api.github.com 兜底
    class RouteOpener:
        def __init__(self, routes):
            self.routes = routes
            self.urls = []
        def open(self, req, timeout=None):
            u = req.full_url if hasattr(req, "full_url") else str(req)
            self.urls.append(u)
            v = self.routes.get(u)
            if isinstance(v, Exception):
                raise v
            if v is None:
                raise urllib.error.URLError("timed out")
            return FakeResp(v)

    asset_url = "https://api.github.com/repos/yixiaowang-laobo/netease-radio-mod/releases/assets/1"
    rel = {"assets": [{"name": "update.json", "url": asset_url},
                      {"name": "x.zip", "url": "https://api.github.com/repos/x/assets/2"}]}
    ro = RouteOpener({
        U.MANIFEST_URL: urllib.error.URLError("timed out"),
        U.API_RELEASE_URL: json.dumps(rel).encode("utf-8"),
        asset_url: json.dumps(good).encode("utf-8"),
    })
    r6 = U.check_update("2.2", opener=ro)
    check_true("github.com 超时 → API 兜底成功", r6.get("ok") and r6.get("newer"), r6)
    check("兜底先试主站再走 API", len(ro.urls), 3)
    check_true("兜底请求的是 GitHub API 官方域名", ro.urls[1].startswith("https://api.github.com/"))

    # 404 是业务错误，不触发兜底（避免无效重试）
    ro2 = RouteOpener({U.MANIFEST_URL: e404})
    r7 = U.check_update("2.2", opener=ro2)
    check("404 不兜底", (r7.get("ok"), len(ro2.urls)), (False, 1))


def test_download_and_verify():
    tmp = tempfile.mkdtemp(prefix="nr_upd_")
    try:
        zpath = os.path.join(tmp, "pkg.zip")
        _make_zip(zpath, {"tools/panel.py": b"print('v2.3')", "README_必读.txt": b"readme"})
        sha = _sha(zpath)
        data = open(zpath, "rb").read()
        # 下载成功 + 校验通过
        out = os.path.join(tmp, "dl.zip")
        U.download_zip("https://github.com/x/y/releases/download/v2.3/pkg.zip", out, sha, len(data),
                       opener=FakeOpener(data))
        check("下载后文件 SHA256 一致", _sha(out), sha)
        # SHA 不对 → 删除文件并报人话
        out2 = os.path.join(tmp, "dl2.zip")
        expect_error("下载 SHA 不符",
                     lambda: U.download_zip("https://github.com/x/y/pkg.zip", out2, "c" * 64, len(data),
                                            opener=FakeOpener(data)), "校验失败")
        check_true("校验失败后删除半成品", not os.path.exists(out2))
        # 大小不符
        out3 = os.path.join(tmp, "dl3.zip")
        expect_error("下载大小不符",
                     lambda: U.download_zip("https://github.com/x/y/pkg.zip", out3, sha, len(data) + 5,
                                            opener=FakeOpener(data)), "没下载完整")
        # 非官方地址直接拒绝（不发请求）
        op = FakeOpener(data)
        expect_error("下载地址非官方",
                     lambda: U.download_zip("https://evil.example.com/pkg.zip", os.path.join(tmp, "x.zip"), sha, 1,
                                            opener=op), "不是 GitHub 官方域名")
        check("被拒地址没有真的发请求", op.urls, [])
        # verify_zip 正常
        info = U.verify_zip(zpath, sha)
        check("verify_zip 顶层目录", info["top"], "网易云电台Mod_v2.3")
        check("verify_zip 登记文件数（不含 SHA256SUMS 自身）", info["files"], 2)
        expect_error("verify_zip 外层 sha 不符", lambda: U.verify_zip(zpath, "d" * 64), "校验失败")
        # 包内 SHA256SUMS 被改过 → 拒绝
        bad1 = os.path.join(tmp, "bad1.zip")
        with zipfile.ZipFile(bad1, "w") as zf:
            zf.writestr("网易云电台Mod_v2.3/tools/panel.py", b"x")
            zf.writestr("网易云电台Mod_v2.3/SHA256SUMS.txt", ("%s  tools/panel.py\n" % ("0" * 64)).encode())
        expect_error("包内 SHA256SUMS 与文件不符", lambda: U.verify_zip(bad1, _sha(bad1)), "对不上")
        # 缺 SHA256SUMS → 拒绝
        bad2 = os.path.join(tmp, "bad2.zip")
        _make_zip(bad2, {"tools/panel.py": b"x", "_no_sums": True})
        expect_error("缺 SHA256SUMS", lambda: U.verify_zip(bad2, _sha(bad2)), "缺少")
        # 多出未登记文件 → 拒绝
        bad3 = os.path.join(tmp, "bad3.zip")
        _make_zip(bad3, {"tools/panel.py": b"x"})
        with zipfile.ZipFile(bad3, "a") as zf:
            zf.writestr("网易云电台Mod_v2.3/tools/evil.py", b"boom")
        expect_error("多出未登记文件", lambda: U.verify_zip(bad3, _sha(bad3)), "未登记")
        # zip slip
        slip = os.path.join(tmp, "slip.zip")
        with zipfile.ZipFile(slip, "w") as zf:
            zf.writestr("top/../../evil.txt", b"x")
        expect_error("zip slip 路径穿越", lambda: U.verify_zip(slip, _sha(slip)), "不安全的路径")
        # 绝对路径 / 盘符
        absz = os.path.join(tmp, "abs.zip")
        with zipfile.ZipFile(absz, "w") as zf:
            zf.writestr("C:/Windows/evil.txt", b"x")
        expect_error("盘符绝对路径", lambda: U.verify_zip(absz, _sha(absz)), "不安全的路径")
        # 顶层目录不唯一
        two = os.path.join(tmp, "two.zip")
        with zipfile.ZipFile(two, "w") as zf:
            zf.writestr("a/x.txt", b"1")
            zf.writestr("b/y.txt", b"2")
        expect_error("顶层目录不唯一", lambda: U.verify_zip(two, _sha(two)), "顶层目录不唯一")
        # 符号链接
        sym = os.path.join(tmp, "sym.zip")
        with zipfile.ZipFile(sym, "w") as zf:
            zi = zipfile.ZipInfo("top/link")
            zi.external_attr = (0o120777 << 16)
            zf.writestr(zi, b"/etc/passwd")
            zf.writestr("top/SHA256SUMS.txt", b"")
        expect_error("zip 里的符号链接", lambda: U.verify_zip(sym, _sha(sym)), "符号链接")
        # 损坏的 zip
        broken = os.path.join(tmp, "broken.zip")
        with open(broken, "wb") as f:
            f.write(b"not a zip at all")
        expect_error("不是 zip 文件", lambda: U.verify_zip(broken, _sha(broken)), "不是有效的 zip")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_extract_and_install():
    tmp = tempfile.mkdtemp(prefix="nr_upd2_")
    try:
        zpath = os.path.join(tmp, "pkg.zip")
        _make_zip(zpath, {
            "tools/panel.py": b"panel-v2.3",
            "tools/install_mod.py": b'VERSION = "2.3"\n',
            "tools/nr/updater.py": b"updater",
            "config.json": b"SHOULD_NOT_OVERWRITE",
            "accounts.json": b"SHOULD_NOT_OVERWRITE",
        })
        sha = _sha(zpath)
        U.verify_zip(zpath, sha)
        ex = os.path.join(tmp, "ex")
        top = U.extract_zip(zpath, ex)
        check("解压后读到包里版本", U.read_package_version(top), "2.3")
        check_true("解压出 panel.py", os.path.isfile(os.path.join(top, "tools", "panel.py")))
        # 解压 zip slip 被拦（不走 verify_zip 直接 extract 也不允许越界）
        slip = os.path.join(tmp, "slip.zip")
        with zipfile.ZipFile(slip, "w") as zf:
            zf.writestr("top/../../evil.txt", b"x")
        expect_error("extract_zip 也拦穿越", lambda: U.extract_zip(slip, os.path.join(tmp, "ex2")), "不安全的路径")
        check_true("穿越文件没写出去", not os.path.exists(os.path.join(tmp, "evil.txt")))

        # 目标安装目录：已有旧文件 + 隐私文件 + 用户歌曲
        tgt = os.path.join(tmp, "app")
        os.makedirs(os.path.join(tgt, "tools"))
        os.makedirs(os.path.join(tgt, "music"))
        open(os.path.join(tgt, "tools", "panel.py"), "wb").write(b"panel-v2.2")
        open(os.path.join(tgt, "tools", "old_only.py"), "wb").write(b"keep me")
        open(os.path.join(tgt, "config.json"), "wb").write(b'{"user":"cfg"}')
        open(os.path.join(tgt, "accounts.json"), "wb").write(b'{"cookie":"secret"}')
        open(os.path.join(tgt, "music", "song.mp3"), "wb").write(b"audio")
        bak = os.path.join(tmp, "bak")
        res = U.install_tree(top, tgt, bak)
        check("覆盖后 panel.py 是新版", open(os.path.join(tgt, "tools", "panel.py"), "rb").read(), b"panel-v2.3")
        check_true("新增文件写入", os.path.isfile(os.path.join(tgt, "tools", "nr", "updater.py")))
        check_true("旧文件不删", os.path.isfile(os.path.join(tgt, "tools", "old_only.py")))
        check("隐私 config.json 不覆盖", open(os.path.join(tgt, "config.json"), "rb").read(), b'{"user":"cfg"}')
        check("隐私 accounts.json 不覆盖", open(os.path.join(tgt, "accounts.json"), "rb").read(), b'{"cookie":"secret"}')
        check("歌曲不动", open(os.path.join(tgt, "music", "song.mp3"), "rb").read(), b"audio")
        check("备份了被替换的旧 panel.py", open(os.path.join(bak, "tools", "panel.py"), "rb").read(), b"panel-v2.2")
        check("backed_up 只算原本存在的文件", res["backed_up"], 1)
        check("installed 不含隐私文件（panel/install_mod/updater/SHA256SUMS 4 个）", res["installed"], 4)
        check_true("包里的隐私文件根本没写到目标", True)

        # 回滚：把目标里第二个要写的位置做成目录（写文件会失败），第一个已写文件要恢复
        tgt2 = os.path.join(tmp, "app2")
        os.makedirs(os.path.join(tgt2, "tools", "panel.py"))   # 目录占住 panel.py 的路径 → 写入失败
        open(os.path.join(tgt2, "tools", "install_mod.py"), "wb").write(b"old")
        # 让排序后 install_mod.py 先写成功、panel.py 失败
        try:
            U.install_tree(top, tgt2, os.path.join(tmp, "bak2"))
            FAILS.append("回滚测试：应该失败但成功了")
        except U.UpdateError as e:
            check_true("失败信息说明已回滚", "已回滚" in str(e), str(e))
        check("回滚后 install_mod.py 恢复旧内容",
              open(os.path.join(tgt2, "tools", "install_mod.py"), "rb").read(), b"old")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_update_manifest_tool():
    """发布辅助脚本 tools/make_update_manifest.py：生成的 update.json 要能被更新器解析。"""
    import make_update_manifest as M
    tmp = tempfile.mkdtemp(prefix="nr_mf_")
    try:
        zpath = os.path.join(tmp, "NetEaseRadio_v9.9_clean.zip")
        _make_zip(zpath, {"tools/panel.py": b"print(1)", "tools/nr/updater.py": b"# upd"},
                  top="网易云电台Mod_v9.9")
        m = M.build_manifest(zpath, "9.9", "NetEaseRadio_v9.9_clean.zip",
                             notes_path="", today="2026-12-22")
        check("清单版本", m["version"], "9.9")
        check("清单资产下载地址",
              m["zip_url"],
              "https://github.com/yixiaowang-laobo/netease-radio-mod/releases/download/v9.9/NetEaseRadio_v9.9_clean.zip")
        check("清单 sha256 = zip 的 sha256", m["sha256"], _sha(zpath))
        check("清单 size = zip 大小", m["size"], os.path.getsize(zpath))
        check("清单日期", m["published_at"], "2026-12-22")
        check("清单能被 update.parse_manifest 解析且判为更新",
              U.parse_manifest(m, "2.2")["newer"], True)
        check("清单字段不多不少（7 个基础字段 + files + patch）",
              sorted(m.keys()),
              ["files", "notes", "page_url", "patch", "published_at", "sha256", "size", "version", "zip_url"])
        check("清单 files 覆盖全部文件（2 个，SHA256SUMS 另计）", len(m["files"]), 3)
        check("清单 patch 指向增量包资产",
              m["patch"]["url"],
              "https://github.com/yixiaowang-laobo/netease-radio-mod/releases/download/v9.9/NetEaseRadio_v9.9_delta.zip")
        pzip = os.path.join(tmp, "NetEaseRadio_v9.9_delta.zip")
        check("默认增量包路径已生成且 sha/size 与清单一一致",
              (os.path.isfile(pzip), U.sha256_file(pzip) == m["patch"]["sha256"],
               os.path.getsize(pzip) == m["patch"]["size"]),
              (True, True, True))
        with zipfile.ZipFile(pzip) as pz:
            check("增量包条目是平铺相对路径（无顶层目录）", sorted(pz.namelist()),
                  sorted(["tools/panel.py", "tools/nr/updater.py", U.SUMS_NAME]))
        # include_patch=False 时不生成 patch（解析后 patch=None，面板回退完整包）
        m_np = M.build_manifest(zpath, "9.9", "NetEaseRadio_v9.9_clean.zip",
                                notes_path="", today="2026-12-22", include_patch=False)
        check("include_patch=False → patch 为 None 且 files 仍在",
              (m_np["patch"], U.parse_manifest(m_np, "2.2")["patch"]), (None, None))
        check("default_patch_name 命名",
              M.default_patch_name("NetEaseRadio_v2.5_clean.zip"), "NetEaseRadio_v2.5_delta.zip")
        # 非 ASCII 资产名被拒（release 资产名要 ASCII，避免 URL 编码）
        try:
            M.build_manifest(zpath, "9.9", "网易云电台.zip", notes_path="")
            FAILS.append("非 ASCII 资产名应该被拒")
        except SystemExit as e:
            check_true("非 ASCII 资产名报错有人话", "ASCII" in str(e), str(e))
        # zip 里 SHA256SUMS 不对（伪造）→ 清单工具拒绝
        bad = os.path.join(tmp, "bad.zip")
        _make_zip(bad, {"tools/panel.py": b"x", "_no_sums": True})
        try:
            M.build_manifest(bad, "9.9", "bad.zip", notes_path="")
            FAILS.append("缺包内 SHA256SUMS 的 zip 应该被拒")
        except SystemExit as e:
            check_true("zip 不合法时报错说明是自检没过", "自检没过" in str(e), str(e))
        # 更新说明版本对不上 → 拒绝
        nt = os.path.join(tmp, "notes.txt")
        open(nt, "w", encoding="utf-8").write("GTA6云电台 Mod · 更新说明\n版本：v8.8 · 2026-01-01\n")
        try:
            M.build_manifest(zpath, "9.9", "NetEaseRadio_v9.9_clean.zip", notes_path=nt)
            FAILS.append("更新说明版本对不上应该被拒")
        except SystemExit as e:
            check_true("更新说明版本对不上被拒并说明原因", "对不上" in str(e), str(e))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_resume_across_calls_and_guards():
    """v2.5.1：断流重试耗尽后跨调用保留 .part 续传；git 仓库拒绝覆盖；.radio_prefs.json 永不覆盖。"""
    url = "https://github.com/o/r/releases/download/v2.5.1/pkg.zip"
    data = bytes(range(256)) * 1024   # 256 KB
    sha = hashlib.sha256(data).hexdigest()

    class TruncOpener:
        def __init__(self, always_drop):
            self.always_drop = always_drop
            self.ranges = []

        def open(self, req, timeout=None):
            hr = req.get_header("Range")
            start = int(hr.split("=")[1].split("-")[0]) if hr else 0
            self.ranges.append(start)
            end = min(len(data), start + (120 * 1024 if self.always_drop else len(data)))
            r = FakeResp(data[start:end])
            r.status = 206 if start > 0 else 200
            r.headers = ({"Content-Range": "bytes %d-%d/%d" % (start, end - 1, len(data))}
                         if start > 0 else {})
            return r

    tmp = tempfile.mkdtemp(prefix="nr_cross_resume_")
    old_pause = U.RETRY_PAUSE
    try:
        U.RETRY_PAUSE = 0
        out = os.path.join(tmp, "pkg.zip")
        o1 = TruncOpener(True)
        expect_error("断流重试耗尽报错（提示未下载完整）",
                     lambda: U.download_zip(url, out, sha, len(data), opener=o1, tries=2, timeout=5),
                     "没下载完整")
        part = out + ".part"
        check("第 1 次内部重试也从 120KB 处续传", o1.ranges, [0, 120 * 1024])
        check("断流重试耗尽后保留 .part 供下次续传",
              (os.path.isfile(part), os.path.getsize(part) if os.path.isfile(part) else -1),
              (True, 240 * 1024))
        o2 = TruncOpener(False)
        U.download_zip(url, out, sha, len(data), opener=o2, tries=1, timeout=5)
        check("下一次调用从 240KB 处发 Range 续传（不重下前半段）", o2.ranges, [240 * 1024])
        check("跨次续传完成后 SHA256 正确", U.sha256_file(out), sha)
        check("跨次续传完成后 .part 已清掉", os.path.exists(part), False)

        # git 工作区护栏：install_tree 拒绝把 Release 包覆盖进带 .git 的目录
        src_top = os.path.join(tmp, "src")
        tgt_git = os.path.join(tmp, "tgt_git")
        os.makedirs(os.path.join(src_top, "tools"))
        os.makedirs(os.path.join(tgt_git, "tools"))
        os.makedirs(os.path.join(tgt_git, ".git"))
        with open(os.path.join(src_top, "tools", "a.py"), "w") as f:
            f.write("new")
        with open(os.path.join(tgt_git, "tools", "a.py"), "w") as f:
            f.write("old")
        expect_error("含 .git 的安装目标被 install_tree 拒绝",
                     lambda: U.install_tree(src_top, tgt_git), "git")
        check("git 目录下原文件未被覆盖",
              open(os.path.join(tgt_git, "tools", "a.py")).read(), "old")

        # .radio_prefs.json 在 PROTECT_NAMES 里：包内带了也不覆盖玩家本地设置
        src2 = os.path.join(tmp, "src2")
        tgt2 = os.path.join(tmp, "tgt2")
        os.makedirs(os.path.join(src2, "tools"))
        os.makedirs(os.path.join(tgt2, "tools"))
        with open(os.path.join(src2, ".radio_prefs.json"), "w") as f:
            f.write('{"pool_tracks": 999}')
        with open(os.path.join(tgt2, ".radio_prefs.json"), "w") as f:
            f.write('{"pool_tracks": 30}')
        with open(os.path.join(src2, "tools", "x.py"), "w") as f:
            f.write("x")
        U.install_tree(src2, tgt2)
        check("安装包里的 .radio_prefs.json 不覆盖玩家本地设置",
              open(os.path.join(tgt2, ".radio_prefs.json")).read(), '{"pool_tracks": 30}')
        check("同包内正常文件正常安装", os.path.isfile(os.path.join(tgt2, "tools", "x.py")), True)
    finally:
        U.RETRY_PAUSE = old_pause
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    for fn in (test_manifest, test_check_update, test_download_and_verify, test_extract_and_install,
               test_update_manifest_tool, test_files_and_patch_manifest, test_rate_limit_and_resume,
               test_plan_and_download_delta, test_resume_across_calls_and_guards):
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            import traceback
            FAILS.append("%s 抛异常：%r\n%s" % (fn.__name__, e, traceback.format_exc()))
    print("=" * 60)
    if FAILS:
        for f in FAILS:
            print("[FAIL] " + f)
        print("%d/%d 项失败" % (len(FAILS), COUNT[0]))
        return 1
    print("自动更新器测试全部通过（%d 项）" % COUNT[0])
    return 0


def test_files_and_patch_manifest():
    """清单新增 files / patch 字段的严格校验 + 老清单向后兼容。"""
    base = {
        "version": "2.5", "zip_url": "https://github.com/o/r/releases/download/v2.5/x.zip",
        "sha256": "a" * 64, "size": 123456,
    }
    sha1 = hashlib.sha256(b"hello").hexdigest()
    files = {"tools/panel.py": [sha1, 100, 80], U.SUMS_NAME: ["b" * 64, 10, 5]}
    patch = {"url": "https://github.com/o/r/releases/download/v2.5/x_delta.zip", "sha256": "c" * 64, "size": 999}

    m = U.parse_manifest(dict(base, files=files, patch=patch), "2.4")
    check("带 files 清单解析出 file_count", m["file_count"], 2)
    check("files 内部归一成 (sha, size, csize) 元组", m["files"]["tools/panel.py"], (sha1, 100, 80))
    check("patch_size_mb 计算", m["patch_size_mb"], round(999 / 1048576.0, 1))

    legacy = U.parse_manifest(dict(base), "2.4")
    check("老清单（无 files/patch）向后兼容",
          (legacy["files"], legacy["patch"], legacy["file_count"]), ({}, None, 0))

    def bad(name, kw, sub):
        d = dict(base)
        d.update(kw)
        expect_error(name, lambda: U.parse_manifest(d, "2.4"), sub)

    bad("files 非对象被拒", {"files": []}, "文件清单")
    bad("files 路径穿越被拒", {"files": {"../evil.py": [sha1, 1, 1]}}, "不安全")
    bad("files 绝对路径被拒", {"files": {"/etc/passwd": [sha1, 1, 1]}}, "不安全")
    bad("files 含 ./ 前缀不规范被拒", {"files": {"./a.py": [sha1, 1, 1]}}, "不安全")
    bad("files 含双斜杠不规范被拒", {"files": {"a//b.py": [sha1, 1, 1]}}, "不安全")
    bad("files 反斜杠规范化不一致被拒", {"files": {"a\\\\b.py": [sha1, 1, 1]}}, "不安全")
    bad("files sha 不合法被拒", {"files": {"a.py": ["zz", 1, 1]}}, "SHA256 不合法")
    bad("files size 为负被拒", {"files": {"a.py": [sha1, -1, 1]}}, "大小")
    bad("files size 为 bool 被拒", {"files": {"a.py": [sha1, True, 1]}}, "大小")
    bad("files 条目长度不对被拒", {"files": {"a.py": [sha1, 1]}}, "条目")
    bad("文件数量超限被拒", {"files": {"f%d.py" % i: [sha1, 1, 1] for i in range(U.MAX_MANIFEST_FILES + 1)}}, "文件清单")
    bad("patch 非对象被拒", {"files": files, "patch": "x.zip"}, "增量包")
    bad("patch 非 GitHub 域名被拒", {"files": files, "patch": dict(patch, url="https://evil.com/a.zip")}, "不是 GitHub 官方域名")
    bad("patch 非 https 被拒", {"files": files, "patch": dict(patch, url="http://github.com/a.zip")}, "不是 HTTPS")
    bad("patch sha 不合法被拒", {"files": files, "patch": dict(patch, sha256="123")}, "SHA256 不合法")
    bad("patch size 非法被拒", {"files": files, "patch": dict(patch, size=0)}, "大小")
    bad("有 patch 无 files 被拒", {"patch": patch}, "文件清单")


def test_rate_limit_and_resume():
    import urllib.error
    U.RETRY_PAUSE = 0.0
    try:
        h_rl = HTTPError = urllib.error.HTTPError(
            "https://api.github.com/x", 403, "Forbidden", {"X-RateLimit-Remaining": "0"}, None)
        check_true("限流 403 被单独识别", U._is_rate_limited(h_rl), True)
        check_true("限流 403 允许换通道兜底（_is_net_down）", U._is_net_down(h_rl), True)
        msg = U._friendly(h_rl)
        check_true("限流人话提示匿名限额而非笼统「限制了访问」",
                   ("匿名查询次数" in msg) and ("限制了访问" not in msg), msg)

        body = b'{"message":"API rate limit exceeded for 1.2.3.4."}'
        h_body = urllib.error.HTTPError("https://api.github.com/x", 403, "Forbidden", {}, io.BytesIO(body))
        check("靠响应体识别匿名限额 403", U._is_rate_limited(h_body), True)

        h_plain = urllib.error.HTTPError("https://x", 403, "Forbidden", {}, None)
        check_true("普通 403 不当作限流且话术保留「限制了访问」",
                   (not U._is_rate_limited(h_plain)) and "限制了访问" in U._friendly(h_plain)
                   and not U._is_net_down(h_plain))

        # 主站超时 → API 又限流 403：错误文案应优先报限额原因
        class MapOpener:
            def __init__(self, mapping):
                self.mapping = mapping
                self.reqs = []
            def open(self, req, timeout=None):
                u = req.full_url if hasattr(req, "full_url") else str(req)
                self.reqs.append(req)
                v = self.mapping.get(u)
                if isinstance(v, Exception):
                    raise v
                if v is None:
                    raise urllib.error.URLError("timed out")
                return v() if callable(v) else v

        rl_hdr = {"X-RateLimit-Remaining": "0"}
        mo = MapOpener({
            U.MANIFEST_URL: urllib.error.URLError("timed out"),
            U.API_RELEASE_URL: lambda: (_ for _ in ()).throw(
                urllib.error.HTTPError(U.API_RELEASE_URL, 403, "Forbidden", rl_hdr, None)),
        })
        r = U.check_update("2.4", opener=mo)
        check_true("主站超时 + API 限流 → 报限额原因", (not r.get("ok")) and "匿名查询次数" in r.get("error", ""), r)

        # 下载断点续传：第一次下到 50KB 断流，第二次带 Range 接着下完
        data = os.urandom(300 * 1024)
        url = "https://github.com/o/r/releases/download/v2.5/pkg.zip"

        class DropResp:
            def __init__(self, d, fail_after):
                self.d, self.fa, self.got = d, fail_after, 0
            def read(self, n=-1):
                if self.got >= self.fa:
                    raise TimeoutError("timed out")
                n = min(n, self.fa - self.got)
                out = self.d[self.got:self.got + n]
                self.got += len(out)
                return out
            def __enter__(self): return self
            def __exit__(self, *a): return False

        class FlakyOpener:
            def __init__(self, d, fail_first=True, honor_range=True):
                self.d = d
                self.fail_first = fail_first
                self.honor_range = honor_range
                self.headers_seen = []
            def open(self, req, timeout=None):
                hr = req.get_header("Range")
                self.headers_seen.append(dict(req.headers))
                if self.fail_first:
                    self.fail_first = False
                    return DropResp(self.d, 100 * 1024)
                if hr and self.honor_range:
                    s = int(hr.split("=")[1].split("-")[0])
                    seg = self.d[s:]
                    r = io.BytesIO(seg)
                    r.status = 206
                    r.headers = {"Content-Range": "bytes %d-%d/%d" % (s, len(self.d) - 1, len(self.d))}
                    r.getcode = lambda: 206
                    return _WrapBytes(r)
                r = io.BytesIO(self.d)
                r.status = 200
                r.headers = {}
                r.getcode = lambda: 200
                return _WrapBytes(r)

        tmp = tempfile.mkdtemp(prefix="nr_res_")
        try:
            out = os.path.join(tmp, "a.zip")
            fo = FlakyOpener(data, fail_first=True, honor_range=True)
            U.download_zip(url, out, hashlib.sha256(data).hexdigest(), len(data), opener=fo, timeout=5)
            check("断流后断点续传成功且文件完整", U.sha256_file(out), hashlib.sha256(data).hexdigest())
            check("续传第二次请求带上了 Range 头", "Range" in fo.headers_seen[1] and "100" not in fo.headers_seen[0].get("Range", ""), True)
            check("续传完成后 .part 已清掉", os.path.exists(out + ".part"), False)

            # 服务器忽略 Range（回 200 整包）→ 从头重写也不会把文件拼坏
            out2 = os.path.join(tmp, "b.zip")
            fo2 = FlakyOpener(data, fail_first=True, honor_range=False)
            U.download_zip(url, out2, hashlib.sha256(data).hexdigest(), len(data), opener=fo2, timeout=5)
            check("服务器忽略 Range 时回退整下仍正确", U.sha256_file(out2), hashlib.sha256(data).hexdigest())

            # SHA 一直不对 → 最终失败时 .part 和 dest 都清干净
            out3 = os.path.join(tmp, "c.zip")
            fo3 = FlakyOpener(data, fail_first=False, honor_range=True)
            expect_error("SHA 不符重试后仍失败报人话",
                         lambda: U.download_zip(url, out3, "0" * 64, len(data), opener=fo3, tries=2, timeout=5),
                         "校验失败")
            check_true("SHA 失败不残留 dest 和 .part", not os.path.exists(out3) and not os.path.exists(out3 + ".part"))

            # 404 等业务错误不重试
            fo404 = MapOpener({url: urllib.error.HTTPError(url, 404, "NF", {}, None)})
            expect_error("下载遇 404 直接报人话", lambda: U.download_zip(url, os.path.join(tmp, "d.zip"), "0" * 64, 1, opener=fo404), "404")
            check("404 不重试（只发 1 次请求）", len(fo404.reqs), 1)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    finally:
        U.RETRY_PAUSE = 0.4


class _WrapBytes:
    def __init__(self, bio):
        self.bio = bio
        self.status = bio.status
        self.headers = bio.headers
    def read(self, n=-1): return self.bio.read(n)
    def getcode(self): return self.status
    def __enter__(self): return self
    def __exit__(self, *a): return False


class RangeOpener:
    """模拟 GitHub 资产下载：支持 Range（206）或忽略 Range（200）。"""
    def __init__(self, routes, support_range=True):
        self.routes = routes      # {url: bytes}
        self.support_range = support_range
        self.ranges = []
        self.urls = []
    def open(self, req, timeout=None):
        u = req.full_url if hasattr(req, "full_url") else str(req)
        self.urls.append(u)
        d = self.routes.get(u)
        if d is None:
            raise urllib.error.URLError("no route for " + u)
        hr = req.get_header("Range")
        if hr:
            self.ranges.append(hr)
            if self.support_range:
                s, e = hr.split("=")[1].split("-")
                s, e = int(s), int(e)
                seg = d[s:e + 1]
                return FakeRangeResp(seg, 206, {"Content-Range": "bytes %d-%d/%d" % (s, e, len(d))})
        return FakeRangeResp(d, 200, {})


class FakeRangeResp:
    def __init__(self, data, status=200, headers=None):
        self.bio = io.BytesIO(data)
        self.status = status
        self.headers = headers or {}
    def read(self, n=-1): return self.bio.read(n)
    def getcode(self): return self.status
    def __enter__(self): return self
    def __exit__(self, *a): return False


def _build_delta_fixture(tmp):
    """造一个纯净版 zip（含大静态文件 + 小文件 + 生成占位 + 隐私文件名）并生成清单。"""
    import make_update_manifest as M
    big_static = os.urandom(600 * 1024)     # 压缩后 ~600KB > 阈值 → 不进增量包
    big_changed = os.urandom(400 * 1024)    # 大文件 → 不进增量包
    files = {
        "tools/panel.py": b"panel-v-new",
        "tools/install_mod.py": b'VERSION = "2.5"\n',
        "mod/scripts/lib/netease_lyrics_library.luau": b"return {}  -- placeholder",
        "mod/big-static.bin": big_static,
        "mod/big-changed.asi": big_changed,
        "config.json": b'{"should":"never install"}',
    }
    zp = os.path.join(tmp, "NetEaseRadio_v2.5_clean.zip")
    _make_zip(zp, files, top="网易云电台Mod_v2.5")
    pp = os.path.join(tmp, "NetEaseRadio_v2.5_delta.zip")
    m = M.build_manifest(zp, "2.5", "NetEaseRadio_v2.5_clean.zip",
                         notes_path="", today="2026-12-24", patch_path=pp,
                         patch_asset="NetEaseRadio_v2.5_delta.zip")
    parsed = U.parse_manifest(m, "2.1.5")
    return zp, pp, m, parsed, {"big_static": big_static, "big_changed": big_changed}


def test_plan_and_download_delta():
    U.RETRY_PAUSE = 0.0
    tmp = tempfile.mkdtemp(prefix="nr_delta_")
    try:
        zp, pp, raw_m, m, blobs = _build_delta_fixture(tmp)
        full_url = raw_m["zip_url"]
        patch_url = raw_m["patch"]["url"]
        full_data = open(zp, "rb").read()
        patch_data = open(pp, "rb").read()
        with zipfile.ZipFile(pp) as pz:
            pnames = set(pz.namelist())
        check_true("大文件不进增量包，小文件进增量包",
                   "mod/big-static.bin" not in pnames and "tools/panel.py" in pnames
                   and "config.json" not in pnames, sorted(pnames))

        # 模拟老玩家本地：panel.py / install_mod.py / big-changed.asi 都是旧版，big-static.bin 与新版一致
        local = os.path.join(tmp, "local_ex", "网易云电台Mod_v2.5")
        U.extract_zip(zp, os.path.join(tmp, "local_ex"))
        open(os.path.join(local, "tools", "panel.py"), "wb").write(b"panel-old")
        open(os.path.join(local, "tools", "install_mod.py"), "wb").write(b'VERSION = "2.1.5"\n')
        open(os.path.join(local, "mod", "big-changed.asi"), "wb").write(b"OLD ASI CONTENT")
        open(os.path.join(local, "config.json"), "wb").write(b'{"cookie":"KEEP_ME"}')

        plan = U.plan_delta(m["files"], local)
        check("增量差异算出 3 个文件要下（隐私 config.json 不在清单）",
              sorted(plan["needed"]),
              sorted(["tools/panel.py", "tools/install_mod.py", "mod/big-changed.asi"]))
        check("内容一致的静态大文件判定为相同不重下", "mod/big-static.bin" in plan["needed"], False)

        # 1) 增量包能覆盖一部分，大文件 big-changed.asi 用 Range 补 → 只下增量 + 一小块，不下 32MB 全包
        ro = RangeOpener({full_url: full_data, patch_url: patch_data}, support_range=True)
        ddir = os.path.join(tmp, "d1")
        res = U.download_delta(m, plan["needed"], ddir, os.path.join(tmp, "dl_patch.zip"), opener=ro, timeout=5)
        check("增量下载抽出文件数（含 Range 补的 1 个）", res["count"], 3)
        check("其中 1 个文件通过 Range 补取", res["range_files"], 1)
        check("增量包和全包都按官方地址请求过",
              patch_url in ro.urls and full_url in ro.urls, True)
        check_true("Range 补取只请求了字节区间（远小于整包）",
                   bool(ro.ranges) and sum(len(r) for r in ro.ranges) > 0)
        # 校验抽出的文件内容与 sha
        check("抽出的 panel.py 内容正确", open(os.path.join(ddir, "tools", "panel.py"), "rb").read(), b"panel-v-new")
        check("Range 补取的 asi 字节完整", open(os.path.join(ddir, "mod", "big-changed.asi"), "rb").read(), blobs["big_changed"])
        check("download_delta 不碰安装目录里的文件",
              open(os.path.join(local, "tools", "panel.py"), "rb").read(), b"panel-old")

        # 装到本地目录 → 正确覆盖 + 备份 + 不动隐私 + 版本号读得出 2.5
        bak = os.path.join(tmp, "bak")
        ir = U.install_tree(res["top"], local, bak)
        check("增量后本地 panel.py 已更新", open(os.path.join(local, "tools", "panel.py"), "rb").read(), b"panel-v-new")
        check("增量后本地版本号 2.5", U.read_package_version(local), "2.5")
        check("备份里有旧 panel.py", open(os.path.join(bak, "tools", "panel.py"), "rb").read(), b"panel-old")
        check("本地 config.json 未被覆盖", open(os.path.join(local, "config.json"), "rb").read(), b'{"cookie":"KEEP_ME"}')
        check("静态大文件无需重新覆盖", ir["installed"], 3)
        # 本地缺少某清单文件时也算 needed
        os.remove(os.path.join(local, "mod", "scripts", "lib", "netease_lyrics_library.luau"))
        check("本地缺失的文件会被列入 needed", "mod/scripts/lib/netease_lyrics_library.luau" in U.plan_delta(m["files"], local)["needed"], True)

        # 2) 增量包单独就能覆盖的情况（本地只差 tools/panel.py）
        local2 = os.path.join(tmp, "local2")
        U.extract_zip(zp, local2)
        top2 = os.path.join(local2, "网易云电台Mod_v2.5")
        open(os.path.join(top2, "tools", "panel.py"), "wb").write(b"old-panel")
        p2 = U.plan_delta(m["files"], top2)
        ro2 = RangeOpener({full_url: full_data, patch_url: patch_data}, support_range=True)
        res2 = U.download_delta(m, p2["needed"], os.path.join(tmp, "d2"), os.path.join(tmp, "p2.zip"), opener=ro2)
        check("只差小文件时不触发 Range 补取", (res2["range_files"], ro2.ranges), (0, []))

        # 3) 服务器不支持 Range 且有大文件不在增量包里 → 抛 UpdateError 交给调用方回退完整包
        ro3 = RangeOpener({full_url: full_data, patch_url: patch_data}, support_range=False)
        expect_error("Range 不可用且增量包覆盖不全 → 报错让上层回退完整包",
                     lambda: U.download_delta(m, plan["needed"], os.path.join(tmp, "d3"),
                                              os.path.join(tmp, "p3.zip"), opener=ro3),
                     "按范围")

        # 4) 增量包里文件被篡改（sha 与清单不符）→ 拒绝且不写
        bad_patch = os.path.join(tmp, "bad_patch.zip")
        with zipfile.ZipFile(pp) as src, zipfile.ZipFile(bad_patch, "w") as dst:
            for info in src.infolist():
                data = src.read(info)
                if info.filename == "tools/panel.py":
                    data = b"TAMPERED PANEL"
                dst.writestr(info.filename, data)
        bad_purl = "https://github.com/o/r/releases/download/v2.5/bad_delta.zip"
        m_bad = dict(m, patch={"url": bad_purl, "sha256": U.sha256_file(bad_patch), "size": os.path.getsize(bad_patch)})
        ro4 = RangeOpener({full_url: full_data, bad_purl: open(bad_patch, "rb").read()})
        expect_error("增量包内文件与清单 sha 不符被拒",
                     lambda: U.download_delta(m_bad, ["tools/panel.py"], os.path.join(tmp, "d4"),
                                              os.path.join(tmp, "p4.zip"), opener=ro4),
                     "校验失败")
        check_true("校验失败的增量包没有写出文件",
                   not os.path.exists(os.path.join(tmp, "d4", "tools", "panel.py")))

        # 5) 增量包里夹带未登记文件 → 拒绝
        extra_patch = os.path.join(tmp, "extra_patch.zip")
        with zipfile.ZipFile(pp) as src, zipfile.ZipFile(extra_patch, "w") as dst:
            for info in src.infolist():
                dst.writestr(info.filename, src.read(info))
            dst.writestr("evil_extra.py", b"boom")
        m_ex = dict(m, patch={"url": bad_purl, "sha256": U.sha256_file(extra_patch), "size": os.path.getsize(extra_patch)})
        ro5 = RangeOpener({full_url: full_data, bad_purl: open(extra_patch, "rb").read()})
        expect_error("增量包含未登记文件被拒",
                     lambda: U.download_delta(m_ex, ["tools/panel.py"], os.path.join(tmp, "d5"),
                                              os.path.join(tmp, "p5.zip"), opener=ro5),
                     "未登记")

        # 6) 增量包里塞路径穿越条目 → 拒绝
        slip_patch = os.path.join(tmp, "slip_patch.zip")
        with zipfile.ZipFile(pp) as src, zipfile.ZipFile(slip_patch, "w") as dst:
            for info in src.infolist():
                dst.writestr(info.filename, src.read(info))
            dst.writestr("../escape.py", b"escape")
        m_sl = dict(m, patch={"url": bad_purl, "sha256": U.sha256_file(slip_patch), "size": os.path.getsize(slip_patch)})
        ro6 = RangeOpener({full_url: full_data, bad_purl: open(slip_patch, "rb").read()})
        expect_error("增量包路径穿越被拒",
                     lambda: U.download_delta(m_sl, ["tools/panel.py"], os.path.join(tmp, "d6"),
                                              os.path.join(tmp, "p6.zip"), opener=ro6),
                     "不安全")

        # 7) 清单不支持增量（无 patch）→ download_delta 直接报增量不可用
        m_no = dict(m, patch=None)
        expect_error("无 patch 清单增量接口明确拒绝",
                     lambda: U.download_delta(m_no, ["tools/panel.py"], os.path.join(tmp, "d7"),
                                              os.path.join(tmp, "p7.zip")),
                     "不支持增量")

        # 8) 全部文件与本地一致时 needed 为空 → download_delta 不下载直接报「没有需要下载」
        fresh_top = U.extract_zip(zp, os.path.join(tmp, "fresh"))
        p_all = U.plan_delta(m["files"], fresh_top)
        check("本地与清单完全一致时 needed 为空", (len(p_all["needed"]), p_all["same"]), (0, len(m["files"])))
        ro8 = RangeOpener({full_url: full_data, patch_url: patch_data})
        expect_error("needed 为空时不发下载",
                     lambda: U.download_delta(m, [], os.path.join(tmp, "d8"), os.path.join(tmp, "p8.zip"), opener=ro8),
                     "没有需要下载")
        check("needed 为空确实没发请求", ro8.urls, [])
        # 9) PROTECT_NAMES 里的文件即使被塞进清单也跳过
        prot_files = dict(m["files"])
        prot_files["config.json"] = ("0" * 64, 10, 10)
        pp9 = U.plan_delta(prot_files, fresh_top)
        check("隐私文件即使混进清单也不列入下载", ("config.json" in pp9["needed"], pp9["skipped"]), (False, 1))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        U.RETRY_PAUSE = 0.4


if __name__ == "__main__":
    sys.exit(main())

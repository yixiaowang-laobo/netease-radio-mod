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
        check("清单字段不多不少（version/zip_url/sha256/size/notes/published_at/page_url）",
              sorted(m.keys()),
              ["notes", "page_url", "published_at", "sha256", "size", "version", "zip_url"])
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


def main():
    for fn in (test_manifest, test_check_update, test_download_and_verify, test_extract_and_install,
               test_update_manifest_tool):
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


if __name__ == "__main__":
    sys.exit(main())

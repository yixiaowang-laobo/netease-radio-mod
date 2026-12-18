# -*- coding: utf-8 -*-
"""离线单测：多音源适配层的纯函数（不联网、不读写玩家数据）。

覆盖（都是踩过坑 / 一改就静默坏的地方）：
  · 状态 key 前缀：网易云保持纯数字（老 state 零迁移），QQ `qq:<mid>`，酷狗 `kg:<hash 小写>`
  · SourceError 分类：永久不可用（vip / nocopyright / notfound）才写 seen，临时性的不拉黑
  · QQ 扫码：hash33（ptqrtoken）、qq_gtk（g_tk）、parse_ptui（ptuiCB 解析）
  · 酷狗签名：sign_web / sign_android / sign_key / sign_params_key、AES 往返、RSA 公钥解析
  · 酷狗云歌单 AES-CBC：加密→解密能还原（PKCS7 padding）
  · normalize_provider 各种写法归一
  · accounts：读写落在临时目录（用 NR_ACCOUNTS_DIR 覆盖），不碰真实 %APPDATA%
  · sync_radio 的池上限解析：--pool 0 不能被 or 吞掉（回归 v1.6.0 修复）

跑法：python tools\\test_sources.py   （check_repo.py 的 check_tests 会自动跑它）
"""
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

FAILS = []


def check(name, got, want):
    if got == want:
        print("OK    %s" % name)
    else:
        FAILS.append(name)
        print("FAIL  %s\n        期望 %r\n        实际 %r" % (name, want, got))


def check_true(name, cond, detail=""):
    if cond:
        print("OK    %s" % name)
    else:
        FAILS.append(name)
        print("FAIL  %s  %s" % (name, detail))


# ---------------------------------------------------------------- 1. key 前缀
def test_keys():
    from nr.sources import base, netease, qq, kugou
    check("make_key 网易云纯数字", base.make_key(netease.PREFIX, 12345), "12345")
    check("make_key 网易云已带空格/数字", base.make_key(netease.PREFIX, "12345"), "12345")
    check("make_key QQ 加前缀", base.make_key(qq.PREFIX, "0017K7gL4WYnw2"), "qq:0017K7gL4WYnw2")
    check("make_key QQ 已带前缀不重复", base.make_key(qq.PREFIX, "qq:0017K7gL4WYnw2"), "qq:0017K7gL4WYnw2")
    check("make_key 酷狗加前缀", base.make_key(kugou.PREFIX, "a6049aab"), "kg:a6049aab")
    check("make_key 酷狗已带前缀不重复", base.make_key(kugou.PREFIX, "kg:A604"), "kg:A604")
    check("strip_prefix QQ", base.strip_prefix("qq:abc", qq.PREFIX), "abc")
    check("strip_prefix 酷狗大小写", base.strip_prefix("KG:ABC", kugou.PREFIX), "ABC")
    check("strip_prefix 无前缀原样", base.strip_prefix("12345", qq.PREFIX), "12345")
    check("strip_prefix 空", base.strip_prefix("", kugou.PREFIX), "")
    check("三家 key 互不冲突", len({"12345", base.make_key("qq:", "12345"), base.make_key("kg:", "12345")}), 3)


# ---------------------------------------------------------------- 2. 异常分类
def test_errors():
    from nr.sources import base
    e = base.SourceError("需要 VIP", base.KIND_VIP)
    check("VIP 永久", e.permanent, True)
    check("无版权 永久", base.SourceError("x", base.KIND_NOCOPYRIGHT).permanent, True)
    check("不存在 永久", base.SourceError("x", base.KIND_NOTFOUND).permanent, True)
    check("风控 非永久", base.SourceError("x", base.KIND_RISK).permanent, False)
    check("网络 非永久", base.SourceError("x", base.KIND_NETWORK).permanent, False)
    check("登录 非永久", base.SourceError("x", base.KIND_AUTH).permanent, False)
    check("限流 非永久", base.SourceError("x", base.KIND_RATELIMIT).permanent, False)
    check("err_kind SourceError", base.err_kind(e), base.KIND_VIP)
    check("err_kind 普通异常", base.err_kind(ValueError("x")), base.KIND_OTHER)
    check("PERMANENT_KINDS", set(base.PERMANENT_KINDS),
          {base.KIND_VIP, base.KIND_NOCOPYRIGHT, base.KIND_NOTFOUND})
    check_true("KIND_LABEL 每种 kind 都有中文提示",
               all(k in base.KIND_LABEL for k in (
                   base.KIND_VIP, base.KIND_NOCOPYRIGHT, base.KIND_NOTFOUND, base.KIND_AUTH,
                   base.KIND_RISK, base.KIND_NETWORK, base.KIND_RATELIMIT, base.KIND_OTHER)))


# ---------------------------------------------------------------- 3. QQ 纯函数
def test_qq():
    from nr.sources import qq
    # hash33：h = (h<<5 + h + ord(c)) & 0x7fffffff
    check("hash33 空", qq.hash33(""), 0)
    check("hash33 'a'", qq.hash33("a"), ord("a"))
    h = 0
    for c in "testqrsig":
        h = ((h << 5) + h + ord(c)) & 0x7FFFFFFF
    check("hash33 多字符", qq.hash33("testqrsig"), h)
    # qq_gtk：seed 5381
    g = 5381
    for c in "abcdef":
        g += (g << 5) + ord(c)
    check("qq_gtk", qq.qq_gtk("abcdef"), g & 0x7FFFFFFF)
    check("qq_gtk 空 = 5381", qq.qq_gtk(""), 5381)
    # parse_ptui
    check("parse_ptui 等待", qq.parse_ptui("ptuiCB('66','0','','0','二维码未失效。', '')"),
          ("66", "", "二维码未失效。"))
    check("parse_ptui 成功",
          qq.parse_ptui("ptuiCB('0','0','https://ptlogin2.qq.com/check_sig?x=1','0','登录成功！', 'nick')"),
          ("0", "https://ptlogin2.qq.com/check_sig?x=1", "登录成功！"))
    check("parse_ptui 乱码", qq.parse_ptui("garbage"), ("", "", ""))
    check("parse_ptui None", qq.parse_ptui(None), ("", "", ""))
    # 前缀链必须包含兜底；且不能有 ogg（游戏内 Custom Radio 解码不了 ogg）
    for q, chain in qq.PREFIX_CHAIN.items():
        exts = [e for _, e in chain]
        check_true("QQ 前缀链 %s 有 mp3 兜底" % q, "mp3" in exts)
        check_true("QQ 前缀链 %s 不含 ogg" % q, "ogg" not in exts)
    # cookie 往返
    ck = "uin=123; qqmusic_key=W_X123; tmeLoginType=1"
    d = qq._cookie_dict(ck)
    check("QQ cookie 解析", d.get("uin"), "123")
    check("QQ cookie 往返", qq._cookie_dict(qq._cookie_str(d)), d)
    # _auth 判定
    src = qq.QQSource(ck)
    a = src._auth()
    check("QQ _auth uin", a["uin"], "123")
    check("QQ _auth key", a["musickey"], "W_X123")
    check("QQ _auth loginType=1", a["loginType"], "1")
    check("QQ 无 key 未登录", qq.QQSource("uin=123")._auth(), None)
    check("QQ 登录判定：有 musickey", src.fetch_account()["uid"], "123")
    check("QQ 未登录 fetch_account", qq.QQSource("").fetch_account(), None)
    check("QQ 未登录 user_playlists 抛 auth", _kind_of(lambda: qq.QQSource("").user_playlists("1")), "auth")


# ---------------------------------------------------------------- 4. 酷狗纯函数
def test_kugou():
    from nr.sources import kugou
    check("酷狗 md5", kugou.md5("abc"), "900150983cd24fb0d6963f7d28e17f72")
    # sign_web：md5(SALT_WEB + sorted k=v + data + SALT_WEB)
    p = {"b": "2", "a": "1"}
    import hashlib
    want = hashlib.md5((kugou.SALT_WEB + "a=1b=2" + "body" + kugou.SALT_WEB).encode()).hexdigest()
    check("酷狗 sign_web", kugou.sign_web(p, "body"), want)
    # sign_android：对象值 JSON.stringify（紧凑、不转义中文）
    p2 = {"b": {"y": 1, "x": "中"}, "a": 1}
    ps = 'a=1' + 'b={"y":1,"x":"中"}'
    want2 = hashlib.md5((kugou.SALT_A + ps + "" + kugou.SALT_A).encode()).hexdigest()
    check("酷狗 sign_android 对象值", kugou.sign_android(p2), want2)
    check("酷狗 sign_key", kugou.sign_key("HASH", "MID", 123),
          hashlib.md5(("HASH" + kugou.SALT_SIGNKEY + "1005" + "MID" + "123").encode()).hexdigest())
    check("酷狗 sign_key userid=0 用 0", kugou.sign_key("H", "M", 0),
          hashlib.md5(("H" + kugou.SALT_SIGNKEY + "1005" + "M" + "0").encode()).hexdigest())
    check("酷狗 sign_params_key", kugou.sign_params_key("DATA"),
          hashlib.md5(("1005" + kugou.SALT_A + "20489" + "DATA").encode()).hexdigest())
    # RSA 公钥解析
    n, e = kugou._rsa_pub()
    check("酷狗 RSA e=65537", e, 65537)
    check("酷狗 RSA n 位数 1024", n.bit_length(), 1024)
    c1 = kugou._rsa_pkcs1_hex(b"hello", n, e)
    c2 = kugou._rsa_pkcs1_hex(b"hello", n, e)
    check("酷狗 RSA 密文长度 256 hex", len(c1), 256)
    check_true("酷狗 RSA 随机 padding（两次密文不同）", c1 != c2)
    # 结构校验：把 os.urandom 换成固定字节，自己按 PKCS1 v1.5 拼 EM，验 pow(EM, e, n) == 密文
    import unittest.mock as _mock
    k = (n.bit_length() + 7) // 8
    with _mock.patch("os.urandom", return_value=b"\x01"):
        c3 = kugou._rsa_pkcs1_hex(b"hello", n, e)
    em = b"\x00\x02" + b"\x01" * (k - 5 - 3) + b"\x00" + b"hello"
    check("酷狗 RSA PKCS1 v1.5 结构", int(c3, 16), pow(int.from_bytes(em, "big"), e, n))
    check_true("酷狗 RSA 密文 < n", int(c1, 16) < n)
    # AES 往返
    try:
        key = b"0123456789abcdef"
        iv = b"fedcba9876543210"
        ct = kugou._aes_cbc_encrypt("酷狗云歌单测试".encode("utf-8"), key, iv)
        pt = kugou._aes_cbc_decrypt(ct, key, iv).decode("utf-8")
        check("酷狗 AES-CBC 往返", pt, "酷狗云歌单测试")
        check_true("酷狗 AES 密文是 16 字节整数倍", len(ct) % 16 == 0)
    except ImportError:
        print("SKIP  酷狗 AES（没装 cryptography）")
    # 错误码分类
    src = kugou.KugouSource("")
    check("酷狗未登录 user_playlists 抛 auth", _kind_of(lambda: src.user_playlists("1")), "auth")
    check("酷狗未登录 fetch_account", src.fetch_account(), None)
    check("酷狗 cookie 解析", kugou.KugouSource("token=T; userid=42").userid, 42)
    check("酷狗 cookie token", kugou.KugouSource("token=T; userid=42").token, "T")
    check("酷狗 cookie 往返保留 mid",
          kugou._cookie_dict(kugou.KugouSource("token=T; userid=42").cookie).get("token"), "T")
    # _parse 分类
    class _R:
        def __init__(self, j, ssa=""):
            self._j = j
            self.headers = {"ssa-code": ssa} if ssa else {}
            self.status_code = 200
        def json(self):
            return self._j
    check("酷狗 _parse 正常 status=1", src._parse(_R({"status": 1, "data": {}}))["status"], 1)
    check("酷狗 _parse 20010 → auth", _kind_of(lambda: src._parse(_R({"status": 0, "error_code": 20010}))), "auth")
    check("酷狗 _parse 20017 → auth", _kind_of(lambda: src._parse(_R({"status": 0, "error_code": 20017}))), "auth")
    check("酷狗 _parse 20028 → risk", _kind_of(lambda: src._parse(_R({"status": 0, "error_code": 20028}))), "risk")
    check("酷狗 _parse ssa-code → auth/risk", _kind_of(lambda: src._parse(_R({"status": 0}, "SSA"))), "auth")
    check("酷狗 _parse 200103 → auth", _kind_of(lambda: src._parse(_R({"status": 0, "error_code": 200103}))), "auth")
    check("酷狗 _parse 其他 → other", _kind_of(lambda: src._parse(_R({"status": 0, "error_code": 99999, "errmsg": "x"}))), "other")


# ---------------------------------------------------------------- 5. provider 归一
def test_provider():
    from nr.sources import normalize_provider, provider_name, provider_prefix, PROVIDERS
    check("provider 空 → 默认", normalize_provider(None), "netease")
    check("provider 空串 → 默认", normalize_provider(""), "netease")
    check("provider 未知 → 默认", normalize_provider("spotify"), "netease")
    check("provider QQ 大小写", normalize_provider("QQ"), "qq")
    check("provider qqmusic", normalize_provider("qqmusic"), "qq")
    check("provider qq音乐", normalize_provider("QQ音乐"), "qq")
    check("provider 酷狗", normalize_provider("酷狗"), "kugou")
    check("provider kg", normalize_provider("kg"), "kugou")
    check("provider 网易云", normalize_provider("网易云音乐"), "netease")
    check("provider 163", normalize_provider("163"), "netease")
    check("provider_name qq", provider_name("qq"), "QQ 音乐")
    check("provider_prefix kugou", provider_prefix("kugou"), "kg:")
    check("provider_prefix netease 空", provider_prefix("netease"), "")
    check("PROVIDERS", PROVIDERS, ("netease", "qq", "kugou"))


# ---------------------------------------------------------------- 6. accounts 落盘
def test_accounts():
    """用 NR_ACCOUNTS_DIR 把 accounts.json 指到临时目录，绝不碰真实 %APPDATA%。"""
    tmp = tempfile.mkdtemp(prefix="nr_acc_test_")
    old = os.environ.get("NR_ACCOUNTS_DIR")
    os.environ["NR_ACCOUNTS_DIR"] = tmp
    from nr import config as C
    old_cfg = C.CONFIG_PATH
    C.CONFIG_PATH = os.path.join(tmp, "config.json")   # 别让 netease 回退读到真实 tools/config.json
    try:
        from nr import accounts as A
        check("accounts_path 受 NR_ACCOUNTS_DIR 控制", A.accounts_path(), os.path.join(tmp, "accounts.json"))
        d = A.load_accounts()
        check("accounts 初始 schema", d["schema"], "nr.accounts.v1")
        check("accounts 初始为空", d["accounts"], {})
        check("无账号 get_account", A.get_account("qq"), None)
        ok = A.set_account("qq", {"uid": "123", "nickname": "测试QQ", "vip": True, "vip_label": "VIP"},
                           "uin=123; qqmusic_key=K")
        check("set_account 返回 True", ok, True)
        a = A.get_account("qq")
        check("get_account 回读 uid", a["uid"], "123")
        check("get_account 回读 cookie", a["cookie"], "uin=123; qqmusic_key=K")
        check("get_cookie", A.get_cookie("qq"), "uin=123; qqmusic_key=K")
        check("provider 记录", A.load_accounts().get("provider"), "qq")
        # 再存一家，互不覆盖
        A.set_account("kugou", {"uid": "42", "nickname": "酷狗用户", "vip": False, "vip_label": ""},
                      "token=T; userid=42")
        check("两家账号共存 qq", A.get_account("qq")["uid"], "123")
        check("两家账号共存 kugou", A.get_account("kugou")["uid"], "42")
        check("list_accounts 两家", sorted(A.list_accounts().keys()), ["kugou", "qq"])
        # 清除
        A.clear_account("qq")
        check("clear_account 后为 None", A.get_account("qq"), None)
        check("clear_account 不影响别家", A.get_account("kugou")["uid"], "42")
        # 坏文件容错
        with open(A.accounts_path(), "w", encoding="utf-8") as f:
            f.write("{not json")
        check("坏 accounts.json 容错", A.load_accounts()["accounts"], {})
        check("坏文件后 get_account None", A.get_account("kugou"), None)
        # 镜像 config.json（netease）——用临时 CONFIG_PATH 避免污染真实配置
        with open(C.CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump({"provider": "netease"}, f)
        A.set_account("netease", {"uid": 1, "nickname": "N", "vip": False, "vip_label": ""}, "MUSIC_U=x")
        with open(C.CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        check("netease 镜像到 config.account.cookie", cfg["account"]["cookie"], "MUSIC_U=x")
        check("netease 镜像 uid", cfg["account"]["uid"], 1)
        check_true("netease 出现在 list_accounts", "netease" in A.list_accounts())
        A.clear_account("netease")
        with open(C.CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        check("clear netease 清 config.account.cookie", cfg["account"]["cookie"], "")
        # netease 回退读 config.account（老用户升级路径）
        with open(C.CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump({"provider": "netease", "account": {"cookie": "OLD_CK", "uid": 9, "nickname": "old"}}, f)
        check("netease 回退 config.account", A.get_cookie("netease"), "OLD_CK")
    finally:
        C.CONFIG_PATH = old_cfg
        if old is None:
            os.environ.pop("NR_ACCOUNTS_DIR", None)
        else:
            os.environ["NR_ACCOUNTS_DIR"] = old
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------- 7. 池上限解析（--pool 0 回归）
def test_pool_resolution():
    """sync_radio 的池上限：--pool 0 不能被 `or` 吞掉（v1.6.0 修）。"""
    import sync_radio
    f = getattr(sync_radio, "resolve_pool", None)
    check_true("sync_radio.resolve_pool 存在", callable(f))
    if not callable(f):
        return
    check("resolve_pool 默认 30", f(None, {}, {}, 30), 30)
    check("resolve_pool prefs 优先", f(None, {"pool_tracks": 100}, {"pool_tracks": 50}, 30), 100)
    check("resolve_pool args 优先于 prefs", f(80, {"pool_tracks": 100}, {"pool_tracks": 50}, 30), 80)
    check("resolve_pool args=0 不吞（下限 1）", f(0, {"pool_tracks": 100}, {}, 30), 1)
    check("resolve_pool 超上限截到 5000", f(99999, {}, {}, 30), 5000)
    check("resolve_pool 负数 → 下限 1", f(-5, {}, {}, 30), 1)
    check("resolve_pool 空 dict 用 default", f(None, {}, {}, 30), 30)
    check("resolve_pool 字符串数字容错", f("60", {}, {}, 30), 60)
    check("resolve_pool 非法字符串容错", f("abc", {}, {}, 30), 30)


# ---------------------------------------------------------------- 8. 歌词解析（三家共用 parse_lrc）
def test_lyrics_parse():
    import lyrics_pregen as L
    lrc = "[ti:测试]\n[ar:歌手]\n[00:01.00]第一行\n[00:02.50]第二行\n[00:03.00]\n作词：张三\n[00:04.00]作词：李四\n"
    rows = L.parse_lrc(lrc)
    check("parse_lrc 行数（制作名单被滤掉）", len(rows), 3)
    check("parse_lrc 第一行时间", rows[0][0], 1.0)
    check("parse_lrc 第一行文本", rows[0][1], "第一行")
    check("parse_lrc 空行保留为间奏", rows[2][1], "")
    check("parse_lrc 空文本", L.parse_lrc(""), [])
    # 酷狗歌词常带 BOM
    check("parse_lrc 带 BOM 首行", L.parse_lrc("\ufeff[00:01.00]晴天")[0][1], "晴天")
    # 歌词回退链：三家 source 都有 lyric()
    from nr.sources import get_source
    for p in ("netease", "qq", "kugou"):
        s = get_source(p, "")
        check_true("%s 有 lyric()" % p, callable(getattr(s, "lyric", None)))
        check_true("%s 有 search()" % p, callable(getattr(s, "search", None)))
        check_true("%s 有 download_headers()" % p, callable(getattr(s, "download_headers", None)))


# ---------------------------------------------------------------- 9. 状态与磁盘对账（幽灵记录）
def test_state_reconcile():
    """state 里文件已不在的记录要清掉、磁盘上多出来的要补登记（v1.6.0 修）。"""
    import sync_radio as S
    tmp = tempfile.mkdtemp(prefix="nr_reconcile_")
    try:
        m = os.path.join(tmp, "music")
        os.makedirs(m)
        for fn in ("存在 - A.mp3", "在盘上 - B.flac"):
            with open(os.path.join(m, fn), "wb") as f:
                f.write(b"0" * 10)
        state = {"tracks": {
            "1": {"file": "存在 - A.mp3", "ts": 1},
            "2": {"file": "早没了 - C.mp3", "ts": 2},
            "3": {"file": "..\\逃出去 - D.mp3", "ts": 3},
        }, "seen": []}
        dropped = S.prune_missing_tracks(state, m)
        check("prune_missing_tracks 清掉幽灵/越界记录", dropped, 2)
        check("prune_missing_tracks 保留盘上还在的", sorted(state["tracks"].keys()), ["1"])
        added = S.adopt_existing_files(state, m)
        check("adopt 补登记磁盘多出来的", added, 1)
        check("对账后数量 == 盘上文件数", len(state["tracks"]), 2)
        check("补登记的不冒充原记录", state["tracks"]["file:在盘上 - B.flac"].get("adopted"), True)
        check("prune 目录不存在时安全返回 0", S.prune_missing_tracks({"tracks": {}}, os.path.join(tmp, "nope")), 0)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_remove_tracks():
    """单曲 / 批量删除：直接删本地文件（不再留 removed-music）、pop tracks、记 seen。"""
    import sync_radio as S
    tmp = tempfile.mkdtemp(prefix="nr_remove_")
    try:
        runner = os.path.join(tmp, "runner")
        m = os.path.join(runner, "plugins", "gta6-custom-radio", "music")
        os.makedirs(m)
        for fn in ("留下 - A.mp3", "删掉 - B.mp3"):
            with open(os.path.join(m, fn), "wb") as f:
                f.write(b"1" * 10)

        class _Log:
            def info(self, *a, **k):
                pass

        state = {"tracks": {
            "keep": {"file": "留下 - A.mp3", "title": "留下", "artists": "A", "ts": 1},
            "qq:gone": {"file": "删掉 - B.mp3", "title": "删掉", "artists": "B", "ts": 2},
        }, "seen": []}
        n = S.remove_tracks(state, ["qq:gone"], [m], _Log())
        check("remove_tracks 删掉 1 首", n, 1)
        check("remove_tracks 从 tracks 删掉", sorted(state["tracks"].keys()), ["keep"])
        check("remove_tracks 记进 seen（同步不再抽回）", state["seen"], ["qq:gone"])
        check_true("remove_tracks 文件已不在 music", not os.path.exists(os.path.join(m, "删掉 - B.mp3")))
        check_true("remove_tracks 留下另一首", os.path.exists(os.path.join(m, "留下 - A.mp3")))
        rm = os.path.join(runner, "plugins", "gta6-custom-radio", "removed-music")
        check_true("remove_tracks 不再建 removed-music 目录", not os.path.exists(rm))
        # 不存在的 key：安全返回 0，不动任何东西
        check("remove_tracks 不存在的 key 返回 0", S.remove_tracks(state, ["nope"], [m], _Log()), 0)
        # 越界文件名不跟着删（安全）
        state2 = {"tracks": {"bad": {"file": "..\\逃.mp3", "ts": 3}}, "seen": []}
        check("remove_tracks 拒绝越界路径", S.remove_tracks(state2, ["bad"], [m], _Log()), 0)
        # 批量（面板「批量删除」）：一次传多个 key 全部删掉
        for fn in ("批1 - A.mp3", "批2 - B.mp3"):
            with open(os.path.join(m, fn), "wb") as f:
                f.write(b"2" * 10)
        state3 = {"tracks": {
            "qq:p1": {"file": "批1 - A.mp3", "title": "批1", "ts": 4},
            "qq:p2": {"file": "批2 - B.mp3", "title": "批2", "ts": 5},
            "keep3": {"file": "留下 - A.mp3", "title": "留下", "ts": 6},
        }, "seen": []}
        check("remove_tracks 批量删掉 2 首", S.remove_tracks(state3, ["qq:p1", "qq:p2"], [m], _Log()), 2)
        check("remove_tracks 批量后只剩未选中的", sorted(state3["tracks"].keys()), ["keep3"])
        check_true("remove_tracks 批量文件已删", not os.path.exists(os.path.join(m, "批1 - A.mp3")) and not os.path.exists(os.path.join(m, "批2 - B.mp3")))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_wipe_pool():
    """清空歌曲池：直接删 music 里的全部音频（不再留 removed-music），清空 tracks/seen，非音频不动。"""
    import sync_radio as S
    tmp = tempfile.mkdtemp(prefix="nr_wipe_")
    try:
        m = os.path.join(tmp, "music")
        os.makedirs(m)
        for fn in ("a.mp3", "b.ogg", "c.flac"):
            with open(os.path.join(m, fn), "wb") as f:
                f.write(b"x" * 100)
        with open(os.path.join(m, "readme.txt"), "w") as f:
            f.write("keep")
        state = {"tracks": {"1": {"file": "a.mp3"}, "qq:x": {"file": "b.ogg"}}, "seen": ["1"]}
        n = S.wipe_pool(state, [m], None)
        check("wipe_pool 删掉 3 个音频", n, 3)
        check("wipe_pool 只剩非音频", sorted(os.listdir(m)), ["readme.txt"])
        check("wipe_pool 清空 tracks", state["tracks"], {})
        check("wipe_pool 清空 seen", state["seen"], [])
        check_true("wipe_pool 不建 removed-music", not os.path.exists(os.path.join(tmp, "removed-music")))
        # dry_run 只数不删
        with open(os.path.join(m, "d.mp3"), "wb") as f:
            f.write(b"y" * 10)
        check("wipe_pool dry_run 计数", S.wipe_pool({"tracks": {}, "seen": []}, [m], None, dry_run=True), 1)
        check_true("wipe_pool dry_run 不删文件", os.path.exists(os.path.join(m, "d.mp3")))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_plan_all_expand():
    """--all：所选歌单的歌全部加入；装不下时自动扩容上限（只增不减）。"""
    import sync_radio as S
    # 现有 10 首，可加 15 首 → 需要 25 首 > 上限 20 → 扩到 25
    check("--all 需要扩容", S.plan_all_expand(20, {str(i): {} for i in range(10)}, ["x%d" % i for i in range(15)], set()), (25, True, 15))
    # 上限 30 够装 → 不扩
    check("--all 上限够用不扩", S.plan_all_expand(30, {str(i): {} for i in range(10)}, ["x%d" % i for i in range(15)], set()), (30, False, 15))
    # --all 不看 seen：之前删掉 / 跳过的歌也重新尝试（能下的重新进池）
    check("--all 不看 seen", S.plan_all_expand(20, {str(i): {} for i in range(10)}, ["x%d" % i for i in range(15)], set("x%d" % i for i in range(10))), (25, True, 15))
    # 没有新歌 → 原上限不动
    check("--all 没有新歌", S.plan_all_expand(20, {str(i): {} for i in range(10)}, [str(i) for i in range(10)], set()), (20, False, 0))


def test_provider_of_key():
    import sync_radio as S
    check("_provider_of_key qq", S._provider_of_key("qq:abc"), "qq")
    check("_provider_of_key kg", S._provider_of_key("kg:abc"), "kugou")
    check("_provider_of_key 网易云数字", S._provider_of_key("123456"), "netease")


def test_skip_label():
    """跳过日志带歌名：有 meta 写「歌名 - 歌手 [id]」，取不到退回只写 id（v1.6.0 加）。"""
    import sync_radio as S

    class _Src:
        def song_meta(self, sid):
            return {"name": "何者", "artists": "谭晶 / HOYO-MiX"}

    check("_skip_label 带歌名歌手", S._skip_label(_Src(), "qq:abc"), "何者 - 谭晶 / HOYO-MiX [qq:abc]")

    class _NoArtist:
        def song_meta(self, sid):
            return {"name": "纯音乐", "artists": ""}

    check("_skip_label 无歌手只写歌名", S._skip_label(_NoArtist(), "1"), "纯音乐 [1]")

    class _Bad:
        def song_meta(self, sid):
            raise RuntimeError("boom")

    check("_skip_label 取不到退回 id", S._skip_label(_Bad(), "qq:abc"), "qq:abc")


def _kind_of(fn):
    """调用 fn，返回它抛出的 SourceError.kind（没抛返回 None）。"""
    from nr.sources.base import err_kind
    try:
        fn()
    except Exception as e:
        return err_kind(e)
    return None


def main():
    test_keys()
    test_errors()
    test_qq()
    test_kugou()
    test_provider()
    test_accounts()
    test_pool_resolution()
    test_lyrics_parse()
    test_state_reconcile()
    test_remove_tracks()
    test_wipe_pool()
    test_plan_all_expand()
    test_provider_of_key()
    test_skip_label()
    print()
    if FAILS:
        print("%d 项失败：" % len(FAILS))
        for n in FAILS:
            print("  - " + n)
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())

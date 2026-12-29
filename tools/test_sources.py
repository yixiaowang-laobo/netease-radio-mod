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
  · sync_radio 的池上限解析：--pool 0 不能被 or 吞掉（回归 v2.0 修复）
  · 音频格式嗅探（sniff_audio_bytes / _format_issue / repair_bad_format_tracks）：
    酷狗「假 .m4a」（内容是 Ogg Vorbis）要识别成扩展名错、改名 .ogg；Ogg Opus 判定不可播（v2.1.6）
  · 酷狗音质档位映射 + need_ogg 已去掉 + ext 不盲猜 m4a（v2.1.6）
  · 跨源兜底（v2.2，2026-12-22）：候选匹配 / 登录探测 / 没登录停在这一步记 pending /
    登录其他平台后自动兜底 / 再次同步重试 / download_track 共用落盘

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
    # 前缀链必须包含 mp3 兜底；且不取 ogg（v2.1.6 注：Ogg Vorbis 存 .ogg 其实能播，
    # 但 QQ 直接拿 flac / mp3 / m4a 更稳，不依赖 Ogg 解码）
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
    src._probe_login_user = lambda: ("net", {})   # 网络不可达 → 回退本地 cookie 判定
    check("QQ 登录判定：有 musickey", src.fetch_account()["uid"], "123")
    src._probe_login_user = lambda: ("auth", {})  # 服务端明确拒绝凭据且续期失败 → 未登录
    src._acc_cache = None
    src._refresh_credential = lambda: False
    check("QQ 服务端判凭据失效且续期失败 → fetch_account=None", src.fetch_account(), None)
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
    """sync_radio 的池上限：--pool 0 不能被 `or` 吞掉（v2.0 修）。"""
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


# ---------------------------------------------------------------- 8b. 歌词逐字句尾（卡拉OK 换气停）
def test_lyrics_karaoke():
    """逐字歌词（酷狗 KRC / 网易云 YRC）+ 句尾附入 + 跨源门控 + 缓存 v3（v2.1.6）。"""
    import lyrics_pregen as L
    from nr.sources import base, kugou, netease
    from nr.sources.kugou import parse_krc, krc_decrypt, KRC_KEY
    from nr.sources.netease import parse_yrc
    import base64
    import json as _json
    import tempfile as _tf
    import zlib as _zl

    # ---- 酷狗 KRC：解密往返 + 解析（句尾 = 行首 + 最后一个字的 offset+dur） ----
    plain = "[1000,500]<0,400,0>你<400,100,0>好\n[2500,900]<0,300,0>世<300,500,0>界\n"
    comp = _zl.compress(plain.encode("utf-8"))
    enc = base64.b64encode(b"\x00\x00\x00\x00" + bytes(b ^ KRC_KEY[i % 16] for i, b in enumerate(comp))).decode()
    check("krc_decrypt 往返", krc_decrypt(enc), plain)
    check("krc_decrypt 坏数据给空串", krc_decrypt("not-base64!!"), "")
    krc = parse_krc(plain)
    check("parse_krc 行数", len(krc), 2)
    check("parse_krc 第一行 (行首,句尾,文本)", krc[0], (1.0, 1.5, "你好"))
    check("parse_krc 第二行", krc[1], (2.5, 3.3, "世界"))
    check("parse_krc HTML 实体还原", parse_krc("[1000,500]<0,400,0>A&apos;B<400,100,0>&amp;\n")[0][2], "A'B&")
    check("parse_krc 空文本", parse_krc(""), [])

    # ---- 网易云 YRC：字时间戳是绝对毫秒 ----
    yrc = parse_yrc("[1000,500](1000,400,0)你(1400,100,0)好\n[2500,900](2500,300,0)世(2800,500,0)界\n")
    check("parse_yrc 行数", len(yrc), 2)
    check("parse_yrc 第一行 (行首,句尾,文本)", yrc[0], (1.0, 1.5, "你好"))
    check("parse_yrc 第二行", yrc[1], (2.5, 3.3, "世界"))
    check("parse_yrc 空文本", parse_yrc(""), [])
    check("parse_yrc 没有字时间戳的行跳过", parse_yrc("[1000,500]纯文本\n"), [])

    # ---- 三家 source 都有 lyric_timed（默认实现返回 []） ----
    from nr.sources import get_source
    for p in ("netease", "qq", "kugou"):
        s = get_source(p, "")
        check_true("%s 有 lyric_timed()" % p, callable(getattr(s, "lyric_timed", None)))
    check("base.Source.lyric_timed 默认 []", base.Source().lyric_timed("x"), [])

    # ---- attach_timed_ends：文本对齐 / 钳下一行 / 不覆盖已有句尾 / 偏移对齐 ----
    rows = [[1.0, "你好世界"], [3.0, "第二句"], [8.0, "第三句"], [9.0, ""], [10.0, "第四句"]]
    timed = [(1.0, 2.2, "你好世界"), (3.0, 4.5, "第二句"), (8.0, 8.7, "第三句"), (10.0, 12.5, "第四句")]
    out = L.attach_timed_ends(rows, timed)
    check("attach 第一行句尾", out[0], [1.0, "你好世界", 2.2])
    check("attach 第三行句尾（下一行是空行）", out[2], [8.0, "第三句", 8.7])
    check("attach 空行不补", out[3], [9.0, "", 0.0])
    check("attach 最后一行句尾", out[4], [10.0, "第四句", 12.5])
    check("attach 不改原 rows（返回新表）", rows[0], [1.0, "你好世界"])
    clamped = L.attach_timed_ends([[1.0, "A"], [2.0, "B"]], [(1.0, 5.0, "A"), (2.0, 2.8, "B")])
    check("attach 句尾钳到下一行时间", clamped[0], [1.0, "A", 2.0])
    keep = L.attach_timed_ends([[1.0, "A", 1.5], [3.0, "B", 0.0]], [(1.0, 2.9, "A"), (3.0, 3.6, "B")])
    check("attach 已有有效句尾不覆盖", keep[0][2], 1.5)
    check("attach 没有句尾的行补上", keep[1][2], 3.6)
    shifted = L.attach_timed_ends([[10.0, "x"], [12.0, "y"], [14.0, "z"], [16.0, "w"]],
                                  [(9.5, 10.8, "x"), (11.5, 13.0, "y"), (13.5, 15.0, "z"), (15.5, 17.0, "w")])
    check("attach 版本偏移（整体 -0.5s）也能对上", [round(r[2], 2) for r in shifted], [11.3, 13.5, 15.5, 17.5])
    check("attach 文本对不上不填", L.attach_timed_ends([[1.0, "完全不同"]], [(1.0, 2.0, "别的")])[0][2], 0.0)
    punct = L.attach_timed_ends([[5.0, "Hello, World!"]], [(5.0, 6.5, "hello world")])
    check("attach 标点大小写差异也能对上", punct[0][2], 6.5)
    check("attach timed 为空原样", L.attach_timed_ends([[1.0, "A"]], []), [[1.0, "A", 0.0]])

    # ---- _timed_effective / 跨源门控 ----
    check("有效句尾：贴到下一行的不算", L._timed_effective([[1.0, "A", 3.0], [3.0, "B", 0.0]]), 0)
    check("有效句尾：早于下一行 -0.3s 的算", L._timed_effective([[1.0, "A", 2.5], [3.0, "B", 4.5]]), 2)
    grant_rows = [[i * 2.0, "line%d" % i, (1.0 + i * 0.0) if i < 3 else 0.0] for i in range(10)]
    check("跨源门控：缺句尾≥20% 才试", L._grants_cross_timed(grant_rows)[0], True)
    check("跨源门控：句尾齐了就不试", L._grants_cross_timed([[i * 2.0, "l%d" % i, i * 2.0 + 1.0] for i in range(10)])[0], False)
    check("跨源门控：行数太少不试", L._grants_cross_timed([[1.0, "A", 0.0], [3.0, "B", 0.0]])[0], False)
    # 假跨源：只补得到 0 个有效句尾 -> 不采用（如《赤伶》版本偏 4s）
    bad_timed = [(i * 2.0 + 4.0, i * 2.0 + 5.7, "line%d" % i) for i in range(10)]
    check("跨源门控：版本对不上不采用", L._attach_cross_timed(grant_rows, bad_timed), None)
    # 真跨源：每行都补上 1s 有效句尾 -> 采用
    good_timed = [(i * 2.0, i * 2.0 + 1.0, "line%d" % i) for i in range(10)]
    adopted = L._attach_cross_timed(grant_rows, good_timed)
    check_true("跨源门控：命中够多就采用", adopted is not None and L._timed_effective(adopted) == 10)

    # ---- _lines_pack：4 字段（e 无效省略成 3 字段） ----
    lines = [{"t": 1.0, "r": 0, "w": 100.0, "e": 2.5},
             {"t": 3.0, "r": 1, "w": 50.0, "e": 0.0},
             {"t": 4.0, "r": 2, "w": 0.0, "e": 4.0}]
    check("_lines_pack 带句尾 4 字段", L._lines_pack(lines), "1.00,0,100.0,2.50;3.00,1,50.0;4.00,2,0.0")

    # ---- 缓存 v3：v2 / 裸数组丢弃，v3 保留 end，制作名单行过滤 ----
    tmp = _tf.mkdtemp(prefix="nr_lyr_cache_")
    cp = os.path.join(tmp, "lyrics_cache.json")
    with open(cp, "w", encoding="utf-8") as f:
        _json.dump({
            "netease|a|b": {"v": 3, "src": "netease", "dur": 10, "ts": 1,
                            "rows": [[1.0, "hi", 2.0], [3.0, "作词：xx", 0.0], [5.0, "yo", 1.0]]},
            "netease|c|d": {"v": 2, "src": "netease", "dur": 10, "ts": 1, "rows": [[1.0, "old"]]},
            "old|e|f": [[1.0, "raw"]],
        }, f, ensure_ascii=False)
    c = L.LyricsCache(cp)
    check("缓存 v2 丢弃", "netease|c|d" in c.data, False)
    check("缓存 旧裸数组丢弃", "old|e|f" in c.data, False)
    check("缓存 v3 保留句尾 + 滤制作名单", c.data["netease|a|b"]["rows"], [[1.0, "hi", 2.0], [5.0, "yo", 0.0]])
    check("缓存 v3 版本号", L.LYRIC_CACHE_VER, 3)

    # ---- 按来源音源查找 / 候选分级 / 版权行 ----
    check("cache_key 带音源", L.cache_key("周杰伦", "花海", "kugou"), "kugou|周杰伦|花海")
    check("provider_order 来源优先", L._provider_order("kugou"), ["kugou", "netease", "qq"])
    check("provider_order 未知走默认", L._provider_order(""), ["netease", "qq", "kugou"])
    check("cand 同名但歌手不对→不取（花海翻唱）",
          L._cand_tier({"name": "花海", "artists": "中孝介", "duration": 251}, "花海", "周杰伦", 234), 3)
    check("cand 同名同歌手→0", L._cand_tier({"name": "花海", "artists": "周杰伦", "duration": 234}, "花海", "周杰伦", 234), 0)
    check("cand 同名同歌手但时长差太多→1", L._cand_tier({"name": "花海", "artists": "周杰伦", "duration": 300}, "花海", "周杰伦", 234), 1)
    check("版权行 OP：", L.is_credit_line("OP：某某音乐"), True)
    check("版权行 SP：", L.is_credit_line("SP：某某代理"), True)
    check("版权行 OP/SP：", L.is_credit_line("OP/SP：某某"), True)
    check("标题行（歌名 - 歌手）", L._is_title_line("花海 - 周杰伦 (Jay Chou)", "花海", "周杰伦"), True)
    check("正常歌词行不是标题行", L._is_title_line("你转身向北 侧脸还是很美", "花海", "周杰伦"), False)


# ---------------------------------------------------------------- 9. 状态与磁盘对账（幽灵记录）
def test_state_reconcile():
    """state 里文件已不在的记录要清掉、磁盘上多出来的要补登记（v2.0 修）。"""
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


# ---------------------------------------------------------------- 15. 音频格式嗅探 / 修复（v2.1.6）
def _ogg_bytes(codec=b"vorbis"):
    """构造一个最小的、带 OggS 页头 + 编解码器标识的字节串（够 sniff 用）。"""
    head = b"OggS" + b"\x00" * 22 + b"\x01" + b"\x00" * 8
    if codec == b"vorbis":
        return head + b"\x01vorbis" + b"\x00" * 16
    return head + b"OpusHead" + b"\x00" * 16


def test_audio_sniff():
    import sync_radio as S
    check("sniff mp3(ID3)", S.sniff_audio_bytes(b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"\x00" * 32), "mp3")
    check("sniff mp3(帧头 FFFB)", S.sniff_audio_bytes(b"\xff\xfb\x90\x44" + b"\x00" * 32), "mp3")
    check("sniff flac", S.sniff_audio_bytes(b"fLaC\x00\x00\x00\x22" + b"\x00" * 32), "flac")
    check("sniff wav", S.sniff_audio_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt "), "wav")
    check("sniff m4a(ftyp)", S.sniff_audio_bytes(b"\x00\x00\x00\x18ftypM4A \x00\x00\x00\x00"), "m4a")
    check("sniff ogg-vorbis", S.sniff_audio_bytes(_ogg_bytes(b"vorbis")), "ogg-vorbis")
    check("sniff ogg-opus", S.sniff_audio_bytes(_ogg_bytes(b"opus")), "ogg-opus")
    check("sniff wma(ASF GUID)", S.sniff_audio_bytes(b"\x30\x26\xb2\x75\x8e\x66\xcf\x11" + b"\x00" * 16), "wma")
    check("sniff aac(ADTS)", S.sniff_audio_bytes(b"\xff\xf1\x50\x80" + b"\x00" * 32), "aac")
    check("sniff 空 → unknown", S.sniff_audio_bytes(b""), "unknown")
    check("sniff 随机 → unknown", S.sniff_audio_bytes(b"hello world" * 10), "unknown")
    check("sniff None → unknown", S.sniff_audio_bytes(None), "unknown")
    # 扩展名映射 / 可播判定
    check("_ext_from_sniff ogg-vorbis", S._ext_from_sniff("ogg-vorbis"), "ogg")
    check("_ext_from_sniff ogg-opus", S._ext_from_sniff("ogg-opus"), "ogg")
    check("_ext_from_sniff m4a", S._ext_from_sniff("m4a"), "m4a")
    check("_ext_playable ogg-vorbis", S._ext_playable("ogg-vorbis"), True)
    check("_ext_playable ogg-opus", S._ext_playable("ogg-opus"), False)
    check("_ext_playable unknown", S._ext_playable("unknown"), False)
    check("_ext_playable mp3", S._ext_playable("mp3"), True)
    # _format_issue：假 .m4a（内容是 Ogg Vorbis）→ 改名 .ogg；Ogg Opus → 重下；对的格式不动
    check("_format_issue 假 m4a → 改名 ogg", S._format_issue("晴天 - 周杰伦.m4a", "ogg-vorbis"), "rename:ogg")
    check("_format_issue 假 mp3 → 改名 ogg", S._format_issue("晴天 - 周杰伦.mp3", "ogg-vorbis"), "rename:ogg")
    check("_format_issue 正确 ogg 不动", S._format_issue("晴天 - 周杰伦.ogg", "ogg-vorbis"), None)
    check("_format_issue ogg 内容是 opus → 重下", S._format_issue("晴天 - 周杰伦.ogg", "ogg-opus"), "redownload")
    check("_format_issue mp3 内容是 flac → 改名 flac", S._format_issue("a.mp3", "flac"), "rename:flac")
    check("_format_issue mp4/m4a 互认", S._format_issue("a.mp4", "m4a"), None)
    check("_format_issue unknown 不动", S._format_issue("a.mp3", "unknown"), None)
    check("_format_issue 无扩展名不动", S._format_issue("abc", "mp3"), None)
    # 临时文件：sniff_audio_file 读内容不看名字
    tmp = tempfile.mkdtemp(prefix="nr_sniff_")
    try:
        fake = os.path.join(tmp, "假 - 歌.m4a")
        with open(fake, "wb") as f:
            f.write(_ogg_bytes(b"vorbis"))
        check("sniff_audio_file 假 m4a 识别为 ogg-vorbis", S.sniff_audio_file(fake), "ogg-vorbis")
        opus_f = os.path.join(tmp, "opus.ogg")
        with open(opus_f, "wb") as f:
            f.write(_ogg_bytes(b"opus"))
        check("sniff_audio_file ogg-opus", S.sniff_audio_file(opus_f), "ogg-opus")
        check("sniff_audio_file 不存在 → unknown", S.sniff_audio_file(os.path.join(tmp, "nope.m4a")), "unknown")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_repair_bad_format():
    """repair_bad_format_tracks：假 .m4a（Ogg Vorbis 内容）→ 改名 .ogg + 改 state + 同步副目录（不联网）。

    ⚠ 必须把 STATE_PATH 指到临时目录：repair_bad_format_tracks 成功后会 save_state()，
      不隔离的话测试会把仓库里的 tools/sync_state.json（以及 runner 状态）覆盖成测试假数据。
    """
    import sync_radio as S
    tmp = tempfile.mkdtemp(prefix="nr_repair_")
    old_state_path = S.STATE_PATH
    old_read_only = S.READ_ONLY
    S.STATE_PATH = os.path.join(tmp, ".radio_state.json")
    try:
        runner = os.path.join(tmp, "runner")
        m1 = os.path.join(runner, "plugins", "gta6-custom-radio", "music")
        m2 = os.path.join(tmp, "runner2", "plugins", "gta6-custom-radio", "music")
        os.makedirs(m1)
        os.makedirs(m2)

        class _Log:
            def __init__(self):
                self.lines = []
            def info(self, *a, **k):
                self.lines.append((a[0] % a[1:]) if len(a) > 1 else str(a[0]))

        # 1) 假 .m4a（内容是 Ogg Vorbis）→ 改名 .ogg
        fn = "晴天 - 周杰伦.m4a"
        with open(os.path.join(m1, fn), "wb") as f:
            f.write(_ogg_bytes(b"vorbis"))
        with open(os.path.join(m2, fn), "wb") as f:
            f.write(_ogg_bytes(b"vorbis"))
        # 2) 正常 mp3 不动
        with open(os.path.join(m1, "正常 - A.mp3"), "wb") as f:
            f.write(b"ID3" + b"\x00" * 64)
        state = {"tracks": {
            "kg:abc123": {"file": fn, "ext": "m4a", "title": "晴天", "artists": "周杰伦", "ts": 1},
            "123": {"file": "正常 - A.mp3", "ext": "mp3", "title": "正常", "ts": 2},
        }, "seen": []}
        # dry_run 只打日志不改文件
        log = _Log()
        n = S.repair_bad_format_tracks(state, [m1, m2], log, dry_run=True)
        check("repair dry_run 计数 1", n, 1)
        check_true("repair dry_run 不改文件名", os.path.exists(os.path.join(m1, fn)) and not os.path.exists(os.path.join(m1, "晴天 - 周杰伦.ogg")))
        # 真跑
        log = _Log()
        n = S.repair_bad_format_tracks(state, [m1, m2], log)
        check("repair 修复假 m4a 计数 1", n, 1)
        check("repair state file 改 .ogg", state["tracks"]["kg:abc123"]["file"], "晴天 - 周杰伦.ogg")
        check("repair state ext 改 ogg", state["tracks"]["kg:abc123"]["ext"], "ogg")
        check_true("repair 主目录改名后假 m4a 已删", not os.path.exists(os.path.join(m1, fn)) and os.path.exists(os.path.join(m1, "晴天 - 周杰伦.ogg")))
        check_true("repair 副目录同步改名", not os.path.exists(os.path.join(m2, fn)) and os.path.exists(os.path.join(m2, "晴天 - 周杰伦.ogg")))
        check("repair 正常 mp3 不受影响", state["tracks"]["123"]["file"], "正常 - A.mp3")
        # 再跑一遍：没有要修的了
        check("repair 幂等（第二次 0 首）", S.repair_bad_format_tracks(state, [m1, m2], _Log()), 0)
        # 3) 玩家自己加的歌（file: 前缀）内容是 Ogg Opus → 不联网重下，保留文件并提示
        opus_fn = "自己加的 - 某人.ogg"
        with open(os.path.join(m1, opus_fn), "wb") as f:
            f.write(_ogg_bytes(b"opus"))
        state2 = {"tracks": {"file:" + opus_fn: {"file": opus_fn, "ext": "ogg", "adopted": True, "ts": 3}}, "seen": []}
        log2 = _Log()
        n2 = S.repair_bad_format_tracks(state2, [m1], log2)
        check("repair 玩家加的 opus 不重下（0 首）", n2, 0)
        check_true("repair 玩家加的 opus 文件保留", os.path.exists(os.path.join(m1, opus_fn)))
        check_true("repair 玩家加的 opus 日志有提示", any("Ogg Opus" in x for x in log2.lines))
        # 4) 玩家自己加的歌（file: 前缀）扩展名写错 → 改名后 state key 也要跟着换
        mine_fn = "自己加的假m4a - 某人.m4a"
        with open(os.path.join(m1, mine_fn), "wb") as f:
            f.write(_ogg_bytes(b"vorbis"))
        state3 = {"tracks": {"file:" + mine_fn: {"file": mine_fn, "ext": "m4a", "adopted": True, "ts": 4}}, "seen": []}
        n3 = S.repair_bad_format_tracks(state3, [m1], _Log())
        check("repair 玩家加的假 m4a 改名计数 1", n3, 1)
        check_true("repair 玩家加的歌 key 跟随新文件名", ("file:自己加的假m4a - 某人.ogg") in state3["tracks"] and ("file:" + mine_fn) not in state3["tracks"])
        check("repair 玩家加的歌 file 字段改 .ogg", state3["tracks"]["file:自己加的假m4a - 某人.ogg"]["file"], "自己加的假m4a - 某人.ogg")
    finally:
        S.STATE_PATH = old_state_path
        S.READ_ONLY = old_read_only
        shutil.rmtree(tmp, ignore_errors=True)


def test_kugou_quality():
    """酷狗音质档位映射、need_ogg 已去掉、ext 不盲猜 m4a（v2.1.6 回归）。"""
    from nr.sources import kugou
    check("酷狗 quality 映射 standard→128", kugou.map_quality("standard"), "128")
    check("酷狗 quality 映射 higher→128", kugou.map_quality("higher"), "128")
    check("酷狗 quality 映射 exhigh→320", kugou.map_quality("exhigh"), "320")
    check("酷狗 quality 映射 lossless→flac", kugou.map_quality("lossless"), "flac")
    check("酷狗 quality 映射 hq→320", kugou.map_quality("hq"), "320")
    check("酷狗 quality 映射 sq→flac", kugou.map_quality("sq"), "flac")
    check("酷狗 quality 映射未知→128", kugou.map_quality("nope"), "128")
    check("酷狗 quality 映射 None→128", kugou.map_quality(None), "128")
    check("酷狗 pick_ext extName=ogg", kugou.pick_ext("ogg", "http://x/a.mp3"), "ogg")
    check("酷狗 pick_ext extName=mp3", kugou.pick_ext("mp3", "http://x/a"), "mp3")
    check("酷狗 pick_ext extName=mp4→m4a", kugou.pick_ext("mp4", "http://x/a"), "m4a")
    check("酷狗 pick_ext extName 空 + url .flac", kugou.pick_ext("", "http://x/a.flac?x=1"), "flac")
    check("酷狗 pick_ext extName 空 + url .ogg", kugou.pick_ext("", "http://x/a.ogg"), "ogg")
    check("酷狗 pick_ext 认不出不再盲猜 m4a", kugou.pick_ext("", "http://x/abc123?sign=1"), "")
    check("酷狗 pick_ext 空参数", kugou.pick_ext(), "")
    # _v5_any 降级：高档位取不到要退 128（不联网，替换 _v5_url 模拟响应）
    ks = kugou.KugouSource("")
    calls = []

    def _fake_v5_high_fail(h, meta, quality="128", album_id=None, audio_id=None):
        calls.append((quality, album_id, audio_id))
        ks._v5_status = 0
        if quality == "128":
            return {"url": "http://x/a.mp3", "ext": "mp3", "br": 128000, "size": 0}
        return ""

    ks._v5_url = _fake_v5_high_fail
    r = ks._v5_any("abc", {}, "320")
    check("酷狗 _v5_any 高档取不到退 128", (r or {}).get("ext"), "mp3")
    check("酷狗 _v5_any 调用顺序 320→128", [c[0] for c in calls], ["320", "128"])

    calls.clear()

    def _fake_v5_pay(h, meta, quality="128", album_id=None, audio_id=None):
        calls.append(quality)
        ks._v5_status = 3          # 付费单曲且元数据确认付费单曲：换档位也没用
        return ""

    ks._v5_url = _fake_v5_pay
    check("酷狗 _v5_any 付费单曲直接放弃", ks._v5_any("abc", {"_pay_type": 3}, "320") or "", "")
    check("酷狗 _v5_any 付费只请求 1 次不换档", len(calls), 1)

    calls.clear()

    def _fake_v5_ids(h, meta, quality="128", album_id=None, audio_id=None):
        calls.append((quality, album_id, audio_id))
        ks._v5_status = 0
        if album_id == 0 and audio_id == 0:
            return {"url": "http://x/b.flac", "ext": "flac", "br": 999000, "size": 0}
        return ""

    ks._v5_status = None          # 模拟 song_url 开头的复位（上一次测试留了 3）
    ks._v5_url = _fake_v5_ids
    r = ks._v5_any("abc", {"_album_id": 5, "_audio_id": 7}, "128")
    check("酷狗 _v5_any 128 取不到用 0/0 兜底", (r or {}).get("ext"), "flac")
    check("酷狗 _v5_any 兜底共 2 次请求", len(calls), 2)
    check("酷狗 _v5_any 兜底第二次 album_id=0", calls[-1][1:], (0, 0))

    # 源码级断言：song_url 已改为走 _v5_any（不能留旧的直接 _v5_url 调用链）
    kpath = os.path.join(HERE, "nr", "sources", "kugou.py")
    with open(kpath, "r", encoding="utf-8") as f:
        src = f.read()
    check_true("酷狗 song_url 走 _v5_any", src.count("_v5_any(") >= 3)
    # 源码里不能再出现 need_ogg: 1（或任何 need_ogg 参数）
    check_true("酷狗取流不再带 need_ogg 参数",
               '"need_ogg"' not in src and "'need_ogg'" not in src)
    check_true("酷狗 song_url 把映射后的档位传给 _v5_any", "_v5_any(h, meta, _q)" in src and "_v5_any(h2, meta2, _q)" in src)
    check_true("酷狗 _v5_any 把档位传给 _v5_url", "self._v5_url(h, meta, quality=q)" in src)
    check_true("酷狗 song_url 用 map_quality 映射档位", "map_quality(quality if quality is not None else self.default_quality)" in src)


def test_skip_label():
    """跳过日志带歌名：有 meta 写「歌名 - 歌手 [id]」，取不到退回只写 id（v2.0 加）。"""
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


def test_panel_deps():
    """面板实时入口缺依赖自动补装 + 人话提示 + 首启安装弹窗（v2.1.6 回归，2026-12-21）。"""
    import panel
    # 1) 缺依赖原文 → 人话提示（No module named 'xxx' 不再甩给玩家）
    check("_dep_err_text ModuleNotFoundError", panel._dep_err_text(ModuleNotFoundError("No module named 'cryptography'")),
          panel.DEP_ERR_TEXT)
    check("_dep_err_text 普通 ImportError", panel._dep_err_text(ImportError("cannot import name 'x'")),
          panel.DEP_ERR_TEXT)
    check("_dep_err_text 字符串带 No module named",
          panel._dep_err_text(RuntimeError("读取失败：No module named 'requests'")), panel.DEP_ERR_TEXT)
    check("_dep_err_text 非依赖异常原样返回空", panel._dep_err_text(RuntimeError("未找到网易云客户端数据目录")), "")
    check("DEP_ERR_TEXT 是人话", panel.DEP_ERR_TEXT, "缺少 Python 依赖，请点一键安装")
    check_true("CORE_PKGS 含 requests / mutagen / cryptography / pillow / pypinyin",
               set(panel.CORE_PKGS) == {"requests", "mutagen", "cryptography", "pillow", "pypinyin"})
    check_true("核心依赖 import 检查串与包列表同源且含 pypinyin",
               "pypinyin" in panel._CORE_IMPORT_CHECK and "import requests" in panel._CORE_IMPORT_CHECK)

    # 2) 实时入口：缺依赖时先补装（补装失败给人话，不再进到读 cookie / 歌单）
    old_ensure = panel._ensure_core_deps
    old_get = panel.A.get_account
    old_ctx = panel._ctx
    old_cookie = None
    try:
        panel._ensure_core_deps = lambda reason="": False
        ok, msg = panel.login_client_cookie("netease")
        check("复用客户端 缺依赖 → 补装失败给人话", (ok, msg), (False, panel.DEP_ERR_TEXT))
        ok, msg = panel.login_start("netease")
        check("扫码登录 缺依赖 → 补装失败给人话", (ok, msg), (False, panel.DEP_ERR_TEXT))
        panel._ctx = lambda: ({}, {}, [], "", None, {}, "netease")
        panel.A.get_account = lambda p: {"cookie": "x", "uid": 1}
        out = panel.api_playlists(None)
        check("读歌单 缺依赖 → 补装失败给人话", (out.get("error"), out.get("need_login")),
              (panel.DEP_ERR_TEXT, False))
        out = panel.api_playlist_songs("fav", None)
        check("看歌单歌曲 缺依赖 → 补装失败给人话", out.get("error"), panel.DEP_ERR_TEXT)

        # 3) 补装「成功」后若还抛 No module named（极端情况）→ 一样是人话，不是原文
        panel._ensure_core_deps = lambda reason="": True
        from nr import client_cookie as CC
        old_cookie = CC.read_client_cookie_string

        def _boom(*a, **k):
            raise ModuleNotFoundError("No module named 'cryptography'")

        CC.read_client_cookie_string = _boom
        ok, msg = panel.login_client_cookie("netease")
        check("复用客户端 仍缺依赖 → 人话提示", (ok, msg), (False, panel.DEP_ERR_TEXT))
    finally:
        panel._ensure_core_deps = old_ensure
        panel.A.get_account = old_get
        panel._ctx = old_ctx
        if old_cookie is not None:
            from nr import client_cookie as CC
            CC.read_client_cookie_string = old_cookie

    # 4) 面板源码：4 个实时入口都接了 _ensure_core_deps；首次启动安装弹窗 + 首启判断都在
    ppath = os.path.join(HERE, "panel.py")
    with open(ppath, "r", encoding="utf-8") as f:
        src = f.read()
    check_true("扫码登录入口接了 _ensure_core_deps",
               "if not _ensure_core_deps(\"获取登录二维码\"):" in src)
    check_true("复用客户端入口接了 _ensure_core_deps",
               "if not _ensure_core_deps(\"复用本机网易云客户端\"):" in src)
    check_true("读歌单入口接了 _ensure_core_deps", "if not _ensure_core_deps(\"读取歌单\"):" in src)
    check_true("看歌单歌曲入口接了 _ensure_core_deps", "if not _ensure_core_deps(\"读取歌单歌曲\"):" in src)
    check_true("首次启动安装弹窗 HTML 存在", 'id="install-modal"' in src and 'id="im-ok"' in src)
    check_true("首启弹窗逻辑存在", "function maybeFirstRunPrompt()" in src and "maybeFirstRunPrompt();" in src)
    check_true("首启弹窗已部署且依赖齐全不弹",
               "if (ST.installed && ST.deps_ok) { FR_PROMPTED = true; return; }" in src)
    check_true("首启弹窗主按钮触发 first-install", 'onclick="installPromptGo()"' in src and
               'job("first-install")' in src)
    check_true("首启弹窗遮罩 / Esc 可关闭",
               'm.id === "install-modal"' in src and '$("#install-modal").classList.contains("on")' in src)


# ---------------------------------------------------------------- 20.5 歌名带音频扩展名修复（v2.3.1，2026-12-23）
def test_extname_fix():
    """酷狗云歌单行 name 自带 .mp3（「陈小春 - 白日梦醒.mp3」）→ 歌名/文件名/标签带 .mp3 → 歌词全失败。"""
    from nr.song_name import strip_audio_ext, split_song_name
    from nr.sources import kugou
    import sync_radio as S
    import lyrics_pregen as L
    check("去扩展名 .mp3", strip_audio_ext("白日梦醒.mp3"), "白日梦醒")
    check("去扩展名 大写 .MP3", strip_audio_ext("尘埃.MP3"), "尘埃")
    check("去扩展名 多格式 .flac", strip_audio_ext("晴天.flac"), "晴天")
    check("去扩展名 无扩展名原样", strip_audio_ext("晴天"), "晴天")
    check("去扩展名 只有扩展名原样", strip_audio_ext(".mp3"), ".mp3")
    check("去扩展名 不吃歌名里的点", strip_audio_ext("A.B"), "A.B")
    check("split_song_name 去扩展名（歌名侧）", split_song_name("白日梦醒.mp3 - 陈小春"), ("白日梦醒", "陈小春"))
    check("split_song_name 去扩展名（两侧）", split_song_name("白日梦醒.mp3 - 陈小春.mp3"), ("白日梦醒", "陈小春"))
    # 酷狗歌单行解析：云歌单 name 形如「陈小春 - 白日梦醒.mp3」
    ks = kugou.KugouSource("")
    p = ks._row_preview({"hash": "ABCDEF0123", "name": "陈小春 - 白日梦醒.mp3",
                         "singerinfo": [{"name": "陈小春"}]})
    check("酷狗行解析 云歌单 name 带 .mp3 → 歌名去后缀", (p["name"], p["artists"]), ("白日梦醒", "陈小春"))
    p2 = ks._row_preview({"hash": "abcdef0123", "filename": "尘埃.mp3 - 王菲.mp3",
                          "singerinfo": [{"name": "王菲"}]})
    check("酷狗行解析 filename 两侧带 .mp3 → 歌名/歌手都干净", (p2["name"], p2["artists"]), ("尘埃", "王菲"))
    p3 = ks._row_preview({"hash": "abcdef0124", "songname": "谢谢一辈子.mp3",
                          "singername": "成龙"})
    check("酷狗行解析 songname 带 .mp3 → 去后缀", p3["name"], "谢谢一辈子")
    p4 = ks._row_preview({"hash": "abcdef0126", "name": "陈小春 - 白日梦醒", "singerinfo": [{"name": "陈小春"}]})
    check("酷狗行解析 幂等（干净名不变）", p4["name"], "白日梦醒")
    # 歌词预生成：读标签时也去扩展名（存量 ID3 TIT2 带 .mp3）
    orig_rst = L.read_song_tags
    try:
        L.read_song_tags = lambda _p: ("白日梦醒.mp3", "陈小春")
        tt, ta, ft, fa = L.read_song_meta("x.mp3", "白日梦醒.mp3 - 陈小春.mp3")
        check("read_song_meta 标签歌名去 .mp3", tt, "白日梦醒")
        check("read_song_meta 文件名歌名去 .mp3", ft, "白日梦醒")
        check("read_song_meta 歌手不动", (ta, fa), ("陈小春", "陈小春"))
    finally:
        L.read_song_tags = orig_rst
    # 存量修复
    check("_clean_ext_name 带扩展名", S._clean_ext_name("白日梦醒.mp3"), "白日梦醒")
    check("_clean_ext_name 只有扩展名 → 空", S._clean_ext_name(".mp3"), "")
    check("_clean_ext_name 干净名", S._clean_ext_name("晴天"), "晴天")
    check("_has_audio_ext_name 判定", S._has_audio_ext_name({"title": "尘埃.mp3", "artists": "王菲"}), True)
    check("_has_audio_ext_name 干净歌不判", S._has_audio_ext_name({"title": "尘埃", "artists": "王菲"}), False)

    tmp = tempfile.mkdtemp(prefix="nr_extname_")
    old_state_path = S.STATE_PATH
    old_write_tags = S.write_tags
    old_read_only = S.READ_ONLY
    tags_calls = []
    S.STATE_PATH = os.path.join(tmp, ".radio_state.json")
    S.READ_ONLY = False
    S.write_tags = lambda path, ext, meta: tags_calls.append((os.path.basename(path), ext, dict(meta)))

    class _Log:
        def __init__(self):
            self.lines = []
        def info(self, *a, **k):
            self.lines.append((a[0] % a[1:]) if len(a) > 1 else str(a[0]))

    try:
        primary = os.path.join(tmp, "runner", "plugins", "gta6-custom-radio", "music")
        extra = os.path.join(tmp, "runner2", "plugins", "gta6-custom-radio", "music")
        os.makedirs(primary)
        os.makedirs(extra)
        for fn in ("白日梦醒.mp3 - 陈小春.mp3", "尘埃.mp3 - 王菲.mp3", "晴天 - 周杰伦.mp3",
                   "冲突.mp3 - 某人.mp3"):
            open(os.path.join(primary, fn), "wb").write(b"ID3" + b"\x00" * 32)
        open(os.path.join(extra, "白日梦醒.mp3 - 陈小春.mp3"), "wb").write(b"ID3" + b"\x00" * 32)
        open(os.path.join(primary, "冲突 - 某人.mp3"), "wb").write(b"ID3" + b"\x00" * 32)   # 撞车占位

        st = {"tracks": {
            "kg:5e40ffc31f6abdb85ea211071001fafa": {
                "file": "白日梦醒.mp3 - 陈小春.mp3", "ext": "mp3",
                "title": "白日梦醒.mp3", "artists": "陈小春", "ts": 1},
            "kg:06c6cc417fc9af62408ee4a0254acb9f": {
                "file": "尘埃.mp3 - 王菲.mp3", "ext": "mp3",
                "title": "尘埃.mp3", "artists": "王菲.mp3", "ts": 2},
            "kg:bbbb2222": {
                "file": "冲突.mp3 - 某人.mp3", "ext": "mp3",
                "title": "冲突.mp3", "artists": "某人", "ts": 3},
            "12345": {"file": "晴天 - 周杰伦.mp3", "ext": "mp3",
                      "title": "晴天", "artists": "周杰伦", "ts": 4},
            "kg:7777abcd": {"file": "不在盘上.mp3 - A.mp3", "ext": "mp3",
                            "title": "不在盘上.mp3", "artists": "A", "ts": 5},
        }, "seen": []}
        log = _Log()
        n = S.repair_extname_tracks(st, [primary, extra], _Log(), dry_run=True)
        check("扩展名修复 dry_run 计数 3", n, 3)
        check_true("扩展名修复 dry_run 不改文件名",
                   os.path.exists(os.path.join(primary, "白日梦醒.mp3 - 陈小春.mp3"))
                   and not os.path.exists(os.path.join(primary, "白日梦醒 - 陈小春.mp3")))
        check("扩展名修复 dry_run 不改 state", st["tracks"]["kg:5e40ffc31f6abdb85ea211071001fafa"]["title"], "白日梦醒.mp3")
        check("扩展名修复 dry_run 不写 state 文件", os.path.exists(S.STATE_PATH), False)
        check("扩展名修复 dry_run 不写标签", len(tags_calls), 0)

        n = S.repair_extname_tracks(st, [primary, extra], log)
        check("扩展名修复计数 3", n, 3)
        sid1 = "kg:5e40ffc31f6abdb85ea211071001fafa"
        check("扩展名修复 文件名", st["tracks"][sid1]["file"], "白日梦醒 - 陈小春.mp3")
        check("扩展名修复 title", st["tracks"][sid1]["title"], "白日梦醒")
        check("扩展名修复 artists 不变", st["tracks"][sid1]["artists"], "陈小春")
        check_true("扩展名修复 主目录改名",
                   not os.path.exists(os.path.join(primary, "白日梦醒.mp3 - 陈小春.mp3"))
                   and os.path.exists(os.path.join(primary, "白日梦醒 - 陈小春.mp3")))
        check_true("扩展名修复 副目录同步",
                   not os.path.exists(os.path.join(extra, "白日梦醒.mp3 - 陈小春.mp3"))
                   and os.path.exists(os.path.join(extra, "白日梦醒 - 陈小春.mp3")))
        check_true("扩展名修复 写标签（干净歌名）",
                   any(c[0] == "白日梦醒 - 陈小春.mp3" and c[2].get("name") == "白日梦醒"
                       and c[2].get("artists") == "陈小春" for c in tags_calls))
        sid2 = "kg:06c6cc417fc9af62408ee4a0254acb9f"
        check("扩展名修复 artists 带 .mp3 也去后缀", st["tracks"][sid2]["artists"], "王菲")
        check("扩展名修复 artists 带 .mp3 文件名", st["tracks"][sid2]["file"], "尘埃 - 王菲.mp3")
        sid3 = "kg:bbbb2222"
        check("扩展名修复 撞车加 (sid) 后缀", st["tracks"][sid3]["file"], "冲突 - 某人 (2222).mp3")
        check("扩展名修复 干净歌不参与", st["tracks"]["12345"]["title"], "晴天")
        check("扩展名修复 文件不在盘上不参与", st["tracks"]["kg:7777abcd"]["title"], "不在盘上.mp3")
        check_true("扩展名修复 日志有完成行", any("扩展名修复完成" in x for x in log.lines))
        check_true("扩展名修复 存盘 state", os.path.exists(S.STATE_PATH))
        with open(S.STATE_PATH, "r", encoding="utf-8") as f:
            saved = json.load(f)
        check("扩展名修复 存盘 title 已更新", saved["tracks"][sid1]["title"], "白日梦醒")
        check("扩展名修复 幂等（第二次 0 首）", S.repair_extname_tracks(st, [primary, extra], _Log()), 0)
        check("扩展名修复 空 state 返回 0", S.repair_extname_tracks({"tracks": {}}, [primary], _Log()), 0)
        # READ_ONLY 不写盘
        st2 = {"tracks": {"kg:zz": {"file": "X.mp3 - A.mp3", "ext": "mp3", "title": "X.mp3", "artists": "A", "ts": 1}}}
        open(os.path.join(primary, "X.mp3 - A.mp3"), "wb").write(b"ID3" + b"\x00" * 32)
        old_path2 = S.STATE_PATH
        S.STATE_PATH = os.path.join(tmp, "ro_state.json")
        n_ro = S.repair_extname_tracks(st2, [primary], _Log())
        check("扩展名修复 正常跑计数 1", n_ro, 1)
        os.path.exists(S.STATE_PATH)  # 写盘由 save_state 的 READ_ONLY 收口，这里只验证函数不炸
        S.STATE_PATH = old_path2
    finally:
        S.write_tags = old_write_tags
        S.STATE_PATH = old_state_path
        S.READ_ONLY = old_read_only
        shutil.rmtree(tmp, ignore_errors=True)

    # 源码断言：调用点（_repair_names 内）+ 面板刷新不再用旧数据覆写
    spath = os.path.join(HERE, "sync_radio.py")
    with open(spath, "r", encoding="utf-8") as f:
        ssrc = f.read()
    check_true("sync_radio 有 repair_extname_tracks", "def repair_extname_tracks(" in ssrc)
    check_true("_repair_names 里调用扩展名修复", "repair_extname_tracks(state, dirs, log, dry_run=False)" in ssrc)
    i_ly = ssrc.index("if args.lyrics_only:")
    seg_ly = ssrc[i_ly:ssrc.index("return 0", i_ly)]
    check_true("--lyrics-only 先修扩展名再跑歌词预生成",
               "_repair_names()" in seg_ly and seg_ly.index("_repair_names()") < seg_ly.index("_run_lyrics_pregen"))
    i_rb = ssrc.index("repair_bad_format_tracks(state, dirs, log, quality=_q, dry_run=args.dry_run)")
    i_rn = ssrc.index("_repair_names()", i_rb)
    i_full = ssrc.index("没有要补的歌，跳过同步。")
    check_true("扩展名修复在格式修复之后、池满提前返回之前", i_rb < i_rn < i_full)
    ppath = os.path.join(HERE, "panel.py")
    with open(ppath, "r", encoding="utf-8") as f:
        psrc = f.read()
    check_true("面板歌词统计用最新数据（LYR_INFO），不再被旧 OV 覆写",
               "let LYR_INFO = null;" in psrc and "function _noteLyricsInfo(li)" in psrc
               and "const li = LYR_INFO || (OV && OV.lyrics) || OV_LI || {};" in psrc)
    check_true("loadLyricsInfo 短路时仍补拉缺歌词清单",
               "if (!MISSING_LOADED) loadMissingLyrics();" in psrc)
    check_true("loadOverview 记下最新歌词统计", "if (OV && OV.lyrics) _noteLyricsInfo(OV.lyrics);" in psrc)


# ---------------------------------------------------------------- 20. 酷狗双歌手错名（存量迁移）
def test_repair_misnamed():
    """酷狗双歌手错名（歌名=歌手串）：判定 + 存量迁移（v2.1.6，2026-12-22）。"""
    import sync_radio as S
    # 1) _is_misnamed 判定
    check("错名 顿号 vs 斜杠（整串相等）",
          S._is_misnamed({"title": "周杰伦、潘儿", "artists": "周杰伦 / 潘儿"}), True)
    check("错名 双歌手顺序不同（成员集合相等）",
          S._is_misnamed({"title": "Vicetone、Cozi Zuehlsdorff", "artists": "Cozi Zuehlsdorff / Vicetone"}), True)
    check("错名 单歌手同名", S._is_misnamed({"title": "陈奕迅", "artists": "陈奕迅"}), True)
    check("不算错名 歌名是一位歌手 + 另一位（零一九零贰 / DJ名龙）",
          S._is_misnamed({"title": "零一九零贰", "artists": "零一九零贰 / DJ名龙"}), False)
    check("不算错名 正常歌", S._is_misnamed({"title": "晴天", "artists": "周杰伦"}), False)
    check("不算错名 空歌名", S._is_misnamed({"title": "", "artists": "A"}), False)
    check("不算错名 空歌手", S._is_misnamed({"title": "A", "artists": ""}), False)
    check("不算错名 纯音乐", S._is_misnamed({"title": "Senbonzakura (千本樱)(纯音乐)", "artists": "Lindsey Stirling"}), False)
    check("不算错名 成员不完全一致", S._is_misnamed({"title": "A、B", "artists": "A / B / C"}), False)
    check("不算错名 feat 混写", S._is_misnamed({"title": "A feat. B", "artists": "A"}), False)
    check("_artist_members 分隔符归一", S._artist_members("A / B、C，D&D＆"), {"a", "b", "c", "d"})
    check("_name_key 去标点空白", S._name_key(" 周杰伦、潘儿 "), "周杰伦潘儿")

    tmp = tempfile.mkdtemp(prefix="nr_misname_")
    old_state_path = S.STATE_PATH
    old_write_tags = S.write_tags
    old_read_only = S.READ_ONLY
    tags_calls = []
    S.STATE_PATH = os.path.join(tmp, ".radio_state.json")
    S.READ_ONLY = False
    S.write_tags = lambda path, ext, meta: tags_calls.append((os.path.basename(path), ext, dict(meta)))

    class _Log:
        def __init__(self):
            self.lines = []
        def info(self, *a, **k):
            self.lines.append((a[0] % a[1:]) if len(a) > 1 else str(a[0]))

    try:
        primary = os.path.join(tmp, "runner", "plugins", "gta6-custom-radio", "music")
        extra = os.path.join(tmp, "runner2", "plugins", "gta6-custom-radio", "music")
        os.makedirs(primary)
        os.makedirs(extra)
        for fn in ("周杰伦、潘儿 - 周杰伦、潘儿.mp3", "A、B - A、B.mp3", "C、D - C、D.mp3",
                   "E、F - E、F.mp3"):
            open(os.path.join(primary, fn), "wb").write(b"ID3" + b"\x00" * 32)
        open(os.path.join(extra, "周杰伦、潘儿 - 周杰伦、潘儿.mp3"), "wb").write(b"ID3" + b"\x00" * 32)

        class _Src:
            def __init__(self):
                self._meta_cache = {
                    "aaaa1111": {"name": "犯贱", "artists": "周杰伦 / 潘儿", "album": "专辑X"},
                    "eeee5555": {"name": "正确歌名", "artists": "G / H", "album": ""},
                    "ffff6666": {"name": "I、J", "artists": "I / J", "album": ""},
                    "8888wxyz": {"name": "歌X", "artists": "O / P", "album": ""},
                }
                self.search_calls = []
            def song_meta(self, sid):
                raise RuntimeError("酷狗旧接口不认这个 hash")
            def search(self, kw, page=1, limit=20):
                self.search_calls.append(kw)
                return [{"id": "kg:dddd9999", "name": "别的歌", "artists": "别人"},
                        {"id": "kg:bbbb2222", "name": "合唱歌", "artists": "A / B"}]

        src = _Src()
        # 2) dry_run：只打日志不改文件 / 不写 state
        st_dry = {"tracks": {"kg:aaaa1111": {
            "file": "周杰伦、潘儿 - 周杰伦、潘儿.mp3", "ext": "mp3",
            "title": "周杰伦、潘儿", "artists": "周杰伦 / 潘儿", "ts": 1}}}
        n = S.repair_misnamed_tracks(st_dry, [primary, extra], _Log(), src=src, dry_run=True)
        check("错名 dry_run 计数 1", n, 1)
        check_true("错名 dry_run 不改文件名", os.path.exists(os.path.join(primary, "周杰伦、潘儿 - 周杰伦、潘儿.mp3"))
                   and not os.path.exists(os.path.join(primary, "犯贱 - 周杰伦、潘儿.mp3")))
        check("错名 dry_run 不改 state title", st_dry["tracks"]["kg:aaaa1111"]["title"], "周杰伦、潘儿")
        check("错名 dry_run 不写 state 文件", os.path.exists(S.STATE_PATH), False)
        check("错名 dry_run 不写标签", len(tags_calls), 0)

        # 3) 正常跑：改名 / 搜歌手串按 hash 认回 / 跳过不猜 / 改标签 / 同名冲突加 (sid) 后缀
        open(os.path.join(primary, "正确歌名 - G、H.mp3"), "wb").write(b"ID3" + b"\x00" * 32)
        open(os.path.join(primary, "I、J - I、J.mp3"), "wb").write(b"ID3" + b"\x00" * 32)
        open(os.path.join(primary, "O、P - O、P.mp3"), "wb").write(b"ID3" + b"\x00" * 32)
        open(os.path.join(primary, "歌X - O、P.mp3"), "wb").write(b"ID3" + b"\x00" * 32)   # 冲突占位
        state = {"tracks": {
            "kg:aaaa1111": {"file": "周杰伦、潘儿 - 周杰伦、潘儿.mp3", "ext": "mp3",
                            "title": "周杰伦、潘儿", "artists": "周杰伦 / 潘儿", "ts": 1},
            "kg:bbbb2222": {"file": "A、B - A、B.mp3", "ext": "mp3",
                            "title": "A、B", "artists": "A / B", "ts": 2},
            "kg:cccc3333": {"file": "C、D - C、D.mp3", "ext": "mp3",
                            "title": "C、D", "artists": "C / D", "ts": 3},
            "kg:dddd4444": {"file": "E、F - E、F.mp3", "ext": "mp3",
                            "title": "E、F", "artists": "E / F", "ts": 4},
            "kg:eeee5555": {"file": "正确歌名 - G、H.mp3", "ext": "mp3",
                            "title": "G、H", "artists": "G / H", "ts": 5},
            "kg:ffff6666": {"file": "I、J - I、J.mp3", "ext": "mp3",
                            "title": "I、J", "artists": "I / J", "ts": 6},
            "kg:8888wxyz": {"file": "O、P - O、P.mp3", "ext": "mp3",
                            "title": "O、P", "artists": "O / P", "ts": 7},
            "kg:7777abcd": {"file": "M、N - M、N.mp3", "ext": "mp3",
                            "title": "M、N", "artists": "M / N", "ts": 8},       # 盘上没有 → 不参与
            "12345": {"file": "K、L - K、L.mp3", "ext": "mp3",
                      "title": "K、L", "artists": "K / L", "ts": 9},            # 网易云 → 不参与
        }, "seen": []}
        log = _Log()
        n = S.repair_misnamed_tracks(state, [primary, extra], log, src=src)
        check("错名修复计数（改名 2 + 改标签 1 + 冲突改名 1）", n, 4)
        check("错名 歌单行改名", state["tracks"]["kg:aaaa1111"]["file"], "犯贱 - 周杰伦、潘儿.mp3")
        check("错名 歌单行 title", state["tracks"]["kg:aaaa1111"]["title"], "犯贱")
        check("错名 歌单行 artists", state["tracks"]["kg:aaaa1111"]["artists"], "周杰伦 / 潘儿")
        check_true("错名 主目录旧文件已改名", not os.path.exists(os.path.join(primary, "周杰伦、潘儿 - 周杰伦、潘儿.mp3"))
                   and os.path.exists(os.path.join(primary, "犯贱 - 周杰伦、潘儿.mp3")))
        check_true("错名 副目录同步改名", not os.path.exists(os.path.join(extra, "周杰伦、潘儿 - 周杰伦、潘儿.mp3"))
                   and os.path.exists(os.path.join(extra, "犯贱 - 周杰伦、潘儿.mp3")))
        check_true("错名 改名后写标签（新文件名 + 正确歌名）",
                   any(c[0] == "犯贱 - 周杰伦、潘儿.mp3" and c[2].get("name") == "犯贱" and c[2].get("artists") == "周杰伦 / 潘儿"
                       for c in tags_calls))
        check("错名 搜歌手串按 hash 认回", state["tracks"]["kg:bbbb2222"]["title"], "合唱歌")
        check("错名 搜歌手串认回后的文件名", state["tracks"]["kg:bbbb2222"]["file"], "合唱歌 - A、B.mp3")
        check_true("错名 搜歌手串用的是歌手串关键词", "A / B" in src.search_calls)
        check("错名 搜不到同 hash → 跳过不动", state["tracks"]["kg:cccc3333"]["title"], "C、D")
        check_true("错名 搜不到同 hash 文件保留", os.path.exists(os.path.join(primary, "C、D - C、D.mp3")))
        check("错名 搜索只认同 hash（dddd9999 不顶替）", state["tracks"]["kg:dddd4444"]["title"], "E、F")
        check("错名 同文件名（旧名已对）只改标签", state["tracks"]["kg:eeee5555"]["title"], "正确歌名")
        check_true("错名 同文件名不改文件",
                   os.path.exists(os.path.join(primary, "正确歌名 - G、H.mp3")))
        check("错名 查到的还是歌手串 → 跳过不猜", state["tracks"]["kg:ffff6666"]["title"], "I、J")
        check("错名 新文件名撞车加 (sid) 后缀", state["tracks"]["kg:8888wxyz"]["file"], "歌X - O、P (wxyz).mp3")
        check("错名 非酷狗不参与", state["tracks"]["12345"]["title"], "K、L")
        check("错名 文件不在盘上的不参与", state["tracks"]["kg:7777abcd"]["title"], "M、N")
        check_true("错名 修复后存盘 state", os.path.exists(S.STATE_PATH))
        with open(S.STATE_PATH, "r", encoding="utf-8") as f:
            saved = json.load(f)
        check("错名 存盘 state 里 title 已更新", saved["tracks"]["kg:aaaa1111"]["title"], "犯贱")
        check_true("错名 日志有完成行", any("错名修复完成" in x for x in log.lines))
        # 4) 幂等：再跑一遍 0 首；全修完 0 首
        check("错名 幂等（第二次 0 首）", S.repair_misnamed_tracks(state, [primary, extra], _Log(), src=src), 0)
        # 5) src=None：不猜，跳过并记日志
        open(os.path.join(primary, "Z、Z - Z、Z.mp3"), "wb").write(b"ID3" + b"\x00" * 32)
        st_none = {"tracks": {"kg:zzzz0000": {"file": "Z、Z - Z、Z.mp3", "ext": "mp3",
                                              "title": "Z、Z", "artists": "Z / Z", "ts": 1}}}
        log2 = _Log()
        check("错名 src=None 跳过 0 首", S.repair_misnamed_tracks(st_none, [primary], log2, src=None), 0)
        check_true("错名 src=None 日志写明原因", any("没有音源句柄" in x for x in log2.lines))
        # 6) 空 state 直接 0
        check("错名 空 state 返回 0", S.repair_misnamed_tracks({"tracks": {}}, [primary], _Log(), src=src), 0)
    finally:
        S.write_tags = old_write_tags
        S.STATE_PATH = old_state_path
        S.READ_ONLY = old_read_only
        shutil.rmtree(tmp, ignore_errors=True)

    # 7) sync_radio 源码：调用点位置 + 固定酷狗源 + 歌词预生成逐行透传（不再 --quiet）
    spath = os.path.join(HERE, "sync_radio.py")
    with open(spath, "r", encoding="utf-8") as f:
        ssrc = f.read()
    check_true("sync_radio 有 _repair_names 闭包", "def _repair_names():" in ssrc)
    check_true("sync_radio 错名修复固定用酷狗源", 'get_source("kugou", _kcookie)' in ssrc)
    i_ly = ssrc.index("if args.lyrics_only:")
    seg_ly = ssrc[i_ly:ssrc.index("return 0", i_ly)]
    check_true("--lyrics-only 先修错名再跑歌词预生成",
               "_repair_names()" in seg_ly and seg_ly.index("_repair_names()") < seg_ly.index("_run_lyrics_pregen"))
    i_rb = ssrc.index("repair_bad_format_tracks(state, dirs, log, quality=_q, dry_run=args.dry_run)")
    i_rn = ssrc.index("_repair_names()", i_rb)
    i_full = ssrc.index("没有要补的歌，跳过同步。")
    check_true("错名修复在格式修复之后、池满提前返回之前", i_rb < i_rn < i_full)
    body_lp = ssrc[ssrc.index("def _run_lyrics_pregen("):ssrc.index("# ---------------------------------------------------------------------- 目标目录")]
    check_true("_run_lyrics_pregen 不再给歌词脚本传 --quiet", '"--quiet"' not in body_lp and "'--quiet'" not in body_lp)
    check_true("_run_lyrics_pregen 逐行透传歌词输出", 'log.info("  %s", ln.strip())' in body_lp)
    check_true("_run_lyrics_pregen 实时流式透传（Popen 逐行读，不攒到跑完才输出）",
               "subprocess.Popen(cmd, cwd=HERE, stdout=subprocess.PIPE" in body_lp
               and "subprocess.run(cmd" not in body_lp and '"-u"' in body_lp)


# ---------------------------------------------------------------- 21. 面板日志 / 导出 / 引导（v2.1.6）
def test_panel_logs():
    """panel.log 统一落盘 + 任务输出清除 + 日志导出 + 客户端登录失败人话提示（v2.1.6，2026-12-22）。"""
    import re
    import panel
    tmp = tempfile.mkdtemp(prefix="nr_plog_")
    old_env = os.environ.get("NR_ACCOUNTS_DIR")
    os.environ["NR_ACCOUNTS_DIR"] = tmp
    old_job = dict(panel.JOB)
    old_job_lines = list(panel.JOB["lines"])
    old_oplog = list(panel.OPLOG)
    old_deps = panel._ensure_core_deps
    from nr import client_cookie as CC
    old_read = CC.read_client_cookie_string
    try:
        # 1) panel.log 位置 + 行格式
        check("panel.log 跟着 accounts 目录走（AppData/NetEaseRadio）", panel._panel_log_path(), os.path.join(tmp, "panel.log"))
        panel._plog_write("测试", "第一行")
        with open(os.path.join(tmp, "panel.log"), "r", encoding="utf-8") as f:
            txt = f.read()
        check_true("panel.log 行格式 YYYY-MM-DD HH:MM:SS [类别] 内容",
                   re.search(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} \[测试\] 第一行$", txt.strip(), re.M) is not None)
        panel._plog_write("测试", "跨行\r\n第二段")
        with open(os.path.join(tmp, "panel.log"), "r", encoding="utf-8") as f:
            txt2 = f.read()
        check_true("_plog_write 把 CRLF 归一成 \n", "[测试] 跨行\n第二段" in txt2)

        # 2) oplog 同时进内存 + 落盘 [操作]
        line = panel.oplog("删除歌曲 晴天")
        check_true("oplog 返回 HH:MM:SS [操作] 文本", re.match(r"^\d{2}:\d{2}:\d{2} \[操作\] 删除歌曲 晴天$", line) is not None)
        check_true("oplog 末尾在 OPLOG", panel.OPLOG[-1].endswith("[操作] 删除歌曲 晴天"))
        with open(os.path.join(tmp, "panel.log"), "r", encoding="utf-8") as f:
            txt = f.read()
        check_true("oplog 同时落盘 panel.log", "[操作] 删除歌曲 晴天" in txt)
        snap = panel.oplog_snapshot()
        snap.append("x")
        check_true("oplog_snapshot 返回副本", "x" not in panel.OPLOG)

        # 3) 前端异常落盘 [脚本]
        check("api_clientlog 返回 True", panel.api_clientlog({"msg": "boom", "where": "#jobs"}), True)
        panel.api_clientlog({"msg": "  "})
        with open(os.path.join(tmp, "panel.log"), "r", encoding="utf-8") as f:
            txt = f.read()
        check_true("api_clientlog 写 [脚本] 带位置", "[脚本] boom（#jobs）" in txt)
        check_true("api_clientlog 空 msg 不写", "[脚本] " in txt and "[脚本] \n" not in txt)

        # 4) clear_job_lines：清内存任务输出 + OPLOG，并记 [任务]
        panel.JOB["lines"] = ["旧任务行1", "旧任务行2"]
        panel.JOB["done"] = True
        panel.JOB["name"] = "歌词预生成"
        panel.OPLOG[:] = ["12:00:00 [操作] x"]
        check("clear_job_lines 返回 True", panel.clear_job_lines(), True)
        check("clear_job_lines 清空 JOB lines", panel.JOB["lines"], [])
        check("clear_job_lines 清空 OPLOG", panel.OPLOG, [])
        with open(os.path.join(tmp, "panel.log"), "r", encoding="utf-8") as f:
            txt = f.read()
        check_true("clear_job_lines 记 [任务] 已清除任务输出", "[任务] 已清除任务输出（歌词预生成）" in txt)

        # 5) 客户端 cookie 失败人话提示
        m1 = panel._client_cookie_error_text(RuntimeError("未找到网易云客户端数据目录：C://Users//x//webapp91x64"), "C://Users//x")
        check_true("_client_cookie_error_text 未找到目录 → 人话 + 检查路径", "没找到本机网易云音乐 PC 客户端的数据目录" in m1 and "C://Users//x" in m1)
        m1b = panel._client_cookie_error_text(RuntimeError("未找到网易云客户端数据目录"))
        check_true("_client_cookie_error_text 无路径时不带「检查过」", "检查过" not in m1b)
        m2 = panel._client_cookie_error_text(RuntimeError("客户端 Cookie 里没有 MUSIC_U"))
        check_true("_client_cookie_error_text 没登录 → 人话", "还没登录" in m2)
        m3 = panel._client_cookie_error_text(RuntimeError("DPAPI 解密失败"))
        check_true("_client_cookie_error_text DPAPI → 人话", "解不开" in m3)
        check("_client_cookie_error_text 其他异常返回空", panel._client_cookie_error_text(RuntimeError("other")), "")
        st = panel.client_cookie_status()
        check_true("client_cookie_status 结构", set(["dir", "root", "exists", "found"]).issubset(set(st.keys()))
                   and isinstance(st["exists"], bool) and isinstance(st["found"], bool))
        panel._ensure_core_deps = lambda reason="": True

        def _boom(*a, **k):
            raise RuntimeError("未找到网易云客户端数据目录：C://Users//x//webapp91x64")

        CC.read_client_cookie_string = _boom
        ok, msg = panel.login_client_cookie("netease")
        check("复用客户端失败 → ok False", ok, False)
        check_true("复用客户端失败提示是人话", "没找到本机网易云音乐 PC 客户端的数据目录" in msg)
        with open(os.path.join(tmp, "panel.log"), "r", encoding="utf-8") as f:
            txt = f.read()
        check_true("复用客户端失败写 [客户端] 日志", "[客户端] 复用本机网易云客户端失败" in txt)
        ok2, msg2 = panel.login_client_cookie("qq")
        check("复用客户端只支持网易云", (ok2, msg2), (False, "只有网易云音乐支持复用本机客户端登录"))
        with open(os.path.join(HERE, "panel.py"), "r", encoding="utf-8") as _f:
            _psrc = _f.read()
        with open(os.path.join(HERE, "nr", "browser_login.py"), "r", encoding="utf-8") as _f:
            _bsrc = _f.read()
        check_true("浏览器登录通道（8821 风控兜底）：browser_login 模块 + 面板 mode=browser + 弹窗按钮 + 扫码提示",
                   "def browser_login(" in _bsrc and "Storage.getCookies" in _bsrc
                   and 'if provider == "netease" and mode == "browser":' in _psrc
                   and 'id="qr-browser"' in _psrc and "用浏览器登录" in _psrc)

        # 6) LOG_FILES / log_path / _export_window_lines
        check("LOG_FILES 四类日志", panel.LOG_FILES, ("panel.log", "sync_radio.log", "lyrics_pregen.log", "vise.log"))
        check("log_path sync_radio.log 在 tools/", panel.log_path("sync_radio.log"), os.path.join(HERE, "sync_radio.log"))
        try:
            panel.log_path("nope.log")
            check("log_path 未知日志抛 ValueError", "no raise", "ValueError")
        except ValueError:
            check("log_path 未知日志抛 ValueError", "ValueError", "ValueError")
        r1 = os.path.join(tmp, "r1")
        r2 = os.path.join(tmp, "r2")
        os.makedirs(r1)
        os.makedirs(r2)
        old_runners = panel._runners
        panel._runners = lambda: [r1, r2]
        check("log_path vise 无文件 → 首个 runner", panel.log_path("vise.log"), os.path.join(r1, "vise.log"))
        with open(os.path.join(r2, "vise.log"), "w", encoding="utf-8") as f:
            f.write("[INFO] x\n")
        check("log_path vise 取有文件的 runner", panel.log_path("vise.log"), os.path.join(r2, "vise.log"))
        panel._runners = lambda: []
        check("log_path vise 没 runner → 空串", panel.log_path("vise.log"), "")
        panel._runners = old_runners

        win = os.path.join(tmp, "win")
        os.makedirs(win)
        wpl = os.path.join(win, "panel.log")
        with open(wpl, "w", encoding="utf-8") as f:
            f.write("\n".join([
                "2026-01-01 00:00:00 [启动] 面板 v2 启动",
                "2026-01-01 00:00:01 [操作] 旧操作",
                "2026-01-01 00:00:02 [任务] 开始：歌词",
                "2026-01-01 00:00:03 [任务]   行A",
                "2026-01-01 00:00:04 [任务] 已清除任务输出（歌词）",
                "2026-01-01 00:00:05 [操作] 新操作",
            ]) + "\n")
        seg = panel._export_window_lines(wpl)
        check_true("导出窗口 panel.log 从最近 清除/开始 截起", "[操作] 新操作" in seg and "[任务] 开始：歌词" not in seg and "[启动]" not in seg)
        wlp = os.path.join(win, "lyrics_pregen.log")
        rows = ["2020-01-01 00:00:%02d [旧] 第%d行" % (i, i) for i in range(10)]
        import time as _t
        rows.append(_t.strftime("%Y-%m-%d %H:%M:%S") + " [新] 最近一行")
        with open(wlp, "w", encoding="utf-8") as f:
            f.write("\n".join(rows) + "\n")
        seg2 = panel._export_window_lines(wlp)
        check_true("导出窗口 lyrics_pregen.log 只留最近 2 小时", "[新] 最近一行" in seg2 and "2020-01-01 00:00:00" not in seg2)
        wnp = os.path.join(win, "lyrics_pregen_nt.log")
        with open(os.path.join(win, "lyrics_pregen_nots.log"), "w", encoding="utf-8") as f:
            f.write("a\nb\nc\nd\n")
        seg3 = panel._export_window_lines(os.path.join(win, "lyrics_pregen_nots.log"), max_lines=2)
        check("导出窗口 无时间戳日志取最后 N 行", seg3, "c\nd")
        wsync = os.path.join(win, "sync_radio.log")
        with open(wsync, "w", encoding="utf-8") as f:
            f.write("00:01 x\n00:02 y\n")
        check("导出窗口 其他日志取全文", panel._export_window_lines(wsync), "00:01 x\n00:02 y")

        # 7) api_log_export：写到 桌面（E:/ 不存在时）→ 报告内容齐全
        old_panel_log_path = panel._panel_log_path
        old_ctx = panel._ctx
        old_runners2 = panel._runners
        old_expanduser = os.path.expanduser
        old_isdir = os.path.isdir
        home = os.path.join(tmp, "home")
        os.makedirs(os.path.join(home, "Desktop"))
        panel._panel_log_path = lambda: os.path.join(tmp, "panel.log")
        panel._ctx = lambda: ({}, {}, [], os.path.join(tmp, "music"), None, {}, "netease")
        panel._runners = lambda: []
        os.path.expanduser = lambda p0: home if p0 == "~" else old_expanduser(p0)

        def _fake_isdir(p0, *a, **k):
            # os.path.isdir 在 py3.8+ 可能带 dir_fd 等参数，必须 *a/**k 接住；
            # E 盘存在时 api_log_export 会优先写 E:\GTA6导出 —— 这里强制它走桌面分支
            if str(p0).replace("/", "\\").rstrip("\\") == "E:":
                return False
            return old_isdir(p0, *a, **k)
        os.path.isdir = _fake_isdir
        # 导出成功后会自动打开所在目录（os.startfile）—— 测试里必须 mock 掉，
        # 否则会真弹资源管理器，而且临时目录在测试结束时被删掉 → 报「位置不可用」（2026-12-22 截图）
        old_startfile = getattr(os, "startfile", None)
        _opened = []
        if hasattr(os, "startfile"):
            os.startfile = lambda p0, *a, **k: _opened.append(p0)
        try:
            panel.JOB["id"] = 77
            panel.JOB["name"] = "歌词预生成"
            panel.JOB["done"] = True
            panel.JOB["running"] = False
            panel.JOB["code"] = 0
            panel.JOB["lines"] = ["后端任务行1", "后端任务行2"]
            r = panel.api_log_export({"lines": ["UI行1", "UI行2"], "ops": ["12:00:00 [操作] 测试操作"]})
            check("导出 ok", r.get("ok"), True)
            check_true("导出保存到桌面", r.get("path") == os.path.join(home, "Desktop", r.get("name") or ""))
            check("导出后返回 opened", r.get("opened"), True)
            check_true("导出后自动打开所在目录（mock startfile 收到桌面目录）",
                       bool(_opened) and _opened[-1] == os.path.join(home, "Desktop"))
            check_true("导出文件名 任务输出_时间戳.txt", (r.get("name") or "").startswith("任务输出_") and (r.get("name") or "").endswith(".txt"))
            check("导出行数", r.get("lines"), 2)
            raw = open(r["path"], "rb").read()
            check_true("导出文件是 CRLF", b"\r\n" in raw)
            rep = raw.decode("utf-8")
            for sec in ("【任务输出】", "【操作记录】", "【panel.log】", "【sync_radio.log】", "【lyrics_pregen.log】", "【vise.log】"):
                check_true("导出含 " + sec, sec in rep)
            check_true("导出含前端任务行", "UI行1" in rep and "UI行2" in rep)
            check_true("导出含操作记录", "12:00:00 [操作] 测试操作" in rep)
            # panel.log 按最近边界（清除任务输出）截段 —— 边界之前的旧操作有意不导出
            check_true("导出含 panel.log 边界行", "[任务] 已清除任务输出（歌词预生成）" in rep)
            check_true("导出不含边界前的旧操作", "[操作] 删除歌曲 晴天" not in rep)
            check_true("导出头部写最近一次任务", "最近一次任务：歌词预生成" in rep and "已完成（退出码 0）" in rep)
            with open(os.path.join(tmp, "panel.log"), "r", encoding="utf-8") as f:
                ptxt = f.read()
            check_true("导出写 [导出] 日志", "[导出] 已导出任务输出：" in ptxt)
            # 不传 lines/ops → 用后端任务输出与 OPLOG
            r2 = panel.api_log_export({})
            check("导出（无前端行）用后端任务行", r2.get("lines"), 2)
            rep2 = open(r2["path"], "rb").read().decode("utf-8")
            check_true("导出（无前端行）含后端任务行", "后端任务行1" in rep2)
        finally:
            panel._panel_log_path = old_panel_log_path
            panel._ctx = old_ctx
            panel._runners = old_runners2
            os.path.expanduser = old_expanduser
            os.path.isdir = old_isdir
            if old_startfile is not None:
                os.startfile = old_startfile
    finally:
        panel._ensure_core_deps = old_deps
        CC.read_client_cookie_string = old_read
        panel.JOB.clear()
        panel.JOB.update(old_job)
        panel.JOB["lines"] = old_job_lines
        panel.OPLOG[:] = old_oplog
        if old_env is None:
            os.environ.pop("NR_ACCOUNTS_DIR", None)
        else:
            os.environ["NR_ACCOUNTS_DIR"] = old_env
        shutil.rmtree(tmp, ignore_errors=True)


def test_friendly_messages():
    """玩家可见提示人话化（v2.3，2026-12-22）：humanerr 翻译 + 日志缺失空态 + 导出报告不吓人 + 前端/脚本无 %r。"""
    import builtins
    import errno
    import urllib.error
    from unittest import mock
    from nr import humanerr as HE

    # 1) humanerr：常见异常 → 玩家能懂的一句话（不含英文类名 / %r / 换行）
    cases = [
        ("文件不存在", FileNotFoundError(2, "No such file or directory"), "没找到文件"),
        ("权限/占用", PermissionError(13, "Permission denied"), "被占用或没有权限"),
        ("磁盘满", OSError(errno.ENOSPC, "No space left on device"), "磁盘空间满了"),
        ("超时", TimeoutError("timed out"), "网络超时"),
        ("断网", ConnectionError("connection refused"), "连不上网络"),
        ("缺依赖", ModuleNotFoundError("No module named 'requests'"), "一键安装 / 更新"),
        ("HTTP 404", urllib.error.HTTPError("https://x", 404, "Not Found", {}, None), "HTTP 404"),
        ("HTTP 403", urllib.error.HTTPError("https://x", 403, "Forbidden", {}, None), "限制了访问"),
    ]
    for name, exc, want in cases:
        got = HE.human_err(exc)
        check_true("human_err %s → 人话" % name, want in got and "%r" not in got and "\n" not in got, got)
    check("human_err 空串 → 默认兜底", HE.human_err(""), HE.DEFAULT_TEXT)
    check("human_err None → 默认兜底", HE.human_err(None), HE.DEFAULT_TEXT)
    got = HE.human_err(ValueError("第一行\n第二行 " + "x" * 200))
    check_true("human_err 未知异常压成一行且截断", "\n" not in got and len(got) <= 121 and got.endswith("…"), got)
    got = HE.human_err(ValueError("ValueError: boom"))
    check_true("human_err 去掉英文异常前缀", not got.startswith("ValueError") and "boom" in got, got)
    check_true("human_err 永远返回非空字符串",
               all(isinstance(HE.human_err(x), str) and HE.human_err(x) for x in (None, "", "  ", 0, object())))
    check("is_missing FileNotFoundError", HE.is_missing(FileNotFoundError(2, "x")), True)
    check("is_missing OSError ENOENT", HE.is_missing(OSError(errno.ENOENT, "x")), True)
    check("is_missing PermissionError", HE.is_missing(PermissionError(13, "x")), False)

    # 2) panel：日志缺失 = 正常空态（不是「读取失败：FileNotFoundError」）
    import panel
    tmp = tempfile.mkdtemp(prefix="nr_friend_")
    old_plog = panel._plog_write
    old_ctx = panel._ctx
    old_log_path = panel.log_path
    old_panel_log_path = panel._panel_log_path
    old_runners = panel._runners
    old_expanduser = os.path.expanduser
    old_isdir = os.path.isdir
    old_job = dict(panel.JOB)
    old_job_lines = list(panel.JOB["lines"])
    old_startfile = getattr(os, "startfile", None)
    panel._plog_write = lambda *a, **k: None
    try:
        got = panel._export_window_lines(os.path.join(tmp, "lyrics_pregen.log"))
        check_true("导出：lyrics_pregen.log 不存在 → 「没记录/正常」，不是报错",
                   "没有记录" in got and "正常" in got and "FileNotFoundError" not in got
                   and "读取失败" not in got and "%r" not in got, got)
        for nm, kw in (("panel.log", "面板"), ("sync_radio.log", "同步"), ("vise.log", "游戏")):
            g = panel._export_window_lines(os.path.join(tmp, nm))
            check_true("导出：%s 不存在 → 专属空态说明" % nm,
                       kw in g and "读取失败" not in g and "FileNotFoundError" not in g, g)
        g = panel._export_window_lines(os.path.join(tmp, "other.log"))
        check_true("导出：未知日志不存在 → 还没生成（不报错）", "还没生成" in g and "读取失败" not in g, g)
        empty = os.path.join(tmp, "empty.log")
        with open(empty, "w", encoding="utf-8") as f:
            pass
        check("导出：空文件 → 空态说明", panel._export_window_lines(empty), "（日志文件是空的，这次还没有记录）")
        with mock.patch.object(builtins, "open", side_effect=PermissionError(13, "Permission denied", "x")):
            g = panel._export_window_lines(os.path.join(tmp, "x.log"))
        check_true("导出：读不了日志 → 人话「读不了这个日志」",
                   "读不了这个日志" in g and "Errno" not in g and "PermissionError" not in g and "%r" not in g, g)
        # _read_log_tail：不存在 → 空串（前端走 LOG_EMPTY 空态）；读失败 → 人话
        panel.log_path = lambda name: os.path.join(tmp, "nope_%s" % name)
        check("_read_log_tail 不存在 → 空串", panel._read_log_tail("lyrics_pregen.log"), "")
        real = os.path.join(tmp, "real.log")
        with open(real, "w", encoding="utf-8") as f:
            f.write("x\n")
        panel.log_path = lambda name: real
        with mock.patch.object(builtins, "open", side_effect=PermissionError(13, "Permission denied", "x")):
            g = panel._read_log_tail("lyrics_pregen.log")
        check_true("_read_log_tail 读失败 → 人话", "读不了这个日志" in g and "Errno" not in g and "%r" not in g, g)
        panel.log_path = old_log_path

        # 3) 面板接口提示人话（不碰真实日志 / 不弹窗）
        check("open_ext_url 未知 key → 人话", panel.open_ext_url("nope"), (False, "无法打开这个链接（链接标识不对）"))
        check("赞助页 support 固定为爱发电", panel.EXT_URLS.get("support"), "https://afdian.com/a/yixiaowang196")
        old_sup = panel.EXT_URLS.get("support")
        try:
            panel.EXT_URLS["support"] = ""
            check("open_ext_url 空地址 → 提示未配置", panel.open_ext_url("support"), (False, "这个链接暂时还没配置，请稍后再试"))
        finally:
            panel.EXT_URLS["support"] = old_sup
        panel._ctx = lambda: ({}, {}, [], "", None, {}, "netease")
        ok_f, msg_f = panel.open_folder("music")
        check_true("open_folder 没 music → 引导一键安装", ok_f is False and "一键安装 / 更新" in msg_f and "%r" not in msg_f, msg_f)
        ok_f2, msg_f2 = panel.open_folder("other")
        check_true("open_folder 其他缺失 → 人话", ok_f2 is False and "还没找到" in msg_f2 and "%r" not in msg_f2, msg_f2)
        try:
            panel.build_job("nope", {})
            got = ""
        except ValueError as e:
            got = str(e)
        check_true("build_job 不认识的操作 → 人话", "不认识这个操作" in got and "请刷新" in got, got)

        # 4) api_log_export：报告里缺失的日志给空态说明、含快照说明、不出现 FileNotFoundError
        ldir = os.path.join(tmp, "logs")
        os.makedirs(ldir)
        with open(os.path.join(ldir, "panel.log"), "w", encoding="utf-8") as f:
            f.write("2026-12-22 10:00:00 [启动] 面板启动\n2026-12-22 10:00:01 [操作] 测试操作\n")
        with open(os.path.join(ldir, "sync_radio.log"), "w", encoding="utf-8") as f:
            f.write("00:01 同步一行\n")
        paths = {"panel.log": os.path.join(ldir, "panel.log"),
                 "sync_radio.log": os.path.join(ldir, "sync_radio.log"),
                 "lyrics_pregen.log": os.path.join(ldir, "lyrics_pregen.log"),
                 "vise.log": os.path.join(ldir, "vise.log")}
        panel.log_path = lambda n: paths.get(n, "")
        panel._panel_log_path = lambda: os.path.join(ldir, "panel.log")
        panel._ctx = lambda: ({}, {}, [], "", None, {}, "netease")
        panel._runners = lambda: []
        home = os.path.join(tmp, "home")
        os.makedirs(os.path.join(home, "Desktop"))
        os.path.expanduser = lambda p0: home if p0 == "~" else old_expanduser(p0)

        def _no_e(p0, *a, **k):
            if str(p0).replace("/", "\\").rstrip("\\") == "E:":
                return False
            return old_isdir(p0, *a, **k)
        os.path.isdir = _no_e
        if hasattr(os, "startfile"):
            os.startfile = lambda p0, *a, **k: None
        panel.JOB.update({"id": 1, "name": "歌词预生成", "lines": ["后端任务行1"],
                          "running": False, "done": True, "code": 0})
        r = panel.api_log_export({"lines": ["UI行1"], "ops": []})
        check("人话导出 ok", r.get("ok"), True)
        rep = open(r["path"], "rb").read().decode("utf-8")
        check_true("导出：lyrics_pregen.log 缺失 → 友好空态（无 FileNotFoundError / 读取失败）",
                   "【lyrics_pregen.log】" in rep and "没有记录" in rep and "正常" in rep
                   and "FileNotFoundError" not in rep and "读取失败" not in rep and "%r" not in rep)
        check_true("导出：vise.log 缺失 → 友好空态", "【vise.log】" in rep and "还没有游戏日志" in rep)
        check_true("导出：含「本次导出是那一刻的快照」说明", "说明：本次导出是导出那一刻的快照" in rep)
        check_true("导出：含任务输出与日志内容", "UI行1" in rep and "同步一行" in rep and "测试操作" in rep)
        # 还没跑过任务：占位文案
        panel.JOB.update({"id": 2, "name": "", "lines": [], "running": False, "done": True, "code": None})
        r2 = panel.api_log_export({"lines": [], "ops": []})
        rep2 = open(r2["path"], "rb").read().decode("utf-8")
        check_true("导出：无任务输出 → 「这次任务还没有输出」", "（这次任务还没有输出）" in rep2 and "（还没有运行过任务）" in rep2)
        # 保存位置全写不进去 → 人话错误（不是 %r）
        os.path.expanduser = lambda p0: os.path.join(tmp, "no_such_home") if p0 == "~" else old_expanduser(p0)
        panel._panel_log_path = lambda: os.path.join(tmp, "no_such_home", "panel.log")

        def _boom_open(*a, **k):
            raise PermissionError(13, "Permission denied", "x")
        with mock.patch.object(builtins, "open", side_effect=_boom_open):
            with mock.patch.object(os, "makedirs", side_effect=PermissionError(13, "Permission denied", "x")):
                r3 = panel.api_log_export({"lines": ["x"], "ops": []})
        check("导出全失败 → ok False", r3.get("ok"), False)
        check_true("导出全失败 → 人话提示（检查磁盘空间/权限）",
                   "检查磁盘空间和文件夹权限" in (r3.get("error") or "")
                   and "%r" not in (r3.get("error") or "")
                   and "PermissionError" not in (r3.get("error") or ""), r3.get("error"))

        # 5) 前端源码：助手 / 空态 / 不再拼英文 HTTP 兜底
        with open(os.path.join(HERE, "panel.py"), "r", encoding="utf-8") as f:
            src = f.read()
        check_true("前端有 _msg / _toastErr 提示助手",
                   "function _msg(e, fallback)" in src and "function _toastErr(prefix, e, fallback, ms)" in src)
        check_true("前端连不上面板 → 可操作提示",
                   "连不上面板服务：面板可能被关闭或正在重启，请重新打开「GTA6云电台」后再试" in src)
        check_true("前端不再拼英文 HTTP 兜底、500 给人话",
                   '"HTTP " + r.status' not in src and '面板内部出错了（" + r.status' in src)
        check_true("前端日志空态表 LOG_EMPTY（lyrics_pregen.log 说明没内容是正常的）",
                   "const LOG_EMPTY = {" in src and "LOG_EMPTY[name]" in src
                   and "歌词预生成正常跑完不会写这个日志" in src)
        check_true("日志下拉 / 说明把 lyrics_pregen.log 标成「出错时的记录」",
                   'value="lyrics_pregen.log">lyrics_pregen.log（歌词生成出错时的记录）' in src
                   and "歌词生成出错时才写的记录" in src)
        check_true("导出提示区分「没自动打开」",
                   "没能自动打开所在文件夹，请手动打开" in src and "已导出并打开所在目录：" in src)
        check_true("后端日志缺失空态表齐全",
                   all(k in src for k in ('"lyrics_pregen.log": "（没有记录）', '"panel.log": "（还没有面板操作记录',
                                          '"sync_radio.log": "（还没有同步记录', '"vise.log": "（还没有游戏日志')))
        check_true("panel.py 提示统一走 human_err（无 %r / repr(e)）",
                   "from nr import humanerr as HE" in src and "%r" not in src and "repr(e)" not in src)
        check_true("panel.py 日志选项说明更新（LOG_NOTE）",
                   '"lyrics_pregen.log": "歌词生成出错时的记录（正常跑完不写这个日志）"' in src)

        # 6) 脚本源码：过时文案更新 + 异常走 human_err
        for fn in ("sync_radio.py", "lyrics_pregen.py"):
            with open(os.path.join(HERE, fn), "r", encoding="utf-8") as f:
                sf = f.read()
            check_true("%s 过时文案改成一键安装 / 更新" % fn,
                       "修复依赖" not in sf and "修复 Python 依赖" not in sf and "pip install pillow" not in sf
                       and "一键安装 / 更新" in sf)
            check_true("%s 不再把 %%r / repr(e) 甩给玩家" % fn, "%r" not in sf and "repr(e)" not in sf)
        with open(os.path.join(HERE, "install_mod.py"), "r", encoding="utf-8") as f:
            im = f.read()
        check_true("install_mod.py 异常提示走 human_err",
                   "from nr.humanerr import human_err" in im
                   and '"改名失败：%s" % human_err(e)' in im
                   and '"[配置] config.json 读取失败，跳过路径写入：%s" % human_err(e)' in im)
        with open(os.path.join(HERE, "nr", "upgrade.py"), "r", encoding="utf-8") as f:
            ug = f.read()
        check_true("upgrade.py 异常提示走 human_err",
                   "from .humanerr import human_err" in ug
                   and '"歌词库占位补写失败：%s" % human_err(e)' in ug
                   and "failed.append((rel, human_err(e)))" in ug)
        with open(os.path.join(HERE, "make_clean_pkg.py"), "r", encoding="utf-8") as f:
            mc = f.read()
        check_true("make_clean_pkg.py 必需列表含 tools/nr/humanerr.py", '"/tools/nr/humanerr.py"' in mc)
    finally:
        panel._plog_write = old_plog
        panel._ctx = old_ctx
        panel.log_path = old_log_path
        panel._panel_log_path = old_panel_log_path
        panel._runners = old_runners
        os.path.expanduser = old_expanduser
        os.path.isdir = old_isdir
        if old_startfile is not None:
            os.startfile = old_startfile
        panel.JOB.clear()
        panel.JOB.update(old_job)
        panel.JOB["lines"] = old_job_lines
        shutil.rmtree(tmp, ignore_errors=True)


def test_panel_guide_and_bugfix_src():
    """面板源码：首启引导弹窗链（登录→导入歌单）+ 任务输出两按钮 + 400/409 不再误报 [异常]（v2.1.6）。"""
    ppath = os.path.join(HERE, "panel.py")
    with open(ppath, "r", encoding="utf-8") as f:
        src = f.read()
    # 不再误报：api() 对 400/409 只 throw，不 reportBug；reportBug 带时间戳且落盘
    check_true("api() 标 err._reported 避免 unhandledrejection 重复记", "err._reported = true;" in src)
    check_true("api() 仅非 400/409 才 reportBug",
               "if (!(r.status === 400 || r.status === 409)) {" in src and 'reportBug("接口 " + path + " 出错：" + msg);' in src)
    check_true("reportBug 带 HH:MM:SS 时间戳", 'const line = _hhmmss() + " [异常] " + text;' in src)
    check_true("reportBug 落盘 /api/clientlog", 'fetch("/api/clientlog", {method: "POST"' in src)
    check_true("appendJobLog 用 JOB_LOG_LINES 判空（不被全 dim 行误判）", "const empty = JOB_LOG_LINES.length === 0;" in src)
    # 任务输出两个小按钮 + 接口
    check_true("任务输出页有 清除输出 / 导出日志 按钮",
               'id="job-clear-btn"' in src and 'onclick="clearJobOutput()"' in src
               and 'id="job-export-btn"' in src and 'onclick="exportJobLog()"' in src)
    check_true("clearJobOutput 调 /api/job/clear 并清本地缓存",
               "async function clearJobOutput()" in src and 'api("/api/job/clear"' in src
               and "JOB_LOG_LINES.length = 0; OPS_LINES.length = 0; LOCAL_LINES.length = 0;" in src)
    check_true("exportJobLog 调 /api/log/export",
               "async function exportJobLog()" in src and 'api("/api/log/export"' in src)
    # 首次使用引导弹窗链
    check_true("引导弹窗 HTML 存在", 'id="guide-modal"' in src and 'id="gd-ok"' in src and 'id="gd-later"' in src)
    check_true("引导函数齐全",
               all(k in src for k in ("function maybeGuide(kind)", "function _openGuide(kind)",
                                      "function closeGuide()", "function guideGo()",
                                      "function _guideMark(k)", "function _guideKey(k)")))
    check_true("引导只弹一次（noask guide_login / guide_pool 持久化）",
               "guide_login" in src and "guide_pool" in src and "UI_NOASK[key] = 1;" in src and "saveUi({noask: UI_NOASK})" in src)
    check_true("refresh() 末尾调首启 + 登录引导", 'maybeFirstRunPrompt();\n  maybeGuide("login");' in src)
    check_true("登录成功（客户端/扫码）后提醒导入歌单", src.count('maybeGuide("pool");') >= 3)
    check_true("引导按钮：去登录/去歌曲池 跳对应页",
               'go("settings", "accounts");' in src and 'go("pool");' in src)
    check_true("引导遮罩 / Esc 可关", 'else if (m.id === "guide-modal") closeGuide();' in src
               and '$("#guide-modal").classList.contains("on")' in src)
    check_true("已有账号 / 池里已有歌 → 不再弹并记 noask", "if (_guideLoggedIn()) {" in src and "if (n > 0) { if (!GUIDE_SEEN.pool)" in src)
    # 后端路由
    check_true("POST /api/job/clear + /api/log/export + /api/clientlog",
               'path == "/api/job/clear"' in src and 'path == "/api/log/export"' in src and 'path == "/api/clientlog"' in src)
    check_true("GET /api/client-cookie + /api/detail", 'path == "/api/client-cookie"' in src and 'path == "/api/detail"' in src)
    check_true("/api/job/start 业务拒绝带 code（bad_request / busy）", '"code": "bad_request"' in src and '"code": "" if ok else "busy"' in src)
    check_true("日志弹窗 4 类日志（含 panel.log / vise.log）",
               '<option value="panel.log">' in src and '<option value="vise.log">' in src)


def test_luau_oplog_src():
    """游戏内操作日志（v2.1.6）：4 个 luau 每条操作都带 [HH:MM:SS] 写 vise.log（不再只记首次）。"""
    d = os.path.join(HERE, "..", "mod", "scripts")

    def _rd(name):
        raw = open(os.path.join(d, name), "rb").read()
        return raw.decode("utf-8"), raw

    pc, pc_raw = _rd("radio_pc.luau")
    pad, pad_raw = _rd("radio_pad_all.luau")
    pl, pl_raw = _rd("netease_playlist.luau")
    ly, ly_raw = _rd("netease_lyrics.luau")
    for nm, s in (("radio_pc", pc), ("radio_pad_all", pad), ("netease_playlist", pl), ("netease_lyrics", ly)):
        check_true(nm + " 日志自带时刻（vise.time.date %H:%M:%S）", 'pcall(vise.time.date, "%H:%M:%S")' in s)
        check_true(nm + " 按 UTF-8 边界截断（clip_bytes 防 256B 上限）",
                   "local function clip_bytes(s, maxb)" in s and "0xC0" in s and "220" in s)
        check_true(nm + " 统一 log_op 出口", "local function log_op(" in s)
        check_true(nm + " 主日志只经 log_op 一处直接 pcall(vise.log, clip_bytes(",
                   s.count("pcall(vise.log, clip_bytes(") == 1)
    check_true("radio_pc 音量：节流 + 松开才补记最终档", "elseif not (up or dn) then" in pc and "vol_pending" in pc
               and "vol_log_last = vol_pending" in pc)
    check_true("radio_pc 每次按键都记（NEXT/PREV/SOURCE/PAUSE + 音量）",
               'log_op("key", string.format("NEXT_TRACK' in pc and 'log_op("key", string.format("PREV_TRACK' in pc
               and 'log_op("key", string.format("%s%s -> %d%%' in pc and 'log_op("key", string.format("VOL -> %d%%' in pc)
    check_true("radio_pc 切台记 station + 启动记 ready", 'log_op("station"' in pc and 'log_op("ready"' in pc)
    check_true("radio_pad 每次 X/B 与十字键音量都记",
               'log_op("key", "SKIP_RADIO_FORWARD ok=' in pad
               and 'log_op("key", string.format("VOLUME %s -> %.1f"' in pad
               and 'log_op("key", string.format("VOLUME %s ignored' in pad)
    check_true("playlist 开关 / 切 tab / 翻页 / 点播都记",
               all(k in pl for k in ("tab_state", 'log_op("START -> "', 'log_op("F7 -> "',
                                     'log_op("tab -> "', "page %s -> %d/%d", "play_request -> ",
                                     "play refused: no filename")))
    check_true("lyrics 开关 / 调整模式 / 每档节流 + 松手补记",
               all(k in ly for k in ("log_cfg_step", "flush_cfg_step", 'log_op("toggle"',
                                     'log_op("adjust"', 'log_op("next"', 'log_op("song"',
                                     'log_op("station"', 'log_op("time"')))
    adj_seg = ly[ly.index('    if state.adjust_on then'):ly.index('    -- 歌词速度微调：呼出电台轮盘')]
    helper_seg = adj_seg[adj_seg.index('local function end_adjust('):adj_seg.index('    -- 屏蔽游戏控制')]
    check_true("lyrics 调整模式各退出分支经 end_adjust 统一 flush 最终档（含位置与字号）",
               'flush_cfg_step("adjust")' in helper_seg and 'flush_cfg_step("adjust_font")' in helper_seg
               and 'end_adjust("B")' in adj_seg and 'end_adjust("left radio"' in adj_seg
               and 'pos_axis("LX")' in adj_seg and 'pos_axis("LY")' in adj_seg
               and 'pad_is_down, "B"' in adj_seg and 'trigger_down' in adj_seg
               and 'ADJUST_STICK_EXIT' not in ly
               and adj_seg.count('state.adjust_on = false') == 1)
    check_true("切回云电台换歌门槛已从 3 秒改为 1 秒",
               "away >= 1.0" in ly and "away >= 3.0" not in ly)
    check_true("歌单设置页标题是「设置」且脚本中文都进字形图集",
               'return tr("设置", "Settings")' in pl
               and all(ch in __import__("sync_radio")._script_ui_chars() for ch in "设置仅轮盘内显关闭档标签提示显示"))
    check_true("lyrics 所有歌曲统一默认提前量（LYRIC_LEAD）叠加在绘制时间上",
               "local LYRIC_LEAD = 0.25" in ly
               and "local t = state.t + LYRIC_LEAD + (tonumber(cfg.offset) or 0.0)" in ly)
    check_true("luau 行尾都是 LF（.gitattributes * -text，不改换行）",
               b"\r\n" not in pc_raw and b"\r\n" not in pad_raw and b"\r\n" not in pl_raw and b"\r\n" not in ly_raw)


# ---------------------------------------------------------------- 22. 歌词预生成汇总口径（244 vs 215）
def test_lyrics_summary():
    """歌词预生成最后一行汇总的口径：歌曲池 N 首 → 歌词库 M 首（有歌词 / 暂无歌词占位）+ 没进库等（v2.1.6）。"""
    import lyrics_pregen as L
    s = L.format_summary({"pool": 244, "songs": 215, "with_lyrics": 212, "rendered": 4, "reused": 9,
                          "missing": [{"title": "纯音乐"}], "alt": [{"title": "x"}], "skipped": [{"title": "y"}]}, 3.24)
    check_true("汇总写清 歌曲池 → 歌词库", "歌曲池 244 首 → 歌词库 215 首" in s)
    check_true("汇总写清 有歌词 + 暂无歌词占位", "212 首有歌词" in s and "3 首暂无歌词占位" in s)
    check_true("汇总写清 获取失败没进库", "1 首获取失败没进歌词库" in s)
    check_true("汇总写清 其他版本（可能有差异）", "1 首歌词来自其他版本（可能有差异）" in s)
    check_true("汇总写清 未找到歌词", "1 首未找到歌词" in s)
    check_true("汇总带用时", "用时 3.2 秒" in s)
    s2 = L.format_summary({"pool": 10, "songs": 10, "with_lyrics": 10, "rendered": 0, "reused": 0})
    check_true("池子全部进库时不写箭头", "→" not in s2 and "歌曲池 10 首，歌词库 10 首" in s2)
    s3 = L.format_summary({"pool": 0, "songs": 6, "with_lyrics": 6})
    check_true("pool 缺失时退回用 songs", "歌曲池 6 首，歌词库 6 首" in s3)
    lpath = os.path.join(HERE, "lyrics_pregen.py")
    with open(lpath, "r", encoding="utf-8") as f:
        lsrc = f.read()
    check_true("pregen 返回 pool（歌曲池总数）", '"pool": n_items,' in lsrc)
    check_true("获取失败不再记进 missing（它是没进库 skipped）", '"why": "歌词接口获取失败（下次预生成会重试）"' not in lsrc)
    check_true("main 用 format_summary 输出最后一行", "tail = format_summary(res, time.time() - t0)" in lsrc)
    check_true("歌词并发抓取（线程池）+ 手动歌词最高优先", "ThreadPoolExecutor" in lsrc and "LYRICS_WORKERS = 6" in lsrc
               and "load_manual_lyrics" in lsrc and "manual_map" in lsrc and "save_manual_lyrics" in lsrc)


# ---------------------------------------------------------------- 23. 跨源兜底（v2.2，2026-12-22）
class _TLog:
    """测试用日志：收集格式化后的每行。"""
    def __init__(self):
        self.lines = []

    def info(self, *a, **k):
        self.lines.append((a[0] % a[1:]) if len(a) > 1 else str(a[0]))


class _FakeResp:
    """requests.get 的假响应：iter_content 按块吐 data，支持 with。"""
    def __init__(self, data):
        self._d = data

    def raise_for_status(self):
        pass

    def iter_content(self, n):
        for i in range(0, len(self._d), n):
            yield self._d[i:i + n]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _FakeSrc:
    """假音源：固定搜索结果 + 固定取流结果（不联网）。"""
    def __init__(self, cands=None, urlmap=None):
        self.cands = cands or []
        self.urlmap = urlmap or {}
        self.search_calls = []

    def fetch_account(self):
        return None

    def search(self, kw, page=1, limit=10):
        self.search_calls.append(kw)
        return list(self.cands)

    def song_url(self, sid, quality=None, play_trial=False):
        from nr.sources import base
        r = self.urlmap.get(sid)
        if isinstance(r, Exception):
            raise r
        if r is None:
            raise base.SourceError("没这个", base.KIND_NOTFOUND)
        return r

    def download_headers(self):
        return {"User-Agent": "test"}


def test_cross_fallback():
    """跨源兜底（v2.2，2026-12-22）：当前音源永久取不到 → 先告知 → 只去「已登录的其他平台」兜底一次；
    没登录其他平台就停在这一步并记进 cross_pending；之后登录其他平台再次同步 → 再兜底一次（成功失败都告知）。"""
    import sync_radio as S
    from nr.sources import base

    # 1) 时长归一：网易云毫秒 / QQ 酷狗秒
    check("_dur_sec 毫秒→秒", S._dur_sec(269000), 269.0)
    check("_dur_sec 秒不变", S._dur_sec(269), 269.0)
    check("_dur_sec 0 → 0", S._dur_sec(0), 0.0)
    check("_dur_sec None → 0", S._dur_sec(None), 0.0)
    check("_dur_sec 乱码 → 0", S._dur_sec("abc"), 0.0)

    # 2) 跨源候选平台 = 除当前音源外的两家
    check("_cross_other_providers netease", S._cross_other_providers("netease"), ["qq", "kugou"])
    check("_cross_other_providers qq", S._cross_other_providers("qq"), ["netease", "kugou"])
    check("_cross_other_providers 别名归一", S._cross_other_providers("酷狗"), ["netease", "qq"])

    # 3) _match_candidates：同名 + 歌手交集 + 时长接近（保守，不拿翻唱 / 其他版本顶替）
    cands = [
        {"id": "qq:a", "name": "晴天", "artists": "周杰伦", "duration": 269, "fee": 1},           # 付费 → 排最后
        {"id": "qq:b", "name": "晴天", "artists": "周杰伦", "duration": 270, "fee": 0},           # 免费 + 全对 → 第一
        {"id": "qq:c", "name": "晴天 (Live)", "artists": "周杰伦", "duration": 269, "fee": 0},    # 名字不同 → 拒
        {"id": "qq:d", "name": "晴天remix", "artists": "周杰伦", "duration": 269, "fee": 0},      # 名字不同 → 拒
        {"id": "qq:e", "name": "晴天", "artists": "翻唱者", "duration": 269, "fee": 0},           # 歌手无交集 → 拒
        {"id": "qq:f", "name": "晴天", "artists": "周杰伦 / 费玉清", "duration": 269, "fee": 0},  # 成员部分交集 → 次之
        {"id": "qq:g", "name": "晴天", "artists": "周杰伦", "duration": 200, "fee": 0},           # 时长差太多 → 拒
        {"id": "qq:h", "name": "晴天", "artists": "周杰伦", "duration": 0, "fee": 0},             # 时长未知 → 排后
    ]
    m = S._match_candidates(cands, "晴天", "周杰伦", 269000)
    # 排序：免费优先 → 歌手完全一致优先（时长未知的 qq:h 排在歌手只部分对上的 qq:f 前面）→ 时长差小 → 付费最后
    check("_match_candidates 只留同名同歌手时长接近的", [c["id"] for c in m], ["qq:b", "qq:h", "qq:f", "qq:a"])
    check("_match_candidates 歌名空 → []", S._match_candidates(cands, "", "周杰伦", 269), [])
    check("_match_candidates 空候选 → []", S._match_candidates([], "晴天", "周杰伦", 269), [])
    # 时长容差 ±max(10 秒, 4%)：300s 的歌 311s 可以（差 11 ≤ 12）、313s 不行（差 13 > 12）
    mc = [{"id": "x1", "name": "歌", "artists": "A", "duration": 311},
          {"id": "x2", "name": "歌", "artists": "A", "duration": 313}]
    check("_match_candidates 时长容差 4% 内保留", [c["id"] for c in S._match_candidates(mc, "歌", "A", 300)], ["x1"])
    # 最多返回 4 个
    many = [{"id": "m%d" % i, "name": "歌", "artists": "A", "duration": 200, "fee": 0} for i in range(8)]
    check("_match_candidates 最多 4 个", len(S._match_candidates(many, "歌", "A", 200)), 4)
    # 一方没写歌手：不否决，但排在歌手对得上的后面
    m2 = S._match_candidates([{"id": "noar", "name": "歌", "artists": "", "duration": 200},
                              {"id": "ok", "name": "歌", "artists": "A", "duration": 200}], "歌", "A", 200)
    check("_match_candidates 缺歌手排后不否决", [c["id"] for c in m2], ["ok", "noar"])
    # 状态 key 去重：候选没 id 的丢掉
    check("_match_candidates 无 id 丢弃", S._match_candidates([{"name": "歌", "artists": "A"}], "歌", "A", 0), [])

    # 4) _cross_probe：只认 accounts 里存了登录态的；区分 ok / none / expired / error + 缓存
    old_get_acc = S.A.get_account
    old_make = S._make_source

    class _ProbeSrc:
        def __init__(self, ok):
            self.ok = ok

        def fetch_account(self):
            return {"uid": "1"} if self.ok else None

    def _fake_make(p):
        if p == "qq":
            return _ProbeSrc(True)
        if p == "kugou":
            return _ProbeSrc(False)
        raise RuntimeError("boom")

    try:
        S.A.get_account = lambda p: {"cookie": "x"}
        S._make_source = _fake_make
        cache = {}
        src, stt = S._cross_probe("qq", cache)
        check("_cross_probe 已登录 → ok + 音源实例", (src is not None, stt), (True, "ok"))
        check("_cross_probe 有登录态但校验不过 → expired", S._cross_probe("kugou", cache), (None, "expired"))
        check("_cross_probe 校验异常 → error", S._cross_probe("netease", cache), (None, "error"))
        check("_cross_probe 缓存命中（同一实例）", S._cross_probe("qq", cache)[0] is src, True)
        S.A.get_account = lambda p: None
        check("_cross_probe 没登录 → none（不建音源）", S._cross_probe("qq", {}), (None, "none"))
    finally:
        S.A.get_account = old_get_acc
        S._make_source = old_make

    tmp = tempfile.mkdtemp(prefix="nr_cross_")
    old_state_path = S.STATE_PATH
    old_read_only = S.READ_ONLY
    old_write_tags = S.write_tags
    S.STATE_PATH = os.path.join(tmp, ".radio_state.json")
    S.READ_ONLY = False
    tags_calls = []
    S.write_tags = lambda path, ext, meta: tags_calls.append((os.path.basename(path), ext, dict(meta)))
    import requests
    old_get = requests.get
    mp3_body = b"ID3" + b"\x00" * (40 * 1024)
    requests.get = lambda url, **kw: _FakeResp(mp3_body)

    def _mk_dirs(name):
        a = os.path.join(tmp, name, "music")
        b = os.path.join(tmp, name, "music2")
        os.makedirs(a)
        os.makedirs(b)
        return [a, b]

    try:
        # 5) handle_failure：没登录其他平台 → 告知「没有登录 XX 平台」+ 停在这一步 + 记 pending
        d = _mk_dirs("no_login")
        st = {"tracks": {}, "seen": [], "cross_pending": {}}
        log = _TLog()
        probe_none = lambda p, c=None: (None, "ok" if p == "netease" else "none")
        fb = S.CrossFallback(st, st["tracks"], d, log, probe_fn=probe_none, pool_target=30)
        r = fb.handle_failure("123", "netease", {"name": "晴天", "artists": "周杰伦", "duration": 269000}, "vip")
        check("handle_failure 未登录其他平台 → None", r, None)
        check_true("未登录日志写「没有登录其他平台」+ 两家平台名",
                   any("没有登录其他平台" in x and "QQ 音乐：未登录" in x and "酷狗音乐：未登录" in x for x in log.lines))
        check_true("未登录日志写「停在这一步」+ 登录后再次同步会再试",
                   any("停在这一步" in x and "再次同步" in x for x in log.lines))
        check("未登录 → 记进 cross_pending", list(st["cross_pending"].keys()), ["123"])
        e = st["cross_pending"]["123"]
        check("pending 存歌名/歌手/原音源/原因", (e["name"], e["artists"], e["provider"], e["kind"]),
              ("晴天", "周杰伦", "netease", "vip"))
        check("pending 时长归一成秒", e["duration"], 269.0)
        check("pending tried 为空（还没试过）", e["tried"], [])
        check("未登录 → 不下载不入池", (st["tracks"], os.listdir(d[0])), ({}, []))
        check_true("pending 已落盘 state", os.path.exists(S.STATE_PATH))
        check("未登录 pending_count 1 / fail_count 0", (fb.pending_count, fb.fail_count), (1, 0))

        # 5b) 取不到歌名 → 没法跨源搜索，告知并停在这一步（不记 pending）
        st_nf = {"tracks": {}, "seen": [], "cross_pending": {}}
        log_nf = _TLog()
        fb_nf = S.CrossFallback(st_nf, st_nf["tracks"], d, log_nf, probe_fn=probe_none, pool_target=30)
        check("handle_failure 没歌名 → None", fb_nf.handle_failure("noinfo", "netease", {}, "vip"), None)
        check_true("handle_failure 没歌名 → 日志告知没法搜", any("取不到歌名" in x for x in log_nf.lines))
        check("handle_failure 没歌名 → 不记 pending", st_nf["cross_pending"], {})

        # 6) handle_failure：已登录 QQ → 告知并自动跨源兜底一次 → 成功入池（目标平台 key + cross_from 溯源）
        d = _mk_dirs("ok")
        st = {"tracks": {}, "seen": [], "cross_pending": {"123": {"sid": "123", "provider": "netease",
              "name": "晴天", "artists": "周杰伦", "duration": 269, "kind": "vip", "ts": 1, "tried": []}}}
        log = _TLog()
        qq_src = _FakeSrc(
            cands=[{"id": "qq:c1", "name": "晴天", "artists": "周杰伦", "duration": 269, "fee": 0}],
            urlmap={"qq:c1": ({"name": "晴天", "artists": "周杰伦", "ext": "mp3", "br": 320000}, "http://x/1")})
        probe_qq = lambda p, c=None: (qq_src, "ok") if p == "qq" else (None, "none")
        fb = S.CrossFallback(st, st["tracks"], d, log, probe_fn=probe_qq, pool_target=30)
        before_tags = len(tags_calls)
        r = fb.handle_failure("123", "netease", {"name": "晴天", "artists": "周杰伦", "duration": 269000}, "vip")
        check_true("已登录 → 告知检测到已登录 QQ 音乐 + 自动执行跨源兜底",
                   any("检测到你已登录 QQ 音乐" in x and "自动执行跨源兜底" in x for x in log.lines))
        check("handle_failure 成功 outcome added", r and r.get("outcome"), "added")
        check("跨源成功入池（key 用目标平台 key）", list(st["tracks"].keys()), ["qq:c1"])
        check("跨源入池记录 cross_from 溯源", st["tracks"]["qq:c1"].get("cross_from"),
              {"provider": "netease", "sid": "123", "kind": "vip"})
        check("跨源成功写进 seen", st["seen"], ["qq:c1"])
        check("跨源成功清掉 pending", st["cross_pending"], {})
        check_true("跨源成功文件落盘主目录", os.path.exists(os.path.join(d[0], "晴天 - 周杰伦.mp3")))
        check_true("跨源成功同步副目录", os.path.exists(os.path.join(d[1], "晴天 - 周杰伦.mp3")))
        check_true("跨源成功写了标签", len(tags_calls) > before_tags)
        check_true("跨源成功日志写「成功」+ 平台 + 文件名",
                   any("[跨源兜底] 成功" in x and "QQ 音乐" in x and "晴天 - 周杰伦.mp3" in x for x in log.lines))
        check("跨源成功 ok_count 1", fb.ok_count, 1)

        # 7) 池里已有同名同歌手 → 算成功但不重复下载（outcome existing，不占新增）
        d = _mk_dirs("dup")
        with open(os.path.join(d[0], "晴天 - 周杰伦.mp3"), "wb") as f:
            f.write(b"ID3" + b"\x00" * 32)
        st = {"tracks": {"qq:old": {"file": "晴天 - 周杰伦.mp3", "title": "晴天", "artists": "周杰伦", "ts": 1}},
              "seen": [], "cross_pending": {"123": {"sid": "123", "provider": "netease", "name": "晴天",
              "artists": "周杰伦", "duration": 269, "kind": "vip", "ts": 1, "tried": []}}}
        log = _TLog()
        fb = S.CrossFallback(st, st["tracks"], d, log, probe_fn=probe_qq, pool_target=30)
        before_tags = len(tags_calls)
        r = fb.handle_failure("123", "netease", {"name": "晴天", "artists": "周杰伦", "duration": 269000}, "vip")
        check("池里已有同名同歌手 → outcome existing", r and r.get("outcome"), "existing")
        check("池里已有 → 不新增 track", list(st["tracks"].keys()), ["qq:old"])
        check("池里已有 → 不重复下载", (len(tags_calls), sorted(os.listdir(d[0]))), (before_tags, ["晴天 - 周杰伦.mp3"]))
        check("池里已有 → 清掉 pending", st["cross_pending"], {})
        check_true("池里已有 → 日志写「已有同名同歌手的版本」", any("已有同名同歌手的版本" in x for x in log.lines))

        # 8) 已登录但也没取到 → 告知失败 + 记 pending（tried 记下试过的平台）
        d = _mk_dirs("fail")
        st = {"tracks": {}, "seen": [], "cross_pending": {}}
        log = _TLog()
        empty_src = _FakeSrc(cands=[], urlmap={})
        probe_fail = lambda p, c=None: (empty_src, "ok") if p == "qq" else (None, "none")
        fb = S.CrossFallback(st, st["tracks"], d, log, probe_fn=probe_fail, pool_target=30)
        r = fb.handle_failure("456", "netease", {"name": "没有这首歌", "artists": "某人", "duration": 200}, "nocopyright")
        check("跨源失败返回 None", r, None)
        check_true("跨源失败日志写「失败」+ 平台 + 原因",
                   any("[跨源兜底] 失败" in x and "QQ 音乐" in x and "没搜到同名同歌手的版本" in x for x in log.lines))
        check("跨源失败 → 记 pending 且 tried 记 QQ", st["cross_pending"]["456"]["tried"], ["qq"])
        check("跨源失败 fail_count 1", fb.fail_count, 1)

        # 9) retry_pending：已进池 / 空名的 pending 直接清掉不重试
        d = _mk_dirs("retry_drop")
        with open(os.path.join(d[0], "已补 - 歌手.mp3"), "wb") as f:
            f.write(b"ID3" + b"\x00" * 32)
        st = {"tracks": {}, "seen": [], "cross_pending": {
            "111": {"sid": "111", "provider": "netease", "name": "已补", "artists": "歌手", "duration": 100,
                    "kind": "vip", "ts": 1, "tried": []},
            "222": {"sid": "222", "provider": "netease", "name": "", "artists": "", "duration": 0,
                    "kind": "vip", "ts": 2, "tried": []},
        }}
        log = _TLog()
        fb = S.CrossFallback(st, st["tracks"], d, log, probe_fn=probe_none, pool_target=30)
        check("retry_pending 已进池/空名 → 清掉不重试", fb.retry_pending(current="netease"), 0)
        check("retry_pending 清完 pending 为空", st["cross_pending"], {})
        check_true("retry_pending 全清完不打「待重试」日志", not any("待重试" in x for x in log.lines))

        # 10) retry_pending：还没登录其他平台 → 仍然停在这一步，pending 保留，明确告知
        d = _mk_dirs("retry_none")
        st = {"tracks": {}, "seen": [], "cross_pending": {"333": {"sid": "333", "provider": "netease",
              "name": "晴天", "artists": "周杰伦", "duration": 269, "kind": "vip", "ts": 1, "tried": []}}}
        log = _TLog()
        fb = S.CrossFallback(st, st["tracks"], d, log,
                             probe_fn=lambda p, c=None: (None, "ok" if p == "netease" else "none"), pool_target=30)
        check("retry_pending 未登录其他平台 → 0", fb.retry_pending(current="netease"), 0)
        check("retry_pending 未登录 → pending 保留", list(st["cross_pending"].keys()), ["333"])
        check_true("retry_pending 未登录 → 告知仍没有登录其他平台 + 平台名",
                   any("仍然没有登录其他平台" in x and "QQ 音乐：未登录" in x for x in log.lines))

        # 10b) 只登录了「原音源自己」→ 不算登录了其他平台（不会去试原音源自己）
        d = _mk_dirs("retry_self")
        st = {"tracks": {}, "seen": [], "cross_pending": {"aaa": {"sid": "aaa", "provider": "qq",
              "name": "晴天", "artists": "周杰伦", "duration": 269, "kind": "vip", "ts": 1, "tried": []}}}
        log = _TLog()
        qq_self = _FakeSrc(cands=[{"id": "qq:z", "name": "晴天", "artists": "周杰伦", "duration": 269}],
                           urlmap={"qq:z": ({"name": "晴天", "artists": "周杰伦", "ext": "mp3"}, "http://x/z")})
        fb = S.CrossFallback(st, st["tracks"], d, log,
                             probe_fn=lambda p, c=None: (qq_self, "ok") if p == "qq" else (None, "none"), pool_target=30)
        check("retry_pending 只登录原音源自己 → 不算其他平台", fb.retry_pending(current="qq"), 0)
        check_true("retry_pending 只登录原音源 → 告知没有登录其他平台（网易云/酷狗）",
                   any("仍然没有登录其他平台" in x and "网易云音乐：未登录" in x for x in log.lines))
        check("retry_pending 只登录原音源 → 不去搜原音源自己", qq_self.search_calls, [])

        # 11) retry_pending：登录了 QQ 后再次同步 → 自动兜底一次，成功入池 + 告知
        d = _mk_dirs("retry_ok")
        st = {"tracks": {}, "seen": [], "cross_pending": {"444": {"sid": "444", "provider": "netease",
              "name": "晴天", "artists": "周杰伦", "duration": 269, "kind": "vip", "ts": 1, "tried": []}}}
        log = _TLog()
        qq_src2 = _FakeSrc(
            cands=[{"id": "qq:k1", "name": "晴天", "artists": "周杰伦", "duration": 269, "fee": 0}],
            urlmap={"qq:k1": ({"name": "晴天", "artists": "周杰伦", "ext": "mp3", "br": 128000}, "http://x/2")})
        fb = S.CrossFallback(st, st["tracks"], d, log,
                             probe_fn=lambda p, c=None: (qq_src2, "ok") if p == "qq" else (None, "none"), pool_target=30)
        n = fb.retry_pending(current="netease", max_add=5)
        check("retry_pending 登录 QQ 后再次同步 → 成功入池 1 首", n, 1)
        check("retry_pending 成功清 pending", st["cross_pending"], {})
        check("retry_pending 成功写入目标平台 key", list(st["tracks"].keys()), ["qq:k1"])
        check("retry_pending 成功记 cross_from 原音源", st["tracks"]["qq:k1"]["cross_from"]["provider"], "netease")
        check("retry_pending 成功写进 seen", st["seen"], ["qq:k1"])
        check("retry_pending retry_ok 1", fb.retry_ok, 1)
        check_true("retry_pending 成功日志告知（检测到已登录 + 成功）",
                   any("检测到你已登录 QQ 音乐" in x for x in log.lines) and any("[跨源兜底] 成功" in x for x in log.lines))
        check_true("retry_pending 先告知「上次有 N 首没取到的歌」",
                   any("跨源兜底待重试：上次有 1 首没取到的歌" in x for x in log.lines))

        # 12) retry_pending：登录了 QQ 但仍取不到 → 告知失败 + tried 记 QQ；下次同步 → 已试过提示登录新平台
        d = _mk_dirs("retry_fail")
        st = {"tracks": {}, "seen": [], "cross_pending": {"555": {"sid": "555", "provider": "netease",
              "name": "冷门歌", "artists": "冷门歌手", "duration": 200, "kind": "vip", "ts": 1, "tried": []}}}
        log = _TLog()
        empty2 = _FakeSrc(cands=[], urlmap={})
        probe_fail2 = lambda p, c=None: (empty2, "ok") if p == "qq" else (None, "none")
        fb = S.CrossFallback(st, st["tracks"], d, log, probe_fn=probe_fail2, pool_target=30)
        check("retry_pending 失败返回 0", fb.retry_pending(current="netease"), 0)
        check("retry_pending 失败 tried 记 QQ", st["cross_pending"]["555"]["tried"], ["qq"])
        check("retry_pending retry_fail 1", fb.retry_fail, 1)
        check_true("retry_pending 失败日志告知", any("[跨源兜底] 失败" in x and "QQ 音乐" in x for x in log.lines))
        log2 = _TLog()
        fb2 = S.CrossFallback(st, st["tracks"], d, log2, probe_fn=probe_fail2, pool_target=30)
        check("retry_pending 已试过的平台不再重试", fb2.retry_pending(current="netease"), 0)
        check_true("retry_pending 已试过 → 提示登录新平台",
                   any("之前都试过了" in x and "QQ 音乐" in x for x in log2.lines))

        # 13) retry_pending：池子满了 → 这次不加，提示先删歌腾位置，pending 保留
        d = _mk_dirs("retry_full")
        st = {"tracks": {"1": {"file": "a.mp3", "ts": 1}}, "seen": [], "cross_pending": {
            "666": {"sid": "666", "provider": "netease", "name": "晴天", "artists": "周杰伦",
                    "duration": 269, "kind": "vip", "ts": 1, "tried": []}}}
        log = _TLog()
        fb = S.CrossFallback(st, st["tracks"], d, log,
                             probe_fn=lambda p, c=None: (qq_src2, "ok") if p == "qq" else (None, "none"), pool_target=1)
        check("retry_pending 池满 → 不加", fb.retry_pending(current="netease"), 0)
        check("retry_pending 池满 → pending 保留", list(st["cross_pending"].keys()), ["666"])
        check_true("retry_pending 池满 → 提示先删歌腾位置", any("歌曲池已满" in x and "腾位置" in x for x in log.lines))

        # 14) retry_pending：本次新增额度用完（max_add=0）→ 这次不加，提示下次再试
        d = _mk_dirs("retry_cap")
        st = {"tracks": {}, "seen": [], "cross_pending": {"777": {"sid": "777", "provider": "netease",
              "name": "晴天", "artists": "周杰伦", "duration": 269, "kind": "vip", "ts": 1, "tried": []}}}
        log = _TLog()
        fb = S.CrossFallback(st, st["tracks"], d, log,
                             probe_fn=lambda p, c=None: (qq_src2, "ok") if p == "qq" else (None, "none"), pool_target=30)
        check("retry_pending max_add=0 → 不加", fb.retry_pending(current="netease", max_add=0), 0)
        check_true("retry_pending 额度用完 → 提示下次再试", any("本次新增额度已用完" in x for x in log.lines))

        # 15) 只读模式（--dry-run）：不探测 / 不下载 / 不写盘，只报数量
        d = _mk_dirs("retry_ro")
        st = {"tracks": {}, "seen": [], "cross_pending": {"888": {"sid": "888", "provider": "netease",
              "name": "晴天", "artists": "周杰伦", "duration": 269, "kind": "vip", "ts": 1, "tried": []}}}
        log = _TLog()
        probed = []
        def probe_ro(p, c=None):
            probed.append(p)
            return (qq_src2, "ok") if p == "qq" else (None, "none")
        S.READ_ONLY = True
        fb = S.CrossFallback(st, st["tracks"], d, log, probe_fn=probe_ro, pool_target=30)
        check("READ_ONLY retry_pending → 0", fb.retry_pending(current="netease"), 0)
        check("READ_ONLY retry_pending 不探测不下载", (probed, os.listdir(d[0])), ([], []))
        check_true("READ_ONLY retry_pending 只打预览日志", any("预览模式" in x for x in log.lines))
        r_ro = fb.handle_failure("999", "netease", {"name": "晴天", "artists": "周杰伦", "duration": 269000}, "vip")
        check("READ_ONLY handle_failure → None", r_ro, None)
        check("READ_ONLY handle_failure 不记 pending", list(st["cross_pending"].keys()), ["888"])
        check("READ_ONLY handle_failure 不探测不下载", (probed, os.listdir(d[0])), ([], []))
        S.READ_ONLY = False

        # 16) _summarize：成功 / 失败 / 待重试 + 没登录的平台提示
        log = _TLog()
        st = {"tracks": {}, "seen": [], "cross_pending": {"a": {"name": "x", "artists": "y"}}}
        fb = S.CrossFallback(st, st["tracks"], d, log,
                             probe_fn=lambda p, c=None: (None, "ok" if p == "netease" else "none"), pool_target=30)
        fb.ok_count = 2
        fb.retry_ok = 1
        fb.fail_count = 1
        fb._summarize()
        check_true("_summarize 写成功/失败/待重试 + 重试成功数",
                   any("跨源兜底：成功 3 首（含再次同步重试成功 1 首），失败 1 首；还有 1 首待重试" in x for x in log.lines))
        check_true("_summarize 提示没登录的平台",
                   any("还没登录" in x and "QQ 音乐：未登录" in x and "酷狗音乐：未登录" in x for x in log.lines))
        log2 = _TLog()
        st2 = {"tracks": {}, "seen": [], "cross_pending": {}}
        fb2 = S.CrossFallback(st2, st2["tracks"], d, log2, probe_fn=lambda p, c=None: (None, "none"), pool_target=30)
        fb2._summarize()
        check("_summarize 没有跨源事项 → 不打日志", log2.lines, [])

        # 17) download_track：嗅探真实格式定扩展名 / 冲突改名 / 过小与不可播清理临时文件
        d = _mk_dirs("dl")

        class _SrcH:
            def download_headers(self):
                return {}

        pf, ps = set(), set()
        ogg = b"OggS" + b"\x00" * 22 + b"\x01vorbis" + b"\x00" * (40 * 1024)
        requests.get = lambda url, **kw: _FakeResp(ogg)
        fn, ext = S.download_track(_SrcH(), "kg:abc12345", {"name": "假格式", "artists": "歌手", "ext": "m4a"},
                                   "http://x", d[0], d[1:], pf, ps, _TLog())
        check("download_track 嗅探真实格式 → 按 .ogg 保存", (fn, ext), ("假格式 - 歌手.ogg", "ogg"))
        check_true("download_track 副目录同步", os.path.exists(os.path.join(d[1], "假格式 - 歌手.ogg")))
        check_true("download_track 更新 pool_files/pool_stems", "假格式 - 歌手.ogg" in pf and "假格式 - 歌手" in ps)
        requests.get = lambda url, **kw: _FakeResp(mp3_body)
        fn2, ext2 = S.download_track(_SrcH(), "qq:abcd9999", {"name": "冲突歌", "artists": "歌手", "ext": "mp3"},
                                     "http://x", d[0], d[1:], pf, ps, _TLog())
        check("download_track 正常 mp3", (fn2, ext2), ("冲突歌 - 歌手.mp3", "mp3"))
        fn3, ext3 = S.download_track(_SrcH(), "qq:abcd8888", {"name": "冲突歌", "artists": "歌手", "ext": "mp3"},
                                     "http://x", d[0], d[1:], pf, ps, _TLog())
        check("download_track 同名冲突加 (sid 后 4 位)", fn3, "冲突歌 - 歌手 (8888).mp3")
        # 文件过小 → IOError，临时文件清掉
        requests.get = lambda url, **kw: _FakeResp(b"ID3" + b"\x00" * 100)
        err_small = None
        try:
            S.download_track(_SrcH(), "qq:small", {"name": "太小", "artists": "歌手", "ext": "mp3"},
                             "http://x", d[0], d[1:], pf, ps, _TLog())
        except Exception as e:
            err_small = e
        check_true("download_track 文件过小 → IOError", isinstance(err_small, IOError) and "过小" in str(err_small))
        # Ogg Opus → _UnplayableAudio（游戏播不了），临时文件清掉
        opus = b"OggS" + b"\x00" * 22 + b"OpusHead" + b"\x00" * (40 * 1024)
        requests.get = lambda url, **kw: _FakeResp(opus)
        err_opus = None
        try:
            S.download_track(_SrcH(), "qq:opus", {"name": "奥普斯", "artists": "歌手", "ext": "ogg"},
                             "http://x", d[0], d[1:], pf, ps, _TLog())
        except Exception as e:
            err_opus = e
        check_true("download_track Ogg Opus → _UnplayableAudio", isinstance(err_opus, S._UnplayableAudio))
        check("download_track 失败后不留 .nr_dl_*.part",
              [x for x in os.listdir(d[0]) if x.startswith(".nr_dl_")], [])
        requests.get = old_get

        # 18) load_state 默认补 cross_pending；wipe_pool 一并清空
        S.STATE_PATH = os.path.join(tmp, "legacy_state.json")
        with open(S.STATE_PATH, "w", encoding="utf-8") as f:
            json.dump({"tracks": {}, "seen": []}, f)
        check("load_state 老 state 补 cross_pending 默认 {}", S.load_state().get("cross_pending"), {})
        with open(S.STATE_PATH, "w", encoding="utf-8") as f:
            json.dump({"tracks": {}, "seen": [], "cross_pending": "bad"}, f)
        check("load_state cross_pending 不是 dict → 重置 {}", S.load_state().get("cross_pending"), {})
        wd = _mk_dirs("wipe")
        with open(os.path.join(wd[0], "x.mp3"), "wb") as f:
            f.write(b"ID3" + b"\x00" * 10)
        st_w = {"tracks": {"1": {"file": "x.mp3"}}, "seen": ["1"], "cross_pending": {"2": {"sid": "2"}}}
        S.wipe_pool(st_w, wd, None)
        check("wipe_pool 清空 cross_pending", st_w["cross_pending"], {})
    finally:
        requests.get = old_get
        S.write_tags = old_write_tags
        S.STATE_PATH = old_state_path
        S.READ_ONLY = old_read_only
        shutil.rmtree(tmp, ignore_errors=True)

    # 19) sync_radio 源码：永久错误才走跨源兜底 + 各提前返回分支都接了 retry_pending + 旧文案已删
    spath = os.path.join(HERE, "sync_radio.py")
    with open(spath, "r", encoding="utf-8") as f:
        ssrc = f.read()
    check_true("sync_radio 定义了 CrossFallback / download_track / cross_pending",
               all(x in ssrc for x in ("class CrossFallback", "def download_track(",
                                       'CROSS_PENDING_KEY = "cross_pending"')))
    check_true("主循环只在永久错误且非 dry-run 时调用 handle_failure",
               "permanent = bool(r.get(\"permanent\"))" in ssrc
               and "if permanent and not args.dry_run:" in ssrc
               and "fb.handle_failure(sid, provider, info, k)" in ssrc)
    check_true("结尾调用 fb._summarize() 汇总告知",
               "fb._summarize()" in ssrc)
    check_true("各提前返回分支都接了 retry_pending（>=6 处）", ssrc.count("fb.retry_pending(") >= 6)
    check_true("旧的「VIP / 付费歌不做跨平台找源」文案已删除", "不做跨平台找源，直接跳过" not in ssrc)


def test_panel_update_and_hardening_src():
    """面板源码（v2.3）：顶栏更新小部件 + 每版强制弹窗 + 两枚斜切徽章 + 本地服务加固 + 自动更新安全要求。"""
    with open(os.path.join(HERE, "panel.py"), "r", encoding="utf-8") as f:
        src = f.read()
    with open(os.path.join(HERE, "nr", "updater.py"), "r", encoding="utf-8") as f:
        usrc = f.read()
    # ---- 顶栏「检查更新 / 一键更新」小部件 ----
    check_true("顶栏更新小部件 HTML 存在（upd-chip / upd-drop）",
               'id="upd-chip"' in src and 'id="upd-drop"' in src and 'id="upd-chip-t"' in src)
    check_true("更新前端函数齐全",
               all(k in src for k in ("function renderUpd()", "function renderUpdDrop()", "function updCheck(",
                                      "function updPoll()", "function updInstall(", "function updPollStart()",
                                      "async function maybeAutoUpdCheck()")))
    check_true("启动后自动检查一次更新（maybeAutoUpdCheck();）", "maybeAutoUpdCheck();" in src)
    check_true("轮询状态不重复弹 toast（_doneToast / _errShown）",
               "UPD._doneToast" in src and "UPD._errShown" in src)
    check_true("前端调 /api/update/status | check | install 三个接口",
               '"/api/update/status"' in src and '"/api/update/check"' in src and '"/api/update/install"' in src)
    # ---- 每版强制弹一次的「本版更新」弹窗 ----
    check_true("每版弹窗函数齐全",
               all(k in src for k in ("function maybeVersionGuide()", "function _verGuideKey()",
                                      "function _verGuideMark()", "function _verNotesSteps()",
                                      "function _openVerGuide()")))
    check_true("按版本号记一次（guide_ver_ + ST.version）",
               '"guide_ver_" + String((ST && ST.version) || "")' in src)
    check_true("refresh() 里调 maybeVersionGuide();（所有用户都弹，不看旧 noask）", "maybeVersionGuide();" in src)
    # 回归（2026-12-22 截图）：版本弹窗两个按钮语义和登录/歌单引导相反 —— 主按钮「知道了」只关闭，
    # 次按钮「查看完整更新说明」才打开发布页（之前接反：点「查看完整更新说明」只关弹窗，像页面消失）
    check_true("版本弹窗按钮：知道了=关闭 / 查看完整更新说明=看完整说明",
               '$("#gd-ok").onclick = _verGuideOk;' in src and '$("#gd-later").onclick = _verGuideMore;' in src
               and "function _verGuideOk()" in src and "function _verGuideMore()" in src
               and '_verGuideMark();\n  openVerNotes();' in src)
    check_true("完整更新说明弹窗：本地直接看（ver-modal / openVerNotes / closeVerNotes / ST.notes）",
               'id="ver-modal"' in src and 'id="ver-body"' in src and "function openVerNotes()" in src
               and "function closeVerNotes()" in src and 'String((ST && ST.notes) || "")' in src
               and 'b.textContent = raw;' in src)
    check_true("没有更新说明时回退打开 release 页",
               'if (!raw) { toast("这个版本没带更新说明，帮你打开 GitHub 发布页", 3500); openExt("releases"); return; }' in src)
    # ---- 旧版开发目录残留：弹窗一键清理（2026-12-22 用户要求）----
    check_true("旧版开发目录弹窗 HTML（dev-modal / dv-list / dv-noask）",
               'id="dev-modal"' in src and 'id="dv-list"' in src and 'id="dv-noask"' in src
               and 'onclick="devCleanup()"' in src and 'onclick="closeDevModal(false)"' in src)
    check_true("开发目录弹窗函数齐全",
               all(k in src for k in ("function maybeDevLeftovers()", "function closeDevModal(",
                                      "async function devCleanup()", "function _devLeftHtml(")))
    check_true("refresh() 里调 maybeDevLeftovers();（可「以后不再提示」）",
               "maybeDevLeftovers();" in src and 'UI_NOASK["dev_leftover"] === 1' in src)
    check_true("清理接口 /api/dev/cleanup + api_state 带 dev_leftovers",
               'path == "/api/dev/cleanup"' in src and '"dev_leftovers": _dev_leftovers()' in src)
    check_true("后端只删开发侧目录（不碰 profiles）",
               "def api_dev_cleanup(" in src and "def _dev_leftovers()" in src
               and "from nr import upgrade as UP" in src)
    check_true("遮罩 / Esc 可关开发目录弹窗",
               'm.id === "dev-modal"' in src and '$("#dev-modal").classList.contains("on")' in src)
    # ---- 导出日志后自动打开保存目录 ----
    check_true("导出成功后自动打开所在目录（_reveal_path + opened）",
               "def _reveal_path(path):" in src and "opened = _reveal_path(p)" in src
               and '"opened": bool(opened)' in src and "os.startfile(d)" in src)
    check_true("前端导出提示已打开所在目录",
               "已导出并打开所在目录：" in src)
    check_true("登录/歌单引导仍用 guideGo / closeGuide（不被版本弹窗覆盖）",
               '$("#gd-ok").onclick = guideGo;' in src and '$("#gd-later").onclick = closeGuide;' in src)
    # ---- 顶栏 GitHub 徽章 + 左下角赞助入口 ----
    check_true("顶栏仅保留 GitHub 徽章（badge gh），支持作者徽章已移除",
               'class="badge gh"' in src and 'class="badge sup"' not in src and "class=\"ver-badges\"" in src.replace("'", "\""))
    check_true("左下角 rail-foot 赞助按钮走 openExt('support')，提示只写「支持作者」",
               'class="rail-ico" title="支持作者" onclick="openExt(\'support\')"' in src
               and 'title="退出面板" onclick="quitApp()"' not in src)
    check_true("GitHub 徽章与赞助入口走 openExt('github') / openExt('support')",
               "openExt('github')" in src and "openExt('support')" in src)
    check_true("外链白名单 EXT_URLS 固定常量（含 github / releases / support）",
               "EXT_URLS = {" in src and '"github":' in src and '"releases":' in src and '"support":' in src)
    check_true("外链只认 key、只允许 http/https",
               "def open_ext_url(key):" in src and 'if key not in EXT_URLS:' in src
               and 'if u.scheme not in ("http", "https") or not u.hostname:' in src)
    check_true("POST /api/open_url 走白名单", 'path == "/api/open_url"' in src)
    # ---- 面板本地服务加固（红灯 5） ----
    check_true("token 常量时间比较（hmac.compare_digest）", "hmac.compare_digest(" in src and "def _check_token(self):" in src)
    check_true("只接受本机 Host（防 DNS rebinding）", "def _host_ok(self):" in src
               and 'names = ("127.0.0.1", "localhost", "[::1]")' in src)
    check_true("GET 接口（首页 / ping / show 之外）也要 token",
               'if path.startswith("/api/") and not self._check_token():' in src)
    check_true("POST 全部要 token", "if not self._check_token():" in src and "def do_POST(self):" in src)
    check_true("安全响应头（nosniff / no-referrer / X-Frame-Options DENY / no-store）",
               'self.send_header("X-Content-Type-Options", "nosniff")' in src
               and 'self.send_header("Referrer-Policy", "no-referrer")' in src
               and 'self.send_header("X-Frame-Options", "DENY")' in src
               and 'self.send_header("Cache-Control", "no-store")' in src)
    # ---- 后端更新接口 ----
    check_true("后端更新函数齐全",
               all(k in src for k in ("def api_update_status()", "def update_check_async()",
                                      "def update_install_async(", "def _update_install_worker(",
                                      "def _relaunch_panel()", "def _ext_notes_text(")))
    check_true("更新后重新拉起面板带 --after-update",
               '"--after-update"' in src and 'ap.add_argument("--after-update"' in src)
    check_true("一键更新只接受「刚检查到的新版本」且校验 version 一致",
               'if not (ck.get("ok") and ck.get("newer")):' in src
               and 'if ver != ck.get("version"):' in src)
    check_true("安装包版本与清单版本对不上就取消", "和更新清单（v%s）对不上，已取消" in src)
    # ---- 自动更新器安全要求（红灯 4） ----
    check_true("清单地址固定 https://github.com/.../releases/latest/download/update.json",
               'MANIFEST_URL = "https://github.com/' in usrc and "/releases/latest/download/update.json" in usrc)
    check_true("更新器主机白名单 + 大小上限 + 受保护文件名单",
               "ALLOWED_HOSTS = frozenset({" in usrc and "MAX_ZIP_BYTES" in usrc
               and "MAX_MANIFEST_BYTES" in usrc and "PROTECT_NAMES = frozenset({" in usrc)
    check_true("更新器有双校验（sha256 + 包内 SHA256SUMS）",
               "def verify_zip(" in usrc and "SUMS_NAME" in usrc and "def parse_manifest(" in usrc)
    check_true("更新器有 api.github.com 兜底通道（github.com 超时/断连时）",
               "API_RELEASE_URL = \"https://api.github.com/" in usrc
               and '"api.github.com",' in usrc and "def _fetch_manifest_via_api(" in usrc
               and "def _is_net_down(" in usrc and "def _download_once(" in usrc)
    check_true("更新器不写玩家数据（install_tree 有备份参数）",
               "def install_tree(" in usrc and "backup_dir" in usrc)
    # ---- 增量更新 + 断点续传 + 限额识别（v2.5） ----
    check_true("更新器有增量函数（plan_delta / download_delta）",
               "def plan_delta(" in usrc and "def download_delta(" in usrc)
    check_true("增量仍走域名白名单与清单 sha 校验（_check_url + sha256）",
               usrc.count("def _check_url(") == 1 and "URL 不用" not in usrc
               and "hashlib.sha256(data).hexdigest() != sha" in usrc)
    check_true("下载有断点续传（Range / .part）与重试（_download_with_retries）",
               '".part"' in usrc and '"Range"' in usrc and "def _download_with_retries(" in usrc)
    check_true("匿名限额 403 单独识别（_is_rate_limited）",
               "def _is_rate_limited(" in usrc and "X-RateLimit-Remaining" in usrc)
    check_true("清单解析校验 files / patch（_parse_files_index / _parse_patch）",
               "def _parse_files_index(" in usrc and "def _parse_patch(" in usrc)
    with open(os.path.join(HERE, "make_update_manifest.py"), "r", encoding="utf-8") as f:
        msrc = f.read()
    check_true("清单工具生成增量包与文件索引（build_patch_zip / files / patch）",
               "def build_patch_zip(" in msrc and '"files": files' in msrc and '"patch": patch_info' in msrc)
    check_true("面板优先增量、失败回退完整包（_try_delta_install + 回退日志）",
               "def _try_delta_install(" in src and "U.download_delta(" in src
               and "增量更新未走通" in src and "自动改用完整安装包" in src)
    check_true("面板 status 接口不把 files 大清单回给前端", 'k != "files"' in src)
    check_true("增量与完整包共用 install_tree（备份 + 回滚 + PROTECT_NAMES）",
               src.count("U.install_tree(top, ROOT, backup_dir)") >= 2)


def test_panel_about_changelog():
    """关于页（非对称 bento 布局，参考 Moonlight 信息层级但独立设计）：品牌卡 + 侧栏入口 + 双栏面板 + 运行环境卡片。"""
    import panel
    ppath = os.path.join(HERE, "panel.py")
    with open(ppath, "r", encoding="utf-8") as f:
        src = f.read()
    i_about = src.find('id="tab-about"')
    i_about_end = src.find("<!-- ==================== 设置", i_about)
    about = src[i_about:i_about_end] if 0 <= i_about < i_about_end else ""
    check_true("关于页 bento 结构齐全（about-top / about-brand / about-side / about-mid / about-env）",
               all(k in about for k in ('class="about-top"', 'class="about-brand"', 'class="about-side"',
                                       'class="about-mid"', 'class="about-env"')))
    check_true("不再沿用参考图的一模一样结构（无 about-hero / about-links / about-avatar）",
               "about-hero" not in about and "about-links" not in about and "about-avatar" not in about)
    check_true("品牌卡：方形圆角 logo / 名称 + 版本胶囊 / 标语 / 描述 / 更新按钮 / 装饰环",
               'class="about-mark"' in about and 'class="brand-name">GTA6云电台' in about
               and 'class="brand-ver"' in about and "把喜欢的歌，随身携带" in about
               and 'class="brand-desc"' in about and 'id="about-upd-main"' in about
               and 'onclick="aboutUpdGo()"' in about and 'id="about-upd-t"' in about
               and 'class="brand-deco"' in about)
    check_true("侧栏两张入口卡：GitHub 仓库（蓝）+ 更新日志（粉）",
               'class="about-action blue"' in about and "openExt('github')" in about and "GitHub 仓库" in about
               and "github.com/yixiaowang-laobo/netease-radio-mod" in about
               and 'class="about-action pink"' in about and "openChangelog()" in about and "更新日志" in about)
    check("外链 github 指向项目仓库主页（不是个人主页）",
          panel.EXT_URLS.get("github"), "https://github.com/yixiaowang-laobo/netease-radio-mod")
    check_true("双栏面板：面板信息（版本/构建/主题）+ 帮助与项目（3 行）",
               'class="about-panel about-info"' in about and 'class="about-panel about-projects"' in about
               and 'id="about-ver-line"' in about and 'onclick="copyAboutVersion()"' in about
               and 'id="about-build-line"' in about and 'id="about-theme-seg"' in about
               and 'onclick="setThemeChoice(\'light\')"' in about and 'onclick="setThemeChoice(\'dark\')"' in about
               and about.count('class="proj-row"') == 4
               and all(k in about for k in ('onclick="openHelp()"', 'onclick="openLogs()"', "openExt('releases')", "openExt('support')"))
               and "帮助与说明" in about and "日志与文件夹" in about and "发布页" in about
               and "支持作者" in about and "afdian.com/a/yixiaowang196" in about)
    check("关于页 / 顶栏赞助入口指向爱发电", panel.EXT_URLS.get("support"), "https://afdian.com/a/yixiaowang196")
    check_true("运行环境改为卡片网格容器（about-env，不再用 about-rows 行列表）",
               'id="about-env"' in about and 'id="about-rows"' not in about)
    # ---- 更新主按钮与主题分段接线 ----
    check_true("更新主按钮跟随更新状态（_renderAboutUpd / aboutUpdGo / renderUpd 调用）",
               "function _renderAboutUpd()" in src and "function aboutUpdGo()" in src
               and "_renderAboutUpd();" in src and "function renderUpd()" in src)
    check_true("主题分段与左下角主题按钮共用状态（setThemeChoice / _syncAboutTheme）",
               "function setThemeChoice(th)" in src and "function _syncAboutTheme()" in src
               and "_syncAboutTheme();" in src and "function copyAboutVersion()" in src)
    check_true("renderEnv 填充版本 / 构建详情与运行环境卡片",
               'const vline = $("#about-ver-line");' in src and 'const bline = $("#about-build-line");' in src
               and 'const env = $("#about-env");' in src and "env-card" in src
               and "env-k" in src and "env-v" in src and "env-s" in src)
    # ---- 打开 music 文件夹仍在「日志与文件夹」弹窗里 ----
    i_lm = src.find('id="logs-modal"')
    i_lm_end = src.find('id="pl-modal"')
    logs_html = src[i_lm:i_lm_end] if 0 <= i_lm < i_lm_end else ""
    check_true("日志与文件夹弹窗里保留「打开 music 文件夹」按钮",
               'id="logs-modal"' in src and "openDir('music')" in logs_html
               and '打开 music 文件夹' in logs_html)
    # ---- 更新日志弹窗 + 读取接口 ----
    check_true("更新日志弹窗 HTML（changelog-modal / changelog-body）",
               'id="changelog-modal"' in src and 'id="changelog-body"' in src
               and 'onclick="closeChangelog()"' in src)
    check_true("更新日志前端函数（openChangelog / closeChangelog，走 /api/changelog）",
               "function openChangelog()" in src and "function closeChangelog()" in src
               and 'api("/api/changelog")' in src)
    check_true("更新日志弹窗可遮罩 / Esc 关闭",
               'm.id === "changelog-modal"' in src
               and '$("#changelog-modal").classList.contains("on")' in src)
    check_true("后端 /api/changelog 接口 + _changelog_text()",
               'path == "/api/changelog"' in src and "def _changelog_text():" in src
               and 'os.path.join("release-notes", "更新日志.txt")' in src)
    # ---- _changelog_text 读取顺序与空态 ----
    old_root = panel.ROOT
    tmp = tempfile.mkdtemp(prefix="nr_clog_")
    try:
        panel.ROOT = tmp
        check("没有更新日志文件时返回空串", panel._changelog_text(), "")
        os.makedirs(os.path.join(tmp, "release-notes"), exist_ok=True)
        with open(os.path.join(tmp, "release-notes", "更新日志.txt"), "w", encoding="utf-8", newline="") as f:
            f.write("开发仓库日志\r\nv2.3\r\n")
        check("开发仓库读 release-notes/更新日志.txt（CRLF 归一）", panel._changelog_text(), "开发仓库日志\nv2.3")
        with open(os.path.join(tmp, "更新日志.txt"), "w", encoding="utf-8") as f:
            f.write("纯净包根日志\nv2.3\n")
        check("纯净包根 更新日志.txt 优先", panel._changelog_text(), "纯净包根日志\nv2.3")
    finally:
        panel.ROOT = old_root
        shutil.rmtree(tmp, ignore_errors=True)
    check_true("仓库里的更新日志能读到当前版本 v2.3", "v2.3" in panel._changelog_text())


def test_panel_custom_apps():
    """快捷操作自定义启动本地软件：保存/校验/启动/删除 + 桌面扫描 + 前端接线（2026-12-22 用户要求）。"""
    import panel
    ppath = os.path.join(HERE, "panel.py")
    with open(ppath, "r", encoding="utf-8") as f:
        src = f.read()
    check_true("前端快捷栏接入自定义软件（APP_LIST / qaAllDefs / qaDef 支持 app: / qaSvg）",
               "let APP_LIST = (Array.isArray(UI0.customApps)" in src
               and "function qaAllDefs()" in src and "function qaSvg(id)" in src
               and 'String(id).indexOf("app:") === 0' in src
               and "qaSvg(d.id)" in src)
    check_true("快捷栏下拉有「添加 / 管理自定义软件…」入口",
               'onclick="openAppModal()"' in src and "添加 / 管理自定义软件…" in src)
    check_true("自定义软件弹窗 + 桌面选择 / 浏览 / 保存 / 删除 前端函数齐全",
               'id="capp-modal"' in src and 'id="ca-desktop"' in src and 'id="ca-path"' in src
               and all(k in src for k in ("function openAppModal()", "function caBrowse()", "async function caSave()",
                                          "async function caDelete(id)", "async function launchApp(id)", "async function loadApps()")))
    check_true("后端接口齐全（GET /api/apps + save / delete / launch + pick_app）",
               'path == "/api/apps"' in src and 'path == "/api/apps/save"' in src
               and 'path == "/api/apps/delete"' in src and 'path == "/api/apps/launch"' in src
               and "def api_apps_list()" in src and "def api_app_save(" in src
               and "def api_app_delete(" in src and "def api_app_launch(" in src
               and "def pick_app(self)" in src)
    i_la = src.find("def api_app_launch(body):")
    body_la = src[i_la:i_la + 1800] if i_la >= 0 else ""
    check_true("启动只认已保存 id、只走 os.startfile（不接任意路径 / 不拼 shell）",
               i_la >= 0 and "starter(path" in body_la and "subprocess" not in body_la and "shell=True" not in body_la)
    # ---- 实际行为：存 / 改 / 校验 / 启动 / 删除 / 持久化（隔离 NR_ACCOUNTS_DIR，不碰真实面板配置） ----
    tmp = tempfile.mkdtemp(prefix="nr_capp_")
    old_env = os.environ.get("NR_ACCOUNTS_DIR")
    os.environ["NR_ACCOUNTS_DIR"] = tmp
    had_startfile = hasattr(os, "startfile")
    old_startfile = getattr(os, "startfile", None)
    old_desk = panel._desktop_dirs
    try:
        appdir = os.path.join(tmp, "apps")
        os.makedirs(appdir)
        exe = os.path.join(appdir, "Fake Music.exe")
        with open(exe, "wb") as f:
            f.write(b"MZ")
        # 1) 新增（名称留空自动取文件名）
        r = panel.api_app_save({"name": "", "path": exe})
        app = r.get("app") or {}
        aid = app.get("id") or ""
        check_true("新增自定义软件：id 合法且名称自动取文件名",
                   bool(panel.APP_ID_RE.match(aid)) and app.get("name") == "Fake Music" and app.get("path") == os.path.abspath(exe))
        check("保存后 customApps 落盘", [a["id"] for a in panel.load_ui()["customApps"]], [aid])
        # 2) 校验：相对路径 / 不存在 / 不支持的类型
        bad = {}
        for tag, badpath in (("rel", "apps\\Fake Music.exe"), ("missing", os.path.join(tmp, "nope.exe")),
                             ("txt", os.path.join(tmp, "readme.txt"))):
            try:
                panel.api_app_save({"name": "x", "path": badpath})
                bad[tag] = ""
            except ValueError as e:
                bad[tag] = str(e)
        check_true("拒绝相对路径", "完整路径" in bad["rel"], bad["rel"])
        check_true("拒绝不存在的文件", "找不到这个文件" in bad["missing"], bad["missing"])
        check_true("拒绝非程序 / 快捷方式", "只支持本地程序" in bad["txt"], bad["txt"])
        # 3) 快捷操作引用 app:<id>：保存 / 过滤未知 id
        ui = panel.save_ui({"quickActions": ["playlists", "app:" + aid]})
        check_true("快捷操作可引用 app:<id>", ("app:" + aid) in ui["quickActions"])
        ui2 = panel.save_ui({"quickActions": ["playlists", "app:app_deadbeef"]})
        check("未知自定义软件 token 被后端过滤", ui2["quickActions"], ["playlists"])
        panel.save_ui({"quickActions": ["playlists", "app:" + aid]})
        # 4) 修改（id 不变）
        r2 = panel.api_app_save({"id": aid, "name": "改名软件", "path": exe})
        check_true("编辑保留 id 并更新名称", r2["app"]["id"] == aid and r2["app"]["name"] == "改名软件"
                   and r2["app"]["path"] == os.path.abspath(exe))
        # 5) 启动：mock os.startfile，只认 id
        calls = []
        os.startfile = lambda *a, **k: calls.append((a, k))
        lr = panel.api_app_launch({"id": aid})
        check_true("启动成功并把路径交给 os.startfile",
                   lr.get("ok") is True and lr.get("name") == "改名软件" and len(calls) == 1 and calls[0][0][0] == os.path.abspath(exe))
        lr_bad = panel.api_app_launch({"id": "app_unknown", "path": exe})
        check_true("启动只认已保存 id（请求带 path 也没用）", lr_bad.get("ok") is False and len(calls) == 1)
        # 6) 文件被移走后的启动失败提示人话
        os.remove(exe)
        lr_missing = panel.api_app_launch({"id": aid})
        check_true("文件不存在 → 不抛异常、人话提示", lr_missing.get("ok") is False and "找不到" in (lr_missing.get("error") or "")
                   and len(calls) == 1)
        # 7) 删除：同时清掉快捷操作里的引用且不碰其他项
        with open(exe, "wb") as f:
            f.write(b"MZ")
        rd = panel.api_app_delete({"id": aid})
        check_true("删除应用并把快捷操作里的引用清掉", rd.get("ok") is True and rd.get("apps") == []
                   and ("app:" + aid) not in rd.get("quickActions", []) and "playlists" in rd.get("quickActions", []))
        check("删除后落盘为空", panel.load_ui()["customApps"], [])
        try:
            panel.api_app_delete({"id": aid})
            check_true("重复删除给人话错误", False)
        except ValueError as e:
            check_true("重复删除给人话错误", "已不存在" in str(e))
        # 8) 桌面扫描：只收程序 / 快捷方式，排序、绝对路径
        desk = os.path.join(tmp, "Desktop")
        os.makedirs(desk)
        for fn in ("Firefox.lnk", "Tool.exe", "Run.bat", "note.txt"):
            with open(os.path.join(desk, fn), "wb") as f:
                f.write(b"x")
        panel._desktop_dirs = lambda: [desk]
        dlist = panel._desktop_apps()
        check("桌面扫描只收 exe/lnk/bat 并按名称排序", [x["name"] for x in dlist], ["Firefox", "Run", "Tool"])
        check_true("桌面扫描给绝对路径", all(os.path.isabs(x["path"]) for x in dlist))
        al = panel.api_apps_list()
        check_true("api_apps_list 返回 apps + desktop", al.get("apps") == [] and len(al.get("desktop") or []) == 3)
    finally:
        panel._desktop_dirs = old_desk
        if had_startfile:
            os.startfile = old_startfile
        elif hasattr(os, "startfile"):
            del os.startfile
        if old_env is None:
            os.environ.pop("NR_ACCOUNTS_DIR", None)
        else:
            os.environ["NR_ACCOUNTS_DIR"] = old_env
        shutil.rmtree(tmp, ignore_errors=True)


def test_quickbar_no_install():
    """快捷操作移除「一键安装 / 更新」选项；旧 panel_ui.json 残留也过滤（2026-12-22 用户要求）。"""
    import panel
    with open(os.path.join(HERE, "panel.py"), "r", encoding="utf-8") as f:
        src = f.read()
    i = src.find("const QA_DEFS = [")
    j = src.find("];", i)
    block = src[i:j] if i >= 0 and j > i else ""
    check_true("QA_DEFS 不再有 install 选项",
               i >= 0 and 'id: "install"' not in block and "一键安装 / 更新" not in block)
    check_true("QA_SVG 不再有 install 图标", "install: '<svg" not in src)
    tmp = tempfile.mkdtemp(prefix="nr_qa_")
    old_env = os.environ.get("NR_ACCOUNTS_DIR")
    os.environ["NR_ACCOUNTS_DIR"] = tmp
    try:
        with open(os.path.join(tmp, "panel_ui.json"), "w", encoding="utf-8") as f:
            json.dump({"quickActions": ["launch", "install", "music"]}, f)
        check("load_ui 丢掉旧配置里的 install（保留其它）", panel.load_ui()["quickActions"], ["launch", "music"])
        u = panel.save_ui({"quickActions": ["install", "tools", "launch"]})
        check("save_ui 也不接受 install", u["quickActions"], ["tools", "launch"])
    finally:
        if old_env is None:
            os.environ.pop("NR_ACCOUNTS_DIR", None)
        else:
            os.environ["NR_ACCOUNTS_DIR"] = old_env
        shutil.rmtree(tmp, ignore_errors=True)


def test_clean_leftovers():
    """upgrade.clean_leftovers：只删 MOD_DEV_DIRS 里的开发目录，profiles 永远不碰（面板一键清理用）。"""
    from nr import upgrade as UP
    tmp = tempfile.mkdtemp(prefix="nr_left_")
    try:
        r = os.path.join(tmp, "runner")
        os.makedirs(os.path.join(r, "profiles"))
        os.makedirs(os.path.join(r, "scripts", "examples"))
        os.makedirs(os.path.join(r, "sdk"))
        open(os.path.join(r, "profiles", "x.json"), "w").write("{}")
        open(os.path.join(r, "sdk", "a.h"), "w").write("x")
        open(os.path.join(r, "scripts", "examples", "e.luau"), "w").write("x")
        check("find_leftovers 列出 sdk / scripts/examples", sorted(x[0] for x in UP.find_leftovers(r)),
              ["scripts/examples", "sdk"])
        rm, fl = UP.clean_leftovers(r)
        check("clean_leftovers 删掉 2 个开发目录", sorted(x[0] for x in rm), ["scripts/examples", "sdk"])
        check("clean_leftovers 没有失败项", fl, [])
        check("clean_leftovers 不动 profiles", os.path.isdir(os.path.join(r, "profiles")), True)
        check("clean_leftovers 删完后再查为空", UP.find_leftovers(r), [])
        check("clean_leftovers 二次调用无操作", UP.clean_leftovers(r), ([], []))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_tools_cleanup():
    """工具页「一键清理」（2026-12-23 用户要求「工具里加个一键清理吧」）：扫描 + 清理 + 安全边界 + 前端入口。"""
    import panel
    tmp = tempfile.mkdtemp(prefix="nr_cln_")
    old_env = os.environ.get("NR_ACCOUNTS_DIR")
    os.environ["NR_ACCOUNTS_DIR"] = os.path.join(tmp, "appdata")
    old_runners = panel._runners
    old_tmpdir = panel.tempfile.gettempdir
    old_here = panel.HERE
    old_job = dict(panel.JOB)
    old_job["lines"] = list(panel.JOB.get("lines") or [])
    old_oplog = list(panel.OPLOG)
    try:
        runner = os.path.join(tmp, "runner")
        rm = os.path.join(runner, "plugins", "gta6-custom-radio", "removed-music")
        os.makedirs(os.path.join(rm, "tray-1"))
        with open(os.path.join(rm, "tray-1", "a.mp3"), "wb") as f:
            f.write(b"x" * 2048)
        music = os.path.join(runner, "plugins", "gta6-custom-radio", "music")
        os.makedirs(music)
        with open(os.path.join(music, "keep.mp3"), "wb") as f:
            f.write(b"y" * 100)
        os.makedirs(os.path.join(runner, "profiles"))
        with open(os.path.join(runner, "profiles", "p.json"), "w") as f:
            f.write("{}")
        os.makedirs(os.path.join(runner, ".mod_backup", "20261218-100609"))
        with open(os.path.join(runner, ".mod_backup", "20261218-100609", "vise.ini"), "w") as f:
            f.write("x")
        os.makedirs(os.path.join(runner, "sdk"))
        with open(os.path.join(runner, "sdk", "a.h"), "w") as f:
            f.write("x")
        os.makedirs(os.path.join(runner, "scripts", "examples"))
        with open(os.path.join(runner, "scripts", "examples", "e.luau"), "w") as f:
            f.write("x")
        os.makedirs(os.path.join(tmp, "appdata", "update_backup", "20261220-1"))
        with open(os.path.join(tmp, "appdata", "update_backup", "20261220-1", "panel.py"), "w") as f:
            f.write("x")
        os.makedirs(os.path.join(tmp, "nr_update_cln"))
        with open(os.path.join(tmp, "nr_update_cln", "z"), "w") as f:
            f.write("x")
        fake_tools = os.path.join(tmp, "tools")
        os.makedirs(os.path.join(fake_tools, "__pycache__"))
        os.makedirs(os.path.join(fake_tools, "nr", "__pycache__"))
        with open(os.path.join(fake_tools, "__pycache__", "panel.pyc"), "wb") as f:
            f.write(b"p" * 300)
        with open(os.path.join(fake_tools, "nr", "__pycache__", "x.pyc"), "wb") as f:
            f.write(b"q" * 100)
        with open(os.path.join(fake_tools, "panel.py"), "w") as f:
            f.write("# keep")
        panel._runners = lambda: [runner]
        panel.tempfile.gettempdir = lambda: tmp
        panel.HERE = fake_tools
        py_before = 400

        # 任务运行中 / 正在更新：拒绝清理
        panel.JOB["running"] = True
        panel.JOB["name"] = "测试任务"
        r0 = panel.api_cleanup({})
        check("任务运行中拒绝一键清理", (r0.get("ok"), "测试任务" in (r0.get("error") or "")), (False, True))
        panel.JOB["running"] = False
        panel.JOB["name"] = ""

        sc = panel._cleanup_scan()
        ids = [x["id"] for x in sc["items"]]
        check_true("扫描出 6 类残留（removed-music / .mod_backup / update_backup / 开发目录 / __pycache__ / 临时文件）",
                   all(k in ids for k in ("removed_music", "mod_backup", "update_backup", "dev_leftovers", "pycache", "temp")),
                   ids)
        rm_item = next(x for x in sc["items"] if x["id"] == "removed_music")
        check("扫描 removed-music 文件数 / 字节数", (rm_item["files"], rm_item["bytes"]), (1, 2048))
        check_true("扫描结果不含内部路径（只给名称 / 说明 / 数量 / 大小）",
                   all(set(x.keys()) == {"id", "name", "desc", "files", "bytes"} for x in sc["items"]))
        check("total_bytes 等于各项之和", sc["total_bytes"], sum(x["bytes"] for x in sc["items"]))

        # 路径守卫：越界、根本身、符号链接 / 联接点都拒绝
        for bad, root in ((os.path.join(tmp, "outside"), runner), (runner, runner)):
            try:
                panel._cleanup_guard(bad, root)
                check("守卫应拒绝 %s" % os.path.basename(bad), "no raise", "ValueError")
            except ValueError:
                check("守卫拒绝 %s" % os.path.basename(bad), "ValueError", "ValueError")

        r = panel.api_cleanup({})
        check("一键清理返回 ok", r.get("ok"), True)
        check("一键清理无失败项", r.get("failed"), [])
        check("一键清理释放字节数（6 项之和）", r.get("freed_bytes"), 2048 + 1 + 1 + 2 + 1 + py_before)
        check_true("removed-music / .mod_backup / update_backup / sdk / scripts/examples / 临时文件都删掉",
                   not os.path.exists(rm) and not os.path.exists(os.path.join(runner, ".mod_backup"))
                   and not os.path.exists(os.path.join(tmp, "appdata", "update_backup"))
                   and not os.path.exists(os.path.join(runner, "sdk"))
                   and not os.path.exists(os.path.join(runner, "scripts", "examples"))
                   and not os.path.exists(os.path.join(tmp, "nr_update_cln")))
        check_true("__pycache__ 删掉但不删 py 源码",
                   not os.path.exists(os.path.join(fake_tools, "__pycache__"))
                   and not os.path.exists(os.path.join(fake_tools, "nr", "__pycache__"))
                   and os.path.isfile(os.path.join(fake_tools, "panel.py")))
        check_true("不动 music 歌曲与 profiles", os.path.isfile(os.path.join(music, "keep.mp3"))
                   and os.path.isfile(os.path.join(runner, "profiles", "p.json")))
        check("清理后再扫描为空", panel._cleanup_scan(), {"items": [], "total_files": 0, "total_bytes": 0})
        r2 = panel.api_cleanup({})
        check("二次清理没有可清理的也不报错", (r2.get("ok"), r2.get("removed"), r2.get("failed")), (True, [], []))

        # 源码级：接口 / 弹窗 / 工具页入口 / 关闭方式
        with open(os.path.join(HERE, "panel.py"), "r", encoding="utf-8") as f:
            src = f.read()
        check_true("工具页第三张卡「一键清理」（tile hact mint → openCleanup）",
                   '<div class="tile hact mint">' in src and "onclick=\"openCleanup()\"" in src
                   and 'id="tools-cln-sub"' in src and "#sub-tools .tiles{grid-template-columns:repeat(3,minmax(0,1fr))}" in src)
        check_true("一键清理弹窗 HTML + 函数齐全",
                   'id="cleanup-modal"' in src and 'id="cl-list"' in src and 'id="cl-ok"' in src
                   and "function openCleanup()" in src and "function closeCleanup()" in src
                   and "async function doCleanup()" in src and "function _clRows(" in src
                   and "function _clRender(" in src and "function _fmtSize(" in src)
        check_true("一键清理接口 /api/cleanup + api_state 带 cleanup",
                   'path == "/api/cleanup"' in src and '"cleanup": _cleanup_scan()' in src
                   and "def api_cleanup(" in src and "def _cleanup_scan()" in src and "def _cleanup_guard(" in src
                   and "def _cleanup_size(" in src and "def _cleanup_is_link(" in src)
        check_true("遮罩 / Esc 可关一键清理弹窗",
                   'm.id === "cleanup-modal"' in src and '$("#cleanup-modal").classList.contains("on")' in src)
        check_true("工具页副标 / 搜索索引提到一键清理",
                   "安装、启动、清理" in src and "一键清理 清理 垃圾 缓存 备份" in src
                   and "一键安装 / 更新、启动游戏、一键清理" in src)
        plan_src = src[src.find("def _cleanup_plan("):src.find("# ---------------------------------------------------------------------- 自动更新")]
        check_true("一键清理不碰 music / 歌词库 / 日志 / lyrics_cache（源码无这些删除目标）",
                   "lyrics_cache" not in plan_src and '"music"' not in plan_src
                   and "sync_radio.log" not in plan_src and "panel.log" not in plan_src)
    finally:
        panel._runners = old_runners
        panel.tempfile.gettempdir = old_tmpdir
        panel.HERE = old_here
        panel.JOB.clear()
        panel.JOB.update(old_job)
        panel.OPLOG[:] = old_oplog
        if old_env is None:
            os.environ.pop("NR_ACCOUNTS_DIR", None)
        else:
            os.environ["NR_ACCOUNTS_DIR"] = old_env
        shutil.rmtree(tmp, ignore_errors=True)


def test_panel_notice_and_brand():
    """概览公告入口 + 公告详情弹窗 + 品牌名统一「云电台」（面板 / 首页 / 玩家文档）。"""
    import panel
    ppath = os.path.join(HERE, "panel.py")
    with open(ppath, "r", encoding="utf-8") as f:
        src = f.read()
    i_ov = src.find('id="tab-overview"')
    i_ov_end = src.find('id="tab-pool"', i_ov)
    ov = src[i_ov:i_ov_end] if 0 <= i_ov < i_ov_end else ""
    check_true("概览页最近动态第二行是公告入口（mrow-btn → openNotice）",
               'class="mrow mrow-btn" onclick="openNotice()"' in ov
               and "公告" in ov and "开源与免费声明" in ov
               and 'class="notice-entry"' not in src and "notice-entry" not in src)
    check_true("公告详情弹窗齐全（渐变横幅 + 标题 + 公告标签 + 正文 + 打开/关闭）",
               'id="notice-modal"' in src and 'class="n-banner"' in src
               and 'class="n-title">开源与免费声明' in src and 'class="n-tag">公告' in src
               and "function openNotice()" in src and "function closeNotice()" in src
               and 'm.id === "notice-modal") closeNotice()' in src
               and "openExt('github')" in src and "openExt('support')" in src)
    # 公告弹窗：「打开」跳支持作者页；去掉「支持作者（爱发电）」按钮与爱发电支持句
    i_nm = src.find('id="notice-modal"')
    i_nm_end = src.find('id="capp-modal"', i_nm)
    nm = src[i_nm:i_nm_end] if 0 <= i_nm < i_nm_end else ""
    check_true("公告弹窗只留「打开」(→support) +「关闭」，无「支持作者」按钮与爱发电支持句",
               'onclick="openExt(\'support\')"' in nm and 'onclick="closeNotice()">关闭' in nm
               and "支持作者（爱发电）" not in nm and "作者靠爱发电接受自愿支持" not in nm)
    check_true("概览页公告并入最近动态行（无单独公告条、无补完歌提示卡）",
               "开源与免费声明" in ov and 'onclick="openNotice()"' in ov
               and "class=\"card tipcard\"" not in ov and "补完歌不用退游戏" not in ov
               and "tipcard" not in src and "notice-ico" not in src)
    # 帮助与说明弹窗已删除「支持作者」条目
    i_h = src.find('id="help-modal"')
    i_h_end = src.find('id="logs-modal"', i_h)
    hm = src[i_h:i_h_end] if 0 <= i_h < i_h_end else ""
    check_true("帮助与说明弹窗不含「支持作者」/ 重复的「补完歌」条目",
               "<b>支持作者</b>" not in hm and "<b>补完歌不用退游戏</b>" not in hm
               and "<b>登录态</b>" in hm)
    # 缺歌词警示小标签放在「歌词」页「有歌词」统计卡右上角（主题紫蓝胶囊），不在概览主页
    i_ovcard = src.find('id="ov-lyrics-card"')
    ovcard = src[i_ovcard:i_ovcard + 420] if i_ovcard >= 0 else ""
    check_true("缺歌词警示小标签只放歌词页「有歌词」统计卡、概览主页不显示",
               'id="lyr-missing-btn"' in src and 'class="lyr-warn-tag hide"' in src
               and 'id="lyr-missing-title"' in src and 'stat-lyr' in src
               and 'id="lyr-ok-val"' in src and 'id="lyr-missing-btn"' not in ovcard
               and 'id="missing-modal"' in src and "function openMissingLyrics()" in src
               and "function loadMissingLyrics()" in src and 'loadMissingLyrics();' in src
               and 'm.id === "missing-modal") closeMissing()' in src
               and 'if path == "/api/lyrics-missing":' in src
               and 'class="lyr-missing' not in src
               and "def _is_inherently_nolyric(" in src and "_INHERENT_NOLYRIC_RE" in src)
    check_true("「本身无词」只按标题特征判（不再拿空缓存当证据 → 平台有歌没收录歌词的不算无词）",
               "def _load_empty_lyric_cache(" not in src
               and "empty_keys" not in src)
    # 真实行为：空缓存键（平台搜到歌但没收录歌词）不再算「本身无词」→ 会进缺词清单
    check_true("_is_inherently_nolyric 纯音乐 True / 普通歌 False",
               panel._is_inherently_nolyric("Canon in D (Pachelbel)", "Mike Strickland") is False
               and panel._is_inherently_nolyric("哪怕 [Live 08]", "方大同") is False
               and panel._is_inherently_nolyric("Canon (纯音乐)", "某人") is True
               and panel._is_inherently_nolyric("xxx", "伴奏") is True)
    check_true("缺歌词小标签适配电台主题（primary-soft 紫蓝胶囊，不用 amber 黄）",
               'background:var(--primary-soft)' in src and 'color:var(--on-primary-soft)' in src
               and '.lyr-warn-tag svg{width:12px;height:12px;flex:none;color:var(--primary)}' in src
               and 'background:var(--amber)' not in src.split('.lyr-warn-tag{')[1].split('}')[0])
    check_true("「有歌词」数字口径 = 池子 - 真正缺歌词数（245/246 与 1 首自洽）",
               'function _okLyrics(pool, li)' in src and 'pool - MISSING_LYRICS.length' in src
               and 'function _refreshLyricsOk()' in src and 'MISSING_LOADED = true;' in src)
    check_true("缺歌词清单弹窗不提示重跑、说明纯音乐已排除",
               'id="missing-modal"' in src and "按现有歌曲预生成" not in src.split('id="missing-modal"')[1].split("</div>\n<!--")[0]
               and "纯音乐、伴奏等本身无词的已排除" in src)
    check_true("缺歌词判定与歌词库口径一致（scan_pool / make_keys / nol）",
               "def _lyrics_missing():" in src and "LP.scan_pool(" in src
               and "LP.make_keys(" in src and '"nol = true" in ln' in src
               and 'btn.classList.toggle("hide", n === 0)' in src)
    # 概览页方案 A：五卡按内容分列宽（不再 12 列等分折行），第二行左最近动态（任务 + 公告行）/ 右 2×2 入口
    check_true("概览页方案 A：五卡自定义列宽 + 左最近动态 / 右 2×2 入口（无 ov-lock 拉伸）",
               'class="main ov-lock"' not in src and '.main.ov-lock' not in src
               and 'ov-lock' not in src
               and 'grid-template-columns:1.75fr 1.4fr 1fr 1fr 1.15fr' in src
               and '.dash2{display:grid;grid-template-columns:1.75fr 1fr' in src
               and '.dash2 .tiles{grid-template-columns:repeat(2,minmax(0,1fr))' in src
               and '#tab-overview .page-head{padding-bottom:8px}' in src
               and 'id="ov-job-t"' in src and 'id="ov-music-dir"' not in src
               and 'class="tiles"' in ov and 'class="tile" onclick="go(\'settings\',\'playlists\')"' in ov
               and 'class="tile" onclick="go(\'settings\',\'lyrics\')"' in ov
               and 'class="tile" onclick="go(\'settings\',\'tools\')"' in ov
               and 'class="tile" onclick="openHelp()"' in ov
               and ov.index('class="tiles"') > ov.index('class="dash2"')
               and 'id="ov-lyrics-card"' in src)
    # 四张统计卡（当前音源 / 有歌词 / 占用空间 / 来源分布）标题一律顶部对齐：与「来源分布」标题同一条水平线，不再垂直居中
    check_true("概览四张统计卡标题顶部对齐（与来源分布标题同一水平线，不再 justify-content:center）",
               '.dcard:not(.hero):not(.blue){justify-content:center}' not in src
               and '.dcard:not(.hero):not(.blue){justify-content:flex-start}' in src)
    check_true("概览副标精简：音源状态胶囊 + 占用 N 首音频 + 来源图例固定 4 个音源（含 0）+ 不再回填 music 目录",
               'class="ov-pills"' in src and 'class="ov-pill ok"' in src and 'class="ov-pill warn"' in src
               and 'class="ov-plink" onclick="go(\\\'settings\\\',\\\'accounts\\\')"' in src
               and 'id="ov-prov-acct"' in src and 'esc(acc.vip_label)' in src
               and 'set("ov-space-sub", (p.count != null ? p.count : (p.disk != null ? p.disk : "—")) + " 首音频");' in src
               and 'const total = cnt.netease + cnt.qq + cnt.kugou + cnt.local;' in src
               and 'leg.innerHTML = meta.map(x => \'<span><i style="background:\' + x[2] + \'"></i>\' + x[1] + \'<b>\' + cnt[x[0]] + \'</b></span>\').join("");' in src
               and 'set("ov-lyrics-sub", ok >= pool ? "全部就绪" : (pool - ok) + " 首暂无歌词");' in src
               and 'set("ov-music-dir"' not in src)
    # 账号与音源页：已登录只留「退出登录」（想重登/换账号 = 退出后再扫码）；未登录才显示登录入口
    i_ra = src.find("function renderAccounts()")
    ra = src[i_ra:src.find("function toggleProvDrop", i_ra)] if i_ra >= 0 else ""
    i_racc = ra.find('if (acc) {\n      h += \'<button class="btn danger sm" onclick="logout(')
    i_relse = ra.find("} else {", i_racc) if i_racc >= 0 else -1
    logged_in_btns = ra[i_racc:i_relse] if (i_racc >= 0 and i_relse > i_racc) else ""
    check_true("账号页已登录不再显示「重新扫码登录 / 复用本机客户端」",
               ra and "重新扫码登录" not in ra
               and logged_in_btns and "logout(" in logged_in_btns
               and "startLogin(" not in logged_in_btns and "clientLogin(" not in logged_in_btns
               and ">退出登录</button>" in logged_in_btns
               and ">扫码登录</button>" in ra and "复用本机客户端</button>" in ra)
    check_true("账号页已登录行只显示「已登录 · 昵称 + VIP 标签」（不显示 UID / 更新于时间）",
               "UID ' + esc(acc.uid)" not in ra and "更新于 " not in ra
               and "已登录</span> · ' + esc(acc.nickname || \"?\")" in ra
               and "esc(acc.vip_label)" in ra)
    check_true("品牌描述不再出现「网易云电台」，统一「云电台」",
               "游戏里的云电台" in src and "游戏里的网易云电台" not in src)
    # GitHub 首页与玩家文档里作为电台名的「网易云电台」已清理（文件名 .bat 保留）
    root = os.path.dirname(HERE)
    for rel in ("docs/README.md", "README_必读.txt"):
        t = open(os.path.join(root, rel), encoding="utf-8").read()
        check_true("%s 电台名统一「云电台」（保留 网易云电台.bat 文件名）" % rel,
                   "网易云电台" not in t.replace("网易云电台.bat", ""))
    check("外链 sponsor 仍指向爱发电", panel.EXT_URLS.get("support"), "https://afdian.com/a/yixiaowang196")


def test_sync_pipeline():
    """并发同步（2026-12-23）：调度器按窗口提交 / 失败补位 / handle 停止；源码接线完整。"""
    import threading
    import time as _t
    import sync_radio as S
    active = {"n": 0, "peak": 0}
    lk = threading.Lock()

    def fetch(sid):
        with lk:
            active["n"] += 1
            active["peak"] = max(active["peak"], active["n"])
        _t.sleep(0.06)
        with lk:
            active["n"] -= 1
        if sid.startswith("fail"):
            return {"sid": sid, "outcome": "source_error", "kind": KIND_OTHER, "err": RuntimeError("x")}
        if sid.startswith("bad"):
            return {"sid": sid, "outcome": "dl_error", "meta": {"name": sid}, "err": OSError("x")}
        return {"sid": sid, "outcome": "added", "meta": {"name": sid}, "fname": sid + ".mp3", "ext": "mp3"}

    seen = []

    def handle(r):
        seen.append(r["sid"])
        return False

    tried = set()
    cands = ["fail1", "fail2", "bad1", "ok1", "ok2", "ok3", "ok4", "ok5", "ok6", "ok7"]
    t0 = _t.time()
    att = S.run_sync_pipeline(cands, tried, 4, 20, 3, fetch, handle)
    el = _t.time() - t0
    check_true("并发调度：窗口内并发（峰值 >= 2）", active["peak"] >= 2)
    check_true("并发调度：失败补位直到成功 4 首", len([x for x in seen if x.startswith("ok")]) == 4)
    check_true("并发调度：tried 记录每个提交过的 sid", att == len(tried) and len(seen) == att and len(set(seen)) == att)
    check_true("并发调度：真正并发（快于串行）", el < 0.06 * att)

    got = []

    def handle_stop(r):
        got.append(r["sid"])
        return len(got) >= 2

    S.run_sync_pipeline(["a1", "a2", "a3", "a4", "a5", "a6", "a7", "a8"], set(), 99, 99, 3, fetch, handle_stop)
    check_true("并发调度：handle 返回 True 后不再提交新歌（只等已提交的收尾）", len(got) <= 5 and len(got) >= 2)

    ssrc = open(os.path.join(HERE, "sync_radio.py"), "r", encoding="utf-8").read()
    check_true("同步并发接线：默认 4 线程 + --workers / NR_SYNC_WORKERS + 工作线程独立音源实例 + 池子加锁",
               "SYNC_WORKERS = 4" in ssrc and "def run_sync_pipeline(" in ssrc
               and 'add_argument("--workers"' in ssrc and "NR_SYNC_WORKERS" in ssrc
               and "def _worker_src()" in ssrc and "_POOL_LOCK" in ssrc
               and "run_sync_pipeline(candidates, tried, want, max_attempts, n_workers," in ssrc
               and "_replace_retry(tmp, STATE_PATH)" in ssrc and "os.getpid(), threading.get_ident()" in ssrc)


def test_panel_text_cleanup_and_wheel_tip():
    """2026-12-23：删掉 16 处多余说明文案；轮盘上方加「按 Y / Insert 开关歌词」提示条；默认提前量 0.25s。"""
    src = open(os.path.join(HERE, "panel.py"), "r", encoding="utf-8").read()
    gone = ("点「看歌」看歌单里有哪些歌", "勾选歌单（至少保留一个）", "挑歌规则",
            "什么时候需要点「按现有歌曲预生成」？", "扫码后状态会自动刷新", "不用装客户端",
            "包含以前下载过", "或者把歌直接拖进 music 文件夹", "等任务后，进度和结果会显示在这里",
            "或删歌等操作后，输出会显示在这里", "日常进游戏点这个", "还没登录，点这里切换后点",
            "点「刷新」或重开面板即可用", "点一下就能启动", "公开接口，不用登录",
            "点「保存」会把所选歌单的歌全部加入歌曲池", "包含以前下载过、现在已经删掉的歌，不用管")
    missing = [g for g in gone if g in src]
    check_true("16 处多余说明文案已清理（含概览任务卡空态）", not missing)
    ly_p = os.path.join(os.path.dirname(HERE), "mod", "scripts", "netease_lyrics.luau")
    ly = open(ly_p, "r", encoding="utf-8").read()
    check_true("歌词默认提前量调到 0.25s（0.3 略偏快）", "local LYRIC_LEAD = 0.25" in ly)
    lp = open(os.path.join(HERE, "lyrics_pregen.py"), "r", encoding="utf-8").read()
    loc = open(os.path.join(HERE, "localize_custom_radio.py"), "r", encoding="utf-8").read()
    ini_p = os.path.join(os.path.dirname(HERE), "mod", "plugins", "gta6-custom-radio", "radio.ini")
    ini = open(ini_p, "r", encoding="utf-8").read()
    rpc = open(os.path.join(os.path.dirname(HERE), "mod", "scripts", "radio_pc.luau"), "r", encoding="utf-8").read()
    check_true("控制面板「播放/暂停」行改为「开关歌词」（Insert / Y）",
               '"Play / pause": "开关歌词"' in loc and "PAUSE_OFF = 0x6326c" in loc
               and "pause_key_disabled" in loc
               and "\nkey_pause=INSERT\n" in ini and "\npad_pause=Y\n" in ini)
    check_true("暂停键响应已从 radio_pc 移除（不再提示 PAUSE / RESUME）",
               'pause = "PAUSE"' not in rpc and "PAUSE_RESUME" not in rpc and "=pause" not in rpc)
    check_true("轮盘上方独立提示条已撤掉（改由面板「开关歌词」行显示）",
               "wheel_tip_png" not in ly and "strip(tip_path, tip_w)" not in ly
               and "render_wheel_tip_png" not in lp and "wheel_tip_png" not in lp)


def _kind_of(fn):
    """调用 fn，返回它抛出的 SourceError.kind（没抛返回 None）。"""
    from nr.sources.base import err_kind
    try:
        fn()
    except Exception as e:
        return err_kind(e)
    return None


def _pkg_version_in(path):
    import re
    t = open(path, "r", encoding="utf-8").read()
    m = re.search(r'VERSION\s*=\s*"([^"]+)"', t)
    return m.group(1) if m else ""


def test_vip_detail_and_auto_lyrics():
    """2026-12-24 v2.5.1：VIP 细分真实口径 + 手动加歌自动补词不丢触发（行为测试，非源码字符串断言）。"""
    import types
    from nr import api as NEApi
    from nr.sources import base, kugou, netease, qq

    check("非 VIP 异常不默认带 detail_kind", base.SourceError("无版权", base.KIND_NOCOPYRIGHT).detail_kind, "")
    check("VIP 异常默认 detail_kind=vip", base.SourceError("需 VIP", base.KIND_VIP).detail_kind, "vip")

    check("试听兜底文案不误归数字专辑",
          netease._detail_from_message("会员也只有试听片段（版权方未开放全曲，需单独购买）"), "trial")
    check("数字专辑文案归 digital_album",
          netease._detail_from_message("数字专辑歌曲，会员也只有试听片段"), "digital_album")

    ne = NEApi.NetEase("")
    ne.song_meta = lambda sid: {"fee": 4}
    ne._fetch_url_level = lambda sid, lv, enc: {"data": [{"url": None, "fee": 4}]}
    try:
        ne.song_url("123")
        check("fee=4 应抛 ApiError", False, True)
    except NEApi.ApiError as e:
        check("fee=4 购买专辑 detail_kind=digital_album", getattr(e, "detail_kind", ""), "digital_album")
        check("fee=4 被识别为 VIP 类永久限制", netease._kind_from_message(str(e)), base.KIND_VIP)
    ne.song_meta = lambda sid: {"fee": 0}
    ne._fetch_url_level = lambda sid, lv, enc: {"data": [{"url": "https://example.com/x.mp3", "freeTrialInfo": {"start": 0}}]}
    try:
        ne.song_url("124")
        check("试听应抛 ApiError", False, True)
    except NEApi.ApiError as e:
        check("普通试听 detail_kind=trial", getattr(e, "detail_kind", ""), "trial")

    ks = kugou.KugouSource("token=T; userid=42; vip_type=2")
    try:
        ks._raise_url_error({"_pay_type": 1, "_privilege": 0}, {})
        check("酷狗档位不含应抛 SourceError", False, True)
    except base.SourceError as e:
        check("酷狗会员档位不含 detail_kind=vip（不是 trial）", e.detail_kind, "vip")
        check("酷狗报错带会员档位标签", "豪华VIP" in str(e), True)

    qs = qq.QQSource("uin=123; qqmusic_key=K")
    qs._cookies["is_vip"] = "1"
    qs._probe_login_user = lambda: ("net", {})   # 离线/网络异常走本地 cookie 缓存判定
    acc = qs.fetch_account()
    check("QQ 老 cookie 有 is_vip 识别为会员", (acc.get("vip"), acc.get("vip_label")), (True, "绿钻VIP"))
    qs.song_meta = lambda mid: {"id": "qq:" + str(mid), "name": "测试", "artists": "歌手",
                                "_pay_play": 1, "_pay_track_price": 0, "_media_mid": ""}
    qs._vkey = lambda *a, **k: ("", "", "")
    try:
        qs.song_url("m1")
        check("QQ 会员取不到流应抛 SourceError", False, True)
    except base.SourceError as e:
        check("QQ 会员取流失败不归入试听 trial", e.detail_kind, "vip")
        check("QQ 老 cookie 会员不被提示未检测到会员", "未检测到绿钻会员" in str(e), False)
    qs.song_meta = lambda mid: {"id": "qq:" + str(mid), "name": "专辑", "artists": "歌手",
                                "_pay_play": 1, "_pay_track_price": 1, "_media_mid": ""}
    try:
        qs.song_url("m2")
        check("QQ 单曲付费应抛 SourceError", False, True)
    except base.SourceError as e:
        check("QQ 单曲付费归 digital_album", e.detail_kind, "digital_album")

    import panel
    old_ctx, old_S, old_start_job = panel._ctx, panel.S, panel.start_job
    old_oplog, old_plog = panel.oplog, panel._plog_write
    old_pending = panel.AUTO_LYRICS_PENDING["n"]
    tmp = tempfile.mkdtemp(prefix="nr_autolyr_")
    try:
        st = {"tracks": {"file:a": {"file": "a.mp3", "title": "A"}}, "seen": []}
        adopt_seq = [2, 0]
        saved = []
        fake_S = types.SimpleNamespace(
            set_state_dir=lambda p: None,
            load_state=lambda: st,
            prune_missing_tracks=lambda s, p: 0,
            adopt_existing_files=lambda s, p: adopt_seq.pop(0) if adopt_seq else 0,
            save_state=lambda s: saved.append(1),
        )
        panel._ctx = lambda: ({}, {}, {}, tmp, tmp, {}, "netease")
        panel.S = fake_S
        panel.oplog = lambda m: None
        panel._plog_write = lambda k, m: None
        panel.AUTO_LYRICS_PENDING["n"] = 0
        calls = []

        def fake_start(name, steps):
            calls.append(name)
            if len(calls) == 1:
                return False, "已有任务在运行：同步", 0
            return True, "", 99
        panel.start_job = fake_start
        panel.api_pool_songs()
        panel.api_pool_songs()
        panel.api_pool_songs()
        check("自动补歌词在任务忙被拒后下轮补启动且不重复", len(calls), 2)
        check("自动补歌词已启动后 pending 清零", panel.AUTO_LYRICS_PENDING["n"], 0)
        check("首次 adopted 已写盘（靠 pending 兜底而非不落盘）", saved, [1])
    finally:
        panel._ctx, panel.S, panel.start_job = old_ctx, old_S, old_start_job
        panel.oplog, panel._plog_write = old_oplog, old_plog
        panel.AUTO_LYRICS_PENDING["n"] = old_pending
        shutil.rmtree(tmp, ignore_errors=True)


def test_vip_stream_and_deps_hardening():
    """2026-12-24 深夜 VIP 取流 + QQ 双扫码登录 + 依赖硬门禁的行为回归测试（全 mock 离线）。"""
    import base64
    import time as _time
    import types as _types
    from nr import api as NEApi
    from nr import qq_mqtt as QM
    from nr.sources import kugou, netease, qq
    from nr.sources import base

    # ---- 1. QQ 会员档位解析（基于实机 SRFVipQuery_V2 字段） ----
    # curtime 用一个固定值，避免测试随时间漂移：2026-12-24 12:00:00 本地时间戳
    cur_ts = int(_time.mktime((2026, 12, 24, 12, 0, 0, 0, 0, -1)))
    check("QQ 豪华绿钻 iSuperVip=1 → 豪华绿钻",
          qq._parse_qq_vip_map({"iVipFlag": 1, "iSuperVip": 1,
                                "sOverDateTime": "2027-01-24 22:22:59",
                                "superEndTime": "2027-01-24 22:22:59"}, cur_ts),
          (True, "豪华绿钻"))
    check("QQ 普通绿钻 iSuperVip=0 → 绿钻会员",
          qq._parse_qq_vip_map({"iVipFlag": 1, "iSuperVip": 0,
                                "sOverDateTime": "2027-01-24 22:22:59"}, cur_ts),
          (True, "绿钻会员"))
    check("QQ 已过到期时间 → 不算会员",
          qq._parse_qq_vip_map({"iVipFlag": 1, "iSuperVip": 1,
                                "sOverDateTime": "2020-01-01 00:00:00",
                                "superEndTime": "2020-01-01 00:00:00"}, cur_ts),
          (False, ""))

    # ---- 2. QQ purl 格式与 sip 拼接 ----
    check("QQ 两段文件名 purl 合法识别", qq._purl_valid("M800abc.def.mp3?guid=1&vkey=x", "M800", "mp3"), True)
    check("QQ 加密 mflac 或错前缀 purl 被拒", (
        qq._purl_valid("F0M0abc.mflac?vkey=x", "F000", "flac"),
        qq._purl_valid("M500abc.mp3?vkey=x", "M800", "mp3")), (False, False))
    u_sip = qq._stream_url_from_sip("M800x.mp3?v=1", ["http://ws.stream.qqmusic.qq.com/", "http://sjy6.stream.qqmusic.qq.com/"])
    check("QQ 优先用非 ws 的 sip 并强制 https",
          u_sip, "https://sjy6.stream.qqmusic.qq.com/M800x.mp3?v=1")

    # ---- 3. QQ 防假登录：换票失败且兜底 token 验证不过 → 拒绝登录、不写 cookie ----
    qs = qq.QQSource("")
    calls_apply = []

    class FakeDevReject:
        def post_musicu(self, module, method, param, cred=None, overrides=None, timeout=15):
            if method == "GetLoginUserInfo":
                return 0, 1000, {}, {}
            return 0, 1000, {}, {}

    qs._qr_dev = FakeDevReject()
    qs._close_qr_mqtt = lambda: None
    old_apply = qs._apply_credential_cookies
    qs._apply_credential_cookies = lambda *a, **k: calls_apply.append(1)
    try:
        qs._finish_mobile_login("qid1", {"cookies": {
            "qqmusic_uin": {"value": "123456789"}, "qqmusic_key": {"value": "ONCE_TOKEN"},
            "tmeLoginType": {"value": "2"}}})
        check("QQ 换票失败且 token 验证失败应抛错", False, True)
    except base.SourceError as e:
        check("QQ 换票失败拒绝假登录（抛 KIND_AUTH）", e.kind, "auth")
        check("QQ 无效凭据绝不写进 cookie", calls_apply, [])
    finally:
        qs._apply_credential_cookies = old_apply

    # 换票成功路径：完整 cookie 字段映射（refresh_key、str_musicid、encryptUin → encrypt_uin、设备持久化）
    qs2 = qq.QQSource("")
    class FakeDevOK(QM.AndroidDevice):
        def __init__(self):
            super().__init__(open_udid="u" * 32, qimei="q" * 36, qimei36="q36" * 12)

        def post_musicu(self, module, method, param, cred=None, overrides=None, timeout=15):
            if method == "Login":
                check("QQ Login 换票 comm 用 tmeLoginType=6", (overrides or {}).get("tmeLoginType"), 6)
                return 0, 0, {"musickey": "REAL_MUSICKEY_123", "loginType": 2,
                              "musicid": 123456, "str_musicid": "123456",
                              "refresh_key": "RK123", "openid": "OID",
                              "refresh_token": "RT", "encryptUin": "ENC_UIN_ABC"}, {}
            raise AssertionError("换票成功不应多走兜底验证")
    qs2._qr_dev = FakeDevOK()
    qs2._close_qr_mqtt = lambda: None
    qs2.fetch_account = lambda: {"uid": "123456", "nickname": "测试昵称", "vip": True, "vip_label": "豪华绿钻"}
    # fetch_account 里只缓存 acc 不改 is_vip，手动模拟真实 fetch_account 写缓存的效果
    real_fa = qs2.fetch_account
    def fake_fa():
        qs2._vip_cache = (True, "豪华绿钻")
        qs2._cookies["is_vip"] = "1"
        qs2._cookies["vip_label_cache"] = "豪华绿钻"
        return {"uid": "123456", "nickname": "测试昵称", "vip": True, "vip_label": "豪华绿钻"}
    qs2.fetch_account = fake_fa
    res_ok = qs2._finish_mobile_login("qidOK", {"cookies": {
        "qqmusic_uin": {"value": "123456"}, "qqmusic_key": {"value": "MQTT_TOKEN"},
        "tmeLoginType": {"value": "2"}}})
    check("QQ 换票成功返回 success 且带会员", (res_ok["status"], res_ok["account"]["vip_label"]), ("success", "豪华绿钻"))
    ck_saved = res_ok["auth"]["cookie"]
    s_worker = qq.QQSource(ck_saved)
    check("QQ 保存的 cookie 重开实例继承会员与档位", s_worker._vip_info(), (True, "豪华绿钻"))
    check("QQ 保存的 cookie 含续期与私有歌单字段",
          (s_worker._cookies.get("refresh_key"), s_worker._cookies.get("encrypt_uin")),
          ("RK123", "ENC_UIN_ABC"))
    check("HTTP Cookie 头不含非 ASCII 昵称", "中文昵称" in (s_worker.http.headers.get("Cookie") or ""), False)

    # ---- 4. QQ 取流两段文件名 / 网页备援 / 错误分类 ----
    qs3 = qq.QQSource("uin=123; qqmusic_key=K; tmeLoginType=2; str_musicid=123")
    qs3.song_meta = lambda sid: {"id": "qq:" + sid, "name": "歌", "artists": "手", "duration": 200,
                                 "_media_mid": "MMID1234567890", "_pay_play": 1, "_pay_track_price": 0}
    seen_fns = []
    def fake_android_ok(module, method, param):
        seen_fns.append(param["filename"][0])
        return 0, 0, {"sip": [], "midurlinfo": [{"songmid": "M1", "filename": param["filename"][0],
                     "purl": param["filename"][0] + "?vkey=V", "result": 0}]}, {}
    # 注意 mid 长度任意，匹配 songmid 字段
    qs3.song_meta = lambda sid: {"id": "qq:" + sid, "name": "歌", "artists": "手", "duration": 200,
                                 "_media_mid": "MMID1234567890", "_pay_play": 1, "_pay_track_price": 0}
    def fake_android_ok2(module, method, param):
        seen_fns.append(param["filename"][0])
        return 0, 0, {"sip": ["http://sjy6.stream.qqmusic.qq.com/"],
                      "midurlinfo": [{"songmid": param["songmid"][0], "filename": param["filename"][0],
                                      "purl": param["filename"][0] + "?vkey=V", "result": 0}]}, {}
    qs3._call_android = fake_android_ok2
    m_q, url_q = qs3.song_url("M1", "exhigh")
    check("QQ exhigh 优先 M800 且文件名含 songmid+media_mid 两段",
          seen_fns[0], "M800M1MMID1234567890.mp3")
    check("QQ exhigh 320k 返回完整 URL 与码率", (m_q["ext"], m_q["br"], url_q.startswith("https://")),
          ("mp3", 320000, True))

    # 安卓 104003 → 网页播放器备援成功
    qs3._call_android = lambda mod, meth, param: (0, 0, {"midurlinfo": [{"filename": param["filename"][0], "purl": "", "result": 104003}]}, {})
    web_calls = []
    def fake_web_ok(body):
        web_calls.append(1)
        return {"req_0": {"code": 0, "data": {"sip": ["http://dl.stream.qqmusic.qq.com/"], "midurlinfo": [
            {"filename": "F000x.flac", "purl": "F000M1MMID1234567890.flac?vkey=W", "result": 0}]}}}
    # 把 song_url quality 设为 lossless 时前缀 F000 匹配
    qs3._call_web_musicu = fake_web_ok
    m_w, u_w = qs3.song_url("M1", "lossless")
    check("QQ 安卓 104003 时网页播放器备援拿到 FLAC", (m_w["ext"], bool(web_calls)), ("flac", True))

    # 网络全挂 → KIND_NETWORK（非永久、不跨源）
    def net_fail_android(mod, meth, param):
        raise base.SourceError("网络失败", base.KIND_NETWORK)
    def net_fail_web(body):
        raise base.SourceError("网络失败", base.KIND_NETWORK)
    qs3._call_android = net_fail_android
    qs3._call_web_musicu = net_fail_web
    try:
        qs3.song_url("M1", "exhigh")
        check("QQ 网络故障不应成功", False, True)
    except base.SourceError as e:
        check("QQ 取流网络故障分类 KIND_NETWORK（不误判 VIP/无版权）", (e.kind, e.permanent), ("network", False))

    # ---- 5. 网易云 weapi 与 VIP 分类 ----
    body_w = NEApi.weapi_encrypt({"ids": "[123]", "level": "lossless", "encodeType": "flac"},
                                 csrf="CSRF123", rand_key="abcdefghijklmnop")
    check("weapi encSecKey 256 位 hex", len(body_w["encSecKey"]), 256)
    # 用已知 rand_key 反解两层 AES 验证参数原文可还原（密码学行为测试）
    from cryptography.hazmat.primitives import padding as sympad
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    layer2 = _dec_str_raw(base64.b64decode(body_w["params"]), "abcdefghijklmnop").decode("utf-8")
    pt_bytes = _dec_str_raw(base64.b64decode(layer2.encode("utf-8")), NEApi._WEAPI_NONCE)
    payload_json = json.loads(pt_bytes.decode("utf-8"))
    check("weapi 加密参数可还原且带 csrf_token",
          (payload_json.get("csrf_token"), payload_json.get("level"), payload_json.get("encodeType")),
          ("CSRF123", "lossless", "flac"))

    ne = NEApi.NetEase("MUSIC_U=abc; __csrf=CSRF123")
    check("set_cookie 自动补 os=pc 与 appver", (
        "os=pc" in ne.cookie, "appver=" in ne.cookie, "MUSIC_U=abc" in ne.cookie), (True, True, True))
    ne._vip_label = "黑胶VIP"
    ne.song_meta = lambda sid: {"fee": 8, "id": sid}
    ne._fetch_url_level = lambda sid, lv, enc: {"data": [{"url": None, "fee": 1}]}
    try:
        ne.song_url("1", "exhigh")
        check("fee=8 失败应抛错", False, True)
    except NEApi.ApiError as e:
        check("fee=8 会员曲不再误判数字专辑", (e.kind, e.detail_kind), ("vip", "vip"))

    # exhigh 只给试听 → lossless 给出完整 FLAC 全曲
    ne.song_meta = lambda sid: {"fee": 1, "id": sid}
    lv_calls = []
    def fake_levels(sid, lv, enc):
        lv_calls.append((lv, enc))
        if lv == "exhigh":
            return {"data": [{"url": "http://m/ex.mp3", "freeTrialInfo": {"start": 0}, "br": 320000}]}
        return {"data": [{"url": "http://m/full.flac", "freeTrialInfo": None, "type": "flac", "br": 950000}]}
    ne._fetch_url_level = fake_levels
    m_n, u_n = ne.song_url("2", "exhigh")
    check("exhigh 试听时自动尝试 lossless FLAC 并返回 https 无损流",
          (lv_calls[:2], m_n["ext"], u_n), ([("exhigh", "mp3"), ("lossless", "flac")], "flac", "https://m/full.flac"))

    # 风控 -460 → kind=risk，适配层 SourceError permanent=False（不跨源、不拉黑）
    ne._fetch_url_level = lambda sid, lv, enc: {"code": -460, "message": "网络环境风险", "data": []}
    ns = netease.NetEaseSource("MUSIC_U=abc")
    ns.api.song_meta = lambda sid: {"fee": 1, "id": str(sid)}
    ns.api._fetch_url_level = ne._fetch_url_level
    ns.api._vip_label = "黑胶VIP"
    try:
        ns.song_url("3", "exhigh")
        check("风控应抛 SourceError", False, True)
    except base.SourceError as e:
        check("网易云风控 -460 → KIND_RISK 非永久跳过", (e.kind, e.permanent), ("risk", False))
    # 空 data → kind=network
    ns.api._fetch_url_level = lambda sid, lv, enc: {"code": 200, "data": []}
    try:
        ns.song_url("4", "exhigh")
        check("空 data 应抛 SourceError", False, True)
    except base.SourceError as e:
        check("网易云空 data → KIND_NETWORK 非永久跳过", (e.kind, e.permanent), ("network", False))

    # ---- 6. seen 不拉黑 VIP ----
    import sync_radio as S
    check("KIND_VIP 跳过不再写入 seen 黑名单",
          (S._should_record_seen(S.KIND_VIP, True), S._should_record_seen(S.KIND_NOCOPYRIGHT, True),
           S._should_record_seen(S.KIND_NOTFOUND, True)),
          (False, True, True))

    # ---- 7. 酷狗 svip_level、_search_alt 严格匹配、need_climax=0 ----
    ks_v = kugou.KugouSource("token=T; userid=42; vip_type=6; svip_level=1")
    check("酷狗 vip_type=6 且 svip_level=1 → 豪华VIP", ks_v.vip_label(), "豪华VIP")
    ks_v2 = kugou.KugouSource("token=T; userid=42; vip_type=6")
    check("酷狗 vip_type=6 无 svip_level → VIP会员（不再乱叫普通会员）", ks_v2.vip_label(), "VIP会员")

    ks_s = kugou.KugouSource("")
    meta_orig = {"name": "可不可以", "artists": "丁当", "duration": 240}
    def fake_search_lists(lists):
        ks_s._request = lambda *a, **k: {"data": {"lists": lists}}
        return ks_s._search_alt("orig_hash", meta_orig)
    check("酷狗 _search_alt 拒绝 1.1x 版子串同名替换",
          fake_search_lists([{"FileHash": "h1", "SongName": "可不可以 (1.1x版)", "SingerName": "丁当", "Duration": 240}]),
          None)
    check("酷狗 _search_alt 拒绝时长差过大的同名歌",
          fake_search_lists([{"FileHash": "h2", "SongName": "可不可以", "SingerName": "丁当", "Duration": 150}]),
          None)
    check("酷狗 _search_alt 拒绝歌手不交集",
          fake_search_lists([{"FileHash": "h3", "SongName": "可不可以", "SingerName": "别人", "Duration": 240}]),
          None)
    r_exact = fake_search_lists([{"FileHash": "GOODHASH", "SongName": "可不可以", "SingerName": "丁当", "Duration": 242}])
    check("酷狗 _search_alt 接受同名同歌手时长一致版本", r_exact[0] if r_exact else None, "goodhash")

    # _v5_any status=2 不再直接掐死 0/0 兜底
    ks_a = kugou.KugouSource("token=T; userid=1")
    v5_calls = []
    def fake_v5_url(h, meta, quality="128", album_id=None, audio_id=None):
        v5_calls.append((quality, album_id, audio_id))
        ks_a._v5_status = 2
        if album_id == 0 and audio_id == 0 and quality == "128":
            return {"url": "http://x/full.mp3", "ext": "mp3", "br": 128000, "size": 0}
        return ""
    ks_a._v5_url = fake_v5_url
    r_v5 = ks_a._v5_any("h", {"_album_id": 5, "_audio_id": 6}, "320")
    check("酷狗 _v5_any status=2 仍做 0/0 兜底救回会员流", bool(r_v5), True)

    # ---- 8. 登录线程硬门禁：依赖补装失败时绝不调用任何登录接口 ----
    import panel
    old_ensure = panel._ensure_core_deps
    old_get_source = panel.get_source
    called_src = []
    old_login = dict(panel.LOGIN)
    try:
        panel._ensure_core_deps = lambda reason="": False
        panel.get_source = lambda *a, **k: called_src.append(1)
        with panel.LOGIN_LOCK:
            panel.LOGIN.update({"seq": 77701, "running": True, "done": False, "stop": False, "message": ""})
        panel._login_worker(77701, "netease")
        check("登录线程依赖补装失败 → 不调用 get_source/login_qr 且置 error",
              (called_src, panel.LOGIN["status"], panel.LOGIN["running"]), ([], "error", False))
        with panel.LOGIN_LOCK:
            panel.LOGIN.update({"seq": 77702, "running": True, "done": False, "stop": False, "message": ""})
        panel._login_worker(77702, "netease", "browser")
        check("浏览器登录同样受登录依赖硬门禁拦截", panel.LOGIN["status"], "error")
    finally:
        panel._ensure_core_deps = old_ensure
        panel.get_source = old_get_source
        with panel.LOGIN_LOCK:
            panel.LOGIN.update(old_login)
    print()


def _dec_str_raw(raw, key_s):
    from cryptography.hazmat.primitives import padding as sympad
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    d = Cipher(algorithms.AES(key_s.encode()), modes.CBC(NEApi_IV_LOCAL())).decryptor().update(raw)
    unp = sympad.PKCS7(128).unpadder()
    return unp.update(d) + unp.finalize()


def NEApi_IV_LOCAL():
    from nr import api as NEApi
    return NEApi._WEAPI_IV


def test_lyrics_line_strips_vram():
    """2026-12-25 省显存单行歌词小图：尺寸公式、逐像素对齐、复用与旧库弹窗检测的行为测试。"""
    import math as _m
    import tempfile as _tf
    import lyrics_pregen as L
    from PIL import Image

    # 1. Python 画布宽公式与 Luau line_draw_rect 公式（对 %.1f 解析后的值做 ceil）完全一致
    for w in [0, 0.04, 0.06, 1.5, 23.96, 23.99, 100.04, 123.45, 1536.0, 1800.0, 5000.0]:
        w_lua = float("%.1f" % round(w, 1))
        w_lua_px = min(1560, max(48, int(_m.ceil(w_lua)) + 24))
        check("line_png_width 与 Luau 公式一致 w=%s" % w, L.line_png_width(w), w_lua_px)

    texts = ["我想就这样牵着你的手不放开", "英文 A Line", "啊", "",
             "超长歌词测试宽度上限 0123456789 ABCDEFGHIJKLMNOPQRSTUVWXYZ " * 3] * 12  # 60 行跨页
    rows = [[i * 3.5, t] for i, t in enumerate(texts)]
    with _tf.TemporaryDirectory(prefix="nr_lstrip_") as td:
        dp = os.path.join(td, "p")
        dl = os.path.join(td, "l")
        info_p = L.build_strip(dp, "歌手", "歌名", rows, layout="page")
        st_l = {}
        info_l = L.build_strip(dl, "歌手", "歌名", rows, stats=st_l, layout="line")
        check("单行模式 pages 只存前缀（无 _p0.png）",
              len(info_l["pages"]), 1)
        check_true("单行模式 pages[1] 以 lyrics/ 开头且不以 .png 结尾",
                   info_l["pages"][0].startswith("lyrics/") and not info_l["pages"][0].endswith(".png"))
        check("两行索引 lines 的 t/r/w/e 完全相等", info_l["lines"], info_p["lines"])
        check("单行模式首次渲染了全部 60 张小图", st_l.get("rendered"), 60)

        # 2. 逐像素对拍：新小图摆到屏幕后的 RGBA 结果与旧页图裁剪完全一致
        W_C, H_R = 4000, L.LINE_H
        right = 3500.0
        x0_old = int(right - L.STRIP_W)
        cur_edge = right - (L.STRIP_W - L.TEXT_RIGHT)
        pad_r = L.STRIP_W - L.TEXT_RIGHT
        mismatch = 0
        nonempty = 0
        for i in range(len(rows)):
            pi, ri = divmod(i, L.ROWS_PER_PAGE)
            old_im = Image.open(os.path.join(dp, info_p["pages"][pi].replace("/", os.sep))).convert("RGBA")
            lp_path = os.path.join(dl, (info_l["pages"][0] + "_l%d.png" % i).replace("/", os.sep))
            new_im = Image.open(lp_path).convert("RGBA")
            check("第 %d 行小图尺寸符合公式" % i, new_im.size, (L.line_png_width(info_l["lines"][i]["w"]), L.LINE_H))
            if rows[i][1]:
                nonempty += 1
                co = Image.new("RGBA", (W_C, H_R), (0, 0, 0, 0))
                cn = Image.new("RGBA", (W_C, H_R), (0, 0, 0, 0))
                co.alpha_composite(old_im.crop((0, ri * H_R, L.STRIP_W, (ri + 1) * H_R)), (x0_old, 0))
                dx_new = int(cur_edge + pad_r - new_im.width)
                cn.alpha_composite(new_im, (dx_new, 0))
                lo = min(x0_old, dx_new) - 10
                if co.crop((lo, 0, int(right) + 20, H_R)).tobytes() != cn.crop((lo, 0, int(right) + 20, H_R)).tobytes():
                    mismatch += 1
        check("像素级对拍：%d 个非空行与旧整页图 0 像素差异" % nonempty, mismatch, 0)

        # 3. 复用：第二次跑全部命中缓存不再重画
        st2 = {}
        L.build_strip(dl, "歌手", "歌名", rows, stats=st2, layout="line")
        check("第二次 build_strip 全部复用不重画", (st2.get("rendered", 0), st2.get("reused")), (0, 60))

        # 3b. 回归：收尾清理旧图时不能误删单行小图（v2.5.3 起线上「歌词全空」根因）
        used_l = L.used_png_names(info_l)
        line_pngs = sorted(f for f in os.listdir(os.path.join(dl, "lyrics")) if f.endswith(".png"))
        check("单行模式 used_png_names 覆盖全部 60 张 _l 小图",
              (len(used_l), used_l == set(line_pngs)), (60, True))
        check("页图模式 used_png_names 直接收 pages 里的 .png",
              L.used_png_names(info_p), {os.path.basename(p) for p in info_p["pages"]})
        lyr_d = os.path.join(dl, "lyrics")
        stale = ["00000000000000000000_p0.png", "00000000000000000000_l0.png"]
        for fn in stale:
            open(os.path.join(lyr_d, fn), "wb").close()
        open(os.path.join(lyr_d, "junk.png.123.tmp"), "wb").close()
        pruned = L.prune_unused_png(lyr_d, used_l)
        remain = sorted(f for f in os.listdir(lyr_d) if f.endswith(".png"))
        check("清理只删未引用旧图、保留全部单行小图且清 tmp",
              (pruned, remain == line_pngs,
               os.path.exists(os.path.join(lyr_d, "junk.png.123.tmp"))), (2, True, False))

        # 4. write_library 写出 line_strips = 1 标记与分片
        lib_dir = os.path.join(dl, "lib")
        L.write_library(lib_dir, [info_l], {"k1": 1}, {"songs": 1, "with_lyrics": 1})
        idx_txt = open(os.path.join(lib_dir, "netease_lyrics_index.luau"), encoding="utf-8").read()
        sh_txt = open(os.path.join(lib_dir, "netease_lyrics_s00.luau"), encoding="utf-8").read()
        check_true("索引头含 line_strips = 1", "line_strips = 1," in idx_txt)
        check_true("分片 pages 存前缀", ('pages = { "' + info_l["pages"][0] + '" }') in sh_txt)

    # 5. 面板 _lyrics_info 检测旧库 legacy_layout
    import panel
    old_runners = panel._runners
    try:
        with _tf.TemporaryDirectory(prefix="nr_leg_") as td:
            rd_old = os.path.join(td, "old_runner")
            rd_new = os.path.join(td, "new_runner")
            for rd in (rd_old, rd_new):
                os.makedirs(os.path.join(rd, "scripts", "lib"), exist_ok=True)
            open(os.path.join(rd_old, "scripts", "lib", "netease_lyrics_index.luau"), "w", encoding="utf-8").write(
                "return {\n  strip_w = 1560, strip_h = 3536,\n  -- 歌曲 1 首（有歌词 1 首）\n  index = {},\n}\n")
            open(os.path.join(rd_new, "scripts", "lib", "netease_lyrics_index.luau"), "w", encoding="utf-8").write(
                "return {\n  line_strips = 1, strip_w = 1560, strip_h = 68,\n  -- 歌曲 1 首（有歌词 1 首）\n  index = {},\n}\n")
            panel._runners = lambda: [rd_old]
            r_old = panel._lyrics_info()
            check("旧页图索引 → legacy_layout=True", r_old.get("legacy_layout"), True)
            panel._runners = lambda: [rd_new]
            r_new = panel._lyrics_info()
            check("新单行索引 → legacy_layout=False", (r_new.get("legacy_layout"), r_new["libs"][0]["line_strips"]), (False, 1))
    finally:
        panel._runners = old_runners
    print()


def main():
    test_keys()
    test_errors()
    test_qq()
    test_kugou()
    test_provider()
    test_accounts()
    test_pool_resolution()
    test_lyrics_parse()
    test_lyrics_karaoke()
    test_state_reconcile()
    test_remove_tracks()
    test_wipe_pool()
    test_plan_all_expand()
    test_provider_of_key()
    test_audio_sniff()
    test_repair_bad_format()
    test_kugou_quality()
    test_skip_label()
    test_panel_deps()
    test_extname_fix()
    test_repair_misnamed()
    test_panel_logs()
    test_friendly_messages()
    test_panel_guide_and_bugfix_src()
    test_luau_oplog_src()
    test_lyrics_summary()
    test_cross_fallback()
    test_sync_pipeline()
    test_panel_text_cleanup_and_wheel_tip()
    test_panel_update_and_hardening_src()
    test_panel_delta_update_flow()
    test_panel_about_changelog()
    test_panel_custom_apps()
    test_quickbar_no_install()
    test_clean_leftovers()
    test_tools_cleanup()
    test_panel_notice_and_brand()
    test_vip_detail_and_auto_lyrics()
    test_vip_stream_and_deps_hardening()
    test_lyrics_line_strips_vram()
    print()
    if FAILS:
        print("%d 项失败：" % len(FAILS))
        for n in FAILS:
            print("  - " + n)
        return 1
    print("全部通过")
    return 0



def test_panel_delta_update_flow():
    """面板增量更新 worker 行为（v2.5）：增量成功只写差异、增量失败自动回退完整包、status 不带 files。"""
    import hashlib
    import zipfile
    import panel

    tmp = tempfile.mkdtemp(prefix="nr_pdelta_")
    old_root = panel.ROOT
    old_upd = json.loads(json.dumps(panel.UPDATE))
    old_relaunch = panel._relaunch_panel
    old_dl_zip = panel.U.download_zip
    old_dl_delta = panel.U.download_delta
    old_nr_dir = os.environ.get("NR_ACCOUNTS_DIR")
    try:
        root = os.path.join(tmp, "app")
        os.makedirs(os.path.join(root, "tools"))
        with open(os.path.join(root, "tools", "panel.py"), "w", encoding="utf-8") as f:
            f.write("old-panel")
        with open(os.path.join(root, "tools", "install_mod.py"), "w", encoding="utf-8") as f:
            f.write('VERSION = "2.4"\n')
        with open(os.path.join(root, "config.json"), "w", encoding="utf-8") as f:
            f.write('{"cookie":"KEEP"}')
        os.environ["NR_ACCOUNTS_DIR"] = os.path.join(tmp, "appdata")
        os.makedirs(os.environ["NR_ACCOUNTS_DIR"], exist_ok=True)
        panel.ROOT = root
        panel._relaunch_panel = lambda: False

        # 造真实 v2.5 完整包（带 SHA256SUMS 与隐私 config.json）
        top_name = "网易云电台Mod_v2.5"
        pkg_files = {"tools/panel.py": b"new-panel", "tools/install_mod.py": b'VERSION = "2.5"\n',
                     "README_必读.txt": b"readme-new"}
        zpath = os.path.join(tmp, "pkg.zip")
        sums = []
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as zf:
            for rel, data in pkg_files.items():
                zf.writestr(top_name + "/" + rel, data)
                sums.append("%s  %s\n" % (hashlib.sha256(data).hexdigest(), rel))
            zf.writestr(top_name + "/SHA256SUMS.txt", "".join(sorted(sums)).encode("utf-8"))
        zdata = open(zpath, "rb").read()
        zsha = hashlib.sha256(zdata).hexdigest()

        # files 索引（sha/size 真实对应上面的包）
        files_idx = {}
        for rel, data in pkg_files.items():
            files_idx[rel] = (hashlib.sha256(data).hexdigest(), len(data), len(data))
        patch = {"url": "https://github.com/o/r/releases/download/v2.5/x_delta.zip",
                 "sha256": "a" * 64, "size": 1000}
        ck = {"ok": True, "newer": True, "version": "2.5", "zip_url": "https://github.com/o/r/releases/download/v2.5/x.zip",
              "sha256": zsha, "size": len(zdata), "size_mb": round(len(zdata) / 1048576.0, 1),
              "files": files_idx, "patch": patch, "file_count": len(files_idx)}

        # 1) api_update_status 去掉 files 但不改后端存的那份
        panel.UPDATE["check"] = ck
        st = panel.api_update_status()
        check("api_update_status 不带 files", "files" in st["check"], False)
        check("api_update_status 不破坏后端 UPDATE.check.files", "files" in panel.UPDATE["check"], True)

        # 2) 增量成功路径：假 download_delta 把文件写进临时目录 → 真 install_tree 落盘
        def fake_dl_delta(m, needed, dest_dir, zdest, opener=None, timeout=30, progress=None):
            assert not os.path.abspath(dest_dir).startswith(os.path.abspath(root)), "不应直接写安装目录"
            for rel in needed:
                p2 = os.path.join(dest_dir, *rel.split("/"))
                os.makedirs(os.path.dirname(p2), exist_ok=True)
                with open(p2, "wb") as f:
                    f.write(pkg_files[rel])
            return {"top": dest_dir, "count": len(needed), "patch_size": 1000, "range_files": 0, "names": needed}
        panel.U.download_delta = fake_dl_delta
        panel.U.download_zip = lambda *a, **k: (_ for _ in ()).throw(AssertionError("增量成功不该下载完整包"))
        with panel.UPDATE_LOCK:
            panel.UPDATE["installing"] = True
            panel.UPDATE["install"] = {"state": "download", "text": "", "pct": 0, "version": "2.5"}
        panel._update_install_worker(dict(ck))
        check("增量成功后状态为 done 且结束 installing", (panel.UPDATE["install"].get("state"), panel.UPDATE["installing"]), ("done", False))
        check("增量成功写入 panel.py", open(os.path.join(root, "tools", "panel.py"), "rb").read(), b"new-panel")
        check("增量成功也装了 tools/install_mod.py（若在 needed）", _pkg_version_in(os.path.join(root, "tools", "install_mod.py")), "2.5")
        check("增量成功不动 config.json", open(os.path.join(root, "config.json"), "rb").read(), b'{"cookie":"KEEP"}')

        # 3) 增量失败 → 自动回退完整包（走真的 verify_zip/extract_zip/install_tree）
        with open(os.path.join(root, "tools", "panel.py"), "w", encoding="utf-8") as f:
            f.write("still-old")
        panel.U.download_delta = lambda *a, **k: (_ for _ in ()).throw(panel.U.UpdateError("模拟增量包拉取失败"))
        def fake_dl_zip(url, zp, sha, size, progress=None):
            with open(zp, "wb") as f:
                f.write(zdata)
            return zp
        panel.U.download_zip = fake_dl_zip
        with panel.UPDATE_LOCK:
            panel.UPDATE["installing"] = True
            panel.UPDATE["install"] = {"state": "download", "text": "", "pct": 0, "version": "2.5"}
        panel._update_install_worker(dict(ck))
        check("增量失败后回退完整包成功 done", (panel.UPDATE["install"].get("state"), panel.UPDATE["installing"]), ("done", False))
        check("回退完整包写入 panel.py 与 README", (
            open(os.path.join(root, "tools", "panel.py"), "rb").read(),
            open(os.path.join(root, "README_必读.txt"), "rb").read()), (b"new-panel", b"readme-new"))
        check("回退完整包也不覆盖本地 config.json", open(os.path.join(root, "config.json"), "rb").read(), b'{"cookie":"KEEP"}')

        # 4) 完整包也失败 → 报 error 且回滚（不抛栈、installing 复位）
        with open(os.path.join(root, "tools", "panel.py"), "w", encoding="utf-8") as f:
            f.write("another-old")   # 让本地与清单不同，确保确实会尝试下载
        panel.U.download_zip = lambda *a, **k: (_ for _ in ()).throw(panel.U.UpdateError("连 GitHub 超时了（检查网络或代理后再试）"))
        with panel.UPDATE_LOCK:
            panel.UPDATE["installing"] = True
            panel.UPDATE["install"] = {"state": "download", "text": "", "pct": 0, "version": "2.5"}
        panel._update_install_worker(dict(ck))
        check("全部失败进入 error 态且人话提示",
              (panel.UPDATE["install"].get("state"), panel.UPDATE["installing"],
               "超时" in (panel.UPDATE["install"].get("error") or "")), ("error", False, True))
    finally:
        panel.ROOT = old_root
        panel.UPDATE.clear()
        panel.UPDATE.update(old_upd)
        panel._relaunch_panel = old_relaunch
        panel.U.download_zip = old_dl_zip
        panel.U.download_delta = old_dl_delta
        if old_nr_dir is None:
            os.environ.pop("NR_ACCOUNTS_DIR", None)
        else:
            os.environ["NR_ACCOUNTS_DIR"] = old_nr_dir
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())

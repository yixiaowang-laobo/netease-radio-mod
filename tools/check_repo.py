# -*- coding: utf-8 -*-
"""仓库自检：把「docs/AGENTS.md 里的硬规则」变成能自动跑的检查。

本地随时可以跑，CI 也在跑同一份（.github/workflows/ci.yml）——
不要在 yml 里重写一套逻辑，两套必然漂移。

检查项（对应 docs/AGENTS.md 的哪条铁律都标了）：
  1. SHA256SUMS.txt 是否最新 ......... 铁律 6（改文件必须重算）
  2. 所有 .py 语法可编译 ............. 收工自检
  3. .bat 编码规范 .................... 铁律 7（GBK + CRLF + chcp 936）
  4. 隐私文件没被强行入库 ............ 铁律 3
  5. 版本号六处一致 .................. docs/CONTRIBUTING.md §3
  6. 回归测试（tools/test_sources.py 等 test_*.py）... 收工自检

用法：
    python tools\\check_repo.py           # 全跑，有 FAIL 则退出码 1
    python tools\\check_repo.py --fast    # 跳过 SHA256SUMS 重算（只读检查）

注意：`--fast` 之外会真的重算 SHA256SUMS.txt（等于跑一次 make_sums.py），
所以它会改工作区文件 —— 这是故意的，CI 靠 `git diff` 判断是否过期。
"""
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _force_utf8_stdout():
    """强制 stdout/stderr 用 UTF-8。

    为什么必须这么做（2026-12-17 CI 挂过一次）：
      GitHub Actions 的 windows-latest 上，Python 重定向输出时的默认编码是
      **cp1252**（不是 GBK 也不是 UTF-8）。脚本一 print 中文就
      UnicodeEncodeError: 'charmap' codec can't encode characters ——
      检查本身全过了，却因为打印崩掉而报 build failure，极难看出原因。
    本地 Windows 是 GBK/cp936 通常不炸，所以这个问题只在 CI 暴露。
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


_force_utf8_stdout()

# 隐私文件：出现在 git 索引里就是事故（.example 模板除外）
# ⚠ 比较时用 basename.lstrip('.') —— 实际状态文件叫 .radio_state.json（带点）。
PRIVATE_NAMES = {
    "config.json", "accounts.json", "runner_paths.json", "sync_state.json",
    "lyrics_cache.json", "sync_radio.log", "launcher_path.txt",
    "radio_state.json", "radio_prefs.json", "panel_ui.json",
}

results = []   # (ok, 检查名, 详情)


def record(ok, name, detail=""):
    results.append((ok, name, detail))


def git(*args):
    r = subprocess.run(["git", "-c", "core.quotepath=false"] + list(args),
                       cwd=ROOT, capture_output=True)
    return r.stdout.decode("utf-8", "replace")


def tracked_files():
    out = git("ls-files", "-z")
    return [p for p in out.split("\0") if p.strip()]


def source_files():
    """已入库 + 未跟踪但未被 .gitignore 忽略的文件。

    为什么要并上未跟踪的：本地新建一个 .bat 还没 `git add` 时，
    只查 `ls-files` 会静默放过 —— 那正是最需要拦住的时刻。
    （`--exclude-standard` 会把 .gitignore 里的隐私文件排除在外，安全。）
    """
    names = set(tracked_files())
    out = git("ls-files", "--others", "--exclude-standard", "-z")
    names |= {p for p in out.split("\0") if p.strip()}
    return sorted(names)


# ---- 1. SHA256SUMS 是否最新 ----
def check_sums(run_recalc):
    if not run_recalc:
        record(True, "SHA256SUMS 最新", "已跳过（--fast）")
        return
    before = ""
    sums = os.path.join(ROOT, "SHA256SUMS.txt")
    if os.path.isfile(sums):
        with open(sums, "rb") as f:
            before = f.read()
    r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "make_sums.py")],
                       cwd=ROOT, capture_output=True)
    if r.returncode != 0:
        record(False, "SHA256SUMS 最新", "make_sums.py 执行失败:\n" + r.stdout.decode("utf-8", "replace"))
        return
    with open(sums, "rb") as f:
        after = f.read()
    if before == after:
        record(True, "SHA256SUMS 最新", "%d 条，无变化" % after.count(b"\n"))
    else:
        record(False, "SHA256SUMS 最新",
               "内容已过期（跑 make_sums.py 后变了）—— 提交前必须重算并一起提交")


# ---- 2. Python 语法 ----
def check_py_compile():
    pys = [p for p in source_files() if p.endswith(".py")]
    if not pys:
        record(True, "Python 语法", "无 .py 文件")
        return
    bad = []
    for rel in pys:
        full = os.path.join(ROOT, rel.replace("/", os.sep))
        if not os.path.isfile(full):
            continue
        r = subprocess.run([sys.executable, "-m", "py_compile", full],
                           capture_output=True)
        if r.returncode != 0:
            bad.append((rel, r.stderr.decode("utf-8", "replace").strip()))
    if bad:
        detail = "\n".join("  %s: %s" % (n, e.splitlines()[-1] if e else "?") for n, e in bad)
        record(False, "Python 语法", "%d 个文件报错:\n%s" % (len(bad), detail))
    else:
        record(True, "Python 语法", "%d 个文件全部通过" % len(pys))


# ---- 3. bat 编码规范（铁律 7）----
def check_bat():
    bats = [p for p in source_files() if p.lower().endswith(".bat")]
    problems = []
    for rel in bats:
        full = os.path.join(ROOT, rel.replace("/", os.sep))
        if not os.path.isfile(full):
            continue
        with open(full, "rb") as f:
            raw = f.read()
        crlf = raw.count(b"\r\n")
        lf = raw.count(b"\n")
        issues = []
        if lf and crlf != lf:
            issues.append("换行不是纯 CRLF（CRLF=%d / LF=%d，有裸 LF）" % (crlf, lf))
        if crlf == 0:
            issues.append("没有 CRLF（是不是写成了 LF？）")
        if b"chcp 936" not in raw:
            issues.append("缺 `chcp 936`")
        try:
            raw.decode("utf-8")
            issues.append("是 UTF-8 编码，中文 bat 必须是 GBK")
        except UnicodeDecodeError:
            pass   # 期望就是 GBK，解不出 UTF-8 才正常
        # 控制字符残留（铁律 7 那个 \f 事故）
        ctrl = [b for b in raw if b < 0x20 and b not in (0x09, 0x0A, 0x0D)]
        if ctrl:
            issues.append("含 %d 个非法控制字符（如 0x%02X，多半是三引号里 \\f \\b 没转义）"
                          % (len(ctrl), ctrl[0]))
        if issues:
            problems.append((rel, issues))
    if problems:
        detail = "\n".join("  %s:\n%s" % (n, "\n".join("     - " + i for i in iss))
                           for n, iss in problems)
        record(False, ".bat 编码规范", "%d 个不合规:\n%s" % (len(problems), detail))
    else:
        record(True, ".bat 编码规范", "%d 个全部合规（GBK + CRLF + chcp 936）" % len(bats))


# ---- 4. 隐私文件 ----
def check_private():
    leaked = []
    names = {x.lower() for x in PRIVATE_NAMES}
    for rel in tracked_files():
        base = os.path.basename(rel).lstrip(".").lower()
        if base in names or base.endswith(".log"):
            leaked.append(rel)
    if leaked:
        record(False, "隐私文件未入库", "这些不该在仓库里（其中含 cookie / 本机路径）:\n" +
               "\n".join("     - " + l for l in leaked))
    else:
        record(True, "隐私文件未入库", "✓")


# ---- 5. 版本号六处一致 ----
def read_first_version(path):
    """从文件里抠第一个 vX.Y 或 vX.Y.Z，或 VERSION = "X.Y[.Z]"。"""
    full = os.path.join(ROOT, path.replace("/", os.sep))
    if not os.path.isfile(full):
        return None
    with open(full, "rb") as f:
        raw = f.read()
    for enc in ("utf-8", "gbk", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    m = re.search(r'VERSION\s*=\s*"([\d.]+)"', text)
    if m:
        return m.group(1)
    m = re.search(r"v(\d+\.\d+(?:\.\d+)?)", text)
    return m.group(1) if m else None


def check_version():
    # v2.0 起根目录只剩 1 个入口 bat（网易云电台.bat），版本号六处：
    # install_mod.py（真源）/ make_release.py / 入口 bat / panel.py / README_必读.txt / AI安装指令.md
    sources = {
        "tools/install_mod.py": None,
        "tools/make_release.py": None,
        "网易云电台.bat": None,
        "tools/panel.py": None,
        "README_必读.txt": None,
        "AI安装指令.md": None,
    }
    found = {}
    for p in sources:
        v = read_first_version(p)
        if v:
            found[p] = v
    if not found:
        record(True, "版本号一致", "未找到版本号，跳过")
        return
    vals = set(found.values())
    if len(vals) > 1:
        record(False, "版本号一致", "不一致:\n" +
               "\n".join("     %-28s %s" % (k, v) for k, v in sorted(found.items())))
    else:
        record(True, "版本号一致", "v%s（%d 处）" % (list(vals)[0], len(found)))


# ---- 6. 回归测试（test_*.py）----
def check_tests():
    """跑 tools/test_*.py（目前是 test_split_song_name.py 与 test_sources.py）。

    2026-12-18 起测试进 CI：以前只跑 check_repo，split_song_name 的用例从没在 CI 跑过。
    用子进程跑、UTF-8 输出；失败把 stdout 末尾贴出来。
    """
    tools = os.path.join(ROOT, "tools")
    tests = sorted(f for f in os.listdir(tools)
                   if f.startswith("test_") and f.endswith(".py"))
    if not tests:
        record(True, "回归测试", "没有 tools/test_*.py，跳过")
        return
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    bad = []
    for t in tests:
        r = subprocess.run([sys.executable, os.path.join(tools, t)],
                           cwd=ROOT, capture_output=True, env=env)
        if r.returncode != 0:
            out = (r.stdout or b"").decode("utf-8", "replace").strip().splitlines()
            err = (r.stderr or b"").decode("utf-8", "replace").strip().splitlines()
            # 崩溃发生在 stdout 还没输出时（ImportError / ModuleNotFoundError 之类），
            # 只看 stdout 末尾会是一片空白 —— stderr 末尾也一起贴出来
            lines = out[-8:] if out else err[-10:]
            if out and err:
                lines = out[-4:] + ["--- stderr ---"] + err[-6:]
            bad.append((t, "\n".join(lines)))
    if bad:
        detail = "\n".join("  %s:\n%s" % (n, "\n".join("     " + l for l in msg.splitlines()))
                           for n, msg in bad)
        record(False, "回归测试", "%d 个测试失败:\n%s" % (len(bad), detail))
    else:
        record(True, "回归测试", "%d 个测试文件全部通过（%s）" % (len(tests), ", ".join(tests)))


def main():
    fast = "--fast" in sys.argv
    check_sums(not fast)
    check_py_compile()
    check_bat()
    check_private()
    check_version()
    check_tests()

    print("=" * 62)
    failed = 0
    for ok, name, detail in results:
        mark = "PASS" if ok else "FAIL"
        print("[%s] %s" % (mark, name))
        if detail:
            for line in detail.splitlines():
                print("       " + line)
        if not ok:
            failed += 1
    print("=" * 62)
    if failed:
        print("%d 项未通过。规则出处见 docs/AGENTS.md。" % failed)
        return 1
    print("全部通过。")
    return 0


if __name__ == "__main__":
    sys.exit(main())

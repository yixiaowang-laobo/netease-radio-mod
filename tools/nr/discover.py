# -*- coding: utf-8 -*-
"""VODKA 路径探测：适应不同的盘符/目录（每台机器的游戏与启动器路径可能不同）。

探测来源（按优先级）：
  1. tools/runner_paths.json —— 安装器写下的记录
  2. %APPDATA%\\app.skuza.vodka\\launcher-config.json 里所有存在的 .exe 路径
  3. 分发包所在目录附近（自身/父级/父级的兄弟目录）
  4. 已找到 runner 的同级目录（例如两个 runner 并排放在同一层）
  5. 兜底：本机固定磁盘浅层扫描（最多 2~3 层，避开系统目录）
"""
import json
import os

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # tools
PKG_ROOT = os.path.dirname(APP_DIR)
RECORD_PATH = os.path.join(APP_DIR, "runner_paths.json")

# 判定一个目录是不是 VODKA runner：只认 vodka.exe
# （game_scarlett_master.exe 所在的是游戏本体目录，不是 runner，不能往里面装）
RUNNER_MARKS = ("vodka.exe",)

SKIP_DIRS = {
    "$recycle.bin", "system volume information", "windows", "program files",
    "program files (x86)", "programdata", "users", "recovery", "perflogs",
    "msocache", "intel", "nvidia", "amd", "node_modules", "$windows.~bt",
}


def norm(p):
    """标准化成绝对路径（去引号/去环境变量）；失败返回空串。"""
    try:
        s = str(p).strip().strip('"').strip("'")
        if not s:
            return ""
        return os.path.abspath(os.path.expandvars(s))
    except Exception:
        return ""


def normkey(p):
    return os.path.normcase(norm(p))


def is_runner(d):
    if not d or not os.path.isdir(d):
        return False
    return any(os.path.exists(os.path.join(d, x)) for x in RUNNER_MARKS)


def launcher_cfg_path():
    return os.path.join(os.environ.get("APPDATA", ""), "app.skuza.vodka", "launcher-config.json")


def _exes_in_launcher_cfg():
    """VODKA 启动器配置里所有存在的绝对 exe 路径。"""
    out = []
    try:
        with open(launcher_cfg_path(), "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception:
        return out

    def walk(o):
        if isinstance(o, dict):
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
        elif isinstance(o, str):
            s = o.strip()
            if s.lower().endswith(".exe") and os.path.exists(s):
                out.append(os.path.abspath(s))

    walk(cfg)
    return out


def load_record():
    try:
        with open(RECORD_PATH, "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            return d
    except Exception:
        pass
    return {}


def save_record(runners, launcher=""):
    try:
        with open(RECORD_PATH, "w", encoding="utf-8") as f:
            json.dump({"runners": list(runners), "launcher": launcher or ""},
                      f, ensure_ascii=False, indent=1)
    except Exception:
        pass


def fixed_drives():
    """本机固定磁盘根目录（Windows GetDriveTypeW == 3 才算本地磁盘）。"""
    out = []
    try:
        import ctypes
        k32 = ctypes.windll.kernel32
        k32.GetDriveTypeW.argtypes = [ctypes.c_wchar_p]
        k32.GetDriveTypeW.restype = ctypes.c_uint
        for c in "CDEFGHIJKLMNOPQRSTUVWXYZAB":
            root = c + ":\\"
            if k32.GetDriveTypeW(root) == 3 and os.path.isdir(root):
                out.append(root)
    except Exception:
        for c in "CDEFGHIJKLMNOPQRSTUVWXYZ":
            root = c + ":\\"
            try:
                if os.path.isdir(root):
                    out.append(root)
            except Exception:
                pass
    return out


def scan_for_runners(roots, max_depth=2, visit_limit=30000):
    """在给定根目录下浅层 BFS 查找 runner 目录，跳过系统目录。"""
    found = []
    seen = set()
    visited = 0
    for root in roots:
        root = norm(root)
        if not root or not os.path.isdir(root):
            continue
        stack = [(root, 0)]
        while stack and visited < visit_limit:
            d, depth = stack.pop()
            visited += 1
            if is_runner(d):
                k = normkey(d)
                if k not in seen:
                    seen.add(k)
                    found.append(d)
                continue  # 命中 runner 就不再往它里面钻
            if depth >= max_depth:
                continue
            try:
                with os.scandir(d) as it:
                    for e in it:
                        try:
                            if e.is_dir(follow_symlinks=False) and e.name.lower() not in SKIP_DIRS:
                                stack.append((e.path, depth + 1))
                        except Exception:
                            pass
            except Exception:
                pass
    return found


def _sibling_runners(d):
    """与 d 同级的、也是 runner 的目录。"""
    out = []
    parent = os.path.dirname(d)
    if not parent or parent == d:
        return out
    try:
        with os.scandir(parent) as it:
            for e in it:
                try:
                    if e.is_dir(follow_symlinks=False) and is_runner(e.path):
                        out.append(e.path)
                except Exception:
                    pass
    except Exception:
        pass
    return out


def find_runners(extra=None, scan=True, deep=False):
    """返回探测到的 runner 目录列表（去重、绝对路径）。"""
    out = []
    seen = set()

    def add(d):
        d = norm(d)
        if not d or not is_runner(d):
            return False
        k = normkey(d)
        if k not in seen:
            seen.add(k)
            out.append(d)
            return True
        return False

    # 1) 安装记录
    for d in (load_record().get("runners") or []):
        add(d)

    # 2) VODKA 启动器配置里的 exe 目录（larpExe 等）
    for exe in _exes_in_launcher_cfg():
        add(os.path.dirname(exe))

    # 3) 分发包自身 / 父级 附近（不再往祖父级扩，避免带入无关目录）
    for base in (PKG_ROOT, os.path.dirname(PKG_ROOT)):
        if not base or not os.path.isdir(base):
            continue
        add(base)
        try:
            with os.scandir(base) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            add(e.path)
                    except Exception:
                        pass
        except Exception:
            pass

    # 4) 额外扫描根目录
    for d in (extra or []):
        d = norm(d)
        if d:
            add(d)
            if os.path.isdir(d):
                for r in scan_for_runners([d], max_depth=2):
                    add(r)

    # 5) 同级扩展：已找到的 runner 旁边的其它 runner（例如 A/B 两个目录并排）
    for d in list(out):
        for s in _sibling_runners(d):
            add(s)

    # 6) 兜底：固定磁盘浅层扫描（没找到时扫描；deep=True 时总是补扫）
    if scan and (not out or deep):
        roots = fixed_drives()
        for r in scan_for_runners(roots, max_depth=2 if not out else 3):
            add(r)
        if not out:
            for r in scan_for_runners(roots, max_depth=3):
                add(r)
            for d in list(out):
                for s in _sibling_runners(d):
                    add(s)
    return out


def _launcher_in(d):
    direct = os.path.join(d, "vodka-launcher.exe")
    if os.path.isfile(direct):
        return direct
    try:
        with os.scandir(d) as it:
            for e in it:
                try:
                    if e.is_dir(follow_symlinks=False):
                        p = os.path.join(e.path, "vodka-launcher.exe")
                        if os.path.isfile(p):
                            return p
                except Exception:
                    pass
    except Exception:
        pass
    return ""


def find_launcher(runners=None):
    """找 vodka-launcher.exe 的完整路径；找不到返回 ""。"""
    rec = load_record()
    la = rec.get("launcher") or ""
    if la and os.path.isfile(la):
        return la

    # launcher-config 里以 launcher 命名的 exe
    for exe in _exes_in_launcher_cfg():
        if os.path.basename(exe).lower() == "vodka-launcher.exe":
            return exe

    if runners is None:
        runners = find_runners(scan=False)
    for rd in runners:
        cur = rd
        for _ in range(4):
            hit = _launcher_in(cur)
            if hit:
                return hit
            parent = os.path.dirname(cur)
            if parent == cur:
                break
            cur = parent
    return ""


def music_dirs_for(runners):
    return [os.path.join(d, "plugins", "gta6-custom-radio", "music") for d in runners]

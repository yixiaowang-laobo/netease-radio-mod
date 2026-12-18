# -*- coding: utf-8 -*-
"""GTA6云电台 启动器 —— 由 tools/build_exe.py 用 PyInstaller 打成根目录的 `GTA6云电台.exe`。

双击 exe 做什么（全程没有黑窗口）：
  1. 找本机 Python（py 启动器 → PATH 上的 python → 注册表 → 常见安装目录）；
     优先用同目录的 pythonw.exe（GUI 版，不会弹控制台）；
  2. 找不到就静默调用 tools\\find_python.bat /auto 自动下载安装（首次约 1-3 分钟，会先弹提示）；
  3. 用 pythonw.exe 启动 tools\\panel.py（独立窗口 + 右下角托盘由 panel.py 负责），启动器自己退出。
单实例由 panel.py 负责：面板已在跑时会把原来的窗口叫出来。
"""
import ctypes
import os
import subprocess
import sys

CREATE_NO_WINDOW = 0x08000000
BREAKAWAY_FROM_JOB = 0x01000000


def _log(msg):
    """排障日志：%TEMP%\\nr_launcher.log（只记关键步骤，不收集任何隐私）。"""
    try:
        import time
        p = os.path.join(os.environ.get("TEMP") or os.environ.get("TMP") or ".", "nr_launcher.log")
        with open(p, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))
    except Exception:
        pass


def _root():
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _msgbox(text, icon=0x40):
    try:
        ctypes.windll.user32.MessageBoxW(0, text, "GTA6云电台", icon)
    except Exception:
        pass


def _pythonw_of(py_exe):
    """python.exe -> 同目录 pythonw.exe（存在就用它）；没有就退回 python.exe（配 CREATE_NO_WINDOW 也不弹窗）。"""
    if not py_exe or not os.path.isfile(py_exe):
        return ""
    d, n = os.path.split(py_exe)
    if n.lower() == "python.exe":
        w = os.path.join(d, "pythonw.exe")
        if os.path.isfile(w):
            return w
    return py_exe


def _run_quiet(argv, timeout=30):
    try:
        return subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              creationflags=CREATE_NO_WINDOW, timeout=timeout)
    except Exception:
        return None


def _detect():
    """按 find_python.bat 的顺序找 3.8+ 的 python.exe；返回完整路径或 ''。"""
    # 1) py 启动器
    r = _run_quiet(["py", "-3", "-c", "import sys;assert sys.version_info>=(3,8);print(sys.executable)"])
    if r is not None and r.returncode == 0:
        lines = r.stdout.decode("utf-8", "replace").strip().splitlines()
        if lines and os.path.isfile(lines[0]):
            return lines[0]
    # 2) PATH 上的 python（Microsoft Store 的假 python 会在 -c 时返回非 0，自动排除）
    r = _run_quiet(["python", "-c", "import sys;assert sys.version_info>=(3,8);print(sys.executable)"])
    if r is not None and r.returncode == 0:
        lines = r.stdout.decode("utf-8", "replace").strip().splitlines()
        if lines and os.path.isfile(lines[0]):
            return lines[0]
    # 3) 注册表（python.org 安装器会写 InstallPath）
    try:
        import winreg
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            for ver in ("3.16", "3.15", "3.14", "3.13", "3.12", "3.11", "3.10", "3.9"):
                try:
                    k = winreg.OpenKey(hive, r"SOFTWARE\Python\PythonCore\%s\InstallPath" % ver)
                except Exception:
                    continue
                for name in ("ExecutablePath", ""):
                    try:
                        val, _ = winreg.QueryValueEx(k, name)
                    except Exception:
                        continue
                    exe = val if name else os.path.join(val, "python.exe")
                    if exe and os.path.isfile(exe):
                        return exe
    except Exception:
        pass
    # 4) 常见安装位置
    la = os.environ.get("LOCALAPPDATA", "")
    for v in ("316", "315", "314", "313", "312", "311", "310", "39"):
        for c in (os.path.join(la, "Programs", "Python", "Python" + v, "python.exe"),
                  r"C:\Python%s\python.exe" % v,
                  os.path.join(r"C:\Program Files", "Python" + v, "python.exe")):
            if os.path.isfile(c):
                return c
    return ""


def main():
    root = _root()
    panel = os.path.join(root, "tools", "panel.py")
    if not os.path.isfile(panel):
        _msgbox("找不到 tools\\panel.py。\n\n请把「GTA6云电台.exe」放在解压后的文件夹根目录"
                "（和 tools、mod 文件夹在一起）再运行。", 0x10)
        return 1
    py = _detect()
    if not py:
        _msgbox("首次运行：需要准备 Python 运行环境。\n\n"
                "接下来会自动下载安装（只装给当前用户，不用管理员权限），大约 1-3 分钟；\n"
                "期间没有窗口是正常的，装完会自动打开面板。", 0x40)
        bat = os.path.join(root, "tools", "find_python.bat")
        try:
            subprocess.run(["cmd.exe", "/c", bat, "/auto"], cwd=root,
                           creationflags=CREATE_NO_WINDOW, timeout=900)
        except Exception:
            pass
        py = _detect()
    if not py:
        _msgbox("没有找到可用的 Python，自动安装也没成功。\n\n"
                "请检查网络后重新双击本 exe；\n或手动安装 Python 3：https://www.python.org/downloads/", 0x10)
        return 1
    pyw = _pythonw_of(py)
    _log("root=%s panel=%s py=%s pyw=%s" % (root, os.path.isfile(panel), py, pyw))
    # 把面板进程的 stdout/stderr 落到 %TEMP%\nr_panel_run.log（排障用，每次覆盖；面板自己写 panel_error.log）
    try:
        runlog = open(os.path.join(os.environ.get("TEMP") or os.environ.get("TMP") or ".", "nr_panel_run.log"),
                      "w", encoding="utf-8", errors="replace")
    except Exception:
        runlog = subprocess.DEVNULL
    # CREATE_BREAKAWAY_FROM_JOB：PyInstaller 单文件 exe 退出时会把同一 Job 里的子进程一起结束，
    # 必须让 pythonw 脱离这个 Job，否则「启动器退出 = 面板被带走」。
    try:
        proc = subprocess.Popen([pyw, panel], cwd=root,
                                creationflags=CREATE_NO_WINDOW | BREAKAWAY_FROM_JOB, close_fds=True,
                                stdin=subprocess.DEVNULL, stdout=runlog, stderr=subprocess.STDOUT)
        _log("Popen(breakaway) pid=%s" % proc.pid)
    except OSError as e:
        _log("breakaway OSError: %r" % (e,))
        # 个别系统策略不允许脱离 Job：退回普通方式，并留在后台等面板退出（启动器本身无窗口）
        try:
            proc = subprocess.Popen([pyw, panel], cwd=root, creationflags=CREATE_NO_WINDOW, close_fds=True,
                                    stdin=subprocess.DEVNULL, stdout=runlog, stderr=subprocess.STDOUT)
            _log("Popen(normal) pid=%s" % proc.pid)
        except Exception as e2:
            _log("Popen(normal) failed: %r" % (e2,))
            _msgbox("启动面板失败：\n%s" % (e2,), 0x10)
            return 1
        try:
            rc = proc.wait()
            _log("child exited rc=%r" % (rc,))
        except Exception:
            pass
        return 0
    except Exception as e:
        _log("Popen failed: %r" % (e,))
        _msgbox("启动面板失败：\n%s" % (e,), 0x10)
        return 1
    # 面板窗口 / 托盘在 pythonw 里跑，启动器自己退出；若它 2 秒内就非 0 退出说明起不来，报个信
    try:
        rc = proc.wait(timeout=2.0)
        _log("child exited early rc=%r" % (rc,))
    except subprocess.TimeoutExpired:
        _log("child still alive after 2s -> launcher exits")
        return 0
    if rc != 0:
        hint = ""
        log = os.path.join(root, "tools", "panel_error.log")
        if os.path.isfile(log):
            try:
                hint = "\n\n" + open(log, "r", encoding="utf-8", errors="replace").read()[-500:]
            except Exception:
                pass
        _msgbox("面板启动失败（退出码 %s）。%s" % (rc, hint), 0x10)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

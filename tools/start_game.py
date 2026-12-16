# -*- coding: utf-8 -*-
"""后台同步歌单 + 拉起 VODKA 启动器。被 03-启动游戏+同步.bat 调用。

启动器路径不写死：先看 tools\\launcher_path.txt（可手动填目录或 exe），
再交给 nr.discover 自动探测（安装记录 / VODKA 配置 / runner 同目录等）。
"""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
from nr import discover  # noqa: E402

CREATE_NO_WINDOW = 0x08000000


def find_launcher():
    # 用户手动指定优先：tools\launcher_path.txt（一行 = 启动器所在目录或 exe 全路径）
    p = os.path.join(HERE, "launcher_path.txt")
    if os.path.exists(p):
        try:
            with open(p, "r", encoding="utf-8") as f:
                v = f.read().strip().strip('"')
            if v:
                cand = v if v.lower().endswith(".exe") else os.path.join(v, "vodka-launcher.exe")
                cand = discover.norm(cand)
                if cand and os.path.isfile(cand):
                    return cand
        except Exception:
            pass
    return discover.find_launcher()


def main():
    pyw = sys.executable.lower().replace("python.exe", "pythonw.exe")
    if not os.path.exists(pyw):
        pyw = sys.executable
    subprocess.Popen([pyw, os.path.join(HERE, "sync_radio.py"), "--quiet"],
                     cwd=HERE, creationflags=CREATE_NO_WINDOW)
    print("已在后台同步歌单（日志 tools\\sync_radio.log）")

    lyrics = os.path.join(HERE, "lyrics_daemon.py")
    if os.path.exists(lyrics):
        subprocess.Popen([pyw, lyrics], cwd=HERE, creationflags=CREATE_NO_WINDOW)
        print("已在后台启动歌词服务（日志 tools\\lyrics_daemon.log）")

    launcher = find_launcher()
    if launcher:
        print("启动:", launcher)
        subprocess.Popen([launcher], cwd=os.path.dirname(launcher))
    else:
        print("未找到 vodka-launcher.exe，请手动启动 VODKA 启动器。")
        print("也可以在 tools\\launcher_path.txt 里写一行启动器所在目录，下次就能自动启动。")
    return 0


if __name__ == "__main__":
    sys.exit(main())

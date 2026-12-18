# -*- coding: utf-8 -*-
"""把 tools/launcher.py 打成仓库根目录的 `GTA6云电台.exe`（开发机用；玩家不用跑）。

为什么要这个 exe：以前双击 bat 会留一个黑窗口（cmd 控制台），关掉它面板就跟着退出；
exe 启动器是无控制台的（windowed），双击只弹面板窗口 + 右下角托盘，关窗只是收进托盘。

需要：打包机上装 PyInstaller（只在打包的电脑上装，玩家不用）：
    python -m pip install pyinstaller -i https://mirrors.cloud.tencent.com/pypi/simple/
产物：仓库根 GTA6云电台.exe（单文件、无控制台、带蓝紫音符图标）。
"""
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
EXE_NAME = "GTA6云电台"


def make_icon(path):
    """和面板顶栏 / 托盘同一个图标：蓝紫渐变圆角方块 + 白色音符。"""
    from PIL import Image, ImageDraw
    size = 256
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    grad = Image.new("RGBA", (size, size))
    px = grad.load()
    for y in range(size):
        for x in range(size):
            t = (x + y) / float(2 * size - 2)
            px[x, y] = (int(90 + (154 - 90) * t), int(107 + (99 - 107) * t), 255, 255)
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle((8, 8, size - 9, size - 9), radius=64, fill=255)
    im.paste(grad, (0, 0), mask)
    d = ImageDraw.Draw(im)
    s = size / 64.0

    def R(*v):
        return tuple(int(round(x * s)) for x in v)

    d.ellipse(R(14, 38, 27, 51), fill=(255, 255, 255, 255))
    d.ellipse(R(35, 33, 48, 46), fill=(255, 255, 255, 255))
    d.rectangle(R(23, 22, 27, 44), fill=(255, 255, 255, 255))
    d.rectangle(R(44, 17, 48, 39), fill=(255, 255, 255, 255))
    d.polygon([R(23, 22), R(48, 16), R(48, 22), R(23, 28)], fill=(255, 255, 255, 255))
    im.save(path, format="ICO", sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])
    return path


def main():
    try:
        import PyInstaller  # noqa: F401
    except Exception:
        print("[错误] 没装 PyInstaller。先运行：\n"
              "  python -m pip install pyinstaller -i https://mirrors.cloud.tencent.com/pypi/simple/")
        return 1
    tmp = tempfile.mkdtemp(prefix="nr_exe_build_")
    try:
        # 图标固定写到 tools/panel.ico（入库）：exe 的图标、面板窗口 / 任务栏图标、托盘图标共用这一份
        ico = make_icon(os.path.join(HERE, "panel.ico"))
        cmd = [
            sys.executable, "-m", "PyInstaller",
            "--noconfirm", "--clean", "--onefile", "--windowed",
            "--name", EXE_NAME, "--icon", ico,
            "--distpath", os.path.join(tmp, "dist"),
            "--workpath", os.path.join(tmp, "build"),
            "--specpath", tmp,
            os.path.join(HERE, "launcher.py"),
        ]
        print(" 打包中（约 10-30 秒）...")
        r = subprocess.run(cmd, cwd=ROOT)
        if r.returncode != 0:
            print("[错误] PyInstaller 打包失败")
            return 1
        src = os.path.join(tmp, "dist", EXE_NAME + ".exe")
        if not os.path.isfile(src):
            print("[错误] 没找到打包产物：%s" % src)
            return 1
        dst = os.path.join(ROOT, EXE_NAME + ".exe")
        shutil.copy2(src, dst)
        print("[完成] %s  (%.1f MB)" % (dst, os.path.getsize(dst) / 1048576.0))
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())

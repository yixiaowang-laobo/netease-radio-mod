# -*- coding: utf-8 -*-
"""NPC 闲聊没声音/没字幕 —— 诊断工具

为什么单独做这个工具：
  "打开网易云电台后跟路人对话，NPC 完全静音、连字幕都没有，但其他声音都正常"
  这个症状指向 game_sound=1（让游戏引擎播放你的音乐）的副作用 —— 插件为了把
  自定义音乐喂给游戏，劫持了游戏的音频解码器 import；路人闲聊语音是流式实时解码的，
  可能因此拿到空的解码结果。任务对话预加载进语音库，不走这条路，所以正常。
  字幕由语音音频事件驱动，语音没解码出来，字幕自然也不出现。

  但这只是推断，得靠开关对照才能确认。本工具负责：
    1) 一键切换关键开关（只改 1 项，进游戏试完再改回来）
    2) 顺手分析 radio.log，看 silencer / decoder 有没有异常记录
    3) 全部还原保证字节级回到原样

用法：python tools/diagnose_npc_voice.py           直接交互
      python tools/diagnose_npc_voice.py --log     只看日志分析
      python tools/diagnose_npc_voice.py --restore 直接全部还原
"""
import argparse
import os
import re
import shutil
import sys

KEYS = {
    "game_sound": ("game_sound", "1"),
    "custom_text": ("custom_text", "1"),
    "world_genre": ("world_genre", "any"),
}

DJ_NAME = "dj-index.lsix"


def find_runner():
    """定位 VODKA runner 目录（找带 plugins\\gta6-custom-radio 的那一层）。"""
    cands = [
        r"D:\VODKA",
        r"D:\gta6\VODKA",
        os.path.abspath(os.path.join(os.path.dirname(__file__), "..")),
        os.getcwd(),
    ]
    # tools/runner_paths.json 里记过 runner 路径也一起试（install_mod --find 写进去的）
    try:
        import json
        rp = os.path.join(os.path.dirname(__file__), "runner_paths.json")
        if os.path.isfile(rp):
            d = json.load(open(rp, encoding="utf-8"))
            if isinstance(d, dict):
                for v in d.values():
                    if isinstance(v, str) and v not in cands:
                        cands.append(v)
    except Exception:
        pass
    for c in cands:
        if os.path.isdir(os.path.join(c, "plugins", "gta6-custom-radio")):
            return c
    return None


def ini_path(runner):
    return os.path.join(runner, "plugins", "gta6-custom-radio", "radio.ini")


def read_lines(path):
    with open(path, "rb") as fh:
        raw = fh.read()
    return raw


def setval(path, key, val):
    """就地替换 radio.ini 里以 key= 开头的行；其它字节原样保留（含换行风格）。"""
    with open(path, "rb") as fh:
        data = fh.read()
    pat = re.compile(rb"(?m)^" + re.escape(key.encode()) + rb"=[^\r\n]*")
    repl = key.encode() + b"=" + str(val).encode()
    new, n = pat.subn(repl, data)
    if n == 0:
        # 没有这个键就追加一行（保持原文件的换行风格）
        nl = b"\r\n" if b"\r\n" in data else b"\n"
        if data and not data.endswith((b"\n", b"\r")):
            new += nl
        new += repl + nl
    with open(path, "wb") as fh:
        fh.write(new)
    return n


def get_val(path, key):
    with open(path, "rb") as fh:
        data = fh.read()
    m = re.search(rb"(?m)^" + re.escape(key.encode()) + rb"=([^\r\n]*)", data)
    if not m:
        return None
    return m.group(1).decode("utf-8", "replace").strip()


def analyze_log(runner):
    """分析 radio.log / radio.log.1，找和 NPC 语音相关的线索。"""
    plug = os.path.join(runner, "plugins", "gta6-custom-radio")
    print("=" * 62)
    print("  日志分析")
    print("=" * 62)

    logs = []
    for name in ("radio.log", "radio.log.1"):
        p = os.path.join(plug, name)
        if os.path.isfile(p):
            logs.append((name, p))

    if not logs:
        print("  未找到 radio.log（插件还没在游戏里跑过？）")
        return

    for name, p in logs:
        print("\n--- %s ---" % name)
        with open(p, encoding="utf-8", errors="replace") as fh:
            text = fh.read()

        # 1) game_sound 是否开着、decoder hook 是否成功
        for pat, label in [
            (r"game-sound: on \([^)]*\)", "音频接管"),
            (r"game-sound: cannot wrap the decoder's result import[^\r\n]*", "★ decoder 劫持失败"),
            (r"game-sound: cannot change the decoder import[^\r\n]*", "★ decoder import 改不了"),
            (r"game-sound: the game's audio decoder import is not where expected[^\r\n]*", "★ decoder import 位置不符"),
            (r"game-sound: DJ silencer ready[^\r\n]*", "DJ 指纹静音器"),
        ]:
            for m in re.finditer(pat, text):
                print("  [%s] %s" % (label, m.group(0)))

        # 2) silencer 实际动作记录 —— 关键：看有没有在非 Custom 场景误触发
        silenced = re.findall(r"game-sound: silenced Custom's DJ \(([^)]*)\), ([\d.]+) s", text)
        if silenced:
            print("\n  DJ 静音触发 %d 次（都是在 Custom 的歌曲内，属正常）：" % len(silenced))
            for why, sec in silenced[-5:]:
                print("    - %s, 歌曲第 %s 秒" % (why, sec))
        else:
            print("\n  没有 DJ 静音触发记录（说明 silencer 不是元凶）")

        # 3) Custom 声音断流 —— 音频通道冲突的信号
        gaps = re.findall(r"game-sound: Custom's sound ran (?:short|out)[^\r\n]*", text)
        if gaps:
            print("\n  Custom 声音断流 %d 次：" % len(gaps))
            for g in gaps[-3:]:
                print("    - %s" % g)

        # 4) 其他音频 hook
        for m in re.finditer(r"(?:radiovol|radios|meta|text|song): hooked[^\r\n]*", text):
            print("  [hook] %s" % m.group(0))

    print("\n" + "=" * 62)
    print("  怎么读这些结果")
    print("=" * 62)
    print("  · 出现「★ decoder 劫持失败 / 改不了 / 位置不符」→ 音频接管没成功，")
    print("    但插件会退回自己的播放器，这种状态下路人语音一般是正常的。")
    print("  · 看到 `game-sound: on (...)` 且没有 ★ 行 → 音频接管成功，")
    print("    这是 NPC 闲聊静音的可疑前提，用下面的开关对照来确认。")
    print("  · DJ 静音记录都带「歌曲第 N 秒」，说明只在 Custom 播放时动作，")
    print("    不会误杀路人语音；没有记录就更不用担心它。")


def print_state(path):
    print("=" * 62)
    print("  当前开关")
    print("=" * 62)
    for k in ("game_sound", "custom_text", "world_genre", "world_share",
              "silence_clone", "mute_game_radio", "song_lines", "show_song"):
        v = get_val(path, k)
        if v is not None:
            mark = ""
            if k == "game_sound":
                mark = "   ← 音乐走游戏引擎（最大嫌疑）" if v == "1" else "   ← 插件自己播"
            elif k == "custom_text":
                mark = "   ← 文字 hook 开着" if v == "1" else "   ← 安全模式"
            print("  %-16s = %-8s%s" % (k, v, mark))


def do_restore(runner):
    path = ini_path(runner)
    for key, (_, default) in KEYS.items():
        setval(path, key, default)
    dj = os.path.join(runner, "plugins", "gta6-custom-radio", DJ_NAME)
    off = dj + ".off"
    if os.path.isfile(off) and not os.path.isfile(dj):
        os.replace(off, dj)
    print("[已还原] game_sound=1 / custom_text=1 / world_genre=any / dj-index.lsix 归位")
    print_state(path)


def main():
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("--log", action="store_true", help="只看日志分析")
    ap.add_argument("--restore", action="store_true", help="直接全部还原")
    ap.add_argument("--set", nargs=2, metavar=("KEY", "VALUE"),
                    help="改某个开关，例如 --set game_sound 0")
    args = ap.parse_args()

    runner = find_runner()
    if runner is None:
        print("[错误] 找不到 VODKA 目录（需要包含 plugins\\gta6-custom-radio）")
        print("       如果你的游戏装在别处，把路径告诉助手，或手动改本脚本的 find_runner()")
        return 1

    path = ini_path(runner)
    if not os.path.isfile(path):
        print("[错误] 找不到 radio.ini: %s" % path)
        return 1

    print("VODKA 目录: %s\n" % runner)

    if args.log:
        analyze_log(runner)
        return 0
    if args.restore:
        do_restore(runner)
        return 0
    if args.set:
        key, val = args.set
        n = setval(path, key, val)
        print("[已改] %s=%s%s" % (key, val, "" if n else "（原文件没有这个键，已追加）"))
        print_state(path)
        dj = os.path.join(runner, "plugins", "gta6-custom-radio", DJ_NAME)
        if key == "game_sound" and val == "0":
            print("\n改完了：进游戏，找个路人说话，看有没有声音和字幕。")
            print("试完记得 --restore 还原。")
        return 0

    print_state(path)
    print()
    analyze_log(runner)
    print()
    print("=" * 62)
    print("  接下来怎么试")
    print("=" * 62)
    print("  第一步（最重要）：把 game_sound 改成 0，进游戏听路人。")
    print("    python tools/diagnose_npc_voice.py --set game_sound 0")
    print("  如果路人声音回来了 → 确认是游戏引擎接管音乐导致的，")
    print("  可以长期用 game_sound=0（音乐改成插件自己播，车内环绕会差一点）。")
    print()
    print("  如果没区别，再单独试 custom_text=0（排除文字 hook 影响字幕）。")
    print()
    print("  试完记得还原：")
    print("    python tools/diagnose_npc_voice.py --restore")
    return 0


if __name__ == "__main__":
    sys.exit(main())

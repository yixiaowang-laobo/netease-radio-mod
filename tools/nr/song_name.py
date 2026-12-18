# -*- coding: utf-8 -*-
"""玩家文件名拆分：把文件名主干拆成 (歌名, 歌手)。

唯一真源（2026-12-18 收拢）：以前 sync_radio.py 和 lyrics_pregen.py 各拷了一份，
靠注释提醒「必须逐字一致」—— 两份代码迟早漂移；漂移的后果很具体：
这里拆错，sync_radio 登记的歌名和歌词库查表键对不上，表现为「歌在池里但没歌词」。
现在两边都 import 这里的 split_song_name，回归测试 tools/test_split_song_name.py 进 CI。

能处理的写法：
  「歌名 - 歌手」      → (歌名, 歌手)          ← 我们自己的格式，最优先
  「歌手 - 歌名」      → 判不出方向，按「歌名 - 歌手」处理（查歌词时两边都会试）
  「01. 歌名 - 歌手」  → 去掉音轨号
  「01 歌名」          → 去掉音轨号
  「歌名(1)」          → 去掉副本后缀
  「歌名_歌手」        → 下划线也当分隔符
  「歌名」             → (歌名, "")
"""
import re

_LEAD_TRACK_NO = re.compile(r"^\s*(?:track\s*)?\d{1,3}\s*[-.)、_]?\s+", re.IGNORECASE)
# 「01、稻香」这种：数字+顿号/点号紧贴歌名、后面没有空格，上一条匹配不到。
# 单独补一条，要求分隔符必须是顿号/点/右括号这类不会出现在歌名开头的字符。
_LEAD_TRACK_NO_TIGHT = re.compile(r"^\s*\d{1,3}\s*[、.．)）]\s*(?=\S)")
_COPY_SUFFIX = re.compile(r"\s*[\(（\[【]\s*(?:副本|copy|\d+)\s*[\)）\]】]\s*$", re.IGNORECASE)


def split_song_name(stem):
    """把文件名主干拆成 (歌名, 歌手)。拆不出歌手就返回 (歌名, "")。

    为什么要单独写：玩家自己加的歌常常是「01. 晴天.mp3」「晴天(1).mp3」
    「晴天_周杰伦.mp3」这种。原来只认 ` - `，剩下的一律当归歌名，
    结果查歌词时拿「01. 晴天」去搜，永远搜不到。
    """
    s = str(stem or "").strip()
    if not s:
        return "", ""
    # 1. 去掉副本后缀（Windows「复制」产生的 (1)）
    s = _COPY_SUFFIX.sub("", s)
    # 2. 去掉音轨号前缀（01. / 01 - / 01_ / track 01 / 01、）
    s = _LEAD_TRACK_NO.sub("", s)
    s = _LEAD_TRACK_NO_TIGHT.sub("", s)
    # 3. 主分隔符 ` - `（两边都允许有空格变体）
    m = re.split(r"\s+[-–—]\s+", s, maxsplit=1)
    if len(m) == 2 and m[0].strip() and m[1].strip():
        return m[0].strip(), m[1].strip()
    # 4. 下划线：只在恰好一个下划线时当分隔符（多个下划线通常是歌名本身带的）
    if s.count("_") == 1:
        a, b = s.split("_", 1)
        if a.strip() and b.strip():
            return a.strip(), b.strip()
    # 5. 拆不出来：整串当歌名
    return s.strip(), ""

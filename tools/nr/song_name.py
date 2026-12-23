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
  「歌名.mp3 - 歌手」  → 尾部多余音频扩展名会被去掉（strip_audio_ext，2026-12-23）
"""
import re

# 歌名 / 文件名尾部多余的音频扩展名（2026-12-23）：酷狗云歌单行的 name 形如
# 「陈小春 - 白日梦醒.mp3」「一生的所有.mp3 - 赫铭.mp3」，旧解析把「白日梦醒.mp3」当歌名 →
# 文件成「白日梦醒.mp3 - 陈小春.mp3」、ID3 TIT2 与 state title 都带 .mp3 →
# 歌词按「白日梦醒mp3」搜不到（9 首酷狗歌全部获取失败）。歌名永远不该带音频扩展名。
_AUDIO_EXT_TAIL = re.compile(
    r"\.(?:mp3|flac|m4a|ogg|wav|aac|wma|opus|mp4|ape|alac|wv|tak|dsf|dff|aif|aiff|mka)\s*$",
    re.IGNORECASE,
)


def strip_audio_ext(name):
    """去掉歌名 / 文件名尾部的音频扩展名（「白日梦醒.mp3」→「白日梦醒」）。

    唯一真源：kugou 歌单行解析、lyrics_pregen 读标签、sync_radio 存量修复都调它。
    只有整串就是扩展名（如「.mp3」）时才原样返回，不把歌名清空。
    """
    s = str(name or "").strip()
    s2 = _AUDIO_EXT_TAIL.sub("", s).strip()
    return s2 or s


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
        return strip_audio_ext(m[0]), strip_audio_ext(m[1])
    # 4. 下划线：只在恰好一个下划线时当分隔符（多个下划线通常是歌名本身带的）
    if s.count("_") == 1:
        a, b = s.split("_", 1)
        if a.strip() and b.strip():
            return strip_audio_ext(a), strip_audio_ext(b)
    # 5. 拆不出来：整串当歌名
    return strip_audio_ext(s), ""

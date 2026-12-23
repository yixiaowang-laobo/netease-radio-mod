# -*- coding: utf-8 -*-
"""测试 nr/song_name.py 的 split_song_name 对玩家各种文件名写法的拆分能力。

（2026-12-18 起 split_song_name 收拢到 tools/nr/song_name.py 一份，
sync_radio.py 与 lyrics_pregen.py 都 import 它；这个测试直接 import 真源，
CI 的 .github/workflows/ci.yml 也会跑本文件。）
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from nr.song_name import split_song_name as f  # noqa: E402

CASES = [
    # (输入, 期望歌名, 期望歌手 或 None=不校验)
    ("10,000 Hours - Dan + Shay、Justin Bieber", "10,000 Hours", "Dan + Shay、Justin Bieber"),
    ("晴天 - 周杰伦", "晴天", "周杰伦"),
    ("01. 晴天 - 周杰伦", "晴天", "周杰伦"),
    ("01 晴天", "晴天", ""),
    ("05-晴天", "05-晴天", ""),          # 无空格的单横线不当分隔（可能是歌名）
    ("晴天(1)", "晴天", ""),
    ("晴天（副本）", "晴天", ""),
    ("稻香 [1]", "稻香", ""),
    ("晴天_周杰伦", "晴天", "周杰伦"),
    ("A_B_C", "A_B_C", ""),              # 多个下划线：歌名本身带的，不拆
    ("track 05 - 稻香 - 周杰伦", "稻香", "周杰伦"),
    ("Bohemian Rhapsody", "Bohemian Rhapsody", ""),
    ("Coldplay - Yellow", "Coldplay", "Yellow"),
    ("反方向的钟(Live) - 周杰伦", "反方向的钟(Live)", "周杰伦"),
    ("  空格歌名  ", "空格歌名", ""),
    ("", "", ""),
    ("---", "---", ""),
    ("03.", "03.", ""),
    ("周杰伦-晴天", "周杰伦-晴天", ""),   # 紧贴的横线不当分隔
    ("01、稻香 - 周杰伦", "稻香", "周杰伦"),
    ("1 稻香", "稻香", ""),
    # 2026-12-23：歌名 / 文件名尾部多余的音频扩展名要去掉（酷狗云歌单行 name 自带 .mp3）
    ("白日梦醒.mp3 - 陈小春", "白日梦醒", "陈小春"),
    ("白日梦醒.mp3 - 陈小春.mp3", "白日梦醒", "陈小春"),
    ("尘埃.mp3", "尘埃", ""),
    ("晴天 - 周杰伦.flac", "晴天", "周杰伦"),
    ("01. 晴天.mp3 - 周杰伦", "晴天", "周杰伦"),
    ("A.B.mp3 - 某人", "A.B", "某人"),          # 歌名里的点不当扩展名去掉
    ("白日梦醒.mp3(1)", "白日梦醒", ""),
]

fail = 0
for src, exp_t, exp_a in CASES:
    got_t, got_a = f(src)
    ok = (got_t == exp_t) and (got_a == exp_a)
    if not ok:
        fail += 1
    print("%s  %-42r -> (%r, %r)" % ("OK  " if ok else "FAIL", src, got_t, got_a))
    if not ok:
        print("      期望 (%r, %r)" % (exp_t, exp_a))

print("\n%d/%d 通过" % (len(CASES) - fail, len(CASES)))
sys.exit(1 if fail else 0)

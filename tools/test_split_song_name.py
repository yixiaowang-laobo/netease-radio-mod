# -*- coding: utf-8 -*-
"""测试 sync_radio.split_song_name 对玩家各种文件名写法的拆分能力。"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

# 只取需要的两个正则 + 函数，避免 import sync_radio 触发依赖
SRC = open(os.path.join(HERE, "sync_radio.py"), encoding="utf-8").read()
m = re.search(r"^_LEAD_TRACK_NO.*?^def track_filename", SRC, re.S | re.M)
block = m.group(0)
block = block[:block.rindex("def track_filename")]   # 去掉末尾那行残留

ns = {"re": re}
exec(compile(block, "<block>", "exec"), ns)
f = ns["split_song_name"]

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

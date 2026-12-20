# -*- coding: utf-8 -*-
"""玩家设置（pool_tracks / playlists / quality）持久化：写在 runner 目录下。

为什么放 runner 侧（2026-12-18 第一性原理复盘）：
  tools\\config.json 是跟着**包**走的（按 git 打包、.gitignore 排除），
  玩家解压新版本到新目录 -> install_mod.sync_config_paths 从 config.example.json
  重建 config.json -> pool_tracks 回到默认 30 -> 下一次 02 同步把池子从 100 缩回 30。
  这和歌曲池状态（.radio_state.json）是同一类问题：**玩家资产必须跟 runner 走**。
  pool_tracks 由 --pool / 面板「歌曲池 → 调整池大小」写入，写入即落这里；
  换包、删包、重装、换目录都不影响。config.json 里的 game_radio.pool_tracks
  降级为「没有 prefs 时的初始值」（安装器生成 config 时会用 prefs 的值回填）。

文件：<runner>\\.radio_prefs.json
  {
    "schema": "nr.radio_prefs.v1",
    "updated": "2026-12-18 15:00:00",
    "provider": "netease",           // 可选；netease / qq / kugou（v2.0 起，有则覆盖 config.json）
    "pool_tracks": 100,
    "playlists": ["fav", "daily"],   // 可选；有则覆盖 config.json（= 当前音源那份的镜像）
    "playlists_by_provider": {       // 可选；每个音源各自记住自己的歌单来源（面板「歌单来源」按音源分别保存）
      "netease": ["fav", "daily"], "qq": ["fav"], "kugou": ["collection_3_..."]
    },
    "quality": "exhigh"              // 可选；有则覆盖 config.json
  }

provider 为什么也放 runner 侧（v2.0）：它跟 pool_tracks 一样是「玩家的选择」——
玩家在网页面板里切到 QQ 音乐后，换新版本/换目录不该被打回网易云。
config.json 里的 provider 只是新装默认值；install_mod 回填时会用 prefs 的值覆盖。
"""
import json
import os
import time

PREF_NAME = ".radio_prefs.json"
PREF_SCHEMA = "nr.radio_prefs.v1"
POOL_MIN = 1
POOL_MAX = 5000

# 玩家设置里允许写进 .radio_prefs.json 的字段（文档用；load_prefs 原样读，不强制过滤）
PREF_KEYS = ("provider", "pool_tracks", "playlists", "playlists_by_provider", "quality")


def pref_path(runner):
    return os.path.join(runner, PREF_NAME) if runner else ""


def load_prefs(runner):
    """读 runner 下的设置；文件不存在/坏了都返回 {}（调用方回退到 config.json）。"""
    p = pref_path(runner)
    if not p or not os.path.isfile(p):
        return {}
    try:
        with open(p, "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def save_prefs(runner, data):
    """原子写（tmp + os.replace）。runner 无效返回 False。"""
    p = pref_path(runner)
    if not p:
        return False
    d = dict(data or {})
    d["schema"] = PREF_SCHEMA
    d["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)
    os.replace(tmp, p)
    return True

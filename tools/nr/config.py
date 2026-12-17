# -*- coding: utf-8 -*-
"""配置读写：config.json 与默认值深合并。"""
import copy
import json
import os

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(APP_DIR, "config.json")
CACHE_DIR = os.path.join(APP_DIR, "cache")
STATE_PATH = os.path.join(APP_DIR, "radio_state.json")

DEFAULTS = {
    "account": {"cookie": "", "uid": 0, "nickname": "", "vip": False, "vip_label": ""},
    # 歌单来源：fav=我喜欢的音乐, daily=每日推荐, all_mine=我创建的全部歌单, 或者直接写歌单数字 id
    # 默认同时取 fav + daily：只取「我喜欢的音乐」的话，歌单少的账号会填不满歌曲池；
    # 每日推荐有 ~30 首且每天刷新，能当兜底把池子慢慢补满。
    "playlists": ["fav", "daily"],
    "quality": "exhigh",          # standard / higher / exhigh / lossless
    "volume": 0.85,
    "duck": {
        "enabled": True,
        "level": 0.10,            # 电台播放时把游戏音量压到 10%
        "processes": ["vodka.exe", "game_scarlett_master.exe"],
    },
    "hotkeys": {
        "toggle": "ctrl+alt+r",
        "next": "ctrl+alt+n",
        "pause": "ctrl+alt+p",
        "mute": "ctrl+alt+b",
        "vol_down": "ctrl+alt+down",
        "vol_up": "ctrl+alt+up",
    },
    "overlay": {"pos": "bottom-right", "scale": 1.0, "margin": 34},
    "autostart": True,            # 启动电台程序后立即开始播放
    "play_trial": False,          # 非黑胶账号是否播放试听片段
    "cache_max_mb": 800,

    # 游戏内网易云电台（VISE + GTA6 Custom Radio）：把随机歌曲同步进游戏电台的 music 文件夹
    # 注意：这里只放通用默认值，不写任何本机绝对路径（别人机器上也能直接用）。
    # 具体路径由 follow_launcher 自动检测 VODKA 启动器配置里的 larpExe 得到；
    # 若确实需要额外目录，请在各自机器的 config.json 里填 music_dir / extra_music_dirs。
    "game_radio": {
        "music_dir": "",             # 留空 = 只按 follow_launcher 自动检测
        "follow_launcher": True,     # 跟随 VODKA 启动器配置里的 larpExe 所在 runner 目录
        "extra_music_dirs": [],      # 其它也装了电台的 runner 目录（一起同步，可选）
        "playlists": ["fav", "daily"],   # 同上方 playlists 写法；留空则沿用 "playlists"
        "pool_tracks": 30,      # 歌曲池保持多少首（多了自动删最旧的）
        "quality": "exhigh",    # standard / higher / exhigh / lossless
    },
}


def _merge(base, over):
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config():
    data = {}
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            data = {}
    return _merge(DEFAULTS, data)


def save_config(cfg):
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CONFIG_PATH)

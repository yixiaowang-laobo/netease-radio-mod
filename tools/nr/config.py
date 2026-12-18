# -*- coding: utf-8 -*-
"""配置读写：config.json 与默认值深合并。"""
import copy
import json
import os

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(APP_DIR, "config.json")

DEFAULTS = {
    # 音源：全局单选一个。netease=网易云音乐（默认）/ qq=QQ 音乐 / kugou=酷狗音乐
    # （玩家实际用的值存在 runner 下的 .radio_prefs.json 的 provider，这里只是新装默认值）
    "provider": "netease",
    "account": {"cookie": "", "uid": 0, "nickname": "", "vip": False, "vip_label": ""},
    # 歌单来源：fav=我喜欢的音乐, daily=每日推荐, all_mine=我创建的全部歌单, 或者直接写歌单 id
    # 默认同时取 fav + daily：只取「我喜欢的音乐」的话，歌单少的账号会填不满歌曲池；
    # 每日推荐有 ~30 首且每天刷新，能当兜底把池子慢慢补满。
    "playlists": ["fav", "daily"],
    "quality": "exhigh",          # standard / higher / exhigh / lossless
    "volume": 0.85,

    # 游戏内网易云电台（VISE + GTA6 Custom Radio）：把随机歌曲同步进游戏电台的 music 文件夹
    # 注意：这里只放通用默认值，不写任何本机绝对路径（别人机器上也能直接用）。
    # 具体路径由 follow_launcher 自动检测 VODKA 启动器配置里的 larpExe 得到；
    # 若确实需要额外目录，请在各自机器的 config.json 里填 music_dir / extra_music_dirs。
    "game_radio": {
        "music_dir": "",             # 留空 = 只按 follow_launcher 自动检测
        "follow_launcher": True,     # 跟随 VODKA 启动器配置里的 larpExe 所在 runner 目录
        "extra_music_dirs": [],      # 其它也装了电台的 runner 目录（一起同步，可选）
        "playlists": ["fav", "daily"],   # 同上方 playlists 写法；留空则沿用 "playlists"
        "pool_tracks": 30,      # 歌曲池保持多少首（多了自动删最旧的）。⚠ 玩家实际值存在 runner 下的 .radio_prefs.json（nr/prefs.py），这里只是新装的初始值
        "quality": "exhigh",    # standard / higher / exhigh / lossless
    },
}

# 2026-12-18 清理：这些字段属于早期「外挂 HUD 版电台」的遗留，全仓库没有任何代码读它们
# （play_trial 已硬编码 False，见 sync_radio.py 的 song_url 调用），
# 留在 config 里只会让人以为改它们有用。load_config 时顺手从旧 config.json 里摘掉。
ZOMBIE_KEYS = ("duck", "hotkeys", "overlay", "autostart", "play_trial", "cache_max_mb")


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
    if isinstance(data, dict):
        for k in ZOMBIE_KEYS:
            data.pop(k, None)
    return _merge(DEFAULTS, data)


def save_config(cfg):
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CONFIG_PATH)

# -*- coding: utf-8 -*-
r"""GTA6 Custom Radio 插件补丁工具：菜单汉化 + 稳定性补丁（原位替换，不改文件大小，可还原/可重建）。

本仓库同时保存两份 asi：
    mod/plugins/gta6-custom-radio.asi.orig  —— 官方 Custom Radio 1.7.3 原版（未改动，是补丁的“源”）
    mod/plugins/gta6-custom-radio.asi       —— 本脚本的生成产物（安装/部署实际用的是它）

常用命令（在仓库根目录执行）：
    python tools\localize_custom_radio.py --build     # 由 .orig 重新生成仓库里的 .asi（改完 MAPPING/补丁逻辑必跑）
    python tools\localize_custom_radio.py --dry-run   # 只报告：给本机 runner 打补丁会发生什么
    python tools\localize_custom_radio.py             # 自动探测本机 runner 并打补丁（备份 .orig，幂等）
    python tools\localize_custom_radio.py --reset     # 用 runner 里的 .asi.orig 还原
    python tools\localize_custom_radio.py --target "D:\...\VODKA"   # 手动指定 runner 目录（可多次）
    python tools\localize_custom_radio.py --search "D:\Games"       # 额外扫描一个根目录找 runner

补丁内容（依次叠加到原版 asi 上）：
  1. 菜单文案汉化（MAPPING，原位 UTF-8 替换，394 处）
  2. HUD 超时 120ms -> 400ms（修轮盘 HUD 闪烁）
  3. 轮盘输入门限 120ms -> 400ms（两处 cave；修 X/B 按键不灵。勿改回 NOP jae）
  4. 稳定期 fresh 门限 80ms -> 400ms（cave；修偶现吞键）
  5. pause_row::install 入口 ret（撤暂停菜单「网络电台设置」入口，修设置串页）
  6. shuffle 键响应禁用（je→jmp）：控制面板「打开歌单 START」行借用 shuffle 绑定（radio.ini pad_shuffle=START）
  7. 电台时钟续播禁用（jbe→jmp）：离开期间的电台时钟不再补进度（切回时的行为由补丁 11/13/18 接管：离开超过 1 秒再切回换新歌从头播）
  8. 快进快退禁用（seek_by 入口 ret）：LT/RT 与键盘 O/U 不再快进快退（LT/RT 改归歌词速度微调）
  9. （已撤销）控制面板隐藏「快进 / 快退」两行 —— 现在复用成「加快歌词 RT / 减慢歌词 LT」两行
 10. 歌曲进度条两端的 LT/RT 提示隐藏（fm::hud::triggers 两个实例化入口 ret）
 11. 恢复块 target 归零（需 radio.ini radio_clock=1；补丁 13 之后恢复块永远走「换下一首」，这条留作 length==0 兜底）
 12. （已撤销）取消恢复块「离开 >= 3 秒」门槛 —— 会导致换歌分支每轮循环重复进入、歌曲不停切换
 18. 恢复块「离开 >= 3 秒」门槛降到 1 秒：只把 `comisd` 比较的操作数改指向 .rdata 里的 double 1.0（不动 1.0/3.0 常量本身）
 13. 切到云电台时换一首新歌从头播：永远走「换下一首」分支（jb → NOP）+ 溢出量清零（shuffle=1 → 随机新歌）
 14. 自行车/头盔电台兼容：5 处读取 g_custom_live 改为 g_custom_here（轮盘控制面板 / 标题 / B·X 切歌 / 轮盘音量 / 歌名进度条）
 15. 游戏内歌单点歌：worker 主循环钩子读 scripts\.data\netease_playlist.json 的 play_request，
     在 files_/order 里定位目标文件并设 order_pos + station_gen_++ → 播指定曲目（cave 复用 pause_row 函数体）
 16. toggle 键响应禁用（je→jmp）：控制面板「长按调整歌词 View」行借用 toggle 绑定（radio.ini pad_toggle=BACK）
 17. 播放/暂停键响应禁用（je→jmp）：控制面板「开关歌词」行借用 pause 绑定（radio.ini key_pause=INSERT / pad_pause=Y；
     MAPPING "Play / pause" → 「开关歌词」），Y / Insert 交给歌词脚本开关歌词
"""
import argparse
import hashlib
import os
import struct
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))        # <repo>/tools
if HERE not in sys.path:
    sys.path.insert(0, HERE)
PKG_ROOT = os.path.dirname(HERE)                          # 仓库根
REPO_ORIG = os.path.join(PKG_ROOT, "mod", "plugins", "gta6-custom-radio.asi.orig")
REPO_ASI = os.path.join(PKG_ROOT, "mod", "plugins", "gta6-custom-radio.asi")
ASI_REL = os.path.join("plugins", "gta6-custom-radio.asi")

# 英文原文 -> 中文译文（译文 UTF-8 字节数必须 <= 原串可用空间，由脚本校验）
MAPPING = {
    # ---- 选项卡 ----
    "Playback & volume": "播放与音量",
    "Music sources": "音乐来源",
    "World radios": "世界电台",
    "Wheel & appearance": "轮盘与外观",
    "Controller - Radio wheel": "手柄电台轮盘",
    "Keyboard shortcuts": "键盘快捷键",
    "Controller - Anytime": "手柄-随时",
    "Advanced settings": "高级设置",
    # ---- 按钮 / 短标签 ----
    "Refresh list": "刷新列表",
    "Local Files": "本地文件",
    "YouTube Links": "YouTube链接",
    "Remove link": "移除链接",
    "Retry link": "重试",
    "Built-in stations": "内置电台",
    "Custom Radio": "云电台",
    "Custom Radio Settings": "云电台设置",
    "CUSTOM RADIO SETTINGS": "云电台设置",
    "CUSTOM RADIO CONTROLS": "云电台控制",
    "RADIO CONTROLS": "电台控制",
    "NOW PLAYING": "正在播放",
    "Now Playing": "正在播放",
    "Now Playing time (ms)": "正在播放(ms)",
    "Cache size (MiB)": "缓存大小(MiB)",
    "Open Spotify if closed": "Spotify未开时打开",
    "Spotify boost": "Spotify增益",
    # 「开关歌词」行：借用播放/暂停行（radio.ini key_pause=INSERT / pad_pause=Y；插件暂停响应已由补丁 17 禁用）
    "Play / pause": "开关歌词",
    "Next track": "下一首",
    "Previous track": "上一首",
    "Volume up": "音量加",
    "Volume down": "音量减",
    "Next source": "换音源",
    "Previous source": "上一音源",
    "Toggle Custom": "开关电台",
    # 这两个串只被 controls_list() 引用（已反汇编确认），控制面板上就显示成歌词速度两行：
    # 「加快歌词 RT」「减慢歌词 LT」——LT/RT 已不再快进快退（补丁 8 seek_by 入口 ret），
    # 改由 mod/scripts/netease_lyrics.luau 在轮盘打开时读扳机调歌词速度偏移。
    "Seek forward": "加快歌词",
    "Seek back": "减慢歌词",
    "Wheel volume up": "轮盘音量+",
    "Wheel volume down": "轮盘音量-",
    "Next source (wheel)": "换音源(轮盘)",
    "Next song (wheel)": "下一首(轮盘)",
    "Previous song (wheel)": "上一首(轮盘)",
    "Radio wheel": "电台轮盘",
    "When game radio is off": "游戏电台关闭时",
    "Desktop app": "桌面端",
    "Web player": "网页端",
    "Per track": "每首",
    "Per album": "按专辑",
    "On radio changes": "换台时",
    "Every song": "每首歌",
    "Any taste": "不限",
    "Volume step (%)": "音量步进(%)",
    # 控制面板「打开歌单」行：借用 shuffle 绑定行（"Toggle shuffle" → 「打开歌单」，
    # radio.ini 里 pad_shuffle=START 让它显示成「打开歌单  Menu」），插件的 shuffle 键响应已禁用
    # （见 apply_all 的 SHUF_OFF 补丁），START 交给 VISE 歌单脚本（仅电台在播时打开歌单）。
    "Toggle shuffle": "打开歌单",
    # 控制面板「长按调整歌词」行：借用 toggle 绑定行（"Toggle Custom Radio" → 「长按调整歌词」，
    # radio.ini 里 pad_toggle=BACK 让它显示成「长按调整歌词  View」）；插件 toggle 键响应已禁用
    # （补丁 16），BACK 长按交给 VISE 歌词脚本（0.8s 进出歌词调整模式）。
    "Toggle Custom Radio": "长按调整歌词",
    "Toggle Custom Radio": "长按调整歌词",
    "Music boost": "音乐增益",
    "Loudness mode": "响度模式",
    "Target loudness": "目标响度",
    "Seek step (seconds)": "快进步长(秒)",
    "Wheel volume controls": "轮盘音量控制",
    "Next song": "下一首",
    "Previous song": "上一首",
    # ---- 设置标签 ----
    "Station name": "电台名称",
    "Station icon": "电台图标",
    "Station activation mode": "电台激活方式",
    "Custom logo filename": "自定义图标名",
    "Mute game radio": "静音游戏电台",
    "Show song details": "显示歌曲",
    "Show song": "显示歌曲",
    "Show song details ": "显示歌曲",
    "Wheel text template": "轮盘文字模板",
    "Maximum title length": "标题最大长度",
    "Show progress bar": "显示进度条",
    "Show radio controls": "显示电台控件",
    "Controller icons": "手柄图标",
    "Volume step": "音量步进",
    "Volume indicator duration (s)": "音量条时长(秒)",
    "Play outside car": "车外播放",
    "Outside car range (metres)": "车外范围(米)",
    "Outside volume": "车外音量",
    "Car muffle": "车外闷音",
    "Play from radios": "电台播放",
    "Speaker range (metres)": "喇叭范围(米)",
    "Radio volume": "电台音量",
    "Spatial sound": "空间音效",
    "Youtube auto download": "YouTube自动下载",
    "Youtube auto update": "YouTube自动更新",
    "YouTube cache size": "YouTube缓存",
    "Spotify player": "Spotify播放",
    "Spotify boost (dB)": "Spotify增益(dB)",
    "Apple Music (experimental build)": "Apple Music(实验版)",
    "Apple Music player": "Apple Music播放",
    "Open Apple Music if closed": "Apple Music未开时打开",
    "Speaker bar x": "喇叭条 X",
    "Speaker bar y": "喇叭条 Y",
    "Game media volume channel": "游戏媒体音量通道",
    "Wheel bar: horizontal position": "轮盘进度条:水平位置",
    "Wheel bar: vertical position": "轮盘条:垂直位置",
    "Bar width": "条宽",
    "Bar height": "条高",
    "Bar text": "字号",
    "Bar color": "颜色",
    "Now playing left edge": "播放卡左边缘",
    "Now playing bottom edge": "播放卡底边缘",
    "Vol bar height": "音量条高",
    "Now Playing duration (seconds)": "正在播放时长(秒)",
    "Music boost (dB)": "音乐增益(dB)",
    "Target loudness (LUFS)": "目标响度(LUFS)",
    "Silence the original station": "静音原电台",
    "Use custom station text": "使用自定义台名",
    "Genre filter": "风格过滤",
    "Custom Radio chance": "电台出现几率",
    "Even out song volume": "均衡歌曲音量",
    "Pause when unfocused": "失焦时暂停",
    "Radio Clock": "电台时钟",
    "Toggle Custom Radio": "长按调整歌词",
    # ---- 键位标签 ----
    "Keyboard: toggle": "键盘: 开关",
    "Keyboard: pause": "键盘: 暂停",
    "Keyboard: next track": "键盘: 下一首",
    "Keyboard: prev track": "键盘: 上一首",
    "Keyboard: vol up": "键盘: 音量+",
    "Keyboard: vol down": "键盘: 音量-",
    "Keyboard: scrub fwd": "键盘: 快进",
    "Keyboard: scrub back": "键盘: 快退",
    "Keyboard: shuffle": "键盘: 随机",
    "Keyboard: next source": "键盘: 下一音源",
    "Keyboard: prev source": "键盘: 上一音源",
    "Controller: toggle": "手柄: 开关",
    "Controller: pause": "手柄: 暂停",
    "Controller: next track": "手柄: 下一首",
    "Controller: prev track": "手柄: 上一首",
    "Controller: vol up": "手柄: 音量+",
    "Controller: vol down": "手柄: 音量-",
    "Controller: shuffle": "手柄: 随机",
    "Controller: wheel vol up": "手柄: 轮盘音量+",
    "Controller: wheel vol down": "手柄: 轮盘音量-",
    "Controller: next song on wheel": "手柄: 轮盘下一首",
    "Controller: previous song on wheel": "手柄: 轮盘上一首",
    "Controller: wheel source": "手柄: 轮盘音源",
    "Controller: next source": "手柄: 下一音源",
    "Controller: prev source": "手柄: 上一音源",
    # ---- 动态前缀 ----
    "Volume down: ": "音量减: ",
    "Volume up: ": "音量加: ",
    "Step: ": "步进: ",
    "Wheel shortcut: ": "轮盘快捷键: ",
    "Current: ": "当前: ",
    "Default: ": "默认: ",
    "No boost: ": "无增益: ",
    "New: ": "新值: ",
    "New name: ": "新名称: ",
    "New value: ": "新值: ",
    "Range: ": "范围: ",
    "Character: ": "字符: ",
    "Save: ": "保存: ",
    "Source: ": "来源: ",
    "Play a song in ": "播放歌曲于 ",
    "Open ": "打开 ",
    "Added to Custom: ": "已加入电台: ",
    "Removed from Custom: ": "已移出电台: ",
    "Back on Custom: ": "回到电台: ",
    # ---- 说明（选项卡/滑块下的小字）----
    "Adjust the volume of Custom Radio.": "调整云电台的音量。",
    "Adjust the volume of built-in stations only.": "仅调整内置电台音量。",
    "Play local, YouTube and Plex songs in random order.": "随机播放本地、YouTube 和 Plex 歌曲。",
    "Spotify follows this setting if its player supports shuffle.": "Spotify 播放器支持时也会随机播放。",
    "Let songs continue when you tune away or move out of range.": "切台或离开范围时继续播放。",
    "Does not affect Spotify or live streams.": "不影响 Spotify 或直播流。",
    "Pause Custom Radio when you switch to another app.": "切到其他应用时暂停云电台。",
    "Reduce volume differences between songs.": "减小歌曲之间的音量差异。",
    "Applies to local, YouTube and Plex music from the next track. Spotify uses its own volume settings.": "从下一首起对本地、YouTube、Plex 生效；Spotify 用自身设置。",
    "Choose Custom on the wheel, by shortcut, or when Radio Off is selected.": "选择在轮盘选台、快捷键或电台关闭时启用。",
    "Change the name shown on the radio wheel.": "修改电台轮盘显示的名称。",
    "Reopen the radio wheel to see the new name.": "重开电台轮盘查看新名称。",
    "Play through the game's speakers": "通过游戏扬声器播放",
    "Uses the game's speakers and effects instead of the mod's own player.": "使用游戏扬声器与音效，而非插件播放器。",
    "Make Custom Radio louder or quieter through the game speakers.": "调整经游戏扬声器播放时的响度。",
    "Loud peaks are softened to prevent distortion.": "压低峰值以防爆音。",
    "Set how loud songs should sound after volume adjustment.": "设定音量调整后的目标响度。",
    "Values closer to zero are louder. Takes effect on the next track.": "越接近 0 越响，下一首生效。",
    "Choose how to even out song volume.": "选择均衡歌曲音量的方式。",
    "Starts with the next track.": "从下一首开始生效。",
    "Choose which cars and places can play Custom Radio.": "选择哪些车辆和场所有机会播放云电台。",
    "Off: Only you can tune in.": "关闭：仅你自己能收听。",
    "Set how often cars and places choose Custom Radio.": "设置车辆和场所选择云电台的频率。",
    "Does not change fixed stations or radios already playing.": "不影响固定电台或正在播放的电台。",
    "Removes stock songs from the copied station in own-player mode.": "自播放模式下屏蔽复制电台的原有歌曲。",
    "Gives Custom its own name and song text on the radio wheel.": "让电台在轮盘显示自己的名称和歌曲信息。",
    "Chooses the built-in logo to use if a custom image is not loaded.": "未加载自定义图片时使用的内置图标。",
    "Image in the radio folder. Leave blank to use the built-in icon.": "电台目录中的图片，留空用内置图标。",
    "Loaded at startup. Without a personal logo.png, the default uses the bundled CUSTOM artwork.": "启动时加载；无 logo.png 时默认用内置图。",
    "Quiets the car's built-in radio while the mod's own player is active.": "插件播放时压低车内原电台音量。",
    "Show the song title and artist below the station name.": "在电台名下方显示歌名和歌手。",
    "Reopen the radio wheel to see the change.": "重开电台轮盘查看变化。",
    "Allows song information in the main label via the wheel text template.": "允许通过轮盘模板在主标签显示歌曲信息。",
    "Formats the main wheel label with station name, song or artist.": "用台名、歌名或歌手格式化轮盘主标签。",
    "Limits wheel track text length. Zero removes the limit.": "限制轮盘歌曲文字长度，0 为不限。",
    "Turn Custom Radio on or off in a vehicle.": "在车内开关云电台。",
    "Pause or resume playback while tuned to Custom Radio.": "收听云电台时暂停或继续。",
    "Skip to the next song while tuned to Custom Radio.": "收听云电台时切到下一首。",
    "Go back to the previous song while tuned to Custom Radio.": "收听云电台时切到上一首。",
    "Raise the volume of Custom Radio by 5 points.": "将云电台音量调高 5。",
    "Built-in stations are not affected.": "不影响内置电台。",
    "Lower the volume of Custom Radio by 5 points.": "将云电台音量调低 5。",
    "Turn shuffle on or off without changing your saved setting.": "显示或关闭屏幕歌词，不改保存的设置。",
    "Also works with Spotify if the player supports shuffle.": "Spotify 播放器支持时同样有效。",
    "Set how far a full trigger press skips through a song.": "设置一次满行程按键的快进幅度。",
    "Not available for live streams.": "直播流不可用。",
    "Hold to skip forward one second at a time.": "按住以每秒快进。",
    "Open the radio wheel or speaker screen while Custom Radio is playing. Not available for live streams.": "播放时打开轮盘或扬声器界面；直播流不可用。",
    "Hold to rewind one second at a time.": "按住以每秒后退。",
    "Show song progress on the radio wheel and speaker screens.": "在轮盘和扬声器界面显示歌曲进度。",
    "Only appears when the song length is known.": "仅在已知歌曲长度时显示。",
    "Choose when to show the song title and artist.": "选择何时显示歌名和歌手。",
    "Every song: Also when a new song starts on Custom Radio.": "每首歌：新歌开始时也显示。",
    "Set how long Now Playing stays on screen before fading.": "设置正在播放提示的停留时间。",
    "Only applies when Now Playing is on.": "仅在开启正在播放提示时生效。",
    "Position of the card's left edge as a fraction of the screen width.": "播放卡左边缘位置（屏幕宽度比例）。",
    "Preferred bottom edge as a fraction of screen height.": "首选底边位置（屏幕高度比例）。",
    "Moves up to clear the controls or a detected HUD panel.": "自动上移避开控件或 HUD。",
    "Horizontal start of the wheel progress bar, relative to screen width.": "轮盘进度条水平起点（屏幕宽度比例）。",
    "Vertical position of the wheel progress bar, relative to screen height.": "轮盘进度条垂直位置（屏幕高度比例）。",
    "Width of the wheel progress bar as a fraction of screen width.": "轮盘进度条宽度（屏幕宽度比例）。",
    "Thickness of the wheel progress bar as a fraction of screen height.": "轮盘进度条粗细（屏幕高度比例）。",
    "Size of the progress bar's time labels, relative to screen height.": "进度条时间文字大小（屏幕高度比例）。",
    "Progress fill color: RRGGBB, or RRGGBBAA to include opacity.": "进度条填充色：RRGGBB 或 RRGGBBAA。",
    "Adjust the volume on the radio wheel or a speaker screen.": "在电台轮盘或扬声器界面调节音量。",
    "Custom Radio and built-in stations keep separate volume levels.": "云电台与内置电台音量相互独立。",
    "Show shortcuts on the radio wheel and speaker screens.": "在轮盘和扬声器界面显示快捷键。",
    "Only assigned controls are shown.": "仅显示已绑定的控件。",
    "Choose which controller icons to show.": "选择显示哪些手柄图标。",
    "Automatic follows the controller in use. Changing the icons does not change your controls.": "自动跟随当前手柄；换图标不影响操作。",
    "Raise the volume of the current station.": "调高当前电台音量。",
    "Works on the radio wheel and speaker screens. Hold to repeat.": "在轮盘和扬声器界面可用，按住连发。",
    "Lower the volume of the current station.": "调低当前电台音量。",
    "Set how much each press changes the volume on the radio wheel.": "设置轮盘上每次调节的音量幅度。",
    "Also applies to speakers. Other volume shortcuts always change the volume by 5 points.": "扬声器同样适用；其他音量快捷键固定 ±5。",
    "Height of the wheel volume indicator relative to screen height.": "轮盘音量条高度（屏幕高度比例）。",
    "Seconds the bar stays on the open wheel before a half-second fade.": "音量条停留秒数（随后淡出）。",
    "Keeps Custom audible after you exit the car in own-player mode.": "自播放模式下下车后继续播放。",
    "Controls how far Custom carries from your car in own-player mode.": "设置自播放模式下车的传播距离。",
    "Sets the level just outside your car in own-player mode.": "设置车外紧邻处的音量。",
    "Controls how muffled your car radio sounds outside in own-player mode.": "设置车外听到的电台闷音程度。",
    "Plays from nearby speakers tuned to Custom in own-player mode.": "自播放模式下由附近同台扬声器播放。",
    "Controls how far Custom carries from speakers in own-player mode.": "设置自播放模式下扬声器的传播距离。",
    "Sets the level next to a world speaker in own-player mode.": "设置世界扬声器旁的音量。",
    "Simulates direction and extra muffling in own-player mode.": "自播放模式下模拟方向与额外闷音。",
    "Downloads missing helper tools for YouTube playback.": "下载 YouTube 播放所需的辅助工具。",
    "Checks for a newer YouTube downloader when the game starts.": "游戏启动时检查新版 YouTube 下载器。",
    "Set how much disk space YouTube can use to save music.": "设置 YouTube 音乐占用的磁盘上限。",
    "Set to 0 to stop saving new downloads. Existing files are kept and playback continues.": "设为 0 停止保存新下载，已有文件保留。",
    "Skip to the next song on the Custom Radio wheel or speaker screen.": "在云电台轮盘或扬声器界面切到下一首。",
    "Play the previous song on the Custom Radio wheel or speaker screen.": "在云电台轮盘或扬声器界面切到上一首。",
    "Switch to the next music source on the wheel or speaker screen.": "在轮盘或扬声器界面切到下一音源。",
    "Requires at least two sources on Custom Radio.": "需要至少两个音源。",
    "Switch to the next music source on Custom Radio.": "在云电台切到下一音源。",
    "Requires at least two music sources.": "需要至少两个音源。",
    "Switch to the previous music source on Custom Radio.": "在云电台切到上一音源。",
    "Add Spotify to your music sources.": "将 Spotify 添加到音源。",
    "If Spotify is selected, turning it off switches to another source.": "选中 Spotify 时关闭会切到其他音源。",
    "Automatic tries the desktop app first, then an open web player.": "自动模式先试桌面端，再试网页端。",
    "Applies next time you select Spotify.": "下次选择 Spotify 时生效。",
    "Open the desktop app if it is closed when you select Spotify.": "选择 Spotify 时若桌面端未开则启动。",
    "This never opens a browser.": "不会打开浏览器。",
    "Adjust Spotify volume after automatic leveling.": "在自动均衡后调整 Spotify 音量。",
    "Only affects the desktop app when its audio plays through the game.": "仅在桌面端声音经游戏输出时生效。",
    "Adds Apple Music if the mod was built with experimental support.": "若插件为实验版则添加 Apple Music。",
    "Chooses which Apple Music app or web session to control.": "选择要控制的 Apple Music 应用或网页会话。",
    "Opens Apple Music when its source is selected and no player is open.": "选择该音源且无播放器时打开 Apple Music。",
    "Horizontal position of the progress bar on speaker screens.": "扬声器界面进度条的水平位置。",
    "Vertical position of the progress bar on speaker screens.": "扬声器界面进度条的垂直位置。",
    "Internal mixer channel for the Media slider. Minus one disables the hook.": "Media 滑块的内部混音通道，-1 禁用。",
    # ---- 反馈 / 错误提示 ----
    "Saved. Takes effect after restart.": "已保存，重启后生效。",
    "Could not load your settings. Close and reopen this menu.": "无法加载设置，请关闭菜单后重开。",
    "Enter a single line of up to 1024 bytes.": "输入一行，最多 1024 字节。",
    "Shortcut recorded. Select Save to keep it.": "已记录快捷键，选“保存”保留。",
    "Unsupported shortcut. Choose Record again.": "不支持的快捷键，请重新录制。",
    "Enter a number from ": "输入数字，范围 ",
    "Use six or eight hex digits, for example FD8AB4.": "使用 6 或 8 位十六进制，如 FD8AB4。",
    "Enter a filename only, without a folder path.": "只输入文件名，不要带目录路径。",
    "Enter a station name.": "输入电台名称。",
    "Invalid value. Check the format and try again.": "数值无效，请检查格式后重试。",
    "No changes.": "无更改。",
    "Browse your songs, open the music folder or remove a song from your library.": "浏览歌曲、打开音乐目录或移除歌曲。",
    "Applies the next time a station is chosen.": "下次选择电台时生效。",
    "Custom station text is off. The wheel will keep its original text.": "自定义电台文字已关闭，轮盘将保留原文字。",
    "Assign the button only, not the one that opens the wheel.": "只绑定该键，不要绑打开轮盘的键。",
    "Works without opening the wheel.": "无需打开轮盘即可生效。",
    'Turn on "Wheel volume controls" first.': "请先开启“轮盘音量控制”。",
    'Turn on "Even out song volume" in Playback.': "请在播放页开启“均衡歌曲音量”。",
    "Turn on Spotify in Sources.": "请在音源页开启 Spotify。",
    "Set Player to Automatic or Desktop app.": "将播放器设为自动或桌面端。",
    "Custom Radio already plays when the car radio is off.": "车内电台关闭时云电台已可播放。",
    "Game audio is starting. Reopen Settings in a moment.": "游戏音频启动中，请稍后重开设置。",
    "Only available when music plays through the game.": "仅当音乐经游戏播放时可用。",
    "Set the genre filter to Any taste first.": "请先将风格过滤设为不限。",
    "The game could not get audio from the Spotify app.": "游戏无法获取 Spotify 的音频。",
    "Select for presets or an exact size.": "选择预设或精确大小。",
    "Select to enter a time in seconds.": "选择以输入秒数。",
    "Select to enter an exact value.": "选择以输入精确数值。",
    "The closest allowed value is shown. Your original setting has not changed.": "已显示最接近的允许值，原设置未变。",
    "Restart the game for this change to take effect.": "重启游戏后生效。",
    "Settings unavailable.": "设置不可用。",
    "Could not restore defaults. ": "无法恢复默认值。",
    "Default restored.": "已恢复默认值。",
    "Defaults restored for this tab.": "此页已恢复默认值。",
    "Add songs to this folder, then refresh the list.": "把歌放入目录后刷新列表。",
    "Open music folder": "打开音乐目录",
    "Check for new or removed links.": "检查新增或移除的链接。",
    "Check for new or removed songs.": "检查新增或移除的歌曲。",
    "Open the music folder to add songs, then refresh the list.": "打开音乐目录添加歌曲后刷新列表。",
    "Go back to the previous part of the list.": "返回列表上一部分。",
    "No links yet": "暂无链接",
    "No music found": "未找到歌曲",
    "Previous links": "上一页链接",
    "Previous songs": "上一页歌曲",
    "Select to check the link or remove it.": "选择以检查或移除链接。",
    "Select to manage this song.": "选择以管理此歌曲。",
    "Show the next part of the list.": "显示列表下一部分。",
    "More links": "更多链接",
    "More songs": "更多歌曲",
    "Source limit reached. Remove an unused source and restart the game.": "音源已达上限，移除不用的音源并重启游戏。",
    "Ready to play.": "可播放。",
    "Checking link...": "正在检查链接...",
    "Remove this link? Music already saved on disk will stay there.": "移除此链接？已保存的音乐会保留。",
    "Move this song to removed-music? To restore it, move it back to the music folder.": "移入 removed-music？移回 music 即可恢复。",
    "Confirm removal": "确认移除",
    "Move song": "移动歌曲",
    "Return to list": "返回列表",
    "Remove link...": "移除链接...",
    "Remove song...": "移除歌曲...",
    "List refreshed.": "列表已刷新。",
    "This song is no longer available. Refresh the list.": "歌曲已不可用，请刷新列表。",
    "Moved to removed-music.": "已移到 removed-music。",
    "Release all buttons, then press and release the new button or combination.": "松开所有按键，再按新按键或组合。",
    "Release all keys, then press the new key.": "松开所有按键，再按新键。",
    "Press your buttons": "请按手柄按键",
    "Press a key": "请按键",
    "Remove this shortcut?": "移除此快捷键？",
    "Remove shortcut": "移除快捷键",
    "Try again": "重试",
    "Choose a button or press several buttons together.": "选择一个按键或同时按多键。",
    "Choose a new key for this action.": "为此操作选择新按键。",
    "Change button": "更改按键",
    "Change key": "更改按键",
    "Enter a name": "输入名称",
    "Paste name": "粘贴名称",
    "Esc: Cancel": "Esc: 取消",
    "Not set": "未设置",
    "Enter a number": "输入数字",
    "Fine adjustment": "精细调整",
    "Insert character": "插入字符",
    "Restore default": "恢复默认",
    "Copy one line of text first.": "请先复制一行文字。",
    "That shortcut is not supported. Try another.": "不支持该快捷键，请换一个。",
    "Unsupported text encoding. File was not changed.": "不支持的文本编码，文件未修改。",
    "File changed or is unreadable. Reopen the menu and try again.": "文件已变或无法读取，请重开菜单再试。",
    "Could not create a temporary file.": "无法创建临时文件。",
    "Save failed. Check file access or reopen after an external edit.": "保存失败，请检查文件权限或重开。",
    "Changed outside the menu. Close and reopen.": "文件被外部修改，请关闭并重开。",
    "No free slot": "无空位",
    "That YouTube link didn't work (private, removed, or not a video / playlist)": "该 YouTube 链接不可用（私密、已删或非视频/歌单）。",
    "Saved in youtube.txt. Restart after removing unused sources to free a slot.": "已存入 youtube.txt；删掉不用的音源并重启可腾空位。",
    "Reading the new link in youtube.txt...": "正在读取 youtube.txt 的新链接...",
    "No room for Spotify. Remove an unused source and restart the game.": "无空位给 Spotify，移除不用的音源并重启。",
    "Add another music source before turning off Spotify.": "关闭 Spotify 前请先添加其他音源。",
    "Could not load your radio settings.": "无法加载电台设置。",
    "This setting is managed in radio.ini.": "此设置由 radio.ini 管理。",
    "Invalid setting.": "无效设置。",
    "Copy a YouTube or YouTube Music video or playlist link first.": "请先复制 YouTube 视频或歌单链接。",
    "Could not load your YouTube links.": "无法加载 YouTube 链接。",
    "That YouTube link is already saved.": "该 YouTube 链接已保存。",
    "Remove an unused source, restart the game and add the link again.": "移除不用的音源并重启后再添加。",
    "Link added. Checking it now.": "链接已添加，正在检查。",
    "Could not open the removed-music folder.": "无法打开 removed-music 目录。",
    "Could not prepare the move.": "无法准备移动。",
    "Could not move the song into removed-music. The file was left in place.": "无法移入 removed-music，文件保持原位。",
    "Song moved, is missing, or is in use. Select it again when ready.": "歌曲已移动、丢失或被占用，请重试。",
    "This song changed after selection. Nothing was moved.": "歌曲在选择后改变，未移动。",
    "Music folder not found.": "未找到音乐目录。",
    "Opened your music folder.": "已打开音乐目录。",
    "Could not open the music folder.": "无法打开音乐目录。",
    "This entry can be edited directly in youtube.txt.": "此项可在 youtube.txt 中直接编辑。",
    "This link has changed or was removed. Refresh the list.": "链接已变或已移除，请刷新列表。",
    "Link removed. Downloaded music was kept.": "链接已移除，已下载音乐保留。",
    "Local Music added to Custom": "本地音乐已加入电台",
    "MISSING, hook turned off": "缺失，Hook 已关闭",
    "Custom plays from a radio near you": "由附近电台播放",
    "Custom Radio idle: incomplete Frontier script host. Repair the runner before using the radio.": "云电台待机：脚本宿主不完整，请修复 runner。",
    "Custom Radio idle: integrated host requires its plugins folder and built-in radio off.": "云电台待机：集成宿主需要 plugins 目录并关闭内置电台。",
    "Pick Custom on the radio wheel in a vehicle.": "在车内电台轮盘选择云电台。",
    "Set the radio wheel to OFF in a vehicle to hear Custom.": "车内将电台轮盘设为 OFF 可听云电台。",
    "In a vehicle use your assigned toggle.": "在车内使用已绑定的开关。",
    "Hotkey mode: assign Toggle Custom Radio in Settings first.": "热键模式：请先在设置绑定“开关云电台”。",
    "This link is no longer in your list.": "该链接已不在列表中。",
    "Only failed links need to be retried.": "只需重试失败的链接。",
    "Remove an unused source and restart the game.": "移除不用的音源并重启游戏。",
    "Checking the link again.": "正在重新检查链接。",
    "No songs yet: put music in the music folder": "暂无歌曲：把音乐放进 music 目录",
    "ALBUM ARTIST": "专辑歌手",
    "Updated yt-dlp": "yt-dlp 已更新",
    "Mini Player": "迷你播放器",
}


# 第二轮：空间不足条目改短译文 + 多段落长串（整串映射）
MAPPING.update({
    "NOW PLAYING": "播放中  ",  # HUD 按原字节长度(11)读，补 2 空格占满，避免尾部 NUL 显示成方块
    "Now Playing": "播放中  ",  # 同 11 字节槽位，补空格防止定长读时尾部 NUL 变方块
    "Toggle Custom Radio": "长按调整歌词",
    "Mute game radio": "静音原电台",
    "Car muffle": "闷音",
    "New: ": "新值",
    "Save: ": "保存",
    "Play a song in ": "播放歌曲: ",
    "Only applies when Now Playing is on.": "仅当播放提示开启时有效。",
    'Turn on "Even out song volume" in Playback.': "请在播放页开启“均衡音量”。",
    "Turn on Spotify in Sources.": "请在音源页开启Spotify。",
    "Check for new or removed links.": "检查新增/移除的链接。",
    "Check for new or removed songs.": "检查新增/移除的歌曲。",
    "More songs": "更多歌",
    "Move song": "移动",
    "List refreshed.": "列表已刷新",
    "Moved to removed-music.": "已移到 removed-music",
    "Not set": "未设",
    "Reading the new link in youtube.txt...": "正在读取 youtube.txt 新链接...",
    "Link added. Checking it now.": "已加链接，正在检查。",
    "Music folder not found.": "未找到音乐目录",
    "Set the radio wheel to OFF in a vehicle to hear Custom.": "车内把电台轮盘设为 OFF可听云电台。",
    "Hotkey mode: assign Toggle Custom Radio in Settings first.": "热键模式：请先在设置绑定“开关网易电台”。",
    "Updated yt-dlp": "yt-dlp已更新",
    # 多段落长串 + 带前导换行的前缀串（整串匹配）
    "\nVolume down: ": "\n音量减: ",
    "\nStep: ": "\n步进",
    "\nWheel shortcut: ": "\n轮盘热键: ",
    "\nNo boost: ": "\n无增益",
    "\nNew value: ": "\n新值: ",
    "\nSelect to enter a time in seconds.": "\n选择以输入秒数。",
    "\nSelect to enter an exact value.": "\n选择以输入精确数值。",
    "\n\nSelect to check the link or remove it.": "\n\n选择以检查或移除链接。",
    "\n\nSelect to manage this song.": "\n\n选择以管理此歌曲。",
    "\n\nSource limit reached. Remove an unused source and restart the game.": "\n\n音源已达上限，移除不用的音源并重启游戏。",
    "\n\nReady to play.": "\n\n可播放。",
    "\n\nChecking link...": "\n\n检查链接...",
    "\n\nRemove this link? Music already saved on disk will stay there.": "\n\n移除链接？已保存的音乐会保留。",
    "\n\nMove this song to removed-music? To restore it, move it back to the music folder.": "\n\n移入 removed-music？移回 music 可恢复。",
    "Type a number or use the controls below.\n\nRange: ": "输入数字或用下方控件。\n\n范围: ",
    "Type a new name or choose Paste name.\n\nEnter: Save\nEsc: Cancel\nBackspace: Delete a character\n\nNew name: ": "输入新名称或选“粘贴名称”。\n\nEnter: 保存\nEsc: 取消\nBackspace: 删除字符\n\n新名称: ",
    "The clock runs even with the radio off. Pausing stops it.\n\nDoes not affect Spotify or live streams.": "电台关闭时时钟仍会走，暂停则停止。\n\n不影响 Spotify 或直播流。",
    "Per track: Adjust each song separately.\nPer album: Keep the volume differences on an album. If album data is missing, use Per track.\n\nStarts with the next track.": "每首：分别调整每首歌。\n按专辑：保留专辑内音量差异，缺专辑信息时按每首处理。\n\n从下一首开始生效。",
    "Any taste: Set the chance below.\nGenre: Only matching cars and places can tune in.\nOff: Only you can tune in.": "不限：下方设几率。\n风格：仅匹配的车辆场所可听。\n关闭：仅你能听。",
    "At 10%, about 1 in 10 station choices will be Custom Radio.\n\nDoes not change fixed stations or radios already playing.": "10% 时约每 10 个电台选择中有 1 个云电台。\n\n不影响固定电台或正在播放的电台。",
    "On the radio wheel or speaker screen, release both triggers first. A light press skips one second. Hold to repeat.\n\nNot available for live streams.": "在轮盘或扬声器界面，先松开两个扳机。轻按跳 1 秒，按住连发。\n\n直播流不可用。",
    "On radio changes: When you turn on the radio, switch stations or sources, or skip a song.\nEvery song: Also when a new song starts on Custom Radio.": "换台时：打开电台、换台/换音源或切歌时显示。\n每首歌：新歌开始时也显示。",
    "Lower the limit to clear unused files.\n\nSet to 0 to stop saving new downloads. Existing files are kept and playback continues.": "调低上限以清理未用文件。\n\n设为 0 停止保存新下载，已有文件保留。",
    "Desktop app: Supports directional sound and muffling.\nWeb player: Plays directly through your browser, without game effects.\n\nApplies next time you select Spotify.": "桌面端：支持方向音效与闷音。\n网页端：经浏览器直接播放，无游戏音效。\n\n下次选 Spotify 时生效。",
    "Source limit reached.\n\nRemove an unused source, restart the game and add the link again.": "音源已达上限。\n\n移除不用的音源并重启游戏后再加链接。",
    "Now playing duration (seconds)": "正在播放时长(秒)",
})
MAPPING.pop("Show song details ", None)
MAPPING.pop("Now Playing duration (seconds)", None)
MAPPING.pop("Show song details  ", None)


def sha256(b):
    return hashlib.sha256(b).hexdigest()


def apply_patch(data):
    """返回 (新数据, 替换次数, 失败列表, 未命中列表)。"""
    out = bytearray(data)
    replaced = 0
    fails, missing = [], []
    for old, new in MAPPING.items():
        ob = old.encode("ascii")
        nb = new.encode("utf-8")
        pat = ob + b"\x00"
        found_any = False
        pos = 0
        while True:
            i = data.find(pat, pos)
            if i < 0:
                break
            pos = i + 1
            # 只匹配独立字符串（前一字节必须是 0）
            if i > 0 and data[i - 1] != 0:
                continue
            found_any = True
            j = i + len(pat)
            while j < len(data) and data[j] == 0:
                j += 1
            avail = j - i
            if len(nb) + 1 <= avail:
                out[i:i + avail] = nb + b"\x00" * (avail - len(nb))
                replaced += 1
            else:
                fails.append((old, new, len(ob), len(nb), avail))
        if not found_any:
            missing.append(old)
    return bytes(out), replaced, fails, missing


def apply_all(data):
    """在原版 asi 数据上依次应用 MAPPING 汉化 + 全部二进制补丁。返回 (new_data, fail数, missing列表)。"""
    new, n, fails, missing = apply_patch(data)
    print("  替换 %d 处 | 汉化失败(空间不足) %d | 原串未找到 %d" % (n, len(fails), len(missing)))
    # 修复按住 D-pad 左时 HUD 闪烁：WheelSession::update 的 car 查询超时 120ms 太短
    # （本游戏轮盘文本查询间隔约 60~140ms，超过 120ms 就误判关闭→淡出→再淡入）。
    # VA 0x74311: mov eax, 0x78 (car ? 120 : 400) → 改成 400（与 speaker 相同）。
    # 文件偏移 0x73711（.text VA 0x1000 / raw 0x400）。字节不匹配则跳过。
    TIME_OFF = 0x73711
    new = bytearray(new)
    timeout_fixed = False
    if new[TIME_OFF:TIME_OFF + 5] == b"\xb8\x78\x00\x00\x00":
        new[TIME_OFF + 1:TIME_OFF + 5] = (400).to_bytes(4, "little")
        timeout_fixed = True
    # 轮盘输入门限：wheel_input_open() 里 `now-seen < 120ms` 太短（查询间隔 60~140ms）会吞按键，
    # 但直接 NOP 掉 jae 会导致关掉轮盘后 X/B 依然切歌。正确做法：门限 120ms -> 400ms。
    # cmp rax,0x78 是 imm8 形式（上限 127），放不下 400，改用 cave：
    # 把两处 jae rel32 的目标改到 int3 空洞，洞里重做 cmp rax,0x190；>=400 走原拒绝路径，否则回原接受路径。
    #   处1 VA 0x64f14 jae 0x64fad（file 0x64314）；洞1 VA 0x147bcc（20B）
    #   处2 VA 0x65101 jae 0x651c5（file 0x64501）；洞2 VA 0x154a3c（20B）
    #   .text VA/raw 偏移差 0xC00。洞内：cmp rax,0x190(7B) + jae 原拒绝地址(6B) + jmp 原接受地址(5B) = 18B
    input_fixed = 0
    CAVE1_VA, CAVE2_VA = 0x147bcc, 0x154a3c
    SITES = (
        (0x64314, CAVE1_VA, 0x64fad, 0x64f1a),   # (jae 文件偏移, 洞 VA, 原拒绝 VA, 原接受 VA)
        (0x64501, CAVE2_VA, 0x651c5, 0x65107),
    )
    for off, cave_va, rej_va, acc_va in SITES:
        if new[off:off + 2] != b"\x0f\x83":
            continue
        c_off = cave_va - 0xC00
        if bytes(new[c_off:c_off + 18]) != b"\xcc" * 18:
            continue
        # 1) 主路径 jae -> 洞
        rel = cave_va - (off + 0xC00 + 6)
        new[off + 2:off + 6] = rel.to_bytes(4, "little", signed=True)
        # 2) 洞内：cmp rax, 0x190；jae 原拒绝；jmp 原接受
        body = bytearray()
        body += b"\x48\x81\xf8\x90\x01\x00\x00"
        body += b"\x0f\x83" + ((rej_va - (cave_va + 13)).to_bytes(4, "little", signed=True))
        body += b"\xe9" + ((acc_va - (cave_va + 18)).to_bytes(4, "little", signed=True))
        new[c_off:c_off + 18] = bytes(body)
        input_fixed += 1
    # WheelSession::update 的稳定期 fresh 门限（偶现吞键的真正根因）：
    # 源码 `const bool fresh = age < input_ms(80)`，编译为 VA 0x74472 `cmp rbp,0x50` + `setb r12b`。
    # menu_open = fresh，查询间隔 60~140ms 超过 80ms 的帧 fresh=false → menu_open=false → X/B 被吞。
    # 0x74472 是 3 条跳转的汇合点（语义=计算 fresh），洞化语义等价：
    #   主区 0x74472~0x74479 (8B): E9 rel32 jmp 洞F + NOP×3
    #   洞F VA 0x154a5b (21B): cmp rbp,0x190(7B) + setb r12b(4B) + jmp 0x7447a(5B) = 16B
    # 车内场景有"松开左键/hud隐藏立即 close"的门在前面，不会引入关轮盘后的输入残余。
    FRESH_OFF = 0x74472 - 0xC00      # VA 0x74472
    FRESH_CAVE = 0x154a5b
    fresh_fixed = False
    if (bytes(new[FRESH_OFF:FRESH_OFF + 8]) == b"\x48\x83\xfd\x50\x41\x0f\x92\xc4"
            and bytes(new[FRESH_CAVE - 0xC00:FRESH_CAVE - 0xC00 + 16]) == b"\xcc" * 16):
        main_va, cave_va = 0x74472, FRESH_CAVE
        off = FRESH_OFF
        new[off:off + 5] = b"\xe9" + ((cave_va - (main_va + 5)).to_bytes(4, "little", signed=True))
        new[off + 5:off + 8] = b"\x90" * 3
        co = cave_va - 0xC00
        body = (b"\x48\x81\xfd\x90\x01\x00\x00"                       # cmp rbp, 0x190
                b"\x41\x0f\x92\xc4"                                   # setb r12b
                b"\xe9" + ((main_va + 8) - (cave_va + 16)).to_bytes(4, "little", signed=True))
        new[co:co + 16] = body
        fresh_fixed = True
    # 撤掉暂停菜单里的「云电台设置」入口（方案 B）：
    # fm::pause_row::install()（VA 0x7aad0 -> file 0x79ed0，唯一调用点 VA 0x78410）
    # 是插件接管原生设置页 + 向 VISE 暂停菜单注册行的入口。入口直接 ret 后，
    # 插件不再碰游戏设置 UI，「设置」恢复原样；电台参数改用 radio.ini 调整。
    # 原首字节为 48（mov [rsp+0x20],rbx 的 REX.W），写 C3 (ret)。
    PAUSE_OFF = 0x79ed0
    pause_disabled = False
    if new[PAUSE_OFF] == 0x48 and new[PAUSE_OFF + 1:PAUSE_OFF + 4] == b"\x89\x5c\x24":
        new[PAUSE_OFF] = 0xC3
        pause_disabled = True
    # 禁用 shuffle 键响应（控制面板「显示歌词 Y」行借用 shuffle 绑定）：
    # radio.ini 设 pad_shuffle=Y 后 controls_list 生成一行 "Toggle shuffle [Y]"（文案已改成「显示歌词」）。
    # 源码 `const bool k_shuffle = (...) && input; if (k_shuffle) { g_cfg.shuffle = !...; ... }`
    # 编译为 VA 0x180063cee `84 db`(test bl,bl) + 0x180063cf0 `74 3a`(je +0x3a)；
    # 把 je 改成 jmp（EB 3A）永远跳过该块，按 Y 不会再切 shuffle（Y 交给 VISE 歌词脚本）。
    SHUF_OFF = 0x630f0   # VA 0x180063cf0；.text VA 0x1000 / raw 0x400 → 文件偏移 = VA - 0xC00
    shuffle_disabled = False
    if bytes(new[SHUF_OFF - 2:SHUF_OFF + 4]) == b"\x84\xdb\x74\x3a\x80\x3d" and new[SHUF_OFF] == 0x74:
        new[SHUF_OFF] = 0xEB
        shuffle_disabled = True
    # 禁用「电台时钟」续播（切回云电台时歌曲从头播，歌词才能从 0 对上）：
    # radio_engine.cpp worker() 里 `if (clock_skip_s > 0 && !is_stream(st)) { ...src->seek(clock_skip_s)... }`
    # 编译为 VA 0x18009063c `comisd xmm9, xmm12` + VA 0x180090641 `0F 86 rel32`(jbe 0x180090825)。
    # 把 jbe 改成 jmp（同目标），该块永不执行 → 首次打开 / 从别的电台切回来都从 0 开始播。
    CLOCK_OFF = 0x8FA41   # VA 0x180090641
    clock_disabled = False
    if bytes(new[CLOCK_OFF:CLOCK_OFF + 6]) == b"\x0f\x86\xde\x01\x00\x00":
        new[CLOCK_OFF:CLOCK_OFF + 6] = b"\xe9\xdf\x01\x00\x00\x90"
        clock_disabled = True
    # 禁用快进/快退（LT/RT 与键盘 O/U）：RadioEngine::seek_by()（VA 0x18008bfc0 -> file 0x8B3C0，
    # 唯一调用点 plugin.cpp `else if(seek) g_engine.seek_by(seek*1000)`）入口直接 ret。
    SEEK_OFF = 0x8B3C0
    seek_disabled = False
    if bytes(new[SEEK_OFF:SEEK_OFF + 7]) == b"\x4c\x63\x81\xc8\x02\x00\x00":
        new[SEEK_OFF] = 0xC3
        seek_disabled = True
    # 补丁 9（已撤销）：控制面板不再隐藏这两行——它们现在被复用成「放大歌词 RT / 缩小歌词 LT」
    #   （MAPPING 把 "Seek forward" / "Seek back" 汉化成「放大歌词」/「缩小歌词」；这两个串只被
    #   controls_list() 引用，已确认没有别处使用）。行是否出现只看按钮名是否非空（add_row:
    #   `key > 0 || !btn.empty()`），按钮名写死是 "RT"/"R2"、"LT"/"L2"，所以即使 radio.ini 的
    #   key_scrub_fwd= / key_scrub_back= 留空，这两行也会显示。
    # 歌曲进度条两端的 LT/RT 提示仍然隐藏：overlay.cpp 里两处 `if (s.seek_prompts ...) hud::triggers(...)`
    # 调用的 fm::hud::triggers（radio_hud.hpp 的模板，void，两个实例化）入口直接 ret。
    # VA 0x18009fe90（file 0x9F290）与 VA 0x1800a0300（file 0x9F700），原首字节 48 8B C4（mov rax,rsp）。
    TRIG_OFFS = (0x9F290, 0x9F700)
    trig_disabled = 0
    for off in TRIG_OFFS:
        if bytes(new[off:off + 3]) == b"\x48\x8b\xc4":
            new[off] = 0xC3
            trig_disabled += 1
    # 补丁 11：切到云电台（含切走再切回）时歌曲从头播。
    #   radio_engine.cpp worker() 的恢复块：
    #     if (!was_playing && away_s >= 3.0 && clock_on_ && src && src->rate && !is_stream(...)) {
    #         const double adv = away_s; away_s = 0;
    #         const uint64_t target = played + (uint64_t)(adv * src->rate);   // ← 改成 0
    #         ... if (src->seek(target)) { played = target; np_pos_ = played; ... } }
    #   编译为 VA 0x180090bf5 `4D 03 F0`(add r14, r8；r14=target)。改成 `45 31 F6`(xor r14d,r14d)
    #   → target=0 → src->seek(0)、played=0 → 回到云电台时歌曲从头播（需 radio.ini radio_clock=1）。
    #   歌词脚本在 probe 认到歌曲标签 id 变化（换歌）时把 t 归零，两边一起从 0 开始。
    RESUME_OFF = 0x8FFF5   # VA 0x180090bf5
    resume_restart = False
    if bytes(new[RESUME_OFF:RESUME_OFF + 3]) == b"\x4d\x03\xf0":
        new[RESUME_OFF:RESUME_OFF + 3] = b"\x45\x31\xf6"
        resume_restart = True
    # 补丁 12（已撤销）：**必须保留插件原本的「离开 >= 3 秒」门槛**（VA 0x180090b33 的 jb）。
    #   踩过的坑：把这条 jb 改成 NOP 之后，换歌分支（补丁 13）每轮 worker 循环都会被重新进入
    #   —— 换歌路径不会把 was_playing 置 1，只会把 away_s 清零；门槛没了就等于「只要没在播就再换一首」，
    #   实测切到云电台后歌曲不停切换（vise.log 刷 custom-radio: next track）。
    #   恢复门槛后：换完歌 away_s=0 < 3.0 → 走 0x180090cdb（away_s 清零、was_playing=1）→ 不会重复进入。
    #   代价：切走不足 3 秒再切回来时插件不换歌（歌曲原地继续），符合插件原生行为。
    #
    # 补丁 13：切到云电台时**换一首新歌从头播**（而不是把当前这首歌从头重播）。
    #   恢复块原本：target < length → seek(target)；target >= length（离开期间歌会播完）→ 走「换下一首」
    #   并按溢出秒数 seek 进新歌。补丁 11 把 target 归零后永远走 seek(0)（同一首从头播）。
    #   2026-12-28 补丁 18 再把恢复块「离开 >= 3 秒」门槛降到 1 秒（超过 1 秒切回就换新歌，不再播之前那首）。
#   现在改成永远走「换下一首」分支，并把溢出量清零 → 换歌 + 从 0 开始：
    #     ① VA 0x180090c00 `72 77`(jb 0x180090c79；target < length 就去 seek) → 2× NOP，永远往下走；
    #     ② VA 0x180090c34 `44 0F 28 CE`(movaps xmm9, xmm6；xmm9 = 溢出秒数 adv - 剩余) →
    #        `45 0F 57 C9`(xorps xmm9, xmm9)，并把紧跟着的 VA 0x180090c38 `F2 44 0F 5C C8`
    #        (subsd xmm9, xmm0) 改成 5× NOP → 溢出量恒为 0（只 xor 不再减）。
    #   溢出量怎么用的：换歌后循环在 VA 0x18008f02e 起遍历播放列表，用 `dur > xmm9` 找到第一首放得下的歌，
    #   并 seek 到剩余的 xmm9 —— 清零后就是「列表里的下一首，从 0 开始」。
    #   ⚠ 注意：Local Music 分支（VA 0x18008ed3d `je 0x8fab8`）会绕过 shuffle=1 的洗牌，且字典序第 0 首固定，
    #   所以单靠补丁 13 切回往往落到同一首；2026-12-26 起随机选曲与最近播放避让改由 netease_lyrics.luau 完成
    #   （方案 A：先写 next_request 让 Cave B 优先选到随机歌，失败时 Lua 再发 play_request 兜底）。
    NEXT_OFF = 0x90000   # VA 0x180090c00
    OVERFLOW_OFF = 0x90034   # VA 0x180090c34
    next_on_resume = False
    if (bytes(new[NEXT_OFF:NEXT_OFF + 2]) == b"\x72\x77"
            and bytes(new[OVERFLOW_OFF:OVERFLOW_OFF + 4]) == b"\x44\x0f\x28\xce"
            and bytes(new[OVERFLOW_OFF + 4:OVERFLOW_OFF + 9]) == b"\xf2\x44\x0f\x5c\xc8"):
        new[NEXT_OFF:NEXT_OFF + 2] = b"\x90\x90"
        new[OVERFLOW_OFF:OVERFLOW_OFF + 4] = b"\x45\x0f\x57\xc9"
        new[OVERFLOW_OFF + 4:OVERFLOW_OFF + 9] = b"\x90" * 5
        next_on_resume = True
    # 补丁 18（2026-12-28）：把恢复块「离开 >= 3 秒」门槛降到 1 秒。
    #   VA 0x180090b2b `comisd xmm0, [rip+0xe2035]`（xmm0 = away_s，指向 .rdata 的 double 3.0）。
    #   只把这条指令的 RIP 相对操作数改指向 .rdata 里已有的 double 1.0（rva 0x1742a0，文件 0x172ca0），
    #   不改 3.0 常量本身（VA 0x180172b68 还被别处初始化引用）。
    #   安全性：换完歌后 away_s=0 < 1.0，下一轮会走 0x180090cdb（清 away_s、was_playing=1），不会反复换歌。
    AWAY_CMP_OFF = 0x8FF2B   # VA 0x180090b2b
    AWAY_ONE_OFF = 0x172CA0  # rva 0x1742a0 的 double 1.0（只读表）
    away_thresh_1s = False
    if (bytes(new[AWAY_CMP_OFF:AWAY_CMP_OFF + 8]) == b"\x66\x0f\x2f\x05\x35\x20\x0e\x00"
            and bytes(new[AWAY_ONE_OFF:AWAY_ONE_OFF + 8]) == struct.pack("<d", 1.0)):
        _disp = 0x1742A0 - 0x90B33   # 相对下一条指令（VA 0x180090b33）的 rva
        new[AWAY_CMP_OFF + 4:AWAY_CMP_OFF + 8] = struct.pack("<i", _disp)
        away_thresh_1s = True
    # 补丁 14：自行车 / 头盔电台也按「云电台正在播」处理（面板 / B·X 切歌 / 轮盘音量 / 进度条）。
    #   现象（2026-12-17 实机）：骑自行车戴上头盔，轮盘选「云电台」歌在播、歌词正常，但
    #     ① 左下控制面板只有「音量加 / 音量减」（标题是「电台控制」而不是「云电台控制」）；
    #     ② 轮盘里 B/X 切不了歌；③ 轮盘音量键调的是游戏电台音量（日志 built-in volume）而不是网易云音量；
    #     ④ 歌名下方的进度条不显示。
    #   根因（对照官方 v1.7.3 源码 src/plugin.cpp）：
    #     `selected = (h == kCustomHash && !radio_off) || g_custom_on;` 里的 `on = AUDIO::_GET_ENTITY_RADIO_IS_ON(veh)`；
    #     自行车没有车载收音机，头盔电台走另一条路，该 native 对自行车返回 false → selected=false →
    #     `g_custom_live = selected && in_vehicle` 恒为 false。
    #     而另一个全局 `g_custom_here = (selected && in_vehicle) || outside || heard || ...`
    #     （heard = 游戏音频里确实听到 Custom，game_audio_custom_heard）在自行车上是 true（歌照播、歌词照出）。
    #   修法：把 5 处对 g_custom_live 的读取改成读 g_custom_here（只改 RIP 相对位移，指令长度不变）：
    #     VA 0x180066a7c  movzx edx, byte [g_custom_live] → controls_list 的 in_car_custom 参数
    #     VA 0x180066b8b  movzx eax, byte [g_custom_live] → 面板标题（云电台控制 / 电台控制）
    #     VA 0x180064ea2  cmp   byte [g_custom_live], dl  → 轮盘 B/X 切歌门控 wheel = wheel_open && g_custom_live
    #     VA 0x1800665a5  movzx ecx, byte [g_custom_live] → 轮盘音量调 Custom 还是游戏电台（volume_saves.adjust）
    #     VA 0x180066606  movzx ecx, byte [g_custom_live] → 歌名进度条 show = song_bar && g_custom_live && wheel_visible
    #   为什么不直接去掉 selected 里的 on 条件：汽车里把电台关掉时 station 仍可能是 Custom（源码注释明说），
    #     去掉 on 会让汽车关电台后 Custom 继续响；g_custom_here 的 heard 在「真没在播」时是 false，
    #     所以汽车关电台 / 原版电台行为不变（仍只显示音量两行、调游戏电台音量）。
    #   字节：g_custom_live = 0x1801d67c3，g_custom_here = 0x1801d67c5，5 处 disp32 各 +2。
    CAR_READS = (
        (0x66a7c, 3, 7, "controls_list 参数"),
        (0x66b8b, 3, 7, "面板标题"),
        (0x64ea2, 2, 6, "轮盘 B/X 切歌门控"),
        (0x665a5, 3, 7, "轮盘音量目标"),
        (0x66606, 3, 7, "歌名进度条显示"),
    )
    LIVE_VA, HERE_VA = 0x1801d67c3, 0x1801d67c5
    bike_fixed = 0
    for rva, drel, ilen, _why in CAR_READS:
        off = rva - 0xC00
        doff = off + drel
        if doff + 4 > len(new):
            continue
        cur = int.from_bytes(new[doff:doff + 4], "little", signed=True)
        end_va = 0x180000000 + rva + ilen
        if end_va + cur != LIVE_VA:
            continue
        want = HERE_VA - end_va
        new[doff:doff + 4] = int(want).to_bytes(4, "little", signed=True)
        bike_fixed += 1
    # 补丁 15：游戏内点播 + 随机切回底层（双钩子 A/B，2026-12-26 重构状态存储与 IO）。
    #   需求：歌单页点歌、歌词脚本随机切回/兜底换曲 → 让 Custom Radio 播指定文件（插件没有选曲接口）。
    #   数据通道：luau 写 VISE storage 的 play_request（<runner>\scripts\.data\netease_playlist.json）。
    #   钩子 A（VA 0x18008d90b，worker 主循环读 station_gen_/track_cmd_ 基线处，11 字节改 E9+6 NOP）：
    #     - 首次进入：VirtualProtect 把本页（模块基址+0x7a000，含 Cave A 与 STATE_PTR）改为 RWX，
    #       再 VirtualAlloc(NULL, 0x2000, MEM_COMMIT|MEM_RESERVE, PAGE_READWRITE) 申请 8KB 私有全零状态块，
    #       指针存进 STATE_PTR（VA 0x18007ae48，位于 pause_row::install 结束 ret 后的 8B int3 填充槽，
    #       不属于任何 .pdata 函数、也不在跳转表内）。
    #     - 为什么不再用 .data 尾部的 0x1801f1a00..0x1f1c10：.data RawSize 仅 0x8000（到 0x1801d5000），
    #       后面全是 C++/CRT 零初始化 .bss 全局变量区——0x1f1c00/0x1f1c08 是 CRT 命令行 argv 窄/宽串指针、
    #       0x1f1c10 是 GetProcessHeap 句柄，运行时被 CRT 读取/解引用！搬进私有堆块后彻底零全局重叠。
    #     - 轮询限频 800ms（原 400ms；配合 Lua 侧 1.5s 才清空 play_request，任意相位至少被读到 1 次）：
    #       完整路径只在首次拼一次缓存（GetModuleFileNameW 截掉末尾两段反斜杠拼 \scripts\.data\netease_playlist.json）；
    #       CreateFileW(share=3, OPEN_EXISTING) → ReadFile(最多 1023B) → CloseHandle，读前先清零 bytesRead；
    #       找 16B 前缀 `"play_request":"`，取 ≤120B 非引号非 NUL 值 → MultiByteToWideChar(CP_UTF8) 转宽串：
    #         · 空串：只把 LAST[0]=0（允许之后重播同一首再触发）；
    #         · 非空且 != LAST：先写 LAST 与 PENDING、**再置 FLAG=1**（防消费端读到半包），最后 lock inc [r15+0x310]（station_gen_++）。
    #     - 出口重做被覆盖的 4 条原指令并恢复 st 到 ecx（jmp 0x18008d916）：
    #       入口 `cld; mov eax,[rcx]`(gen→[rbp-0x44]) / `movsxd rcx,[rdx]`(st→[rbp-0x74], rcx) → 保存寄存器 → shellcode →
    #       恢复后 `mov ecx, dword ptr [rbp-0x74]`（因为 shellcode 改了 rcx/rdx）。
    #   钩子 B（VA 0x18008fb34，local music 选歌循环头 `cmp [rsp+0x70],0; jne 0x8ffb0`，12 字节改 E9+7 NOP）：
    #     - 若循环标志 [r12+0xd0]（=入口 rsp+0x70）!= 0：直接走 cb_done（不消费 FLAG；cb_done 重做 cmp/jne 跳 0x8ffb0），
    #       避免循环体 open_file 成功后跳回 0x8fb34 时把 body 刚设的 order_pos(=cur_pos+1) 又改回去导致错位/重播。
    #     - 私有块存在且 FLAG==1（点播 / play_request 通道，优先于 next_request）：
    #         · **files_ 为空（[r15+0x148]==[r15+0x140]）时直接 cb_done 且保留 FLAG=1**（修旧版先清 FLAG 导致空 files_ 丢请求）；
    #         · 有文件才清 FLAG=0，按后缀匹配 PENDING 找 files_ 下标 i → 在 order（[rbp-0x40]..[rbp-0x38]）找 order[k]==i
    #           → order_pos（[rbp-0x50]）= k（兼容 SSO：cap<=0xf 读内联缓冲）。
    #     - FLAG==0（正常切下一首分支）：仅当 order_pos == cur_pos+1 时读 netease_lyrics.json 前 1023B 找 `"next_request":"`
    #       → 匹配文件名设 order_pos（随机切回时歌词脚本会主动写新随机歌名覆盖陈旧 next_request）。
    #     - cb_done 尾部完全同原逻辑：恢复 12 寄存器 + rsp 后 `cmp qword ptr [rsp+0x70],0` → `jne 0x18008ffb0` → `jmp 0x18008fb40`。
    #   cave 空间：A 复用已 ret 的 fm::pause_row::install 函数体（VA 0x18007aad8 起，至 0x7ae48 共 880B；0x7aad0 保持 0xC3）；
    #              B 复用已 ret 的 fm::hud::triggers 实例化 1 的函数体（VA 0x18009fe98 起，至 0xa02f5 共 1117B；0x9fe90 保持 0xC3）。
    #   ⚠ 构建时必须把 CODE_A / CODE_B 剩余空间和 STATE_PTR 槽显式清零（.orig 在这些位置是 0xCC 填充而非 0！
    #      若不清零 STATE_PTR，Cave A 首次会把 0xcccccccccccccccc 当成私有堆指针解引用直接崩溃）。
    #   ⚠ 钩子 B 的 [rbp-0x40]/[rbp-0x50] 只在 0x8fb34 处语义确定；IAT（相对模块基址 r13）：
    #     VirtualProtect 0x166aa8 / VirtualAlloc 0x166ab0 / GetTickCount64 0x166998 / GetModuleFileNameW 0x166618 /
    #     CreateFileW 0x1664f0 / ReadFile 0x166468 / CloseHandle 0x166ae8 / MultiByteToWideChar 0x166888。
    HOOK_A_OFF = 0x8d90b - 0xC00      # VA 0x18008d90b（主循环里读 station_gen_/track_cmd_ 基线处，11 字节）
    HOOK_B_OFF = 0x8fb34 - 0xC00      # VA 0x18008fb34
    CAVE_A_OFF = 0x7aad8 - 0xC00      # VA 0x18007aad8（pause_row::install 函数体，已 ret；上限 880B 到 0x7ae48）
    CAVE_B_OFF = 0x9fe98 - 0xC00      # VA 0x18009fe98（fm::hud::triggers 实例化 1 函数体，已 ret；上限 1117B 到 0xa02f5）
    STATE_PTR_OFF = 0x7ae48 - 0xC00   # VA 0x18007ae48（8B 私有堆指针槽，位于两个函数之间的 8 个 0xCC 填充）
    CAVE_A_MAX = 0x7ae48 - 0x7aad8    # 880
    CAVE_B_MAX = 0xa02f5 - 0x9fe98    # 1117
    CODE_A = bytes.fromhex(
    "fc8b018945bc48630a894d8c50515253415041514152415356574154"
    "415541564989e44883e4f04881ec000100004c8d2d000000004981ed"
    "0dab0700498d8548ae0700488b184885db7559498d8d00a00700ba00"
    "10000041b8400000004c8d8c248000000041ff95a86a160085c00f84"
    "5502000031c9ba0020000041b80030000041b90400000041ff95b06a"
    "16004885c00f84320200004889c3498d8d48ae070048891941ff9598"
    "6916004989c34c2b9b001a00004981fb200300000f82070200004889"
    "83001a000083bb201a000000756a4c89e9488d930008000041b80401"
    "000041ff951866160085c00f84d801000089c1ba0200000085c90f84"
    "c9010000ffc96683bc4b000800005c75ebffca75e766c7844b000800"
    "000000488d35c6010000488dbc4b00080000b925000000f366a5c783"
    "201a000001000000488d8b00080000ba0000008041b8030000004531"
    "c948c74424200300000048c74424288000000048c744243000000000"
    "41ff95f06416004883f8ff0f844c010000488983181a0000c783101a"
    "0000000000004889c1488d930010000041b8ff0300004c8d8b101a00"
    "0048c74424200000000041ff9568641600488b8b181a000041ff95e8"
    "6a16008b8b101a000083f9120f82f7000000488dbb0010000083e90f"
    "48b822706c61795f7265483907751048b87175657374223a22483947"
    "08740c48ffc7ffc975dae9c2000000488d771031c90fb6040e84c074"
    "0b3c227407ffc183f97872ed85c9750e66c783000400000000e99700"
    "00004189c94989f031d2b9e9fd0000488d8300180000488944242048"
    "c74424288000000041ff958868160085c0746a66c784430018000000"
    "00488db300180000488dbb00040000668b06663b07750f6685c07445"
    "4883c6024883c702ebe9488db300180000488dbb00040000b9800000"
    "00f366a5488db300180000488d3bb980000000f366a548c783081a00"
    "0001000000f041ff87100300004c89e4415e415d415c5f5e415b415a"
    "415941585b5a59588b4d8ce9562b01005c0073006300720069007000"
    "740073005c002e0064006100740061005c006e006500740065006100"
    "730065005f0070006c00610079006c006900730074002e006a007300"
    "6f006e000000"
    )
    CODE_B = bytes.fromhex(
    "505152565741504151415241534154415541564989e44883e4f04881"
    "ec000800004c8d2d000000004981edc0fe0900498b8424d000000048"
    "85c00f856e020000498d8548ae0700488b004885c074314883b8081a"
    "0000007427498b9748010000493b97400100000f844102000048c780"
    "081a0000000000004889c7e990010000488b452048ffc0483945b00f"
    "851d0200004c89e9488d54244041b80401000041ff951866160085c0"
    "0f840002000089c1ba0200000085c90f84f1010000ffc966837c4c40"
    "5c75eeffca75ea66c7444c400000488d35fc010000488d7c4c40b923"
    "000000f366a548c74424200300000048c74424288000000048c74424"
    "3000000000488d4c2440ba0000008041b8030000004531c941ff95f0"
    "6416004883f8ff0f848901000048898424680700004889c1488d9424"
    "6002000041b8ff0300004c8d8c246007000048c74424200000000041"
    "ff9568641600488b8c246807000041ff95e86a16008b8c2460070000"
    "83f9120f8239010000488dbc246002000083e90f48b8226e6578745f"
    "7265483907751048b87175657374223a2248394708740c48ffc7ffc9"
    "75dae903010000488d771031c90fb6040e84c0740b3c227407ffc183"
    "f97872ed85c90f84e20000004189c94989f031d2b9e9fd0000488d84"
    "2460060000488944242048c74424288000000041ff958868160085c0"
    "0f84b000000066c78444600600000000488dbc2460060000498bb740"
    "010000498b97480100004829f248c1ea050f848300000031c966833c"
    "4f007404ffc1ebf54531c04c89c048c1e0054c8d0c06498b41104839"
    "c8722d4d89ca498379180f76034d8b114829c84d8d14424531db4939"
    "cb741b66438b045a66423b045f750549ffc3ebea49ffc04939d072b7"
    "eb28488b75c0488b55c84829f248c1ea0374174531c94e3904ce740a"
    "49ffc14939d172f2eb044c894db04c89e4415e415d415c415b415a41"
    "5941585f5e5a595848837c2470000f8548fefeffe9d3f9feff5c0073"
    "006300720069007000740073005c002e0064006100740061005c006e"
    "006500740065006100730065005f006c00790072006900630073002e"
    "006a0073006f006e000000"
    )
    assert len(CODE_A) <= CAVE_A_MAX, len(CODE_A)
    assert len(CODE_B) <= CAVE_B_MAX, len(CODE_B)
    pick_patched = False
    if (bytes(new[HOOK_A_OFF:HOOK_A_OFF + 11]) == b"\x8b\x01\x89\x45\xbc\x48\x63\x0a\x89\x4d\x8c"
            and bytes(new[HOOK_B_OFF:HOOK_B_OFF + 12]) == b"\x48\x83\x7c\x24\x70\x00\x0f\x85\x70\x04\x00\x00"
            and new[0x7aad0 - 0xC00] == 0xC3
            and new[0x9fe90 - 0xC00] == 0xC3
            and bytes(new[STATE_PTR_OFF:STATE_PTR_OFF + 8]) == b"\xcc" * 8):
        relA = 0x7aad8 - (0x8d90b + 5)
        new[HOOK_A_OFF:HOOK_A_OFF + 11] = b"\xe9" + relA.to_bytes(4, "little", signed=True) + b"\x90" * 6
        new[CAVE_A_OFF:CAVE_A_OFF + CAVE_A_MAX] = b"\x00" * CAVE_A_MAX
        new[CAVE_A_OFF:CAVE_A_OFF + len(CODE_A)] = CODE_A
        new[STATE_PTR_OFF:STATE_PTR_OFF + 8] = b"\x00" * 8
        relB = 0x9fe98 - (0x8fb34 + 5)
        new[HOOK_B_OFF:HOOK_B_OFF + 12] = b"\xe9" + relB.to_bytes(4, "little", signed=True) + b"\x90" * 7
        new[CAVE_B_OFF:CAVE_B_OFF + CAVE_B_MAX] = b"\x00" * CAVE_B_MAX
        new[CAVE_B_OFF:CAVE_B_OFF + len(CODE_B)] = CODE_B
        pick_patched = True
    # 补丁 16：禁用插件 toggle 键响应（radio.ini pad_toggle=BACK 借给控制面板「长按调整歌词」行显示）。
    #   源码 line 1859: `if (k_toggle && !g_cfg.radio_off_mode) { g_custom_on = !g_custom_on; ... }`
    #   编译为 VA 0x63d2c `cmp byte [rbp-0x7f],0` + 0x63d30 `je 0x63d79`（74 47）；
    #   把 je 改成 jmp（EB 47）整块跳过：按 BACK 不再切 Custom ON/OFF（BACK 长按归歌词脚本）。
    TOGGLE_OFF = 0x63d30 - 0xC00      # VA 0x180063d30；.text VA 0x1000 / raw 0x400
    toggle_disabled = False
    if bytes(new[TOGGLE_OFF:TOGGLE_OFF + 2]) == b"\x74\x47":
        new[TOGGLE_OFF] = 0xEB
        toggle_disabled = True
    # 补丁 17：禁用插件播放/暂停键响应（radio.ini key_pause=INSERT / pad_pause=Y 借给控制面板「开关歌词」行显示；
    #   Y / INSERT 交给 netease_lyrics.luau 开关歌词，不能同时把播放暂停）。
    #   源码：`if (k_pause && ...) { g_paused = !g_paused; log("paused"/"resumed") }`，键盘和手柄共用：
    #   编译为 VA 0x63e68 `cmp byte [rbp-0x7e],0`（80 7d 82 00）+ 0x63e6c `je 0x63ea2`（74 34）；
    #   把 je 改成 jmp（EB 34）整块跳过：按 Pause/INSERT/Y 不再暂停播放（仅歌词脚本响应该轮盘键）。
    PAUSE_OFF = 0x6326c               # VA 0x180063e6c；.text VA 0x1000 / raw 0x400
    pause_key_disabled = False
    if bytes(new[PAUSE_OFF - 4:PAUSE_OFF]) == b"\x80\x7d\x82\x00" and bytes(new[PAUSE_OFF:PAUSE_OFF + 2]) == b"\x74\x34":
        new[PAUSE_OFF] = 0xEB
        pause_key_disabled = True
    new = bytes(new)
    print("  HUD 超时补丁: %s" % ("120ms -> 400ms" if timeout_fixed else "未应用（字节不匹配/插件版本可能已变）"))
    print("  轮盘输入门限补丁: %d/2 处 (120ms -> 400ms, cave)" % input_fixed)
    print("  稳定期 fresh 门限补丁: %s" % ("80ms -> 400ms（偶现吞键修复）" if fresh_fixed else "未应用（字节不匹配）"))
    print("  暂停菜单入口补丁: %s" % ("已禁用 pause_row::install（设置串页修复）" if pause_disabled else "未应用（字节不匹配/插件版本可能已变）"))
    print("  shuffle 键禁用补丁: %s" % ("已禁用（控制面板「打开歌单」行借用 shuffle 绑定）" if shuffle_disabled else "未应用（字节不匹配/插件版本可能已变）"))
    print("  toggle 键禁用补丁: %s" % ("已禁用（控制面板「长按调整歌词」行借用 toggle 绑定）" if toggle_disabled else "未应用（字节不匹配/插件版本可能已变）"))
    print("  播放/暂停键禁用补丁: %s" % ("已禁用（控制面板「开关歌词」行借用 pause 绑定，Y/INSERT 归歌词脚本）" if pause_key_disabled else "未应用（字节不匹配/插件版本可能已变）"))
    print("  电台时钟续播禁用补丁: %s" % ("已禁用（切回改由补丁 11/13 接管：换新歌从头播）" if clock_disabled else "未应用（字节不匹配/插件版本可能已变）"))
    print("  快进快退禁用补丁: %s" % ("已禁用 seek_by（LT/RT 与键盘 O/U 不再快进快退；LT/RT 改归歌词速度微调）" if seek_disabled else "未应用（字节不匹配/插件版本可能已变）"))
    print("  进度条 LT/RT 提示隐藏: %d/2 处" % trig_disabled)
    print("  切到云电台从头播补丁: %s" % ("已应用（恢复块 target 归零；需 radio_clock=1）" if resume_restart else "未应用（字节不匹配/插件版本可能已变）"))
    print("  切到网易云换新歌从头播补丁: %s" % ("已应用（永远走换下一首分支 + 溢出量清零；随机新歌由 Lua next_request/play_request 指定）" if next_on_resume else "未应用（字节不匹配/插件版本可能已变）"))
    print("  切回换歌门槛 3s→1s 补丁: %s" % ("已应用（comisd 操作数改指 double 1.0）" if away_thresh_1s else "未应用（字节不匹配/插件版本可能已变）"))
    print("  自行车/头盔电台兼容补丁: %d/5 处（轮盘面板/B·X 切歌/轮盘音量/进度条 改用 g_custom_here）" % bike_fixed)
    print("  选歌钩子补丁: %s" % ("已应用（钩子A 800ms 读 play_request → 私有堆块传递 → 钩子B 优先消费设 order_pos；空 files_ 不丢请求）" if pick_patched else "未应用（字节不匹配/插件版本可能已变）"))
    if fails:
        print("  [空间不足，未替换] %d 条:" % len(fails))
        for old, newtxt, lo, ln, av in fails:
            print("    old(%d) avail(%d) new(%d): %s -> %s" % (lo, av, ln, old, newtxt))
    if missing:
        print("  [原串未找到] %d 条:" % len(missing))
        for m in missing:
            print("    -", m)
    return new, fails, missing


def _report_stats(new):
    return "sha256=%s size=%d" % (sha256(new)[:12], len(new))


def do_build(verbose=True):
    """由仓库里的 .orig 原版重新生成仓库里的 .asi。返回 0 成功 / 1 失败。"""
    if not os.path.exists(REPO_ORIG):
        print("[错误] 找不到原版 asi: %s" % REPO_ORIG)
        print("       请把官方 Custom Radio 1.7.3 的 plugins\\gta6-custom-radio.asi 原版放到这个位置。")
        return 1
    data = open(REPO_ORIG, "rb").read()
    print("源文件: %s (%s)" % (os.path.relpath(REPO_ORIG, PKG_ROOT), _report_stats(data)))
    new, fails, missing = apply_all(data)
    if len(new) != len(data):
        print("[错误] 补丁后长度改变，放弃生成")
        return 1
    if fails:
        print("[错误] 有 %d 处汉化因空间不足失败，放弃生成" % len(fails))
        return 1
    old_sha = sha256(open(REPO_ASI, "rb").read()) if os.path.exists(REPO_ASI) else "(无)"
    with open(REPO_ASI, "wb") as f:
        f.write(new)
    print("已生成: %s (%s)" % (os.path.relpath(REPO_ASI, PKG_ROOT), _report_stats(new)))
    print("旧文件 sha256 前12位: %s  ->  新文件: %s %s" % (
        old_sha[:12], sha256(new)[:12], "（内容未变）" if old_sha[:12] == sha256(new)[:12] else "（内容已变化，记得一并提交）"))
    return 0


def resolve_targets(args):
    """返回本机 runner 的 plugins\\gta6-custom-radio.asi 路径列表。"""
    if args.target:
        from nr import discover
        out = []
        for t in args.target:
            t = discover.norm(t)
            if not t:
                continue
            p = t if os.path.basename(t).lower() == "gta6-custom-radio.asi" else os.path.join(t, ASI_REL)
            if not os.path.exists(p):
                print("[跳过] 不存在: %s" % p)
                continue
            if p not in out:
                out.append(p)
        return out
    from nr import discover
    runners = discover.find_runners(extra=args.search)
    return [os.path.join(r, ASI_REL) for r in runners if os.path.exists(os.path.join(r, ASI_REL))]


def patch_runner(path, args):
    bak = path + ".orig"
    print("=" * 60)
    print(path)
    if args.reset:
        if not os.path.exists(bak):
            print("  [跳过] 没有备份", bak)
            return 0
        shutil.copy2(bak, path)
        print("  已从备份还原")
        return 0
    if not os.path.exists(bak):
        shutil.copy2(path, bak)
        print("  已备份原文件 ->", os.path.basename(bak))
    data = open(bak, "rb").read()
    new, fails, missing = apply_all(data)
    if args.dry_run:
        print("  [dry-run] 未写入")
        return 0
    if len(new) != len(data):
        print("  [错误] 长度改变，放弃写入")
        return 1
    with open(path, "wb") as f:
        f.write(new)
    print("  已写入（sha256 前: %s 后: %s）" % (sha256(data)[:12], sha256(new)[:12]))
    return 0


def main():
    ap = argparse.ArgumentParser(description="GTA6 Custom Radio 补丁工具（汉化 + 稳定性补丁，可还原/可重建）")
    ap.add_argument("--build", action="store_true", help="由仓库 mod/plugins/gta6-custom-radio.asi.orig 生成 .asi（改完补丁逻辑必跑）")
    ap.add_argument("--dry-run", action="store_true", help="只报告，不写入 runner")
    ap.add_argument("--reset", action="store_true", help="用 runner 里的 .asi.orig 还原")
    ap.add_argument("--target", action="append", default=[], help="手动指定 runner 目录（可多次）")
    ap.add_argument("--search", action="append", default=[], help="额外扫描根目录找 runner（可多次）")
    args = ap.parse_args()

    if args.build:
        return do_build()

    targets = resolve_targets(args)
    if not targets:
        print("找不到目标 gta6-custom-radio.asi（no runner detected）。")
        print("把 VODKA runner 所在目录告诉我，或手动指定：")
        print('  python tools\\localize_custom_radio.py --target "D:\\你的VODKA目录"')
        return 1

    rc = 0
    for t in targets:
        rc |= patch_runner(t, args)
    return 1 if rc else 0


if __name__ == "__main__":
    sys.exit(main())

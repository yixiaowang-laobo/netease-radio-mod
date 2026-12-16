网易云电台 Mod v1.4 —— 给使用者的一句话说明
================================================

【最简单的用法：双击「一键安装.bat」】
1. 把整个压缩包解压到任意目录（不要放 C://Program Files 里面）。
2. 确认本机已装并登录「网易云音乐 PC 客户端」。
3. 双击「一键安装.bat」，按提示直接回车或输入歌曲数量（30 / 100）。
   它会自动装依赖 -> 探测 VODKA runner 并安装 Mod -> 同步你的歌单。
   （如果提示没找到 Python，会自动打开下载页；安装时勾选 Add python.exe to PATH，装完重新双击即可）
4. 双击「03-启动游戏+同步.bat」进游戏（或自己开 VODKA 启动器），
   上车 -> 电台轮盘 -> 选「网易云电台」。
   歌词不用另外启动服务：同步歌单时会自动预生成（换过歌可双击「05-预生成歌词.bat」重新生成）；
   之后电台为「网易云电台」时按手柄 Y 键，打开/关闭右下角歌词（仅网易云电台有效；已唱部分粉色扫过 + 下一句预览）。
   第一次打开「网易云电台」时歌曲从头开始播（歌词能对上）；切到别的电台再回来会从原位置继续。

【给 AI 的用法（可选）】
把「AI安装指令.md」连同压缩包一起丢给你的 AI（WorkBuddy），
说一句「按这个文件帮我把网易云电台装好」，AI 会自行完成并告诉你进游戏怎么验证。

【路径不用改】
每台机器的游戏目录、VODKA 目录都可能不一样，这个包不假设固定路径：
安装脚本会自动从 VODKA 启动器配置（%APPDATA%\app.skuza.vodka\launcher-config.json）、
安装记录、所在目录附近、本机磁盘浅扫里找到 runner 目录并装进去。
实在找不到，AI 会问你游戏/VODKA 装在哪个文件夹，用 --target 指定即可。

【这个 Mod 是什么】
在 GTA6（VODKA 启动器）里，把电台轮盘中的一个电台变成「网易云电台」，
播放你自己网易云账号里的歌——随机播放、30 首一轮，车内喇叭/距离衰减/闷音都正常；
设置菜单（Custom Radio Settings）已汉化成中文。
按住十字键左打开电台轮盘时：十字键上=音量加、十字键下=音量减（所有电台生效）；
轮盘里 B=下一首、X=上一首（原版电台由脚本处理，网易云电台由插件自己处理）。
快进/快退已禁用；LT/RT 现在用来微调歌词速度：呼出电台轮盘时 RT=加快、LT=减慢（左侧控制面板有「加快歌词 RT」「减慢歌词 LT」两行）。
选中「网易云电台」时按 Y 键：打开/关闭屏幕右下角歌词（当前句大字，已唱部分粉色扫过；下面一行下一句预览；仅网易云电台有效。
歌词的位置/大小在「设置 → 歌词」里调（也可以按 F8 打开调整面板）；轮盘左下角控制面板最后一行也显示「显示歌词 Y」；游戏暂停时歌词会一起停住；
切到别的电台 / 关收音机时歌词也停住；离开 3 秒以上再切到网易云电台，会随机换一首新歌从头播，歌词也从头开始（切走不足 3 秒则歌曲原地继续）。
歌词由 05-预生成歌词.bat 预先打包进脚本（同步歌单时自动跑），不需要后台服务）。

【开始前需要】
1. 本机已装并登录「网易云音乐 PC 客户端」（脚本直接复用它的登录态，不用扫码）。
2. 装了 Python 3.8+（AI 会帮你装依赖）。
3. 黑胶 VIP 音质最好；非 VIP 也能用，部分歌可能只能试听而被跳过。

【包里有什么】
- AI安装指令.md   —— 给 AI 看的完整部署步骤（核心）
- mod\             —— VISE + 电台插件的干净文件（歌是空的，等你账号的歌填进去）
- tools\           —— 安装器 + 同步脚本 + 歌词预生成(lyrics_pregen.py) + 路径探测 + 脱敏配置模板 + localize_custom_radio.py（asi 汉化/补丁生成器）
- 01~05.bat        —— 手动兜底脚本，不想用 AI 也能自己点（05 = 预生成歌词）

【隐私提醒】
安装包本身不含任何账号信息。装好后生成的 tools\config.json 里有你自己的 cookie，
不要把这个文件发给别人；分享时只发原始压缩包。

【手动分步方式（一键安装失败时的兜底）】
1. 双击 04-安装Python依赖.bat
2. 双击 01-安装Mod.bat（会自动找路径；找不到看它提示，或手动运行 python tools\install_mod.py --target "你的VODKA目录" --yes）
3. 确认网易云客户端已登录后，双击 02-同步歌单.bat
4. 需要 100 首：python tools\sync_radio.py --pool 100（或改 tools\config.json 的 game_radio.pool_tracks）
4. 进游戏 → 上车 → 电台轮盘选「网易云电台」
详细排错见 AI安装指令.md。
【开发/维护：修改 .asi 补丁（汉化 / 稳定性补丁）】
- 原版 asi（官方 Custom Radio 1.7.3，未打补丁）：mod\plugins\gta6-custom-radio.asi.orig
- 实际部署的 asi 是生成物：mod\plugins\gta6-custom-radio.asi（由下面命令从 .orig 重建）
- 改补丁：编辑 tools\localize_custom_radio.py 里的 MAPPING 或补丁代码，然后运行
    python tools\localize_custom_radio.py --build
  生成后用 git 一并提交 .asi 和 .orig；再跑 install_mod.py --yes 就会部署新 asi。
- 对已经装好的 runner 单独打/还原补丁（自动探测 runner，也可加 --target "D://...//VODKA"）：
    python tools\localize_custom_radio.py --dry-run   # 只报告，不写入
    python tools\localize_custom_radio.py             # 打补丁（备份 .asi.orig，幂等）
    python tools\localize_custom_radio.py --reset     # 用 .asi.orig 还原


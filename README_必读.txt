网易云电台 Mod v1.4 —— 给使用者的一句话说明
================================================

【先看一眼效果和流程】
  安装流程（4 步，中间两步全自动）：docs\install-steps.png
  游戏内效果（电台轮盘 + 右下角歌词）：docs\preview.png

【最简单的用法：双击「一键安装.bat」】
1. 把整个压缩包解压到任意目录（不要放 C:\Program Files 里面）。
2. 确认本机已装并登录「网易云音乐 PC 客户端」。
3. 双击「一键安装.bat」，按提示直接回车或输入歌曲数量（30 / 100）。
   它会自动装依赖 -> 探测 VODKA runner 并安装 Mod -> 同步你的歌单。
   （没装 Python 也不用手动下载：脚本会自动下载官方安装包并静默装好，
     只装给当前用户、不需要管理员权限；只有网络被完全挡住时才会让你手动装）
4. 双击「03-启动游戏+同步.bat」进游戏（或自己开 VODKA 启动器），
   上车 -> 电台轮盘 -> 选「网易云电台」。
   歌词不用另外启动服务：同步歌单时会自动预生成（换过歌可双击「05-预生成歌词.bat」重新生成）；
   之后电台为「网易云电台」时按手柄 Y 键（或键盘 INSERT 键），打开/关闭右下角歌词
   （仅网易云电台有效；已唱部分粉色扫过 + 下一句预览）。
   第一次打开「网易云电台」时歌曲从头开始播（歌词能对上）；切到别的电台再回来会从原位置继续。

【给 AI 的用法（可选）】
把「AI安装指令.md」连同压缩包一起丢给你的 AI（WorkBuddy），
说一句「按这个文件帮我把网易云电台装好」，AI 会自行完成并告诉你进游戏怎么验证。

【路径不用改】
每台机器的游戏目录、VODKA 目录都可能不一样，这个包不假设固定路径。
安装脚本会按下面的优先级自动找 VODKA runner（判据只有一个：目录里要有 vodka.exe）：

  1. 上次安装记录 tools\runner_paths.json
  2. VODKA 启动器配置 %APPDATA%\app.skuza.vodka\launcher-config.json 里的 exe 路径
     （你的 larpExe = D:\VODKA\vodka.exe，就是从这里读到的）
  3. 解压后本目录及其父目录、同级目录
  4. 已找到的 runner 旁边的其它 runner（装了两个 VODKA 会一起找到）
  5. 兜底：本机所有固定磁盘浅层扫描（先扫 2 层，没找到再扫 3 层；
     自动跳过 windows / program files / programdata / users / node_modules 等系统目录）

注意：runner 目录指的是「里面有 vodka.exe 的那个文件夹」，
不是游戏本体目录（游戏本体里是 game_scarlett_master.exe，不能往里面装）。

实在找不到时手动指定：
  python tools\install_mod.py --target "D:\你的VODKA目录" --yes
游戏启动器找不到时，在 tools\launcher_path.txt 里写一行启动器目录（或 exe 全路径）。

【六个 bat 分别做什么】

  一键安装.bat            ← 新手只需要这个
     自动执行 04 → 01 → 02 三步（02 内部已含 05 的歌词预生成）
     不会自动做：03（启动游戏）、06（修歌词）、07（换歌）、08（找回旧歌）

  01-安装Mod.bat          部署 asi 插件和 Luau 脚本到 VODKA runner
  02-同步歌单.bat         下载歌曲 + 自动预生成歌词
  03-启动游戏+同步.bat    启动游戏（后台补同步 + 生成歌词，再拉起 VODKA）
  04-安装Python依赖.bat   装 requests / mutagen / cryptography / pillow
  05-预生成歌词.bat       单独重跑歌词预生成（换歌后想强制刷新时用）
  06-重抓指定歌词.bat     某首歌歌词不对/缺失时，输入歌名单独重抓
  07-更新歌单.bat         换一批新歌：把最旧的 N 首移走，再从歌单补 N 首没有的
  08-找回换掉的歌.bat     07 换掉的歌都在 removed-music 里，用它搬回来

日常使用：装完一次后，以后只需双击 03-启动游戏+同步.bat。
歌听腻了想换一批：双击 07-更新歌单.bat（详见下面【怎么换歌】）。

【歌是从哪来的（重要）】
歌曲来源读的是你网易云账号里的歌单，由 tools\config.json 的 game_radio.playlists 决定，
默认是 ["fav", "daily"]，也就是：

  "fav"      我喜欢的音乐（自动找名字以「喜欢的音乐」结尾的那个歌单）
  "daily"    每日推荐（约 30 首，每天刷新）
  "all_mine" 你自己创建的全部歌单（不含收藏别人的）
  "123456"   直接写歌单数字 ID（想用收藏的别人的歌单就写它的 ID）

多个会合并去重。想改就编辑 tools\config.json 里这一行，例如：
  "playlists": ["fav", "daily", "all_mine"]

【怎么换歌（听腻了想换一批）】
双击「07-更新歌单.bat」，它会：
  1. 把歌曲池里最旧的 N 首移到 removed-music（不硬删）
  2. 从歌单里挑 N 首你池子里还没有的歌补进来
  N 直接回车 = 用当前歌曲池的数量（全部换一批），也可以输入小一点的数字只换一部分。

换掉的歌随时能找回：双击「08-找回换掉的歌.bat」，选「1」只找回最近一批，
选「2」把历史上所有换掉的歌都搬回来（注意这会让池子明显变大）。

如果歌单里的歌比歌曲池数量少，会填不满，脚本会直接告诉你三种补救办法
（扩大歌单来源 / 加收藏的歌单 ID / 把数量改小）。


在 GTA6（VODKA 启动器）里，把电台轮盘中的一个电台变成「网易云电台」，
播放你自己网易云账号里的歌——随机播放、30 首一轮，车内喇叭/距离衰减/闷音都正常；
设置菜单（Custom Radio Settings）已汉化成中文。
按住十字键左打开电台轮盘时：十字键上=音量加、十字键下=音量减（所有电台生效）；
轮盘里 B=下一首、X=上一首（原版电台由脚本处理，网易云电台由插件自己处理）。
快进/快退已禁用；LT/RT 现在用来微调歌词速度：呼出电台轮盘时 RT=加快、LT=减慢（左侧控制面板有「加快歌词 RT」「减慢歌词 LT」两行）。这个微调只对当前这一首歌有效：换歌（以及重新进游戏）都会清零，回到歌词原本的速度。
选中「网易云电台」时按 Y 键（或键盘 INSERT 键）：打开/关闭屏幕右下角歌词（当前句大字，已唱部分粉色扫过；下面一行下一句预览；仅网易云电台有效。
歌词的位置/大小在游戏「设置 → 显示」标签页最末尾的 Lyrics 分区里调（分区名和 7 个开关都是英文：Show lyrics = 显示歌词、Lyrics font +/- = 字号增减、Lyrics up/down/left/right = 位置上下左右；每点一下走一档。没有 F8 面板；键盘只有 INSERT 这一个开关歌词的键，位置/大小只能走设置菜单）；轮盘左下角控制面板最后一行也显示「显示歌词 Y」；游戏暂停时歌词会一起停住；
（⚠ 分区名和开关名只能是英文，这是游戏引擎的限制：设置项的标题会被算成一个文字哈希再去游戏文字表里查，中文字符串查不到条目，整行会变成只有锁图标和「/」的空行。所以这里保持英文，中文含义看上面这行对照。）
切到别的电台 / 关收音机时歌词也停住；离开 3 秒以上再切到网易云电台，会随机换一首新歌从头播，歌词也从头开始（切走不足 3 秒则歌曲原地继续）。
歌词由 05-预生成歌词.bat 预先打包进脚本（同步歌单时自动跑），不需要后台服务）。
某首歌歌词不对或没歌词时，双击 06-重抓指定歌词.bat，输入歌名或歌手名（支持中文）重新抓一次即可。

【开始前需要（除了这个包，本机还得有什么）】

  必须有：
  1. GTA6 游戏本体 —— 能正常进游戏，版本 build 1.0.2.1
     （包里 VISE 锁定了 target_build=1.0.2.1，版本不对插件不会加载）
  2. VODKA 启动器 —— 安装器的唯一判据是「那个目录里有 vodka.exe」
     注意：runner 目录 ≠ 游戏本体目录（游戏里是 game_scarlett_master.exe）
  3. 网易云音乐 PC 客户端，并且已经在本机登录过 ★最关键★
     脚本直接复用它的登录态（读 %LOCALAPPDATA%\Netease\CloudMusic 下的 Cookies），
     不用扫码。包里不含任何歌曲、也不含任何账号信息。
  4. Windows 10 / 11 64 位（VISE 是 windows-x64；登录态解密走 Windows DPAPI）
  5. 磁盘空间：歌曲池 100 首约 1.1 GB（装在 runner 的 plugins\gta6-custom-radio\music）

  不用管：
  - Python 3.8+ —— 没装会自动下载并静默安装（优先国内镜像，约 26MB，十几秒下完；
    只装给当前用户，不需要管理员权限）
  - requests / mutagen / cryptography / pillow —— 一键安装或 04 会自动装好
  - VISE —— 已经打包在 mod\ 里了（vise_core.dll 0.5.2 + xinput1_4.dll + ViceHook.dll
    + vise-luau.asi + vise-vfs.asi），不需要另外去下
  - ffmpeg / 任何解码器 —— 不需要，全程纯 Python
  - 管理员权限 —— 不需要（前提：别把包解压到 C:\Program Files）
  - 黑胶 VIP —— 不是必需。有 VIP 音质最好；非 VIP 也能用，
    部分歌可能只能试听而被跳过（默认不播试听片段）。

【包里有什么】
- AI安装指令.md   —— 给 AI 看的完整部署步骤（核心）
- mod\             —— VISE + 电台插件的干净文件（歌是空的，等你账号的歌填进去）
- tools\           —— 安装器 + 同步脚本 + 歌词预生成(lyrics_pregen.py) + 路径探测 + 脱敏配置模板 + localize_custom_radio.py（asi 汉化/补丁生成器）
- 01~08.bat        —— 手动兜底脚本，不想用 AI 也能自己点（05 = 预生成歌词，06 = 重抓某首歌词，
                       07 = 换一批新歌，08 = 找回换掉的歌）
- docs\            —— 示意图：install-steps.png（4 步安装流程）、preview.png（游戏内效果）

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


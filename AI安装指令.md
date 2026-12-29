# GTA6云电台 Mod v2.5.5 —— 交给 AI 的部署指令

> **给朋友的用法**：把整个压缩包解压，把 **本文件** 连同压缩包一起发给你的 AI（WorkBuddy），
> 然后说一句「按这个文件帮我把云电台装好」。AI 会自行完成安装、路径探测、账号衔接、同步歌曲和验证。
> 如果 AI 只收到了这段文字、没收到压缩包，它会检查文件是否存在并明确告诉你缺什么。

## 最省事：不需要 AI、不需要命令行——双击「GTA6云电台.exe」打开面板

> 适合把包直接发给不懂技术的朋友。

> 效果预览：`docs/preview.png`（游戏内电台轮盘 + 右下角滚动歌词）、`docs/install-steps.png`（4 步安装流程，标出哪两步是自动的）。安装完成后可以用这两张图跟用户确认「是不是这个效果」。

1. 解压压缩包到任意目录（路径别太长，不要放 C:\\Program Files）
2. 确认 GTA6 + VODKA 已装好（runner 目录里有 `vodka.exe`）
3. 双击 **`GTA6云电台.exe`** → 弹出独立窗口（没有黑窗口；关窗收进右下角托盘，托盘右键「退出」才退出；缺 WebView2 时自动回退浏览器打开本地面板；没有 exe 时双击 `网易云电台.bat` 效果一样）
   - 首次启动面板若还没部署 Mod 或缺 Python 依赖，会弹窗引导先「一键安装」（点弹窗里的「一键安装」即可，稍后再说则到「工具 → 一键安装 / 更新」手动点）：缺啥补啥 —— 缺 Python 依赖才装 → 只复制新增/变化的 Mod 文件 → radio.ini 改过才重新生成音量条配置（都已是最新就跳过，可反复点）；**不会同步歌单 / 不会补歌**。要按歌单下歌：面板「歌单来源」勾选歌单点「保存」（把所选歌单里的歌全部加入，超过当前上限会自动扩容），或命令行 `python tools\sync_radio.py`
   - 首次使用还会弹窗引导：登录成功后提醒去「歌曲池 → 歌单来源」导入歌单（可一键跳转；关掉或勾「不再提示」后不再弹）
   - **没装 Python 不用手动下载**：`tools\find_python.bat /auto` 会自动下载官方安装包并静默安装（优先国内镜像，约 26MB / 十几秒），只装给当前用户、不需要管理员权限
4. 面板「账号与音源」里选音源（网易云音乐 / QQ 音乐 / 酷狗音乐）并登录：
   - 网易云音乐：本机 PC 客户端已登录就自动复用（不用扫码）；也可以点「扫码登录」
   - QQ 音乐 / 酷狗音乐：点「扫码登录」，用手机 QQ / 酷狗音乐 App 扫码
5. 面板「工具 → 启动游戏（直接拉起 VODKA）」→ 上车 → 电台轮盘 → 「云电台」
   - 歌词在同步歌单时会自动预生成（全部歌曲的歌词时间轴打包成索引 `<runner>\scripts\lib\netease_lyrics_index.luau` + 分片 `netease_lyrics_sNN.luau` + 歌词长条图 `<runner>\scripts\lyrics\*.png`），**不需要任何后台服务**；之后在游戏里电台为「云电台」时按手柄 **Y** 开关歌词。换过歌后可在面板「歌词 → 按现有歌曲预生成」重新生成。

## 从 Git 仓库安装（和压缩包等价）

仓库：`https://github.com/yixiaowang-laobo/netease-radio-mod`（公开仓库，可直接 clone）
发版 / 自动更新（v2.3）：push `main` 到 `VERSION` 新版本时，`.github/workflows/release.yml` 自动打纯净版并发布 GitHub Release（完整包 zip + 增量包 `*_delta.zip` + `update.json`）；玩家面板顶栏「检查更新」读的就是 `releases/latest/download/update.json`。手动重打/预览可用 `python tools\make_clean_pkg.py --no-bump --out dist\xx.zip`。

```bash
git clone https://github.com/yixiaowang-laobo/netease-radio-mod.git
cd netease-radio-mod
python tools\install_mod.py --yes     # 自动探测本机 VODKA runner；探测不到再 --target "<含 vodka.exe 的目录>"
python tools\sync_radio.py            # 读取本机网易云客户端登录态，同步「我喜欢的音乐」歌曲池（默认 30 首）
```

- 仓库里**不含任何账号 cookie / 缓存 / 歌曲**：`tools\config.json` 由安装器从 `config.example.json` 生成，运行时读你本机网易云客户端的登录态
- 歌曲池数量记在 **runner 目录**下的 `.radio_prefs.json`（换包/重装不丢；`tools\config.json` 的 `game_radio.pool_tracks` 只是新装的默认值）
- 依赖同下方第 1 步：`requests` `mutagen` `cryptography` `pillow`（pillow 用来渲染歌词长条图）
- 进游戏验证：电台轮盘 → 「云电台」（按键 X/B=下一首、十字键上=音量加、十字键下=音量减）

### VODKA 路径是自动探测的（不用手填）

runner 判据只有一条：**目录里有 `vodka.exe`**。探测按优先级依次尝试：

| 优先级 | 来源 | 说明 |
|---|---|---|
| 1 | `tools\runner_paths.json` | 上次安装写下的记录 |
| 2 | `%APPDATA%\app.skuza.vodka\launcher-config.json` | 读启动器配置里所有存在的 `.exe` 路径（`larpExe` 由此得到） |
| 3 | 解压目录 / 父目录 / 同级目录 | 包放在哪就就近找 |
| 4 | 已找到 runner 的同级目录 | 装了两个 VODKA 会一起找到 |
| 5 | 所有固定磁盘浅层扫描 | `GetDriveTypeW == 3` 只扫本地盘；先 2 层，没找到再 3 层；上限 3 万目录 |

跳过目录：`windows`、`program files`、`program files (x86)`、`programdata`、`users`、`$recycle.bin`、`nvidia`、`amd`、`node_modules` 等。

**runner ≠ 游戏本体**：游戏本体目录里是 `game_scarlett_master.exe`，不能往里装；mod 只装进 runner（`vodka.exe` 所在目录）。

探测失败时手动指定：

```bash
python tools\install_mod.py --target "D:\你的VODKA目录" --yes
```

启动器找不到时，在 `tools\launcher_path.txt` 写一行启动器目录或 `vodka-launcher.exe` 全路径，面板「工具 → 启动游戏」会优先读它。

### 玩家装过别的 VISE / 整合包怎么办（安装器自动处理）

不用先手动卸载。安装器检测到 runner 里已有 VISE（`vise.ini` / `vise_core.dll` / `vise-bundle.json` 任一存在，且不是本 Mod 的旧安装）时会：

1. 先把原有的 `vise.ini`、`plugins\gta6-custom-radio\radio.ini`、`plugins\vise-menu-settings.json`、`plugins\vise-mnk.ini` 备份到 `<runner>\.mod_backup\<时间戳>\`，并打印 `[兼容] 检测到已有 VISE ... 将整套覆盖为 VISE 0.5.2`；
2. 把 `plugins\` 里启用态的旧插件 `vise-menu.asi`、`vise-mnk.asi`、`vise-console.asi`、`hello.asi` 改名为 `<原名>.<时间戳>.off`（**只改名不删除**，原文件保留可回滚）——它们配 VISE 0.5.2 的 core 轻则菜单重复 / 暂停菜单「设置」串页，重则加载报错；
3. 整套覆盖为包内 VISE 0.5.2（`vise_core.dll`、`xinput1_4.dll`、`ViceHook.dll`、`vise-luau.asi`、`vise-vfs.asi`、`profiles\`、`vise.ini` 等）；
4. 装完如果 `plugins\` 里还有不是本包自带的 `.asi`（玩家自己的 / 别家整合包的），只列出提示、**不动它们**；进游戏异常时把可疑的那个改名加 `.off` 再试。

`vise-menu-settings.json`、`vise-mnk.ini` 这类本包没有的文件不会被覆盖；玩家自己的其他 mod（`plugins\*.asi`、`scripts\*.luau`）也不受影响。

### 入口 exe（备用 bat）+ 五个面板页签

v2.0 起根目录入口是 **`GTA6云电台.exe`**（双击弹出独立窗口 + 右下角托盘，没有黑窗口；
关窗收进托盘，托盘右键「退出」才退出；没有 exe 时用 `网易云电台.bat`，效果一样），
原来的 01~10 + 一键安装 共 11 个 bat 全部收进面板。面板只监听 127.0.0.1；缺 WebView2 时自动回退浏览器。

| 面板位置 | 作用 | 对应旧 bat |
|---|---|---|
| 工具 → 一键安装 / 更新 | 缺啥补啥：缺依赖才装 → 只复制新增/变化的 Mod 文件 → radio.ini 改过才重新生成音量条配置（已是最新就跳过）；不会同步歌单 / 不会补歌 | `一键安装.bat` / `01-安装Mod.bat` / `04-安装Python依赖.bat` / `09-更新PC音量条配置.bat` |
| 歌单来源 → 保存 | **保存后自动把所选歌单里的歌全部加入歌曲池**（`sync_radio.py --all`；超过当前上限自动扩容；下完自动预生成歌词；VIP / 无版权跳过） | `02-同步歌单.bat` |
| 工具 → 启动游戏（直接拉起 VODKA） | 只拉起游戏；不同步、不补歌 | `03-启动游戏+同步.bat` |
| 歌词 → 按现有歌曲预生成 | 补登记玩家拖进 `music` 的歌，再抓歌词（`--lyrics-only`） | `05-预生成歌词.bat` |
| 歌词 → 重抓指定歌词 | 修单曲歌词（输入歌名/歌手关键词，`*` = 全部） | `06-重抓指定歌词.bat` |
| 歌单来源 → 保存 | 自动把所选歌单里的歌全部加入歌曲池，超过上限自动扩容（`--all`；`mod/vise.ini` 的 `[luau] max_source_bytes = 2097152` 让歌词库单文件可到 2MB，够 500 首用）；「歌曲池 → 更多操作」只剩清空歌曲池 | `10-扩充歌单.bat` |
| 账号与音源 | 选音源（网易云 / QQ 音乐 / 酷狗音乐）+ 扫码登录 / 退出登录 | v2.0 新增 |
| 歌单来源 | 搜索 / 勾选歌单、看歌（歌曲池主行的「歌单来源」按钮直接弹窗设置，不跳页）；点「保存」= 全部加入歌曲池 + 超上限自动扩容 | 取代手改 `config.json` 的 playlists |
| 歌曲池 → 更多操作 → 清空歌曲池 | 直接删除 `music` 里的全部音频文件（不可恢复）；更多操作里只有这一个功能 | v2.0 新增 |
| 顶栏「检查更新」小部件（v2.3） | 打开面板自动后台检查 GitHub 最新版本；发现新版本点「立即更新」：v2.5 起优先增量更新（只下差异文件，通常约 2 MB；大文件缺失按 Range 补；失败回退完整包，下载支持断点续传与重试）→ 校验 SHA256 → 覆盖程序文件 → 自动重开面板（账号 / 设置 / 歌曲池 / 歌词不动；旧程序文件备份到 `%APPDATA%\NetEaseRadio\update_backup\<时间>`，失败自动回滚）；已是最新 / 检查失败 都有人话提示。每版第一次打开面板还会弹一次「本版更新要点」；顶栏「GitHub」小徽章直达项目仓库主页 |
| 关于 → 日志与文件夹 | 弹窗里打开 music 文件夹；看 panel.log（面板操作记录 / 任务起止 / 接口异常）/ sync_radio.log / lyrics_pregen.log / vise.log（游戏内按键、音量、点播、歌词调整，带 `[HH:MM:SS]` 时间戳） | v2.0 新增 |
| 任务输出（左侧导航） | 一键安装 / 更新、歌词预生成等任务的运行输出，按颜色区分步骤 / 成功 / 提示 / 失败 / 异常（接口或脚本报错也记在这里）；歌词预生成逐首列出每首歌结果（几行 / 无歌词 / 取失败 / 来自其他版本可能有差异），最后一行「歌曲池 N 首 → 歌词库 M 首（…）」；右上角「清除当前输出」「导出日志」（打包任务输出 + 操作记录 + panel.log / sync_radio.log / lyrics_pregen.log / vise.log 成 txt 到 `E:\GTA6导出`，没有 E 盘放桌面） | v2.0 新增 |


## 0. 一句话目标

在 **GTA6（VODKA 兼容层 / Xbox Series 1.0.2.1）** 里，把电台轮盘中的一个电台换成 **「云电台」**，播放使用者**自己网易云账号**里的歌（随机、30 首一轮、游戏原生音频：车内喇叭、距离衰减、闷音都正常）。

技术方案：**VISE 0.5.2（脚本扩展加载器）+ GTA6 Custom Radio 1.7.3（自定义电台插件，菜单已汉化）+ Python 同步脚本**（把账号歌单里的歌下载到电台的 `music\` 目录并写好歌名/歌手标签）。

---

## 1. 路径不假设、每台机器都不一样（重要）

每台电脑的游戏目录、VODKA 目录都可能不同（盘符、文件夹名、层数都不同），**不要按任何固定路径去找**。本包的所有脚本都做了自动探测，不写死任何路径。

**AI 可以这样确认环境（只读）：**

1. 读 `%APPDATA%\app.skuza.vodka\launcher-config.json`：
   - `paths.larpExe` → 实际运行游戏的 runner 目录（`vodka.exe` 所在目录），这是最重要的线索
   - `paths.gameDir` → 游戏本体目录
2. 直接运行 `python tools\install_mod.py --find`，看它探测到的 runner 列表和 launcher。

**探测逻辑（脚本内置，按优先级）：**

1. `tools\runner_paths.json`（上次安装记录）
2. 上述 `launcher-config.json` 里所有存在的 `.exe` 路径所在目录
3. 分发包自身附近（同目录/父级/兄弟目录）
4. 已找到 runner 的同级目录（两个 runner 并排的情况）
5. 兜底：本机固定磁盘 2~3 层浅扫（跳过 Windows / Program Files / Users 等系统目录）

> 参考：runner 目录通常是某个含 `vodka.exe` 的文件夹（例如 `D:\VODKA\` 或 `E:\Games\VODKA\`），**每台机器都可能不同**，脚本会自己找，不需要你手动改路径。

**如果自动探测找不到 runner**：问使用者「VODKA / 游戏装在哪个目录」，然后手动指定（见第 2 步的 `--target`）。

---

## 2. 使用者的机器上除了这个包还需要什么

**先确认这几项，缺一项就跑不通**（对应 README_必读.txt 的【开始前需要】）：

| 必须有 | 判据 / 说明 |
|---|---|
| GTA6 游戏本体 | 能正常进游戏，**build 1.0.2.1**。`vise-bundle.json` 里 `target_build: "1.0.2.1"`，版本不符插件不加载 |
| VODKA 启动器 | 目录里有 **`vodka.exe`** 才算 runner（`install_mod.py` 唯一判据）。runner ≠ 游戏本体目录（游戏本体是 `game_scarlett_master.exe`） |
| 音源账号（三家任选其一） | 网易云音乐：本机 PC 客户端已登录就自动读 `%LOCALAPPDATA%\Netease\CloudMusic\webapp*\Cookies` 里的 `MUSIC_U` 复用登录态；也可在面板扫码。QQ 音乐 / 酷狗音乐：面板「账号与音源 → 扫码登录」，手机 QQ / 酷狗音乐 App 扫码。登录态存 `%APPDATA%\NetEaseRadio\accounts.json`，包里无歌曲、无账号 |
| Windows 10/11 **64 位** | VISE bundle 是 `windows-x64`；登录态解密用 Windows DPAPI（`CryptUnprotectData`）+ AES-256-GCM |
| 磁盘空间 ~1.1 GB | 歌曲池 100 首，落在 `<runner>\plugins\gta6-custom-radio\music` |

**不需要操心**：

- **Python 3.8+**：没装也行，`tools\find_python.bat /auto` 会从华为云 / npmmirror / python.org 三源下载 3.12.10 并静默安装（`/quiet InstallAllUsers=0 PrependPath=1`，免管理员）。
- **pip 依赖** `requests` / `mutagen` / `cryptography` / `pillow` / `qrcode`：面板「工具 → 一键安装 / 更新」缺依赖时自动装（腾讯云源 → 清华源兜底），装完用 `import` 实跑验证；缺依赖时面板会自动先补装再跑动作。
- **VISE**：已打包在 `mod\`（`vise_core.dll` 0.5.2、`xinput1_4.dll` entry_proxy、`ViceHook.dll`、`vise-luau.asi`、`vise-vfs.asi`），不用另外下载安装。
- **ffmpeg / 解码器 / 管理员权限 / 黑胶 VIP**：都不需要。非 VIP 也能用，只是部分歌会被跳过（试听片段固定不播，没有开关）。
- **VIP / 付费 / 无版权 / 已下架的歌**：先照旧跳过并提示原因，再自动「跨源兜底」一次 —— 只去**玩家已登录的其他平台**
  按「同名 + 歌手对得上 + 时长接近」找同名同歌手的版本下载；已登录就执行并告知成功 / 失败，没登录就停在
  这一步并明确提示「没有登录 XX 平台」；玩家之后登录其他平台再点一次「同步歌单」会自动再兜底一次（成功 / 失败都提示）。
  不会在没登录的平台匿名下载，也不会拿翻唱 / 别的版本顶替。

> 排错提示：如果同步脚本报「未找到网易云客户端数据目录」，让使用者**先打开网易云客户端并确认已登录**；客户端版本不同，数据目录名可能是 `webapp91x64` 或 `webapp91x32`，`client_cookie.default_client_dir()` 会自动扫 `webapp*` 找同时含 `Cookies` + `LocalPrefs.json` 的那个。

---

## 3. 包里有什么

```
网易云电台Mod_v2.5.5/
├─ AI安装指令.md          ← 本文件，先读它
├─ README_必读.txt         ← 人类速览版
├─ GTA6云电台.exe          ← ★入口：双击打开本地面板（没有黑窗口；关窗进托盘）
├─ 网易云电台.bat          ← 备用入口（没有 exe / 想用 bat 时双击，效果一样）
├─ 更新说明.txt            ← 这一版改了什么（先看这个）
├─ 更新日志.txt            ← 从首个版本到当前版本的全部更新记录
├─ SHA256SUMS.txt          ← 包内文件校验和（按本包实际文件生成）
├─ mod/                    ← VISE + Custom Radio 的完整干净文件（music\ 为空）
├─ tools/
│   ├─ panel.py            ← 本地面板（127.0.0.1；GTA6云电台.exe / 网易云电台.bat 启动的就是它）
│   ├─ install_mod.py      ← 安装器（自动探测路径，你直接运行它）
│   ├─ sync_radio.py       ← 歌曲同步器（多音源：网易云 / QQ 音乐 / 酷狗音乐）
│   ├─ start_game.py       ← 拉起 VODKA 启动器（不同步）
│   ├─ lyrics_pregen.py    ← 歌词预生成（同步完自动调用；按来源音源优先查找，其余兜底）
│   ├─ gen_radio_pc_config.py ← PC 音量条配置生成（面板「工具」页调用）
│   ├─ find_python.bat     ← 找 Python（找不到就自动下载装）
│   ├─ config.example.json ← 脱敏配置模板（账户和路径都留空）
│   └─ nr/                 ← accounts.py / sources/（netease / qq / kugou）/ api.py / client_cookie.py /
│                            config.py / discover.py / upgrade.py / layout.py / prefs.py / song_name.py
└─ docs/                   ← 示意图（preview.png / install-steps.png）
```

> 这是**纯净版（外发包）**的目录：只有玩家双击就能用的东西，不含开发文档 /
> 开发脚本 / SDK / 示例脚本 / 歌曲文件。源码仓库里的开发文档（AGENTS、工作流等）不在包内。

> **`GTA6云电台.exe` 和 `网易云电台.bat` 必须留在根目录。** 它们都按自身所在目录找 `tools\`，
> 挪进子目录会失效。整理目录时别动它们。

`mod\plugins\gta6-custom-radio\radio.ini` 已配好：电台名=云电台、随机播放、游戏原生音频引擎、台标 `logo.png`，**菜单文案已汉化**。不用再改电台配置。

隐私说明：`config.example.json` 没有任何账号信息和绝对路径；安装后生成的 `config.json` 账号留空、路径由安装器探测后写入，运行时从**使用者本机的网易云客户端**读取登录态。制作方的账号、歌单、缓存、日志都没打进包里。

免责声明：本工具仅供学习交流，与 Rockstar Games / Take-Two Interactive 及任何音乐平台均无关联，需配合正版 GTA6 与合法账号使用；不包含游戏本体与歌曲，版权归原平台与权利人所有，如有侵权请联系作者处理。

开源协议：本项目原创代码与文档以 AGPL-3.0 协议发布（LICENSE 文件）；修改或再分发必须同样以 AGPL-3.0 开源并保留原作者署名。

---

## 4. 你要执行的步骤（按顺序，逐步验证）

### 第 1 步：确认 Python 环境

运行 `python --version`，需要 Python 3.8+。若没有，**直接双击 `GTA6云电台.exe`（或 `网易云电台.bat`）**，它会经 `tools\find_python.bat /auto` 自动下载安装（Python 3.12.10，只装当前用户），装完自动继续。

> 判定 Python 一律走 `tools\find_python.bat`，它会按 `py -3` → `python -c` 实跑校验 → 注册表 → 常见安装路径 的顺序找。
> **不要用 `where python` 判断**：微软商店会在 `%LOCALAPPDATA%\Microsoft\WindowsApps\` 放一个 `python.exe` 假占位符（`AppInstallerPythonRedirector.exe`），`where` 会命中它，而它执行时退出码 49、不输出任何东西，容易被误判成「没装 Python」。

若已确定 Python 存在，只补依赖：

```
python -m pip install requests mutagen cryptography pillow -i https://mirrors.cloud.tencent.com/pypi/simple/
```

只要这四个包：`requests`（网易云接口）、`mutagen`（写/读歌曲标签）、`cryptography`（解密客户端 cookie）、`pillow`（渲染歌词长条图）。**不需要** pygame / pystray / pycaw 等外挂播放器依赖。

### 第 2 步：安装 Mod（自动探测路径）

在**包根目录**运行：

```
python tools\install_mod.py --yes
```

循环：脚本会自动探测所有 runner 目录 → 逐个 `[完成]` → 写入 `tools\config.json` 的 `game_radio.music_dir / extra_music_dirs` → 写 `tools\runner_paths.json` 记录 → 打印 `安装完成`。幂等，可重复运行，只覆盖 Mod 文件、不删已有歌曲；升级时会把旧 `config.json` 里的 `pool_tracks` 迁进 runner 的 `.radio_prefs.json`（部署也不会再往游戏目录塞 `tools\ mods\ docs\ sdk\ scripts\examples\`）。

- 只看探测结果：`python tools\install_mod.py --find`
- 探测不到时，让 AI 向使用者确认路径后手动指定（**目录需含 `vodka.exe`**；注意 `game_scarlett_master.exe` 所在的是游戏本体目录，不是 runner，不要指定错）：

```
python tools\install_mod.py --target "E:\你的VODKA目录"
python tools\install_mod.py --target "E:\另一个runner目录"     # 可多次
python tools\install_mod.py --search "E:\Games"               # 或让脚本扫一个根目录
```

### 第 3 步：让使用者的账号生效（选音源 + 登录）

**前提**（三家任选其一，面板「账号与音源」里选）：
- **网易云音乐**（默认）：本机 **网易云音乐 PC 客户端已登录**，脚本复用客户端登录态（读 cookie）；也可以在面板点「扫码登录」。
- **QQ 音乐**：面板「账号与音源 → QQ 音乐 → 扫码登录」，用手机 QQ 扫码（换 `musickey`）。
- **酷狗音乐**：面板「账号与音源 → 酷狗音乐 → 扫码登录」，用酷狗音乐 App 扫码（换 `token`）。

登录态统一存在 `%APPDATA%\NetEaseRadio\accounts.json`，三家各自保存、切换音源不用重登、换包/重装不丢。

```
python tools\sync_radio.py                 # 用当前音源的登录态同步
python tools\sync_radio.py --provider qq   # 切到 QQ 音乐并记住
python tools\sync_radio.py --login kugou   # 扫码登录酷狗（命令行，不带值 = 当前音源）
```

脚本会自动解析要同步的 `music\` 目录（来自 `tools\config.json` + 安装记录 + 启动器配置自动探测），不需要手改路径。期望日志：

```
账号: <使用者昵称> | 来源: 我喜欢的音乐 + 每日推荐（N 首可选）| 歌曲池: 30 首 | 本次要加: 30 首 | 同步目录: N 个
  + 歌名 - 歌手.mp3  (mp3, 320 kbps)
  ...
完成：新增 30 首 ... 当前歌曲池 30/30 首，占 XXX MB
```

跑完用 `python tools\sync_radio.py --list` 确认 `<runner>\plugins\gta6-custom-radio\music\` 里已是 30 首。

> **常见卡点**：若提示「未登录/登录失效」，说明没能从客户端读到 cookie。默认读取
> `%LOCALAPPDATA%\Netease\CloudMusic\webapp91x64\Cookies`。若客户端版本目录名不同
>（如 `webapp102x64`），让 AI 打开 `tools\nr\client_cookie.py`，把 `default_client_dir()` 的
> `webapp91x64` 改成实际存在的目录（用 `dir "%LOCALAPPDATA%\Netease\CloudMusic"` 查），再重跑同步。

> **音质/版权**：黑胶 VIP 账号能下 320k/FLAC；非 VIP 大多只能拿到试听片段，脚本会跳过。个别歌无版权属正常。
> 三家音源都这样：**VIP / 付费 / 无版权 / 已下架的歌先跳过并提示，再自动跨源兜底一次**（只去玩家已登录的其他平台；
> 没登录其他平台会停在并提示「没有登录 XX 平台」，之后登录其他平台再次同步会自动再兜底一次；成功 / 失败都提示；
> 日志末尾汇总各原因跳过多少首 + 跨源兜底成功 / 失败 / 待重试）。

### 第 4 步：进游戏验证

用使用者机器上的 VODKA 启动器进入游戏（若面板「工具 → 启动游戏」找不到启动器，就让使用者手动开，或把启动器所在目录写进 `tools\launcher_path.txt`）。进游戏后上车打开**电台轮盘**，找到 **「云电台」**（红底白云 `logo.png`），选中播放。暂停菜单里是中文的「云电台设置」。

**全电台按键增强**（`mod\scripts\radio_pad_all.luau`，VISE 自动加载）：按住十字键左打开电台轮盘时，
**X / B = 下一首**、**十字键上 = 音量加**、**十字键下 = 音量减**——对轮盘里的**所有电台**生效（原版电台也一样）；
「云电台」由插件自己处理同样的按键。说明：原版电台没有“上一首”功能（游戏只提供下一首）；
音量调节在车内生效（音量属于车载电台），每次 ±0.1，跨会话记住。首次按键会写 `<runner>\vise.log`
（搜 `[radio-pad]`），可用于排错。

**PC（键鼠）音量条与操作提示**（`mod\scripts\radio_pc.luau`，VISE 自动加载；配置来自生成模块 `mod\scripts\lib\radio_pc_config.luau`，由 `tools\gen_radio_pc_config.py` 读 `radio.ini` 生成，面板「工具 → 生成 PC 音量条配置」运行）：

*背景（为什么需要这个脚本）*：插件其实**已经**给键盘绑好了全套键位（`radio.ini` 第 90-95 / 194-198 行）：`key_vol_up==`、`key_vol_down=-`、`key_next_track=END`、`key_prev_track=HOME`、`key_next_source=PGDN`、`key_prev_source=PGUP`、`key_pause=PAUSE`；这些是**全局绑定**，轮盘内外、车里车外都生效（`radio.log` 实测：轮盘打开期间 `Custom volume` 一路 85→25→45 变化，轮盘内按 `END` 也记录了 `next track`）。**缺的只有可视化**：插件的音量竖条只在「轮盘打开 + `pad_wheel_vol_up/down` 手柄十字键」时才画（`radio.ini` 原注释 "while the wheel is open, the configured buttons change the volume ... A vertical bar under the song bar stays on the open wheel"），键盘的 `=`/`-` 不经过轮盘 → 音量真的变了但屏幕上没有任何反馈，看起来像没生效。

*本脚本只补可视化、绝不执行动作*：动作全部交给插件（它是权威且已绑好），脚本若再调一次 native 就会变成「一次按键走两档」。所以它只做两件事：① 监听同样的键，在屏幕右侧绘制竖音量条 + 百分比（位置避开轮盘进度条 `bar_x=0.4350/bar_y=0.4300`、歌词区右下角、`now_playing` 左下角卡片）；② 切歌/换音源/暂停时给一行提示，**提示里带键名**（如 `END   NEXT TRACK`）。**提示带键名是刻意设计**：轮盘左下角控制面板（`show_controls=1`）显示的是**手柄按键名**（`pad_wheel_vol_up=UP` 等），键鼠玩家照着面板按根本按不出来，本脚本的提示是唯一告诉他们键盘该按哪个键的地方。

*音量数值来源*：`radio.ini` 是权威 —— 它是**游戏启动时**插件读的那个值。⚠ 但插件**不会**把游戏内调过的音量写回 ini（2026-12-17 实测纠正：一次 35 分钟会话里音量 85→45，`vise.log` 有完整记录，而 `radio.ini` 的 mtime 始终没变、`volume` 仍是 90）。即 ini 里的值 = 「每次启动的默认音量」，游戏内调整只存在内存、退出即丢；所以模块里的数字是启动基准值，条从它开始跟着按键走、两边 `step` 一致就不会错位（以前这里写「实时写回、实测 50→45」是错的，已改正）。VISE 的 Luau 沙盒**没有文件读取 API**（`vise` 顶层只有 `storage`/`native`/`memory`/`input`/`ui`/`gameui` 等，无 `io`/`fs`/`read_file`），脚本读不到 ini → 沿用项目已有的「预生成模块」模式（与 `netease_lyrics_library.luau` 相同）：`tools\gen_radio_pc_config.py` 读 ini 写 `scripts\lib\radio_pc_config.luau`，脚本 `require` 它。**`install_mod.py` 的 `GENERATED_REL` 必须包含该文件**，否则重装会用仓库占位覆盖玩家已配好的数据。模块缺失或是占位（`return nil`）时脚本退回内置默认值，功能照常，只是百分比从 45% 起算。

*custom / game 两套音量分开存*：插件里 `volume`（云电台自己，`radio.ini` 第 73 行）和 `game_radio_volume`（游戏原生电台，第 150 行）是**两个独立值**。脚本每 tick 用 `AUDIO::_GET_PLAYER_RADIO_STATION_HASH`（签名 `->u32`）判断当前是否停在云电台（hash `0xF60CF1EA`，即插件日志的 `Custom label F60CF1EA`），据此选择显示哪一套，条上标 `CUSTOM` / `GAME`。**不要共用一个变量**——共用会让「在网易云调到 45，切到原版电台还显示 45」这种错值出现。

*键位不写死*：全部从生成模块读，用户在 `radio.ini` 改了 `key_vol_up` 等键，重跑 `09` 即可同步，不会出现「插件响应 A 键、脚本等 B 键」的错位。UI 按屏幕**高度**缩放（`sh/1080`）而非宽度，因为竖条高度是主视觉量，16:9 / 21:9 都能对上。排错：`<runner>\vise.log` 搜 `[radio-pc]`（启动时会打印实际生效的键位与两边音量）。

**歌词**（`mod\scripts\netease_lyrics.luau` + 预生成脚本 `tools\lyrics_pregen.py`，**不需要任何后台常驻进程**）：当前电台是「云电台」且**打开电台轮盘（按住十字键左）**时按手柄 **Y** 或键盘 **INSERT** 打开/关闭歌词（**仅限云电台**；不打开轮盘时 Y 是游戏通用键，不会误触；别的电台按无效；轮盘左下角控制面板最后一行显示「显示歌词 Y」），开关状态跨会话记住（默认开）。显示在**屏幕右下角**（VISE overlay 自绘）：当前句大字，已唱过的部分按「句尾时间」从左到右染成 GTA6 霓虹粉（卡拉OK 进度；有逐字歌词的行扫到句尾就停住，换气 / 句间停顿时不继续滚，没有句尾的行退回按下一行时间），未唱部分是暗白色；下面一行是下一句（小一号半透明）；左边一条粉→橙渐变强调条，背后一块半透明深色圆角底；间奏空行/前奏时暗色预告下一句 + 下方一条细进度条（随时间填满，不会看起来像卡住）。
歌词预生成（一次性运行，命令行 `python tools\sync_radio.py` 同步完会自动调用，也可点「歌词 → 按现有歌曲预生成」）：扫描 `<runner>\plugins\gta6-custom-radio\music` 里每首歌的标签（歌名/歌手，和游戏轮盘显示的一致），查歌词（`tools\lyrics_cache.json` 缓存，键 `音源|歌手|歌名` + 音频时长校验；**来源音源优先**，其余两家兜底；候选要同名 + 歌手对得上 + 时长 ±max(8s, 4%)，翻唱 / 对不上的不取；开头「作词/作曲…」制作信息、OP/SP 版权行、标题行已过滤），同源 / 跨源逐字歌词（网易云 YRC / 酷狗 KRC）给每行补「句尾秒」（跨源带门控，版本对不上宁可不要），用 PIL 渲染透明单行小条 PNG（`<runner>\scripts\lyrics\<id>_<内容指纹>_l<行号>.png`，白字黑描边，歌词与版式没变就复用旧图；省显存版式，索引头带 `line_strips = 1`；脚本同时兼容旧版 `_pN.png` 整页大图库，重跑一次预生成后自动切到新小图并清理旧页图），并把**全部歌曲**的歌词时间轴（含句尾）+ 每行宽度 + 分页 + 歌名索引写成索引 `<runner>\scripts\lib\netease_lyrics_index.luau` + 分片 `netease_lyrics_sNN.luau`（每片 120 首；行字符串 `"t,row,w,e;..."`，没有句尾时只有前三段）。
游戏里脚本每 0.15 秒用 `VISE::_GET_TEXT_LABEL` 读 Custom Radio 写进游戏文字表的歌曲/歌手标签（它每换一首歌把标签设成 `joaat("9900000+n"+"S"/"A")`，n 每首 +1；脚本按 id 扫描后从上次的 id 往后找，**不调用 `AUDIO::_FIND_ENTITY_RADIO_SONG_TEXT`**——那个会被插件当成音箱界面还在查询，让它的控制面板收不起来），按「歌手 - 歌名」查库、用 `vise.time.clock()` 墙钟增量计时画进度（轮盘打开时游戏减速也不影响；暂停菜单/加载时游戏时钟停走 0.5s 即冻结歌词，恢复后继续）；标签找不到时先扫 0..31（刚打开电台标签编号还小）再线性扫；**快进/快退已整体禁用**（LT/RT 与键盘 O/U 都不再拖动歌曲，左下角控制面板和歌曲进度条两端也不再显示 LT/RT）——**不需要任何后台服务**。切到「云电台」时：**离开超过 1 秒再切回或开局首次认歌约 1 秒后，随机换一首新歌从头播并避开最近播放（最多 60 首）**，歌词一起从 0 开始（v2.5.5 起为纯 Lua 方案 A：`radio.ini` 的 `radio_clock=1` + asi 补丁 11/13/18 只负责恢复块走「换下一首」分支与 ≥1s 原生门槛（补丁 18 把 3.0 比较常量改指 1.0）——Local Music 绕过插件 `shuffle=1`，具体随机歌由 `netease_lyrics.luau` 写 `next_request` 并经 `netease_radio_bridge` 共享队列交歌单脚本写 `play_request` 兜底选定；1.2s 未换上才推队列一次、4s 超时停重试，手动点歌/切歌 5s 内优先不被抢播）；**离开不足 1 秒再切回来不换歌**，原曲继续，歌词按离开秒数 `t += away` 对齐；切到别的电台 / 关收音机时歌词冻结。轮盘打开时 **RT = 加快歌词、LT = 减慢歌词**（左侧控制面板有「加快歌词 RT」「减慢歌词 LT」两行；LT/RT 已不再快进快退；**这个微调只对当前这一首歌有效**：换歌或重新进游戏都会清零，回到歌词原本的速度）；歌词的位置/大小原本在游戏 **「设置 → 显示」标签页最末尾的 Lyrics 分区**里调（英文 7 行：Show lyrics / Lyrics font ± / Lyrics up·down·left·right）——**当前已屏蔽**（`SETTINGS_UI_ENABLED=false`：注册分区会让设置→显示页出现带锁异常行 701/9701、51/101 之类，先用默认位置/字号，没有 F8 面板；键盘只有 **INSERT** 这一个开关歌词的键）；**分区名与行标签必须是英文 ASCII**——VISE 会把标题算成 32 位 joaat 哈希再去游戏文字表查条目（`vise_core.dll` 日志 `game ui pause row: added id=0x%08X label=0x%08X`），中文串查不到条目会让整行退化成只有锁图标 + `/` + `‹ ›` 的空壳行，分区标题也不显示（v1.4 首发踩过，已修）；单行歌词过长时会自动缩小到不超过屏宽 32%（默认底边位置为 0.78 屏高，避开右下角载具信息卡/武器 HUD）。轮盘里 B=下一首、X=上一首（云电台由插件自己处理，原版电台由 `radio_pad_all.luau` 处理）。歌词里的**制作名单行全部过滤不显示**（作词/作曲/编曲/制作/混音/母带/录音/乐器/封面/策划/统筹/出品 等；`lyrics_pregen.py` 的 `is_credit_line()`）。没预生成 / 歌不在库里就不显示歌词（不影响电台播放）。排错：`<runner>\vise.log`（搜 `[netease-lyrics]`，会打印识别到的歌名和是否命中歌词库）；**手柄歌词调整模式**（2026-12-19 初版，2026-12-28 改左摇杆版）：**按住十字键左打开电台轮盘（云电台）时**长按 BACK（View 键）0.8 秒进入；**进入后可松开轮盘**（腾出左手），**离开云电台（`not state.on_custom`）才自动退出**（`end_adjust("left radio")`）；模式中**左摇杆（LX/LY）连续模拟量比例调速移动歌词**（内层死区 `ADJ_POS_DEAD=0.20` 防漂移，`ADJ_POS_SPEED=0.24` 推满每秒移动 0.24 屏宽/屏高比例，支持斜向，累加器按 `cfg.BOTTOM_STEP`/`cfg.RIGHT_STEP` 折算步进、单帧上限 8 步），**LT 缩小 / RT 放大字号**（0.12s 连续档，`pad_is_down` 之外再用 `pad_axis > TRIGGER_ON(0.30)` 兜底保证轻按响应；字号上限 2.00），**按 B 或再长按 BACK 退出**（B 用 `pad_just_pressed` + `pad_is_down` 上升沿双保险）；所有退出分支统一走局部函数 `end_adjust(reason, msg)`：清 `adjust_on`/`adj_key`/`adj_acc_r`/`adj_acc_b`/`adj_font_key`/`adj_font_at`/`adj_b_down`，并**同时 `flush_cfg_step("adjust")` 与 `flush_cfg_step("adjust_font")`**（保证位置与字号最终档都落盘，`test_sources.py` 有专门断言）；进入时歌词关着会自动打开，模式里屏蔽游戏控制并弹 `vise.gameui.notice` 提示「歌词调整：左摇杆移动 · LT 缩小 / RT 放大 · 按 B 或离开云电台退出」，模式中 LT/RT 不调速度偏移（偏移微调条件带 `not state.adjust_on`）。另外 radio.ini 改 `pad_shuffle=START`、`pad_toggle=BACK`：控制面板把 shuffle 行显示成「打开歌单 Menu」、toggle 行显示成「长按调整歌词 View」（插件 shuffle/toggle 键响应均已禁用：补丁 6 / 补丁 16）；Y/INSERT 开关歌词不受影响。

**游戏内歌单页**（`mod\scripts\netease_playlist.luau`，VISE 自动加载；ui_kit 页面）：**按住十字键左（左方向键）打开电台轮盘且当前是云电台时**，手柄 **START（≡ Menu 键）** 或键盘 **F7** 打开当前歌曲池（歌名 - 歌手，顶部 tab = `全部` + 当前有歌的来源 `SRC_ORDER={netease,qq,kugou,local,other}`（网易云/QQ/酷狗/本地/其他，有歌才建 tab）+ 最后一个 `settings=true` 的【设置 / Settings】标签）；没开轮盘时不响应（START 仍是游戏暂停菜单）；轮盘打开或歌单开着时持续 `DISABLE_CONTROL_ACTION` 屏蔽暂停菜单；**每页 10 首**（`PAGE_SIZE=10`，列表太长会超 VISE 的 Luau 执行预算、on_tick 被停 → 歌单再也打不开）：LB/RB（键盘 Q/E）切标签，十字上下 / 键盘 ↑↓ / 左摇杆上下移动选择，右摇杆左/右（键盘 PageUp/PageDown）经 `page_key()` 翻页，选中某首按 A（Enter）= 播放这首歌；⚠ 不用十字键左右翻页（`ui_kit` 的 `left/right` 只作用于 `slider`/`choice`，对 `action` 行无效；且十字左是引擎层轮盘键）：GTA6 车载 DpadLeft 是引擎层直接读手柄输入打开电台轮盘的，`DISABLE_CONTROL_ACTION` 拦不住（2026-12-20 实机：按十字键左会把电台切走，右键不会）→ 翻页改到右摇杆（RX 轴，推一下翻一页）；页脚提示整体上移 80 单位（`UI.page{ hints_lift = 80 }`，ui_kit_page 的可选参数），不再和游戏右下角按键提示重叠；歌名直接显示中文（`ui_kit_draw.luau` 在游戏字体缺字形时回退到 `scripts\lib\netease_cjk_atlas.png` + `netease_cjk_font.luau`，由 `sync_radio.write_cjk_atlas()` 按歌池字符生成；没图集时退回库里的拼音字段 `d`）。**点播与随机队列（补丁 15 双钩子 A/B，v2.5.5 重构优化版）**——`vise.storage` 按脚本隔离落盘成不同 JSON：歌单脚本 `scripts\netease_playlist.luau` 把点播文件名写进**自己 storage** 的 `play_request`（`<runner>\scripts\.data\netease_playlist.json`），1.5s 后仅当 `play_req_seq` 仍是本次序号才清空（防止旧 timer 误清后推的新请求）；歌词脚本 `netease_lyrics.luau` 把随机排好的下一首写进**歌词脚本自己 storage** 的 `next_request`（`<runner>\scripts\.data\netease_lyrics.json`）。跨脚本传递纯内存状态与随机兜底队列走 `require` 共享模块 `mod\scripts\lib\netease_radio_bridge.luau`（`hint_mode`、`last_manual_play_at`、上限 4 的 `play_queue`），歌单脚本 `on_tick` 在菜单关着时也按 ≥0.9s 间隔消费队列写自己的 `play_request`。
- **钩子 A（Cave A，VA `0x18008d90b` worker 读 `station_gen_`/`track_cmd_` 基线处，限频 800ms）**：首次进入 `VirtualProtect` 把 cave 所在页改 RWX 并 `VirtualAlloc(0,0x2000,MEM_COMMIT|MEM_RESERVE,PAGE_READWRITE)` 申请 8KB 私有堆块，指针存 `STATE_PTR`（VA `0x18007ae48` 的 8B 填充槽，构建时必须把 `.orig` 的 `0xCC` 清零，否则首次会把 `0xcccccccccccccccc` 当指针解引用崩溃；状态绝不放 CRT `.bss`——`.data` RawSize 之后 `0x1801d5000` 起全是 `.bss`，`0x1f1c00`/`0x1f1c08` 是 argv 窄/宽串指针、`0x1f1c10` 是 `GetProcessHeap` 句柄）；完整路径只在首次缓存一次（剥掉 `.asi` 路径末两段再拼 `\scripts\.data\netease_playlist.json`），800ms 节流（`TICK` 在开文件前更新，缺文件也节流），读最多 1023B 找 `"play_request":"`（值 ≤120B 转 UTF-16）：空值只清 `LAST[0]`（允许之后重播同一首），非空新值先写 `LAST`/`PENDING` 再置 `FLAG=1` 并 `lock inc [r15+0x310]`（`station_gen_++`），**不直接改 `order_pos`**。栈缓冲自洽约束：Windows x64 下 `rsp+0x00..0x1f` 是 callee shadow space、`rsp+0x20` 起放第 5+ 参数与局部变量，局部路径缓冲要放在独立栈帧低位并避开 outgoing 参数区（曾因把缓冲起点放 `rsp` 被 `[rsp+0x20]` 第 5 参覆盖导致 `CreateFileW` 失败）。
- **钩子 B（Cave B，VA `0x18008fb34` Local Music 选歌循环头）**：循环标志 `[r12+0xd0] != 0`（循环体 `open_file` 成功后跳回）直接走原逻辑不消费 `FLAG`，防止刚设好的 `order_pos` 被改回。私有堆 `FLAG==1`（点播/兜底队列，优先于 `next_request`）时：`files_` 为空保留 `FLAG=1` 不丢请求；有文件才清 `FLAG=0` 按后缀匹配 `PENDING` 找 `files_` 下标 `i` → 在 `order`（兼容 SSO `cap<=0xf`）里找 `order[k]==i` → 设 `order_pos=k`。`FLAG==0` 且正常切下一首（`order_pos==cur_pos+1`，不含上一首/重播/换台）时读 `netease_lyrics.json` 前 1023B 找 `"next_request":"` 匹配文件名设 `order_pos`；读歌词 JSON 用的宽字符缓冲 `WIDEBUF` 在 `rsp+0x660`（`cchWideChar=0x80` 最多写 256B 到 `rsp+0x75F`，起点严格避开 `rsp+0x260` 起读 1023B 的 `READBUF` 尾界 `0x65F`）。歌词 storage 只准写白名单键（`lyrics_*` 与 `next_request`），保证整份 JSON `<1023B` 且 `"next_request":"` 键位置 `<300`（`test_radio_random.py` 强制校验）。「正在播放 / 下一首」提示条 PNG（`scripts\lib\netease_next_png.luau` + `scripts\lyrics\next_*.png`，`lyrics_pregen` 生成）由歌词脚本绘制，radio.ini `now_playing=2`；v2.5.5 起歌词脚本 `draw_hints` 受 `bridge.hint_mode` 三档门控（1 全部显示[默认，存歌单 storage 的 `hint_mode`] / 2 仅轮盘开时显示 / 3 全部关闭，只门控提示卡绘制，不动歌词与切歌）。数据来自生成模块 `<runner>\scripts\lib\netease_playlist.luau`（`tools\sync_radio.py` 的 `write_playlist_lib()` 在每次 `save_state()` 后重写；`install_mod.GENERATED_REL` 已含它，重装不覆盖）。电台在播或歌单开着时每帧 `PAD::DISABLE_CONTROL_ACTION` 屏蔽 `INPUT_FRONTEND_PAUSE`（组 0/1/2 × 两个 hash）。`require` 缓存：同步/删歌后重启游戏才刷新。

若电台没出现或没声音，看这两个日志定位：

- `<runner>\vise.log` —— VISE 加载错误（ABI 不匹配时把 VISE 降到 0.5.x）
- `<runner>\plugins\gta6-custom-radio\radio.log` —— 电台/音频索引错误

### 第 5 步：日常使用

**换一批歌（听腻了）**：面板「歌曲池 → 换一批」，弹窗里 N 留空 = 换掉当前全部歌曲、从歌单补同样多的新歌。

等价的命令行（AI 直接用这个）：

```
python tools\sync_radio.py --rotate --source fav --yes        # 换掉全部，从「我喜欢的音乐」补
python tools\sync_radio.py --rotate 30 --source fav --yes     # 只换最旧的 30 首
python tools\sync_radio.py --rotate --yes                     # 换掉全部，来源用 config 里的 playlists
```

`--rotate` 不带数字 = 用当前 `pool_tracks` 的数量。它会先把最旧的 N 首从歌曲池删除（本地文件一并删除），再从来源歌单里挑**和现有池子不重复**的 N 首补进来；新歌不够时按实际数量换（不会出现退了旧歌补不回来、池子净缩水的情况）。

**全量加入 / 自动扩容**：面板「歌单来源」勾选歌单点「保存」→ 自动把所选歌单里的歌全部加入歌曲池（`python tools\sync_radio.py --all --yes`）；要加的歌超过当前上限时自动把上限调大到装得下（写进 runner 下的 `.radio_prefs.json`，`config.json` 同步一份），VIP / 无版权歌跳过；之前删掉 / 跳过没版权的也会重新尝试（能下的重新进池）。
命令行等价写法（会**保留现有全部歌曲**、只加还没进池的，同步完自动预生成歌词）：

```
python tools\sync_radio.py --all --yes        # 所选歌单的歌全部加入 + 超上限自动扩容
python tools\sync_radio.py --pool 500          # 手动指定上限 500 并同步补满（写进 .radio_prefs.json）
python tools\sync_radio.py                     # 按当前上限补满
python tools\sync_radio.py --show-pool         # 只看当前上限
```

注意别拿 `--rotate` 当扩容用 —— 换血是退 N 补 N，总数不变。

⚠ 歌词库是「索引 + 分片」（`<runner>\scripts\lib\netease_lyrics_index.luau` + `netease_lyrics_sNN.luau`，每片 120 首约 100KB），`mod/vise.ini` 的 `[luau] max_source_bytes = 2097152`（2MB）够 500 首用；单文件上限 256KB 时只够 120~160 首。

**改歌单来源**：`tools\config.json` 的 `game_radio.playlists`（默认 `["fav", "daily"]`）：

| 值 | 含义 |
|---|---|
| `"fav"` | 我喜欢的音乐（名字以「喜欢的音乐」结尾的自建歌单） |
| `"daily"` | 每日推荐（约 30 首，每天刷新） |
| `"all_mine"` | 自己创建的全部歌单（**不含**收藏别人的） |
| `"123456"` | 指定歌单 ID（想用收藏的别人的歌单就写这个） |

> **歌单太小填不满池子**：脚本会打印三档补救办法（扩大来源 / 加收藏歌单 ID / 把 `pool_tracks` 改小）。
> 默认已经带 `daily` 兜底，新账号「我喜欢的音乐」是空的时候也能凑出歌。

- 加歌 / 扩容：面板「歌单来源」勾选歌单点「保存」（全部加入 + 超上限自动扩容），或命令行 `python tools\sync_radio.py --all --yes`；同步完会自动预生成歌词。**只有保存歌单来源会同步歌曲**（启动游戏、一键安装 / 更新都不会动歌曲）。池子满时普通同步不会再下歌（只提示已满）。歌词库（索引 + 分片）单文件上限由 `mod/vise.ini` 的 `[luau] max_source_bytes` 决定（已调到 2MB，够 500 首；默认 256KB 只能放 120~160 首）。
- 改歌单来源：编辑 `tools\config.json` 的 `game_radio.playlists`（`fav` / `daily` / `all_mine` / 歌单数字 id）。
- 改数量/音质：`python tools\sync_radio.py --pool N`（改上限并同步）、`game_radio.quality`（音质，`config.json`）；面板里没有手动改上限的入口（保存歌单来源时自动扩容）。
- 缩池确认：歌曲数超过上限时，同步前会先弹窗确认（默认不缩）；后台/非交互运行只记日志、不动歌。
- 一键启动：面板「工具 → 启动游戏」（只拉起 VODKA 启动器，不同步、不补歌；找不到时可用 `tools\launcher_path.txt` 指定）。
- 清空歌曲池：面板「歌曲池 → 更多操作 → 清空歌曲池」（直接删 `music` 里的音频文件，不可恢复；命令行 `python tools\sync_radio.py --wipe --yes`）。删单曲 / 批量删也是直接删本地文件。
- 歌词预生成：面板「歌词 → 按现有歌曲预生成」（实际执行 `python tools\sync_radio.py --lyrics-only`，几秒钟；清空歌曲池 / 命令行同步结束会自动跑）。自己拖歌进 music / 换过歌 / 删过歌 / 想重拉歌词时点一次即可。

  > **为什么是 `--lyrics-only` 而不是直接跑 `lyrics_pregen.py`**：`--lyrics-only` 会先调
  > `adopt_existing_files` 把「磁盘上有、state 里没登记」的音频补登记进 `tracks`，再抓歌词。
  > 直接跑 `lyrics_pregen.py` 只抓歌词、不补登记，玩家自己拖进来的歌会一直处于"无主"状态，
  > 下次换血时可能被误判。想指定 runner 时用 `python tools\lyrics_pregen.py --runner "D:\你的VODKA目录"`。

- **玩家自己往 music 目录加歌（不需要网易云账号）**：直接把音频文件拖进
  `<VODKA>\plugins\gta6-custom-radio\music\`，然后面板「工具 → 启动游戏」或「歌词 → 按现有歌曲预生成」。
  脚本会自动识别新文件并抓歌词，命令行等价写法：

  ```
  python tools\sync_radio.py --lyrics-only      # 补登记 + 抓歌词，不下载、不动歌单、不需要登录
  python tools\sync_radio.py --no-lyrics        # 只维护歌曲文件，完全不碰歌词
  ```

  三条硬保证：

  1. **玩家加的歌不会被退池**。`adopt_existing_files` 给补登记的歌打 `adopted: True`，
     `retire_tracks` 里 `candidates` 明确排除 `adopted` —— 哪怕池子超了也只退网易云自己下的那些。
  2. **老文件不会被误判成"最旧"**。补登记的 `ts` 写的是「发现时刻」（`time.time()`）而不是
     文件 `mtime`；玩家从别处拷进来的老歌 `mtime` 可能是几年前的，用 `mtime` 会让它第一个被换血退掉。
  3. **文件名拆分兜住各种写法**。`split_song_name()` 能处理 `歌名 - 歌手` / `01. 歌名 - 歌手` /
     `歌名_歌手` / `歌名(1)` / `歌名（副本）` / `稻香 [1]` / `01、稻香` / `track 05 - ...`，
     拆不出歌手就整串当歌名（仍然会去搜）。

  > `split_song_name` 唯一真源在 `tools\nr\song_name.py`（`sync_radio.py` 与 `lyrics_pregen.py` 都从它 import，不再各存一份）。
  > 拆错会让 `sync_radio` 登记的歌名和歌词库的查表键对不上，表现为「歌在池里但没歌词」。
  > 改它之后跑 `python tools\test_split_song_name.py`（21 个用例；CI 也会跑）。

  > **维护开关**：`python tools\sync_radio.py --unadopt --dry-run`。老版本的 state 里没有真实
  > song id，会把脚本自己下载的歌也标成 `adopted`，导致可退候选变少。这个开关按「文件名符合
  > `track_filename` 格式 + `ts` 呈批量写入节奏」两条判据，把误标的标记清掉。新装用户用不到。

- 单曲歌词不对 / 缺失：面板「歌词 → 重抓指定歌词」，输入歌名或歌手（支持中文，输入 `*` 重抓全部），会清掉这几个关键词命中的缓存再重新抓。命令行等价写法：`python tools\lyrics_pregen.py --refetch "歌名或歌手"`（可多次 `--refetch`，`--refetch "*"` 清空全部缓存）。
- 游戏内歌词的边界行为（原 README 有，此处保留）：游戏**暂停时歌词一起停住**；切到别的电台 / 关收音机时歌词停住；离开超过 **1 秒**再切回云电台会随机换一首新歌从头播；不足 1 秒则歌曲原地继续（歌词会自动补上离开的秒数）；第一次打开云电台时歌曲从头开始播（保证歌词对得上）。轮盘里 RT/LT 微调歌词速度**只对当前这首有效**，换歌或重进游戏即复位。
- 分发包校验（可选）：`certutil -hashfile <文件名> SHA256`，与包内 `SHA256SUMS.txt` 对照。

- 如果以后换了游戏/启动器目录：重新跑一次 `python tools\install_mod.py --yes` 即可重新探测并更新配置。

---

## 5. 卸载

删掉 runner 目录里这些文件/目录即可（其它数据不动）：

```
xinput1_4.dll, vise_core.dll, ViceHook.dll, ViceHook.ini, vise.ini, vise-bundle.json
plugins\gta6-custom-radio.asi
plugins\gta6-custom-radio\
plugins\vise-luau.asi, plugins\vise-vfs.asi
profiles\, scripts\, licenses\
```

`music\` 里的歌可保留，也可一并删除。`tools\`、`mods\`、`docs\`、`sdk\`、`scripts\examples\` 是旧版本装进去的开发用目录（当前安装器已不再部署，升级时会提示可删）。

---

## 6. 注意事项

- **账号安全**：`tools\config.json` 含使用者自己的 cookie，不要发给别人或上传；分享时只发原始压缩包。
- **只在本机运行**：客户端 cookie 解密依赖 Windows DPAPI，只能在使用者自己的 Windows 用户会话下成功。
- **兼容性**：VISE 0.5.2 + Custom Radio 1.7.3（插件官方只测试过 VISE 0.4/0.5；0.6 会让暂停菜单“设置”误跳电台设置，所以包内是 0.5.2；菜单已打中文补丁）。
- **Mod 性质**：第三方注入型 Mod，仅用于单机游玩。

---

## 7. 给 AI 的执行清单

- [ ] 确认 Python 与依赖可用（`requests` / `mutagen` / `cryptography` / `PIL` / `qrcode`；注意包名是 `pillow`，模块名是 `PIL`）
- [ ] `python tools\install_mod.py --find` 看探测结果（路径因机器而异）
- [ ] `python tools\install_mod.py --yes` 安装；若探测不到，问使用者路径后 `--target`
- [ ] 让使用者在面板「账号与音源」选音源并登录（网易云可复用 PC 客户端；QQ / 酷狗扫码）
- [ ] `python tools\sync_radio.py` 同步，`--list` 验证 music 目录有歌
- [ ] 源码仓库里改过代码：`python tools\check_repo.py`（6 项，含回归测试 `tools\test_split_song_name.py` 与 `tools\test_sources.py`）
- [ ] 提示使用者进游戏在电台轮盘选「云电台」验证
- [ ] 提醒：不要外传生成的 `config.json` 与 `%APPDATA%\NetEaseRadio\accounts.json`

# 更新日志

> 只记**用户能感知的变化**（新功能、行为改动、修掉的具体毛病）。
> 内部重构、文档修订、CI 调整不单列 —— 要查全部改动看 `git log`。
>
> 版本号规则：三段 `主.次.修订`（vX.Y.Z）—— 新功能 / 大改动升**次**版本（v1.5 → v1.6），
> 补丁 / 修 bug / 小更新只升**修订**号（v1.5 → v1.5.1 → v1.5.2）；六个位置必须一致（见 `CONTRIBUTING.md` §3）。
> 本项目无 `git tag`，版本以 `tools/install_mod.py` 的 `VERSION` 常量为准。

---

## v1.6.0 · 2026-12-18

次版本（新功能）：**多音源**（网易云 / QQ 音乐 / 酷狗音乐，三家都能扫码登录）+ **本地面板**（根目录 11 个 bat 收成唯一入口 `网易云电台.bat`，所有操作收进一个网页）。

### 新功能

- **多音源（全局单选一个音源，默认网易云）**：`tools/nr/sources/`（`base.py` 统一接口 + `netease.py` / `qq.py` / `kugou.py`）；`tools/nr/accounts.py` 统一存登录态到 `%APPDATA%\NetEaseRadio\accounts.json`（三家各存各的、换包/重装不丢、切换音源不用重登）。
  - 网易云：复用 PC 客户端 cookie 的降级仍在，也可面板扫码（`qr_unikey` / `qr_poll`）。
  - QQ 音乐：扫码换 `musickey`；酷狗音乐：扫码拿 `token`。
  - 状态 key 带前缀：网易云纯数字、QQ `qq:<songmid>`、酷狗 `kg:<hash>`。
  - **VIP / 付费歌跳过并明确提示**（日志汇总「跳过原因：VIP 3 / 无版权 1 …」），不做跨平台找源。
  - 错误按 `SourceError.kind` 分类：**只有 `PERMANENT_KINDS`（vip / nocopyright / notfound）才写 `seen`**；登录失效 / 风控 / 限流 / 网络是临时错误，重跑会重试。
  - `sync_radio.py` 新参数：`--provider P`（切换并记住）、`--login [P]`（扫码登录，不带值 = 当前音源）、`--wipe`（清空歌曲池：移到 `removed-music`，可 `--restore` 找回；`--wipe --yes` 非交互）。`--pool 0` 修正为走 `resolve_pool` 夹到 1。
- **本地面板 `tools/panel.py`**（只用标准库 `http.server`，绑 `127.0.0.1` 随机端口，自动开浏览器，单实例：双击两次直接打开原来的地址）：
  - 5 个页签：**账号与音源**（选音源 / 扫码登录 / 退出登录）、**歌单来源**（勾选歌单 / 手动填歌单 ID）、**歌曲池**（同步 / 换一批 / 预览 / 找回 / 改上限 / 清空 / 音质）、**歌词**（预生成 / 全部重抓 / 重抓指定）、**工具**（一键安装 / 只部署 Mod / 生成音量条配置 / 启动游戏 / 修复依赖 / 打开文件夹 / 看日志 / 环境信息）。
  - 安全：只监听本机；所有 POST 要带页面内嵌的 `X-NR-Token`；动作白名单 + 参数校验；`subprocess` 传 argv 列表不拼 shell。
  - 缺依赖（requests / mutagen / cryptography / PIL）时，动作前自动补装（腾讯云 → 清华源），`qrcode` 加入 `PIP_PKGS`。
- **根目录只留 1 个入口 bat `网易云电台.bat`**：删除原来 01~10 + 一键安装 共 11 个根 bat、`tools/ensure_deps.bat`、`tools/make_bat_09.py`；面板里每个按钮都能对应到原来的 bat（README_必读.txt 有对照表）。
- **歌词三家兜底**：`lyrics_pregen.py` 网易云查不到时依次用 QQ 音乐、酷狗音乐公开接口（不用登录）；`_artists_text()` 兼容网易云 `[{"name"}]` 与统一接口的 `"A / B"` 字符串。
- **`install_mod.py` 迁移 provider**：升级时把 `provider` 在 runner 的 `.radio_prefs.json` 与 `config.json` 间对齐（prefs 为真源）。

### 内部 / 清理

- `check_repo.py` 版本号六处：`tools/install_mod.py`、`tools/make_release.py`、`网易云电台.bat`、`tools/panel.py`、`README_必读.txt`、`AI安装指令.md`。
- `make_clean_pkg.py`：正向断言「根 bat 恰 1 个且是 `网易云电台.bat`」+ 必需文件加 `tools/panel.py`；排除表加 `test_sources.py`；`ensure_deps.bat` / `make_bat_09.py` 不再断言。
- 新增 `tools/test_sources.py`（离线单测：keys / errors / qq / kugou / provider / accounts / pool_resolution / lyrics_parse），`check_repo.py` 第 6 项自动跑。
- 文档全量改写旧 bat 口径：`README_必读.txt`、`AI安装指令.md`、`docs/AGENTS.md`、`AGENTS.md`、`docs/CONTRIBUTING.md`、`docs/AI协作指南.md`、`docs/README.md`、`docs/工作流.md`、`docs/踩坑记录.md`、`.github/*` 模板。

## v1.5.4 · 2026-12-18

小版本（补丁 / 小更新）：修「升级 / 换包以后，调好的歌曲数量又被打回 30 首」这类会偷偷改设置的问题，顺手管住旧文件占地方。

### 修复 / 改进

- **歌曲数量等玩家设置迁到 runner 侧**：新增 `tools/nr/prefs.py`，`pool_tracks` 等存在 `<runner>\.radio_prefs.json`（`schema: nr.radio_prefs.v1`）。读取优先级 `--pool` > prefs > `config.json` 的 `game_radio.*`；`--pool N` 双写（prefs 真源 + `config.json` 同步一份）；首次非只读运行把沿用的上限迁进 prefs；`install_mod.py` 升级时把旧 `config.json` 的 `pool_tracks` 迁入 prefs。换包 / 删包 / 重装 / 换电脑都不丢。
- **`一键安装.bat` 直接回车 = 沿用当前数量**：新增 `sync_radio.py --show-pool`（只读输出 `max(上限, 池内曲目数, 盘上音频数)`），一键安装取它当默认值并显示（如「直接回车=100 首」）；`POOL` 输入加 `findstr` 数字校验；补上缺失的 `:NOPY` 标签（原来的无 Python 提示块是死代码）。
- **缩池前确认**：歌曲数超过上限时，交互式运行（双击 02 等）先问 `确认缩池？[y/N]`（默认不缩）；非交互（`--quiet` / 管道 / 后台）只记日志、不缩；`--yes` / `--dry-run` 直接执行。
- **`removed-music` 保留最近 10 批**：`KEEP_TRAYS=10`、`--keep-trays K`（0 = 不清理）；`prune_trays()` 只保留最近 K 个 `tray-*` 整批删最旧，缩池与换血退池后各调一次；`retire_tracks` 的 tray 目录同秒撞名加 `-2/-3` 后缀防 `_retired.json` 互盖。`--summary` 与 `07/08/10` 显示 removed-music 占用（首数 / 批数 / MB，超上限带 ⚠），正常结束也打一行。
- **`10-扩充歌单.bat` 超 120 首提醒**：歌词库单模块 256KB 上限（约 120~130 首封顶），超了先提醒并问 y 才继续（歌本身照常能播）。
- **部署不再往游戏目录塞开发目录**：新增 `tools/nr/layout.py`（`MOD_DEV_DIRS` / `REPO_DEV_PREFIXES` / `KEEP_FILES`），`install_mod.install_to()` 顶层跳过 `tools/ mods/ docs/ sdk/ scripts/examples/`、`copytree` 用 `layout.mod_ignore`；`upgrade.find_leftovers()` 判据改为「`layout.MOD_DEV_DIRS` 里有、runner 里也有」；`make_clean_pkg.py` 排除表共用同一份。升级时提示旧版留下的这批目录可删（不删也不影响玩）。
- **`09-更新PC音量条配置.bat` 文案改对**：插件不会把游戏内调过的音量写回 `radio.ini`，只有改过 `radio.ini` 的 volume / 键位才需要重跑；`make_bat_09.py` 同步改并重新生成。
- **`find_python.bat` 自动下载加 SHA256 校验**：`PY_SHA256`（Python 3.12.10 amd64，官方 MD5 交叉验证）+ `:VERIFY` 子程序（大小 ≥ 20MB + `certutil -hashfile SHA256` 第 2 行 + 去空格 `/i` 比较）；校验失败删文件换下一个源。

### 内部 / 清理

- 删掉不再使用的 `tools/patch_oneclick_09.py`（09 bat 由 `make_bat_09.py` 生成）。
- `split_song_name` 收成一份：唯一真源 `tools/nr/song_name.py`，`sync_radio.py` 与 `lyrics_pregen.py` 都 import；`test_split_song_name.py` 改直接 import（21 例）；`check_repo.py` 新增第 6 项「回归测试」（跑 `tools/test_*.py`），CI 也独立跑一遍。
- 隐私名单匹配改为 `basename.lstrip('.')`（`.radio_state.json` 带点也能拦住），`check_repo` / `make_clean_pkg` / `make_release` 三处 + `.gitignore` 补 `.radio_state.json`。
- 清理遗留配置字段：`duck / hotkeys / overlay / autostart / play_trial / cache_max_mb` 从 `nr/config.py` 的 `DEFAULTS` 与 `config.example.json` 删除，旧 `config.json` 读到这些字段自动丢弃（`ZOMBIE_KEYS`）。
- `.radio_state.json` 加 `schema: nr.radio_state.v2`（`load_state` 补、`save_state` 强制写）；本机旧文件无 schema，下次写盘补上。
- 本机部署 hook `.git/hooks/netease_deploy.py`：锁加 mtime 过期（`LOCK_STALE_SECONDS=3600`，超 1 小时自动清），`finally` 只删自己 pid 写的锁。

### 文档

- `更新说明` 纳入仓库 `release-notes/更新说明_v<版本>.txt`（已迁入 v1.5.3、新写 v1.5.4）；`make_clean_pkg.find_notes` 顺序 `--notes` > `release-notes/` > 仓库根 > 归档；`release-notes/` 加入打包排除（只以包内 `更新说明.txt` 出现）。
- `README_必读.txt` / `AI安装指令.md` / `docs/README.md` / 根 `AGENTS.md` / `docs/AGENTS.md` / `docs/工作流.md` / `docs/CONTRIBUTING.md` / `docs/AI协作指南.md` 同步：一键安装回车沿用、数量在 `.radio_prefs.json`、缩池确认、10 号超 120 提醒、09 文案、部署不再装开发目录、`split_song_name` 单源、`check_repo` 6 项、`tools/nr` 新模块（`layout.py` / `prefs.py` / `song_name.py`）。

### 打包 / 发布

- `make_clean_pkg.py`：`EXCLUDE_PREFIX` 由 `layout.REPO_DEV_PREFIXES` 拼出并加 `release-notes/`；`KEEP_FILES` 取 `layout.KEEP_FILES`；`DEV_PY_NAMES` / `EXCLUDE_NAME` 去 `patch_oneclick_09.py`；`find_notes` 优先仓库 `release-notes/`；隐私判定统一 `is_private()`。
- 版本号六处升到 **v1.5.4**（`install_mod.py` / `make_release.py` / `01-安装Mod.bat` / `一键安装.bat` / `README_必读.txt` / `AI安装指令.md`）。
- 纯净版 `网易云电台Mod_v1.5.4_纯净版.zip`（**145 条目 / 22.64 MB**，顶层 `网易云电台Mod_v1.5.4/`，包内 `SHA256SUMS.txt` 144 条、缺 0 / 多 0 / 不符 0；`更新说明.txt` 取自 `release-notes/更新说明_v1.5.4.txt`，5,625 字节；`tools/nr/` 9 个模块含新增 `layout.py` / `prefs.py` / `song_name.py`）。

---

## v1.5.3 · 2026-12-18

小版本（补丁 / 小更新）：给「把歌变多」补上玩家入口 —— 以前只能命令行，文档也没写。

### 新增

- **`10-扩充歌单.bat`**：双击输入目标总数（回车取消 / `a` = 100 首），在**保留现有全部歌曲**的前提下把池子补到该数量
  （30 → 100 就是再下 70 首），并把目标数写回 `config.json` 的 `pool_tracks`。
  和 `07-更新歌单.bat`（换血：退 N 补 N、总数不变）区分开，两个 bat 的说明里互有指引。
  等价命令：`python tools\sync_radio.py --pool 100`。

### 文档

- `README_必读.txt` 新增【想多装几首（扩容）】一节，并把 bat 清单补成「十一个 bat」（含 10 号）。
- `AI安装指令.md` 补 10 号 bat 的分工行、目录树、扩容操作说明；`docs/README.md` / `docs/AGENTS.md` / `docs/CONTRIBUTING.md` / `docs/工作流.md` 的 bat 数量同步。
- `07-更新歌单.bat` 结尾与 `一键安装.bat` 开头提示补 10 号 bat 指引；`sync_radio.py` 池满提示改为指向 `10-扩充歌单.bat`。

### 打包 / 发布

- **新增 `tools/make_clean_pkg.py`（外发纯净版）**：把 12-17 留在仓库外的 `build_clean_pkg.py` 规则迁入仓库并补全 —— 只留玩家双击就能用的最小集（v1.5.3 包 142 条目 / 22.64MB，顶层 `网易云电台Mod_v1.5.3/`），自带 `更新说明.txt`（`--notes` / 自动找 `更新说明_v<版本>.txt`）与按纯净版实际文件重写的 `SHA256SUMS.txt`（141 条），自检含 `mod/profiles/`、歌词库占位、`tools/ensure_deps.bat`、根 bat 11 个等正向断言。
- 文档（`工作流.md` §7、`docs/AGENTS.md`、`docs/CONTRIBUTING.md`、`docs/AI协作指南.md`、根 `AGENTS.md`）改正：以前把 `make_release.py`（完整仓库快照，只排 8 个开发文档）误标成「纯净版」，现在明确区分两种包：**纯净版（外发）= `make_clean_pkg.py`**、**开发快照 = `make_release.py`**。

---

## v1.5.2 · 2026-12-18

小版本（补丁 / 修 bug）：修掉「装了新版本之后再也换不了歌」的问题。

### 修复

- **装新版本后「07-更新歌单」失效（重要）**：换到新版本目录后，歌曲池状态因为跟着安装包走而丢失，
  脚本把 `music` 里已有的歌全部当成「你自己新加的」保护起来，于是永远没有可退的旧歌 ——
  点更新歌单只会提示「没有新歌可换」，配置的上限（默认 30 首）也形同虚设。
  现在状态改为跟着**游戏目录**保存，换包 / 删包 / 重装都不再影响；老用户首次运行自动迁移，不用手动操作。
- **「07-更新歌单」的概况查看不再改动状态**：以前只看一眼概况（不实际换歌）也会把状态写盘，
  连带着把歌全标成「自己加的」。现在纯查看、纯试算都真正只读。
- **找回被换掉的歌**（`--restore`）后，这些歌会被误标成「你自己加的、不再参与换歌」，
  且排序时间被重置成「现在」。现在按退池时留下的清单原样还原，歌名、时间、可换血状态都回到换掉之前。
- 维护用 `--unadopt`（清掉误标的「自己加的」标记）之前判断不出来、总是报 0 首，已修。

### 说明

- 如果你之前已经在旧版本上遇到过「换不了歌」，升级到这一版后会自动恢复可换血状态，无需手动处理。

---

## v1.5.1 · 2026-12-18

小版本（补丁 / 修 bug）：骑自行车戴头盔时的电台操作与开车一致；歌词不再压右下角载具信息卡；兼容玩家已装的其他 VISE。

### 修复

- **骑自行车戴头盔**：轮盘控制面板只剩「音量加 / 音量减」两行、B/X 切不了歌、轮盘上下键调的是游戏电台音量、歌名进度条不显示 → 现在与开车时一致（面板完整 8 行、B/X 切歌、轮盘上下调网易云音量、进度条显示）。asi 补丁 14（5 处 `g_custom_live` → `g_custom_here`，汽车关电台 / 原版电台行为不变）。
- **歌词压住右下角载具信息卡**（佩罗/先驱者 + 驾驶权限/防盗/追踪器）：默认底边 0.86 → 0.78，旧默认值（0.962/0.86）自动迁移，手动调过的保持不变。
- **玩家自己装过别的 VISE**：安装器检测到已有 VISE 时先备份 `vise.ini`，把启用态的 `vise-menu.asi` / `vise-mnk.asi` / `vise-console.asi` / `hello.asi` 改名 `<原名>.<时间戳>.off`（不删除，可回滚），装完列出其他 `.asi` 只提示不动。
- `sync_radio.py` 退池加路径守卫：state 里文件名含路径时不会移/删 music 目录外的文件。

### 打包 / 文档

- 发布包内 `SHA256SUMS.txt` 改为按包内实际文件重写（不再带被排除的开发文档条目）；包内顶层目录名随版本号 `网易云电台Mod_v1.5.1/`。
- `README_必读.txt` / `AI安装指令.md` 修正「一键安装 = 04+01+02+09」「十个 bat」，补「装过别的 VISE 不用手动卸载」。
- 版本号开始用三段小版本号；`check_repo.py` 校验六处版本一致并支持 `vX.Y.Z`。

---

## v1.5 · 2026-12-17

新增 PC 键鼠端音量条与操作提示；玩家自加的歌正式受保护。这一版的**体积和稳定性**改动比功能多。

### 新增

- **PC 键鼠操作体系**：`=` / `-` 调音量（屏幕右侧竖音量条 + 百分比）、`HOME` / `END` 切歌、
  `PGUP` / `PGDN` 换音源、`PAUSE` 暂停、`INSERT` 开关歌词。
  任何时候生效，不用打开轮盘；按下后右下角显示「键名 + 动作」。
  （`mod/scripts/radio_pc.luau` + `tools/gen_radio_pc_config.py` + `09-更新PC音量条配置.bat`）
- **玩家自己往 `music\` 加的歌**：放进 VODKA 的 `plugins\gta6-custom-radio\music\` 就能用。
  自动认出新文件、自动抓歌词、**永不被换歌脚本退池**。
  文件名支持 `歌名 - 歌手.mp3` / `01. 歌名 - 歌手.mp3` / `歌名_歌手.mp3` / `歌名.mp3`。
  （`sync_radio.py` 的 `split_song_name` 拆分 + `adopt_existing_files` 补登记 + `retire_tracks` 排除）
- **`06-重抓指定歌词.bat`**：某一首歌唱错时，输入歌名或歌手单独重抓，不用整批重跑。
- **`09-更新PC音量条配置.bat`**：游戏内调过音量后，把值同步给音量条显示。
- **歌词设置分区**：游戏「设置 → 显示」最末尾多了 7 行（`Show lyrics` / `Lyrics font +/-` /
  `Lyrics up/down/left/right`）。标签是英文，引擎限制改不了。
- **`make_release.py`**：一条命令打发布包，自带 CRC 回读 + 中文名 UTF-8 标志位校验 + 隐私文件扫描。

### 改进

- **安装器能认出你在用哪一版**：装完会在游戏目录留一份 `.mod_install.json` 记住版本。
  以后升级不用你自己说「我是从 1.3 来的」，它会自己判断要不要做迁移。
- **覆盖前先备份你的设置**：`vise.ini`、`radio.ini`、`vise-menu-settings.json`、`vise-mnk.ini`
  会先拷到 `.mod_backup\<时间日期>\`，安装结束打印路径。想找回手调过的音量就自己拷回去。
- **旧版留下的开发目录会提示但不删**：`scripts\examples`、`sdk`、`docs`、`tools`、`mods`
  只报「目录 + 文件个数」，清不清自己决定。（`profiles` 是运行时必需，不在提示范围内。）
- 电台状态查询从「每 tick 调 native」改为 **0.5 秒一次**，减少无谓开销。
- 歌词计时用 `vise.time.clock()` 墙钟增量（`GET_GAME_TIMER` 只用于判断暂停——轮盘打开时游戏减速会拖慢它）；单帧 dt 上限放到 5 秒，卡顿不再让歌词丢时间。
- 切走 3 秒以上再切回网易云电台：随机换一首新歌从头播（不足 3 秒则原地继续），歌词跟着从头开始。
- 歌词进度新增前奏/间奏细进度条；`LT`/`RT` 改为歌词速度微调（仅当前这首有效，换歌复位）。
- `一键安装.bat`：依赖 → 部署 → 同步一把跑完，新手只需要这一个。

### 修复

- **比 v1.3 还早的老版本能被认出来了**：以前这类安装没有可识别的版本标记，
  升级时会被当成「全新安装」—— 配置不备份、也不提示跑 05。现在统一认作「早期版本」，
  和 v1.3 走同一套升级路径（备份配置 + 提示跑 05）。判断依据是「有插件本体
  `gta6-custom-radio.asi`，但没有 `netease_lyrics.luau` / `radio_pad_all.luau`」。
- **从 v1.3 升级上来没有歌词**：安装器把「生成的歌词库占位」当成了「一律跳过」，
  而 v1.3 的包里根本没有那个文件 → 装完后有歌有声音但没歌词，重装多少次都不会好。
  现在只在目标文件**已存在**时才跳过，全新安装和旧版升级都能正确创建。
- **微软商店 Python 占位符误判**：`where python` 命中商店占位符导致后续全失败。改为 `sys.version_info` 判定 + 自动下载安装。
- **状态缺失导致重复下载**：`sync_state.json` 丢了会重下一批同名歌并加 `(1781)` 后缀。已加去重兜底。
- **设置页歌词分区整排空行**：标签改英文 + 行数硬保护。
- **`05-预生成歌词.bat` 完全跑不起来**：Python 三引号里的 `\f` 被转义成换页符 0x0C，
  路径变成了 `tools` + `\x0c` + `inder.bat`。按字节修复，并加了控制字符扫描。
- **`06-重抓指定歌词.bat` 没装 Python 时闪退**：改用 `find_python.bat` + 兜底分支。
- **`一键安装.bat` 输出乱码 / 失败分支走错**：`chcp 65001` 下 `goto` 标签按字符偏移会错位，改回 GBK + `chcp 936`。
- **`--pool` 参数不写回 `config.json`**：池满提示现在会教你怎么加歌 / 扩容。
- **`make_release.py` 把包扔在日期根目录**：固定写入 `其他_未分类\`（归档规范）。
- `sync_radio.py` / `lyrics_pregen.py` 顶层只捕 `KeyboardInterrupt`，其它异常会把 traceback 糊玩家一脸。
  已改为「原因 + 位置 + 三条自救办法」，完整堆栈写日志。
- `vise.ini` 里的 `game_tick = frame` 不是 VISE 0.5.2 的合法键（每次启动刷 WARN），已删。

### 文档

- 新增 **`AGENTS.md`** —— AI 接手入口，十条铁律 + 必读清单 + 环境自检 + 收工自检。
  clone 到任何机器都跟着走，不依赖本地记忆。
- `README_必读.txt` 从 197 行精简到 98 行（-50%），只留玩家真正要看的。
- 新增 `docs/AI协作指南.md`、`docs/工作流.md`、`CONTRIBUTING.md`。
- 新增 issue 表单、PR 模板、CI 自检（`tools/check_repo.py`）。

---

## v1.4 · 2026-12-16

从「要 AI 带着装」变成「双击就能装」。这一版开始有发布包。

### 新增

- **`一键安装.bat`**：新手只需要这一个 —— 装依赖 → 部署 Mod → 同步歌单，全程不用命令行，不用 AI。
- **`07-更新歌单.bat`**：把最旧的 N 首移到 `removed-music`（不硬删），再从歌单补 N 首新的。
- **`08-找回换掉的歌.bat`**：换掉的歌随时能找回，选 1 只找回最近一批、选 2 全部搬回。
- **asi 补丁源入库**：`tools/localize_custom_radio.py --build` 可从 `.asi.orig` 原版重新生成汉化补丁，
  路径无关化。以前补丁是「黑盒二进制」，换机器就抓瞎。
- **右下角 overlay 歌词**：GTA6 粉橙主题、卡拉OK 进度染色、下一句预览。仅网易云电台有效。
- **手柄 Y 开关歌词**（后由 v1.5 的 `INSERT` 补充键鼠路径）。
- `docs/工作流.md`、`docs/AI协作指南.md`。

### 改进

- 歌词实现从「后台服务」演进为**离线版**：歌词全部打包进脚本，不再需要额外进程。
- 歌曲识别改用文字标签 id，比之前稳定。
- 轮盘音量键改为十字键上/下（不再占用 Y）。
- 版本号统一到 v1.4（`install_mod.VERSION` / `01-安装Mod.bat` 标题 / `AI安装指令.md` 示例目录名）。

### 修复

- 每日推荐接口失效 → 修复；小歌单填不满时给出明确提示。
- `.gitattributes` 定为 `* -text`（保留原始字节），仓库与安装包的校验和从此一致。
- `一键安装.bat` 用 `chcp 65001` 时中文乱码 / `goto` 错位 → 改 GBK。

---

## v1.3 · 2026-12-16（初始导入）

第一个能用的版本。把游戏电台轮盘里的一个台换成「网易云电台」，播放使用者自己账号的
「我喜欢的音乐」，右下角显示滚动歌词。

- VISE 0.5.2 + GTA6 Custom Radio 1.7.3（汉化 + 二进制补丁）
- 读网易云「我喜欢的音乐」/「每日推荐」，下载到插件 `music\`
- 歌词走 PIL 预渲染 PNG（**不能用** VISE ImGui 画中文，无字形）
- Python 依赖：`requests` `mutagen` `cryptography` `pillow`

> 迁移前的 v1.3 副本在 `F:\gta_mod\网易云电台_迁移包_2026-12-16\`，只作历史对照，
> 含未修复的接口限流问题。**以本仓库为准。**

# AGENTS.md — AI 接手入口（必读 · 完整版）

> **给任何 AI / 新会话的第一句话**：
> 本仓库是由 AI 协助开发的 GTA6「网易云电台 Mod」。你（AI）在动任何代码、跑任何 git 命令之前，
> **必须先读完本文件**，再读 `踩坑记录.md`（每天遇到的问题）、`AI协作指南.md` 与 `工作流.md`（都在本目录）。
> 本文件是硬规则摘要，细节在那两份文档里。
>
> 本文件位于 `docs/`，完整版在这里。仓库根目录的 `AGENTS.md` 是**精简入口**（只含三条最要命的规则 + 指向本文件），
> 它存在的唯一原因是 Codex / Cursor / Claude Code 这类客户端**只在仓库根目录找 `AGENTS.md`**。
> **两份都要能对上，改规则时优先改本文件，再同步根目录那三条。**

---

## 0. 三分钟上下文

- 它是什么：GTA6（Xbox 1.0.2.1，经 **VODKA** 兼容层在 Windows 跑）里的网易云电台 Mod。用 **VISE 0.5.2** + **GTA6 Custom Radio 1.7.3**（汉化 + 二进制补丁），把游戏电台轮盘里一个台换成「网易云电台」，播放使用者自己账号的「我喜欢的音乐」，右下角显示滚动歌词。
- 技术栈：Python 3.8+（`requests`/`mutagen`/`cryptography`/`pillow`）、Windows bat、VISE Luau 脚本、asi 补丁。
- 目录约定：`<repo>` = 本仓库目录；`<runner>` = 含 `vodka.exe` 的目录（例 `D:\VODKA`）。
- **源 vs 产物**：`<repo>\mod\` 是源；`<runner>\plugins\`、`<runner>\scripts\` 是 `tools\install_mod.py` 部署出来的产物。

## 1. 十条铁律（违反会出事故）

1. **⛔ commit 不许临时指定作者名。** 直接 `git commit -m "..."`，什么都不加。
   禁止 `git -c user.name=... -c user.email=... commit`、`GIT_AUTHOR_NAME`/`GIT_COMMITTER_*` 环境变量、`--author="..."`、临时 `git config user.name`。
   提交身份只由 `git config`（仓库级/全局）决定。用 `@local` 之类假邮箱会让 GitHub 认不出作者、头像变绿色默认方块、贡献图不计数。
   > 本仓库历史上已因此产生两种 `@local` 假身份（共 11 个提交）。`-c` 不落盘，事后查 `.gitconfig` 完全看不到，极难排查。已统一改写为 GitHub noreply 身份。
   > 用户要换署名时，只在当次照做，且必须用**已在 GitHub 账号验证过的真实邮箱**。
2. **⛔ 本地改完别自己 PR / 别推 main。** 改动只留在工作区或本地分支，等用户验证完并**明确说「进行PR」或「提交」**才走推送流程。
   - 「提交」= 「进行PR」= 授权执行完整推送流程（commit + push + 开 PR），**不是「只 commit 不 push」**。
   - 没说这两个词 → 停在「本地已改、已自测」，主动汇报改了什么、怎么验证。
3. **绝不入库**：`tools/config.json`（含本机网易云 cookie）、`tools/sync_state.json`、`tools/runner_paths.json`、`tools/*.log`、`__pycache__/`、`music/` 歌池、`*.part`；以及 **runner 侧状态文件** `.radio_state.json` / `.radio_prefs.json`（不进仓库，落在 `<runner>` 下）。已在 `.gitignore`，**不要 `git add -f`**。
4. **不直接改 `<runner>` 里的产物**。要改就改 `<repo>\mod\...` 的源，然后 `python tools\install_mod.py --yes` 重新部署。
5. **改 `.asi` 必须走生成流程**：改 `tools/localize_custom_radio.py` → `python tools\localize_custom_radio.py --build`（从 `.asi.orig` 重建）→ 提交脚本 + 生成物。禁止用十六进制编辑器直接改 `.asi`。
6. **不要改换行**：`.gitattributes` 是 `* -text`（保留原始字节），改了换行 `SHA256SUMS.txt` 全部对不上。仓库文件有增删改后必须 `python tools\make_sums.py` 重算。
7. **改 bat 注意编码**：中文 bat 必须 **GBK + `chcp 936` + `set PYTHONIOENCODING=gbk:replace`**；用 UTF-8 + `chcp 65001` 会让 cmd 把中文 echo 当命令执行。v2.0 起根目录只有 1 个入口 bat `网易云电台.bat`（再加 `tools/` 下 `find_python.bat` 共 2 个）已统一，写入工具默认给 LF，**事后要转 CRLF**。
   > **⚠ 用 Python 脚本生成 bat 的致命陷阱（2026-12-17 踩过）**：三引号字符串里的 `\f`、`\t`、`\n`、`\b` 会被转义成控制字符。
   > 实例：`tools\find_python.bat` 的 `\f` 变成 0x0C 换页符，`05-预生成歌词.bat` 直接跑不起来、双击必失败。
   > **做法**：反斜杠一律用 `bytes([0x5c])` 或 `chr(92)` 拼；写完必须扫控制字符（0x00-0x1F 排除 0x09/0x0A/0x0D）确认为空。
8. **测试同步别指向真实 runner 的歌池**：新 clone 的 `sync_state.json` 是空的，`sync_radio.py` 认不出已有歌曲会重下一批（同名加 `(1781)` 后缀）。要测就在隔离临时目录造假 runner。
9. **不要碰 GitHub 登录态**：Edge cookie 是 App-Bound `v20` 加密，离线解不开。用 SSH / GCM。不要复制 Edge profile、不要开 `--remote-debugging-port`（会把 cookie 库清空，已踩过）。
10. **中文绝对路径禁止从 bash 传给 Python**：`python -c "...r'<归档目录>\...'"` 会因 argv 编码丢失而静默写错目录（多一层且不报错）。Python 里直接写原始字符串，生成后 `os.path.isfile()` 回查。

### 发布包规则（两种包；外发用「纯净版」，2026-12-17 起长期有效，2026-12-18 补齐入库）

- **⚠ 两种包别混**（以前文档把 `make_release.py` 的窄排除误叫「纯净版」，真正外发的最小集规则只活在仓库外的 `build_clean_pkg.py` → 已作废，2026-12-18 迁入仓库）：
  - **外发纯净版 = `tools/make_clean_pkg.py`**（玩家外发，唯一权威）：排除前缀 `.github/`、`docs/`（只放行 `KEEP_FILES` 两张图 `docs/install-steps.png`、`docs/preview.png`）、`mod/docs/`、`mod/sdk/`、`mod/tools/`、`mod/scripts/examples/`、`mod/mods/`；排除文件名 = 开发文档 / 开发脚本（`check_repo` `make_sums` `make_release` `make_clean_pkg` `localize_custom_radio` `diagnose_npc_voice` `test_split_song_name` `test_sources` `test_update` `make_update_manifest`）/ `SECURITY.md` / `.gitattributes` `.gitignore` / 仓库版 `SHA256SUMS.txt` / `radio_pc_config.luau` 占位 / 隐私文件；排除 `.pyc .pyo .log .part .tmp` 与 `__pycache__ music removed-music cache`。**前缀规则与 `install_mod.py` 部署共用同一份**（`tools/nr/layout.py` 的 `MOD_DEV_DIRS` / `REPO_DEV_PREFIXES` / `KEEP_FILES`）。**包内额外拼入** `更新说明.txt`（优先取仓库内 `release-notes/更新说明_v<版本>.txt`，其次仓库根、归档）+ 按纯净版实际文件重写的 `SHA256SUMS.txt`；版本号读 `install_mod.VERSION`，不另维护。
  - **开发快照 = `tools/make_release.py`**：完整仓库快照，只排 `EXCLUDE_FILES` 8 个开发文档 + `.github/`；给开发者 / 备份，**不是外发包**。
- **⚠ 纯净版绝不能排（排了玩家直接用不了，脚本有正向断言）**：`mod/profiles/`（VISE 运行时配置：hook RVA + 字节签名 + natives 映射表，**不是文档**；少了进游戏不生效）、`mod/scripts/lib/` 全部（少一个白屏）、`mod/scripts/lib/netease_lyrics_library.luau` 占位（面板不跑歌词预生成时靠它）、根目录入口 `GTA6云电台.exe`（打包好的启动器，无控制台）、备用 `网易云电台.bat`、`tools/panel.py`（面板本体）、`tools/` 运行脚本与 `tools/nr/*`。
- **保留**：`README_必读.txt`、`AI安装指令.md`、`docs/` 两张示意图、`mod/licenses/*`、`mod/plugins/*`、`mod/profiles/*`、`mod/scripts/*`、`mod/*.dll`、`GTA6云电台.exe`、`网易云电台.bat`、`tools/panel.py`、`tools/config.example.json`、`tools/find_python.bat`、`tools/gen_radio_pc_config.py`、`tools/install_mod.py`、`tools/lyrics_pregen.py`、`tools/start_game.py`、`tools/sync_radio.py`、`tools/nr/*`（含 `accounts.py`、`sources/`）。
- **新增开发文档 / 开发脚本必须同步加进 `make_clean_pkg.py` 的排除表**；玩家文档（`README_必读.txt` / `AI安装指令.md`）不要引用纯净版里没有的文件。
- **版本号用三段 `vX.Y.Z`**（用户 2026-12-18 要求）：新功能 / 大改动升次版本（v1.5 → v1.6），**补丁 / 修 bug / 小更新只升第三位**（v1.5 → v1.5.1）；改完版本号六处一起改（`tools/install_mod.py`、`tools/make_release.py`、`网易云电台.bat`、`tools/panel.py`、`README_必读.txt`、`AI安装指令.md`），`check_repo.py` 会校验；`make_clean_pkg.py` 直接读 `install_mod.VERSION`；CHANGELOG 按版本加条目。
- 打包后必须校验（脚本内置自检，任一不过返回 1）：`testzip` OK；中文名全带 0x800；无隐私文件/无歌曲；无开发目录残留（`docs/` 只许两张图）；无 pyc；无开发文档/开发脚本；根目录 exe 恰 1 个且是 `GTA6云电台.exe`（≥3MB）；根目录 bat 恰 1 个且是 `网易云电台.bat`；`mod/profiles/` ≥2；歌词库占位在；必需文件齐（含 `tools/panel.py`）；包内 `SHA256SUMS.txt` 与包内文件 缺 0 / 多 0 / 不符 0；顶层目录唯一。并解压到临时目录冒烟（`py` 语法、bat GBK+CRLF+chcp 936、工具 `--help`、`install_mod.py --find`）。详见 `工作流.md` §7。

## 2. 判断"当前行为什么这样"之前的必读清单

改代码前先看这些文件的 docstring / 注释，里面写了大量"为什么不能那样做"的实测结论：

| 文件 | 关键约束 |
|---|---|
| `docs/踩坑记录.md` | **按日期倒序的真实问题 / 事故**（现象 → 根因 → 解决 → 教训）—— 新电脑 clone / pull 后**先通读一遍**；解决新问题后在顶部追加一条 |
| `tools/nr/api.py` | 元数据必须走批量 `POST /api/v3/song/detail`（60 首/批），逐首 GET 会被风控 405 |
| `tools/sync_radio.py` | 只有「不存在/下架/无版权/不可播放/VIP/试听」才拉黑；CDN 403 是可重试的；**歌曲池状态写 runner 下 `.radio_state.json`**（`schema: nr.radio_state.v2`，不写 `tools\`，否则换版本必丢、换血永久失效）；**玩家设置（`pool_tracks` 等）写 runner 下 `.radio_prefs.json`**（`nr/prefs.py`，读取优先级 `--pool` > prefs > `config.json` 的 `game_radio.*`；`--show-pool` 只读输出当前上限）；缩池护栏：`len(tracks) > pool_target` 时交互式先问 `确认缩池？[y/N]`（默认 N），非交互（`--quiet`/管道）不缩只记日志，`--yes`/`--dry-run` 直接执行；`removed-music` 只保留最近 `KEEP_TRAYS=10` 批（`--keep-trays K`，0=不清理）；`--summary`/`--dry-run`/`--show-pool` 靠 `READ_ONLY` 收口到 `save_state()` 拦截，别在分支里各写判断；错名修复 `repair_misnamed_tracks`（`kg:` 存量，歌单行缓存 → `song_meta` → 搜歌手串**只认同 hash**，查不到跳过不猜；`_is_misnamed` 是「整串归一相等 / 成员集合相同」，**不能**写成「title 是 artists 任一成员」）由 `_repair_names()` 在 `repair_bad_format_tracks` 之后、池满早退之前和 `--lyrics-only` 里调用；**歌名带音频扩展名修复**（2026-12-23，同一 `_repair_names()` 里紧接错名修复调用）`repair_extname_tracks`（不联网、只按 `_clean_ext_name` 去 `title/artists` 尾部 `.mp3` 等 → `track_filename` 改名 + 副目录 + `write_tags` + state，幂等 / `dry_run` 只打日志）；**跨源兜底（2026-12-22，推翻 2026-12-18「不做跨平台找源」）**：当前音源永久取不到（`PERMANENT_KINDS`）时 `CrossFallback.handle_failure` 先告知、再只去「已登录的其他平台」（`_cross_probe`：accounts 有登录态且 `fetch_account()` 通过；没登录不碰）按 `_match_candidates`（歌名全等 + 歌手交集 + 时长 ±max(10s,4%)，翻唱/Live/remix 不取）兜底一次，成功 / 失败都告知；没登录其他平台 → 日志「没有登录其他平台（…）」停在这一步并记 `state["cross_pending"]`；之后登录其他平台再次同步 → `retry_pending` 再兜底一次（`tried` 记已试平台，登录新平台还能再试）；`READ_ONLY` 下不探测不下载不写盘；跨源成功写目标平台 key + `cross_from` 溯源；落盘共用 `download_track`（主循环也用它，别两处各写一份） |
| `tools/panel.py` 日志与任务输出 | 面板所有操作统一落盘 `%APPDATA%\NetEaseRadio\panel.log`（`_plog_write(kind,msg)`，行格式 `YYYY-MM-DD HH:MM:SS [类别] 内容`，类别 `[启动]/[任务]/[操作]/[设置]/[登录]/[客户端]/[导出]/[脚本]/[面板]`；`NR_ACCOUNTS_DIR` 可重定向）；`oplog()` 同时进内存 `OPLOG`（≤300）并落盘；`api_dev_cleanup`（`POST /api/dev/cleanup`）清旧版开发目录、`api_cleanup`（`POST /api/cleanup`）为工具页「一键清理」（见下一行）；`clear_job_lines()`（`POST /api/job/clear`）清内存输出 + OPLOG 并记 `[任务] 已清除任务输出`；`api_log_export`（`POST /api/log/export`）打包任务输出 + 操作记录 + `panel.log`（`_export_window_lines` 截最近一段）/ `sync_radio.log` / `lyrics_pregen.log`（最近 2 小时）/ `vise.log`，落点 `E:\GTA6导出`（存在时）→ 桌面 → AppData `exports/`；前端 `api()` 只对**非 400/409** 调 `reportBug`（业务拒绝不报 `[异常]`，`err._reported = true` + `POST /api/clientlog` 落盘 + 10 秒去重）；引导弹窗 `#guide-modal` 用 `UI_NOASK`（`panel_ui.json`）记「不再提示」，`refresh()` → `maybeGuide("login")`、登录成功 → `maybeGuide("pool")`；**单测 monkeypatch `os.path.isdir` 要用 `*a, **k` 接住 `dir_fd`**（否则拦不住 `E:` 分支会把导出真写进 `E:\GTA6导出`）；**玩家可见提示统一走 `humanerr`**（`_LOG_MISSING_NOTE` / `_log_missing_note()`：日志文件不存在 = 正常空态，`lyrics_pregen.log` 只有出错崩溃才写、没内容是正常的；`_export_window_lines` 只在真读不了时才给「读不了这个日志」；前端 `_msg` / `_toastErr` / `LOG_EMPTY`；导出报告头部有快照说明）；**歌词统计口径（v2.3.1，2026-12-23）**：前端歌词统计只认最新一份 `/api/lyrics-info`（`LYR_INFO` / `_noteLyricsInfo`，别回退旧 `OV` / `OV_LI`）；「有歌词」= 池子 − 真缺歌词数（`_okLyrics`：`MISSING_LOADED` 时 `pool - MISSING_LYRICS.length`，加载前用 `with_lyrics` 兜底）；缺歌词判定 `_lyrics_missing()` 与 `lyrics_pregen` 的 `missing` 对齐 —— **只按标题 / 歌手特征排除纯音乐（`_is_inherently_nolyric(title, artist)`），不得拿 `lyrics_cache.json` 空条目当「本身无词」证据**（平台搜到歌但没收录歌词 ≠ 本身无词；要列进缺词清单） |
| `tools/nr/client_cookie.py` | 读 `%LOCALAPPDATA%\Netease\CloudMusic\webapp91x64\Cookies` |
| `tools/nr/humanerr.py` | **玩家可见提示统一出口（v2.3）**：`human_err(e, default)` 把异常翻成一句中文（文件不存在 / 权限占用 / 磁盘满 / 超时 / 断网 / 缺依赖 / HTTP / SSL / 代理；认不出的压单行去英文前缀并截断 120 字，永不抛异常），`is_missing(e)` 判「文件不存在」；纯标准库、不 import requests（CI 最小环境可跑）；**玩家可见文本禁止 `%r` / `repr(e)` / 裸英文异常类名**，新提示一律走它 |
| `tools/nr/discover.py` | runner 判定只认目录里有 `vodka.exe` |
| `tools/nr/upgrade.py` | 版本记录写在 **runner** 目录（`.mod_install.json`），不写包目录；`profiles/` 绝不能当残留删（VISE 运行时必需）；新增迁移只往 `MIGRATIONS` 追加，不动老逻辑 |
| `tools/panel.py` 工具页「一键清理」 | 2026-12-23 新增：`_cleanup_plan()` 扫描 6 类残留（`removed-music` 删歌回收站 / `.mod_backup` 旧配置备份 / `update_backup` 更新前旧程序备份 / 旧版开发目录 `MOD_DEV_DIRS` / `__pycache__` / `%TEMP%` 里 `nr_update_*`、`nr_login_*.png`、临时 Cookie 副本），每项带**允许根目录**；`_cleanup_scan()` 给 `api_state().cleanup`（只回名称 / 说明 / 文件数 / 字节数，不带路径）；`api_cleanup()`（`POST /api/cleanup`）删前 `_cleanup_guard()` 校验在允许根内且非符号链接 / 联接点，`JOB` 运行中或 `UPDATE["installing"]` 时拒绝（409），小结记 `oplog`「一键清理：清理 N 项（…），释放 X」；**永远不碰** `music` 歌曲、歌词库、`profiles`、账号、设置、日志、`lyrics_cache.json`；前端 `#sub-tools` 第三张 `.tile.hact.mint` → `#cleanup-modal`（`openCleanup` / `doCleanup` / `closeCleanup`，副标 `#tools-cln-sub` 显示可清理大小）；单测 `test_tools_cleanup()` |
| `tools/nr/updater.py` | **自动更新核心（v2.3 起，v2.5 增量 + 续传）**：`parse_manifest` / `check_update` / `download_zip`（`.part` + Range 断点续传 + 默认 3 次重试）/ `plan_delta` / `download_delta`（增量包抽所需文件 + Range 从完整 zip 补大文件，逐文件 sha256/size 校验，只在临时目录产树）/ `verify_zip` / `extract_zip` / `read_package_version` / `install_tree`；只认 GitHub 官方 HTTPS 域名（含跳转校验）、只升不降、zip 外层 SHA256 + 包内 `SHA256SUMS.txt` 双校验、防 zip slip / 符号链接 / 重复或多余条目、隐私文件（`PROTECT_NAMES`）永不覆盖、覆盖前备份失败回滚；改完跑 `python tools\test_update.py`（140 项，`check_repo.py` 第 6 项 + CI 都会跑）。清单固定读 `releases/latest/download/update.json`；`plan_delta`/`download_delta` 失败由面板回退完整包，绝不直接用未经校验的增量数据写安装目录 |
| `tools/make_update_manifest.py` | **发布辅助（v2.3，不进纯净版）**：校验纯净版 zip（复用 `updater.verify_zip`）→ 生成 `update.json`（基础 7 字段 version / zip_url / sha256 / size / notes / published_at / page_url + `files` / `patch` 共 9 字段，字段不多不少）+ 增量包 `*_delta.zip`（压缩后 ≤256KB 的小文件，平铺相对路径；`--no-patch` 可只出老格式 patch=None）→ 内部自检 `updater.parse_manifest`；只给 `.github/workflows/release.yml` 用；改完跑 `python tools\test_update.py` |
| `.github/workflows/release.yml` | **自动发版（v2.3）**：push main / workflow_dispatch → 已有 `v<版本>` Release 则跳过 → `check_repo.py`（全量，含 SHA256SUMS） → `make_clean_pkg.py --no-bump` → `make_update_manifest.py` → `gh release create` 上传完整包 zip + `_delta.zip` + `update.json`（latest，只用内置 `GITHUB_TOKEN`，不引第三方 action） |
| `tools/launcher.py` / `tools/build_exe.py` | 根目录 `GTA6云电台.exe` 的源码与打包脚本（PyInstaller `--onefile --windowed`，需在开发机装 pyinstaller）；启动器找 Python（`py -3` → PATH → 注册表 → 常见目录，找不到静默跑 `find_python.bat /auto`）后用 `pythonw` 启 `panel.py`，因 PyInstaller 的 Job Object 会在启动器退出时带走子进程，启动器留在后台等面板退出（`BREAKAWAY_FROM_JOB` 被系统拒绝时自动走这条） |
| `tools/make_clean_pkg.py` | **外发纯净版唯一权威**：排除前缀 / 文件名 / 扩展名 + `KEEP_FILES` 两张图；额外拼 `更新说明.txt` + 包内重写 `SHA256SUMS.txt`；正向断言 `mod/profiles` / 歌词库占位 / `tools/panel.py` / 根 exe 恰 1 个（`GTA6云电台.exe`）/ 根 bat 恰 1 个（`网易云电台.bat`）；新增开发文档或开发脚本要同步加进排除表 |
| `tools/make_release.py` | **开发快照（非外发）**：`EXCLUDE_FILES` / `EXCLUDE_PREFIXES` + `is_release_file()`，只排 8 个开发文档 + `.github/` |
| `tools/install_mod.py` | `_skip_generated` 只在**目标已存在**时才跳过，否则全新安装会永久缺文件（v1.3 升级没歌词就是这个 bug）；`install_to` **只增不删**；部署顶层跳过 `layout.is_dev_mod_path`（`tools/ mods/ docs/ sdk/ scripts/examples/` 不再往游戏目录塞），`copytree` 用 `layout.mod_ignore` + `_skip_generated`；`sync_config_paths` 在升级时把 `config.json` 的 `pool_tracks` 迁入 runner 的 `.radio_prefs.json`（prefs 已有则以 prefs 为准回填 config） |
| `tools/nr/layout.py` | **开发侧目录唯一真源**：`MOD_DEV_DIRS` / `REPO_DEV_PREFIXES` / `KEEP_FILES` / `is_dev_mod_path()` / `mod_ignore()`；`install_mod.py`（部署跳过）与 `make_clean_pkg.py`（打包排除）共用，改规则只改这里 |
| `tools/nr/prefs.py` | 玩家设置文件 `.radio_prefs.json`（`PREF_SCHEMA=nr.radio_prefs.v1`，`load_prefs`/`save_prefs` 原子写）；换包/重装不丢 |
| `tools/nr/song_name.py` | `split_song_name` + `strip_audio_ext` 唯一真源（`sync_radio.py` / `lyrics_pregen.py` / `nr/sources/kugou.py` 都 import 它）；**歌名 / 歌手永远不带音频扩展名**（2026-12-23：酷狗云歌单行 `name` 自带 `.mp3` → 歌名成「白日梦醒.mp3」→ 歌词搜不到；`strip_audio_ext` 去掉尾部 `.mp3/.flac/.m4a/.ogg/.wav/.aac/.wma/.opus/...`，只有扩展名时原样返回）；存量由 `sync_radio.repair_extname_tracks`（不联网，改名 + 副目录 + 写标签 + state，幂等 / dry_run）在 `_repair_names()` 里修；改完跑 `python tools\test_split_song_name.py`（28 例，`check_repo` 第 6 项 + CI 都会跑） |
| `tools/test_update.py` | 自动更新器离线单测（140 项）：清单（含 files/patch 严格校验与向后兼容）/ 限流 403 识别 / 下载续传与重试 / 下载校验 / zip 安全（zip slip、符号链接、重复、多余）/ 解压 / 覆盖备份回滚 / 增量计划与增量下载（含 Range 补取、篡改/未登记/穿越拒绝）/ `make_update_manifest.build_manifest` |
| `mod/scripts/netease_lyrics.luau` | 歌词**不能**用 VISE 的 ImGui 画中文（无字形）→ 走 PIL 预渲染 PNG；**不要**定时调 `_FIND_ENTITY_RADIO_SONG_TEXT`（会让 HUD 收不起来）；**不要**用 `_TEXT_LABEL_TO_STRING`（传 hash 会崩） |
| `tools/lyrics_pregen.py` | 输出 `<runner>\scripts\lyrics\*.png` + `lib\netease_lyrics_index.luau` + 分片 `netease_lyrics_sNN.luau`（`netease_lyrics_library.luau` 只是占位，仓库里那份别动；`install_mod.py` 的 `GENERATED_REL` 会跳过不覆盖）；汇总必须写清口径：`format_summary()` 输出「歌曲池 N 首 → 歌词库 M 首（有歌词 / 暂无歌词占位）」+ 获取失败没进库 / 其他版本 / 未找到歌词（`pool` = 去重后扫到的全部歌 = 面板歌曲池页口径）；`missing` 只放「确认无歌词」（占位进库），获取失败归 `skipped`（下次重试）；主路径没歌词时允许 `_fetch_alt_from_source` 降级找**同名**其他版本并标 `alt`（提示可能有差异，只取 tier 3、歌名规范化后必须完全相等、按时长差/有无歌手排序） |
| `mod/plugins/gta6-custom-radio/radio.ini` | 大量游戏内行为参数，改之前先读 `AI协作指南.md` §6 |

## 3. 环境自检（接手第一件事）

```bat
cd /d <repo>
python -c "import sys;assert sys.version_info>=(3,8)"   :: 不要用 where python 判断（商店占位符会误判）
python tools\install_mod.py --find                       :: 看探测到的 runner
git status -sb                                           :: 看本地是否领先/落后
git log --oneline -5
```

- **Local deploy hook**：本机 `.git/hooks/` 下装了 `post-merge`/`post-rewrite`/`post-checkout` + `netease_deploy.py`（**不入库**，新机器没有）。作用：`git pull` 后自动部署到 runner，**只在 main 分支**生效。日志 `.git/hooks/netease-deploy.log`。临时跳过：`NETEASE_SKIP_DEPLOY=1 git pull`。部署锁 `LOCK_STALE_SECONDS=3600`：锁 mtime 超 1 小时视为残留自动清理；`finally` 只删自己 pid 写的锁。
- 看别人的 PR 不用等合并：`git diff main...origin/pr/<N>`（`remote.origin.fetch` 已配好 PR 引用）。

## 3.5 公开仓库安全约定（v2.3 · 2026-12-22）

- 仓库已 Public：`LICENSE`（**AGPL-3.0**，禁止闭源二次分发 / 倒卖；改 LICENSE 要同步公告、README 徽章、THIRD_PARTY_NOTICES）+ `THIRD_PARTY_NOTICES.md`（第三方组件许可，**不得删除**）+ `SECURITY.md`（安全策略，不进纯净版）；玩家文档与 README 带免责声明。
- 面板只监听 `127.0.0.1`，`Handler._host_ok()` 只放行 `127.0.0.1:<端口>` / `localhost:<端口>` / `[::1]:<端口>`（防 DNS rebinding）；`_check_token()` 用 `hmac.compare_digest`；除 `/`、`/api/ping`、`/api/show` 外所有 GET/POST 接口都要 `X-NR-Token`；响应带 `X-Content-Type-Options: nosniff` / `Referrer-Policy: no-referrer` / `X-Frame-Options: DENY`。
- 面板打开外链只走 `EXT_URLS`（github / releases / support 固定常量）+ `POST /api/open_url`，前端只能传 key；不要把任意 URL 传给 `webbrowser.open`。
- 自动更新只走 `tools/nr/updater.py`：只认 GitHub 官方 HTTPS 域名（含跳转）、只升不降、zip 外层 SHA256 + 包内 `SHA256SUMS.txt` 双校验、拒绝路径穿越 / 符号链接 / 重复或多余文件、`PROTECT_NAMES` 隐私文件永不覆盖、覆盖前备份失败回滚。
- 文档 / 示例 / 日志里不要写真实 UID、本机绝对路径、cookie、token；提交前 `python tools\check_repo.py` 必须全过。

## 4. 收工自检

**一条命令跑完全部客观检查**：

```bat
python tools\check_repo.py
```

它查 6 项：`SHA256SUMS.txt` 是否过期、所有 `.py` 能否编译、`.bat` 是否合规（GBK + CRLF + `chcp 936` + 无控制字符）、隐私文件是否误入库、版本号是否一致（六处，支持 `vX.Y.Z` 小版本号）、回归测试（`tools/test_*.py`，目前是 `test_split_song_name.py` 21 例 + `test_sources.py` + `test_update.py` 140 例）。全过才输出「全部通过」。
> 本地和 CI 跑的是同一份脚本（`.github/workflows/ci.yml`）。**别在 yml 里另写一套检查逻辑** —— 两套必然漂移。
> `--fast` 跳过 `SHA256SUMS` 重算（只读，不改工作区）。

除此之外还要人工确认：

- `git status` 干净，没有未跟踪的敏感文件
- 改了 `mod/` 或 `tools/`：`python tools\install_mod.py --yes` 真跑过，游戏里验证过
- 改了 `.asi`：`--build` 重新生成过
- 要出玩家外发包：按 `工作流.md` §7 跑 `python tools\make_clean_pkg.py`（纯净版），确认自检全过「无开发文档/开发脚本、无隐私、profiles 与歌词库占位齐、根 bat 1 个（网易云电台.bat）、包内 SHA256SUMS 缺/多/不符 0」
- 汇报时说清：改了什么 / 为什么 / 怎么验证的 / **还在等用户验证，没有推送**

---

## 5. 详细文档索引

| 文档 | 内容 |
|---|---|
| `README.md` | GitHub 首页（**在本目录 `docs/`**，GitHub 原生支持 `docs/README.md` 作为仓库首页） |
| `README_必读.txt` | 给使用者的最短说明（完整版，玩家实际读这份） |
| `CONTRIBUTING.md` | 从 clone 到开 PR 的操作顺序；**硬性规则统一指向本文件，不重复** |
| `AI协作指南.md` | 自包含的接手说明：项目全貌、硬规则、Git 流程、网络认证、每个脚本的"为什么" |
| `工作流.md` | 完整工作流：安装、双机同步、协作者约定、asi 补丁流程、发版、排错 |
| `踩坑记录.md` | **每天遇到的问题 / 事故**：现象 → 根因 → 解决 → 教训（按日期倒序；新机器先通读） |
| `AI安装指令.md` | 交给 AI 执行的部署指令（给不用 git 的朋友，压缩包版） |
| `CHANGELOG.md` | 各版本的用户可感知变化（不记内部重构，那些看 `git log`） |
| `SHA256SUMS.txt` | 所有入库文件校验和（除自身） |

`.github/` 下：`workflows/ci.yml`（自动自检）、`workflows/release.yml`（自动发版 + update.json，v2.3）、`pull_request_template.md`、`ISSUE_TEMPLATE/`、`dependabot.yml`。

**改文档时注意分工，不要重复写同一件事**：

| 内容 | 写在哪 |
|---|---|
| 硬规则、禁令、踩过的坑 | **本文件**（唯一来源） |
| 每天遇到的问题 / 事故 / 误判（现象 → 根因 → 解决 → 教训） | `踩坑记录.md`（按日期倒序，**解决后立刻在顶部追加**，格式见该文件开头） |
| 操作顺序（怎么装、怎么提 PR） | `CONTRIBUTING.md` |
| 玩家怎么用 | `README_必读.txt` |
| 为什么某段代码那样写 | 代码的 docstring / 注释 |

> 两处写同一件事必然漂移，最后没人知道该信哪个。新增内容前先想清楚它属于上面哪一栏。

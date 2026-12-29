# 给协作者 AI 的上手说明（AI Onboarding）

> **用法**：把本仓库 clone 到本机后，对 AI 说：
> **「读一下仓库根目录的 `AGENTS.md`（它是精简入口），再读 `docs/AGENTS.md` 完整版，按里面的规则接手这个项目」**
>
> `AGENTS.md` 是**硬规则摘要（必读，先读它）**；本文件是**完整接手说明**（项目全貌、每个脚本的"为什么"、网络认证细节）。
> 两份都要读，`AGENTS.md` 优先级更高。
>
> 注：根目录的 `AGENTS.md` 是**精简入口**（3 条最要命的规则 + 指向完整版），
> 完整十条铁律在 `docs/AGENTS.md`。这样分层是因为 Codex / Cursor / Claude Code 只在**仓库根目录**找 `AGENTS.md`。

> 本文件是自包含的，照着做即可，不需要额外背景。

---

## 0. 你接手的项目是什么

GTA6（Xbox 1.0.2.1 经 **VODKA** 兼容层在 Windows 运行）里的**云电台 Mod**：
用 **VISE 0.5.2** + **GTA6 Custom Radio 1.7.3**（已汉化 + 二进制补丁），把游戏电台轮盘里一个电台变成「云电台」，播放使用者自己网易云账号「我喜欢的音乐」。

- 技术栈：Python 3.8+（`requests` / `mutagen` / `cryptography` / `pillow` / `qrcode`）、Windows bat、VISE Luau 脚本、asi 补丁
- 仓库：`yixiaowang-laobo/netease-radio-mod`（Public，分支 `main`）
- 工作目录记为 `<repo>`（例：`<repo>`）；runner 目录是含 `vodka.exe` 的目录（例：`<runner>`）
- 当前内部版本：**v2.5.5**（2026-12-24 · 歌词预生成并发提速 + 同步并发 / 手动补歌词 / 网易云浏览器登录（8821）/ 控制面板「开关歌词」行 / 面板文案精简 / 歌词提前量 0.25s / 默认 `level_songs=0`；此前 2026-12-22 · 顶栏「检查更新 / 一键更新」小部件（`tools/nr/updater.py` + `/api/update/check|install|status`，自动检查 / 一键更新 / 更新完自动重开面板）+ 每版强制弹一次「本版更新要点」弹窗（`maybeVersionGuide`）+ 顶栏两枚斜切徽章（GitHub 作者页 / 支持作者占位）+ 公开仓库安全加固：面板 Host 校验 / 常量时间 token / GET 接口要 token / 安全响应头 / 固定外链白名单 + 自动更新安全校验（GitHub HTTPS 白名单 / 清单校验 / zip 双校验 / 防穿越 / 隐私文件不覆盖 / 回滚）+ `.github/workflows/release.yml` 自动发版；另含 2026-12-21 歌词按来源音源优先 + 歌手/时长校验 + 逐字歌词句尾（YRC/KRC，换气时粉条停在句尾）+ 旧缓存丢弃重抓；登录 / 读歌单 / 看歌即时入口缺依赖自动补装（核心 4 包，失败给人话「缺少 Python 依赖，请点一键安装」）+ 首次启动弹窗引导「一键安装」；12-22 增：首次使用引导弹窗链（登录 → 导入歌单）、歌词预生成逐首输出 + 同名其他版本降级标注、任务输出「清除当前输出」/「导出日志」两按钮、`panel.log` 统一落盘 + 4 个 luau 脚本 `log_op` 带 `[HH:MM:SS]` 全操作日志（含游戏内按键/音量/点歌/歌词调整）、酷狗双歌手错名 27 首修复 + 存量 `repair_misnamed_tracks`、400/409 业务拒绝不再报 `[异常]`、汇总口径「歌曲池 N → 歌词库 M」；另含 12-20 的游戏内歌单页（中文歌名 / 分页 / 按 A 点歌）+ 歌词库分片与中文字形图集 + 「正在播放 + 下一首」提示（插件补丁 15 点歌 / 下一首队列）+ 歌词调整模式；v2.0 的多音源（网易云 / QQ 音乐 / 酷狗音乐）+ 本地面板 `tools/panel.py` + 歌曲池清空/找回）
- **玩家外发包（纯净版）→ `tools/make_clean_pkg.py`**：只留玩家双击就能用的最小集（根入口 `GTA6云电台.exe`、备用 `网易云电台.bat`、`README_必读.txt`、`AI安装指令.md`、`更新说明.txt`、`mod/licenses`、`mod/plugins`、`mod/profiles`、`mod/scripts`、`tools/` 运行脚本（含 `panel.py`）与 `nr/*`、`docs/` 两张效果图、包内重写 `SHA256SUMS.txt`）；排掉开发文档、开发脚本、`mod/docs`、`mod/sdk`、`mod/tools`、`mod/scripts/examples`、`mod/mods`、`.github/`、`release-notes/`。⚠ `mod/profiles/` 绝不能排（VISE 运行时必需）。前缀规则与 `install_mod.py` 部署共用 `tools/nr/layout.py`。规则全文见 `工作流.md` §7 与脚本 docstring。
- **开发快照 → `tools/make_release.py`**：完整仓库快照，只排 8 个开发文档 + `.github/`（给开发者/备份，不是外发包）。
- **自动更新（v2.3；v2.5 增量 + 续传）**：`tools/nr/updater.py`（纯标准库、离线可测：`parse_manifest` / `check_update` / `download_zip` / `plan_delta` / `download_delta` / `verify_zip` / `extract_zip` / `read_package_version` / `install_tree`；增量包 `*_delta.zip` 含压缩后 ≤256KB 的小文件，面板先 `plan_delta` 对比本地 SHA256 只下差异、缺的大文件按 Range 从完整 zip 补，失败回退完整包，下载 `.part` + Range 续传与重试）+ `tools/panel.py` 的 `UPDATE` 状态 / `/api/update/status|check|install`；清单固定读 `https://github.com/yixiaowang-laobo/netease-radio-mod/releases/latest/download/update.json`，只认 GitHub 官方 HTTPS 域名、只升不降、zip 外层 SHA256 + 包内 `SHA256SUMS.txt` 双校验、拒绝路径穿越 / 符号链接 / 重复或多余文件、隐私文件（`PROTECT_NAMES`）永不覆盖、覆盖前备份到 `%APPDATA%\NetEaseRadio\update_backup\<时间>`、失败回滚；离线单测 `tools/test_update.py`（运行 `python tools\test_update.py`，140 项）。发布：`.github/workflows/release.yml` 在 push main 且版本号还没有对应 Release 时自动打纯净版包 + `python tools\make_update_manifest.py` 生成 `update.json`（带 `files`/`patch`）与增量包 `*_delta.zip` + `gh release create` 上传完整包 zip、`*_delta.zip`、`update.json` 三件（已有同版本 Release 则跳过；不会覆盖重发）。

## 1. 上手前必读（按顺序）

0. `AGENTS.md`（**本目录 `docs/`，完整版**）—— 硬规则摘要 + 十条铁律，**先读这个**
   （仓库根目录另有一份精简入口 `AGENTS.md`，只含 3 条最要命的规则 + 指向完整版）
1. `docs/工作流.md` —— 完整工作流（安装、双机同步、协作者约定、asi 补丁、发版、踩坑）
2. `README_必读.txt` —— 给使用者的最短说明
3. `AI安装指令.md` —— 部署/排障步骤
4. `docs/CONTRIBUTING.md` —— 从 clone 到开 PR 的操作顺序（环境准备、改完怎么验、版本号五处要一致）
5. `tools/` 下脚本本体（`install_mod.py`、`sync_radio.py`、`localize_custom_radio.py`、`nr/*`）
6. `SHA256SUMS.txt` —— 所有入库文件校验和（除自身）

## 2. 第一步：在本机把环境跑起来

```bat
cd /d <repo>
python --version                                   :: 需 3.8+
python -m pip install requests mutagen cryptography pillow -i https://mirrors.cloud.tencent.com/pypi/simple/

python tools\install_mod.py --find                 :: 看探测到的 runner（判定标志：目录里有 vodka.exe）
python tools\install_mod.py --yes                  :: 部署 mod/ 到 runner（幂等；探测不到用 --target "<runner目录>"）
python tools\sync_radio.py --list                  :: 看歌池（首次为空属正常）
python tools\sync_radio.py                         :: 同步歌池（前提：本机网易云 PC 客户端已登录；--pool 100 可指定数量）
```

- 进游戏验证：VODKA 启动器 → 上车 → 电台轮盘 → 「云电台」；按键 X/B=下一首、十字键上=音量加、十字键下=音量减
- 日志：`<runner>\vise.log`（搜 `[radio-pad]` / `[netease-lyrics]` / `[radio-pc]` / `[netease-playlist]`，每条操作带 `[HH:MM:SS] `；`vise.log` 行内本身无时间，时间戳是脚本自己打的）、`<runner>\plugins\gta6-custom-radio\radio.log`、`<repo>\tools\sync_radio.log`、`<repo>\tools\lyrics_pregen.log`、`%APPDATA%\NetEaseRadio\panel.log`（面板操作 / 任务起止 / 接口异常 / 前端脚本异常）；面板「任务输出 → 导出日志」打包成一份 txt

## 3. 硬性规则（违反会出事故）

1. **绝不提交**：`tools/config.json`（含本机网易云 cookie）、`tools/sync_state.json`、`tools/runner_paths.json`、`tools/*.log`、`__pycache__/`、`music/` 歌池、`*.part`（`.gitignore` 已排除；不要用 `git add -f`）
2. **不直接改 `<runner>` 里的部署产物**：`<runner>\plugins\...`、`<runner>\scripts\...` 都是 `install_mod.py` 部署出来的；要改就改 `<repo>\mod\...` 的源，然后重新部署
3. **改 `.asi` 必须走生成流程**：改 `tools/localize_custom_radio.py` → `python tools\localize_custom_radio.py --build`（从 `mod/plugins/gta6-custom-radio.asi.orig` 重建 `gta6-custom-radio.asi`，打印新旧 sha）→ 提交脚本 + 生成的 `.asi`。不要用十六进制编辑器直接改 `.asi`
4. **不要用 UI 自动化/网页抓取碰 GitHub 登录态**：Edge 的 cookie 是 App-Bound `v20` 加密，离线解不开；用仓库里配好的 SSH/GCM（见 §5）
5. **测试同步别指向真实 runner 的歌池**：新 clone 的 `sync_state.json` 是空的，`sync_radio.py` 认不出已有歌曲会重新下载（同名加 `(1781)` 后缀）。要测就在隔离临时目录造假 runner
6. **改 bat 注意编码**：`网易云电台.bat`（根目录备用入口，含 `goto` 标签）与 `tools/find_python.bat` **必须 GBK（chcp 936）+ CRLF**。参见 `docs/工作流.md` §8.4
7. **不要改换行**：`.gitattributes` 为 `* -text`（保留原始字节）；否则 `SHA256SUMS.txt` 全部对不上。若误触发过换行归一化：`git add --renormalize .` 再提交
8. **⛔ commit 不许临时指定作者名**（2026-12-17 用户明确要求）：
   - 一律直接 `git commit -m "..."`，**不要**用 `git -c user.name=... -c user.email=... commit`、`GIT_AUTHOR_NAME` / `GIT_COMMITTER_*` 环境变量、`--author="..."`、或临时 `git config user.name`。
   - 提交身份只由 `git config user.name/user.email`（仓库级或全局）决定。用 `@local` 之类的假邮箱提交会让 GitHub 认不出作者、头像变成绿色默认方块、贡献图也不计数。
   - 反面案例：本仓库历史上曾出现两种 `@local` 假身份（共 11 个提交），都是 AI 客户端用 `-c` 临时传名造成的；`-c` 不落盘，事后查 `.gitconfig` 完全看不到，极难排查。已统一改写为 GitHub noreply 身份。
   - 用户需要换署名时，只在当次按其要求执行，且必须用**已在 GitHub 账号里验证过的真实邮箱**。

## 4. Git 协作流程（每个改动）

```bat
git pull                                  :: 开工先拉 // 若在旧分支先切回 main 再拉
git checkout -b feat/<简短描述>
:: 改代码并本机验证
python -m py_compile tools\*.py tools\nr\*.py
python tools\install_mod.py --yes
:: 如果是改 asi 补丁：python tools\localize_custom_radio.py --build 并提交生成物
git add -A && git status                  :: 确认没有 config.json / state / log / music 被暂存
git commit -m "说明改了什么、为什么"
git push -u origin feat/<简短描述>
:: 在 GitHub 上提 PR，等对方 review 后由对方（或你）合并；合并后本地切回 main 并 pull
```

- 修改范围约定：尽量一次 PR 只做一件事；二进制（`.asi/.dll/.lsix`）改动必须在 PR 说明里写清并先拉最新
- `SHA256SUMS.txt` 用脚本重算：对 `git ls-files` 全部文件（除自身）逐行写 `<sha256>  <路径>`（UTF-8、LF、路径用正斜杠、按路径排序）；改完仓库内容后必须重算并随提交更新

## 5. 网络与认证（国内环境常见）

- `github.com` DNS 偶发被污染 → 可用 `ssh.github.com:443` 或 HTTPS 访问；网络问题按自己环境处理
- SSH 与 HTTPS 都能 push；HTTPS 方式用 GitHub 账号登录（GCM / PAT）
- 不要为了读浏览器 cookie 去复制 Edge profile / 建 junction / 开 `--remote-debugging-port`（会把 cookie 库清空；已踩过，见 `docs/工作流.md` §8.7）

## 6. 改代码前先看这些"为什么"

- `tools/nr/api.py`：元数据查询必须走批量 `POST /api/v3/song/detail`（body `c=[{"id":..}]`，60 首/批）；逐首 `GET /api/song/detail` 会被风控 `405 操作频繁`。`_json()` 已内置 405/429 退避重试。限流/网络错误不能当"歌曲已下架"写进 `seen`
- `tools/sync_radio.py`：只有「不存在/下架/无版权」才拉黑进 `seen`；VIP / 会员限制跳过**不记 `seen`**（开通会员或重登后下次同步必须能重试）；限流/网络/风控/未登录同样是临时错误不拉黑；下载 CDN 偶发 403 可重试
  · 跨源兜底（2026-12-22，推翻 2026-12-18「不做跨平台找源」）：当前音源**永久**取不到（`PERMANENT_KINDS`）才走 `CrossFallback.handle_failure` → 只去「已登录的其他平台」（`_cross_probe`：accounts 有登录态且 `fetch_account()` 通过），匹配用 `_match_candidates`（歌名全等 + 歌手交集 + 时长 ±max(10s,4%)）；没登录其他平台 → 停在这一步并记 `state["cross_pending"]`，之后登录其他平台再次同步由 `retry_pending` 再兜一次（`tried` 记已试平台）；成功 / 失败都走 `log.info` 告知；`READ_ONLY` 下不探测不下载不写盘；落盘共用 `download_track`
- `tools/nr/client_cookie.py`：`%LOCALAPPDATA%\Netease\CloudMusic\webapp91x64\Cookies`（Chromium v10，DPAPI+AES-GCM）；客户端版本目录不同时改 `default_client_dir()`
- `tools/nr/discover.py`：runner 判定只认目录里有 `vodka.exe`；`game_scarlett_master.exe` 所在是游戏本体目录，不是 runner
- `mod/plugins/gta6-custom-radio/radio.ini`：`station_name=GTA6云电台`、`song_max_chars=24`、`bar_y=0.4300`、`pad_wheel_prev_track=X` / `next=B` / `vol_up=UP` / `vol_down=DOWN`、`pad_wheel_source=` 空、`radio_clock=1`（**切到云电台离开超过 1 秒再切回时换一首新歌从头播**：asi 补丁 11 恢复块 target 归零 + 补丁 13 让恢复块走「换下一首」分支并把溢出量清零 + 补丁 18 把 3 秒门槛比较常量改指 1.0——**门槛不能去掉**：换歌分支不会把 was_playing 置 1，去掉门槛后每轮 worker 循环都会再换一首，歌曲不停切换，vise.log 刷 `custom-radio: next track`；⚠ **Local Music 分支绕过 `shuffle=1` 的插件洗牌**，所以 v2.5.5 起具体换到哪首随机歌由纯 Lua 方案 A 决定：`netease_lyrics.luau` 写 `next_request`（进 `netease_lyrics.json` 给 Cave B 读）+ 推 `bridge.play_queue` 由 `netease_playlist.luau` 写自己的 `play_request`（进 `netease_playlist.json` 给 Cave A 读）做 1.2s 兜底，并避开最近最多 60 首）、`key_scrub_fwd=` / `key_scrub_back=` 空（键盘 O/U 不绑定；LT/RT 扳机仍被插件读到但补丁 8 让 seek_by 入口 ret → 不再快进快退，**LT/RT 现在归歌词速度微调用**（RT 加快 / LT 减慢，每档 0.1s，±4s））、`pad_wheel_next_track=B` / `pad_wheel_prev_track=X`、`pad_shuffle=Y`（控制面板最后一行「显示歌词 Y」）。左侧控制面板的两行按钮名写死是 RT/LT（add_row 只看按钮名是否非空，所以键留空也会显示），文案已汉化成「加快歌词 / 减慢歌词」。
- ~~首次打开电台自动拨到云电台~~：**已按用户要求取消**（`mod/scripts/netease_default_station.luau` 已删除）。原因：只能靠 `AUDIO::SKIP_RADIO_FORWARD` 一个台一个台往前拨（没有「直接设到某电台」的原生），游戏换台又有 0.7~2.5s 延迟，首次打开会听到一长串换台过程。
- 歌词（v3，离线版，**无后台服务**）：`mod/scripts/netease_lyrics.luau` 在电台 hash==`0xF60CF1EA` **且电台轮盘打开（按住十字键左）**时按手柄 **Y** / 键盘 INSERT 开关（仅云电台；状态存 `vise.storage` 的 `lyrics_on`，默认开）。**VISE 0.5.2 的 ImGui 文字（vise.ui.draw_text / ui_kit / load_font）没有中文字形，所以歌词走「PIL 预渲染透明长条 PNG + draw_image 染色/裁剪」**。`tools/lyrics_pregen.py` 一次性预生成（`sync_radio.py` 同步完自动调用；也可面板「歌词 → 按现有歌曲预生成」）：扫歌池读音频**标签**里的 title/artist（和游戏轮盘显示一致；读不到用文件名「歌名 - 歌手」）→ 查歌词（`tools/lyrics_cache.json` 缓存，key = `音源|歌手|歌名`，条目 `{v, src, dur, ts, rows}`，`LYRIC_CACHE_VER = 3`，旧裸数组 / v2 丢弃；**来源音源优先**（`_provider_order`：酷狗来源→酷狗、QQ→QQ、网易云→网易云，其余两家兜底）；候选分级 `_cand_tier`：同名 + 歌手对得上（`_artist_match`）+ 时长 ±max(8s, 4%)（`_dur_ok`）才取 tier ≤ 2，同名翻唱 / 歌手对不上的不取；**制作名单 / 版权行全部过滤**：`is_credit_line()` 覆盖「职务：人名」「职务 + by 人名」「…出品/ISRC/℗」「OP：/SP：」等，另有 `_is_title_line()` 滤 LRC 首行「歌名 - 歌手」标题；`parse_lrc` 抓取时与 `LyricsCache.normalize` 旧缓存都会滤；过滤后整首为空 → 占位「这首歌暂无歌词」；**逐字句尾**：同源 `lyric_timed()`（网易云 YRC `parse_yrc` / 酷狗 KRC `parse_krc`）→ `_attach_same_source_timed`，网易云没 YRC 的走 `_fill_ends_cross_kugou` 跨源 KRC 带门控（`_grants_cross_timed` 缺句尾 ≥20% 才试、`_attach_cross_timed` 新增有效 ≥35% 才采纳）；`attach_timed_ends` 按 `_norm_timed` 文本匹配 + `_estimate_off` 中位偏移 + 时间窗 0.8s + 钳到下一行，句尾写在 rows 第 3 元素）→ `build_strip` 渲染 `scripts/lyrics/<strip_id>_<内容指纹>_pN.png`（1560 宽、行高 68、每页 52 行、46px 微软雅黑粗体白字黑描边、右对齐 1548；内容没变复用旧图）→ 写 `scripts/lib/netease_lyrics_index.luau`（索引 `key -> shard*1000+idx` + 元数据 + 头部统计）+ `scripts/lib/netease_lyrics_sNN.luau`（分片，每片 120 首；`entries{ nol, dur, pages, lines }`，`lines` 是字符串 `"t,row,w,e;..."`（第 4 段 `e` = 句尾秒，没有就只写 `t,row,w` 三段），脚本 `parse_lines` 查到时解析成 `{t,r,w,e}`；卡拉OK 粉条按 `(t-t0)/(e-t0)` 扫到句尾停（`e<=t0` 时回退下一行时间戳））—— ⚠ 之前是单个 2.3MB 的 `netease_lyrics_library.luau`，VISE `require` 会失败（日志 `library missing`，`max_source_bytes` 调到 4MB 也无效），必须保持分片/小模块（`dur` = 音频时长秒；「切回追进度」已废弃、脚本现在不用它，字段保留） + `index[键] = 条目号`（键含标签/文件名两套 × 全名/按 `radio.ini` 的 `song_max_chars=24` cut_text 截断名；同键冲突丢弃）。**仓库里的 `mod/scripts/lib/netease_lyrics_library.luau` 只是占位（`return {}`），`install_mod.py` 的 `GENERATED_REL` 会跳过它、不覆盖 runner 已生成的库**；100 首 95 有词约 150KB（< VISE 默认单模块 `max_source_bytes` 256KB，歌池加大要留意）。游戏脚本每 0.15s 用 `VISE::_GET_TEXT_LABEL`（`u32,buf,i32->i32`，VISE 的 text_labels 走游戏 FindTextSource→DictLookup，被 Custom 的 text_hook 换成歌名/歌手，UTF-8 ≤255B）按 id 扫 Custom Radio 写进文字表的歌曲标签：插件每换一首歌把标签设成 `joaat("9900000+n"+"S")` / `joaat("9900000+n"+"A")`（n 从 0 起每首 +1，模 10000，见 text_hook.cpp `text_hook_set_song`），脚本从上次 id 往后看 6 个；找不到时**固定先扫 0..31**（刚打开云电台时 text_hook 才就绪、歌曲标签刚创建成 9900000+n，n 从 0 起——不先扫 0..31 的话扫描指针空扫越过 0，要绕一整圈 10000 个 id ≈ 23 秒才回来，表现为「刚开歌台按 Y 没反应、切几首歌后才有歌词」），再按扫描指针线性扫 64 个/次（兜底）；找到的 id 存 `vise.storage` 的 `lyrics_label_id`（同会话热重载第一次探测即命中）；游戏重启后旧 id 失效时 `scan_idx` 重置回 0；拼成 `歌手 - 歌名` 查 `index`，歌名变化才清零计时并记 `[netease-lyrics] song: ... -> entry N / not in library`。**不要定时调 `AUDIO::_FIND_ENTITY_RADIO_SONG_TEXT` / `_ARTIST_TEXT`**：Custom Radio 把「非车辆实体（步行音箱屏）来查歌曲文字」当成音箱界面还开着的证据（400ms 超时），一调它的控制面板/进度条就收不起来；车辆场景之前也是因这个 native 让松手后 HUD 不消失。**不要用 `MISC::_TEXT_LABEL_TO_STRING`：反汇编确认它吃的是 C 字符串指针、返回堆对象，传 hash 会崩**。计时 = **`vise.time.clock()`（Windows 下 Luau 的 os.clock 是进程起算的墙钟/单调时钟，1:1 真实时间）的逐帧增量**（只在 station==custom 时探测；切走冻结不重置，歌名变了才归零；脚本重载后当前歌从 0 起；**切到云电台（含切走再切回）时换一首新歌从头播，歌词 t 一起归零**（换歌后标签 id 变化，probe 识别到新歌再归零一次）（每次换歌都从 0 开始，把播放中累积的偏差清零；早期追进度模式实测能差 ±1.5s，是播放中累积漂移，所以改成换歌从头播）；**位置/大小**单独一个模块 `mod/scripts/lib/netease_lyrics_settings.luau`（storage 持久化 + 游戏 **「设置 → 显示（Display）标签页末尾」的「歌词」分区**；VISE `docs/ui/pause-settings.md`：`section_add` 加在 Display 标签页末尾、**每分区最多 8 行**，本模块只用 7 行；原生设置行只支持 bool 开关，所以微调做成「点一下走一档、下一帧重建整组行」；**没有 F8 面板、没有键盘快捷键**）。⚠ **当前已屏蔽**（`M.SETTINGS_UI_ENABLED = false`）：注册分区后游戏「设置 → 显示」页出现带锁异常行（`701 / 9701`、`51 / 101` 等，VISE 借原生行渲染出错），先不注册任何分区/行，字号/位置用默认值（0.035 / 0.78 / 1.0）；等设置页问题解决再打开；手柄歌词位置/字号调整模式：**云电台 + 轮盘打开（`state.on_custom and wheel_open()`）**时长按 BACK 0.8s 进入，进入后可松开轮盘；**左摇杆（LX/LY，死区 0.20，速度系数 `ADJ_POS_SPEED=0.24`）**比例调速移动、LT/RT 调字号（`pad_axis > 0.30` 兜底、字号上限 2.00）；**离开云电台 / 按 B（`pad_just_pressed` + `is_down` 上升沿）/ 再长按 BACK** 退出，统一走 `end_adjust` 同时 flush `adjust` 与 `adjust_font`（已与 `test_sources.py` 的 `end_adjust` 断言对齐）；歌词速度只在轮盘打开且非调整模式（`not state.adjust_on`）时用 RT=加快 / LT=减慢（每档 ±0.1s，±4s），**偏移不写 storage、不跨会话记住，也不跨歌继承**（换歌时 `probe_song` 调 `cfg.reset_offset()` 清零）；**行长**：单行不超过屏宽 `MAX_LINE_FRAC`(0.32)，超出的行自动缩小到刚好放下；默认底边 `bottom=0.78`（v1 0.962 → v2 0.86 让出右下角武器/弹药 HUD → v3 0.78 让出右下角载具信息卡「佩罗/先驱者 + 驾驶权限/防盗/追踪器」，顶边约 0.80 屏高）、`STRIP_SCALE=0.82`；`lyrics_layout_ver=3` 迁移：存的是旧默认 0.962/0.86 自动迁到 0.78（手动调过的不动）；布局全按 `viewport_size()` 比例/缩放算（`right=sw*(1-0.035)`、`bottom=sh*0.78`、`s=min(sh/1080, sw/1920)`、单行最长 `sw*0.32`）——`radio.ini` 的 `radio_clock=1` + asi 补丁 11/13：离开超过 1 秒再切回走「换下一首」分支（门槛由补丁 18 从 3s 降到 1s，不能去掉），具体随机新歌由本脚本纯 Lua `arm_random_switch`（开局首次认歌 +1s / 切走超过 1 秒切回立即 arm）+ bridge 队列兜底完成，最近播放 60 首避让列表在内存中维护；**自行车戴头盔**：asi 补丁 14 把 5 处 `g_custom_live` 改读 `g_custom_here`（`0x1801d67c3`→`0x1801d67c5`）——轮盘面板完整 8 行、B/X 切歌、轮盘上下调网易云音量（日志 `Custom volume`）、进度条显示；汽车关电台/原版电台行为不变；**离开 <1 秒再切回**插件不换歌、歌曲原地继续，但离开期间歌仍在走（radio_clock=1）→ 脚本切回时先挂 `pending_away`，probe 认到「还是同一首歌」就 `t += away`（不补的话歌词会比歌慢离开的秒数）；认到换歌（标签 id 变了）则 `t = 0`、pending 清掉）。**⚠ 不要用 `MISC::GET_GAME_TIMER` 累加计时**：按住十字键左打开电台轮盘时游戏会减速（时间膨胀），游戏时钟变慢 → 歌词跟着变慢/停住而歌正常播（实测）；VISE `on_tick` 的 dt 在 tick 低于 60Hz 时被截断（~20Hz），只在 clock 不可用时 fallback。**暂停**：`MISC::GET_GAME_TIMER` 在墙钟上停走超过 0.5s（`PAUSE_STALL`，暂停菜单/加载/过场）算暂停；轮盘打开（按住 DPAD_LEFT）期间把参考时间刷新为现在、不算暂停 → 暂停时 `state.t` 冻结、不探测，恢复后继续；打 `[netease-lyrics] game paused (lyrics frozen)` / `resumed`。**间奏/前奏（当前无歌词行）**：暗色预告下一句 + 块底一条细进度条（从上一句/0 到下一句随时间填充），长时间只有预告也能看出进度在走。**歌词文本清洗**：pregen 的 `clean_lyric_text` 去 BOM/零宽字符（例：Sleeping In (Acoustic) 首行原带 `\ufeff` 会画成豆腐块），`LyricsCache.normalize()` 载入时统一清洗并写回缓存。**进度同步**：轮盘打开时插件响应 LT/RT（`WheelSeek::poll`：扳机 >30/255 按下、轻按 ±1s、>200/255 深按 ±`scrub_step_seconds`（radio.ini=5）s、同方向每 250ms 重复、打开前按着要先松开；每次 `radio.log` 写 `custom-radio: forward/back to m:ss / m:ss` 但脚本读不到文件），`netease_lyrics.luau` 用 `vise.input.pad_axis("LT"/"RT")` + `pad_is_down("DPAD_LEFT")` 按同样规则把 `state.t` 一起步进（首次触发打 `[netease-lyrics] seek forward/back`）。**AUDIO::_GET_CURRENT_TRACK_TIME 不要用来校准**（实测返回值不跟 Custom 歌曲走，已删掉这段验证逻辑）。每次 LT/RT 触发都记一条 `[netease-lyrics] seek forward/back Ns (rt=… lt=…) t=…`（上限 80 条，用来和 radio.log 的 forward/back 步长对照；深浅按阈值 200/255 判，若两边步长不一致多半是 VISE `pad_axis` 与插件读到的扳机值不同源）
- `localize_custom_radio.py` 补丁顺序与原因见文件头 docstring 和 `docs/工作流.md` §6；`[原串未找到] 28 条` 是已知无害输出
- **跨脚本共享内存 `mod/scripts/lib/netease_radio_bridge.luau`（v2.5.5 新增）**：VISE 的 `vise.storage` **按脚本隔离**写 `scripts/.data/<脚本名>.json`（歌词脚本写 `play_request` 会落进 `netease_lyrics.json`，而 Cave A 只轮询 `netease_playlist.json` 根本读不到！且 Cave B 读 `netease_lyrics.json` 只读 1023B，歌词 storage 只准写白名单键保持 `<1023B`）。所以跨脚本通信分两类：**纯内存状态**（`hint_mode`、最近播放避让、5s 手动冷却 `last_manual_play_at`）直接放 `bridge` 模块表的字段（同 Lua VM `require` 同一表引用，不落 storage）；**跨脚本点播队列** `bridge.play_queue`（上限 4 丢最旧）由 `netease_playlist.luau` 在 `on_tick`（**菜单关着也消费**）按 ≥0.9s 间隔弹出写进歌单自己的 `play_request`（`play_req_seq` 自增防止旧 1.5s 清理 timer 误清新值），手动点歌时清空队列并更新 `last_manual_play_at` 让歌词随机让路。提示三档开关 `hint_mode` 持久化在**歌单 storage** 的 `hint_mode`，启动和改档时同步到 `bridge.hint_mode` 供歌词脚本 `draw_hints` 门控（不动 `lyrics_*` 键）。测试见 `tools/test_radio_random.py`（Part A 纯标准库 x86-64 机器码模拟 + 静态断言，CI 可跑；Part B 用 `lupa` 真 Lua VM 跑歌词/歌单场景，CI 无 `lupa` 时自动 SKIP 退出 0，本机可设 `NR_LUPA_PATH` 指定 `lupa` 所在目录）。
- 旧机曾有两个并排的 runner 目录（`VODKA` 与「GTA6 vodka 启动器」）；当前机器通常只有 `D:\VODKA` 一个

## 7. 当前待办 / 未完成（接手时先对齐）

- [ ] **游戏本体尚未下载完**（`<盘>:\gta6\游戏本体\` 夸克 6 个分卷）→ 下载完解压、配置 VODKA 启动器（生成 `%APPDATA%\app.skuza.vodka\launcher-config.json`）后，重跑 `install_mod.py --yes` 与 `sync_radio.py --list` 确认
- [ ] **实机进游戏验证**：轮盘出现「云电台」、X/B 切歌、十字键上/下音量、暂停菜单「设置」不串页、**歌词 v3（离线版：轮盘打开时 Y/INSERT 开关 / 右下角 overlay 显示 + 粉色进度 / 换歌对应 / 切原版电台自动隐藏 / 轮盘里 LT-RT 歌词速度微调（换歌复位） / 松手后插件 HUD 正常收起；看 `vise.log` 的 `[netease-lyrics] song:` 是否命中 entry）；逐字句尾（换气 / 句间停顿时粉条应停在句尾、不再继续爬；没有句尾的行仍按下一行时间戳）**
- [ ] 一键包在全新机器上的首次体验（当前只在开发机验证过）
- [ ] 待朋友（本文件读者）注册 GitHub 并被加为 Collaborator，接受邀请后即可 push

## 8. 收工前自检

- `git status` 干净，没有未跟踪的敏感文件
- 改了 `mod/` 或 `tools/`：本机 `install_mod.py --yes` 跑过、`py_compile` 过
- 改了 asi 补丁：`--build` 重新生成过，`.asi` 与 `.orig` 都提交了
- `SHA256SUMS.txt` 已重算（如果仓库文件有增删改）
- PR 描述写清：改了什么 / 为什么 / 怎么验证的

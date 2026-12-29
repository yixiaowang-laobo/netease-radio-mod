# 更新日志

> 只记**用户能感知的变化**（新功能、行为改动、修掉的具体毛病）。
> 内部重构、文档修订、CI 调整不单列 —— 要查全部改动看 `git log`。
>
> 版本号规则：三段 `主.次.修订`（vX.Y.Z）—— 新功能 / 大改动升**次**版本（v1.5 → v1.6），
> 补丁 / 修 bug / 小更新只升**修订**号（v1.5 → v1.5.1 → v1.5.2）；六个位置必须一致（见 `CONTRIBUTING.md` §3）。
> 本项目无 `git tag`，版本以 `tools/install_mod.py` 的 `VERSION` 常量为准。

---

## v2.5.5 · 2026-12-28

### 修复

- 修复打开/切回云电台总是播同一首固定歌：Local Music 分支绕过 `radio.ini` 的 `shuffle=1`，且切回会消费残留 `next_request`；改由纯 Lua 选歌（`netease_lyrics` 写 `next_request` + `netease_radio_bridge` 队列经歌单脚本写 `play_request` 兜底），离开超过 1 秒切回或开局约 1 秒后自动换随机新歌，避开最近播放（最多 60 首），切走 <1 秒切回保持原曲续播，手动点歌 5 秒冷却优先不被抢播；1.2s 未换上走一次队列兜底、4s 超时停止重试；`localize_custom_radio.py` 补丁 18 只把恢复块 `comisd` 的操作数改指 .rdata 的 double 1.0（把原生 3 秒门槛降到 1 秒，3.0 常量本身不动）
- 修复歌词空白（v2.5.3 起遗留）：单行小图模式下 `build_strip()` 的 `pages` 存前缀 `lyrics/<sid>`，`lyrics_pregen.py` 收尾清理把前缀当成真实文件名，导致所有 `lyrics/<sid>_l<row>.png` 被当成旧图清掉；新增 `used_png_names()` 展开单行文件名、`prune_unused_png()` 独立清理并补回归测试（只删未引用旧图与 `.tmp`）

### 新增

- 游戏内歌单（START / F7）新增最后一个「设置 / Settings」标签页：三档控制「正在播放 / 下一首」提示卡——`1` 全部显示（默认）、`2` 仅轮盘内显示、`3` 全部关闭；持久化在歌单 `hint_mode`，立即生效且不影响歌词与切歌逻辑；设置页标题改为「设置」左对齐，`sync_radio.write_cjk_atlas()` 改为把 `netease_playlist.luau` 全部非 ASCII 字符纳入中文字形图集并在 `install_mod.py` 安装后自动刷新（修复设置页标题/标签/说明乱码），补回归断言

### 改进

- 手柄歌词调整模式改为**左摇杆**比例调速移动（LX/LY，死区 0.20、支持斜向），LT/RT 调字号；进入仍需云电台 + 轮盘打开时长按 BACK 0.8s，进入后可松开轮盘；离开云电台 / 按 B / 再长按 BACK 经 `end_adjust` 退出并同时保存位置与字号。修复 B 退出无反应（`pad_just_pressed` 不触发，加 `pad_is_down` 上升沿兜底）、LT/RT 半按不响应（`pad_is_down` + `pad_axis > TRIGGER_ON(0.30)` 兜底）与 RT 到 1.60 上限无变化（`FONT_MAX` 1.60→2.00）；移除左摇杆晃动自动退出（左摇杆现在用于移动歌词）
- 缓解开车一段时间后声音突然卡顿：`radio.ini` 默认 `world_genre=any` 改为 `none`（不再把周边车辆/店铺电台自动替换为云电台触发流重配，`game_sound=1` 保持默认；若仍卡顿可改 `game_sound=0` 对照）；重打 `gta6-custom-radio.asi`：Cave A 点播文件轮询限频 400ms→800ms、路径只解析一次并缓存、内部状态迁入首次 `VirtualAlloc` 的 8KB 私有堆块（不再占用插件 CRT `.bss`），Cave B `WIDEBUF` 栈缓冲移到 `rsp+0x660` 消除与 `READBUF` 的重叠

## v2.5.4 · 2026-12-25

### 变更

- docs: v2.5.3 更新说明补 12-25 补充修正（SVIP 档位识别与自动刷新、歌词探测提速、手动加歌自动补歌词、特殊歌名索引兜底）
- fix: 网易云 vipType=110（黑胶SVIP：黑胶+音乐包组合）错标成「黑胶VIP」——映射表补 110；面板读账号时自动刷新会员档位快照（10 分钟节流，变了写回 accounts.json 并记日志），修复登录快照过期后档位显示不更新
- fix(ci): 测试依赖补充 pillow 供歌词单行小图像素对拍测试运行

## v2.5.3 · 2026-12-25

### 变更

- **重要使用提醒**：更新后请完全关闭并重开面板，并点一次「预生成歌词」（设置 → 歌词 → 按现有歌曲预生成）切到省显存单行小图；历史 `seen` 跳过需用「保存歌单（--all）」重扫补回
- 歌词显存优化：歌词贴图由 `1560×3536` 整页大图（单张约 21 MB 显存）改为逐句单行小窄条（单张约 0.15 MB 显存），文字/描边/卡拉 OK 位置逐像素对拍一致；`netease_lyrics.luau` 同时兼容新旧两种歌词库（未重跑预生成也不空白）
- 面板新增旧歌词库检测与一次性升级弹窗：`_lyrics_info` 返回 `legacy_layout`，前端弹窗点「去预生成」跳转 `settings → lyrics` 并滚动高亮 `#pregen-lyrics-btn`（避开其他启动弹窗）
- VISE 版本保持 0.5.2 不变

## v2.5.2 · 2026-12-24

### 变更

- **重要使用提醒**：更新后必须完全关闭并重新打开面板再同步（光重开游戏不生效）；旧版本已写入 `seen` 的 VIP 跳过记录不自动清空，需在「同步方式」选一次「保存歌单（--all）」完整重扫补回
- 修复 QQ 绿钻/豪华绿钻被误报「未检测到会员」：QQ 音乐 App 与手机 QQ 两条扫码登录都补齐真实设备指纹与正式换票，并经服务端验证后才落盘；正确查询绿钻档位与昵称、支持自动续期（保持 VISE 0.5.2 不变）
- QQ 音乐会员取流修复：使用完整两段文件名与正确 320k/FLAC 前缀、带登录态请求，安卓取流失败后走官方网页播放器备援；网络错误归为临时错误，不跨源换歌
- 网易云会员取流修复：纠正 fee=8 为会员曲（仅 fee=4 为购买专辑）；改用 weapi 加密取流并支持 lossless 回退；风控/空返回归为临时错误
- 酷狗取流与匹配修复：内部备选版本改为严格同名、歌手交集与时长上限；仅确认付费单曲才提前放弃参数兜底；关闭高潮片段参数并拒绝试听片段；会员标签结合 svip_level
- VIP 跳过不再写入 `seen` 永久黑名单（旧版本已写入 `seen` 的历史记录不自动清空，需用一次「保存歌单（--all）」完整重扫补回）；登录入口统一依赖检查（补 pypinyin）并在登录线程加硬门禁，缺依赖自动先装再登录；更新后需完全关闭并重开面板再同步

## v2.5.1 · 2026-12-24

### 修复

- 保持线上已验证的 VISE 0.5.2 基底不变（VISE 0.9.8 换装转入 `exp/vise-0.9.8` 分支继续实机验证，本版不向玩家推送）
- VIP / 付费歌跳过原因细分口径修正：单独售卖（网易云 fee=8/4、酷狗数字专辑/付费单曲、QQ pay_track_price）与「只有试听片段」「普通会员/版权或档位限制」分开统计；去掉酷狗/QQ 档位限制误标为 trial 的问题；去掉汇总里写死「网易云档位」的文案
- 修复 QQ 老 cookie（`is_vip`/`vip` 有值但无 `vip_type`）时 `vip_label` 为空或取流报错误称「未检测到绿钻会员」
- 修复跨源兜底成功补回的歌未从 `skip_counts` / `vip_detail_counts` 扣减，导致「VIP 跳过」汇总虚高及自相矛盾提示
- 歌词：lookup 空白折叠兜底补齐首尾空格 trim；歌词头部扫描 `SONG_HEAD_SCAN` 32 → 256（跨局标签 id 失效后一次探测可扫过前 256 个标签），并加连续找不到标签时的退避（0.15s→0.5s→1.0s 封顶，找到即恢复 0.15s，切出云电台重置）防 256 空转
- 面板：修复手动加歌自动补歌词在 JOB 占用被拒后永久丢触发的问题（改为待补计数保留，后续轮询自动重试直至启动成功）
- 自动更新：网络断流导致重试耗尽后保留 `.part`（放在 `%APPDATA%\NetEaseRadio\update_cache` 持久目录，按版本+sha 区分），下次更新接着续传；`install_tree` 增加 `.git` 工作区防覆盖护栏
- 安全与自检：五处隐私/保护名单补齐 `.radio_prefs.json` / `panel_ui.json` 与 `.gitignore`；`make_sums.py` 只按 `git ls-files` 计算保证 clean checkout 可重放；`release.yml` 改用全量 `check_repo.py` 自检（不再 `--fast` 跳过校验和）

## v2.5 · 2026-12-24

### 新增

- **一键增量更新（只下差异文件）**（2026-12-24，用户反馈「每次更新包 30.8MB 太大、更新老失败」并选定方案 B）：`tools/make_update_manifest.py` 额外生成增量包资产 `NetEaseRadio_v<ver>_delta.zip`（把压缩后 ≤256KB 的小文件按平铺相对路径打包，约 2.2 MB，跨版本通用）并在 `update.json` 增加 `files`（`{rel: [sha256, size, csize]}`）与 `patch`（`{url, sha256, size}`）两字段；`.github/workflows/release.yml` 同步产出并上传 `_delta.zip`。`tools/nr/updater.py` 新增 `plan_delta`（对比本地 sha256 得出真正需更新的文件，`PROTECT_NAMES` 永远跳过）与 `download_delta`（下载增量包抽出所需小文件；增量包没覆盖的大文件用 `_RemoteZipStream` 走 HTTP Range 从完整 zip 的远端流里按字节区间只读对应压缩数据再解压，逐文件校验 sha256+size 到临时目录）+ `panel.py` `_try_delta_install` 接入 `_update_install_worker`（先对比本地、只写变动文件；任一步失败自动回退完整包 `verify_zip`/`extract_zip`/`install_tree`；本地已与清单一致则直接完成）。只从增量 zip 抽文件写进临时树、再统一走 `install_tree`（备份 + 回滚 + 隐私文件保护不变）；校验包内版本与清单一致。

### 改进

- **下载断点续传 + 自动重试**（2026-12-24）：`download_zip` 改为写入 `<dest>.part` 临时文件，网络错误 / 超时 / 断流（`HTTPException`、`TimeoutError` 等）自动重试（默认 `tries=3`，退避间隔上限 3 秒），续传请求带 `Range: bytes=<已下>-`；只有收到 `206`（且 `Content-Range` 起始一致）才追加写入，收到 `200` 说明服务器忽略 Range 则从头重写，避免拼坏文件；每次下载完成后统一按整文件算 SHA256 再 `os.replace` 落盘；全部失败才清理 `dest` 与 `.part`。默认读超时 20s → 30s。

### 修复

- **GitHub 匿名限额 403 不再误判/误报**（2026-12-24）：新增 `_is_rate_limited`（识别 `X-RateLimit-Remaining: 0` 或响应体含 `rate limit` 的 403 / 429），`_is_net_down` 对限流 403 也允许换通道兜底；`_friendly` 对限流单独给出「匿名查询次数暂时用完了（每小时限 60 次），等十几分钟再试」的人话；`check_update` 主站超时但 API 撞限流时优先报限额原因。普通 403 仍保持原「限制了访问」提示。

## v2.4 · 2026-12-24

### 新增

- **缺歌词歌曲可直接手动补歌词**（2026-12-23）：设置 › 歌词页右上角「⚠ N 首」弹窗每行新增「补歌词…」按钮 —— 选这首歌的 `.lrc` 文件（UTF-8 / GBK 都认，需带 `[00:12.34]` 时间标签），校验后存到 `tools/lyrics_manual/歌名 - 歌手.lrc` 并自动重建歌词库，命中优先于缓存和联网；成功后该歌自动从缺词清单消失。后端新增 `POST /api/lyrics/manual`（base64 上传、编码识别、时间轴校验、路径安全）与 `lyrics_pregen.save_manual_lyrics / load_manual_lyrics / match_manual_lyrics`；`tools/lyrics_manual/` 不进 git、不进纯净包。
- **网易云扫码被风控 8821 → 新增「用浏览器登录」**（2026-12-23）：新增 `tools/nr/browser_login.py`（独立临时用户目录拉起本机 Edge / Chrome，自带极简 WebSocket 走 CDP 读浏览器 Cookie 取 `MUSIC_U`，不碰日常浏览器配置、不引第三方依赖）：在真实浏览器里正常扫码 / 手机号 / 密码登录后自动校验账号、保存并关窗清理临时目录。扫码失败弹窗主按钮改为「用浏览器登录」，「复用本机客户端登录」保留为兜底，8821 文案同步引导。
- **控制面板「播放/暂停」行改为「开关歌词」**（2026-12-23）：插件标签 `"Play / pause"` → 「开关歌词」（`radio.ini` `key_pause=INSERT` / `pad_pause=Y`），新增补丁 17 禁用插件播放暂停键响应（键盘 / 手柄共用判断块 `je` → `jmp`），Y / Insert 交给歌词脚本、仅在轮盘打开且云电台时开关歌词；`radio_pc.luau` / `gen_radio_pc_config.py` 移除 pause 键提示与配置；撤掉第一版轮盘上方额外提示条 `wheel_tip.png`（索引字段一并去掉）。

### 改进

- **歌词预生成并发提速 + 实时进度**（2026-12-23）：`lyrics_pregen.py` 改 `ThreadPoolExecutor` 并发抓取（默认 6 线程，`--workers` / `NR_LYRICS_WORKERS` 可调；每线程独立音源实例，缓存读写加锁）；`sync_radio._run_lyrics_pregen` 改 `Popen` 逐行读 + 子进程 `-u`，任务输出实时滚动每首结果、不再长时间停在「开始」（缓存命中 534 首实测 8.6 秒）。
- **同步歌单并发提速 + 崩溃修复**（2026-12-23）：`sync_radio.py` 新增 `run_sync_pipeline()`（默认 `SYNC_WORKERS = 4`，`--workers` / `NR_SYNC_WORKERS` 可调）：工作线程各自独立音源实例并行取流 + 下载，主线程串行落账（tracks / seen / state / 跨源兜底 / 日志），失败自动补位、达标停止提交；修复同步每首 `save_state()` 原子替换与面板 1.5 秒轮询读取撞车导致 `PermissionError: [WinError 5] .radio_state.json.tmp → .radio_state.json` 中断同步：临时文件名带 pid + 线程号、`os.replace` 退避重试、`load_state` 遇占用重试；`download_track` 文件名判定与池子登记加锁、在途同名歌用 `inflight_stems` 拦截。
- **面板精简 16 处多余说明文案**（2026-12-23）：歌单来源副标题 / 挑歌规则 / 保存提示、歌词页预生成说明与按钮 tooltip、缓存长句后半句、账号页「不用装客户端」「扫码自动刷新」等、空态指引、重复的任务空态与帮助条目等全部删掉，并加回归断言防回潮。
- **歌词默认提前量 0.3 → 0.25 秒**（2026-12-23）：修正新版略偏快一点点；轮盘 RT / LT 每档 ±0.1s 仍在默认提前之上叠加。

### 变更

- **默认关闭响度归一（`radio.ini` `level_songs=0`）**（2026-12-24）：歌曲按自身音量播放，不再启动后后台逐首解码测量全部歌曲（也取消播放未测歌曲时现场测 0.8~2.1s 与实时改增益）；想恢复可在 `radio.ini` 把 `level_songs` 改回 `1`。另记录播放偶发卡顿的日志排查（疑似后台扫描与音频流到期重建撞车），关闭后试听暂未复现，后续继续跟进。

## v2.3.3 · 2026-12-23

### 修复

- 检查更新常报「连 GitHub 超时了」：github.com 主通道最多等 5 秒，超时/断连后自动改走 api.github.com 取最新 Release 的 update.json；下载安装包下不动时也改用 GitHub API 官方资产地址兜底（SHA256 + 包内 SHA256SUMS 双重校验不变）
- 包含 v2.3.2 的歌词提前 0.3 秒修复

## v2.3.2 · 2026-12-23

### 修复

- 所有歌曲播放时歌词整体偏慢一点点：换歌时插件先出声、歌曲标签稍后才被识别，歌词计时从识别那刻才归零，固定滞后带进整首歌；现在统一默认提前 0.3 秒显示（逐行切换 / 卡拉OK 粉条 / 间奏进度条同步），轮盘 RT / LT 的 ±0.1s 微调仍在默认提前之上叠加

## v2.3.1 · 2026-12-23

### 修复

- **酷狗云歌单里的歌歌词一直找不到（9 首全部获取失败）**（2026-12-23，用户反馈「为什么这些歌都找不到歌词」+ 导出日志）：酷狗 `/v4/get_list_all_file_v3` 云歌单行的 `name` 本身带 `.mp3`（如「陈小春 - 白日梦醒.mp3」「一生的所有.mp3 - 赫铭.mp3」），旧 `kugou._row_preview` / `_row_split_name` 没剥后缀 → `sync_radio.track_filename` 生成「白日梦醒.mp3 - 陈小春.mp3」、`write_tags` 把 `TIT2 = 白日梦醒.mp3` 写进 ID3、state `title` 也带 `.mp3` → `lyrics_pregen` 用「白日梦醒.mp3 陈小春」搜歌，`_norm` 比较「白日梦醒mp3」≠「白日梦醒」→ 无 tier 0/1/2 候选 → `fail` 不入库。修：① 新增 `tools/nr/song_name.py: strip_audio_ext()`（去掉尾部音频扩展名，`.mp3/.flac/.m4a/.ogg/.wav/.aac/.wma/.opus/.mp4/.ape/...`，只有扩展名时原样返回），唯一真源；② `split_song_name` 拆出的歌名 / 歌手也过一遍；③ `kugou._row_split_name` / `_row_preview` 对歌名、歌手、songname 统一去后缀；④ `lyrics_pregen.read_song_meta` 读标签 / 文件名后也去后缀（存量 ID3 带 `.mp3` 也能查）；⑤ `sync_radio.py` 新增 `_EXT_TAIL_RE` / `_clean_ext_name` / `_has_audio_ext_name` / `repair_extname_tracks(state, dirs, log, src=None, dry_run=False)`（不联网：歌名 / 歌手去后缀 → `track_filename` 改名（冲突加 `(sid)` 后缀）→ 副目录同步 → `write_tags` 写干净歌名 → state `file/ext/title/artists` → `save_state`；幂等、dry_run 只打日志），在 `_repair_names()` 里随错名修复一起调用（`--lyrics-only` 与正常同步「格式修复之后、池满早退之前」都覆盖）。测试：`test_split_song_name.py` 增 7 例、`test_sources.py` 新增 `test_extname_fix()`（去后缀 / 酷狗行解析 / `read_song_meta` / 修复 dry_run·改名·副目录·写标签·撞车·幂等·空 state / 源码调用点与面板断言）。
- **歌词页「有歌词」数字和歌曲池对不上（显示「21 / 30 首」）**（2026-12-23，用户反馈「为什么这边显示有歌词的总数还是 30，明明现在库里面已经有 52 首歌了」+ 截图）：`panel.py` 前端 `_refreshLyricsOk()` 一直用 `(OV && OV.lyrics) || OV_LI` 里的旧统计（池子还停在旧歌词库的 30 首）覆写 `#lyr-ok-val` / `#ov-lyrics*`，`loadLyricsInfo()` 又在 `LYR_SIG` 没变时直接 `return` 不补拉 `loadMissingLyrics()` → 页面出现「当前歌曲池 52 首」却「有歌词 21 / 30 首」。修：新增 `LYR_INFO` / `_noteLyricsInfo(li)`（`loadOverview` 与 `loadLyricsInfo` 都记最新 `/api/lyrics-info`；池子或 `with_lyrics` 变了就把 `MISSING_LOADED` 置回 false 逼缺歌词清单重拉），`_refreshLyricsOk()` 与 `renderOverview()` 只认 `LYR_INFO`；`loadLyricsInfo()` 在 `LYR_SIG` 短路时仍会 `if (!MISSING_LOADED) loadMissingLyrics();`，重绘后先 `_refreshLyricsOk()` 再拉缺歌词清单。
- **日志写「未找到歌词 2 首」，歌词页却显示 52 / 52 全就绪、看不到缺哪两首**（2026-12-23，用户反馈「这边显示2个没找到，但是这边却显示都有歌词，没有出现提示哪两首歌没有歌词」+ 截图）：`panel._lyrics_missing()` 用 `_is_inherently_nolyric()` 把这两首（方大同 - Don't Let Me Be Lonely Tonight [Live 08]、方大同 - 哪怕 [Live 08]）排除了 —— 所谓「本身无词」的证据是 `_load_empty_lyric_cache()` 把 `lyrics_cache.json` 里所有 `rows == []` 的条目都当成「平台确认无词」。可**平台搜到歌、接口通了只是没收录歌词并不等于「这首歌本身没词」** → 面板口径与 `lyrics_pregen` 的 missing 清单（明确列了这 2 首）打架。修：`panel.py` 删掉 `_load_empty_lyric_cache()`，`_is_inherently_nolyric(title, artist)` 只按标题 / 歌手特征（纯音乐 / 伴奏 / instrumental / karaoke…）排除，不再拿空缓存猜；`_lyrics_missing()` 调用签名同步。实测 `_lyrics_missing()` 返回 `count 2`（这两首），歌词页显示「有歌词 50 / 52 首」+ 右上角「⚠ 2 首」标签、点开弹窗列出这两首；概览「有歌词 50 / 52 · 2 首暂无歌词」同步。测试：`test_sources.py` 的 `test_panel_notice_and_brand()` 断言改为「不再有 `_load_empty_lyric_cache` / `empty_keys`」+ `_is_inherently_nolyric` 纯音乐 True / 普通歌 False 的行为断言。
- **面板两处排版优化**（2026-12-23，用户截图反馈「这个地方省略号需要优化下，文字显示不下了」/「账号与音源的说明，需要跟其他设置里面的说明同步格式」）：
  - 概览页右下 2×2 快捷入口里「工具」卡片副标题「安装、启动、清理」在 1280 宽窗口被 `text-overflow:ellipsis` 截成「安装、启动、…」：`#tab-overview .dash2 .tile small` 的 `white-space:nowrap;overflow:hidden;text-overflow:ellipsis` 改为 `white-space:normal;overflow-wrap:anywhere`（允许折行、不再出省略号），同时卡片 `gap` 13→11px、`padding` 13px 14px→13px 12px、图标 44→40px 且 `flex:none` 给文字多留宽度；1280 / 1440 / 1120 / 1024 / 1600 / 1920 六档宽度实测四张卡副标题均无截断。
  - 设置 › 账号与音源页「说明」由 6 条 `.grow`（图标 + 标题 + 说明行）改成与工具页 / 歌单来源页同款的 `.pnote` 项目符号列表（`<b>说明</b><ul><li><b>网易云音乐</b>：…</li>…</ul>`），6 条信息点全部保留，页内视觉与工具页说明一致。
  - 概览「来源分布」卡图例（网易云 / QQ 音乐 / 酷狗 / 自己加的）由 `margin-top:auto`（沉底，柱形图与图例中间一大块空白）改为紧跟柱形图下方（`margin-top:10px`），卡片底部留白由底部对齐自然收尾。
- **歌曲池不再展示「上限」（68 首，而不是 68 / 68 首）**（2026-12-23，用户截图反馈「这个上限不需要了，反正是自动扩容，就不让用户多理解一次了」）：概览 hero 卡 `#ov-hero-num` 只显示 `N 首`（去掉 `/ cap 首` 小字），关于页「music 目录」环境卡显示 `N 首 · XX MB`（去掉 ` / cap`）；面板里其余「超上限自动扩容 / 自动扩容」的说明同步精简为「自动扩容 / 不用手动调」；删除 `job("sync")` 里已无入口触发的「歌曲池超过上限 → 清掉最旧的 N 首」确认弹窗。后端 `cap` 字段与 `sync_radio` 的自动扩容逻辑保留（只是界面不再提）。
- **开源协议由 MIT 改为 AGPL-3.0（防闭源倒卖 / 去署名二次分发）**（2026-12-23，用户选择「A）AGPL-3.0」）：`LICENSE` 换成 GNU AGPL-3.0 官方全文（原「仅覆盖本项目原创代码」说明移到 `THIRD_PARTY_NOTICES.md` 首段）；`THIRD_PARTY_NOTICES.md`、`docs/README.md` 徽章（`LICENSE-AGPL--3.0`）、`AGENTS.md`、`docs/AGENTS.md`、`tools/make_clean_pkg.py` docstring、`README_必读.txt`（新增「开源协议」段）、`AI安装指令.md`（免责声明后补 AGPL 段）同步改口径；面板关于页 brand-meta `MIT` → `AGPL-3.0`、概览「公告 › 开源与免费声明」正文补「修改或分发必须同样以 AGPL-3.0 开源、保留原作者署名，不能闭源倒卖或去掉署名」。第三方组件（VISE / Luau / Barlow 字体 / gta6-custom-radio 插件）仍各自沿用原许可，不受 AGPL 覆盖。


## v2.3 · 2026-12-22

### 新增

- **面板界面与 GitHub 主页改版**（2026-12-22，用户多轮截图要求）：
  - 概览页新增「公告」入口卡（`.notice-entry`，浅紫蓝底蓝色喇叭星标 + 「公告 / 开源与免费声明」）→ 点开 `#notice-modal` 公告详情页（顶部多彩渐变横幅 + 标题 + 公告标签 + 开源免费声明正文 + GitHub / 打开按钮）。
  - 关于页改为非对称 Bento 布局（品牌卡 + 侧栏入口 + 双栏面板 + 2×2 运行环境卡片），新增「更新日志」弹窗（`#changelog-modal` / `GET /api/changelog`），把「打开 music 文件夹」整合进中间区块；品牌标语「把喜欢的歌，随身携带」，品牌描述里的「网易云电台」统一改为「云电台」（玩家文档与 GitHub 首页的电台名同步，音源平台名「网易云音乐」与备用入口 `网易云电台.bat` 文件名保留）。
  - 快捷操作新增「自定义启动本地软件」（`customApps` / `POST /api/apps/save|delete|launch`，白名单 `.exe/.lnk/.bat/.cmd`，最多 12 个，可从桌面软件挑选），并移除「一键安装 / 更新」快捷项（工具页功能保留）。
  - 任务输出区文案精简，日志弹窗保留打开 music 文件夹。
  - GitHub 首页 `docs/README.md` 改为 **GTA / 罪恶城风格**（居中 `gta-banner.png`「罪恶城 云电台」+ 徽章 + 「任务简报 / 三分钟上手 / 档案柜」+ 实机一览），并生成 `social-preview.png`；issue / PR 模板同步到 v2.3 三音源与当前入口。

- **顶栏「检查更新 / 一键更新」小部件**（2026-12-22，用户要求「push main 后自动检测更新并一键更新」）：面板顶栏版本号旁新增 `#upd-chip` 按钮 + `#upd-drop` 下拉（`renderUpdDrop` 按状态渲染：检查中 / 发现新版本+立即更新 / 已是最新+发布页 / 失败+重试 / 空闲+立即检查）；打开面板自动后台查一次（`maybeAutoUpdCheck`，每会话一次不打扰，刷新页面会先接上后端已有结果 / 正在跑的更新不重发请求）；`updInstall(ver)` 走 `confirmDialog` 确认后 `POST /api/update/install`，500ms 轮询 `/api/update/status` 显示下载进度条；完成后面板自动重新打开（`_relaunch_panel` 以 `--after-update` 重新拉起 `panel.py`，旧进程 1.2s 后 `os._exit(0)`）。后端：`tools/nr/updater.py`（`parse_manifest` / `check_update` / `download_zip` / `verify_zip` / `extract_zip` / `read_package_version` / `install_tree`）+ `panel.py` 的 `UPDATE` 状态、`update_check_async` / `update_install_async` / `_update_install_worker`；`api_state()` 新增 `"notes"`（读安装目录 `更新说明.txt`，开发机退回 `release-notes/更新说明_v<版本>.txt`，版本行不一致返回空）；`panel.log` 记「更新」类日志；离线单测 `tools/test_update.py`（68 项）。
- **每版强制弹一次「已更新到 vX」**（2026-12-22，用户要求「首次引导弹窗每个版本强制弹一次」）：`maybeVersionGuide()` 在 `refresh()` 末尾调用（与 `GUIDE.kind` / 任务运行中 / 安装弹窗 / 扫码弹窗互斥），按 `guide_ver_<版本号>` 记 `UI_NOASK`（不看旧的 `guide_login`/`guide_pool`，老用户每版也会弹）；`_verNotesSteps()` 取 `ST.notes` 的【这一版更新了什么】段要点（最多 8 条），复用 `#guide-modal`（`GUIDE.kind="ver"`），「知道了」= `_verGuideOk()` 只关闭，「查看完整更新说明」= `_verGuideMore()` 在面板里弹出完整说明弹窗（`#ver-modal` / `openVerNotes()`，读 `ST.notes` 全文；没带说明才回退发布页）。**修过的坑（2026-12-22 截图）**：两个按钮语义和登录/歌单引导相反，但原先共用 `onclick="guideGo()"` / `closeGuide()`，导致点「查看完整更新说明」只是关掉弹窗（看着像页面消失）；现在 `_openVerGuide` / `_openGuide` 分别给 `#gd-ok` / `#gd-later` 绑各自的回调。
- **顶栏斜切小徽章**（2026-12-22，用户截图要求）：`.ver-badges` 里紫色 `.badge.gh`（`openExt('github')` 开项目 GitHub 仓库主页）。
- **旧版开发目录残留：弹窗一键清理**（2026-12-22，用户截图要求「这边可以弹出一个自动清理的」）：`api_state()` 新增 `"dev_leftovers"`（`_dev_leftovers()` 对每个 runner 调 `nr/upgrade.py` 的 `find_leftovers`）；新增 `nr/upgrade.py: clean_leftovers(runner)`（只删 `nr/layout.py` 的 `MOD_DEV_DIRS` = docs / sdk / tools / mods / scripts/examples，**不碰 profiles**，并校验路径在 runner 内、非符号链接 / 联接点）；新增 `POST /api/dev/cleanup`（`api_dev_cleanup`，任务运行中拒绝）；前端新增 `#dev-modal`（`maybeDevLeftovers` 在 `refresh()` 末尾调用，每会话一次、与首次引导 / 版本弹窗 / 安装 / 扫码 / 任务运行中互斥，勾选「以后不再提示」写 `UI_NOASK["dev_leftover"]`；「一键清理」→ `/api/dev/cleanup` → toast 结果 + `refresh()`）。
- **导出日志后自动打开保存目录**（2026-12-22，用户要求「点击导出日志后，要自动把目录打开」）：`api_log_export` 写入成功后调 `_reveal_path(p)`（`os.startfile(所在目录)`），返回体新增 `"opened"`；前端 toast 改为「已导出并打开所在目录：…」。测试 `test_sources.py` 里 mock `os.startfile`（否则会真弹资源管理器且临时目录已被删 → 报「位置不可用」）。
- **公开仓库前的安全 / 隐私加固**（2026-12-22，用户要求「把红灯和黄灯的内容都需要做」· 用户约束「改完先不提交」，改动留在工作区）：新增 `LICENSE`（MIT）/ `THIRD_PARTY_NOTICES.md` / `SECURITY.md` / 玩家文档免责声明；文档与 `tools/nr/accounts.py` 示例 UID、本机路径脱敏；CI 第三方 action 固定到 commit SHA；`docs/AI协作指南.md`、`docs/README.md` 同步公开仓库说明。
- **工具页「一键清理」**（2026-12-23，用户要求「工具里加个一键清理吧」）：设置 › 工具页新增第三张卡「一键清理」（`.tile.hact.mint`，`#sub-tools .tiles` 三列铺满），副标实时显示可清理大小 / 文件数；点开 `#cleanup-modal` 先扫描再列出明细（名称 + 说明 + 大小 + 文件数），确认后 `POST /api/cleanup` 一次清掉 6 类残留：删歌回收站 `removed-music`、旧配置备份 `.mod_backup`、更新前旧程序备份 `update_backup`、旧版开发目录（`docs` / `sdk` / `tools` / `mods` / `scripts/examples`）、Python 缓存 `__pycache__`、`%TEMP%` 里本产品的临时文件（`nr_update_*` / `nr_login_*.png` / 临时 Cookie 副本）。后端 `_cleanup_plan()` / `_cleanup_scan()`（`api_state().cleanup`）/ `api_cleanup()`：每项带允许根目录，删除前 `_cleanup_guard()` 校验路径在允许根内且不是符号链接 / 联接点，`profiles` 永远不碰，不碰 `music` 歌曲、歌词库、账号、设置、日志与 `lyrics_cache.json`；任务运行中或正在自动更新时拒绝（409）；清理记 `oplog`「一键清理：清理 N 项（…），释放 X」。新主题变量 `--mint / --mint-2 / --on-mint`（浅 + 深色各一套），弹窗 `.cllist / .clrow / .cl-size` 样式；副标文案「安装、启动、清理」同步到概览快捷入口、设置子导航、`SUB_META.tools` 与搜索索引；`test_sources.py` 新增 `test_tools_cleanup()`。

### 变更

- **概览页重排（方案 A）**（2026-12-23，用户多轮截图要求）：去掉整页 `ov-lock` 拉伸（`justify-content:space-between` 把剩余空间均分 → 区块间大片空白）与「补完歌不用退游戏」贴士卡；**顶部五卡改按内容分列宽** `.dash{grid-template-columns:1.75fr 1.4fr 1fr 1fr 1.15fr}`（不再 12 列等分导致「网易云音乐」折行）；**当前音源**副标改状态胶囊（`已登录` / `VIP 标签` / `未登录` + `去登录 →`），昵称单行省略沉底（`.ov-acct`）；**有歌词**副标精简为「全部就绪 / N 首暂无歌词 / 正在处理中… / 可在歌词页预生成」；**占用空间**副标改「N 首音频」；**来源分布**图例固定列出全部 4 个音源（含 0 首），堆叠条只画有歌的来源（2026-12-23 用户截图要求「每个音源的歌曲数量都显示出来」）；**第二行改双栏** `.dash2{grid-template-columns:1.75fr 1fr}`：左「最近动态」卡（上次任务 + **第二行由 music 目录改成公告入口** `button.mrow-btn` → `openNotice()`，含图标 / 公告 / 开源与免费声明 / 右侧箭头），右 2×2 快捷入口 tiles（歌单来源 / 歌词 / 工具 / 帮助，`#tab-overview .dash2 .tile` 横向布局、限定作用域不影响设置 › 工具页的 `.tile.hact`）；**页面单独一行 `.notice-entry` 公告条整段删除**（CSS / HTML / dark 覆盖 / 紧凑覆盖全清；`openNotice()` / `#notice-modal` 不动）。卡内留白平衡：**四张统计卡（当前音源 / 有歌词 / 占用空间 / 来源分布）标题一律顶部对齐**（`.dcard:not(.hero):not(.blue){justify-content:flex-start}`，与来源分布标题同一水平线，2026-12-23 用户截图要求「这几个标题别居中，跟来源分布保持一致」）、来源分布图例沉底；`.mrow` 首行分割线改用 `h2 + .mrow`（`:first-of-type` 会误伤 `button.mrow-btn` 丢线）。默认 1286×810 内容高约 558px（可视 691px）不滚动，`<1120px` 五卡折 4+1（来源分布整行横向条）、`dash2` 单列。`docs/assets/panel-overview.png`、`docs/preview.png` 同步换成脱敏后的新截图。
- **账号与音源页：已登录不再显示登录入口**（2026-12-23，用户截图要求「重新扫码登录去掉」「登录之后复用本机客户端也不要显示了」）：`renderAccounts()` 改为已登录行只留「退出登录」（当前音源行）或「切换为当前音源 + 退出登录」；想重登 / 换账号 = 退出后再扫码。未登录行才显示「复用本机客户端」（仅网易云）+「扫码登录」。已登录行只显示「已登录 · 昵称 + VIP 标签」，不再显示 UID 与「更新于」时间（2026-12-23 用户截图要求「不需要显示时间了，也不需要 UID，只需要用户登录的名字」）。
- **面板本地服务加固**：`Handler._send` 增加 `X-Content-Type-Options: nosniff` / `Referrer-Policy: no-referrer` / `X-Frame-Options: DENY`；`_check_token` 改为 `hmac.compare_digest` 常量时间比较；新增 `_host_ok()`（Host 只接受 `127.0.0.1:<端口>` / `localhost:<端口>` / `[::1]:<端口>`，防 DNS rebinding），`do_GET` 与 `do_POST` 入口都先校验；GET 接口（除 `/`、`/api/ping`、`/api/show`）也要求 `X-NR-Token`。
- **面板外链白名单**：后端新增 `EXT_URLS`（github / releases / support 固定常量）与 `open_ext_url(key)`（只认 key、不接受任意 URL、非 http/https 拒绝），前端 `openExt(key)` 走 `POST /api/open_url`。
- **自动更新安全要求**：清单与安装包只允许 GitHub 官方 HTTPS 域名（`_check_url` + `_CheckedRedirect` 跟随 302 前校验）；清单 `version` / `sha256` / `size` 严格正则与上下界校验，只接受比当前版本高的版本；zip 先校验外层 SHA256，再 `testzip()` + 拒绝符号链接 / 绝对路径 / 盘符 / `..` / 重复条目 / 顶层目录不唯一 / 缺或多文件 / 包内 `SHA256SUMS.txt` 逐条不符；`install_tree` 只写包内文件、跳过 `PROTECT_NAMES` 隐私文件、覆盖前备份、失败回滚；所有失败转人话 `UpdateError`。
- **发布自动化**：新增 `.github/workflows/release.yml`（push main / workflow_dispatch → 已有同版本 Release 则跳过 → `check_repo.py --fast` → `make_clean_pkg.py --no-bump` → `tools/make_update_manifest.py` 生成 `update.json` → `gh release create` 上传 zip + `update.json`）；新增 `tools/make_update_manifest.py`（生成并自检更新清单）。
- **纯净版打包排除表**：`make_clean_pkg.py` 的 `EXCLUDE_NAME` / `DEV_PY_NAMES` 增加 `test_update.py` / `make_update_manifest.py` / `SECURITY.md`；自检必需文件增加 `tools/nr/updater.py`、`LICENSE`、`THIRD_PARTY_NOTICES.md`。
- **玩家可见提示全面改人话**（2026-12-22，用户反馈导出日志里 `lyrics_pregen.log（读取失败：FileNotFoundError(...)）` 太吓人）：新增 `tools/nr/humanerr.py`（纯标准库：`human_err(e, default)` 把异常翻成一句中文 —— 文件不存在 / 权限占用 / 磁盘满 / 超时 / 断网 / 缺依赖 / HTTP 状态 / SSL / 代理，认不出的压成单行去英文类名并截断 120 字，永不抛异常；`is_missing(e)` 判「文件不存在」）；`panel.py`（后端 + 内联前端）、`nr/accounts.py`、`nr/qq_mqtt.py`、`nr/sources/{netease,qq,kugou}.py`、`nr/api.py`、`sync_radio.py`、`lyrics_pregen.py`、`nr/upgrade.py`、`install_mod.py` 的玩家可见提示统一走 `human_err`（`%r` / `repr(e)` / 裸英文异常类名清零）；**日志文件不存在不再算「读取失败」**：`panel._LOG_MISSING_NOTE` / `_log_missing_note()` 给专属空态（`lyrics_pregen.log` =「（没有记录）歌词预生成正常跑完不会写这个日志，只有出错崩溃时才会生成 —— 这次没有出错，这里没内容是正常的。」，`panel.log` / `sync_radio.log` / `vise.log` 各有说明），`_export_window_lines` 只在真读不了（权限 / 占用）时给「（读不了这个日志：…）」，空文件给「（日志文件是空的，这次还没有记录）」；前端 `LOG_EMPTY` 同口径，日志下拉 / `.lnote` 标明「歌词生成出错时的记录」；`api_log_export` 报告头部加「本次导出是导出那一刻的快照」说明；前端新增 `_msg` / `_toastErr` 统一 toast 兜底（`连不上面板服务` 给可操作提示、`api()` 非 2xx 兜底分状态中文、避免「更新失败：更新失败：」双前缀）；过时文案「修复依赖 / 修复 Python 依赖 / pip install pillow」改为「一键安装 / 更新」；`test_sources.py` 新增 `test_friendly_messages()`；`make_clean_pkg.py` 必需文件加 `tools/nr/humanerr.py`；`docs/AGENTS.md` 登记。
- **文档同步 v2.3**：`README_必读.txt`、`AI安装指令.md`、`docs/README.md`、`docs/AI协作指南.md`、`docs/工作流.md`、`docs/AGENTS.md`、`AGENTS.md` 加更新小部件 / 每版弹窗 / 徽章 / 安全加固说明；`release-notes/更新说明_v2.3.txt` 与 `release-notes/更新日志.txt` 的 v2.3 节补全。

## v2.2 · 2026-12-22

### 新增

- **当前音源取不到的歌自动「跨源兜底」（只去已登录的其他平台）**（2026-12-22，用户要求）：以前 VIP / 付费 / 无版权 / 不存在的歌直接跳过（「不做跨平台找源」）；现在当前音源永久取不到（`PERMANENT_KINDS` = vip / nocopyright / notfound）时：① 先照旧提示「跳过 歌名（原因）」并记 seen；② 检查「已登录的其他平台」（`_cross_probe`：accounts.json 有登录态且 `fetch_account()` 校验通过才算已登录；没登录的平台不碰、不匿名下载）；③ 已登录 → 日志「检测到你已登录 XX，自动执行跨源兜底…」，按「同名 + 歌手交集 + 时长 ±max(10s,4%)」保守匹配（`_match_candidates`，翻唱 / Live / remix / 歌手对不上 / 时长差太多一律不取），逐个候选取流下载（共用 `download_track`：嗅探真实格式 → 按真实扩展名落盘 → 写标签 → 同步副目录），成功写 `tracks[目标平台key]`（附 `cross_from` 溯源）+ `seen` + 清 pending，日志「[跨源兜底] 成功：已从 XX 下载「歌名 - 歌手」，加入歌曲池（文件名）」；失败记 pending（`tried` 记下已试平台）并日志「[跨源兜底] 失败：XX 也没取到（原因）」——**成功 / 失败都告知**；④ 没登录其他平台 → 日志「没有登录其他平台（QQ 音乐：未登录；酷狗音乐：未登录）—— 停在这一步，未执行跨源兜底；登录其他平台后再次同步，会自动再试一次」，记进 `state['cross_pending']`；⑤ 玩家之后登录其他平台再次同步 → `CrossFallback.retry_pending()` 对 pending 再自动兜底一次（成功 / 失败都告知；已登录且没试过的平台才试，试过记 `tried`，之后登录新平台还能再试）；⑥ 池满 / 额度用完 / 已试完 / 仍没登录各给一行明确提示；只读模式（`--dry-run` / `READ_ONLY`）不探测、不下载、不写 state；⑦ 池里已有同名同歌手版本 → 算成功但不重复下载（`outcome='existing'`，不占新增名额）；⑧ `load_state` 默认补 `cross_pending`、`wipe_pool` 一并清空；结尾 `fb._summarize()` 汇总「跨源兜底：成功 N 首，失败 N 首；还有 N 首待重试」+ 还缺哪些平台的登录。`sync_radio.py` 改动：新增 `CROSS_PENDING_KEY / _dur_sec / _cross_other_providers / _match_candidates / _cross_probe / _song_info / _cross_disp / CrossFallback / download_track`（从主循环抽出的落盘逻辑，主循环与跨源共用）；`main()` 建 `fb = CrossFallback(...)`，主循环 `except SourceError` 里 `if e.permanent and not args.dry_run:` 调 `fb.handle_failure(...)`，跨源成功 `added += 1; failed -= 1`（不算失败）；池满早退 / 当前音源未登录 / 歌单全在池 / 换血无新歌 / `want<=0` / 正常结束 6 处都接 `fb.retry_pending(...)`；`fb.pool_target` 随扩容 / 缩池 / 换血同步更新；删掉旧文案「VIP / 付费歌不做跨平台找源，直接跳过」。`tools/nr/sources/base.py` 顶部注释改为 2026-12-22 新约定（推翻 2026-12-18 旧约定）。`test_sources.py` 新增 `test_cross_fallback()`（约 90 项：`_dur_sec` / `_cross_other_providers` / `_match_candidates` 正反例与排序 / `_cross_probe` 四种状态与缓存 / `handle_failure` 未登录·已登录成功·池里已有·已登录失败·没歌名 / `retry_pending` 清已进池·未登录·只登录原音源自己·成功·失败·已试过·池满·额度用完·READ_ONLY / `_summarize` / `download_track` 嗅探·冲突改名·过小·Ogg Opus 清临时文件 / `load_state`·`wipe_pool` / 源码断言）；`README_必读.txt`、`AI安装指令.md`、`docs/AGENTS.md`、`docs/工作流.md`、`docs/AI协作指南.md`、`docs/踩坑记录.md` 同步改写。**本机无真实「已登录其他平台」环境，真机验证待用户点一次同步看日志。**

### 变更

- **VIP / 付费歌的处理从「跳过」改成「先跳过提示 → 再按登录情况跨源兜底」**（推翻 2026-12-18「不做跨平台找源」的旧约定）：`README_必读.txt` / `AI安装指令.md` 旧文案「VIP / 付费歌不做跨平台找源，直接跳过」改写为跨源兜底说明；同步结尾的「跳过原因」汇总保留（酷狗付费单曲备注保留），新增跨源兜底汇总。


## v2.1.6 · 2026-12-22

### 修复

- **打开面板变成浏览器网页、不是独立窗口**（2026-12-21，用户反馈「怎么是个网页，不应该是个 app 吗」）：某机器 Python 是精简/嵌入版（带 `python313._pth`，`._pth` 模式下忽略 `PYTHONPATH`），环境没有 `pywebview` / `pystray` 时 `panel._ensure_gui()` 首次自动 `pip install pywebview pystray` 构建 `proxy_tools`（只有 sdist，需要 `setuptools.build_meta`）—— pip 的构建隔离靠 `PYTHONPATH` 注入被 `._pth` 无视、主环境也没装 `setuptools` → `BackendUnavailable: Cannot import 'setuptools.build_meta'` → 组件装不上就按设计回退浏览器（`/api/show` 的 `desktop` 为 false）。正常 python.org 安装的 Python 不受影响（实测干净 venv 无 setuptools 旧命令也能装上）。修：`tools/panel.py` 新增 `_pip_cmd()`；`_ensure_gui()` 与 `_pip_steps()` 都改成「每条镜像先单独 `pip install setuptools` 再装其余包」（必须拆成两条命令：同一条里 pip 先解析依赖后装包，照样失败）。
- **酷狗音乐下载的歌进游戏没声音、切歌也不行**（2026-12-21，玩家反馈）：酷狗登录态取流 `/tracker/v5/url` 请求带了 `need_ogg: 1` → 服务端返回 Ogg 流，`kugou.py` 在 `extName` 缺失时盲猜 `m4a` → `sync_radio.py` 按 `meta["ext"]` 落盘成「假 .m4a」（内容是 Ogg），`write_tags` 用 MP4 打开 Ogg 抛异常被 `except: pass` 吞；游戏插件按扩展名选解码器（`.m4a` 走 MP4 解码）→ 解码失败 → `radio.log` 刷 `skipped unreadable file ...m4a`（该玩家 4475 行，97 首里只有 10 首真 mp3 能响）。修：① `sync_radio.py` 新增 `sniff_audio_bytes / sniff_audio_file / _ext_from_sniff / _ext_playable`（按文件头魔数嗅探真实格式：flac / wav / m4a / ogg-vorbis / ogg-opus / wma / aac / mp3）；② 主下载循环先下到 `.nr_dl_*.part` → 嗅探 → 按真实格式定扩展名/文件名 → `write_tags(真实 ext)` → 落盘（不再信音源给的 ext）；内容是 Ogg Opus / 认不出 → 抛 `_UnplayableAudio` 跳过并日志（不记 seen、不落假扩展名）；③ `repair_bad_format_tracks` 重写：扫 state 每首歌按 `sniff_audio_file` 判定——内容可播、只是扩展名写错（假 .m4a / 假 .mp3 等）→ 改名（`os.replace`）+ 改 state `file/ext` + 同步副目录（和玩家手动改名修法一致，不联网）；Ogg Opus → 按音源重下（玩家自己加的歌 `file:` 不重下、保留文件并提示）；认不出不动；删掉 `BAD_EXTS` 旧逻辑；④ `kugou.py`：`_v5_url` 去掉 `need_ogg: 1` 参数；`song_url` 把 `quality` 经 `KG_QUALITY_MAP`（standard/higher→128、exhigh→320、lossless→flac）传给 `_v5_url` / `_v6_url`（以前收了 quality 从不往下传，v5 永远 128；新增 `_v5_any` 高档取不到退 128、再退 album_id/audio_id 0/0，status 2/3 付费直接放弃）；新增 `pick_ext(extName, url)` 不再盲猜 m4a（认不出给空串交给 sync 嗅探），`_tracker_url` / `_v5_url` / `_v6_url` 的 ext 都走它；⑤ `test_sources.py` 新增 `test_audio_sniff / test_repair_bad_format / test_kugou_quality`（假 .m4a → 改名 .ogg + state + 副目录 + 幂等 + dry_run、Ogg Opus 判定不可播、玩家加的 opus 不重下、玩家加的假 m4a 改名后 `file:` key 跟随新名、quality 映射、`_v5_any` 降级、源码不再出现 `need_ogg` 参数）；⑥ 文档：`docs/踩坑记录.md` 新增 2026-12-21 条目（含插件二进制证据：`0x87a30` 按扩展名选解码器、扩展名归一化 `0xc74c0` 只认 ogg+vorbis）、`docs/工作流.md` 格式修复说明改写、`qq.py` 注释 / 测试注释修正「游戏解码不了 ogg」的旧措辞（Ogg Vorbis 存 `.ogg` 能播，Opus 插件不认）。
- **歌词拿了错版本（《花海》- 周杰伦）**（2026-12-21，玩家反馈，酷狗音源）：旧逻辑查歌词固定「网易云 → QQ → 酷狗」不看歌曲来源音源，候选只按歌名排序 → 同名翻唱 / 别人版本的词也能被采用，歌放的是周杰伦原版、歌词却对不上；歌词里还混进「OP：/ SP：」版权行和 LRC 首行标题行；缓存键不带音源，错了也清不掉。修（`tools/lyrics_pregen.py`）：`cache_key` 改 `音源|歌手|歌名`、缓存带 `v/src/dur/ts/rows`（旧裸数组丢弃）；`_provider_order(provider)` 来源音源排第一、其余两家兜底；候选按 `_cand_tier` 分级（同名 + 歌手对得上 + 时长 ±max(8s, 4%) 才取 tier 0/1，翻唱 / 歌手对不上的一律不取）；`is_credit_line()` 增 OP/SP 版权行、新增 `_is_title_line()` 滤标题行；`test_sources.py` 加对应断言（`cache_key` 带音源、`_provider_order`、`_cand_tier` 翻唱 / 同名 / 时长、OP/SP、标题行）。**升级后首次预生成会丢弃旧缓存（原 162 条裸数组）重抓一遍。**
- **换气时歌词粉条还在滚（字幕该停在句尾）**（2026-12-21，玩家反馈，原话「歌手换一下气，换气的时候歌词应该是不动的」）：旧卡拉OK 进度按「本行 → 下一行开始时间」比例算，句尾到下一句开始之间的换气 / 间奏期间 `t` 继续涨、粉条继续爬。修：用逐字歌词给每行带「句尾秒」——`tools/nr/sources/netease.py` 新增 `parse_yrc()` + `NetEaseSource.lyric_timed()`（`/api/song/lyric` 带 `yv/ytv/yrv`，YRC 字时间戳是绝对毫秒，句尾 = 末字 `(abs+dur)/1000`）；`kugou.py` 新增 `lyric_timed()`（KRC：base64 → 去 4 字节 → XOR `KRC_KEY` → zlib → `parse_krc`，句尾 = 行首 + 最大 `offset+dur`）；`base.Source.lyric_timed` 默认 `[]`；`lyrics_pregen.py` 新增 `_norm_timed / _row_end / _estimate_off（中位偏移对版本差）/ attach_timed_ends（文本匹配 + 时间窗 0.8s + 钳到下一行）/ _timed_effective / 跨源门控（缺句尾 ≥20% 才试、新增有效 ≥35% 才采纳）/ _attach_same_source_timed / _fill_ends_cross_kugou`，`LYRIC_CACHE_VER=3`，`build_strip` 行信息带 `e`，`_lines_pack` 有效句尾写第 4 段（否则 3 段兼容旧数据），`pregen` 日志加「N 行带句尾」；`mod/scripts/netease_lyrics.luau` 的 `parse_lines` 读第 4 段 `{t,r,w,e}`，`draw_lyrics` 用 `cur[4]` 当句尾（无效回退下一行时间戳，删掉未用的 `SING_*` / `line_end_time` 占位）。实测覆盖率：网易云同源 YRC 30.8%、跨源 KRC 门控只采纳 3 首、最终 35.5%；酷狗来源同源 KRC 51.0%；**没做启发式估算**（长音会提前截断 −13~−19s，宁可回退旧行为）。`test_sources.py` 新增 `test_lyrics_karaoke()`（49 项，全套 291 OK）。**luau 改动本机无 Lua 解释器可跑，待真机确认换气时粉条停在句尾。**
- **点登录 / 读歌单直接弹「No module named 'cryptography'」**（2026-12-21，玩家截图：toast「读取本机网易云客户端登录态失败：No module named 'cryptography'」）：面板的「复用本机客户端 / 扫码登录 / 读歌单 / 看歌单歌曲」这些即时入口以前缺 Python 依赖时不补装（只在任务动作 `NEED_DEPS` / `first-install` 里补），`except Exception` 还把 `%s` / `%r` 原文直接返回 → 给开发看的英文报错弹到玩家 toast 上。修（`tools/panel.py`）：新增 `CORE_PKGS = ["requests", "mutagen", "cryptography", "pillow"]`（正好是 `_has_imports` / `deps_ok` 判齐全的 4 个包，补完 `deps_ok` 立刻 true）、`DEP_ERR_TEXT = "缺少 Python 依赖，请点一键安装"`、`_deps_need_fix()`（核心 4 包是否缺，8 秒缓存）、`_ensure_core_deps(reason)`（缺则同步补装：腾讯云 → 清华，每条镜像先 setuptools 再核心包，`_DEPS_FIX_LOCK` 串行 + 拿锁复查，单步 150s 上限，成功 / 失败都清 `_DEPS_CACHE` 让 `deps_ok` 立刻重查，日志走 `oplog`）、`_dep_err_text(e)`（`ImportError` / `No module named` / `ModuleNotFoundError` → 人话，其余返回空）；4 个入口前置 `_ensure_core_deps("…")`（`login_start` / `login_client_cookie` / `api_playlists` / `api_playlist_songs`），失败直接返回人话；`_login_worker` 两处与 4 个入口的 `except` 都先过 `_dep_err_text`（非依赖异常保留原文）；`first-install` 的 `_has_imports()` 改 `_has_imports(force=True)` 避免 8 秒缓存漏装；`test_sources.py` 新增 `test_panel_deps()`（20 项）。

- **酷狗双歌手 / 合唱歌曲下载时歌名被写成歌手名（27 首没歌词）**（2026-12-22，报告 5.1）：酷狗公开歌单行 `filename` 是「歌手A、歌手B - 歌名」，`singerinfo` 拼出的 artist 是「歌手A / 歌手B」（分隔符不同）→ 旧 `kugou._row_preview` 的 `startswith(artist + " - ")` 永不命中、退回 `split_song_name` 把歌手串当歌名，文件名/标签成「歌手串 - 歌手串.mp3」→ 歌词查不到。修：`kugou.py` 新增 `_ARTIST_SPLIT_RE` / `_artist_members` / `_row_split_name(fn, artist)` 按**成员集合**判「歌手 - 歌名」方向，`songname/filename` 全空时留空交给 `song_meta` 不硬填歌手；`sync_radio.py` 新增 `_name_key` / `_artist_members` / `_is_misnamed` / `repair_misnamed_tracks`（歌单行缓存 → `song_meta` → 搜歌手串**只认同 hash**，查不到跳过不猜；改名 + 副目录 + 写标签 + state + 幂等 + dry_run），`main()` 的 `_repair_names()` 在正常同步（`repair_bad_format_tracks` 之后、池满早退之前）和 `--lyrics-only` 里都调用。
- **每次任务跑完都记一条 `[异常] 接口 /api/job/start 出错：已有任务在运行`**（2026-12-22，截图 15-34-04）：前端 `api()` 对任何非 2xx 都 `reportBug`，而 409（已有任务在运行）/ 400（参数不对、客户端登录失败）是业务拒绝不是 bug；`reportBug` 与 `unhandledrejection` 还会重复记。修：`err._reported = true;` + 只对非 400/409 `reportBug`；`/api/job/start` 409 带 `code: "busy"`、400 带 `code: "bad_request"`；`reportBug` 行加 `HH:MM:SS ` 前缀 + 10 秒去重 + `POST /api/clientlog` 落盘 `panel.log`；`appendJobLog` 用 `JOB_LOG_LINES.length === 0` 判空；复用本机客户端失败给人话（`_client_cookie_error_text`）并写 `[客户端]` 日志。
- **歌词预生成汇总「215 首歌」与歌曲池「244 首」对不上**（2026-12-22）：`pregen()` 的 `songs`/`with_lyrics` 只算写进歌词库的条数、获取失败混进 `missing`、最后一行不写池总数。修：新增 `pool` 字段 + `format_summary()`：`预生成完成：歌曲池 244 首 → 歌词库 215 首（214 首有歌词，N 首暂无歌词占位），N 首获取失败没进歌词库（下次预生成再试），N 首歌词来自其他版本（可能有差异），N 首未找到歌词（游戏里显示「暂无歌词」）`；获取失败改归 `skipped`（`state="fail"`），`missing` 只放确认无歌词（占位进库）。
- **日志没落盘 / 游戏内操作漏记 / 日志行没时间戳**（2026-12-22）：面板操作只进内存 `OPLOG`（300 条重启没）、`tools/panel_ops.log` 在安装目录可能只读/换包丢；`vise.log` 行没有时间且只有首个事件。修：统一 `%APPDATA%\\NetEaseRadio\\panel.log`（`_plog_write` 行格式 `YYYY-MM-DD HH:MM:SS [类别] 内容`，`[启动]/[任务]/[操作]/[设置]/[登录]/[客户端]/[导出]/[脚本]/[面板]`）；`oplog()` 同时落盘；4 个 luau（`radio_pc` / `radio_pad_all` / `netease_playlist` / `netease_lyrics`）统一 `log_op(tag,msg)` 带 `[HH:MM:SS]` + `clip_bytes`（UTF-8 边界截断，≤220 字节，防 VISE 256B 上限）；每次按键/音量档（节流+松开补记）/ 切 tab / 翻页 / 点播 / 歌词开关 / 调整模式各退出分支都记。
### 新增

- **首次使用引导弹窗链（登录 → 导入歌单）**（2026-12-22，用户截图 15-20-04）：`#guide-modal` + `GUIDE`/`_guideKey`/`_guideMark`（`UI_NOASK` 写 `panel_ui.json`，跨端口持久）/`maybeGuide`/`_openGuide`/`guideGo`；`refresh()` 末尾 `maybeGuide("login")`、登录成功（`clientLogin` / `pollLogin`）`maybeGuide("pool")`；弹窗可跳转（登录 → 设置›账号与音源；导入歌单 → 歌曲池），只在第一次使用时弹，勾「不再提示」/ 已看过不再弹；遮罩 / Esc 可关。
- **歌词预生成：逐首输出 + 同名其他版本降级补库 + 三张清单**（2026-12-22，用户截图 15-35-39）：`sync_radio._run_lyrics_pregen` 不再传 `--quiet`，逐行透传歌词脚本输出到面板「任务输出」（每首歌一行：`[ N/M] 音源 | 歌手 - 歌名 : N 行 / 无歌词 / 获取失败 / [警告] 歌词来自同名其他版本…`）；`fetch_lyrics(allow_alt=True)` 主路径三家都没有时用 `_fetch_alt_from_source` 从 tier 3（同名但歌手对不上）里按时长差 + 有无歌手挑最合适的补库，记录 `alt` 并在清单与汇总里提示「可能有差异」；输出「未找到歌词」「歌词来自其他版本」「这次获取失败没放进歌词库」清单；空歌词渲染「这首歌暂无歌词」占位（`nol=True`）。
- **任务输出加「清除当前输出」「导出日志」两按钮**（2026-12-22，用户要求）：`#job-clear-btn`（`clearJobOutput()` → `POST /api/job/clear`，运行中拒绝，清内存任务输出/操作记录并记 `[任务] 已清除任务输出（任务名）`，占位提示日志文件里还在）、`#job-export-btn`（`exportJobLog()` → `POST /api/log/export` → `api_log_export` 把任务输出 + 操作记录 + `panel.log`（`_export_window_lines` 截最近一段）+ `sync_radio.log` + `lyrics_pregen.log`（最近 2 小时）+ `vise.log` 写成 UTF-8 CRLF 的 `任务输出_时间戳.txt`，落点 `E:\\GTA6导出`（存在时）→ 桌面 → AppData `exports/`）；日志弹窗加 `panel.log` / `vise.log` 选项（`LOG_FILES` + `log_path()` + `GET /api/log?name=`）。
- **首次启动弹窗引导先「一键安装」**（2026-12-21）：面板每次 `refresh()` 拉完 `/api/state` 调 `maybeFirstRunPrompt()` —— 还没部署 Mod 或缺 Python 依赖（`!(ST.installed && ST.deps_ok)`）、且没有任务在跑时弹 `#install-modal`：按实际状态说明缺什么（找不到 VODKA / 没部署 Mod / 缺依赖）并只列「一键安装」真会跑的步骤；主按钮「一键安装」→ `installPromptGo()` 关弹窗并 `job("first-install")`；「稍后再说」/ 遮罩 / Esc 可关，本次会话只弹一次（6 秒轮询不再弹，重启面板才再判）；已部署且依赖齐全不弹。另 `renderBanner()` 加「缺少 Python 依赖」横幅（右侧「一键安装」）、`depWaitHint()` 在 `deps_ok === false` 时点登录 / 读歌单先 toast「缺少 Python 依赖，正在自动补装，请稍候…」、帮助弹窗文案同步。

## v2.1.5 · 2026-12-21

### 新增

- **「歌单来源」可直接切换音源 + 每个音源各自记住歌单来源**（2026-12-21 00:20）：`歌曲池 → 歌单来源` 弹窗与 `设置 → 歌单来源` 页顶部新增音源切换条（网易云 / QQ 音乐 / 酷狗音乐，带「当前」「未登录」标记）；点一下即预览该音源歌单（`GET /api/playlists?provider=`、`GET /api/playlist_songs?pid=&provider=` 只读预览，不切当前音源）；「保存」时若查看的音源不是当前音源则一并切过去（`POST /api/playlists {provider, playlists}`）并照常触发 `sync-all`。`prefs.playlists_by_provider` 按音源分别保存歌单来源（老配置 `playlists` 自动归当前音源；未配置过的音源默认：网易云 fav+daily，QQ / 酷狗 fav），`prefs.playlists` 继续镜像当前音源那份以兼容老逻辑；`sync_radio.py` 也改为优先读 `playlists_by_provider[provider]`。未登录的音源在状态行显示「去登录」按钮（关弹窗 → 跳账号页 → 直接开始扫码）。

### 修复

- **网易云扫码不显示二维码**（2026-12-20 23:20）：面板 Python 环境没装 `qrcode`（`_has_imports` 只查 4 个包，旧升级机器从不补装）。新增纯标准库二维码编码器 `tools/nr/qr_mini.py`（byte 模式 / ECC M / 版本 1~6 / PNG，与 qrcode 库 106 个用例矩阵逐一比对一致），`netease.py::_qr_png` 先试 qrcode 库、失败走 qr_mini。
- **卡在「已有登录流程在进行中」**（2026-12-20 23:22）：`login_start` 以前 running 就拒绝 → 改为作废旧流程（`stop=True` + seq+1）再开新流程；`login_state` 加线程死亡看门狗；前端 `closeQr()` 关闭弹窗时调 `/api/login/cancel`（以前只关 UI 不取消后端）。
- **顶栏「未登录」点了不弹登录**（2026-12-20 23:22）：onclick 改为 `loginFromHeader()`（跳账号页 + 当前音源未登录时直接 `startLogin`）；扫码弹窗加「刷新二维码」按钮。
- **网易云扫码风控 8821**（2026-12-20 23:47）：`netease.py` 对 8821 给专属提示；新增 `POST /api/login/client` + `login_client_cookie()`（读本机网易云 PC 客户端 cookie 校验并保存），账号页网易云卡加「复用本机客户端」按钮，扫码失败弹窗也显示该按钮。
- **QQ 音乐支持两种扫码 + 修复 App 扫码白屏**（2026-12-20 23:47 ~ 00:05）：新增 `tools/nr/qq_mqtt.py`（纯标准库 WebSocket + MQTT5：`musicu CreateQRCode` → `wss://mu.y.qq.com/ws/handshake`，CONNECT + SUBSCRIBE `management.qrcode_login/{qid}`，解析 scanned/cookies 推送）；`qq.py` 加 `login_qr(mode="qq"|"qqmusic")` / `_login_poll_mobile` / `_finish_mobile_login`；面板 `/api/login/start` 收 `mode`，弹窗先出两个选择按钮并可随时切换。App 扫码白屏根因：`CreateQRCode` 用 `ct=23/cv=0` 时 `webConf` 为空 → 改用 `ct=19`（PC 端，`comm{}` + `req_0` 结构）返回完整 webConf；二维码图加 8px 白边。
- **酷狗 VIP 取不到 + 提示不准**（2026-12-20 23:47 ~ 00:05）：`kugou.py` 设备身份持久化（`guid` → `mid`，`dfid` 由 `register_device()` 调 `/risk/v3/r_register_dev` 注册并随登录态保存）；`login_qr` 先注册设备、出码 appid 改 1001；`login_poll` 去掉 `dev` 参数；登录后自动调 `refresh_login_token()`（`/v5/login_by_token` 换标准 token + 保存 `vip_type/vip_token/t1`）；`_v5_url` 用真实 dfid + 真实 album_id/audio_id；新增 `_v6_url`（`/v6/priv_url` 带 vip_token/vip_type）；`song_url` 链 tracker → v5 → v6 → 同名同歌手搜索兜底；`_raise_url_error` 细分：未登录 / 付费单曲·数字专辑（`pay_type>=3` 或 `privilege==5` 或 v5 `status==3`，会员不含需单独购买）/ 当前会员权益不含 / 需要酷狗会员 / 风控 20028；`sync_radio.py` 酷狗汇总备注同步说明。

## v2.1.4 · 2026-12-20

### 修复

- **酷狗歌单 254 首只进 97 首（150 首误报「歌曲不存在」）**（2026-12-20 23:00~23:15）：玩家（酷狗 VIP）歌单 254 首同步只进 97 首，150 首跳过报「酷狗歌曲不存在或已下架」。实测日志里的失败 hash（如 `d3cb6098…`）：旧接口 `m.kugou.com/app/i/getSongInfo.php` 返回 `{"errcode":2,"error":"请求参数无效"}`、`trackercdn/i/v2` 返回 `Bad hash`，但酷狗 web 接口认（`is_publish:1`）→ 歌存在，是**新版曲库 hash 旧接口不认**（不是 VIP 问题：VIP 只影响 2 首，另报「需要 VIP / 付费」）。修 `tools/nr/sources/kugou.py`：① `_cache_row_meta()`：`playlist_info`/`playlist_songs` 读歌单行时把 歌名/歌手/时长/album_id/audio_id 预填 `_meta_cache`（`song_meta` 命中不查 getSongInfo）；② `song_url`：tracker 失败 → 登录态 `/tracker/v5/url`（用行缓存里的 album_id/audio_id）→ 仍不行则 `_search_alt()` 按「歌名 歌手」搜索匹配（同名 + 歌手有交集 + 时长差 ≤10s 优先）再取流；③ `song_meta` 对 `errcode 2 / 请求参数无效` 改抛 `KIND_OTHER`（不再当永久「已下架」记 seen 拉黑）。实测：模拟坏 hash + 行缓存（北京没有你 - 禾一一）走搜索兜底成功取到 mp3 地址；本机「我喜欢」9 首正常路径不受影响；test_sources/check_repo 通过。

## v2.1.3 · 2026-12-20

### 变更

- **安装完成提示改为面板操作引导**（2026-12-20 22:51）：`tools/install_mod.py` 安装完成后的「下一步」不再提示 `运行 python tools\sync_radio.py`，改成「面板「账号与音源」登录 → 面板「歌曲池」→「歌单来源」勾选歌单并保存（自动加入歌曲池）→ 面板「工具 → 启动游戏」→ 上车 → 长按十字键左开轮盘 → 选「GTA6云电台」」；`tools/sync_radio.py` 同步结束的「想重新补歌：在命令行再运行一次本脚本」同样改成面板「歌曲池 → 同步歌单 / 歌单来源」的指引。

## v2.1.2 · 2026-12-20

### 修复

- **歌单翻页把电台切走 → 翻页键改右摇杆（RX 轴）+ PageUp/PageDown**（2026-12-20 21:29）：`DISABLE_CONTROL_ACTION` 第三参改 true 后 `IS_CONTROL_PRESSED` 已被压成 false（ui_kit 的 `game action left fires` 日志消失），但 GTA6 车载电台轮盘是**引擎层直接读手柄输入**的，不受 control 禁用影响（只有 DpadLeft 会切：它就是游戏电台轮盘键）；翻页改 `vise.input.pad_axis("RX")`（阈值 ±0.6、回中 ±0.3 重新武装）+ 键盘 PageUp/PageDown，hints 改 `btn_rs_left/btn_rs_right`。保留 RADIO_BLOCK / NAV_BLOCK（12 个方向键 hash）/ block_pause 的 true（暂停菜单、歌词调整模式屏蔽仍受益）。
- **歌单页操作提示与游戏按键提示重叠**（2026-12-20 21:38）：`ui_kit_page.luau` 加可选 `hints_lift`（UI 单位，1080 高坐标自动适配分辨率），`Parts.hints(hints, nil, G.hints_cap_top - hints_lift)`；歌单页传 `hints_lift = 80`（95% → 约 88% 屏高），让开游戏右下角「B 跳舞」等提示。
- **`DISABLE_CONTROL_ACTION` 第三参修正（false → true）**（2026-12-20 21:13）：`netease_playlist.luau`（block_pause / block_radio）、`netease_lyrics.luau`（ADJUST_BLOCK）、`lib/ui_kit_game.luau`（block()）——第三参 `disable` 传 true 才是禁用，之前传 false 等于没禁。

## v2.1.1 · 2026-12-20

### 变更

- **版本号自动更新**：新增 `tools/bump_version.py`（`--auto`：上次升版后的提交有 `feat` → 升次版本，否则升修订号；改六处版本号 + `AI协作指南`/`工作流` 当前版本 + 更新说明改名/版本行/日期 + `CHANGELOG` 新节 + `SHA256SUMS`）；`make_clean_pkg.py` 打包前默认自动调用（`--no-bump` 关闭，重复运行不会连升）；`bump_version.py` 加入纯净版排除名单。规则写入 `CONTRIBUTING.md` §3 / `工作流.md` §7 / `AGENTS.md`。
- **更新说明改为简洁玩家版**：`release-notes/更新说明_v2.1.1.txt` 从 244 行压到约 70 行，只保留玩家可感知的变化 + 怎么装 / 升级注意 / 文件完整性，去掉 VA / 钩子 / 字段名等内部实现细节。

## v2.1 · 2026-12-20

次版本（新功能）：**游戏内歌单页**（中文歌名 / 分页 / 按 A 点歌）+ **歌词库分片 + 中文字形图集** + **「正在播放 + 下一首」提示**（插件补丁 15 点歌 / 下一首队列）+ **长按 BACK 歌词调整模式** + 面板统计实时刷新。

### 新功能

- **提示条宽度上限 + 控制面板定位随分辨率自适应**（2026-12-20 16:35）：超长歌名（如 Croatian Rhapsody 74 字符）生成 5495px 宽的提示 PNG → VISE 贴图加载失败（黑底条拉满整屏、无文字）。`lyrics_pregen._render_hint_png` 把文字截断到 `HINT_MAX_TEXT_W=680px`（加「…」，PNG 宽 ≤700px），旧缓存尺寸不符自动重画；`netease_lyrics.luau` 的 `draw_hints` 兜底限制条宽不超屏；轮盘打开时提示块位置改为镜像插件 `radio_hud.hpp` 的 controls 面板几何（`ctl_px=max(12,round(0.02*sh))`、`em=1.24*ctl_px`、9 行 → `panel_top = 0.955*sh - panel_h`），不再写死 0.528*sh（1580x990 下压住面板）。
- **提示块改为「正在播放 + 下一首」并避开控制面板**（2026-12-20 16:05）：`lyrics_pregen` 新增 `render_now_png`（`lyrics/now_<sid>.png`，1434 张）+ `netease_now_png.luau` 映射；`netease_lyrics.luau` 的 `draw_hints`：轮盘关闭时换歌后 4 秒显示「正在播放：…」+「下一首：…」两条（位置仍在原卡片下方）；按住左键打开轮盘时改为画在控制面板上方（`top = 0.528*sh - block_h`）常显，不再和面板叠在一起；`radio.ini` `now_playing=0` 关闭插件自带 NOW PLAYING 卡片避免重复；`install_mod.GENERATED_REL` + 仓库占位 + `make_clean_pkg` 占位校验加 `netease_now_png.luau`。
- **「下一首」提示 + 下一首队列**（2026-12-20 15:10）：`netease_lyrics.luau` 每次换歌随机排一首下一首（≠当前/≠上一首排的），写 `vise.storage` 的 `next_request`（`.data/netease_lyrics.json`）；`lyrics_pregen.py` 预生成 `lyrics/next_<sid>.png`（「下一首：歌名 - 歌手」，46px 白字黑描边）和映射模块 `scripts/lib/netease_next_png.luau`（文件名→{路径,宽}）；`netease_lyrics.luau` 的 overlay 在 Now Playing 卡片下方画提示条（x=0.0165sw，y=0.695sh 下方，高 0.036sh，深色底 + PNG，4 秒淡出）。插件补丁 15 钩子 B 扩展：FLAG 路径（play_request）不变；否则当 `order_pos == cur_pos+1`（正常下一首/自动播完，不含上一首/重播/换台）时读 `.data/netease_lyrics.json` 的 `next_request` 并优先播它 → 提示=实际下一首，仍是随机播放。`radio.ini` `now_playing=2`（每首新歌都弹卡片，和提示一致）；`panel._lyrics_info` 统计歌词图片时排除 `next_*`；`install_mod.GENERATED_REL` 加 `netease_next_png.luau` + 仓库占位；`make_clean_pkg` 校验新占位。
- **歌词库改为「索引 + 分片」按需加载**（2026-12-20 14:30）：单个 2.3MB 的 `netease_lyrics_library.luau` 在 VISE 里 `require` 失败（日志 `[netease-lyrics] library missing`，`vise.ini` 调到 4MB 也无效）。`lyrics_pregen.write_library` 改写 `scripts/lib/netease_lyrics_index.luau`（89KB：索引 `key -> shard*1000+idx` + 元数据 + 头部统计）+ `netease_lyrics_sNN.luau`（每片 120 首、~100-113KB，`lines` 压成字符串 `"t,row,w;..."`）；`netease_lyrics.luau` 启动只 require 索引，`lookup()` 按 `code//1000` 懒加载分片并解析当前歌的 `lines`；旧单文件库保留兜底（预生成时删除旧文件）。`panel._lyrics_info` 改读索引头 + 汇总分片字节；`install_mod.GENERATED_REL` 加索引/中文字体 + 分片前缀规则。
- **歌单页中文字形回退图集**（2026-12-20 14:30）：VISE 游戏字体图集与 `vise.ui.load_font`（源码确认 `AddFontFromMemoryTTF` 未传 CJK ranges）都只有拉丁字形。`sync_radio.write_cjk_atlas(st)` 按歌池 title/artists + UI 用字生成 `scripts/lib/netease_cjk_atlas.png`（2040×2040，40px 格，1458 字，~0.8MB）+ `netease_cjk_font.luau`（glyph 表，47KB，charset hash 缓存）；`ui_kit_draw.luau` 在字体缺字形时回退到该图集（`advance` 返回全角宽度、`draw_codes` 用 CJK 图集 key/hash 画 piece，`Draw.begin_frame` 懒加载贴图）；歌单页 `cjk_ok` 为真时显示中文歌名，否则退回拼音 `d`。
- **歌单页分页（修 on_tick 被停 / 歌单再也打不开）**（2026-12-20 14:30）：1436 行一次性交给 ui_kit page，`ui_kit_page.draw` 每帧 O(n) 统计 + 数百 glyph 超出 VISE 的 120000 步执行预算 → `Luau tick failed ... on_tick handler stopped`，之后按 START 不再响应。`netease_playlist.luau` 改为每页 10 行（PAGE_SIZE）：每来源 tab 独立页码，十字键左/右（键盘 ←/→）翻页（`pad_just_pressed`/`just_pressed`，打开歌单时按住左键开轮盘那一下不会立刻翻页），LB/RB 切 tab 后自动重建该 tab 当前页 rows 与标题「歌单（N 首） x/y 页」；hints 加 播放/上一页/下一页/切换来源。
- **歌单页中文乱码（字体无 CJK）+ 歌单库加拼音显示名**（2026-12-20 01:05）：ui_kit/游戏字体图集没有中文字形，中文全显示 `?`。`netease_playlist.luau` UI 文案全改 ASCII（Playlist (N songs) / All·Netease·QQ·Kugou·Local / Playing / Empty）；`sync_radio.write_playlist_lib` 新增 `d` 字段 = `_ascii_display(title - artists)`（pypinyin 中文转拼音，英文保留），luau `row_text` 优先用 `d`；库已重生成（1436 行带 d）；`panel.PIP_PKGS` 加 pypinyin。
- **概览 / 歌词页统计实时刷新 + 歌词池分母修正**（2026-12-20）：`panel.py` 新增轻量 `GET /api/overview`（只回计数：`pool`（含 `sources` 各音源数量）、`lyrics`、`job`，不拉 1436 首完整列表）；`inet` 的 `_lyrics_info().pool` 改成数 `music` 目录真实音频数（原来读歌词库头部的「歌曲 N 首」快照，加歌后仍显示 46/46 假象）；前端 `loadOverview()` 改走 `/api/overview`，`renderOverview()` 用 `OV.pool/OV.lyrics/OV.sources/OV.job`；新增 1.5 秒定时器：概览页调 `loadOverview()`、设置→歌词页调 `loadLyricsInfo()`（任务运行中也刷新）；「有歌词」副标题在任务运行时显示「正在处理中…」。
- **START 打开歌单改为「电台在播才响应」+ 控制面板加按键提示**（2026-12-20）：`netease_playlist.luau` 不再 `UI.open_with(pad=START)` 全局监听，改 on_tick 手动检测：仅 `station_hash==0xF60CF1EA && wheel_open()`（按住 DPAD_LEFT / LEFT 打开电台轮盘；hash 0.2s 缓存）时响应 `pad_just_pressed("START")` / `just_pressed("F7")` 开关歌单（`UI.toggle_open`），电台没开时 START 仍是游戏暂停菜单；电台在播或歌单开着时每帧对两个 pause hash（0x1F0E4E75 / 0x5F9E1F8E）× 输入组 0/1/2 调 `PAD::DISABLE_CONTROL_ACTION` 屏蔽暂停菜单。轮盘「网易云电台控制」面板：借用 shuffle 行显示「打开歌单 Menu」（`pad_shuffle=START`、MAPPING "Toggle shuffle"→「打开歌单」），借用 toggle 行显示「长按调整歌词 View」（`pad_toggle=BACK`、MAPPING "Toggle Custom Radio"→「长按调整歌词」），新增补丁 16（VA 0x63d30 `je 0x63d79` 74→EB 跳过 toggle 响应块，按 BACK 不会切 Custom 开关）；「显示歌词」行文案被换掉但 Y / INSERT 开关歌词不变。
- **歌词调整模式加门控与自动退出**（2026-12-20）：`netease_lyrics.luau`——长按 BACK 0.8s 进入调整模式前要求 `state.on_custom && wheel_open()`（按住十字键左 / 左方向键打开电台轮盘）；进入后可松开左键继续调；电台切走/关闭时调整模式自动退出；调整中 `vise.input.pad_axis("LX"/"LY")` 幅度 ≥0.45 累计 3 秒（≤0.20 清零）自动退出；B 退出保留。

### 修复

- **歌单翻页误切歌台修复**（2026-12-20 16:35）：`netease_playlist.luau` 歌单打开时调用 `block_radio()` 对 7 个电台轮盘/切台控制 hash（`INPUT_VEH_RADIO_WHEEL 0x4915AC0A`、`INPUT_RADIO_WHEEL_LR/UD`、`INPUT_VEH_NEXT/PREV_RADIO`、`NEXT/PREV_RADIO_TRACK`）× 输入组 0/1/2 调 `PAD::DISABLE_CONTROL_ACTION`（ui_kit 的 BLOCK 只禁了 NEXT/PREV_RADIO，没禁轮盘本身）；十字键左右只翻页不再把游戏电台轮盘打开/切台。
- **下一首提示错位修复（cave B 早退 + pick_next 截断键）**（2026-12-20 16:05）：① 钩子 B 在选歌循环体 `open_file` 成功后会再次被循环回跳（0x8fe33 `jb 0x8fb34`）触发，此时 `order_pos==cur_pos+1` 仍成立 → 又读 next_request 把 `order_pos` 改回 → 下一次切歌错位/重播。cave B v3 开头加早退：`[r12+0xD0]`（= 原 `[rsp+0x70]`，src 指针）!= 0 直接 L_done（asi sha f987e1de0372）。② `pick_next` 的 `cur_idx` 用 `state.key`（被 `song_max_chars=24` 截断，如 `Little Mix / Charlie Put... - Oops`）跟歌单库完整名比对失败 → 找不到当前歌，可能把当前歌排成下一首；加 `cut24()` 双形态比对 + `[netease-lyrics] next -> <fn>` 日志。
- **切不了歌 + 点歌不生效修复（cave A 漏掉 4 条原指令）**（2026-12-20 15:40）：15:10 版 `genA.py` 重新生成 cave A（修栈布局）时把钩子 A 处被覆盖的 4 条原指令弄丢了（`mov eax,[rcx]; mov [rbp-0x44],eax; movsxd rcx,[rdx]; mov [rbp-0x74],ecx`）→ worker 的 `gen`（station_gen_ 基线）与 `st`（station_）两个局部变量从未写入，`gen != src_gen` 判定与 `track_cmd_` 处理全乱：按 B/X 切不了歌，`lock inc station_gen_` 也不触发 reselect → 点歌也不生效。cave A v5 开头补回这 4 条（再跑 shellcode，出口 `mov ecx,[rbp-0x74]; jmp 0x8d916` 不变），asi sha 1d64c3995fa7。
- **点歌不换歌真正修复（补丁 15 钩子 A 栈布局）**（2026-12-20 15:10）：钩子 A shellcode 把路径缓冲放在 `rsp` 起始，100 字节的 `...\netease_playlist.json` 被 `[rsp+0x20]`（CreateFileW 第 5 参=3）覆盖 → `CreateFileW` 永远失败、`play_request` 从未生效（上一轮只修了出口 ecx）。重排栈：0x00..0x3f 参数区 / 0x40 路径(520B) / 0x260 文件内容(1023B) / 0x660 宽串(256B) / 0x760 读字节数 / 0x768 句柄。asi sha 见末尾。
- **点歌不换歌修复（补丁 15 钩子 A 出口）**（2026-12-20 14:30）：cave A 的 L_done 原来用 `movsxd rcx,[rdx]` 恢复 `st`，但 `rdx` 在 shellcode 里已被 `mov rdx,rsp` / `xor edx,edx` 改掉 → `ecx` 变垃圾，worker 的 `is_spotify(st)` 判定出错。改为 `mov ecx, dword ptr [rbp-0x74]`（入口重做 `movsxd rcx,[rdx]; mov [rbp-0x74],ecx` 时已存下 `st`），再 `jmp 0x18008d916`。asi sha f13a6f1d46f4。
- **点歌不换歌修复（钩子 A 位置错误）**（2026-12-20 01:05）：原 hook A 在 VA 0x8d8f4（worker 每轮开头 `nst_ != 0` 判断），在 worker 读取 `station_gen_` 基线（VA 0x8d90b `mov eax,[rcx]; mov [rbp-0x44],eax`）**之前**就 `lock inc [r15+0x310]`，基线直接读到新值 → 不触发 reselect、钩子 B 永不执行。现 hook A 改到 VA 0x8d90b（11 字节 `8b01 8945bc 48630a 894d8c` 改 E9+6NOP → caveA）：先原样重做 4 条基线读取指令，再跑 shellcode（读 `scripts\.data\netease_playlist.json` 的 `play_request` → PENDING/FLAG → inc station_gen_），出口 `movsxd rcx,[rdx]; jmp 0x8d916`（恢复 ecx=track_cmd_ 供 `test ecx,ecx`）。hook B（0x8fb34）不变。asi sha 04fe92518683。
- **歌词库超大导致加载风险**（2026-12-20 01:05）：1436 首预生成完成（2,306,315 B ≈ 2.2 MB），超过 runner `vise.ini [luau] max_source_bytes=2097152`；已把本机 VODKA/vise.ini 调到 `4194304`（4 MB），游戏重启用新库。
- **歌词预生成并发崩溃修复**（2026-12-20）：自动同步起的和面板手动点的两路 `lyrics_pregen.py` 并发抢同一个 `*.png.tmp` → `PermissionError [WinError 32]` 整进程崩、库留在旧的 46 首。修复：`_acquire_lock()` 系统临时目录文件锁（同刻只跑一个，后来的直接退出）、所有临时文件带 PID（`.tmp.<pid>`）、`_replace_retry()` 对 PermissionError/WinError 5/32/33 重试 12 秒、缓存/库/PNG 三处落盘都走它；`sync_radio._run_lyrics_pregen` 超时 1800→7200 秒。
- **歌单脚本语法错修复**（2026-12-20）：`netease_playlist.luau` 第 20 行 `{ local = "本地" }` 把 Lua 保留字 `local` 当表键 → `Expected identifier when parsing expression, got 'local'`，整个脚本从未加载成功、热重载被拒（歌单打不开的真正根因）；改成 `["local"] = "本地"`。

## v2.0 · 2026-12-19

次版本（新功能）：**多音源**（网易云 / QQ 音乐 / 酷狗音乐，三家都能扫码登录）+ **本地面板**（根目录 11 个 bat 收成唯一入口 `网易云电台.bat`，所有操作收进一个网页）。

### 新功能

- **游戏内歌单页（手柄 START ≡ / 键盘 F7）+ 点歌播放**（2026-12-19 20:10，20:45 更新）：新增 `mod/scripts/netease_playlist.luau`（ui_kit `UI.page` 页面：顶部按来源分 tab 全部/网易云/QQ/酷狗/本地，每行 `UI.action`「歌名 - 歌手」，**按 A 播放**；空池提示）+ `mod/scripts/lib/netease_playlist.luau` 占位；数据由 `sync_radio.write_playlist_lib(st)` 在 `save_state()` 写盘后自动生成（`{t,a,s,f}`，f=文件名；同步/删歌/清空都走它；`install_mod.GENERATED_REL` 加条目，重装不覆盖）；`UI.open_with(page, { key="F7", pad={"START"} })`，按住 START 时每帧 `DISABLE_CONTROL_ACTION` 屏蔽 `INPUT_FRONTEND_PAUSE` 避免同时弹暂停菜单；（`UI.register` 已撤：不再注册 Mods 页，也不再绑 F10 / 长按 LB + RB，避免游戏里切物品时误弹 Mods 页/中文显示成 ??）。
- **点歌播放（插件补丁 15，双钩子 shellcode）**（2026-12-19 20:45）：`localize_custom_radio.py` 补丁 15——钩子 A @ VA 0x18008d8f4（worker 主循环 count()==0 前，每轮必过、限频 400ms）读 `<runner>\scripts\.data\netease_playlist.json` 的 `"play_request":"<文件名>"`（UTF-8→宽字符）→ 与 .data 的 LAST 比较 → 新请求存 PENDING/FLAG=1 + `lock inc station_gen_`（this+0x310）；钩子 B @ VA 0x18008fb34（local music 选歌循环头，12B 改 E9+7NOP）FLAG=1 时在 files_（this+0x140，路径以 `\<PENDING>` 结尾）里找索引 i → order（[rbp-0x40]）里找 order[k]==i → order_pos（[rbp-0x50]）=k → 顺序取该文件播放。cave 复用已 ret 的 `pause_row::install` 函数体（0x7aad8 起 713B 含后缀宽串）和 `fm::hud::triggers` 实例化 1 函数体（0x9fe98 起 238B）；可写数据 .data 尾部空白 PENDING@0x1f1a00 / LAST@0x1f1b00 / TICK@0x1f1c00 / FLAG@0x1f1c08；IAT GetTickCount64/GetModuleFileNameW/CreateFileW/ReadFile/CloseHandle/MultiByteToWideChar。歌单页点播时写 `play_request` + `vise.timer.after(1500)` 清空（下次点同一首还能触发）。
- **手柄歌词调整模式（长按 BACK 0.8s）**（2026-12-19 20:10）：`netease_lyrics.luau` 新增调整模式——长按 BACK（View 键）0.8 秒进入/退出，模式中 DPAD 上下左右移动歌词（bottom/right）、LT 缩小 / RT 放大字号（`cfg.step` 自动持久化）、B 退出；模式中屏蔽游戏控制（`ADJUST_BLOCK`，照抄 ui_kit_game 的 BLOCK 去掉 move 保留驾驶）并弹 `vise.gameui.notice` 提示；进入时歌词关着自动打开；模式中 Y 开关歌词与轮盘 RT/LT 偏移微调被禁用（`not state.adjust_on`）。
- **快捷操作改为全局条（标题栏下方，所有页面共用）**（2026-12-19 02:57）：用户问「快捷操作要不要直接整合到最上面的标题栏处」→ 对比 4 个方案后选「标题栏下方全局条」。`#quickbar` 从概览页 `.page-col` 挪到 `</header>` 之后、`.body` 之前，外面套 `.quickbar-wrap{flex:none;padding:0 14px 8px;z-index:35}`；保留文字胶囊 / 自定义（最多 6 个）/ 下拉添加，`.app` 是 flex 列 → `.body` 自动让出高度（约 66px），歌曲池 / 任务输出的 `pool-lock` / `jobs-lock` 高度自适应；`go()` 不再在切页时退出编辑态 / 重渲染快捷条（全局常驻）；概览页删掉原来的快捷操作块。1280 / 1024 截图正常，5 个页面都显示，下拉在歌曲池页也能正常展开（z-index 35 > body，dropdown 80）。
- **切换账号后旧歌单标黄标记**（2026-12-19 02:51）：用户反馈「切换了别的账号后，以前存进去的歌单会显示不出来，需要标记一下」——之前选过的歌单 ID 在当前账号的歌单列表里找不到时，原来只显示成灰色「手动」ID（还默认勾选）。现在这些行整行浅黄底 + 名字标黄 + 徽标「其他账号」（`.kind.warn`）+ 右侧「当前账号无」提示（不给「看歌」按钮），hover 有说明；状态行追加黄色提示「另有 N 个之前选的歌单当前账号找不到（已标黄）」；`renderPlaylistRows` 用 `PL._stale` 计数，`plRowHtml` 的 `r.stale` 分支渲染；弹窗与设置页「歌单来源」共用，同时生效。
- **歌曲池列表工具条重排**（2026-12-19 02:45）：用户反馈「这边排列好乱」——「歌曲列表」卡片顶部三行改成明确分组：`.pool-head`（标题 + 同步提示 左 / 列表·网格 + 重新读取 右）、`.pool-tools`（搜索框 `flex:1 1 170px` + 来源筛选 `.seg`）、`.selbar`（全选 + 已选数 + `.selbar-btns` 按钮组，窄窗口换行时两个按钮一起走不拆散）；`.seg` 改 `flex-wrap:nowrap`、按钮 `white-space:nowrap`（分段不再被挤成两行）；`.pool-tools .seg` 超宽可横向滚动。512px 窄窗口与 1280px 宽窗口截图均整齐。
- **「重新读取」加反馈**（2026-12-19 02:45）：`reloadPoolSongs()` 点击时按钮变「读取中…」并禁用，完成后恢复并 toast「已重新读取：歌曲池共 N 首」（失败提示错误）；title 精简为「重新扫描 music 文件夹（手动拖歌进来后点一下）」。它重新调 `/api/pool_songs`（重读 state + 扫磁盘，手动往 music 拖歌后能立刻看到）；同步进行中每 ~3 秒自动刷新、完成自动刷新，所以同步时不需要点。
- **清空歌曲池不再跳任务输出页**（2026-12-19 02:45）：`wipePool()` 改 `job("wipe", null, {stay: true})`，留在歌曲池页；歌曲列表旁同步提示按任务名显示 —— 同步类显示「正在同步歌曲（已加入 N 首，完成后自动刷新）…」，其它显示「正在执行：清空歌曲池（完成后自动刷新）…」；完成后 `pollJob` 自动 `refresh()` + `loadPoolSongs()` 刷新成空池状态。
- **精简面板冗余文案**（2026-12-19 02:47）：去掉「（不同步、不补歌）」「（本地文件一并删除）」「不会同步歌单、也不会自动补歌」等重复解释 —— 工具页 tiles / 说明、banner、音质提示、清空歌曲池说明、歌单来源说明与挑歌规则、弹窗说明、歌词页说明、帮助弹窗、确认弹窗、操作记录（`已删除 N 首：…`）、任务步骤（`拉起 VODKA 启动器` / `把所选歌单的歌加入歌曲池（超上限自动扩容）`）、空池提示、任务输出页说明；只保留关键信息。
- **删除概览「管理音源 →」跳转**（2026-12-19 02:48）：概览「当前音源」卡片里的 `.link-btn` 已删（需要管理音源可从顶部音源胶囊或左侧「设置 › 账号与音源」进入）。
- **保存歌单后留在歌曲池页等待同步**（2026-12-19 02:37）：`job(action, params, opts)` 支持 `{stay: true}` 不跳任务输出页；`savePlaylists()` 改 `job("sync-all", null, {stay: true})`（其它任务仍照旧跳任务输出）；歌曲列表标题旁新增同步中提示 `.sync-hint` / `#pool-sync-hint`（蓝点脉冲 +「正在同步歌曲（已加入 N 首，完成后自动刷新）…」，`updateJobUI()` 里按 `j.running` 显隐）；`pollJob` 在运行中且停留在歌曲池页时每 5 次轮询（约 3 秒）自动 `loadPoolSongs()` 刷新列表，完成时 `refresh()` + `loadPoolSongs()` 刷新，右下角状态胶囊照常提示完成 / 失败。
- **空歌曲池引导 + 快捷按钮**（2026-12-19 02:35）：歌曲池为空时显示标题「歌曲池是空的」+ 说明「先点「歌单来源」勾选歌单并保存（会自动把所选歌单里的歌全部加入），或者把歌直接拖进 music 文件夹（会自动登记播放）」+ 两个按钮：「去歌单来源」（`openPlModal()` 弹窗）/「打开 music 文件夹」（`openDir('music')`）；`.pool-empty` 居中样式，网格排版下 `grid-column:1/-1` 占满整行。
- **歌单来源「保存」= 全部加入歌曲池 + 超上限自动扩容**（2026-12-19 02:28）：用户要求「选择歌单点保存后，自动把所有歌曲加入歌曲池，若超过当前最大池子时需要自动扩容」。`sync_radio.py` 新增 `--all`：`plan_all_expand(pool_target, tracks, all_ids, seen)` 算出 fresh（没进池、没被 seen 拉黑）与需要总量，超过上限自动扩容到刚好装下（只增不减；写 `.radio_prefs.json` + `config.json`），`want = len(fresh)` 全部尝试下载；`--all` 时不走「满员提前跳过」、不把 seen 里的歌清回来、不提示「池子没填满」；`test_sources.py` 补 `test_plan_all_expand`。面板 `_build_job("sync-all")` → `sync_radio.py --all --yes`，`savePlaylists()` 保存成功后关弹窗并 `job("sync-all")`。
- **去掉「手动添加歌单 ID」**（2026-12-19 02:26）：弹窗和设置页的「手动添加歌单 ID」整块删掉（含说明文字、`addManual()`、`plEls().manual`、`#pl-manual` / `#plm-manual`）；弹窗底部提示改成「勾选歌单，点保存后自动把所选歌单的歌全部加入歌曲池，超过上限自动扩容」；`sync_radio.py` 歌单不够的提示语去掉「手动添加歌单 ID」说法；`test_sources` 无影响。
- **歌单搜索 + 全站模糊搜索**（2026-12-19 02:27）：歌单来源弹窗与设置页顶部加搜索框（`#plm-search` / `#pl-search`，`.pl-search`），`applyPlFilter(pfx)` 只隐藏不删 DOM（勾选 / 看歌展开状态不丢，无结果提示「没有匹配「…」的歌单」）；新增共用 `fuzzyScore(text, query)` / `fuzzyMatch`：忽略大小写与常见标点、空格分词每词都要命中（顺序随意）、词内跳字（子序列「周伦」→「周杰伦」）、3 字以上含中文时允许乱序全字命中（「周杰伦晴天」→「晴天 - 周杰伦」）；接入全局搜索（按分数排序取前 7）、歌曲池搜索（命中按分数排序）、歌单搜索；`lyrics_pregen.py` 的 `--refetch` 关键词也换成同一套 `_fuzzy_hit`。
- **「更多操作」只留清空歌曲池**（2026-12-19 02:31）：用户要求「只留一个清空歌曲池的功能即可」——删掉歌曲池上限输入行（`#pool-n` / 「保存上限」按钮 / `resizePool()` / 渲染回填），折叠标题改「更多操作（清空歌曲池）」；空歌曲池提示删掉「（想按歌单批量下载，可在命令行运行 tools\sync_radio.py）」半句；相关文案里的「改上限」改成「保存歌单」；后端 `/api/settings` 的 `pool_tracks` 保存能力保留（界面不再暴露）。
- **面板 UI 偏好改存服务端（跨重启 / 换端口记住）**（2026-12-19 02:25）：用户反馈「快捷操作每次打开都会被更新掉，没有记录历史」。根因：面板每次启动绑随机端口，浏览器 localStorage 按 origin（含端口）隔离，换端口就空。现在存 `%APPDATA%\NetEaseRadio\panel_ui.json`（与 accounts.json 同目录，`UI_LOCK` + 原子写）：`quickActions`（≤6）/ `theme` / `poolView` / `noask`；`load_ui()` / `save_ui(patch)`（校验：quickActions ≤6、theme dark/light、poolView grid/list、noask ≤50 项）；GET `/` 把 `ui_json_for_html()` 注入 `const UI0 = __UI_JSON__`（首屏即生效、不闪）；`/api/state` 带 `ui`；POST `/api/ui` 局部更新（非法参数 400、无 token 403）；前端 `saveUi(patch)`，`qaSave` / `setPoolView` / `toggleTheme` / `cfClose` 不再用 localStorage，改从 `UI0` 初始化并写服务端（主题、列表排版、「下次不再提示」一起修好）。
- **任务输出绿点改成未读提示**（2026-12-19 02:26）：用户反馈「这个绿点不会消失」。根因：`updateJobUI` 里 `#nav-job-dot` / `#job-dot` 只要有过任务就永远亮绿 / 红点。现在：导航 `#nav-job-dot` 只在「运行中（蓝点脉冲，且不在任务输出页）」或「完成 / 失败且未看过（绿 / 红点）」显示；进入任务输出页（`go('jobs')` / 点右下角胶囊）即 `markJobSeen()` 记 `JOB_SEEN_ID`（同步 sessionStorage `nr.jobSeen`，刷新不重现），同一次结果不再亮；卡片 `#job-dot` 只在运行中显示，完成 / 失败由副标题文字说明，不再留永远不灭的绿点。
- **彻底移除自动补歌 / 自动同步**（2026-12-19 02:16）：`tools/start_game.py` 不再后台 `Popen(sync_radio.py --quiet)`，只拉起 VODKA 启动器（删掉 `CREATE_NO_WINDOW`）；面板 `_build_job("launch")` 改「启动游戏（VODKA）」单步 `start_game.py`（不同步、不补歌）；`_build_job("first-install")` 删掉「同步歌单 + 预生成歌词」步骤（只剩 pip 依赖 → 部署 Mod → 音量条配置）；`NEED_DEPS` 去掉 `launch` / `resize`；工具页 tile / 说明、banner、空歌曲池提示、帮助、歌单来源 / 歌词页文案、`sync_radio.py` 里的面板提示语全部同步（要按歌单下歌走命令行 `python tools\sync_radio.py`）。
- **改上限只保存数字，不同步**（2026-12-19 02:18）：`_save_settings()` 新增 `pool_tracks`（校验 1~5000，写 `.radio_prefs.json` + `config.json` 的 `game_radio.pool_tracks`，`oplog` 记「歌曲池上限 → N 首」）；`/api/settings` 支持 `pool_tracks`；面板删掉 `resize` 任务动作；「更多操作」按钮「改上限并同步」→「保存上限」，`resizePool()` 改直接 `POST /api/settings`（不再弹缩池确认、不删歌、不启动任务、不联网），toast「歌曲池上限已设为 N 首」；说明改「只改这个数字：不同步、不补歌、也不会删歌」。
- **歌曲池「歌单来源」改为当前页弹窗**（2026-12-19 02:20）：歌曲池主行按钮 `onclick` 由 `go('settings','playlists')` 改为 `openPlModal()`；新增 `#pl-modal`（`.modal .plbox`，宽 `min(580px,94vw)`、高 ≤88vh、居中，列表 `max-height:44vh` 可滚）；歌单渲染函数改成按容器前缀复用（设置页 `pl` / 弹窗 `plm`）：`plEls / plRowHtml / renderPlaylistRows / loadPlaylists / togglePlSongs / renderPlSongs / renderManualOnly / addManual / savePlaylists` 全部带 `pfx`，`看歌` 的 `data-key` / `#pls-*` id 带前缀避免两处冲突；弹窗里可勾选 / 看歌 / 手动加 ID / 保存（保存后关闭），Esc / 点遮罩 / 取消关闭；设置页「歌单来源」原样保留。
- **概览「快捷操作」可自定义**（2026-12-19）：默认 3 个 —— 歌单来源（跳 设置 › 歌单来源）/ 启动游戏 / 打开 music 文件夹；右边「自定义」进入编辑态（每个胶囊右上角红色减号可移除，末尾虚线「＋ 添加」下拉从 12 个动作里选：歌曲池 / 任务输出 / 歌词 / 账号与音源 / 工具 / 一键安装 / 更新 / 日志与文件夹 / 切换深色浅色 / 关于…）；**最多 6 个**（满了「添加」变「最多 6 个」禁用）；选择存 `localStorage nr.quickActions`；胶囊 `max-width:210px` + 文字 `nowrap/ellipsis`，不会超框；切到别的页面自动退出编辑态。
- **去掉所有页面的「同步歌单（补满）」按钮**（2026-12-19）：概览 hero 右上圆按钮、概览快捷条、歌曲池主行三处全删；歌曲池主行最左补了「歌单来源」按钮（后改为当前页弹窗，不跳页）。**面板不再提供任何同步 / 自动补歌入口**（见下条）。
- **去掉 removed-music 设定，删歌 / 清空直接删本地文件**（2026-12-19）：单曲删除、批量删除（原「批量移走」，改名「批量删除」）、清空歌曲池、缩池 / 换血都直接从 `music` 删除音频文件（不可恢复）；删掉 `--restore` / `--restore-latest` / `--keep-trays`、`wipe_removed` / `removed_stats` / `prune_trays` / `_restore_from_manifest` 与 `/api/removed/wipe`；UI 里「清空 removed-music」「打开 removed-music」「removed-music 目录」等行全部去掉（更多操作只剩 改上限 / 清空歌曲池），帮助 / 确认弹窗 / 关于 / 日志弹窗 / 概览文案同步改写；`test_sources.py` 改为 `test_wipe_pool` + 校验不再建 removed-music 目录。
- **右下角任务状态提示**（2026-12-19）：`.jobpill` 胶囊 —— 任务开始「● 任务输出 <名> · 运行中」（蓝点脉冲，4s 淡出）、结束「● 任务输出 <名> · 完成」（绿，5s）/「· 失败（退出码 N）」（红，9s），**自动淡入淡出不用手关**；点一下跳到「任务输出」页；结束提示取代原来的底部居中 toast（不重复提示）；面板重开时若有任务在跑也会提示并续轮询。
- **歌曲池默认网格排版**（2026-12-19）：`POOL_VIEW` 默认 `"grid"`（3 列卡片）；`localStorage nr.poolView` 里存过 `list` 的仍按用户选择。
- **歌曲池上限扩到 500 首**（2026-12-19）：`mod/vise.ini` 的 `[luau]` 加 `max_source_bytes = 2097152`（VISE 默认 256KB 只够约 120~160 首歌词库，2MB 够 500 首）；`lyrics_pregen.max_source_bytes(root)` 改为读 runner 的 vise.ini 判定警告阈值；本机 `.radio_prefs.json` 的 `pool_tracks` 已设为 500 并同步补满。
- **多音源（全局单选一个音源，默认网易云）**：`tools/nr/sources/`（`base.py` 统一接口 + `netease.py` / `qq.py` / `kugou.py`）；`tools/nr/accounts.py` 统一存登录态到 `%APPDATA%\NetEaseRadio\accounts.json`（三家各存各的、换包/重装不丢、切换音源不用重登）。
  - 网易云：复用 PC 客户端 cookie 的降级仍在，也可面板扫码（`qr_unikey` / `qr_poll`）。
  - QQ 音乐：扫码换 `musickey`；酷狗音乐：扫码拿 `token`。
  - 状态 key 带前缀：网易云纯数字、QQ `qq:<songmid>`、酷狗 `kg:<hash>`。
  - **VIP / 付费歌跳过并明确提示**（日志汇总「跳过原因：VIP 3 / 无版权 1 …」），不做跨平台找源。
  - 错误按 `SourceError.kind` 分类：**只有 `PERMANENT_KINDS`（vip / nocopyright / notfound）才写 `seen`**；登录失效 / 风控 / 限流 / 网络是临时错误，重跑会重试。
  - `sync_radio.py` 新参数：`--provider P`（切换并记住）、`--login [P]`（扫码登录，不带值 = 当前音源）、`--wipe`（清空歌曲池：移到 `removed-music`，可 `--restore` 找回；`--wipe --yes` 非交互）。`--pool 0` 修正为走 `resolve_pool` 夹到 1。
- **本地面板 `tools/panel.py`**（本地 `http.server` 绑 `127.0.0.1` 随机端口提供内联页面；默认用 pywebview（系统自带 WebView2）开**无边框独立窗口 + 右下角托盘**：关窗收进托盘、托盘右键退出、顶栏可拖动 / 双击最大化、右下角可拖拽改大小、`/api/show` 唤起已开窗口；缺 WebView2 自动回退浏览器。界面全面对齐 Foundation Sunshine（Material 3 Expressive，三页架构见下）；单实例：双击两次直接唤起原窗口）：
  - **三页架构**（2026-12-19 全面重做，对齐 Foundation Sunshine 的三种页面设计）：
    - **概览**（Dashboard）：大号「歌曲池」hero 卡（已入库 / 上限 / 有歌词 / 同步按钮）+ 当前音源（粉）+ 有歌词 + 占用空间 + 来源分布（蓝，堆叠条）+ 快捷操作胶囊条（2026-12-19 前面加「⚡ 快捷操作」标签，按钮精简为：同步歌单（补满）/ 启动游戏 / 打开 music 文件夹）+ 最近动态（上次任务 / removed-music / music 目录）+ 「补完歌不用退游戏」贴士卡 + 底部 4 个快捷入口 tiles（歌单来源 / 歌词 / 工具 / 帮助弹窗）。
    - **工具页精简（2026-12-19）**：「只部署 Mod 到 VODKA」「生成 PC 音量条配置」「修复 Python 依赖」三个入口合并进「一键安装 / 更新」（缺啥补啥：缺依赖才装、Mod 只复制新增/有变化的文件、歌曲池满了同步直接跳过不联网、`radio.ini` 没改过不重写音量条配置；日志里会显示「更新 N 个文件，跳过 M 个」「已是最新」「跳过同步」等）。工具页现在只有 一键安装 / 更新 + 启动游戏 两个按钮。
- **歌曲列表排版切换**（2026-12-19）：卡片右上新增「列表 / 网格」分段开关——**默认网格**（3 列紧凑卡片，窄屏 2 列，一屏可看约 15 首）；列表 = 单行带封面；选择记在 `localStorage nr.poolView`。原来的「▾ 收起 / ▸ 展开」按钮已删除（列表不再折叠）。
- **歌曲池**：主行只留「同步歌单（补满）」+ 音质分段（同一行；卡片 padding 收紧，窄屏 <1120px 隐藏音质提示保持单行，折叠间距缩小）；「更多操作」折叠里只留改上限 / 清空歌曲池 / 清空 removed-music（**换一批 / 预览（不下载）/ 找回最近一批 / 找回全部 四个功能已整体下线**）+ 歌曲列表（「说明：各按钮做什么」折叠已去掉）；**任务输出收成全局唯一**（2026-12-19：先做成右下角悬浮胶囊 + 抽屉，随后改成**左侧导航里的独立页面「任务输出」**（`#tab-jobs`，hash `#jobs`，右下角胶囊 / 抽屉已删），所有页面共用这一份输出；启动任务自动跳到任务输出页，导航项上的小圆点运行中蓝色闪烁、完成绿色、失败红色；日志**按内容分色**——步骤（蓝粗）/ 成功（绿）/ 提示（黄）/ 失败与报错（红）/ 跳过与分隔线（灰）/ 时间戳弱化，卡片右上角有颜色图例；**接口报错、脚本异常也会记进任务输出**（`[异常] …` 红底高亮，同样内容 10 秒内不重复记）；**面板直接操作也记**（2026-12-19：删歌 / 批量删除、改音质、保存歌单来源、切换音源、登录成功、退出登录 → 带时间戳的绿色 `[操作] …` 行，后端 `OPLOG` 保留最近 300 条，`/api/job` 带 `ops` 返回））。（2026-12-19 去掉顶部 6 个统计卡一行——数量/占用/来源分布等看「概览」即可。）
    - **歌曲列表多选 + 批量移走**（2026-12-19）：整行可点（或勾复选框）选中，顶部选择条显示「全选 / 已选 N 首 / 批量移走（N）/ 取消选择」；全选只作用于当前搜索 + 来源筛选后的列表；每行不再单独放删除按钮；批量移走走新接口 `/api/pool/delete_batch`（一次读写状态，仍移到 removed-music，不硬删）。
    - **设置**（Hub 页：左侧二级导航卡 + 右侧设置卡）：**账号与音源**（选音源 / 扫码登录 / 退出登录 + 说明分组）、**歌单来源**（勾选歌单 / 看歌 / 手动填歌单 ID / 挑歌规则）、**歌词**（统计 / 预生成 / 全部重抓 / 重抓指定）、**工具**（一键安装 / 更新 + 启动游戏 两个 tiles + 说明；原来的「文件夹与日志」卡片已移除，改到关于页弹窗）。
    - **关于**（2026-12-19，参考 Sunshine 的「帮助与关于」）：入口有两个 —— 左侧导航列表「关于」+ 左下角 ⓘ 图标（月亮 / 退出旁边，对齐 Sunshine 的底部图标栏；进入时两处都高亮）；顶部 3 个彩色入口 tiles（帮助与说明 / 日志与文件夹 / 打开 music 文件夹）+「环境信息」分组行（版本、当前音源与登录账号、VODKA 启动器目录、music 目录 + 数量/占用、removed-music 目录、Python 版本 + 依赖是否齐全）；工具页原来的「环境」卡片移到这里。**「日志与文件夹」tile 点击直接弹出小窗**（`#logs-modal`，和「帮助与说明」同款 `.box.hbox` 样式：打开即载入日志，可切 `sync_radio.log` / `lyrics_pregen.log`、刷新日志、打开 music / removed-music 文件夹，「知道了」/ Esc / 点遮罩关闭；`#logs` hash 可直达）。
    - **深色模式**：默认跟随系统 `prefers-color-scheme`（浅色淡紫蓝极光 + 深色深紫蓝两套 token）；左下角「刷新」按钮已换成 **深色/浅色切换**（月亮/太阳图标，点一下切换并记住选择 `localStorage nr.theme`，未手动选过时仍跟随系统）；窗口默认 1280×800（最小 1024×680）。
    - **顶栏音源 chip 可点开切换**（2026-12-19）：点「酷狗音乐 ▾」弹出三家音源列表（带登录状态 + 当前项对勾），点一下直接切换音源；底部「管理账号 / 扫码登录 →」跳到设置 › 账号与音源；旁边账号 chip 点击也直接进账号设置。
    - **动效**（对齐 foundation-ui）：spring 曲线、页面进入 scale .985→1（210ms）、section 逐个上升 + 淡入（412ms，延迟 28ms 步进）、卡片 pop（scale .94→1）、按钮 / 导航按下胶囊圆角形变、分段选中 pop、弹窗 pop-in、toast 滑入；`prefers-reduced-motion` 降级。
  - 安全：只监听本机；所有 POST 要带页面内嵌的 `X-NR-Token`；动作白名单 + 参数校验；`subprocess` 传 argv 列表不拼 shell。
  - 缺依赖（requests / mutagen / cryptography / PIL）时，动作前自动补装（腾讯云 → 清华源），`qrcode` 加入 `PIP_PKGS`。
- **面板看歌 + 单曲删除**：
  - 歌单来源页每行右侧 `▸` 可展开看歌单里具体有哪些歌（歌名 / 歌手，懒加载 + 同页缓存 120 秒，`GET /api/playlist_songs?pid=` 支持 `fav` / `daily` / 歌单 id，最多显示 500 首）。
  - 歌曲池页新增「歌曲列表」卡片（`GET /api/pool_songs`）：已入库歌曲按加入时间从新到旧，可搜索、按来源音源筛选（全部 / 网易云 / QQ 音乐 / 酷狗 / 自己加的），显示歌名 / 歌手 / 来源徽标 / 文件大小。
  - 每首可单独「删除」（`POST /api/pool/delete` → `sync_radio.remove_tracks()`：文件移到 `removed-music/tray-*` + 写 `_retired.json`、从 state 移除并记进 `seen`（之后同步补歌不会再抽回来），可「找回最近一批」原样找回；后台任务运行中拒绝删除）。`sync_radio.py` 新增 `--remove KEY[,KEY]`（非交互要 `--yes`，`--dry-run` 只预览）。
  - 音源层新增 `Source.playlist_songs(pid)`：QQ 用 `CgiGetDiss` 的 songlist 一次拿全（name/singer/mid）；网易云批量 `/api/v3/song/detail` 预取（60 首/批）；酷狗从歌单行直接取 `filename` / `songname` / `singername`（不逐首查详情）。
  - 歌曲池「操作」卡片新增「清空 removed-music」：彻底删除已移走 / 删掉的全部 `tray-*` 批次（不可找回，释放磁盘空间；实测 2.1GB）—— `sync_radio.wipe_removed()`（只删 `tray-*` 目录、其它文件不动）+ `POST /api/removed/wipe`（JOB 运行中拒绝）；`test_wipe_removed`。
  - 面板里所有原生 `confirm()` 二次确认（删歌 / 清空歌曲池 / 改小上限 / 换一批 / 找回全部 / 退出登录 / 退出面板）统一改成页面内弹窗 `#confirm-modal`（`confirmDialog()` Promise，居中 360px 小卡片，去掉原生对话框标题「127.0.0.1:端口 显示」）；删歌弹窗带「下次不再提示」勾选（localStorage `nr.confirmDeleteNoAsk`）。歌单「看歌」按钮改为胶囊按钮（`▸ 看歌` / `▸ 收起`）；歌曲列表卡片加折叠按钮（记住上次选择）。
- **改名「GTA6云电台」**（多音源后不再只叫网易云）：面板标题 / 窗口标题 / 托盘提示 / 控制台标题 / 文档标题，以及游戏内电台轮盘显示的站名（`radio.ini` 的 `station_name`）都改为 `GTA6云电台`。脚本判断「是不是这个台」用的 `F60CF1EA` 是插件固定标签（不是站名哈希），不用改；入口 bat 文件名 `网易云电台.bat` 与 `%APPDATA%\NetEaseRadio` 路径保持不变。
- **根目录入口 `GTA6云电台.exe`（无控制台启动器）**：PyInstaller 单文件 windowed（`tools/launcher.py` → `tools/build_exe.py` 重打，约 7MB）：找 Python（`py -3` → PATH → 注册表 → 常见目录；没有就弹提示后静默跑 `find_python.bat /auto`）→ 用 `pythonw` 启动 `tools/panel.py`；**不再出现黑色控制台窗口，关窗只收进托盘**（`网易云电台.bat` 保留为备用入口，也改成 `pythonw + start` 启动后 bat 自己退出）。`panel.py` 增加无控制台模式下的兜底：启动异常写 `tools/panel_error.log` 并弹窗；`PIP_PKGS` 增加 `pywebview` / `pystray`（首次启动自动装）。图标统一为 `tools/panel.ico`（蓝紫音符，`build_exe.py` 生成）：exe 图标、面板窗口 / 任务栏图标（`webview.start(icon=...)` → WinForms `Form.Icon` + `SetCurrentProcessExplicitAppUserModelID("GTA6Radio.Panel")`，不设的话 Win11 会把窗口按 `pythonw.exe` 归组、任务栏按钮显示 Python 图标）、托盘图标共用。`make_clean_pkg.py` 正向断言根 exe 恰 1 个且 ≥3MB（`launcher.py` / `build_exe.py` 列入开发脚本排除）。
- **根目录只留 1 个入口 bat `网易云电台.bat`**：删除原来 01~10 + 一键安装 共 11 个根 bat、`tools/ensure_deps.bat`、`tools/make_bat_09.py`；面板里每个按钮都能对应到原来的 bat（README_必读.txt 有对照表）。
- **歌词三家兜底**：`lyrics_pregen.py` 网易云查不到时依次用 QQ 音乐、酷狗音乐公开接口（不用登录）；`_artists_text()` 兼容网易云 `[{"name"}]` 与统一接口的 `"A / B"` 字符串。
- **`install_mod.py` 迁移 provider**：升级时把 `provider` 在 runner 的 `.radio_prefs.json` 与 `config.json` 间对齐（prefs 为真源）。

### 修复

- **快捷操作胶囊文字底部被截断**（2026-12-19 03:03）：`.qbtn > span` 为了省略号设了 `overflow:hidden`，但 `line-height:1`（13px 内容盒）比中文字形实际高度小，字的底部笔画被裁掉。现在 span 加 `line-height:1.5;padding:1px 0`（胶囊高 40px 仍居中），1280 与 150% 缩放下截图确认「歌单来源 / 启动游戏 / 打开 music 文件夹」完整显示。
- **歌单来源保存后不同步（`--all` 被 seen 拦住）**（2026-12-19 02:41）：用户删掉 13 首方大同后再点「歌单来源 → 保存」没有歌加入 —— `--all` 的 `fresh` 沿用了普通同步的 `not in seen`，而下载过 / 删掉的歌都在 `seen` 里 → `可加的新歌 0 首`。现在 `--all` 的 `fresh = [i for i in all_ids if i not in tracks]`（不看 seen：之前删掉 / 跳过没版权的都重新尝试，能下的重新进池、VIP 再次跳过）；`plan_all_expand()` 同步改成不看 seen；`test_sources.py` 断言更新；面板设置页文案同步改「再点保存会重新尝试加入」。实测 `--all --dry-run` 列出 13 首、通过面板触发 `sync-all` 下载 13 首 + 歌词完成（池 13/999，118.3 MB）。
- **改上限误触发同步下载（已回滚）**（2026-12-19 02:16）：用户把上限改成 999 点「改上限并同步」→ 后台 `sync_radio.py --pool 999 --yes` 立刻开始补 505 首（已下 148 首时被叫停，PID 3932 已杀）；按 `ts >= 02:16:00` 回滚这 148 首（删文件 + 删 `tracks` + 删 `seen` 787→639）、删残留 `.part`，复核 state 494 = 磁盘 494（state/磁盘零差异）；`.radio_prefs.json` 的 `pool_tracks` 保留用户填的 999。根因与修法见上面「改上限只保存数字，不同步」。
- **批量删除删一次后按钮一直灰着点不动**（2026-12-19）：`deletePoolSongs()` 请求前把 `#pool-selbtn` 置 `disabled=true`，成功后只清空选择、没复位 disabled（`updatePoolSelUi()` 只改文字/显隐）→ 再选歌时按钮是禁用态。现在 `updatePoolSelUi()` 里统一 `b.disabled = false`；连续两轮模拟删除验证正常。
- **QQ 音乐下载成 .ogg 游戏里播不了**（2026-12-19）：QQ 音源 `exhigh` 取流链首选 `O801`（ogg 192k），而游戏内 GTA6 Custom Radio 解码不了 ogg（`radio.log` 里全是 `skipped unreadable file ...ogg`），6 首 QQ 歌放进 music 却怎么都听不到。现在 `nr/sources/qq.py` 的 `PREFIX_CHAIN` 去掉 ogg，只取 flac / mp3 / m4a（`media_mid` 取不到 mp3/m4a 时自动退回 songmid 再取）；`sync_radio.repair_bad_format_tracks()` 在同步时把池里遗留的 `.ogg` 自动重下成 mp3/m4a 并替换文件 + state（实测 6/6 修复）；`test_sources.py` 断言 QQ 前缀链不含 ogg。
- **歌曲池概况虚报 / 不补歌**：state 里文件已不在的记录（幽灵记录）从不清理 → 面板显示 100/100 而磁盘只有 30 首、占用空间只算到 1 首（11.3MB），且 `want = pool_target - len(tracks)` 算成 0 永不补歌。现在 `sync_radio.py` 新增 `prune_missing_tracks()` 做状态与磁盘对账（主流程、`--summary`、`panel._pool_info` 同口径，占用空间按磁盘实际音频算）；`test_sources.py` 加 `test_state_reconcile`。
- **QQ 歌单来源页重复行**：面板硬编码插了一行「我喜欢的音乐（收藏，无数量）」，而 QQ 后端返回的「我喜欢」（`dir_id=201`）本来就被识别成 fav 歌单 → 同屏出现「我喜欢的音乐」+「我喜欢 46 首」两条。现在后端返回 fav 歌单时直接用它（名称 / 数量取后端的），勾选值仍是 `fav`；别名兼容之前存过真实歌单 id 的选择。
- **顶栏搜索框图标与文字重叠**：全局 `input[type=text]` 规则写在 `.tb-search input` 之后且特异性相同，把搜索框的 `padding:0 52px 0 36px` 覆盖成 `8px 12px` → 放大镜压在 placeholder 上、右侧也不给 `Ctrl K` 留位。改为 `.tb-search input[type=text]`（更高特异性）+ 右 padding 62px。
- **日志/提示改成玩家看得懂的话**：同步结束「歌曲池没填满」不再教人改 `tools\config.json` 的 `game_radio.playlists` / `["fav","daily","all_mine"]` / `--pool N`，改成「面板「歌单来源」多勾几个歌单 / 手动添加歌单 ID / 把上限改小」；各处「可 --restore 找回」→「可在面板「歌曲池」找回」；未登录提示去掉「命令行 sync_radio.py --login」；「写入 runner 设置失败」「runner 下 .radio_prefs.json」→「保存设置失败」「存在 VODKA 启动器目录里」；`install_mod` / `start_game` / `lyrics_pregen` / `panel` 里的 `runner`、`config.json`、`--no-lyrics`、`%APPDATA%\...` 等一并改写（`ENTRY_BAT` 常量删掉，统一写 `GTA6云电台.exe`）。
- **跳过日志带上歌名**：同步时「跳过 qq:0025sS233F4dM6（需要 VIP / 付费…）」看不出是哪首 → 现在写 `歌名 - 歌手 [id]`（`_skip_label` / `_skip_song_name`，`song_meta` 命中缓存不增加请求；取不到名字退回只写 id）；`test_sources.py` 加 `test_skip_label`。
- **歌词页数字口径**：「歌词缓存 134 首」是 `lyrics_cache.json` 的历史累计（含已删掉的歌），和当前歌曲池 35 首对不上 → 改为按歌词库头部的「歌曲 N 首（有歌词 M 首）」显示「当前歌曲池 / 有歌词」；缓存数降为小字说明「历史累计，不用管」。
- **歌曲池概况太占地方**：6 个统计卡从 3 列 × 2 行改成 6 列一行、字号/内边距缩小（`#pool-stats`；窄屏仍 3 列 × 2 行）。
- **酷狗音乐登录后仍被判「未登录 / 登录失效」（同步失败 + 歌单读不到）**——三处协议细节：
  ① `fetch_account` 的 `/v3/get_my_info` 的 `p` 字段要用 **raw RSA**（无填充、明文左对齐、hex 小写，参考 `cryptoRSAEncrypt`），之前误用了云歌单的 PKCS#1 v1.5 + 大写 → 一直 20006，扫码完立刻判失效（昵称退化成「酷狗用户 xxx」）。新增 `_rsa_raw_hex()`；
  ② `/v7/get_all_list`（我的歌单）和 `/v4/get_list_all_file_v3`（歌单歌曲）是**普通 android 签名请求**（`x-router: cloudlist.service.kugou.com`），不是 AES+RSA 云协议 —— 之前走 `_cloud_post` 返回 20006；云接口触发 SSA（20028）时 `playlist_info` / `playlist_songs` 自动退回公开接口（`global_collection_id`，实测「我喜欢」可读），`_row_preview` 兼容公开行 `name="歌手 - 歌名"` + `singerinfo`；
  ③ 取流 `/v5/url` 改为 `/tracker/v5/url`（参考 `song_url_auth.js`：补全参数 + `key` 在 `signature` 之前算，signature 含 key）；`_parse` 把「status 非 0 但 error_code=0」当业务状态（如 status=2 = 需要 VIP）而不是接口错误；下载改用不带 Cookie 的 `requests.get`（酷狗 CDN 收到带 token/userid 的 Cookie 会 502 Bad Gateway）。
- **歌曲池页重排**：原「概况」「歌曲列表」「操作」「任务输出」四张卡 → 合并「操作」进顶部「歌曲池」卡（标题 + 6 统计一行 + 5 个主操作按钮 + 音质一行）；「改上限 / 清空歌曲池 / 清空 removed-music」收进 `<details>`「更多操作」，「各按钮做什么」收进 `<details>`「说明」，默认收起；下面依次是「歌曲列表」「任务输出」。操作按钮不再被长列表埋到最底下。

### 内部 / 清理

- `check_repo.py` 版本号六处：`tools/install_mod.py`、`tools/make_release.py`、`网易云电台.bat`、`tools/panel.py`、`README_必读.txt`、`AI安装指令.md`。
- `make_clean_pkg.py`：正向断言「根 bat 恰 1 个且是 `网易云电台.bat`」+ 必需文件加 `tools/panel.py`；排除表加 `test_sources.py`；`ensure_deps.bat` / `make_bat_09.py` 不再断言。
- 新增 `tools/test_sources.py`（离线单测：keys / errors / qq / kugou / provider / accounts / pool_resolution / lyrics_parse），`check_repo.py` 第 6 项自动跑。后续补充 `test_state_reconcile`（状态对账）与 `test_remove_tracks`（单曲删除：移文件 / 清单 / seen / 越界路径拒绝）。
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

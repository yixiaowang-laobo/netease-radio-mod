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
- 目录约定：`<repo>` = 本仓库（例 `K:\gta6\NetEaseRadio`）；`<runner>` = 含 `vodka.exe` 的目录（例 `D:\VODKA`）。
- **源 vs 产物**：`<repo>\mod\` 是源；`<runner>\plugins\`、`<runner>\scripts\` 是 `tools\install_mod.py` 部署出来的产物。

## 1. 十条铁律（违反会出事故）

1. **⛔ commit 不许临时指定作者名。** 直接 `git commit -m "..."`，什么都不加。
   禁止 `git -c user.name=... -c user.email=... commit`、`GIT_AUTHOR_NAME`/`GIT_COMMITTER_*` 环境变量、`--author="..."`、临时 `git config user.name`。
   提交身份只由 `git config`（仓库级/全局）决定。用 `@local` 之类假邮箱会让 GitHub 认不出作者、头像变绿色默认方块、贡献图不计数。
   > 本仓库历史上已因此产生两种假身份：`haidou <haidou@local>`（8 个提交）、`wangwenbo <wangwenbo@local>`（3 个提交）。`-c` 不落盘，事后查 `.gitconfig` 完全看不到，极难排查。
   > 用户要换署名时，只在当次照做，且必须用**已在 GitHub 账号验证过的真实邮箱**。
2. **⛔ 本地改完别自己 PR / 别推 main。** 改动只留在工作区或本地分支，等用户验证完并**明确说「进行PR」或「提交」**才走推送流程。
   - 「提交」= 「进行PR」= 授权执行完整推送流程（commit + push + 开 PR），**不是「只 commit 不 push」**。
   - 没说这两个词 → 停在「本地已改、已自测」，主动汇报改了什么、怎么验证。
3. **绝不入库**：`tools/config.json`（含本机网易云 cookie）、`tools/sync_state.json`、`tools/runner_paths.json`、`tools/*.log`、`__pycache__/`、`music/` 歌池、`*.part`。已在 `.gitignore`，**不要 `git add -f`**。
4. **不直接改 `<runner>` 里的产物**。要改就改 `<repo>\mod\...` 的源，然后 `python tools\install_mod.py --yes` 重新部署。
5. **改 `.asi` 必须走生成流程**：改 `tools/localize_custom_radio.py` → `python tools\localize_custom_radio.py --build`（从 `.asi.orig` 重建）→ 提交脚本 + 生成物。禁止用十六进制编辑器直接改 `.asi`。
6. **不要改换行**：`.gitattributes` 是 `* -text`（保留原始字节），改了换行 `SHA256SUMS.txt` 全部对不上。仓库文件有增删改后必须 `python tools\make_sums.py` 重算。
7. **改 bat 注意编码**：中文 bat 必须 **GBK + `chcp 936` + `set PYTHONIOENCODING=gbk:replace`**；用 UTF-8 + `chcp 65001` 会让 cmd 把中文 echo 当命令执行。11 个根目录 bat（再加 `tools/` 下 `find_python.bat` / `ensure_deps.bat` 共 13 个）已统一，写入工具默认给 LF，**事后要转 CRLF**。
   > **⚠ 用 Python 脚本生成 bat 的致命陷阱（2026-12-17 踩过）**：三引号字符串里的 `\f`、`\t`、`\n`、`\b` 会被转义成控制字符。
   > 实例：`tools\find_python.bat` 的 `\f` 变成 0x0C 换页符，`05-预生成歌词.bat` 直接跑不起来、双击必失败。
   > **做法**：反斜杠一律用 `bytes([0x5c])` 或 `chr(92)` 拼；写完必须扫控制字符（0x00-0x1F 排除 0x09/0x0A/0x0D）确认为空。
8. **测试同步别指向真实 runner 的歌池**：新 clone 的 `sync_state.json` 是空的，`sync_radio.py` 认不出已有歌曲会重下一批（同名加 `(1781)` 后缀）。要测就在隔离临时目录造假 runner。
9. **不要碰 GitHub 登录态**：Edge cookie 是 App-Bound `v20` 加密，离线解不开。用仓库配好的 SSH / GCM。不要复制 Edge profile、不要开 `--remote-debugging-port`（会把 cookie 库清空，已踩过）。
10. **中文绝对路径禁止从 bash 传给 Python**：`python -c "...r'K:\全部产物归档\...'"` 会因 argv 编码丢失而静默写到 `K:\k\全部产物归档\...`（多一层目录且不报错）。Python 里直接写原始字符串，生成后 `os.path.isfile()` 回查。

### 发布包规则（给玩家的纯净版，2026-12-17 起长期有效）

- **给玩家的发布包不带任何开发文档。** `tools/make_release.py` 的 `EXCLUDE_FILES`（`AGENTS.md`、`docs/AGENTS.md`、`docs/AI协作指南.md`、`docs/工作流.md`、`docs/踩坑记录.md`、`docs/CONTRIBUTING.md`、`docs/README.md`、`docs/CHANGELOG.md`）+ `EXCLUDE_PREFIXES`（`.github/`）+ `is_release_file(rel)` 过滤；**不要**用裸 `git ls-files` 全量打包。
- **保留**：`README_必读.txt`、`AI安装指令.md`、`docs/*.png`（示意图）、`mod/docs/*`、`mod/licenses/*`、`SHA256SUMS.txt`、`mod/`、`tools/`、全部 bat。
- **新增开发文档必须同步加进 `EXCLUDE_FILES`**；玩家文档（`README_必读.txt` / `AI安装指令.md`）不要引用被排除的文件。
- **版本号用三段 `vX.Y.Z`**（用户 2026-12-18 要求）：新功能 / 大改动升次版本（v1.5 → v1.6），**补丁 / 修 bug / 小更新只升第三位**（v1.5 → v1.5.1）；改完版本号六处一起改（`tools/install_mod.py`、`tools/make_release.py`、`01-安装Mod.bat`、`一键安装.bat`、`README_必读.txt`、`AI安装指令.md`），`check_repo.py` 会校验；CHANGELOG 按版本加条目。
- 打包后必须校验：zip 条目 = 过滤后 `git ls-files`（缺/多 0）、`testzip` OK、包内哈希对 `SHA256SUMS` 0 失败（**包内 `SHA256SUMS.txt` 由 `make_release.py` 按发布包实际文件重写，不拷仓库那份**）、隐私/生成物残留 0、开发文档残留 0；并解压到临时目录冒烟（`py` 语法、工具 `--help`、`install_mod.py --find`）。详见 `工作流.md` §7。

## 2. 判断"当前行为什么这样"之前的必读清单

改代码前先看这些文件的 docstring / 注释，里面写了大量"为什么不能那样做"的实测结论：

| 文件 | 关键约束 |
|---|---|
| `docs/踩坑记录.md` | **按日期倒序的真实问题 / 事故**（现象 → 根因 → 解决 → 教训）—— 新电脑 clone / pull 后**先通读一遍**；解决新问题后在顶部追加一条 |
| `tools/nr/api.py` | 元数据必须走批量 `POST /api/v3/song/detail`（60 首/批），逐首 GET 会被风控 405 |
| `tools/sync_radio.py` | 只有「不存在/下架/无版权/不可播放/VIP/试听」才拉黑；CDN 403 是可重试的；**歌曲池状态写 runner 下 `.radio_state.json`**（不写 `tools\`，否则换版本必丢、换血永久失效）；`--summary`/`--dry-run` 靠 `READ_ONLY` 收口到 `save_state()` 拦截，别在分支里各写判断 |
| `tools/nr/client_cookie.py` | 读 `%LOCALAPPDATA%\Netease\CloudMusic\webapp91x64\Cookies` |
| `tools/nr/discover.py` | runner 判定只认目录里有 `vodka.exe` |
| `tools/nr/upgrade.py` | 版本记录写在 **runner** 目录（`.mod_install.json`），不写包目录；`profiles/` 绝不能当残留删（VISE 运行时必需）；新增迁移只往 `MIGRATIONS` 追加，不动老逻辑 |
| `tools/make_release.py` | **发布包不带开发文档**：`EXCLUDE_FILES` / `EXCLUDE_PREFIXES` + `is_release_file()`；新增开发文档要同步加进排除表 |
| `tools/install_mod.py` | `_skip_generated` 只在**目标已存在**时才跳过，否则全新安装会永久缺文件（v1.3 升级没歌词就是这个 bug）；`install_to` **只增不删** |
| `mod/scripts/netease_lyrics.luau` | 歌词**不能**用 VISE 的 ImGui 画中文（无字形）→ 走 PIL 预渲染 PNG；**不要**定时调 `_FIND_ENTITY_RADIO_SONG_TEXT`（会让 HUD 收不起来）；**不要**用 `_TEXT_LABEL_TO_STRING`（传 hash 会崩） |
| `tools/lyrics_pregen.py` | 输出 `<runner>\scripts\lyrics\*.png` + `lib\netease_lyrics_library.luau`；仓库里那份只是占位，`install_mod.py` 的 `GENERATED_REL` 会跳过不覆盖 |
| `mod/plugins/gta6-custom-radio/radio.ini` | 大量游戏内行为参数，改之前先读 `AI协作指南.md` §6 |

## 3. 环境自检（接手第一件事）

```bat
cd /d <repo>
python -c "import sys;assert sys.version_info>=(3,8)"   :: 不要用 where python 判断（商店占位符会误判）
python tools\install_mod.py --find                       :: 看探测到的 runner
git status -sb                                           :: 看本地是否领先/落后
git log --oneline -5
```

- **Local deploy hook**：本机 `.git/hooks/` 下装了 `post-merge`/`post-rewrite`/`post-checkout` + `netease_deploy.py`（**不入库**，新机器没有）。作用：`git pull` 后自动部署到 runner，**只在 main 分支**生效。日志 `.git/hooks/netease-deploy.log`。临时跳过：`NETEASE_SKIP_DEPLOY=1 git pull`。
- 看别人的 PR 不用等合并：`git diff main...origin/pr/<N>`（`remote.origin.fetch` 已配好 PR 引用）。

## 4. 收工自检

**一条命令跑完全部客观检查**：

```bat
python tools\check_repo.py
```

它查 5 项：`SHA256SUMS.txt` 是否过期、所有 `.py` 能否编译、`.bat` 是否合规（GBK + CRLF + `chcp 936` + 无控制字符）、隐私文件是否误入库、版本号是否一致（六处，支持 `vX.Y.Z` 小版本号）。全过才输出「全部通过」。
> 本地和 CI 跑的是同一份脚本（`.github/workflows/ci.yml`）。**别在 yml 里另写一套检查逻辑** —— 两套必然漂移。
> `--fast` 跳过 `SHA256SUMS` 重算（只读，不改工作区）。

除此之外还要人工确认：

- `git status` 干净，没有未跟踪的敏感文件
- 改了 `mod/` 或 `tools/`：`python tools\install_mod.py --yes` 真跑过，游戏里验证过
- 改了 `.asi`：`--build` 重新生成过
- 要出玩家发布包：按 `工作流.md` §7 用 `make_release.py` 的过滤规则打包，确认「开发文档残留 0、缺/多 0、哈希 0 失败」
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

`.github/` 下：`workflows/ci.yml`（自动自检）、`pull_request_template.md`、`ISSUE_TEMPLATE/`、`dependabot.yml`。

**改文档时注意分工，不要重复写同一件事**：

| 内容 | 写在哪 |
|---|---|
| 硬规则、禁令、踩过的坑 | **本文件**（唯一来源） |
| 每天遇到的问题 / 事故 / 误判（现象 → 根因 → 解决 → 教训） | `踩坑记录.md`（按日期倒序，**解决后立刻在顶部追加**，格式见该文件开头） |
| 操作顺序（怎么装、怎么提 PR） | `CONTRIBUTING.md` |
| 玩家怎么用 | `README_必读.txt` |
| 为什么某段代码那样写 | 代码的 docstring / 注释 |

> 两处写同一件事必然漂移，最后没人知道该信哪个。新增内容前先想清楚它属于上面哪一栏。

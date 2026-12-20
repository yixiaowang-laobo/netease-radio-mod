# AGENTS.md — 入口（完整版在 `docs/AGENTS.md`）

本仓库是由 AI 协助开发的 **GTA6「网易云电台 Mod」**。

**这个文件是精简入口。** 完整规则（十条铁律、必读清单、环境自检、收工自检、文档索引）在
**[`docs/AGENTS.md`](docs/AGENTS.md) —— 动代码之前必须读它。**

> 为什么根目录还留这一份：**Codex CLI / Cursor / Claude Code 只在仓库根目录找 `AGENTS.md`**，
> 完整版放进 `docs/` 后它们就不认了。所以根目录留这个壳、正文在 `docs/`，两边都要能对上。

---

## 三条最要命的（先记住这三条）

**1. ⛔ commit 不许临时指定作者名。**
直接 `git commit -m "..."`，什么都不加。禁止 `git -c user.name=... -c user.email=... commit`、
`GIT_AUTHOR_NAME` / `GIT_COMMITTER_*` 环境变量、`--author="..."`、临时 `git config user.name`。
身份只由 `git config` 决定。用 `@local` 之类假邮箱会让 GitHub 认不出作者、头像变默认方块、贡献图不计数。
> 本仓库历史上已因此产生两种假身份：`haidou <haidou@local>`（8 个提交）、`wangwenbo <wangwenbo@local>`（3 个提交）。

**2. ⛔ 本地改完别自己 PR / 别推 main。**
改动只留在工作区或本地分支，等用户验证完并**明确说「进行PR」或「提交」**才推送。
没说这两个词 → 停在「本地已改、已自测」，主动汇报改了什么、怎么验证。

**3. ⛔ 以下文件绝不入库**（已在 `.gitignore`，**不要 `git add -f`**）：
`tools/config.json`（含本机网易云 cookie）、`tools/sync_state.json`、`tools/runner_paths.json`、
`tools/*.log`、`__pycache__/`、`music/` 歌池、`*.part`；以及 runner 侧的 `.radio_state.json` / `.radio_prefs.json`（不进仓库）。

**另外：根目录入口 `GTA6云电台.exe` 和备用 `网易云电台.bat` 不要移动。** bat 用 `%~dp0`（自身所在目录）拼 `tools\` 路径、exe 按自身所在目录找 `tools\panel.py`，移进子目录都会失效。（v2.0 起原来的 01~10 + 一键安装 共 11 个 bat 已收进 `tools/panel.py` 本地面板，根目录只留 exe + 备用 bat；exe 源码 `tools/launcher.py`，用 `python tools/build_exe.py` 重打，产物入库。）

**两种发布包，别混**（详见 `docs/工作流.md` §7）：
- **外发给玩家的「纯净版」= `python tools\make_clean_pkg.py`**（只留玩家双击就能用的最小集：根入口 `GTA6云电台.exe` + 备用 `网易云电台.bat` + `README_必读.txt` + `AI安装指令.md` + `更新说明.txt` + `mod\` 运行文件 + `tools\` 运行脚本（含 `panel.py`）+ `docs\` 两张图 + 包内 `SHA256SUMS.txt`；排掉开发文档、开发脚本、`mod/sdk`、`mod/tools`、`mod/scripts/examples`、`mod/docs`、`mod/mods`、`.github`、`release-notes`、`.gitattributes/.gitignore`）。**排除规则以 `tools/nr/layout.py` 为唯一真源**（部署 `install_mod.py` 与打包共用同一份 `MOD_DEV_DIRS` / `REPO_DEV_PREFIXES` / `KEEP_FILES`），自检有正向断言：`mod/profiles/`、歌词库占位、`tools/panel.py`、根 exe 恰 1 个（`GTA6云电台.exe`）、根 bat 恰 1 个（`网易云电台.bat`）。
- **开发快照 = `python tools\make_release.py`**（完整仓库快照，只排 8 个开发文档 + `.github/`，给开发者/备份用，**不是外发包**）。
- 玩家文档（`README_必读.txt` / `AI安装指令.md`）引用的文件必须真在纯净版里；新增开发文档/开发脚本要同步加进 `make_clean_pkg.py` 的排除表。

---

## 接下来读什么

| 顺序 | 文件 | 内容 |
|---|---|---|
| 1 | [`docs/AGENTS.md`](docs/AGENTS.md) | **完整版硬规则**（十条铁律 + 必读清单 + 自检） |
| 2 | [`docs/踩坑记录.md`](docs/踩坑记录.md) | **每天遇到的问题**（现象 → 根因 → 解决 → 教训，按日期倒序；新电脑 clone / pull 后先通读） |
| 3 | [`docs/AI协作指南.md`](docs/AI协作指南.md) | 项目全貌、每个脚本的"为什么"、网络认证 |
| 4 | [`docs/工作流.md`](docs/工作流.md) | 双机同步、asi 补丁流程、发版、排错 |

收工前跑一条命令：`python tools\check_repo.py`（校验和 / 语法 / bat 编码 / 隐私文件 / 版本号一致性 / 回归测试 `tools/test_*.py`，共 6 项）。
**版本号**：三段 `vX.Y.Z`，补丁 / 修 bug / 小更新只升第三位（v1.5 → v1.5.1），新功能才升次版本；六个位置要一致（`tools/install_mod.py`、`tools/make_release.py`、`网易云电台.bat`、`tools/panel.py`、`README_必读.txt`、`AI安装指令.md`，见 `docs/CONTRIBUTING.md` §3）。**2026-12-20 起自动升版**：别手改六处，跑 `python tools\bump_version.py --auto`（或 `--bump minor|patch` / `--to 2.2`）；`make_clean_pkg.py` 打包前也会默认自动调用。**更新说明是给玩家看的，保持简洁**（只写玩家可感知变化 + 简短安装/升级说明，别写内部实现）。

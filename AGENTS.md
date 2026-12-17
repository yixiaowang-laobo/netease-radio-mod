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
`tools/*.log`、`__pycache__/`、`music/` 歌池、`*.part`。

**另外：根目录 10 个 `.bat` 不要移动。** 它们都用 `%~dp0`（自身所在目录）拼 `tools\` 路径，移进子目录会全部失效。

**给玩家的发布包（纯净版）不带开发文档**：打包走 `tools/make_release.py` 的 `is_release_file()`（`EXCLUDE_FILES` / `EXCLUDE_PREFIXES`），**新增开发文档要同步加进 `EXCLUDE_FILES`**，玩家文档不要引用被排除的文件（详见 `docs/工作流.md` §7）。

---

## 接下来读什么

| 顺序 | 文件 | 内容 |
|---|---|---|
| 1 | [`docs/AGENTS.md`](docs/AGENTS.md) | **完整版硬规则**（十条铁律 + 必读清单 + 自检） |
| 2 | [`docs/踩坑记录.md`](docs/踩坑记录.md) | **每天遇到的问题**（现象 → 根因 → 解决 → 教训，按日期倒序；新电脑 clone / pull 后先通读） |
| 3 | [`docs/AI协作指南.md`](docs/AI协作指南.md) | 项目全貌、每个脚本的"为什么"、网络认证 |
| 4 | [`docs/工作流.md`](docs/工作流.md) | 双机同步、asi 补丁流程、发版、排错 |

收工前跑一条命令：`python tools\check_repo.py`（校验和 / 语法 / bat 编码 / 隐私文件 / 版本号一致性）。
**版本号**：三段 `vX.Y.Z`，补丁 / 修 bug / 小更新只升第三位（v1.5 → v1.5.1），新功能才升次版本；六个位置要一致（见 `docs/CONTRIBUTING.md` §3）。

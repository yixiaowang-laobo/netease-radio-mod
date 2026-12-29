# 参与开发

> **本文件只讲「从 clone 到开 PR」的操作顺序。**
> 所有硬性规则（提交身份、不许擅自推送、不入库清单、编码换行、每个脚本"为什么不能那样做"）
> **统一在 [`AGENTS.md`](AGENTS.md)（完整版）里**，不在这里重复 —— 两处写同一件事，必然会漂移，最后没人知道该信哪个。
>
> 一句话版本：**读完 `AGENTS.md` 再动手。** 用 AI 的话，第一句对它说：
> 「读一下仓库根目录的 `AGENTS.md`（精简入口），再读 `docs/AGENTS.md` 完整版，按里面的规则接手这个项目。」

---

## 0. 这是给谁看的

- **玩家**：不用看这里。去读 [`README_必读.txt`](../README_必读.txt)。
- **想改代码的人**：往下看。
- **AI 客户端（Claude Code / Cursor / Codex 等）**：根目录 `AGENTS.md`（精简入口）会被自动读取，完整版在 `docs/AGENTS.md`；本文件是给人看的操作稿。

## 1. 本机依赖

| 需要 | 版本 | 备注 |
|---|---|---|
| Python | 3.8+ | `python -c "import sys;assert sys.version_info>=(3,8)"` 判断，**别用 `where python`**（微软商店占位符会误判） |
| Git | 任意近期版 | |
| GTA6 | build 1.0.2.1 | 经 **VODKA** 兼容层在 Windows 跑 |
| 音源账号 | 网易云 / QQ 音乐 / 酷狗音乐 任选其一登录 | 网易云可复用本机 PC 客户端登录态；QQ / 酷狗扫码。不碰你的密码 |

Python 库（面板「设置 › 工具 → 一键安装 / 更新」或 `python tools\panel.py` 里的一键安装就是干这个的）：

```bat
python -m pip install requests mutagen cryptography pillow qrcode
```

## 2. 环境准备

```bat
git clone git@github.com:yixiaowang-laobo/netease-radio-mod.git
cd netease-radio-mod
python tools\install_mod.py --find      :: 看它探测到的 VODKA 目录对不对
```

> clone / pull 完**先通读 [`踩坑记录.md`](踩坑记录.md)**（每天遇到的问题：现象 → 根因 → 解决 → 教训，按日期倒序）。

`--find` 没找到就手动指：

```bat
python tools\install_mod.py --target "D:\你的VODKA目录" --yes
```

> **`<repo>` vs `<runner>`**：本仓库是**源**，VODKA 目录里的 `plugins\`、`scripts\` 是 `install_mod.py`
> 部署出来的**产物**。**永远改源、再重新部署**，不要直接改产物（`AGENTS.md` 铁律 4）。

## 3. 改完之后

```bat
:: 语法
python -m py_compile tools\*.py tools\nr\*.py

:: 重新部署到 VODKA（改过 mod\ 或 tools\ 必做）
python tools\install_mod.py --yes

:: 仓库有文件增删改 -> 必须重算校验和
python tools\make_sums.py

:: 看状态
git status -sb
```

**版本号规则：三段 `主.次.修订`（vX.Y.Z）**

- **升「次」**（v1.5 → v1.6，修订归 0）：新功能、大改动、玩家可感知的新行为
- **升「修订」**（v1.5 → v1.5.1 → v1.5.2）：补丁、修 bug、小更新、打包 / 文档小修（2026-12-18 用户要求：以后补丁/修 bug/小更新都用小版本号）
- 改内部脚本 / 文档但没有玩家可感知变化的，也归小版本（只加第三位），不升次版本

**六个地方要一致**（漏一处就会出「bat 标题写 v1.4、实际是 v1.5」这种事故，踩过；`check_repo.py` 会校验）：

1. `tools/install_mod.py` 的 `VERSION`
2. `tools/make_release.py` 的 `VERSION`
3. `网易云电台.bat` 的标题行（v2.0 起备用入口 bat；主入口是 `GTA6云电台.exe`）
4. `tools/panel.py` 的 `VERSION`
5. `README_必读.txt` 首行
6. `AI安装指令.md` 首行（及示例目录名 `网易云电台Mod_vX.Y[.Z]/`）

**自动升版（2026-12-20 起，用户要求「以后版本号要自动更新」）**：不再手改这六处，跑
`python tools\bump_version.py --auto`（或 `--bump minor|patch` / `--to 2.2`）——
自动改六处 + `docs/AI协作指南.md` / `docs/工作流.md` 的「当前版本」+ `release-notes/更新说明_vX.txt`
（改名 / 版本行 / 打包日期）+ `docs/CHANGELOG.md` 新节（列出上次升版后的提交）+ `release-notes/更新日志.txt` 新节占位 + 重算 `SHA256SUMS.txt`。
`tools\make_clean_pkg.py` 打包前**默认自动调用**：上次升版之后有新改动（git 提交或工作区改动）就升
（`feat` 提交升次版本，否则升修订号；没改动不动），`--no-bump` 关闭。

**更新说明（`release-notes/更新说明_vX.txt` → 包内 `更新说明.txt`）是给玩家看的**：保持简洁，
只写玩家能感知的变化 + 简短安装 / 升级说明；别贴内部实现细节（VA / 钩子 / 字段名 / 脚本内部流程）。

**完整更新日志（`release-notes/更新日志.txt` → 包内 `更新日志.txt`）也是给玩家看的**：按版本倒序
（最新在最上面）记录**从首个版本到当前版本**的全部更新要点，每版 2~6 条短句（每条尽量 1~2 句说清，重要提醒可稍长）、不写本机配置数字与内部实现细节（参数名 / 字段 / 钩子 / VA / 脚本流程）；完整细节放 `更新说明_v<版本>.txt`，开发记录放 `docs/CHANGELOG.md`；
**每次发版都要在顶部补上当前版本一节**（`bump_version.py` 升版会自动插占位节，补完再打包）；
`make_clean_pkg.py` 缺当前版本一节会直接报错（2026-12-20 用户要求「每次都要是完整的更新日志」）。

### 打玩家发布包（纯净版）的规则

**外发给玩家的「纯净版」用 `python tools\make_clean_pkg.py`**（不是 `make_release.py` —— 后者是完整仓库快照，只给开发者/备份）：

- **前缀全排**：`.github/`、`docs/`（只放行 `KEEP_FILES` = `docs/install-steps.png`、`docs/preview.png`）、`mod/docs/`、`mod/sdk/`、`mod/tools/`、`mod/scripts/examples/`、`mod/mods/`、`release-notes/`（更新说明源在仓库内，只以包内 `更新说明.txt` 出现）
- **前缀规则与部署共用一份**：`tools/nr/layout.py`（`MOD_DEV_DIRS` / `REPO_DEV_PREFIXES` / `KEEP_FILES`）；`make_clean_pkg.py` 与 `install_mod.py` 都从这里取
- **文件名全排**：开发文档（`AGENTS.md` / `CONTRIBUTING.md` / `CHANGELOG.md`）、`.gitattributes` / `.gitignore`、开发脚本（`check_repo.py` / `make_sums.py` / `make_release.py` / `make_clean_pkg.py` / `localize_custom_radio.py` / `diagnose_npc_voice.py` / `test_split_song_name.py` / `test_sources.py`）、仓库版 `SHA256SUMS.txt`（不拷，按纯净版实际文件重写）、`radio_pc_config.luau` 占位、隐私文件
- **扩展名 / 目录**：`.pyc/.pyo/.log/.part/.tmp`、`__pycache__/`、`music/`、`removed-music/`、`cache/`
- **绝不能排**：`mod/profiles/`（VISE 运行时必需）、`mod/scripts/lib/` 全部、歌词库占位 `netease_lyrics_library.luau`、根目录唯一入口 `网易云电台.bat`、`tools/panel.py`、`tools/` 运行脚本与 `tools/nr/*`
- **额外拼入**：`更新说明.txt`（优先取仓库内 `release-notes/更新说明_v<版本>.txt`，其次仓库根、归档）、`更新日志.txt`（仓库 `release-notes/更新日志.txt`，完整更新日志，必须含当前版本一节）、`SHA256SUMS.txt`（按纯净版实际文件重写）
- **新增开发文档或开发脚本必须同步加进 `make_clean_pkg.py` 的排除表**；玩家文档（`README_必读.txt` / `AI安装指令.md`）不要引用纯净版里没有的文件。
- 完整打包与校验步骤见 `工作流.md` §7；`make_clean_pkg.py` 的 docstring 也写了同样的规则（改规则时两处一起改）。

## 4. 提 PR

1. 从 `main` 开分支：`git checkout -b feat/xxx` 或 `fix/xxx`
2. 提交：`git commit -m "..."`（**什么都不加，别指定作者名** —— 见 `AGENTS.md` 铁律 1）
3. 推送：`git push -u origin feat/xxx`
4. 开 PR。**PR 描述会被模板自动填好**，照着勾完 checklist 再提交
5. 合并后删掉远程分支

> 提交信息格式不强制，但历史上有惯例，跟着写比较一致：
> `feat(lyrics): ...`、`fix(radio): ...`、`docs: ...`、`chore(release): ...`，
> 冒号后面直接写中文，一句话说清改了什么。

## 5. 项目结构速查

```
<repo>/
├─ AGENTS.md              ← 精简入口：3 条最要命的规则 + 指向 docs/AGENTS.md
├─ README_必读.txt         ← 给玩家的最短说明
├─ AI安装指令.md           ← 给 AI 执行的完整部署步骤（压缩包版也用它）
├─ GTA6云电台.exe          ← 根目录入口：无控制台启动器（tools/launcher.py 打包，tools/build_exe.py 重打）
├─ 网易云电台.bat          ← 备用入口 bat，必须留在根目录（靠 %~dp0 定位 tools\，用 pythonw 启 tools/panel.py）
├─ tools/panel.py         ← 本地面板（5 个页签，原来 01~10 + 一键安装 共 11 个 bat 都收进这里）
├─ SHA256SUMS.txt         ← 所有入库文件的校验和（make_sums.py 生成）
├─ .github/               ← CI、PR 模板、issue 表单、dependabot
├─ mod/                   ← 源：VISE 插件 + Luau 脚本 + 汉化产物
│   ├─ plugins/gta6-custom-radio/   （radio.ini 里全是游戏内行为参数，改前先读指南）
│   ├─ scripts/                     （*.luau；歌词 PNG 是生成物，不入库）
│   └─ tools/                       （vise-manage.py、luau 静态校验器）
├─ release-notes/         ← 各版本 更新说明_v<版本>.txt（打包时拷成包内 更新说明.txt）；更新日志.txt（打包成包内 更新日志.txt）
├─ tools/                 ← 安装器、同步、歌词生成、发版打包（make_clean_pkg 纯净版 / make_release 快照）、自检
│   └─ nr/                （多音源与共用模块：api / client_cookie / config / discover / upgrade / layout / prefs / song_name / accounts / sources/）
└─ docs/                  ← 开发文档都在这里
    ├─ AGENTS.md          ← ★ 完整版硬规则（十条铁律）
    ├─ README.md          ← GitHub 首页（GitHub 原生支持 docs/README.md）
    ├─ AI协作指南.md       ← 自包含接手说明
    ├─ 工作流.md           ← 双机同步、asi 流程、发版、踩坑
    ├─ CONTRIBUTING.md    ← 本文件
    ├─ CHANGELOG.md
    └─ *.png              ← 示意图
```

> **两个不能挪的东西：**
> 1. **根目录的 bat** —— 每个都用 `%~dp0`（自身所在目录）拼 `tools\` 路径，移进子目录会全部失效。
> 2. **根目录的 `AGENTS.md`** —— Codex / Cursor / Claude Code 只在仓库根找它。完整版在 `docs/AGENTS.md`，
>    根目录这份是精简壳，**改规则时两边都要同步**。

## 6. 哪些文件绝对不能提

已在 `.gitignore`，**不要 `git add -f` 绕过**：

| 文件 | 里面有什么 |
|---|---|
| `tools/config.json` | 本机配置 / 路径 |
| `%APPDATA%\NetEaseRadio\accounts.json` | 三家音源登录态（cookie / token），不在仓库里，贴日志前也要删 |
| `tools/sync_state.json` | 本机歌曲池状态 |
| `tools/runner_paths.json` | 本机路径 |
| `tools/*.log` | 运行日志 |
| `music/` | 歌池（1GB+，且是版权内容，不分发） |
| `__pycache__/` `*.pyc` | 垃圾 |

## 7. 不确定的事

- **"为什么这里要这么写"** → 先看对应文件的 **docstring / 注释**。项目里大量"不能那样做"的结论都写在代码顶上，`AGENTS.md` §2 有一张必读清单表。
- **"我这样改行不行"** → 开个 issue 或 draft PR 问，别闷头改完再提。
- **不碰的东西**：GitHub 登录态（Edge cookie 是 App-Bound `v20` 加密）、`.asi` 的十六进制直改、别人机器的 `runner_paths.json`。理由都在 `AGENTS.md`。

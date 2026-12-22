## 改了什么

<!-- 一两句话。改了哪些文件 / 哪个功能 -->

## 为什么

<!-- 修的什么 bug、踩的什么坑、依据是什么。有实测结论就贴关键几行 -->

## 自检（勾完再提）

- [ ] `python -m py_compile tools\*.py tools\nr\*.py` 通过
- [ ] 改了 `mod\` 或 `tools\`：`python tools\install_mod.py --yes` 跑过，游戏里验证过
- [ ] 改了 `.asi`：走 `python tools\localize_custom_radio.py --build` 从 `.asi.orig` 重建（**没有**直接拿十六进制编辑器改）
- [ ] 仓库有文件增删改：跑 `python tools\bump_version.py --auto` 或 `python tools\make_sums.py` 已重算 `SHA256SUMS.txt` 并一起提了（**不要**手改校验和）
- [ ] 改/加了 `.bat`：GBK + CRLF + `chcp 936` + `set PYTHONIOENCODING=gbk:replace`，双击能跑
- [ ] 改了玩家可见文案 / 提示：过 `tools/nr/humanerr.py` 说人话、不把英文异常原文甩给玩家
- [ ] 没有 `git add -f` 任何 `.gitignore` 里的文件（`config.json` / `sync_state.json` / `runner_paths.json` / `accounts.json` / `music/` / `*.log`）
- [ ] 提交身份来自 `git config`，**没有**临时 `-c user.name=` / `GIT_AUTHOR_NAME` / `--author`（见 `docs/AGENTS.md` 铁律 1）

## 版本号

<!-- 动了用户可见行为就填，否则删掉本节；2026-12-20 起用 bump_version.py 自动升版，别手改六处 -->

- [ ] 需要升版本：跑 `python tools\bump_version.py --auto`（自动同步 `tools/install_mod.py`、`tools/make_release.py`、`网易云电台.bat` 标题、`tools/panel.py`、`README_必读.txt` 首行、`AI安装指令.md` 六处 + 更新说明 / 更新日志 / CHANGELOG + 重算 `SHA256SUMS.txt`）
- 本次版本：`v2.__` → `v2.__`

## 关联

<!-- 关联 issue 就写 Closes #12；没有就删掉本节 -->

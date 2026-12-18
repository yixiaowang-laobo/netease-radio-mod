## 改了什么

<!-- 一两句话。改了哪些文件 / 哪个功能 -->

## 为什么

<!-- 修的什么 bug、踩的什么坑、依据是什么。有实测结论就贴关键几行 -->

## 自检（勾完再提）

- [ ] `python -m py_compile tools\*.py tools\nr\*.py` 通过
- [ ] 改了 `mod\` 或 `tools\`：`python tools\install_mod.py --yes` 跑过，游戏里验证过
- [ ] 改了 `.asi`：走 `python tools\localize_custom_radio.py --build` 从 `.asi.orig` 重建（**没有**直接拿十六进制编辑器改）
- [ ] 仓库有文件增删改：`python tools\make_sums.py` 已重算，`SHA256SUMS.txt` 一起提了
- [ ] 改/加了 `.bat`：GBK + CRLF + `chcp 936` + `set PYTHONIOENCODING=gbk:replace`，双击能跑
- [ ] 没有 `git add -f` 任何 `.gitignore` 里的文件（`config.json` / `sync_state.json` / `runner_paths.json` / `music/` / `*.log`）
- [ ] 提交身份来自 `git config`，**没有**临时 `-c user.name=` / `GIT_AUTHOR_NAME` / `--author`（见 `docs/AGENTS.md` 铁律 1）

## 版本号

<!-- 动了用户可见行为就填，否则删掉本节 -->

- [ ] 需要升版本（`tools/install_mod.py` 的 `VERSION`、`tools/make_release.py` 的 `VERSION`、`网易云电台.bat` 标题、`tools/panel.py` 的 `VERSION`、`README_必读.txt` 首行、`AI安装指令.md` 示例目录名，**六处要一致**）
- 本次版本：`v1.__` → `v1.__`

## 关联

<!-- 关联 issue 就写 Closes #12；没有就删掉本节 -->

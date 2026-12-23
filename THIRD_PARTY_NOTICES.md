# 第三方组件与许可说明

本项目（GTA6云电台 Mod）的原创代码与文档以根目录 [`LICENSE`](LICENSE)（**AGPL-3.0**）发布；该协议仅覆盖本项目原创部分，不改变下列第三方组件各自的许可。
仓库里同时包含下列第三方组件，它们各自遵循原有许可，**不在本项目 AGPL-3.0 许可覆盖范围内**（它们各自是 MIT / OFL 等宽松许可，可单独使用）。

| 组件 | 位置 | 来源 / 许可 | 说明 |
|---|---|---|---|
| **VISE 0.5.2** | `mod/vise_core.dll`、`mod/ViceHook.dll`、`mod/xinput1_4.dll`、`mod/plugins/vise-luau.asi`、`mod/plugins/vise-vfs.asi`、`mod/plugins/vise-menu.asi.off`、`mod/plugins/vise-mnk.asi.off`、`mod/profiles/`、`mod/sdk/`、`mod/docs/`、`mod/tools/` | MIT · © 2026 letilav0（许可全文：`mod/licenses/VISE.txt`） | 脚本 / 注入加载器 |
| **Luau** | 随 VISE 分发 | MIT · © 2019-2026 Roblox Corporation / © 1994-2019 Lua.org, PUC-Rio（`mod/licenses/Luau.txt`） | VISE 的脚本运行时 |
| **Barlow 字体** | `mod/plugins/gta6-custom-radio/fonts/` | SIL Open Font License 1.1 · © 2017 The Barlow Project Authors（`mod/plugins/gta6-custom-radio/fonts/barlow-OFL.txt`） | 插件字体 |
| **GTA6 Custom Radio 1.7.3** | `mod/plugins/gta6-custom-radio.asi`（汉化 + 补丁版）、`mod/plugins/gta6-custom-radio.asi.orig`（原版）、`mod/plugins/gta6-custom-radio/` 配置与资源 | 上游第三方插件（作者与发布页见插件原始分发渠道）；本仓库仅做汉化与兼容性二进制补丁 | 自定义电台插件。**上游未在本仓库附带许可文本**；如原作者或权利人要求，请通过 GitHub Issues 联系，我们会调整分发方式或移除二进制 |
| **`GTA6云电台.exe`** | 仓库根目录 | 本项目启动器 `tools/launcher.py` 经 PyInstaller 打包的产物 | 仅作便捷入口，源码在仓库内可自行重建（`tools/build_exe.py`） |

## 使用与分发提示

- 本仓库**不含** GTA6 游戏本体、不含任何歌曲音频、不含任何账号凭据或 cookie。
- 使用本项目需要自行拥有正版 GTA6（build 1.0.2.1）与 VODKA 兼容层，并遵守游戏与各音乐平台的服务条款。
- 若你是上述第三方组件的权利人并希望变更署名、补充许可文本或下架内容，请开 Issue 联系作者。

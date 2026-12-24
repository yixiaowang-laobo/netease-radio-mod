<div align="center">
  <img src="assets/gta-banner.png" width="100%" alt="罪恶城 云电台 · 把喜欢的歌，随身携带">
</div>

<p align="center">
  <img src="https://img.shields.io/badge/VERSION-v2.3-ff3d9a?style=for-the-badge&labelColor=1b1035" alt="版本 v2.3">
  <img src="https://img.shields.io/badge/PLATFORM-Windows%20%C2%B7%20VODKA-5be7ff?style=for-the-badge&labelColor=1b1035" alt="Windows · VODKA">
  <img src="https://img.shields.io/badge/GTA6-1.0.2.1-ffb347?style=for-the-badge&labelColor=1b1035" alt="GTA6 1.0.2.1">
  <img src="https://img.shields.io/badge/LICENSE-AGPL--3.0-7fe0b0?style=for-the-badge&labelColor=1b1035" alt="AGPL-3.0">
</p>

<p align="center">
  <b>把 GTA6 电台轮盘里的一个台，换成你自己账号里的歌</b><br>
  网易云音乐 / QQ 音乐 / 酷狗音乐 三选一 · 右下角逐字滚动歌词 · 独立桌面面板
</p>

---

## 🌆 任务简报 <sub>THE BRIEF</sub>

> **🎯 任务目标**：开上洛圣都的街头，电台里放的不是别人的歌单，而是**你自己的「我喜欢的音乐」**。
>
> **🧩 行动装备**：GTA6（build 1.0.2.1，经 **VODKA** 兼容层在 Windows 运行）· **VISE 0.5.2** · **GTA6 Custom Radio 1.7.3**（汉化 + 二进制补丁）· **GTA6云电台** 桌面面板。

| 装备 | 能干什么 |
|---|---|
| 🎧 **三音源电台** | 网易云 / QQ 音乐 / 酷狗音乐任选并登录；各平台各自记住歌单来源。当前音源取不到的歌（VIP / 付费 / 无版权 / 已下架），自动去**已登录的其他平台**找同名同歌手版本补进池子（跨源兜底，成功失败都在日志里说明） |
| 🎤 **逐字滚动歌词** | 离线歌词库预生成，右下角卡拉OK 粉条带**逐字句尾**（换气时停在句尾不抢拍）；校验歌名 + 歌手 + 时长，翻唱 / 错版不采用，主路径没词才找同名版本并标注 |
| 📻 **你的歌曲池** | 歌单勾选、超上限自动扩容、面板批量删歌 / 改音质；自己把歌拖进 `music` 也能自动登记，重启 / 换版本不丢 |
| 🎮 **手柄 + 键鼠** | 游戏内轮盘全手柄操作（切歌、音量、点歌、歌词开关）；PC 端另有音量条与键鼠操作提示 |
| 🖥 **独立桌面面板** | 无边框独立窗口 + 右下角托盘，5 个页签：概览 / 歌曲池 / 任务输出 / 设置（账号与音源 · 歌单来源 · 歌词 · 工具）/ 关于；顶栏快捷条可自定义，还能添加本机软件一键启动，关于页随时翻「更新日志」；只监听本机 + 访问令牌 + 外链白名单 |
| 🔄 **一键更新** | 顶栏自动检查 GitHub 新版本 → 下载 → SHA256 双重校验 → 覆盖程序文件 → 自动重开面板；账号 / 设置 / 歌曲池 / 歌词都不动，失败自动回滚 |

<p align="center">
  <img src="preview.png" width="900" alt="罪恶城 云电台 · 宣传海报">
  <br><sub>▲ 游戏内实机 + 独立桌面面板，一眼看懂云电台</sub>
</p>

## 📸 实机一览 <sub>SCREENSHOTS</sub>

<details open>
<summary><b>游戏内实机</b> —— 电台轮盘切到「GTA6云电台」，右下角逐字滚动歌词，左侧是手柄 / 键鼠操作提示</summary>

<p align="center">
  <img src="assets/gameplay.png" width="820" alt="游戏内实机：电台轮盘与逐字滚动歌词">
</p>

</details>

<details open>
<summary><b>独立桌面面板</b> —— 歌曲池、当前音源、歌词数量、占用空间与来源分布一目了然，底部是公告与快捷入口</summary>

<p align="center">
  <img src="assets/panel-overview.png" width="820" alt="独立桌面面板：概览页">
</p>

</details>

## 🚀 三分钟上手 <sub>QUICK START</sub>

**出发前确认**：GTA6 本体（build 1.0.2.1）· VODKA 启动器 · 三家音源任选其一并登录（网易云可直接复用 PC 客户端登录态；QQ 音乐 / 酷狗音乐扫码）。
Python、VISE、ffmpeg、管理员权限**都不用管**，脚本自己处理。

| 步骤 | 做什么 |
|---|---|
| **01 · 落地** | 解压到任意目录（**别放 `C:\Program Files`**） |
| **02 · 装装备** | 双击 **`GTA6云电台.exe`**（备用 `网易云电台.bat`）→ 弹出独立窗口 → 点「工具 → 一键安装 / 更新」 |
| **03 · 接信号** | 面板「账号与音源」选音源并登录（网易云 / QQ 音乐 / 酷狗音乐） |
| **04 · 出车** | 面板「工具 → 启动游戏」进游戏 → 上车 → 电台轮盘 → 选「**云电台**」 |

路径不用改 —— 安装器靠「目录里有 `vodka.exe`」自动找 VODKA。找不到时手动指定：

```bat
python tools\install_mod.py --target "D:\你的VODKA目录" --yes
```

> 📖 **完整说明看 [`README_必读.txt`](../README_必读.txt)** —— 面板五个页签各干什么、三个音源怎么登录、键鼠快捷键、歌词设置、换歌与找回、扩到 100 首、隐私提醒，全在里面。

## 🔄 更新（v2.3 起）

面板顶栏版本号旁的 **「检查更新」** 小部件：打开面板会自动后台查一次 GitHub 最新版本，发现新版本点 **「立即更新」** 一键下载 → 校验 SHA256 → 覆盖程序文件 → 自动重开面板；账号、设置、歌曲池、歌词都不会动。每版第一次打开面板会弹一次「本版更新要点」，「关于」页也能随时翻完整的**更新日志**；顶栏有小斜切徽章直达项目 GitHub 仓库。安全细节见 [`../SECURITY.md`](../SECURITY.md) 与 [`工作流.md`](工作流.md) §7。

## 🎮 键鼠操作 <sub>CONTROLS</sub>

除 `INSERT`（开关歌词，需先打开电台轮盘）外，不用打开轮盘，任何时候都生效。按下后右下角显示「键名 + 动作」。

| 键 | 动作 | 键 | 动作 |
|---|---|---|---|
| `=` | 音量加 | `HOME` | 上一首 |
| `-` | 音量减 | `END` | 下一首 |
| `PAUSE` | 暂停 / 继续 | `PGUP` / `PGDN` | 上 / 下一音源 |
| `INSERT` | 开关歌词（需先打开电台轮盘） | | |

⚠ 轮盘左下角那个面板写的是**手柄**键名，键鼠按上表。

## 🎵 自己往歌池加歌

把 `.mp3` 拖进 `你的VODKA目录\plugins\gta6-custom-radio\music\`，然后面板「歌词 → 按现有歌曲预生成」——
会自动认出新文件并抓歌词，**不重复下载、永不被换歌脚本删掉**。

文件名建议 `歌名 - 歌手.mp3`，也认 `01. 歌名 - 歌手.mp3` / `歌名_歌手.mp3` / `歌名.mp3`。

## 📁 档案柜 <sub>DOCS</sub>

| 文档 | 给谁看 |
|---|---|
| [`README_必读.txt`](../README_必读.txt) | **玩家**：怎么用、快捷键、排错 |
| [`AI安装指令.md`](../AI安装指令.md) | **AI**：完整部署步骤（压缩包版也用它） |
| [`AGENTS.md`](AGENTS.md) | **AI / 开发者**：硬规则十条，动手前必读 |
| [`CONTRIBUTING.md`](CONTRIBUTING.md) | **开发者**：从 clone 到开 PR |
| [`工作流.md`](工作流.md) | 双机同步、asi 补丁流程、发版、排错 |
| [`踩坑记录.md`](踩坑记录.md) | **每天遇到的问题**：现象 → 根因 → 解决 → 教训（按日期倒序，新机器先读） |
| [`AI协作指南.md`](AI协作指南.md) | 自包含的接手说明 |
| [`CHANGELOG.md`](CHANGELOG.md) | 各版本改了什么 |

## 🛠 提问题

走 [issue 表单](../.github/ISSUE_TEMPLATE/bug_report.yml) —— 会问你几个关键信息（日志尾部、卡在哪一步、版本号），比空白 issue 省很多来回。**贴日志前记得删掉自己的路径和 cookie。**

## 🕶 隐私提醒

包本身**不含任何账号信息**。装好后 `tools\config.json` 与 `%APPDATA%\NetEaseRadio\accounts.json`
里会有你自己的登录态（cookie / token），**别把这两个文件发给别人**；分享时只发原始压缩包。

## 📜 开源协议 <sub>LICENSE</sub>

本项目原创代码与文档以 **AGPL-3.0** 发布（全文见根目录 [`LICENSE`](../LICENSE)）。

- ✅ 可以：查看、学习、复制、修改、二次开发，也可以 fork 后发布自己的版本；
- ⚠️ 必须：修改或再分发（包括打包成自己的版本、放到网盘 / 群文件 / 收费下载）**同样以 AGPL-3.0 开源、保留原作者署名与仓库地址**，并附上 `LICENSE` 全文；通过网络提供修改版服务的，也要向用户公开修改后的源码；
- ❌ 不可以：闭源倒卖、去掉作者署名 / 改成自己的项目、把本项目说成原创。
- 仓库里随附的第三方组件（VISE / Luau / Barlow 字体 / GTA6 Custom Radio 插件）各自沿用原许可，不受 AGPL-3.0 覆盖，详见 [`THIRD_PARTY_NOTICES.md`](../THIRD_PARTY_NOTICES.md)。

未授权任何个人、商家或自媒体账号售卖；如果你是付费购买的，请立即申请退款。

## ⚠️ 免责声明 <sub>DISCLAIMER</sub>

本项目仅供个人学习与自用，与 Rockstar Games / Take-Two Interactive 及任何音乐平台均无关联；需配合正版 GTA6 与合法账号使用，不含游戏本体、音频文件及任何账号数据，游戏 IP 归 Rockstar Games 所有，音乐版权归各自权利人所有，如有侵权请联系作者处理。

<p align="center">
  <sub>项目仓库：<a href="https://github.com/yixiaowang-laobo/netease-radio-mod">github.com/yixiaowang-laobo/netease-radio-mod</a> · 作者：<a href="https://github.com/yixiaowang-laobo">yixiaowang-laobo</a></sub>
  <br><sub>支持作者：<a href="https://afdian.com/a/yixiaowang196">爱发电 · afdian.com/a/yixiaowang196</a>（喜欢云电台的话，欢迎自愿支持）</sub>
</p>

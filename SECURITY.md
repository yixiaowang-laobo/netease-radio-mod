# 安全策略

## 报告安全问题

如果发现本项目的安全问题（例如：本地面板可被其他程序/网页越权访问、自动更新校验绕过、
发布包被篡改、仓库历史里残留凭据等），请**不要**公开提 Issue，改用以下任一方式私下告知：

1. GitHub 仓库页 **Security → Report a vulnerability**（Private vulnerability reporting）；
2. 或开一个不含细节的 Issue，只说明「有安全问题，想私下沟通」。

请尽量附上：影响版本、复现步骤、可能的后果。作者确认后会尽快修复并在更新日志里说明（不泄露利用细节）。

## 范围

- `tools/panel.py` 本地面板（`127.0.0.1` HTTP 服务）
- 自动更新 / 发布工作流（`.github/workflows/`）与更新清单校验
- 安装、部署脚本（`tools/install_mod.py`、`tools/sync_radio.py` 等）
- 发布包完整性（`SHA256SUMS.txt`）

不在范围内：第三方组件（VISE / GTA6 Custom Radio / Luau / Barlow 字体）自身的漏洞 ——
请直接反馈给对应上游；游戏本体或音乐平台的问题也请找对应厂商。

## 本项目的安全约定（给贡献者）

- 面板只监听 `127.0.0.1`；所有 POST 必须带页面内嵌的随机 `X-NR-Token`，token 比较用 `hmac.compare_digest`。
- 请求校验 `Host` 头（只认 `127.0.0.1:<port>` / `localhost:<port>`），防 DNS rebinding。
- 不执行来自网络的代码；自动更新只接受 HTTPS 清单 + SHA256 双重校验 + 版本号只升不降。
- 仓库内**绝不**提交 `config.json` / `accounts.json` / `runner_paths.json` / `sync_state.json` /
  `lyrics_cache.json` / `*.log` / `.radio_state.json` 等含账号或本机路径的文件（见 `.gitignore`）。
- 提交历史统一使用 GitHub noreply 身份，不出现个人邮箱。

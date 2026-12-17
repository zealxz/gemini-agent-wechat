# gemini-agent-wechat

[![CI](https://github.com/zealxz/gemini-agent-wechat/actions/workflows/ci.yml/badge.svg)](https://github.com/zealxz/gemini-agent-wechat/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.8+](https://img.shields.io/badge/Python-3.8%2B-3776AB.svg)](pyproject.toml)

[English](README.md) | 简体中文

基于腾讯官方 iLink Bot 协议（`ilinkai.weixin.qq.com`）的 Google 消费级 Gemini Agent（`gemini.google.com/agent`）微信桥接工具。直接运行在 Gemini Agent 云端沙盒（`/home/spark`）内，零服务器、零模型 API Key、零 `pip install`。

## 特性

- **零外部包安装**：仅使用 Python 标准库与沙盒预装库（`sqlite3`、`cryptography`、`Pillow`、`pyzbar`）；内置纯 Python ISO/IEC 18004 二维码编码与 `pyzbar` 反解核验。
- **对话内联扫码与主人预锁**：生成 450×450 PNG 直接内联展示扫码；登录确认后以 `ilink_user_id` 立即锁定主人并读取动态 `baseurl`。
- **完整 iLink 收发能力**：双向文字、`typing` 正在输入状态、主动推送（支持缓存 `context_token` 与无 token 兜底）、AES-128-ECB 加密 CDN 上传（`upload_full_url`）与 HTTP `Range` 断点续传下载。
- **SQLite WAL 持久化**：会话、游标、收件箱、引用缓存与 `--key` 幂等发送账本存于 `~/.gemini-wechat/bridge.db`（`0600`），跨定时任务与 VM 重启保留。
- **可靠性保护**：两段式 `poll`/`commit`、发送前连发合并（`merge-pending`）、`-14` 瞬断退避、空文本/`--flag` 发送拦截、陌生人待批隔离与跨平台 `driver.lock`。

## 快速开始

1. 在手机微信开启 ClawBot 插件（**我 → 设置 → 插件**）。
2. 打开 `gemini.google.com/agent` 并开启 Remote Computer 出网开关。
3. 发送以下指令给 Gemini Agent：

```text
请按照 https://github.com/zealxz/gemini-agent-wechat 仓库里的 AGENTS.md，把微信 ClawBot 接入你自己。
```

4. 在 3 分钟内使用手机**主微信号**扫描对话内的二维码（微信分身软件扫码会报错）。
5. 扫码后 Gemini 执行一次 `pull` 使微信端转为「已连接」，即可收发消息与主动推送。

## 已知限制

| 组件 | 限制 | 说明 |
| :--- | :--- | :--- |
| Gemini Agent | 无入站 Webhook、自定义远程 MCP、后台常驻守护进程与 Gmail 实时推送触发器 | 实时对话使用有界 `watch`；`AgentDriver` 已预留事件唤醒接口。 |
| Gemini Agent | 循环 Scheduled Action 触发时停在人工确认弹窗 | 当前无法无人值守 7×24 循环轮询（详见 [基准与建议](docs/PLATFORM_BENCHMARK.md)）。 |
| Gemini Agent | Scheduled Action 存在 10 分钟以上调度抖动 | 不适合分钟级准点任务。 |
| 微信 iLink | 不支持出站语音、工具进度项（11/12）与出站引用；同 token 仅限单进程轮询 | 音频改发文件；进度用 `typing`；`driver.lock` 防并发冲突。 |
| 微信客户端 | 微信分身扫码报错；二维码约 3 分钟过期；首次 `getupdates` 前显示「未连接」 | 使用主微信扫码；登录后执行一次 `pull`。 |

完整沙盒测试数据与平台改进建议见 [docs/PLATFORM_BENCHMARK.md](docs/PLATFORM_BENCHMARK.md)。

## 测试

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

---

MIT License · [Yiming (@zealxz)](https://zealxz.github.io/)

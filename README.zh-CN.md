# gemini-agent-wechat

[![CI](https://github.com/zealxz/gemini-agent-wechat/actions/workflows/ci.yml/badge.svg)](https://github.com/zealxz/gemini-agent-wechat/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.8+](https://img.shields.io/badge/Python-3.8%2B-3776AB.svg)](pyproject.toml)

[English](README.md) | 简体中文

**把 Google 消费级 Gemini Personal Agent（`gemini.google.com/agent`）接进微信：零服务器、零 API Key、零 `pip install`。**

完全运行在 Gemini Agent 官方云端远程计算机（`/home/spark`）与腾讯官方 **WeChat iLink / ClawBot 协议**（`ilinkai.weixin.qq.com`）之上。全链路原创实现，零网页 DOM 注入、零 Cookie 窃取、零逆向微信个人号。

---

## 核心特性（2026-12-17 真机全链路手机实收已证）

在美区 Gemini Agent 云端沙盒（`Linux ace 6.12.105+ x86_64`、Python 3.11.2）实机跑通以下全部能力并完成手机微信实收核验：

- **零外部包安装**：仅使用 Python 标准库与 Gemini 沙盒原生预装库（`sqlite3 3.40.1`、`cryptography 38.0.4`、`Pillow`、`pyzbar`、`cv2`）。内置原创纯 Python ISO/IEC 18004 二维码编码器，并在出图前用 `pyzbar` 反解核验无损。
- **一句话对话内扫码 & 同环境零重复弹窗**：Gemini Agent 自动生成 450×450 PNG 二维码并在对话里直接内联渲染；首次开启 VM 出网开关后，后续全部常规 iLink 请求与加密 CDN 上传均免重复弹窗。
- **跨任务与重启持久化**：SQLite WAL 状态库（`~/.gemini-wechat/bridge.db`，权限 `0600`）经实测可在 Scheduled Action 触发及开启出网导致的 VM 重启后完整保留。
- **扫码即预锁主人身份**：从 `get_qrcode_status` 直接读取 `ilink_user_id` 锁定主账号，消除传统首次发信绑定窗口的抢占风险；陌生发信人自动进入待批表，仅允许在 Gemini 主对话手动批准。
- **微信 iLink 全能力实机打通**：
  - 双向文字收发（`getupdates` + `sendmessage`，首次调 `getupdates` 后微信端即转为「已连接」）；
  - 「正在输入」状态（`getconfig` + `sendtyping` start/stop，实测 HTTP 200 `ret: 0`）；
  - **主动推送（带缓存 `context_token` 与无 `context_token` 兜底均已手机实收通过）**；
  - **AES-128-ECB 加密 CDN 图片上传发送**（`getuploadurl` 返回 `upload_full_url` → 密文 POST → `x-encrypted-param` → `sendmessage`，手机正常显示图片）；
  - 两段式 `poll/commit`、fail-closed `--key` 幂等账本、HTTP `Range` 断点续传下载、`-14` 瞬断退避、引用缓存与连发合并。
- **现阶段实用模式**：
  1. **主动推送与成果直达微信**：让 Gemini Agent 整理 Gmail/日历、生成图表后通过 `proactive` / `proactive-image` 直推手机微信（即便尚未给机器人发过首条消息也能无 token 发送）。
  2. **按需有界短时热聊（`watch`）**：开启空闲 5 分钟自动休眠、总上限 20 分钟的短时连聊模式，彻底避免 24 小时死循环空烧约 2,470 次工具调用。
  3. **Scheduled Actions 定时触发（当前受人工确认弹窗制约）**：已实测循环定时任务会触发人工确认弹窗且存在 10 分钟以上抖动，已在基准文档中整理为给 Google 团队的三项平台改进建议。

## 快速部署（发给你的 Gemini Agent 一句话）

1. 在手机微信开启官方 ClawBot 插件（**我 → 设置 → 插件**）。
2. 打开私密 **Gemini Agent** 对话（`gemini.google.com/agent`），开启一次 **Remote Computer 出网开关**。
3. 把下面这句话发给你的 Gemini Agent：

```text
请按照 https://github.com/zealxz/gemini-agent-wechat 仓库里的 AGENTS.md，把微信 ClawBot 接入你自己。
```

4. 用手机**主微信号**扫描对话里弹出的二维码（切勿使用微信分身软件，二维码约 3 分钟过期）。
5. 扫码成功后 Gemini 会自动执行一次 `pull`（`getupdates`）让微信客户端状态转为「已连接」，并验证主动推送与双向收发。

## 已知平台边界（实测如实披露）

| 层级 | 真机实测边界 | 工程应对 |
| :--- | :--- | :--- |
| **Gemini Agent** | 无原生自定义入站 Webhook、远程 MCP Server、后台常驻守护进程与 Gmail 实时推送触发器 | 现阶段走对话内主动推送与按需短时 `watch`；已预留 `AgentDriver` 接口静候官方事件原语。 |
| **Gemini Agent** | 挂上 5 分钟循环 Scheduled Action 后，实际触发执行时**卡在人工确认弹窗**，未能实现完全无人值守循环轮询 | 无法用循环定时任务替代后台守护进程；已作为核心改进建议（Proposal B）写入基准报告。 |
| **Gemini Agent** | Scheduled Actions 实测存在 10 分钟以上调度抖动（21:11 任务到 21:22 仍为 `STATUS_ACTIVE`） | 不承诺分钟级准点 SLA；已作为改进建议（Proposal C）写入基准报告。 |
| **微信 iLink** | 通道静默丢弃出站语音；不支持工具进度条（type 11/12）与出站引用；同一 token 仅允许单进程轮询 | 音频改发文件；用 `typing` 示意进度；内置跨平台排他锁 `driver.lock`。 |
| **微信客户端** | 微信分身软件扫码会报「网络错误」；登录码约 3 分钟过期；首次调 `getupdates` 前显示「未连接」 | 必须用主微信号扫码；支持过期自动刷新；扫码后立即跑一次 `pull` 激活连接状态。 |

完整实机基准与致 Google 团队的平台改进建议见：[docs/PLATFORM_BENCHMARK.md](docs/PLATFORM_BENCHMARK.md)。

## 本地测试

全部测试运行在本机内置真实 HTTP / CDN 夹具服务上（无外网依赖、无 mock）：

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

---

由 **弈鸣 Yiming ([@zealxz](https://github.com/zealxz))** 原创构建 · [zealxz.github.io](https://zealxz.github.io/) · MIT License

# Gemini Agent Sandbox Benchmark & Platform Proposals

- **Date**: 2026-12-17
- **Target**: Consumer Google Gemini Agent (`gemini.google.com/agent`, US rollout)
- **Sandbox**: `Linux ace 6.12.105+ x86_64`, Python `3.11.2`, home `/home/spark`, US egress IP

## Observed Behavior

| Area | Measurement |
| :--- | :--- |
| Pre-installed packages | `sqlite3 3.40.1`, `cryptography 38.0.4`, `Pillow`, `pyzbar`, `cv2` (`qrcode`/`segno` absent; `pip install --target` exits 0) |
| Command timeout | `sleep 45` exited 0 in `45.000198s` (covers 35s `getupdates` long-poll) |
| Disk persistence | `/home/spark/wx_probe/marker.json` persisted across a Scheduled Action trigger and a VM restart after enabling outbound network |
| In-chat outbound egress | One-time VM toggle allowed subsequent `ilinkai.weixin.qq.com` and CDN upload requests without repeat prompts |
| Recurring Scheduled Action | A 5-minute recurring Scheduled Action halted at a manual approval popup when triggered |
| Scheduled Action latency | Minimum parameter `every_minutes >= 5`; a `21:11 PT` one-shot task remained `STATUS_ACTIVE` at `21:22 PT` (+11 min) |
| Native event / extension APIs | No inbound Webhook, custom remote MCP Server, resident background daemon, or Gmail push trigger |
| iLink QR & login | `POST` and `GET /ilink/bot/get_bot_qrcode?bot_type=3` return HTTP 200 and an 89-char `liteapp` URL (~3 min expiry; primary WeChat scans cleanly, dual/cloned apps fail); `get_qrcode_status` returns `baseurl`, `bot_token`, `ilink_bot_id`, `ilink_user_id` |
| Bidirectional & typing | First `getupdates` call switches WeChat status from `Unconnected` to `Connected`; `getupdates` returns `msgs`, `sync_buf`, `get_updates_buf`; `sendmessage` returns `message_id`; `getconfig` returns 472-char `typing_ticket`; `sendtyping` (`1`/`2`) returns `{"ret": 0}` |
| Proactive push | Delivered live to mobile WeChat both with cached `context_token` (`message_id: 7539205079487217544`) and without `context_token` (`message_id: 7539205083731746440`) |
| Encrypted CDN image | 200×200 PNG (589B raw, 592B AES-128-ECB ciphertext) → `getuploadurl` returned `upload_full_url` (len 820, no `upload_param`) → `POST` returned `x-encrypted-param` (len 488) → `sendmessage` (`message_id: 7539205099342979208`) rendered on mobile WeChat |

## Platform Proposals

1. **Inbound Event / Webhook Wake (or Consumer MCP Events)**  
   Allow an opt-in, signed event payload (Standard Webhooks or MCP `events/subscribe`) to wake the continuous Agent thread inside an untrusted-input envelope, avoiding ~2,470 idle polling calls/day while preserving human approval gates for sensitive actions.

2. **Per-Domain Pre-Approval for Recurring Scheduled Actions**  
   Allow revocable per-task/per-domain allowlists (for example `ilinkai.weixin.qq.com` and `novac2c.cdn.weixin.qq.com`) when creating a Scheduled Action so recurring syncs and briefings run unattended.

3. **Bounded Scheduled Action Jitter & Run Logs**  
   Tighten trigger windows for short-interval schedules and expose run-status logs to the agent to distinguish delayed runs from failed runs.

# Gemini Personal Agent Cloud Sandbox Benchmark & Platform RFC

> **Test Date**: 2026-12-17  
> **Target Surface**: Consumer Google Gemini Agent (`gemini.google.com/agent`, US rollout)  
> **Environment Observed**: `Linux ace 6.12.105+ x86_64`, Python `3.11.2`, home `/home/spark`, US egress IP

This document records reproducible, live-observed runtime characteristics of Google's consumer Gemini Agent Remote Computer paired with Tencent's official WeChat iLink Bot API (`ilinkai.weixin.qq.com`), followed by three concrete platform proposals that would unlock true 24/7 external messaging assistants.

---

## 1. Verified Runtime & Protocol Facts (2026-12-17)

| Capability | Live Observation | Architectural Implication |
| :--- | :--- | :--- |
| **Pre-installed Python packages** | `sqlite3 3.40.1`, `cryptography 38.0.4`, `Pillow`, `pyzbar`, `cv2` all pre-installed (`qrcode`/`segno` absent, `pip install --target` exits 0) | Full encrypted messaging + pure-Python QR rendering + `pyzbar` decode self-check run with **zero `pip install`**. |
| **Command execution timeout** | `sleep 45` completed cleanly (`exit 0`, `45.000198s`) | Comfortably supports 35s HTTP long-polling (`getupdates`). |
| **Filesystem persistence** | `/home/spark/wx_probe/marker.json` survived both a Scheduled Action trigger and a VM restart caused by toggling outbound network access | Local SQLite WAL under `/home/spark` is durable across tasks and VM restarts—no external cloud state hack needed. |
| **In-chat outbound network reuse** | Enabling VM outbound network once in-chat allowed all subsequent iLink API calls **and encrypted CDN uploads** with zero repeat popups | Smooth interactive session UX after one-time onboarding toggle. |
| **Recurring Scheduled Action gate** | Setting up a **5-minute recurring Scheduled Action** halted at a **manual confirmation popup** when firing—blocking unattended background loops | Recurring Scheduled Actions cannot serve as a 24/7 unattended polling daemon today. |
| **Scheduled Action jitter** | Parameter allows `every_minutes >= 5`, but a one-shot task for `21:11 PT` remained `STATUS_ACTIVE` at `21:22 PT` (+11 min late) | Unsuitable for strict minute-level SLAs. |
| **Native wake / extension primitives** | No custom inbound Webhook, no custom remote MCP Server, no background resident daemon, no Gmail real-time push trigger | External messaging channels cannot wake the continuous Agent thread on demand. |
| **WeChat iLink QR & login** | Both GET and `POST /ilink/bot/get_bot_qrcode?bot_type=3` (headers `iLink-App-Id: bot`, `iLink-App-ClientVersion: 132097`) return HTTP 200, 89-char `liteapp` URL (~3 min expiry; dual/cloned WeChat apps fail scan, primary WeChat succeeds); `get_qrcode_status` returns `baseurl`, `bot_token`, `ilink_bot_id`, `ilink_user_id` | Inline PNG rendering works right in chat; `ilink_user_id` enables instant owner pre-lock at scan time; dynamic `baseurl` honored. |
| **WeChat bidirectional & typing** | WeChat client shows `Unconnected` until first `getupdates` call, then flips to `Connected`; `getupdates` returns `['msgs', 'sync_buf', 'get_updates_buf']` (no `ret`); `sendmessage` returns `message_id`; `getconfig` returns 472-char `typing_ticket`; `sendtyping` (`1`/`2`) returns `{"ret": 0}` | Full interactive chat and typing indicators work end-to-end. |
| **Proactive push (cached & tokenless)** | Both cached `context_token` (`message_id: 7539205079487217544`) and **tokenless push without `context_token`** (`message_id: 7539205083731746440`) delivered live to mobile WeChat | Proactive pushes work reliably even before receiving an inbound `context_token`. |
| **Encrypted CDN image upload** | 200×200 PNG (`rawsize=589`, AES-128-ECB + PKCS7 `ciphertext=592`) → `getuploadurl` returned `['upload_full_url']` (len 820, no `upload_param`) → `POST` to `upload_full_url` returned `x-encrypted-param` (len 488, zero new popup) → `sendmessage` (`message_id: 7539205099342979208`) rendered cleanly on mobile WeChat | Full encrypted image/file delivery works natively using pre-installed `cryptography 38.0.4`. |

---

## 2. Three Platform Proposals for the Google Gemini Agent Team

Gemini Agent's Remote Computer + Personal Intelligence + continuous Agent tab already deliver an extraordinary interactive experience—100% of WeChat messaging, typing, proactive pushes, and encrypted image uploads work live inside `/home/spark` today. Three focused platform primitives would unlock safe, true 24/7 messaging assistants:

### Proposal A: Scoped Inbound Event / Webhook Wake (or Consumer MCP Events)
- **Current gap**: With no inbound wake primitive, any 24/7 bridge inside Remote Computer would have to burn ~2,470 foreground tool calls/day in an idle `getupdates` loop.
- **Proposed primitive**: Let a user-authorized skill or external bridge POST a signed, rate-limited event (Standard Webhooks or MCP Events `events/subscribe`) that wakes the continuous Agent thread inside an explicit untrusted-input envelope—keeping existing human-in-the-loop approval gates intact for sensitive actions.

### Proposal B: Domain-Scoped Pre-Approval for Recurring Scheduled Actions
- **Current gap**: Even after the user explicitly enables VM outbound network access in chat, a recurring 5-minute Scheduled Action pauses at a manual confirmation popup when firing.
- **Proposed primitive**: Allow users to grant explicit, revocable per-task / per-domain allowlists (e.g., `ilinkai.weixin.qq.com` and `novac2c.cdn.weixin.qq.com` for read/send-only WeChat sync) when creating a Scheduled Action so routine morning briefings and inbox syncs run genuinely unattended.

### Proposal C: Predictable Scheduled Action Trigger Window & Execution Log
- **Current gap**: Even with `every_minutes >= 5`, our `21:11 PT` test task remained `STATUS_ACTIVE` past `21:22 PT` (+11 min late).
- **Proposed improvement**: Tighten scheduling jitter for short-interval tasks and expose a run-status log visible to the agent so skills can distinguish delayed runs from failed runs.

---

*Architecture ready*: `gemini-agent-wechat` isolates transport from orchestration via [`AgentDriver`](../src/gemini_agent_wechat/driver.py). As soon as Google ships Proposal A or B, it drops directly into the existing SQLite ledger and iLink engine with zero breaking changes.

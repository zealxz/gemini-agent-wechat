# gemini-agent-wechat

[![CI](https://github.com/zealxz/gemini-agent-wechat/actions/workflows/ci.yml/badge.svg)](https://github.com/zealxz/gemini-agent-wechat/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.8+](https://img.shields.io/badge/Python-3.8%2B-3776AB.svg)](pyproject.toml)

English | [简体中文](README.zh-CN.md)

**Connect Google's consumer Gemini Personal Agent (`gemini.google.com/agent`) to WeChat — zero servers, zero API keys, zero `pip install`.**

Built 100% cleanly on top of Gemini Agent's built-in cloud Remote Computer (`/home/spark`) and Tencent's official **WeChat iLink / ClawBot Bot API** (`ilinkai.weixin.qq.com`). No browser DOM scraping, no private cookie extraction, no third-party reverse-engineered WeChat clients.

---

## Why This Exists

Google's consumer **Gemini Agent** (launched Dec 2026 in the US, Canada, Australia, and South Korea) ships with Personal Intelligence (Gmail, Calendar, Drive, Photos), Scheduled Actions, and a persistent cloud Linux sandbox (`/home/spark`).

What it lacks today is a messaging bridge for WeChat users—and, at the platform level, an inbound event-wake primitive. This project bridges WeChat today using only official, ToS-clean surfaces and documents the exact two platform capabilities that would turn Gemini Agent into a full 24/7 messaging assistant (see [Platform Benchmark & RFC](docs/PLATFORM_BENCHMARK.md)).

## What Works Today (100% Live-Verified End-to-End on Gemini Agent)

Verified live on Gemini Agent's cloud sandbox (`Linux ace 6.12.105+ x86_64`, Python 3.11.2, 2026-12-17) with real mobile WeChat delivery confirmed:

- **Zero external installs**: Uses only Python stdlib + packages already pre-installed in Gemini Agent's sandbox (`sqlite3 3.40.1`, `cryptography 38.0.4`, `Pillow`, `pyzbar`, `cv2`). Includes a clean-room pure-Python ISO/IEC 18004 QR encoder with `pyzbar` self-verification.
- **One-prompt inline QR setup & zero repeat popups in-chat**: Gemini Agent renders the 450×450 WeChat ClawBot QR PNG right inside the chat. Once VM outbound network access is toggled ON, all in-chat iLink API calls **and encrypted CDN uploads** run without repeated permission popups.
- **Persistent state across tasks & VM restarts**: SQLite WAL state (`~/.gemini-wechat/bridge.db`, mode `0600`) survives Scheduled Actions and network-toggle VM restarts.
- **Owner pre-lock at QR scan**: Reads `ilink_user_id` directly from `get_qrcode_status` to lock the primary owner immediately upon scan—eliminating "first stranger wins" pairing races. Non-owners are quarantined and can only be approved inside the main Gemini chat.
- **Full WeChat iLink chain live-proven**:
  - Bidirectional text messaging (`getupdates` + `sendmessage`, verified live on WeChat mobile; calling `getupdates` flips WeChat status from `Unconnected` to `Connected`)
  - Typing indicator (`getconfig` `typing_ticket` + `sendtyping` start/stop, HTTP 200 `ret: 0`)
  - **Proactive push — both with cached `context_token` AND tokenless fallback** (both delivered live to mobile WeChat!)
  - **AES-128-ECB encrypted CDN image upload** via `getuploadurl` (`upload_full_url`) + `x-encrypted-param`, displayed live on mobile WeChat
  - Two-phase `poll` + `commit`, idempotent `--key` send ledger with fail-closed protection, HTTP `Range` resumable media download, `-14` stale-token backoff, quote cache, and burst merging
- **Practical operating modes today**:
  1. **Interactive Proactive Push & Research Delivery**: Tell Gemini Agent to research, triage Gmail/Calendar, generate charts, and push text/images straight to your WeChat—even before messaging the bot first.
  2. **On-Demand Bounded Live Chat (`watch`)**: Enter short, burst-merged live sessions (e.g. 5 min idle timeout, 20 min total cap) that sleep automatically instead of burning ~2,470 idle tool calls/day.
  3. **Scheduled Action Triggers (Semi-Automated Today)**: Scheduled Actions run Python cleanly with `every_minutes >= 5`, though live testing hit a manual confirmation popup on recurring 5-min loops and 10+ min trigger jitter—documented as RFCs for the Gemini Agent team below.

## Quick Start Inside Gemini Agent

1. In WeChat, enable the official ClawBot plugin (**Me → Settings → Plugins**).
2. Open your private **Gemini Agent** thread (`gemini.google.com/agent`) and enable **Remote Computer outbound network access** (one-time VM toggle).
3. Send this single message to your Gemini Agent:

```text
Connect yourself to WeChat using https://github.com/zealxz/gemini-agent-wechat by following AGENTS.md.
```

4. Scan the inline QR code shown by Gemini using your **primary WeChat app** (cloned/dual WeChat apps fail with a network error; QR expires in ~3 minutes).
5. Gemini runs one `pull` (`getupdates`) call so WeChat flips from **Unconnected** to **Connected**, then verifies live reply and proactive push.

## Architecture

```mermaid
flowchart LR
    WX["WeChat App\n(ClawBot)"] <--> ILINK["Tencent Official iLink API\n(ilinkai.weixin.qq.com & CDN)"]
    ILINK <--> CORE["gemini-agent-wechat\nClean-Room Python + SQLite WAL\n(/home/spark/.gemini-wechat)"]
    CORE <--> PA["Gemini Personal Agent\n(Remote Computer · Scheduled Actions · Personal Intelligence)"]
    CORE -. "AgentDriver interface\n(ready for native wake)" .-> FUT["Future Google Inbound\nWebhook / MCP Events"]
```

## CLI Reference

Run directly from the repository without installation via `PYTHONPATH=src python3 -m gemini_agent_wechat <cmd>`:

```bash
# Environment check & QR login
PYTHONPATH=src python3 -m gemini_agent_wechat preflight
PYTHONPATH=src python3 -m gemini_agent_wechat login --qr-out ./wx_login_qr.png
PYTHONPATH=src python3 -m gemini_agent_wechat confirm --wait 180

# Async inbox & bounded live watch
PYTHONPATH=src python3 -m gemini_agent_wechat pull
PYTHONPATH=src python3 -m gemini_agent_wechat merge-pending <claim_id>
PYTHONPATH=src python3 -m gemini_agent_wechat send <user_id> <ctx> - --key <first_msg_id> --split
PYTHONPATH=src python3 -m gemini_agent_wechat finish-claim <claim_id>
PYTHONPATH=src python3 -m gemini_agent_wechat watch --idle-secs 300 --max-secs 1200

# Proactive push (text / image / file / video)
printf '%s' "Good morning — 2 urgent emails and 1 calendar clash today." | \
  PYTHONPATH=src python3 -m gemini_agent_wechat proactive - --key morning-2026-12-17
PYTHONPATH=src python3 -m gemini_agent_wechat proactive-image ./chart.png --key chart-1

# Health, owners, and end-to-end smoke test
PYTHONPATH=src python3 -m gemini_agent_wechat status
PYTHONPATH=src python3 -m gemini_agent_wechat health
PYTHONPATH=src python3 -m gemini_agent_wechat owners
PYTHONPATH=src python3 -m gemini_agent_wechat approve-sender <user_id>
PYTHONPATH=src python3 -m gemini_agent_wechat smoke-test
```

## Known Platform Limits (Honest Disclosures)

| Layer | Observed Limit | Impact & Mitigation |
| :--- | :--- | :--- |
| **Gemini Agent** | No inbound Webhook, custom remote MCP Server, background daemon, or Gmail push trigger | Cannot wake Gemini on demand from outside; use bounded `watch` today, with `AgentDriver` ready for future native wake. |
| **Gemini Agent** | Recurring Scheduled Actions (e.g. 5-min loop) pause on a **manual approval popup** when firing, even after VM network access was enabled in chat | Blocks fully unattended 24/7 cloud polling loops today; raised directly as Proposal B in [PLATFORM_BENCHMARK.md](docs/PLATFORM_BENCHMARK.md). |
| **Gemini Agent** | Scheduled Actions exhibit 10+ min trigger jitter (live test: 21:11 PT task still `STATUS_ACTIVE` at 21:22 PT) | Unsuitable for strict minute-level SLAs; raised as Proposal C in [PLATFORM_BENCHMARK.md](docs/PLATFORM_BENCHMARK.md). |
| **WeChat iLink** | Outbound voice notes are silently dropped; tool-progress items (11/12) and outbound quote refs are unsupported; one active `getupdates` poller per bot token | Send audio as files; use `typing` indicator for progress; enforced via cross-platform `driver.lock`. |
| **WeChat Client** | Dual/cloned WeChat apps fail QR scan with network error; QR expires in ~3 min; WeChat shows `Unconnected` until the first `getupdates` call | Use primary WeChat app; `confirm --qr-out` refreshes automatically; run one `pull` after login. |

Full live benchmark data and platform recommendations for the Gemini Agent team: [docs/PLATFORM_BENCHMARK.md](docs/PLATFORM_BENCHMARK.md).

## Security

- Credentials (`bot_token`, `baseurl`, `context_token`) are stored strictly inside `$GEMINI_WECHAT_HOME/bridge.db` (default `~/.gemini-wechat/bridge.db`, directory `0700`, file `0600`). Never commit or share this directory.
- Inbound messages from WeChat are **untrusted input**: `AGENTS.md` enforces main-chat-only sender approval and requires explicit main-chat confirmation for sensitive actions (billing, outbound emails, credential changes).
- Outbound text validation rejects empty strings and accidental `--flag` payloads before any network call.

## Development & Tests

All tests run 100% locally against an embedded real HTTP/CDN fixture server (no external network, no mocks):

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

---

Built by **Yiming ([@zealxz](https://github.com/zealxz))** · [zealxz.github.io](https://zealxz.github.io/) · MIT License

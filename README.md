# gemini-agent-wechat

[![CI](https://github.com/zealxz/gemini-agent-wechat/actions/workflows/ci.yml/badge.svg)](https://github.com/zealxz/gemini-agent-wechat/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.8+](https://img.shields.io/badge/Python-3.8%2B-3776AB.svg)](pyproject.toml)

English | [简体中文](README.zh-CN.md)

WeChat bridge for Google's consumer Gemini Agent (`gemini.google.com/agent`) over Tencent's official iLink Bot API (`ilinkai.weixin.qq.com`). Runs directly inside the Gemini Agent sandbox (`/home/spark`) with zero external servers, zero model API keys, and zero `pip install`.

## Features

- **Zero external installs**: Runs on Python stdlib plus packages pre-installed in Gemini Agent's sandbox (`sqlite3`, `cryptography`, `Pillow`, `pyzbar`). Includes a pure-Python ISO/IEC 18004 QR encoder with `pyzbar` decode verification.
- **Inline QR login & owner pre-lock**: Generates a 450×450 PNG rendered inline in chat, locks the primary owner immediately via `ilink_user_id` returned on scan, and honors dynamic `baseurl`.
- **Full iLink messaging**: Bidirectional text, typing indicator (`getconfig` / `sendtyping`), proactive push (with cached `context_token` or tokenless fallback), encrypted CDN upload (`upload_full_url`) and HTTP `Range` resumable download.
- **Durable SQLite WAL state**: Persists session, cursor, inbox, quote cache, and idempotent `--key` send ledger in `~/.gemini-wechat/bridge.db` (`0600`) across tasks and VM restarts.
- **Delivery guardrails**: Two-phase `poll`/`commit`, pre-send burst merge (`merge-pending`), `-14` stale-token backoff, outbound `--flag`/empty text guard, unknown-sender quarantine, and cross-platform `driver.lock`.

## Quick Start

1. Enable the ClawBot plugin in WeChat (**Me → Settings → Plugins**).
2. Open `gemini.google.com/agent` and enable Remote Computer outbound network access.
3. Send this prompt to Gemini Agent:

```text
Connect yourself to WeChat using https://github.com/zealxz/gemini-agent-wechat by following AGENTS.md.
```

4. Scan the inline QR image with your primary WeChat app within 3 minutes (dual/cloned WeChat apps fail scanning).
5. Gemini runs an initial `pull` to switch WeChat status to **Connected**, then verifies replies and proactive pushes.

## Architecture

```mermaid
flowchart LR
    WX["WeChat App\n(ClawBot)"] <--> ILINK["Tencent iLink API\n(ilinkai.weixin.qq.com & CDN)"]
    ILINK <--> CORE["gemini-agent-wechat\nPython + SQLite WAL"]
    CORE <--> PA["Gemini Agent Sandbox\n(/home/spark)"]
    CORE -. "AgentDriver" .-> FUT["Inbound Event / Webhook\n(reserved)"]
```

## CLI

Run directly from the repository with `PYTHONPATH=src python3 -m gemini_agent_wechat <command>`:

```bash
# Setup & login
PYTHONPATH=src python3 -m gemini_agent_wechat preflight
PYTHONPATH=src python3 -m gemini_agent_wechat login --qr-out ./wx_login_qr.png
PYTHONPATH=src python3 -m gemini_agent_wechat confirm --wait 180

# Inbound inbox & bounded watch
PYTHONPATH=src python3 -m gemini_agent_wechat pull
PYTHONPATH=src python3 -m gemini_agent_wechat merge-pending <claim_id>
PYTHONPATH=src python3 -m gemini_agent_wechat send <user_id> <ctx> - --key <msg_id> --split
PYTHONPATH=src python3 -m gemini_agent_wechat finish-claim <claim_id>
PYTHONPATH=src python3 -m gemini_agent_wechat watch --idle-secs 300 --max-secs 1200

# Proactive push (text / image / file / video)
printf '%s' "Morning brief" | PYTHONPATH=src python3 -m gemini_agent_wechat proactive - --key brief-1
PYTHONPATH=src python3 -m gemini_agent_wechat proactive-image ./chart.png --key chart-1

# Diagnostics & allowlist
PYTHONPATH=src python3 -m gemini_agent_wechat status
PYTHONPATH=src python3 -m gemini_agent_wechat health
PYTHONPATH=src python3 -m gemini_agent_wechat owners
PYTHONPATH=src python3 -m gemini_agent_wechat approve-sender <user_id>
PYTHONPATH=src python3 -m gemini_agent_wechat smoke-test
```

## Limitations

| Component | Constraint | Notes |
| :--- | :--- | :--- |
| Gemini Agent | No inbound Webhook, custom remote MCP Server, background daemon, or Gmail push trigger | Use on-demand `watch` for live sessions; `AgentDriver` reserves an interface for future event wake. |
| Gemini Agent | Recurring Scheduled Actions pause at a manual approval popup on trigger | Blocks unattended 24/7 polling loops ([benchmark & proposals](docs/PLATFORM_BENCHMARK.md)). |
| Gemini Agent | Scheduled Action trigger jitter (10+ min observed) | Unsuitable for strict minute-level schedules. |
| WeChat iLink | Outbound voice notes, tool-progress items (11/12), and outbound quote refs are unsupported; one active `getupdates` poller per bot token | Send audio as files; use `typing` for progress; enforced via `driver.lock`. |
| WeChat Client | Dual/cloned apps fail QR scan; QR expires in ~3 min; status stays `Unconnected` until first `getupdates` | Use primary WeChat app; run one `pull` right after login. |

See [docs/PLATFORM_BENCHMARK.md](docs/PLATFORM_BENCHMARK.md) for sandbox measurements and platform proposals.

## Security

- Credentials and state live in `$GEMINI_WECHAT_HOME/bridge.db` (default `~/.gemini-wechat`, mode `0700`/`0600`). Keep it outside git.
- Inbound WeChat content is untrusted input. Owner approvals and sensitive actions require main-chat confirmation per [AGENTS.md](AGENTS.md).

## Tests

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

---

MIT License · [Yiming (@zealxz)](https://zealxz.github.io/)

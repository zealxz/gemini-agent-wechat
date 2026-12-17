---
name: gemini-agent-wechat
description: Connect Google Gemini Personal Agent to WeChat via Tencent's official iLink Bot API for proactive text/image pushes, on-demand bounded live WeChat chat sessions, and scheduled check-ins.
---

# WeChat Personal Assistant Skill (`gemini-agent-wechat`)

Use this skill when the user wants Gemini Agent to push briefings, charts, or alerts to WeChat, pull pending WeChat messages on demand, or run a bounded live WeChat chat session.

## Recommended Workflows

### 1. Proactive Push to WeChat (Text, Briefings, Images, Files)
Works directly after QR login (even tokenless before the user sends a first message; uses cached `context_token` when available):
```bash
cd ~/gemini-agent-wechat
PYTHONPATH=src python3 -m gemini_agent_wechat proactive - --key "brief-$(date +%Y-%m-%d-%H%M)" --split <<'EOF'
...concise mobile-friendly summary...
EOF
PYTHONPATH=src python3 -m gemini_agent_wechat proactive-image ./chart.png --key "chart-1"
```

### 2. On-Demand Bounded Live Chat
When the user explicitly asks to chat on WeChat for a short period:
1. Loop `watch --idle-secs 300 --max-secs 1200`.
2. Handle each returned `MESSAGES` batch with `merge-pending` → `send` → `finish-claim` → `typing ... stop`.
3. Stop cleanly on `IDLE_TIMEOUT`, `TOTAL_CAP`, or an explicit user stop command. Never run an unbounded 24/7 busy-wait loop.

### 3. Scheduled Check-Ins (Caveat)
If the user asks to configure a Scheduled Action (e.g., daily morning brief or periodic inbox `pull`):
- Inform the user honestly that live testing (2026-12-17) showed **recurring Scheduled Actions can pause on a manual confirmation popup** and experience **10+ minute trigger jitter**. Do not promise fully unattended 24/7 background polling until Google lifts the recurring confirmation gate or ships native inbound event wake.

## Diagnostics
- Local offline snapshot: `PYTHONPATH=src python3 -m gemini_agent_wechat status`
- Live token health probe: `PYTHONPATH=src python3 -m gemini_agent_wechat health`
- End-to-end live verification (text + 1x1 encrypted PNG): `PYTHONPATH=src python3 -m gemini_agent_wechat smoke-test`


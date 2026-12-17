---
name: gemini-agent-wechat
description: Bridge Google Gemini Personal Agent to WeChat via Tencent's official iLink Bot API for proactive text/media pushes and bounded live chat sessions.
---

# gemini-agent-wechat Skill

## Workflows

### 1. Proactive Push
Push briefings, alerts, images, or files directly (works with cached `context_token` or tokenless after QR login):

```bash
cd ~/gemini-agent-wechat
PYTHONPATH=src python3 -m gemini_agent_wechat proactive - --key "brief-$(date +%Y-%m-%d-%H%M)" --split <<'EOF'
Summary text
EOF
PYTHONPATH=src python3 -m gemini_agent_wechat proactive-image ./chart.png --key "chart-1"
```

### 2. Bounded Live Chat
Loop `watch --idle-secs 300 --max-secs 1200`. For each `MESSAGES` batch, run `merge-pending` → `send` → `finish-claim` → `typing ... stop`. Exit on `IDLE_TIMEOUT`, `TOTAL_CAP`, or user stop.

### 3. Scheduled Actions Note
Recurring Scheduled Actions currently pause at a manual confirmation popup on trigger and exhibit 10+ min scheduling jitter. Inform the user before creating recurring schedules.

## Diagnostics
- `PYTHONPATH=src python3 -m gemini_agent_wechat status`
- `PYTHONPATH=src python3 -m gemini_agent_wechat health`
- `PYTHONPATH=src python3 -m gemini_agent_wechat smoke-test`

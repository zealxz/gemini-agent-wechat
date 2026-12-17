from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import __version__
from .bridge import WeChatBridge
from .protocol import ITEM_FILE, ITEM_IMAGE, ITEM_VIDEO, ProtocolError
from .store import DriverBusyError


def _emit(payload: Dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False))


def _read_text_arg(value: str) -> str:
    if value == "-":
        return sys.stdin.read()
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gemini-wx",
        description="Zero-server WeChat iLink bridge for Google Gemini Personal Agent.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--data-dir", type=Path, default=None, help="State directory (default: ~/.gemini-wechat)")
    parser.add_argument("--base-url", type=str, default=None, help="Override iLink API base URL")
    parser.add_argument("--cdn-url", type=str, default=None, help="Override WeChat CDN base URL")

    sub = parser.add_subparsers(dest="command", required=True)

    p_login = sub.add_parser("login", help="Fetch WeChat QR code and render PNG for inline scan")
    p_login.add_argument("--qr-out", type=Path, default=None, help="Output PNG path")
    p_login.add_argument("--force", action="store_true", help="Re-login even if session exists")

    p_confirm = sub.add_parser("confirm", help="Wait for QR scan confirmation and pre-lock owner")
    p_confirm.add_argument("--qrcode", type=str, default=None, help="Explicit QR ticket (default: stored)")
    p_confirm.add_argument("--wait", type=int, default=180, help="Wait timeout in seconds")
    p_confirm.add_argument("--qr-out", type=Path, default=None, help="Refresh QR PNG path on expiry")

    p_pair = sub.add_parser("pair", help="Open a 5-minute high-entropy pairing PIN (fallback if no ilink_user_id)")
    p_pair.add_argument("--ttl", type=int, default=300)

    sub.add_parser("owners", help="List allowlisted owners and pending unknown senders")
    p_approve = sub.add_parser("approve-sender", help="Approve an unknown sender (main chat only)")
    p_approve.add_argument("user_id")

    p_poll = sub.add_parser("poll", help="Two-phase raw poll (does not advance cursor until commit)")
    p_poll.add_argument("--no-media", action="store_true")
    p_poll.add_argument("--timeout", type=int, default=42)

    sub.add_parser("commit", help="Commit a poll cursor JSON payload from stdin")

    p_pull = sub.add_parser("pull", help="Poll, atomically commit to SQLite inbox, and claim pending burst")
    p_pull.add_argument("--no-media", action="store_true")
    p_pull.add_argument("--timeout", type=int, default=42)

    p_merge = sub.add_parser("merge-pending", help="Pre-send recheck: fold newer burst messages into active claim")
    p_merge.add_argument("claim_id")

    p_renew = sub.add_parser("renew-claim", help="Renew lease timestamp on an active claim")
    p_renew.add_argument("claim_id")

    p_finish = sub.add_parser("finish-claim", help="Mark a claimed burst as completed")
    p_finish.add_argument("claim_id")

    p_watch = sub.add_parser("watch", help="On-demand bounded warm watch loop (exits on idle or total cap)")
    p_watch.add_argument("--idle-secs", type=int, default=300)
    p_watch.add_argument("--max-secs", type=int, default=1200)
    p_watch.add_argument("--timeout", type=int, default=42)
    p_watch.add_argument("--no-media", action="store_true")

    p_send = sub.add_parser("send", help="Send a text reply (use '-' to read text from stdin)")
    p_send.add_argument("to_user_id")
    p_send.add_argument("context_token")
    p_send.add_argument("text")
    p_send.add_argument("--key", dest="idem_key", default=None)
    p_send.add_argument("--split", action="store_true", help="Auto-split long replies into natural chunks")

    p_pro = sub.add_parser("proactive", help="Proactive push using cached context_token (with tokenless fallback)")
    p_pro.add_argument("--to", dest="to_user_id", default=None, help="Target owner ID (default: primary owner)")
    p_pro.add_argument("text")
    p_pro.add_argument("--key", dest="idem_key", default=None)
    p_pro.add_argument("--split", action="store_true")

    for name, help_text in (
        ("send-image", "Send encrypted image reply"),
        ("send-file", "Send encrypted file reply"),
        ("send-video", "Send encrypted video reply"),
    ):
        pm = sub.add_parser(name, help=help_text)
        pm.add_argument("to_user_id")
        pm.add_argument("context_token")
        pm.add_argument("path", type=Path)
        pm.add_argument("--key", dest="idem_key", default=None)

    for name, help_text in (
        ("proactive-image", "Proactive encrypted image push"),
        ("proactive-file", "Proactive encrypted file push"),
        ("proactive-video", "Proactive encrypted video push"),
    ):
        pm = sub.add_parser(name, help=help_text)
        pm.add_argument("--to", dest="to_user_id", default=None)
        pm.add_argument("path", type=Path)
        pm.add_argument("--key", dest="idem_key", default=None)

    p_typing = sub.add_parser("typing", help="Toggle 'typing...' indicator")
    p_typing.add_argument("to_user_id")
    p_typing.add_argument("action", choices=["start", "stop"])

    sub.add_parser("preflight", help="Check Python, cryptography, pyzbar, network, and storage readiness")
    p_health = sub.add_parser("health", help="Inspect login, live token probe, queue backlog, and errors")
    p_health.add_argument("--offline", action="store_true")

    sub.add_parser("status", help="Offline local snapshot (no network requests)")

    p_smoke = sub.add_parser("smoke-test", help="End-to-end live check (text + 1x1 encrypted PNG to owner)")
    p_smoke.add_argument("--no-send", action="store_true")
    p_smoke.add_argument("--to", dest="to_user_id", default=None)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    cmd = args.command

    try:
        with WeChatBridge(data_dir=args.data_dir, base_url=args.base_url, cdn_base_url=args.cdn_url) as bridge:
            if cmd == "preflight":
                res, code = bridge.preflight()
                _emit(res)
                return code

            if cmd == "status":
                _emit({"status": "OK", "stats": bridge.store.stats_snapshot()})
                return 0

            if cmd == "health":
                res, code = bridge.health(offline=args.offline)
                _emit(res)
                return code

            if cmd == "smoke-test":
                res, code = bridge.smoke_test(no_send=args.no_send, target_user=args.to_user_id)
                _emit(res)
                return code

            if cmd == "owners":
                _emit(
                    {
                        "status": "OK",
                        "owners": bridge.store.list_owners(),
                        "unknown_senders": bridge.store.list_unknown_senders(),
                    }
                )
                return 0

            if cmd == "approve-sender":
                _emit(bridge.approve_unknown_sender(args.user_id))
                return 0

            if cmd == "login":
                _emit(bridge.start_login(qr_output=args.qr_out, force=args.force))
                return 0

            if cmd == "confirm":
                res = bridge.confirm_login(
                    qrcode=args.qrcode,
                    wait_secs=args.wait,
                    auto_refresh_output=args.qr_out,
                )
                _emit(res)
                return 0 if res.get("status") == "LOGIN_OK" else 1

            if cmd == "pair":
                _emit({"status": "PAIR_OPEN", **bridge.open_pairing_pin(ttl_secs=args.ttl)})
                return 0

            if cmd == "poll":
                with bridge.driver_lock():
                    res, code = bridge.poll_once(download_media=not args.no_media, timeout=args.timeout)
                _emit(res)
                return code

            if cmd == "commit":
                payload = json.load(sys.stdin)
                _emit(bridge.commit_poll(payload))
                return 0

            if cmd == "pull":
                with bridge.driver_lock():
                    res, code = bridge.pull_and_claim(download_media=not args.no_media, timeout=args.timeout)
                _emit(res)
                return code

            if cmd == "watch":
                with bridge.driver_lock():
                    res, code = bridge.watch_for_messages(
                        idle_secs=args.idle_secs,
                        max_secs=args.max_secs,
                        poll_timeout=args.timeout,
                        download_media=not args.no_media,
                    )
                _emit(res)
                return code

            if cmd == "merge-pending":
                merged = bridge.store.merge_pending_into_claim(args.claim_id)
                _emit({"status": "OK", "claim_id": args.claim_id, "added": len(merged), "messages": merged})
                return 0

            if cmd == "renew-claim":
                updated = bridge.store.renew_claim(args.claim_id)
                _emit({"status": "OK", "claim_id": args.claim_id, "renewed": updated})
                return 0

            if cmd == "finish-claim":
                updated = bridge.store.finish_claim(args.claim_id)
                _emit({"status": "OK", "claim_id": args.claim_id, "finished": updated})
                return 0

            if cmd == "send":
                res, code = bridge.send_text(
                    to_user_id=args.to_user_id,
                    text=_read_text_arg(args.text),
                    context_token=args.context_token,
                    idem_key=args.idem_key,
                    proactive=False,
                    auto_split=args.split,
                )
                _emit(res)
                return code

            if cmd == "proactive":
                target = args.to_user_id or bridge.store.primary_owner_id()
                if not target:
                    _emit({"status": "NO_OWNER", "detail": "No bound owner found"})
                    return 1
                res, code = bridge.send_text(
                    to_user_id=target,
                    text=_read_text_arg(args.text),
                    idem_key=args.idem_key,
                    proactive=True,
                    auto_split=args.split,
                )
                _emit(res)
                return code

            if cmd in ("send-image", "send-file", "send-video"):
                item_type = {"send-image": ITEM_IMAGE, "send-file": ITEM_FILE, "send-video": ITEM_VIDEO}[cmd]
                res, code = bridge.send_media(
                    to_user_id=args.to_user_id,
                    file_path=args.path,
                    item_type=item_type,
                    context_token=args.context_token,
                    idem_key=args.idem_key,
                    proactive=False,
                )
                _emit(res)
                return code

            if cmd in ("proactive-image", "proactive-file", "proactive-video"):
                target = args.to_user_id or bridge.store.primary_owner_id()
                if not target:
                    _emit({"status": "NO_OWNER", "detail": "No bound owner found"})
                    return 1
                item_type = {
                    "proactive-image": ITEM_IMAGE,
                    "proactive-file": ITEM_FILE,
                    "proactive-video": ITEM_VIDEO,
                }[cmd]
                res, code = bridge.send_media(
                    to_user_id=target,
                    file_path=args.path,
                    item_type=item_type,
                    idem_key=args.idem_key,
                    proactive=True,
                )
                _emit(res)
                return code

            if cmd == "typing":
                res, code = bridge.set_typing(args.to_user_id, args.action)
                _emit(res)
                return code

    except DriverBusyError as exc:
        _emit({"status": "BUSY", "detail": str(exc)})
        return 4
    except ProtocolError as exc:
        _emit({"status": exc.code, "detail": str(exc)})
        return 2 if exc.code in ("NO_TOKEN", "AUTH_REQUIRED") else 1
    except Exception as exc:
        _emit({"status": "ERROR", "kind": type(exc).__name__, "detail": str(exc)})
        return 1

    return 2


def entrypoint() -> None:
    sys.exit(main(sys.argv[1:]))

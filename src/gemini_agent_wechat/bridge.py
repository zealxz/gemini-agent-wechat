from __future__ import annotations

import base64
import os
import secrets
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from .client import ILinkClient
from .media import download_media_item, upload_media_file
from .protocol import (
    DEFAULT_BOT_TYPE,
    DEFAULT_CDN_BASE_URL,
    ITEM_FILE,
    ITEM_IMAGE,
    ITEM_KIND_NAMES,
    ITEM_TEXT,
    ITEM_VIDEO,
    ITEM_VOICE,
    ProtocolError,
    build_item_send_body,
    build_text_send_body,
    classify_send_response,
    describe_media_item,
    extract_error_code,
    extract_ref_metadata,
    generate_client_id,
    needs_tokenless_retry,
    normalize_base_url,
    split_outbound_chunks,
    validate_outbound_text,
)
from .qr import save_qr_png
from .store import BridgeStore, DriverLock, LedgerCorruptError

TOKEN_STALE_WINDOW = 3600
TYPING_TICKET_TTL = 540
PAIR_PIN_TTL = 300

# 1x1 透明 PNG，用于 smoke-test 验证真实加密 CDN 上传通道
_SMOKE_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


def default_data_dir() -> Path:
    env = os.environ.get("GEMINI_WECHAT_HOME")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".gemini-wechat"


class WeChatBridge:
    def __init__(
        self,
        data_dir: Optional[Path] = None,
        base_url: Optional[str] = None,
        cdn_base_url: Optional[str] = None,
    ) -> None:
        self.data_dir = data_dir or default_data_dir()
        self.store = BridgeStore(self.data_dir)
        stored_base = self.store.get_kv("baseurl")
        self.base_url = normalize_base_url(base_url or stored_base)
        self.cdn_base_url = (cdn_base_url or os.environ.get("GEMINI_WECHAT_CDN_URL") or DEFAULT_CDN_BASE_URL).rstrip("/")
        self.client = ILinkClient(self.base_url)

    def close(self) -> None:
        self.store.close()

    def __enter__(self) -> "WeChatBridge":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def driver_lock(self) -> DriverLock:
        return DriverLock(self.data_dir / "driver.lock")

    # --- Token Stale Backoff (-14) ---

    def _note_token_stale(self) -> Tuple[str, int]:
        now = int(time.time())
        first_raw = self.store.get_kv("token_stale_since")
        first = int(first_raw) if first_raw.isdigit() else now
        if not first_raw:
            self.store.set_kv(token_stale_since=str(first))
        if now - first < TOKEN_STALE_WINDOW:
            return "TOKEN_STALE", 3
        self.store.delete_kv("token_stale_since")
        return "TOKEN_EXPIRED", 2

    def _clear_token_stale(self) -> None:
        self.store.delete_kv("token_stale_since")

    def _require_token(self) -> str:
        token = self.store.get_kv("bot_token")
        if not token:
            raise ProtocolError("NO_TOKEN", "Not logged in: run login + confirm first")
        return token

    # --- QR Login & Owner Pre-Lock ---

    def start_login(
        self,
        qr_output: Optional[Path] = None,
        bot_type: int = DEFAULT_BOT_TYPE,
        force: bool = False,
    ) -> Dict[str, Any]:
        if self.store.get_kv("bot_token") and not force:
            return {
                "status": "ALREADY_LOGGED_IN",
                "primary_owner": self.store.primary_owner_id(),
            }
        data = self.client.fetch_login_qrcode(bot_type=bot_type)
        err = extract_error_code(data)
        if err != 0 or not data.get("qrcode"):
            raise ProtocolError("QR_FETCH_FAILED", f"Failed to fetch login QR: {data}", err)

        qrcode_id = str(data["qrcode"])
        qr_content = str(data.get("qrcode_img_content") or "")
        out_path = qr_output or (self.data_dir / "wx_login_qr.png")
        qr_verified = False

        if qr_content.startswith("data:image/"):
            _, b64_part = qr_content.split(",", 1)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(base64.b64decode(b64_part))
        elif qr_content:
            _, qr_verified = save_qr_png(qr_content, out_path, scale=10, border=4, verify=True)
        else:
            raise ProtocolError("INVALID_QR_CONTENT", "Server returned empty qrcode_img_content")

        self.store.set_kv(qr_ticket=qrcode_id, qr_issued_at=str(int(time.time())))
        return {
            "status": "SCAN_REQUIRED",
            "qrcode": qrcode_id,
            "qr_image": str(out_path),
            "qr_verified": qr_verified,
            "expires_in_secs": 180,
            "hint": "Scan with your primary WeChat app (avoid cloned/dual WeChat apps) within 3 minutes.",
        }

    def confirm_login(
        self,
        qrcode: Optional[str] = None,
        wait_secs: int = 180,
        auto_refresh_output: Optional[Path] = None,
        max_refreshes: int = 2,
    ) -> Dict[str, Any]:
        ticket = qrcode or self.store.get_kv("qr_ticket")
        if not ticket:
            raise ProtocolError("LOGIN_REQUIRED", "No active QR ticket; run login first")

        deadline = time.time() + max(1, wait_secs)
        refreshes = 0
        while time.time() < deadline:
            st = self.client.get_qrcode_status(ticket, timeout=35)
            status = str(st.get("status") or "")
            if status == "confirmed" or (status == "binded" and st.get("bot_token")):
                bot_token = str(st.get("bot_token") or "")
                if not bot_token:
                    raise ProtocolError("LOGIN_NO_TOKEN", "Server confirmed scan without bot_token")
                new_base = normalize_base_url(st.get("baseurl") or self.base_url)
                self.base_url = new_base
                self.client = ILinkClient(new_base)

                updates = {
                    "bot_token": bot_token,
                    "baseurl": new_base,
                    "ilink_bot_id": str(st.get("ilink_bot_id") or ""),
                    "login_at": str(int(time.time())),
                    "paused": "0",
                }
                self.store.set_kv(**updates)
                self.store.delete_kv("qr_ticket", "qr_issued_at", "token_stale_since")

                # 优先使用登录回包返回的 ilink_user_id 直接预锁主人，避免首次发信抢占窗口
                prelocked_owner = str(st.get("ilink_user_id") or "").strip()
                if prelocked_owner:
                    self.store.add_owner(prelocked_owner, is_primary=True, source="qr_login")
                    return {
                        "status": "LOGIN_OK",
                        "baseurl": new_base,
                        "owner_bound": True,
                        "owner_id": prelocked_owner,
                        "binding_mode": "qr_prelock",
                        "next_step": "Run one `pull` (getupdates) call so WeChat flips from Unconnected to Connected, then test proactive push or reply.",
                    }

                pair_info = self.open_pairing_pin()
                return {
                    "status": "LOGIN_OK",
                    "baseurl": new_base,
                    "owner_bound": False,
                    "binding_mode": "pin_required",
                    "pair": pair_info,
                }

            if status == "expired":
                if auto_refresh_output is not None and refreshes < max_refreshes:
                    refreshes += 1
                    refreshed = self.start_login(qr_output=auto_refresh_output, force=True)
                    ticket = refreshed["qrcode"]
                    continue
                return {"status": "QR_EXPIRED"}

            if status == "canceled":
                return {"status": "LOGIN_CANCELED"}

            if status in ("need_verify", "verify", "verify_code") or st.get("verify_url"):
                return {
                    "status": "VERIFY_REQUIRED",
                    "verify_url": st.get("verify_url", ""),
                }

            if wait_secs <= 2:
                return {"status": "WAIT_SCAN", "raw_status": status or "wait"}
            time.sleep(2)

        return {"status": "LOGIN_TIMEOUT"}

    def open_pairing_pin(self, ttl_secs: int = PAIR_PIN_TTL) -> Dict[str, Any]:
        pin = f"BIND-{secrets.token_hex(4).upper()}"
        expires_at = int(time.time()) + ttl_secs
        self.store.set_kv(pair_pin=pin, pair_expires_at=str(expires_at))
        return {"pin": pin, "expires_at": expires_at, "ttl_secs": ttl_secs}

    def approve_unknown_sender(self, user_id: str) -> Dict[str, Any]:
        self.store.add_owner(user_id, is_primary=False, source="main_chat_approval")
        return {"status": "APPROVED", "user_id": user_id, "owners": sorted(self.store.owner_ids())}

    # --- Two-Phase Poll & Commit ---

    def poll_once(
        self,
        download_media: bool = True,
        timeout: int = 42,
    ) -> Tuple[Dict[str, Any], int]:
        token = self._require_token()
        cursor = self.store.get_kv("cursor")
        try:
            data = self.client.get_updates(token=token, cursor=cursor, timeout=timeout)
        except ProtocolError as exc:
            self.store.set_kv(last_poll_error=f"{exc.code}: {exc}")
            if exc.code == "AUTH_REQUIRED":
                return {"status": "TOKEN_EXPIRED", "detail": str(exc)}, 2
            return {"status": "POLL_ERROR", "code": exc.code, "detail": str(exc)}, 1

        err_code = extract_error_code(data)
        if err_code == -14:
            status_name, exit_code = self._note_token_stale()
            return {"status": status_name}, exit_code
        if err_code != 0:
            self.store.set_kv(last_poll_error=f"ILINK_ERROR_{err_code}")
            return {"status": "POLL_ERROR", "code": f"ILINK_ERROR_{err_code}"}, 1

        self._clear_token_stale()
        self.store.set_kv(last_poll_at=str(int(time.time())), last_poll_error="")

        new_cursor = str(data.get("get_updates_buf") or cursor)
        new_sync_buf = str(data.get("sync_buf") or "")
        fresh, new_ids = self.store.filter_unseen(data.get("msgs") or [])

        owners = self.store.owner_ids()
        pair_pin = self.store.get_kv("pair_pin")
        pair_expires = int(self.store.get_kv("pair_expires_at", "0") or 0)
        now = int(time.time())

        delivered: List[Dict[str, Any]] = []
        filtered_senders: List[str] = []
        echo_ids: Set[str] = set()
        batch_quotes: Dict[str, Dict[str, Any]] = {}

        for raw in fresh:
            msg_type = raw.get("message_type")
            msg_id = raw.get("message_id")

            # 机器人自发消息回声：用于确认送达与填充本地引用缓存，绝不入站唤醒
            if msg_type == 2:
                if msg_id is not None:
                    echo_ids.add(str(msg_id))
                    parts, kind = self._extract_quote_preview(raw.get("item_list") or [])
                    if parts:
                        self.store.upsert_quote(str(msg_id), "bot", kind, "\n".join(parts))
                continue

            if msg_type != 1:
                continue
            if raw.get("group_id") or raw.get("room_id"):
                continue

            from_id = str(raw.get("from_user_id") or "").strip()
            if not from_id:
                continue

            # 若尚未绑定主人且存在有效高熵配对码，校验精确文本完成首次绑定
            if not owners and pair_pin and now < pair_expires:
                joined_text = self._extract_plain_text(raw.get("item_list") or [])
                if joined_text.strip() == pair_pin:
                    self.store.add_owner(from_id, is_primary=True, source="pin_pair")
                    self.store.delete_kv("pair_pin", "pair_expires_at")
                    owners.add(from_id)
                    ctx = str(raw.get("context_token") or "")
                    if ctx:
                        self.store.upsert_contact_context(from_id, ctx)
                    continue

            if from_id not in owners:
                self.store.note_unknown_sender(from_id)
                filtered_senders.append(from_id)
                continue

            ctx = str(raw.get("context_token") or "")
            if ctx:
                self.store.upsert_contact_context(from_id, ctx)

            cache_parts: List[str] = []
            cache_kind = "text"
            cache_media: Optional[str] = None

            items = raw.get("item_list") or []
            for item_idx, item in enumerate(items):
                item_type = int(item.get("type") or 0)
                kind = ITEM_KIND_NAMES.get(item_type, f"unknown_{item_type}")
                if msg_id is not None:
                    entry_mid = str(msg_id) if item_idx == 0 else f"{msg_id}#{item_idx}"
                else:
                    entry_mid = generate_client_id("in")
                entry: Dict[str, Any] = {
                    "message_id": entry_mid,
                    "from_user_id": from_id,
                    "context_token": ctx,
                    "kind": kind,
                }
                if item_type == ITEM_TEXT:
                    txt = str((item.get("text_item") or {}).get("text") or "")
                    entry["text"] = txt
                    if txt:
                        cache_parts.append(txt)
                elif item_type == ITEM_VOICE:
                    voice_item = item.get("voice_item") or {}
                    txt = str(voice_item.get("text") or "")
                    entry["text"] = txt
                    entry["voice_duration_ms"] = int(voice_item.get("playtime") or 0)
                    if txt:
                        cache_parts.append(txt)
                        cache_kind = "voice"
                    if download_media:
                        try:
                            saved = download_media_item(
                                item, item_type, self.store.media_dir, cdn_base_url=self.cdn_base_url
                            )
                            entry["media_path"] = str(saved)
                            cache_media = str(saved)
                        except Exception as exc:
                            entry["media_error"] = str(exc)[:120]
                elif item_type in (ITEM_IMAGE, ITEM_FILE, ITEM_VIDEO):
                    if item_type == ITEM_FILE:
                        entry["file_name"] = str((item.get("file_item") or {}).get("file_name") or "")
                    cache_parts.append(describe_media_item(item_type, item))
                    cache_kind = kind
                    if download_media:
                        try:
                            saved = download_media_item(
                                item, item_type, self.store.media_dir, cdn_base_url=self.cdn_base_url
                            )
                            entry["media_path"] = str(saved)
                            cache_media = str(saved)
                        except Exception as exc:
                            entry["media_error"] = str(exc)[:120]
                else:
                    entry["text"] = f"[unsupported message item type {item_type}]"

                ref_msg_id, ref_svr_id, fragment = extract_ref_metadata(item.get("ref_msg"))
                if ref_msg_id or ref_svr_id or fragment:
                    resolved = (
                        batch_quotes.get(ref_msg_id)
                        if ref_msg_id and ref_msg_id in batch_quotes
                        else self.store.lookup_quote(ref_msg_id, ref_svr_id)
                    )
                    if resolved:
                        if resolved.get("text"):
                            entry["quoted_text"] = resolved["text"]
                        entry["quoted_kind"] = resolved.get("kind", "text")
                        if resolved.get("media_path"):
                            entry["quoted_media_path"] = resolved["media_path"]
                    if fragment:
                        entry["quoted_fragment"] = fragment
                delivered.append(entry)

            if msg_id is not None and (cache_parts or cache_media):
                quote_text = "\n".join(cache_parts)
                batch_quotes[str(msg_id)] = {
                    "text": quote_text,
                    "kind": cache_kind,
                    "media_path": cache_media,
                }
                self.store.upsert_quote(
                    str(msg_id),
                    "user",
                    cache_kind,
                    quote_text,
                    media_path=cache_media,
                )

        self.store.reconcile_delivery_echoes(echo_ids)
        return (
            {
                "status": "OK",
                "msgs": delivered,
                "filtered": {
                    "dropped": len(filtered_senders),
                    "senders": sorted(set(filtered_senders)),
                },
                "commit": {
                    "cursor": new_cursor,
                    "sync_buf": new_sync_buf,
                    "ids": new_ids,
                },
            },
            0,
        )

    def commit_poll(self, commit_payload: Dict[str, Any], inbox_entries: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        ids = commit_payload.get("ids") or []
        if not isinstance(ids, list):
            raise ValueError("commit payload 'ids' must be a list")
        cursor = commit_payload.get("cursor")
        sync_buf = commit_payload.get("sync_buf")
        self.store.commit_poll(ids=ids, cursor=cursor, sync_buf=sync_buf, inbox_entries=inbox_entries)
        return {"status": "COMMIT_OK", "committed_ids": len(ids)}

    def pull_and_claim(self, download_media: bool = True, timeout: int = 42) -> Tuple[Dict[str, Any], int]:
        # 适合 Gemini PA 定时巡检与按需值守：先检查积压，再单次长轮询落盘提交并原子认领
        existing = self.store.claim_pending_burst()
        if existing is not None:
            return {"status": "MESSAGES", **existing}, 0

        res, code = self.poll_once(download_media=download_media, timeout=timeout)
        if code != 0:
            return res, code

        msgs = res.get("msgs") or []
        self.commit_poll(res["commit"], inbox_entries=msgs)
        if not msgs:
            return {"status": "NO_NEW_MESSAGES", "filtered": res["filtered"]}, 0

        batch = self.store.claim_pending_burst()
        if batch is None:
            return {"status": "NO_NEW_MESSAGES"}, 0
        # 立即点亮「正在输入」状态（装饰性能力，失败忽略）
        try:
            self.set_typing(batch["from_user_id"], "start")
        except Exception:
            pass
        return {"status": "MESSAGES", **batch}, 0

    def watch_for_messages(
        self,
        idle_secs: int = 300,
        max_secs: int = 1200,
        poll_timeout: int = 42,
        download_media: bool = True,
    ) -> Tuple[Dict[str, Any], int]:
        # 按需短时热聊守候：到达新消息立即返回批次，空闲超窗或到总上限优雅退出
        now = time.monotonic()
        deadline = now + min(max(1, idle_secs), max(1, max_secs))
        hard_cap = now + max(1, max_secs)

        while True:
            res, code = self.pull_and_claim(download_media=download_media, timeout=poll_timeout)
            if code != 0:
                return res, code
            if res.get("status") == "MESSAGES":
                return res, 0
            now = time.monotonic()
            if now >= hard_cap:
                return {"status": "TOTAL_CAP"}, 0
            if now >= deadline:
                return {"status": "IDLE_TIMEOUT"}, 0

    # --- Outbound Text & Proactive Push ---

    def send_text(
        self,
        to_user_id: str,
        text: str,
        context_token: Optional[str] = None,
        idem_key: Optional[str] = None,
        proactive: bool = False,
        auto_split: bool = False,
    ) -> Tuple[Dict[str, Any], int]:
        token = self._require_token()
        err_kind = validate_outbound_text(text)
        if err_kind is not None:
            self.store.record_audit("proactive" if proactive else "send", to_user_id, None, "refused", error=err_kind)
            return {"status": "REFUSED", "error": err_kind}, 1

        if auto_split and len(text.strip()) > 1800:
            parts = split_outbound_chunks(text, max_chars=1800)
            sent_ids: List[str] = []
            for idx, part in enumerate(parts, start=1):
                part_key = f"{idem_key}-{idx}" if idem_key else None
                res, code = self.send_text(
                    to_user_id=to_user_id,
                    text=part,
                    context_token=context_token,
                    idem_key=part_key,
                    proactive=proactive,
                    auto_split=False,
                )
                if code != 0:
                    return res, code
                if res.get("message_id"):
                    sent_ids.append(str(res["message_id"]))
            return {"status": "SEND_OK", "parts": len(parts), "message_ids": sent_ids}, 0

        direction = "proactive" if proactive else "send"
        if proactive and not context_token:
            # 实机已验证无 context_token 时线上通道同样放行主动推送：有缓存则优先携带，无缓存则直接无 token 发送
            contact = self.store.get_contact(to_user_id)
            context_token = (contact or {}).get("context_token") or None

        client_id = generate_client_id()
        if idem_key:
            try:
                client_id, already_sent = self.store.resolve_send_intent(idem_key, direction, to_user_id, client_id)
            except LedgerCorruptError as exc:
                self.store.record_audit(direction, to_user_id, None, "ledger_error", error="LedgerCorruptError")
                return {"status": "LEDGER_CORRUPT", "detail": str(exc)}, 1
            if already_sent:
                return {"status": "SEND_ALREADY_SENT", "client_id": client_id}, 0

        body = build_text_send_body(to_user_id, text, client_id, context_token=context_token)
        data, outcome, err_detail = self._dispatch_send(direction, to_user_id, client_id, token, body, retry_net=not proactive)

        if outcome == "token_stale":
            st_name, st_code = self._note_token_stale()
            return {"status": st_name}, st_code

        # 主动推送若携带缓存 context_token 却命中过期错误，去 token 复用同一 client_id 兜底重试一次
        if proactive and context_token and outcome != "ok" and data is not None and needs_tokenless_retry(data):
            fallback_body = build_text_send_body(to_user_id, text, client_id, context_token=None)
            data, outcome, err_detail = self._dispatch_send(
                direction, to_user_id, client_id, token, fallback_body, retry_net=False, attempt_offset=1
            )
            if outcome == "token_stale":
                st_name, st_code = self._note_token_stale()
                return {"status": st_name}, st_code

        if outcome != "ok":
            return {"status": "SEND_FAILED", "reason": outcome, "detail": err_detail}, 1

        msg_id = str((data or {}).get("message_id") or "")
        if idem_key:
            try:
                self.store.mark_send_ledger_sent(idem_key, client_id, msg_id)
            except LedgerCorruptError as exc:
                self.store.record_audit(direction, to_user_id, client_id, "ledger_error", error="LedgerWriteFailed")
                return {"status": "LEDGER_WRITE_FAILED", "detail": str(exc)}, 1

        if msg_id:
            self.store.upsert_quote(msg_id, "bot", "text", text)
            self.store.record_delivery_pending(msg_id, to_user_id, client_id, "text")
        self._clear_token_stale()
        return {"status": "PROACTIVE_OK" if proactive else "SEND_OK", "message_id": msg_id, "client_id": client_id}, 0

    def send_media(
        self,
        to_user_id: str,
        file_path: Path,
        item_type: int,
        context_token: Optional[str] = None,
        idem_key: Optional[str] = None,
        proactive: bool = False,
    ) -> Tuple[Dict[str, Any], int]:
        token = self._require_token()
        direction = "proactive_media" if proactive else "media"
        if proactive and not context_token:
            contact = self.store.get_contact(to_user_id)
            context_token = (contact or {}).get("context_token") or None

        client_id = generate_client_id()
        if idem_key:
            try:
                client_id, already_sent = self.store.resolve_send_intent(idem_key, direction, to_user_id, client_id)
            except LedgerCorruptError as exc:
                self.store.record_audit(direction, to_user_id, None, "ledger_error", error="LedgerCorruptError")
                return {"status": "LEDGER_CORRUPT", "detail": str(exc)}, 1
            if already_sent:
                return {"status": "SEND_ALREADY_SENT", "client_id": client_id}, 0

        try:
            item = upload_media_file(
                self.client,
                token=token,
                to_user_id=to_user_id,
                file_path=file_path,
                item_type=item_type,
                cdn_base_url=self.cdn_base_url,
            )
        except Exception as exc:
            self.store.record_audit(direction, to_user_id, client_id, "upload_error", error=type(exc).__name__)
            return {"status": "UPLOAD_FAILED", "detail": str(exc)}, 1

        body = build_item_send_body(to_user_id, item, client_id, context_token=context_token)
        data, outcome, err_detail = self._dispatch_send(direction, to_user_id, client_id, token, body, retry_net=False)
        if outcome == "token_stale":
            st_name, st_code = self._note_token_stale()
            return {"status": st_name}, st_code

        if proactive and context_token and outcome != "ok" and data is not None and needs_tokenless_retry(data):
            fallback_body = build_item_send_body(to_user_id, item, client_id, context_token=None)
            data, outcome, err_detail = self._dispatch_send(
                direction, to_user_id, client_id, token, fallback_body, retry_net=False, attempt_offset=1
            )
            if outcome == "token_stale":
                st_name, st_code = self._note_token_stale()
                return {"status": st_name}, st_code

        if outcome != "ok":
            return {"status": "SEND_FAILED", "reason": outcome, "detail": err_detail}, 1

        msg_id = str((data or {}).get("message_id") or "")
        if idem_key:
            try:
                self.store.mark_send_ledger_sent(idem_key, client_id, msg_id)
            except LedgerCorruptError as exc:
                return {"status": "LEDGER_WRITE_FAILED", "detail": str(exc)}, 1

        if msg_id:
            kind = ITEM_KIND_NAMES.get(item_type, "file")
            self.store.upsert_quote(msg_id, "bot", kind, file_path.name, media_path=str(file_path))
            self.store.record_delivery_pending(msg_id, to_user_id, client_id, kind)
        self._clear_token_stale()
        return {"status": "PROACTIVE_OK" if proactive else "SEND_OK", "message_id": msg_id, "client_id": client_id}, 0

    def _dispatch_send(
        self,
        direction: str,
        to_user_id: str,
        client_id: str,
        token: str,
        body: Dict[str, Any],
        retry_net: bool,
        attempt_offset: int = 0,
    ) -> Tuple[Optional[Dict[str, Any]], str, str]:
        attempts = (1, 2) if retry_net else (1,)
        last_err = ""
        for attempt in attempts:
            t0 = time.monotonic()
            try:
                data = self.client.send_message(token=token, body=body, timeout=40)
            except ProtocolError as exc:
                elapsed_ms = int((time.monotonic() - t0) * 1000)
                self.store.record_audit(
                    direction, to_user_id, client_id, "exception", error=exc.code, attempt=attempt + attempt_offset, elapsed_ms=elapsed_ms
                )
                last_err = str(exc)
                if retry_net and attempt == 1 and exc.code in ("NETWORK_RETRY", "TIMEOUT"):
                    time.sleep(2)
                    continue
                return None, "network_error", last_err

            elapsed_ms = int((time.monotonic() - t0) * 1000)
            outcome = classify_send_response(data, require_message_id=True)
            self.store.record_audit(
                direction,
                to_user_id,
                client_id,
                "ok" if outcome == "ok" else outcome,
                error=None if outcome == "ok" else str(data)[:160],
                attempt=attempt + attempt_offset,
                elapsed_ms=elapsed_ms,
            )
            return data, outcome, str(data)[:200]
        return None, "network_error", last_err

    # --- Typing Indicator ---

    def _resolve_typing_ticket(self, user_id: str, token: str, force: bool = False) -> Optional[str]:
        contact = self.store.get_contact(user_id) or {}
        now = int(time.time())
        if not force and contact.get("typing_ticket") and now - int(contact.get("typing_ticket_at") or 0) < TYPING_TICKET_TTL:
            return str(contact["typing_ticket"])
        ctx = contact.get("context_token")
        if not ctx:
            return None
        data = self.client.get_config(token=token, user_id=user_id, context_token=str(ctx), timeout=20)
        ticket = data.get("typing_ticket")
        if ticket:
            self.store.save_typing_ticket(user_id, str(ticket))
            return str(ticket)
        return None

    def set_typing(self, user_id: str, action: str) -> Tuple[Dict[str, Any], int]:
        status_code = {"start": 1, "stop": 2}.get(action)
        if status_code is None:
            return {"status": "BAD_TYPING_ACTION"}, 2
        token = self._require_token()
        ticket = self._resolve_typing_ticket(user_id, token, force=False)
        if not ticket:
            return {"status": "NO_TYPING_TICKET"}, 1
        data = self.client.send_typing(token, user_id, ticket, status_code)
        if extract_error_code(data) != 0:
            ticket = self._resolve_typing_ticket(user_id, token, force=True)
            if not ticket:
                return {"status": "NO_TYPING_TICKET"}, 1
            data = self.client.send_typing(token, user_id, ticket, status_code)
            if extract_error_code(data) != 0:
                return {"status": "TYPING_FAILED", "detail": str(data)[:160]}, 1
        return {"status": "TYPING_OK"}, 0

    # --- Diagnostics: Preflight, Health, Smoke Test ---

    def preflight(self) -> Tuple[Dict[str, Any], int]:
        checks: List[Dict[str, Any]] = []
        checks.append({"name": "python", "ok": sys.version_info >= (3, 8), "detail": sys.version.split()[0]})
        try:
            import cryptography

            checks.append({"name": "cryptography", "ok": True, "detail": cryptography.__version__})
        except ImportError:
            checks.append({"name": "cryptography", "ok": False, "detail": "not installed"})
        try:
            import pyzbar  # noqa: F401

            checks.append({"name": "pyzbar_verify", "ok": True, "detail": "available"})
        except ImportError:
            checks.append({"name": "pyzbar_verify", "ok": True, "detail": "optional (skipped)"})
        net_ok, net_detail = self.client.probe_reachability(timeout=8)
        checks.append({"name": "ilink_network", "ok": net_ok, "detail": f"{self.base_url} ({net_detail})"})
        writable = self.data_dir.is_dir() and os.access(self.data_dir, os.W_OK)
        checks.append({"name": "data_dir", "ok": writable, "detail": str(self.data_dir)})
        failed = [c["name"] for c in checks if not c["ok"]]
        return {"status": "PREFLIGHT_FAILED" if failed else "PREFLIGHT_OK", "checks": checks}, (1 if failed else 0)

    def health(self, offline: bool = False) -> Tuple[Dict[str, Any], int]:
        snap = self.store.stats_snapshot()
        warnings: List[str] = []
        problems: List[str] = []

        token = self.store.get_kv("bot_token")
        owner = self.store.primary_owner_id()
        if not token:
            problems.append("not logged in")
        if not owner:
            warnings.append("no owner bound")

        probe = "skipped"
        if token and not offline and owner:
            contact = self.store.get_contact(owner) or {}
            ctx = contact.get("context_token")
            if ctx:
                try:
                    data = self.client.get_config(token=token, user_id=owner, context_token=str(ctx), timeout=12)
                    if data.get("typing_ticket"):
                        probe = "ok"
                    elif extract_error_code(data) == -14:
                        probe = "token_expired"
                        problems.append("token expired (getconfig -14)")
                    else:
                        probe = "unclear"
                        warnings.append(f"unclear getconfig response: {str(data)[:80]}")
                except Exception as exc:
                    probe = f"error:{type(exc).__name__}"
                    warnings.append(f"live probe failed: {exc}")
            else:
                probe = "no_context_token"

        verdict = "BAD" if problems else ("WARNINGS" if warnings else "OK")
        exit_code = 2 if problems else (1 if warnings else 0)
        return {
            "verdict": verdict,
            "probe": probe,
            "warnings": warnings,
            "problems": problems,
            "stats": snap,
        }, exit_code

    def smoke_test(self, no_send: bool = False, target_user: Optional[str] = None) -> Tuple[Dict[str, Any], int]:
        results: List[Dict[str, Any]] = []
        owner = target_user or self.store.primary_owner_id()
        health_res, health_code = self.health(offline=False)
        results.append({"leg": "health", "status": "FAIL" if health_code == 2 else "PASS", "detail": health_res["verdict"]})

        if no_send or not owner:
            results.append({"leg": "proactive_text", "status": "SKIP", "detail": "--no-send or no owner"})
            results.append({"leg": "proactive_image", "status": "SKIP", "detail": "--no-send or no owner"})
        else:
            txt_res, txt_code = self.send_text(
                owner,
                "Smoke test from gemini-agent-wechat (text + 1x1 test image).",
                proactive=True,
            )
            results.append({"leg": "proactive_text", "status": "PASS" if txt_code == 0 else "FAIL", "detail": txt_res["status"]})
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
                tf.write(_SMOKE_PNG)
                tmp_png = Path(tf.name)
            try:
                img_res, img_code = self.send_media(owner, tmp_png, ITEM_IMAGE, proactive=True)
                results.append(
                    {"leg": "proactive_image", "status": "PASS" if img_code == 0 else "FAIL", "detail": img_res["status"]}
                )
            finally:
                tmp_png.unlink(missing_ok=True)

        failed = [r["leg"] for r in results if r["status"] == "FAIL"]
        return {"status": "SMOKE_FAILED" if failed else "SMOKE_OK", "results": results}, (1 if failed else 0)

    # --- Helpers ---

    @staticmethod
    def _extract_plain_text(items: List[Dict[str, Any]]) -> str:
        parts = [
            str((item.get("text_item") or {}).get("text") or "")
            for item in items
            if int(item.get("type") or 0) == ITEM_TEXT
        ]
        return "\n".join(p for p in parts if p)

    @staticmethod
    def _extract_quote_preview(items: List[Dict[str, Any]]) -> Tuple[List[str], str]:
        parts: List[str] = []
        first_kind = "text"
        for item in items:
            t = int(item.get("type") or 0)
            if t == ITEM_TEXT:
                txt = str((item.get("text_item") or {}).get("text") or "")
                if txt:
                    parts.append(txt)
            elif t in (ITEM_IMAGE, ITEM_FILE, ITEM_VIDEO):
                if not parts:
                    first_kind = ITEM_KIND_NAMES.get(t, "file")
                parts.append(describe_media_item(t, item))
        return parts, first_kind

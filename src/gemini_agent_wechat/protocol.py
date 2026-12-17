from __future__ import annotations

import base64
import secrets
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_BASE_URL = "https://ilinkai.weixin.qq.com"
DEFAULT_CDN_BASE_URL = "https://novac2c.cdn.weixin.qq.com/c2c"
DEFAULT_BOT_TYPE = 3
CHANNEL_VERSION = "2.4.10"
ILINK_APP_ID = "bot"
ILINK_APP_CLIENT_VERSION = "132097"

# 消息内容枚举（与 getuploadurl 的 media_type 枚举存在差异，禁止混用）
ITEM_TEXT = 1
ITEM_IMAGE = 2
ITEM_VOICE = 3
ITEM_FILE = 4
ITEM_VIDEO = 5

ITEM_KIND_NAMES: Dict[int, str] = {
    ITEM_TEXT: "text",
    ITEM_IMAGE: "image",
    ITEM_VOICE: "voice",
    ITEM_FILE: "file",
    ITEM_VIDEO: "video",
}

ITEM_PAYLOAD_KEYS: Dict[int, str] = {
    ITEM_IMAGE: "image_item",
    ITEM_VOICE: "voice_item",
    ITEM_FILE: "file_item",
    ITEM_VIDEO: "video_item",
}

# getuploadurl 接口专用 media_type 映射：1=IMG, 2=VID, 3=FILE, 4=VOICE
UPLOAD_MEDIA_TYPE: Dict[int, int] = {
    ITEM_IMAGE: 1,
    ITEM_VIDEO: 2,
    ITEM_FILE: 3,
    ITEM_VOICE: 4,
}


class ProtocolError(Exception):
    def __init__(self, code: str, message: str, raw_code: Optional[int] = None) -> None:
        super().__init__(message)
        self.code = code
        self.raw_code = raw_code


def normalize_base_url(base_url: Optional[str]) -> str:
    url = (base_url or "").strip().rstrip("/")
    return url if url else DEFAULT_BASE_URL


def build_headers(token: Optional[str] = None, include_app_meta: bool = True) -> Dict[str, str]:
    uin = str(secrets.randbits(32))
    headers = {
        "Content-Type": "application/json",
        "AuthorizationType": "ilink_bot_token",
        "X-WECHAT-UIN": base64.b64encode(uin.encode("ascii")).decode("ascii"),
    }
    if include_app_meta:
        headers["iLink-App-Id"] = ILINK_APP_ID
        headers["iLink-App-ClientVersion"] = ILINK_APP_CLIENT_VERSION
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def base_info() -> Dict[str, str]:
    return {"channel_version": CHANNEL_VERSION}


def generate_client_id(prefix: str = "gawx") -> str:
    return f"{prefix}-{secrets.token_hex(12)}"


def validate_outbound_text(text: Optional[str]) -> Optional[str]:
    # 阻断空消息与以 -- 开头的 CLI 标志误传为正文
    if text is None or text.strip() == "":
        return "EMPTY_TEXT"
    if text.strip().startswith("--"):
        return "FLAG_LIKE_TEXT"
    return None


def extract_error_code(data: Dict[str, Any]) -> int:
    for field in ("code", "ret", "errcode"):
        val = data.get(field)
        if val is not None and val != 0:
            try:
                return int(val)
            except (TypeError, ValueError):
                return -1
    return 0


def classify_send_response(data: Dict[str, Any], require_message_id: bool = True) -> str:
    err_code = extract_error_code(data)
    if err_code == -14:
        return "token_stale"
    if err_code != 0:
        return "app_error"
    if require_message_id and not data.get("message_id"):
        return "silent_drop"
    return "ok"


def needs_tokenless_retry(data: Dict[str, Any]) -> bool:
    if classify_send_response(data, require_message_id=True) != "ok":
        return True
    if data.get("ret") == -2:
        return True
    return "prepare failed" in str(data.get("errmsg", "")).lower()


def build_text_send_body(
    to_user_id: str,
    text: str,
    client_id: str,
    context_token: Optional[str] = None,
) -> Dict[str, Any]:
    msg: Dict[str, Any] = {
        "from_user_id": "",
        "to_user_id": to_user_id,
        "client_id": client_id,
        "message_type": 2,
        "message_state": 2,
        "item_list": [{"type": ITEM_TEXT, "text_item": {"text": text}}],
    }
    if context_token:
        msg["context_token"] = context_token
    return {"msg": msg, "base_info": base_info()}


def build_item_send_body(
    to_user_id: str,
    item: Dict[str, Any],
    client_id: str,
    context_token: Optional[str] = None,
) -> Dict[str, Any]:
    msg: Dict[str, Any] = {
        "from_user_id": "",
        "to_user_id": to_user_id,
        "client_id": client_id,
        "message_type": 2,
        "message_state": 2,
        "item_list": [item],
    }
    if context_token:
        msg["context_token"] = context_token
    return {"msg": msg, "base_info": base_info()}


def describe_media_item(item_type: int, item: Dict[str, Any]) -> str:
    if item_type == ITEM_IMAGE:
        return "[image]"
    if item_type == ITEM_VIDEO:
        return "[video]"
    if item_type == ITEM_VOICE:
        return "[voice]"
    if item_type == ITEM_FILE:
        name = (item.get("file_item") or {}).get("file_name", "")
        return f"[file: {name}]" if name else "[file]"
    return f"[item:{item_type}]"


def split_outbound_chunks(text: str, max_chars: int = 1800) -> List[str]:
    clean = text.strip()
    if len(clean) <= max_chars:
        return [clean]
    chunks: List[str] = []
    remaining = clean
    while len(remaining) > max_chars:
        window = remaining[:max_chars]
        cut = max(window.rfind("\n\n"), window.rfind("\n"), window.rfind("。"), window.rfind(". "))
        if cut < max_chars // 3:
            cut = max_chars
        else:
            cut += 1
        part = remaining[:cut].strip()
        if part:
            chunks.append(part)
        remaining = remaining[cut:].strip()
    if remaining:
        chunks.append(remaining)
    return chunks


def extract_ref_metadata(ref_msg: Any) -> Tuple[Optional[str], Optional[str], Optional[Dict[str, str]]]:
    if not isinstance(ref_msg, dict) or not ref_msg:
        return None, None, None
    ref_item = ref_msg.get("message_item") or {}
    msg_id = ref_item.get("msg_id") or ref_msg.get("msg_id")
    svr_id = ref_msg.get("svr_id")
    partial = ref_msg.get("partial_text") or {}
    fragment = None
    if partial.get("start") or partial.get("end"):
        fragment = {
            "start": str(partial.get("start") or ""),
            "end": str(partial.get("end") or ""),
        }
    return (
        str(msg_id) if msg_id is not None else None,
        str(svr_id) if svr_id is not None else None,
        fragment,
    )

from __future__ import annotations

import base64
import hashlib
import os
import re
import secrets
import time
import urllib.parse
import urllib.request
from http.client import IncompleteRead
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.padding import PKCS7

from .client import ILinkClient
from .protocol import (
    DEFAULT_CDN_BASE_URL,
    ITEM_FILE,
    ITEM_IMAGE,
    ITEM_PAYLOAD_KEYS,
    ITEM_VIDEO,
    ITEM_VOICE,
    UPLOAD_MEDIA_TYPE,
    base_info,
)

MAX_MEDIA_BYTES = 100 * 1024 * 1024


def aes_ecb_encrypt(plaintext: bytes, key: bytes) -> bytes:
    padder = PKCS7(128).padder()
    padded = padder.update(plaintext) + padder.finalize()
    encryptor = Cipher(algorithms.AES(key), modes.ECB(), backend=default_backend()).encryptor()
    return encryptor.update(padded) + encryptor.finalize()


def aes_ecb_decrypt(ciphertext: bytes, key: bytes) -> bytes:
    decryptor = Cipher(algorithms.AES(key), modes.ECB(), backend=default_backend()).decryptor()
    padded = decryptor.update(ciphertext) + decryptor.finalize()
    unpadder = PKCS7(128).unpadder()
    return unpadder.update(padded) + unpadder.finalize()


def parse_aes_key(aes_key_b64: str) -> bytes:
    raw = base64.b64decode(aes_key_b64)
    if len(raw) == 16:
        return raw
    if len(raw) == 32:
        try:
            return bytes.fromhex(raw.decode("ascii"))
        except ValueError:
            pass
    raise ValueError(f"Unsupported AES key length: {len(raw)} bytes")


def _http_get_range(url: str, start: int = 0, timeout: int = 60) -> Tuple[int, bytes, Optional[int], bool]:
    headers = {"User-Agent": "gemini-agent-wechat/0.1"}
    if start > 0:
        headers["Range"] = f"bytes={start}-"
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        status = resp.status
        total: Optional[int] = None
        content_range = resp.headers.get("Content-Range")
        if content_range and "/" in content_range:
            try:
                total = int(content_range.rsplit("/", 1)[1])
            except ValueError:
                pass
        if total is None:
            content_len = resp.headers.get("Content-Length")
            if content_len:
                try:
                    total = int(content_len) + (start if status == 206 else 0)
                except ValueError:
                    pass
        try:
            chunk = resp.read()
            complete = True
        except IncompleteRead as exc:
            chunk = exc.partial or b""
            complete = False
        return status, chunk, total, complete


def _sanitize_extension(raw_ext: str, fallback: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]", "", raw_ext)[:8].lower()
    return cleaned if cleaned else fallback


def download_media_item(
    item: Dict[str, Any],
    item_type: int,
    media_dir: Path,
    cdn_base_url: str = DEFAULT_CDN_BASE_URL,
    max_bytes: int = MAX_MEDIA_BYTES,
    max_attempts: int = 4,
    retry_delay_base: float = 1.5,
) -> Path:
    payload_key = ITEM_PAYLOAD_KEYS.get(item_type)
    if not payload_key:
        raise ValueError(f"Item type {item_type} does not carry downloadable media")
    sub = item.get(payload_key) or {}
    media = sub.get("media") or {}

    aes_key_b64 = media.get("aes_key")
    if not aes_key_b64 and sub.get("aeskey"):
        aes_key_b64 = base64.b64encode(bytes.fromhex(str(sub["aeskey"]))).decode("ascii")
    if not aes_key_b64:
        raise ValueError("Missing media AES key")
    aes_key = parse_aes_key(str(aes_key_b64))

    full_url = media.get("full_url")
    eqp = media.get("encrypt_query_param")
    if full_url:
        url = str(full_url)
    elif eqp:
        url = f"{cdn_base_url.rstrip('/')}/download?encrypted_query_param={urllib.parse.quote(str(eqp), safe='')}"
    else:
        raise ValueError("Missing media download URL")

    ciphertext = b""
    total: Optional[int] = None
    last_err = "no attempt"

    for attempt in range(max_attempts):
        try:
            status, chunk, total, complete = _http_get_range(url, start=len(ciphertext), timeout=60)
        except Exception as exc:
            last_err = f"{type(exc).__name__}: {exc}"
            if attempt + 1 < max_attempts:
                time.sleep(retry_delay_base * (attempt + 1))
            continue

        if total is not None and total > max_bytes:
            raise ValueError(f"Inbound media exceeds cap: {total} > {max_bytes}")

        if status == 206 and ciphertext:
            ciphertext += chunk
        else:
            ciphertext = chunk

        if len(ciphertext) > max_bytes:
            raise ValueError(f"Inbound media stream exceeds cap: {len(ciphertext)} > {max_bytes}")

        if total is not None and len(ciphertext) >= total:
            break
        if complete and ciphertext and total is None:
            break

        last_err = f"incomplete {len(ciphertext)}/{total}"
        if attempt + 1 < max_attempts:
            time.sleep(retry_delay_base * (attempt + 1))

    if total is not None and len(ciphertext) < total:
        raise IOError(f"Media download truncated ({len(ciphertext)}/{total}; {last_err})")
    if not ciphertext:
        raise IOError(f"Empty media download ({last_err})")

    plaintext = aes_ecb_decrypt(ciphertext, aes_key)
    default_ext = {ITEM_IMAGE: "jpg", ITEM_VOICE: "silk", ITEM_FILE: "bin", ITEM_VIDEO: "mp4"}.get(item_type, "bin")
    ext = default_ext
    if item_type == ITEM_FILE:
        fname = str(sub.get("file_name") or "")
        if "." in fname:
            ext = _sanitize_extension(fname.rsplit(".", 1)[-1], default_ext)

    media_dir.mkdir(parents=True, exist_ok=True)
    target = media_dir / f"{int(time.time())}_{secrets.token_hex(4)}.{ext}"
    target.write_bytes(plaintext)
    if os.name == "posix":
        os.chmod(target, 0o600)
    return target


def upload_media_file(
    client: ILinkClient,
    token: str,
    to_user_id: str,
    file_path: Path,
    item_type: int,
    cdn_base_url: str = DEFAULT_CDN_BASE_URL,
    max_bytes: int = MAX_MEDIA_BYTES,
) -> Dict[str, Any]:
    if item_type not in UPLOAD_MEDIA_TYPE:
        raise ValueError(f"Unsupported outbound media item type: {item_type}")
    if not file_path.is_file():
        raise FileNotFoundError(f"Media file not found: {file_path}")
    size = file_path.stat().st_size
    if size > max_bytes:
        raise ValueError(f"Outbound media exceeds cap: {size} > {max_bytes}")

    raw_bytes = file_path.read_bytes()
    aes_key = os.urandom(16)
    aes_key_hex = aes_key.hex()
    filekey = secrets.token_hex(16)
    ciphertext = aes_ecb_encrypt(raw_bytes, aes_key)
    raw_md5 = hashlib.md5(raw_bytes).hexdigest()

    # 协议约束：getuploadurl 传 hex 形式 aeskey，消息体 CDNMedia.aes_key 须传 base64(hex)
    upload_req = {
        "filekey": filekey,
        "media_type": UPLOAD_MEDIA_TYPE[item_type],
        "to_user_id": to_user_id,
        "rawsize": len(raw_bytes),
        "rawfilemd5": raw_md5,
        "filesize": len(ciphertext),
        "aeskey": aes_key_hex,
        "no_need_thumb": True,
        "base_info": base_info(),
    }
    resp = client.get_upload_url(token, upload_req, timeout=20)
    upload_full_url = resp.get("upload_full_url")
    upload_param = resp.get("upload_param")
    if not upload_full_url and not upload_param:
        raise RuntimeError(f"getuploadurl returned no upload target: {resp}")

    target_url = str(upload_full_url) if upload_full_url else (
        f"{cdn_base_url.rstrip('/')}/upload"
        f"?encrypted_query_param={urllib.parse.quote(str(upload_param), safe='')}"
        f"&filekey={filekey}"
    )
    req = urllib.request.Request(
        target_url,
        data=ciphertext,
        headers={"Content-Type": "application/octet-stream"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as upload_resp:
        download_param = upload_resp.headers.get("x-encrypted-param")
    if not download_param:
        raise RuntimeError("CDN upload response missing x-encrypted-param header")

    media_ref = {
        "encrypt_query_param": download_param,
        "aes_key": base64.b64encode(aes_key_hex.encode("ascii")).decode("ascii"),
        "encrypt_type": 1,
    }
    if item_type == ITEM_IMAGE:
        return {"type": ITEM_IMAGE, "image_item": {"media": media_ref, "mid_size": len(ciphertext)}}
    if item_type == ITEM_VIDEO:
        return {"type": ITEM_VIDEO, "video_item": {"media": media_ref, "video_size": len(ciphertext)}}
    return {
        "type": ITEM_FILE,
        "file_item": {
            "media": media_ref,
            "file_name": file_path.name,
            "md5": raw_md5,
            "len": str(len(raw_bytes)),
        },
    }

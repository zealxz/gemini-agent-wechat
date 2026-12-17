from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, Optional, Tuple

from .protocol import (
    DEFAULT_BOT_TYPE,
    ProtocolError,
    base_info,
    build_headers,
    normalize_base_url,
)


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        return None


class ILinkClient:
    def __init__(self, base_url: Optional[str] = None) -> None:
        self.base_url = normalize_base_url(base_url)
        self._opener = urllib.request.build_opener(_NoRedirectHandler)

    def request_json(
        self,
        method: str,
        path: str,
        body: Optional[Dict[str, Any]] = None,
        token: Optional[str] = None,
        timeout: int = 42,
        include_app_meta: bool = True,
    ) -> Dict[str, Any]:
        url = f"{self.base_url}/{path.lstrip('/')}"
        raw_body = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(
            url,
            data=raw_body,
            headers=build_headers(token=token, include_app_meta=include_app_meta),
            method=method,
        )
        try:
            with self._opener.open(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                raise ProtocolError("AUTH_REQUIRED", f"HTTP {exc.code} from iLink", exc.code) from None
            if exc.code == 429 or exc.code >= 500:
                raise ProtocolError("NETWORK_RETRY", f"Transient HTTP {exc.code}", exc.code) from None
            raise ProtocolError(f"HTTP_{exc.code}", f"HTTP {exc.code} from iLink", exc.code) from None
        except urllib.error.URLError as exc:
            raise ProtocolError("NETWORK_RETRY", f"Network error: {exc.reason}") from None
        except TimeoutError:
            raise ProtocolError("TIMEOUT", "Request timed out") from None

        try:
            parsed = json.loads(raw) if raw.strip() else {}
        except ValueError as exc:
            raise ProtocolError("BAD_JSON", f"Invalid JSON response: {exc}") from None
        if not isinstance(parsed, dict):
            raise ProtocolError("BAD_JSON", "Expected JSON object from iLink")
        return parsed

    def fetch_login_qrcode(self, bot_type: int = DEFAULT_BOT_TYPE) -> Dict[str, Any]:
        path = f"ilink/bot/get_bot_qrcode?bot_type={int(bot_type)}"
        # 优先采用实机验证通过的新版 POST 接口，兼容回退 GET
        try:
            data = self.request_json(
                "POST",
                path,
                body={"local_token_list": []},
                timeout=20,
                include_app_meta=True,
            )
            if data.get("qrcode"):
                return data
        except ProtocolError:
            pass
        return self.request_json("GET", path, timeout=20, include_app_meta=True)

    def get_qrcode_status(
        self,
        qrcode: str,
        verify_code: Optional[str] = None,
        timeout: int = 35,
    ) -> Dict[str, Any]:
        params = {"qrcode": qrcode}
        if verify_code:
            params["verify_code"] = verify_code
        query = urllib.parse.urlencode(params)
        return self.request_json("GET", f"ilink/bot/get_qrcode_status?{query}", timeout=timeout)

    def get_updates(
        self,
        token: str,
        cursor: str = "",
        timeout: int = 42,
    ) -> Dict[str, Any]:
        body = {
            "get_updates_buf": cursor,
            "base_info": base_info(),
        }
        return self.request_json("POST", "ilink/bot/getupdates", body=body, token=token, timeout=timeout)

    def send_message(self, token: str, body: Dict[str, Any], timeout: int = 40) -> Dict[str, Any]:
        return self.request_json("POST", "ilink/bot/sendmessage", body=body, token=token, timeout=timeout)

    def get_config(
        self,
        token: str,
        user_id: str,
        context_token: str,
        timeout: int = 20,
    ) -> Dict[str, Any]:
        body = {
            "ilink_user_id": user_id,
            "context_token": context_token,
            "base_info": base_info(),
        }
        return self.request_json("POST", "ilink/bot/getconfig", body=body, token=token, timeout=timeout)

    def send_typing(
        self,
        token: str,
        user_id: str,
        typing_ticket: str,
        status: int,
        timeout: int = 20,
    ) -> Dict[str, Any]:
        body = {
            "ilink_user_id": user_id,
            "typing_ticket": typing_ticket,
            "status": status,
            "base_info": base_info(),
        }
        return self.request_json("POST", "ilink/bot/sendtyping", body=body, token=token, timeout=timeout)

    def get_upload_url(self, token: str, body: Dict[str, Any], timeout: int = 20) -> Dict[str, Any]:
        return self.request_json("POST", "ilink/bot/getuploadurl", body=body, token=token, timeout=timeout)

    def probe_reachability(self, timeout: int = 8) -> Tuple[bool, str]:
        req = urllib.request.Request(self.base_url, method="GET")
        try:
            with self._opener.open(req, timeout=timeout) as resp:
                return True, f"HTTP {resp.status}"
        except urllib.error.HTTPError as exc:
            return True, f"HTTP {exc.code}"
        except Exception as exc:
            return False, f"{type(exc).__name__}: {exc}"

from __future__ import annotations

import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple


class LocalILinkFixtureServer:
    # 真实回环 HTTP/CDN 夹具服务：经实际 TCP 套接字完整演练 urllib 请求、JSON 协议与 Range 断点续传
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.qr_ticket = "qr_fixture_001"
        self.qr_url = "https://liteapp.weixin.qq.com/q/7GiQu1?qrcode=qr_fixture_001&bot_type=3"
        self.qr_status_queue: List[Dict[str, Any]] = []
        self.updates_queue: List[Dict[str, Any]] = []
        self.sent_requests: List[Dict[str, Any]] = []
        self.typing_requests: List[Dict[str, Any]] = []
        self.upload_requests: List[Dict[str, Any]] = []
        self.uploaded_blobs: Dict[str, bytes] = {}
        self.cdn_blobs: Dict[str, bytes] = {}
        self.cdn_drop_once: Dict[str, int] = {}
        self.send_override_queue: List[Dict[str, Any]] = []
        self.getconfig_response: Dict[str, Any] = {"typing_ticket": "ticket_live_001"}
        self.next_msg_id = 7500000000000000001

        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send_json(self, code: int, payload: Dict[str, Any]) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _read_json(self) -> Dict[str, Any]:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length > 0 else b""
                return json.loads(body.decode("utf-8")) if body else {}

            def do_GET(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                params = urllib.parse.parse_qs(parsed.query)

                if parsed.path == "/":
                    self._send_json(200, {"ok": True})
                    return

                if parsed.path == "/ilink/bot/get_bot_qrcode":
                    self._send_json(
                        200,
                        {"ret": 0, "qrcode": parent.qr_ticket, "qrcode_img_content": parent.qr_url},
                    )
                    return

                if parsed.path == "/ilink/bot/get_qrcode_status":
                    with parent.lock:
                        if parent.qr_status_queue:
                            resp = parent.qr_status_queue.pop(0)
                        else:
                            resp = {
                                "status": "confirmed",
                                "bot_token": "tok_fixture_secret",
                                "baseurl": parent.base_url,
                                "ilink_bot_id": "bot_001",
                                "ilink_user_id": "owner_u001@im.wechat",
                            }
                    self._send_json(200, resp)
                    return

                if parsed.path == "/c2c/download":
                    eqp = (params.get("encrypted_query_param") or [""])[0]
                    with parent.lock:
                        blob = parent.cdn_blobs.get(eqp)
                        drop_at = parent.cdn_drop_once.pop(eqp, None)
                    if blob is None:
                        self.send_response(404)
                        self.end_headers()
                        return

                    range_hdr = self.headers.get("Range")
                    start = 0
                    if range_hdr and range_hdr.startswith("bytes="):
                        start = int(range_hdr.split("=", 1)[1].split("-", 1)[0] or 0)

                    slice_bytes = blob[start:]
                    total = len(blob)
                    if start > 0:
                        self.send_response(206)
                        self.send_header("Content-Range", f"bytes {start}-{total - 1}/{total}")
                        self.send_header("Content-Length", str(len(slice_bytes)))
                    else:
                        self.send_response(200)
                        self.send_header("Content-Length", str(total))
                    self.end_headers()

                    if drop_at is not None and start == 0:
                        # 刻意截断首包触发真实 IncompleteRead，验证客户端 Range 续传
                        self.wfile.write(slice_bytes[:drop_at])
                        self.wfile.flush()
                        return
                    self.wfile.write(slice_bytes)
                    return

                self._send_json(404, {"error": "not_found"})

            def do_POST(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                params = urllib.parse.parse_qs(parsed.query)

                if parsed.path == "/ilink/bot/get_bot_qrcode":
                    self._send_json(
                        200,
                        {"ret": 0, "qrcode": parent.qr_ticket, "qrcode_img_content": parent.qr_url},
                    )
                    return

                if parsed.path == "/ilink/bot/getupdates":
                    _ = self._read_json()
                    with parent.lock:
                        resp = (
                            parent.updates_queue.pop(0)
                            if parent.updates_queue
                            else {"msgs": [], "sync_buf": "sb_0", "get_updates_buf": "cur_0"}
                        )
                    self._send_json(200, resp)
                    return

                if parsed.path == "/ilink/bot/sendmessage":
                    body = self._read_json()
                    with parent.lock:
                        parent.sent_requests.append(body)
                        if parent.send_override_queue:
                            resp = parent.send_override_queue.pop(0)
                        else:
                            mid = parent.next_msg_id
                            parent.next_msg_id += 1
                            resp = {"code": 0, "message_id": mid}
                    self._send_json(200, resp)
                    return

                if parsed.path == "/ilink/bot/getconfig":
                    _ = self._read_json()
                    with parent.lock:
                        resp = dict(parent.getconfig_response)
                    self._send_json(200, resp)
                    return

                if parsed.path == "/ilink/bot/sendtyping":
                    body = self._read_json()
                    with parent.lock:
                        parent.typing_requests.append(body)
                    self._send_json(200, {"ret": 0})
                    return

                if parsed.path == "/ilink/bot/getuploadurl":
                    body = self._read_json()
                    with parent.lock:
                        parent.upload_requests.append(body)
                    filekey = body.get("filekey", "fk")
                    self._send_json(
                        200,
                        {
                            "upload_param": f"up_{filekey}",
                            "upload_full_url": f"{parent.cdn_base_url}/upload?filekey={filekey}",
                        },
                    )
                    return

                if parsed.path == "/c2c/upload":
                    length = int(self.headers.get("Content-Length") or 0)
                    blob = self.rfile.read(length)
                    filekey = (params.get("filekey") or ["default"])[0]
                    dl_param = f"dl_{filekey}"
                    with parent.lock:
                        parent.uploaded_blobs[dl_param] = blob
                        parent.cdn_blobs[dl_param] = blob
                    self.send_response(200)
                    self.send_header("x-encrypted-param", dl_param)
                    self.send_header("Content-Length", "2")
                    self.end_headers()
                    self.wfile.write(b"OK")
                    return

                self._send_json(404, {"error": "not_found"})

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        host, port = self._httpd.server_address
        self.base_url = f"http://{host}:{port}"
        self.cdn_base_url = f"{self.base_url}/c2c"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()

    def __enter__(self) -> "LocalILinkFixtureServer":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

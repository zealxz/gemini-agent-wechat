from __future__ import annotations

import base64
import os
import tempfile
import unittest
from pathlib import Path

from gemini_agent_wechat.client import ILinkClient
from gemini_agent_wechat.media import (
    aes_ecb_decrypt,
    aes_ecb_encrypt,
    download_media_item,
    parse_aes_key,
    upload_media_file,
)
from gemini_agent_wechat.protocol import ITEM_FILE, ITEM_IMAGE
from tests.ilink_fixture_server import LocalILinkFixtureServer


class TestMediaCryptoAndResume(unittest.TestCase):
    def test_aes_ecb_roundtrip_and_key_formats(self) -> None:
        key = os.urandom(16)
        payload = b"Gemini Personal Agent WeChat media payload " * 64
        ct = aes_ecb_encrypt(payload, key)
        self.assertEqual(aes_ecb_decrypt(ct, key), payload)

        # 同时兼容 base64(16B 原始密钥) 与 base64(32 字符 hex)
        b64_raw = base64.b64encode(key).decode("ascii")
        b64_hex = base64.b64encode(key.hex().encode("ascii")).decode("ascii")
        self.assertEqual(parse_aes_key(b64_raw), key)
        self.assertEqual(parse_aes_key(b64_hex), key)

    def test_upload_and_resumable_range_download_over_real_http(self) -> None:
        with LocalILinkFixtureServer() as srv, tempfile.TemporaryDirectory() as td:
            src_file = Path(td) / "report.pdf"
            content = b"%PDF-1.7\n" + os.urandom(4096)
            src_file.write_bytes(content)

            client = ILinkClient(srv.base_url)
            item = upload_media_file(
                client,
                token="tok_fixture_secret",
                to_user_id="owner_u001@im.wechat",
                file_path=src_file,
                item_type=ITEM_FILE,
                cdn_base_url=srv.cdn_base_url,
            )
            self.assertEqual(item["type"], ITEM_FILE)
            # 确认 getuploadurl 映射 media_type=3 (FILE) 且 aeskey 为 32 位 hex
            self.assertEqual(srv.upload_requests[0]["media_type"], 3)
            self.assertEqual(len(srv.upload_requests[0]["aeskey"]), 32)

            dl_param = item["file_item"]["media"]["encrypt_query_param"]
            # 故意在首包 1024 字节处截断，验证真实 HTTP 206 Range 续传
            srv.cdn_drop_once[dl_param] = 1024

            media_dir = Path(td) / "downloads"
            downloaded = download_media_item(
                item,
                ITEM_FILE,
                media_dir=media_dir,
                cdn_base_url=srv.cdn_base_url,
                retry_delay_base=0.01,
            )
            self.assertEqual(downloaded.suffix, ".pdf")
            self.assertEqual(downloaded.read_bytes(), content)

    def test_media_size_cap_rejected(self) -> None:
        with LocalILinkFixtureServer() as srv, tempfile.TemporaryDirectory() as td:
            big = Path(td) / "large.png"
            big.write_bytes(b"\x00" * 512)
            client = ILinkClient(srv.base_url)
            with self.assertRaises(ValueError):
                upload_media_file(
                    client,
                    token="tok",
                    to_user_id="u1",
                    file_path=big,
                    item_type=ITEM_IMAGE,
                    cdn_base_url=srv.cdn_base_url,
                    max_bytes=128,
                )


if __name__ == "__main__":
    unittest.main()

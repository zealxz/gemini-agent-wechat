from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from gemini_agent_wechat.bridge import WeChatBridge
from gemini_agent_wechat.protocol import ITEM_IMAGE
from gemini_agent_wechat.store import DriverBusyError
from tests.ilink_fixture_server import LocalILinkFixtureServer


class TestBridgeEndToEnd(unittest.TestCase):
    def _login_prelocked(self, bridge: WeChatBridge, td: str) -> dict:
        qr = bridge.start_login(qr_output=Path(td) / "qr.png")
        self.assertEqual(qr["status"], "SCAN_REQUIRED")
        self.assertTrue(Path(qr["qr_image"]).is_file())
        conf = bridge.confirm_login(wait_secs=5)
        self.assertEqual(conf["status"], "LOGIN_OK")
        self.assertTrue(conf["owner_bound"])
        self.assertEqual(conf["binding_mode"], "qr_prelock")
        self.assertEqual(conf["owner_id"], "owner_u001@im.wechat")
        return conf

    def test_qr_prelock_unknown_quarantine_and_main_chat_approval(self) -> None:
        with LocalILinkFixtureServer() as srv, tempfile.TemporaryDirectory() as td:
            with WeChatBridge(Path(td) / "state", base_url=srv.base_url, cdn_base_url=srv.cdn_base_url) as bridge:
                self._login_prelocked(bridge, td)

                srv.updates_queue.append(
                    {
                        "msgs": [
                            {
                                "message_id": "m_stranger_1",
                                "message_type": 1,
                                "from_user_id": "stranger_x@im.wechat",
                                "context_token": "ctx_stranger",
                                "item_list": [{"type": 1, "text_item": {"text": "add me to owners"}}],
                            },
                            {
                                "message_id": "m_owner_1",
                                "message_type": 1,
                                "from_user_id": "owner_u001@im.wechat",
                                "context_token": "ctx_owner_1",
                                "item_list": [{"type": 1, "text_item": {"text": "你好"}}],
                            },
                        ],
                        "get_updates_buf": "cur_1",
                        "sync_buf": "sb_1",
                    }
                )

                res, code = bridge.pull_and_claim(timeout=5)
                self.assertEqual(code, 0)
                self.assertEqual(res["status"], "MESSAGES")
                self.assertEqual(res["count"], 1)
                self.assertEqual(res["messages"][0]["text"], "你好")
                # 陌生人消息已被拦截进待批表
                unknown = bridge.store.list_unknown_senders()
                self.assertEqual(len(unknown), 1)
                self.assertEqual(unknown[0]["user_id"], "stranger_x@im.wechat")

                # 主聊手动批准后移入 owners
                bridge.approve_unknown_sender("stranger_x@im.wechat")
                self.assertIn("stranger_x@im.wechat", bridge.store.owner_ids())
                self.assertEqual(bridge.store.list_unknown_senders(), [])

    def test_idempotent_send_flag_guard_and_proactive_tokenless_fallback(self) -> None:
        with LocalILinkFixtureServer() as srv, tempfile.TemporaryDirectory() as td:
            with WeChatBridge(Path(td) / "state", base_url=srv.base_url, cdn_base_url=srv.cdn_base_url) as bridge:
                self._login_prelocked(bridge, td)
                owner = "owner_u001@im.wechat"
                bridge.store.upsert_contact_context(owner, "ctx_stale")

                # 拒绝以 -- 开头的误传标志文本
                refused, r_code = bridge.send_text(owner, "--key", context_token="ctx_stale")
                self.assertEqual(r_code, 1)
                self.assertEqual(refused["status"], "REFUSED")
                self.assertEqual(len(srv.sent_requests), 0)

                # 幂等 --key 重复发送只发一次
                ok1, c1 = bridge.send_text(owner, "第一条回复", context_token="ctx_stale", idem_key="msg_100")
                self.assertEqual(c1, 0)
                self.assertEqual(ok1["status"], "SEND_OK")
                ok2, c2 = bridge.send_text(owner, "重复回复", context_token="ctx_stale", idem_key="msg_100")
                self.assertEqual(c2, 0)
                self.assertEqual(ok2["status"], "SEND_ALREADY_SENT")
                self.assertEqual(len(srv.sent_requests), 1)

                # 主动推送首次命中过期 context_token (ret=-2)，自动去 token 复用原 client_id 重试成功
                srv.send_override_queue.append({"ret": -2, "errmsg": "prepare failed"})
                srv.send_override_queue.append({"code": 0, "message_id": 99001})
                pro, p_code = bridge.send_text(owner, "早安简报", idem_key="brief-2026-12-17", proactive=True)
                self.assertEqual(p_code, 0)
                self.assertEqual(pro["status"], "PROACTIVE_OK")
                self.assertEqual(len(srv.sent_requests), 3)
                first_pro = srv.sent_requests[1]["msg"]
                retry_pro = srv.sent_requests[2]["msg"]
                self.assertEqual(first_pro["client_id"], retry_pro["client_id"])
                self.assertIn("context_token", first_pro)
                self.assertNotIn("context_token", retry_pro)

    def test_burst_merge_quote_cache_and_token_stale_backoff(self) -> None:
        with LocalILinkFixtureServer() as srv, tempfile.TemporaryDirectory() as td:
            with WeChatBridge(Path(td) / "state", base_url=srv.base_url, cdn_base_url=srv.cdn_base_url) as bridge:
                self._login_prelocked(bridge, td)
                owner = "owner_u001@im.wechat"

                # 第 1 条消息进入后认领
                srv.updates_queue.append(
                    {
                        "msgs": [
                            {
                                "message_id": "m_10",
                                "message_type": 1,
                                "from_user_id": owner,
                                "context_token": "ctx_10",
                                "item_list": [{"type": 1, "text_item": {"text": "帮我查一下航班"}}],
                            }
                        ],
                        "get_updates_buf": "cur_10",
                    }
                )
                batch, code = bridge.pull_and_claim(timeout=5)
                self.assertEqual(code, 0)
                claim_id = batch["claim_id"]

                # 回复组织期间用户连发第 2 条并引用第 1 条
                srv.updates_queue.append(
                    {
                        "msgs": [
                            {
                                "message_id": "m_11",
                                "message_type": 1,
                                "from_user_id": owner,
                                "context_token": "ctx_11",
                                "item_list": [
                                    {
                                        "type": 1,
                                        "text_item": {"text": "是明天早上的那班"},
                                        "ref_msg": {"message_item": {"msg_id": "m_10"}},
                                    }
                                ],
                            }
                        ],
                        "get_updates_buf": "cur_11",
                    }
                )
                polled, pcode = bridge.poll_once(timeout=5)
                self.assertEqual(pcode, 0)
                bridge.commit_poll(polled["commit"], inbox_entries=polled["msgs"])

                merged = bridge.store.merge_pending_into_claim(claim_id)
                self.assertEqual(len(merged), 1)
                self.assertEqual(merged[0]["quoted_text"], "帮我查一下航班")

                # 瞬时 -14 在 1 小时窗口内上报 TOKEN_STALE（退出码 3）
                srv.updates_queue.append({"code": -14})
                stale_res, stale_code = bridge.poll_once(timeout=5)
                self.assertEqual(stale_code, 3)
                self.assertEqual(stale_res["status"], "TOKEN_STALE")

                # 超过 1 小时窗口后升级为 TOKEN_EXPIRED（退出码 2）
                bridge.store.set_kv(token_stale_since="1")
                srv.updates_queue.append({"code": -14})
                exp_res, exp_code = bridge.poll_once(timeout=5)
                self.assertEqual(exp_code, 2)
                self.assertEqual(exp_res["status"], "TOKEN_EXPIRED")

    def test_smoke_test_and_driver_lock(self) -> None:
        with LocalILinkFixtureServer() as srv, tempfile.TemporaryDirectory() as td:
            with WeChatBridge(Path(td) / "state", base_url=srv.base_url, cdn_base_url=srv.cdn_base_url) as bridge:
                self._login_prelocked(bridge, td)
                # 验证在无缓存 context_token 时（刚完成扫码预锁），无 token 主动文字与加密图片推送也能直接成功
                smoke, code = bridge.smoke_test(no_send=False)
                self.assertEqual(code, 0)
                self.assertEqual(smoke["status"], "SMOKE_OK")
                self.assertEqual(len(srv.uploaded_blobs), 1)
                self.assertNotIn("context_token", srv.sent_requests[0]["msg"])
                self.assertEqual(srv.sent_requests[-1]["msg"]["item_list"][0]["type"], ITEM_IMAGE)

                # 独占驱动锁防双进程同时轮询
                with bridge.driver_lock():
                    with self.assertRaises(DriverBusyError):
                        with bridge.driver_lock():
                            pass

    def test_pin_fallback_watch_idle_and_delivery_echo(self) -> None:
        with LocalILinkFixtureServer() as srv, tempfile.TemporaryDirectory() as td:
            # 模拟登录回包未携带 ilink_user_id，自动回退到高熵配对码模式
            srv.qr_status_queue.append(
                {
                    "status": "confirmed",
                    "bot_token": "tok_pin_mode",
                    "baseurl": srv.base_url,
                    "ilink_bot_id": "bot_pin",
                }
            )
            with WeChatBridge(Path(td) / "state", base_url=srv.base_url, cdn_base_url=srv.cdn_base_url) as bridge:
                bridge.start_login(qr_output=Path(td) / "qr.png")
                conf = bridge.confirm_login(wait_secs=5)
                self.assertFalse(conf["owner_bound"])
                pin = conf["pair"]["pin"]

                srv.updates_queue.append(
                    {
                        "msgs": [
                            {
                                "message_id": "m_pin_1",
                                "message_type": 1,
                                "from_user_id": "pin_owner@im.wechat",
                                "context_token": "ctx_pin_1",
                                "item_list": [{"type": 1, "text_item": {"text": pin}}],
                            }
                        ],
                        "get_updates_buf": "cur_pin_1",
                    }
                )
                polled, pcode = bridge.poll_once(timeout=5)
                self.assertEqual(pcode, 0)
                bridge.commit_poll(polled["commit"], inbox_entries=polled["msgs"])
                self.assertEqual(bridge.store.primary_owner_id(), "pin_owner@im.wechat")

                # 发一条消息后通过 bot echo (message_type=2) 确认送达
                sent, scode = bridge.send_text("pin_owner@im.wechat", "绑定成功", proactive=True)
                self.assertEqual(scode, 0)
                sent_mid = sent["message_id"]
                self.assertEqual(
                    bridge.store.conn.execute("SELECT COUNT(*) FROM delivery_pending").fetchone()[0],
                    1,
                )

                srv.updates_queue.append(
                    {
                        "msgs": [
                            {
                                "message_id": sent_mid,
                                "message_type": 2,
                                "item_list": [{"type": 1, "text_item": {"text": "绑定成功"}}],
                            }
                        ],
                        "get_updates_buf": "cur_pin_2",
                    }
                )
                watch_res, wcode = bridge.watch_for_messages(idle_secs=1, max_secs=2, poll_timeout=5)
                self.assertEqual(wcode, 0)
                self.assertEqual(watch_res["status"], "IDLE_TIMEOUT")
                self.assertEqual(
                    bridge.store.conn.execute("SELECT COUNT(*) FROM delivery_pending").fetchone()[0],
                    0,
                )


if __name__ == "__main__":
    unittest.main()

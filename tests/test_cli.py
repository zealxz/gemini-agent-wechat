from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.ilink_fixture_server import LocalILinkFixtureServer

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestCLISubprocess(unittest.TestCase):
    def _run_cli(self, args: list, env_extra: dict, stdin_text: str = None) -> tuple:
        env = os.environ.copy()
        env["PYTHONPATH"] = str(REPO_ROOT / "src")
        env.update(env_extra)
        proc = subprocess.run(
            [sys.executable, "-m", "gemini_agent_wechat", *args],
            input=stdin_text,
            capture_output=True,
            text=True,
            env=env,
            timeout=20,
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()

    def test_cli_preflight_login_confirm_and_proactive(self) -> None:
        with LocalILinkFixtureServer() as srv, tempfile.TemporaryDirectory() as td:
            state_dir = str(Path(td) / "state")
            base_args = ["--data-dir", state_dir, "--base-url", srv.base_url, "--cdn-url", srv.cdn_base_url]

            rc, out, err = self._run_cli([*base_args, "preflight"], {})
            self.assertEqual(rc, 0, err)
            self.assertEqual(json.loads(out)["status"], "PREFLIGHT_OK")

            qr_path = str(Path(td) / "qr.png")
            rc, out, err = self._run_cli([*base_args, "login", "--qr-out", qr_path], {})
            self.assertEqual(rc, 0, err)
            self.assertEqual(json.loads(out)["status"], "SCAN_REQUIRED")
            self.assertTrue(Path(qr_path).is_file())

            rc, out, err = self._run_cli([*base_args, "confirm", "--wait", "5"], {})
            self.assertEqual(rc, 0, err)
            conf = json.loads(out)
            self.assertEqual(conf["status"], "LOGIN_OK")
            self.assertEqual(conf["owner_id"], "owner_u001@im.wechat")

            # 先模拟收到一条消息建立 context_token，再测 stdin 主动推送
            srv.updates_queue.append(
                {
                    "msgs": [
                        {
                            "message_id": "cli_m1",
                            "message_type": 1,
                            "from_user_id": "owner_u001@im.wechat",
                            "context_token": "ctx_cli_1",
                            "item_list": [{"type": 1, "text_item": {"text": "ping"}}],
                        }
                    ],
                    "get_updates_buf": "cur_cli_1",
                }
            )
            rc, out, err = self._run_cli([*base_args, "pull", "--timeout", "5"], {})
            self.assertEqual(rc, 0, err)
            pulled = json.loads(out)
            self.assertEqual(pulled["status"], "MESSAGES")

            rc, out, err = self._run_cli(
                [*base_args, "proactive", "-", "--key", "cli-morning-1"],
                {},
                stdin_text="早安简报：今天有 1 场日程会议。",
            )
            self.assertEqual(rc, 0, err)
            self.assertEqual(json.loads(out)["status"], "PROACTIVE_OK")

            rc, out, err = self._run_cli([*base_args, "health"], {})
            self.assertEqual(rc, 0, err)
            self.assertEqual(json.loads(out)["verdict"], "OK")


if __name__ == "__main__":
    unittest.main()

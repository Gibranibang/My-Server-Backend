import os
import queue
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import app.config as app_config
import app.database as app_db
from app import auth
from app.routers import storage as storage_router


class TestDesktopOpenSseSecurity(unittest.TestCase):
    def setUp(self):
        with auth._SSE_LOCK:
            auth._SSE_SUBSCRIBERS.clear()
        with storage_router._CROSS_OPEN_LOCK:
            storage_router._CROSS_OPEN_REQUESTS.clear()
            storage_router._CROSS_OPEN_TOKENS.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "myserver.db")
        self.storage_dir = os.path.join(self.tmp.name, "storage")
        os.makedirs(os.path.join(self.storage_dir, "DATA", "Docs"), exist_ok=True)
        os.makedirs(os.path.join(self.storage_dir, "DATA", "Folder"), exist_ok=True)
        with open(os.path.join(self.storage_dir, "DATA", "Docs", "secret.pdf"), "wb") as fh:
            fh.write(b"%PDF-1.4 test-cross-open")
        self._orig_cfg_db = app_config.DB_PATH
        self._orig_db_path = app_db.DB_PATH
        self._orig_storage = app_config.STORAGE_DIR
        app_config.DB_PATH = self.db_path
        app_db.DB_PATH = self.db_path
        app_config.STORAGE_DIR = self.storage_dir
        app_db.init_db(self.db_path)

    def tearDown(self):
        with auth._SSE_LOCK:
            auth._SSE_SUBSCRIBERS.clear()
        with storage_router._CROSS_OPEN_LOCK:
            storage_router._CROSS_OPEN_REQUESTS.clear()
            storage_router._CROSS_OPEN_TOKENS.clear()
        app_config.DB_PATH = self._orig_cfg_db
        app_db.DB_PATH = self._orig_db_path
        app_config.STORAGE_DIR = self._orig_storage
        self.tmp.cleanup()

    def test_sse_tenant_and_device_isolation(self):
        q_a1 = queue.Queue()
        q_a2 = queue.Queue()
        q_b1 = queue.Queue()
        q_b2 = queue.Queue()
        q_web = queue.Queue()

        auth.subscribe_realtime_events(
            "s_a1", q_a1, meta={"username": "alice", "device_id": "desktop-a1", "device_name": "Alice-PC", "channel": "desktop_agent", "allow_cross_open": False}
        )
        auth.subscribe_realtime_events(
            "s_a2", q_a2, meta={"username": "alice", "device_id": "desktop-a2", "device_name": "Alice-Work", "channel": "desktop_agent", "allow_cross_open": True}
        )
        auth.subscribe_realtime_events(
            "s_b1", q_b1, meta={"username": "bob", "device_id": "desktop-b1", "device_name": "Bob-PC", "channel": "desktop_agent", "allow_cross_open": False}
        )
        auth.subscribe_realtime_events(
            "s_b2", q_b2, meta={"username": "bob", "device_id": "desktop-b2", "device_name": "Bob-Laptop", "channel": "desktop_agent", "allow_cross_open": True}
        )
        auth.subscribe_realtime_events(
            "s_web", q_web, meta={"username": "alice", "device_id": "web-1", "device_name": "Browser", "channel": "web_session", "allow_cross_open": True}
        )

        # 1. Default listing returns ONLY Alice's own desktop_agent sessions
        alice_targets = auth.list_active_sse_desktop_targets("alice")
        self.assertEqual([t["device_id"] for t in alice_targets], ["desktop-a1", "desktop-a2"])
        self.assertTrue(all(t["is_own_account"] for t in alice_targets))

        # 2. include_cross_account=True returns own + ONLY opted-in cross-account desktops (Bob-Laptop), NOT Bob-PC, NOT web_session
        alice_cross = auth.list_active_sse_desktop_targets("alice", include_cross_account=True)
        self.assertEqual([t["device_id"] for t in alice_cross], ["desktop-a1", "desktop-a2", "desktop-b2"])
        self.assertFalse(alice_cross[2]["is_own_account"])
        self.assertTrue(alice_cross[2]["requires_approval"])
        self.assertEqual(alice_cross[2]["owner_username"], "bob")

        # 2b. Grouped targets payload puts own devices in own_devices and opted-in others in other_accounts
        grouped = auth.list_grouped_sse_desktop_targets("alice", include_cross_account=True)
        self.assertEqual([t["device_id"] for t in grouped["own_devices"]], ["desktop-a1", "desktop-a2"])
        self.assertEqual(len(grouped["other_accounts"]), 1)
        self.assertEqual(grouped["other_accounts"][0]["username"], "bob")
        self.assertEqual([t["device_id"] for t in grouped["other_accounts"][0]["devices"]], ["desktop-b2"])

        # 2c. Live toggle updates allow_cross_open immediately without reconnecting SSE
        updated = auth.update_sse_desktop_cross_open("bob", "desktop-b1", True)
        self.assertEqual(updated, 1)
        grouped_after = auth.list_grouped_sse_desktop_targets("alice", include_cross_account=True)
        self.assertEqual([t["device_id"] for t in grouped_after["other_accounts"][0]["devices"]], ["desktop-b2", "desktop-b1"])

        # 3. Publishing to Alice's desktop-a2 delivers ONLY to q_a2 (not q_a1, not Bob, not Web)
        delivered = auth.publish_realtime_event(
            "desktop_open_explorer",
            {"username": "alice", "device_id": "desktop-a2", "relative_path": "Docs/secret.pdf", "is_dir": False},
            target_username="alice",
            target_device_id="desktop-a2",
            target_channel="desktop_agent",
        )
        self.assertEqual(delivered, 1)
        self.assertTrue(q_a1.empty())
        self.assertFalse(q_a2.empty())
        self.assertTrue(q_b1.empty())
        self.assertTrue(q_b2.empty())
        self.assertTrue(q_web.empty())

    def test_cross_account_approval_and_single_use_download_token(self):
        app_db.get_or_create_user("alice", db_path=self.db_path, default_role="admin")
        app_db.get_or_create_user("bob", db_path=self.db_path, default_role="user")
        app_db.get_or_create_user("mallory", db_path=self.db_path, default_role="user")

        alice_jwt = {"sub": "alice", "role": "admin"}
        bob_jwt = {"sub": "bob", "role": "user"}
        mallory_jwt = {"sub": "mallory", "role": "user"}

        q_bob_off = queue.Queue()
        q_bob_on = queue.Queue()
        auth.subscribe_realtime_events(
            "s_bob_off", q_bob_off, meta={"username": "bob", "device_id": "desktop-bob-off", "device_name": "Bob-Private", "channel": "desktop_agent", "allow_cross_open": False}
        )
        auth.subscribe_realtime_events(
            "s_bob_on", q_bob_on, meta={"username": "bob", "device_id": "desktop-bob-on", "device_name": "Bob-Work", "channel": "desktop_agent", "allow_cross_open": True}
        )

        # Reject directories in cross-account flow
        with self.assertRaises(auth.HTTPException) as ctx_dir:
            storage_router.open_item_on_desktop(
                storage_router.OpenOnDesktopRequest(path="DATA/Folder", device_id="desktop-bob-on", target_username="bob"),
                current_user=alice_jwt,
            )
        self.assertEqual(ctx_dir.exception.status_code, 400)

        # Reject target desktop with cross-open disabled
        with self.assertRaises(auth.HTTPException) as ctx_optout:
            storage_router.open_item_on_desktop(
                storage_router.OpenOnDesktopRequest(path="DATA/Docs/secret.pdf", device_id="desktop-bob-off", target_username="bob"),
                current_user=alice_jwt,
            )
        self.assertEqual(ctx_optout.exception.status_code, 403)

        # Valid cross-account request delivers safe SSE metadata ONLY to desktop-bob-on (no relative_path, no download_token)
        res = storage_router.open_item_on_desktop(
            storage_router.OpenOnDesktopRequest(path="DATA/Docs/secret.pdf", device_id="desktop-bob-on", target_username="bob", start_seconds=42),
            current_user=alice_jwt,
        )
        self.assertTrue(res["pending_approval"])
        self.assertEqual(res["delivered"], 1)
        req_id = res["request_id"]
        self.assertTrue(q_bob_off.empty())
        sse_evt = q_bob_on.get_nowait()
        self.assertEqual(sse_evt["type"], "desktop_cross_open_request")
        self.assertEqual(sse_evt["data"]["sender_username"], "alice")
        self.assertEqual(sse_evt["data"]["file_name"], "secret.pdf")
        self.assertNotIn("relative_path", sse_evt["data"])
        self.assertNotIn("download_token", sse_evt["data"])

        # Wrong user cannot respond
        with self.assertRaises(auth.HTTPException) as ctx_wrong:
            storage_router.respond_cross_open_request(
                req_id,
                storage_router.CrossOpenRespondRequest(decision="approve"),
                x_myserver_device_id="desktop-bob-on",
                current_user=mallory_jwt,
            )
        self.assertEqual(ctx_wrong.exception.status_code, 403)

        # Bob approves on matching device -> single-use download_token minted
        approved = storage_router.respond_cross_open_request(
            req_id,
            storage_router.CrossOpenRespondRequest(decision="approve"),
            x_myserver_device_id="desktop-bob-on",
            current_user=bob_jwt,
        )
        self.assertEqual(approved["status"], "approved")
        dl_tok = approved["download_token"]
        self.assertTrue(len(dl_tok) >= 32)

        # Mallory cannot download even with the leaked token
        with self.assertRaises(auth.HTTPException) as ctx_dl_wrong:
            storage_router.download_cross_open_file(dl_tok, current_user=mallory_jwt)
        self.assertEqual(ctx_dl_wrong.exception.status_code, 403)

        # Bob downloads successfully once
        dl_resp = storage_router.download_cross_open_file(dl_tok, current_user=bob_jwt)
        payload = b"".join(dl_resp.content)
        self.assertEqual(payload, b"%PDF-1.4 test-cross-open")

        # Second download attempt (replay) is rejected with 410 Gone
        with self.assertRaises(auth.HTTPException) as ctx_replay:
            storage_router.download_cross_open_file(dl_tok, current_user=bob_jwt)
        self.assertEqual(ctx_replay.exception.status_code, 410)

    def test_cross_account_decline_and_expiry(self):
        app_db.get_or_create_user("alice", db_path=self.db_path, default_role="admin")
        app_db.get_or_create_user("bob", db_path=self.db_path, default_role="user")
        alice_jwt = {"sub": "alice", "role": "admin"}
        bob_jwt = {"sub": "bob", "role": "user"}

        q_bob = queue.Queue()
        auth.subscribe_realtime_events(
            "s_bob", q_bob, meta={"username": "bob", "device_id": "desktop-bob", "device_name": "Bob-PC", "channel": "desktop_agent", "allow_cross_open": True}
        )

        res1 = storage_router.open_item_on_desktop(
            storage_router.OpenOnDesktopRequest(path="DATA/Docs/secret.pdf", device_id="desktop-bob", target_username="bob"),
            current_user=alice_jwt,
        )
        declined = storage_router.respond_cross_open_request(
            res1["request_id"],
            storage_router.CrossOpenRespondRequest(decision="decline"),
            x_myserver_device_id="desktop-bob",
            current_user=bob_jwt,
        )
        self.assertEqual(declined["status"], "declined")
        st = storage_router.get_cross_open_request_status(res1["request_id"], current_user=alice_jwt)
        self.assertEqual(st["status"], "declined")

        res2 = storage_router.open_item_on_desktop(
            storage_router.OpenOnDesktopRequest(path="DATA/Docs/secret.pdf", device_id="desktop-bob", target_username="bob"),
            current_user=alice_jwt,
        )
        with storage_router._CROSS_OPEN_LOCK:
            storage_router._CROSS_OPEN_REQUESTS[res2["request_id"]]["expires_at"] = time.time() - 5
        with self.assertRaises(auth.HTTPException) as ctx_exp:
            storage_router.respond_cross_open_request(
                res2["request_id"],
                storage_router.CrossOpenRespondRequest(decision="approve"),
                x_myserver_device_id="desktop-bob",
                current_user=bob_jwt,
            )
        self.assertEqual(ctx_exp.exception.status_code, 410)


if __name__ == "__main__":
    unittest.main()

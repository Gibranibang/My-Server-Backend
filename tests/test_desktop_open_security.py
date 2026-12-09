import queue
import sys
import unittest
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app import auth


class TestDesktopOpenSseSecurity(unittest.TestCase):
    def setUp(self):
        with auth._SSE_LOCK:
            auth._SSE_SUBSCRIBERS.clear()

    def tearDown(self):
        with auth._SSE_LOCK:
            auth._SSE_SUBSCRIBERS.clear()

    def test_sse_tenant_and_device_isolation(self):
        q_a1 = queue.Queue()
        q_a2 = queue.Queue()
        q_b1 = queue.Queue()
        q_web = queue.Queue()

        auth.subscribe_realtime_events(
            "s_a1", q_a1, meta={"username": "alice", "device_id": "desktop-a1", "device_name": "Alice-PC", "channel": "desktop_agent"}
        )
        auth.subscribe_realtime_events(
            "s_a2", q_a2, meta={"username": "alice", "device_id": "desktop-a2", "device_name": "Alice-Work", "channel": "desktop_agent"}
        )
        auth.subscribe_realtime_events(
            "s_b1", q_b1, meta={"username": "bob", "device_id": "desktop-b1", "device_name": "Bob-PC", "channel": "desktop_agent"}
        )
        auth.subscribe_realtime_events(
            "s_web", q_web, meta={"username": "alice", "device_id": "web-1", "device_name": "Browser", "channel": "web_session"}
        )

        # 1. list_active_sse_desktop_targets returns only Alice's 2 desktop_agent sessions
        alice_targets = auth.list_active_sse_desktop_targets("alice")
        self.assertEqual([t["device_id"] for t in alice_targets], ["desktop-a1", "desktop-a2"])
        bob_targets = auth.list_active_sse_desktop_targets("bob")
        self.assertEqual([t["device_id"] for t in bob_targets], ["desktop-b1"])

        # 2. Publishing to Alice's desktop-a2 delivers ONLY to q_a2 (not q_a1, not Bob, not Web)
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
        self.assertTrue(q_web.empty())


if __name__ == "__main__":
    unittest.main()

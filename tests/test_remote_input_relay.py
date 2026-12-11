import sys
import types
import unittest
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def _load_remote_module():
    try:
        from app.routers import remote as r_mod
        return r_mod
    except ModuleNotFoundError:
        saved_fastapi = sys.modules.get("fastapi")
        fake_fastapi = types.ModuleType("fastapi")

        class _FakeRouter:
            def __init__(self, *args, **kwargs):
                pass
            def get(self, *args, **kwargs):
                return lambda fn: fn
            def websocket(self, *args, **kwargs):
                return lambda fn: fn

        fake_fastapi.APIRouter = _FakeRouter
        fake_fastapi.Depends = lambda x=None: x
        fake_fastapi.Query = lambda default=None, **kwargs: default
        fake_fastapi.WebSocket = object
        fake_fastapi.WebSocketDisconnect = Exception
        sys.modules["fastapi"] = fake_fastapi
        try:
            from app.routers import remote as r_mod
            return r_mod
        finally:
            if saved_fastapi is None:
                sys.modules.pop("fastapi", None)
            else:
                sys.modules["fastapi"] = saved_fastapi


remote = _load_remote_module()


class TestRemoteInputRelay(unittest.TestCase):
    def setUp(self):
        remote._REMOTE_AGENTS.clear()

    def tearDown(self):
        remote._REMOTE_AGENTS.clear()

    def test_sanitize_remote_event_allowlist_and_clamping(self):
        self.assertEqual(remote.sanitize_remote_event({"type": "move", "dx": 999, "dy": -500}), {"type": "move", "dx": 200, "dy": -200})
        self.assertIsNone(remote.sanitize_remote_event({"type": "move", "dx": 0, "dy": 0}))
        self.assertEqual(remote.sanitize_remote_event({"type": "zoom", "delta": 999}), {"type": "zoom", "delta": 240})
        self.assertIsNone(remote.sanitize_remote_event({"type": "zoom", "delta": 0}))
        self.assertEqual(remote.sanitize_remote_event({"type": "click", "button": "right", "action": "click"}), {"type": "click", "button": "right", "action": "click"})
        self.assertIsNone(remote.sanitize_remote_event({"type": "click", "button": "evil", "action": "click"}))
        self.assertEqual(remote.sanitize_remote_event({"type": "media", "action": "play_pause"}), {"type": "media", "action": "play_pause"})
        self.assertEqual(remote.sanitize_remote_event({"type": "media", "action": "present_start"}), {"type": "media", "action": "present_start"})
        self.assertEqual(remote.sanitize_remote_event({"type": "media", "action": "present_current"}), {"type": "media", "action": "present_current"})
        self.assertEqual(remote.sanitize_remote_event({"type": "media", "action": "blackout"}), {"type": "media", "action": "blackout"})
        self.assertIsNone(remote.sanitize_remote_event({"type": "media", "action": "shutdown_pc"}))
        self.assertEqual(remote.sanitize_remote_event({"type": "key", "name": "escape"}), {"type": "key", "name": "escape"})
        self.assertEqual(remote.sanitize_remote_event({"type": "key", "name": "f5"}), {"type": "key", "name": "f5"})
        self.assertIsNone(remote.sanitize_remote_event({"type": "key", "name": "alt_f4"}))
        self.assertEqual(remote.sanitize_remote_event({"type": "laser", "action": "start", "dx": 0, "dy": 0}), {"type": "laser", "action": "start", "dx": 0, "dy": 0})
        self.assertEqual(remote.sanitize_remote_event({"type": "laser", "action": "scope_active", "dx": 0, "dy": 0}), {"type": "laser", "action": "scope_active", "dx": 0, "dy": 0})
        self.assertEqual(remote.sanitize_remote_event({"type": "laser", "action": "scope_all", "dx": 0, "dy": 0}), {"type": "laser", "action": "scope_all", "dx": 0, "dy": 0})
        self.assertEqual(remote.sanitize_remote_event({"type": "laser", "action": "move", "dx": 900, "dy": -900}), {"type": "laser", "action": "move", "dx": 250, "dy": -250})
        self.assertIsNone(remote.sanitize_remote_event({"type": "laser", "action": "move", "dx": 0, "dy": 0}))
        self.assertIsNone(remote.sanitize_remote_event({"type": "laser", "action": "invalid"}))
        self.assertEqual(remote.sanitize_remote_event({"type": "text", "text": "hello\x00world"}), {"type": "text", "text": "helloworld"})
        self.assertIsNone(remote.sanitize_remote_event({"type": "exec", "cmd": "calc"}))
        self.assertEqual(
            remote.sanitize_remote_event({
                "type": "gamepad_state",
                "buttons": 0x1FFFF,
                "lt": 999,
                "rt": -10,
                "lx": 99999,
                "ly": -99999,
                "rx": 1234,
                "ry": -4321,
            }),
            {
                "type": "gamepad_state",
                "buttons": 0xFFFF,
                "lt": 255,
                "rt": 0,
                "lx": 32767,
                "ly": -32768,
                "rx": 1234,
                "ry": -4321,
            },
        )
        self.assertIsNone(remote.sanitize_remote_event({"type": "gamepad_state", "lx": "nan_invalid"}))
        self.assertEqual(remote.sanitize_remote_event({"type": "gamepad_release"}), {"type": "gamepad_release"})
        self.assertEqual(remote.sanitize_remote_event({"type": "gamepad_prepare"}), {"type": "gamepad_prepare"})
        self.assertEqual(remote.sanitize_remote_event({"type": "gamepad_disconnect"}), {"type": "gamepad_disconnect"})

    def test_remote_targets_isolated_per_user(self):
        remote._REMOTE_AGENTS[("alice", "desktop-a")] = {"ws": object(), "device_name": "Alice-PC", "connected_at": 100}
        remote._REMOTE_AGENTS[("bob", "desktop-b")] = {"ws": object(), "device_name": "Bob-PC", "connected_at": 101}
        self.assertEqual([t["device_id"] for t in remote.list_remote_targets_for_user("alice")], ["desktop-a"])
        self.assertEqual([t["device_id"] for t in remote.list_remote_targets_for_user("bob")], ["desktop-b"])
        self.assertEqual(remote.list_remote_targets_for_user("charlie"), [])

    def test_sanitize_agent_notification_direct_offer_and_status(self):
        self.assertEqual(
            remote.sanitize_agent_notification({"type": "gamepad_status", "backend": "xinput", "vigem_installed": True}),
            {"type": "gamepad_status", "backend": "xinput", "vigem_installed": True},
        )
        offer = remote.sanitize_agent_notification({
            "type": "direct_offer",
            "ips": ["127.0.0.1", "192.168.1.55", "not-an-ip", "10.144.0.10"],
            "port": 49152,
            "key": "YWJjZGVmZ2hpamtsbW5vcHFyc3R1dnd4eXoxMjM0NTY=",
        })
        self.assertEqual(
            offer,
            {
                "type": "direct_offer",
                "ips": ["192.168.1.55", "10.144.0.10"],
                "port": 49152,
                "key": "YWJjZGVmZ2hpamtsbW5vcHFyc3R1dnd4eXoxMjM0NTY=",
            },
        )
        self.assertIsNone(remote.sanitize_agent_notification({"type": "direct_offer", "ips": ["127.0.0.1"], "port": 5000, "key": "abc"}))
        self.assertIsNone(remote.sanitize_agent_notification({"type": "direct_offer", "ips": ["192.168.1.55"], "port": 70000, "key": "abc"}))
        self.assertIsNone(remote.sanitize_agent_notification({"type": "exec", "cmd": "whoami"}))


if __name__ == "__main__":
    unittest.main()

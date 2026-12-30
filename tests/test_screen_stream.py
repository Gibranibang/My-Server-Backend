import ast
import asyncio
import base64
import hashlib
import hmac
import json
import os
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
import app.database as db_mod
from app.auth import (
    HTTPException,
    create_access_token,
    create_stream_token,
)
from app.database import (
    bump_user_token_version,
    create_or_update_user,
    get_user_by_username,
    init_db,
)
from app.routers import screen_stream


class _FakeResponse:
    def __init__(self):
        self.headers = {}


class _FakeClient:
    def __init__(self, host="127.0.0.1"):
        self.host = host


class _FakeRequest:
    def __init__(self, host="127.0.0.1"):
        self.client = _FakeClient(host)


class _FakeWebSocket:
    def __init__(self, headers=None):
        self.headers = headers or {}
        self.accepted = False
        self.closed = False
        self.close_code = None
        self.sent = []
        self._incoming = asyncio.Queue()

    async def accept(self):
        self.accepted = True

    async def send_text(self, text):
        self.sent.append(json.loads(text))

    async def receive_text(self):
        item = await self._incoming.get()
        if isinstance(item, Exception):
            raise item
        return item

    async def close(self, code=1000):
        self.closed = True
        self.close_code = code
        await self._incoming.put(screen_stream.WebSocketDisconnect())

    async def push_json(self, obj):
        await self._incoming.put(json.dumps(obj))

    def drain_sent(self):
        out = list(self.sent)
        self.sent.clear()
        return out


class TestScreenStreamFase0(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "screen_stream_test.db")
        self._orig_db_path = app_config.DB_PATH
        self._orig_mod_db_path = db_mod.DB_PATH
        app_config.DB_PATH = self.db_path
        db_mod.DB_PATH = self.db_path
        init_db(self.db_path)
        screen_stream.reset_runtime_state()
        screen_stream.init_screen_stream_tables(self.db_path)

        create_or_update_user("alice", "AlicePass123!", role="admin", allowed_disks=[], db_path=self.db_path)
        create_or_update_user("bob", "BobPass123!", role="user", allowed_disks=[], db_path=self.db_path)
        self.alice = get_user_by_username("alice", db_path=self.db_path)
        self.bob = get_user_by_username("bob", db_path=self.db_path)
        self.alice_tok = create_access_token("alice", self.alice["id"], role="admin", token_version=int(self.alice.get("token_version") or 1))
        self.bob_tok = create_access_token("bob", self.bob["id"], role="user", token_version=int(self.bob.get("token_version") or 1))

    def tearDown(self):
        screen_stream.reset_runtime_state()
        app_config.DB_PATH = self._orig_db_path
        db_mod.DB_PATH = self._orig_mod_db_path
        self.tmp.cleanup()

    def test_host_settings_crud_and_isolation(self):
        # Defaults
        res_default = screen_stream.get_host_settings(host_device_id="pc-alice", current_user=self.alice)
        self.assertTrue(res_default["settings"]["enabled"])
        self.assertFalse(res_default["settings"]["require_pin_every_session"])
        self.assertTrue(res_default["settings"]["allow_guest_pin"])
        self.assertEqual(res_default["settings"]["default_guest_mode"], "view_only")

        # Update Alice settings
        res_upd = screen_stream.update_host_settings(
            {
                "host_device_id": "pc-alice",
                "enabled": True,
                "require_pin_every_session": True,
                "allow_guest_pin": False,
                "default_guest_mode": "control",
            },
            current_user=self.alice,
        )
        self.assertTrue(res_upd["settings"]["require_pin_every_session"])
        self.assertFalse(res_upd["settings"]["allow_guest_pin"])
        self.assertEqual(res_upd["settings"]["default_guest_mode"], "control")

        # Bob querying same device_id sees default isolated settings
        bob_res = screen_stream.get_host_settings(host_device_id="pc-alice", current_user=self.bob)
        self.assertFalse(bob_res["settings"]["require_pin_every_session"])
        self.assertTrue(bob_res["settings"]["allow_guest_pin"])

        # Invalid guest mode rejected
        with self.assertRaises(HTTPException) as ctx:
            screen_stream.update_host_settings(
                {"host_device_id": "pc-alice", "default_guest_mode": "root_shell"},
                current_user=self.alice,
            )
        self.assertEqual(ctx.exception.status_code, 400)

    def test_targets_same_account_isolation(self):
        screen_stream._PEERS[(self.alice["id"], "pc-a")] = {
            "user_id": self.alice["id"],
            "username": "alice",
            "device_id": "pc-a",
            "device_name": "Alice Gaming PC",
            "platform": "windows",
            "role": "host",
            "target_kind": "pc_host",
            "host_ready": True,
            "pubkey_b64": "pk-a",
            "ws": None,
            "connected_at": 1000,
        }
        screen_stream._PEERS[(self.bob["id"], "phone-b")] = {
            "user_id": self.bob["id"],
            "username": "bob",
            "device_id": "phone-b",
            "device_name": "Bob Phone",
            "platform": "android",
            "role": "both",
            "target_kind": "android_host",
            "host_ready": True,
            "pubkey_b64": "pk-b",
            "turbo_mode": True,
            "ws": None,
            "connected_at": 1001,
        }

        resp = _FakeResponse()
        alice_targets = screen_stream.get_screen_stream_targets(client_device_id="phone-a", response=resp, current_user=self.alice)
        self.assertEqual([t["device_id"] for t in alice_targets["targets"]], ["pc-a"])
        self.assertFalse(alice_targets["targets"][0]["trusted"])
        self.assertFalse(alice_targets["targets"][0]["require_pin_every_session"])
        self.assertFalse(alice_targets["targets"][0]["turbo_mode"])
        self.assertIn("no-store", resp.headers.get("Cache-Control", ""))

        bob_targets = screen_stream.get_screen_stream_targets(client_device_id="pc-b", current_user=self.bob)
        self.assertEqual([t["device_id"] for t in bob_targets["targets"]], ["phone-b"])
        self.assertTrue(bob_targets["targets"][0]["turbo_mode"])

    def test_trusted_device_pairing_sha256_single_use_and_revoke(self):
        pin_res = screen_stream.create_pair_pin(
            {"host_device_id": "pc-a", "host_pubkey_b64": "host-pk-1", "length": 8, "ttl_sec": 180},
            current_user=self.alice,
        )
        pin = pin_res["pin_code"]
        self.assertEqual(len(pin), 8)
        self.assertNotIn(pin, screen_stream._PAIR_PINS)
        self.assertIn(hashlib.sha256(pin.encode("utf-8")).hexdigest(), screen_stream._PAIR_PINS)

        # Cross-account attempt cannot redeem Alice's pairing PIN
        with self.assertRaises(HTTPException) as ctx:
            screen_stream.complete_pair_pin(
                {
                    "host_device_id": "pc-a",
                    "client_device_id": "bob-phone",
                    "client_name": "Bob",
                    "client_pubkey_b64": "bob-pk",
                    "pin_code": pin,
                },
                current_user=self.bob,
            )
        self.assertEqual(ctx.exception.status_code, 403)

        # Same-account redemption succeeds (normalize hyphens/lowercase)
        formatted_pin = f"{pin[:4].lower()}-{pin[4:].lower()}"
        paired = screen_stream.complete_pair_pin(
            {
                "host_device_id": "pc-a",
                "client_device_id": "phone-a",
                "client_name": "Alice Phone",
                "client_pubkey_b64": "client-pk-1",
                "pin_code": formatted_pin,
            },
            current_user=self.alice,
        )
        self.assertEqual(paired["host_pubkey_b64"], "host-pk-1")
        peer_id = paired["peer_id"]
        self.assertGreater(peer_id, 0)

        # Single-use: second redemption fails
        with self.assertRaises(HTTPException) as ctx2:
            screen_stream.complete_pair_pin(
                {
                    "host_device_id": "pc-a",
                    "client_device_id": "tablet-a",
                    "client_name": "Tablet",
                    "client_pubkey_b64": "tab-pk",
                    "pin_code": pin,
                },
                current_user=self.alice,
            )
        self.assertEqual(ctx2.exception.status_code, 403)

        # Trusted peer visible only to Alice
        self.assertEqual(len(screen_stream.list_trusted_peers(host_device_id="pc-a", current_user=self.alice)["trusted_peers"]), 1)
        self.assertEqual(len(screen_stream.list_trusted_peers(host_device_id="pc-a", current_user=self.bob)["trusted_peers"]), 0)

        # Bob cannot revoke Alice's trusted peer
        with self.assertRaises(HTTPException) as ctx3:
            screen_stream.revoke_trusted_peer(peer_id, current_user=self.bob)
        self.assertEqual(ctx3.exception.status_code, 404)

        # Seed active session for pair and verify revoke kicks it
        screen_stream._SESSIONS["s-pair"] = screen_stream._build_session_dict(
            session_id="s-pair",
            host_user_id=self.alice["id"],
            host_username="alice",
            host_device_id="pc-a",
            host_device_name="Alice PC",
            client_user_id=self.alice["id"],
            client_username="alice",
            client_device_id="phone-a",
            client_device_name="Alice Phone",
            mode="control",
            cross_account=False,
            state="streaming",
        )
        revoked = screen_stream.revoke_trusted_peer(peer_id, current_user=self.alice)
        self.assertEqual(revoked["deleted"], 1)
        self.assertEqual(revoked["kicked_sessions"], 1)
        self.assertNotIn("s-pair", screen_stream._SESSIONS)

    def test_guest_pin_zero_enum_rate_limit_ttl_and_single_use(self):
        # Host creates guest PIN
        res = screen_stream.create_guest_pin(
            {"host_device_id": "pc-a", "mode": "view_only", "ttl_sec": 180, "length": 6},
            current_user=self.alice,
        )
        pin = res["pin_code"]
        self.assertEqual(len(pin), 6)
        self.assertNotIn(pin, screen_stream._GUEST_PINS)
        pin_hash = hashlib.sha256(pin.encode("utf-8")).hexdigest()
        self.assertIn(pin_hash, screen_stream._GUEST_PINS)

        # Expired PIN rejected
        screen_stream._GUEST_PINS[pin_hash]["expires_at"] = time.time() - 1
        with self.assertRaises(HTTPException) as ctx_exp:
            screen_stream.resolve_guest_pin(
                {"pin_code": pin, "client_device_id": "bob-pc"},
                request=_FakeRequest("10.0.0.5"),
                current_user=self.bob,
            )
        self.assertEqual(ctx_exp.exception.status_code, 403)

        # 4 more bad attempts hit 5-failure limit -> next returns 429
        for _ in range(4):
            with self.assertRaises(HTTPException) as ctx_bad:
                screen_stream.resolve_guest_pin(
                    {"pin_code": "ZZZZZZ", "client_device_id": "bob-pc"},
                    request=_FakeRequest("10.0.0.5"),
                    current_user=self.bob,
                )
            self.assertEqual(ctx_bad.exception.status_code, 403)

        with self.assertRaises(HTTPException) as ctx_rl:
            screen_stream.resolve_guest_pin(
                {"pin_code": "ZZZZZZ", "client_device_id": "bob-pc"},
                request=_FakeRequest("10.0.0.5"),
                current_user=self.bob,
            )
        self.assertEqual(ctx_rl.exception.status_code, 429)

        # Different IP still works and validates single-use
        fresh = screen_stream.create_guest_pin(
            {"host_device_id": "pc-a", "mode": "control", "ttl_sec": 180},
            current_user=self.alice,
        )["pin_code"]
        resolved = screen_stream.resolve_guest_pin(
            {"pin_code": fresh, "client_device_id": "bob-pc", "client_name": "Bob PC"},
            request=_FakeRequest("10.0.0.6"),
            current_user=self.bob,
        )
        self.assertEqual(resolved["state"], "host_confirm")
        self.assertEqual(resolved["host"]["device_id"], "pc-a")
        self.assertTrue(bool(resolved["guest_ticket"]))

        # Reuse fails
        with self.assertRaises(HTTPException) as ctx_reuse:
            screen_stream.resolve_guest_pin(
                {"pin_code": fresh, "client_device_id": "bob-pc-2"},
                request=_FakeRequest("10.0.0.7"),
                current_user=self.bob,
            )
        self.assertEqual(ctx_reuse.exception.status_code, 403)

    def test_guest_pin_disabled_setting_blocks_creation(self):
        screen_stream.update_host_settings(
            {"host_device_id": "pc-a", "allow_guest_pin": False},
            current_user=self.alice,
        )
        with self.assertRaises(HTTPException) as ctx:
            screen_stream.create_guest_pin(
                {"host_device_id": "pc-a", "mode": "view_only"},
                current_user=self.alice,
            )
        self.assertEqual(ctx.exception.status_code, 403)

    def test_ice_config_stun_coturn_hmac_and_static_turn(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MYSERVER_SCREEN_TURN_URLS", None)
            os.environ.pop("MYSERVER_SCREEN_TURN_SECRET", None)
            os.environ.pop("MYSERVER_SCREEN_TURN_USERNAME", None)
            os.environ.pop("MYSERVER_SCREEN_TURN_PASSWORD", None)
            cfg = screen_stream.build_ice_config(42)
            self.assertFalse(cfg["turn_configured"])
            self.assertEqual(cfg["route_tiers"], ["lan", "p2p"])
            self.assertGreaterEqual(len(cfg["ice_servers"]), 1)

        with mock.patch.dict(
            os.environ,
            {
                "MYSERVER_SCREEN_TURN_URLS": "turn:turn.example.com:3478?transport=udp",
                "MYSERVER_SCREEN_TURN_SECRET": "super-secret-coturn-key",
                "MYSERVER_SCREEN_TURN_TTL_SEC": "600",
            },
            clear=False,
        ):
            cfg_hmac = screen_stream.build_ice_config(42)
            self.assertTrue(cfg_hmac["turn_configured"])
            self.assertEqual(cfg_hmac["route_tiers"], ["lan", "p2p", "relay"])
            turn_entry = cfg_hmac["ice_servers"][-1]
            self.assertNotIn("super-secret-coturn-key", json.dumps(cfg_hmac))
            expected_cred = base64.b64encode(
                hmac.new(
                    b"super-secret-coturn-key",
                    turn_entry["username"].encode("utf-8"),
                    hashlib.sha1,
                ).digest()
            ).decode("ascii")
            self.assertEqual(turn_entry["credential"], expected_cred)
            self.assertTrue(turn_entry["username"].endswith(":u42"))

        with mock.patch.dict(
            os.environ,
            {
                "MYSERVER_SCREEN_TURN_URLS": "turn:ext.example.com:3478",
                "MYSERVER_SCREEN_TURN_SECRET": "",
                "MYSERVER_SCREEN_TURN_USERNAME": "extuser",
                "MYSERVER_SCREEN_TURN_PASSWORD": "extpassword",
            },
            clear=False,
        ):
            cfg_static = screen_stream.build_ice_config(42)
            self.assertTrue(cfg_static["turn_configured"])
            self.assertEqual(cfg_static["ice_servers"][-1]["username"], "extuser")
            self.assertEqual(cfg_static["ice_servers"][-1]["credential"], "extpassword")

    def test_ws_auth_rejects_invalid_stream_scope_and_revoked_token(self):
        async def _run():
            # Invalid token
            ws_bad = _FakeWebSocket()
            await screen_stream.screen_stream_ws(ws_bad, token="not-a-jwt", device_id="d1")
            self.assertFalse(ws_bad.accepted)
            self.assertEqual(ws_bad.close_code, 4001)

            # stream scope token forbidden
            stream_tok = create_stream_token("alice", self.alice["id"], "Videos/a.mp4", ttl_seconds=60, token_version=int(self.alice.get("token_version") or 1))
            ws_stream = _FakeWebSocket()
            await screen_stream.screen_stream_ws(ws_stream, token=stream_tok, device_id="d1")
            self.assertFalse(ws_stream.accepted)
            self.assertEqual(ws_stream.close_code, 4001)

            # Bumped token_version rejected
            bump_user_token_version(self.alice["id"], db_path=self.db_path)
            ws_old = _FakeWebSocket()
            await screen_stream.screen_stream_ws(ws_old, token=self.alice_tok, device_id="d1")
            self.assertFalse(ws_old.accepted)
            self.assertEqual(ws_old.close_code, 4001)

        asyncio.run(_run())

    def test_ws_cross_account_confirm_gate_reject_timeout_accept_and_kick(self):
        async def _run():
            ws_host = _FakeWebSocket()
            ws_guest = _FakeWebSocket()
            t_host = asyncio.create_task(
                screen_stream.screen_stream_ws(
                    ws_host,
                    token=self.alice_tok,
                    device_id="pc-a",
                    device_name="Alice PC",
                    platform="windows",
                    role="host",
                    target_kind="pc_host",
                )
            )
            t_guest = asyncio.create_task(
                screen_stream.screen_stream_ws(
                    ws_guest,
                    token=self.bob_tok,
                    device_id="phone-b",
                    device_name="Bob Phone",
                    platform="android",
                    role="client",
                )
            )
            await asyncio.sleep(0.05)
            ws_host.drain_sent()
            ws_guest.drain_sent()

            # 1) Create guest PIN -> resolve -> Host gets host_confirm_request
            pin = screen_stream.create_guest_pin({"host_device_id": "pc-a", "mode": "view_only"}, current_user=self.alice)["pin_code"]
            resolved = screen_stream.resolve_guest_pin(
                {"pin_code": pin, "client_device_id": "phone-b", "client_name": "Bob Phone"},
                request=_FakeRequest("192.168.1.50"),
                current_user=self.bob,
            )
            sid = resolved["session_id"]
            await asyncio.sleep(0.05)
            host_msgs = ws_host.drain_sent()
            self.assertTrue(any(m.get("type") == "host_confirm_request" and m.get("session_id") == sid for m in host_msgs))

            # 2) SDP offer BEFORE Host accepts is strictly blocked
            await ws_guest.push_json({"type": "sdp_offer", "session_id": sid, "sdp": "v=0..."})
            await asyncio.sleep(0.05)
            guest_err = ws_guest.drain_sent()
            self.assertTrue(any(m.get("type") == "error" and m.get("code") == "host_confirm_pending" for m in guest_err))
            self.assertEqual(ws_host.drain_sent(), [])

            # 3) Host rejects -> session destroyed
            await ws_host.push_json({"type": "host_decision", "session_id": sid, "accepted": False, "reason": "nope"})
            await asyncio.sleep(0.05)
            self.assertNotIn(sid, screen_stream._SESSIONS)
            guest_dec = ws_guest.drain_sent()
            self.assertTrue(any(m.get("type") == "host_decision" and m.get("accepted") is False for m in guest_dec))

            # 4) Timeout test (45s deadline passed)
            pin_to = screen_stream.create_guest_pin({"host_device_id": "pc-a", "mode": "view_only"}, current_user=self.alice)["pin_code"]
            sid_to = screen_stream.resolve_guest_pin(
                {"pin_code": pin_to, "client_device_id": "phone-b", "client_name": "Bob Phone"},
                request=_FakeRequest("192.168.1.50"),
                current_user=self.bob,
            )["session_id"]
            screen_stream._SESSIONS[sid_to]["confirm_deadline"] = time.time() - 1
            await ws_host.push_json({"type": "host_decision", "session_id": sid_to, "accepted": True})
            await asyncio.sleep(0.05)
            self.assertNotIn(sid_to, screen_stream._SESSIONS)
            guest_to = ws_guest.drain_sent()
            self.assertTrue(any(m.get("reason") == "confirm_timeout" for m in guest_to))

            # 5) Accept flow -> full SDP/ICE/Monitor/PrivacyPause relay + kick
            pin2 = screen_stream.create_guest_pin({"host_device_id": "pc-a", "mode": "control"}, current_user=self.alice)["pin_code"]
            res2 = screen_stream.resolve_guest_pin(
                {"pin_code": pin2, "client_device_id": "phone-b", "client_name": "Bob Phone"},
                request=_FakeRequest("192.168.1.50"),
                current_user=self.bob,
            )
            sid2 = res2["session_id"]
            await asyncio.sleep(0.05)
            ws_host.drain_sent()
            await ws_host.push_json({"type": "host_decision", "session_id": sid2, "accepted": True, "granted_mode": "view_only"})
            await asyncio.sleep(0.05)
            guest_acc = ws_guest.drain_sent()
            self.assertTrue(any(m.get("type") == "host_decision" and m.get("accepted") is True and m.get("granted_mode") == "view_only" for m in guest_acc))

            await ws_guest.push_json({"type": "sdp_offer", "session_id": sid2, "sdp": "v=0 offer"})
            await ws_host.push_json({"type": "sdp_answer", "session_id": sid2, "sdp": "v=0 answer"})
            await ws_host.push_json({"type": "monitor_list", "session_id": sid2, "monitors": [{"id": "DISPLAY1"}]})
            await ws_guest.push_json({"type": "monitor_select", "session_id": sid2, "monitor_id": "DISPLAY1"})
            await ws_host.push_json({"type": "privacy_pause", "session_id": sid2, "paused": True})
            await asyncio.sleep(0.05)

            h_relayed = [m["type"] for m in ws_host.drain_sent()]
            g_relayed = [m["type"] for m in ws_guest.drain_sent()]
            self.assertIn("sdp_offer", h_relayed)
            self.assertIn("monitor_select", h_relayed)
            self.assertIn("sdp_answer", g_relayed)
            self.assertIn("monitor_list", g_relayed)
            self.assertIn("privacy_pause", g_relayed)

            # Kick
            await ws_host.push_json({"type": "session_kick", "session_id": sid2, "reason": "done"})
            await asyncio.sleep(0.05)
            self.assertNotIn(sid2, screen_stream._SESSIONS)

            await ws_host.close()
            await ws_guest.close()
            await asyncio.gather(t_host, t_guest, return_exceptions=True)

        asyncio.run(_run())

    def test_ws_same_account_trusted_strict_pin_loop_guard_and_revoke(self):
        async def _run():
            ws_pc = _FakeWebSocket()
            ws_phone = _FakeWebSocket()
            t_pc = asyncio.create_task(
                screen_stream.screen_stream_ws(
                    ws_pc, token=self.alice_tok, device_id="pc-a", device_name="PC", platform="windows", role="both"
                )
            )
            t_phone = asyncio.create_task(
                screen_stream.screen_stream_ws(
                    ws_phone, token=self.alice_tok, device_id="phone-a", device_name="Phone", platform="android", role="both"
                )
            )
            await asyncio.sleep(0.05)
            ws_pc.drain_sent()
            ws_phone.drain_sent()

            # Default same-account direct connect WITHOUT PIN or prior pairing succeeds
            await ws_phone.push_json({"type": "session_request", "host_device_id": "pc-a", "mode": "control"})
            await asyncio.sleep(0.05)
            direct_ready = ws_phone.drain_sent()
            self.assertTrue(any(m.get("type") == "session_ready" for m in direct_ready))
            direct_sid = next(m["session_id"] for m in direct_ready if m.get("type") == "session_ready")
            await ws_phone.push_json({"type": "session_kick", "session_id": direct_sid, "reason": "done"})
            await asyncio.sleep(0.05)
            ws_phone.drain_sent()
            ws_pc.drain_sent()

            # Pair phone -> pc
            pair_pin = screen_stream.create_pair_pin({"host_device_id": "pc-a"}, current_user=self.alice)["pin_code"]
            screen_stream.complete_pair_pin(
                {
                    "host_device_id": "pc-a",
                    "client_device_id": "phone-a",
                    "client_name": "Phone",
                    "client_pubkey_b64": "pk-phone",
                    "pin_code": pair_pin,
                },
                current_user=self.alice,
            )

            # Strict PIN toggle blocks even trusted device without PIN
            screen_stream.update_host_settings(
                {"host_device_id": "pc-a", "require_pin_every_session": True},
                current_user=self.alice,
            )
            await ws_phone.push_json({"type": "session_request", "host_device_id": "pc-a", "mode": "control"})
            await asyncio.sleep(0.05)
            self.assertTrue(any(m.get("code") == "pin_required" for m in ws_phone.drain_sent()))

            # Strict PIN toggle accepts valid one-time pin_code
            sess_pin = screen_stream.create_pair_pin({"host_device_id": "pc-a"}, current_user=self.alice)["pin_code"]
            await ws_phone.push_json({"type": "session_request", "host_device_id": "pc-a", "mode": "control", "pin_code": sess_pin})
            await asyncio.sleep(0.05)
            pin_ready = ws_phone.drain_sent()
            self.assertTrue(any(m.get("type") == "session_ready" for m in pin_ready))
            pin_sid = next(m["session_id"] for m in pin_ready if m.get("type") == "session_ready")
            await ws_phone.push_json({"type": "session_kick", "session_id": pin_sid, "reason": "done"})
            await asyncio.sleep(0.05)
            ws_phone.drain_sent()
            ws_pc.drain_sent()

            # Disable strict PIN -> auto-negotiate works
            screen_stream.update_host_settings(
                {"host_device_id": "pc-a", "require_pin_every_session": False},
                current_user=self.alice,
            )
            await ws_phone.push_json({"type": "session_request", "host_device_id": "pc-a", "mode": "control"})
            await asyncio.sleep(0.05)
            ready = ws_phone.drain_sent()
            self.assertTrue(any(m.get("type") == "session_ready" for m in ready))

            # Self-mirror loop guard: A -> A blocked, and reverse pc -> phone blocked while phone -> pc active
            await ws_pc.push_json({"type": "session_request", "host_device_id": "pc-a", "mode": "view_only"})
            await asyncio.sleep(0.05)
            self.assertTrue(any(m.get("code") == "self_mirror_blocked" for m in ws_pc.drain_sent()))

            await ws_pc.push_json({"type": "session_request", "host_device_id": "phone-a", "mode": "view_only"})
            await asyncio.sleep(0.05)
            self.assertTrue(any(m.get("code") == "self_mirror_blocked" for m in ws_pc.drain_sent()))

            # Instant revoke notifies & closes sockets
            n_revoked = screen_stream.disconnect_screen_stream_user("alice", reason="logout_all")
            self.assertEqual(n_revoked, 2)
            await asyncio.sleep(0.05)
            self.assertTrue(ws_pc.closed)
            self.assertTrue(ws_phone.closed)
            self.assertEqual(ws_pc.close_code, 4001)
            self.assertEqual(ws_phone.close_code, 4001)
            self.assertTrue(any(m.get("type") == "session_revoked" for m in ws_pc.drain_sent()))
            self.assertEqual(len(screen_stream._SESSIONS), 0)

            await asyncio.gather(t_pc, t_phone, return_exceptions=True)

        asyncio.run(_run())

    def test_wiring_in_main_auth_and_ci(self):
        main_src = (BACKEND_DIR / "app" / "main.py").read_text(encoding="utf-8")
        self.assertIn("screen_stream.init_screen_stream_tables(DB_PATH)", main_src)
        self.assertIn("app.include_router(screen_stream.router)", main_src)
        self.assertIn("screen_stream.disconnect_screen_stream_user(", main_src)

        auth_src = (BACKEND_DIR / "app" / "routers" / "auth.py").read_text(encoding="utf-8")
        tree = ast.parse(auth_src)
        call_count = sum(
            1
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "disconnect_screen_stream_user"
        )
        # logout-all + username change + password change + delete user = 4 calls
        self.assertGreaterEqual(call_count, 3)

        ci_src = (BACKEND_DIR / ".github" / "workflows" / "release-backend.yml").read_text(encoding="utf-8")
        self.assertIn("tests/test_screen_stream.py", ci_src)

    def test_multi_window_virtual_streams_and_cascade_cleanup(self):
        async def _run():
            screen_stream.reset_runtime_state()
            fake_main = object()
            fake_virt = object()
            fake_viewer1 = object()
            fake_viewer2 = object()
            screen_stream._PEERS[(1, "and_main")] = {
                "user_id": 1,
                "username": "alice",
                "device_id": "and_main",
                "device_name": "Phone",
                "platform": "android",
                "role": "both",
                "target_kind": "android_host",
                "display_mode": "main",
                "parent_host_device_id": "",
                "host_ready": True,
                "ws": fake_main,
            }
            screen_stream._PEERS[(1, "and_main_s_app_wa")] = {
                "user_id": 1,
                "username": "alice",
                "device_id": "and_main_s_app_wa",
                "device_name": "Phone",
                "platform": "android",
                "role": "both",
                "target_kind": "android_host",
                "display_mode": "virtual",
                "parent_host_device_id": "and_main",
                "app_package": "com.whatsapp",
                "host_ready": True,
                "ws": fake_virt,
            }
            targets = screen_stream._list_targets_for_user(1, db_path=self.db_path)
            self.assertEqual([t["device_id"] for t in targets], ["and_main"])

            # Two concurrent forward sessions (`main` and `virtual`) with distinct viewer IDs
            screen_stream._PEERS[(1, "pc_screen-viewer")] = {
                "user_id": 1, "username": "alice", "device_id": "pc_screen-viewer",
                "platform": "windows", "role": "client", "ws": fake_viewer1,
            }
            screen_stream._PEERS[(1, "pc_screen-viewer-app-wa")] = {
                "user_id": 1, "username": "alice", "device_id": "pc_screen-viewer-app-wa",
                "platform": "windows", "role": "client", "ws": fake_viewer2,
            }
            screen_stream._SESSIONS["s_main"] = screen_stream._build_session_dict(
                session_id="s_main", host_user_id=1, host_username="alice",
                host_device_id="and_main", host_device_name="Phone",
                client_user_id=1, client_username="alice",
                client_device_id="pc_screen-viewer", client_device_name="PC",
                mode="control", cross_account=False, state="streaming",
            )
            screen_stream._SESSIONS["s_virt"] = screen_stream._build_session_dict(
                session_id="s_virt", host_user_id=1, host_username="alice",
                host_device_id="and_main_s_app_wa", host_device_name="Phone",
                client_user_id=1, client_username="alice",
                client_device_id="pc_screen-viewer-app-wa", client_device_name="PC",
                mode="control", cross_account=False, state="streaming",
            )
            self.assertIsNone(screen_stream.check_self_mirror_loop(1, "and_main_s_app_wa", 1, "pc_screen-viewer-app-wa"))

            # Cascade disconnect when parent host disconnects
            await screen_stream._cleanup_disconnected_peer((1, "and_main"), fake_main)
            self.assertNotIn((1, "and_main"), screen_stream._PEERS)
            self.assertNotIn((1, "and_main_s_app_wa"), screen_stream._PEERS)
            self.assertEqual(len(screen_stream._SESSIONS), 0)

        asyncio.run(_run())

    def test_fase2_app_catalog_and_virtual_display_signal_relay(self):
        import json

        class _FakeWs:
            def __init__(self):
                self.sent = []

            async def send_text(self, text):
                self.sent.append(json.loads(text))

        async def _run():
            hub_ws = _FakeWs()
            phone_ws = _FakeWs()
            screen_stream._PEERS[(1, "pc_hub")] = {
                "user_id": 1, "username": "alice", "device_id": "pc_hub",
                "platform": "windows", "role": "client", "ws": hub_ws,
            }
            screen_stream._PEERS[(1, "and_std")] = {
                "user_id": 1, "username": "alice", "device_id": "and_std",
                "platform": "android", "role": "both", "turbo_mode": False, "ws": phone_ws,
            }
            screen_stream._PEERS[(1, "and_turbo")] = {
                "user_id": 1, "username": "alice", "device_id": "and_turbo",
                "platform": "android", "role": "both", "turbo_mode": True, "ws": phone_ws,
            }

            # Standard mode Android phone rejects virtual_display_request
            await screen_stream._handle_virtual_display_signal(
                hub_ws,
                screen_stream._PEERS[(1, "pc_hub")],
                "virtual_display_request",
                {"target_device_id": "and_std", "stream_id": "app_wa", "app_package": "com.whatsapp"},
            )
            self.assertEqual(len(hub_ws.sent), 1)
            self.assertEqual(hub_ws.sent[-1]["type"], "virtual_display_error")
            self.assertEqual(hub_ws.sent[-1]["error"], "turbo_required")

            # Turbo mode Android phone receives app_catalog_request & replies with sanitized response
            await screen_stream._handle_virtual_display_signal(
                hub_ws,
                screen_stream._PEERS[(1, "pc_hub")],
                "app_catalog_request",
                {"target_device_id": "and_turbo", "request_id": "r1", "packages": ["com.whatsapp", "com.android.settings"]},
            )
            self.assertEqual(phone_ws.sent[-1]["type"], "app_catalog_request")
            self.assertEqual(phone_ws.sent[-1]["from_device_id"], "pc_hub")
            self.assertEqual(phone_ws.sent[-1]["packages"], ["com.whatsapp", "com.android.settings"])

            await screen_stream._handle_virtual_display_signal(
                phone_ws,
                screen_stream._PEERS[(1, "and_turbo")],
                "app_catalog_response",
                {
                    "target_device_id": "pc_hub",
                    "request_id": "r1",
                    "icons_only": False,
                    "done": True,
                    "total": 1,
                    "apps": [{"packageName": "com.whatsapp", "label": "WhatsApp", "extra": "drop_me"}],
                },
            )
            self.assertEqual(hub_ws.sent[-1]["type"], "app_catalog_response")
            self.assertEqual(hub_ws.sent[-1]["apps"], [{"packageName": "com.whatsapp", "label": "WhatsApp"}])

            # Cross-account isolation: user 2 cannot request user 1 phone's apps
            user2_ws = _FakeWs()
            screen_stream._PEERS[(2, "evil_hub")] = {
                "user_id": 2, "username": "mallory", "device_id": "evil_hub",
                "platform": "web", "role": "client", "ws": user2_ws,
            }
            await screen_stream._handle_virtual_display_signal(
                user2_ws,
                screen_stream._PEERS[(2, "evil_hub")],
                "app_catalog_request",
                {"target_device_id": "and_turbo"},
            )
            self.assertEqual(user2_ws.sent[-1]["type"], "error")
            self.assertEqual(user2_ws.sent[-1]["code"], "peer_offline")

        asyncio.run(_run())

    def test_fase3_display_resize_virtual_only_and_clamped(self):
        import json

        class _FakeWs:
            def __init__(self):
                self.sent = []

            async def send_text(self, text):
                self.sent.append(json.loads(text))

        async def _run():
            viewer_ws = _FakeWs()
            main_ws = _FakeWs()
            virt_ws = _FakeWs()
            screen_stream._PEERS[(1, "pc_v")] = {
                "user_id": 1, "username": "alice", "device_id": "pc_v",
                "platform": "windows", "role": "client", "ws": viewer_ws,
            }
            screen_stream._PEERS[(1, "and_main")] = {
                "user_id": 1, "username": "alice", "device_id": "and_main",
                "platform": "android", "role": "both", "display_mode": "main", "ws": main_ws,
            }
            screen_stream._PEERS[(1, "and_virt")] = {
                "user_id": 1, "username": "alice", "device_id": "and_virt",
                "platform": "android", "role": "both", "display_mode": "virtual",
                "parent_host_device_id": "and_main", "ws": virt_ws,
            }
            screen_stream._SESSIONS["s_main"] = screen_stream._build_session_dict(
                session_id="s_main", host_user_id=1, host_username="alice",
                host_device_id="and_main", host_device_name="Phone",
                client_user_id=1, client_username="alice",
                client_device_id="pc_v", client_device_name="PC",
                mode="control", cross_account=False, state="streaming",
            )
            screen_stream._SESSIONS["s_virt"] = screen_stream._build_session_dict(
                session_id="s_virt", host_user_id=1, host_username="alice",
                host_device_id="and_virt", host_device_name="Phone",
                client_user_id=1, client_username="alice",
                client_device_id="pc_v", client_device_name="PC",
                mode="control", cross_account=False, state="streaming",
            )

            # Reject display_resize on main session
            await screen_stream._handle_relay_message(
                viewer_ws, screen_stream._PEERS[(1, "pc_v")], "display_resize",
                {"session_id": "s_main", "width": 900, "height": 700},
            )
            self.assertEqual(len(main_ws.sent), 0)
            self.assertEqual(viewer_ws.sent[-1]["code"], "display_resize_virtual_only")

            # Clamp and relay even dimensions on virtual session
            await screen_stream._handle_relay_message(
                viewer_ws, screen_stream._PEERS[(1, "pc_v")], "display_resize",
                {"session_id": "s_virt", "width": 2501, "height": 120},
            )
            self.assertEqual(virt_ws.sent[-1]["type"], "display_resize")
            self.assertEqual(virt_ws.sent[-1]["width"], 1920)
            self.assertEqual(virt_ws.sent[-1]["height"], 320)

            await screen_stream._handle_relay_message(
                viewer_ws, screen_stream._PEERS[(1, "pc_v")], "display_resize",
                {"session_id": "s_virt", "width": 721, "height": 1279},
            )
            self.assertEqual(virt_ws.sent[-1]["width"], 720)
            self.assertEqual(virt_ws.sent[-1]["height"], 1278)

        asyncio.run(_run())

    def test_display_power_relay(self):
        import json

        class _FakeWs:
            def __init__(self):
                self.sent = []

            async def send_text(self, text):
                self.sent.append(json.loads(text))

        async def _run():
            viewer_ws = _FakeWs()
            phone_ws = _FakeWs()
            screen_stream._PEERS[(1, "pc_p")] = {
                "user_id": 1, "username": "alice", "device_id": "pc_p",
                "platform": "windows", "role": "client", "ws": viewer_ws,
            }
            screen_stream._PEERS[(1, "and_p")] = {
                "user_id": 1, "username": "alice", "device_id": "and_p",
                "platform": "android", "role": "both", "display_mode": "main", "ws": phone_ws,
            }
            screen_stream._SESSIONS["s_pwr"] = screen_stream._build_session_dict(
                session_id="s_pwr", host_user_id=1, host_username="alice",
                host_device_id="and_p", host_device_name="Phone",
                client_user_id=1, client_username="alice",
                client_device_id="pc_p", client_device_name="PC",
                mode="control", cross_account=False, state="streaming",
            )

            await screen_stream._handle_relay_message(
                viewer_ws, screen_stream._PEERS[(1, "pc_p")], "display_power",
                {"session_id": "s_pwr", "on": False},
            )
            self.assertEqual(phone_ws.sent[-1], {"type": "display_power", "session_id": "s_pwr", "on": False})

            await screen_stream._handle_relay_message(
                viewer_ws, screen_stream._PEERS[(1, "pc_p")], "display_power",
                {"session_id": "s_pwr", "on": True},
            )
            self.assertEqual(phone_ws.sent[-1], {"type": "display_power", "session_id": "s_pwr", "on": True})

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()

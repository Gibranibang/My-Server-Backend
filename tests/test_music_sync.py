import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

BACKEND_DIR = str(Path(__file__).resolve().parent.parent)
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app.auth import create_access_token, create_stream_token, verify_access_token
from app.database import (
    create_or_update_user,
    delete_music_saved_room,
    get_user_by_username,
    init_db,
    list_music_saved_rooms,
    update_music_saved_room_device_offset,
    upsert_music_saved_room,
)

try:
    from fastapi.testclient import TestClient
    from app.main import app
    from app.routers import music_sync
    _HAS_FASTAPI = True
except ImportError:
    TestClient = None
    app = None
    music_sync = None
    _HAS_FASTAPI = False


class StreamTokenScopeTests(unittest.TestCase):
    def test_create_stream_token_preserves_token_version_and_path(self):
        tok = create_stream_token("alice", 7, "Music\\demo.mp3", ttl_seconds=600, token_version=4)
        payload = verify_access_token(tok)
        self.assertIsNotNone(payload)
        self.assertEqual(payload["sub"], "alice")
        self.assertEqual(payload["uid"], 7)
        self.assertEqual(payload["scope"], "stream")
        self.assertEqual(payload["path"], "Music/demo.mp3")
        self.assertEqual(payload["tv"], 4)


class MusicSavedRoomsDbTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "saved_rooms.db")
        init_db(self.db_path)
        create_or_update_user("alice", "AlicePass123!", role="admin", allowed_disks=[], db_path=self.db_path)
        create_or_update_user("bob", "BobPass123!", role="user", allowed_disks=[], db_path=self.db_path)
        self.alice = get_user_by_username("alice", db_path=self.db_path)
        self.bob = get_user_by_username("bob", db_path=self.db_path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_saved_rooms_crud_isolation_and_per_device_offsets(self):
        r1 = upsert_music_saved_room(
            user_id=self.alice["id"],
            username="alice",
            room_code="ab12cd",
            name="Bedroom",
            allow_guest_control=True,
            device_id="dev_phone",
            offset_ms=140,
            db_path=self.db_path,
        )
        self.assertEqual(r1["room_code"], "AB12CD")
        self.assertTrue(r1["allow_guest_control"])
        self.assertEqual(r1["device_offsets"]["dev_phone"], 140)

        # Second device stores its own offset & clamps extremes
        ok_ipad = update_music_saved_room_device_offset(
            user_id=self.alice["id"],
            room_code="AB12CD",
            device_id="dev_ipad",
            offset_ms=-80,
            db_path=self.db_path,
        )
        self.assertTrue(ok_ipad)
        update_music_saved_room_device_offset(
            user_id=self.alice["id"],
            room_code="AB12CD",
            device_id="dev_max",
            offset_ms=999,
            db_path=self.db_path,
        )
        update_music_saved_room_device_offset(
            user_id=self.alice["id"],
            room_code="AB12CD",
            device_id="dev_min",
            offset_ms=-999,
            db_path=self.db_path,
        )

        # Rename preserves existing offsets and allow_guest_control when None
        r1_ren = upsert_music_saved_room(
            user_id=self.alice["id"],
            username="alice",
            room_code="AB12CD",
            name="PC + iPad",
            allow_guest_control=None,
            db_path=self.db_path,
        )
        self.assertEqual(r1_ren["name"], "PC + iPad")
        self.assertTrue(r1_ren["allow_guest_control"])
        self.assertEqual(r1_ren["device_offsets"]["dev_phone"], 140)
        self.assertEqual(r1_ren["device_offsets"]["dev_ipad"], -80)
        self.assertEqual(r1_ren["device_offsets"]["dev_max"], 500)
        self.assertEqual(r1_ren["device_offsets"]["dev_min"], -500)

        # Bob cannot see or delete Alice's saved room
        self.assertEqual(list_music_saved_rooms(self.bob["id"], db_path=self.db_path), [])
        self.assertFalse(delete_music_saved_room(self.bob["id"], "AB12CD", db_path=self.db_path))

        # Second and third rooms coexist cleanly alongside first
        upsert_music_saved_room(
            user_id=self.alice["id"],
            username="alice",
            room_code="XY98ZW",
            name="Living Room",
            db_path=self.db_path,
        )
        upsert_music_saved_room(
            user_id=self.alice["id"],
            username="alice",
            room_code="PQ45MN",
            name="iPad Setup",
            db_path=self.db_path,
        )
        alice_rooms = list_music_saved_rooms(self.alice["id"], db_path=self.db_path)
        self.assertEqual(len(alice_rooms), 3)
        self.assertTrue(delete_music_saved_room(self.alice["id"], "AB12CD", db_path=self.db_path))
        self.assertEqual(len(list_music_saved_rooms(self.alice["id"], db_path=self.db_path)), 2)
        self.assertIn("XY98ZW", [r["room_code"] for r in list_music_saved_rooms(self.alice["id"], db_path=self.db_path)])
        self.assertIn("PQ45MN", [r["room_code"] for r in list_music_saved_rooms(self.alice["id"], db_path=self.db_path)])


@unittest.skipUnless(_HAS_FASTAPI, "fastapi not installed in this environment")
class MusicSyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "test.db")
        self.storage_dir = Path(self.tmp.name) / "storage"
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        self.track_file = self.storage_dir / "Music" / "demo.mp3"
        self.track_file.parent.mkdir(parents=True, exist_ok=True)
        self.track_file.write_bytes(b"ID3" + b"\x00" * 64)
        init_db(self.db_path)

        create_or_update_user("alice", "AlicePass123!", role="admin", allowed_disks=[], db_path=self.db_path)
        create_or_update_user("bob", "BobPass123!", role="user", allowed_disks=["OtherDisk"], db_path=self.db_path)

        from app.database import get_user_by_username
        self.alice = get_user_by_username("alice", db_path=self.db_path)
        self.bob = get_user_by_username("bob", db_path=self.db_path)
        self.alice_tok = create_access_token(
            username="alice",
            role="admin",
            user_id=self.alice["id"],
            allowed_disks=[],
            token_version=self.alice.get("token_version") or 1,
        )
        self.bob_tok = create_access_token(
            username="bob",
            role="user",
            user_id=self.bob["id"],
            allowed_disks=["OtherDisk"],
            token_version=self.bob.get("token_version") or 1,
        )

        music_sync._DEVICES.clear()
        music_sync._ROOMS.clear()

        self.db_patch = patch("app.database.DB_PATH", self.db_path)
        self.st_patch = patch("app.routers.music_sync.STORAGE_DIR", str(self.storage_dir))
        self.db_patch.start()
        self.st_patch.start()
        self.client = TestClient(app)

    def tearDown(self):
        self.st_patch.stop()
        self.db_patch.stop()
        music_sync._DEVICES.clear()
        music_sync._ROOMS.clear()
        self.tmp.cleanup()

    def test_ws_rejects_missing_token(self):
        with self.assertRaises(Exception):
            with self.client.websocket_connect("/api/v1/music-sync/ws?device_id=dev_x"):
                pass

    def test_own_device_handoff_and_cross_user_isolation(self):
        track = {
            "source": "server",
            "path": "Music/demo.mp3",
            "title": "Demo Song",
            "artist": "Artist",
            "duration": 180,
        }
        with self.client.websocket_connect(
            f"/api/v1/music-sync/ws?token={self.alice_tok}&device_id=alice_phone&device_name=Phone&platform=android"
        ) as ws_a1, self.client.websocket_connect(
            f"/api/v1/music-sync/ws?token={self.alice_tok}&device_id=alice_pc&device_name=PC&platform=web"
        ) as ws_a2, self.client.websocket_connect(
            f"/api/v1/music-sync/ws?token={self.bob_tok}&device_id=bob_phone&device_name=BobPhone&platform=android"
        ) as ws_b:
            self.assertEqual(ws_a1.receive_json()["type"], "hello_ack")
            self.assertEqual(ws_a2.receive_json()["type"], "hello_ack")
            self.assertEqual(ws_b.receive_json()["type"], "hello_ack")

            # Drain initial devices_update messages
            def recv_until(ws, expected):
                for _ in range(10):
                    m = ws.receive_json()
                    if m.get("type") == expected:
                        return m
                self.fail(f"Did not receive {expected}")

            # Alice cannot handoff to Bob's device
            ws_a1.send_json({"type": "handoff", "target_device_id": "bob_phone", "track": track, "is_playing": True, "position_sec": 12})
            err = recv_until(ws_a1, "error")
            self.assertEqual(err["code"], "forbidden")

            # Alice can handoff to her own PC
            ws_a1.send_json({"type": "handoff", "target_device_id": "alice_pc", "track": track, "is_playing": True, "position_sec": 42.5})
            sent = recv_until(ws_a1, "handoff_sent")
            self.assertEqual(sent["target_device_id"], "alice_pc")
            recv = recv_until(ws_a2, "handoff_receive")
            self.assertEqual(recv["track"]["path"], "Music/demo.mp3")
            self.assertAlmostEqual(recv["position_sec"], 42.5, places=1)

            # Local Phone track rejected
            ws_a1.send_json({"type": "handoff", "target_device_id": "alice_pc", "track": {"source": "phone", "path": "/sdcard/a.mp3"}})
            err2 = recv_until(ws_a1, "error")
            self.assertEqual(err2["code"], "server_only")

    def test_cross_account_room_permissions_and_stream_token(self):
        track = {
            "source": "server",
            "path": "Music/demo.mp3",
            "title": "Demo Song",
            "artist": "Artist",
            "duration": 180,
        }

        def recv_until(ws, expected):
            for _ in range(12):
                m = ws.receive_json()
                if m.get("type") == expected:
                    return m
            self.fail(f"Did not receive {expected}")

        with self.client.websocket_connect(
            f"/api/v1/music-sync/ws?token={self.alice_tok}&device_id=host_dev&device_name=Host&platform=android"
        ) as ws_host, self.client.websocket_connect(
            f"/api/v1/music-sync/ws?token={self.bob_tok}&device_id=guest_dev&device_name=Guest&platform=web"
        ) as ws_guest:
            recv_until(ws_host, "hello_ack")
            recv_until(ws_guest, "hello_ack")

            ws_host.send_json({"type": "room_create", "track": track, "is_playing": True, "position_sec": 5})
            rs = recv_until(ws_host, "room_state")
            code = rs["code"]
            self.assertEqual(len(code), 6)
            self.assertFalse(rs["allow_guest_control"])
            tok_payload = verify_access_token(rs["stream_token"])
            self.assertIsNotNone(tok_payload)
            self.assertEqual(tok_payload["scope"], "stream")
            self.assertEqual(tok_payload["path"], "Music/demo.mp3")
            self.assertEqual(tok_payload["sub"], "alice")

            # Guest joins room
            ws_guest.send_json({"type": "room_join", "code": code})
            rs_g = recv_until(ws_guest, "room_state")
            self.assertEqual(len(rs_g["members"]), 2)
            self.assertTrue(bool(rs_g["stream_token"]))

            # Guest cannot pause by default
            ws_guest.send_json({"type": "room_sync", "action": "pause", "is_playing": False})
            err_g = recv_until(ws_guest, "error")
            self.assertEqual(err_g["code"], "forbidden")

            # Host enables guest control
            ws_host.send_json({"type": "room_settings", "allow_guest_control": True})
            rs_h2 = recv_until(ws_host, "room_state")
            self.assertTrue(rs_h2["allow_guest_control"])
            recv_until(ws_guest, "room_state")

            # Guest can now pause/seek
            ws_guest.send_json({"type": "room_sync", "action": "pause", "is_playing": False, "position_sec": 22})
            rs_paused = recv_until(ws_host, "room_state")
            self.assertFalse(rs_paused["is_playing"])
            self.assertAlmostEqual(rs_paused["position_sec"], 22, places=0)

            # Host ends room
            ws_host.send_json({"type": "room_end"})
            ended = recv_until(ws_guest, "room_ended")
            self.assertEqual(ended["code"], code)

    def test_saved_rooms_ws_lifecycle(self):
        track = {
            "source": "server",
            "path": "Music/demo.mp3",
            "title": "Demo Song",
            "artist": "Artist",
            "duration": 180,
        }

        def recv_until(ws, expected):
            for _ in range(12):
                m = ws.receive_json()
                if m.get("type") == expected:
                    return m
            self.fail(f"Did not receive {expected}")

        with self.client.websocket_connect(
            f"/api/v1/music-sync/ws?token={self.alice_tok}&device_id=dev_phone&device_name=Phone&platform=android"
        ) as ws_phone:
            ack = recv_until(ws_phone, "hello_ack")
            self.assertEqual(ack.get("saved_rooms"), [])

            # Save a new persistent room setup
            ws_phone.send_json({"type": "room_save", "name": "Bedroom", "offset_ms": 120})
            saved_ack = recv_until(ws_phone, "room_saved_ack")
            saved_code = saved_ack["code"]
            self.assertEqual(len(saved_code), 6)
            upd = recv_until(ws_phone, "saved_rooms_update")
            self.assertEqual(upd["saved_rooms"][0]["code"], saved_code)
            self.assertEqual(upd["saved_rooms"][0]["my_offset_ms"], 120)

            # Start saved room by code
            ws_phone.send_json({"type": "room_create", "code": saved_code, "room_name": "Bedroom", "track": track, "is_playing": False, "position_sec": 0})
            rs = recv_until(ws_phone, "room_state")
            self.assertEqual(rs["code"], saved_code)
            self.assertEqual(rs["room_name"], "Bedroom")

            # Update per-device offset
            ws_phone.send_json({"type": "room_set_device_offset", "code": saved_code, "offset_ms": -60})
            upd2 = recv_until(ws_phone, "saved_rooms_update")
            self.assertEqual(upd2["saved_rooms"][0]["my_offset_ms"], -60)

            # End & delete
            ws_phone.send_json({"type": "room_end"})
            recv_until(ws_phone, "room_ended")
            ws_phone.send_json({"type": "room_saved_delete", "code": saved_code})
            upd3 = recv_until(ws_phone, "saved_rooms_update")
            self.assertEqual(upd3["saved_rooms"], [])

    def test_saved_room_create_new_never_overwrites_and_non_host_track_switch(self):
        track2_file = self.storage_dir / "Music" / "demo2.mp3"
        track2_file.write_bytes(b"ID3" + b"\x00" * 64)
        track1 = {"source": "server", "path": "Music/demo.mp3", "title": "Demo 1", "artist": "Artist", "duration": 180}
        track2 = {"source": "server", "path": "Music/demo2.mp3", "title": "Demo 2", "artist": "Artist", "duration": 180}

        def recv_until(ws, expected):
            for _ in range(16):
                m = ws.receive_json()
                if m.get("type") == expected:
                    return m
            self.fail(f"Did not receive {expected}")

        with self.client.websocket_connect(
            f"/api/v1/music-sync/ws?token={self.alice_tok}&device_id=alice_host&device_name=Host&platform=android"
        ) as ws_host, self.client.websocket_connect(
            f"/api/v1/music-sync/ws?token={self.alice_tok}&device_id=alice_ipad&device_name=iPad&platform=web"
        ) as ws_ipad, self.client.websocket_connect(
            f"/api/v1/music-sync/ws?token={self.bob_tok}&device_id=bob_guest&device_name=Bob&platform=web"
        ) as ws_bob:
            recv_until(ws_host, "hello_ack")
            recv_until(ws_ipad, "hello_ack")
            recv_until(ws_bob, "hello_ack")

            # Save first room and start it
            ws_host.send_json({"type": "room_save", "create_new": True, "name": "Room 1", "offset_ms": 0})
            c1 = recv_until(ws_host, "room_saved_ack")["code"]
            ws_host.send_json({"type": "room_create", "code": c1, "room_name": "Room 1", "allow_guest_control": True, "track": track1, "is_playing": True, "position_sec": 0})
            recv_until(ws_host, "room_state")

            # Creating a second setup while inside active room must NOT overwrite Room 1
            ws_host.send_json({"type": "room_save", "create_new": True, "name": "Room 2", "offset_ms": 100})
            c2 = recv_until(ws_host, "room_saved_ack")["code"]
            self.assertNotEqual(c1, c2)
            upd = recv_until(ws_host, "saved_rooms_update")
            self.assertEqual(len(upd["saved_rooms"]), 2)

            # Same-account non-host device CAN switch track when allow_guest_control is True
            ws_ipad.send_json({"type": "room_join", "code": c1})
            recv_until(ws_ipad, "room_state")
            ws_ipad.send_json({"type": "room_sync", "action": "track", "track": track2, "is_playing": True, "position_sec": 0})
            rs_t2 = recv_until(ws_host, "room_state")
            self.assertEqual(rs_t2["track"]["path"], "Music/demo2.mp3")

            # Cross-account guest without access to Music/ is STILL rejected
            ws_bob.send_json({"type": "room_join", "code": c1})
            recv_until(ws_bob, "room_state")
            ws_bob.send_json({"type": "room_sync", "action": "track", "track": track1, "is_playing": True, "position_sec": 0})
            err = recv_until(ws_bob, "error")
            self.assertEqual(err["code"], "forbidden")

            ws_host.send_json({"type": "room_end"})
            recv_until(ws_ipad, "room_ended")


if __name__ == "__main__":
    unittest.main()

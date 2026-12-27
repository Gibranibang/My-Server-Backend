import asyncio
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
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.main import app
    from app.routers import music_sync
    _HAS_FASTAPI = True
except ImportError:
    FastAPI = None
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

    def test_saved_rooms_volumes_migration_and_clamping(self):
        from app.database import get_db, update_music_saved_room_volumes

        # Simulate legacy table without master_volume/master_muted/device_volumes_json
        legacy_db = str(Path(self.tmp.name) / "legacy_vol.db")
        init_db(legacy_db)
        create_or_update_user("alice", "AlicePass123!", role="admin", allowed_disks=[], db_path=legacy_db)
        alice_leg = get_user_by_username("alice", db_path=legacy_db)
        with get_db(legacy_db) as conn:
            conn.execute("DROP TABLE music_saved_rooms")
            conn.execute(
                """
                CREATE TABLE music_saved_rooms (
                    id TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    username TEXT NOT NULL,
                    name TEXT NOT NULL,
                    room_code TEXT NOT NULL,
                    allow_guest_control INTEGER NOT NULL DEFAULT 0,
                    device_offsets_json TEXT NOT NULL DEFAULT '{}',
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    UNIQUE(user_id, room_code)
                )
                """
            )
            conn.commit()
        upsert_music_saved_room(
            user_id=alice_leg["id"],
            username="alice",
            room_code="VL1234",
            name="Studio",
            master_volume=145,
            master_muted=True,
            device_volumes={"dev_a": {"volume": -10, "muted": False}, "dev_b": {"volume": 72, "muted": True}},
            db_path=legacy_db,
        )
        rows = list_music_saved_rooms(alice_leg["id"], db_path=legacy_db)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["master_volume"], 100)
        self.assertTrue(rows[0]["master_muted"])
        self.assertEqual(rows[0]["device_volumes"]["dev_a"], {"volume": 0, "muted": False})
        self.assertEqual(rows[0]["device_volumes"]["dev_b"], {"volume": 72, "muted": True})

        ok = update_music_saved_room_volumes(
            user_id=alice_leg["id"],
            room_code="VL1234",
            master_volume=65,
            master_muted=False,
            device_id="dev_a",
            device_volume=80,
            device_muted=True,
            db_path=legacy_db,
        )
        self.assertTrue(ok)
        rows2 = list_music_saved_rooms(alice_leg["id"], db_path=legacy_db)
        self.assertEqual(rows2[0]["master_volume"], 65)
        self.assertFalse(rows2[0]["master_muted"])
        self.assertEqual(rows2[0]["device_volumes"]["dev_a"], {"volume": 80, "muted": True})
        self.assertEqual(rows2[0]["device_volumes"]["dev_b"], {"volume": 72, "muted": True})

        # Cross-user isolation
        self.assertFalse(
            update_music_saved_room_volumes(
                user_id=self.bob["id"],
                room_code="VL1234",
                master_volume=10,
                db_path=legacy_db,
            )
        )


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
            token_version=self.alice.get("token_version") or 1,
        )
        self.bob_tok = create_access_token(
            username="bob",
            role="user",
            user_id=self.bob["id"],
            token_version=self.bob.get("token_version") or 1,
        )

        music_sync._LOCK = asyncio.Lock()
        music_sync._DEVICES.clear()
        music_sync._ROOMS.clear()

        self.db_patch = patch("app.database.DB_PATH", self.db_path)
        self.st_patch = patch("app.routers.music_sync.STORAGE_DIR", str(self.storage_dir))
        self.db_patch.start()
        self.st_patch.start()
        ws_app = FastAPI()
        ws_app.include_router(music_sync.router)
        self.client = TestClient(ws_app)
        self.client.__enter__()

    def tearDown(self):
        try:
            self.client.__exit__(None, None, None)
        finally:
            self.st_patch.stop()
            self.db_patch.stop()
            music_sync._DEVICES.clear()
            music_sync._ROOMS.clear()
            music_sync._LOCK = asyncio.Lock()
            self.tmp.cleanup()

    def test_music_sync_router_mounted_on_main_app(self):
        router_paths = {getattr(r, "path", "") for r in getattr(music_sync.router, "routes", [])}
        self.assertIn("/api/v1/music-sync/ws", router_paths)
        main_src = (Path(BACKEND_DIR) / "app" / "main.py").read_text(encoding="utf-8")
        self.assertIn("app.include_router(music_sync.router)", main_src)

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

        def recv_until(ws, expected, predicate=None):
            for _ in range(20):
                m = ws.receive_json()
                if m.get("type") == expected and (predicate is None or predicate(m)):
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
            rs_h2 = recv_until(ws_host, "room_state", lambda m: m.get("allow_guest_control") is True)
            self.assertTrue(rs_h2["allow_guest_control"])
            recv_until(ws_guest, "room_state", lambda m: m.get("allow_guest_control") is True)

            # Guest can now pause/seek
            ws_guest.send_json({"type": "room_sync", "action": "pause", "is_playing": False, "position_sec": 22})
            rs_paused = recv_until(ws_host, "room_state", lambda m: m.get("is_playing") is False)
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

        def recv_until(ws, expected, predicate=None):
            for _ in range(16):
                m = ws.receive_json()
                if m.get("type") == expected and (predicate is None or predicate(m)):
                    return m
            self.fail(f"Did not receive {expected}")

        with self.client.websocket_connect(
            f"/api/v1/music-sync/ws?token={self.alice_tok}&device_id=dev_phone&device_name=Phone&platform=android"
        ) as ws_phone:
            ack = recv_until(ws_phone, "hello_ack")
            self.assertEqual(ack.get("saved_rooms"), [])

            # Save a new persistent room setup (server emits saved_rooms_update before room_saved_ack)
            ws_phone.send_json({"type": "room_save", "name": "Bedroom", "offset_ms": 120})
            upd = recv_until(ws_phone, "saved_rooms_update")
            saved_ack = recv_until(ws_phone, "room_saved_ack")
            saved_code = saved_ack["code"]
            self.assertEqual(len(saved_code), 6)
            self.assertEqual(upd["saved_rooms"][0]["code"], saved_code)
            self.assertEqual(upd["saved_rooms"][0]["my_offset_ms"], 120)

            # Start saved room by code
            ws_phone.send_json({"type": "room_create", "code": saved_code, "room_name": "Bedroom", "track": track, "is_playing": False, "position_sec": 0})
            rs = recv_until(ws_phone, "room_state")
            self.assertEqual(rs["code"], saved_code)
            self.assertEqual(rs["room_name"], "Bedroom")

            # Update per-device offset
            ws_phone.send_json({"type": "room_set_device_offset", "code": saved_code, "offset_ms": -60})
            upd2 = recv_until(
                ws_phone,
                "saved_rooms_update",
                lambda m: m.get("saved_rooms") and m["saved_rooms"][0].get("my_offset_ms") == -60,
            )
            self.assertEqual(upd2["saved_rooms"][0]["my_offset_ms"], -60)

            # End & delete
            ws_phone.send_json({"type": "room_end"})
            recv_until(ws_phone, "room_ended")
            ws_phone.send_json({"type": "room_saved_delete", "code": saved_code})
            upd3 = recv_until(
                ws_phone,
                "saved_rooms_update",
                lambda m: m.get("saved_rooms") == [],
            )
            self.assertEqual(upd3["saved_rooms"], [])

    def test_room_volume_universal_and_per_device_ws(self):
        track = {"key": "server:Music/demo.mp3", "title": "Demo", "artist": "Art", "format": "MP3", "folder": "Music", "path": "Music/demo.mp3", "source": "server", "duration": 180}

        def recv_until(ws, expected, predicate=None):
            for _ in range(25):
                m = ws.receive_json()
                if m.get("type") == expected and (predicate is None or predicate(m)):
                    return m
            self.fail(f"Did not receive {expected}")

        with self.client.websocket_connect(
            f"/api/v1/music-sync/ws?token={self.alice_tok}&device_id=host_dev&device_name=Host%20iPad&platform=web"
        ) as ws_host, self.client.websocket_connect(
            f"/api/v1/music-sync/ws?token={self.bob_tok}&device_id=guest_dev&device_name=Guest%20Phone&platform=android"
        ) as ws_guest:
            recv_until(ws_host, "hello_ack")
            recv_until(ws_guest, "hello_ack")
            ws_host.send_json({"type": "room_create", "track": track, "is_playing": False, "position_sec": 0})
            rs = recv_until(ws_host, "room_state")
            code = rs["code"]
            self.assertEqual(rs["master_volume"], 100)
            self.assertFalse(rs["master_muted"])

            ws_guest.send_json({"type": "room_join", "code": code})
            recv_until(ws_guest, "room_state")

            # Host sets universal volume -> both receive room_volume_update
            ws_host.send_json({"type": "room_set_volume", "scope": "universal", "volume": 60, "muted": False})
            uh = recv_until(ws_host, "room_volume_update", lambda m: m.get("scope") == "universal")
            ug = recv_until(ws_guest, "room_volume_update", lambda m: m.get("scope") == "universal")
            self.assertEqual(uh["master_volume"], 60)
            self.assertEqual(ug["master_volume"], 60)

            # Guest can adjust own device volume always
            ws_guest.send_json({"type": "room_set_volume", "scope": "device", "target_device_id": "guest_dev", "volume": 45, "muted": False})
            dg = recv_until(ws_guest, "room_volume_update", lambda m: m.get("scope") == "device" and m.get("target_device_id") == "guest_dev")
            self.assertEqual(dg["volume"], 45)

            # Guest cannot adjust universal volume when allow_guest_control=False
            ws_guest.send_json({"type": "room_set_volume", "scope": "universal", "volume": 10})
            err = recv_until(ws_guest, "error")
            self.assertEqual(err["code"], "forbidden")

            # Save room snapshots universal & per-device volumes
            ws_host.send_json({"type": "room_save", "code": code, "name": "VolRoom"})
            recv_until(ws_host, "room_saved_ack")
            ws_host.send_json({"type": "room_end"})
            recv_until(ws_host, "room_ended")

            # Adjust saved room universal volume offline & restart -> restored
            ws_host.send_json({"type": "room_saved_set_volume", "code": code, "volume": 75, "muted": True})
            upd_s = recv_until(ws_host, "saved_rooms_update", lambda m: m.get("saved_rooms") and m["saved_rooms"][0].get("master_volume") == 75)
            self.assertTrue(upd_s["saved_rooms"][0]["master_muted"])

            ws_host.send_json({"type": "room_create", "code": code, "track": track, "is_playing": False, "position_sec": 0})
            rs2 = recv_until(ws_host, "room_state")
            self.assertEqual(rs2["master_volume"], 75)
            self.assertTrue(rs2["master_muted"])
            host_member = [m for m in rs2["members"] if m["device_id"] == "host_dev"][0]
            self.assertEqual(host_member["volume"], 100)

    def test_saved_room_create_new_never_overwrites_and_non_host_track_switch(self):
        track2_file = self.storage_dir / "Music" / "demo2.mp3"
        track2_file.write_bytes(b"ID3" + b"\x00" * 64)
        track1 = {"source": "server", "path": "Music/demo.mp3", "title": "Demo 1", "artist": "Artist", "duration": 180}
        track2 = {"source": "server", "path": "Music/demo2.mp3", "title": "Demo 2", "artist": "Artist", "duration": 180}

        def recv_until(ws, expected, predicate=None):
            for _ in range(24):
                m = ws.receive_json()
                if m.get("type") == expected and (predicate is None or predicate(m)):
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

            # Save first room and start it (server emits saved_rooms_update before room_saved_ack)
            ws_host.send_json({"type": "room_save", "create_new": True, "name": "Room 1", "offset_ms": 0})
            recv_until(ws_host, "saved_rooms_update", lambda m: len(m.get("saved_rooms", [])) == 1)
            c1 = recv_until(ws_host, "room_saved_ack")["code"]
            ws_host.send_json({"type": "room_create", "code": c1, "room_name": "Room 1", "allow_guest_control": True, "track": track1, "is_playing": True, "position_sec": 0})
            recv_until(ws_host, "room_state")

            # Creating a second setup while inside active room must NOT overwrite Room 1
            ws_host.send_json({"type": "room_save", "create_new": True, "name": "Room 2", "offset_ms": 100})
            upd = recv_until(ws_host, "saved_rooms_update", lambda m: len(m.get("saved_rooms", [])) == 2)
            c2 = recv_until(ws_host, "room_saved_ack")["code"]
            self.assertNotEqual(c1, c2)
            self.assertEqual(len(upd["saved_rooms"]), 2)

            # Same-account non-host device CAN switch track when allow_guest_control is True
            ws_ipad.send_json({"type": "room_join", "code": c1})
            recv_until(ws_ipad, "room_state")
            ws_ipad.send_json({"type": "room_sync", "action": "track", "track": track2, "is_playing": True, "position_sec": 0})
            rs_t2 = recv_until(ws_host, "room_state", lambda m: (m.get("track") or {}).get("path") == "Music/demo2.mp3")
            self.assertEqual(rs_t2["track"]["path"], "Music/demo2.mp3")

            # Cross-account guest without access to Music/ is STILL rejected
            ws_bob.send_json({"type": "room_join", "code": c1})
            recv_until(ws_bob, "room_state")
            ws_bob.send_json({"type": "room_sync", "action": "track", "track": track1, "is_playing": True, "position_sec": 0})
            err = recv_until(ws_bob, "error")
            self.assertEqual(err["code"], "forbidden")

            ws_host.send_json({"type": "room_end"})
            recv_until(ws_ipad, "room_ended")

    def test_ping_float_precision_and_heartbeat_webaudio_protection(self):
        import time

        track = {"source": "server", "path": "Music/demo.mp3", "title": "Demo 1", "artist": "Artist", "duration": 180}

        def recv_until(ws, expected):
            for _ in range(16):
                m = ws.receive_json()
                if m.get("type") == expected:
                    return m
            self.fail(f"Did not receive {expected}")

        with self.client.websocket_connect(
            f"/api/v1/music-sync/ws?token={self.alice_tok}&device_id=hb_host&device_name=Host&platform=android"
        ) as ws_host, self.client.websocket_connect(
            f"/api/v1/music-sync/ws?token={self.alice_tok}&device_id=hb_guest&device_name=Guest&platform=web"
        ) as ws_guest:
            ack = recv_until(ws_host, "hello_ack")
            self.assertIsInstance(ack["server_ms"], float)
            recv_until(ws_guest, "hello_ack")

            ws_host.send_json({"type": "ping", "t0": 1234.56})
            pong = recv_until(ws_host, "pong")
            self.assertEqual(pong["t0"], 1234.56)
            self.assertIsInstance(pong["server_ms"], float)

            ws_host.send_json({"type": "room_create", "track": track, "is_playing": True, "position_sec": 10.0})
            rs = recv_until(ws_host, "room_state")
            code = rs["code"]
            ws_guest.send_json({"type": "room_join", "code": code})
            recv_until(ws_guest, "room_state")

            room = music_sync._ROOMS[code]
            room.awaiting_ready = False
            room.play_at_ts = 0.0
            base_pos = music_sync._current_room_pos(room)
            base_ts = room.server_ts

            # Small WebAudio heartbeat must NOT overwrite immutable room timeline
            ws_host.send_json({
                "type": "room_heartbeat",
                "is_playing": True,
                "position_sec": base_pos + 0.05,
                "client_server_ts": time.time(),
                "engine": "webaudio",
            })
            # Send a stream heartbeat right after with slightly fast Host clock to prove symmetric clamp & delivery
            ws_host.send_json({
                "type": "room_heartbeat",
                "is_playing": True,
                "position_sec": 42.0,
                "client_server_ts": time.time() + 0.15,
                "engine": "stream",
            })
            anchor = recv_until(ws_guest, "room_anchor")
            self.assertAlmostEqual(anchor["position_sec"], 41.85, delta=0.08)
            self.assertNotEqual(room.server_ts, base_ts)

            ws_host.send_json({"type": "room_end"})
            recv_until(ws_guest, "room_ended")

    def test_sleep_exclusion_host_handover_and_resync(self):
        track = {"source": "server", "path": "Music/demo.mp3", "title": "Demo 1", "artist": "Artist", "duration": 180}

        def recv_until(ws, expected, predicate=None):
            for _ in range(24):
                m = ws.receive_json()
                if m.get("type") == expected and (predicate is None or predicate(m)):
                    return m
            self.fail(f"Did not receive {expected}")

        with self.client.websocket_connect(
            f"/api/v1/music-sync/ws?token={self.alice_tok}&device_id=h_android&device_name=Android&platform=android"
        ) as ws_host, self.client.websocket_connect(
            f"/api/v1/music-sync/ws?token={self.alice_tok}&device_id=g_ipad&device_name=iPad&platform=web"
        ) as ws_ipad:
            recv_until(ws_host, "hello_ack")
            recv_until(ws_ipad, "hello_ack")

            ws_host.send_json({"type": "room_create", "track": track, "is_playing": False, "position_sec": 0})
            code = recv_until(ws_host, "room_state")["code"]
            ws_ipad.send_json({"type": "room_join", "code": code})
            recv_until(ws_ipad, "room_state")

            # iPad reports sleeping; Host switches track -> must skip barrier (instant start)
            ws_ipad.send_json({"type": "device_state", "asleep": True})
            rs_sleep = recv_until(
                ws_host,
                "room_state",
                lambda m: any(x["device_id"] == "g_ipad" and x["asleep"] for x in m.get("members", [])),
            )
            ipad_entry = [m for m in rs_sleep["members"] if m["device_id"] == "g_ipad"][0]
            self.assertTrue(ipad_entry["asleep"])

            ws_host.send_json({"type": "room_sync", "action": "play", "is_playing": True, "position_sec": 5.0})
            rs_play = recv_until(ws_host, "room_state", lambda m: m.get("is_playing") is True)
            self.assertFalse(rs_play["awaiting_ready"])
            self.assertTrue(rs_play["is_playing"])
            recv_until(ws_ipad, "room_state", lambda m: m.get("is_playing") is True and not m.get("meta_only"))

            # srv_pong and room_resync on wake
            ws_ipad.send_json({"type": "srv_pong", "ts": 1.0})
            ws_ipad.send_json({"type": "device_state", "asleep": False})
            rs_wake = recv_until(ws_ipad, "room_state", lambda m: m.get("actor_device_id") == "g_ipad" and not m.get("meta_only"))
            self.assertFalse(rs_wake["meta_only"])
            self.assertTrue(rs_wake["is_playing"])

            ws_ipad.send_json({"type": "room_resync"})
            rs_resync = recv_until(ws_ipad, "room_state", lambda m: m.get("force_apply") is True and m.get("actor_device_id") == "")
            self.assertEqual(rs_resync["code"], code)

        # ws_host exited context unexpectedly while ws_ipad awake in a fresh block: verify promotion
        with self.client.websocket_connect(
            f"/api/v1/music-sync/ws?token={self.alice_tok}&device_id=promo_pc&device_name=PC&platform=web"
        ) as ws_pc:
            recv_until(ws_pc, "hello_ack")
            with self.client.websocket_connect(
                f"/api/v1/music-sync/ws?token={self.alice_tok}&device_id=drop_host&device_name=DropHost&platform=android"
            ) as ws_drop:
                recv_until(ws_drop, "hello_ack")
                ws_drop.send_json({"type": "room_create", "track": track, "is_playing": True, "position_sec": 12.0})
                code2 = recv_until(ws_drop, "room_state")["code"]
                ws_pc.send_json({"type": "room_join", "code": code2})
                recv_until(ws_pc, "room_state")
            rs_promo = recv_until(ws_pc, "room_state", lambda m: m.get("host_device_id") == "promo_pc")
            self.assertEqual(rs_promo["host_device_id"], "promo_pc")
            self.assertTrue(rs_promo["is_playing"])
            self.assertIn("Host moved to PC", rs_promo.get("notice", ""))
            ws_pc.send_json({"type": "room_end"})

    def test_playback_status_updated_at_and_remote_play_track(self):
        track = {"source": "server", "path": "Music/demo.mp3", "title": "Demo B", "artist": "Artist", "duration": 210}

        def recv_until(ws, expected, predicate=None):
            for _ in range(20):
                m = ws.receive_json()
                if m.get("type") == expected and (predicate is None or predicate(m)):
                    return m
            self.fail(f"Did not receive {expected}")

        with self.client.websocket_connect(
            f"/api/v1/music-sync/ws?token={self.alice_tok}&device_id=ctrl_dev&device_name=Phone&platform=android"
        ) as ws_ctrl, self.client.websocket_connect(
            f"/api/v1/music-sync/ws?token={self.alice_tok}&device_id=out_dev&device_name=PC&platform=web"
        ) as ws_out:
            recv_until(ws_ctrl, "hello_ack")
            recv_until(ws_out, "hello_ack")

            ws_out.send_json({
                "type": "playback_status",
                "track": track,
                "is_playing": True,
                "position_sec": 33.5,
                "duration": 210,
                "volume": 0.75,
            })
            du = recv_until(
                ws_ctrl,
                "devices_update",
                lambda m: any(d["device_id"] == "out_dev" and d.get("track") for d in m.get("devices", [])),
            )
            out_entry = [d for d in du["devices"] if d["device_id"] == "out_dev"][0]
            self.assertIn("updated_at", out_entry)
            self.assertGreater(out_entry["updated_at"], 0)
            self.assertEqual(out_entry["track"]["path"], "Music/demo.mp3")

            ws_ctrl.send_json({
                "type": "remote_cmd",
                "target_device_id": "out_dev",
                "action": "play_track",
                "track": track,
                "position_sec": 12.0,
                "is_playing": True,
            })
            rc = recv_until(ws_out, "remote_cmd")
            self.assertEqual(rc["action"], "play_track")
            self.assertEqual(rc["track"]["path"], "Music/demo.mp3")
            self.assertAlmostEqual(rc["position_sec"], 12.0, places=1)
            self.assertTrue(rc["is_playing"])

            # Local phone track rejected for play_track
            ws_ctrl.send_json({
                "type": "remote_cmd",
                "target_device_id": "out_dev",
                "action": "play_track",
                "track": {"source": "phone", "path": "/sdcard/x.mp3"},
            })
            err = recv_until(ws_ctrl, "error")
            self.assertEqual(err["code"], "server_only")

    def test_rejoin_after_sleep_disconnect_clears_asleep_and_sets_force_apply(self):
        track = {"source": "server", "path": "Music/demo.mp3", "title": "Demo 1", "artist": "Artist", "duration": 180}

        def recv_until(ws, expected, predicate=None):
            for _ in range(24):
                m = ws.receive_json()
                if m.get("type") == expected and (predicate is None or predicate(m)):
                    return m
            self.fail(f"Did not receive {expected}")

        with self.client.websocket_connect(
            f"/api/v1/music-sync/ws?token={self.alice_tok}&device_id=rj_host&device_name=Host&platform=android"
        ) as ws_host:
            recv_until(ws_host, "hello_ack")
            ws_host.send_json({"type": "room_create", "track": track, "is_playing": True, "position_sec": 8.0})
            rs_init = recv_until(ws_host, "room_state")
            code = rs_init["code"]

            # Simulate iPad joining, going asleep, then disconnecting (evicted from room)
            with self.client.websocket_connect(
                f"/api/v1/music-sync/ws?token={self.alice_tok}&device_id=rj_ipad&device_name=iPad&platform=web"
            ) as ws_ipad1:
                ack1 = recv_until(ws_ipad1, "hello_ack")
                self.assertEqual(ack1.get("room_code"), "")
                ws_ipad1.send_json({"type": "room_join", "code": code})
                rs_join1 = recv_until(ws_ipad1, "room_state")
                self.assertTrue(rs_join1.get("force_apply"))
                self.assertGreater(rs_join1["state_rev"], rs_init["state_rev"])
                ws_ipad1.send_json({"type": "device_state", "asleep": True})
                recv_until(
                    ws_host,
                    "room_state",
                    lambda m: any(x["device_id"] == "rj_ipad" and x["asleep"] for x in m.get("members", [])),
                )

            # After disconnect, reconnecting iPad gets room_code="" in hello_ack
            with self.client.websocket_connect(
                f"/api/v1/music-sync/ws?token={self.alice_tok}&device_id=rj_ipad&device_name=iPad&platform=web"
            ) as ws_ipad2:
                ack2 = recv_until(ws_ipad2, "hello_ack")
                self.assertEqual(ack2.get("room_code"), "")

                # Rejoin must clear asleep, bump state_rev, and set force_apply=True
                prev_rev = music_sync._ROOMS[code].state_rev
                ws_ipad2.send_json({"type": "room_join", "code": code})
                rs_rejoin = recv_until(ws_ipad2, "room_state", lambda m: m.get("force_apply") is True)
                self.assertTrue(rs_rejoin.get("force_apply"))
                self.assertGreater(rs_rejoin["state_rev"], prev_rev)
                ipad_entry = [m for m in rs_rejoin["members"] if m["device_id"] == "rj_ipad"][0]
                self.assertFalse(ipad_entry["asleep"])

                # device_state(asleep=False) and room_resync both return force_apply=True
                ws_ipad2.send_json({"type": "device_state", "asleep": False})
                rs_awake = recv_until(
                    ws_ipad2,
                    "room_state",
                    lambda m: m.get("actor_device_id") == "rj_ipad"
                    and m.get("force_apply") is True
                    and m.get("state_rev", 0) > rs_rejoin["state_rev"],
                )
                self.assertTrue(rs_awake.get("force_apply"))

                ws_ipad2.send_json({"type": "room_resync"})
                rs_resync = recv_until(
                    ws_ipad2,
                    "room_state",
                    lambda m: m.get("force_apply") is True and m.get("actor_device_id") == "",
                )
                self.assertTrue(rs_resync.get("force_apply"))

                # Subsequent room_sync includes the rejoined awake iPad in the barrier
                ws_host.send_json({"type": "room_sync", "action": "seek", "position_sec": 30.0})
                rs_seek = recv_until(
                    ws_host,
                    "room_state",
                    lambda m: m.get("actor_device_id") == "rj_host" and m.get("awaiting_ready") is True,
                )
                self.assertTrue(rs_seek["awaiting_ready"])
                self.assertIn("rj_ipad", music_sync._ROOMS[code].expected_ready_devices)

            ws_host.send_json({"type": "room_end"})

    def test_acoustic_calibration_protocol_and_saved_room_persistence(self):
        track = {"source": "server", "path": "Music/demo.mp3", "title": "Demo 1", "artist": "Artist", "duration": 180}

        def recv_until(ws, expected, predicate=None):
            for _ in range(24):
                m = ws.receive_json()
                if m.get("type") == expected and (predicate is None or predicate(m)):
                    return m
            self.fail(f"Did not receive {expected}")

        with self.client.websocket_connect(
            f"/api/v1/music-sync/ws?token={self.alice_tok}&device_id=cal_phone&device_name=Phone&platform=android"
        ) as ws_phone, self.client.websocket_connect(
            f"/api/v1/music-sync/ws?token={self.alice_tok}&device_id=cal_pc&device_name=PC&platform=web"
        ) as ws_pc, self.client.websocket_connect(
            f"/api/v1/music-sync/ws?token={self.alice_tok}&device_id=cal_ipad&device_name=iPad&platform=web"
        ) as ws_ipad:
            recv_until(ws_phone, "hello_ack")
            recv_until(ws_pc, "hello_ack")
            recv_until(ws_ipad, "hello_ack")

            # Save a room so calibrated offsets persist to DB
            ws_phone.send_json({"type": "room_save", "create_new": True, "name": "Studio", "offset_ms": 0})
            saved_code = recv_until(ws_phone, "room_saved_ack")["code"]
            ws_phone.send_json({
                "type": "room_create",
                "code": saved_code,
                "room_name": "Studio",
                "track": track,
                "is_playing": True,
                "position_sec": 15.0,
            })
            recv_until(ws_phone, "room_state")

            # Solo device -> need_two_devices error
            ws_phone.send_json({"type": "room_calibrate_start"})
            err = recv_until(ws_phone, "error")
            self.assertEqual(err["code"], "need_two_devices")

            # Join PC & iPad
            ws_pc.send_json({"type": "room_join", "code": saved_code})
            recv_until(ws_pc, "room_state")
            ws_ipad.send_json({"type": "room_join", "code": saved_code})
            recv_until(ws_ipad, "room_state")

            # Start calibration from Phone
            ws_phone.send_json({"type": "room_calibrate_start"})
            plan_p = recv_until(ws_phone, "room_calibrate_plan")
            plan_c = recv_until(ws_pc, "room_calibrate_plan")
            self.assertEqual(plan_p["cal_id"], plan_c["cal_id"])
            self.assertEqual(plan_p["listener_device_id"], "cal_phone")
            self.assertEqual(plan_p.get("passes"), 2)
            self.assertEqual(len(plan_p["slots"]), 3)
            self.assertEqual(plan_p["slots"][0]["device_id"], "cal_phone")
            self.assertEqual(len(plan_p["slots"][0]["chirp_ts_list"]), 2)
            all_ts = [
                plan_p["slots"][idx]["chirp_ts_list"][p]
                for p in range(2)
                for idx in range(3)
            ]
            for i in range(1, len(all_ts)):
                self.assertGreaterEqual(all_ts[i] - all_ts[i - 1], 1.0)
            self.assertGreater(plan_p["end_ts"], all_ts[-1])

            cal_id = plan_p["cal_id"]
            # Non-listener result must be ignored
            ws_pc.send_json({"type": "room_calibrate_result", "cal_id": cal_id, "offsets": {"cal_phone": 999}})
            self.assertEqual(music_sync._ROOMS[saved_code].cal_id, cal_id)

            # Listener submits calibrated offsets (with out-of-range clamp check)
            ws_phone.send_json({
                "type": "room_calibrate_result",
                "cal_id": cal_id,
                "offsets": {"cal_phone": 0, "cal_pc": 15, "cal_ipad": 999},
                "missing": [],
            })
            applied = recv_until(ws_pc, "room_calibrate_applied")
            self.assertEqual(applied["offsets"]["cal_phone"], 0)
            self.assertEqual(applied["offsets"]["cal_pc"], 15)
            self.assertEqual(applied["offsets"]["cal_ipad"], 500)

            # Automatic resume broadcast after calibration finishes (must reach both guest AND listener)
            rs_resume = recv_until(ws_pc, "room_state", lambda m: m.get("force_apply") is True)
            self.assertTrue(rs_resume["is_playing"])
            self.assertTrue(rs_resume["force_apply"])
            rs_resume_phone = recv_until(ws_phone, "room_state", lambda m: m.get("force_apply") is True)
            self.assertTrue(rs_resume_phone["is_playing"])
            self.assertTrue(rs_resume_phone["force_apply"])

            # Verify Saved Room DB persisted per-device offsets
            saved_rows = list_music_saved_rooms(self.alice["id"], db_path=self.db_path)
            studio = [r for r in saved_rows if r["room_code"] == saved_code][0]
            self.assertEqual(studio["device_offsets"]["cal_pc"], 15)
            self.assertEqual(studio["device_offsets"]["cal_ipad"], 500)

            # Cancel flow also resumes playback cleanly
            ws_phone.send_json({"type": "room_calibrate_start"})
            plan2 = recv_until(ws_phone, "room_calibrate_plan")
            ws_phone.send_json({"type": "room_calibrate_cancel", "cal_id": plan2["cal_id"], "reason": "Test cancel"})
            cancelled = recv_until(ws_pc, "room_calibrate_cancelled")
            self.assertEqual(cancelled["reason"], "Test cancel")
            rs_resume2 = recv_until(
                ws_pc,
                "room_state",
                lambda m: m.get("force_apply") is True and m.get("state_rev", 0) > rs_resume["state_rev"],
            )
            self.assertTrue(rs_resume2["is_playing"])

            ws_phone.send_json({"type": "room_end"})

    def test_serialize_room_state_clears_past_play_at_ts(self):
        import time

        track = {"source": "server", "path": "Music/demo.mp3", "title": "Demo 1", "artist": "Artist", "duration": 180}
        now = time.time()
        room = music_sync._RoomState(
            code="TST123",
            host_user_id=self.alice["id"],
            host_username="alice",
            host_display_name="Alice",
            host_token_version=1,
            host_device_id="d_host",
            track=track,
            is_playing=True,
            position_sec=10.0,
            server_ts=now - 60.0,
            play_at_ts=now - 58.75,
            members={"d_host"},
        )
        past_payload = music_sync._serialize_room_state(room)
        self.assertEqual(past_payload["play_at_ts"], 0.0)
        self.assertGreaterEqual(past_payload["position_sec"], 68.0)

        room.server_ts = now
        room.play_at_ts = now + 1.25
        future_payload = music_sync._serialize_room_state(room)
        self.assertGreater(future_payload["play_at_ts"], now)

    def test_queue_repeat_shuffle_sync_and_guest_lock(self):
        shared_file = self.storage_dir / "OtherDisk" / "demo2.mp3"
        shared_file.parent.mkdir(parents=True, exist_ok=True)
        shared_file.write_bytes(b"ID3" + b"\x00" * 64)
        t1 = {"source": "server", "path": "Music/demo.mp3", "title": "Demo 1", "artist": "Artist", "duration": 180}
        t2 = {"source": "server", "path": "OtherDisk/demo2.mp3", "title": "Demo 2", "artist": "Artist", "duration": 200}
        phone_t = {"source": "phone", "path": "/sdcard/local.mp3", "title": "Local", "artist": "Phone", "duration": 120}

        def recv_until(ws, expected, predicate=None):
            for _ in range(24):
                m = ws.receive_json()
                if m.get("type") == expected and (predicate is None or predicate(m)):
                    return m
            self.fail(f"Did not receive {expected}")

        with self.client.websocket_connect(
            f"/api/v1/music-sync/ws?token={self.alice_tok}&device_id=h_q&device_name=Host&platform=android"
        ) as ws_host, self.client.websocket_connect(
            f"/api/v1/music-sync/ws?token={self.bob_tok}&device_id=g_q&device_name=Guest&platform=web"
        ) as ws_guest:
            recv_until(ws_host, "hello_ack")
            recv_until(ws_guest, "hello_ack")

            ws_host.send_json({
                "type": "room_create",
                "track": t1,
                "is_playing": False,
                "position_sec": 0,
                "queue": [t1, phone_t],
                "is_shuffle": True,
                "repeat_mode": 2,
                "queue_title": "Host Mix",
            })
            rs_h = recv_until(ws_host, "room_state")
            self.assertEqual(rs_h["is_shuffle"], True)
            self.assertEqual(rs_h["repeat_mode"], 2)
            self.assertEqual(rs_h["queue_title"], "Host Mix")
            self.assertEqual(len(rs_h["queue"]), 1)
            self.assertEqual(rs_h["queue"][0]["path"], "Music/demo.mp3")

            ws_guest.send_json({"type": "room_join", "code": rs_h["code"]})
            rs_g = recv_until(ws_guest, "room_state")
            self.assertEqual(rs_g["is_shuffle"], True)
            self.assertEqual(rs_g["repeat_mode"], 2)
            self.assertEqual(rs_g["queue_title"], "Host Mix")

            # Locked guest MUST be rejected on room_queue_sync
            ws_guest.send_json({"type": "room_queue_sync", "repeat_mode": 1, "is_shuffle": False})
            err = recv_until(ws_guest, "error")
            self.assertEqual(err["code"], "forbidden")

            # Host enables guest control -> guest can sync queue/repeat/shuffle non-disruptively
            # Cross-account ACL still filters out host-only Music/demo.mp3 and local phone tracks
            ws_host.send_json({"type": "room_settings", "allow_guest_control": True})
            recv_until(ws_guest, "room_state", lambda m: m.get("allow_guest_control") is True)
            ws_guest.send_json({
                "type": "room_queue_sync",
                "queue": [t1, t2, phone_t],
                "repeat_mode": 1,
                "is_shuffle": False,
            })
            rs_h2 = recv_until(ws_host, "room_state", lambda m: m.get("repeat_mode") == 1)
            self.assertTrue(rs_h2["meta_only"])
            self.assertEqual(rs_h2["is_shuffle"], False)
            self.assertEqual(rs_h2["repeat_mode"], 1)
            self.assertEqual(len(rs_h2["queue"]), 1)
            self.assertEqual(rs_h2["queue"][0]["path"], "OtherDisk/demo2.mp3")
            ws_host.send_json({"type": "room_end"})


if __name__ == "__main__":
    unittest.main()

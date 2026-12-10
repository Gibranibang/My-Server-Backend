"""
Phase 15 Gallery Timeline, Memories, Favorites, Info/EXIF & Batch ZIP Test Suite.
Covers:
- SQLite media_favorites per-user isolation & rename/delete metadata synchronization
- GET /api/v1/storage/gallery/timeline (month buckets + ACLs)
- GET /api/v1/storage/gallery/memories (On This Day, This Month, Favorites + ACLs)
- POST /api/v1/storage/gallery/favorite & GET /gallery/media?favorite_only=true
- GET /api/v1/storage/info (pure-Python JPEG APP1/SOF, PNG IHDR, MP4 mvhd/tkhd + ACLs)
- POST /api/v1/storage/download-zip (Zip-Slip protection, dedup, bounded 200 items, ACLs)
- 1:1 parity across app.routers.storage and dev_server.py
"""

import http.client
import io
import json
import os
import shutil
import struct
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from datetime import datetime, timezone

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import app.config as app_config
import app.database as app_db
from app.auth import HTTPException, create_access_token
from app.routers import storage as storage_router


def _build_minimal_png(width: int = 320, height: int = 240) -> bytes:
    """Build a minimal valid PNG with IHDR chunk."""
    import zlib
    sig = b"\x89PNG\r\n\x1a\n"
    ihdr_data = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    ihdr_crc = zlib.crc32(b"IHDR" + ihdr_data) & 0xFFFFFFFF
    ihdr = struct.pack(">I", len(ihdr_data)) + b"IHDR" + ihdr_data + struct.pack(">I", ihdr_crc)
    iend_crc = zlib.crc32(b"IEND") & 0xFFFFFFFF
    iend = struct.pack(">I", 0) + b"IEND" + struct.pack(">I", iend_crc)
    return sig + ihdr + iend


def _build_minimal_jpeg_with_exif(
    width: int = 640,
    height: int = 480,
    make: str = "CamTest",
    model: str = "M100",
    date_str: str = "2024:05:10 14:30:00",
) -> bytes:
    """Build a minimal valid JPEG containing APP1 EXIF (IFD0 + ExifIFD) and SOF0."""
    # Little-endian TIFF header
    tiff_header = b"II" + struct.pack("<HI", 42, 8)
    make_b = make.encode("ascii") + b"\x00"
    model_b = model.encode("ascii") + b"\x00"
    date_b = date_str.encode("ascii") + b"\x00"

    # IFD0 has 3 entries: Make (0x010F), Model (0x0110), ExifIFDPointer (0x8769)
    ifd0_offset = 8
    ifd0_size = 2 + 3 * 12 + 4
    exif_ifd_offset = ifd0_offset + ifd0_size
    # ExifIFD has 3 entries: ExposureTime (0x829A), FNumber (0x829D), DateTimeOriginal (0x9003), ISOSpeedRatings (0x8827)
    exif_ifd_size = 2 + 4 * 12 + 4
    data_offset = exif_ifd_offset + exif_ifd_size

    make_off = data_offset
    model_off = make_off + len(make_b)
    date_off = model_off + len(model_b)
    exp_off = date_off + len(date_b)
    fnum_off = exp_off + 8

    ifd0 = bytearray()
    ifd0 += struct.pack("<H", 3)
    ifd0 += struct.pack("<HHII", 0x010F, 2, len(make_b), make_off)
    ifd0 += struct.pack("<HHII", 0x0110, 2, len(model_b), model_off)
    ifd0 += struct.pack("<HHII", 0x8769, 4, 1, exif_ifd_offset)
    ifd0 += struct.pack("<I", 0)

    exif_ifd = bytearray()
    exif_ifd += struct.pack("<H", 4)
    exif_ifd += struct.pack("<HHII", 0x829A, 5, 1, exp_off)
    exif_ifd += struct.pack("<HHII", 0x829D, 5, 1, fnum_off)
    exif_ifd += struct.pack("<HHII", 0x8827, 3, 1, 200)  # ISO 200 inline in 4-byte field
    exif_ifd += struct.pack("<HHII", 0x9003, 2, len(date_b), date_off)
    exif_ifd += struct.pack("<I", 0)

    rationals = struct.pack("<II", 1, 125) + struct.pack("<II", 28, 10)
    tiff_payload = tiff_header + bytes(ifd0) + bytes(exif_ifd) + make_b + model_b + date_b + rationals
    app1_body = b"Exif\x00\x00" + tiff_payload
    app1 = b"\xff\xe1" + struct.pack(">H", len(app1_body) + 2) + app1_body

    # SOF0 marker: precision=8, height, width, components=3
    sof0_body = struct.pack(">BHHB", 8, height, width, 3) + b"\x01\x11\x00\x02\x11\x01\x03\x11\x01"
    sof0 = b"\xff\xc0" + struct.pack(">H", len(sof0_body) + 2) + sof0_body
    return b"\xff\xd8" + app1 + sof0 + b"\xff\xd9"


def _build_minimal_mp4(width: int = 1280, height: int = 720, duration_sec: int = 12) -> bytes:
    """Build a minimal MP4 with ftyp, moov -> mvhd & trak -> tkhd."""
    def _box(tag: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", 8 + len(payload)) + tag + payload

    ftyp = _box(b"ftyp", b"isom\x00\x00\x02\x00isomiso2mp41")
    # mvhd version 0: 4 bytes ver/flags + creation(4) + mod(4) + timescale(4) + duration(4) + 80 bytes rest
    timescale = 1000
    duration = duration_sec * timescale
    mvhd_payload = (
        struct.pack(">IIIIII", 0, 0, 0, timescale, duration, 0x00010000)
        + b"\x00" * 76
    )
    mvhd = _box(b"mvhd", mvhd_payload)

    # tkhd version 0: ver/flags(4) + create(4) + mod(4) + track_id(4) + res(4) + dur(4) + res(8) + layer/alt/vol/res(8) + matrix(36) + width(4) + height(4)
    tkhd_payload = (
        struct.pack(">IIIIIIII", 0, 0, 0, 1, 0, duration, 0, 0)
        + b"\x00" * 8
        + b"\x00" * 36
        + struct.pack(">II", width << 16, height << 16)
    )
    tkhd = _box(b"tkhd", tkhd_payload)
    trak = _box(b"trak", tkhd)
    moov = _box(b"moov", mvhd + trak)
    return ftyp + moov


class TestPhase15GalleryLightbox(unittest.TestCase):
    """End-to-end tests for Phase 15 Gallery Timeline, Memories, Favorites, Info & Batch ZIP."""

    def setUp(self):
        import dev_server

        self.dev_server = dev_server
        self.temp_dir = tempfile.mkdtemp(prefix="myserver_phase15_")
        self.data_dir = os.path.join(self.temp_dir, "data")
        self.storage_dir = os.path.join(self.temp_dir, "storage")
        self.db_path = os.path.join(self.data_dir, "backup_meta.db")
        os.makedirs(self.data_dir, exist_ok=True)
        os.makedirs(os.path.join(self.storage_dir, "DiskA", "Photos"), exist_ok=True)
        os.makedirs(os.path.join(self.storage_dir, "DiskB", "Secret"), exist_ok=True)

        self._orig_cfg_data = app_config.DATA_DIR
        self._orig_cfg_storage = app_config.STORAGE_DIR
        self._orig_cfg_temp = app_config.TEMP_DIR
        self._orig_cfg_db = app_config.DB_PATH
        self._orig_db_path = app_db.DB_PATH
        self._orig_stor_dir = storage_router.STORAGE_DIR
        self._orig_stor_data = storage_router.DATA_DIR
        self._orig_stor_db = storage_router.DB_PATH

        app_config.DATA_DIR = self.data_dir
        app_config.STORAGE_DIR = self.storage_dir
        app_config.TEMP_DIR = os.path.join(self.data_dir, "temp_chunks")
        app_config.DB_PATH = self.db_path
        app_db.DB_PATH = self.db_path
        storage_router.STORAGE_DIR = self.storage_dir
        storage_router.DATA_DIR = self.data_dir
        storage_router.DB_PATH = self.db_path
        os.makedirs(app_config.TEMP_DIR, exist_ok=True)
        app_db.init_db(self.db_path)

        self.admin_rec = app_db.create_or_update_user(
            username="admin",
            password="AdminPassword!15",
            role="admin",
            allowed_disks=[],
            db_path=self.db_path,
        )
        self.alice_rec = app_db.create_or_update_user(
            username="alice",
            password="AlicePassword!15",
            role="user",
            allowed_disks=["DiskA"],
            db_path=self.db_path,
        )
        self.bob_rec = app_db.create_or_update_user(
            username="bob",
            password="BobPassword!15",
            role="user",
            allowed_disks=["DiskA"],
            db_path=self.db_path,
        )

        self.admin_token = create_access_token("admin", self.admin_rec["id"], role="admin")
        self.alice_token = create_access_token("alice", self.alice_rec["id"], role="user")
        self.bob_token = create_access_token("bob", self.bob_rec["id"], role="user")

        self.server = dev_server.ThreadedHTTPServer(("127.0.0.1", 0), dev_server.NativeBackupHandler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        app_config.DATA_DIR = self._orig_cfg_data
        app_config.STORAGE_DIR = self._orig_cfg_storage
        app_config.TEMP_DIR = self._orig_cfg_temp
        app_config.DB_PATH = self._orig_cfg_db
        app_db.DB_PATH = self._orig_db_path
        storage_router.STORAGE_DIR = self._orig_stor_dir
        storage_router.DATA_DIR = self._orig_stor_data
        storage_router.DB_PATH = self._orig_stor_db
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _http_req(self, method: str, path: str, body_obj=None, token: str = None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {}
        body = None
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if body_obj is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(body_obj).encode("utf-8")
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        conn.close()
        return resp.status, resp_headers, raw

    def _http_json(self, method: str, path: str, body_obj=None, token: str = None):
        status, headers, raw = self._http_req(method, path, body_obj=body_obj, token=token)
        data = json.loads(raw.decode("utf-8")) if raw else None
        return status, headers, data

    def test_01_favorites_per_user_isolation_and_rename_delete_sync(self):
        p1 = os.path.join(self.storage_dir, "DiskA", "Photos", "sunset.png")
        p2 = os.path.join(self.storage_dir, "DiskA", "Photos", "beach.png")
        sec = os.path.join(self.storage_dir, "DiskB", "Secret", "priv.png")
        with open(p1, "wb") as f:
            f.write(_build_minimal_png(100, 100))
        with open(p2, "wb") as f:
            f.write(_build_minimal_png(100, 100))
        with open(sec, "wb") as f:
            f.write(_build_minimal_png(100, 100))

        # Configure gallery folders for alice and bob
        st, _, _ = self._http_json("PUT", "/api/v1/storage/gallery/config", {"folders": ["DiskA/Photos"]}, token=self.alice_token)
        self.assertEqual(st, 200)
        st, _, _ = self._http_json("PUT", "/api/v1/storage/gallery/config", {"folders": ["DiskA/Photos"]}, token=self.bob_token)
        self.assertEqual(st, 200)

        # Unauthenticated rejected
        st, _, _ = self._http_json("POST", "/api/v1/storage/gallery/favorite", {"path": "DiskA/Photos/sunset.png"})
        self.assertEqual(st, 401)

        # Bob cannot favorite DiskB
        st, _, _ = self._http_json("POST", "/api/v1/storage/gallery/favorite", {"path": "DiskB/Secret/priv.png"}, token=self.bob_token)
        self.assertEqual(st, 403)

        # Alice favorites sunset.png
        st, _, res = self._http_json("POST", "/api/v1/storage/gallery/favorite", {"path": "DiskA/Photos/sunset.png", "favorite": True}, token=self.alice_token)
        self.assertEqual(st, 200)
        self.assertTrue(res["is_favorite"])

        # Alice sees 1 favorite; Bob sees 0 favorites (strict per-user isolation)
        st, _, a_media = self._http_json("GET", "/api/v1/storage/gallery/media?favorite_only=true", token=self.alice_token)
        self.assertEqual(st, 200)
        self.assertEqual(a_media["total"], 1)
        self.assertEqual(a_media["items"][0]["relative_path"], "DiskA/Photos/sunset.png")
        self.assertTrue(a_media["items"][0]["is_favorite"])

        st, _, b_media = self._http_json("GET", "/api/v1/storage/gallery/media?favorite_only=true", token=self.bob_token)
        self.assertEqual(st, 200)
        self.assertEqual(b_media["total"], 0)

        # Seed media_metadata for sunset.png and rename it via HTTP
        app_db.upsert_media_metadata_batch([("DiskA/Photos/sunset.png", 1700000000, len(_build_minimal_png(100, 100)), 1700000000)], db_path=self.db_path)
        st, _, ren = self._http_json("POST", "/api/v1/storage/rename", {"path": "DiskA/Photos/sunset.png", "new_name": "golden.png"}, token=self.alice_token)
        self.assertEqual(st, 200)

        # Favorite & metadata migrated to golden.png
        alice_favs = app_db.get_user_favorite_paths(self.alice_rec["id"], db_path=self.db_path)
        self.assertIn("DiskA/Photos/golden.png", alice_favs)
        self.assertNotIn("DiskA/Photos/sunset.png", alice_favs)
        meta_map = app_db.get_media_metadata_batch(["DiskA/Photos/sunset.png", "DiskA/Photos/golden.png"], db_path=self.db_path)
        self.assertNotIn("DiskA/Photos/sunset.png", meta_map)
        self.assertIn("DiskA/Photos/golden.png", meta_map)

        # Delete golden.png -> both media_metadata and media_favorites cleaned
        st, _, _ = self._http_json("POST", "/api/v1/storage/delete", {"path": "DiskA/Photos/golden.png"}, token=self.alice_token)
        self.assertEqual(st, 200)
        self.assertEqual(app_db.get_user_favorite_paths(self.alice_rec["id"], db_path=self.db_path), set())
        self.assertEqual(app_db.get_media_metadata_batch(["DiskA/Photos/golden.png"], db_path=self.db_path), {})

    def test_02_gallery_timeline_buckets_and_acl(self):
        # Unauthenticated rejected
        st, _, _ = self._http_json("GET", "/api/v1/storage/gallery/timeline")
        self.assertEqual(st, 401)

        # Create media in 2 different months + 1 with mtime=0 (unknown) + 1 in DiskB
        f_nov = os.path.join(self.storage_dir, "DiskA", "Photos", "nov1.png")
        f_nov2 = os.path.join(self.storage_dir, "DiskA", "Photos", "nov2.png")
        f_oct = os.path.join(self.storage_dir, "DiskA", "Photos", "oct1.png")
        f_unk = os.path.join(self.storage_dir, "DiskA", "Photos", "unk.png")
        f_sec = os.path.join(self.storage_dir, "DiskB", "Secret", "sec.png")
        png_bytes = _build_minimal_png(64, 64)
        for p in (f_nov, f_nov2, f_oct, f_unk, f_sec):
            with open(p, "wb") as f:
                f.write(png_bytes)

        ts_nov1 = int(datetime(2025, 11, 15, 12, 0, 0).timestamp())
        ts_nov2 = int(datetime(2025, 11, 10, 12, 0, 0).timestamp())
        ts_oct1 = int(datetime(2025, 10, 5, 12, 0, 0).timestamp())
        os.utime(f_nov, (ts_nov1, ts_nov1))
        os.utime(f_nov2, (ts_nov2, ts_nov2))
        os.utime(f_oct, (ts_oct1, ts_oct1))
        os.utime(f_unk, (0, 0))
        os.utime(f_sec, (ts_nov1, ts_nov1))

        # Force bob's preference to include DiskB/Secret directly in DB to verify ACL filtering
        app_db.set_user_preference(self.bob_rec["id"], "gallery_folders", json.dumps(["DiskA/Photos", "DiskB/Secret"]), db_path=self.db_path)

        st, _, tl = self._http_json("GET", "/api/v1/storage/gallery/timeline?sort=newest", token=self.bob_token)
        self.assertEqual(st, 200)
        self.assertTrue(tl["configured"])
        self.assertEqual(tl["total"], 4)  # DiskB excluded
        keys = [b["key"] for b in tl["buckets"]]
        self.assertEqual(keys, ["2025-11", "2025-10", "unknown"])
        self.assertEqual(tl["buckets"][0]["start_offset"], 0)
        self.assertEqual(tl["buckets"][0]["count"], 2)
        self.assertEqual(tl["buckets"][1]["start_offset"], 2)
        self.assertEqual(tl["buckets"][1]["count"], 1)
        self.assertEqual(tl["buckets"][2]["start_offset"], 3)
        self.assertEqual(tl["buckets"][2]["count"], 1)

        # Verify start_offset matches /gallery/media
        st, _, gm = self._http_json("GET", "/api/v1/storage/gallery/media?sort=newest&offset=2&limit=1", token=self.bob_token)
        self.assertEqual(st, 200)
        self.assertEqual(gm["items"][0]["name"], "oct1.png")

        # Non-chronological sort=name returns buckets=[]
        st, _, tl_name = self._http_json("GET", "/api/v1/storage/gallery/timeline?sort=name", token=self.bob_token)
        self.assertEqual(st, 200)
        self.assertEqual(tl_name["total"], 4)
        self.assertEqual(tl_name["buckets"], [])

    def test_03_gallery_memories_on_this_day_month_and_favorites(self):
        # Empty state when alice has no gallery folders configured
        st, _, mem_empty = self._http_json("GET", "/api/v1/storage/gallery/memories", token=self.alice_token)
        self.assertEqual(st, 200)
        self.assertFalse(mem_empty["configured"])
        self.assertEqual(mem_empty["memories"], [])

        st, _, _ = self._http_json("PUT", "/api/v1/storage/gallery/config", {"folders": ["DiskA/Photos"]}, token=self.alice_token)
        self.assertEqual(st, 200)

        now_dt = datetime.now()
        from datetime import timedelta
        # Handle Feb 29 safely if ran on leap day
        try:
            otd_today_dt = now_dt.replace(year=now_dt.year - 2, hour=10, minute=0, second=0, microsecond=0)
        except ValueError:
            otd_today_dt = now_dt.replace(year=now_dt.year - 4, hour=10, minute=0, second=0, microsecond=0)
        otd_yesterday_dt = (now_dt - timedelta(days=1)).replace(year=now_dt.year - 2, hour=10, minute=0, second=0, microsecond=0)
        old_other_dt = datetime(2020, ((now_dt.month + 4) % 12) + 1, 15, 10, 0, 0)

        f_otd = os.path.join(self.storage_dir, "DiskA", "Photos", "otd.png")
        f_otd_past = os.path.join(self.storage_dir, "DiskA", "Photos", "otd_yesterday.png")
        f_fav = os.path.join(self.storage_dir, "DiskA", "Photos", "favold.png")
        f_sec = os.path.join(self.storage_dir, "DiskB", "Secret", "sec_otd.png")
        png_bytes = _build_minimal_png(64, 64)
        for p in (f_otd, f_otd_past, f_fav, f_sec):
            with open(p, "wb") as f:
                f.write(png_bytes)

        os.utime(f_otd, (int(otd_today_dt.timestamp()), int(otd_today_dt.timestamp())))
        os.utime(f_otd_past, (int(otd_yesterday_dt.timestamp()), int(otd_yesterday_dt.timestamp())))
        os.utime(f_fav, (int(old_other_dt.timestamp()), int(old_other_dt.timestamp())))
        os.utime(f_sec, (int(otd_today_dt.timestamp()), int(otd_today_dt.timestamp())))

        st, _, _ = self._http_json("POST", "/api/v1/storage/gallery/favorite", {"path": "DiskA/Photos/favold.png", "favorite": True}, token=self.alice_token)
        self.assertEqual(st, 200)

        ymd = now_dt.strftime("%Y-%m-%d")
        st, _, mem = self._http_json(
            "GET",
            f"/api/v1/storage/gallery/memories?local_date={ymd}&utc_offset_sec=0",
            token=self.alice_token,
        )
        self.assertEqual(st, 200)
        self.assertTrue(mem["configured"])
        by_kind = {m["kind"]: m for m in mem["memories"]}
        self.assertIn("on_this_day", by_kind)
        self.assertGreater(int(by_kind["on_this_day"].get("expires_at") or 0), int(time.time()))
        # Permanent non-ephemeral categories must NOT clutter top strip
        self.assertNotIn("recent_highlights", by_kind)
        self.assertNotIn("folder_spotlight", by_kind)

        otd_names = [i["name"] for i in by_kind["on_this_day"]["items"]]
        self.assertEqual(otd_names, ["otd.png"])  # yesterday & DiskB excluded
        counts = mem.get("album_counts") or {}
        self.assertEqual(int(counts.get("favorites") or 0), 1)
        self.assertIsNotNone(counts.get("favorites_cover"))

    def test_04_storage_info_exif_png_mp4_and_acl(self):
        jpg_path = os.path.join(self.storage_dir, "DiskA", "Photos", "cam.jpg")
        png_path = os.path.join(self.storage_dir, "DiskA", "Photos", "shot.png")
        mp4_path = os.path.join(self.storage_dir, "DiskA", "Photos", "clip.mp4")
        sec_path = os.path.join(self.storage_dir, "DiskB", "Secret", "sec.jpg")

        with open(jpg_path, "wb") as f:
            f.write(_build_minimal_jpeg_with_exif(width=640, height=480, make="CamTest", model="M100", date_str="2024:05:10 14:30:00"))
        with open(png_path, "wb") as f:
            f.write(_build_minimal_png(width=320, height=240))
        with open(mp4_path, "wb") as f:
            f.write(_build_minimal_mp4(width=1280, height=720, duration_sec=12))
        with open(sec_path, "wb") as f:
            f.write(_build_minimal_jpeg_with_exif())

        # Favorite cam.jpg for alice
        st, _, _ = self._http_json("POST", "/api/v1/storage/gallery/favorite", {"path": "DiskA/Photos/cam.jpg", "favorite": True}, token=self.alice_token)
        self.assertEqual(st, 200)

        # JPEG info
        st, _, j_info = self._http_json("GET", "/api/v1/storage/info?path=DiskA/Photos/cam.jpg", token=self.alice_token)
        self.assertEqual(st, 200)
        self.assertEqual(j_info["width"], 640)
        self.assertEqual(j_info["height"], 480)
        self.assertEqual(j_info["camera_make"], "CamTest")
        self.assertEqual(j_info["camera_model"], "M100")
        self.assertEqual(j_info["iso"], 200)
        self.assertEqual(j_info["f_number"], 2.8)
        self.assertEqual(j_info["exposure_time"], "1/125")
        self.assertEqual(j_info["folder"], "DiskA/Photos")
        self.assertTrue(j_info["is_favorite"])
        self.assertIsNotNone(j_info["taken_at"])

        # PNG info
        st, _, p_info = self._http_json("GET", "/api/v1/storage/info?path=DiskA/Photos/shot.png", token=self.alice_token)
        self.assertEqual(st, 200)
        self.assertEqual(p_info["width"], 320)
        self.assertEqual(p_info["height"], 240)
        self.assertFalse(p_info["is_favorite"])

        # MP4 info
        st, _, v_info = self._http_json("GET", "/api/v1/storage/info?path=DiskA/Photos/clip.mp4", token=self.alice_token)
        self.assertEqual(st, 200)
        self.assertEqual(v_info["width"], 1280)
        self.assertEqual(v_info["height"], 720)
        self.assertEqual(v_info["duration_sec"], 12.0)

        # Bob gets 403 on DiskB and 400 on traversal
        st, _, _ = self._http_json("GET", "/api/v1/storage/info?path=DiskB/Secret/sec.jpg", token=self.bob_token)
        self.assertEqual(st, 403)
        st, _, _ = self._http_json("GET", "/api/v1/storage/info?path=../etc/passwd", token=self.bob_token)
        self.assertEqual(st, 400)

    def test_05_download_zip_acl_dedup_and_zip_slip_safety(self):
        dir_a = os.path.join(self.storage_dir, "DiskA", "a")
        dir_b = os.path.join(self.storage_dir, "DiskA", "b")
        os.makedirs(dir_a, exist_ok=True)
        os.makedirs(dir_b, exist_ok=True)
        with open(os.path.join(dir_a, "dup.jpg"), "wb") as f:
            f.write(_build_minimal_jpeg_with_exif())
        with open(os.path.join(dir_b, "dup.jpg"), "wb") as f:
            f.write(_build_minimal_jpeg_with_exif(width=800, height=600))
        with open(os.path.join(self.storage_dir, "DiskB", "Secret", "sec.jpg"), "wb") as f:
            f.write(_build_minimal_jpeg_with_exif())

        # Valid multi-file ZIP with collision deduplication & Zip-Slip safety
        st, hdrs, raw = self._http_req(
            "POST",
            "/api/v1/storage/download-zip",
            body_obj={"paths": ["DiskA/a/dup.jpg", "DiskA/b/dup.jpg"]},
            token=self.alice_token,
        )
        self.assertEqual(st, 200)
        self.assertEqual(hdrs.get("content-type"), "application/zip")
        self.assertEqual(hdrs.get("x-content-type-options"), "nosniff")
        with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
            names = zf.namelist()
            self.assertEqual(sorted(names), ["dup (1).jpg", "dup.jpg"])
            for n in names:
                self.assertNotIn("..", n)
                self.assertFalse(n.startswith("/"))

        # Bob including DiskB path gets 403
        st, _, _ = self._http_json(
            "POST",
            "/api/v1/storage/download-zip",
            body_obj={"paths": ["DiskA/a/dup.jpg", "DiskB/Secret/sec.jpg"]},
            token=self.bob_token,
        )
        self.assertEqual(st, 403)

        # Empty paths -> 400
        st, _, _ = self._http_json(
            "POST",
            "/api/v1/storage/download-zip",
            body_obj={"paths": []},
            token=self.alice_token,
        )
        self.assertEqual(st, 400)

        # >200 paths -> 400
        too_many = [f"DiskA/a/f_{i}.jpg" for i in range(201)]
        st, _, _ = self._http_json(
            "POST",
            "/api/v1/storage/download-zip",
            body_obj={"paths": too_many},
            token=self.alice_token,
        )
        self.assertEqual(st, 400)

    def test_06_fixg01_to_fixg04_contracts_and_node_syntax(self):
        import re
        import subprocess

        explorer_path = os.path.join(BACKEND_DIR, "app", "templates", "explorer.html")
        with open(explorer_path, "r", encoding="utf-8") as f:
            html_src = f.read()

        # FIXG-01: touch/dblclick arbitration, drag rejection, tap-centered zoom
        for sym in (
            "lastTouchInputTs",
            "tapMovedDist",
            "zoomViewerAtClientPoint",
            "isProtectedVideoControlTap",
            "singleTapImmersiveTimer",
        ):
            self.assertIn(sym, html_src)

        # FIXG-02: hash/history routing + non-admin #view=admin guard
        for sym in (
            "parseSpaHashRoute",
            "buildSpaHash",
            "initialHashRoute",
            "pendingInitialSpaRoute",
            "targetView === 'admin' && currentUserIsAdmin === true",
        ):
            self.assertIn(sym, html_src)

        # FIXG-03: pre-search view/path capture and restoration
        for sym in (
            "preSearchView",
            "preSearchPath",
            "capturePreSearchOrigin",
            "restorePreSearchOrigin",
        ):
            self.assertIn(sym, html_src)

        # FIXG-04: WhatsApp copy completely removed
        for legacy_sym in ("copyForWhatsApp", "copyWhatsapp", "copy_whatsapp"):
            self.assertNotIn(legacy_sym, html_src)

        # JS syntax check via node --check
        script_match = re.search(r"<script>([\s\S]*?)</script>\s*</body>", html_src)
        self.assertIsNotNone(script_match, "Expected inline <script> block before </body>")
        node_bin = shutil.which("node")
        self.assertIsNotNone(node_bin, "node binary required for JS syntax verification")
        js_tmp = os.path.join(self.temp_dir, "explorer_fixg_check.js")
        with open(js_tmp, "w", encoding="utf-8") as f:
            f.write(script_match.group(1))
        chk = subprocess.run([node_bin, "--check", js_tmp], capture_output=True, text=True)
        self.assertEqual(chk.returncode, 0, f"node --check failed:\n{chk.stderr}")

    def test_07_galx01_galx02_timeline_memories_and_invariants(self):
        import re
        import subprocess
        from html.parser import HTMLParser

        explorer_path = os.path.join(BACKEND_DIR, "app", "templates", "explorer.html")
        with open(explorer_path, "r", encoding="utf-8") as f:
            html_src = f.read()

        required_markers = [
            'id="galleryTimelineScrubber"',
            'id="galleryScrubberPill"',
            'id="galleryMemoriesStrip"',
            'id="memoriesStoryModal"',
            "kenBurnsZoomPan",
            "loadGalleryTimelineIndex",
            "loadGalleryMemories",
            "openMemoriesStory",
            "galleryDayGridMap",
            "/api/v1/storage/gallery/timeline",
            "/api/v1/storage/gallery/memories",
        ]
        for marker in required_markers:
            self.assertIn(marker, html_src, f"Missing GALX-01/02 marker: {marker}")

        # Regression invariants
        self.assertNotIn("backdrop-filter", html_src)
        self.assertNotIn("-webkit-backdrop-filter", html_src)
        self.assertNotIn("\u2014", html_src)
        self.assertNotIn("vid.preload", html_src)
        self.assertEqual(html_src.count("&v=4`"), 8)

        # Static DOM ID parity & uniqueness
        class _IdParser(HTMLParser):
            def __init__(self):
                super().__init__()
                self.ids = []

            def handle_starttag(self, tag, attrs):
                attr_map = dict(attrs)
                if "id" in attr_map:
                    self.ids.append(attr_map["id"])

        parser = _IdParser()
        parser.feed(html_src)
        self.assertEqual(len(parser.ids), len(set(parser.ids)), "Duplicate DOM IDs found")
        referenced_ids = set(re.findall(r"document\.getElementById\(['\"]([^'\"]+)['\"]\)", html_src))
        self.assertEqual(referenced_ids - set(parser.ids), set())

        # JS syntax check via node --check
        script_match = re.search(r"<script>([\s\S]*?)</script>\s*</body>", html_src)
        self.assertIsNotNone(script_match)
        node_bin = shutil.which("node")
        self.assertIsNotNone(node_bin)
        js_tmp = os.path.join(self.temp_dir, "explorer_galx_check.js")
        with open(js_tmp, "w", encoding="utf-8") as f:
            f.write(script_match.group(1))
        chk = subprocess.run([node_bin, "--check", js_tmp], capture_output=True, text=True)
        self.assertEqual(chk.returncode, 0, f"node --check failed:\n{chk.stderr}")

    def test_08_galx03_galx04_unified_carousel_and_video_poster(self):
        import re
        import subprocess
        from html.parser import HTMLParser

        explorer_path = os.path.join(BACKEND_DIR, "app", "templates", "explorer.html")
        with open(explorer_path, "r", encoding="utf-8") as f:
            html_src = f.read()

        required_markers = [
            'id="viewerCarouselTrack"',
            'id="viewerSlidePrev"',
            'id="viewerSlideActive"',
            'id="viewerSlideNext"',
            "viewerMediaList",
            "pauseActiveViewerMedia",
            "videoEl.preload = 'metadata'",
            "videoEl.poster = buildThumbUrl(",
            "viewerCarouselDragging",
            "jumpToLightboxIndex",
        ]
        for marker in required_markers:
            self.assertIn(marker, html_src, f"Missing GALX-03/04 marker: {marker}")

        # Regression invariants
        self.assertNotIn("backdrop-filter", html_src)
        self.assertNotIn("-webkit-backdrop-filter", html_src)
        self.assertNotIn("\u2014", html_src)
        self.assertNotIn("vid.preload", html_src)
        self.assertEqual(html_src.count("&v=4`"), 8)

        # Static DOM ID parity & uniqueness
        class _IdParser(HTMLParser):
            def __init__(self):
                super().__init__()
                self.ids = []

            def handle_starttag(self, tag, attrs):
                attr_map = dict(attrs)
                if "id" in attr_map:
                    self.ids.append(attr_map["id"])

        parser = _IdParser()
        parser.feed(html_src)
        self.assertEqual(len(parser.ids), len(set(parser.ids)), "Duplicate DOM IDs found")
        referenced_ids = set(re.findall(r"document\.getElementById\(['\"]([^'\"]+)['\"]\)", html_src))
        self.assertEqual(referenced_ids - set(parser.ids), set())

        # JS syntax check via node --check
        script_match = re.search(r"<script>([\s\S]*?)</script>\s*</body>", html_src)
        self.assertIsNotNone(script_match)
        node_bin = shutil.which("node")
        self.assertIsNotNone(node_bin)
        js_tmp = os.path.join(self.temp_dir, "explorer_galx03_check.js")
        with open(js_tmp, "w", encoding="utf-8") as f:
            f.write(script_match.group(1))
        chk = subprocess.run([node_bin, "--check", js_tmp], capture_output=True, text=True)
        self.assertEqual(chk.returncode, 0, f"node --check failed:\n{chk.stderr}")

    def test_09_galx05_galx06_filmstrip_and_immersive_mode(self):
        import re
        import subprocess
        from html.parser import HTMLParser

        explorer_path = os.path.join(BACKEND_DIR, "app", "templates", "explorer.html")
        with open(explorer_path, "r", encoding="utf-8") as f:
            html_src = f.read()

        required_markers = [
            'id="viewerFilmstrip"',
            "renderViewerFilmstrip",
            "jumpToLightboxIndex",
            "isProtectedVideoControlTap",
            "viewer-immersive",
            "toggleViewerImmersiveMode",
            "singleTapImmersiveTimer",
            "rect.bottom - 72",
        ]
        for marker in required_markers:
            self.assertIn(marker, html_src, f"Missing GALX-05/06 marker: {marker}")

        # Regression invariants
        self.assertNotIn("backdrop-filter", html_src)
        self.assertNotIn("-webkit-backdrop-filter", html_src)
        self.assertNotIn("\u2014", html_src)
        self.assertNotIn("vid.preload", html_src)
        self.assertEqual(html_src.count("&v=4`"), 8)

        # Static DOM ID parity & uniqueness
        class _IdParser(HTMLParser):
            def __init__(self):
                super().__init__()
                self.ids = []

            def handle_starttag(self, tag, attrs):
                attr_map = dict(attrs)
                if "id" in attr_map:
                    self.ids.append(attr_map["id"])

        parser = _IdParser()
        parser.feed(html_src)
        self.assertEqual(len(parser.ids), len(set(parser.ids)), "Duplicate DOM IDs found")
        referenced_ids = set(re.findall(r"document\.getElementById\(['\"]([^'\"]+)['\"]\)", html_src))
        self.assertEqual(referenced_ids - set(parser.ids), set())

        # JS syntax check via node --check
        script_match = re.search(r"<script>([\s\S]*?)</script>\s*</body>", html_src)
        self.assertIsNotNone(script_match)
        node_bin = shutil.which("node")
        self.assertIsNotNone(node_bin)
        js_tmp = os.path.join(self.temp_dir, "explorer_galx05_check.js")
        with open(js_tmp, "w", encoding="utf-8") as f:
            f.write(script_match.group(1))
        chk = subprocess.run([node_bin, "--check", js_tmp], capture_output=True, text=True)
        self.assertEqual(chk.returncode, 0, f"node --check failed:\n{chk.stderr}")

    def test_10_galx07_floating_menu_info_multiselect_and_safety(self):
        import re
        import subprocess
        from html.parser import HTMLParser

        explorer_path = os.path.join(BACKEND_DIR, "app", "templates", "explorer.html")
        with open(explorer_path, "r", encoding="utf-8") as f:
            html_src = f.read()

        required_markers = [
            'id="viewerActionsBtn"',
            'id="viewerFavBtn"',
            'id="floatingMediaPill"',
            'id="mediaInfoModal"',
            'id="gallerySelectBar"',
            "openFloatingMediaPill",
            "openMediaInfoModal",
            "toggleMediaFavorite",
            "showItemInFiles",
            "batchDownloadSelectedMedia",
            "/api/v1/storage/gallery/favorite",
            "/api/v1/storage/info",
            "/api/v1/storage/download-zip",
        ]
        for marker in required_markers:
            self.assertIn(marker, html_src, f"Missing GALX-07 marker: {marker}")

        # Verify escapeHtml usage inside openMediaInfoModal
        info_match = re.search(r"async function openMediaInfoModal\(item\)[\s\S]*?\n    \}", html_src)
        self.assertIsNotNone(info_match)
        self.assertIn("escapeHtml(", info_match.group(0))

        # Regression invariants
        self.assertNotIn("backdrop-filter", html_src)
        self.assertNotIn("-webkit-backdrop-filter", html_src)
        self.assertNotIn("\u2014", html_src)
        self.assertNotIn("vid.preload", html_src)
        self.assertEqual(html_src.count("&v=4`"), 8)
        self.assertNotIn("copyForWhatsApp", html_src)

        # Static DOM ID parity & uniqueness
        class _IdParser(HTMLParser):
            def __init__(self):
                super().__init__()
                self.ids = []

            def handle_starttag(self, tag, attrs):
                attr_map = dict(attrs)
                if "id" in attr_map:
                    self.ids.append(attr_map["id"])

        parser = _IdParser()
        parser.feed(html_src)
        self.assertEqual(len(parser.ids), len(set(parser.ids)), "Duplicate DOM IDs found")
        referenced_ids = set(re.findall(r"document\.getElementById\(['\"]([^'\"]+)['\"]\)", html_src))
        self.assertEqual(referenced_ids - set(parser.ids), set())

        # JS syntax check via node --check
        script_match = re.search(r"<script>([\s\S]*?)</script>\s*</body>", html_src)
        self.assertIsNotNone(script_match)
        node_bin = shutil.which("node")
        self.assertIsNotNone(node_bin)
        js_tmp = os.path.join(self.temp_dir, "explorer_galx07_check.js")
        with open(js_tmp, "w", encoding="utf-8") as f:
            f.write(script_match.group(1))
        chk = subprocess.run([node_bin, "--check", js_tmp], capture_output=True, text=True)
        self.assertEqual(chk.returncode, 0, f"node --check failed:\n{chk.stderr}")

    def test_11_location_gps_cache_reverse_geocode_and_filename_dates(self):
        from app.routers import storage
        from app import database as db

        # 1. Filename timestamp extraction
        ts_wa = storage._extract_filename_timestamp("IMG-20240510-WA0001.jpg")
        self.assertIsNotNone(ts_wa)
        ts_pxl = storage._extract_filename_timestamp("PXL_20240510_143022.jpg")
        self.assertIsNotNone(ts_pxl)
        self.assertGreaterEqual(ts_pxl, ts_wa)
        self.assertIsNone(storage._extract_filename_timestamp("IMG_1120.JPG"))

        # 2. Offline reverse geocoding
        self.assertEqual(storage._reverse_geocode_offline(-5.1477, 119.4327), "Makassar")
        self.assertEqual(storage._reverse_geocode_offline(-5.2469, 119.8586), "Malino")
        self.assertEqual(storage._reverse_geocode_offline(-5.0067, 119.5742), "Maros")
        self.assertTrue(str(storage._reverse_geocode_offline(-6.0, 121.0) or "").startswith("Area "))
        self.assertIsNone(storage._reverse_geocode_offline(0.0, 0.0))

        # 3. Extended SQLite cache + location filter + location_trip memories
        st_cfg, _, _ = self._http_json(
            "PUT", "/api/v1/storage/gallery/config", {"folders": ["DiskA/Photos"]}, token=self.alice_token
        )
        self.assertEqual(st_cfg, 200)
        for fname in ("loc_test_1.png", "loc_test_2.png"):
            loc_img_path = os.path.join(self.storage_dir, "DiskA", "Photos", fname)
            with open(loc_img_path, "wb") as f:
                f.write(_build_minimal_png(64, 64))

        st_list, _, listing = self._http_json("GET", "/api/v1/storage/gallery/media", token=self.alice_token)
        self.assertEqual(st_list, 200)
        items = listing.get("items") or []
        self.assertGreaterEqual(len(items), 2)
        first = items[0]
        rel_path = first["relative_path"]
        upsert_rows = []
        for it in items[:2]:
            r_path = it["relative_path"]
            st_stat = os.stat(os.path.join(self.storage_dir, r_path))
            upsert_rows.append(
                (
                    r_path,
                    int(st_stat.st_mtime),
                    int(st_stat.st_size),
                    int(it.get("taken_at") or st_stat.st_mtime),
                    -5.1477,
                    119.4327,
                    "Makassar",
                )
            )

        db.upsert_media_metadata_extended_batch(upsert_rows, db_path=self.db_path)
        cached = db.get_media_metadata_extended_batch([rel_path], db_path=self.db_path)
        self.assertIn(rel_path, cached)
        self.assertEqual(cached[rel_path][5], "Makassar")
        self.assertGreaterEqual(cached[rel_path][6], 3)

        # Verify legacy meta_version=2 cached coordinates (e.g. Malino mislabeled as Maros) auto-regeocode to Malino
        with db.get_db(self.db_path) as conn:
            conn.execute(
                "UPDATE media_metadata SET lat = ?, lon = ?, location_name = ?, meta_version = 2 WHERE rel_path = ?",
                (-5.2469, 119.8586, "Maros", rel_path),
            )
        st_malino, _, malino_listing = self._http_json(
            "GET", "/api/v1/storage/gallery/media?location=Malino", token=self.alice_token
        )
        self.assertEqual(st_malino, 200)
        self.assertTrue(
            any(it.get("relative_path") == rel_path and it.get("location_name") == "Malino" for it in (malino_listing.get("items") or []))
        )
        # Restore Makassar row for remainder of test assertions
        db.upsert_media_metadata_extended_batch(upsert_rows, db_path=self.db_path)

        st_loc, _, loc_listing = self._http_json(
            "GET", "/api/v1/storage/gallery/media?location=Makassar", token=self.alice_token
        )
        self.assertEqual(st_loc, 200)
        loc_items = loc_listing.get("items") or []
        self.assertTrue(
            any(it.get("relative_path") == rel_path and it.get("location_name") == "Makassar" for it in loc_items)
        )

        st_mem, _, mem = self._http_json("GET", "/api/v1/storage/gallery/memories", token=self.alice_token)
        self.assertEqual(st_mem, 200)
        kinds = {m.get("kind") for m in (mem.get("memories") or [])}
        self.assertIn("location_trip", kinds)

    def test_12_metadata_prewarm_stats_and_v237_ui_contracts(self):
        from app.routers import storage as storage_mod
        HTTPException = storage_mod.HTTPException

        alice_user = {"sub": "alice", "username": "alice", "role": "user", "allowed_disks": ["DiskA"], "user_id": self.alice_rec["id"]}
        admin_user = {"sub": "admin", "username": "admin", "role": "admin", "allowed_disks": [], "user_id": self.admin_rec["id"]}

        # 1. Admin-only metadata index stats & prewarm endpoints
        with self.assertRaises(HTTPException) as ctx1:
            storage_mod.get_metadata_index_stats_endpoint(current_user=alice_user)
        self.assertEqual(ctx1.exception.status_code, 403)
        with self.assertRaises(HTTPException) as ctx2:
            storage_mod.prewarm_metadata_index_endpoint(current_user=alice_user)
        self.assertEqual(ctx2.exception.status_code, 403)

        stats = storage_mod.get_metadata_index_stats_endpoint(current_user=admin_user)
        for key in ("total_cached", "indexed_v2", "with_location", "pending_upgrade", "running", "queued", "percent"):
            self.assertIn(key, stats)

        pre = storage_mod.prewarm_metadata_index_endpoint(current_user=admin_user)
        self.assertIn("queued", pre)
        self.assertIn("percent", pre)

        # 2. v2.3.7 UI contracts in explorer.html
        html_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app", "templates", "explorer.html")
        with open(html_path, "r", encoding="utf-8") as f:
            html_src = f.read()
        for tok in (
            "galleryAlbumLoadMoreIndicator",
            "adminMediaIndexCard",
            "metaIndexProgressBar",
            "thumbPrewarmProgressBar",
            "clamp(14px",
            "z-index: 2400;",
            "gallery-albums-section",
            "scheduleGalleryNextPagePrefetch",
            "syncViewerBodyLock",
            "has-viewer-open #app-frame",
            "recordRecentFolder",
            "All Disks",
            "viewerVertDismissDragging",
            "galleryAlbumTimelineBuckets",
            "account-switcher-header-actions",
            "maximum-scale=1.0, user-scalable=no",
            "initUiZoomLock",
        ):
            self.assertIn(tok, html_src, f"Missing v2.3.7/v2.3.10 UI token: {tok}")
        self.assertNotIn(".sidebar:hover", html_src)

    def test_13_smart_widget_mix_and_ephemeral_memories(self):
        trip_a = os.path.join(self.storage_dir, "DiskA", "Photos", "TripA")
        trip_b = os.path.join(self.storage_dir, "DiskA", "Photos", "TripB")
        os.makedirs(trip_a, exist_ok=True)
        os.makedirs(trip_b, exist_ok=True)
        st, _, _ = self._http_json(
            "PUT",
            "/api/v1/storage/gallery/config",
            {"folders": ["DiskA/Photos/TripA", "DiskA/Photos/TripB"]},
            token=self.alice_token,
        )
        self.assertEqual(st, 200)

        # Create sample images in both albums from distinct months
        ts_a = int(datetime(2024, 6, 12, 10, 0, 0).timestamp())
        ts_b = int(datetime(2025, 2, 18, 15, 0, 0).timestamp())
        for idx in range(3):
            pa = os.path.join(trip_a, f"a_{idx}.jpg")
            with open(pa, "wb") as f:
                f.write(_build_minimal_jpeg_with_exif(width=1200, height=900, make="TestCam", model="X1", date_str="2024:06:12 10:00:00"))
            os.utime(pa, (ts_a + idx * 300, ts_a + idx * 300))

            pb = os.path.join(trip_b, f"b_{idx}.jpg")
            with open(pb, "wb") as f:
                f.write(_build_minimal_jpeg_with_exif(width=1200, height=900, make="TestCam", model="X1", date_str="2025:02:18 15:00:00"))
            os.utime(pb, (ts_b + idx * 300, ts_b + idx * 300))

        st, _, mix = self._http_json(
            "GET",
            "/api/v1/storage/gallery/widget-mix?source=auto&limit=20&local_date=2025-07-10&utc_offset_sec=0&seed=42",
            token=self.alice_token,
        )
        self.assertEqual(st, 200)
        slides = mix.get("slides") or []
        self.assertGreaterEqual(len(slides), 2)
        folders_represented = {
            (s.get("item") or {}).get("source_folder")
            for s in slides
            if isinstance(s, dict) and s.get("item")
        }
        self.assertIn("DiskA/Photos/TripA", folders_represented)
        self.assertIn("DiskA/Photos/TripB", folders_represented)

        # When no active moment falls on 2025-07-10 (all items months older), ephemeral memories strip hides
        st_m, _, mem_off = self._http_json(
            "GET",
            "/api/v1/storage/gallery/memories?local_date=2025-07-10&utc_offset_sec=0",
            token=self.alice_token,
        )
        self.assertEqual(st_m, 200)
        self.assertEqual(mem_off.get("memories"), [])


if __name__ == "__main__":
    unittest.main()

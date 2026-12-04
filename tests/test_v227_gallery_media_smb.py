import os
import sqlite3
import struct
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

import app.config as app_config
import app.database as app_db
from app.routers.share import classify_preview_kind
from app.routers.storage import (
    _GALLERY_IMAGE_EXTS,
    _GALLERY_VIDEO_EXTS,
    _extract_image_taken_at,
    _extract_mp4_mvhd_creation_time,
    _guess_media_mime,
    list_gallery_media,
)
from app.services.smb_manager import generate_smb_conf


def _build_minimal_jpeg_with_exif(exif_datetime: str) -> bytes:
    """Build a valid minimal JPEG with an APP1 EXIF IFD containing DateTimeOriginal (0x9003)."""
    dt_bytes = exif_datetime.encode("ascii") + b"\x00"  # 20 bytes ("YYYY:MM:DD HH:MM:SS\x00")
    # Little-endian TIFF header: II, 42, IFD0 offset = 8
    # IFD0 (offset 8): 1 entry (0x8769 ExifIFDPointer, type=4 LONG, count=1, offset=26) + next IFD=0 (4 bytes) -> ends at 26
    # ExifIFD (offset 26): 1 entry (0x9003 DateTimeOriginal, type=2 ASCII, count=20, offset=44) + next IFD=0 (4 bytes) -> ends at 44
    # Offset 44: 20 bytes ASCII datetime
    tiff_header = b"II" + struct.pack("<HI", 42, 8)
    ifd0 = struct.pack("<H", 1) + struct.pack("<HHII", 0x8769, 4, 1, 26) + struct.pack("<I", 0)
    exif_ifd = struct.pack("<H", 1) + struct.pack("<HHII", 0x9003, 2, len(dt_bytes), 44) + struct.pack("<I", 0)
    tiff_payload = tiff_header + ifd0 + exif_ifd + dt_bytes
    app1_payload = b"Exif\x00\x00" + tiff_payload
    app1_segment = b"\xff\xe1" + struct.pack(">H", len(app1_payload) + 2) + app1_payload
    return b"\xff\xd8" + app1_segment + b"\xff\xd9"


def _build_minimal_mp4_with_mvhd(unix_ts: int) -> bytes:
    """Build a minimal valid MP4 container containing moov -> mvhd (version 0) creation_time."""
    qt_epoch_offset = 2082844800
    qt_ts = unix_ts + qt_epoch_offset
    # mvhd version 0: 4 bytes version/flags + 4 bytes creation_time + 4 bytes mod_time + zeros
    mvhd_body = struct.pack(">B3sII", 0, b"\x00\x00\x00", qt_ts, qt_ts) + (b"\x00" * 12)
    mvhd_box = struct.pack(">I4s", 8 + len(mvhd_body), b"mvhd") + mvhd_body
    moov_box = struct.pack(">I4s", 8 + len(mvhd_box), b"moov") + mvhd_box
    ftyp_box = struct.pack(">I4s", 16, b"ftyp") + b"isom\x00\x00\x02\x00"
    return ftyp_box + moov_box


class TestV227GalleryMediaAndSmb(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.data_dir = os.path.join(self.root, "data")
        self.storage_dir = os.path.join(self.root, "storage")
        os.makedirs(self.data_dir, exist_ok=True)
        os.makedirs(self.storage_dir, exist_ok=True)
        self.db_path = os.path.join(self.data_dir, "myserver.db")

        self._orig_cfg_db = app_config.DB_PATH
        self._orig_cfg_data = app_config.DATA_DIR
        self._orig_cfg_storage = app_config.STORAGE_DIR
        self._orig_db_path = app_db.DB_PATH

        app_config.DB_PATH = self.db_path
        app_config.DATA_DIR = self.data_dir
        app_config.STORAGE_DIR = self.storage_dir
        app_db.DB_PATH = self.db_path
        app_db.init_db(self.db_path)

    def tearDown(self):
        app_config.DB_PATH = self._orig_cfg_db
        app_config.DATA_DIR = self._orig_cfg_data
        app_config.STORAGE_DIR = self._orig_cfg_storage
        app_db.DB_PATH = self._orig_db_path
        self.tmp.cleanup()

    def test_smb_conf_includes_dos_filetimes_yes(self):
        smb_dir = os.path.join(self.data_dir, "samba")
        os.makedirs(smb_dir, exist_ok=True)
        uid = app_db.get_or_create_user("alice", db_path=self.db_path, default_role="admin")
        disk_a = os.path.join(self.storage_dir, "Photos")
        os.makedirs(disk_a, exist_ok=True)
        self.assertGreater(int(uid), 0)
        conf_path = generate_smb_conf(storage_dir=self.storage_dir, db_path=self.db_path)
        with open(conf_path, "r", encoding="utf-8") as fp:
            conf_text = fp.read()
        self.assertIn("dos filetimes = yes", conf_text)

    def test_media_extensions_and_mime_include_heic_and_new_formats(self):
        for img_ext in (".heic", ".heif", ".hif", ".dng", ".cr2", ".cr3", ".nef", ".arw", ".raf", ".jxl", ".jp2", ".psd"):
            self.assertIn(img_ext, _GALLERY_IMAGE_EXTS)
            self.assertEqual(classify_preview_kind(f"sample{img_ext}"), "image")
            self.assertNotEqual(_guess_media_mime(f"sample{img_ext}"), "application/octet-stream")

        for vid_ext in (".mp4", ".mov", ".mkv", ".webm", ".m2ts", ".mts", ".mxf", ".asf", ".f4v", ".divx", ".rmvb"):
            self.assertIn(vid_ext, _GALLERY_VIDEO_EXTS)
            self.assertEqual(classify_preview_kind(f"clip{vid_ext}"), "video")

        for aud_ext in (".flac", ".opus", ".aac", ".alac", ".aiff", ".ape", ".amr", ".ac3", ".dts", ".wv", ".m4b", ".caf", ".dsf"):
            self.assertEqual(classify_preview_kind(f"track{aud_ext}"), "audio")
            self.assertNotEqual(_guess_media_mime(f"track{aud_ext}"), "application/octet-stream")

    def test_gallery_reads_exif_and_video_creation_date_and_caches_in_sqlite(self):
        uid = int(app_db.get_or_create_user("photographer", db_path=self.db_path, default_role="admin"))
        photos_dir = os.path.join(self.storage_dir, "Photos")
        os.makedirs(photos_dir, exist_ok=True)

        # File 1: JPEG with EXIF DateTimeOriginal 2021-05-12 08:30:00 even though mtime is 2026
        exif_dt_str = "2021:05:12 08:30:00"
        expected_jpg_ts = int(datetime.strptime(exif_dt_str, "%Y:%m:%d %H:%M:%S").timestamp())
        jpg_path = os.path.join(photos_dir, "vacation.jpg")
        with open(jpg_path, "wb") as fp:
            fp.write(_build_minimal_jpeg_with_exif(exif_dt_str))
        new_fs_ts = int(datetime(2026, 11, 20, 10, 0, tzinfo=timezone.utc).timestamp())
        os.utime(jpg_path, (new_fs_ts, new_fs_ts))

        # File 2: MP4 with mvhd creation_time 2022-08-01 12:00:00 UTC even though mtime is 2026
        expected_mp4_ts = int(datetime(2022, 8, 1, 12, 0, tzinfo=timezone.utc).timestamp())
        mp4_path = os.path.join(photos_dir, "concert.mp4")
        with open(mp4_path, "wb") as fp:
            fp.write(_build_minimal_mp4_with_mvhd(expected_mp4_ts))
        os.utime(mp4_path, (new_fs_ts, new_fs_ts))

        # File 3: PNG screenshot with no EXIF -> falls back to filesystem mtime
        fallback_ts = int(datetime(2025, 3, 15, 9, 0, tzinfo=timezone.utc).timestamp())
        png_path = os.path.join(photos_dir, "screenshot.png")
        with open(png_path, "wb") as fp:
            fp.write(b"\x89PNG\r\n\x1a\n")
        os.utime(png_path, (fallback_ts, fallback_ts))

        self.assertEqual(_extract_image_taken_at(jpg_path), expected_jpg_ts)
        self.assertEqual(_extract_mp4_mvhd_creation_time(mp4_path), expected_mp4_ts)

        app_db.set_user_preference(uid, "gallery_folders", '["Photos"]', db_path=self.db_path)
        caller = {"username": "photographer", "sub": "photographer", "role": "admin", "user_id": uid}

        res1 = list_gallery_media(sort="newest", limit=50, offset=0, current_user=caller)
        self.assertTrue(res1["configured"])
        by_name = {it["name"]: it for it in res1["items"]}
        self.assertEqual(by_name["vacation.jpg"]["mtime"], expected_jpg_ts)
        self.assertEqual(by_name["vacation.jpg"]["taken_at"], expected_jpg_ts)
        self.assertEqual(by_name["vacation.jpg"]["fs_mtime"], new_fs_ts)
        self.assertEqual(by_name["concert.mp4"]["mtime"], expected_mp4_ts)
        self.assertEqual(by_name["concert.mp4"]["taken_at"], expected_mp4_ts)
        self.assertEqual(by_name["screenshot.png"]["mtime"], fallback_ts)
        self.assertIsNone(by_name["screenshot.png"]["taken_at"])

        # Order newest -> screenshot.png (2025), concert.mp4 (2022), vacation.jpg (2021)
        self.assertEqual([it["name"] for it in res1["items"]], ["screenshot.png", "concert.mp4", "vacation.jpg"])

        # Verify SQLite media_metadata cache populated and second call does NOT re-extract
        with sqlite3.connect(self.db_path) as conn:
            cnt = conn.execute("SELECT COUNT(*) FROM media_metadata").fetchone()[0]
        self.assertEqual(cnt, 3)

        with patch("app.routers.storage._resolve_media_taken_at", side_effect=AssertionError("Should use SQLite cache")):
            res2 = list_gallery_media(sort="oldest", limit=50, offset=0, current_user=caller)
        self.assertEqual([it["name"] for it in res2["items"]], ["vacation.jpg", "concert.mp4", "screenshot.png"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

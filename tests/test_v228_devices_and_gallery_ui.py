import os
import sqlite3
import tempfile
import unittest

import app.config as app_config
import app.database as app_db
from app.routers.devices import deduplicate_devices_by_ip, list_devices, record_authenticated_client_device
from app.services.dashboard_service import _query_devices_summary


class TestV228DevicesAndGalleryUi(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "myserver.db")
        self._orig_cfg_db = app_config.DB_PATH
        self._orig_db_path = app_db.DB_PATH
        app_config.DB_PATH = self.db_path
        app_db.DB_PATH = self.db_path
        app_db.init_db(self.db_path)

    def tearDown(self):
        app_config.DB_PATH = self._orig_cfg_db
        app_db.DB_PATH = self._orig_db_path
        self.tmp.cleanup()

    def test_deduplicate_devices_by_ip_collapses_stale_and_same_user_ip_entries(self):
        uid_admin = int(app_db.get_or_create_user("admin", db_path=self.db_path, default_role="admin"))
        uid_ilham = int(app_db.get_or_create_user("ilham", db_path=self.db_path, default_role="user"))

        # Insert multiple legacy/stale devices with the same (ip, user_id)
        with app_db.get_db(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO devices (device_id, user_id, device_name, device_type, app_version, ip_address, mac_address, last_seen, created_at)
                VALUES
                    ('sess-ilham-old1', ?, 'Chrome (Android)', 'android', '2.2.6', '36.73.39.151', '', '2026-11-27 10:03:00', '2026-11-27 10:03:00'),
                    ('sess-ilham-old2', ?, 'Chrome (Android)', 'android', '2.2.6', '36.73.39.151', '', '2026-11-27 10:10:00', '2026-11-27 10:10:00'),
                    ('sess-ilham-lin',  ?, 'Chrome (Linux)',   'linux',   '2.2.6', '36.73.39.151', '', '2026-11-27 10:10:00', '2026-11-27 10:10:00'),
                    ('sess-admin-edge', ?, 'Edge (Windows)',   'windows', '2.2.7', '192.168.1.22', 'BC:EC:A0:20:37:72', '2026-11-28 00:37:00', '2026-11-28 00:37:00'),
                    ('desktop-admin-1', ?, 'GIbranibang',      'windows', '4.9.6', '192.168.1.22', '14:AC:60:EA:8C:FA', '2026-11-28 00:37:00', '2026-11-28 00:35:00')
                """,
                (uid_ilham, uid_ilham, uid_ilham, uid_admin, uid_admin),
            )

        removed = deduplicate_devices_by_ip(self.db_path)
        self.assertGreaterEqual(removed, 3)

        caller = {"username": "admin", "user_id": uid_admin, "is_admin": True}
        devs = list_devices(caller=caller)
        self.assertEqual(len(devs), 2)
        by_user = {d.username: d for d in devs}
        self.assertEqual(by_user["admin"].device_id, "desktop-admin-1")
        self.assertEqual(by_user["admin"].app_version, "4.9.6")
        self.assertEqual(by_user["ilham"].ip_address, "36.73.39.151")

        summary = _query_devices_summary(self.db_path)
        self.assertEqual(summary["total"], 2)

        # Upsert from a new browser UA on ilham's IP replaces in place without creating duplicates
        class _FakeReq:
            headers = {"user-agent": "Mozilla/5.0 (Linux; Android 14) Chrome/131.0.0.0", "x-real-ip": "36.73.39.151"}
            client = None

        record_authenticated_client_device(uid_ilham, "ilham", _FakeReq(), db_path=self.db_path)
        devs_after = list_devices(caller=caller)
        self.assertEqual(len(devs_after), 2)

        # Two distinct real users sharing the same IPv6 network stay strictly isolated per account!
        with app_db.get_db(self.db_path) as conn:
            conn.execute(
                "UPDATE users SET password_hash = 'configured-hash' WHERE id IN (?, ?)",
                (uid_ilham, uid_admin),
            )
            conn.execute(
                """
                INSERT INTO devices (device_id, user_id, device_name, device_type, app_version, ip_address, mac_address, last_seen, created_at)
                VALUES
                    ('sess-bob-v6',   ?, 'Chrome (Android)', 'android', '2.2.8', '2402:8780:111e:13f1:6168:a303:e329:60ea', '', '2026-11-28 01:29:00', '2026-11-28 01:29:00'),
                    ('sess-admin-v6', ?, 'Chrome (Android)', 'android', '2.2.8', '2402:8780:111e:13f1:6168:a303:e329:60ea', '', '2026-11-28 01:34:00', '2026-11-28 01:34:00')
                """,
                (uid_ilham, uid_admin),
            )
        devs_cross = list_devices(caller=caller)
        v6_rows = [d for d in devs_cross if "2402:8780" in d.ip_address]
        self.assertEqual(len(v6_rows), 2)
        self.assertEqual({d.username for d in v6_rows}, {"ilham", "admin"})

    def test_explorer_html_fixes_mobile_gallery_picker_and_toolbar_layout(self):
        explorer_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "app", "templates", "explorer.html")
        with open(explorer_path, "r", encoding="utf-8") as fp:
            src = fp.read()
        self.assertIn("max-height: 112px;", src)
        self.assertIn("flex: 0 0 auto;", src)
        self.assertIn("#galleryFilterFolder {", src)
        self.assertIn("grid-template-columns: repeat(2, minmax(0, 1fr));", src)
        self.assertIn("segs.length > 2 ? `${segs[0]}/…/${segs[segs.length - 1]}`", src)
        self.assertIn("function applyViewerSwipeChrome(", src)
        self.assertIn("applyViewerSwipeChrome(absDy, 'drag')", src)
        self.assertIn("applyViewerSwipeChrome(Math.abs(finalDy), 'dismiss')", src)

    def test_heic_thumbnail_never_falls_back_to_corrupt_ffmpeg_gain_map_or_tile(self):
        from unittest.mock import patch
        from app.auth import HTTPException
        from app.routers.storage import get_file_thumbnail

        backend_root = os.path.dirname(os.path.dirname(__file__))
        with open(os.path.join(backend_root, "Dockerfile"), "r", encoding="utf-8") as fp:
            self.assertIn("libheif-examples", fp.read())
        with open(os.path.join(backend_root, "requirements.txt"), "r", encoding="utf-8") as fp:
            self.assertIn("pillow-heif", fp.read())
        with open(os.path.join(backend_root, "app", "routers", "storage.py"), "r", encoding="utf-8") as fp:
            storage_src = fp.read()
        self.assertIn('f"v4_{canonical_rel}_{file_mtime}_{size}"', storage_src)
        with open(os.path.join(backend_root, "app", "templates", "explorer.html"), "r", encoding="utf-8") as fp:
            html_src = fp.read()
        self.assertIn("&v=4", html_src)

        orig_storage_dir = app_config.STORAGE_DIR
        orig_data_dir = app_config.DATA_DIR
        storage_dir = os.path.join(self.tmp.name, "storage")
        data_dir = os.path.join(self.tmp.name, "data")
        os.makedirs(os.path.join(storage_dir, "Photos"), exist_ok=True)
        os.makedirs(data_dir, exist_ok=True)
        heic_file = os.path.join(storage_dir, "Photos", "IMG_2008.HEIC")
        with open(heic_file, "wb") as fp:
            fp.write(b"fake-heic-bytes")

        uid_admin = int(app_db.get_or_create_user("admin", db_path=self.db_path, default_role="admin"))
        caller = {"username": "admin", "sub": "admin", "role": "admin", "user_id": uid_admin}
        app_config.STORAGE_DIR = storage_dir
        app_config.DATA_DIR = data_dir
        try:
            with (
                patch("app.routers.storage._ensure_heif_support", return_value=False),
                patch("app.routers.storage.shutil.which", return_value=None),
                patch("subprocess.run", side_effect=AssertionError("Must never invoke ffmpeg on HEIC")),
            ):
                with self.assertRaises(HTTPException) as ctx:
                    get_file_thumbnail(
                        path="Photos/IMG_2008.HEIC",
                        size=256,
                        v=None,
                        m=None,
                        username=None,
                        allowed_disks=None,
                        current_user=caller,
                    )
                self.assertEqual(ctx.exception.status_code, 415)
        finally:
            app_config.STORAGE_DIR = orig_storage_dir
            app_config.DATA_DIR = orig_data_dir

    def test_reverse_geocode_and_home_aware_trip_memories(self):
        from unittest.mock import patch
        from app.routers import storage as st_mod
        orig_data_dir = st_mod.DATA_DIR
        st_mod.DATA_DIR = os.path.join(self.tmp.name, "geo_data")
        st_mod._GEO_REVERSE_CACHE = None
        try:
            for lat, lon in [(-3.7, 120.1), (-3.8, 120.2), (-3.7, 120.3), (-5.2469, 119.8586)]:
                name = st_mod._reverse_geocode_offline(lat, lon)
                self.assertIsNotNone(name)
                self.assertFalse(str(name).startswith("Area "), f"Unexpected Area string: {name}")
            self.assertIsNone(st_mod._reverse_geocode_offline(0.0, -140.0))

            # Home-aware trip suppression: Gowa is home (many months & >= 22%), Malino has 5 weekend trip items
            import time as _t
            now_ts = int(_t.time())
            sample_items = []
            for idx in range(18):
                # Spread across 4 months in Gowa + 5 recent items in last 3 days
                m_ago = (idx % 4) * 35 * 86400
                ts = now_ts - ((idx % 3) * 86400) if idx < 5 else now_ts - m_ago
                sample_items.append({
                    "name": f"IMG_GOWA_{idx}.jpg",
                    "relative_path": f"Camera/IMG_GOWA_{idx}.jpg",
                    "mtime": ts,
                    "taken_at": ts,
                    "location_name": "Gowa",
                    "lat": -5.206,
                    "lon": 119.461,
                    "media_kind": "image",
                    "size": 1_500_000,
                })
            for idx in range(5):
                sample_items.append({
                    "name": f"IMG_MALINO_{idx}.jpg",
                    "relative_path": f"Camera/IMG_MALINO_{idx}.jpg",
                    "mtime": now_ts - 2 * 86400 - idx * 600,
                    "taken_at": now_ts - 2 * 86400 - idx * 600,
                    "location_name": "Malino",
                    "lat": -5.2469,
                    "lon": 119.8586,
                    "media_kind": "image",
                    "size": 2_000_000,
                })

            with patch.object(st_mod, "_collect_sorted_gallery_items", return_value=(["Camera"], sample_items)):
                res = st_mod._build_gallery_memories_payload(
                    storage_root=self.tmp.name,
                    db_path=self.db_path,
                    user_rec={"username": "admin", "role": "admin"},
                    allowed_list=[],
                    is_admin=True,
                )
            trip_titles = [m["title_en"] for m in res["memories"] if m["kind"] == "location_trip"]
            self.assertNotIn("Trip to Gowa", trip_titles)
            self.assertIn("Trip to Malino", trip_titles)
        finally:
            st_mod.DATA_DIR = orig_data_dir
            st_mod._GEO_REVERSE_CACHE = None


if __name__ == "__main__":
    unittest.main(verbosity=2)

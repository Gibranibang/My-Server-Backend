import os
import tempfile
import unittest

import app.config as app_config
import app.database as app_db
from app.auth import HTTPException
from app.routers import storage as storage_router


class _DummyReq:
    def __init__(self, headers=None):
        self.headers = headers or {}


class TestV2212ThumbnailCache(unittest.TestCase):
    def _clear_prewarm_queue(self):
        with storage_router._THUMB_PREWARM_LOCK:
            storage_router._THUMB_PREWARM_PENDING.clear()
            while not storage_router._THUMB_PREWARM_QUEUE.empty():
                try:
                    storage_router._THUMB_PREWARM_QUEUE.get_nowait()
                    storage_router._THUMB_PREWARM_QUEUE.task_done()
                except Exception:
                    break

    def setUp(self):
        self._clear_prewarm_queue()
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "myserver.db")
        self.storage_dir = os.path.join(self.tmp.name, "storage")
        self.data_dir = os.path.join(self.tmp.name, "data")
        os.makedirs(os.path.join(self.storage_dir, "Photos"), exist_ok=True)
        os.makedirs(self.data_dir, exist_ok=True)

        self._orig_cfg_db = app_config.DB_PATH
        self._orig_db_path = app_db.DB_PATH
        self._orig_storage_dir = app_config.STORAGE_DIR
        self._orig_data_dir = app_config.DATA_DIR

        app_config.DB_PATH = self.db_path
        app_db.DB_PATH = self.db_path
        app_config.STORAGE_DIR = self.storage_dir
        app_config.DATA_DIR = self.data_dir
        app_db.init_db(self.db_path)

        self.uid_admin = int(app_db.get_or_create_user("admin", db_path=self.db_path, default_role="admin"))
        self.uid_bob = int(app_db.get_or_create_user("bob", db_path=self.db_path, default_role="user"))
        self.admin_caller = {"username": "admin", "sub": "admin", "role": "admin", "user_id": self.uid_admin}
        self.bob_caller = {"username": "bob", "sub": "bob", "role": "user", "user_id": self.uid_bob}

    def tearDown(self):
        self._clear_prewarm_queue()
        app_config.DB_PATH = self._orig_cfg_db
        app_db.DB_PATH = self._orig_db_path
        app_config.STORAGE_DIR = self._orig_storage_dir
        app_config.DATA_DIR = self._orig_data_dir
        self.tmp.cleanup()

    def test_default_cache_cap_is_2gb(self):
        if "MYSERVER_THUMB_CACHE_MAX_BYTES" not in os.environ:
            self.assertEqual(storage_router.THUMB_CACHE_MAX_BYTES, 2 * 1024 * 1024 * 1024)

    def test_prune_thumb_cache_evicts_oldest_lru_files_by_bytes(self):
        thumb_dir = os.path.join(self.data_dir, ".thumbnails")
        os.makedirs(thumb_dir, exist_ok=True)

        paths = []
        base_ts = 1_700_000_000
        for idx, ext in enumerate([".webp", ".jpg", ".webp", ".webp", ".jpg"]):
            fpath = os.path.join(thumb_dir, f"thumb_{idx}{ext}")
            with open(fpath, "wb") as fp:
                fp.write(b"x" * 300)
            os.utime(fpath, (base_ts + idx * 10, base_ts + idx * 10))
            paths.append(fpath)

        # Total = 1500 bytes, cap = 1000 -> target = 850 -> deletes 3 oldest (leaves 2 newest = 600 bytes)
        deleted, freed = storage_router._prune_thumb_cache(thumb_dir, max_bytes=1000, force=True)
        self.assertEqual(deleted, 3)
        self.assertEqual(freed, 900)
        remaining = sorted(os.listdir(thumb_dir))
        self.assertEqual(remaining, ["thumb_3.webp", "thumb_4.jpg"])

    def test_thumbnail_cache_hit_etag_and_304_not_modified(self):
        photo_abs = os.path.join(self.storage_dir, "Photos", "sample.jpg")
        with open(photo_abs, "wb") as fp:
            fp.write(b"fake-jpg-source")

        file_mtime = int(os.path.getmtime(photo_abs))
        cache_key = storage_router._thumb_cache_key("Photos/sample.jpg", file_mtime, 256)
        thumb_dir = storage_router._thumb_cache_dir()
        cached_webp = os.path.join(thumb_dir, f"{cache_key}.webp")
        with open(cached_webp, "wb") as fp:
            fp.write(b"RIFF\x00\x00\x00\x00WEBPfake")

        res = storage_router.get_file_thumbnail(
            path="Photos/sample.jpg",
            size=256,
            current_user=self.admin_caller,
            request=_DummyReq({}),
        )
        self.assertEqual(res.media_type, "image/webp")
        self.assertEqual(res.headers.get("ETag"), f'"{cache_key}"')
        self.assertIn("immutable", res.headers.get("Cache-Control", ""))

        res_304 = storage_router.get_file_thumbnail(
            path="Photos/sample.jpg",
            size=256,
            current_user=self.admin_caller,
            request=_DummyReq({"if-none-match": f'"{cache_key}"'}),
        )
        self.assertEqual(res_304.status_code, 304)
        self.assertEqual(res_304.headers.get("ETag"), f'"{cache_key}"')

    def test_admin_thumb_cache_endpoints_acl_stats_prewarm_and_clear(self):
        # Non-admin must receive 403
        for fn in (
            storage_router.get_thumbnail_cache_stats,
            storage_router.prewarm_thumbnail_cache,
            storage_router.clear_thumbnail_cache,
        ):
            with self.assertRaises(HTTPException) as ctx:
                fn(current_user=self.bob_caller)
            self.assertEqual(ctx.exception.status_code, 403)

        thumb_dir = storage_router._thumb_cache_dir()
        for name, size_b in (("aaa.webp", 120), ("bbb.jpg", 230)):
            with open(os.path.join(thumb_dir, name), "wb") as fp:
                fp.write(b"a" * size_b)

        with open(os.path.join(self.storage_dir, "Photos", "holiday.heic"), "wb") as fp:
            fp.write(b"fake-heic")

        stats = storage_router.get_thumbnail_cache_stats(current_user=self.admin_caller)
        self.assertEqual(stats["file_count"], 2)
        self.assertEqual(stats["total_bytes"], 350)
        self.assertEqual(stats["max_bytes"], storage_router.THUMB_CACHE_MAX_BYTES)

        prewarm_res = storage_router.prewarm_thumbnail_cache(current_user=self.admin_caller)
        self.assertGreaterEqual(prewarm_res["queued"], 1)

        clear_res = storage_router.clear_thumbnail_cache(current_user=self.admin_caller)
        self.assertEqual(clear_res["deleted_count"], 2)
        self.assertEqual(clear_res["freed_bytes"], 350)
        self.assertEqual(clear_res["file_count"], 0)

    def test_explorer_html_has_thumb_cache_admin_card_and_v4_urls(self):
        explorer_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "app", "templates", "explorer.html")
        with open(explorer_path, "r", encoding="utf-8") as fp:
            html_src = fp.read()
        self.assertIn('id="adminThumbCacheCard"', html_src)
        self.assertIn("/api/v1/storage/thumbnails/stats", html_src)
        self.assertIn("/api/v1/storage/thumbnails/prewarm", html_src)
        self.assertIn("/api/v1/storage/thumbnails/clear", html_src)
        self.assertEqual(html_src.count("&v=4`"), 8)
        self.assertNotIn("&v=3`", html_src)
        self.assertIn("if (window.innerWidth >= 768)", html_src)
        self.assertIn("extraBottom > 0 && extraBottom <= 140", html_src)
        self.assertIn("preloadAdjacentLightboxImages(activeMediaIndex);", html_src)
        self.assertIn("const useRawFirst = extLow === '.gif' || extLow === '.svg';", html_src)
        self.assertIn("img.src = useRawFirst ? streamUrl : previewUrl;", html_src)

    def test_auto_gallery_prewarm_scans_users_queues_thumb_and_preview_newest_first(self):
        import json
        os.makedirs(os.path.join(self.storage_dir, "Trips"), exist_ok=True)
        app_db.set_user_preference(self.uid_admin, "gallery_folders", json.dumps(["Photos", "Trips"]), db_path=self.db_path)
        app_db.set_user_preference(self.uid_bob, "gallery_folders", json.dumps(["Trips"]), db_path=self.db_path)

        folders = app_db.list_all_gallery_folders(db_path=self.db_path)
        self.assertEqual(folders, ["Photos", "Trips"])

        old_img = os.path.join(self.storage_dir, "Photos", "older.heic")
        new_img = os.path.join(self.storage_dir, "Trips", "newest.jpg")
        vid_file = os.path.join(self.storage_dir, "Trips", "clip.mp4")
        cached_img = os.path.join(self.storage_dir, "Photos", "already.jpg")
        for idx, fp_p in enumerate((old_img, new_img, vid_file, cached_img)):
            with open(fp_p, "wb") as fp:
                fp.write(b"media-bytes")
            os.utime(fp_p, (1_700_000_000 + idx * 100, 1_700_000_000 + idx * 100))

        # Pre-populate both 256 and 1920 for cached_img so auto-prewarm skips it cleanly
        cached_mt = int(os.path.getmtime(cached_img))
        thumb_dir = storage_router._thumb_cache_dir()
        for sz in (256, 1920):
            key = storage_router._thumb_cache_key("Photos/already.jpg", cached_mt, sz)
            with open(os.path.join(thumb_dir, f"{key}.webp"), "wb") as fp:
                fp.write(b"RIFF\x00\x00\x00\x00WEBPfake")

        queued = storage_router.trigger_auto_gallery_prewarm(db_path=self.db_path, storage_root=self.storage_dir)
        # old_img (256+1920), new_img (256+1920), vid_file (256 only) => 5 jobs total
        self.assertEqual(queued, 5)

        items = []
        while not storage_router._THUMB_PREWARM_QUEUE.empty():
            items.append(storage_router._THUMB_PREWARM_QUEUE.get_nowait())
            storage_router._THUMB_PREWARM_QUEUE.task_done()
        # Grid thumbnails (256) precede HD previews (1920), and within each phase newest comes before oldest
        self.assertEqual(
            [(rel, sz) for rel, _abs, sz in items],
            [
                ("Trips/clip.mp4", 256),
                ("Trips/newest.jpg", 256),
                ("Photos/older.heic", 256),
                ("Trips/newest.jpg", 1920),
                ("Photos/older.heic", 1920),
            ],
        )

    def test_main_maintenance_worker_triggers_auto_gallery_prewarm(self):
        main_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "app", "main.py")
        with open(main_path, "r", encoding="utf-8") as fp:
            main_src = fp.read()
        self.assertIn("trigger_auto_gallery_prewarm", main_src)

    def test_thumbnail_fast_path_with_m_param_skips_source_stat(self):
        from unittest.mock import patch

        file_mtime = 1_700_005_555
        cache_key = storage_router._thumb_cache_key("Photos/fast.heic", file_mtime, 256)
        thumb_dir = storage_router._thumb_cache_dir()
        cached_webp = os.path.join(thumb_dir, f"{cache_key}.webp")
        with open(cached_webp, "wb") as fp:
            fp.write(b"RIFF\x00\x00\x00\x00WEBPfast")

        # Even if source file does not exist or getmtime would fail, m= hits cached disk WebP directly
        with patch("app.routers.storage.os.path.getmtime", side_effect=AssertionError("Must not stat source on fast-path")):
            res = storage_router.get_file_thumbnail(
                path="Photos/fast.heic",
                size=256,
                m=file_mtime,
                current_user=self.admin_caller,
                request=_DummyReq({}),
            )
            self.assertEqual(res.media_type, "image/webp")
            self.assertEqual(res.headers.get("ETag"), f'"{cache_key}"')

            res_304 = storage_router.get_file_thumbnail(
                path="Photos/fast.heic",
                size=256,
                m=file_mtime,
                current_user=self.admin_caller,
                request=_DummyReq({"if-none-match": f'"{cache_key}"'}),
            )
            self.assertEqual(res_304.status_code, 304)

    def test_sw_and_explorer_v2215_gallery_optimizations(self):
        from app.services.dashboard_service import build_service_worker_js

        sw_js = build_service_worker_js(app_config.SERVER_VERSION)
        self.assertIn("myserver-thumbs-v4", sw_js)
        self.assertIn("url.pathname === '/api/v1/storage/thumbnail'", sw_js)
        self.assertIn("if (url.pathname.startsWith('/api/') || url.pathname.startsWith('/s/')) return;", sw_js)

        explorer_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "app", "templates", "explorer.html")
        with open(explorer_path, "r", encoding="utf-8") as fp:
            html_src = fp.read()
        self.assertIn("const galleryDayGridMap = new Map();", html_src)
        self.assertIn("img.decoding = 'async';", html_src)
        self.assertIn("limit: '90'", html_src)
        self.assertIn("caches.delete('myserver-thumbs-v4')", html_src)
        self.assertIn("renderGalleryMedia(append, batch);", html_src)
        self.assertIn('id="thumbCacheMaxGbSelect"', html_src)
        for gb in (1, 2, 5, 10, 25, 100):
            self.assertIn(f'<option value="{gb}"', html_src)

    def test_thumbnail_cache_max_gb_settings_acl_validation_and_persistence(self):
        # Non-admin must receive 403
        with self.assertRaises(HTTPException) as ctx_acl:
            storage_router.update_thumbnail_cache_settings(
                storage_router.ThumbCacheSettingsRequest(max_gb=10),
                current_user=self.bob_caller,
            )
        self.assertEqual(ctx_acl.exception.status_code, 403)

        # Invalid GB choice must receive 400
        with self.assertRaises(HTTPException) as ctx_bad:
            storage_router.update_thumbnail_cache_settings(
                storage_router.ThumbCacheSettingsRequest(max_gb=3),
                current_user=self.admin_caller,
            )
        self.assertEqual(ctx_bad.exception.status_code, 400)

        for gb in (1, 5, 10, 25, 100, 2):
            res = storage_router.update_thumbnail_cache_settings(
                storage_router.ThumbCacheSettingsRequest(max_gb=gb),
                current_user=self.admin_caller,
            )
            self.assertEqual(res["max_gb"], gb)
            self.assertEqual(res["max_bytes"], gb * 1024 * 1024 * 1024)
            snap = storage_router.get_thumbnail_cache_stats(current_user=self.admin_caller)
            self.assertEqual(snap["max_gb"], gb)
            self.assertEqual(snap["max_bytes"], gb * 1024 * 1024 * 1024)


if __name__ == "__main__":
    unittest.main(verbosity=2)

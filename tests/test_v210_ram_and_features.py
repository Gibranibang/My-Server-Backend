import asyncio
import os
import sqlite3
import sys
import tempfile
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class TestV210RamAndFeatures(unittest.TestCase):
    def test_pure_asgi_middleware_in_main_py(self):
        main_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "app",
            "main.py",
        )
        with open(main_path, "r", encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn("class RequestIDMetricsMiddleware:", src)
        self.assertIn("app.add_middleware(RequestIDMetricsMiddleware)", src)
        self.assertNotIn('@app.middleware("http")', src)

    def test_version_bumped_to_210(self):
        import app.config as cfg

        self.assertEqual(cfg.SERVER_VERSION, "2.3.5")

    def test_v220_scoped_admin_disks_and_cross_device_avatar_persistence(self):
        import app.config as app_config
        import app.database as app_db
        import app.routers.auth as auth_mod
        import app.services.dashboard_service as dash_svc
        import app.services.smb_manager as smb_mgr

        self.assertFalse(smb_mgr.is_storage_path_forbidden("DiskA/foo.txt", "ops_admin", [], is_admin=True))
        self.assertFalse(smb_mgr.is_storage_path_forbidden("DiskA/foo.txt", "ops_admin", ["DiskA"], is_admin=True))
        self.assertTrue(smb_mgr.is_storage_path_forbidden("DiskB/foo.txt", "ops_admin", ["DiskA"], is_admin=True))

        orig_data = app_config.DATA_DIR
        orig_cfg_db = app_config.DB_PATH
        orig_mod_db = app_db.DB_PATH
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "meta.db")
            app_config.DATA_DIR = tmp
            app_config.DB_PATH = db_path
            app_db.DB_PATH = db_path
            app_db.init_db(db_path)
            try:
                u = app_db.create_or_update_user("avatar_test_user", "Pass1234!", role="user", allowed_disks=["DiskA"], db_path=db_path)
                avatars_dir = os.path.join(tmp, "avatars")
                os.makedirs(avatars_dir, exist_ok=True)
                av_file = os.path.join(avatars_dir, f"user_{u['id']}.jpg")
                with open(av_file, "wb") as fh:
                    fh.write(b"\xff\xd8\xff\xe0fake-jpeg")

                has_av, av_url = auth_mod._avatar_meta({"id": u["id"], "avatar_path": "", "token_version": 1})
                self.assertTrue(has_av)
                self.assertIn("/api/v1/auth/me/avatar?v=", av_url)

                storage_dir = os.path.join(tmp, "storage")
                os.makedirs(os.path.join(storage_dir, "DiskA"), exist_ok=True)
                os.makedirs(os.path.join(storage_dir, "DiskB"), exist_ok=True)
                summary = dash_svc.build_dashboard_summary(
                    current_user={"username": "ops_scoped", "role": "admin", "allowed_disks": ["DiskA"]},
                    storage_dir=storage_dir,
                    db_path=db_path,
                    started_at=0.0,
                )
                disk_names = [d["name"] for d in summary["disks"]]
                self.assertEqual(disk_names, ["DiskA"])
            finally:
                app_config.DATA_DIR = orig_data
                app_config.DB_PATH = orig_cfg_db
                app_db.DB_PATH = orig_mod_db

    def test_admin_update_check_and_remote_ota_endpoints(self):
        from unittest import mock
        import app.auth as app_auth
        import app.config as app_config
        import app.database as app_db
        import app.routers.system as sys_mod

        orig_data_dir = app_config.DATA_DIR
        orig_cfg_db = app_config.DB_PATH
        orig_mod_db = app_db.DB_PATH
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "meta.db")
            app_config.DATA_DIR = tmp
            app_config.DB_PATH = db_path
            app_db.DB_PATH = db_path
            app_db.init_db(db_path)
            try:
                adm = app_db.create_or_update_user("admin", "AdminPass!9", role="admin", allowed_disks=[], db_path=db_path)
                std = app_db.create_or_update_user("stduser", "StdPass!9", role="user", allowed_disks=[], db_path=db_path)
                adm_jwt = app_auth.create_access_token("admin", adm["id"], role="admin")
                std_jwt = app_auth.create_access_token("stduser", std["id"], role="user")
                adm_payload = app_auth.verify_access_token(adm_jwt)
                std_payload = app_auth.verify_access_token(std_jwt)

                with self.assertRaises(sys_mod.HTTPException) as ctx_std:
                    asyncio.run(sys_mod.check_system_update(current_user=std_payload))
                self.assertEqual(ctx_std.exception.status_code, 403)

                fake_manifest = {
                    "repo": "Gibranibang/My-Server-beta",
                    "version": "2.4.0",
                    "package_zip": "MyServer-Backend-ZimaOS.zip",
                    "download_url": "https://github.com/Gibranibang/My-Server-beta/releases/latest/download/MyServer-Backend-ZimaOS.zip",
                }
                with mock.patch.object(sys_mod, "_fetch_remote_backend_manifest", return_value=fake_manifest):
                    res = asyncio.run(sys_mod.check_system_update(current_user=adm_payload))
                self.assertEqual(res["status"], "ok")
                self.assertEqual(res["current_version"], "2.3.5")
                self.assertEqual(res["latest_version"], "2.4.0")
                self.assertTrue(res["update_available"])

                fake_resp = sys_mod.SystemUpdateResponse(
                    status="success",
                    message="ok",
                    old_version="2.3.5",
                    new_version="2.4.0",
                    backup_dir=tmp,
                    files_extracted=35,
                    files_removed=0,
                    rebuild_required=False,
                    backups_pruned=0,
                    boot_id="boot-test",
                )
                with (
                    mock.patch.object(sys_mod, "DATA_DIR", tmp),
                    mock.patch.object(sys_mod, "_fetch_remote_backend_manifest", return_value=fake_manifest),
                    mock.patch.object(sys_mod, "_download_remote_ota_zip", return_value=1024),
                    mock.patch.object(sys_mod, "_apply_ota_and_schedule_restart", return_value=fake_resp) as apply_mock,
                ):
                    remote_res = asyncio.run(sys_mod.update_system_backend_remote(current_user=adm_payload))
                self.assertEqual(remote_res.new_version, "2.4.0")
                self.assertTrue(apply_mock.called)
            finally:
                app_config.DATA_DIR = orig_data_dir
                app_config.DB_PATH = orig_cfg_db
                app_db.DB_PATH = orig_mod_db

    def test_open_ended_range_streaming_capped(self):
        from pathlib import Path
        import app.routers.storage as storage_mod

        class _FakeHeaders(dict):
            def get(self, key, default=None):
                for k, v in self.items():
                    if k.lower() == key.lower():
                        return v
                return default

        class _FakeReq:
            def __init__(self, range_hdr):
                self.headers = _FakeHeaders({"Range": range_hdr})

            async def is_disconnected(self):
                return False

        with tempfile.TemporaryDirectory() as tmp:
            fpath = os.path.join(tmp, "sample.mp4")
            payload_size = storage_mod.OPEN_ENDED_RANGE_MAX_BYTES + 12345
            with open(fpath, "wb") as fh:
                fh.truncate(payload_size)

            resp = storage_mod.stream_file_range(fpath, range_header="bytes=0-", request=_FakeReq("bytes=0-"))
            self.assertEqual(resp.status_code, 206)
            expected_end = storage_mod.OPEN_ENDED_RANGE_MAX_BYTES - 1
            self.assertEqual(
                resp.headers.get("Content-Range"),
                f"bytes 0-{expected_end}/{payload_size}",
            )
            self.assertEqual(
                int(resp.headers.get("Content-Length")),
                storage_mod.OPEN_ENDED_RANGE_MAX_BYTES,
            )

    def test_dashboard_backups_summary_ignores_unrun_idle_tasks(self):
        import app.services.dashboard_service as dash_svc

        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "test.db")
            conn = sqlite3.connect(db_path)
            conn.execute(
                """
                CREATE TABLE backup_tasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    status TEXT,
                    last_run TEXT,
                    total_files INTEGER
                )
                """
            )
            conn.execute(
                "INSERT INTO backup_tasks (status, last_run, total_files) VALUES ('idle', NULL, 0)"
            )
            conn.commit()
            conn.close()

            res_idle = dash_svc._query_backups_summary(db_path)
            self.assertEqual(res_idle["total"], 1)
            self.assertEqual(res_idle["ok"], 0)

            conn = sqlite3.connect(db_path)
            conn.execute(
                "INSERT INTO backup_tasks (status, last_run, total_files) VALUES ('completed', '2026-01-01', 12)"
            )
            conn.commit()
            conn.close()

            res_done = dash_svc._query_backups_summary(db_path)
            self.assertEqual(res_done["total"], 2)
            self.assertEqual(res_done["ok"], 1)

    def test_user_self_profile_avatar_and_preferences(self):
        import app.auth as app_auth
        import app.config as app_config
        import app.database as app_db

        orig_db = app_db.DB_PATH
        orig_cfg_db = app_config.DB_PATH
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "meta.db")
            app_db.DB_PATH = db_path
            app_config.DB_PATH = db_path
            app_db.init_db(db_path)
            try:
                user = app_db.create_or_update_user(
                    "alice", "AlicePass1!", role="user", allowed_disks=["Media"], db_path=db_path
                )
                uid = user["id"]

                app_db.update_user_self_profile(uid, new_username="alice_new", db_path=db_path)
                fetched = app_db.get_user_by_id(uid, db_path=db_path)
                self.assertEqual(fetched["username"], "alice_new")

                app_db.update_user_self_profile(uid, new_password="NewPass99!", db_path=db_path)
                fetched2 = app_db.get_user_by_id(uid, db_path=db_path)
                self.assertTrue(app_db.verify_password("NewPass99!", fetched2["password_hash"]))

                app_db.set_user_avatar_path(uid, "/data/avatars/user_2.webp", db_path=db_path)
                self.assertEqual(app_db.get_user_by_id(uid, db_path=db_path)["avatar_path"], "/data/avatars/user_2.webp")

                import json

                app_db.set_user_preference(uid, "gallery_folders", json.dumps(["Media/DCIM", "Media/Docs"]), db_path=db_path)
                self.assertEqual(
                    json.loads(app_db.get_user_preference(uid, "gallery_folders", "[]", db_path=db_path)),
                    ["Media/DCIM", "Media/Docs"],
                )
            finally:
                app_db.DB_PATH = orig_db
                app_config.DB_PATH = orig_cfg_db

    def test_search_partition_isolation_acl(self):
        import app.config as app_config
        import app.database as app_db
        import app.routers.storage as storage_mod

        orig_storage = app_config.STORAGE_DIR
        orig_mod_storage = storage_mod.STORAGE_DIR
        orig_db = app_db.DB_PATH
        with tempfile.TemporaryDirectory() as tmp:
            storage_dir = os.path.join(tmp, "storage")
            disk_a = os.path.join(storage_dir, "DiskA")
            disk_b = os.path.join(storage_dir, "DiskB")
            other_backup = os.path.join(storage_dir, "pc_backups", "alice")
            os.makedirs(os.path.join(disk_a, "DCIM"), exist_ok=True)
            os.makedirs(disk_b, exist_ok=True)
            os.makedirs(other_backup, exist_ok=True)
            with open(os.path.join(disk_a, "DCIM", "holiday_photo.heic"), "wb") as fh:
                fh.write(b"fake-heic")
            with open(os.path.join(disk_b, "holiday_secret_b.txt"), "w", encoding="utf-8") as fh:
                fh.write("secret-b")
            with open(os.path.join(other_backup, "holiday_alice_backup.txt"), "w", encoding="utf-8") as fh:
                fh.write("alice-backup")
            try:
                os.symlink(disk_b, os.path.join(disk_a, "link_to_b"))
            except OSError:
                pass

            db_path = os.path.join(tmp, "meta.db")
            app_db.DB_PATH = db_path
            app_db.init_db(db_path)
            u = app_db.create_or_update_user("bob", "BobPass123", role="user", allowed_disks=["DiskA"], db_path=db_path)
            user_ctx = {"uid": u["id"], "sub": "bob", "role": "user", "allowed_disks": ["DiskA"], "is_admin": False}
            sa = app_db.create_or_update_user("scoped_adm", "AdmPass123", role="admin", allowed_disks=["DiskA"], db_path=db_path)
            sa_ctx = {"uid": sa["id"], "sub": "scoped_adm", "role": "admin", "allowed_disks": ["DiskA"], "is_admin": True}
            fa = app_db.create_or_update_user("full_adm", "FullPass123", role="admin", allowed_disks=[], db_path=db_path)
            fa_ctx = {"uid": fa["id"], "sub": "full_adm", "role": "admin", "allowed_disks": [], "is_admin": True}
            nd = app_db.create_or_update_user("nodisk_u", "NoPass123", role="user", allowed_disks=[], db_path=db_path)
            nd_ctx = {"uid": nd["id"], "sub": "nodisk_u", "role": "user", "allowed_disks": [], "is_admin": False}

            app_config.STORAGE_DIR = storage_dir
            storage_mod.STORAGE_DIR = storage_dir
            try:
                # Standard user only searches inside DiskA (never DiskB, symlinked DiskB, or other user's pc_backups)
                user_search = storage_mod.search_storage_items(q="holiday", path="", limit=50, current_user=user_ctx)
                self.assertEqual([it["relative_path"] for it in user_search["items"]], ["DiskA/DCIM/holiday_photo.heic"])
                user_scoped = storage_mod.search_storage_items(q="holiday", path="DiskA", limit=50, current_user=user_ctx)
                self.assertEqual([it["relative_path"] for it in user_scoped["items"]], ["DiskA/DCIM/holiday_photo.heic"])
                with self.assertRaises(storage_mod.HTTPException) as exc_u:
                    storage_mod.search_storage_items(q="holiday", path="DiskB", limit=50, current_user=user_ctx)
                self.assertEqual(exc_u.exception.status_code, 403)

                # User with empty allowed_disks sees zero results
                nd_search = storage_mod.search_storage_items(q="holiday", path="", limit=50, current_user=nd_ctx)
                self.assertEqual(nd_search["items"], [])

                # Scoped admin restricted to DiskA MUST NOT see DiskB or pc_backups
                sa_search = storage_mod.search_storage_items(q="holiday", path="", limit=50, current_user=sa_ctx)
                self.assertEqual([it["relative_path"] for it in sa_search["items"]], ["DiskA/DCIM/holiday_photo.heic"])
                with self.assertRaises(storage_mod.HTTPException) as exc_sa:
                    storage_mod.search_storage_items(q="holiday", path="DiskB", limit=50, current_user=sa_ctx)
                self.assertEqual(exc_sa.exception.status_code, 403)

                # Unrestricted admin sees both DiskA and DiskB
                fa_search = storage_mod.search_storage_items(q="holiday", path="", limit=50, current_user=fa_ctx)
                fa_names = {it["name"] for it in fa_search["items"]}
                self.assertIn("holiday_photo.heic", fa_names)
                self.assertIn("holiday_secret_b.txt", fa_names)
            finally:
                app_config.STORAGE_DIR = orig_storage
                storage_mod.STORAGE_DIR = orig_mod_storage
                app_db.DB_PATH = orig_db

    def test_search_and_gallery_endpoints_and_ui_markers(self):
        import app.config as app_config
        import app.database as app_db
        import app.models as app_models
        import app.routers.storage as storage_mod

        orig_storage = app_config.STORAGE_DIR
        orig_mod_storage = storage_mod.STORAGE_DIR
        orig_db = app_db.DB_PATH
        with tempfile.TemporaryDirectory() as tmp:
            storage_dir = os.path.join(tmp, "storage")
            disk = os.path.join(storage_dir, "DiskA")
            dcim = os.path.join(disk, "DCIM")
            os.makedirs(dcim, exist_ok=True)
            with open(os.path.join(dcim, "holiday_photo.heic"), "wb") as fh:
                fh.write(b"fake-heic")
            with open(os.path.join(dcim, "clip_2026.mov"), "wb") as fh:
                fh.write(b"fake-mov")
            with open(os.path.join(disk, "notes.txt"), "w", encoding="utf-8") as fh:
                fh.write("hello")

            db_path = os.path.join(tmp, "meta.db")
            app_db.DB_PATH = db_path
            app_db.init_db(db_path)
            u = app_db.create_or_update_user("bob", "BobPass123", role="user", allowed_disks=["DiskA"], db_path=db_path)
            user_ctx = {"uid": u["id"], "sub": "bob", "role": "user", "allowed_disks": ["DiskA"], "is_admin": False}

            app_config.STORAGE_DIR = storage_dir
            storage_mod.STORAGE_DIR = storage_dir
            try:
                search_res = storage_mod.search_storage_items(q="holiday", path="", limit=50, current_user=user_ctx)
                names = [it["name"] for it in search_res["items"]]
                self.assertIn("holiday_photo.heic", names)

                cfg_res = storage_mod.save_gallery_config(
                    app_models.GalleryConfigRequest(folders=["DiskA/DCIM"]),
                    current_user=user_ctx,
                )
                self.assertEqual(cfg_res["folders"], ["DiskA/DCIM"])

                gal_all = storage_mod.list_gallery_media(
                    folder="", media_type="all", sort="newest", offset=0, limit=50, current_user=user_ctx
                )
                gal_names = {it["name"] for it in gal_all["items"]}
                self.assertEqual(gal_names, {"holiday_photo.heic", "clip_2026.mov"})

                gal_videos = storage_mod.list_gallery_media(
                    folder="", media_type="video", sort="newest", offset=0, limit=50, current_user=user_ctx
                )
                self.assertEqual([it["name"] for it in gal_videos["items"]], ["clip_2026.mov"])
            finally:
                app_config.STORAGE_DIR = orig_storage
                storage_mod.STORAGE_DIR = orig_mod_storage
                app_db.DB_PATH = orig_db

        html_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "app",
            "templates",
            "explorer.html",
        )
        with open(html_path, "r", encoding="utf-8") as fh:
            html = fh.read()
        for removed in (
            "btnPhotoZoom",
            "btnPdfZoomOut",
            "btnPdfFit",
            "btnPdfZoomIn",
            "vid.preload = 'metadata'",
            "btnMobileAccountExp",
            "btnMobileAccountGallery",
            "btnMobileAccountShared",
            "btnMobileAccountAdmin",
            "dashSessionTitle",
            "dashStorageUsed",
            "dashStorageFree",
            "dashStorageInnerArc",
            "speedTestModal",
            "dashSpeedTestBar",
            "overscroll-behavior-y: contain",
        ):
            self.assertNotIn(removed, html)
        for required in (
            "navGallery",
            "galleryView",
            "gallerySetupModal",
            "accountSettingsModal",
            "btnMobileDashSearch",
            "btnMobileAccountHome",
            "mobile-icon-plain",
            "btnToggleFilesTree",
            "adminDiskScopeGroup",
            "uploadDestModal",
            "gallerySelectedChips",
            "handleGlobalSearchInput",
            "openRecentFile",
            "initSpaBackNavigation",
            "applyViewerTransform",
            "adminBackendUpdateCard",
            "btnUpdateNow",
            "checkBackendUpdate",
            "triggerRemoteBackendUpdate",
            "disksListWrap",
            "dashDisksCard",
            "w-row2",
            "°C",
            "dashTransferCard",
            "dashNetworkCard",
            "devicesModal",
            "backupsModal",
            "vmsModal",
            "openConnectedDevicesModal",
            "openBackupsModal",
            "openVmsModal",
            "startInlineNetworkSpeedTest",
            "renderStorageDotRing",
            "galleryScrollSentinel",
            "shared-subtab-bar",
            "formatDeviceLastSeen",
            "handleMobileFabClick",
            "registerAndStartWebDeviceHeartbeat",
            "initMobileFabViewportSync",
            "kv-chev",
            "flex-shrink: 0;",
            "syncWorkspacePrefsFromServer",
            "/static/icons/icon-192.png",
            ".w-full-row",
            ".mobile-only { display: none !important; }",
            ".heic",
            ".m2ts",
        ):
            self.assertIn(required, html)

    def test_v222_arp_mac_lookup_and_proxy_ip_headers(self):
        import app.routers.devices as dev_mod

        with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False) as tf:
            tf.write(
                "IP address       HW type     Flags       HW address            Mask     Device\n"
                "192.168.1.50     0x1         0x2         aa:bb:cc:11:22:33     *        eth0\n"
                "192.168.1.99     0x1         0x0         00:00:00:00:00:00     *        eth0\n"
            )
            arp_file = tf.name
        try:
            self.assertEqual(dev_mod._lookup_lan_mac_from_arp("::ffff:192.168.1.50", arp_path=arp_file), "AA:BB:CC:11:22:33")
            self.assertEqual(dev_mod._lookup_lan_mac_from_arp("192.168.1.99", arp_path=arp_file), "")
        finally:
            os.remove(arp_file)

        class _Req:
            headers = {"CF-Connecting-IP": "10.0.0.15", "User-Agent": "Chrome/125 Windows"}
            client = None

        self.assertEqual(dev_mod._resolve_client_ip(_Req(), ""), "10.0.0.15")

    def test_v224_multi_account_session_devices_listed(self):
        import app.config as app_config
        import app.database as app_db
        import app.routers.devices as dev_mod

        orig_data_dir = app_config.DATA_DIR
        orig_cfg_db = app_config.DB_PATH
        orig_mod_db = app_db.DB_PATH
        orig_dev_db = dev_mod.DB_PATH
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "meta.db")
            app_config.DATA_DIR = tmp
            app_config.DB_PATH = db_path
            app_db.DB_PATH = db_path
            dev_mod.DB_PATH = db_path
            app_db.init_db(db_path)
            try:
                adm = app_db.create_or_update_user("ops_admin", "AdminPass!9", role="admin", allowed_disks=[], db_path=db_path)
                u1 = app_db.create_or_update_user("alice", "AlicePass!9", role="user", allowed_disks=["DiskA"], db_path=db_path)
                u2 = app_db.create_or_update_user("bob", "BobPass!9", role="user", allowed_disks=["DiskA"], db_path=db_path)

                class _ClientReq:
                    def __init__(self, ip, ua):
                        self.headers = {"X-Real-IP": ip, "User-Agent": ua}
                        self.client = None

                dev_mod.record_authenticated_client_device(u1["id"], "alice", _ClientReq("192.168.1.10", "Safari/17 iPhone"), db_path=db_path)
                dev_mod.record_authenticated_client_device(u2["id"], "bob", _ClientReq("192.168.1.11", "Chrome/125 Windows"), db_path=db_path)

                all_devs = dev_mod.list_devices(username=None, caller={"username": "ops_admin", "user_id": adm["id"], "is_admin": True})
                owners = {d.username for d in all_devs}
                self.assertEqual(owners, {"alice", "bob"})
            finally:
                app_config.DATA_DIR = orig_data_dir
                app_config.DB_PATH = orig_cfg_db
                app_db.DB_PATH = orig_mod_db
                dev_mod.DB_PATH = orig_dev_db

    def test_v221_devices_ip_mac_workspace_sync_speedtest_and_shared_self_filter(self):
        import app.auth as app_auth
        import app.config as app_config
        import app.database as app_db
        import app.models as app_models
        import app.routers.auth as auth_mod
        import app.routers.devices as dev_mod
        import app.routers.storage as storage_mod
        import app.routers.system as sys_mod

        class _FakeClient:
            host = "192.168.1.42"

        class _FakeHeaders(dict):
            def get(self, key, default=None):
                for k, v in self.items():
                    if k.lower() == key.lower():
                        return v
                return default

        class _FakeReq:
            def __init__(self, body_chunks=None):
                self.client = _FakeClient()
                self.headers = _FakeHeaders({})
                self._chunks = list(body_chunks or [])

            async def stream(self):
                for c in self._chunks:
                    yield c

        orig_data_dir = app_config.DATA_DIR
        orig_cfg_db = app_config.DB_PATH
        orig_mod_db = app_db.DB_PATH
        orig_dev_db = dev_mod.DB_PATH
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "meta.db")
            app_config.DATA_DIR = tmp
            app_config.DB_PATH = db_path
            app_db.DB_PATH = db_path
            dev_mod.DB_PATH = db_path
            app_db.init_db(db_path)
            try:
                adm = app_db.create_or_update_user("ops_admin", "AdminPass!9", role="admin", allowed_disks=[], db_path=db_path)
                usr = app_db.create_or_update_user("dev_user", "UserPass!9", role="user", allowed_disks=["DiskA"], db_path=db_path)
                adm_caller = {"username": "ops_admin", "user_id": adm["id"], "is_admin": True}
                usr_jwt = app_auth.create_access_token("dev_user", usr["id"], role="user")
                usr_payload = app_auth.verify_access_token(usr_jwt)

                # 1. Device IP + MAC capture
                reg_req = app_models.DeviceRegisterRequest(
                    device_id="dev-laptop-1",
                    device_name="Workstation",
                    device_type="desktop",
                    app_version="2.2.1",
                    mac_address="AA:BB:CC:DD:EE:FF",
                )
                dev_resp = dev_mod.register_device(req=reg_req, request=_FakeReq(), caller=adm_caller)
                self.assertEqual(dev_resp.ip_address, "192.168.1.42")
                self.assertEqual(dev_resp.mac_address, "AA:BB:CC:DD:EE:FF")

                hb_req = app_models.DeviceHeartbeatRequest(device_id="dev-laptop-1", ip_address="192.168.1.43", mac_address="AA:BB:CC:DD:EE:FF")
                hb_resp = dev_mod.heartbeat_device(req=hb_req, request=_FakeReq(), caller=adm_caller)
                self.assertEqual(hb_resp["status"], "ok")

                listed = dev_mod.list_devices(username=None, caller=adm_caller)
                self.assertEqual(len(listed), 1)
                self.assertEqual(listed[0].ip_address, "192.168.1.43")
                self.assertEqual(listed[0].mac_address, "AA:BB:CC:DD:EE:FF")

                # 2. Workspace prefs cross-device sync
                put_res = auth_mod.update_my_workspace_prefs(
                    req=app_models.WorkspacePrefsRequest(
                        recent_files=[{"name": "doc.pdf", "path": "DiskA/doc.pdf", "size": 512, "extension": ".pdf", "openedAt": 1700000000}],
                        favorite_folders=[{"path": "DiskA/Projects", "name": "Projects"}],
                    ),
                    current_user=usr_payload,
                )
                self.assertEqual(put_res["status"], "ok")
                self.assertEqual(len(put_res["recent_files"]), 1)
                self.assertEqual(len(put_res["favorite_folders"]), 1)
                get_res = auth_mod.get_my_workspace_prefs(current_user=usr_payload)
                self.assertEqual(get_res["recent_files"][0]["path"], "DiskA/doc.pdf")
                self.assertEqual(get_res["favorite_folders"][0]["path"], "DiskA/Projects")

                # 3. Shared-with-me filters self-grants
                app_db.upsert_internal_share(
                    owner_user_id=usr["id"],
                    owner_username="dev_user",
                    target_path="DiskA/OwnFolder",
                    is_dir=True,
                    grantee_user_id=usr["id"],
                    grantee_username="dev_user",
                    role="editor",
                    db_path=db_path,
                )
                storage_dir = os.path.join(tmp, "storage")
                os.makedirs(os.path.join(storage_dir, "DiskA", "OwnFolder"), exist_ok=True)
                orig_mod_storage = storage_mod.STORAGE_DIR
                storage_mod.STORAGE_DIR = storage_dir
                try:
                    swm = storage_mod.get_shared_with_me(current_user=usr_payload)
                    self.assertEqual(swm["items"], [])
                finally:
                    storage_mod.STORAGE_DIR = orig_mod_storage

                # 4. Speed test endpoints
                async def _consume():
                    dl = await sys_mod.speedtest_download(mb=1, current_user=usr_payload)
                    total = 0
                    async for chunk in getattr(dl, "body_iterator", getattr(dl, "content", None)):
                        total += len(chunk)
                    ul = await sys_mod.speedtest_upload(request=_FakeReq([b"x" * 16384]), current_user=usr_payload)
                    return total, ul

                dl_total, ul_res = asyncio.run(_consume())
                self.assertEqual(dl_total, 1024 * 1024)
                self.assertEqual(ul_res["status"], "ok")
                self.assertEqual(ul_res["bytes_received"], 16384)
                self.assertGreater(ul_res["elapsed_ms"], 0)
            finally:
                app_config.DATA_DIR = orig_data_dir
                app_config.DB_PATH = orig_cfg_db
                app_db.DB_PATH = orig_mod_db
                dev_mod.DB_PATH = orig_dev_db

    def test_v226_smbstatus_client_parser_and_verify_device_recording(self):
        import app.routers.devices as dev_mod

        sample = (
            "Samba version 4.17.12-Debian\n"
            "PID     Username     Group        Machine                                   Protocol Version\n"
            "--------------------------------------------------------------------------------------------\n"
            "1420    alice        users        DESKTOP-ALICE (ipv4:192.168.1.25:51234)   SMB3_11\n"
            "1421    nobody       nogroup      guest-box (ipv4:192.168.1.30:40000)       SMB3_11\n"
            "1422    bob          users        192.168.1.33 (ipv4:192.168.1.33:55110)    SMB3_11\n"
        )
        parsed = dev_mod._parse_smbstatus_clients(sample)
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0], {"username": "alice", "machine": "DESKTOP-ALICE", "ip_address": "192.168.1.25"})
        self.assertEqual(parsed[1], {"username": "bob", "machine": "192.168.1.33", "ip_address": "192.168.1.33"})


if __name__ == "__main__":
    unittest.main()

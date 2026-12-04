"""
Unit & Regression Tests for MyServer Backend v1.4.9 Stability, Security & Resilience Upgrades.
"""

import asyncio
import io
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from unittest import mock

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import app.config as app_config
import app.database as app_db
import app.auth as app_auth


class TestBackendStabilityV149(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="myserver_v149_test_")
        self.data_dir = os.path.join(self.tmp, "data")
        self.storage_dir = os.path.join(self.tmp, "storage")
        self.db_path = os.path.join(self.data_dir, "backup_meta.db")
        os.makedirs(self.data_dir, exist_ok=True)
        os.makedirs(self.storage_dir, exist_ok=True)

        self._orig_data = app_config.DATA_DIR
        self._orig_storage = app_config.STORAGE_DIR
        self._orig_cfg_db = app_config.DB_PATH
        self._orig_mod_db = app_db.DB_PATH

        app_config.DATA_DIR = self.data_dir
        app_config.STORAGE_DIR = self.storage_dir
        app_config.DB_PATH = self.db_path
        app_db.DB_PATH = self.db_path
        app_db.init_db(self.db_path)

    def tearDown(self):
        app_config.DATA_DIR = self._orig_data
        app_config.STORAGE_DIR = self._orig_storage
        app_config.DB_PATH = self._orig_cfg_db
        app_db.DB_PATH = self._orig_mod_db
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_01_stream_file_range_rfc9110_compliance(self):
        from app.routers.storage import stream_file_range

        fpath = os.path.join(self.storage_dir, "sample.bin")
        with open(fpath, "wb") as fh:
            fh.write(b"0123456789ABCDEF")  # 16 bytes

        # Suffix range bytes=-4 -> last 4 bytes "CDEF"
        r_suf = stream_file_range(fpath, "bytes=-4")
        self.assertEqual(r_suf.status_code, 206)
        self.assertEqual(r_suf.headers["Content-Range"], "bytes 12-15/16")

        # Out-of-bounds end clamping bytes=10-999 -> 10-15/16
        r_clamp = stream_file_range(fpath, "bytes=10-999")
        self.assertEqual(r_clamp.status_code, 206)
        self.assertEqual(r_clamp.headers["Content-Range"], "bytes 10-15/16")

        # Start beyond EOF -> 416 Range Not Satisfiable
        r_416 = stream_file_range(fpath, "bytes=50-60")
        self.assertEqual(r_416.status_code, 416)
        self.assertEqual(r_416.headers["Content-Range"], "bytes */16")

        # ETag & If-None-Match -> 304 Not Modified
        r_full = stream_file_range(fpath, None)
        etag = r_full.headers["ETag"]
        r_304 = stream_file_range(fpath, None, request_headers={"if-none-match": etag})
        self.assertEqual(r_304.status_code, 304)

        # If-Range mismatch -> falls back to 200 full
        r_ifrange = stream_file_range(fpath, "bytes=0-3", request_headers={"if-range": '"mismatch"'})
        self.assertEqual(r_ifrange.status_code, 200)

        # HEAD returns headers with Content-Length=16 and empty iterator
        r_head = stream_file_range(fpath, None, method="HEAD")
        self.assertEqual(r_head.status_code, 200)
        self.assertEqual(r_head.headers["Content-Length"], "16")

    def test_02_streaming_zip_on_the_fly_without_temp_spill(self):
        from app.routers.share import iter_directory_as_zip_bytes

        folder = os.path.join(self.storage_dir, "Album")
        os.makedirs(os.path.join(folder, "sub"), exist_ok=True)
        with open(os.path.join(folder, "a.txt"), "wb") as f:
            f.write(b"alpha" * 50)
        with open(os.path.join(folder, "sub", "b.txt"), "wb") as f:
            f.write(b"beta" * 50)
        with open(os.path.join(folder, ".hidden"), "wb") as f:
            f.write(b"secret")

        data = b"".join(iter_directory_as_zip_bytes(self.storage_dir, folder, "Album"))
        with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
            names = sorted(zf.namelist())
            self.assertEqual(names, ["Album/a.txt", "Album/sub/b.txt"])
            self.assertEqual(zf.read("Album/a.txt"), b"alpha" * 50)

    def test_03_secret_encryption_at_rest_and_token_version_revocation(self):
        u = app_db.create_or_update_user("alice", password="pw1", role="user", allowed_disks=["Media"], db_path=self.db_path)
        acct = app_db.create_or_update_cloud_account(
            user_id=u["id"],
            provider="gdrive",
            email="alice@example.com",
            access_token="ya29.super-secret-access",
            refresh_token="1//super-secret-refresh",
            db_path=self.db_path,
        )
        self.assertEqual(acct["access_token"], "ya29.super-secret-access")
        self.assertEqual(acct["refresh_token"], "1//super-secret-refresh")

        # Raw SQLite row must store enc1: ciphertext rather than plaintext
        with app_db.get_db(self.db_path) as conn:
            raw_row = conn.execute("SELECT access_token, refresh_token FROM cloud_accounts WHERE id = ?", (acct["id"],)).fetchone()
            self.assertTrue(raw_row["access_token"].startswith("enc1:"))
            self.assertNotIn("super-secret", raw_row["access_token"])

        vm = app_db.upsert_managed_vm({
            "id": "vm_sec_1",
            "name": "BoxSec",
            "provider": "instabox",
            "api_key": "ibk_plain_secret_999",
        }, db_path=self.db_path)
        self.assertEqual(vm["api_key"], "ibk_plain_secret_999")
        with app_db.get_db(self.db_path) as conn:
            raw_vm = conn.execute("SELECT api_key FROM managed_vms WHERE id = 'vm_sec_1'").fetchone()
            self.assertTrue(raw_vm["api_key"].startswith("enc1:"))

        # Token revocation via bump_user_token_version
        tok_v1 = app_auth.create_access_token("alice", u["id"], role="user", token_version=1)
        payload_v1 = app_auth.verify_access_token(tok_v1)
        app_auth.verify_active_jwt_user(payload_v1, db_path=self.db_path)

        new_tv = app_db.bump_user_token_version(u["id"], db_path=self.db_path)
        self.assertEqual(new_tv, 2)
        with self.assertRaises(app_auth.HTTPException) as ctx:
            app_auth.verify_active_jwt_user(payload_v1, db_path=self.db_path)
        self.assertEqual(ctx.exception.status_code, 401)

        # Refresh token + SQLite online backup & retention
        rtok = app_auth.create_refresh_token("alice", u["id"], role="user", token_version=2)
        self.assertEqual(app_auth.verify_refresh_token(rtok)["scope"], "refresh")
        bpath = app_db.backup_sqlite_database(db_path=self.db_path)
        self.assertTrue(os.path.isfile(bpath))
        ret = app_db.cleanup_database_retention(db_path=self.db_path)
        self.assertIn("deleted_logs", ret)

    def test_04_rate_limit_and_control_plane_auth_and_circuit_breaker(self):
        # Rate limiter allows up to limit then denies with retry_after
        bucket = "test:bucket:ip"
        app_auth.reset_rate_limit_bucket(bucket)
        for _ in range(3):
            ok, _ = app_auth.record_rate_limit_attempt(bucket, max_attempts=3, window_seconds=60.0)
            self.assertTrue(ok)
        ok4, retry_sec = app_auth.record_rate_limit_attempt(bucket, max_attempts=3, window_seconds=60.0)
        self.assertFalse(ok4)
        self.assertGreaterEqual(retry_sec, 1)

        # Control plane guard requires auth by default
        with mock.patch.dict(os.environ, {"MYSERVER_REQUIRE_CONTROL_AUTH": "1"}):
            with self.assertRaises(app_auth.HTTPException) as ctx:
                app_auth.get_control_plane_user(authorization=None, token=None)
            self.assertEqual(ctx.exception.status_code, 401)

        # vm_scheduler circuit breaker opens after 5 consecutive failures
        from app.services import vm_scheduler
        vm_scheduler._HOST_CIRCUIT_BREAKERS.clear()
        for _ in range(5):
            vm_scheduler._cb_record_failure("api.broken.local")
        self.assertTrue(vm_scheduler._cb_is_open("api.broken.local"))
        self.assertIsNone(vm_scheduler._make_http_request("https://api.broken.local/v1/test"))
        vm_scheduler._cb_record_success("api.broken.local")
        self.assertFalse(vm_scheduler._cb_is_open("api.broken.local"))

    def test_05_smb_watchdog_and_dynamic_mount_sync(self):
        from app.services import smb_manager

        os.makedirs(os.path.join(self.storage_dir, "DiskA"), exist_ok=True)
        app_db.set_system_setting("smb_mode", "backend", db_path=self.db_path)
        smb_manager._LAST_STORAGE_DIR_SNAPSHOT = None

        with mock.patch("app.services.smb_manager.shutil.which", side_effect=lambda n: f"/usr/sbin/{n}" if n in ("smbd",) else None), \
             mock.patch("app.services.smb_manager._is_backend_smbd_running", return_value=False), \
             mock.patch("app.services.smb_manager.set_smb_mode") as mock_set_mode, \
             mock.patch("app.services.smb_manager.sync_samba_configuration") as mock_sync:
            res1 = smb_manager.ensure_smb_watchdog_and_mount_sync(db_path=self.db_path, storage_dir=self.storage_dir)
            self.assertTrue(res1["restarted_smbd"])
            self.assertFalse(res1["mount_changed"])
            self.assertEqual(mock_set_mode.call_count, 1)

            # Adding a new USB disk triggers sync_samba_configuration(force_reload=True)
            os.makedirs(os.path.join(self.storage_dir, "USB_Baru"), exist_ok=True)
            res2 = smb_manager.ensure_smb_watchdog_and_mount_sync(db_path=self.db_path, storage_dir=self.storage_dir)
            self.assertTrue(res2["mount_changed"])
            self.assertEqual(mock_sync.call_count, 1)


if __name__ == "__main__":
    unittest.main()

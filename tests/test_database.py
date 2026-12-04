"""
Unit Tests for MyServer Backend SQLite Database & Core Logic
Verifies Phase 1.2: Database Schema & Query Helpers
"""

import os
import sys
import tempfile
import unittest

# Tambahkan root folder backend ke sys.path
BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app.database import (
    init_db, get_db, get_or_create_user, upsert_device, update_device_heartbeat,
    upsert_task, check_hashes_bulk, create_upload_session, save_chunk_record,
    commit_file_record, log_activity,
    hash_password, verify_password, get_user_by_username, get_user_by_id,
    list_all_users, list_users_with_smb_secrets, normalize_user_role,
    create_or_update_user, delete_user_by_id,
    create_or_update_cloud_account, get_cloud_accounts_by_user, get_cloud_account_by_id,
    delete_cloud_account
)


class TestDatabaseManager(unittest.TestCase):
    """Pengujian komprehensif skema dan helper database SQLite."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.test_db = os.path.join(self.temp_dir, "test_backup_meta.db")
        init_db(self.test_db)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_01_user_and_device_registration(self):
        """Memverifikasi pendaftaran user dan device."""
        uid = get_or_create_user("device_user_1", self.test_db)
        self.assertIsInstance(uid, int)
        self.assertGreater(uid, 0)

        # Re-fetching returns same user_id
        uid2 = get_or_create_user("device_user_1", self.test_db)
        self.assertEqual(uid, uid2)

        # Upsert device
        dev = upsert_device(
            device_id="dev-win-001",
            user_id=uid,
            device_name="Laptop Asus ROG",
            device_type="windows",
            app_version="3.7.0",
            db_path=self.test_db
        )
        self.assertEqual(dev["device_id"], "dev-win-001")
        self.assertEqual(dev["device_name"], "Laptop Asus ROG")
        self.assertEqual(dev.get("username"), "device_user_1")

        # Heartbeat
        ok = update_device_heartbeat("dev-win-001", self.test_db)
        self.assertTrue(ok)

    def test_02_task_and_deduplication(self):
        """Memverifikasi tugas backup dan mekanisme deduplikasi hash."""
        uid = get_or_create_user("device_user_1", self.test_db)
        upsert_device("dev-win-001", uid, "Laptop Asus", "windows", "3.7.0", self.test_db)

        task = upsert_task(
            task_id="task-docs-01",
            device_id="dev-win-001",
            task_name="Backup Dokumen",
            target_folder="Dokumen_Laptop",
            sync_mode="one_way",
            db_path=self.test_db
        )
        self.assertEqual(task["task_id"], "task-docs-01")

        # Uji deduplikasi dengan list file baru (harus needed semua)
        test_files = [
            {"relative_path": "doc1.pdf", "file_hash": "hash_aaa", "file_size": 1000, "modified_time": 1700000000},
            {"relative_path": "doc2.xlsx", "file_hash": "hash_bbb", "file_size": 2000, "modified_time": 1700000000},
        ]
        res = check_hashes_bulk("task-docs-01", test_files, self.test_db)
        self.assertEqual(len(res["needed_files"]), 2)
        self.assertEqual(len(res["existing_files"]), 0)

        # Simulasikan komit file doc1.pdf
        sess = create_upload_session("upload-001", "task-docs-01", "doc1.pdf", 1000, "hash_aaa", 1, self.test_db)
        save_chunk_record("upload-001", 0, "hash_aaa", 1000, self.test_db)
        committed = commit_file_record("upload-001", "Dokumen_Laptop/doc1.pdf", 1700000000, self.test_db)
        self.assertIsNotNone(committed)
        self.assertEqual(committed["status"], "active")

        # Uji deduplikasi ulang (doc1.pdf harus sudah up_to_date/existing, doc2.xlsx tetap needed)
        res2 = check_hashes_bulk("task-docs-01", test_files, self.test_db)
        self.assertEqual(len(res2["needed_files"]), 1)
        self.assertEqual(res2["needed_files"][0]["relative_path"], "doc2.xlsx")
        self.assertEqual(res2["existing_files"], ["doc1.pdf"])
        self.assertEqual(res2["skipped_count"], 1)

    def test_03_chunked_session_tracking(self):
        """Memverifikasi pelacakan chunk upload session."""
        uid = get_or_create_user("device_user_1", self.test_db)
        upsert_device("dev-win-001", uid, "Laptop Asus", "windows", "3.7.0", self.test_db)
        upsert_task("task-docs-01", "dev-win-001", "Backup", "Folder", "one_way", username="device_user_1", db_path=self.test_db)

        # File 12MB dibagi 3 chunks
        sess = create_upload_session("upload-large-01", "task-docs-01", "video.mp4", 12582912, "hash_video", 3, self.test_db)
        self.assertEqual(sess["total_chunks"], 3)
        self.assertEqual(sess["missing_chunks"], [0, 1, 2])

        # Rekam chunk 0 dan 1
        save_chunk_record("upload-large-01", 0, "hash_c0", 4194304, self.test_db)
        save_chunk_record("upload-large-01", 1, "hash_c1", 4194304, self.test_db)

        # Re-init (resume)
        resume_sess = create_upload_session("upload-large-01", "task-docs-01", "video.mp4", 12582912, "hash_video", 3, self.test_db)
        self.assertEqual(resume_sess["uploaded_chunks"], [0, 1])
        self.assertEqual(resume_sess["missing_chunks"], [2])

    def test_04_user_auth_and_allowed_disks(self):
        """Memverifikasi pendaftaran custom user, password hashing, role, dan allowed_disks ACL."""
        # 1. Hashing & Verification
        raw_pw = "Rahasia123!"
        hashed = hash_password(raw_pw)
        self.assertTrue(verify_password(raw_pw, hashed))
        self.assertFalse(verify_password("SalahPassword", hashed))

        # 2. Create standard user with allowed_disks
        member = create_or_update_user(
            username="member_1",
            password=raw_pw,
            role="user",
            allowed_disks=["Disk_Marketing", "Publik"],
            db_path=self.test_db
        )
        self.assertEqual(member["username"], "member_1")
        self.assertEqual(member["role"], "user")
        self.assertEqual(member["allowed_disks"], ["Disk_Marketing", "Publik"])

        # 3. Retrieve user
        retrieved = get_user_by_username("member_1", self.test_db)
        self.assertIsNotNone(retrieved)
        self.assertTrue(verify_password(raw_pw, retrieved["password_hash"]))

        # 4. List users
        all_u = list_all_users(self.test_db)
        usernames = [u["username"] for u in all_u]
        self.assertIn("member_1", usernames)

        # 5. Update user disks
        updated = create_or_update_user(
            username="member_1",
            role="user",
            allowed_disks=["Disk_Marketing", "Publik", "Arsip_2026"],
            db_path=self.test_db
        )
        self.assertEqual(len(updated["allowed_disks"]), 3)

        # 6. Delete user
        del_ok = delete_user_by_id(member["id"], self.test_db)
        self.assertTrue(del_ok)
        self.assertIsNone(get_user_by_username("member_1", self.test_db))

    def test_05_cloud_accounts_multi_user(self):
        """Memverifikasi isolasi dan manajemen akun Google Drive per-user."""
        u1_id = get_or_create_user("user_a", self.test_db)
        u2_id = get_or_create_user("user_b", self.test_db)

        # 1. User A menghubungkan Google Drive pribadinya
        acc_a = create_or_update_cloud_account(
            user_id=u1_id,
            email="usera.work@gmail.com",
            provider="gdrive",
            display_name="User A Work Drive",
            quota_total=100 * 1024 * 1024 * 1024,
            quota_used=25 * 1024 * 1024 * 1024,
            db_path=self.test_db
        )
        self.assertEqual(acc_a["email"], "usera.work@gmail.com")
        self.assertEqual(acc_a["user_id"], u1_id)

        # 2. User B menghubungkan Google Drive miliknya sendiri
        acc_b = create_or_update_cloud_account(
            user_id=u2_id,
            email="userb.personal@gmail.com",
            provider="gdrive",
            display_name="User B Drive",
            db_path=self.test_db
        )
        self.assertEqual(acc_b["user_id"], u2_id)

        # 3. Verifikasi pemisahan / isolasi: User A hanya melihat drive miliknya
        u1_accounts = get_cloud_accounts_by_user(u1_id, db_path=self.test_db)
        self.assertEqual(len(u1_accounts), 1)
        self.assertEqual(u1_accounts[0]["email"], "usera.work@gmail.com")

        u2_accounts = get_cloud_accounts_by_user(u2_id, db_path=self.test_db)
        self.assertEqual(len(u2_accounts), 1)
        self.assertEqual(u2_accounts[0]["email"], "userb.personal@gmail.com")

        # 4. Hapus akun Google Drive User A
        del_ok = delete_cloud_account(acc_a["id"], user_id=u1_id, db_path=self.test_db)
        self.assertTrue(del_ok)
        self.assertEqual(len(get_cloud_accounts_by_user(u1_id, db_path=self.test_db)), 0)
        # Akun User B tetap aman
        self.assertEqual(len(get_cloud_accounts_by_user(u2_id, db_path=self.test_db)), 1)

    def test_06_unprovisioned_device_stub_excluded_and_legacy_role_migrated(self):
        """Memverifikasi stub FK device tidak muncul di list_all_users/list_users_with_smb_secrets dan migrasi role legacy ke user."""
        stub_id = get_or_create_user("device_stub", self.test_db)
        self.assertGreater(stub_id, 0)
        # FK integrity: device registration referencing stub_id still works
        dev = upsert_device("dev-stub-01", stub_id, "PC Stub", "windows", "3.7.0", self.test_db)
        self.assertEqual(dev["username"], "device_stub")

        # Unprovisioned stub must NOT appear in default list_all_users / list_users_with_smb_secrets
        self.assertEqual(list_all_users(self.test_db), [])
        self.assertEqual(list_users_with_smb_secrets(self.test_db), [])
        self.assertEqual([u["username"] for u in list_all_users(self.test_db, include_unprovisioned=True)], ["device_stub"])

        # Legacy rows with old role values auto-migrate to 'user' on init_db while preserving admin
        with get_db(self.test_db) as conn:
            conn.execute(
                "INSERT INTO users (username, password_hash, role, allowed_disks) VALUES (?, ?, ?, ?)",
                ("legacy_member", hash_password("Pass!123"), "staff", "[]"),
            )
            conn.execute(
                "INSERT INTO users (username, password_hash, role, allowed_disks) VALUES (?, ?, ?, ?)",
                ("legacy_admin", hash_password("Admin!123"), "admin", "[]"),
            )
        init_db(self.test_db)

        with get_db(self.test_db) as conn:
            raw_member = conn.execute("SELECT role FROM users WHERE username = 'legacy_member'").fetchone()
            raw_admin = conn.execute("SELECT role FROM users WHERE username = 'legacy_admin'").fetchone()
            self.assertEqual(raw_member["role"], "user")
            self.assertEqual(raw_admin["role"], "admin")

        listed = {u["username"]: u for u in list_all_users(self.test_db)}
        self.assertNotIn("device_stub", listed)
        self.assertEqual(listed["legacy_member"]["role"], "user")
        self.assertEqual(listed["legacy_admin"]["role"], "admin")
        self.assertEqual(normalize_user_role("staff"), "user")
        self.assertEqual(normalize_user_role(None), "user")
        self.assertEqual(normalize_user_role("admin"), "admin")
        self.assertEqual(normalize_user_role("root"), "root")

    def test_07_cleanup_database_retention_preserves_completed_and_active_sessions(self):
        """FIXV-03: cleanup_database_retention keeps 'completed' upload_sessions and prunes _active_sessions by last_active under _sessions_lock."""
        from datetime import datetime, timedelta, timezone
        from app.database import (
            cleanup_database_retention,
            track_session,
            _active_sessions,
            _sessions_lock,
        )

        uid = get_or_create_user("retention_user", self.test_db)
        upsert_device("dev-ret-01", uid, "RetPC", "windows", "3.7.0", self.test_db)
        upsert_task("task-ret-01", "dev-ret-01", "RetTask", "Folder", "one_way", db_path=self.test_db)

        old_ts = (datetime.now(timezone.utc) - timedelta(hours=5)).strftime("%Y-%m-%d %H:%M:%S")
        with get_db(self.test_db) as conn:
            conn.execute(
                """
                INSERT INTO upload_sessions (upload_id, task_id, relative_path, file_size, file_hash, total_chunks, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                ("up-completed-old", "task-ret-01", "done.bin", 100, "h1", 1, "completed", old_ts),
            )
            conn.execute(
                """
                INSERT INTO upload_sessions (upload_id, task_id, relative_path, file_size, file_hash, total_chunks, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                ("up-uploading-old", "task-ret-01", "stuck.bin", 100, "h2", 1, "uploading", old_ts),
            )

        with _sessions_lock:
            saved_sessions = dict(_active_sessions)
            _active_sessions.clear()

        try:
            track_session("sess-fresh", "alice", "/Media/a.mp4", "127.0.0.1")
            expired_iso = (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat().replace("+00:00", "Z")
            with _sessions_lock:
                _active_sessions["sess-expired"] = {
                    "session_id": "sess-expired",
                    "username": "bob",
                    "path": "/Media/b.mp4",
                    "client_ip": "127.0.0.1",
                    "session_type": "stream",
                    "started_at": expired_iso,
                    "last_active": expired_iso,
                }

            res = cleanup_database_retention(db_path=self.test_db, upload_max_age_hours=1)
            self.assertEqual(res["deleted_upload_sessions"], 1)
            self.assertEqual(res["pruned_active_sessions"], 1)

            with get_db(self.test_db) as conn:
                rows = conn.execute("SELECT upload_id, status FROM upload_sessions").fetchall()
                remaining_ids = {r["upload_id"]: r["status"] for r in rows}
            self.assertIn("up-completed-old", remaining_ids)
            self.assertNotIn("up-uploading-old", remaining_ids)

            with _sessions_lock:
                self.assertIn("sess-fresh", _active_sessions)
                self.assertNotIn("sess-expired", _active_sessions)
        finally:
            with _sessions_lock:
                _active_sessions.clear()
                _active_sessions.update(saved_sessions)

    def test_08_bootstrap_lock_admin_default_role_and_share_revocation_on_delete(self):
        """SECH-03: bootstrap lock respects device_stub vs smb_password_enc/bootstrap_locked, default_role persists, and delete_user_by_id revokes shares."""
        from app.database import (
            has_password_configured_users,
            is_bootstrap_locked,
            set_system_setting,
            update_user_smb_password,
            create_public_share,
            get_public_share,
        )
        from app.routers import share as share_router

        # 1. Unprovisioned device_stub must NOT lock bootstrap
        stub_id = get_or_create_user("device_stub", self.test_db)
        self.assertGreater(stub_id, 0)
        self.assertFalse(has_password_configured_users(self.test_db))
        self.assertFalse(is_bootstrap_locked(self.test_db))

        # 2. Setting bootstrap_locked='1' (e.g. zimaos_token login) locks bootstrap permanently
        locked_db = os.path.join(self.temp_dir, "locked_token.db")
        init_db(locked_db)
        get_or_create_user("device_stub", locked_db)
        self.assertFalse(has_password_configured_users(locked_db))
        set_system_setting("bootstrap_locked", "1", db_path=locked_db)
        self.assertTrue(has_password_configured_users(locked_db))
        self.assertTrue(is_bootstrap_locked(locked_db))

        # 3. Populating smb_password_enc (ZimaOS password login) also locks bootstrap
        smb_db = os.path.join(self.temp_dir, "smb_locked.db")
        init_db(smb_db)
        get_or_create_user("device_stub", smb_db)
        get_or_create_user("zima_user", smb_db)
        self.assertFalse(has_password_configured_users(smb_db))
        self.assertTrue(update_user_smb_password("zima_user", "ZimaSecret!1", db_path=smb_db))
        self.assertTrue(has_password_configured_users(smb_db))

        # 4. get_or_create_user("admin", default_role="admin") persists admin role
        adm_id = get_or_create_user("admin", self.test_db, default_role="admin")
        adm_rec = get_user_by_id(adm_id, self.test_db)
        self.assertIsNotNone(adm_rec)
        self.assertEqual(adm_rec["role"], "admin")

        # 5. delete_user_by_id atomically revokes owner's public_shares and share.py fails closed with 410
        alice = create_or_update_user(
            "alice",
            password="AlicePass!1",
            role="user",
            allowed_disks=["DiskA"],
            db_path=self.test_db,
        )
        storage_root = os.path.join(self.temp_dir, "storage")
        os.makedirs(os.path.join(storage_root, "DiskA"), exist_ok=True)
        shared_file = os.path.join(storage_root, "DiskA", "report.txt")
        with open(shared_file, "w", encoding="utf-8") as fh:
            fh.write("hello")

        created_share = create_public_share(
            owner_username="alice",
            owner_user_id=alice["id"],
            target_path="DiskA/report.txt",
            is_dir=False,
            db_path=self.test_db,
        )
        active_share = share_router.load_active_share_or_raise(created_share["token"], db_path=self.test_db)
        self.assertEqual(active_share["owner_username"], "alice")

        self.assertTrue(delete_user_by_id(alice["id"], db_path=self.test_db))
        revoked_row = get_public_share(created_share["token"], db_path=self.test_db)
        self.assertIsNotNone(revoked_row)
        self.assertEqual(int(revoked_row["revoked"]), 1)

        with self.assertRaises(share_router.HTTPException) as ctx_load:
            share_router.load_active_share_or_raise(created_share["token"], db_path=self.test_db)
        self.assertEqual(ctx_load.exception.status_code, 410)

        # Even if a share record has revoked=0 for a deleted/missing owner, resolve_share_subpath_target fails closed with 410
        orphan_share = dict(active_share)
        orphan_share["revoked"] = 0
        with self.assertRaises(share_router.HTTPException) as ctx_resolve:
            share_router.resolve_share_subpath_target(
                storage_root,
                orphan_share,
                db_path=self.test_db,
            )
        self.assertEqual(ctx_resolve.exception.status_code, 410)

        # load_active_share_or_raise also fails closed with 410 when owner row is absent despite revoked=0
        with get_db(self.test_db) as conn:
            conn.execute("UPDATE public_shares SET revoked = 0 WHERE token = ?", (created_share["token"],))
        with self.assertRaises(share_router.HTTPException) as ctx_load_orphan:
            share_router.load_active_share_or_raise(created_share["token"], db_path=self.test_db)
        self.assertEqual(ctx_load_orphan.exception.status_code, 410)


if __name__ == "__main__":
    unittest.main()

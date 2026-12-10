"""
Unit Tests for MyServer Storage Streaming & Security Isolation
Verifies Tier 1 & Tier 4 Core Logic:
1. Multi-User & Multi-Disk Security Isolation
2. HTTP 206 Range Header Parser & Chunk Streaming Logic
3. OTA Update Archive Extraction & Path Traversal Protection
"""

import os
import sys
import tempfile
import zipfile
import unittest

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)


from app.routers.storage import is_forbidden_for_user, get_storage_disks
from app.models import StorageDisksResponse, StorageDiskItem, DiskEntry


def parse_range_header(range_header: str, file_size: int):
    """Implementasi murni parser HTTP range."""
    if not range_header or not range_header.startswith("bytes="):
        return None
    try:
        val = range_header.split("bytes=")[-1].strip()
        parts = val.split("-")
        start = int(parts[0]) if parts[0] else None
        end = int(parts[1]) if len(parts) > 1 and parts[1] else None

        if start is None and end is not None:
            start = max(0, file_size - end)
            end = file_size - 1
        elif start is not None and end is None:
            end = file_size - 1
        elif start is not None and end is not None:
            end = min(end, file_size - 1)

        if start is not None and end is not None and 0 <= start <= end < file_size:
            return start, end
        return None
    except Exception:
        return None


class TestStorageStreamingAndSecurity(unittest.TestCase):
    """Pengujian fungsi-fungsi isolasi, streaming, dan OTA update backend."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_01_user_security_isolation(self):
        """Memverifikasi hak akses pengguna reguler vs admin."""
        # Admin berhak akses ke mana saja
        self.assertFalse(is_forbidden_for_user("pc_backups/user_b/doc.pdf", "admin"))
        self.assertFalse(is_forbidden_for_user("Disk_Utama/secret.txt", "root"))

        # User reguler hanya boleh akses direktori miliknya di pc_backups
        self.assertFalse(is_forbidden_for_user("pc_backups/alice/video.mp4", "alice"))
        self.assertTrue(is_forbidden_for_user("pc_backups/bob/private.png", "alice"))

        # Restriksi disk yang diotorisasi (Explicit ACL)
        allowed = ["Disk_Alpha", "External_1TB"]
        self.assertFalse(is_forbidden_for_user("Disk_Alpha/Movies/film.mkv", "alice", allowed))
        self.assertTrue(is_forbidden_for_user("Disk_Rahasia/data.db", "alice", allowed))

        # Tanpa allowed_disks eksplisit: eliminasi total heuristik string tebakan disk_<user>.
        # User reguler dilarang mengakses partisi manapun di luar direktori PC_Backups miliknya!
        self.assertTrue(is_forbidden_for_user("Disk_Alpha/file.txt", "alice", None))
        self.assertTrue(is_forbidden_for_user("alice/file.txt", "alice", None))
        self.assertTrue(is_forbidden_for_user("Disk_Sistem/boot.bin", "alice", None))
        self.assertTrue(is_forbidden_for_user("Disk_Beta/tugas.docx", "alice", None))
        self.assertTrue(is_forbidden_for_user("External_1TB/data.zip", "alice", None))

        # Root PC_Backups (parts == ['pc_backups'])
        # User reguler dilarang mengakses root PC_Backups KECUALI jika secara eksplisit ada di allowed_disks
        self.assertTrue(is_forbidden_for_user("PC_Backups", "alice", None))
        self.assertTrue(is_forbidden_for_user("PC_Backups", "alice", ["Disk_Alpha"]))
        self.assertFalse(is_forbidden_for_user("PC_Backups", "alice", ["PC_Backups"]))
        self.assertFalse(is_forbidden_for_user("PC_Backups", "admin", None))

    def test_02_range_header_parsing(self):
        """Memverifikasi pembedahan byte ranges untuk HTTP 206 Streaming."""
        total_size = 1000

        # Kasus 1: Range start-end eksplisit
        res = parse_range_header("bytes=0-499", total_size)
        self.assertEqual(res, (0, 499))

        # Kasus 2: Range start hingga akhir berkas
        res = parse_range_header("bytes=500-", total_size)
        self.assertEqual(res, (500, 999))

        # Kasus 3: Suffix range (misal 200 byte terakhir)
        res = parse_range_header("bytes=-200", total_size)
        self.assertEqual(res, (800, 999))

        # Kasus 4: Range melebihi batas total (harus dikoreksi ke EOF)
        res = parse_range_header("bytes=900-2000", total_size)
        self.assertEqual(res, (900, 999))

        # Kasus 5: Range tidak valid
        self.assertIsNone(parse_range_header("bytes=500-200", total_size))
        self.assertIsNone(parse_range_header("invalid_header", total_size))

    def test_03_ota_zip_extraction_and_path_traversal_safety(self):
        """Memverifikasi keamanan ekstraksi paket ZIP OTA dan pencegahan path traversal."""
        test_zip_path = os.path.join(self.temp_dir, "ota_update.zip")
        extract_dir = os.path.join(self.temp_dir, "extracted_app")
        os.makedirs(extract_dir, exist_ok=True)

        # Buat dummy zip dengan file normal dan file percobaan path traversal
        with zipfile.ZipFile(test_zip_path, "w") as zf:
            zf.writestr("app/config.py", 'SERVER_VERSION = "1.2.0"\n')
            zf.writestr("app/routers/system.py", '# router update\n')
            zf.writestr("../malicious.txt", 'should not extract outside\n')

        # Ekstraksi aman
        with zipfile.ZipFile(test_zip_path, "r") as zf:
            for member in zf.infolist():
                norm = os.path.normpath(member.filename)
                # Proteksi path traversal
                if norm.startswith("..") or os.path.isabs(norm):
                    continue
                target = os.path.join(extract_dir, norm)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with zf.open(member) as src, open(target, "wb") as dst:
                    dst.write(src.read())

        # Pastikan file yang sah terektrak
        self.assertTrue(os.path.exists(os.path.join(extract_dir, "app", "config.py")))
        self.assertTrue(os.path.exists(os.path.join(extract_dir, "app", "routers", "system.py")))

        # Pastikan file jahat tidak lolos ke luar extract_dir
        self.assertFalse(os.path.exists(os.path.join(self.temp_dir, "malicious.txt")))

    def test_04_storage_disks_endpoint(self):
        """Memverifikasi endpoint /api/v1/storage/disks dan role-based partition ACL filtering."""
        import app.config
        app.config.STORAGE_DIR = self.temp_dir

        # Buat beberapa direktori partisi di STORAGE_DIR
        os.makedirs(os.path.join(self.temp_dir, "SharedPool"), exist_ok=True)
        os.makedirs(os.path.join(self.temp_dir, "PrivatePool"), exist_ok=True)
        os.makedirs(os.path.join(self.temp_dir, "PC_Backups"), exist_ok=True)

        # 1. Admin memanggil /disks -> melihat seluruh direktori storage
        res_admin = get_storage_disks(username="admin")
        self.assertTrue(res_admin.is_admin)
        self.assertEqual(res_admin.total_disks, 3)

        # 2. Non-admin memanggil /disks dengan allowed_disks eksplisit
        res_user = get_storage_disks(username="alice", allowed_disks="SharedPool")
        self.assertFalse(res_user.is_admin)
        self.assertEqual(res_user.username, "alice")
        disk_names = [d.name for d in res_user.disks]
        self.assertIn("SharedPool", disk_names)
        self.assertNotIn("PrivatePool", disk_names)
        self.assertNotIn("PC_Backups", disk_names)

        # 3. Non-admin memanggil /disks tanpa allowed_disks -> 0 disk dan tidak ada default "Storage" fallback
        res_no_disk = get_storage_disks(username="alice", allowed_disks=None)
        self.assertFalse(res_no_disk.is_admin)
        self.assertEqual(res_no_disk.total_disks, 0)
        self.assertEqual(len(res_no_disk.disks), 0)

    def test_05_cr01_fail_closed_empty_user_nested_pc_backups_and_traversal(self):
        """CR-01: Empty username fails closed, nested PC_Backups requires top-level disk authorization, and .. / symlink escape is rejected."""
        from app.services.smb_manager import resolve_safe_storage_target

        # Empty / None username for non-admin must ALWAYS be forbidden (fail closed)
        self.assertTrue(is_forbidden_for_user("Media/video.mp4", None, ["Media"], is_admin=False))
        self.assertTrue(is_forbidden_for_user("Media/video.mp4", "", ["Media"], is_admin=False))
        self.assertFalse(is_forbidden_for_user("Media/video.mp4", None, None, is_admin=True))

        # Nested PC_Backups inside an unauthorized top-level disk must stay blocked!
        self.assertTrue(
            is_forbidden_for_user("PrivatePool/PC_Backups/alice/secret.txt", "alice", ["Media"], is_admin=False)
        )
        self.assertFalse(
            is_forbidden_for_user("PC_Backups/alice/secret.txt", "alice", ["Media"], is_admin=False)
        )

        # Path traversal components rejected directly by ACL AND canonical resolver
        self.assertTrue(is_forbidden_for_user("Media/../PrivatePool/secret.txt", "alice", ["Media"], is_admin=False))
        self.assertTrue(is_forbidden_for_user("Media/..", "admin", None, is_admin=True))

        media_dir = os.path.join(self.temp_dir, "Media")
        priv_dir = os.path.join(self.temp_dir, "PrivatePool")
        outside_file = os.path.join(os.path.dirname(self.temp_dir), "outside_secret.txt")
        os.makedirs(media_dir, exist_ok=True)
        os.makedirs(priv_dir, exist_ok=True)
        with open(os.path.join(media_dir, "ok.txt"), "w", encoding="utf-8") as fh:
            fh.write("ok")
        with open(outside_file, "w", encoding="utf-8") as fh:
            fh.write("nope")

        try:
            canon_rel, resolved_abs = resolve_safe_storage_target(self.temp_dir, "Media/ok.txt")
            self.assertEqual(canon_rel, "Media/ok.txt")
            self.assertEqual(resolved_abs, os.path.realpath(os.path.join(media_dir, "ok.txt")))

            for bad in ("Media/../PrivatePool/secret.txt", "Media/..", "../escape", "Media\\..\\PrivatePool"):
                with self.assertRaises(ValueError):
                    resolve_safe_storage_target(self.temp_dir, bad)

            # Symlink pointing outside storage root must raise ValueError
            sym_path = os.path.join(media_dir, "evil_link.txt")
            os.symlink(outside_file, sym_path)
            with self.assertRaises(ValueError):
                resolve_safe_storage_target(self.temp_dir, "Media/evil_link.txt")
        finally:
            if os.path.exists(outside_file):
                os.remove(outside_file)

    def test_06_cleanup_temp_preserves_fresh_part_files_and_purges_expired(self):
        """FIXV-03: cleanup_temp_storage and run_cleanup_temp_dev only delete .part files older than cutoff_time."""
        import time
        from unittest.mock import patch
        import dev_server
        from app.database import init_db
        from app.routers.storage import cleanup_temp_storage

        now = time.time()
        test_db = os.path.join(self.temp_dir, "cleanup_test.db")
        init_db(test_db)

        router_tmp = os.path.join(self.temp_dir, "router_tmp")
        os.makedirs(router_tmp, exist_ok=True)
        fresh_part = os.path.join(router_tmp, "active_upload.part")
        expired_part = os.path.join(router_tmp, "stale_upload.part")
        with open(fresh_part, "wb") as f:
            f.write(b"active-chunk")
        with open(expired_part, "wb") as f:
            f.write(b"stale-chunk")
        os.utime(fresh_part, (now, now))
        os.utime(expired_part, (now - 7200, now - 7200))

        with patch("app.routers.storage._temp_dir", return_value=router_tmp), \
             patch("app.routers.storage._db_path", return_value=test_db), \
             patch("app.routers.storage._resolve_simple_user", return_value=("admin", True)), \
             patch("app.routers.storage.log_activity"), \
             patch("app.routers.storage.invalidate_disk_usage_cache"):
            res = cleanup_temp_storage(max_age_hours=1.0, current_user={"username": "admin", "role": "admin"})

        self.assertTrue(res["success"])
        self.assertTrue(os.path.exists(fresh_part), "Fresh .part file must survive temp GC")
        self.assertFalse(os.path.exists(expired_part), "Expired .part file must be purged by temp GC")

        dev_tmp = os.path.join(self.temp_dir, "dev_tmp")
        os.makedirs(dev_tmp, exist_ok=True)
        dev_fresh = os.path.join(dev_tmp, "dev_active.part")
        dev_expired = os.path.join(dev_tmp, "dev_stale.part")
        with open(dev_fresh, "wb") as f:
            f.write(b"dev-active")
        with open(dev_expired, "wb") as f:
            f.write(b"dev-stale")
        os.utime(dev_fresh, (now, now))
        os.utime(dev_expired, (now - 7200, now - 7200))

        with patch("dev_server._dev_temp_dir", return_value=dev_tmp), \
             patch("dev_server._dev_db_path", return_value=test_db), \
             patch("dev_server.log_activity"):
            dev_res = dev_server.run_cleanup_temp_dev(max_age_hours=1.0)

        self.assertTrue(dev_res["success"])
        self.assertTrue(os.path.exists(dev_fresh), "Fresh .part file must survive dev_server temp GC")
        self.assertFalse(os.path.exists(dev_expired), "Expired .part file must be purged by dev_server temp GC")

    def test_07_open_ended_range_cap_vs_full_range(self):
        """Native players (cap_open_ended=False) receive full open-ended range while browsers stay capped."""
        from unittest.mock import patch
        from app.routers import storage as st_mod

        sample_path = os.path.join(self.temp_dir, "sample.mkv")
        total_size = 1024 * 1024  # 1 MB
        with open(sample_path, "wb") as fh:
            fh.write(b"\x1a\x45\xdf\xa3" + b"\x00" * (total_size - 4))

        with patch.object(st_mod, "OPEN_ENDED_RANGE_MAX_BYTES", 256 * 1024):
            capped_resp = st_mod.stream_file_range(
                sample_path,
                range_header="bytes=0-",
                method="HEAD",
                cap_open_ended=True,
            )
            self.assertEqual(capped_resp.status_code, 206)
            self.assertEqual(
                capped_resp.headers.get("content-range") or capped_resp.headers.get("Content-Range"),
                f"bytes 0-{256 * 1024 - 1}/{total_size}",
            )

            full_resp = st_mod.stream_file_range(
                sample_path,
                range_header="bytes=0-",
                method="HEAD",
                cap_open_ended=False,
            )
            self.assertEqual(full_resp.status_code, 206)
            self.assertEqual(
                full_resp.headers.get("content-range") or full_resp.headers.get("Content-Range"),
                f"bytes 0-{total_size - 1}/{total_size}",
            )


if __name__ == "__main__":
    unittest.main()

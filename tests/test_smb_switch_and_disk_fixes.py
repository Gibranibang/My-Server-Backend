import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.services import smb_manager
from tests.test_system_ota import _make_stub_system_module, _restore_modules


class TestSmbSwitchAndDiskFixes(unittest.TestCase):
    def test_aggregate_storage_usage_excludes_fuse_and_deduplicates_st_dev(self):
        system_router, orig_mods = _make_stub_system_module()
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                local_dir = os.path.join(tmpdir, "Disk_Lokal")
                dup_dir = os.path.join(tmpdir, "Disk_Lokal_Bind")
                gdrive_dir = os.path.join(tmpdir, "Gdrive_01")
                os.makedirs(local_dir, exist_ok=True)
                os.makedirs(dup_dir, exist_ok=True)
                os.makedirs(gdrive_dir, exist_ok=True)

                real_root = os.path.realpath(tmpdir)
                real_local = os.path.realpath(local_dir)
                real_dup = os.path.realpath(dup_dir)
                real_gdrive = os.path.realpath(gdrive_dir)

                stat_map = {
                    tmpdir: SimpleNamespace(st_dev=100),
                    local_dir: SimpleNamespace(st_dev=101),
                    dup_dir: SimpleNamespace(st_dev=101),
                    gdrive_dir: SimpleNamespace(st_dev=202),
                }
                usage_map = {
                    tmpdir: (50 * 1024**3, 10 * 1024**3, 40 * 1024**3),
                    local_dir: (500 * 1024**3, 200 * 1024**3, 300 * 1024**3),
                    dup_dir: (500 * 1024**3, 200 * 1024**3, 300 * 1024**3),
                    gdrive_dir: (100 * 1024**4, 1 * 1024**3, 100 * 1024**4 - 1 * 1024**3),
                }

                def fake_stat(p):
                    return stat_map.get(p, SimpleNamespace(st_dev=999))

                def fake_is_remote(p):
                    return os.path.realpath(p) == real_gdrive

                def fake_usage(p):
                    if os.path.realpath(p) == real_local:
                        return usage_map[local_dir]
                    if os.path.realpath(p) == real_dup:
                        return usage_map[dup_dir]
                    if os.path.realpath(p) == real_gdrive:
                        return usage_map[gdrive_dir]
                    if os.path.realpath(p) == real_root:
                        return usage_map[tmpdir]
                    return (0, 0, 0)

                with (
                    patch.object(system_router, "STORAGE_DIR", tmpdir),
                    patch.object(system_router.os, "stat", side_effect=fake_stat),
                    patch.object(system_router, "is_fuse_or_remote_mount", side_effect=fake_is_remote),
                    patch.object(system_router, "_get_cached_disk_usage", side_effect=fake_usage),
                ):
                    tot, used, free = system_router._aggregate_storage_usage()

                expected_tot = 550 * 1024**3
                expected_used = 210 * 1024**3
                expected_free = 340 * 1024**3
                self.assertEqual((tot, used, free), (expected_tot, expected_used, expected_free))
        finally:
            _restore_modules(orig_mods)

    def test_generate_smb_conf_emits_no_dns_stall_and_dfree_cache(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            storage_dir = os.path.join(tmpdir, "storage")
            data_dir = os.path.join(tmpdir, "data")
            db_path = os.path.join(data_dir, "backup.db")
            os.makedirs(storage_dir, exist_ok=True)
            os.makedirs(os.path.join(storage_dir, "STIMI"), exist_ok=True)
            os.makedirs(data_dir, exist_ok=True)

            with (
                patch.object(smb_manager, "_get_storage_dir", return_value=storage_dir),
                patch.object(smb_manager, "_get_db_path", return_value=db_path),
                patch.object(smb_manager, "ensure_samba_dirs", return_value={
                    "root": os.path.join(data_dir, "samba"),
                    "conf": os.path.join(data_dir, "samba", "smb.conf"),
                    "passdb": os.path.join(data_dir, "samba", "private"),
                    "private": os.path.join(data_dir, "samba", "private"),
                    "lock": os.path.join(data_dir, "samba", "lock"),
                    "state": os.path.join(data_dir, "samba", "state"),
                    "cache": os.path.join(data_dir, "samba", "cache"),
                    "run": os.path.join(data_dir, "samba", "run"),
                    "ncalrpc": os.path.join(data_dir, "samba", "ncalrpc"),
                }),
                patch.object(smb_manager, "list_all_users", return_value=[]),
                patch.object(smb_manager, "_mirror_system_smb_conf", return_value=True),
            ):
                conf_path = smb_manager.generate_smb_conf(storage_dir=storage_dir, db_path=db_path)

            content = Path(conf_path).read_text(encoding="utf-8")
            self.assertIn("deadtime = 0", content)
            self.assertIn("dns proxy = no", content)
            self.assertIn("hostname lookups = no", content)
            self.assertIn("dfree cache time = 60", content)
            self.assertIn("kernel change notify = no", content)
            self.assertIn("getwd cache = yes", content)
            self.assertIn("ea support = no", content)
            self.assertIn("store dos attributes = no", content)
            self.assertIn("dfree command = ", content)

            dfree_script = Path(data_dir) / "samba" / "dfree_safe.py"
            self.assertTrue(dfree_script.is_file())
            self.assertTrue(os.access(dfree_script, os.X_OK))
            proc = subprocess.run([sys.executable, str(dfree_script), storage_dir], capture_output=True, text=True, timeout=5)
            self.assertEqual(proc.returncode, 0)
            parts = (proc.stdout or "").strip().split()
            self.assertEqual(len(parts), 2)
            self.assertGreater(int(parts[0]), 0)

    def test_fuse3_and_rclone_mount_detection(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            gdrive_dir = os.path.join(tmpdir, "Gdrive_01")
            local_dir = os.path.join(tmpdir, "STIMI")
            os.makedirs(gdrive_dir, exist_ok=True)
            os.makedirs(local_dir, exist_ok=True)
            mounts_file = os.path.join(tmpdir, "mounts")
            with open(mounts_file, "w", encoding="utf-8") as fh:
                fh.write(
                    f"/dev/sda1 / ext4 rw 0 0\n"
                    f"rclone:gdrive {os.path.realpath(gdrive_dir)} fuse3.rclone rw 0 0\n"
                    f"/dev/sdb1 {os.path.realpath(local_dir)} ext4 rw 0 0\n"
                )
            self.assertTrue(smb_manager.is_fuse_or_remote_mount(gdrive_dir, proc_mounts_path=mounts_file))
            self.assertFalse(smb_manager.is_fuse_or_remote_mount(local_dir, proc_mounts_path=mounts_file))


if __name__ == "__main__":
    unittest.main()

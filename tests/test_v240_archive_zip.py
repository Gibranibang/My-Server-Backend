import os
import shutil
import tempfile
import time
import unittest
import zipfile

from app import config as app_config
from app import database as app_db
from app.models import ArchiveCompressRequest, ArchiveExtractRequest
from app.routers import storage as storage_router


BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class TestV240ArchiveZip(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="myserver_v240_zip_")
        self.storage_dir = os.path.join(self.temp_dir, "storage")
        self.data_dir = os.path.join(self.temp_dir, "data")
        self.db_path = os.path.join(self.data_dir, "myserver.db")
        os.makedirs(os.path.join(self.storage_dir, "DiskA", "Docs"), exist_ok=True)
        os.makedirs(os.path.join(self.storage_dir, "DiskB", "Private"), exist_ok=True)
        os.makedirs(self.data_dir, exist_ok=True)

        self._orig_db = app_db.DB_PATH
        self._orig_stor_dir = storage_router.STORAGE_DIR
        self._orig_stor_data = storage_router.DATA_DIR
        self._orig_stor_db = storage_router.DB_PATH

        app_config.DATA_DIR = self.data_dir
        app_config.STORAGE_DIR = self.storage_dir
        app_config.DB_PATH = self.db_path
        app_db.DB_PATH = self.db_path
        storage_router.STORAGE_DIR = self.storage_dir
        storage_router.DATA_DIR = self.data_dir
        storage_router.DB_PATH = self.db_path
        app_db.init_db(self.db_path)

        self.admin_rec = app_db.create_or_update_user("admin", "AdminPass!240", "admin", [], db_path=self.db_path)
        self.alice_rec = app_db.create_or_update_user("alice", "AlicePass!240", "user", ["DiskA"], db_path=self.db_path)
        self.admin_user = {"sub": "admin", "username": "admin", "role": "admin", "allowed_disks": [], "user_id": self.admin_rec["id"]}
        self.alice_user = {"sub": "alice", "username": "alice", "role": "user", "allowed_disks": ["DiskA"], "user_id": self.alice_rec["id"]}

    def tearDown(self):
        app_db.DB_PATH = self._orig_db
        storage_router.STORAGE_DIR = self._orig_stor_dir
        storage_router.DATA_DIR = self._orig_stor_data
        storage_router.DB_PATH = self._orig_stor_db
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _wait_job(self, job_id, user, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            snap = storage_router.get_archive_job_endpoint(job_id, current_user=user)
            if snap["status"] in ("done", "error"):
                return snap
            time.sleep(0.05)
        self.fail(f"Archive job {job_id} timed out")

    def test_01_extract_folder_and_here_modes_plus_collision_rename(self):
        zip_path = os.path.join(self.storage_dir, "DiskA", "Docs", "bundle.zip")
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("hello.txt", "hello world")
            zf.writestr("sub/nested.txt", "nested data")

        # Extract to folder
        j1 = storage_router.extract_zip_archive_endpoint(
            ArchiveExtractRequest(path="DiskA/Docs/bundle.zip", mode="folder"),
            current_user=self.alice_user,
        )
        res1 = self._wait_job(j1["job_id"], self.alice_user)
        self.assertEqual(res1["status"], "done", res1)
        self.assertEqual(res1["progress"], 100)
        self.assertTrue(os.path.isfile(os.path.join(self.storage_dir, "DiskA", "Docs", "bundle", "hello.txt")))
        self.assertTrue(os.path.isfile(os.path.join(self.storage_dir, "DiskA", "Docs", "bundle", "sub", "nested.txt")))

        # Second extract to folder should auto-rename to bundle (1)
        j2 = storage_router.extract_zip_archive_endpoint(
            ArchiveExtractRequest(path="DiskA/Docs/bundle.zip", mode="folder"),
            current_user=self.alice_user,
        )
        res2 = self._wait_job(j2["job_id"], self.alice_user)
        self.assertEqual(res2["status"], "done", res2)
        self.assertTrue(os.path.isdir(os.path.join(self.storage_dir, "DiskA", "Docs", "bundle (1)")))

        # Extract here
        j3 = storage_router.extract_zip_archive_endpoint(
            ArchiveExtractRequest(path="DiskA/Docs/bundle.zip", mode="here"),
            current_user=self.alice_user,
        )
        res3 = self._wait_job(j3["job_id"], self.alice_user)
        self.assertEqual(res3["status"], "done", res3)
        self.assertTrue(os.path.isfile(os.path.join(self.storage_dir, "DiskA", "Docs", "hello.txt")))

    def test_02_anti_zip_slip_rejected(self):
        evil_zip = os.path.join(self.storage_dir, "DiskA", "Docs", "evil.zip")
        with zipfile.ZipFile(evil_zip, "w") as zf:
            zf.writestr("../../pwned.txt", "bad")

        job = storage_router.extract_zip_archive_endpoint(
            ArchiveExtractRequest(path="DiskA/Docs/evil.zip", mode="folder"),
            current_user=self.alice_user,
        )
        res = self._wait_job(job["job_id"], self.alice_user)
        self.assertEqual(res["status"], "error")
        self.assertFalse(os.path.exists(os.path.join(self.storage_dir, "pwned.txt")))

    def test_03_compress_file_and_folder_to_zip_plus_acl(self):
        f1 = os.path.join(self.storage_dir, "DiskA", "Docs", "note.txt")
        sub_dir = os.path.join(self.storage_dir, "DiskA", "Docs", "Project")
        os.makedirs(sub_dir, exist_ok=True)
        with open(f1, "w", encoding="utf-8") as f:
            f.write("notes")
        with open(os.path.join(sub_dir, "a.txt"), "w", encoding="utf-8") as f:
            f.write("alpha")

        j_comp = storage_router.compress_to_zip_endpoint(
            ArchiveCompressRequest(paths=["DiskA/Docs/Project"]),
            current_user=self.alice_user,
        )
        res = self._wait_job(j_comp["job_id"], self.alice_user)
        self.assertEqual(res["status"], "done", res)
        out_zip = os.path.join(self.storage_dir, res["target_path"])
        self.assertTrue(os.path.isfile(out_zip))
        with zipfile.ZipFile(out_zip, "r") as zf:
            self.assertIn("Project/a.txt", zf.namelist())

        # ACL check: alice cannot compress from DiskB
        secret_f = os.path.join(self.storage_dir, "DiskB", "Private", "sec.txt")
        with open(secret_f, "w", encoding="utf-8") as f:
            f.write("secret")
        with self.assertRaises(storage_router.HTTPException) as ctx:
            storage_router.compress_to_zip_endpoint(
                ArchiveCompressRequest(paths=["DiskB/Private/sec.txt"]),
                current_user=self.alice_user,
            )
        self.assertEqual(ctx.exception.status_code, 403)

    def test_04_explorer_html_v240_archive_ui_contracts(self):
        html_path = os.path.join(BACKEND_ROOT, "app", "templates", "explorer.html")
        with open(html_path, "r", encoding="utf-8") as f:
            html_src = f.read()
        for tok in (
            'id="archiveExtractModal"',
            "openArchiveExtractModal",
            "triggerCompressToZip",
            "/api/v1/storage/archive/extract",
            "/api/v1/storage/archive/compress",
            "/api/v1/storage/archive/jobs",
        ):
            self.assertIn(tok, html_src, f"Missing v2.4.0 archive UI token: {tok}")


if __name__ == "__main__":
    unittest.main()

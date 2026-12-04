import os
import shutil
import tempfile
import unittest

from app import config as app_config
from app import database as app_db
from app.routers import storage as storage_router
from app.routers.storage import CopyMoveRequest


BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class TestV241FileManagerActions(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="myserver_v241_fm_")
        self.storage_dir = os.path.join(self.temp_dir, "storage")
        self.data_dir = os.path.join(self.temp_dir, "data")
        self.db_path = os.path.join(self.data_dir, "myserver.db")
        os.makedirs(os.path.join(self.storage_dir, "DiskA", "Src"), exist_ok=True)
        os.makedirs(os.path.join(self.storage_dir, "DiskA", "Dst"), exist_ok=True)
        os.makedirs(os.path.join(self.storage_dir, "DiskB", "Secret"), exist_ok=True)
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

        self.alice_rec = app_db.create_or_update_user("alice", "AlicePass!241", "user", ["DiskA"], db_path=self.db_path)
        self.alice_user = {"sub": "alice", "username": "alice", "role": "user", "allowed_disks": ["DiskA"], "user_id": self.alice_rec["id"]}

    def tearDown(self):
        app_db.DB_PATH = self._orig_db
        storage_router.STORAGE_DIR = self._orig_stor_dir
        storage_router.DATA_DIR = self._orig_stor_data
        storage_router.DB_PATH = self._orig_stor_db
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_01_copy_and_move_with_acl_and_conflict_rename(self):
        src_file = os.path.join(self.storage_dir, "DiskA", "Src", "doc.txt")
        with open(src_file, "w", encoding="utf-8") as f:
            f.write("hello v241")

        # Copy to Dst
        res_copy = storage_router.copy_files_or_folders(
            CopyMoveRequest(src_paths=["DiskA/Src/doc.txt"], dest_dir="DiskA/Dst", conflict_mode="rename"),
            current_user=self.alice_user,
        )
        self.assertTrue(res_copy.get("success", True))
        self.assertTrue(os.path.isfile(os.path.join(self.storage_dir, "DiskA", "Dst", "doc.txt")))
        self.assertTrue(os.path.isfile(src_file))

        # Move to Dst (conflict auto-renames)
        res_move = storage_router.move_files_or_folders(
            CopyMoveRequest(src_paths=["DiskA/Src/doc.txt"], dest_dir="DiskA/Dst", conflict_mode="rename"),
            current_user=self.alice_user,
        )
        self.assertTrue(res_move.get("success", True))
        self.assertFalse(os.path.exists(src_file))

        # ACL check: alice cannot copy into DiskB
        with self.assertRaises(storage_router.HTTPException) as ctx:
            storage_router.copy_files_or_folders(
                CopyMoveRequest(src_paths=["DiskA/Dst/doc.txt"], dest_dir="DiskB/Secret", conflict_mode="rename"),
                current_user=self.alice_user,
            )
        self.assertEqual(ctx.exception.status_code, 403)

    def test_02_explorer_html_v241_file_manager_ui_contracts(self):
        html_path = os.path.join(BACKEND_ROOT, "app", "templates", "explorer.html")
        with open(html_path, "r", encoding="utf-8") as f:
            html_src = f.read()
        for tok in (
            'id="btnExplorerSelectMode"',
            'id="explorerSelectBar"',
            'id="explorerClipboardBar"',
            'id="explorerActionSubbar"',
            'id="homeActionSubbar"',
            'id="adminActionSubbar"',
            "selectAllExplorerItems",
            "copyExplorerItems",
            "cutExplorerItems",
            "pasteExplorerClipboard",
            "duplicateExplorerItem",
            "deleteSelectedExplorerItems",
            "downloadSelectedExplorerItems",
            "compressSelectedExplorerItems",
        ):
            self.assertIn(tok, html_src, f"Missing v2.4.1 File Manager UI token: {tok}")


if __name__ == "__main__":
    unittest.main()

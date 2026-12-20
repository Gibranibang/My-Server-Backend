import importlib.util
import json
import os
import sys
import tempfile
import types
import unittest

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)


def _load_storage_module(storage_dir: str, data_dir: str):
    """Load app.routers.storage with lightweight stubs when fastapi is absent."""
    os.environ["MYSERVER_STORAGE_DIR"] = storage_dir
    os.environ["MYSERVER_DATA_DIR"] = data_dir
    os.environ["STORAGE_DIR"] = storage_dir
    os.environ["DATA_DIR"] = data_dir

    if "fastapi" not in sys.modules:
        class _HTTPException(Exception):
            def __init__(self, status_code=400, detail=""):
                super().__init__(detail)
                self.status_code = status_code
                self.detail = detail

        class _Router:
            def __init__(self, *a, **kw):
                pass
            def _dec(self, *a, **kw):
                return lambda fn: fn
            get = post = put = delete = patch = _dec

        fastapi_mod = types.ModuleType("fastapi")
        fastapi_mod.APIRouter = _Router
        fastapi_mod.Body = lambda default=None, **kw: default
        fastapi_mod.Depends = lambda fn=None: None
        fastapi_mod.File = lambda default=None, **kw: default
        fastapi_mod.Form = lambda default=None, **kw: default
        fastapi_mod.HTTPException = _HTTPException
        fastapi_mod.Query = lambda default=None, **kw: default
        fastapi_mod.Request = object
        fastapi_mod.UploadFile = object
        sys.modules["fastapi"] = fastapi_mod

        resp_mod = types.ModuleType("fastapi.responses")
        resp_mod.FileResponse = dict
        resp_mod.JSONResponse = dict
        resp_mod.StreamingResponse = dict
        resp_mod.HTMLResponse = dict
        sys.modules["fastapi.responses"] = resp_mod

    if "pydantic" not in sys.modules:
        pyd = types.ModuleType("pydantic")
        class _BaseModel:
            def __init__(self, **kw):
                for k, v in kw.items():
                    setattr(self, k, v)
        pyd.BaseModel = _BaseModel
        pyd.Field = lambda default=None, **kw: default
        sys.modules["pydantic"] = pyd

    # Always reload storage module pointed at temp storage
    published = []
    auth_stub = types.ModuleType("app.auth")
    auth_stub.get_current_user = lambda: {"username": "alice", "is_admin": True, "uid": 1}
    auth_stub.verify_active_jwt_user = lambda u, **kw: u
    auth_stub.create_stream_token = lambda *a, **kw: "stream_tok"
    auth_stub.publish_realtime_event = lambda ev, payload, **kw: (published.append((ev, payload, kw)) or 1)
    sys.modules["app.auth"] = auth_stub

    cfg_stub = types.ModuleType("app.config")
    cfg_stub.STORAGE_DIR = storage_dir
    cfg_stub.DATA_DIR = data_dir
    cfg_stub.DB_PATH = os.path.join(data_dir, "test.db")
    cfg_stub.SERVER_VERSION = "3.0.18"
    sys.modules["app.config"] = cfg_stub

    db_stub = types.ModuleType("app.database")
    for fn_name in (
        "log_activity", "get_user_by_username", "remove_internal_upload_records",
        "delete_internal_shares_under_path", "remove_media_metadata_and_favorites",
        "get_internal_upload_owner", "list_internal_owned_paths_in_dir",
        "is_internal_dir_fully_owned_by_user", "get_effective_share_grants",
    ):
        setattr(db_stub, fn_name, lambda *a, **kw: None)
    sys.modules["app.database"] = db_stub

    # Extract only the helper + Delete/Trash/Open functions using real module load fallback
    spec = importlib.util.spec_from_file_location("test_storage_mod", os.path.join(ROOT_DIR, "app", "routers", "storage.py"))
    return spec, published


class TestTrashAndRelaySourceInvariants(unittest.TestCase):
    def setUp(self):
        self.src_path = os.path.join(ROOT_DIR, "app", "routers", "storage.py")
        with open(self.src_path, "r", encoding="utf-8") as fh:
            self.src = fh.read()
        self.tmp = tempfile.TemporaryDirectory()
        self.storage_dir = os.path.join(self.tmp.name, "storage")
        os.makedirs(self.storage_dir, exist_ok=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_trash_meta_and_endpoints_defined(self):
        for needle in (
            "class TrashRestoreRequest(BaseModel):",
            "permanent: Optional[bool] = False",
            '@router.post("/trash/restore")',
            '@router.post("/trash/empty")',
            '".trash_meta.json"',
            "shutil.move(target_path, dest_path)",
            "raw_relay_id = str(getattr(req, \"relay_id\", None) or \"\").strip()",
            "is_folder_archive",
        ):
            self.assertIn(needle, self.src, f"Missing expected Trash/Relay implementation: {needle}")

    def test_trash_soft_delete_meta_roundtrip(self):
        # Execute just the trash helper functions in isolated namespace to verify behavior
        import json as _json, threading as _threading, uuid as _uuid, time as _time, shutil as _shutil
        ns = {
            "os": os, "json": _json, "threading": _threading, "uuid": _uuid,
            "time": _time, "shutil": _shutil, "Dict": dict, "Tuple": tuple, "Any": object,
        }
        start = self.src.index("_TRASH_META_LOCK = threading.Lock()")
        end = self.src.index('@router.post("/delete")')
        exec(self.src[start:end], ns)

        trash_dir, meta_path = ns["_trash_dir_and_meta"](self.storage_dir)
        os.makedirs(trash_dir, exist_ok=True)
        ns["_save_trash_meta"](self.storage_dir, {"abc__doc.txt": {"original_path": "DiskA/doc.txt", "original_name": "doc.txt"}})
        loaded = ns["_load_trash_meta"](self.storage_dir)
        self.assertEqual(loaded["abc__doc.txt"]["original_path"], "DiskA/doc.txt")
        self.assertTrue(os.path.isfile(meta_path))

        # Unique collision resolver
        f1 = os.path.join(trash_dir, "doc.txt")
        with open(f1, "wb") as fh:
            fh.write(b"1")
        cand = ns["_unique_dest_path"](trash_dir, "doc.txt")
        self.assertTrue(cand.endswith("doc (1).txt"))

    def test_trash_acl_allows_admin_and_user_trash_access(self):
        from app.services.smb_manager import is_storage_path_forbidden
        # Admin with restricted allowed_disks MUST still see .trash
        self.assertFalse(is_storage_path_forbidden(".trash", "admin1", ["DiskA"], is_admin=True))
        self.assertFalse(is_storage_path_forbidden(".trash/abc__doc.txt", "admin1", ["DiskA"], is_admin=True))
        # Standard user MUST be allowed to enter .trash (per-item ownership filtered in browse_files_and_folders)
        self.assertFalse(is_storage_path_forbidden(".trash", "alice", ["DiskA"], is_admin=False))
        self.assertFalse(is_storage_path_forbidden(".trash/abc__doc.txt", "alice", ["DiskA"], is_admin=False))
        # Private paths remain blocked
        self.assertTrue(is_storage_path_forbidden("DiskB/secret.txt", "alice", ["DiskA"], is_admin=False))


if __name__ == "__main__":
    unittest.main()

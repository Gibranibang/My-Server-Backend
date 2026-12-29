import asyncio
import importlib
import json
import os
import re
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_ROOT not in sys.path:
    sys.path.insert(0, BACKEND_ROOT)


def _make_fastapi_pydantic_stubs():
    fastapi_mod = types.ModuleType("fastapi")
    responses_mod = types.ModuleType("fastapi.responses")
    pydantic_mod = types.ModuleType("pydantic")

    class _DependsMarker:
        def __init__(self, dependency=None):
            self.dependency = dependency

    class _FakeRouter:
        def __init__(self, prefix="", tags=None, dependencies=None):
            self.prefix = prefix
            self.tags = tags
            self.routes = []

        def _reg(self, method, path):
            def _dec(fn):
                self.routes.append((method, f"{self.prefix}{path}", fn))
                return fn
            return _dec

        def get(self, path, **kw): return self._reg("GET", path)
        def post(self, path, **kw): return self._reg("POST", path)
        def put(self, path, **kw): return self._reg("PUT", path)
        def patch(self, path, **kw): return self._reg("PATCH", path)
        def delete(self, path, **kw): return self._reg("DELETE", path)
        def head(self, path, **kw): return self._reg("HEAD", path)
        def api_route(self, path, methods=None, **kw): return self._reg(",".join(methods or ["GET"]), path)

    class _FakeHTTPException(Exception):
        def __init__(self, status_code=400, detail=""):
            super().__init__(detail)
            self.status_code = status_code
            self.detail = detail

    class _FakeStatus:
        HTTP_400_BAD_REQUEST = 400
        HTTP_401_UNAUTHORIZED = 401
        HTTP_403_FORBIDDEN = 403
        HTTP_404_NOT_FOUND = 404
        HTTP_409_CONFLICT = 409
        HTTP_413_REQUEST_ENTITY_TOO_LARGE = 413
        HTTP_429_TOO_MANY_REQUESTS = 429
        HTTP_503_SERVICE_UNAVAILABLE = 503
        HTTP_507_INSUFFICIENT_STORAGE = 507

    class _FakeResponse:
        def __init__(self, content=None, status_code=200, headers=None, media_type=None, path=None):
            self.content = content
            self.status_code = status_code
            self.headers = dict(headers or {})
            self.media_type = media_type
            self.path = path

    class _FakeBaseModel:
        def __init__(self, **kw):
            for k, v in kw.items():
                setattr(self, k, v)

    fastapi_mod.APIRouter = _FakeRouter
    fastapi_mod.Body = lambda default=None, **kw: default
    fastapi_mod.Depends = lambda fn=None: _DependsMarker(fn)
    fastapi_mod.File = lambda default=None, **kw: default
    fastapi_mod.Form = lambda default=None, **kw: default
    fastapi_mod.Header = lambda default=None, **kw: default
    fastapi_mod.HTTPException = _FakeHTTPException
    fastapi_mod.Query = lambda default=None, **kw: default
    fastapi_mod.Request = object
    fastapi_mod.Response = _FakeResponse
    fastapi_mod.UploadFile = object
    fastapi_mod.status = _FakeStatus
    responses_mod.FileResponse = _FakeResponse
    responses_mod.HTMLResponse = _FakeResponse
    responses_mod.JSONResponse = _FakeResponse
    responses_mod.Response = _FakeResponse
    responses_mod.StreamingResponse = _FakeResponse

    pydantic_mod.BaseModel = _FakeBaseModel
    pydantic_mod.Field = lambda default=None, **kw: default
    return fastapi_mod, responses_mod, pydantic_mod


def _load_fresh(module_name, extra_stubs):
    parent_name, _, attr_name = module_name.rpartition(".")
    parent_mod = sys.modules.get(parent_name) if parent_name else None
    had_attr = hasattr(parent_mod, attr_name) if parent_mod is not None else False
    saved_attr = getattr(parent_mod, attr_name, None) if had_attr else None
    saved = sys.modules.pop(module_name, None)
    with patch.dict(sys.modules, extra_stubs):
        mod = importlib.import_module(module_name)
    if saved is not None:
        sys.modules[module_name] = saved
    else:
        sys.modules.pop(module_name, None)
    if parent_mod is not None:
        if had_attr:
            setattr(parent_mod, attr_name, saved_attr)
        elif hasattr(parent_mod, attr_name):
            delattr(parent_mod, attr_name)
    return mod


class _FakeUploadFile:
    def __init__(self, filename, data: bytes):
        self.filename = filename
        self._data = data
        self._pos = 0

    async def read(self, n=-1):
        if self._pos >= len(self._data):
            return b""
        if n is None or n < 0:
            chunk = self._data[self._pos:]
            self._pos = len(self._data)
            return chunk
        chunk = self._data[self._pos:self._pos + n]
        self._pos += len(chunk)
        return chunk


class TestPhase2StorageDbDevicesFixes(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmp.name, "test.db")
        self.storage_dir = os.path.join(self._tmp.name, "storage")
        self.temp_dir = os.path.join(self._tmp.name, "temp")
        os.makedirs(self.storage_dir, exist_ok=True)
        os.makedirs(self.temp_dir, exist_ok=True)
        for disk in ("DiskA", "DiskB", "Media", "Private"):
            os.makedirs(os.path.join(self.storage_dir, disk), exist_ok=True)

        self.db_mod = importlib.import_module("app.database")
        self.cfg_mod = importlib.import_module("app.config")
        self.auth_mod = importlib.import_module("app.auth")
        self.smb_mod = importlib.import_module("app.services.smb_manager")
        self.dash_mod = importlib.import_module("app.services.dashboard_service")

        self._orig_db = self.db_mod.DB_PATH
        self._orig_cfg_db = self.cfg_mod.DB_PATH
        self._orig_cfg_storage = self.cfg_mod.STORAGE_DIR
        self._orig_cfg_data = self.cfg_mod.DATA_DIR
        self._orig_cfg_temp = self.cfg_mod.TEMP_DIR
        self._orig_cfg_max_up = getattr(self.cfg_mod, "MAX_UPLOAD_SIZE_BYTES", 4096 * 1024 * 1024)

        self.db_mod.DB_PATH = self.db_path
        self.cfg_mod.DB_PATH = self.db_path
        self.cfg_mod.STORAGE_DIR = self.storage_dir
        self.cfg_mod.DATA_DIR = self._tmp.name
        self.cfg_mod.TEMP_DIR = self.temp_dir

        self.db_mod.init_db(self.db_path)
        self.admin = self.db_mod.create_or_update_user(
            "alice_admin", "StrongPass1!", role="admin", allowed_disks=[], db_path=self.db_path
        )
        self.limited_admin = self.db_mod.create_or_update_user(
            "ops_limited", "StrongPass2!", role="admin", allowed_disks=["Media"], db_path=self.db_path
        )
        self.bob = self.db_mod.create_or_update_user(
            "bob_user", "StrongPass3!", role="user", allowed_disks=["DiskA"], db_path=self.db_path
        )
        self.carol = self.db_mod.create_or_update_user(
            "carol_user", "StrongPass4!", role="user", allowed_disks=["DiskB"], db_path=self.db_path
        )

    def tearDown(self):
        self.db_mod.DB_PATH = self._orig_db
        self.cfg_mod.DB_PATH = self._orig_cfg_db
        self.cfg_mod.STORAGE_DIR = self._orig_cfg_storage
        self.cfg_mod.DATA_DIR = self._orig_cfg_data
        self.cfg_mod.TEMP_DIR = self._orig_cfg_temp
        self.cfg_mod.MAX_UPLOAD_SIZE_BYTES = self._orig_cfg_max_up
        self._tmp.cleanup()

    def _jwt_payload(self, user_rec):
        tok = self.auth_mod.create_access_token(
            user_rec["username"], int(user_rec["id"]), role=user_rec["role"], token_version=int(user_rec.get("token_version") or 1)
        )
        return self.auth_mod.get_control_plane_user(authorization=f"Bearer {tok}", token=None)

    def _load_storage(self):
        fastapi_mod, responses_mod, pydantic_mod = _make_fastapi_pydantic_stubs()
        mod = _load_fresh(
            "app.routers.storage",
            {"fastapi": fastapi_mod, "fastapi.responses": responses_mod, "pydantic": pydantic_mod},
        )
        mod._storage_dir = lambda: self.storage_dir
        mod._db_path = lambda: self.db_path
        mod._temp_dir = lambda: self.temp_dir
        mod._data_dir = lambda: self._tmp.name
        return mod, fastapi_mod.HTTPException

    def test_trash_isolation_for_non_admin(self):
        storage_mod, http_exc = self._load_storage()
        admin_jwt = self._jwt_payload(self.admin)
        bob_jwt = self._jwt_payload(self.bob)

        trash_dir = os.path.join(self.storage_dir, ".trash")
        os.makedirs(os.path.join(trash_dir, "adm1__secretdir"), exist_ok=True)
        with open(os.path.join(trash_dir, "adm1__secretdir", "inside.txt"), "wb") as f:
            f.write(b"admin secret")
        with open(os.path.join(trash_dir, "adm1__secret.txt"), "wb") as f:
            f.write(b"admin file")
        with open(os.path.join(trash_dir, "bob1__mine.txt"), "wb") as f:
            f.write(b"bob file")
        with open(os.path.join(trash_dir, "bob2__badrestore.txt"), "wb") as f:
            f.write(b"bob moved")
        storage_mod._save_trash_meta(
            self.storage_dir,
            {
                "adm1__secretdir": {"original_path": "DiskA/secretdir", "original_name": "secretdir", "deleted_by": "alice_admin", "is_dir": True},
                "adm1__secret.txt": {"original_path": "DiskA/secret.txt", "original_name": "secret.txt", "deleted_by": "alice_admin", "is_dir": False},
                "bob1__mine.txt": {"original_path": "DiskA/mine.txt", "original_name": "mine.txt", "deleted_by": "bob_user", "is_dir": False},
                "bob2__badrestore.txt": {"original_path": "DiskB/stolen.txt", "original_name": "stolen.txt", "deleted_by": "bob_user", "is_dir": False},
            },
        )

        # Bob cannot browse admin trash folder or read/download/delete admin trash item
        with self.assertRaises(http_exc) as ctx:
            storage_mod.browse_files_and_folders(path=".trash/adm1__secretdir", current_user=bob_jwt)
        self.assertEqual(ctx.exception.status_code, 403)
        with self.assertRaises(http_exc) as ctx:
            storage_mod.browse_storage(path=".trash/adm1__secretdir", current_user=bob_jwt)
        self.assertEqual(ctx.exception.status_code, 403)
        with self.assertRaises(http_exc) as ctx:
            storage_mod.download_file(path=".trash/adm1__secret.txt", current_user=bob_jwt)
        self.assertEqual(ctx.exception.status_code, 403)
        with self.assertRaises(http_exc) as ctx:
            storage_mod.stream_media(request=None, path=".trash/adm1__secret.txt", current_user=bob_jwt)
        self.assertEqual(ctx.exception.status_code, 403)
        with self.assertRaises(http_exc) as ctx:
            storage_mod.delete_file_or_folder(
                types.SimpleNamespace(path=".trash/adm1__secret.txt", paths=None, username=None, permanent=True, job_id=None),
                current_user=bob_jwt,
            )
        self.assertEqual(ctx.exception.status_code, 403)

        # Bob browse .trash only lists bob's own entries (even though admin item original_path is DiskA/...)
        listed = storage_mod.browse_files_and_folders(path=".trash", current_user=bob_jwt)
        names = {it["name"] for it in listed["items"]}
        self.assertEqual(names, {"bob1__mine.txt", "bob2__badrestore.txt"})

        # Bob cannot upload, mkdir, touch, rename, or share into .trash or overwrite .trash_meta.json
        with self.assertRaises(http_exc) as ctx:
            asyncio.run(storage_mod.upload_direct_file(
                file=_FakeUploadFile("evil.txt", b"x"),
                path=".trash",
                path_param=None,
                filename="evil.txt",
                filename_form=None,
                username=None,
                allowed_disks=None,
                current_user=bob_jwt,
            ))
        self.assertEqual(ctx.exception.status_code, 403)
        with self.assertRaises(http_exc) as ctx:
            asyncio.run(storage_mod.upload_direct_file(
                file=_FakeUploadFile(".trash_meta.json", b"{}"),
                path="DiskA",
                path_param=None,
                filename=".trash_meta.json",
                filename_form=None,
                username=None,
                allowed_disks=None,
                current_user=admin_jwt,
            ))
        self.assertEqual(ctx.exception.status_code, 403)
        with self.assertRaises(http_exc) as ctx:
            storage_mod.make_directory(types.SimpleNamespace(path=".trash/newdir", username=None), current_user=bob_jwt)
        self.assertEqual(ctx.exception.status_code, 403)
        with self.assertRaises(http_exc) as ctx:
            storage_mod.create_empty_file(types.SimpleNamespace(path=".trash/x.txt", username=None), current_user=bob_jwt)
        self.assertEqual(ctx.exception.status_code, 403)
        with self.assertRaises(http_exc) as ctx:
            storage_mod.create_storage_public_share(types.SimpleNamespace(path=".trash/bob1__mine.txt"), current_user=bob_jwt)
        self.assertEqual(ctx.exception.status_code, 403)
        with self.assertRaises(http_exc) as ctx:
            storage_mod.create_or_update_account_share(
                types.SimpleNamespace(target_path=".trash/bob1__mine.txt", grantee_username="carol_user", role="viewer"),
                current_user=bob_jwt,
            )
        self.assertEqual(ctx.exception.status_code, 403)
        with self.assertRaises(http_exc) as ctx:
            storage_mod.rename_file_or_folder(
                types.SimpleNamespace(path=".trash/bob1__mine.txt", new_name="hack.txt", username=None),
                current_user=bob_jwt,
            )
        self.assertEqual(ctx.exception.status_code, 403)

        # Bob cannot restore admin's trash item, nor restore own item to forbidden DiskB
        with self.assertRaises(http_exc) as ctx:
            storage_mod.restore_from_trash(
                types.SimpleNamespace(path=".trash/adm1__secret.txt", paths=None, username=None),
                current_user=bob_jwt,
            )
        self.assertEqual(ctx.exception.status_code, 403)
        with self.assertRaises(http_exc) as ctx:
            storage_mod.restore_from_trash(
                types.SimpleNamespace(path=".trash/bob2__badrestore.txt", paths=None, username=None),
                current_user=bob_jwt,
            )
        self.assertEqual(ctx.exception.status_code, 403)
        self.assertFalse(os.path.exists(os.path.join(self.storage_dir, "DiskB", "stolen.txt")))

        # Bob empty_trash removes ONLY bob's entries and keeps admin's entries & metadata intact
        res = storage_mod.empty_trash_bin(current_user=bob_jwt)
        self.assertEqual(res["removed_count"], 2)
        self.assertTrue(os.path.isfile(os.path.join(trash_dir, "adm1__secret.txt")))
        self.assertTrue(os.path.isdir(os.path.join(trash_dir, "adm1__secretdir")))
        self.assertFalse(os.path.exists(os.path.join(trash_dir, "bob1__mine.txt")))
        remaining_meta = storage_mod._load_trash_meta(self.storage_dir)
        self.assertIn("adm1__secret.txt", remaining_meta)
        self.assertNotIn("bob1__mine.txt", remaining_meta)

        # Bob cannot extract or compress admin trash items
        with open(os.path.join(trash_dir, "adm1__secret.zip"), "wb") as f:
            f.write(b"PK")
        with self.assertRaises(http_exc) as ctx:
            storage_mod.extract_zip_archive_endpoint(
                types.SimpleNamespace(path=".trash/adm1__secret.zip", mode="folder", password=None),
                current_user=bob_jwt,
            )
        self.assertEqual(ctx.exception.status_code, 403)
        with self.assertRaises(http_exc) as ctx:
            storage_mod.compress_to_zip_endpoint(
                types.SimpleNamespace(paths=[".trash/adm1__secret.txt"], archive_name="out.zip"),
                current_user=bob_jwt,
            )
        self.assertEqual(ctx.exception.status_code, 403)

    def test_thumb_permission_cache_does_not_leak_sibling_single_file_share(self):
        storage_mod, _ = self._load_storage()
        os.makedirs(os.path.join(self.storage_dir, "DiskB", "Album"), exist_ok=True)
        for fn in ("shared.jpg", "private_sibling.jpg"):
            with open(os.path.join(self.storage_dir, "DiskB", "Album", fn), "wb") as f:
                f.write(b"img")

        self.db_mod.upsert_internal_share(
            owner_user_id=int(self.carol["id"]),
            owner_username="carol_user",
            target_path="DiskB/Album/shared.jpg",
            is_dir=False,
            grantee_user_id=int(self.bob["id"]),
            grantee_username="bob_user",
            role="viewer",
            db_path=self.db_path,
        )
        bob_jwt = self._jwt_payload(self.bob)
        storage_mod._THUMB_ACL_CACHE.clear()
        self.assertTrue(
            storage_mod._resolve_thumb_permission_cached(
                "DiskB/Album/shared.jpg", "bob_user", ["DiskA"], False, bob_jwt
            )
        )
        self.assertFalse(
            storage_mod._resolve_thumb_permission_cached(
                "DiskB/Album/private_sibling.jpg", "bob_user", ["DiskA"], False, bob_jwt
            )
        )
        # Ensure cache entries are keyed by canonical_rel rather than parent directory
        keys = list(storage_mod._THUMB_ACL_CACHE.keys())
        self.assertIn(("bob_user", False, ("DiskA",), "DiskB/Album/shared.jpg"), keys)
        self.assertIn(("bob_user", False, ("DiskA",), "DiskB/Album/private_sibling.jpg"), keys)
        self.assertTrue(storage_mod._THUMB_ACL_CACHE[("bob_user", False, ("DiskA",), "DiskB/Album/shared.jpg")][0])
        self.assertFalse(storage_mod._THUMB_ACL_CACHE[("bob_user", False, ("DiskA",), "DiskB/Album/private_sibling.jpg")][0])

    def test_sql_like_wildcard_escape_and_move_share_target_paths(self):
        # Seed sibling paths differing only by '_' vs 'X'
        self.db_mod.upsert_internal_share(
            owner_user_id=int(self.bob["id"]),
            owner_username="bob_user",
            target_path="DiskA/2025_01/doc.txt",
            is_dir=False,
            grantee_user_id=int(self.carol["id"]),
            grantee_username="carol_user",
            role="viewer",
            db_path=self.db_path,
        )
        self.db_mod.upsert_internal_share(
            owner_user_id=int(self.bob["id"]),
            owner_username="bob_user",
            target_path="DiskA/2025X01/doc.txt",
            is_dir=False,
            grantee_user_id=int(self.carol["id"]),
            grantee_username="carol_user",
            role="viewer",
            db_path=self.db_path,
        )
        pub_a = self.db_mod.create_public_share(
            owner_username="bob_user",
            owner_user_id=int(self.bob["id"]),
            target_path="DiskA/2025_01/doc.txt",
            is_dir=False,
            db_path=self.db_path,
        )
        pub_x = self.db_mod.create_public_share(
            owner_username="bob_user",
            owner_user_id=int(self.bob["id"]),
            target_path="DiskA/2025X01/doc.txt",
            is_dir=False,
            db_path=self.db_path,
        )
        self.db_mod.record_internal_share_upload("DiskA/2025_01/u.txt", int(self.bob["id"]), "bob_user", db_path=self.db_path)
        self.db_mod.record_internal_share_upload("DiskA/2025X01/u.txt", int(self.bob["id"]), "bob_user", db_path=self.db_path)
        self.db_mod.upsert_media_metadata_batch(
            [("DiskA/2025_01/p.jpg", 1, 10, 100), ("DiskA/2025X01/p.jpg", 1, 10, 100)],
            db_path=self.db_path,
        )
        self.db_mod.toggle_media_favorite(int(self.bob["id"]), "DiskA/2025_01/p.jpg", db_path=self.db_path)
        self.db_mod.toggle_media_favorite(int(self.bob["id"]), "DiskA/2025X01/p.jpg", db_path=self.db_path)
        with self.db_mod.get_db(self.db_path) as conn:
            conn.execute("INSERT INTO music_favorites (user_id, track_key, created_at) VALUES (?, ?, 1)", (int(self.bob["id"]), "server:DiskA/2025_01/a.mp3"))
            conn.execute("INSERT INTO music_favorites (user_id, track_key, created_at) VALUES (?, ?, 1)", (int(self.bob["id"]), "server:DiskA/2025X01/a.mp3"))
            conn.execute("INSERT INTO music_track_stats (user_id, track_key, play_count, last_played_at) VALUES (?, ?, 3, 1)", (int(self.bob["id"]), "server:DiskA/2025_01/a.mp3"))
            conn.execute("INSERT INTO music_track_stats (user_id, track_key, play_count, last_played_at) VALUES (?, ?, 7, 1)", (int(self.bob["id"]), "server:DiskA/2025X01/a.mp3"))

        # Move shares & records for 2025_01 -> 2026_01
        self.db_mod.move_share_target_paths("DiskA/2025_01", "DiskA/2026_01", is_dir=True, db_path=self.db_path)
        self.db_mod.move_internal_upload_records("DiskA/2025_01", "DiskA/2026_01", is_dir=True, db_path=self.db_path)
        self.db_mod.move_media_metadata_and_favorites("DiskA/2025_01", "DiskA/2026_01", is_dir=True, db_path=self.db_path)
        self.db_mod.move_music_library_paths("DiskA/2025_01", "DiskA/2026_01", is_dir=True, db_path=self.db_path)

        self.assertEqual(self.db_mod.get_public_share(pub_a["token"], db_path=self.db_path)["target_path"], "DiskA/2026_01/doc.txt")
        self.assertEqual(self.db_mod.get_public_share(pub_x["token"], db_path=self.db_path)["target_path"], "DiskA/2025X01/doc.txt")
        self.assertIsNotNone(self.db_mod.get_internal_upload_owner("DiskA/2026_01/u.txt", db_path=self.db_path))
        self.assertIsNotNone(self.db_mod.get_internal_upload_owner("DiskA/2025X01/u.txt", db_path=self.db_path))

        # Now delete 2025_01-like path with '_' (add fresh 2025_01 row) and confirm 2025X01 survives
        self.db_mod.upsert_internal_share(
            owner_user_id=int(self.bob["id"]),
            owner_username="bob_user",
            target_path="DiskA/2025_01/del.txt",
            is_dir=False,
            grantee_user_id=int(self.carol["id"]),
            grantee_username="carol_user",
            role="viewer",
            db_path=self.db_path,
        )
        self.db_mod.record_internal_share_upload("DiskA/2025_01/del.txt", int(self.bob["id"]), "bob_user", db_path=self.db_path)
        self.db_mod.upsert_media_metadata_batch([("DiskA/2025_01/del.jpg", 1, 10, 100)], db_path=self.db_path)
        self.db_mod.toggle_media_favorite(int(self.bob["id"]), "DiskA/2025_01/del.jpg", db_path=self.db_path)
        with self.db_mod.get_db(self.db_path) as conn:
            conn.execute("INSERT INTO music_favorites (user_id, track_key, created_at) VALUES (?, ?, 1)", (int(self.bob["id"]), "server:DiskA/2025_01/d.mp3"))
            conn.execute("INSERT INTO music_track_stats (user_id, track_key, play_count, last_played_at) VALUES (?, ?, 2, 1)", (int(self.bob["id"]), "server:DiskA/2025_01/d.mp3"))

        self.db_mod.delete_internal_shares_under_path("DiskA/2025_01", is_dir=True, db_path=self.db_path)
        self.db_mod.remove_internal_upload_records("DiskA/2025_01", is_dir=True, db_path=self.db_path)
        self.db_mod.remove_media_metadata_and_favorites("DiskA/2025_01", is_dir=True, db_path=self.db_path)
        self.db_mod.remove_music_library_paths("DiskA/2025_01", is_dir=True, db_path=self.db_path)

        with self.db_mod.get_db(self.db_path) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM internal_shares WHERE target_path = 'DiskA/2025X01/doc.txt'").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM internal_share_uploads WHERE rel_path = 'DiskA/2025X01/u.txt'").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM media_metadata WHERE rel_path = 'DiskA/2025X01/p.jpg'").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM media_favorites WHERE rel_path = 'DiskA/2025X01/p.jpg'").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM music_favorites WHERE track_key = 'server:DiskA/2025X01/a.mp3'").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM music_track_stats WHERE track_key = 'server:DiskA/2025X01/a.mp3'").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM music_favorites WHERE track_key = 'server:DiskA/2025_01/d.mp3'").fetchone()[0], 0)

    def test_devices_anti_hijack_ignores_spoofed_xff_and_blocks_cross_user_upsert(self):
        # Seed alice's desktop device
        self.db_mod.upsert_device(
            device_id="desktop-alice1",
            user_id=int(self.admin["id"]),
            device_name="Alice PC",
            device_type="windows",
            app_version="5.6.4",
            db_path=self.db_path,
            ip_address="192.168.1.50",
            mac_address="AA:BB:CC:DD:EE:FF",
            channel="desktop_agent",
        )

        # Direct upsert_device with allow_cross_user_merge=False must reject hijacking
        with self.assertRaises(PermissionError):
            self.db_mod.upsert_device(
                device_id="desktop-alice1",
                user_id=int(self.bob["id"]),
                device_name="Evil PC",
                device_type="windows",
                app_version="1.0",
                db_path=self.db_path,
                ip_address="192.168.1.50",
                mac_address="AA:BB:CC:DD:EE:FF",
                channel="desktop_agent",
            )

        # Same IP/MAC for a different device_id must NOT steal or delete Alice's row
        self.db_mod.upsert_device(
            device_id="desktop-bob1",
            user_id=int(self.bob["id"]),
            device_name="Bob PC",
            device_type="windows",
            app_version="1.0",
            db_path=self.db_path,
            ip_address="192.168.1.50",
            mac_address="AA:BB:CC:DD:EE:FF",
            channel="desktop_agent",
        )
        with self.db_mod.get_db(self.db_path) as conn:
            row_a = conn.execute("SELECT user_id FROM devices WHERE device_id = 'desktop-alice1'").fetchone()
            self.assertIsNotNone(row_a)
            self.assertEqual(int(row_a["user_id"]), int(self.admin["id"]))

        # Router register_device ignores X-Forwarded-For: 127.0.0.1 and spoofed body MAC/IP
        fastapi_mod, responses_mod, pydantic_mod = _make_fastapi_pydantic_stubs()
        dev_mod = _load_fresh(
            "app.routers.devices",
            {"fastapi": fastapi_mod, "fastapi.responses": responses_mod, "pydantic": pydantic_mod},
        )
        dev_mod._current_db_path = lambda: self.db_path
        bob_jwt = self._jwt_payload(self.bob)
        spoofed_req = types.SimpleNamespace(
            headers={"X-Forwarded-For": "127.0.0.1", "X-Real-IP": "127.0.0.1"},
            client=types.SimpleNamespace(host="203.0.113.9"),
        )
        body = types.SimpleNamespace(
            device_id="desktop-alice1",
            device_name="Evil",
            device_type="windows",
            app_version="1.0",
            username=None,
            ip_address="192.168.1.50",
            mac_address="AA:BB:CC:DD:EE:FF",
            known_ips=["192.168.1.50"],
            channel="desktop_agent",
            smb_drive="",
            route="",
        )
        with self.assertRaises(self.auth_mod.HTTPException) as ctx:
            dev_mod.register_device(req=body, request=spoofed_req, caller=bob_jwt)
        self.assertEqual(ctx.exception.status_code, 403)

    def test_restricted_admin_smb_shares_respect_allowed_disks(self):
        unrestricted = self.smb_mod.get_smb_shares_for_user(
            "alice_admin", role="admin", allowed_disks=[], storage_dir=self.storage_dir
        )
        restricted = self.smb_mod.get_smb_shares_for_user(
            "ops_limited", role="admin", allowed_disks=["Media"], storage_dir=self.storage_dir
        )
        self.assertEqual({s["name"] for s in unrestricted}, {"DiskA", "DiskB", "Media", "Private"})
        self.assertEqual({s["name"] for s in restricted}, {"Media"})

        inv = self.smb_mod._compute_shares_inventory(storage_dir=self.storage_dir, db_path=self.db_path)
        by_name = {s["name"]: set(s["valid_users"]) for s in inv}
        self.assertIn("alice_admin", by_name["Private"])
        self.assertNotIn("ops_limited", by_name["Private"])
        self.assertIn("ops_limited", by_name["Media"])

    def test_backup_upload_lock_refcounted_no_leak_and_no_premature_eviction(self):
        fastapi_mod, responses_mod, pydantic_mod = _make_fastapi_pydantic_stubs()
        backup_mod = _load_fresh(
            "app.routers.backup",
            {"fastapi": fastapi_mod, "fastapi.responses": responses_mod, "pydantic": pydantic_mod},
        )
        entered = threading.Event()
        release_first = threading.Event()
        second_started = threading.Event()
        second_entered = threading.Event()

        def worker1():
            with backup_mod._acquire_upload_lock("uid-race-1234"):
                entered.set()
                release_first.wait(timeout=3.0)

        def worker2():
            entered.wait(timeout=3.0)
            second_started.set()
            with backup_mod._acquire_upload_lock("uid-race-1234"):
                second_entered.set()

        t1 = threading.Thread(target=worker1)
        t2 = threading.Thread(target=worker2)
        t1.start()
        t2.start()
        entered.wait(timeout=3.0)
        second_started.wait(timeout=3.0)
        time.sleep(0.05)
        self.assertFalse(second_entered.is_set(), "Second waiter must block on the same lock object")
        with backup_mod._UPLOAD_LOCKS_GUARD:
            self.assertEqual(backup_mod._UPLOAD_LOCKS["uid-race-1234"][1], 2)
        release_first.set()
        t1.join(timeout=3.0)
        t2.join(timeout=3.0)
        self.assertTrue(second_entered.is_set())
        with backup_mod._UPLOAD_LOCKS_GUARD:
            self.assertNotIn("uid-race-1234", backup_mod._UPLOAD_LOCKS)

    def test_dashboard_summary_deduplicates_st_dev_and_skips_remote(self):
        fake_disks = [
            {"name": "DiskA", "mount_point": os.path.join(self.storage_dir, "DiskA"), "total_bytes": 1000, "used_bytes": 400, "free_bytes": 600, "is_remote": False},
            {"name": "DiskB", "mount_point": os.path.join(self.storage_dir, "DiskB"), "total_bytes": 1000, "used_bytes": 400, "free_bytes": 600, "is_remote": False},
            {"name": "Remote", "mount_point": os.path.join(self.storage_dir, "Media"), "total_bytes": 9999, "used_bytes": 5555, "free_bytes": 4444, "is_remote": True},
        ]
        with patch.object(self.dash_mod, "_collect_permitted_disks", return_value=fake_disks):
            summary = self.dash_mod.build_dashboard_summary(
                current_user={"username": "alice_admin", "role": "admin", "allowed_disks": []},
                storage_dir=self.storage_dir,
                db_path=self.db_path,
            )
        # DiskA & DiskB are on the same filesystem st_dev, Remote is skipped -> count total once (1000)
        self.assertEqual(summary["storage"]["total_bytes"], 1000)
        self.assertEqual(summary["storage"]["used_bytes"], 400)
        self.assertEqual(summary["storage"]["free_bytes"], 600)
        self.assertEqual(summary["storage"]["disk_count"], 3)

    def test_username_rename_migrates_presets_saved_rooms_and_mobile_share(self):
        with self.db_mod.get_db(self.db_path) as conn:
            conn.execute(
                "INSERT INTO remote_presets (id, owner_username, controller_type, name, payload_json, updated_at) VALUES ('p1', 'bob_user', 'xbox', 'Main', '{}', 1)"
            )
            conn.execute(
                "INSERT INTO music_saved_rooms (id, user_id, username, name, room_code, created_at, updated_at) VALUES ('r1', ?, 'bob_user', 'Room', '1234', 1, 1)",
                (int(self.bob["id"]),),
            )
        self.db_mod.update_user_self_profile(int(self.bob["id"]), new_username="bob_renamed", db_path=self.db_path)
        with self.db_mod.get_db(self.db_path) as conn:
            self.assertEqual(conn.execute("SELECT owner_username FROM remote_presets WHERE id = 'p1'").fetchone()[0], "bob_renamed")
            self.assertEqual(conn.execute("SELECT username FROM music_saved_rooms WHERE id = 'r1'").fetchone()[0], "bob_renamed")

        fastapi_mod, responses_mod, pydantic_mod = _make_fastapi_pydantic_stubs()
        ms_mod = _load_fresh(
            "app.routers.mobile_share",
            {"fastapi": fastapi_mod, "fastapi.responses": responses_mod, "pydantic": pydantic_mod},
        )
        ms_mod._STAGE_DIR = os.path.join(self._tmp.name, "ms_stage")
        ms_mod._INDEX_PATH = os.path.join(ms_mod._STAGE_DIR, "index.json")
        ms_mod._STORE.clear()
        ms_mod._SESSIONS.clear()
        ms_mod._STORE["bob_user"] = [{"id": "item1", "filename": "f.bin"}]
        ms_mod._SESSIONS["t1"] = {"transfer_id": "t1", "user": "bob_user"}
        ms_mod.migrate_mobile_share_username("bob_user", "bob_renamed")
        self.assertNotIn("bob_user", ms_mod._STORE)
        self.assertEqual(ms_mod._STORE["bob_renamed"][0]["id"], "item1")
        self.assertEqual(ms_mod._SESSIONS["t1"]["user"], "bob_renamed")

    def test_chunk_upload_namespaced_jobs_owner_and_audio_editor_guard(self):
        storage_mod, http_exc = self._load_storage()
        bob_jwt = self._jwt_payload(self.bob)
        carol_jwt = self._jwt_payload(self.carol)
        admin_jwt = self._jwt_payload(self.admin)

        # Chunked upload namespaces per caller uid and enforces MAX_UPLOAD_SIZE_BYTES
        self.cfg_mod.MAX_UPLOAD_SIZE_BYTES = 16
        res = asyncio.run(storage_mod.upload_explorer_chunk(
            upload_id="upload123456",
            chunk_index=0,
            total_chunks=2,
            file=_FakeUploadFile("p0", b"1234567890"),
            current_user=bob_jwt,
        ))
        self.assertTrue(res["success"])
        expected_dir = os.path.join(self.temp_dir, f"web_u{int(self.bob['id'])}_upload123456")
        self.assertTrue(os.path.isfile(os.path.join(expected_dir, "part_000000.tmp")))
        with self.assertRaises(http_exc) as ctx:
            asyncio.run(storage_mod.upload_explorer_chunk(
                upload_id="upload123456",
                chunk_index=1,
                total_chunks=2,
                file=_FakeUploadFile("p1", b"1234567890"),
                current_user=bob_jwt,
            ))
        self.assertEqual(ctx.exception.status_code, 413)

        # Storage job status enforces owner_uid isolation
        job = storage_mod._launch_storage_job("copy", lambda: {"ok": True}, owner_uid=int(self.bob["id"]))
        self.assertEqual(storage_mod.get_storage_job_status(job["job_id"], current_user=bob_jwt)["job_id"], job["job_id"])
        self.assertEqual(storage_mod.get_storage_job_status(job["job_id"], current_user=admin_jwt)["job_id"], job["job_id"])
        with self.assertRaises(http_exc) as ctx:
            storage_mod.get_storage_job_status(job["job_id"], current_user=carol_jwt)
        self.assertEqual(ctx.exception.status_code, 403)

        # Editor on internal share cannot overwrite audio artwork/metadata for owner's track
        music_dir = os.path.join(self.storage_dir, "DiskB", "Songs")
        os.makedirs(music_dir, exist_ok=True)
        with open(os.path.join(music_dir, "owner_song.mp3"), "wb") as f:
            f.write(b"ID3test")
        self.db_mod.upsert_internal_share(
            owner_user_id=int(self.carol["id"]),
            owner_username="carol_user",
            target_path="DiskB/Songs",
            is_dir=True,
            grantee_user_id=int(self.bob["id"]),
            grantee_username="bob_user",
            role="editor",
            db_path=self.db_path,
        )
        with self.assertRaises(http_exc) as ctx:
            storage_mod.update_audio_artwork(
                types.SimpleNamespace(path="DiskB/Songs/owner_song.mp3", remove_artwork=True, artwork_base64=None, artwork_url=None, embed_into_file=False),
                current_user=bob_jwt,
            )
        self.assertEqual(ctx.exception.status_code, 403)
        with self.assertRaises(http_exc) as ctx:
            storage_mod.update_audio_metadata(
                types.SimpleNamespace(path="DiskB/Songs/owner_song.mp3", reset_to_file=True, write_file_tags=False),
                current_user=bob_jwt,
            )
        self.assertEqual(ctx.exception.status_code, 403)

        # Clipboard job owner uses verified DB uid and blocks cross-user cancel/progress/overwrite
        storage_mod._CLIPBOARD_JOBS.clear()
        bob_owner, bob_admin = storage_mod._resolve_clipboard_owner(bob_jwt)
        carol_owner, _ = storage_mod._resolve_clipboard_owner(carol_jwt)
        storage_mod._clipboard_job_init("cb-job-1", bob_owner, "copy", 100, 1, is_admin=bob_admin)
        with self.assertRaises(http_exc) as ctx:
            storage_mod._clipboard_job_init("cb-job-1", carol_owner, "copy", 100, 1, is_admin=False)
        self.assertEqual(ctx.exception.status_code, 403)
        with self.assertRaises(http_exc) as ctx:
            storage_mod.cancel_clipboard_job("cb-job-1", current_user=carol_jwt)
        self.assertEqual(ctx.exception.status_code, 403)
        self.assertFalse(storage_mod.get_clipboard_progress("cb-job-1", current_user=carol_jwt)["found"])
        self.assertTrue(storage_mod.get_clipboard_progress("cb-job-1", current_user=bob_jwt)["found"])
        # Stream-scoped token rejected by /desktop-targets and /audio-meta/lookup-online
        stream_tok = self.auth_mod.create_stream_token("bob_user", int(self.bob["id"]), "DiskA/x.mp3", token_version=1)
        stream_user = self.auth_mod.get_current_user(authorization=f"Bearer {stream_tok}", token=None)
        with self.assertRaises(self.auth_mod.HTTPException) as ctx:
            storage_mod.get_desktop_targets(include_cross_account=False, response=None, current_user=stream_user)
        self.assertEqual(ctx.exception.status_code, 403)
        with self.assertRaises(self.auth_mod.HTTPException) as ctx:
            storage_mod.lookup_audio_metadata_online(
                types.SimpleNamespace(title="Test", artist="", album="", duration=0, query="", title_only=False, album_hint="", artist_hint=""),
                current_user=stream_user,
            )
        self.assertEqual(ctx.exception.status_code, 403)

    def test_copy_move_trash_block_commit_507_and_move_syncs_shares_e2e(self):
        storage_mod, http_exc = self._load_storage()
        bob_jwt = self._jwt_payload(self.bob)
        admin_jwt = self._jwt_payload(self.admin)

        src_file = os.path.join(self.storage_dir, "DiskA", "src_move.txt")
        with open(src_file, "wb") as f:
            f.write(b"hello move")

        # 1. Non-admin copy & move into .trash are rejected with 403
        trash_req = types.SimpleNamespace(
            src_paths=["DiskA/src_move.txt"],
            dest_dir=".trash",
            conflict_mode="rename",
            job_id=None,
            custom_names=None,
            username=None,
        )
        with self.assertRaises(http_exc) as ctx:
            storage_mod.copy_files_or_folders(trash_req, current_user=bob_jwt)
        self.assertEqual(ctx.exception.status_code, 403)
        with self.assertRaises(http_exc) as ctx:
            storage_mod.move_files_or_folders(trash_req, current_user=bob_jwt)
        self.assertEqual(ctx.exception.status_code, 403)

        # 2. commit_explorer_chunked_upload rejects with 507 when free disk space < staged chunk bytes
        # Also verify admin committing chunks uploaded under admin uid succeeds against bob's folder
        self.cfg_mod.MAX_UPLOAD_SIZE_BYTES = 1024 * 1024
        res = asyncio.run(storage_mod.upload_explorer_chunk(
            upload_id="commit507test1",
            chunk_index=0,
            total_chunks=1,
            file=_FakeUploadFile("part0", b"0123456789abcdef"),
            current_user=admin_jwt,
        ))
        self.assertTrue(res["success"])
        low_disk = types.SimpleNamespace(total=100, used=95, free=5)
        with patch.object(storage_mod.shutil, "disk_usage", return_value=low_disk):
            with self.assertRaises(http_exc) as ctx:
                storage_mod.commit_explorer_chunked_upload(
                    upload_id="commit507test1",
                    path="DiskA",
                    filename="final.bin",
                    total_chunks=1,
                    username="bob_user",
                    allowed_disks=None,
                    current_user=admin_jwt,
                )
            self.assertEqual(ctx.exception.status_code, 507)

        # 3. move_files_or_folders end-to-end updates public_shares, internal_shares, media_metadata & music_favorites
        pub = self.db_mod.create_public_share(
            owner_username="bob_user",
            owner_user_id=int(self.bob["id"]),
            target_path="DiskA/src_move.txt",
            is_dir=False,
            db_path=self.db_path,
        )
        self.db_mod.upsert_internal_share(
            owner_user_id=int(self.bob["id"]),
            owner_username="bob_user",
            target_path="DiskA/src_move.txt",
            is_dir=False,
            grantee_user_id=int(self.carol["id"]),
            grantee_username="carol_user",
            role="viewer",
            db_path=self.db_path,
        )
        self.db_mod.upsert_media_metadata_batch([("DiskA/src_move.txt", 1, 10, 100)], db_path=self.db_path)
        with self.db_mod.get_db(self.db_path) as conn:
            conn.execute(
                "INSERT INTO music_favorites (user_id, track_key, created_at) VALUES (?, ?, 1)",
                (int(self.bob["id"]), "server:DiskA/src_move.txt"),
            )

        move_req = types.SimpleNamespace(
            src_paths=["DiskA/src_move.txt"],
            dest_dir="DiskA/Moved",
            conflict_mode="rename",
            job_id=None,
            custom_names=None,
            username=None,
        )
        moved = storage_mod.move_files_or_folders(move_req, current_user=bob_jwt)
        self.assertTrue(moved["success"])
        self.assertEqual(moved["moved_count"], 1)
        self.assertTrue(os.path.isfile(os.path.join(self.storage_dir, "DiskA", "Moved", "src_move.txt")))

        self.assertEqual(self.db_mod.get_public_share(pub["token"], db_path=self.db_path)["target_path"], "DiskA/Moved/src_move.txt")
        with self.db_mod.get_db(self.db_path) as conn:
            self.assertEqual(
                conn.execute("SELECT target_path FROM internal_shares WHERE grantee_user_id = ?", (int(self.carol["id"]),)).fetchone()[0],
                "DiskA/Moved/src_move.txt",
            )
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM media_metadata WHERE rel_path = 'DiskA/Moved/src_move.txt'").fetchone()[0],
                1,
            )
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM music_favorites WHERE track_key = 'server:DiskA/Moved/src_move.txt'").fetchone()[0],
                1,
            )

    def test_cors_rfc1918_and_dockerfile_forwarded_allow_ips(self):
        with open(os.path.join(BACKEND_ROOT, "app", "main.py"), encoding="utf-8") as fh:
            main_src = fh.read()
        self.assertNotIn(r"172\.\d+\.\d+\.\d+", main_src)
        self.assertIn(r"172\.(1[6-9]|2\d|3[01])\.\d+\.\d+", main_src)

        with open(os.path.join(BACKEND_ROOT, "Dockerfile"), encoding="utf-8") as fh:
            df_src = fh.read()
        self.assertNotIn("--forwarded-allow-ips='*'", df_src)
        self.assertIn("MYSERVER_FORWARDED_ALLOW_IPS", df_src)

        # Verify regex rejects non-RFC1918 172.100.1.1 and accepts 172.20.1.1
        m = re.search(r'"MYSERVER_CORS_ORIGIN_REGEX",\s*\n\s*r"([^"]+)"', main_src)
        self.assertIsNotNone(m)
        pat = re.compile(m.group(1))
        self.assertTrue(pat.fullmatch("http://172.20.1.1:8080"))
        self.assertFalse(pat.fullmatch("http://172.100.1.1:8080"))
        self.assertFalse(pat.fullmatch("https://172.32.0.1"))


if __name__ == "__main__":
    unittest.main()

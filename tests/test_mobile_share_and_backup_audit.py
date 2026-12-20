import asyncio
import hashlib
import os
import sys
import tempfile
import types
import unittest
from unittest.mock import patch


def _make_fastapi_stubs():
    fastapi_mod = types.ModuleType("fastapi")
    responses_mod = types.ModuleType("fastapi.responses")

    class _FakeRoute:
        def __init__(self, path, method):
            self.path = path
            self.methods = {method}

    class _FakeRouter:
        def __init__(self, prefix="", tags=None, dependencies=None):
            self.prefix = prefix
            self.routes = []

        def _add(self, method, path):
            def _dec(fn):
                self.routes.append(_FakeRoute(f"{self.prefix}{path}", method))
                return fn
            return _dec

        def post(self, path, **kw): return self._add("POST", path)
        def get(self, path, **kw): return self._add("GET", path)
        def put(self, path, **kw): return self._add("PUT", path)
        def delete(self, path, **kw): return self._add("DELETE", path)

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
        HTTP_413_REQUEST_ENTITY_TOO_LARGE = 413
        HTTP_503_SERVICE_UNAVAILABLE = 503

    class _FakeFileResponse:
        def __init__(self, path, media_type="application/octet-stream", filename="file"):
            self.path = path
            self.media_type = media_type
            self.filename = filename

    fastapi_mod.APIRouter = _FakeRouter
    fastapi_mod.Body = lambda *a, **kw: None
    fastapi_mod.Depends = lambda *a, **kw: None
    fastapi_mod.File = lambda *a, **kw: None
    fastapi_mod.Form = lambda *a, **kw: None
    fastapi_mod.HTTPException = _FakeHTTPException
    fastapi_mod.Query = lambda *a, **kw: None
    fastapi_mod.Request = object
    fastapi_mod.UploadFile = object
    fastapi_mod.status = _FakeStatus
    responses_mod.FileResponse = _FakeFileResponse
    responses_mod.Response = object
    responses_mod.StreamingResponse = object
    return fastapi_mod, responses_mod, _FakeHTTPException


def _load_router_modules():
    events = []
    fastapi_mod, responses_mod, http_exc_cls = _make_fastapi_stubs()
    prev_fastapi = sys.modules.get("fastapi")
    prev_resp = sys.modules.get("fastapi.responses")
    prev_auth = sys.modules.get("app.auth")
    prev_rauth = sys.modules.get("app.routers.auth")
    prev_rstorage = sys.modules.get("app.routers.storage")

    auth_mod = types.ModuleType("app.auth")
    auth_mod.get_current_user = lambda: {}
    auth_mod.get_optional_current_user = lambda: None
    auth_mod.get_control_plane_user = lambda: {}
    auth_mod.verify_active_jwt_user = lambda u, allow_stream_scope=False, db_path=None: u
    auth_mod.publish_realtime_event = lambda ev, payload, target_username=None: events.append(
        (ev, payload, target_username)
    )
    auth_mod.HTTPException = http_exc_cls
    auth_mod.status = fastapi_mod.status

    rauth_mod = types.ModuleType("app.routers.auth")
    rauth_mod.authorize_system_update_request = lambda *a, **kw: {}

    rstorage_mod = types.ModuleType("app.routers.storage")
    rstorage_mod._get_cached_disk_usage = lambda *a, **kw: (0, 0, 0)

    sys.modules["fastapi"] = fastapi_mod
    sys.modules["fastapi.responses"] = responses_mod
    sys.modules["app.auth"] = auth_mod
    sys.modules["app.routers.auth"] = rauth_mod
    sys.modules["app.routers.storage"] = rstorage_mod
    # Clear cached imports of target routers so stubs bind cleanly
    for mod_name in ("app.routers.clipboard", "app.routers.mobile_share", "app.routers.tasks", "app.routers.system"):
        sys.modules.pop(mod_name, None)
    try:
        from app.routers import clipboard as clip_mod
        from app.routers import mobile_share as ms_mod
        from app.routers import tasks as tasks_mod
        from app.routers import system as sys_mod
    finally:
        for key, prev in (
            ("fastapi", prev_fastapi),
            ("fastapi.responses", prev_resp),
            ("app.auth", prev_auth),
            ("app.routers.auth", prev_rauth),
            ("app.routers.storage", prev_rstorage),
        ):
            if prev is None:
                sys.modules.pop(key, None)
            else:
                sys.modules[key] = prev
    return clip_mod, ms_mod, tasks_mod, sys_mod, http_exc_cls, events


class _FakeUploadFile:
    def __init__(self, data: bytes, filename: str = "blob.bin", content_type: str = "application/octet-stream"):
        self._data = data
        self._pos = 0
        self.filename = filename
        self.content_type = content_type

    async def read(self, size: int = -1) -> bytes:
        if self._pos >= len(self._data):
            return b""
        if size is None or size < 0:
            out = self._data[self._pos:]
            self._pos = len(self._data)
            return out
        out = self._data[self._pos:self._pos + size]
        self._pos += len(out)
        return out


class _FakeFormRequest:
    def __init__(self, form_dict):
        self._form = form_dict

    async def form(self):
        return self._form


class _FakeJsonRequest:
    def __init__(self, body):
        self._body = body

    async def json(self):
        return self._body


class TestMobileShareAndBackupAudit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.clip_mod, cls.ms_mod, cls.tasks_mod, cls.sys_mod, cls.http_exc_cls, cls.events = _load_router_modules()

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.stage_dir = os.path.join(self.tmpdir.name, "mobile_share")
        self.ms_mod.reconfigure_stage_dir(self.stage_dir)
        self.events.clear()

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_clipboard_restored_to_25mb_and_decoupled_from_mobile_share(self):
        self.assertEqual(self.clip_mod._MAX_IMAGE_BYTES, 25 * 1024 * 1024)
        self.assertFalse(hasattr(self.clip_mod, "_MAX_MOBILE_SHARE_BYTES"))
        route_paths = {r.path for r in self.clip_mod.router.routes}
        self.assertNotIn("/api/v1/clipboard/mobile-inbox", route_paths)
        self.assertNotIn("/api/v1/clipboard/file/{clip_id}", route_paths)

    def test_mobile_share_chunked_lifecycle_and_user_isolation(self):
        user_a = {"username": "alice", "sub": "alice", "role": "user"}
        user_b = {"username": "bob", "sub": "bob", "role": "user"}

        init_res = self.ms_mod.init_mobile_share(
            {
                "filename": "archive.zip",
                "original_name": "ProjectFolder",
                "size_bytes": 1000,
                "is_folder_archive": True,
                "device_name": "WorkPC",
            },
            current_user=user_a,
        )
        self.assertEqual(init_res["status"], "ok")
        tid = init_res["transfer_id"]

        part0 = b"A" * 600
        part1 = b"B" * 400
        asyncio.run(self.ms_mod.upload_mobile_share_chunk(tid, 0, _FakeUploadFile(part0), current_user=user_a))
        asyncio.run(self.ms_mod.upload_mobile_share_chunk(tid, 1, _FakeUploadFile(part1), current_user=user_a))

        # Cross-user chunk upload must fail with 404
        with self.assertRaises(self.http_exc_cls) as ctx:
            asyncio.run(self.ms_mod.upload_mobile_share_chunk(tid, 0, _FakeUploadFile(part0), current_user=user_b))
        self.assertEqual(ctx.exception.status_code, 404)

        comp = self.ms_mod.complete_mobile_share(tid, {"total_chunks": 2}, current_user=user_a)
        self.assertEqual(comp["status"], "ok")
        item = comp["item"]
        self.assertEqual(item["original_name"], "ProjectFolder")
        self.assertTrue(item["is_folder_archive"])
        self.assertEqual(item["size_bytes"], 1000)
        self.assertEqual(item["content_hash"], hashlib.sha256(part0 + part1).hexdigest())
        self.assertTrue(any(e[0] == "mobile_file_shared" and e[2] == "alice" for e in self.events))

        # User A sees it in inbox; User B does not
        inbox_a = self.ms_mod.get_mobile_share_inbox(current_user=user_a)
        inbox_b = self.ms_mod.get_mobile_share_inbox(current_user=user_b)
        self.assertEqual(len(inbox_a["items"]), 1)
        self.assertEqual(len(inbox_b["items"]), 0)

        # Download returns FileResponse for owner and 404 for other user
        dl_a = self.ms_mod.download_mobile_share_item(tid, current_user=user_a)
        self.assertTrue(os.path.isfile(dl_a.path))
        with open(dl_a.path, "rb") as fh:
            self.assertEqual(fh.read(), part0 + part1)
        with self.assertRaises(self.http_exc_cls) as ctx2:
            self.ms_mod.download_mobile_share_item(tid, current_user=user_b)
        self.assertEqual(ctx2.exception.status_code, 404)

        # Delete single item removes file and broadcasts update
        del_res = self.ms_mod.delete_mobile_share_item(tid, current_user=user_a)
        self.assertEqual(del_res["status"], "ok")
        self.assertFalse(os.path.exists(dl_a.path))
        self.assertEqual(len(self.ms_mod.get_mobile_share_inbox(current_user=user_a)["items"]), 0)
        self.assertTrue(any(e[0] == "mobile_share_updated" and e[2] == "alice" for e in self.events))

    def test_mobile_share_direct_upload_and_clear(self):
        user_a = {"username": "alice", "sub": "alice", "role": "user"}
        payload = b"hello direct stream" * 20
        req = _FakeFormRequest({
            "file": _FakeUploadFile(payload, filename="notes.txt", content_type="text/plain"),
            "original_name": "notes.txt",
            "is_folder_archive": "false",
            "device_name": "HomePC",
        })
        res = asyncio.run(self.ms_mod.direct_upload_mobile_share(req, current_user=user_a))
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["item"]["size_bytes"], len(payload))
        self.assertEqual(len(self.ms_mod.get_mobile_share_inbox(current_user=user_a)["items"]), 1)

        clr = self.ms_mod.clear_mobile_share_inbox(current_user=user_a)
        self.assertEqual(clr["deleted_count"], 1)
        self.assertEqual(len(self.ms_mod.get_mobile_share_inbox(current_user=user_a)["items"]), 0)

    def test_backup_3tier_dedup_task_reuse_and_upsert_device_protection(self):
        from app import database as db

        db_path = os.path.join(self.tmpdir.name, "test.db")
        storage_dir = os.path.join(self.tmpdir.name, "storage")
        os.makedirs(storage_dir, exist_ok=True)
        db.init_db(db_path)

        with db.get_db(db_path) as conn:
            conn.execute(
                "INSERT INTO users (username, password_hash, role, allowed_disks) VALUES ('alice', 'hash', 'user', '[]')"
            )
            uid = conn.execute("SELECT id FROM users WHERE username = 'alice'").fetchone()["id"]

        # Create backup device + task + physical file
        db.upsert_device(
            device_id="and_old123456",
            user_id=uid,
            device_name="Pixel 9",
            device_type="android",
            app_version="1.0.17",
            ip_address="192.168.1.50",
            channel="android_backup",
            db_path=db_path,
        )
        db.upsert_task(
            task_id="android_backup_old123456",
            device_id="and_old123456",
            task_name="Pixel 9 Backup",
            target_folder="Backups/Pixel-9",
            username="alice",
            db_path=db_path,
        )

        # Tier 3: physical disk file exists without DB row
        disk_rel = "Backups/Pixel-9/DCIM/Camera/IMG_001.jpg"
        disk_full = os.path.join(storage_dir, *disk_rel.split("/"))
        os.makedirs(os.path.dirname(disk_full), exist_ok=True)
        content = b"fake-jpeg-data-for-tier-3"
        with open(disk_full, "wb") as fh:
            fh.write(content)
        file_hash = hashlib.sha256(content).hexdigest()

        res_t3 = db.check_hashes_bulk(
            "android_backup_old123456",
            [{"relative_path": "DCIM/Camera/IMG_001.jpg", "file_size": len(content), "file_hash": file_hash, "modified_time": 1700000000}],
            db_path=db_path,
            target_folder="Backups/Pixel-9",
            storage_dir=storage_dir,
            username="alice",
        )
        self.assertEqual(res_t3["skipped_count"], 1)
        self.assertEqual(len(res_t3["needed_files"]), 0)

        # Tier 2: sibling task backfill
        db.upsert_task(
            task_id="android_backup_new999999",
            device_id="and_old123456",
            task_name="Pixel 9 Backup",
            target_folder="Backups/Pixel-9",
            username="alice",
            db_path=db_path,
        )
        res_t2 = db.check_hashes_bulk(
            "android_backup_new999999",
            [{"relative_path": "DCIM/Camera/IMG_001.jpg", "file_size": len(content), "file_hash": file_hash, "modified_time": 1700000000}],
            db_path=db_path,
            target_folder="Backups/Pixel-9",
            storage_dir=storage_dir,
            username="alice",
        )
        self.assertEqual(res_t2["skipped_count"], 1)
        self.assertEqual(len(res_t2["needed_files"]), 0)

        # upsert_device preserves device_id that owns backup_tasks over a non-task web session
        db.upsert_device(
            device_id="sess-alice-web",
            user_id=uid,
            device_name="Pixel 9",
            device_type="android",
            app_version="web",
            ip_address="192.168.1.50",
            channel="web_session",
            db_path=db_path,
        )
        reup = db.upsert_device(
            device_id="and_old123456",
            user_id=uid,
            device_name="Pixel 9",
            device_type="android",
            app_version="1.0.17",
            ip_address="192.168.1.50",
            channel="android_backup",
            db_path=db_path,
        )
        self.assertEqual(reup["device_id"], "and_old123456")

        # tasks.py reuses canonical android_backup_* task across device_id drift
        from app.models import TaskCreateRequest
        with patch.object(self.tasks_mod, "DB_PATH", db_path), patch.object(
            self.tasks_mod, "STORAGE_DIR", storage_dir
        ), patch.object(self.tasks_mod, "ensure_backup_folder_marker"):
            req = TaskCreateRequest(
                task_id="android_backup_brandnewdev",
                device_id="and_brandnewdev",
                task_name="Pixel 9 Backup",
                target_folder="Backups/Pixel-9",
                sync_mode="one_way",
                username="alice",
            )
            caller = {"user_id": uid, "username": "alice", "is_admin": False, "allowed_disks": ["Backups"]}
            resp = self.tasks_mod.create_or_update_task(req, caller=caller)
            self.assertIn(resp.task_id, ("android_backup_old123456", "android_backup_new999999"))
            self.assertNotEqual(resp.task_id, "android_backup_brandnewdev")
            with db.get_db(db_path) as conn:
                rows = conn.execute(
                    "SELECT task_id, total_files, device_id FROM backup_tasks WHERE LOWER(username) = 'alice'"
                ).fetchall()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["total_files"], 1)
            self.assertEqual(rows[0]["device_id"], "and_brandnewdev")

    def test_server_name_get_put_and_default(self):
        from app import config as cfg_mod
        from app import database as db
        from app.services.dashboard_service import _resolve_server_name

        db_path = os.path.join(self.tmpdir.name, "srvname.db")
        db.init_db(db_path)
        with patch.object(cfg_mod, "DB_PATH", db_path), patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MYSERVER_NAME", None)
            os.environ.pop("SERVER_NAME", None)
            with patch("socket.gethostname", return_value="localhost"):
                self.assertEqual(_resolve_server_name(db_path), "My-Server")

            # Non-admin denied
            with self.assertRaises(self.http_exc_cls) as ctx:
                asyncio.run(
                    self.sys_mod.update_server_name(
                        _FakeJsonRequest({"server_name": "Algitha-NAS"}),
                        current_user={"username": "bob", "role": "user"},
                    )
                )
            self.assertEqual(ctx.exception.status_code, 403)

            # Admin saves custom server name
            put_res = asyncio.run(
                self.sys_mod.update_server_name(
                    _FakeJsonRequest({"server_name": "Algitha-NAS"}),
                    current_user={"username": "admin", "role": "admin"},
                )
            )
            self.assertEqual(put_res["server_name"], "Algitha-NAS")
            get_res = self.sys_mod.get_server_name()
            self.assertEqual(get_res["server_name"], "Algitha-NAS")
            self.assertEqual(_resolve_server_name(db_path), "Algitha-NAS")


if __name__ == "__main__":
    unittest.main()

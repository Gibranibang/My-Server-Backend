import asyncio
import importlib
import inspect
import os
import sys
import tempfile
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
        def delete(self, path, **kw): return self._reg("DELETE", path)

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

    class _FakeFileResponse:
        def __init__(self, path, media_type="application/octet-stream", filename="file"):
            self.path = path
            self.media_type = media_type
            self.filename = filename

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
    fastapi_mod.UploadFile = object
    fastapi_mod.status = _FakeStatus
    responses_mod.FileResponse = _FakeFileResponse
    responses_mod.HTMLResponse = lambda content="", **kw: types.SimpleNamespace(content=content)
    responses_mod.Response = object
    responses_mod.StreamingResponse = object

    pydantic_mod.BaseModel = _FakeBaseModel
    pydantic_mod.Field = lambda default=None, **kw: default

    return fastapi_mod, responses_mod, pydantic_mod, _DependsMarker, _FakeHTTPException


def _load_fresh(module_name, extra_stubs):
    saved = sys.modules.pop(module_name, None)
    with patch.dict(sys.modules, extra_stubs):
        mod = importlib.import_module(module_name)
    if saved is not None:
        sys.modules[module_name] = saved
    else:
        sys.modules.pop(module_name, None)
    return mod


class TestPhase1AuthFixes(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmp.name, "test.db")
        self.storage_dir = os.path.join(self._tmp.name, "storage")
        os.makedirs(self.storage_dir, exist_ok=True)
        os.makedirs(os.path.join(self.storage_dir, "Media"), exist_ok=True)
        with open(os.path.join(self.storage_dir, "Media", "song.mp3"), "wb") as f:
            f.write(b"ID3testaudio")

        self.db_mod = importlib.import_module("app.database")
        self.cfg_mod = importlib.import_module("app.config")
        self.auth_mod = importlib.import_module("app.auth")

        self._orig_db = self.db_mod.DB_PATH
        self._orig_cfg_db = self.cfg_mod.DB_PATH
        self._orig_cfg_storage = self.cfg_mod.STORAGE_DIR
        self._orig_cfg_data = self.cfg_mod.DATA_DIR

        self.db_mod.DB_PATH = self.db_path
        self.cfg_mod.DB_PATH = self.db_path
        self.cfg_mod.STORAGE_DIR = self.storage_dir
        self.cfg_mod.DATA_DIR = self._tmp.name

        self.db_mod.init_db(self.db_path)
        self.admin_rec = self.db_mod.create_or_update_user(
            "alice_admin", "StrongPass1!", role="admin", db_path=self.db_path
        )
        self.user_rec = self.db_mod.create_or_update_user(
            "bob_user", "StrongPass2!", role="user", allowed_disks=["Media"], db_path=self.db_path
        )
        self.root_rec = self.db_mod.create_or_update_user(
            "charlie_root", "StrongPass3!", role="root", db_path=self.db_path
        )
        with self.auth_mod._RATE_LIMIT_LOCK:
            self.auth_mod._RATE_LIMIT_BUCKETS.clear()

    def tearDown(self):
        self.db_mod.DB_PATH = self._orig_db
        self.cfg_mod.DB_PATH = self._orig_cfg_db
        self.cfg_mod.STORAGE_DIR = self._orig_cfg_storage
        self.cfg_mod.DATA_DIR = self._orig_cfg_data
        with self.auth_mod._RATE_LIMIT_LOCK:
            self.auth_mod._RATE_LIMIT_BUCKETS.clear()
        self._tmp.cleanup()

    def _cp_user_from_jwt(self, token):
        return self.auth_mod.get_control_plane_user(authorization=f"Bearer {token}", token=None)

    def test_notifications_all_endpoints_use_control_plane_user_and_succeed(self):
        fastapi_mod, responses_mod, pydantic_mod, dep_marker, _ = _make_fastapi_pydantic_stubs()
        notif_mod = _load_fresh(
            "app.routers.notifications",
            {"fastapi": fastapi_mod, "fastapi.responses": responses_mod, "pydantic": pydantic_mod},
        )
        notif_mod.DB_PATH = self.db_path
        with self.db_mod.get_db(self.db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS notifications (
                    id TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    message TEXT NOT NULL DEFAULT '',
                    variant TEXT NOT NULL DEFAULT 'info',
                    category TEXT NOT NULL DEFAULT 'system',
                    dedupe_key TEXT,
                    is_read INTEGER NOT NULL DEFAULT 0,
                    action_json TEXT,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS notification_preferences (
                    user_id INTEGER PRIMARY KEY,
                    prefs_json TEXT NOT NULL,
                    updated_at INTEGER NOT NULL
                )
                """
            )

        handlers = [
            notif_mod.list_notifications,
            notif_mod.create_notification,
            notif_mod.mark_notification_read,
            notif_mod.mark_all_notifications_read,
            notif_mod.delete_notification,
            notif_mod.clear_notifications,
            notif_mod.get_my_notification_preferences,
            notif_mod.update_my_notification_preferences,
        ]
        for fn in handlers:
            sig = inspect.signature(fn)
            default = sig.parameters["current_user"].default
            self.assertIsInstance(default, dep_marker, f"{fn.__name__} missing Depends")
            self.assertIs(default.dependency, self.auth_mod.get_control_plane_user)

        jwt_tok = self.auth_mod.create_access_token(
            "bob_user", int(self.user_rec["id"]), role="user", token_version=1
        )
        cp_user = self._cp_user_from_jwt(jwt_tok)

        req = types.SimpleNamespace(
            title="Hello",
            message="World",
            variant="info",
            category="system",
            dedupe_key=None,
            action=None,
        )
        created = notif_mod.create_notification(req=req, current_user=cp_user)
        self.assertEqual(created["status"], "ok")
        nid = created["notification"]["id"]

        listed = notif_mod.list_notifications(limit=20, current_user=cp_user)
        self.assertEqual(listed["unread_count"], 1)
        self.assertEqual(notif_mod.mark_notification_read(nid, current_user=cp_user)["status"], "ok")
        self.assertEqual(notif_mod.mark_all_notifications_read(current_user=cp_user)["status"], "ok")
        self.assertEqual(notif_mod.get_my_notification_preferences(current_user=cp_user)["preferences"]["system"], True)
        upd = notif_mod.update_my_notification_preferences(
            types.SimpleNamespace(preferences={"system": False}), current_user=cp_user
        )
        self.assertFalse(upd["preferences"]["system"])
        self.assertEqual(notif_mod.delete_notification(nid, current_user=cp_user)["status"], "ok")
        self.assertEqual(notif_mod.clear_notifications(current_user=cp_user)["status"], "ok")

        # Stream-scoped token must be rejected by get_control_plane_user
        stream_tok = self.auth_mod.create_stream_token("bob_user", int(self.user_rec["id"]), "Media/song.mp3", token_version=1)
        with self.assertRaises(self.auth_mod.HTTPException) as ctx:
            self._cp_user_from_jwt(stream_tok)
        self.assertEqual(ctx.exception.status_code, 403)

        # Revoked token_version must be rejected
        self.db_mod.bump_user_token_version(int(self.user_rec["id"]), db_path=self.db_path)
        with self.assertRaises(self.auth_mod.HTTPException) as ctx2:
            self._cp_user_from_jwt(jwt_tok)
        self.assertEqual(ctx2.exception.status_code, 401)

    def test_ssh_admin_rejects_demoted_stale_jwt_and_accepts_root_async(self):
        fastapi_mod, responses_mod, pydantic_mod, dep_marker, _ = _make_fastapi_pydantic_stubs()
        ssh_mod = _load_fresh(
            "app.routers.ssh",
            {"fastapi": fastapi_mod, "fastapi.responses": responses_mod, "pydantic": pydantic_mod},
        )
        for fn in (
            ssh_mod.get_ssh_config,
            ssh_mod.save_ssh_config,
            ssh_mod.test_ssh_connection,
            ssh_mod.exec_ssh_command,
        ):
            default = inspect.signature(fn).parameters["current_user"].default
            self.assertIsInstance(default, dep_marker)
            self.assertIs(default.dependency, self.auth_mod.require_control_plane_admin)

        stale_admin_jwt = self.auth_mod.create_access_token(
            "alice_admin", int(self.admin_rec["id"]), role="admin", token_version=1
        )
        # Demote alice_admin in DB WITHOUT bumping token_version
        self.db_mod.update_user_role(int(self.admin_rec["id"]), "user", db_path=self.db_path)

        payload = self.auth_mod.verify_access_token(stale_admin_jwt)
        self.assertEqual(payload["role"], "admin")
        with self.assertRaises(ssh_mod.HTTPException) as ctx:
            ssh_mod._require_admin(payload)
        self.assertEqual(ctx.exception.status_code, 403)
        with self.assertRaises(self.auth_mod.HTTPException) as ctx2:
            cp = self._cp_user_from_jwt(stale_admin_jwt)
            self.auth_mod.require_control_plane_admin(cp)
        self.assertEqual(ctx2.exception.status_code, 403)

        # DB role == "root" must be accepted
        root_jwt = self.auth_mod.create_access_token(
            "charlie_root", int(self.root_rec["id"]), role="root", token_version=1
        )
        root_cp = self._cp_user_from_jwt(root_jwt)
        self.auth_mod.require_control_plane_admin(root_cp)
        rec = ssh_mod._require_admin(root_cp)
        self.assertEqual(rec["username"], "charlie_root")

        exec_req = types.SimpleNamespace(
            host="127.0.0.1", port=22, username="root", password=None, command="echo ok", timeout_sec=5
        )
        with patch.object(ssh_mod, "_run_ssh_command", return_value={"ok": True, "stdout": "ok\n", "exit_code": 0}) as mock_run:
            res = asyncio.run(ssh_mod.exec_ssh_command(exec_req, current_user=root_cp))
            self.assertTrue(res["ok"])
            mock_run.assert_called_once()

    def test_stream_tokens_include_current_token_version(self):
        new_tv = self.db_mod.bump_user_token_version(int(self.user_rec["id"]), db_path=self.db_path)
        self.assertGreaterEqual(new_tv, 2)
        bob_jwt = self.auth_mod.create_access_token(
            "bob_user", int(self.user_rec["id"]), role="user", token_version=new_tv
        )
        bob_payload = self.auth_mod.verify_access_token(bob_jwt)

        rauth = importlib.import_module("app.routers.auth")
        resp = rauth.issue_scoped_stream_token(
            types.SimpleNamespace(path="Media/song.mp3"),
            current_user=bob_payload,
        )
        decoded = self.auth_mod.verify_access_token(resp.stream_token)
        self.assertEqual(decoded["tv"], new_tv)
        self.auth_mod.verify_active_jwt_user(
            decoded, allow_stream_scope=True, target_path="Media/song.mp3", db_path=self.db_path
        )

        # Verify storage.py callsites mint tokens with live DB token_version
        rstorage = importlib.import_module("app.routers.storage")
        with patch.object(rstorage, "_storage_dir", return_value=self.storage_dir), \
             patch.object(rstorage, "_db_path", return_value=self.db_path):
            player_resp = rstorage.get_media_player(
                path="Media/song.mp3",
                username=None,
                allowed_disks=None,
                request=None,
                current_user=bob_payload,
            )
            html = getattr(player_resp, "body", b"").decode("utf-8", errors="ignore") or str(getattr(player_resp, "content", ""))
            import re
            m = re.search(r"token=([A-Za-z0-9._-]+)", html)
            self.assertIsNotNone(m, "Expected scoped token in media player HTML")
            p_dec = self.auth_mod.verify_access_token(m.group(1))
            self.assertEqual(p_dec["tv"], new_tv)

            captured = []
            with patch.object(rstorage, "find_active_sse_desktop_target", return_value={"device_id": "desktop-1", "device_name": "PC"}), \
                 patch.object(rstorage, "publish_realtime_event", side_effect=lambda ev, payload, **kw: (captured.append((ev, payload)) or 1)):
                open_res = rstorage.open_item_on_desktop(
                    types.SimpleNamespace(
                        path="Media/song.mp3",
                        device_id="desktop-1",
                        target_username="bob_user",
                        start_seconds=0,
                    ),
                    current_user=bob_payload,
                )
                self.assertTrue(open_res["success"])
                open_tok = captured[-1][1]["stream_token"]
                self.assertEqual(self.auth_mod.verify_access_token(open_tok)["tv"], new_tv)

                share_res = rstorage.share_file_to_desktop_folder(
                    types.SimpleNamespace(
                        path="Media/song.mp3",
                        device_id="desktop-1",
                        target_username="bob_user",
                        is_folder_archive=False,
                    ),
                    current_user=bob_payload,
                )
                self.assertTrue(share_res["success"])
                share_tok = captured[-1][1]["stream_token"]
                self.assertEqual(self.auth_mod.verify_access_token(share_tok)["tv"], new_tv)

    def test_auth_refresh_rate_limit_scoped_per_client_ip(self):
        rauth = importlib.import_module("app.routers.auth")
        req_a = types.SimpleNamespace(client=types.SimpleNamespace(host="10.0.0.10"))
        req_b = types.SimpleNamespace(client=types.SimpleNamespace(host="10.0.0.20"))
        refresh_tok = self.auth_mod.create_refresh_token(
            "bob_user", int(self.user_rec["id"]), role="user", token_version=1
        )
        bad_req = types.SimpleNamespace(refresh_token="invalid.token.val")
        for _ in range(30):
            with self.assertRaises(self.auth_mod.HTTPException) as ctx:
                rauth.refresh_auth_session(bad_req, request=req_a)
            self.assertEqual(ctx.exception.status_code, 401)
        with self.assertRaises(self.auth_mod.HTTPException) as ctx_rl:
            rauth.refresh_auth_session(bad_req, request=req_a)
        self.assertEqual(ctx_rl.exception.status_code, 429)

        # Client B must NOT be blocked by Client A's bucket
        ok_b = rauth.refresh_auth_session(types.SimpleNamespace(refresh_token=refresh_tok), request=req_b)
        self.assertTrue(ok_b.success)

    def test_mobile_share_notifications_completing_guard_and_stream_scope_rejected(self):
        fastapi_mod, responses_mod, pydantic_mod, _, _ = _make_fastapi_pydantic_stubs()
        ms_mod = _load_fresh(
            "app.routers.mobile_share",
            {"fastapi": fastapi_mod, "fastapi.responses": responses_mod, "pydantic": pydantic_mod},
        )
        ms_mod._STAGE_DIR = os.path.join(self._tmp.name, "ms_stage")
        ms_mod._CHUNKS_DIR = os.path.join(ms_mod._STAGE_DIR, ".chunks")
        ms_mod._INDEX_PATH = os.path.join(ms_mod._STAGE_DIR, "index.json")
        os.makedirs(ms_mod._CHUNKS_DIR, exist_ok=True)
        ms_mod._STORE.clear()
        ms_mod._SESSIONS.clear()

        bob_jwt = self.auth_mod.create_access_token(
            "bob_user", int(self.user_rec["id"]), role="user", token_version=1
        )
        bob_payload = self.auth_mod.verify_access_token(bob_jwt)

        # 1. Duplicate in-flight completing=True returns 409
        tid = "xfer_test_0001"
        ms_mod._SESSIONS[tid] = {
            "user": "bob_user",
            "filename": "note.txt",
            "original_name": "note.txt",
            "mime_type": "text/plain",
            "completing": True,
        }
        with self.assertRaises(ms_mod.HTTPException) as ctx409:
            ms_mod.complete_mobile_share(tid, {"total_chunks": 1}, current_user=bob_payload)
        self.assertEqual(ctx409.exception.status_code, 409)

        # 2. Failed complete resets completing=False and emits nothing
        ms_mod._SESSIONS[tid]["completing"] = False
        with self.assertRaises(ms_mod.HTTPException) as ctx400:
            ms_mod.complete_mobile_share(tid, {"total_chunks": 1}, current_user=bob_payload)
        self.assertEqual(ctx400.exception.status_code, 400)
        self.assertFalse(ms_mod._SESSIONS[tid]["completing"])

        # 3. Successful complete calls emit_notification with real user_rec["id"]
        chunk_dir = os.path.join(ms_mod._CHUNKS_DIR, tid)
        os.makedirs(chunk_dir, exist_ok=True)
        with open(os.path.join(chunk_dir, "chunk_000000.part"), "wb") as f:
            f.write(b"hello mobile share")

        emitted = []
        fake_notif = types.ModuleType("app.routers.notifications")
        fake_notif.emit_notification = lambda uid, **kw: emitted.append((uid, kw))
        with patch.dict(sys.modules, {"app.routers.notifications": fake_notif}):
            res = ms_mod.complete_mobile_share(tid, {"total_chunks": 1}, current_user=bob_payload)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(len(emitted), 1)
        self.assertEqual(emitted[0][0], int(self.user_rec["id"]))

        # 4. download_mobile_share_item rejects stream-scoped tokens
        stream_tok = self.auth_mod.create_stream_token("bob_user", int(self.user_rec["id"]), "Media/song.mp3", token_version=1)
        stream_payload = self.auth_mod.verify_access_token(stream_tok)
        with self.assertRaises(self.auth_mod.HTTPException) as ctx403:
            ms_mod.download_mobile_share_item(tid, current_user=stream_payload)
        self.assertEqual(ctx403.exception.status_code, 403)

    def test_system_info_and_vitals_require_control_plane_user(self):
        fastapi_mod, responses_mod, pydantic_mod, dep_marker, _ = _make_fastapi_pydantic_stubs()
        sys_mod = _load_fresh(
            "app.routers.system",
            {"fastapi": fastapi_mod, "fastapi.responses": responses_mod, "pydantic": pydantic_mod},
        )
        for fn in (sys_mod.get_system_info, sys_mod.get_system_vitals):
            sig = inspect.signature(fn)
            self.assertIn("current_user", sig.parameters)
            default = sig.parameters["current_user"].default
            self.assertIsInstance(default, dep_marker)
            self.assertIs(default.dependency, self.auth_mod.get_control_plane_user)

        # /health must remain public (no current_user parameter)
        health_sig = inspect.signature(sys_mod.get_health)
        self.assertNotIn("current_user", health_sig.parameters)


if __name__ == "__main__":
    unittest.main()

"""
Phase 10 Security Hardening (SECH-03) Comprehensive Regression Suite.
Covers:
1. ZimaOS pass-through (password & zimaos_token) permanent bootstrap lock & admin role persistence.
2. DB token_version enforcement (including missing-tv legacy tokens), /refresh, and /logout-all parity.
3. Admin-only enforcement on /api/v1/vms*, POST /api/v1/smb/mode, PUT /api/v1/storage/shares/settings,
   modified public_base_url in POST /api/v1/storage/shares, and explorer.html UI gating.
4. Fail-closed owner-or-admin ACLs across /api/v1/devices*, /api/v1/tasks*, and /api/v1/backup/*
   (including empty-owner fail-closed & dev_server path traversal confinement).
5. Share owner deletion lifecycle: atomic revocation & HTTP 410 fail-closed across share.py & dev_server.
"""

import ast
import hashlib
import importlib
import json
import os
import shutil
import sys
import tempfile
import threading
import types
import unittest
import urllib.error
import urllib.request
from unittest import mock

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import app.auth as app_auth
import app.config as app_config
import app.database as app_db
import app.models as app_models
import app.routers.auth as auth_router
import app.routers.share as share_router
import app.routers.smb as smb_router
import app.routers.storage as storage_router
from app.auth import HTTPException, create_access_token


def _install_fastapi_pydantic_stubs():
    """Install lightweight fastapi/pydantic stubs when not installed so routers can be imported & invoked."""
    keys = (
        "fastapi",
        "fastapi.responses",
        "pydantic",
        "app.models",
        "app.routers.vms",
        "app.routers.tasks",
        "app.routers.devices",
        "app.routers.backup",
    )
    saved = {k: sys.modules.get(k) for k in keys}
    try:
        import fastapi as _fa  # noqa: F401
        has_fastapi = getattr(_fa, "__file__", None) is not None
    except ImportError:
        has_fastapi = False

    if not has_fastapi:
        for mod_name in ("app.routers.vms", "app.routers.tasks", "app.routers.devices", "app.routers.backup"):
            sys.modules.pop(mod_name, None)
        f_mod = types.ModuleType("fastapi")

        class _APIRouter:
            def __init__(self, **kw):
                self.prefix = kw.get("prefix", "")
                self.tags = kw.get("tags", [])
                self.dependencies = kw.get("dependencies", [])

            def get(self, *a, **kw):
                return lambda f: f

            def post(self, *a, **kw):
                return lambda f: f

            def put(self, *a, **kw):
                return lambda f: f

            def delete(self, *a, **kw):
                return lambda f: f

        class _Responses:
            class FileResponse:
                def __init__(self, path=None, filename=None, media_type=None, **kw):
                    self.path = path
                    self.filename = filename
                    self.media_type = media_type

            class StreamingResponse:
                def __init__(self, content=None, status_code=200, headers=None, media_type=None, **kw):
                    self.content = content
                    self.status_code = status_code
                    self.headers = headers or {}
                    self.media_type = media_type

            class HTMLResponse:
                def __init__(self, content="", status_code=200, **kw):
                    self.content = content
                    self.status_code = status_code

        f_mod.APIRouter = _APIRouter
        f_mod.HTTPException = HTTPException
        f_mod.Depends = lambda fn=None: fn
        f_mod.Query = lambda default=None, **kw: default
        f_mod.Header = lambda default=None, **kw: default
        f_mod.File = lambda default=..., **kw: default
        f_mod.Form = lambda default=..., **kw: default
        f_mod.Body = lambda default=..., **kw: default
        f_mod.UploadFile = object
        f_mod.Request = object
        f_mod.Response = object
        f_mod.status = types.SimpleNamespace(
            HTTP_400_BAD_REQUEST=400,
            HTTP_401_UNAUTHORIZED=401,
            HTTP_403_FORBIDDEN=403,
            HTTP_404_NOT_FOUND=404,
            HTTP_409_CONFLICT=409,
            HTTP_410_GONE=410,
            HTTP_413_REQUEST_ENTITY_TOO_LARGE=413,
            HTTP_201_CREATED=201,
        )
        f_mod.responses = _Responses
        sys.modules["fastapi"] = f_mod
        sys.modules["fastapi.responses"] = _Responses

    return saved


def _restore_modules(saved):
    for k, orig in saved.items():
        if orig is None:
            sys.modules.pop(k, None)
        else:
            sys.modules[k] = orig


class _BasePhase10Test(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="myserver_p10_sech_")
        self.data_dir = os.path.join(self.tmp, "data")
        self.storage_dir = os.path.join(self.tmp, "storage")
        self.temp_dir = os.path.join(self.tmp, "temp")
        self.db_path = os.path.join(self.data_dir, "backup_meta.db")
        os.makedirs(self.data_dir, exist_ok=True)
        os.makedirs(self.storage_dir, exist_ok=True)
        os.makedirs(self.temp_dir, exist_ok=True)

        self._orig_cfg = (
            app_config.DATA_DIR,
            app_config.STORAGE_DIR,
            app_config.TEMP_DIR,
            app_config.DB_PATH,
            app_db.DB_PATH,
        )
        app_config.DATA_DIR = self.data_dir
        app_config.STORAGE_DIR = self.storage_dir
        app_config.TEMP_DIR = self.temp_dir
        app_config.DB_PATH = self.db_path
        app_db.DB_PATH = self.db_path

        import dev_server

        self.dev_server = dev_server
        self._orig_dev = (
            dev_server.DATA_DIR,
            dev_server.STORAGE_DIR,
            dev_server.TEMP_DIR,
            dev_server.DB_PATH,
        )
        dev_server.DATA_DIR = self.data_dir
        dev_server.STORAGE_DIR = self.storage_dir
        dev_server.TEMP_DIR = self.temp_dir
        dev_server.DB_PATH = self.db_path

        app_db.init_db(self.db_path)

        self._server = dev_server.ThreadedHTTPServer(("127.0.0.1", 0), dev_server.NativeBackupHandler)
        self.port = self._server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self):
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)

        (
            app_config.DATA_DIR,
            app_config.STORAGE_DIR,
            app_config.TEMP_DIR,
            app_config.DB_PATH,
            app_db.DB_PATH,
        ) = self._orig_cfg
        (
            self.dev_server.DATA_DIR,
            self.dev_server.STORAGE_DIR,
            self.dev_server.TEMP_DIR,
            self.dev_server.DB_PATH,
        ) = self._orig_dev
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _http(self, method, path, body=None, token=None, headers=None, raw_body=None):
        hdrs = dict(headers or {})
        if token:
            hdrs["Authorization"] = f"Bearer {token}"
        data = raw_body
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        req = urllib.request.Request(f"{self.base_url}{path}", data=data, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                raw = resp.read()
                ctype = resp.headers.get("Content-Type", "")
                parsed = json.loads(raw.decode("utf-8")) if "application/json" in ctype else raw.decode("utf-8", errors="ignore")
                return resp.status, parsed, dict(resp.headers)
        except urllib.error.HTTPError as err:
            raw = err.read()
            ctype = err.headers.get("Content-Type", "")
            try:
                parsed = json.loads(raw.decode("utf-8")) if "application/json" in ctype else raw.decode("utf-8", errors="ignore")
            except Exception:
                parsed = raw.decode("utf-8", errors="ignore")
            return err.code, parsed, dict(err.headers)


class TestPhase10AuthBootstrapLockAndTokenVersion(_BasePhase10Test):
    def test_01_zimaos_password_and_token_passthrough_lock_bootstrap_and_persist_admin(self):
        # 1. dev_server ZimaOS password pass-through for 'admin' permanently locks bootstrap
        with mock.patch("dev_server.verify_with_zimaos", return_value=(True, None, {"ok": True})), \
             mock.patch("dev_server.sync_unix_and_samba_user"), \
             mock.patch("dev_server.sync_samba_configuration"):
            st, res, _ = self._http(
                "POST",
                "/api/v1/auth/verify",
                body={"username": "admin", "password": "ZimaPassword!1"},
            )
        self.assertEqual(st, 200)
        self.assertEqual(res["role"], "admin")
        self.assertIn("refresh_token", res)
        tok_1 = res["access_token"]
        ref_1 = res["refresh_token"]

        # Bootstrap status is now locked on both dev_server and FastAPI router
        st_bs, bs_data, _ = self._http("GET", "/api/v1/auth/bootstrap-status")
        self.assertEqual(st_bs, 200)
        self.assertFalse(bs_data["needs_bootstrap"])
        self.assertFalse(auth_router.get_bootstrap_status().needs_bootstrap)

        # POST /api/v1/auth/bootstrap must reject with 403
        st_boot, _, _ = self._http(
            "POST",
            "/api/v1/auth/bootstrap",
            body={"username": "attacker", "password": "Password!1"},
        )
        self.assertEqual(st_boot, 403)
        with self.assertRaises(HTTPException) as ctx_router_boot:
            auth_router.bootstrap_admin(app_models.BootstrapAdminRequest(username="attacker", password="Password!1"))
        self.assertEqual(ctx_router_boot.exception.status_code, 403)

        # Even if SQLite row drifted to 'user', 2nd ZimaOS login, /refresh, and /me preserve & heal 'admin'
        admin_rec = app_db.get_user_by_username("admin", db_path=self.db_path)
        self.assertEqual(admin_rec["role"], "admin")
        app_db.update_user_role(admin_rec["id"], "user", db_path=self.db_path)

        with mock.patch("dev_server.verify_zimaos_token", return_value=(True, "admin")):
            st2, res2, _ = self._http(
                "POST",
                "/api/v1/auth/login-app",
                body={"username": "admin", "zimaos_token": "zima-tok-1"},
            )
        self.assertEqual(st2, 200)
        self.assertEqual(res2["role"], "admin")
        self.assertEqual(app_db.get_user_by_username("admin", db_path=self.db_path)["role"], "admin")

        st_me, me_data, _ = self._http("GET", "/api/v1/auth/me", token=tok_1)
        self.assertEqual(st_me, 200)
        self.assertEqual(me_data["role"], "admin")
        self.assertTrue(me_data["is_admin"])

        st_ref, ref_data, _ = self._http("POST", "/api/v1/auth/refresh", body={"refresh_token": ref_1})
        self.assertEqual(st_ref, 200)
        self.assertEqual(ref_data["role"], "admin")

    def test_02_zimaos_token_only_first_login_locks_bootstrap_without_passwords(self):
        # Fresh DB: zimaos_token pass-through with no password_hash or smb_password_enc still locks bootstrap
        with mock.patch("dev_server.verify_zimaos_token", return_value=(True, "zima_guest")):
            st, res, _ = self._http(
                "POST",
                "/api/v1/auth/verify",
                body={"username": "zima_guest", "zimaos_token": "zima-tok-guest"},
            )
        self.assertEqual(st, 200)
        self.assertEqual(res["role"], "user")

        st_bs, bs_data, _ = self._http("GET", "/api/v1/auth/bootstrap-status")
        self.assertEqual(st_bs, 200)
        self.assertFalse(bs_data["needs_bootstrap"])

        st_boot, _, _ = self._http(
            "POST",
            "/api/v1/auth/bootstrap",
            body={"username": "evil_admin", "password": "Password!1"},
        )
        self.assertEqual(st_boot, 403)

    def test_03_bootstrap_reads_db_token_version_and_logout_all_revokes_dev_and_router_tokens(self):
        # Pre-existing stub row with bumped token_version == 2
        uid = app_db.get_or_create_user("ops_boot", db_path=self.db_path)
        self.assertEqual(app_db.bump_user_token_version(uid, db_path=self.db_path), 2)

        with mock.patch("dev_server.sync_unix_and_samba_user"), \
             mock.patch("dev_server.sync_samba_configuration"):
            st_boot, boot_res, _ = self._http(
                "POST",
                "/api/v1/auth/bootstrap",
                body={"username": "ops_boot", "password": "BootPassword!1"},
            )
        self.assertEqual(st_boot, 200)
        payload = app_auth.verify_access_token(boot_res["access_token"])
        latest_boot = app_db.get_user_by_username("ops_boot", db_path=self.db_path)
        self.assertGreaterEqual(payload["tv"], 2)
        self.assertEqual(payload["tv"], latest_boot["token_version"])

        # Legacy token missing 'tv' works at tv=1 user, fails after logout-all
        alice = app_db.create_or_update_user("alice", password="AlicePass!1", role="user", allowed_disks=["DiskA"], db_path=self.db_path)
        legacy_no_tv_tok = app_auth.create_access_token("alice", alice["id"], role="user", token_version=None)
        alice_v1_tok = app_auth.create_access_token("alice", alice["id"], role="user", token_version=1)

        st_ok, _, _ = self._http("GET", "/api/v1/smb/status", token=legacy_no_tv_tok)
        self.assertEqual(st_ok, 200)

        # Call logout-all on dev_server
        st_lo, lo_res, _ = self._http("POST", "/api/v1/auth/logout-all", body={}, token=alice_v1_tok)
        self.assertEqual(st_lo, 200)
        self.assertEqual(lo_res["token_version"], 2)

        # Both legacy missing-tv token and tv=1 token are now rejected with 401 on dev_server & router
        for revoked_tok in (legacy_no_tv_tok, alice_v1_tok):
            st_rev, _, _ = self._http("GET", "/api/v1/smb/status", token=revoked_tok)
            self.assertEqual(st_rev, 401)
            with self.assertRaises(HTTPException) as ctx_r:
                app_auth.verify_active_jwt_user(app_auth.verify_access_token(revoked_tok), db_path=self.db_path)
            self.assertEqual(ctx_r.exception.status_code, 401)


class TestPhase10ControlPlaneAdminAndOwnershipAcls(_BasePhase10Test):
    def setUp(self):
        super().setUp()
        os.makedirs(os.path.join(self.storage_dir, "DiskA"), exist_ok=True)
        os.makedirs(os.path.join(self.storage_dir, "DiskB"), exist_ok=True)
        with open(os.path.join(self.storage_dir, "DiskA", "a.txt"), "wb") as f:
            f.write(b"alice-data")

        self.admin_u = app_db.create_or_update_user("ops_admin", password="AdminPass!1", role="admin", allowed_disks=[], db_path=self.db_path)
        self.alice_u = app_db.create_or_update_user("alice", password="AlicePass!1", role="user", allowed_disks=["DiskA"], db_path=self.db_path)
        self.bob_u = app_db.create_or_update_user("bob", password="BobPass!1", role="user", allowed_disks=["DiskB"], db_path=self.db_path)

        self.admin_tok = create_access_token("ops_admin", self.admin_u["id"], role="admin", token_version=1)
        self.alice_tok = create_access_token("alice", self.alice_u["id"], role="user", token_version=1)
        self.bob_tok = create_access_token("bob", self.bob_u["id"], role="user", token_version=1)

        self.admin_identity = app_auth.get_control_plane_user(authorization=f"Bearer {self.admin_tok}", token=None)
        self.alice_identity = app_auth.get_control_plane_user(authorization=f"Bearer {self.alice_tok}", token=None)
        self.bob_identity = app_auth.get_control_plane_user(authorization=f"Bearer {self.bob_tok}", token=None)

    def test_01_vms_endpoints_admin_only_on_router_and_dev_server(self):
        saved = _install_fastapi_pydantic_stubs()
        try:
            vms_router = importlib.import_module("app.routers.vms")
            self.assertIn(app_auth.require_control_plane_admin, vms_router.router.dependencies)
        finally:
            _restore_modules(saved)

        with self.assertRaises(HTTPException) as ctx_403:
            app_auth.require_control_plane_admin(self.alice_identity)
        self.assertEqual(ctx_403.exception.status_code, 403)
        self.assertEqual(app_auth.require_control_plane_admin(self.admin_identity)["username"], "ops_admin")

        vm_payload = {"id": "vm_sec_1", "name": "SecVM", "provider": "instabox", "apiKey": "secret_k"}
        # Unauthenticated -> 401
        st, _, _ = self._http("GET", "/api/v1/vms")
        self.assertEqual(st, 401)
        st, _, _ = self._http("POST", "/api/v1/vms", body=vm_payload)
        self.assertEqual(st, 401)

        # Standard user -> 403 on all VM endpoints
        for method, ep, body in (
            ("POST", "/api/v1/vms", vm_payload),
            ("GET", "/api/v1/vms", None),
            ("GET", "/api/v1/vms/vm_sec_1", None),
            ("PUT", "/api/v1/vms/vm_sec_1", {"name": "Hacked"}),
            ("POST", "/api/v1/vms/vm_sec_1/wake", {}),
            ("DELETE", "/api/v1/vms/vm_sec_1", None),
        ):
            code, _, _ = self._http(method, ep, body=body, token=self.alice_tok)
            self.assertEqual(code, 403, f"Expected 403 for non-admin {method} {ep}, got {code}")

        # Admin succeeds
        st_c, _, _ = self._http("POST", "/api/v1/vms", body=vm_payload, token=self.admin_tok)
        self.assertEqual(st_c, 201)
        st_l, list_data, _ = self._http("GET", "/api/v1/vms", token=self.admin_tok)
        self.assertEqual(st_l, 200)
        self.assertEqual(len(list_data["vms"]), 1)
        st_u, _, _ = self._http("PUT", "/api/v1/vms/vm_sec_1", body={"name": "SecVM-2"}, token=self.admin_tok)
        self.assertEqual(st_u, 200)
        st_d, _, _ = self._http("DELETE", "/api/v1/vms/vm_sec_1", token=self.admin_tok)
        self.assertEqual(st_d, 200)

    def test_02_smb_mode_and_public_base_url_admin_only_plus_explorer_html_gating(self):
        # Non-admin GET /smb/status and /smb/shares remain 200, POST /smb/mode -> 403
        st_s, _, _ = self._http("GET", "/api/v1/smb/status", token=self.alice_tok)
        self.assertEqual(st_s, 200)
        st_sh, _, _ = self._http("GET", "/api/v1/smb/shares", token=self.alice_tok)
        self.assertEqual(st_sh, 200)
        st_m, _, _ = self._http(
            "POST",
            "/api/v1/smb/mode",
            body={"mode": "backend", "username": "alice", "password": "AlicePass!1"},
            token=self.alice_tok,
        )
        self.assertEqual(st_m, 403)

        # Public Base URL: PUT /shares/settings & modified public_base_url in POST /shares -> 403 for non-admin
        st_put_403, _, _ = self._http(
            "PUT",
            "/api/v1/storage/shares/settings",
            body={"public_base_url": "https://attacker.example.com"},
            token=self.alice_tok,
        )
        self.assertEqual(st_put_403, 403)

        st_post_403, _, _ = self._http(
            "POST",
            "/api/v1/storage/shares",
            body={"path": "DiskA/a.txt", "public_base_url": "https://attacker.example.com"},
            token=self.alice_tok,
        )
        self.assertEqual(st_post_403, 403)

        # Admin can set public_base_url, and Alice can share without changing it
        st_put_200, put_data, _ = self._http(
            "PUT",
            "/api/v1/storage/shares/settings",
            body={"public_base_url": "https://nas.example.com/"},
            token=self.admin_tok,
        )
        self.assertEqual(st_put_200, 200)
        self.assertEqual(put_data["public_base_url"], "https://nas.example.com")

        st_post_ok, post_data, _ = self._http(
            "POST",
            "/api/v1/storage/shares",
            body={"path": "DiskA/a.txt"},
            token=self.alice_tok,
        )
        self.assertEqual(st_post_ok, 200)
        self.assertEqual(post_data["share"]["share_url"], f"https://nas.example.com/s/{post_data['share']['token']}")

        # Storage AST invariant
        storage_path = os.path.join(BACKEND_DIR, "app", "routers", "storage.py")
        with open(storage_path, "r", encoding="utf-8") as f:
            tree = ast.parse(f.read())
        bad = [
            n.name for n in tree.body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
            and any("router." in ast.unparse(d) for d in n.decorator_list)
            and not any("Depends(get_current_user)" in ast.unparse(d) for d in n.args.defaults)
        ]
        self.assertEqual(bad, ["get_storage_explorer_page"])

        # explorer.html SECH-03 strict admin-only DOM omission check
        explorer_path = os.path.join(BACKEND_DIR, "app", "templates", "explorer.html")
        with open(explorer_path, "r", encoding="utf-8") as f:
            html_src = f.read()
        self.assertIn('id="adminNavSlot"', html_src)
        self.assertIn('id="shareBaseUrlSlot"', html_src)
        self.assertIn('id="managerBaseUrlSlot"', html_src)
        self.assertIn("if (currentUserIsAdmin === true", html_src)
        self.assertIn("adminSlot.innerHTML = ''", html_src)
        self.assertIn("shareSlot.innerHTML = ''", html_src)
        self.assertIn("mgrSlot.innerHTML = ''", html_src)
        self.assertNotIn("shareBaseInput.disabled", html_src)

    def test_03_devices_tasks_and_backup_owner_acl_router_and_dev_server(self):
        saved = _install_fastapi_pydantic_stubs()
        try:
            devices_router = importlib.import_module("app.routers.devices")
            tasks_router = importlib.import_module("app.routers.tasks")
            backup_router = importlib.import_module("app.routers.backup")

            # 1. Devices anti-spoof & anti-hijack on router
            devices_router.register_device(
                app_models.DeviceRegisterRequest(
                    device_id="dev_bob",
                    device_name="Bob PC",
                    device_type="windows",
                    app_version="3.8.0",
                    username="bob",
                ),
                caller=self.bob_identity,
            )
            # Alice cannot register with spoofed username or hijack dev_bob
            with self.assertRaises(HTTPException) as ctx_d_spoof:
                devices_router.register_device(
                    app_models.DeviceRegisterRequest(
                        device_id="dev_alice_new",
                        device_name="Fake",
                        device_type="windows",
                        app_version="3.8.0",
                        username="bob",
                    ),
                    caller=self.alice_identity,
                )
            self.assertEqual(ctx_d_spoof.exception.status_code, 403)

            with self.assertRaises(HTTPException) as ctx_d_hijack:
                devices_router.register_device(
                    app_models.DeviceRegisterRequest(
                        device_id="dev_bob",
                        device_name="Hijacked",
                        device_type="windows",
                        app_version="3.8.0",
                        username="alice",
                    ),
                    caller=self.alice_identity,
                )
            self.assertEqual(ctx_d_hijack.exception.status_code, 403)

            with self.assertRaises(HTTPException) as ctx_hb:
                devices_router.heartbeat_device(
                    app_models.DeviceHeartbeatRequest(device_id="dev_bob"),
                    caller=self.alice_identity,
                )
            self.assertEqual(ctx_hb.exception.status_code, 403)

            with self.assertRaises(HTTPException) as ctx_del_d:
                devices_router.delete_device("dev_bob", caller=self.alice_identity)
            self.assertEqual(ctx_del_d.exception.status_code, 403)

            # list_devices ignores ?username=bob spoofing for Alice
            self.assertEqual(devices_router.list_devices(username="bob", caller=self.alice_identity), [])

            # 2. Tasks anti-spoof & ownership on router
            devices_router.register_device(
                app_models.DeviceRegisterRequest(
                    device_id="dev_alice",
                    device_name="Alice PC",
                    device_type="windows",
                    app_version="3.8.0",
                    username="alice",
                ),
                caller=self.alice_identity,
            )
            tasks_router.create_or_update_task(
                app_models.TaskCreateRequest(
                    task_id="task_bob",
                    device_id="dev_bob",
                    task_name="Bob Task",
                    target_folder="DiskB/Backups",
                    sync_mode="one_way",
                    username="bob",
                ),
                caller=self.bob_identity,
            )
            # Alice cannot create task for bob, overwrite task_bob, or attach to dev_bob
            for bad_task in (
                app_models.TaskCreateRequest(task_id="t_x", device_id="dev_alice", task_name="X", target_folder="DiskA", username="bob"),
                app_models.TaskCreateRequest(task_id="task_bob", device_id="dev_alice", task_name="X", target_folder="DiskA", username="alice"),
                app_models.TaskCreateRequest(task_id="t_y", device_id="dev_bob", task_name="Y", target_folder="DiskA", username="alice"),
            ):
                with self.assertRaises(HTTPException) as ctx_t403:
                    tasks_router.create_or_update_task(bad_task, caller=self.alice_identity)
                self.assertEqual(ctx_t403.exception.status_code, 403)

            self.assertEqual(tasks_router.list_tasks(username="bob", caller=self.alice_identity), [])
            with self.assertRaises(HTTPException) as ctx_gt:
                tasks_router.get_task("task_bob", caller=self.alice_identity)
            self.assertEqual(ctx_gt.exception.status_code, 403)
            with self.assertRaises(HTTPException) as ctx_dt:
                tasks_router.delete_task("task_bob", caller=self.alice_identity)
            self.assertEqual(ctx_dt.exception.status_code, 403)

            # 3. Backup empty-owner fail-closed & cross-user 403 on router
            app_db.upsert_task("task_orphan", "dev_bob", "Orphan", "DiskB/Orphan", username="", db_path=self.db_path)
            alice_jwt = {"sub": "alice", "uid": self.alice_u["id"], "role": "user", "tv": 1}
            admin_jwt = {"sub": "ops_admin", "uid": self.admin_u["id"], "role": "admin", "tv": 1}
            for tid in ("task_bob", "task_orphan"):
                with self.assertRaises(HTTPException) as ctx_bf:
                    backup_router.list_files(task_id=tid, current_user=alice_jwt)
                self.assertEqual(ctx_bf.exception.status_code, 403)
            # Admin can still access empty-owner task
            self.assertEqual(backup_router.list_files(task_id="task_orphan", current_user=admin_jwt).task_id, "task_orphan")
        finally:
            _restore_modules(saved)

        # 4. Live dev_server HTTP parity for devices, tasks, backup (incl. empty-owner & path traversal)
        self.assertEqual(self._http("GET", "/api/v1/devices")[0], 401)
        self.assertEqual(self._http("GET", "/api/v1/tasks")[0], 401)
        self.assertEqual(self._http("GET", "/api/v1/backup/files?task_id=task_bob")[0], 401)

        self.assertEqual(
            self._http("POST", "/api/v1/devices/register", body={"device_id": "dev_bob", "device_name": "X"}, token=self.alice_tok)[0],
            403,
        )
        self.assertEqual(
            self._http("POST", "/api/v1/devices/heartbeat", body={"device_id": "dev_bob"}, token=self.alice_tok)[0],
            403,
        )
        self.assertEqual(self._http("DELETE", "/api/v1/devices/dev_bob", token=self.alice_tok)[0], 403)
        st_ld, devs_alice, _ = self._http("GET", "/api/v1/devices?username=bob", token=self.alice_tok)
        self.assertEqual(st_ld, 200)
        self.assertEqual([d["device_id"] for d in devs_alice], ["dev_alice"])

        st_lt, tasks_alice, _ = self._http("GET", "/api/v1/tasks?username=bob", token=self.alice_tok)
        self.assertEqual(st_lt, 200)
        self.assertEqual(tasks_alice, [])
        self.assertEqual(self._http("GET", "/api/v1/tasks/task_bob", token=self.alice_tok)[0], 403)
        self.assertEqual(self._http("DELETE", "/api/v1/tasks/task_bob", token=self.alice_tok)[0], 403)

        # Backup endpoints on dev_server: cross-user & empty-owner -> 403
        for tid in ("task_bob", "task_orphan"):
            self.assertEqual(self._http("GET", f"/api/v1/backup/files?task_id={tid}", token=self.alice_tok)[0], 403)
            self.assertEqual(
                self._http("POST", "/api/v1/backup/check-hashes", body={"task_id": tid, "files": []}, token=self.alice_tok)[0],
                403,
            )
            self.assertEqual(
                self._http(
                    "POST",
                    "/api/v1/backup/init-upload",
                    body={"task_id": tid, "relative_path": "f.txt", "file_size": 1, "file_hash": "00" * 32, "total_chunks": 1},
                    token=self.alice_tok,
                )[0],
                403,
            )

        # Path traversal guard on dev_server backup init-upload & download-file
        self._http(
            "POST",
            "/api/v1/tasks",
            body={"task_id": "task_alice", "device_id": "dev_alice", "task_name": "AliceT", "target_folder": "DiskA/Bak"},
            token=self.alice_tok,
        )
        st_trav_up, _, _ = self._http(
            "POST",
            "/api/v1/backup/init-upload",
            body={"task_id": "task_alice", "relative_path": "../../etc/passwd", "file_size": 5, "file_hash": "11" * 32, "total_chunks": 1},
            token=self.alice_tok,
        )
        self.assertEqual(st_trav_up, 400)

        with app_db.get_db(self.db_path) as conn:
            cur = conn.execute(
                "INSERT INTO files (task_id, relative_path, file_size, file_hash, modified_time, storage_path, status) "
                "VALUES (?, ?, ?, ?, ?, ?, 'active')",
                ("task_alice", "escape.txt", 10, hashlib.sha256(b"x").hexdigest(), 1, "../../etc/passwd"),
            )
            bad_file_id = cur.lastrowid
        st_trav_dl, _, _ = self._http("GET", f"/api/v1/backup/download-file?file_id={bad_file_id}", token=self.alice_tok)
        self.assertEqual(st_trav_dl, 400)


class TestPhase10PublicShareOwnerDeletionLifecycle(_BasePhase10Test):
    def test_01_deleting_share_owner_revokes_shares_and_returns_410(self):
        os.makedirs(os.path.join(self.storage_dir, "DiskA"), exist_ok=True)
        with open(os.path.join(self.storage_dir, "DiskA", "doc.txt"), "wb") as f:
            f.write(b"hello-world")

        admin_u = app_db.create_or_update_user("admin", password="AdminPass!1", role="admin", allowed_disks=[], db_path=self.db_path)
        alice_u = app_db.create_or_update_user("alice", password="AlicePass!1", role="user", allowed_disks=["DiskA"], db_path=self.db_path)
        admin_tok = create_access_token("admin", admin_u["id"], role="admin", token_version=1)

        s1 = app_db.create_public_share(
            owner_username="alice",
            owner_user_id=alice_u["id"],
            target_path="DiskA/doc.txt",
            is_dir=False,
            label="Doc 1",
            db_path=self.db_path,
        )
        s2 = app_db.create_public_share(
            owner_username="alice",
            owner_user_id=alice_u["id"],
            target_path="DiskA/doc.txt",
            is_dir=False,
            label="Doc 2",
            db_path=self.db_path,
        )

        self.assertEqual(self._http("GET", f"/s/{s1['token']}")[0], 200)
        self.assertEqual(self._http("GET", f"/api/v1/share/{s1['token']}/meta")[0], 200)

        # Delete alice via dev_server DELETE /api/v1/auth/users/{id}
        with mock.patch("dev_server.remove_unix_and_samba_user"), \
             mock.patch("dev_server.sync_samba_configuration"):
            st_del, _, _ = self._http("DELETE", f"/api/v1/auth/users/{alice_u['id']}", token=admin_tok)
        self.assertEqual(st_del, 200)

        # Both shares must be marked revoked in SQLite and return 410 on /s/{token} & /api/v1/share/{token}/meta
        self.assertEqual(app_db.get_public_share(s1["token"], db_path=self.db_path)["revoked"], 1)
        self.assertEqual(app_db.get_public_share(s2["token"], db_path=self.db_path)["revoked"], 1)
        self.assertEqual(self._http("GET", f"/s/{s1['token']}")[0], 410)
        self.assertEqual(self._http("GET", f"/api/v1/share/{s1['token']}/meta")[0], 410)
        self.assertEqual(self._http("GET", f"/api/v1/share/{s1['token']}/download")[0], 410)
        self.assertEqual(self._http("POST", f"/api/v1/share/{s1['token']}/auth", body={})[0], 410)

        # Even if a share wasn't flagged revoked=1 and its owner row was removed from SQLite, fail closed with 410
        bob_u = app_db.create_or_update_user("bob", password="BobPass!1", role="user", allowed_disks=["DiskA"], db_path=self.db_path)
        s_bob = app_db.create_public_share(
            owner_username="bob",
            owner_user_id=bob_u["id"],
            target_path="DiskA/doc.txt",
            is_dir=False,
            label="Bob Doc",
            db_path=self.db_path,
        )
        with app_db.get_db(self.db_path) as conn:
            conn.execute("DELETE FROM users WHERE id = ?", (bob_u["id"],))
        app_db._invalidate_user_cache(self.db_path, user_id=bob_u["id"], username="bob")

        self.assertEqual(self._http("GET", f"/s/{s_bob['token']}")[0], 410)
        self.assertEqual(self._http("GET", f"/api/v1/share/{s_bob['token']}/meta")[0], 410)
        with self.assertRaises(HTTPException) as ctx_410:
            share_router.load_active_share_or_raise(s_bob["token"], db_path=self.db_path)
        self.assertEqual(ctx_410.exception.status_code, 410)


if __name__ == "__main__":
    unittest.main()

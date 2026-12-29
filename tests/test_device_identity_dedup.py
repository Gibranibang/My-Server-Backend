import importlib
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

    class _FakeBaseModel:
        def __init__(self, **kw):
            for k, v in kw.items():
                setattr(self, k, v)

    fastapi_mod.APIRouter = _FakeRouter
    fastapi_mod.Depends = lambda fn=None: _DependsMarker(fn)
    fastapi_mod.HTTPException = _FakeHTTPException
    fastapi_mod.Query = lambda default=None, **kw: default
    fastapi_mod.Request = object
    fastapi_mod.status = _FakeStatus
    pydantic_mod.BaseModel = _FakeBaseModel
    pydantic_mod.Field = lambda default=None, **kw: default
    return fastapi_mod, pydantic_mod


class _FakeReq:
    def __init__(self, **kwargs):
        self.model_fields_set = set(kwargs.keys())
        for k, v in kwargs.items():
            setattr(self, k, v)


class _FakeHttpRequest:
    def __init__(self, ip="192.168.1.50", ua="Mozilla/5.0 (Windows NT 10.0) Chrome/130.0", headers=None):
        self.client = types.SimpleNamespace(host=ip)
        h = {"user-agent": ua}
        if headers:
            h.update(headers)
        self.headers = h


class TestDeviceIdentityDedup(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmp.name, "test.db")
        self.db_mod = importlib.import_module("app.database")
        self.cfg_mod = importlib.import_module("app.config")
        self._orig_db = self.db_mod.DB_PATH
        self._orig_cfg_db = self.cfg_mod.DB_PATH
        self.db_mod.DB_PATH = self.db_path
        self.cfg_mod.DB_PATH = self.db_path
        self.db_mod.init_db(self.db_path)

        self.algitha = self.db_mod.create_or_update_user(
            "algitha", "StrongPass1!", role="admin", allowed_disks=[], db_path=self.db_path
        )
        self.budi = self.db_mod.create_or_update_user(
            "budi", "StrongPass2!", role="user", allowed_disks=[], db_path=self.db_path
        )

        self._orig_devices_mod = sys.modules.get("app.routers.devices")
        self._orig_tasks_mod = sys.modules.get("app.routers.tasks")
        fastapi_mod, pydantic_mod = _make_fastapi_pydantic_stubs()
        self._patches = patch.dict(sys.modules, {"fastapi": fastapi_mod, "pydantic": pydantic_mod})
        self._patches.start()
        sys.modules.pop("app.routers.devices", None)
        sys.modules.pop("app.routers.tasks", None)
        self.devices_mod = importlib.import_module("app.routers.devices")
        self.tasks_mod = importlib.import_module("app.routers.tasks")
        self.devices_mod._current_db_path = lambda: self.db_path
        self.tasks_mod.DB_PATH = self.db_path
        self.http_exc = self.devices_mod.HTTPException

        self.algitha_caller = {
            "username": "algitha",
            "user_id": int(self.algitha["id"]),
            "is_admin": True,
            "role": "admin",
            "allowed_disks": [],
        }
        self.budi_caller = {
            "username": "budi",
            "user_id": int(self.budi["id"]),
            "is_admin": False,
            "role": "user",
            "allowed_disks": [],
        }

    def tearDown(self):
        routers_pkg = importlib.import_module("app.routers")
        if self._orig_devices_mod is not None:
            sys.modules["app.routers.devices"] = self._orig_devices_mod
            setattr(routers_pkg, "devices", self._orig_devices_mod)
        else:
            sys.modules.pop("app.routers.devices", None)
        if self._orig_tasks_mod is not None:
            sys.modules["app.routers.tasks"] = self._orig_tasks_mod
            setattr(routers_pkg, "tasks", self._orig_tasks_mod)
        else:
            sys.modules.pop("app.routers.tasks", None)
        self._patches.stop()
        self.db_mod.DB_PATH = self._orig_db
        self.cfg_mod.DB_PATH = self._orig_cfg_db
        self._tmp.cleanup()

    def test_admin_user_without_username_uses_own_account_not_phantom_admin(self):
        req = _FakeReq(
            device_id="web-algitha-chrome-1",
            device_name="Windows PC",
            device_type="windows",
            app_version="3.8.4",
            channel="web_session",
            browser_name="Chrome",
            device_fingerprint="fp1-1111222233334444",
        )
        res = self.devices_mod.register_device(
            req,
            request=_FakeHttpRequest(ip="192.168.1.10"),
            caller=self.algitha_caller,
        )
        self.assertEqual(res.username, "algitha")
        self.assertIsNone(self.db_mod.get_user_by_username("admin", db_path=self.db_path))

        # Task creation by admin without explicit username also uses algitha, not "admin"
        treq = _FakeReq(
            task_id="task_alg_1",
            device_id=res.device_id,
            task_name="Algitha Backup",
            target_folder="DiskA/Bak",
            sync_mode="one_way",
        )
        tres = self.tasks_mod.create_or_update_task(treq, caller=self.algitha_caller)
        self.assertEqual(tres.username, "algitha")

        # Explicitly registering for non-existent user fails with 404 (never creates phantom user)
        bad_req = _FakeReq(
            device_id="web-ghost-1",
            device_name="Ghost PC",
            device_type="windows",
            app_version="3.8.4",
            username="ghost_user",
        )
        with self.assertRaises(self.http_exc) as ctx:
            self.devices_mod.register_device(bad_req, request=_FakeHttpRequest(), caller=self.algitha_caller)
        self.assertEqual(ctx.exception.status_code, 404)

    def test_cross_browser_same_fingerprint_different_ips_merge_and_preserve_browsers(self):
        fp = "fp1-aaaabbbbccccdddd"
        r1 = self.devices_mod.register_device(
            _FakeReq(
                device_id="web-alg-chrome",
                device_name="Chrome (Windows)",
                device_type="windows",
                app_version="3.8.4",
                channel="web_session",
                browser_name="Chrome",
                device_fingerprint=fp,
            ),
            request=_FakeHttpRequest(ip="192.168.1.20", ua="Mozilla/5.0 (Windows NT 10.0) Chrome/130.0"),
            caller=self.algitha_caller,
        )
        r2 = self.devices_mod.register_device(
            _FakeReq(
                device_id="web-alg-firefox",
                device_name="Firefox (Windows)",
                device_type="windows",
                app_version="3.8.4",
                channel="web_session",
                browser_name="Firefox",
                device_fingerprint=fp,
            ),
            request=_FakeHttpRequest(ip="10.126.126.9", ua="Mozilla/5.0 (Windows NT 10.0) Firefox/132.0"),
            caller=self.algitha_caller,
        )
        self.assertEqual(r1.device_id, r2.device_id)
        self.assertEqual(r2.device_name, "Windows PC")
        browsers = r2.channels["web_session"]["browsers"]
        self.assertIn("Chrome", browsers)
        self.assertIn("Firefox", browsers)
        self.assertEqual(len(self.devices_mod.list_devices(username=None, caller=self.algitha_caller)), 1)

    def test_distinct_fingerprints_stay_separate_same_user(self):
        self.devices_mod.register_device(
            _FakeReq(
                device_id="web-alg-pc1",
                device_name="Windows PC",
                device_type="windows",
                app_version="3.8.4",
                channel="web_session",
                browser_name="Chrome",
                device_fingerprint="fp1-1111111111111111",
            ),
            request=_FakeHttpRequest(ip="192.168.1.50"),
            caller=self.algitha_caller,
        )
        self.devices_mod.register_device(
            _FakeReq(
                device_id="web-alg-pc2",
                device_name="Windows PC",
                device_type="windows",
                app_version="3.8.4",
                channel="web_session",
                browser_name="Chrome",
                device_fingerprint="fp1-2222222222222222",
            ),
            request=_FakeHttpRequest(ip="192.168.1.50"),
            caller=self.algitha_caller,
        )
        listed = self.devices_mod.list_devices(username=None, caller=self.algitha_caller)
        self.assertEqual(len(listed), 2)

    def test_shared_ip_between_two_real_users_stays_isolated(self):
        self.devices_mod.register_device(
            _FakeReq(
                device_id="web-alg-sharedip",
                device_name="Windows PC",
                device_type="windows",
                app_version="3.8.4",
                channel="web_session",
                device_fingerprint="fp1-aaaa000011112222",
            ),
            request=_FakeHttpRequest(ip="203.0.113.10"),
            caller=self.algitha_caller,
        )
        self.devices_mod.register_device(
            _FakeReq(
                device_id="web-budi-sharedip",
                device_name="Mac",
                device_type="macos",
                app_version="3.8.4",
                channel="web_session",
                device_fingerprint="fp1-bbbb000011112222",
            ),
            request=_FakeHttpRequest(ip="203.0.113.10"),
            caller=self.budi_caller,
        )
        removed = self.db_mod.deduplicate_devices_by_ip(self.db_path)
        self.assertEqual(removed, 0)
        all_devs = self.devices_mod.list_devices(username=None, caller=self.algitha_caller)
        self.assertEqual({d.username for d in all_devs}, {"algitha", "budi"})
        self.assertEqual(len(all_devs), 2)

    def test_phantom_passwordless_admin_device_is_reclaimed_by_real_user(self):
        phantom_uid = self.db_mod.get_or_create_user("admin", db_path=self.db_path)
        self.db_mod.upsert_device(
            device_id="web-old-phantom",
            user_id=phantom_uid,
            device_name="Chrome (Windows)",
            device_type="windows",
            app_version="3.7.0",
            db_path=self.db_path,
            ip_address="192.168.1.77",
            channel="web_session",
            channel_meta={"browser": "Chrome", "client": "Chrome (Windows)"},
        )
        self.devices_mod.register_device(
            _FakeReq(
                device_id="web-alg-real",
                device_name="Windows PC",
                device_type="windows",
                app_version="3.8.4",
                channel="web_session",
                browser_name="Firefox",
                device_fingerprint="fp1-cccc999988887777",
            ),
            request=_FakeHttpRequest(ip="192.168.1.77"),
            caller=self.algitha_caller,
        )
        listed = self.devices_mod.list_devices(username=None, caller=self.algitha_caller)
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0].username, "algitha")
        self.assertIn("Chrome", listed[0].channels["web_session"]["browsers"])
        self.assertIn("Firefox", listed[0].channels["web_session"]["browsers"])

    def test_admin_caller_sending_legacy_admin_username_uses_own_account(self):
        res = self.devices_mod.register_device(
            _FakeReq(
                device_id="desktop-alg-legacy-1",
                device_name="Gibranibang",
                device_type="windows",
                app_version="5.6.5",
                username="admin",
                channel="desktop_agent",
                device_fingerprint="fp1-dddd111122223333",
            ),
            request=_FakeHttpRequest(ip="192.168.1.19"),
            caller=self.algitha_caller,
        )
        self.assertEqual(res.username, "algitha")
        self.assertIsNone(self.db_mod.get_user_by_username("admin", db_path=self.db_path))

    def test_heartbeat_reclaims_admin_owned_desktop_device(self):
        adm_user = self.db_mod.create_or_update_user(
            "admin", "AdminPass9!", role="admin", allowed_disks=[], db_path=self.db_path
        )
        self.db_mod.upsert_device(
            device_id="desktop-alg-hb-1",
            user_id=int(adm_user["id"]),
            device_name="Gibranibang",
            device_type="windows",
            app_version="5.6.4",
            db_path=self.db_path,
            ip_address="192.168.1.19",
            channel="desktop_agent",
        )
        self.db_mod.upsert_task(
            task_id="task_hb_adm",
            device_id="desktop-alg-hb-1",
            task_name="Auto Backup",
            target_folder="DiskA/Bak",
            sync_mode="one_way",
            username="admin",
            db_path=self.db_path,
        )
        hb_res = self.devices_mod.heartbeat_device(
            _FakeReq(device_id="desktop-alg-hb-1", ip_address="192.168.1.19", channel="desktop_agent"),
            request=_FakeHttpRequest(ip="192.168.1.19", headers={"X-MyServer-Device-Id": "desktop-alg-hb-1"}),
            caller=self.algitha_caller,
        )
        self.assertEqual(hb_res["status"], "ok")
        listed = self.devices_mod.list_devices(username=None, caller=self.algitha_caller)
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0].username, "algitha")
        with self.db_mod.get_db(self.db_path) as conn:
            t_row = conn.execute("SELECT username FROM backup_tasks WHERE task_id = 'task_hb_adm'").fetchone()
        self.assertEqual(t_row["username"], "algitha")

    def test_pass0_migrates_backup_task_linked_phantom_admin_device(self):
        phantom_uid = self.db_mod.get_or_create_user("admin", db_path=self.db_path)
        self.db_mod.upsert_device(
            device_id="android-phantom-linked",
            user_id=phantom_uid,
            device_name="Phone A",
            device_type="android",
            app_version="1.8.3",
            db_path=self.db_path,
            ip_address="192.168.1.210",
            mac_address="AA:BB:CC:DD:EE:11",
            channel="android_backup",
        )
        self.db_mod.upsert_task(
            task_id="task_ph_1",
            device_id="android-phantom-linked",
            task_name="Camera Backup",
            target_folder="DiskA/Photos",
            sync_mode="one_way",
            username="admin",
            db_path=self.db_path,
        )
        # Insert second row directly to exercise Pass 0 of deduplicate_devices_by_ip()
        # (upsert_device would otherwise fold the phantom row inline).
        with self.db_mod.get_db(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO devices (device_id, user_id, device_name, device_type, app_version, ip_address, mac_address, known_ips, channels, last_seen)
                VALUES (?, ?, ?, ?, ?, ?, ?, '[]', '{}', CURRENT_TIMESTAMP)
                """,
                ("android-algitha-real", int(self.algitha["id"]), "Phone A", "android", "1.8.4", "192.168.1.210", "AA:BB:CC:DD:EE:11"),
            )
        removed = self.db_mod.deduplicate_devices_by_ip(self.db_path)
        self.assertGreaterEqual(removed, 1)
        listed = self.devices_mod.list_devices(username=None, caller=self.algitha_caller)
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0].device_id, "android-algitha-real")
        self.assertEqual(listed[0].username, "algitha")
        with self.db_mod.get_db(self.db_path) as conn:
            t_row = conn.execute("SELECT device_id, username FROM backup_tasks WHERE task_id = 'task_ph_1'").fetchone()
        self.assertEqual(t_row["device_id"], "android-algitha-real")
        self.assertEqual(t_row["username"], "algitha")


if __name__ == "__main__":
    unittest.main()

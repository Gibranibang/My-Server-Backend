import os
import tempfile
import unittest
from unittest import mock

import app.config as app_config
import app.database as app_db
from app.models import DeviceRegisterRequest
from app.routers.devices import (
    delete_device,
    list_devices,
    record_authenticated_client_device,
    register_device,
)
from app.routers.storage import OpenOnDesktopRequest, open_item_on_desktop


class TestPhase45UnifiedEcosystem(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "myserver.db")
        self.storage_dir = os.path.join(self.tmp.name, "storage")
        os.makedirs(os.path.join(self.storage_dir, "DATA", "Docs"), exist_ok=True)
        with open(os.path.join(self.storage_dir, "DATA", "Docs", "notes.txt"), "w", encoding="utf-8") as fh:
            fh.write("hello")
        self._orig_cfg_db = app_config.DB_PATH
        self._orig_db_path = app_db.DB_PATH
        self._orig_storage = app_config.STORAGE_DIR
        app_config.DB_PATH = self.db_path
        app_db.DB_PATH = self.db_path
        app_config.STORAGE_DIR = self.storage_dir
        app_db.init_db(self.db_path)

    def tearDown(self):
        app_config.DB_PATH = self._orig_cfg_db
        app_db.DB_PATH = self._orig_db_path
        app_config.STORAGE_DIR = self._orig_storage
        self.tmp.cleanup()

    def test_single_physical_pc_unifies_desktop_web_and_smb_into_one_multichannel_entry(self):
        uid = int(app_db.get_or_create_user("admin", db_path=self.db_path, default_role="admin"))
        caller = {"username": "admin", "user_id": uid, "is_admin": True}

        # 1. Desktop Agent registers with LAN IP + EasyTier mesh IP + MAC + SMB drive
        reg = DeviceRegisterRequest(
            device_id="desktop-aabbcc112233",
            device_name="Alpha-Workstation",
            device_type="windows",
            app_version="4.9.6",
            username="admin",
            ip_address="192.168.1.22",
            mac_address="14:AC:60:EA:8C:FA",
            known_ips=["192.168.1.22", "10.144.0.5"],
            channel="desktop_agent",
            smb_drive="Z:",
            route="EasyTier",
        )
        res = register_device(reg, request=None, caller=caller)
        self.assertEqual(res.device_id, "desktop-aabbcc112233")
        self.assertIn("desktop_agent", res.channels)
        self.assertEqual(res.channels["desktop_agent"].get("smb_drive"), "Z:")

        # 2. Web Explorer calls API over tunnel IP with X-MyServer-Device-Id header
        class _WebReq:
            headers = {
                "user-agent": "Mozilla/5.0 (Windows NT 10.0) Edg/131.0",
                "x-real-ip": "104.21.10.5",
                "x-myserver-device-id": "desktop-aabbcc112233",
            }
            client = None

        record_authenticated_client_device(uid, "admin", _WebReq(), db_path=self.db_path)

        # 3. SMB client connects over EasyTier mesh IP (10.144.0.5)
        app_db.upsert_device(
            device_id="smb-1-deadbeef00",
            user_id=uid,
            device_name="ALPHA-PC (SMB)",
            device_type="smb",
            app_version="SMB",
            db_path=self.db_path,
            ip_address="10.144.0.5",
            channel="smb",
            channel_meta={"machine": "ALPHA-PC", "ip": "10.144.0.5"},
            known_ips=["10.144.0.5"],
        )

        devs = list_devices(username=None, caller=caller)
        self.assertEqual(len(devs), 1)
        d = devs[0]
        self.assertEqual(d.device_id, "desktop-aabbcc112233")
        self.assertEqual(d.device_name, "Alpha-Workstation")
        self.assertEqual(d.app_version, "4.9.6")
        self.assertIn("desktop_agent", d.channels)
        self.assertIn("web_session", d.channels)
        self.assertIn("smb", d.channels)
        self.assertIn("192.168.1.22", d.known_ips)
        self.assertIn("10.144.0.5", d.known_ips)
        self.assertIn("104.21.10.5", d.known_ips)

    def test_delete_device_broadcasts_device_revoked_sse(self):
        uid = int(app_db.get_or_create_user("admin", db_path=self.db_path, default_role="admin"))
        caller = {"username": "admin", "user_id": uid, "is_admin": True}
        app_db.upsert_device("desktop-revoke1", uid, "Laptop", "windows", "4.9.6", db_path=self.db_path)

        with mock.patch("app.routers.devices.publish_realtime_event", return_value=1) as pub_mock:
            out = delete_device("desktop-revoke1", caller=caller)

        self.assertEqual(out["status"], "ok")
        pub_mock.assert_called_once_with(
            "device_revoked",
            {"device_id": "desktop-revoke1", "username": "admin"},
            target_username="admin",
        )

    def test_open_on_desktop_enforces_acl_and_broadcasts_sse(self):
        app_db.get_or_create_user("admin", db_path=self.db_path, default_role="admin")
        current_user = {"sub": "admin", "role": "admin", "allowed_disks": []}
        req = OpenOnDesktopRequest(path="DATA/Docs/notes.txt", device_id="desktop-aabbcc112233")

        with mock.patch("app.routers.storage.publish_realtime_event", return_value=1) as pub_mock:
            res = open_item_on_desktop(req, username=None, allowed_disks=None, current_user=current_user)

        self.assertTrue(res["success"])
        self.assertEqual(res["delivered"], 1)
        pub_mock.assert_called_once()
        args, kwargs = pub_mock.call_args
        self.assertEqual(args[0], "desktop_open_explorer")
        self.assertEqual(args[1]["username"], "admin")
        self.assertEqual(args[1]["device_id"], "desktop-aabbcc112233")
        self.assertEqual(args[1]["relative_path"], "DATA/Docs/notes.txt")
        self.assertFalse(args[1]["is_dir"])
        self.assertTrue(bool(args[1].get("stream_token")))
        self.assertEqual(kwargs.get("target_username"), "admin")
        self.assertEqual(kwargs.get("target_device_id"), "desktop-aabbcc112233")
        self.assertEqual(kwargs.get("target_channel"), "desktop_agent")

        req_seek = OpenOnDesktopRequest(path="DATA/Docs/notes.txt", device_id="desktop-aabbcc112233", start_seconds=125)
        with mock.patch("app.routers.storage.publish_realtime_event", return_value=1) as pub_seek:
            res_seek = open_item_on_desktop(req_seek, username=None, allowed_disks=None, current_user=current_user)
        self.assertEqual(res_seek["start_seconds"], 125)
        self.assertEqual(pub_seek.call_args[0][1]["start_seconds"], 125)


if __name__ == "__main__":
    unittest.main()

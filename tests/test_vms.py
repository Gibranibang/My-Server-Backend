"""
Unit & Regression Tests for Managed VMs & 24/7 Scheduler Logic
Tests database CRUD, boolean toggle persistence, runtime preservation,
transition grace locks, smart reset runtime calculation, and delete tombstones.
"""

import asyncio
import os
import shlex
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

# Add backend directory to sys.path
BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from app.database import (
    init_db,
    get_all_managed_vms,
    get_managed_vm,
    upsert_managed_vm,
    delete_managed_vm,
    update_vm_runtime_and_status,
)
import app.services.vm_scheduler as vm_scheduler


def run_tests():
    with tempfile.TemporaryDirectory() as tmp_dir:
        test_db = os.path.join(tmp_dir, "test_vms.db")
        init_db(test_db)
        print("✓ Database initialized successfully.")

        # Test 1: Empty list initially
        vms = get_all_managed_vms(test_db)
        assert len(vms) == 0, "Initial VM list should be empty"
        print("✓ Test 1: Empty VM list verified.")

        # Test 2: Create / Upsert InstaBox VM
        vm_data = {
            "id": "vm_instabox_001",
            "name": "Debian-Dev-Node",
            "provider": "instabox",
            "status": "running",
            "ssh_host": "ssh.instabox.sh",
            "ssh_port": 2222,
            "ssh_user": "ibssh_demo012345",
            "api_key": "ibk_testkey1234567890",
            "machine_id": "m_test123",
            "keep_alive_enabled": True,
            "auto_on_enabled": True,
            "auto_on_mode": "clock",
            "auto_on_time": "08:00",
            "auto_restart_enabled": True,
            "auto_restart_mode": "interval",
            "auto_restart_val": 7,
            "auto_restart_unit": "hours",
            "smart_reset_cycle": "sleep_2s",
            "runtime_limit_hours": 8,
            "runtime_minutes": 120,
        }
        saved = upsert_managed_vm(vm_data, db_path=test_db)
        assert saved["id"] == "vm_instabox_001"
        assert saved["name"] == "Debian-Dev-Node"
        assert saved["keep_alive_enabled"] is True
        assert saved["keepAliveEnabled"] is True
        assert saved["auto_on_enabled"] is True
        assert saved["autoOnEnabled"] is True
        assert saved["auto_restart_enabled"] is True
        assert saved["autoRestartEnabled"] is True
        print("✓ Test 2: Upsert InstaBox VM verified.")

        # Test 3: Toggling keepAliveEnabled, autoOn, autoRestart from True -> False
        # Reproduces Bug Group A: existing record has camelCase True & nested dicts True;
        # updating to False must NOT revert back to True!
        existing = get_managed_vm("vm_instabox_001", db_path=test_db)
        assert existing is not None
        update_data = {
            "keep_alive_enabled": False,
            "autoOn": {"enabled": False, "mode": "after_off", "delayValue": 45, "delayUnit": "minutes", "days": [0, 1, 5]},
            "autoRestart": {"enabled": False, "mode": "clock", "clockTime": "04:30", "resetCycleMode": "full_reboot"},
        }
        merged = {**existing, **update_data}
        toggled_off = upsert_managed_vm(merged, db_path=test_db)
        assert toggled_off["keep_alive_enabled"] is False, f"Expected keep_alive_enabled=False, got {toggled_off['keep_alive_enabled']}"
        assert toggled_off["keepAliveEnabled"] is False, f"Expected keepAliveEnabled=False, got {toggled_off['keepAliveEnabled']}"
        assert toggled_off["auto_on_enabled"] is False, f"Expected auto_on_enabled=False, got {toggled_off['auto_on_enabled']}"
        assert toggled_off["autoOn"]["enabled"] is False, f"Expected autoOn.enabled=False, got {toggled_off['autoOn']['enabled']}"
        assert toggled_off["auto_restart_enabled"] is False, f"Expected auto_restart_enabled=False, got {toggled_off['auto_restart_enabled']}"
        assert toggled_off["autoRestart"]["enabled"] is False, f"Expected autoRestart.enabled=False, got {toggled_off['autoRestart']['enabled']}"
        assert toggled_off["smart_reset_cycle"] == "full_reboot", f"Expected full_reboot, got {toggled_off['smart_reset_cycle']}"
        assert toggled_off["auto_on_days"] == ["Sun", "Mon", "Fri"], f"Expected ['Sun', 'Mon', 'Fri'], got {toggled_off['auto_on_days']}"
        print("✓ Test 3: Toggling automation flags True -> False & nested unpack verified.")

        # Test 4: Runtime progress preservation across config saves (Bug Group B)
        # Running VM with 120m runtime should NOT reset to 0 when config save omits runtime_minutes (passes 0)
        assert toggled_off["runtime_minutes"] == 120, f"Expected runtime_minutes=120 to be preserved on running VM, got {toggled_off['runtime_minutes']}"
        print("✓ Test 4: Runtime minutes preserved across config update on running VM.")

        # Test 5: inspect_and_sync_vm preserves 8h limit (480m) & runtime_minutes when runStartedAt is absent,
        # and respects wake/sleep transition grace period (Bug Group A & B)
        with patch("app.services.vm_scheduler.get_managed_vm", side_effect=lambda vid: get_managed_vm(vid, db_path=test_db)), \
             patch("app.services.vm_scheduler.update_vm_runtime_and_status", side_effect=lambda vid, **kw: update_vm_runtime_and_status(vid, db_path=test_db, **kw)), \
             patch("app.services.vm_scheduler.log_activity"):

            # 5a: When provider returns running without runStartedAt or maxRunMinutes:
            def mock_http_missing_run_started(url, method="GET", headers=None, payload=None, timeout=15):
                if url.endswith("/m_test123"):
                    return {"machine": {"id": "m_test123", "state": "running"}}
                if url.endswith("/metrics"):
                    return {"metrics": [{"cpuUsedPct": 15.2, "memUsed": 1024, "memTotal": 4096}]}
                if url.endswith("/connection-info"):
                    return {"host": "ssh.instabox.sh", "port": 2222, "user": "ibssh_demo012345"}
                return {}

            with patch("app.services.vm_scheduler._make_http_request", side_effect=mock_http_missing_run_started):
                synced = vm_scheduler.inspect_and_sync_vm("vm_instabox_001")
                assert synced["runtime_limit_hours"] == 8, f"Expected 8h default limit, got {synced['runtime_limit_hours']}"
                assert synced["runtime_minutes"] >= 120, f"Expected runtime_minutes >= 120 preserved, got {synced['runtime_minutes']}"

            # 5b: Wake transition grace lock prevents immediate status reversion to sleeping
            # when InstaBox still reports 'suspended' or 'starting' right after /resume
            update_vm_runtime_and_status("vm_instabox_001", status="sleeping", runtime_minutes=0, db_path=test_db)

            def mock_http_wake_transition(url, method="GET", headers=None, payload=None, timeout=15, **kw):
                if url.endswith("/resume"):
                    return {"ok": True}
                if url.endswith("/m_test123"):
                    # Still suspended 100ms after /resume
                    return {"machine": {"id": "m_test123", "state": "suspended", "desiredState": "running"}}
                return {}

            with patch("app.services.vm_scheduler._make_http_request", side_effect=mock_http_wake_transition):
                vm_before_wake = get_managed_vm("vm_instabox_001", db_path=test_db)
                woke = asyncio.run(vm_scheduler.wake_vm_provider(vm_before_wake))
                assert woke is True
                # Even if inspect_and_sync_vm runs immediately while provider still says 'suspended':
                after_sync = vm_scheduler.inspect_and_sync_vm("vm_instabox_001")
                assert after_sync["status"] == "running", f"Expected status to stay 'running' during wake grace period, got {after_sync['status']}"

        print("✓ Test 5: inspect_and_sync_vm runtime preservation, 8h limit, and wake grace period verified.")

        # Test 6: Delete VM and verify tombstone prevents zombie resurrection from stale upsert (Bug Group C)
        del_res = delete_managed_vm("vm_instabox_001", db_path=test_db)
        assert del_res is True
        assert get_managed_vm("vm_instabox_001", db_path=test_db) is None

        # Simulate stale in-flight saveVms attempting to upsert the just-deleted VM
        resurrect_attempt = upsert_managed_vm(vm_data, db_path=test_db)
        assert get_managed_vm("vm_instabox_001", db_path=test_db) is None, "Tombstoned VM should NOT be resurrected by stale upsert!"
        print("✓ Test 6: Delete VM & anti-zombie tombstone verified.")

        # Test 7: Manual VM TCP reachability verification (no fake status shortcut)
        manual_vm = upsert_managed_vm({
            "id": "vm_manual_001",
            "name": "Local-Linux-VPS",
            "provider": "manual",
            "status": "sleeping",
            "ssh_host": "192.0.2.99",
            "ssh_port": 22,
            "ssh_user": "ubuntu",
        }, db_path=test_db)
        assert manual_vm["status"] == "sleeping"

        with patch("app.services.vm_scheduler.get_managed_vm", side_effect=lambda vid: get_managed_vm(vid, db_path=test_db)), \
             patch("app.services.vm_scheduler.update_vm_runtime_and_status", side_effect=lambda vid, **kw: update_vm_runtime_and_status(vid, db_path=test_db, **kw)), \
             patch("app.services.vm_scheduler.log_activity"):

            # 7a: Unreachable manual VM must return False on wake_vm_provider and stay sleeping
            with patch("app.services.vm_scheduler._probe_tcp_host", return_value=False):
                woke_unreachable = asyncio.run(vm_scheduler.wake_vm_provider(manual_vm))
                assert woke_unreachable is False, "Unreachable manual VM must not report wake=True!"
                assert get_managed_vm("vm_manual_001", db_path=test_db)["status"] == "sleeping"

            # 7b: Reachable manual VM returns True on wake_vm_provider and updates status to running
            with patch("app.services.vm_scheduler._probe_tcp_host", return_value=True):
                woke_reachable = asyncio.run(vm_scheduler.wake_vm_provider(manual_vm))
                assert woke_reachable is True, "Reachable manual VM should report wake=True"
                assert get_managed_vm("vm_manual_001", db_path=test_db)["status"] == "running"

                # Online manual VM without SSH credentials cannot be blindly marked sleeping
                vm_scheduler._vm_transition_locks.pop("vm_manual_001", None)
                slept_online_no_creds = asyncio.run(vm_scheduler.sleep_vm_provider(get_managed_vm("vm_manual_001", db_path=test_db)))
                assert slept_online_no_creds is False, "Online manual VM without SSH poweroff credentials must not fake sleep=True!"

            # 7c: inspect_and_sync_vm on manual VM updates status when host goes offline
            with patch("app.services.vm_scheduler._probe_tcp_host", return_value=False):
                synced_manual = vm_scheduler.inspect_and_sync_vm("vm_manual_001")
                assert synced_manual["status"] == "sleeping", f"Expected sleeping when TCP probe fails, got {synced_manual['status']}"
        print("✓ Test 7: Manual VM TCP reachability verification (wake/sleep/sync) verified.")

        # Test 8: Auth security checks (reject passwordless login & unguarded auth_verified_ token)
        from app.auth import get_current_user, HTTPException
        from app.routers.auth import verify_auth, verify_with_zimaos, AuthVerifyRequest

        try:
            get_current_user(authorization="Bearer auth_verified_admin", token=None)
            assert False, "auth_verified_admin should be rejected when MYSERVER_ALLOW_DEV_TOKENS is unset"
        except HTTPException as e:
            assert e.status_code == 401

        try:
            verify_auth(AuthVerifyRequest(username="user_no_pass"))
            assert False, "Passwordless verify_auth request must be rejected with HTTP 401"
        except HTTPException as e:
            assert e.status_code == 401
        print("✓ Test 8: Auth router & token verification security checks verified.")

        # Test 9: Timezone-aware local wall clock calculation for Auto-On / Auto-Restart
        tz_vm = upsert_managed_vm({
            "id": "vm_tz_001",
            "name": "WIB-Node",
            "provider": "instabox",
            "status": "sleeping",
            "autoOn": {"enabled": True, "mode": "clock", "clockTime": "07:00", "days": [6]},
            "scheduleTimezone": "Invalid/FallbackTestZone",
            "tzOffsetMinutes": 420,
        }, db_path=test_db)
        assert tz_vm["tzOffsetMinutes"] == 420
        utc_midnight = datetime(2026, 11, 14, 0, 0, 0, tzinfo=timezone.utc)
        local_wib = vm_scheduler._get_vm_local_now(tz_vm, utc_midnight)
        assert local_wib.strftime("%H:%M") == "07:00", f"Expected 07:00 WIB from 00:00 UTC, got {local_wib.strftime('%H:%M')}"
        print("✓ Test 9: Dynamic client timezone offset clock resolution verified.")

        # Test 10: Auto-On (after_off) refreshes last_sleep_time when enabled/reconfigured on already-sleeping VM
        with vm_scheduler.get_db(test_db) as conn:
            conn.execute("UPDATE managed_vms SET last_sleep_time = '2020-01-01 00:00:00' WHERE id = 'vm_tz_001'")
        after_off_vm = upsert_managed_vm({
            **get_managed_vm("vm_tz_001", db_path=test_db),
            "autoOn": {"enabled": True, "mode": "after_off", "delayValue": 15, "delayUnit": "minutes"},
        }, db_path=test_db)
        assert not str(after_off_vm.get("last_sleep_time") or "").startswith("2020-01-01"), (
            f"Expected last_sleep_time to refresh when enabling after_off on sleeping VM, got {after_off_vm.get('last_sleep_time')}"
        )
        print("✓ Test 10: Auto-On after_off last_sleep_time initialization & refresh verified.")

        # Test 11: Manual VM runtime_minutes progresses dynamically from last_wake_time
        ten_mins_ago = (datetime.now(timezone.utc) - timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M:%S")
        with vm_scheduler.get_db(test_db) as conn:
            conn.execute("UPDATE managed_vms SET status = 'running', last_wake_time = ?, runtime_minutes = 0 WHERE id = 'vm_manual_001'", (ten_mins_ago,))
        with patch("app.services.vm_scheduler.get_managed_vm", side_effect=lambda vid: get_managed_vm(vid, db_path=test_db)), \
             patch("app.services.vm_scheduler.update_vm_runtime_and_status", side_effect=lambda vid, **kw: update_vm_runtime_and_status(vid, db_path=test_db, **kw)), \
             patch("app.services.vm_scheduler._probe_tcp_host", return_value=True):
            manual_synced = vm_scheduler.inspect_and_sync_vm("vm_manual_001")
            assert manual_synced["runtime_minutes"] >= 9, f"Expected runtime_minutes >= 9 for Manual VM running 10m, got {manual_synced['runtime_minutes']}"
        print("✓ Test 11: Manual VM runtime_minutes dynamic progression verified.")

        # Test 12: InstaBox Always-On active keepalive (Activity Lease + /exec) & DELETE lease on sleep
        req_log = []

        def fake_http(url, method="GET", headers=None, data=None, timeout=10.0, **kw):
            req_log.append((method, url, data))
            return {"status": "ok"}

        ka_vm = {
            "id": "vm_instabox_ka",
            "name": "KeepAlive-Node",
            "provider": "instabox",
            "status": "running",
            "api_key": "ibk_testkey",
            "machine_id": "m_ka_01",
            "keep_alive_enabled": True,
        }
        vm_scheduler.clear_instabox_keepalive_cache("vm_instabox_ka")
        with patch("app.services.vm_scheduler._make_http_request", side_effect=fake_http):
            res1 = vm_scheduler.maintain_instabox_keepalive(ka_vm)
            assert res1["lease_sent"] is True and res1["exec_sent"] is True, f"Expected lease & exec sent, got {res1}"
            # Immediate retry should be throttled
            res2 = vm_scheduler.maintain_instabox_keepalive(ka_vm)
            assert res2["lease_sent"] is False and res2["exec_sent"] is False, f"Expected throttled, got {res2}"
            # Force mode bypasses throttle
            res3 = vm_scheduler.maintain_instabox_keepalive(ka_vm, force=True)
            assert res3["lease_sent"] is True and res3["exec_sent"] is True
            # Sleep should DELETE activity-lease before POST /suspend
            upsert_managed_vm(ka_vm, db_path=test_db)
            with patch("app.services.vm_scheduler.update_vm_runtime_and_status", side_effect=lambda vid, **kw: update_vm_runtime_and_status(vid, db_path=test_db, **kw)):
                asyncio.run(vm_scheduler.sleep_vm_provider(ka_vm))
        lease_puts = [r for r in req_log if r[0] == "PUT" and "/activity-leases/myserver-always-on" in r[1]]
        exec_posts = [r for r in req_log if r[0] == "POST" and r[1].endswith("/m_ka_01/exec")]
        lease_dels = [r for r in req_log if r[0] == "DELETE" and "/activity-leases/myserver-always-on" in r[1]]
        assert len(lease_puts) == 2 and lease_puts[0][2] == {"ttlSeconds": 600}
        assert len(exec_posts) == 2 and exec_posts[0][2] == {"cmd": "true"}
        assert len(lease_dels) == 1
        print("✓ Test 12: InstaBox Always-On Activity Lease + /exec keepalive & sleep release verified.")

        # Test 13: maxRunMinutes = -1 (unlimited) & 120m (2h) preservation (no 0m clamp or fake 1h reset!)
        upsert_managed_vm({
            "id": "vm_unlimited",
            "name": "Unlimited-Box",
            "provider": "instabox",
            "status": "running",
            "api_key": "ibk_unlim",
            "machine_id": "m_unlim_01",
            "keep_alive_enabled": True,
        }, db_path=test_db)
        started_75m_ago = (datetime.now(timezone.utc) - timedelta(minutes=75)).isoformat()

        def fake_unlim_http(url, method="GET", headers=None, data=None, timeout=10.0):
            if url.endswith("/m_unlim_01"):
                return {"machine": {"id": "m_unlim_01", "state": "running", "desiredState": "running", "maxRunMinutes": -1, "runStartedAt": started_75m_ago}}
            if url.endswith("/metrics"):
                return {"metrics": []}
            if url.endswith("/connection-info"):
                return {"host": "ssh.instabox.sh", "port": 2222, "user": "m_unlim_01"}
            return {"status": "ok"}

        with patch("app.services.vm_scheduler.get_managed_vm", side_effect=lambda vid: get_managed_vm(vid, db_path=test_db)), \
             patch("app.services.vm_scheduler.update_vm_runtime_and_status", side_effect=lambda vid, **kw: update_vm_runtime_and_status(vid, db_path=test_db, **kw)), \
             patch("app.services.vm_scheduler._make_http_request", side_effect=fake_unlim_http):
            unlim_synced = vm_scheduler.inspect_and_sync_vm("vm_unlimited")
        assert unlim_synced["runtime_minutes"] >= 74, f"Unlimited VM runtime clamped wrongly: {unlim_synced['runtime_minutes']}"
        assert unlim_synced["maxRuntimeMinutes"] == -1, f"Expected -1 unlimited, got {unlim_synced['maxRuntimeMinutes']}"
        assert unlim_synced["runtime_limit_hours"] == -1, f"Expected -1 hours, got {unlim_synced['runtime_limit_hours']}"
        assert vm_scheduler._resolve_vm_max_runtime_minutes(unlim_synced) == -1
        # Re-saving unrelated field must keep -1 unlimited
        resaved_unlim = upsert_managed_vm({**unlim_synced, "keepAliveEnabled": True}, db_path=test_db)
        assert resaved_unlim["maxRuntimeMinutes"] == -1
        assert resaved_unlim["runtime_limit_hours"] == -1

        # Also test explicit 120m (2h) cap
        started_28m_ago = (datetime.now(timezone.utc) - timedelta(minutes=28)).isoformat()
        upsert_managed_vm({
            "id": "vm_2h",
            "name": "TwoHour-Box",
            "provider": "instabox",
            "status": "running",
            "api_key": "ibk_2h",
            "machine_id": "m_2h_01",
            "keep_alive_enabled": True,
        }, db_path=test_db)

        def fake_2h_http(url, method="GET", headers=None, data=None, timeout=10.0):
            if url.endswith("/m_2h_01"):
                return {"machine": {"id": "m_2h_01", "state": "running", "desiredState": "running", "maxRunMinutes": 120, "runStartedAt": started_28m_ago}}
            return {"metrics": []} if url.endswith("/metrics") else {}

        with patch("app.services.vm_scheduler.get_managed_vm", side_effect=lambda vid: get_managed_vm(vid, db_path=test_db)), \
             patch("app.services.vm_scheduler.update_vm_runtime_and_status", side_effect=lambda vid, **kw: update_vm_runtime_and_status(vid, db_path=test_db, **kw)), \
             patch("app.services.vm_scheduler._make_http_request", side_effect=fake_2h_http):
            synced_2h = vm_scheduler.inspect_and_sync_vm("vm_2h")
        assert synced_2h["maxRuntimeMinutes"] == 120
        assert synced_2h["runtime_minutes"] >= 27
        print("✓ Test 13: maxRunMinutes = -1 (unlimited) & 120m handling verified cleanly.")

        # Test 14: Scheduler loop runs active keepalive on running Always-On VM & skips Smart Reset for unlimited (-1)
        async def run_one_scheduler_tick():
            vm_scheduler._scheduler_running = True
            vm_scheduler.clear_instabox_keepalive_cache("vm_unlimited")
            smart_resets = []
            keepalive_calls = []

            async def stop_after_sleep(_secs):
                vm_scheduler._scheduler_running = False

            async def fake_smart_reset(v):
                smart_resets.append(v["id"])
                return True

            def fake_maintain(v, force=False):
                keepalive_calls.append(v["id"])
                return {"lease_sent": True, "exec_sent": True}

            with patch("app.services.vm_scheduler.get_all_managed_vms", return_value=[unlim_synced]), \
                 patch("app.services.vm_scheduler.inspect_and_sync_vm", return_value=unlim_synced), \
                 patch("app.services.vm_scheduler.execute_smart_reset", side_effect=fake_smart_reset), \
                 patch("app.services.vm_scheduler.maintain_instabox_keepalive", side_effect=fake_maintain), \
                 patch("app.services.vm_scheduler.asyncio.sleep", side_effect=stop_after_sleep):
                await vm_scheduler.vm_scheduler_worker_loop()
            return smart_resets, keepalive_calls

        resets, ka_calls = asyncio.run(run_one_scheduler_tick())
        assert resets == [], f"Unlimited VM should NOT trigger forced Smart Reset at 75m! Got {resets}"
        assert ka_calls == ["vm_unlimited"], f"Expected active keepalive call while running, got {ka_calls}"
        print("✓ Test 14: Scheduler active keepalive while running & unlimited Smart Reset guard verified.")

        # Test 15: Round-trip migration (Server -> Local -> Server within <60s tombstone window) & multi-device delete isolation (MIG-01, D-01)
        import ast
        import io
        import json as _json
        import dev_server

        mig_vm_payload = {
            "id": "vm_mig_rt",
            "name": "Migrate-RoundTrip-Box",
            "provider": "instabox",
            "status": "sleeping",
            "sshHost": "ssh.instabox.sh",
            "sshPort": 2222,
            "sshUser": "ibssh_mig",
            "apiKey": "ibk_mig_key",
            "machineId": "m_mig_01",
            "keepAliveEnabled": True,
        }
        initial_saved = upsert_managed_vm(mig_vm_payload, db_path=test_db)
        assert initial_saved is not None and initial_saved["id"] == "vm_mig_rt"

        # Simulate Server -> Local migration (or multi-device delete): activates 60s tombstone
        assert delete_managed_vm("vm_mig_rt", db_path=test_db) is True
        assert get_managed_vm("vm_mig_rt", db_path=test_db) is None

        # Verify VmCreateRequest declares force_recreate with alias="forceRecreate"
        try:
            from app.models import VmCreateRequest
            unforced_payload = VmCreateRequest(**mig_vm_payload).model_dump()
            forced_payload = VmCreateRequest(**{**mig_vm_payload, "force_recreate": True}).model_dump()
            forced_alias_payload = VmCreateRequest(**{**mig_vm_payload, "forceRecreate": True}).model_dump()
            assert unforced_payload.get("force_recreate") is False
            assert forced_payload.get("force_recreate") is True
            assert forced_alias_payload.get("force_recreate") is True
        except ImportError:
            models_src = (BASE_DIR / "app" / "models.py").read_text(encoding="utf-8")
            tree = ast.parse(models_src)
            vm_create_cls = next(
                (n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "VmCreateRequest"),
                None,
            )
            assert vm_create_cls is not None, "VmCreateRequest class must exist in app/models.py"
            force_ann = next(
                (
                    s for s in vm_create_cls.body
                    if isinstance(s, ast.AnnAssign)
                    and isinstance(s.target, ast.Name)
                    and s.target.id == "force_recreate"
                ),
                None,
            )
            assert force_ann is not None, "VmCreateRequest must declare force_recreate field so Pydantic v2 keeps it"
            alias_kw = [
                kw for kw in getattr(force_ann.value, "keywords", [])
                if kw.arg == "alias" and isinstance(kw.value, ast.Constant) and kw.value.value == "forceRecreate"
            ]
            assert alias_kw, "force_recreate must specify alias='forceRecreate'"
            unforced_payload = dict(mig_vm_payload)
            forced_payload = {**mig_vm_payload, "force_recreate": True}

        # Stale background saveVms/updateVm without force_recreate must remain blocked by tombstone
        assert upsert_managed_vm(unforced_payload, db_path=test_db) is None
        assert get_managed_vm("vm_mig_rt", db_path=test_db) is None

        # dev_server POST /api/v1/vms requires admin JWT (401 unauth, 403 non-admin, 409 tombstoned unforced, 201 force_recreate)
        from app.database import create_or_update_user as _create_user
        from app.auth import create_access_token as _create_tok
        import app.config as _app_cfg
        import app.database as _app_db

        _adm_rec = _create_user("vm_admin", password="AdminPass!1", role="admin", allowed_disks=[], db_path=test_db)
        _usr_rec = _create_user("vm_user", password="UserPass!1", role="user", allowed_disks=[], db_path=test_db)
        _adm_tok = _create_tok("vm_admin", _adm_rec["id"], role="admin", token_version=1)
        _usr_tok = _create_tok("vm_user", _usr_rec["id"], role="user", token_version=1)

        def _invoke_dev_post(body_dict, token=None):
            raw = _json.dumps(body_dict).encode("utf-8")
            h = object.__new__(dev_server.NativeBackupHandler)
            h.path = "/api/v1/vms"
            hdrs = {"Content-Type": "application/json", "Content-Length": str(len(raw))}
            if token:
                hdrs["Authorization"] = f"Bearer {token}"
            h.headers = hdrs
            h.rfile = io.BytesIO(raw)
            captured = []
            h._send_json = lambda code, data: captured.append((code, data))
            orig_dev_db = dev_server.DB_PATH
            orig_cfg_db = _app_cfg.DB_PATH
            orig_mod_db = _app_db.DB_PATH
            try:
                dev_server.DB_PATH = test_db
                _app_cfg.DB_PATH = test_db
                _app_db.DB_PATH = test_db
                with patch("dev_server.upsert_managed_vm", side_effect=lambda p: upsert_managed_vm(p, db_path=test_db)):
                    h.do_POST()
            finally:
                dev_server.DB_PATH = orig_dev_db
                _app_cfg.DB_PATH = orig_cfg_db
                _app_db.DB_PATH = orig_mod_db
            return captured[0]

        status_401, _ = _invoke_dev_post(unforced_payload, token=None)
        assert status_401 == 401, f"Expected HTTP 401 for unauthenticated POST /api/v1/vms, got {status_401}"

        status_403, _ = _invoke_dev_post(unforced_payload, token=_usr_tok)
        assert status_403 == 403, f"Expected HTTP 403 for non-admin POST /api/v1/vms, got {status_403}"

        status_409, _ = _invoke_dev_post(unforced_payload, token=_adm_tok)
        assert status_409 == 409, f"Expected HTTP 409 for tombstoned unforced POST, got {status_409}"

        # Explicit re-migration with force_recreate=True clears tombstone and allows immediate wake/update
        status_201, saved_201 = _invoke_dev_post(forced_payload, token=_adm_tok)
        assert status_201 == 201 and saved_201 and saved_201["id"] == "vm_mig_rt", (
            f"Expected HTTP 201 and saved VM on force_recreate=True, got {status_201}, {saved_201}"
        )
        recreated = get_managed_vm("vm_mig_rt", db_path=test_db)
        assert recreated is not None, "Expected get_managed_vm to return VM after force_recreate clears tombstone"
        all_ids = [v["id"] for v in get_all_managed_vms(test_db)]
        assert "vm_mig_rt" in all_ids, f"Expected vm_mig_rt in get_all_managed_vms, got {all_ids}"
        assert update_vm_runtime_and_status("vm_mig_rt", status="running", db_path=test_db) is True
        assert get_managed_vm("vm_mig_rt", db_path=test_db)["status"] == "running"
        print("✓ Test 15: Round-trip migration force_recreate tombstone release & multi-device isolation verified.")

        # Test 16: inspect_and_sync_vm advances runtime from last_wake_time when provider omits runStartedAt & currentRunSeconds,
        # and wake/sleep bypass open host circuit breaker
        wake_iso = (datetime.now(timezone.utc) - timedelta(minutes=42)).strftime("%Y-%m-%d %H:%M:%S")
        upsert_managed_vm({
            "id": "vm_wake_rt",
            "name": "Wake Runtime VM",
            "provider": "instabox",
            "api_key": "ibk_wake",
            "machine_id": "m_wake",
            "status": "running",
            "runtime_minutes": 0,
            "runtime_limit_hours": 8,
            "max_runtime_minutes": 480,
        }, db_path=test_db)
        with vm_scheduler.get_db(test_db) as conn:
            conn.execute("UPDATE managed_vms SET last_wake_time = ? WHERE id = 'vm_wake_rt'", (wake_iso,))
        with patch("app.services.vm_scheduler.get_managed_vm", side_effect=lambda vid: get_managed_vm(vid, db_path=test_db)), \
             patch("app.services.vm_scheduler.update_vm_runtime_and_status", side_effect=lambda vid, **kw: update_vm_runtime_and_status(vid, db_path=test_db, **kw)), \
             patch("app.services.vm_scheduler.log_activity"):
            def mock_no_timestamps(url, method="GET", headers=None, payload=None, timeout=15, **kw):
                if url.endswith("/m_wake"):
                    return {"machine": {"id": "m_wake", "state": "running"}}
                return {}
            with patch("app.services.vm_scheduler._make_http_request", side_effect=mock_no_timestamps):
                synced_wake = vm_scheduler.inspect_and_sync_vm("vm_wake_rt")
            assert synced_wake["runtime_minutes"] >= 41, f"Expected >= 41 mins from last_wake_time, got {synced_wake['runtime_minutes']}"

            fake_resp = type("Resp", (), {"status_code": 200, "text": '{"status":"ok"}'})()
            fake_client = type("Client", (), {"request": staticmethod(lambda *a, **kw: fake_resp)})()
            with patch.object(vm_scheduler, "_cb_is_open", return_value=True), \
                 patch.object(vm_scheduler, "_get_shared_httpx_client", return_value=fake_client):
                bypassed = vm_scheduler._make_http_request("https://api.instabox.sh/v1/machines/m_wake/resume", "POST", {}, {}, bypass_circuit_breaker=True)
                assert bypassed == {"status": "ok"}, f"Expected bypassed POST to succeed, got {bypassed}"
                blocked = vm_scheduler._make_http_request("https://api.instabox.sh/v1/machines/m_wake", "GET", {})
                assert blocked is None, f"Expected non-bypass GET to be blocked when CB is open, got {blocked}"
        print("✓ Test 16: last_wake_time runtime fallback & power-control circuit-breaker bypass verified.")

        print("\nALL VM & AUTH UNIT & REGRESSION TESTS PASSED SUCCESSFULLY! (100% Clean)")


class TestVmSchedulerPhase09(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.test_db = os.path.join(self.tmp_dir.name, "test_vms_phase09.db")
        init_db(self.test_db)
        vm_scheduler._vm_transition_locks.clear()
        vm_scheduler._last_auto_restart_trigger.clear()

    def tearDown(self):
        vm_scheduler._vm_transition_locks.clear()
        vm_scheduler._last_auto_restart_trigger.clear()
        self.tmp_dir.cleanup()

    def test_execute_smart_reset_aborts_when_sleep_fails(self):
        vm = {
            "id": "vm_reset_fail",
            "name": "ResetFailBox",
            "provider": "instabox",
            "status": "running",
            "runtime_minutes": 475,
        }
        with patch.object(vm_scheduler, "sleep_vm_provider", new=AsyncMock(return_value=False)) as mock_sleep, \
             patch.object(vm_scheduler, "wake_vm_provider", new=AsyncMock(return_value=True)) as mock_wake, \
             patch.object(vm_scheduler, "update_vm_runtime_and_status") as mock_update, \
             patch.object(vm_scheduler, "log_activity") as mock_log:
            result = asyncio.run(vm_scheduler.execute_smart_reset(vm))

        self.assertFalse(result)
        mock_sleep.assert_awaited_once_with(vm)
        mock_wake.assert_not_called()
        mock_update.assert_not_called()
        self.assertNotIn("vm_reset_fail", vm_scheduler._vm_transition_locks)
        mock_log.assert_called_once()
        self.assertEqual(mock_log.call_args.kwargs.get("action"), "VM_SMART_RESET_FAILED")

    def test_resolve_max_runtime_zero_unset_and_inspect_preserves_custom_minutes(self):
        self.assertEqual(
            vm_scheduler._resolve_vm_max_runtime_minutes({"max_runtime_minutes": 0, "runtime_limit_hours": 4}),
            240,
        )
        self.assertEqual(
            vm_scheduler._resolve_vm_max_runtime_minutes({"max_runtime_minutes": 0, "runtime_limit_hours": 0}),
            480,
        )
        self.assertEqual(
            vm_scheduler._resolve_vm_max_runtime_minutes({"max_runtime_minutes": -1, "runtime_limit_hours": 4}),
            -1,
        )

        upsert_managed_vm({
            "id": "vm_mrm_90",
            "name": "Custom90Box",
            "provider": "instabox",
            "api_key": "ibk_90",
            "machine_id": "m_90",
            "status": "running",
            "runtime_minutes": 10,
            "runtime_limit_hours": 2,
            "max_runtime_minutes": 90,
        }, db_path=self.test_db)

        def fake_no_max_run(url, method="GET", headers=None, data=None, timeout=15, **kw):
            if url.endswith("/m_90"):
                return {
                    "machine": {
                        "id": "m_90",
                        "state": "running",
                        "desiredState": "running",
                        "runStartedAt": (datetime.now(timezone.utc) - timedelta(minutes=12)).isoformat(),
                    }
                }
            if url.endswith("/metrics"):
                return {"metrics": []}
            return {}

        with patch("app.services.vm_scheduler.get_managed_vm", side_effect=lambda vid: get_managed_vm(vid, db_path=self.test_db)), \
             patch("app.services.vm_scheduler.update_vm_runtime_and_status", side_effect=lambda vid, **kw: update_vm_runtime_and_status(vid, db_path=self.test_db, **kw)), \
             patch("app.services.vm_scheduler._make_http_request", side_effect=fake_no_max_run):
            synced = vm_scheduler.inspect_and_sync_vm("vm_mrm_90")

        self.assertIsNotNone(synced)
        self.assertEqual(synced["maxRuntimeMinutes"], 90)
        self.assertGreaterEqual(synced["runtime_minutes"], 11)

    def test_sub_30m_smart_reset_threshold_triggers(self):
        vm = {
            "id": "vm_sub30",
            "name": "Sub30Box",
            "provider": "instabox",
            "status": "running",
            "runtime_minutes": 13,
            "max_runtime_minutes": 15,
            "keep_alive_enabled": True,
        }
        sem = asyncio.Semaphore(1)
        with patch.object(vm_scheduler, "execute_smart_reset", new=AsyncMock(return_value=True)) as mock_reset, \
             patch.object(vm_scheduler, "wake_vm_provider", new=AsyncMock(return_value=True)) as mock_wake:
            asyncio.run(
                vm_scheduler._process_single_vm_cycle(
                    sem,
                    vm,
                    datetime.now(timezone.utc),
                    now_mono=1000.0,
                )
            )
        mock_reset.assert_awaited_once_with(vm)
        mock_wake.assert_not_called()

    def test_inspect_recent_run_started_at_ignores_stale_last_wake_time(self):
        stale_wake = (datetime.now(timezone.utc) - timedelta(minutes=55)).strftime("%Y-%m-%d %H:%M:%S")
        recent_start = (datetime.now(timezone.utc) - timedelta(seconds=20)).isoformat()
        upsert_managed_vm({
            "id": "vm_recent_start",
            "name": "RecentStartBox",
            "provider": "instabox",
            "api_key": "ibk_recent",
            "machine_id": "m_recent",
            "status": "running",
            "runtime_minutes": 0,
            "runtime_limit_hours": 8,
            "max_runtime_minutes": 480,
        }, db_path=self.test_db)
        with vm_scheduler.get_db(self.test_db) as conn:
            conn.execute("UPDATE managed_vms SET last_wake_time = ? WHERE id = 'vm_recent_start'", (stale_wake,))

        def fake_recent_http(url, method="GET", headers=None, data=None, timeout=15, **kw):
            if url.endswith("/m_recent"):
                return {
                    "machine": {
                        "id": "m_recent",
                        "state": "running",
                        "desiredState": "running",
                        "maxRunMinutes": 480,
                        "runStartedAt": recent_start,
                    }
                }
            if url.endswith("/metrics"):
                return {"metrics": []}
            return {}

        with patch("app.services.vm_scheduler.get_managed_vm", side_effect=lambda vid: get_managed_vm(vid, db_path=self.test_db)), \
             patch("app.services.vm_scheduler.update_vm_runtime_and_status", side_effect=lambda vid, **kw: update_vm_runtime_and_status(vid, db_path=self.test_db, **kw)), \
             patch("app.services.vm_scheduler._make_http_request", side_effect=fake_recent_http):
            synced = vm_scheduler.inspect_and_sync_vm("vm_recent_start")

        self.assertIsNotNone(synced)
        self.assertEqual(synced["runtime_minutes"], 0)

    def test_attempt_ssh_poweroff_uses_shlex_quote(self):
        captured_cmds = []
        mock_client = MagicMock()
        mock_client.exec_command.side_effect = lambda cmd, timeout=5.0: captured_cmds.append(cmd)

        fake_paramiko = types.SimpleNamespace(
            SSHClient=lambda: mock_client,
            AutoAddPolicy=lambda: object(),
        )
        password = 'p$ss`word" $(id)'
        with patch.dict(sys.modules, {"paramiko": fake_paramiko}):
            ok = vm_scheduler._attempt_ssh_poweroff("127.0.0.1", 22, "root", password)

        self.assertTrue(ok)
        self.assertEqual(len(captured_cmds), 1)
        expected_quoted = shlex.quote(password)
        self.assertIn(expected_quoted, captured_cmds[0])
        self.assertTrue(expected_quoted.startswith("'") and expected_quoted.endswith("'"))
        self.assertNotIn(f'"{password}"', captured_cmds[0])


if __name__ == "__main__":
    run_tests()
    unittest.main()

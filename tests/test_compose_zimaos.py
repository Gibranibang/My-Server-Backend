"""
Unit & End-to-End Validation Tests for ZimaOS Samba Containerization,
Official x-casaos Docker Compose Manifest, and install_zimaos.sh Preservation.
"""

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
DOCKERFILE_PATH = BACKEND_DIR / "Dockerfile"
COMPOSE_PATH = BACKEND_DIR / "docker-compose.yml"
INSTALLER_PATH = BACKEND_DIR / "install_zimaos.sh"


def _run_docker_compose_json(compose_file: Path) -> dict:
    proc = subprocess.run(
        ["docker", "compose", "-f", str(compose_file), "config", "--format", "json"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if proc.returncode != 0:
        raise AssertionError(
            f"docker compose config failed (exit {proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    return json.loads(proc.stdout)


def _create_mock_bin_dir(root: Path, log_file: Path, fail_health: bool = False, fail_build: bool = False) -> Path:
    bin_dir = root / "mock_bin"
    bin_dir.mkdir(parents=True, exist_ok=True)

    docker_script = bin_dir / "docker"
    docker_script.write_text(
        f"""#!/usr/bin/env python3
import json
import sys
from pathlib import Path

log_path = Path({str(log_file)!r})
with open(log_path, "a", encoding="utf-8") as f:
    f.write("docker " + " ".join(sys.argv[1:]) + "\\n")

args = sys.argv[1:]
if args == ["compose", "version"]:
    print("Docker Compose version v5.6.0")
    sys.exit(0)
if {str(fail_build)} and args and args[0] == "build":
    sys.stderr.write("mock docker build failure\\n")
    sys.exit(1)
sys.exit(0)
""",
        encoding="utf-8",
    )
    docker_script.chmod(0o755)

    curl_script = bin_dir / "curl"
    exit_code = 22 if fail_health else 0
    curl_script.write_text(
        f"""#!/usr/bin/env python3
import sys
from pathlib import Path

log_path = Path({str(log_file)!r})
with open(log_path, "a", encoding="utf-8") as f:
    f.write("curl " + " ".join(sys.argv[1:]) + "\\n")

args = sys.argv[1:]
# Simulate /v2/app_management/compose unreachable unless checking health
if any("/v2/app_management/compose" in a for a in args):
    sys.exit(7)
if any("/health" in a for a in args):
    if {str(fail_health)}:
        sys.exit({exit_code})
    print('{{"status":"ok"}}')
    sys.exit(0)
sys.exit(0)
""",
        encoding="utf-8",
    )
    curl_script.chmod(0o755)

    sudo_script = bin_dir / "sudo"
    sudo_script.write_text(
        """#!/usr/bin/env bash
exec "$@"
""",
        encoding="utf-8",
    )
    sudo_script.chmod(0o755)

    sleep_script = bin_dir / "sleep"
    sleep_script.write_text(
        """#!/usr/bin/env bash
exit 0
""",
        encoding="utf-8",
    )
    sleep_script.chmod(0o755)

    return bin_dir


def _seed_fake_script_dir(script_dir: Path, include_real_compose: bool = True) -> None:
    script_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(INSTALLER_PATH, script_dir / "install_zimaos.sh")
    (script_dir / "install_zimaos.sh").chmod(0o755)
    shutil.copy2(DOCKERFILE_PATH, script_dir / "Dockerfile")
    if include_real_compose:
        shutil.copy2(COMPOSE_PATH, script_dir / "docker-compose.yml")
    (script_dir / "requirements.txt").write_text("fastapi>=0.110.0\n", encoding="utf-8")
    app_dir = script_dir / "app"
    app_dir.mkdir(parents=True, exist_ok=True)
    (app_dir / "__init__.py").write_text("", encoding="utf-8")
    (app_dir / "main.py").write_text("# v1.4 app\n", encoding="utf-8")


class TestZimaOSComposeAndInstaller(unittest.TestCase):
    def test_01_docker_compose_official_x_casaos_and_cli_config(self):
        raw = COMPOSE_PATH.read_text(encoding="utf-8")
        self.assertRegex(raw, r"(?m)^name:\s*myserver-backend\s*$")
        self.assertNotIn("name: myserver-native-backend", raw)
        self.assertRegex(raw, r"(?m)^  index:\s*/\s*$")
        self.assertNotIn("index: /docs", raw)
        self.assertNotIn("algitha/myserver", raw)
        # Ensure ZimaOS Compose Editor never triggers "Resolve YAML placeholders before saving: <...>"
        self.assertIsNone(re.search(r"<[A-Za-z0-9_.-]+>", raw), f"Unexpected <placeholder> in compose:\n{raw}")

        self.assertIsNotNone(shutil.which("docker"), "docker binary is required for compose validation")
        cfg = _run_docker_compose_json(COMPOSE_PATH)
        self.assertEqual(cfg["name"], "myserver-backend")

        svc = cfg["services"]["myserver-backend"]
        self.assertEqual(svc["image"], "ghcr.io/gibranibang/myserver-backend:latest")
        self.assertEqual(svc["container_name"], "myserver-backend")
        self.assertEqual(svc["hostname"], "myserver-backend")
        self.assertEqual(svc.get("pull_policy"), "missing")
        self.assertEqual(svc["network_mode"], "host")
        self.assertEqual(svc["pid"], "host")
        self.assertTrue(svc["privileged"])
        self.assertNotIn("ports", svc)

        vols = {(v.get("type"), v.get("source"), v.get("target")) for v in svc.get("volumes", [])}
        self.assertIn(("bind", "/DATA/AppData/myserver-backend/data", "/app/data"), vols)
        self.assertIn(("bind", "/DATA/AppData/myserver-backend/app", "/app/app"), vols)
        self.assertIn(("bind", "/DATA/Backups", "/app/storage/Disk_Sistem"), vols)

        yaml_out = subprocess.run(
            ["docker", "compose", "-f", str(COMPOSE_PATH), "config"],
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        ).stdout
        self.assertIn("    x-casaos:", yaml_out)
        for required_token in (
            "MYSERVER_PORT",
            "MYSERVER_JWT_SECRET",
            'container: "8080"',
            "container: /app/data",
            "container: /app/app",
            "container: /app/storage/Disk_Sistem",
            "en_us:",
            "en_US:",
            "id_id:",
            "id_ID:",
        ):
            self.assertIn(required_token, yaml_out)

        root_xc = cfg.get("x-casaos", {})
        self.assertEqual(root_xc.get("id"), "myserver-backend")
        self.assertEqual(root_xc.get("main"), "myserver-backend")
        self.assertEqual(root_xc.get("index"), "/")
        self.assertEqual(root_xc.get("scheme"), "http")
        self.assertEqual(str(root_xc.get("port_map")), "8080")
        self.assertEqual(root_xc.get("architectures"), ["amd64", "arm64", "arm"])
        self.assertEqual(root_xc.get("author"), "Project Algitha")
        self.assertEqual(root_xc.get("developer"), "Project Algitha")
        self.assertIn("Gibranibang/My-Server-beta", root_xc.get("icon", ""))
        self.assertIn("Gibranibang/My-Server-beta", root_xc.get("thumbnail", ""))

    def test_02_dockerfile_installs_samba_and_copies_compose_baseline(self):
        text = DOCKERFILE_PATH.read_text(encoding="utf-8")
        non_comment_lines = [
            ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")
        ]
        joined = "\n".join(non_comment_lines)

        self.assertIn("samba", joined)
        self.assertIn("samba-common-bin", joined)
        self.assertIn("procps", joined)
        self.assertGreaterEqual(sum(1 for ln in non_comment_lines if "samba" in ln), 2)
        self.assertRegex(
            joined,
            r"COPY\s+requirements\.txt\s+\./",
        )
        self.assertRegex(
            joined,
            r"COPY\s+Dockerfile\s+docker-compose\.yml\s+\./",
        )
        pip_idx = joined.find("pip install")
        compose_copy_idx = joined.find("COPY Dockerfile docker-compose.yml ./")
        self.assertNotEqual(pip_idx, -1)
        self.assertGreater(compose_copy_idx, pip_idx, "docker-compose.yml must be copied AFTER pip install so custom mounts do not invalidate PyPI cache")
        self.assertIn("EXPOSE 8080", joined)
        self.assertIn("ffmpeg", joined)
        self.assertIn("MALLOC_ARENA_MAX=2", joined)
        self.assertIn(
            'CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${MYSERVER_PORT} --timeout-keep-alive 75 --limit-concurrency 512 --proxy-headers --forwarded-allow-ips=\'*\' --timeout-graceful-shutdown 30"]',
            joined,
        )
        cmd_line = [ln for ln in non_comment_lines if ln.startswith("CMD ")][0]
        self.assertNotIn("smbd", cmd_line)

    def test_03_installer_permissions_lf_stdlib_only_and_ordering(self):
        mode = stat.S_IMODE(INSTALLER_PATH.stat().st_mode)
        self.assertEqual(mode, 0o755, f"Expected 0o755, got {oct(mode)}")

        raw_bytes = INSTALLER_PATH.read_bytes()
        self.assertNotIn(b"\r\n", raw_bytes, "install_zimaos.sh must use LF line endings")

        text = raw_bytes.decode("utf-8")
        self.assertNotIn("PyYAML", text)
        self.assertNotRegex(text, r"\bimport\s+yaml\b")
        self.assertNotRegex(text, r"\bfrom\s+yaml\b")

        self.assertIn("/var/lib/casaos/apps/myserver-backend", text)
        self.assertIn("myserver-native-backend", text)
        self.assertIn("ghcr.io/gibranibang/myserver-backend:latest", text)
        self.assertIn("docker rm -f myserver-backend", text)
        self.assertNotIn("-X POST", text)

        extract_idx = text.find("PRESERVED_MOUNTS_FILE")
        sync_idx = text.find('if [ "$SCRIPT_DIR" != "$TARGET_DIR" ]')
        self.assertGreater(extract_idx, 0)
        self.assertGreater(sync_idx, extract_idx)

        # Ensure python3 extraction actually runs BEFORE the sync block
        py_extract_idx = text.find("python3", extract_idx)
        self.assertNotEqual(py_extract_idx, -1)
        self.assertLess(py_extract_idx, sync_idx, "Mount extraction must execute BEFORE copying/overwriting $TARGET_DIR")

    def test_04_installer_e2e_fresh_no_prior_compose_and_syncs_app_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script_dir = root / "pkg"
            target_dir = root / "appdata"
            storage_dir = root / "backups"
            casaos_compose = root / "casaos" / "myserver-backend" / "docker-compose.yml"
            log_file = root / "cmd.log"

            _seed_fake_script_dir(script_dir)
            bin_dir = _create_mock_bin_dir(root, log_file)

            env = os.environ.copy()
            env["PATH"] = f"{bin_dir}:{env['PATH']}"
            env["TARGET_DIR"] = str(target_dir)
            env["DATA_DIR"] = str(target_dir / "data")
            env["STORAGE_DIR"] = str(storage_dir)
            env["CASAOS_APP_DIR"] = str(casaos_compose.parent)
            env["CASAOS_COMPOSE"] = str(casaos_compose)
            env["MYSERVER_FORCE_LOCAL_BUILD"] = "1"
            env["MYSERVER_FORCE_LOCAL_BUILD"] = "1"

            proc = subprocess.run(
                ["bash", str(script_dir / "install_zimaos.sh")],
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, f"Installer failed:\n{proc.stdout}\n{proc.stderr}")
            self.assertTrue((target_dir / "app" / "main.py").is_file(), "Synced app/ directory must exist")
            self.assertTrue((target_dir / "docker-compose.yml").is_file())
            self.assertTrue(casaos_compose.is_file())

            cmds = log_file.read_text(encoding="utf-8")
            self.assertIn("-p myserver-native-backend down", cmds)
            self.assertIn(f"docker build --no-cache -t ghcr.io/gibranibang/myserver-backend:latest {target_dir}", cmds)
            self.assertIn(f"-p myserver-backend -f {casaos_compose} up -d", cmds)

            cfg = _run_docker_compose_json(casaos_compose)
            targets = [v["target"] for v in cfg["services"]["myserver-backend"]["volumes"]]
            self.assertEqual(sorted(targets), ["/app/app", "/app/data", "/app/storage/Disk_Sistem"])

    def test_05_installer_e2e_v130_pre_overwrite_upgrade_preserves_custom_mounts_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script_dir = root / "pkg"
            target_dir = root / "appdata"
            data_dir = target_dir / "data"
            storage_dir = root / "backups"
            casaos_compose = root / "casaos" / "myserver-backend" / "docker-compose.yml"
            log_file = root / "cmd.log"

            _seed_fake_script_dir(script_dir)
            bin_dir = _create_mock_bin_dir(root, log_file)

            # Simulate v1.3.0 pre-upgrade state: NO $CASAOS_COMPOSE, DB exists, old docker-compose.yml has custom mounts
            data_dir.mkdir(parents=True, exist_ok=True)
            (data_dir / "backup_meta.db").write_text("sqlite-placeholder", encoding="utf-8")
            (target_dir / "app").mkdir(parents=True, exist_ok=True)
            (target_dir / "app" / "main.py").write_text("# v1.3 app\n", encoding="utf-8")
            (target_dir / "docker-compose.yml").write_text(
                """name: myserver-native-backend
services:
  myserver-backend:
    image: myserver-backend:latest
    volumes:
      - /DATA/AppData/myserver-backend/data:/app/data
      - /DATA/Backups:/app/storage/Disk_Sistem
      - /media/USB_1TB:/app/storage/USB_1TB
      - "/media/USB 2TB:/app/storage/USB_2TB:ro"
""",
                encoding="utf-8",
            )

            env = os.environ.copy()
            env["PATH"] = f"{bin_dir}:{env['PATH']}"
            env["TARGET_DIR"] = str(target_dir)
            env["DATA_DIR"] = str(data_dir)
            env["STORAGE_DIR"] = str(storage_dir)
            env["CASAOS_APP_DIR"] = str(casaos_compose.parent)
            env["CASAOS_COMPOSE"] = str(casaos_compose)

            # Default mode prefers fast GHCR docker pull over slow NAS docker build
            proc_pull = subprocess.run(
                ["bash", str(script_dir / "install_zimaos.sh")],
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(proc_pull.returncode, 0, f"GHCR pull installer failed:\n{proc_pull.stdout}\n{proc_pull.stderr}")
            pull_cmds = log_file.read_text(encoding="utf-8")
            self.assertIn("docker pull ghcr.io/gibranibang/myserver-backend:latest", pull_cmds)
            self.assertNotIn("docker build", pull_cmds)
            log_file.write_text("", encoding="utf-8")

            env["MYSERVER_FORCE_LOCAL_BUILD"] = "1"

            # Run 1: upgrade from v1.3.0
            proc1 = subprocess.run(
                ["bash", str(script_dir / "install_zimaos.sh")],
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(proc1.returncode, 0, f"Run 1 failed:\n{proc1.stdout}\n{proc1.stderr}")

            for compose_file in (target_dir / "docker-compose.yml", casaos_compose):
                cfg = _run_docker_compose_json(compose_file)
                vols = cfg["services"]["myserver-backend"]["volumes"]
                by_target = {v["target"]: v for v in vols}
                self.assertIn("/app/storage/Disk_Sistem", by_target)
                self.assertIn("/app/storage/USB_1TB", by_target)
                self.assertEqual(by_target["/app/storage/USB_1TB"]["source"], "/media/USB_1TB")
                self.assertIn("/app/storage/USB_2TB", by_target)
                self.assertEqual(by_target["/app/storage/USB_2TB"]["source"], "/media/USB 2TB")
                self.assertTrue(by_target["/app/storage/USB_2TB"].get("read_only"))
                # No duplicate Disk_Sistem or custom targets
                targets = [v["target"] for v in vols]
                self.assertEqual(len(targets), len(set(targets)), f"Duplicate targets in {compose_file}: {targets}")

            # Run 2: idempotency check (must not duplicate any mount)
            proc2 = subprocess.run(
                ["bash", str(script_dir / "install_zimaos.sh")],
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(proc2.returncode, 0, f"Run 2 failed:\n{proc2.stdout}\n{proc2.stderr}")

            for compose_file in (target_dir / "docker-compose.yml", casaos_compose):
                cfg2 = _run_docker_compose_json(compose_file)
                targets2 = [v["target"] for v in cfg2["services"]["myserver-backend"]["volumes"]]
                self.assertEqual(targets2.count("/app/storage/Disk_Sistem"), 1)
                self.assertEqual(targets2.count("/app/storage/USB_1TB"), 1)
                self.assertEqual(targets2.count("/app/storage/USB_2TB"), 1)
                self.assertEqual(cfg2["x-casaos"]["index"], "/")

    def test_06_installer_preserves_casaos_compose_long_and_short_mounts_without_touching_xcasaos(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script_dir = root / "pkg"
            target_dir = root / "appdata"
            data_dir = target_dir / "data"
            storage_dir = root / "backups"
            casaos_compose = root / "casaos" / "myserver-backend" / "docker-compose.yml"
            log_file = root / "cmd.log"

            _seed_fake_script_dir(script_dir)
            bin_dir = _create_mock_bin_dir(root, log_file)

            data_dir.mkdir(parents=True, exist_ok=True)
            (data_dir / "backup_meta.db").write_text("sqlite-placeholder", encoding="utf-8")
            casaos_compose.parent.mkdir(parents=True, exist_ok=True)
            # Simulate Go yaml.v3 zero-indent list formatting in $CASAOS_COMPOSE with custom mounts
            casaos_compose.write_text(
                """name: myserver-backend
services:
  myserver-backend:
    image: myserver-backend:latest
    volumes:
    - target: /app/data
      source: /DATA/AppData/myserver-backend/data
      type: bind
    - target: /app/storage/NVMe_Pool
      source: /mnt/nvme
      type: bind
    - /mnt/hdd:/app/storage/HDD_Pool
    x-casaos:
      volumes:
        - container: /app/storage/Disk_Sistem
          description:
            en_us: "System disk"
x-casaos:
  id: myserver-backend
  main: myserver-backend
  index: /
""",
                encoding="utf-8",
            )

            env = os.environ.copy()
            env["PATH"] = f"{bin_dir}:{env['PATH']}"
            env["TARGET_DIR"] = str(target_dir)
            env["DATA_DIR"] = str(data_dir)
            env["STORAGE_DIR"] = str(storage_dir)
            env["CASAOS_APP_DIR"] = str(casaos_compose.parent)
            env["CASAOS_COMPOSE"] = str(casaos_compose)

            # Default mode prefers fast GHCR docker pull over slow NAS docker build
            proc_pull = subprocess.run(
                ["bash", str(script_dir / "install_zimaos.sh")],
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(proc_pull.returncode, 0, f"GHCR pull installer failed:\n{proc_pull.stdout}\n{proc_pull.stderr}")
            pull_cmds = log_file.read_text(encoding="utf-8")
            self.assertIn("docker pull ghcr.io/gibranibang/myserver-backend:latest", pull_cmds)
            self.assertNotIn("docker build", pull_cmds)
            log_file.write_text("", encoding="utf-8")

            env["MYSERVER_FORCE_LOCAL_BUILD"] = "1"

            proc = subprocess.run(
                ["bash", str(script_dir / "install_zimaos.sh")],
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, f"Installer failed:\n{proc.stdout}\n{proc.stderr}")

            cfg = _run_docker_compose_json(casaos_compose)
            by_target = {v["target"]: v for v in cfg["services"]["myserver-backend"]["volumes"]}
            self.assertEqual(by_target["/app/storage/NVMe_Pool"]["source"], "/mnt/nvme")
            self.assertEqual(by_target["/app/storage/HDD_Pool"]["source"], "/mnt/hdd")
            self.assertEqual(by_target["/app/storage/Disk_Sistem"]["source"], "/DATA/Backups")
            self.assertEqual(by_target["/app/app"]["source"], "/DATA/AppData/myserver-backend/app")
            self.assertEqual(cfg["x-casaos"]["index"], "/")

    def test_07_installer_fallback_when_casaos_dir_unavailable_and_security_clean(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script_dir = root / "pkg"
            target_dir = root / "appdata"
            storage_dir = root / "backups"
            # Place a regular file where CASAOS_APP_DIR parent would be so mkdir fails cleanly
            blocking_file = root / "blocked_casaos"
            blocking_file.write_text("readonly-marker", encoding="utf-8")
            casaos_compose = blocking_file / "myserver-backend" / "docker-compose.yml"
            log_file = root / "cmd.log"

            _seed_fake_script_dir(script_dir)
            bin_dir = _create_mock_bin_dir(root, log_file)

            env = os.environ.copy()
            env["PATH"] = f"{bin_dir}:{env['PATH']}"
            env["TARGET_DIR"] = str(target_dir)
            env["DATA_DIR"] = str(target_dir / "data")
            env["STORAGE_DIR"] = str(storage_dir)
            env["CASAOS_COMPOSE"] = str(casaos_compose)

            proc = subprocess.run(
                ["bash", str(script_dir / "install_zimaos.sh")],
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, f"Fallback failed:\n{proc.stdout}\n{proc.stderr}")
            cmds = log_file.read_text(encoding="utf-8")
            self.assertIn(f"-p myserver-backend -f {target_dir / 'docker-compose.yml'} up -d", cmds)

        if str(BACKEND_DIR) not in sys.path:
            sys.path.insert(0, str(BACKEND_DIR))
        if str(BACKEND_DIR / "tests") not in sys.path:
            sys.path.insert(0, str(BACKEND_DIR / "tests"))
        from test_config_security import TestBackendConfigSecurity
        sec_case = TestBackendConfigSecurity("test_backend_source_has_no_personal_or_ip_hardcodings")
        sec_case.test_backend_source_has_no_personal_or_ip_hardcodings()

    def test_08_installer_builds_before_down_rolls_back_on_build_failure_and_preserves_custom_disk_sistem(self):
        # 1. Build-before-down ordering and custom /app/storage/Disk_Sistem preservation (CR-06, WR-07)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script_dir = root / "pkg"
            target_dir = root / "appdata"
            data_dir = target_dir / "data"
            storage_dir = root / "backups"
            casaos_compose = root / "casaos" / "myserver-backend" / "docker-compose.yml"
            log_file = root / "cmd.log"

            _seed_fake_script_dir(script_dir)
            bin_dir = _create_mock_bin_dir(root, log_file)

            data_dir.mkdir(parents=True, exist_ok=True)
            (data_dir / "backup_meta.db").write_text("sqlite-placeholder", encoding="utf-8")
            casaos_compose.parent.mkdir(parents=True, exist_ok=True)
            casaos_compose.write_text(
                """name: myserver-backend
services:
  myserver-backend:
    image: myserver-backend:latest
    volumes:
      - target: /app/data
        source: /DATA/AppData/myserver-backend/data
        type: bind
      - target: /app/storage/Disk_Sistem
        source: /mnt/custom_pool_root
        type: bind
""",
                encoding="utf-8",
            )

            env = os.environ.copy()
            env["PATH"] = f"{bin_dir}:{env['PATH']}"
            env["TARGET_DIR"] = str(target_dir)
            env["DATA_DIR"] = str(data_dir)
            env["STORAGE_DIR"] = str(storage_dir)
            env["CASAOS_APP_DIR"] = str(casaos_compose.parent)
            env["CASAOS_COMPOSE"] = str(casaos_compose)

            # Default mode prefers fast GHCR docker pull over slow NAS docker build
            proc_pull = subprocess.run(
                ["bash", str(script_dir / "install_zimaos.sh")],
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(proc_pull.returncode, 0, f"GHCR pull installer failed:\n{proc_pull.stdout}\n{proc_pull.stderr}")
            pull_cmds = log_file.read_text(encoding="utf-8")
            self.assertIn("docker pull ghcr.io/gibranibang/myserver-backend:latest", pull_cmds)
            self.assertNotIn("docker build", pull_cmds)
            log_file.write_text("", encoding="utf-8")

            env["MYSERVER_FORCE_LOCAL_BUILD"] = "1"

            proc = subprocess.run(
                ["bash", str(script_dir / "install_zimaos.sh")],
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, f"Installer failed:\n{proc.stdout}\n{proc.stderr}")

            cmds = log_file.read_text(encoding="utf-8")
            build_pos = cmds.find("docker build -t ghcr.io/gibranibang/myserver-backend:latest")
            self.assertNotIn("docker build --no-cache", cmds, "update mode should reuse Docker cache unless forced")
            down_pos = cmds.find(" down")
            rm_pos = cmds.find("docker rm -f myserver-backend")
            up_pos = cmds.find(" up -d")
            self.assertNotEqual(build_pos, -1)
            self.assertNotEqual(down_pos, -1)
            self.assertNotEqual(rm_pos, -1)
            self.assertLess(build_pos, down_pos, "docker build must run BEFORE down so running stack stays intact on build failure")
            self.assertLess(down_pos, rm_pos)
            self.assertLess(rm_pos, up_pos)

            cfg = _run_docker_compose_json(casaos_compose)
            by_target = {v["target"]: v for v in cfg["services"]["myserver-backend"]["volumes"]}
            self.assertEqual(by_target["/app/storage/Disk_Sistem"]["source"], "/mnt/custom_pool_root")

        # 2. Failed docker build during update mode rolls back app + compose + Dockerfile + requirements without stopping old container
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script_dir = root / "pkg"
            target_dir = root / "appdata"
            data_dir = target_dir / "data"
            storage_dir = root / "backups"
            casaos_compose = root / "casaos" / "myserver-backend" / "docker-compose.yml"
            log_file = root / "cmd_fail.log"

            _seed_fake_script_dir(script_dir)
            bin_dir = _create_mock_bin_dir(root, log_file, fail_build=True)

            data_dir.mkdir(parents=True, exist_ok=True)
            (data_dir / "backup_meta.db").write_text("sqlite-placeholder", encoding="utf-8")
            (target_dir / "app").mkdir(parents=True, exist_ok=True)
            (target_dir / "app" / "main.py").write_text("# v1.3 old app\n", encoding="utf-8")
            (target_dir / "Dockerfile").write_text("FROM old:1.3\n", encoding="utf-8")
            (target_dir / "requirements.txt").write_text("old-req==1.0\n", encoding="utf-8")
            old_compose_txt = "name: myserver-backend\nservices:\n  myserver-backend:\n    image: old:1.3\n"
            (target_dir / "docker-compose.yml").write_text(old_compose_txt, encoding="utf-8")
            casaos_compose.parent.mkdir(parents=True, exist_ok=True)
            casaos_compose.write_text(old_compose_txt, encoding="utf-8")

            before_mounts = set(Path("/tmp").glob("myserver_preserved_mounts.*.json"))

            env = os.environ.copy()
            env["PATH"] = f"{bin_dir}:{env['PATH']}"
            env["TARGET_DIR"] = str(target_dir)
            env["DATA_DIR"] = str(data_dir)
            env["STORAGE_DIR"] = str(storage_dir)
            env["CASAOS_APP_DIR"] = str(casaos_compose.parent)
            env["CASAOS_COMPOSE"] = str(casaos_compose)

            env["MYSERVER_FORCE_LOCAL_BUILD"] = "1"

            proc_fail = subprocess.run(
                ["bash", str(script_dir / "install_zimaos.sh")],
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertNotEqual(proc_fail.returncode, 0)
            self.assertEqual((target_dir / "app" / "main.py").read_text(encoding="utf-8"), "# v1.3 old app\n")
            self.assertEqual((target_dir / "Dockerfile").read_text(encoding="utf-8"), "FROM old:1.3\n")
            self.assertEqual((target_dir / "requirements.txt").read_text(encoding="utf-8"), "old-req==1.0\n")
            self.assertEqual((target_dir / "docker-compose.yml").read_text(encoding="utf-8"), old_compose_txt)
            self.assertEqual(casaos_compose.read_text(encoding="utf-8"), old_compose_txt)
            self.assertFalse((target_dir / "app.bak").exists())

            cmds_fail = log_file.read_text(encoding="utf-8")
            self.assertNotIn(" down", cmds_fail, "Running container must NOT be stopped when docker build fails")
            after_mounts = set(Path("/tmp").glob("myserver_preserved_mounts.*.json"))
            self.assertEqual(after_mounts - before_mounts, set())


if __name__ == "__main__":
    unittest.main(verbosity=2)

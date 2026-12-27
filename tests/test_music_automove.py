import os
import shutil
import tempfile
import time
import unittest
from unittest.mock import patch

from app import config as app_config
from app import database as app_db
from app.routers import music_automove as am


def _set_old_mtime(path: str, age_sec: float = 120.0) -> None:
    ts = time.time() - age_sec
    os.utime(path, (ts, ts))


class TestMusicAutoMoveDataSafety(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="myserver_automove_test_")
        self.storage = os.path.join(self.tmp, "storage")
        self.data = os.path.join(self.tmp, "data")
        self.db_path = os.path.join(self.data, "myserver.db")
        os.makedirs(self.storage, exist_ok=True)
        os.makedirs(self.data, exist_ok=True)

        self.ssd_a = os.path.join(self.storage, "SSD", "DownloadsA")
        self.ssd_b = os.path.join(self.storage, "SSD", "DownloadsB")
        self.ssd_sibling = os.path.join(self.storage, "SSD", "KeepSafe")
        self.hdd_a = os.path.join(self.storage, "HDD_A", "Music")
        self.hdd_b = os.path.join(self.storage, "HDD_B", "Music")
        for d in (self.ssd_a, self.ssd_b, self.ssd_sibling, self.hdd_a, self.hdd_b):
            os.makedirs(d, exist_ok=True)

        self._orig_db = app_db.DB_PATH
        self._orig_cfg_db = app_config.DB_PATH
        self._orig_cfg_stor = app_config.STORAGE_DIR

        app_db.DB_PATH = self.db_path
        app_config.DB_PATH = self.db_path
        app_config.STORAGE_DIR = self.storage
        app_db.init_db(self.db_path)
        am._DB_READY.clear()
        am.init_automove_tables(self.db_path)

        self.u1 = app_db.create_or_update_user("alice", "Pass!1234", "user", ["SSD", "HDD_A"], db_path=self.db_path)
        self.u2 = app_db.create_or_update_user("bob", "Pass!1234", "user", ["SSD", "HDD_B"], db_path=self.db_path)

    def tearDown(self):
        app_db.DB_PATH = self._orig_db
        app_config.DB_PATH = self._orig_cfg_db
        app_config.STORAGE_DIR = self._orig_cfg_stor
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_01_happy_path_moves_album_and_companions_keeps_root(self):
        alb = os.path.join(self.ssd_a, "Artist - Album")
        os.makedirs(alb)
        files = {
            "01 - Track.flac": b"FLACDATA" * 100,
            "01 - Track.lrc": b"[00:01.00]Hello",
            "cover.jpg": b"\xff\xd8\xff\xe0COVER",
            "notes.txt": b"ignore non-music file",
        }
        for name, data in files.items():
            fp = os.path.join(alb, name)
            with open(fp, "wb") as f:
                f.write(data)
            _set_old_mtime(fp, 120)

        am.upsert_rule(
            self.u1["id"], enabled=True, source_path="SSD/DownloadsA", dest_path="HDD_A/Music",
            interval_minutes=15, conflict_mode="replace_always", bandwidth_mbps=0,
            updated_by="admin", storage_root=self.storage, db_path=self.db_path,
        )
        res = am.execute_automove_rule(
            self.u1["id"], storage_root=self.storage, db_path=self.db_path,
            settle_seconds=45, min_free_bytes=0, notify=False,
        )
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["moved_count"], 3)
        self.assertTrue(os.path.isdir(self.ssd_a))  # Root watch folder NEVER deleted
        self.assertEqual(open(os.path.join(self.hdd_a, "Artist - Album", "01 - Track.flac"), "rb").read(), files["01 - Track.flac"])
        self.assertTrue(os.path.isfile(os.path.join(self.hdd_a, "Artist - Album", "cover.jpg")))
        self.assertTrue(os.path.isfile(os.path.join(self.hdd_a, "Artist - Album", "01 - Track.lrc")))
        # Non-music notes.txt untouched in source so album folder stays intact
        self.assertTrue(os.path.isfile(os.path.join(alb, "notes.txt")))

        # Pure music subfolder IS removed when empty
        alb2 = os.path.join(self.ssd_a, "CleanAlbum")
        os.makedirs(alb2)
        f2 = os.path.join(alb2, "song.mp3")
        with open(f2, "wb") as f:
            f.write(b"MP3" * 50)
        _set_old_mtime(f2, 120)
        res2 = am.execute_automove_rule(
            self.u1["id"], storage_root=self.storage, db_path=self.db_path,
            settle_seconds=45, min_free_bytes=0, notify=False,
        )
        self.assertEqual(res2["moved_count"], 1)
        self.assertFalse(os.path.exists(alb2))
        self.assertTrue(os.path.isdir(self.ssd_a))

    def test_02_strict_jail_and_symlink_safety(self):
        # Put important file in sibling folder and symlink to it inside DownloadsA
        outside_file = os.path.join(self.ssd_sibling, "precious.mp3")
        with open(outside_file, "wb") as f:
            f.write(b"KEEP_ME")
        _set_old_mtime(outside_file, 120)

        sym_file = os.path.join(self.ssd_a, "escape.mp3")
        os.symlink(outside_file, sym_file)

        sym_dir = os.path.join(self.ssd_a, "escape_dir")
        os.symlink(self.ssd_sibling, sym_dir)

        am.upsert_rule(
            self.u1["id"], enabled=True, source_path="SSD/DownloadsA", dest_path="HDD_A/Music",
            interval_minutes=15, conflict_mode="replace_always", bandwidth_mbps=0,
            updated_by="admin", storage_root=self.storage, db_path=self.db_path,
        )
        res = am.execute_automove_rule(
            self.u1["id"], storage_root=self.storage, db_path=self.db_path,
            settle_seconds=45, min_free_bytes=0, notify=False,
        )
        self.assertEqual(res["moved_count"], 0)
        self.assertTrue(os.path.isfile(outside_file))
        self.assertEqual(open(outside_file, "rb").read(), b"KEEP_ME")
        self.assertFalse(os.path.exists(os.path.join(self.hdd_a, "escape.mp3")))
        self.assertTrue(os.path.islink(sym_file))
        self.assertTrue(os.path.islink(sym_dir))
        self.assertFalse(am._is_strictly_inside(self.ssd_a, self.ssd_a))
        self.assertFalse(am._is_strictly_inside(outside_file, self.ssd_a))

    def test_03_quiescence_and_temp_file_defers_entire_album(self):
        alb = os.path.join(self.ssd_a, "DownloadingAlbum")
        os.makedirs(alb)
        done_f = os.path.join(alb, "01 - Done.mp3")
        part_f = os.path.join(alb, "02 - Active.mp3.part")
        with open(done_f, "wb") as f:
            f.write(b"OK")
        with open(part_f, "wb") as f:
            f.write(b"PART")
        _set_old_mtime(done_f, 120)
        _set_old_mtime(part_f, 120)

        am.upsert_rule(
            self.u1["id"], enabled=True, source_path="SSD/DownloadsA", dest_path="HDD_A/Music",
            interval_minutes=15, conflict_mode="replace_always", bandwidth_mbps=0,
            updated_by="admin", storage_root=self.storage, db_path=self.db_path,
        )
        res = am.execute_automove_rule(
            self.u1["id"], storage_root=self.storage, db_path=self.db_path,
            settle_seconds=45, min_free_bytes=0, notify=False,
        )
        self.assertEqual(res["moved_count"], 0)
        self.assertEqual(res["deferred_count"], 1)
        self.assertTrue(os.path.isfile(done_f))

        # Remove .part but touch done_f to simulate recent ffmpeg write (< 45s)
        os.remove(part_f)
        now = time.time()
        os.utime(done_f, (now - 5, now - 5))
        res2 = am.execute_automove_rule(
            self.u1["id"], storage_root=self.storage, db_path=self.db_path,
            settle_seconds=45, min_free_bytes=0, now_ts=now, notify=False,
        )
        self.assertEqual(res2["moved_count"], 0)
        self.assertEqual(res2["deferred_count"], 1)
        self.assertTrue(os.path.isfile(done_f))

    def test_04_atomic_replace_preserves_old_hdd_and_src_on_mid_copy_failure(self):
        src = os.path.join(self.ssd_a, "track.flac")
        dst = os.path.join(self.hdd_a, "track.flac")
        with open(src, "wb") as f:
            f.write(b"NEW_DATA" * 1024)
        with open(dst, "wb") as f:
            f.write(b"OLD_GOOD_HDD")
        _set_old_mtime(src, 120)

        am.upsert_rule(
            self.u1["id"], enabled=True, source_path="SSD/DownloadsA", dest_path="HDD_A/Music",
            interval_minutes=15, conflict_mode="replace_always", bandwidth_mbps=0,
            updated_by="admin", storage_root=self.storage, db_path=self.db_path,
        )

        def boom(copied, tmp_path):
            raise IOError("Simulated power loss / disk disconnect")

        res = am.execute_automove_rule(
            self.u1["id"], storage_root=self.storage, db_path=self.db_path,
            settle_seconds=45, min_free_bytes=0, notify=False, test_hook_after_bytes=boom,
        )
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["moved_count"], 0)
        # Old HDD file and SSD source MUST BOTH be 100% intact, zero leftover tmp files!
        self.assertEqual(open(dst, "rb").read(), b"OLD_GOOD_HDD")
        self.assertEqual(open(src, "rb").read(), b"NEW_DATA" * 1024)
        leftover_tmps = [x for x in os.listdir(self.hdd_a) if am.TEMP_SUFFIX in x]
        self.assertEqual(leftover_tmps, [])

    def test_05_source_mutating_during_copy_aborts_cleanly(self):
        src = os.path.join(self.ssd_a, "live.mp3")
        with open(src, "wb") as f:
            f.write(b"A" * 2048)
        _set_old_mtime(src, 120)
        am.upsert_rule(
            self.u1["id"], enabled=True, source_path="SSD/DownloadsA", dest_path="HDD_A/Music",
            interval_minutes=15, conflict_mode="replace_always", bandwidth_mbps=0,
            updated_by="admin", storage_root=self.storage, db_path=self.db_path,
        )

        mutated = {"done": False}
        def mutate(copied, tmp_path):
            if not mutated["done"]:
                mutated["done"] = True
                with open(src, "ab") as f:
                    f.write(b"EXTRA")

        res = am.execute_automove_rule(
            self.u1["id"], storage_root=self.storage, db_path=self.db_path,
            settle_seconds=45, min_free_bytes=0, notify=False, test_hook_after_bytes=mutate,
        )
        self.assertEqual(res["status"], "error")
        self.assertTrue(os.path.isfile(src))
        self.assertFalse(os.path.exists(os.path.join(self.hdd_a, "live.mp3")))

    def test_06_conflict_modes_skip_and_replace_if_better(self):
        src_small = os.path.join(self.ssd_a, "song.mp3")
        dst_big = os.path.join(self.hdd_a, "song.mp3")
        with open(src_small, "wb") as f:
            f.write(b"SMALL")
        with open(dst_big, "wb") as f:
            f.write(b"BIG_LOSSLESS_DATA")
        _set_old_mtime(src_small, 200)
        _set_old_mtime(dst_big, 100)

        # replace_if_better keeps bigger/newer HDD file and leaves SSD source untouched
        am.upsert_rule(
            self.u1["id"], enabled=True, source_path="SSD/DownloadsA", dest_path="HDD_A/Music",
            interval_minutes=15, conflict_mode="replace_if_better", bandwidth_mbps=0,
            updated_by="admin", storage_root=self.storage, db_path=self.db_path,
        )
        res = am.execute_automove_rule(
            self.u1["id"], storage_root=self.storage, db_path=self.db_path,
            settle_seconds=45, min_free_bytes=0, notify=False,
        )
        self.assertEqual(res["skipped_count"], 1)
        self.assertEqual(open(dst_big, "rb").read(), b"BIG_LOSSLESS_DATA")
        self.assertTrue(os.path.isfile(src_small))

        # replace_always atomically replaces
        am.upsert_rule(
            self.u1["id"], enabled=True, source_path="SSD/DownloadsA", dest_path="HDD_A/Music",
            interval_minutes=15, conflict_mode="replace_always", bandwidth_mbps=0,
            updated_by="admin", storage_root=self.storage, db_path=self.db_path,
        )
        res2 = am.execute_automove_rule(
            self.u1["id"], storage_root=self.storage, db_path=self.db_path,
            settle_seconds=45, min_free_bytes=0, notify=False,
        )
        self.assertEqual(res2["replaced_count"], 1)
        self.assertEqual(open(dst_big, "rb").read(), b"SMALL")
        self.assertFalse(os.path.exists(src_small))

    def test_07_low_disk_space_aborts_before_copy(self):
        src = os.path.join(self.ssd_a, "big.flac")
        with open(src, "wb") as f:
            f.write(b"X" * 1024)
        _set_old_mtime(src, 120)
        am.upsert_rule(
            self.u1["id"], enabled=True, source_path="SSD/DownloadsA", dest_path="HDD_A/Music",
            interval_minutes=15, conflict_mode="replace_always", bandwidth_mbps=0,
            updated_by="admin", storage_root=self.storage, db_path=self.db_path,
        )
        fake_usage = shutil._ntuple_diskusage(total=10000, used=9900, free=100)
        with patch("shutil.disk_usage", return_value=fake_usage):
            res = am.execute_automove_rule(
                self.u1["id"], storage_root=self.storage, db_path=self.db_path,
                settle_seconds=45, min_free_bytes=512, notify=False,
            )
        self.assertEqual(res["status"], "error")
        self.assertIn("Low HDD free space", res["error"])
        self.assertTrue(os.path.isfile(src))
        self.assertFalse(os.path.exists(os.path.join(self.hdd_a, "big.flac")))

    def test_08_multi_user_overlap_and_antiloop_and_parallel_config(self):
        am.upsert_rule(
            self.u1["id"], enabled=True, source_path="SSD/DownloadsA", dest_path="HDD_A/Music",
            interval_minutes=15, conflict_mode="replace_always", bandwidth_mbps=40,
            updated_by="admin", storage_root=self.storage, db_path=self.db_path,
        )
        # Same source for user 2 rejected
        with self.assertRaises(ValueError):
            am.upsert_rule(
                self.u2["id"], enabled=True, source_path="SSD/DownloadsA", dest_path="HDD_B/Music",
                interval_minutes=15, conflict_mode="replace_always", bandwidth_mbps=40,
                updated_by="admin", storage_root=self.storage, db_path=self.db_path,
            )
        # Nested source for user 2 rejected
        with self.assertRaises(ValueError):
            am.upsert_rule(
                self.u2["id"], enabled=True, source_path="SSD/DownloadsA/Sub", dest_path="HDD_B/Music",
                interval_minutes=15, conflict_mode="replace_always", bandwidth_mbps=40,
                updated_by="admin", storage_root=self.storage, db_path=self.db_path,
            )
        # Dest inside source rejected
        with self.assertRaises(ValueError):
            am.upsert_rule(
                self.u2["id"], enabled=True, source_path="SSD/DownloadsB", dest_path="SSD/DownloadsB/Out",
                interval_minutes=15, conflict_mode="replace_always", bandwidth_mbps=40,
                updated_by="admin", storage_root=self.storage, db_path=self.db_path,
            )
        # Parallel clamp 1..3
        self.assertEqual(am.set_max_parallel_jobs(2, db_path=self.db_path), 2)
        self.assertEqual(am.get_max_parallel_jobs(db_path=self.db_path), 2)
        self.assertEqual(am.set_max_parallel_jobs(99, db_path=self.db_path), 3)
        self.assertEqual(am.set_max_parallel_jobs(0, db_path=self.db_path), 1)


if __name__ == "__main__":
    unittest.main()

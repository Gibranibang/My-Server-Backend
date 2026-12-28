import os
import tempfile
import unittest

from app.routers.music_library import _scan_server_audio_tree


def _touch(path: str, content: bytes = b"audio") -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(content)


class MusicLibraryScanTests(unittest.TestCase):
    def test_scans_more_than_240_album_folders_without_truncating(self):
        with tempfile.TemporaryDirectory() as tmp:
            for i in range(1, 266):
                _touch(os.path.join(tmp, "ExternalHDD", "Music", f"Album_{i:03d}", f"track_{i:03d}.mp3"))
            res = _scan_server_audio_tree(tmp, ["ExternalHDD/Music"], "admin", None, True)
            self.assertEqual(res["status"], "ok")
            self.assertFalse(res["truncated"])
            self.assertEqual(len(res["tracks"]), 265)
            rels = {t["relative_path"] for t in res["tracks"]}
            self.assertIn("ExternalHDD/Music/Album_265/track_265.mp3", rels)

    def test_manual_mode_includes_backup_subfolder_and_sidecar_cover(self):
        with tempfile.TemporaryDirectory() as tmp:
            _touch(os.path.join(tmp, "MyMusic", "Backup", "live.flac"))
            _touch(os.path.join(tmp, "MyMusic", "Backup", "cover.jpg"), b"jpg")
            res = _scan_server_audio_tree(tmp, ["mymusic"], "admin", None, True)
            rels = {t["relative_path"] for t in res["tracks"]}
            self.assertIn("MyMusic/Backup/live.flac", rels)
            self.assertEqual(res["dir_covers"].get("MyMusic/Backup"), "MyMusic/Backup/cover.jpg")

    def test_auto_mode_discovers_hdd_music_and_server_downloads(self):
        with tempfile.TemporaryDirectory() as tmp:
            _touch(os.path.join(tmp, "ExternalHDD", "Music", "old.mp3"))
            _touch(os.path.join(tmp, "ServerDisk", "Downloads", "new_song.mp3"))
            _touch(os.path.join(tmp, "ServerDisk", "Backup", "ignored.mp3"))
            res = _scan_server_audio_tree(tmp, [], "admin", None, True)
            rels = {t["relative_path"] for t in res["tracks"]}
            self.assertIn("ExternalHDD/Music/old.mp3", rels)
            self.assertIn("ServerDisk/Downloads/new_song.mp3", rels)
            self.assertNotIn("ServerDisk/Backup/ignored.mp3", rels)

    def test_acl_isolation_and_symlink_loop_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            _touch(os.path.join(tmp, "DiskA", "Music", "allowed.mp3"))
            _touch(os.path.join(tmp, "DiskB", "Music", "secret.mp3"))
            loop_link = os.path.join(tmp, "DiskA", "Music", "loop_dir")
            try:
                os.symlink(os.path.join(tmp, "DiskA", "Music"), loop_link)
            except OSError:
                pass
            res = _scan_server_audio_tree(tmp, [], "alice", ["DiskA"], False)
            rels = {t["relative_path"] for t in res["tracks"]}
            self.assertIn("DiskA/Music/allowed.mp3", rels)
            self.assertNotIn("DiskB/Music/secret.mp3", rels)


if __name__ == "__main__":
    unittest.main()

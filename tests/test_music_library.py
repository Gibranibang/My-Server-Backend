import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

BACKEND_DIR = str(Path(__file__).resolve().parent.parent)
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app.database import (
    create_or_update_user,
    delete_music_playlist,
    get_music_library_state,
    get_user_by_username,
    init_db,
    merge_music_library_legacy,
    move_music_library_paths,
    record_music_play_event,
    remove_music_library_paths,
    set_music_favorite,
    update_music_user_state,
    upsert_music_playlist,
    _MUSIC_STATE_UNSET,
)
from app.models import (
    MusicFavoriteToggleRequest,
    MusicLibraryMergeRequest,
    MusicPlayEventRequest,
    MusicPlaylistUpsertRequest,
    MusicUserStateUpdateRequest,
)
from app.routers import music_library

try:
    from fastapi.testclient import TestClient
    from app.main import app
    from app.auth import create_access_token
    _HAS_FASTAPI = True
except ImportError:
    TestClient = None
    app = None
    create_access_token = None
    _HAS_FASTAPI = False


class MusicLibraryDbTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "music_lib.db")
        init_db(self.db_path)
        create_or_update_user("alice", "AlicePass123!", role="admin", allowed_disks=[], db_path=self.db_path)
        create_or_update_user("bob", "BobPass123!", role="user", allowed_disks=[], db_path=self.db_path)
        self.alice = get_user_by_username("alice", db_path=self.db_path)
        self.bob = get_user_by_username("bob", db_path=self.db_path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_favorites_isolation_and_validation(self):
        k, st = set_music_favorite(self.alice["id"], "server:Music/A/song1.mp3", favorite=True, db_path=self.db_path)
        self.assertEqual(k, "server:Music/A/song1.mp3")
        self.assertTrue(st)

        # Toggle off
        _, st2 = set_music_favorite(self.alice["id"], "server:Music/A/song1.mp3", favorite=None, db_path=self.db_path)
        self.assertFalse(st2)

        # Toggle back on
        _, st3 = set_music_favorite(self.alice["id"], "server:Music/A/song1.mp3", favorite=None, db_path=self.db_path)
        self.assertTrue(st3)

        # Bob is isolated
        self.assertEqual(get_music_library_state(self.bob["id"], db_path=self.db_path)["favorites"], [])
        self.assertEqual(get_music_library_state(self.alice["id"], db_path=self.db_path)["favorites"], ["server:Music/A/song1.mp3"])

        # Phone & traversal rejected
        with self.assertRaises(ValueError):
            set_music_favorite(self.alice["id"], "phone:/sdcard/x.mp3", db_path=self.db_path)
        with self.assertRaises(ValueError):
            set_music_favorite(self.alice["id"], "server:../secret.mp3", db_path=self.db_path)

    def test_playlists_crud_order_and_cross_user_protection(self):
        pl = upsert_music_playlist(
            self.alice["id"],
            name="Road Trip",
            tracks=["server:Music/z.mp3", "server:Music/a.mp3", "phone:/sdcard/local.mp3", "server:Music/z.mp3"],
            db_path=self.db_path,
        )
        # Order preserved and duplicates removed
        self.assertEqual(pl["tracks"], ["server:Music/z.mp3", "server:Music/a.mp3", "phone:/sdcard/local.mp3"])

        # Bob cannot overwrite or delete Alice's playlist
        with self.assertRaises(PermissionError):
            upsert_music_playlist(self.bob["id"], name="Hacked", tracks=[], playlist_id=pl["id"], db_path=self.db_path)
        self.assertFalse(delete_music_playlist(self.bob["id"], pl["id"], db_path=self.db_path))

        # Alice updates playlist tracks and deletes it
        pl2 = upsert_music_playlist(self.alice["id"], name="Road Trip 2", tracks=["server:Music/a.mp3"], playlist_id=pl["id"], db_path=self.db_path)
        self.assertEqual(pl2["id"], pl["id"])
        self.assertEqual(pl2["name"], "Road Trip 2")
        self.assertEqual(pl2["tracks"], ["server:Music/a.mp3"])
        self.assertTrue(delete_music_playlist(self.alice["id"], pl["id"], db_path=self.db_path))
        self.assertEqual(get_music_library_state(self.alice["id"], db_path=self.db_path)["playlists"], [])

    def test_play_events_most_played_and_recently_played_ordering(self):
        record_music_play_event(self.alice["id"], "server:Music/old.mp3", played_at=1000, db_path=self.db_path)
        record_music_play_event(self.alice["id"], "server:Music/old.mp3", played_at=2000, db_path=self.db_path)
        r3 = record_music_play_event(self.alice["id"], "server:Music/new.mp3", played_at=5000, db_path=self.db_path)
        self.assertEqual(r3["play_count"], 1)

        st = get_music_library_state(self.alice["id"], db_path=self.db_path)
        self.assertEqual(st["play_counts"]["server:Music/old.mp3"], 2)
        self.assertEqual(st["play_counts"]["server:Music/new.mp3"], 1)
        self.assertEqual([x["key"] for x in st["recently_played"]], ["server:Music/new.mp3", "server:Music/old.mp3"])

        # Bob sees nothing
        bst = get_music_library_state(self.bob["id"], db_path=self.db_path)
        self.assertEqual(bst["play_counts"], {})
        self.assertEqual(bst["recently_played"], [])

    def test_user_state_partial_update_and_audio_prefs_clamping(self):
        s1 = update_music_user_state(
            self.alice["id"],
            last_played={"key": "server:Music/a.mp3", "time": 42.5, "updated_at": 10000},
            server_folders=["Music/FLAC", "/Music/FLAC/", "../bad"],
            audio_prefs={
                "eq_enabled": False,
                "eq_preset": "Bass Boost",
                "eq_bands": [20, -25, 3, 0, 1],
                "bass_boost": 99,
                "playback_speed": 1.3,
                "repeat_idx": 5,
                "is_shuffle": True,
                "quality_idx": 2,
                "replay_gain": False,
                "skip_silence": True,
                "gapless": False,
                "crossfade": True,
            },
            db_path=self.db_path,
        )
        self.assertEqual(s1["server_folders"], ["Music/FLAC"])
        ap = s1["audio_prefs"]
        self.assertFalse(ap["eq_enabled"])
        self.assertEqual(ap["eq_preset"], "Bass Boost")
        self.assertEqual(ap["eq_bands"], [12, -12, 3, 0, 1])
        self.assertEqual(ap["bass_boost"], 12)
        self.assertEqual(ap["playback_speed"], 1.25)
        self.assertEqual(ap["repeat_idx"], 2)
        self.assertTrue(ap["is_shuffle"])
        self.assertEqual(ap["quality_idx"], 2)
        self.assertFalse(ap["replay_gain"])
        self.assertTrue(ap["skip_silence"])
        self.assertFalse(ap["gapless"])
        self.assertTrue(ap["crossfade"])

        # Partial update only touches last_played; audio_prefs and server_folders preserved
        s2 = update_music_user_state(
            self.alice["id"],
            last_played=None,
            server_folders=_MUSIC_STATE_UNSET,
            audio_prefs=_MUSIC_STATE_UNSET,
            db_path=self.db_path,
        )
        self.assertIsNone(s2["last_played"])
        self.assertEqual(s2["server_folders"], ["Music/FLAC"])
        self.assertEqual(s2["audio_prefs"]["eq_preset"], "Bass Boost")

    def test_legacy_merge_idempotency(self):
        payload = {
            "favorites": ["server:Music/fav1.mp3", "phone:/sdcard/ignore.mp3"],
            "playlists": [{"id": "pl-local-1", "name": "Chill", "tracks": ["server:Music/fav1.mp3"]}],
            "play_counts": {"server:Music/fav1.mp3": 4},
            "recently_played": {"server:Music/fav1.mp3": 9000},
            "last_played": {"key": "server:Music/fav1.mp3", "time": 12},
            "server_folders": ["Music"],
            "audio_prefs": {"eq_preset": "Warm", "is_shuffle": True},
        }
        m1 = merge_music_library_legacy(self.alice["id"], payload, db_path=self.db_path)
        m2 = merge_music_library_legacy(self.alice["id"], payload, db_path=self.db_path)
        self.assertEqual(m1["favorites"], ["server:Music/fav1.mp3"])
        self.assertEqual(len(m2["playlists"]), 1)
        self.assertEqual(m2["play_counts"]["server:Music/fav1.mp3"], 4)
        self.assertEqual(m2["audio_prefs"]["eq_preset"], "Warm")

    def test_move_and_remove_music_library_paths(self):
        set_music_favorite(self.alice["id"], "server:Music/AlbumOld/t1.mp3", favorite=True, db_path=self.db_path)
        pl = upsert_music_playlist(self.alice["id"], name="Mix", tracks=["server:Music/AlbumOld/t1.mp3", "server:Music/Keep/t2.mp3"], db_path=self.db_path)
        record_music_play_event(self.alice["id"], "server:Music/AlbumOld/t1.mp3", played_at=5000, db_path=self.db_path)
        update_music_user_state(
            self.alice["id"],
            last_played={"key": "server:Music/AlbumOld/t1.mp3", "time": 33},
            server_folders=["Music/AlbumOld"],
            db_path=self.db_path,
        )

        # Move directory
        move_music_library_paths("Music/AlbumOld", "Music/AlbumNew", is_dir=True, db_path=self.db_path)
        st = get_music_library_state(self.alice["id"], db_path=self.db_path)
        self.assertEqual(st["favorites"], ["server:Music/AlbumNew/t1.mp3"])
        self.assertEqual(st["playlists"][0]["tracks"], ["server:Music/AlbumNew/t1.mp3", "server:Music/Keep/t2.mp3"])
        self.assertEqual(st["play_counts"].get("server:Music/AlbumNew/t1.mp3"), 1)
        self.assertEqual(st["last_played"]["key"], "server:Music/AlbumNew/t1.mp3")
        self.assertEqual(st["server_folders"], ["Music/AlbumNew"])

        # Remove directory
        remove_music_library_paths("Music/AlbumNew", is_dir=True, db_path=self.db_path)
        st2 = get_music_library_state(self.alice["id"], db_path=self.db_path)
        self.assertEqual(st2["favorites"], [])
        self.assertEqual(st2["playlists"][0]["tracks"], ["server:Music/Keep/t2.mp3"])
        self.assertEqual(st2["play_counts"], {})
        self.assertIsNone(st2["last_played"])
        self.assertEqual(st2["server_folders"], [])

    def test_router_handlers_direct_with_auth_patch(self):
        with patch("app.database.DB_PATH", self.db_path), patch("app.routers.music_library.verify_active_jwt_user", return_value=self.alice):
            res_fav = music_library.toggle_my_music_favorite(
                MusicFavoriteToggleRequest(track_key="server:Music/one.mp3", favorite=True),
                current_user=self.alice,
            )
            self.assertTrue(res_fav["is_favorite"])
            res_pl = music_library.upsert_my_music_playlist(
                MusicPlaylistUpsertRequest(name="API Mix", tracks=["server:Music/one.mp3"]),
                current_user=self.alice,
            )
            pl_id = res_pl["playlist"]["id"]
            res_ev = music_library.record_my_music_play_event(
                MusicPlayEventRequest(track_key="server:Music/one.mp3", played_at=123456),
                current_user=self.alice,
            )
            self.assertEqual(res_ev["play_count"], 1)
            res_st = music_library.update_my_music_user_state(
                MusicUserStateUpdateRequest(audio_prefs={"eq_preset": "Vocal", "repeat_idx": 1}),
                current_user=self.alice,
            )
            self.assertEqual(res_st["audio_prefs"]["eq_preset"], "Vocal")
            self.assertEqual(res_st["audio_prefs"]["repeat_idx"], 1)
            full = music_library.get_my_music_library_state(current_user=self.alice)
            self.assertEqual(full["favorites"], ["server:Music/one.mp3"])
            self.assertEqual(full["playlists"][0]["id"], pl_id)
            self.assertTrue(music_library.delete_my_music_playlist(pl_id, current_user=self.alice)["deleted"])


@unittest.skipUnless(_HAS_FASTAPI, "fastapi not installed in this environment")
class MusicLibraryHttpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "http_lib.db")
        init_db(self.db_path)
        create_or_update_user("alice", "AlicePass123!", role="admin", allowed_disks=[], db_path=self.db_path)
        create_or_update_user("bob", "BobPass123!", role="user", allowed_disks=[], db_path=self.db_path)
        self.alice = get_user_by_username("alice", db_path=self.db_path)
        self.bob = get_user_by_username("bob", db_path=self.db_path)
        self.a_hdr = {"Authorization": "Bearer " + create_access_token("alice", "admin", self.alice["id"], [], token_version=1)}
        self.b_hdr = {"Authorization": "Bearer " + create_access_token("bob", "user", self.bob["id"], [], token_version=1)}
        self.db_patch = patch("app.database.DB_PATH", self.db_path)
        self.db_patch.start()
        self.client = TestClient(app)

    def tearDown(self):
        self.db_patch.stop()
        self.tmp.cleanup()

    def test_http_endpoints_and_isolation(self):
        r = self.client.post("/api/v1/music-library/favorites/toggle", json={"track_key": "server:Music/x.mp3", "favorite": True}, headers=self.a_hdr)
        self.assertEqual(r.status_code, 200)
        pl_res = self.client.post("/api/v1/music-library/playlists", json={"name": "AliceList", "tracks": ["server:Music/x.mp3"]}, headers=self.a_hdr)
        self.assertEqual(pl_res.status_code, 200)
        pl_id = pl_res.json()["playlist"]["id"]
        # Bob cannot modify Alice's playlist
        forb = self.client.put(f"/api/v1/music-library/playlists/{pl_id}", json={"name": "Nope"}, headers=self.b_hdr)
        self.assertEqual(forb.status_code, 403)
        # Bob's state is empty
        b_state = self.client.get("/api/v1/music-library/state", headers=self.b_hdr).json()
        self.assertEqual(b_state["favorites"], [])
        self.assertEqual(b_state["playlists"], [])


if __name__ == "__main__":
    unittest.main()

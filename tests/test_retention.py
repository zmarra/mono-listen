"""Which episodes stay on a listener's phone.

Run: uv run python -m unittest discover tests
"""
import os
import tempfile
import unittest

os.environ["MONOLISTEN_DATA"] = tempfile.mkdtemp()
os.environ["MONOLISTEN_TOKEN"] = "owner-key"

from fastapi.testclient import TestClient  # noqa: E402

from monolisten import db, library, server  # noqa: E402
from monolisten.common import CLEAN  # noqa: E402

LONG_AGO = "2020-01-01T00:00:00+00:00"


class Retention(unittest.TestCase):
    """A listener's auto-downloaded episode, which the owner also follows."""

    def setUp(self):
        self.con = con = db.connect()
        for t in ("user_episodes", "user_shows", "episodes", "shows", "user_keys", "users"):
            con.execute(f"DELETE FROM {t}")
        self.owner = self.add_user("Owner", 1)
        self.listener = self.add_user("Listener", 0)
        self.show = con.execute(
            "INSERT INTO shows (kind, title, url, feed_slug, created_at) "
            "VALUES ('podcast', 'Show', 'https://example.com/feed', 'show', ?)", (LONG_AGO,)).lastrowid
        for u in (self.owner, self.listener):
            con.execute("INSERT INTO user_shows (user_id, show_id, auto_download, created_at) "
                        "VALUES (?,?,1,?)", (u["id"], self.show, LONG_AGO))
        CLEAN.mkdir(parents=True, exist_ok=True)
        (CLEAN / "ep.mp3").write_bytes(b"audio")
        self.ep = con.execute(
            "INSERT INTO episodes (show_id, guid, kind, source_url, title, status, clean_file, "
            "duration, processed_at, requested_by) VALUES (?,'g','podcast','u','Ep','done','ep.mp3',"
            "3600,?,?)", (self.show, db.now(), self.owner["id"])).lastrowid
        con.commit()

        def as_user(token, request):
            return {"owner": self.owner, "listener": self.listener}[token]
        self.addCleanup(setattr, server, "check", server.check)
        server.check = as_user
        self.api = TestClient(server.app)   # not entered, so the worker doesn't start

    def add_user(self, name, admin):
        uid = self.con.execute("INSERT INTO users (name, key_hash, is_admin, created_at) "
                               "VALUES (?,?,?,?)", (name, name, admin, LONG_AGO)).lastrowid
        return self.con.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()

    def episode(self, who="listener"):
        lib = self.api.get(f"/{who}/api/library").json()
        return next((e for s in lib["shows"] for e in s["episodes"] if e["id"] == self.ep), None)

    def act(self, who, action):
        self.assertEqual(self.api.post(f"/{who}/api/episodes/{self.ep}/{action}").status_code, 200)

    def assertStays(self):
        e = self.episode()
        self.assertTrue(e["phone_keep"])
        self.assertTrue(e["phone_wanted"])   # what app builds up to 0.2.0 go by

    def test_unplayed_stays(self):
        self.assertStays()

    def test_stays_while_recut_for_someone_else(self):
        self.act("owner", "recut")
        self.assertEqual(self.episode()["status"], "new")
        self.assertStays()
        self.assertFalse(self.episode("owner")["phone_keep"])   # the owner gets the new cut

    def test_stays_after_someone_elses_recut_is_cancelled(self):
        self.act("owner", "recut")
        self.act("owner", "cancel")
        self.assertEqual(self.episode()["status"], "done")
        self.assertStays()

    def test_stays_when_auto_download_is_turned_off(self):
        r = self.api.post(f"/listener/api/shows/{self.show}/settings", json={"auto_download": False})
        self.assertEqual(r.status_code, 200)
        self.assertStays()

    def test_stays_when_server_audio_is_gone(self):
        (CLEAN / "ep.mp3").unlink()
        self.assertTrue(self.episode()["phone_keep"])
        self.assertFalse(self.episode()["phone_wanted"])   # nothing left to download

    def test_goes_once_played(self):
        self.act("listener", "played")
        self.assertFalse(self.episode()["phone_keep"])
        self.assertFalse(self.episode()["phone_wanted"])

    def test_played_goes_even_during_a_recut(self):
        self.act("listener", "played")
        self.act("owner", "recut")
        self.assertFalse(self.episode()["phone_wanted"])

    def test_goes_after_unplayed_days(self):
        self.con.execute("UPDATE episodes SET processed_at=? WHERE id=?", (LONG_AGO, self.ep))
        self.con.commit()
        self.assertFalse(self.episode()["phone_keep"])

    def test_goes_when_deleted_by_listener(self):
        self.act("listener", "delete")
        self.assertIsNone(self.episode())


if __name__ == "__main__":
    unittest.main()

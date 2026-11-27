"""Tests for the collection write path.

These guards stand between a bad network day and a damaged catalogue, so each
is pinned explicitly: deleting any one of them must turn this suite red.
"""
import pathlib
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))

from streaming_catalog_gap import collect, db  # noqa: E402


class FakeApi:
    """Returns a scripted response per key, or raises to simulate transport."""

    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def title(self, media_type, tmdb_id):
        self.calls.append((media_type, tmdb_id))
        value = self.responses[(media_type, tmdb_id)]
        if isinstance(value, Exception):
            raise value
        return value

    def find_by_imdb(self, imdb_id):
        value = self.responses[imdb_id]
        if isinstance(value, Exception):
            raise value
        return value


def payload(tmdb_id, countries, media_type="movie"):
    return {
        "id": tmdb_id, "title": "T", "original_title": "T",
        "release_date": "2015-01-01", "original_language": "en",
        "vote_average": 7.0, "vote_count": 100, "popularity": 1.0,
        "watch/providers": {"results": {
            c: {"flatrate": [{"provider_id": 8, "provider_name": "Netflix"}]}
            for c in countries}},
    }


class CollectTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.conn = db.connect(pathlib.Path(self.tmp.name) / "c.db")
        db.ensure_indexes(self.conn)

    def offers(self, tmdb_id=1, media_type="movie"):
        return {r[0] for r in self.conn.execute(
            "SELECT country FROM availability WHERE media_type=? AND tmdb_id=?",
            (media_type, tmdb_id))}

    def seed_one(self):
        api = FakeApi({("movie", 1): payload(1, ["US", "GB"])})
        collect.fetch(self.conn, api, [("movie", 1)], workers=1, log=lambda m: None)


class TestPartialResponseGuard(CollectTestCase):
    """TMDB drops append_to_response blocks under partial failure. Treating
    that as 'available nowhere' would delete every stored offer."""

    def test_a_response_without_the_providers_block_is_skipped(self):
        self.seed_one()
        self.assertEqual(self.offers(), {"US", "GB"})

        truncated = {"id": 1, "title": "T"}          # no watch/providers key
        api = FakeApi({("movie", 1): truncated})
        collect.fetch(self.conn, api, [("movie", 1)], workers=1, diff=True,
                      log=lambda m: None)

        self.assertEqual(self.offers(), {"US", "GB"}, "offers were destroyed")
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM change_log").fetchone()[0], 0,
            "a truncated response was logged as removals")

    def test_a_genuinely_empty_providers_block_does_remove_offers(self):
        # The opposite case must still work: present-but-empty is authoritative.
        self.seed_one()
        api = FakeApi({("movie", 1): payload(1, [])})
        collect.fetch(self.conn, api, [("movie", 1)], workers=1, diff=True,
                      log=lambda m: None)
        self.assertEqual(self.offers(), set())
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM change_log WHERE change='removed'"
            ).fetchone()[0], 2)


class TestTransportFailureIsNotAVerdict(CollectTestCase):
    """A dropped connection must not be recorded as 'TMDB has no match', or a
    moment of bad wifi permanently removes titles from the catalogue."""

    def test_resolve_does_not_blacklist_on_a_network_error(self):
        api = FakeApi({"tt1": ConnectionResetError("boom")})
        collect.resolve(self.conn, api, ["tt1"], workers=1, log=lambda m: None)
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM id_map").fetchone()[0], 0,
            "a transport failure was recorded as a definitive miss")

    def test_resolve_does_record_a_genuine_miss(self):
        api = FakeApi({"tt1": None})
        collect.resolve(self.conn, api, ["tt1"], workers=1, log=lambda m: None)
        row = self.conn.execute(
            "SELECT media_type, tmdb_id FROM id_map WHERE imdb_id='tt1'").fetchone()
        self.assertEqual((row[0], row[1]), (None, None))

    def test_fetch_leaves_stored_data_alone_on_a_network_error(self):
        self.seed_one()
        api = FakeApi({("movie", 1): TimeoutError("slow")})
        collect.fetch(self.conn, api, [("movie", 1)], workers=1, diff=True,
                      log=lambda m: None)
        self.assertEqual(self.offers(), {"US", "GB"})


class TestWholesaleReplacement(CollectTestCase):
    def test_a_refresh_removes_offers_that_disappeared(self):
        self.seed_one()
        api = FakeApi({("movie", 1): payload(1, ["US"])})
        collect.fetch(self.conn, api, [("movie", 1)], workers=1, diff=True,
                      log=lambda m: None)
        self.assertEqual(self.offers(), {"US"})
        changes = self.conn.execute(
            "SELECT country, change FROM change_log").fetchall()
        self.assertEqual([(c[0], c[1]) for c in changes], [("GB", "removed")])

    def test_first_seen_survives_a_refresh(self):
        self.seed_one()
        self.conn.execute("UPDATE movie SET first_seen='2020-01-01 00:00:00'")
        self.conn.commit()
        api = FakeApi({("movie", 1): payload(1, ["US"])})
        collect.fetch(self.conn, api, [("movie", 1)], workers=1, log=lambda m: None)
        self.assertEqual(
            self.conn.execute("SELECT first_seen FROM movie").fetchone()[0],
            "2020-01-01 00:00:00")

    def test_a_film_and_a_show_sharing_an_id_do_not_collide(self):
        api = FakeApi({("movie", 1): payload(1, ["US"]),
                       ("tv", 1): payload(1, ["JP"], "tv")})
        collect.fetch(self.conn, api, [("movie", 1), ("tv", 1)], workers=1,
                      log=lambda m: None)
        self.assertEqual(self.offers(1, "movie"), {"US"})
        self.assertEqual(self.offers(1, "tv"), {"JP"})


if __name__ == "__main__":
    unittest.main(verbosity=2)

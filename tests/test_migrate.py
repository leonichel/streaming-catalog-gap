"""Migration tests.

This module executes destructive DDL on a database that costs forty minutes
of API calls to rebuild, which makes it the last place in the project that
should go untested.
"""
import pathlib
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))

from streaming_catalog_gap import db, migrate  # noqa: E402

# The schema as it shipped before TV support: no media_type anywhere, and
# tmdb_id alone as the key.
LEGACY = """
CREATE TABLE imdb_title (
    imdb_id TEXT PRIMARY KEY, primary_title TEXT, original_title TEXT,
    year INTEGER, runtime INTEGER, genres TEXT, rating REAL, votes INTEGER
) WITHOUT ROWID;
CREATE TABLE id_map (
    imdb_id TEXT PRIMARY KEY, tmdb_id INTEGER,
    resolved_at TEXT DEFAULT CURRENT_TIMESTAMP
) WITHOUT ROWID;
CREATE TABLE movie (
    tmdb_id INTEGER PRIMARY KEY, imdb_id TEXT, title TEXT, original_title TEXT,
    release_date TEXT, original_language TEXT, tmdb_rating REAL,
    tmdb_votes INTEGER, popularity REAL,
    first_seen TEXT DEFAULT CURRENT_TIMESTAMP,
    last_checked TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE availability (
    tmdb_id INTEGER, country TEXT, offer_type TEXT, provider_id INTEGER,
    provider_name TEXT,
    PRIMARY KEY (tmdb_id, country, offer_type, provider_id)
) WITHOUT ROWID;
CREATE TABLE change_log (
    seen_at TEXT DEFAULT CURRENT_TIMESTAMP, tmdb_id INTEGER, country TEXT,
    offer_type TEXT, provider_name TEXT, change TEXT
);
CREATE TABLE override (
    tmdb_id INTEGER, country TEXT, provider_name TEXT, note TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (tmdb_id, country, provider_name)
) WITHOUT ROWID;
"""


class MigrateTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = pathlib.Path(self.tmp.name) / "legacy.db"

    def legacy_db(self, rows=3):
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        conn.executescript(LEGACY)
        for i in range(rows):
            conn.execute(
                "INSERT INTO imdb_title (imdb_id, primary_title, original_title,"
                " year, runtime, genres, rating, votes) VALUES (?,?,?,?,?,?,?,?)",
                (f"tt{i}", f"Film {i}", f"Film {i}", 2015, 100, "Drama", 7.5, 9000))
            conn.execute("INSERT INTO id_map (imdb_id, tmdb_id) VALUES (?,?)",
                         (f"tt{i}", 100 + i))
            conn.execute(
                "INSERT INTO movie (tmdb_id, imdb_id, title) VALUES (?,?,?)",
                (100 + i, f"tt{i}", f"Film {i}"))
            conn.execute("INSERT INTO availability VALUES (?,?,?,?,?)",
                         (100 + i, "US", "flatrate", 8, "Netflix"))
        conn.commit()
        return conn

    def open_current(self):
        """Exactly what the CLI does: tables, then migrate, then indexes."""
        return db.connect(self.path)

    def upgrade(self, conn):
        migrate.run(conn, log=lambda m: None)


class TestLegacyUpgrade(MigrateTestCase):
    def test_opening_a_legacy_database_does_not_crash(self):
        # An index on a not-yet-added column must not break the open path,
        # or a legacy database can never be upgraded at all.
        self.legacy_db().close()
        conn = self.open_current()
        self.assertTrue(migrate.needed(conn))

    def test_needed_is_true_for_legacy_and_false_after(self):
        self.legacy_db().close()
        conn = self.open_current()
        self.assertTrue(migrate.needed(conn))
        migrate.run(conn, log=lambda m: None)
        self.assertFalse(migrate.needed(conn))

    def test_running_twice_is_a_no_op(self):
        self.legacy_db().close()
        conn = self.open_current()
        migrate.run(conn, log=lambda m: None)
        before = conn.execute("SELECT COUNT(*) FROM availability").fetchone()[0]
        migrate.run(conn, log=lambda m: None)      # must not raise or lose rows
        self.assertEqual(
            conn.execute("SELECT COUNT(*) FROM availability").fetchone()[0], before)

    def test_no_rows_are_lost(self):
        self.legacy_db(rows=5).close()
        conn = self.open_current()
        migrate.run(conn, log=lambda m: None)
        for table, expected in (("imdb_title", 5), ("id_map", 5),
                                ("movie", 5), ("availability", 5)):
            self.assertEqual(
                conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0],
                expected, table)

    def test_legacy_rows_are_backfilled_as_films(self):
        self.legacy_db().close()
        conn = self.open_current()
        migrate.run(conn, log=lambda m: None)
        self.assertEqual(
            conn.execute("SELECT COUNT(*) FROM movie WHERE media_type='movie'"
                         ).fetchone()[0], 3)
        self.assertEqual(
            conn.execute("SELECT COUNT(*) FROM imdb_title WHERE kind='movie'"
                         ).fetchone()[0], 3)


class TestSchemaFidelity(MigrateTestCase):
    """Reconstructing DDL from PRAGMA table_info loses DEFAULT clauses."""

    def test_defaults_survive_the_rebuild(self):
        self.legacy_db().close()
        conn = self.open_current()
        migrate.run(conn, log=lambda m: None)
        for table in ("movie", "override"):
            ddl = conn.execute(
                "SELECT sql FROM sqlite_master WHERE name=?", (table,)).fetchone()[0]
            self.assertIn("DEFAULT CURRENT_TIMESTAMP", ddl, table)

    def test_a_row_inserted_after_migration_gets_its_timestamps(self):
        self.legacy_db().close()
        conn = self.open_current()
        migrate.run(conn, log=lambda m: None)
        conn.execute("INSERT INTO movie (media_type, tmdb_id, title) "
                     "VALUES ('tv', 999, 'Later')")
        conn.commit()
        row = conn.execute(
            "SELECT first_seen, last_checked FROM movie WHERE tmdb_id=999").fetchone()
        self.assertIsNotNone(row["first_seen"])
        self.assertIsNotNone(row["last_checked"])

    def test_column_order_matches_a_fresh_database(self):
        # Positional INSERTs must behave identically on fresh and migrated DBs.
        self.legacy_db().close()
        migrated = self.open_current()
        migrate.run(migrated, log=lambda m: None)
        fresh = db.connect(pathlib.Path(self.tmp.name) / "fresh.db")
        for table in ("movie", "availability", "override"):
            self.assertEqual(
                [r[1] for r in migrated.execute(f"PRAGMA table_info({table})")],
                [r[1] for r in fresh.execute(f"PRAGMA table_info({table})")],
                table)

    def test_indexes_are_restored(self):
        self.legacy_db().close()
        conn = self.open_current()
        migrate.run(conn, log=lambda m: None)
        names = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index'")}
        self.assertIn("movie_imdb", names)
        self.assertIn("movie_checked", names)
        self.assertIn("avail_country", names)

    def test_primary_keys_carry_media_type(self):
        self.legacy_db().close()
        conn = self.open_current()
        migrate.run(conn, log=lambda m: None)
        for table in ("movie", "availability", "override"):
            ddl = conn.execute(
                "SELECT sql FROM sqlite_master WHERE name=?", (table,)).fetchone()[0]
            self.assertIn("PRIMARY KEY (media_type", ddl.replace("\n", " "), table)


class TestRowLossGuard(MigrateTestCase):
    """_rebuild refuses to swap a table in if rows went missing on the way.

    With the shipped schema the new keys are strictly more specific than the
    old ones, so nothing can collapse and the guard never fires in practice.
    That is exactly why it needs testing directly: it exists for a future
    schema change, and a guard nobody exercises is a guard nobody can trust.
    """

    def test_a_lossy_rebuild_raises_and_leaves_the_table_intact(self):
        self.legacy_db(rows=3).close()
        conn = self.open_current()
        migrate.run(conn, log=lambda m: None)
        before = conn.execute("SELECT COUNT(*) FROM availability").fetchone()[0]
        self.assertEqual(before, 3)

        # Pretend the canonical schema keys availability on country alone:
        # all three rows are US, so two would vanish in the copy.
        original = migrate._canonical_ddl
        migrate._canonical_ddl = lambda table: (
            "    media_type    TEXT,\n"
            "    tmdb_id       INTEGER,\n"
            "    country       TEXT,\n"
            "    offer_type    TEXT,\n"
            "    provider_id   INTEGER,\n"
            "    provider_name TEXT,\n"
            "    PRIMARY KEY (country)", " WITHOUT ROWID"
        ) if table == "availability" else original(table)
        try:
            with self.assertRaises(RuntimeError) as caught:
                migrate._rebuild(conn, "availability", log=lambda m: None)
            self.assertIn("refusing to swap", str(caught.exception))
        finally:
            migrate._canonical_ddl = original

        self.assertEqual(
            conn.execute("SELECT COUNT(*) FROM availability").fetchone()[0], before,
            "rows were lost despite the guard")
        leftovers = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE name LIKE '%__new'")]
        self.assertEqual(leftovers, [], "a scratch table survived the rollback")


class TestCollisionSafety(MigrateTestCase):
    """A film and a show can share a tmdb_id; the migration must not merge them."""

    def test_a_colliding_tv_row_can_be_added_after_migration(self):
        self.legacy_db().close()
        conn = self.open_current()
        migrate.run(conn, log=lambda m: None)
        conn.execute("INSERT INTO availability VALUES "
                     "('tv', 100, 'GB', 'flatrate', 9, 'Prime Video')")
        conn.commit()
        rows = conn.execute(
            "SELECT media_type, provider_name FROM availability WHERE tmdb_id=100"
        ).fetchall()
        self.assertEqual(sorted((r[0], r[1]) for r in rows),
                         [("movie", "Netflix"), ("tv", "Prime Video")])


class TestTimestampBackfill(MigrateTestCase):
    def test_backfill_uses_last_checked_not_now(self):
        self.legacy_db().close()
        conn = self.open_current()
        migrate.run(conn, log=lambda m: None)
        conn.execute("UPDATE movie SET first_seen = NULL, "
                     "last_checked = '2020-01-01 00:00:00' WHERE tmdb_id = 100")
        conn.commit()
        migrate.backfill_timestamps(conn, log=lambda m: None)
        self.assertEqual(
            conn.execute("SELECT first_seen FROM movie WHERE tmdb_id=100"
                         ).fetchone()[0], "2020-01-01 00:00:00")

    def test_backfill_is_a_no_op_when_nothing_is_missing(self):
        self.legacy_db().close()
        conn = self.open_current()
        migrate.run(conn, log=lambda m: None)
        migrate.backfill_timestamps(conn, log=lambda m: None)
        self.assertEqual(migrate.backfill_timestamps(conn, log=lambda m: None), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)

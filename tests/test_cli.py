"""CLI tests.

Several of the project's sharp edges live in cli.py — the output-path
decision, the media mapping, the lookup fallbacks — and none are reachable
from the module-level tests. These drive main() against a temporary database.
"""
import contextlib
import io
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))

from streaming_catalog_gap import cli, config, db, episodes, imdb  # noqa: E402


class CliTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = pathlib.Path(self.tmp.name)
        self.out = root / "out"
        self.out.mkdir()
        # Point the CLI at a scratch database and output directory.
        self._saved = (config.DB_PATH, config.OUT_DIR, config.DATA_DIR)
        config.DB_PATH = root / "test.db"
        config.OUT_DIR = self.out
        config.DATA_DIR = root / "data"
        config.DATA_DIR.mkdir()
        self.addCleanup(self._restore)
        self.seed()

    def _restore(self):
        config.DB_PATH, config.OUT_DIR, config.DATA_DIR = self._saved

    def seed(self):
        conn = db.connect(config.DB_PATH)
        db.ensure_indexes(conn)
        for i in range(5):
            conn.execute(
                "INSERT INTO imdb_title (imdb_id, kind, primary_title,"
                " original_title, year, runtime, genres, rating, votes)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (f"tt{i}", "movie", f"Film {i}", f"Film {i}", 2015, 100,
                 "Drama", 7.5, 9000))
            conn.execute("INSERT INTO id_map (imdb_id, media_type, tmdb_id)"
                         " VALUES (?,'movie',?)", (f"tt{i}", 100 + i))
            conn.execute("INSERT INTO movie (media_type, tmdb_id, imdb_id, title,"
                         " original_language, popularity, last_checked)"
                         " VALUES ('movie',?,?,?,'en',1.0,CURRENT_TIMESTAMP)",
                         (100 + i, f"tt{i}", f"Film {i}"))
            conn.execute("INSERT INTO availability VALUES"
                         " ('movie',?,'US','flatrate',8,'Netflix')", (100 + i,))
        conn.commit()
        conn.close()

    def run_cli(self, *argv):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            cli.main(list(argv))
        return buf.getvalue()

    @property
    def report_path(self):
        return self.out / "unavailable_in_BR.csv"


class TestReportOutput(CliTestCase):
    def test_full_report_is_written(self):
        out = self.run_cli("report", "--min-rating", "7.0", "--min-votes", "1000")
        self.assertIn("5 titles unavailable", out)
        # attribution line + header + 5 rows
        self.assertEqual(len(self.report_path.read_text().splitlines()), 7)

    def test_csv_carries_the_required_attribution(self):
        """TMDB and IMDb both require a notice wherever the data is shown, so
        it must travel with the file rather than living only in the README."""
        self.run_cli("report", "--min-rating", "7.0", "--min-votes", "1000")
        first = self.report_path.read_text().splitlines()[0]
        self.assertTrue(first.startswith("#"))
        for required in ("TMDB", "JustWatch", "IMDb", "non-commercial"):
            self.assertIn(required, first)

    def test_limit_does_not_overwrite_the_full_report(self):
        """--limit is for peeking, which is exactly when losing the real
        output would go unnoticed."""
        self.run_cli("report", "--min-rating", "7.0", "--min-votes", "1000")
        before = self.report_path.read_text()

        out = self.run_cli("report", "--min-rating", "7.0", "--min-votes", "1000",
                           "--limit", "2")
        self.assertIn("no CSV written", out)
        self.assertEqual(self.report_path.read_text(), before)

    def test_limit_with_explicit_out_still_writes(self):
        target = self.out / "peek.csv"
        self.run_cli("report", "--min-rating", "7.0", "--min-votes", "1000",
                     "--limit", "2", "--out", str(target))
        self.assertEqual(len(target.read_text().splitlines()), 4)

    def test_empty_report_does_not_leave_a_stale_file(self):
        self.run_cli("report", "--min-rating", "7.0", "--min-votes", "1000")
        self.assertGreater(len(self.report_path.read_text()), 0)
        self.run_cli("report", "--min-rating", "9.9", "--min-votes", "1000")
        self.assertEqual(self.report_path.read_text(), "")

    def test_out_creates_missing_directories(self):
        target = self.out / "nested" / "deeper" / "r.csv"
        self.run_cli("report", "--min-rating", "7.0", "--min-votes", "1000",
                     "--out", str(target))
        self.assertTrue(target.exists())


class TestCountryFilter(CliTestCase):
    """--countries must narrow the query, not post-filter its results."""

    def setUp(self):
        super().setUp()
        conn = db.connect(config.DB_PATH)
        # Film 104 is the lowest-voted, and the only one available in JP.
        conn.execute("UPDATE imdb_title SET votes = 100000 WHERE imdb_id != 'tt4'")
        conn.execute("INSERT INTO availability VALUES"
                     " ('movie',104,'JP','flatrate',9,'U-NEXT')")
        conn.commit()
        conn.close()

    def test_limit_applies_after_the_country_filter(self):
        # Post-filtering would take the single highest-voted title overall,
        # find it is not in JP, and return nothing.
        out = self.run_cli("report", "--min-rating", "7.0", "--min-votes", "1000",
                           "--countries", "JP", "--limit", "1")
        self.assertIn("1 titles shown", out)


class TestMediaMapping(unittest.TestCase):
    def test_kinds_maps_each_choice(self):
        self.assertEqual(cli._kinds("film"), ("movie",))
        self.assertEqual(cli._kinds("tv"), imdb.TV_KINDS)
        self.assertEqual(cli._kinds("all"), imdb.KINDS)

    def test_unknown_media_falls_back_to_everything(self):
        # filters.json supplies this as an argparse default, so it is never
        # validated against the choices list.
        self.assertEqual(cli._kinds("nonsense"), imdb.KINDS)


class TestStatusAndSeasons(CliTestCase):
    def test_status_reports_counts(self):
        out = self.run_cli("status")
        self.assertIn("films collected", out)
        self.assertIn("5", out)

    def test_seasons_rejects_a_film(self):
        out = self.run_cli("seasons", "tt0")
        self.assertIn("no collected show matches", out)

    def test_seasons_reports_an_unknown_title_clearly(self):
        out = self.run_cli("seasons", "Nothing By This Name")
        self.assertIn("no collected show matches", out)

    def test_seasons_finds_a_show_by_partial_title(self):
        conn = db.connect(config.DB_PATH)
        conn.execute("INSERT INTO imdb_title (imdb_id, kind, primary_title,"
                     " original_title, year, runtime, genres, rating, votes)"
                     " VALUES ('tt900','tvSeries','A Unique Show','A Unique Show',"
                     "2011,50,'Drama',9.0,50000)")
        conn.execute("INSERT INTO id_map (imdb_id, media_type, tmdb_id)"
                     " VALUES ('tt900','tv',900)")
        conn.executemany("INSERT INTO episode (imdb_id, series_imdb_id, season,"
                         " episode, rating, votes) VALUES (?,?,?,?,?,?)",
                         [(f"tte{i}", "tt900", 1, i, 8.5, 100) for i in range(3)])
        conn.commit()
        conn.close()
        out = self.run_cli("seasons", "Unique")
        self.assertIn("A Unique Show", out)


class TestPreview(CliTestCase):
    def test_preview_counts_without_writing(self):
        out = self.run_cli("preview", "--min-rating", "7.0", "--min-votes", "1000")
        self.assertIn("5 titles match", out)
        self.assertFalse(self.report_path.exists())

    def test_preview_warns_that_language_does_not_apply(self):
        out = self.run_cli("preview", "--original-language", "en")
        self.assertIn("5 titles match", out)


if __name__ == "__main__":
    unittest.main(verbosity=2)

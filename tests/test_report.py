"""End-to-end checks on the gap query, overrides, and refresh diffing.

Everything runs against a synthetic in-memory catalogue, so the suite needs no
API key and no network.
"""
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))

from streaming_catalog_gap import collect, db, episodes, imdb, report  # noqa: E402

BASE = dict(home="BR", from_year=2000, min_rating=7.0, min_votes=5000)


class CatalogueTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(pathlib.Path(self.tmp.name) / "test.db")
        self.addCleanup(self.tmp.cleanup)

    def add_film(self, tmdb_id, imdb_id, title, year, genres, rating, votes,
                 kind="movie"):
        media_type = "movie" if kind == "movie" else "tv"
        self.conn.execute(
            "INSERT INTO imdb_title (imdb_id, kind, primary_title, original_title, "
            "year, runtime, genres, rating, votes) VALUES (?,?,?,?,?,?,?,?,?)",
            (imdb_id, kind, title, title, year, 100, genres, rating, votes),
        )
        self.conn.execute(
            "INSERT INTO id_map (imdb_id, media_type, tmdb_id) VALUES (?,?,?)",
            (imdb_id, media_type, tmdb_id))
        self.conn.execute(
            "INSERT INTO movie (media_type, tmdb_id, imdb_id, title, original_title, "
            "original_language, popularity, last_checked) "
            "VALUES (?,?,?,?,?,?,?,CURRENT_TIMESTAMP)",
            (media_type, tmdb_id, imdb_id, title, title, "en", 10.0),
        )

    def add_show(self, *args, **kwargs):
        kwargs.setdefault("kind", "tvSeries")
        return self.add_film(*args, **kwargs)

    def add_offer(self, tmdb_id, country, offer_type, provider_id, provider,
                  media_type="movie"):
        self.conn.execute("INSERT OR IGNORE INTO availability VALUES (?,?,?,?,?,?)",
                          (media_type, tmdb_id, country, offer_type, provider_id,
                           provider))

    def flag(self, tmdb_id, country, provider, media_type="movie"):
        self.conn.execute(
            "INSERT INTO override (media_type, tmdb_id, country, provider_name, note) "
            "VALUES (?,?,?,?,?)",
            (media_type, tmdb_id, country, provider, "checked by hand"),
        )
        self.conn.commit()

    def titles(self, **kwargs):
        return sorted(r["title"] for r in report.build(self.conn, **{**BASE, **kwargs}))

    def rows_by_title(self, **kwargs):
        return {r["title"]: r for r in report.build(self.conn, **{**BASE, **kwargs})}


class TestGapFilter(CatalogueTestCase):
    def setUp(self):
        super().setUp()
        # Abroad only -> must appear.
        self.add_film(1, "tt001", "Abroad Only", 2018, "Horror,Thriller", 7.8, 20000)
        self.add_offer(1, "US", "flatrate", 8, "Netflix")
        self.add_offer(1, "GB", "flatrate", 9, "Prime Video")
        # Streaming at home -> must not appear.
        self.add_film(2, "tt002", "At Home", 2019, "Drama", 8.0, 30000)
        self.add_offer(2, "BR", "flatrate", 8, "Netflix")
        self.add_offer(2, "US", "flatrate", 8, "Netflix")
        # Rent only at home, streaming abroad -> appears, flagged as rent/buy only.
        self.add_film(3, "tt003", "Rent Only Here", 2020, "Sci-Fi", 7.2, 15000)
        self.add_offer(3, "BR", "rent", 2, "Apple TV")
        self.add_offer(3, "US", "flatrate", 15, "Hulu")
        # Below the rating cut.
        self.add_film(4, "tt004", "Low Rated", 2021, "Horror", 5.1, 12000)
        self.add_offer(4, "US", "flatrate", 8, "Netflix")
        # Below the vote cut.
        self.add_film(5, "tt005", "Few Votes", 2021, "Horror", 8.9, 120)
        self.add_offer(5, "US", "flatrate", 8, "Netflix")
        # Before from_year.
        self.add_film(6, "tt006", "Too Old", 1995, "Horror", 8.5, 50000)
        self.add_offer(6, "US", "flatrate", 8, "Netflix")
        # Streaming nowhere at all -> nothing to offer, so it is not reported.
        self.add_film(7, "tt007", "Nowhere", 2017, "Drama", 7.9, 40000)
        self.conn.commit()

    def test_selects_only_films_absent_at_home_but_present_abroad(self):
        self.assertEqual(self.titles(), ["Abroad Only", "Rent Only Here"])

    def test_distinguishes_unavailable_from_rent_only(self):
        rows = self.rows_by_title()
        self.assertEqual(rows["Abroad Only"]["home_status"], "unavailable")
        self.assertEqual(rows["Rent Only Here"]["home_status"], "rent/buy only")

    def test_reports_every_country_and_service(self):
        row = self.rows_by_title()["Abroad Only"]
        self.assertEqual(row["country_count"], 2)
        self.assertEqual(row["where_to_watch"], "GB: Prime Video; US: Netflix")

    def test_genre_filter_matches_any_genre_by_default(self):
        self.assertEqual(self.titles(genres=["Horror"]), ["Abroad Only"])
        self.assertEqual(self.titles(genres=["Horror", "Sci-Fi"]),
                         ["Abroad Only", "Rent Only Here"])

    def test_all_genres_requires_every_genre(self):
        # "Abroad Only" is Horror,Thriller; "Rent Only Here" is Sci-Fi alone.
        self.assertEqual(
            self.titles(genres=["Horror", "Thriller"], all_genres=True),
            ["Abroad Only"])
        self.assertEqual(
            self.titles(genres=["Horror", "Sci-Fi"], all_genres=True), [])
        self.assertEqual(
            self.titles(genres=["Horror", "Sci-Fi"], all_genres=False),
            ["Abroad Only", "Rent Only Here"])

    def test_original_language_filter(self):
        # Every fixture film is "en"; add a French one to prove the filter bites.
        self.add_film(9, "tt009", "Un Film", 2016, "Drama", 7.9, 30000)
        self.conn.execute(
            "UPDATE movie SET original_language='fr' WHERE tmdb_id=9")
        self.add_offer(9, "FR", "flatrate", 9, "Canal+")
        self.conn.commit()
        self.assertIn("Un Film", self.titles())
        self.assertEqual(self.titles(languages=["fr"]), ["Un Film"])
        self.assertNotIn("Un Film", self.titles(languages=["en"]))
        self.assertEqual(sorted(self.titles(languages=["en", "fr"])),
                         ["Abroad Only", "Rent Only Here", "Un Film"])

    def test_country_filter(self):
        self.assertEqual(self.titles(countries=["GB"]), ["Abroad Only"])
        self.assertEqual(self.titles(countries=["US"]), ["Abroad Only", "Rent Only Here"])
        self.assertEqual(self.titles(countries=["JP"]), [])

    def test_tighter_cuts_need_no_recollection(self):
        self.assertEqual(self.titles(min_rating=7.5), ["Abroad Only"])
        self.assertEqual(self.titles(min_votes=18000), ["Abroad Only"])


class TestOverrides(CatalogueTestCase):
    def setUp(self):
        super().setUp()
        self.add_film(1, "tt001", "Abroad Only", 2018, "Horror", 7.8, 20000)
        self.add_offer(1, "US", "flatrate", 8, "Netflix")
        self.add_offer(1, "GB", "flatrate", 9, "Prime Video")
        self.add_film(2, "tt002", "At Home", 2019, "Drama", 8.0, 30000)
        self.add_offer(2, "BR", "flatrate", 8, "Netflix")
        self.add_offer(2, "US", "flatrate", 8, "Netflix")
        self.conn.commit()

    def test_flagging_one_provider_drops_only_that_offer(self):
        self.flag(1, "US", "Netflix")
        row = self.rows_by_title()["Abroad Only"]
        self.assertEqual(row["country_count"], 1)
        self.assertEqual(row["where_to_watch"], "GB: Prime Video")

    def test_flagging_every_remaining_offer_removes_the_film(self):
        self.flag(1, "US", "Netflix")
        self.flag(1, "GB", "*")
        self.assertNotIn("Abroad Only", self.titles())

    def test_flagging_a_domestic_offer_brings_the_film_back(self):
        self.assertNotIn("At Home", self.titles())
        self.flag(2, "BR", "Netflix")
        self.assertIn("At Home", self.titles())

    def test_wildcard_matches_any_provider_in_that_country(self):
        self.flag(1, "US", "*")
        self.assertEqual(self.rows_by_title()["Abroad Only"]["where_to_watch"],
                         "GB: Prime Video")


class TestRefreshDiff(CatalogueTestCase):
    def setUp(self):
        super().setUp()
        self.add_film(3, "tt003", "Travelling Film", 2020, "Sci-Fi", 7.2, 15000)
        self.add_offer(3, "BR", "rent", 2, "Apple TV")
        self.add_offer(3, "US", "flatrate", 15, "Hulu")
        self.conn.commit()

    def test_diff_detects_arrivals_and_departures(self):
        incoming = [("movie", 3, "BR", "rent", 2, "Apple TV"),
                    ("movie", 3, "CA", "flatrate", 8, "Netflix")]
        changes = collect.diff_offers(self.conn, ("movie", 3), incoming)
        self.assertEqual(
            sorted((c[2], c[5]) for c in changes),
            [("CA", "added"), ("US", "removed")],
        )

    def test_unchanged_availability_produces_no_changes(self):
        incoming = [("movie", 3, "BR", "rent", 2, "Apple TV"),
                    ("movie", 3, "US", "flatrate", 15, "Hulu")]
        self.assertEqual(collect.diff_offers(self.conn, ("movie", 3), incoming), [])

    def test_changelog_surfaces_recent_moves(self):
        self.conn.executemany(
            "INSERT INTO change_log (media_type, tmdb_id, country, offer_type, "
            "provider_name, change) VALUES (?,?,?,?,?,?)",
            [("movie", 3, "CA", "flatrate", "Netflix", "added"),
             ("movie", 3, "US", "flatrate", "Hulu", "removed")],
        )
        self.conn.commit()
        rows = report.changes(self.conn, days=7, home="BR")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["title"], "Travelling Film")

    def test_rent_and_buy_moves_are_not_reported_as_streaming_changes(self):
        self.conn.execute(
            "INSERT INTO change_log (media_type, tmdb_id, country, offer_type, "
            "provider_name, change) VALUES ('movie', 3, 'BR', 'buy', 'Apple TV', 'added')"
        )
        self.conn.commit()
        self.assertEqual(report.changes(self.conn, days=7, home="BR"), [])


class TestTmdbParsing(CatalogueTestCase):
    def test_parse_flattens_every_country_and_offer_type(self):
        payload = {
            "id": 42, "imdb_id": "tt0042", "title": "Exemplo", "original_title": "Example",
            "release_date": "2015-03-01", "original_language": "en",
            "vote_average": 7.1, "vote_count": 900, "popularity": 12.5,
            "watch/providers": {"results": {
                "US": {"flatrate": [{"provider_id": 8, "provider_name": "Netflix"}],
                       "rent": [{"provider_id": 2, "provider_name": "Apple TV"}]},
                "JP": {"free": [{"provider_id": 7, "provider_name": "Freebie"}]},
            }},
        }
        movie_row, offers = collect.parse(payload)
        self.assertEqual(movie_row[0], "movie")
        self.assertEqual(movie_row[1], 42)
        self.assertEqual(movie_row[2], "tt0042")
        self.assertEqual(
            sorted((o[2], o[3], o[5]) for o in offers),
            [("JP", "free", "Freebie"), ("US", "flatrate", "Netflix"),
             ("US", "rent", "Apple TV")],
        )

    def test_parse_tolerates_a_film_with_no_providers(self):
        movie_row, offers = collect.parse({"id": 1, "watch/providers": {"results": {}}})
        self.assertEqual(offers, [])
        self.assertEqual(movie_row[1], 1)


class TestCandidateSelection(CatalogueTestCase):
    def test_candidates_respect_filters_and_skip_resolved_ids(self):
        rows = [("tt1", "movie", "A", "A", 2015, 100, "Horror", 7.5, 9000),
                ("tt2", "movie", "B", "B", 1990, 100, "Horror", 8.5, 9000),
                ("tt3", "movie", "C", "C", 2015, 100, "Drama", 7.5, 100),
                ("tt4", "movie", "D", "D", 2015, 100, "Drama", 7.5, 9000),
                ("tt5", "tvSeries", "E", "E", 2015, 100, "Drama", 7.5, 9000)]
        self.conn.executemany(
            "INSERT INTO imdb_title (imdb_id, kind, primary_title, original_title, "
            "year, runtime, genres, rating, votes) VALUES (?,?,?,?,?,?,?,?,?)", rows)
        self.conn.commit()

        found = imdb.candidates(self.conn, 2000, 7.0, 1000)
        self.assertEqual(sorted(found), ["tt1", "tt4", "tt5"])
        self.assertEqual(
            sorted(imdb.candidates(self.conn, 2000, 7.0, 1000, kinds=("movie",))),
            ["tt1", "tt4"])
        self.assertEqual(
            imdb.candidates(self.conn, 2000, 7.0, 1000, kinds=imdb.TV_KINDS), ["tt5"])

        self.assertEqual(imdb.candidates(self.conn, 2000, 7.0, 1000, genres=["Horror"]),
                         ["tt1"])
        self.conn.execute(
            "INSERT INTO imdb_title (imdb_id, kind, primary_title, original_title, "
            "year, runtime, genres, rating, votes) "
            "VALUES ('tt6','movie','F','F',2015,100,'Comedy,Romance',7.5,9000)")
        self.conn.commit()
        self.assertEqual(
            imdb.candidates(self.conn, 2000, 7.0, 1000,
                            genres=["Comedy", "Romance"], all_genres=True), ["tt6"])
        self.assertEqual(
            sorted(imdb.candidates(self.conn, 2000, 7.0, 1000,
                                   genres=["Comedy", "Horror"], all_genres=True)), [])

        self.conn.execute(
            "INSERT INTO id_map (imdb_id, media_type, tmdb_id) VALUES ('tt1','movie',55)")
        self.conn.commit()
        self.assertEqual(sorted(imdb.candidates(self.conn, 2000, 7.0, 1000)),
                         ["tt4", "tt5", "tt6"])
        self.assertEqual(imdb.preview(self.conn, 2000, 7.0, 1000), 4)
        self.assertEqual(
            imdb.preview(self.conn, 2000, 7.0, 1000, kinds=("movie",)), 3)


class TestLimit(CatalogueTestCase):
    """--limit truncates the result set. The CLI's refusal to write a
    truncated file over the full report lives in test_cli.py, where that
    behaviour actually is."""

    def test_limit_truncates_the_result_set(self):
        for i in range(5):
            self.add_film(200 + i, f"tt20{i}", f"Film {i}", 2015, "Drama", 7.5, 9000)
            self.add_offer(200 + i, "US", "flatrate", 8, "Netflix")
        self.conn.commit()
        self.assertEqual(len(report.build(self.conn, **BASE)), 5)
        self.assertEqual(len(report.build(self.conn, **BASE, limit=2)), 2)


class TestMediaTypes(CatalogueTestCase):
    """Films and shows share an id space only by accident of numbering."""

    def setUp(self):
        super().setUp()
        # Same numeric id, different media type: TMDB numbers them separately.
        self.add_film(1396, "tt100", "A Film Numbered 1396", 2018, "Drama", 7.5, 9000)
        self.add_offer(1396, "US", "flatrate", 8, "Netflix", media_type="movie")
        self.add_show(1396, "tt200", "A Show Numbered 1396", 2008, "Crime", 9.4, 50000)
        self.add_offer(1396, "GB", "flatrate", 9, "Prime Video", media_type="tv")
        self.conn.commit()

    def test_colliding_ids_stay_separate(self):
        rows = self.rows_by_title()
        self.assertEqual(rows["A Film Numbered 1396"]["where_to_watch"], "US: Netflix")
        self.assertEqual(rows["A Show Numbered 1396"]["where_to_watch"],
                         "GB: Prime Video")

    def test_media_filter(self):
        self.assertEqual(self.titles(kinds=("movie",)), ["A Film Numbered 1396"])
        self.assertEqual(self.titles(kinds=("tvSeries", "tvMiniSeries")),
                         ["A Show Numbered 1396"])

    def test_kind_label_is_reported(self):
        rows = self.rows_by_title()
        self.assertEqual(rows["A Film Numbered 1396"]["kind"], "film")
        self.assertEqual(rows["A Show Numbered 1396"]["kind"], "series")

    def test_override_on_one_media_type_leaves_the_other_alone(self):
        self.flag(1396, "US", "Netflix", media_type="movie")
        titles = self.titles()
        self.assertNotIn("A Film Numbered 1396", titles)
        self.assertIn("A Show Numbered 1396", titles)

    def test_diff_is_scoped_to_one_media_type(self):
        # Replacing the show's offers must not report the film's as removed.
        changes = collect.diff_offers(
            self.conn, ("tv", 1396), [("tv", 1396, "JP", "flatrate", 7, "U-NEXT")])
        self.assertEqual(sorted((c[2], c[5]) for c in changes),
                         [("GB", "removed"), ("JP", "added")])


class TestEpisodeStats(CatalogueTestCase):
    """Season aggregates: the reason the episode table exists."""

    def setUp(self):
        super().setUp()
        self.add_show(100, "tt900", "Declining Show", 2011, "Drama", 9.2, 60000)
        self.add_offer(100, "US", "flatrate", 8, "Netflix", media_type="tv")
        rows = []
        # Season 1 strong, season 2 middling, season 3 collapses.
        for season, ratings in ((1, [9.0, 9.2, 8.8]),
                                (2, [8.0, 7.8, 8.2]),
                                (3, [5.0, 4.0, 6.0])):
            for i, rating in enumerate(ratings, 1):
                rows.append((f"tt9{season}{i}", "tt900", season, i, rating, 1000))
        # A special (season 0) must not pollute the curve.
        rows.append(("tt999", "tt900", 0, 1, 2.0, 50))
        self.conn.executemany(
            "INSERT INTO episode (imdb_id, series_imdb_id, season, episode, "
            "rating, votes) VALUES (?,?,?,?,?,?)", rows)
        self.conn.commit()

    def test_season_stats_excludes_specials(self):
        stats = episodes.season_stats(self.conn, "tt900")
        self.assertEqual([s["season"] for s in stats], [1, 2, 3])
        self.assertEqual(stats[0]["episodes"], 3)
        self.assertEqual(stats[0]["avg_rating"], 9.0)

    def test_summary_reports_best_season_and_decline(self):
        shape = episodes.summary(self.conn, "tt900")
        self.assertEqual(shape["seasons"], 3)
        self.assertEqual(shape["episodes"], 9)
        self.assertEqual(shape["best_season"], 1)
        self.assertEqual(shape["first_season_avg"], 9.0)
        self.assertEqual(shape["last_season_avg"], 5.0)
        self.assertEqual(shape["drift"], -4.0)

    def test_climb_separates_slow_burns_from_flat_shows(self):
        # A show that starts weak, peaks mid-run and returns to its starting
        # level has drift ~0 but a real climb. This is the The Office shape.
        self.add_show(101, "tt901", "Slow Burn", 2005, "Comedy", 8.0, 60000)
        rows = []
        for season, ratings in ((1, [7.7, 7.8]), (2, [8.4, 8.5]), (3, [7.7, 7.8])):
            for i, rating in enumerate(ratings, 1):
                rows.append((f"tt8{season}{i}", "tt901", season, i, rating, 500))
        self.conn.executemany(
            "INSERT INTO episode (imdb_id, series_imdb_id, season, episode, "
            "rating, votes) VALUES (?,?,?,?,?,?)", rows)
        self.conn.commit()

        shape = episodes.summary(self.conn, "tt901")
        self.assertEqual(shape["drift"], 0.0)      # flat end to end
        self.assertEqual(shape["climb"], 0.70)     # but clearly worth staying for
        self.assertEqual(shape["best_season"], 2)
        self.assertEqual(shape["worst_season"], 1)

    def test_summary_is_none_without_episodes(self):
        self.assertIsNone(episodes.summary(self.conn, "tt-unknown"))

    def test_report_carries_season_shape_for_shows_only(self):
        self.add_film(7, "tt007", "Just A Film", 2018, "Drama", 7.9, 40000)
        self.add_offer(7, "US", "flatrate", 8, "Netflix")
        self.conn.commit()
        rows = self.rows_by_title()
        self.assertEqual(rows["Declining Show"]["seasons"], 3)
        self.assertEqual(rows["Declining Show"]["ep_drift"], -4.0)
        # s1_avg and best_season_avg must be carried, not derived downstream:
        # ep_avg minus ep_climb is not season 1, and guessing it gets it wrong.
        self.assertEqual(rows["Declining Show"]["s1_avg"], 9.0)
        self.assertEqual(rows["Declining Show"]["best_season_avg"], 9.0)
        self.assertEqual(rows["Just A Film"]["seasons"], "")


class TestShowParsing(CatalogueTestCase):
    def test_parse_reads_show_name_and_first_air_date(self):
        payload = {
            "id": 1396, "name": "Breaking Bad", "original_name": "Breaking Bad",
            "first_air_date": "2008-01-20", "original_language": "en",
            "vote_average": 8.9, "vote_count": 15000, "popularity": 300.0,
            "watch/providers": {"results": {
                "BR": {"flatrate": [{"provider_id": 8, "provider_name": "Netflix"}]}}},
        }
        row, offers = collect.parse(payload, "tv")
        self.assertEqual(row[0], "tv")
        self.assertEqual(row[1], 1396)
        self.assertIsNone(row[2])            # /tv returns no imdb_id
        self.assertEqual(row[3], "Breaking Bad")
        self.assertEqual(row[5], "2008-01-20")
        self.assertEqual(offers, [("tv", 1396, "BR", "flatrate", 8, "Netflix")])


if __name__ == "__main__":
    unittest.main(verbosity=2)

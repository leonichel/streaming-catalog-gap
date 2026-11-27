"""Per-episode ratings for the shows already collected.

Availability is published per show, never per episode, so none of this feeds
the gap report. It answers the next question instead: a show is missing here,
is it worth chasing, and which season is the good one.

Only episodes of collected shows are stored. The full dump holds 10M of them;
restricted to shows that pass a real filter it is about 305k.
"""
import gzip
import statistics
import urllib.request

EPISODE_URL = "https://datasets.imdbws.com/title.episode.tsv.gz"


def download(data_dir, log=print, force=False, max_age_days=None):
    import time
    path = data_dir / "title.episode.tsv.gz"
    stale = (max_age_days is not None and path.exists()
             and time.time() - path.stat().st_mtime > max_age_days * 86400)
    if force or stale or not path.exists():
        log(f"downloading {EPISODE_URL} ...")
        urllib.request.urlretrieve(EPISODE_URL, path)
    return path


def sync(conn, data_dir, log=print, force=False, max_age_days=None):
    """Load episodes belonging to collected shows, with their IMDb ratings."""
    path = download(data_dir, log=log, force=force, max_age_days=max_age_days)

    shows = {r[0] for r in conn.execute(
        "SELECT k.imdb_id FROM id_map k JOIN movie m "
        "ON m.media_type = k.media_type AND m.tmdb_id = k.tmdb_id "
        "WHERE k.media_type = 'tv'")}
    if not shows:
        log("no shows collected yet; run collect first.")
        return 0
    log(f"scanning episodes for {len(shows):,} shows ...")

    ratings_path = data_dir / "title.ratings.tsv.gz"
    if not ratings_path.exists():
        raise SystemExit(
            f"missing {ratings_path.name}. Episode ratings come from the same "
            f"dump the catalogue uses — run 'sync' first.")

    ratings = {}
    with gzip.open(ratings_path, "rt", encoding="utf-8") as fh:
        next(fh)
        for line in fh:
            tconst, rating, votes = line.rstrip("\n").split("\t")
            if rating != "\\N" and votes != "\\N":
                ratings[tconst] = (float(rating), int(votes))

    def rows():
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            next(fh)
            for line in fh:
                tconst, parent, season, number = line.rstrip("\n").split("\t")
                if parent not in shows:
                    continue
                score = ratings.get(tconst)
                if score is None:
                    continue           # unrated episodes carry no signal
                yield (
                    tconst, parent,
                    int(season) if season.isdigit() else None,
                    int(number) if number.isdigit() else None,
                    score[0], score[1],
                )

    conn.executemany(
        "INSERT OR REPLACE INTO episode "
        "(imdb_id, series_imdb_id, season, episode, rating, votes) VALUES (?,?,?,?,?,?)",
        rows(),
    )
    conn.commit()
    return conn.execute("SELECT COUNT(*) FROM episode").fetchone()[0]


def season_stats(conn, series_imdb_id):
    """Per-season aggregates, oldest season first. Specials (season 0) excluded."""
    return [dict(r) for r in conn.execute(
        """SELECT season,
                  COUNT(*)          AS episodes,
                  ROUND(AVG(rating), 2) AS avg_rating,
                  MIN(rating)       AS worst,
                  MAX(rating)       AS best,
                  SUM(votes)        AS votes
             FROM episode
            WHERE series_imdb_id = ? AND season IS NOT NULL AND season > 0
            GROUP BY season ORDER BY season""",
        (series_imdb_id,),
    )]


def summary(conn, series_imdb_id):
    """One-line shape of a show: size, average, best season, and trajectory."""
    seasons = season_stats(conn, series_imdb_id)
    if not seasons:
        return None
    ratings = [s["avg_rating"] for s in seasons]
    best = max(seasons, key=lambda s: s["avg_rating"])
    return {
        "seasons": len(seasons),
        "episodes": sum(s["episodes"] for s in seasons),
        "ep_avg": round(statistics.mean(ratings), 2),
        "best_season": best["season"],
        "best_season_avg": best["avg_rating"],
        "first_season_avg": seasons[0]["avg_rating"],
        "last_season_avg": seasons[-1]["avg_rating"],
        # Negative means it declined over its run.
        "drift": round(seasons[-1]["avg_rating"] - seasons[0]["avg_rating"], 2),
        # How much better it gets than where it starts. `drift` misses this:
        # The Office drifts -0.08 across nine seasons, yet climbs +0.68 from a
        # weak first season to its peak. Judged on season 1 alone you quit.
        "climb": round(best["avg_rating"] - seasons[0]["avg_rating"], 2),
        "worst_season": min(seasons, key=lambda s: s["avg_rating"])["season"],
    }

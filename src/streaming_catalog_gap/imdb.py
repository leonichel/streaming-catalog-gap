"""IMDb public dumps: the entire candidate filter runs offline, for free.

Selecting candidates from IMDb rather than from TMDB's own vote counts matters:
the cutoff you care about is an IMDb cutoff, and the two vote counts disagree.
Filtering on TMDB would silently drop films that pass your actual filter.
"""
import gzip
import time
import urllib.request

BASICS_URL = "https://datasets.imdbws.com/title.basics.tsv.gz"
RATINGS_URL = "https://datasets.imdbws.com/title.ratings.tsv.gz"

# Columns in title.basics.tsv
_TCONST, _TYPE, _PRIMARY, _ORIGINAL, _ADULT, _START, _END, _RUNTIME, _GENRES = range(9)

# What we collect. Episodes are deliberately excluded: there are 10M of them,
# and streaming availability is published per show, not per episode.
KINDS = ("movie", "tvSeries", "tvMiniSeries")
TV_KINDS = ("tvSeries", "tvMiniSeries")


def download(data_dir, log=print, force=False, max_age_days=None):
    """Fetch both dumps (~230 MB total).

    IMDb republishes them daily. `max_age_days` re-downloads a stale cache,
    which is what lets a weekly run discover films that only just crossed the
    vote threshold — without it the catalogue would freeze on first download.
    """
    paths = {}
    for name, url in (("basics", BASICS_URL), ("ratings", RATINGS_URL)):
        path = data_dir / url.rsplit("/", 1)[1]
        stale = (
            max_age_days is not None
            and path.exists()
            and time.time() - path.stat().st_mtime > max_age_days * 86400
        )
        if force or stale or not path.exists():
            why = "stale" if stale else "missing"
            log(f"downloading {url} ({why}) ...")
            urllib.request.urlretrieve(url, path)
        paths[name] = path
    return paths


def sync(conn, data_dir, log=print, force=False, max_age_days=None):
    """Load every rated, non-adult film, series and miniseries into imdb_title.

    No year filter here on purpose: the dumps are local and cheap, so storing
    all of them keeps every later filter a pure SQL query.
    """
    paths = download(data_dir, log=log, force=force, max_age_days=max_age_days)

    log("reading ratings ...")
    ratings = {}
    with gzip.open(paths["ratings"], "rt", encoding="utf-8") as fh:
        next(fh)
        for line in fh:
            tconst, rating, votes = line.rstrip("\n").split("\t")
            if rating != "\\N" and votes != "\\N":
                ratings[tconst] = (float(rating), int(votes))

    log("reading titles ...")

    def rows():
        with gzip.open(paths["basics"], "rt", encoding="utf-8") as fh:
            next(fh)
            for line in fh:
                f = line.rstrip("\n").split("\t")
                if len(f) < 9 or f[_TYPE] not in KINDS or f[_ADULT] == "1":
                    continue
                score = ratings.get(f[_TCONST])
                if score is None:
                    continue
                yield (
                    f[_TCONST],
                    f[_TYPE],
                    f[_PRIMARY],
                    f[_ORIGINAL],
                    int(f[_START]) if f[_START].isdigit() else None,
                    int(f[_RUNTIME]) if f[_RUNTIME].isdigit() else None,
                    "" if f[_GENRES] == "\\N" else f[_GENRES],
                    score[0],
                    score[1],
                )

    conn.executemany(
        "INSERT OR REPLACE INTO imdb_title "
        "(imdb_id, kind, primary_title, original_title, year, runtime, genres, "
        " rating, votes) VALUES (?,?,?,?,?,?,?,?,?)",
        rows(),
    )
    conn.commit()
    return conn.execute("SELECT COUNT(*) FROM imdb_title").fetchone()[0]


def candidates(conn, from_year, min_rating, min_votes, genres=None,
               kinds=None, all_genres=False, unresolved_only=True):
    """IMDb ids that pass the collection filter, highest vote count first."""
    sql = [
        "SELECT t.imdb_id FROM imdb_title t",
        "LEFT JOIN id_map m USING (imdb_id)",
        "WHERE t.year >= :from_year AND t.rating >= :min_rating AND t.votes >= :min_votes",
    ]
    params = {"from_year": from_year, "min_rating": min_rating, "min_votes": min_votes}
    if unresolved_only:
        sql.append("AND m.imdb_id IS NULL")
    kinds = tuple(kinds or KINDS)
    sql.append("AND t.kind IN (" + ",".join(f"'{k}'" for k in kinds) + ")")
    if genres:
        clauses = []
        for i, genre in enumerate(genres):
            clauses.append(f"t.genres LIKE :genre{i}")
            params[f"genre{i}"] = f"%{genre}%"
        joiner = " AND " if all_genres else " OR "
        sql.append("AND (" + joiner.join(clauses) + ")")
    sql.append("ORDER BY t.votes DESC")
    return [r[0] for r in conn.execute(" ".join(sql), params)]


def preview(conn, from_year, min_rating, min_votes, genres=None, kinds=None,
            all_genres=False):
    """How many titles a given filter selects, without collecting anything."""
    return len(candidates(conn, from_year, min_rating, min_votes, genres,
                          kinds=kinds, all_genres=all_genres,
                          unresolved_only=False))

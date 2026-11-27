"""SQLite schema and helpers. The database is the state: every step resumes."""
import sqlite3

SCHEMA = """PRAGMA journal_mode=WAL;

-- Every rated, non-adult feature film in the IMDb public dumps. Loaded once,
-- entirely offline, so year/rating/vote/genre filters cost no API calls.
CREATE TABLE IF NOT EXISTS imdb_title (
    imdb_id        TEXT PRIMARY KEY,
    kind           TEXT,   -- movie | tvSeries | tvMiniSeries
    primary_title  TEXT,
    original_title TEXT,
    year           INTEGER,
    runtime        INTEGER,
    genres         TEXT,
    rating         REAL,
    votes          INTEGER
) WITHOUT ROWID;

-- IMDb id -> TMDB id. tmdb_id NULL means TMDB has no match; we stop retrying.
-- TMDB numbers films and shows in separate sequences, so movie 1396 and
-- tv 1396 are different titles. media_type is part of every key below.
CREATE TABLE IF NOT EXISTS id_map (
    imdb_id     TEXT PRIMARY KEY,
    media_type  TEXT,   -- movie | tv
    tmdb_id     INTEGER,
    resolved_at TEXT DEFAULT CURRENT_TIMESTAMP
) WITHOUT ROWID;

-- TMDB metadata. Localised title is useful when searching Brazilian catalogues.
CREATE TABLE IF NOT EXISTS movie (
    media_type        TEXT,
    tmdb_id           INTEGER,
    imdb_id           TEXT,
    title             TEXT,
    original_title    TEXT,
    release_date      TEXT,
    original_language TEXT,
    tmdb_rating       REAL,
    tmdb_votes        INTEGER,
    popularity        REAL,
    first_seen        TEXT DEFAULT CURRENT_TIMESTAMP,
    last_checked      TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (media_type, tmdb_id)
);

-- One row per (film, country, offer type, provider).
CREATE TABLE IF NOT EXISTS availability (
    media_type    TEXT,
    tmdb_id       INTEGER,
    country       TEXT,
    offer_type    TEXT,   -- flatrate | free | ads | rent | buy
    provider_id   INTEGER,
    provider_name TEXT,
    PRIMARY KEY (media_type, tmdb_id, country, offer_type, provider_id)
) WITHOUT ROWID;

-- What entered and left catalogues, written by the weekly refresh.
CREATE TABLE IF NOT EXISTS change_log (
    seen_at       TEXT DEFAULT CURRENT_TIMESTAMP,
    media_type    TEXT,
    tmdb_id       INTEGER,
    country       TEXT,
    offer_type    TEXT,
    provider_name TEXT,
    change        TEXT    -- added | removed
);

-- Episodes of the shows we collected, loaded from the IMDb dumps. Scoped to
-- those shows on purpose: the full dump holds 10M episodes, of which only
-- 305k belong to a series that passes any sane filter.
--
-- Availability is published per show, never per episode, so nothing here
-- feeds the gap report. It answers a different question: given a show you
-- cannot watch locally, is it worth the trouble, and which season is good.
CREATE TABLE IF NOT EXISTS episode (
    imdb_id        TEXT PRIMARY KEY,
    series_imdb_id TEXT,
    season         INTEGER,
    episode        INTEGER,
    rating         REAL,
    votes          INTEGER
) WITHOUT ROWID;

-- Divergences you confirmed by hand: the data says a title is there, and it
-- is not. Suppresses the offer from reports without touching the raw data,
-- and survives every later refresh.
CREATE TABLE IF NOT EXISTS override (
    media_type    TEXT,
    tmdb_id       INTEGER,
    country       TEXT,
    provider_name TEXT,   -- '*' matches every provider in that country
    note          TEXT,
    created_at    TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (media_type, tmdb_id, country, provider_name)
) WITHOUT ROWID;
"""

# Indexes are created separately and only after any migration has
# run. On a legacy database an index can reference a column that
# does not exist yet, and executing it would fail before the
# migration that adds it ever gets a chance to run.
INDEXES = """
CREATE INDEX IF NOT EXISTS imdb_filter ON imdb_title(kind, year, votes, rating);
CREATE INDEX IF NOT EXISTS id_map_tmdb ON id_map(media_type, tmdb_id);
CREATE INDEX IF NOT EXISTS movie_imdb    ON movie(imdb_id);
CREATE INDEX IF NOT EXISTS movie_checked ON movie(last_checked);
CREATE INDEX IF NOT EXISTS avail_country ON availability(country, offer_type);
CREATE INDEX IF NOT EXISTS change_seen ON change_log(seen_at);
CREATE INDEX IF NOT EXISTS episode_series ON episode(series_imdb_id, season, episode);
"""

# Offer types that count as "watchable without paying per title".
STREAMABLE = ("flatrate", "free", "ads")
ALL_OFFERS = STREAMABLE + ("rent", "buy")


def connect(path):
    """Open the database and ensure its tables exist.

    Indexes are deliberately not created here — see INDEXES. Callers that may
    face an out-of-date database should run the migration and then
    ensure_indexes().
    """
    conn = sqlite3.connect(path, timeout=60, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def ensure_indexes(conn):
    conn.executescript(INDEXES)
    conn.commit()


def counts(conn):
    one = lambda q: conn.execute(q).fetchone()[0]
    return {
        "imdb titles": one("SELECT COUNT(*) FROM imdb_title"),
        "ids resolved": one("SELECT COUNT(*) FROM id_map WHERE tmdb_id IS NOT NULL"),
        "ids not on tmdb": one("SELECT COUNT(*) FROM id_map WHERE tmdb_id IS NULL"),
        "films collected": one("SELECT COUNT(*) FROM movie WHERE media_type='movie'"),
        "shows collected": one("SELECT COUNT(*) FROM movie WHERE media_type='tv'"),
        "availability rows": one("SELECT COUNT(*) FROM availability"),
        "episodes": one("SELECT COUNT(*) FROM episode"),
        "logged changes": one("SELECT COUNT(*) FROM change_log"),
        "manual overrides": one("SELECT COUNT(*) FROM override"),
    }

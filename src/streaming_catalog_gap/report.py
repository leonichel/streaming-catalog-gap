"""The question this repo exists to answer: what is good, not here, and where is it."""
import collections
import csv
import pathlib

from . import episodes

from .db import STREAMABLE

# These come from db.STREAMABLE, never from user input, so they are inlined as
# literals: SQLite refuses to mix :named and ? placeholders in one statement.
_OFFERS_IN = ", ".join(f"'{offer}'" for offer in STREAMABLE)

# An offer you flagged as wrong stops counting in either direction, including
# when the flagged offer is a domestic one.
_NOT_OVERRIDDEN = """
            AND NOT EXISTS (
                  SELECT 1 FROM override o
                   WHERE o.media_type = a.media_type
                     AND o.tmdb_id = a.tmdb_id
                     AND o.country = a.country
                     AND o.provider_name IN (a.provider_name, '*'))
"""

# The link to IMDb runs through id_map, not movie.imdb_id: TMDB's /tv endpoint
# returns no imdb_id at all, so joining on it would silently drop every show.
GAP_SQL = f"""
SELECT m.media_type, m.tmdb_id, k.imdb_id, m.title, m.original_title,
       m.last_checked, m.original_language, m.popularity,
       t.kind, t.primary_title, t.year, t.genres, t.runtime, t.rating, t.votes,
       -- Overridden offers must not count here either, or flagging the only
       -- domestic offer returns the title to the list mislabelled.
       (SELECT COUNT(*) FROM availability a
         WHERE a.media_type = m.media_type AND a.tmdb_id = m.tmdb_id
           AND a.country = :home
           AND a.offer_type IN ('rent', 'buy')
           AND NOT EXISTS (
                 SELECT 1 FROM override o
                  WHERE o.media_type = a.media_type AND o.tmdb_id = a.tmdb_id
                    AND o.country = a.country
                    AND o.provider_name IN (a.provider_name, '*'))
       ) AS home_offers
  FROM movie m
  JOIN id_map k ON k.media_type = m.media_type AND k.tmdb_id = m.tmdb_id
  JOIN imdb_title t ON t.imdb_id = k.imdb_id
 WHERE t.rating >= :min_rating
   AND t.votes  >= :min_votes
   AND t.year   >= :from_year
   AND NOT EXISTS (
         SELECT 1 FROM availability a
          WHERE a.media_type = m.media_type AND a.tmdb_id = m.tmdb_id
            AND a.country = :home
            AND a.offer_type IN ({_OFFERS_IN})
            {_NOT_OVERRIDDEN})
   AND EXISTS (
         SELECT 1 FROM availability a
          WHERE a.media_type = m.media_type AND a.tmdb_id = m.tmdb_id
            AND a.country <> :home
            AND a.offer_type IN ({_OFFERS_IN})
            {_NOT_OVERRIDDEN})
"""

OFFERS_SQL = f"""
SELECT a.country, a.provider_name
  FROM availability a
 WHERE a.media_type = ? AND a.tmdb_id = ? AND a.country <> ?
   AND a.offer_type IN ({_OFFERS_IN})
   {_NOT_OVERRIDDEN}
 ORDER BY a.country
"""


def build(conn, home="BR", from_year=2000, min_rating=7.0, min_votes=5000,
          genres=None, countries=None, kinds=None, all_genres=False,
          languages=None, limit=None):
    params = {"home": home, "from_year": from_year,
              "min_rating": min_rating, "min_votes": min_votes}
    sql = GAP_SQL
    if kinds:
        sql += " AND t.kind IN (" + ",".join(f"'{k}'" for k in kinds) + ")"
    if genres:
        # LIKE '%Romance%' is safe here: IMDb genre names never nest, so no
        # name is a substring of another.
        clauses = []
        for i, genre in enumerate(genres):
            clauses.append(f"t.genres LIKE :genre{i}")
            params[f"genre{i}"] = f"%{genre}%"
        joiner = " AND " if all_genres else " OR "
        sql += " AND (" + joiner.join(clauses) + ")"
    if countries:
        # Must be part of the query, not a post-filter: applied in Python the
        # LIMIT would already have truncated to a global top-N, and you would
        # get "top N overall that happen to be in JP" rather than "top N in JP".
        placeholders = []
        for i, code in enumerate(countries):
            placeholders.append(f":country{i}")
            params[f"country{i}"] = code.upper()
        sql += f"""
   AND EXISTS (
         SELECT 1 FROM availability a
          WHERE a.media_type = m.media_type AND a.tmdb_id = m.tmdb_id
            AND a.country IN ({", ".join(placeholders)})
            AND a.offer_type IN ({_OFFERS_IN})
            {_NOT_OVERRIDDEN})"""
    if languages:
        # original_language comes from TMDB; the IMDb dumps carry no language,
        # which is why this can only be applied once a title is collected.
        placeholders = []
        for i, lang in enumerate(languages):
            placeholders.append(f":lang{i}")
            params[f"lang{i}"] = lang.lower()
        sql += " AND m.original_language IN (" + ", ".join(placeholders) + ")"
    sql += " ORDER BY t.votes DESC"
    if limit:
        sql += f" LIMIT {int(limit)}"

    rows = [_decorate(conn, row, home) for row in conn.execute(sql, params)]
    for row in rows:
        row.pop("_countries", None)
    return rows


def _decorate(conn, row, home):
    by_country = collections.defaultdict(set)
    providers = collections.Counter()
    for country, provider in conn.execute(
            OFFERS_SQL, (row["media_type"], row["tmdb_id"], home)):
        by_country[country].add(provider)
        providers[provider] += 1

    # Shows carry a rating curve; films have a single number and nothing to add.
    shape = episodes.summary(conn, row["imdb_id"]) if row["media_type"] == "tv" else None

    return {
        "kind": {"movie": "film", "tvSeries": "series",
                 "tvMiniSeries": "miniseries"}.get(row["kind"], row["kind"]),
        "title": row["primary_title"],
        "title_local": row["title"],
        "year": row["year"],
        "genres": row["genres"],
        "imdb_rating": row["rating"],
        "imdb_votes": row["votes"],
        "runtime_min": row["runtime"],
        "seasons": shape["seasons"] if shape else "",
        "episodes": shape["episodes"] if shape else "",
        "ep_avg": shape["ep_avg"] if shape else "",
        "best_season": shape["best_season"] if shape else "",
        "s1_avg": shape["first_season_avg"] if shape else "",
        "best_season_avg": shape["best_season_avg"] if shape else "",
        "ep_drift": shape["drift"] if shape else "",
        "ep_climb": shape["climb"] if shape else "",
        "language": row["original_language"],
        "home_status": "rent/buy only" if row["home_offers"] else "unavailable",
        "country_count": len(by_country),
        "top_services": ", ".join(name for name, _ in providers.most_common(5)),
        "where_to_watch": "; ".join(
            f"{c}: {', '.join(sorted(p))}" for c, p in sorted(by_country.items())
        ),
        "last_checked": row["last_checked"],
        "media_type": row["media_type"],
        "tmdb_id": row["tmdb_id"],
        "imdb_url": f"https://www.imdb.com/title/{row['imdb_id']}/" if row["imdb_id"] else "",
        "_countries": set(by_country),
    }


def changes(conn, days=7, home="BR"):
    """What entered or left catalogues within the window."""
    rows = conn.execute(
        f"""SELECT c.seen_at, c.change, c.country, c.provider_name,
                   t.primary_title AS title, t.year, t.kind,
                   c.media_type, c.tmdb_id
              FROM change_log c
              JOIN id_map k ON k.media_type = c.media_type AND k.tmdb_id = c.tmdb_id
              JOIN imdb_title t ON t.imdb_id = k.imdb_id
             WHERE c.seen_at >= datetime('now', :window)
               AND c.offer_type IN ({_OFFERS_IN})
               AND NOT EXISTS (
                     SELECT 1 FROM override o
                      WHERE o.media_type = c.media_type AND o.tmdb_id = c.tmdb_id
                        AND o.country = c.country
                        AND o.provider_name IN (c.provider_name, '*'))
             ORDER BY (c.country = :home) DESC, c.seen_at DESC, t.primary_title""",
        {"window": f"-{int(days)} days", "home": home},
    ).fetchall()
    return [dict(r) for r in rows]


# TMDB's terms require this notice wherever the data is displayed, so it
# travels with the output rather than living only in the README.
ATTRIBUTION = ("This product uses TMDB and the TMDB APIs but is not "
               "endorsed, certified, or otherwise approved by TMDB. "
               "Streaming availability licensed by TMDB from JustWatch; "
               "ratings from the IMDb public datasets, "
               "information courtesy of IMDb (https://www.imdb.com), "
               "used with permission. Personal, non-commercial use only.")


def write_csv(rows, path):
    """Write the report. An empty result truncates rather than leaving a
    stale file behind that would read as the current answer."""
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_text("", encoding="utf-8")
        return 0
    with open(path, "w", newline="", encoding="utf-8") as fh:
        fh.write(f"# {ATTRIBUTION}\n")
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    return len(rows)


def tally(rows, field, split=None):
    """Count rows by a field, optionally splitting a delimited one (genres)."""
    counter = collections.Counter()
    for row in rows:
        value = row.get(field) or ""
        for item in (value.split(split) if split else [value]):
            if item:
                counter[item] += 1
    return counter.most_common()


def country_tally(rows):
    counter = collections.Counter()
    for row in rows:
        for chunk in (row["where_to_watch"] or "").split("; "):
            if ":" in chunk:
                counter[chunk.split(":", 1)[0]] += 1
    return counter.most_common()

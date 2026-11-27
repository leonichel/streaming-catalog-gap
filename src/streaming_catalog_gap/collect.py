"""TMDB collection: resolve ids, fetch availability, diff on refresh."""
from concurrent.futures import ThreadPoolExecutor

from .db import ALL_OFFERS


def resolve(conn, api, imdb_ids, workers=12, log=print, batch=200):
    """Map IMDb ids to TMDB ids. One request each, done once per film ever."""
    if not imdb_ids:
        log("nothing to resolve.")
        return 0
    log(f"resolving {len(imdb_ids):,} IMDb ids ({workers} threads)...")

    done = unreachable = 0
    buffer = []

    def flush():
        conn.executemany(
            "INSERT OR REPLACE INTO id_map (imdb_id, media_type, tmdb_id) "
            "VALUES (?, ?, ?)", buffer
        )
        conn.commit()
        buffer.clear()

    with ThreadPoolExecutor(max_workers=workers) as pool:
        mapped = pool.map(_safe, [api.find_by_imdb] * len(imdb_ids), imdb_ids,
                          [log] * len(imdb_ids))
        for imdb_id, found in zip(imdb_ids, mapped):
            done += 1
            if found is Unreachable:
                unreachable += 1
                continue        # retry on the next run rather than blacklist
            media_type, tmdb_id = found if found else (None, None)
            buffer.append((imdb_id, media_type, tmdb_id))
            if len(buffer) >= batch:
                flush()
                log(f"  {done:,}/{len(imdb_ids):,}")
    flush()
    log(f"  {done:,}/{len(imdb_ids):,} done"
        + (f", {unreachable:,} unreachable (will retry)" if unreachable else ""))
    return done


def pending(conn):
    """Resolved titles whose TMDB details were never fetched."""
    return [(r[0], r[1]) for r in conn.execute(
        """SELECT m.media_type, m.tmdb_id FROM id_map m
             LEFT JOIN movie v
               ON v.media_type = m.media_type AND v.tmdb_id = m.tmdb_id
             JOIN imdb_title t USING (imdb_id)
            WHERE m.tmdb_id IS NOT NULL AND v.tmdb_id IS NULL
            ORDER BY t.votes DESC"""
    )]


def stale(conn, days):
    """Titles whose availability has not been checked for N days."""
    return [(r[0], r[1]) for r in conn.execute(
        "SELECT media_type, tmdb_id FROM movie "
        "WHERE last_checked IS NULL OR last_checked < datetime('now', ?) "
        "ORDER BY last_checked",
        (f"-{int(days)} days",),
    )]


def fetch(conn, api, keys, workers=12, diff=False, log=print, batch=200):
    """Fetch details and per-country availability; on refresh, log what moved.

    `keys` are (media_type, tmdb_id) pairs — a bare id is ambiguous, since
    movie 1396 and tv 1396 are different titles.
    """
    if not keys:
        log("nothing to fetch.")
        return 0, 0
    verb = "refreshing" if diff else "collecting"
    log(f"{verb} {len(keys):,} titles ({workers} threads)...")

    done = changed = incomplete = 0
    movies, offers, changes, touched = [], [], [], []

    def flush():
        nonlocal changed
        if touched:
            # Replace availability wholesale, so titles that left a catalogue vanish.
            conn.executemany(
                "DELETE FROM availability WHERE media_type = ? AND tmdb_id = ?",
                touched)
        if movies:
            conn.executemany(
                """INSERT INTO movie (media_type, tmdb_id, imdb_id, title,
                       original_title, release_date, original_language,
                       tmdb_rating, tmdb_votes, popularity, last_checked)
                   VALUES (?,?,?,?,?,?,?,?,?,?, CURRENT_TIMESTAMP)
                   ON CONFLICT(media_type, tmdb_id) DO UPDATE SET
                     imdb_id=excluded.imdb_id, title=excluded.title,
                     original_title=excluded.original_title,
                     release_date=excluded.release_date,
                     original_language=excluded.original_language,
                     tmdb_rating=excluded.tmdb_rating,
                     tmdb_votes=excluded.tmdb_votes,
                     popularity=excluded.popularity,
                     last_checked=CURRENT_TIMESTAMP""",
                movies,
            )
        if offers:
            conn.executemany(
                "INSERT OR IGNORE INTO availability "
                "(media_type, tmdb_id, country, offer_type, provider_id, provider_name) "
                "VALUES (?,?,?,?,?,?)",
                offers,
            )
        if changes:
            conn.executemany(
                "INSERT INTO change_log "
                "(media_type, tmdb_id, country, offer_type, provider_name, change) "
                "VALUES (?,?,?,?,?,?)",
                changes,
            )
            changed += len(changes)
        conn.commit()
        for buf in (movies, offers, changes, touched):
            buf.clear()

    with ThreadPoolExecutor(max_workers=workers) as pool:
        payloads = pool.map(lambda k: _safe(lambda kk: api.title(*kk), k, log), keys)
        for key, payload in zip(keys, payloads):
            done += 1
            if payload is None or payload is Unreachable:
                continue
            if "watch/providers" not in payload:
                # TMDB drops append_to_response blocks under partial failure.
                # Treating that as "available nowhere" would delete every
                # stored offer and log each one as a removal.
                incomplete += 1
                continue
            movie_row, offer_rows = parse(payload, key[0])
            if diff:
                changes.extend(diff_offers(conn, key, offer_rows))
            movies.append(movie_row)
            offers.extend(offer_rows)
            touched.append(key)
            if len(movies) >= batch:
                flush()
                log(f"  {done:,}/{len(keys):,}")
    flush()
    log(f"  {done:,}/{len(keys):,} done"
        + (f", {changed:,} changes" if diff else "")
        + (f", {incomplete:,} incomplete responses skipped" if incomplete else ""))
    return done, changed


def diff_offers(conn, key, new_rows):
    """Compare incoming availability against stored, return change rows."""
    media_type, tmdb_id = key
    old = {
        (r["country"], r["offer_type"], r["provider_name"])
        for r in conn.execute(
            "SELECT country, offer_type, provider_name FROM availability "
            "WHERE media_type = ? AND tmdb_id = ?",
            (media_type, tmdb_id),
        )
    }
    new = {(r[2], r[3], r[5]) for r in new_rows}
    rows = [(media_type, tmdb_id, c, t, p, "added") for c, t, p in new - old]
    rows += [(media_type, tmdb_id, c, t, p, "removed") for c, t, p in old - new]
    return rows


def parse(payload, media_type="movie"):
    """Split a TMDB response into a title row and its availability rows.

    Shows use `name`/`first_air_date` where films use `title`/`release_date`,
    and carry no imdb_id on the details endpoint.
    """
    movie_row = (
        media_type,
        payload["id"],
        payload.get("imdb_id"),
        payload.get("title") or payload.get("name"),
        payload.get("original_title") or payload.get("original_name"),
        payload.get("release_date") or payload.get("first_air_date") or None,
        payload.get("original_language"),
        payload.get("vote_average"),
        payload.get("vote_count"),
        payload.get("popularity"),
    )
    offers = []
    results = (payload.get("watch/providers") or {}).get("results", {})
    for country, by_type in results.items():
        for offer_type in ALL_OFFERS:
            for provider in by_type.get(offer_type) or []:
                offers.append((media_type, payload["id"], country, offer_type,
                               provider.get("provider_id"), provider.get("provider_name")))
    return movie_row, offers


class Unreachable:
    """A lookup that failed for transport reasons, not because TMDB said no.

    The distinction matters: a definitive empty result is worth recording so
    the id is never retried, while a dropped connection must not be, or a
    moment of bad wifi permanently removes titles from the catalogue.
    """


def _safe(fn, arg, log):
    """A single failed lookup must not abort a multi-hour sweep."""
    try:
        return fn(arg)
    except Exception as exc:
        log(f"  ! {arg}: {exc}")
        return Unreachable

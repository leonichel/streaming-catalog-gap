"""Bring an existing database up to the canonical schema in db.py.

Schemas drift as the project gains features — TV support, for instance, put
media_type into every primary key. This upgrades a database in place rather
than asking for a re-collection that costs forty minutes of API calls.

db.py's SCHEMA is the single source of truth. A table is rebuilt by creating
the canonical version alongside it and copying rows across by column name,
so column order, defaults and constraints arrive intact: transcribing DDL by
hand, or reconstructing it from PRAGMA table_info, silently drops DEFAULT
clauses.

Each table's rebuild runs in its own transaction and refuses to swap unless
every row made it across. An interrupt leaves the original table untouched;
re-running continues from wherever it stopped.
"""
import re

from . import db

# Tables whose shape changed across versions, with the key each must end up on.
REBUILD = {
    "movie": "PRIMARY KEY (media_type, tmdb_id)",
    "availability": "PRIMARY KEY (media_type, tmdb_id, country, offer_type, provider_id)",
    "override": "PRIMARY KEY (media_type, tmdb_id, country, provider_name)",
}

# Columns added by later versions, with the value to backfill into old rows.
# Everything that existed before TV support was a film.
ADDED = [
    ("imdb_title", "kind", "TEXT", "'movie'"),
    ("id_map", "media_type", "TEXT", "'movie'"),
    ("movie", "media_type", "TEXT", "'movie'"),
    ("availability", "media_type", "TEXT", "'movie'"),
    ("change_log", "media_type", "TEXT", "'movie'"),
    ("override", "media_type", "TEXT", "'movie'"),
]


def _tables(conn):
    return {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}


def _columns(conn, table):
    return [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]


def _live_ddl(conn, table):
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    return (row[0] or "") if row else ""


def _canonical_ddl(table):
    """The CREATE TABLE for `table` exactly as db.SCHEMA declares it."""
    match = re.search(
        rf"CREATE TABLE IF NOT EXISTS {table} \((.*?)\n\)([^;]*);",
        db.SCHEMA, re.S)
    if not match:
        raise RuntimeError(f"no canonical schema for {table}")
    return match.group(1), match.group(2).strip()


def _needs_rebuild(conn, table):
    """True when the live table differs from canonical in key, order or defaults."""
    if table not in _tables(conn):
        return False
    body, _ = _canonical_ddl(table)
    live = _live_ddl(conn, table)
    canonical_cols = [
        line.strip().split()[0]
        for line in body.strip().splitlines()
        if line.strip() and not line.strip().upper().startswith(("PRIMARY KEY", "--"))
    ]
    if _columns(conn, table) != canonical_cols:
        return True                       # column set or order drifted
    if REBUILD[table].replace(" ", "") not in live.replace(" ", ""):
        return True                       # wrong primary key
    # A default present in canonical but missing live means an older rebuild
    # stripped it.
    for column in canonical_cols:
        wanted = re.search(rf"^\s*{column}\s+.*DEFAULT\s+(\S+)", body, re.M | re.I)
        if wanted and not re.search(
                rf"[(,]\s*{column}\s+[^,]*DEFAULT\s+{re.escape(wanted.group(1))}",
                live, re.I):
            return True
    return False


def needed(conn):
    tables = _tables(conn)
    for table, column, _type, _fill in ADDED:
        if table in tables and column not in _columns(conn, table):
            return True
    return any(_needs_rebuild(conn, table) for table in REBUILD)


def run(conn, log=print):
    tables = _tables(conn)

    for table, column, coltype, fill in ADDED:
        if table in tables and column not in _columns(conn, table):
            log(f"  {table}: adding {column}")
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {coltype}")
            conn.execute(
                f"UPDATE {table} SET {column} = {fill} WHERE {column} IS NULL")
    conn.commit()

    for table in REBUILD:
        if _needs_rebuild(conn, table):
            _rebuild(conn, table, log)

    # Rebuilding a table drops its indexes; recreate them now that every
    # column they reference is guaranteed to exist.
    db.ensure_indexes(conn)
    log("  migration done")


def _rebuild(conn, table, log=print):
    """Recreate `table` from db.SCHEMA and copy rows across by column name.

    One transaction, so an interrupt rolls back to the original rather than
    leaving it dropped. The DDL is read from SCHEMA rather than transcribed,
    which is what keeps defaults and column order from drifting.
    """
    body, suffix = _canonical_ddl(table)
    live_cols = set(_columns(conn, table))
    canonical_cols = [
        line.strip().split()[0]
        for line in body.strip().splitlines()
        if line.strip() and not line.strip().upper().startswith(("PRIMARY KEY", "--"))
    ]
    shared = [c for c in canonical_cols if c in live_cols]
    rows = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    log(f"  {table}: rebuilding to canonical schema ({rows:,} rows)")

    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(f"DROP TABLE IF EXISTS {table}__new")
        conn.execute(f"CREATE TABLE {table}__new (\n{body}\n){suffix}")
        cols = ", ".join(shared)
        conn.execute(
            f"INSERT OR IGNORE INTO {table}__new ({cols}) SELECT {cols} FROM {table}")
        moved = conn.execute(f"SELECT COUNT(*) FROM {table}__new").fetchone()[0]
        if moved != rows:
            raise RuntimeError(
                f"{table}: {rows:,} rows in, {moved:,} out — refusing to swap")
        conn.execute(f"DROP TABLE {table}")
        conn.execute(f"ALTER TABLE {table}__new RENAME TO {table}")
    except Exception:
        conn.rollback()
        raise
    conn.commit()


def backfill_timestamps(conn, log=print):
    """Fill timestamps left NULL by a database whose DEFAULT clauses were lost.

    Such a row was collected exactly once and never refreshed, so its
    last_checked is the moment it was first seen — an exact value rather than
    an estimate.
    """
    fixed = conn.execute(
        "UPDATE movie SET first_seen = last_checked "
        "WHERE first_seen IS NULL AND last_checked IS NOT NULL").rowcount
    fixed += conn.execute(
        "UPDATE override SET created_at = CURRENT_TIMESTAMP "
        "WHERE created_at IS NULL").rowcount
    conn.commit()
    if fixed:
        log(f"  backfilled {fixed:,} missing timestamps")
    return fixed

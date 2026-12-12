# Schema and pipeline

SQLite at `data/streaming-catalog-gap.db`. The database *is* the state — every command is
resumable. `resolve`, `collect` and `refresh` commit every 200 records, so an
interrupt loses at most that many. `sync` and `episodes` load their dumps in a
single transaction instead — an interrupt there loses the whole load, which is
cheap to redo because it needs no API calls.

## Pipeline

```
IMDb dumps ──sync──▶ imdb_title ──resolve──▶ id_map ──collect──▶ movie
 (offline, free)      488,782       (1 req/title,     (1 req/title)  availability
                      films          once ever)                           │
                                                                     refresh
                                                                          │
                                                                     change_log
                                                                          │
                          report ◀── override (your manual corrections) ◀──┘
```

| step | requests | when |
|---|---|---|
| `sync` | 0 | first run, and inside `weekly` when the dumps are stale |
| `resolve` | 1 per film, once ever | first run, and for newly eligible films |
| `collect` | 1 per film | first run, and for newly eligible films |
| `refresh` | 1 per stale film | weekly |
| `report` | 0 | whenever |

`weekly` runs sync, resolve, collect, refresh, report and changes in that
order. Each is incremental: sync only re-downloads a dump older than
`stale_days`, resolve only looks at IMDb ids with no mapping yet, and collect
only fetches films with no details. Nothing is redone for its own sake.

This matters more than it looks. A film released this year accumulates votes
over months, so the set of films passing a vote threshold keeps growing. If
`weekly` only refreshed known films, the catalogue would silently freeze at
whatever was eligible on the day of first collection.

## Tables

### `imdb_title`
Every rated, non-adult film, series and miniseries from the IMDb dumps — all
years, no filter applied at load time. Storing all of them keeps year, rating, vote and genre
filters as pure local queries, so changing your mind costs nothing.

`imdb_id` · `kind` · `primary_title` · `original_title` · `year` · `runtime` · `genres`
· `rating` · `votes`

### `id_map`
IMDb id to TMDB id. A NULL `tmdb_id` records that TMDB has no match, so the
lookup is never retried.

### `movie`
TMDB metadata. `title` is localised (`--language`, default `pt-BR`), which is
what you want when searching a Brazilian catalogue. `last_checked` drives the
staleness logic in `refresh`.

### `availability`
One row per (film, country, offer type, provider). Offer types are `flatrate`,
`free`, `ads`, `rent`, `buy`. Only the first three count as "streamable" —
renting on Apple TV is not what a catalogue gap means.

On refresh the rows for a film are deleted and rewritten wholesale, so titles
that left a catalogue actually disappear.

### `change_log`
Appended by `refresh`: what was `added` or `removed`, per country and provider,
with a timestamp. Read it with `streaming-catalog-gap changes`.

### `override`
Your manual corrections. `provider_name = '*'` flags an entire country.
Applied symmetrically in `report`: an override on a foreign offer removes that
option, and an override on a domestic offer puts the film back on your list.

Kept separate from `availability` on purpose — refreshes overwrite raw data,
and your corrections must survive them.

## Query notes

`STREAMABLE` offer types and `kinds` are inlined into SQL as literals rather
than bound: SQL has no way to bind a list, and both come from module constants
rather than user input. Everything a user supplies — genres, languages,
thresholds, country codes — is bound. `limit` passes through `int()`.
`--countries` is bound inside the query as an `EXISTS` clause, so `LIMIT`
applies after the country filter and `--limit` returns the top N titles in
those countries.

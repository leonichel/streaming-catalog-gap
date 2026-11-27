# Data sources

Three sources, all free for non-commercial use, none requiring payment.

## TMDB — metadata and availability

[themoviedb.org](https://www.themoviedb.org/settings/api). Free API key, no
cost per call, roughly 50 requests/second tolerated. This project defaults to
25 req/s.

Commercial use requires a paid licence. Monetising an app built on it, running
ads against it, training a model on the data, or sublicensing it all cross that
line. This tool is a personal catalogue, which does not.

The endpoint that makes the whole thing cheap:

```
GET /3/movie/{id}?append_to_response=watch/providers
```

It returns metadata **and** availability for roughly 130 countries in one
response; this catalogue has seen 139 distinct ones.
Collection is therefore one request per film, not one per film × country.

## JustWatch — the availability underneath

TMDB does not gather availability itself; it licenses it from
[JustWatch](https://www.justwatch.com/). There is no free JustWatch API —
direct partner access runs into the thousands of dollars and is limited to
large clients. Reaching it through TMDB is both the cheapest and the only
licence-clean route.

Attribution to JustWatch is mandatory under TMDB's terms when displaying this
data publicly.

## IMDb — ratings

[datasets.imdbws.com](https://datasets.imdbws.com/), refreshed daily:

- `title.ratings.tsv.gz` (~9 MB) — rating and vote count
- `title.basics.tsv.gz` (~231 MB) — type, titles, year, runtime, genres
- `title.episode.tsv.gz` (~55 MB) — which show and season an episode belongs to

Licensed for personal and non-commercial use. Loading them locally replaces
hundreds of thousands of API calls: every year, rating, vote and genre filter
becomes a local SQL query.

### Why candidates are selected from IMDb, not TMDB

TMDB's `/discover` can filter on its own vote counts, which would be one
request per twenty films instead of one per film. It is rejected anyway,
because TMDB vote counts and IMDb vote counts disagree. A film with 2,000 IMDb
votes may sit below any given TMDB threshold, and would be dropped silently.
Selecting from the IMDb dumps means the filter you specify is the filter that
runs.

The cost is one extra request per film, once ever, to map the IMDb id to a TMDB
id via `/3/find/{imdb_id}`. Weekly refreshes reuse the stored mapping.

## The change feed does not help

TMDB publishes `/movie/changes` and `/tv/changes` — every title modified in the
last 24 hours, around 13,000 films and 3,500 shows a day. Refreshing only the
intersection with our catalogue would be roughly five times cheaper than
re-checking everything.

It was measured and rejected. Sampling 25 changed films and reading
`/movie/{id}/changes` returned keys for `status`, `images`, `cast`,
`character_names`, `release_dates`, `title`, `translations` and `videos` —
nothing about providers or availability.

That matches the architecture: availability is not a field on the TMDB record,
it is a separate feed licensed from JustWatch. A refresh driven by the change
feed would systematically miss the only thing this project tracks.

(One day, 25 films. Absence in a sample is not proof, but combined with the
architectural reason it is enough not to build on.)

Release-date filters have the same problem from the other side. `/discover`
supports `primary_release_date.gte`, but a film released yesterday has no votes
and fails any sane threshold. What makes a title become eligible is vote
accumulation over months, which is why discovery runs off the IMDb dumps.

## How accurate is it

Approximate, in ways worth knowing:

- **Coverage.** Availability is what JustWatch tracks. Smaller regional
  services may be missing entirely, so "unavailable in BR" can mean "not on a
  service JustWatch watches".
- **Lag.** Catalogue changes take days to propagate. A film that just left
  Netflix may still be listed.
- **No audio or subtitle data.** TMDB does not expose dub or subtitle tracks.
  Whether a film has Portuguese subtitles is still a manual check.
- **Regional licensing inside one service.** Netflix US and Netflix BR are
  different catalogues, which this handles — but a VPN exit does not always
  grant access, as services detect and block them.

The `flag` command exists for exactly these cases. See the README.

## What this costs

| | |
|---|---|
| TMDB API, non-commercial | free |
| TMDB API, commercial | licensed, contact their sales |
| IMDb datasets, non-commercial | free |
| JustWatch direct partner access | thousands of dollars, large clients only |

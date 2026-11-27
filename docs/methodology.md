# Choosing the cutoffs

The defaults in `filters.json` are not guesses. This is the analysis behind
them, run against the full TMDB export and IMDb dumps in November 2026.

## Can you just collect everything?

Yes, and it is not hard — it is merely long and almost entirely worthless.

The TMDB daily export (public, no key required) listed **1,278,975 films**. At
25 req/s that is about 14 hours and a few GB. Nothing about it is technically
difficult.

The problem is what is inside. Filtering to non-adult feature films released
from 2000 onwards that have **any** IMDb rating at all leaves **216,876**.
Applying quality cutoffs:

| votes ≥ | rating ≥6.0 | ≥6.5 | ≥7.0 | ≥7.5 |
|---|---|---|---|---|
| 500 | 26,964 | 18,849 | 10,846 | 4,672 |
| **1,000** | **20,252** | 14,465 | 8,470 | 3,641 |
| 2,000 | 14,564 | 10,508 | 6,334 | 2,746 |
| 5,000 | 8,985 | 6,521 | 4,036 | 1,822 |
| 25,000 | 4,073 | 3,005 | 1,907 | 913 |

1.28 million down to roughly 20,000. Those 20,000 take about 27 minutes to
collect. The remaining 1.26 million cost 14 hours and consist overwhelmingly of
films with no rating, no distribution anywhere, and no way to judge them.

## Vote counts are a percentile selector

Among rated post-2000 films:

| percentile | votes |
|---|---|
| 50% | 70 |
| 75% | 380 |
| 85% | 1,046 |
| 90% | 2,135 |
| 95% | 6,982 |
| 99% | 94,071 |

Median 70 votes against a mean of 4,354 — the gap is the long tail. **Half of
all post-2000 films have fewer than 70 IMDb votes.** A 1,000-vote cutoff is the
85th percentile; 5,000 is roughly the 94th.

## Why vote count matters more than rating

Rating distribution, all films versus only those with 2,000+ votes:

```
rating      all films              2,000+ votes
4.0-4.5     10,045  ██                  697  █
5.0-5.5     18,780  █████             2,007  ███
6.0-6.5     29,854  ████████          4,056  ███████
6.5-7.0     30,211  ████████          4,174  ███████
7.0-7.5     27,840  ███████           3,588  ██████
7.5-8.0     19,588  █████             1,881  ███
8.0-8.5     13,361  ███                 706  █
8.5-9.0      7,894  ██                  134
9.0-9.5      3,770  █                    21
```

Look at the top rows. There are **7,894 films rated 8.5–9.0**, but only **134**
have more than 2,000 votes. Roughly 98% of very high ratings are high *because*
almost nobody voted — a handful of enthusiasts, a festival audience, a
director's friends.

So the vote filter does most of the quality work on its own: it removes the
noise. The rating filter, applied afterwards, only separates films that were
genuinely watched.

## The asymmetry that sets the default

Tightening a filter is a local SQL query over data already collected.
Loosening it requires collecting again.

That argues for collecting generously once. Hence the defaults: **rating ≥ 6.0,
votes ≥ 1,000** — 20,252 films, about 27 minutes for the first collection and
14 minutes per weekly refresh. Narrow it at report time as often as you like:

```bash
streaming-catalog-gap report --min-rating 7.5 --min-votes 10000
```

## Genres are not filtered during collection

At 20,000 films the whole collection takes under half an hour, so restricting
genres up front buys very little and costs flexibility. Collect every genre
once, filter at report time, and change your mind as often as you want without
re-collecting.

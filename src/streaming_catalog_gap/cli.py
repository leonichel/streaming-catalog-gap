"""Command line interface."""
import argparse
import pathlib
import sys

from . import collect, config, db, episodes, imdb, migrate, report
from .tmdb import Tmdb


def log(message):
    print(message, file=sys.stderr, flush=True)


def build_parser(cfg):
    parser = argparse.ArgumentParser(
        prog="streaming-catalog-gap",
        description="Find highly-rated films and shows absent from your country's "
                    "streaming catalogues, and where they are available instead.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # Options shared by commands that select films.
    filters = argparse.ArgumentParser(add_help=False)
    filters.add_argument("--home", default=cfg["home_country"],
                         help="ISO country code you stream from (default: %(default)s)")
    filters.add_argument("--from-year", type=int, default=cfg["from_year"])
    filters.add_argument("--min-rating", type=float, default=cfg["min_rating"])
    filters.add_argument("--min-votes", type=int, default=cfg["min_votes"])
    filters.add_argument("--genres", nargs="*", default=cfg["genres"] or None,
                         help="IMDb genre names, e.g. Horror Sci-Fi Thriller")
    filters.add_argument("--all-genres", action="store_true",
                         default=cfg.get("all_genres", False),
                         help="require every listed genre instead of any one: "
                              "--genres Comedy Romance --all-genres gives "
                              "rom-coms, not comedies plus romances")
    filters.add_argument("--original-language", nargs="*", default=None,
                         metavar="CODE",
                         help="ISO codes of the original language, e.g. en fr ko. "
                              "Report-time only: the IMDb dumps carry no language.")
    filters.add_argument("--media", choices=["all", "film", "tv"],
                         default=cfg.get("media", "all"),
                         help="films, series and miniseries, or both "
                              "(default: %(default)s). Episodes are never collected.")

    # Options shared by commands that hit the API.
    api = argparse.ArgumentParser(add_help=False)
    api.add_argument("--workers", type=int, default=12)
    api.add_argument("--rate", type=float, default=25.0,
                     help="requests per second (TMDB tolerates roughly 50)")
    api.add_argument("--language", default="pt-BR",
                     help="language for localised titles (default: %(default)s)")

    sub.add_parser("sync", help="download and load the IMDb dumps (no API key needed)") \
       .add_argument("--force", action="store_true", help="re-download even if cached")
    eps = sub.add_parser("episodes",
                         help="load per-episode IMDb ratings for collected shows")
    eps.add_argument("--force", action="store_true")

    seasons = sub.add_parser("seasons",
                             help="season-by-season ratings for one show")
    seasons.add_argument("title", help="show title, or an IMDb id (tt...)")

    sub.add_parser("preview", parents=[filters],
                   help="how many films a filter selects, without collecting")
    sub.add_parser("resolve", parents=[filters, api], help="map IMDb ids to TMDB ids")
    sub.add_parser("collect", parents=[api], help="fetch details and availability")

    refresh = sub.add_parser("refresh", parents=[api], help="re-check and log changes")
    refresh.add_argument("--stale-days", type=int, default=cfg["stale_days"])

    setup = sub.add_parser("setup", parents=[filters, api],
                           help="sync + resolve + collect + report, from scratch")
    setup.add_argument("--force", action="store_true")

    weekly = sub.add_parser("weekly", parents=[filters, api],
                            help="refresh + report + changelog")
    weekly.add_argument("--stale-days", type=int, default=cfg["stale_days"])
    weekly.add_argument("--days", type=int, default=7)
    weekly.add_argument("--out")

    rep = sub.add_parser("report", parents=[filters], help="rebuild the CSV locally")
    rep.add_argument("--countries", nargs="*",
                     help="only films available in these countries, e.g. US GB")
    rep.add_argument("--limit", type=int)
    rep.add_argument("--out")

    chg = sub.add_parser("changes", help="what entered or left catalogues")
    chg.add_argument("--days", type=int, default=7)
    chg.add_argument("--home", default=cfg["home_country"])

    flag = sub.add_parser("flag", help="record a divergence you confirmed by hand")
    flag.add_argument("--tmdb-id", type=int, required=True)
    flag.add_argument("--media-type", choices=["movie", "tv"], required=True,
                      help="which TMDB namespace the id belongs to: "
                           "film 1396 and show 1396 are different titles")
    flag.add_argument("--country", required=True)
    flag.add_argument("--provider", default="*", help="'*' flags the whole country")
    flag.add_argument("--note", default="")

    sub.add_parser("status", help="database counts")
    return parser


def main(argv=None):
    cfg = config.load()
    args = build_parser(cfg).parse_args(argv)
    conn = db.connect(config.DB_PATH)
    if migrate.needed(conn):
        log("== bringing the database up to the canonical schema")
        migrate.run(conn, log=log)
        migrate.backfill_timestamps(conn, log=log)
    db.ensure_indexes(conn)
    command = args.command
    kinds = _kinds(getattr(args, "media", "all"))

    if command == "episodes":
        total = episodes.sync(conn, config.DATA_DIR, log=log, force=args.force,
                              max_age_days=cfg["stale_days"])
        print(f"{total:,} rated episodes stored")
        return

    if command == "seasons":
        _seasons(conn, args.title)
        return

    if command == "status":
        for key, value in db.counts(conn).items():
            print(f"{key:>20}: {value:,}")
        return

    if command == "flag":
        conn.execute(
            "INSERT OR REPLACE INTO override "
            "(media_type, tmdb_id, country, provider_name, note) VALUES (?,?,?,?,?)",
            (args.media_type, args.tmdb_id, args.country.upper(),
             args.provider, args.note),
        )
        conn.commit()
        print(f"flagged: {args.tmdb_id} in {args.country.upper()} / {args.provider} "
              f"no longer counts as available.")
        return

    if command in ("sync", "setup", "weekly"):
        log("== syncing IMDb dumps")
        # On the weekly run, re-download dumps older than the staleness window
        # so films that just crossed the vote threshold can be discovered.
        total = imdb.sync(conn, config.DATA_DIR, log=log,
                          force=getattr(args, "force", False),
                          max_age_days=args.stale_days if command == "weekly" else None)
        log(f"   {total:,} rated films, series and miniseries stored locally")
        if command == "sync":
            return

    if command == "preview":
        n = imdb.preview(conn, args.from_year, args.min_rating, args.min_votes,
                         args.genres, kinds=kinds, all_genres=args.all_genres)
        if args.original_language:
            print("note: --original-language is ignored by preview; the IMDb "
                  "dumps have no language field. It applies to report.",
                  file=sys.stderr)
        print(f"{n:,} titles match (year >= {args.from_year}, "
              f"rating >= {args.min_rating}, votes >= {args.min_votes}, "
              f"genres = {args.genres or 'any'}"
              f"{' (all required)' if args.all_genres and args.genres else ''}, "
              f"media = {args.media})")
        print(f"estimated first collection: ~{n * 2 / 25 / 60:.0f} min, "
              f"weekly refresh: ~{n / 25 / 60:.0f} min")
        return

    api = None
    if command in ("resolve", "collect", "refresh", "setup", "weekly"):
        api = Tmdb(rate=args.rate, language=args.language)

    if command in ("resolve", "setup", "weekly"):
        log("== resolving newly eligible films")
        pending_ids = imdb.candidates(conn, args.from_year, args.min_rating,
                                      args.min_votes, args.genres, kinds=kinds,
                                      all_genres=args.all_genres)
        collect.resolve(conn, api, pending_ids, workers=args.workers, log=log)

    if command in ("collect", "setup", "weekly"):
        log("== collecting films not seen before")
        collect.fetch(conn, api, collect.pending(conn), workers=args.workers, log=log)

    if command in ("refresh", "weekly"):
        log(f"== refreshing films unchecked for {args.stale_days} days")
        collect.fetch(conn, api, collect.stale(conn, args.stale_days),
                      workers=args.workers, diff=True, log=log)
        if command == "refresh":
            return

    if command in ("report", "setup", "weekly"):
        rows = report.build(
            conn, home=args.home, from_year=args.from_year,
            min_rating=args.min_rating, min_votes=args.min_votes,
            genres=args.genres, countries=getattr(args, "countries", None),
            kinds=kinds, all_genres=args.all_genres,
            languages=args.original_language,
            limit=getattr(args, "limit", None),
        )
        explicit_out = getattr(args, "out", None)
        limited = getattr(args, "limit", None)
        if limited and not explicit_out:
            # --limit is for peeking. Writing a truncated file over the full
            # report would silently destroy it, so print and write nothing.
            print(f"\n{len(rows):,} titles shown (--limit {limited}); "
                  f"no CSV written. Pass --out to save a limited run.\n")
        else:
            out = pathlib.Path(explicit_out or
                               config.OUT_DIR / f"unavailable_in_{args.home}.csv")
            report.write_csv(rows, out)
            print(f"\n{len(rows):,} titles unavailable in {args.home} -> {out}\n")
        if rows:
            _summarise(rows)

    if command in ("changes", "weekly"):
        rows = report.changes(conn, days=args.days, home=args.home)
        print(f"\n== changes in the last {args.days} days: {len(rows):,}")
        for row in rows[:60]:
            mark = "<<<" if row["country"] == args.home else "   "
            print(f"  {mark} {row['change']:<8} {row['country']:<3} "
                  f"{(row['provider_name'] or '')[:22]:<24} "
                  f"{row['title'][:38]} ({row['year']})")
        if len(rows) > 60:
            print(f"  ... and {len(rows) - 60:,} more")
        if any(r["country"] == args.home for r in rows):
            print(f"\n  <<< = changed in {args.home}; 'added' means it leaves your list.")


def _seasons(conn, needle):
    """Print the per-season rating curve, which is the point of the whole table."""
    if needle.startswith("tt"):
        row = conn.execute(
            """SELECT t.imdb_id, t.primary_title, t.year FROM imdb_title t
                 JOIN id_map k ON k.imdb_id = t.imdb_id
                WHERE k.media_type = 'tv' AND t.imdb_id = ?""",
            (needle,)).fetchone()
    else:
        # Exact title first, then a contains-match, so "Office" finds
        # "The Office" without "The Office" matching something longer.
        row = conn.execute(
            """SELECT t.imdb_id, t.primary_title, t.year FROM imdb_title t
                 JOIN id_map k ON k.imdb_id = t.imdb_id
                WHERE k.media_type = 'tv' AND t.primary_title LIKE ?
                ORDER BY t.votes DESC LIMIT 1""", (needle,)).fetchone()
        if not row:
            matches = conn.execute(
                """SELECT t.imdb_id, t.primary_title, t.year, t.votes
                     FROM imdb_title t JOIN id_map k ON k.imdb_id = t.imdb_id
                    WHERE k.media_type = 'tv' AND t.primary_title LIKE ?
                    ORDER BY t.votes DESC LIMIT 6""", (f"%{needle}%",)).fetchall()
            if len(matches) > 1:
                print(f"several shows match {needle!r}:")
                for m in matches:
                    print(f"  {m['primary_title']} ({m['year']})  {m['imdb_id']}")
                return
            row = matches[0] if matches else None
    if not row:
        print(f"no collected show matches {needle!r}. "
              f"Films have no seasons; try 'report' instead.")
        return

    stats = episodes.season_stats(conn, row["imdb_id"])
    if not stats:
        print(f"{row['primary_title']}: no rated episodes stored. "
              f"Run 'episodes' first.")
        return

    summary = episodes.summary(conn, row["imdb_id"])
    print(f"\n{row['primary_title']} ({row['year']})  ·  {summary['seasons']} seasons, "
          f"{summary['episodes']} rated episodes  ·  average {summary['ep_avg']}\n")
    print(f"{'season':>6} {'eps':>4} {'avg':>5} {'worst':>6} {'best':>5}   curve")
    for stat in stats:
        # 5.0-9.5 spans the range real episode averages occupy.
        filled = max(0, min(30, round((stat["avg_rating"] - 5.0) / 4.5 * 30)))
        print(f"{stat['season']:>6} {stat['episodes']:>4} {stat['avg_rating']:>5} "
              f"{stat['worst']:>6} {stat['best']:>5}   {'█' * filled}")
    arrow = "↑" if summary["drift"] > 0.2 else ("↓" if summary["drift"] < -0.2 else "→")
    print(f"\n  best season: {summary['best_season']} ({summary['best_season_avg']})"
          f"   ·   {summary['first_season_avg']} {arrow} {summary['last_season_avg']}"
          f" over its run ({summary['drift']:+})")
    if summary["climb"] >= 0.4:
        print(f"  slow burn: climbs {summary['climb']:+} from season 1 to its peak "
              f"— judging it on season 1 undersells it")


def _kinds(media):
    """Map the --media choice onto IMDb titleType values."""
    if media == "film":
        return ("movie",)
    if media == "tv":
        return imdb.TV_KINDS
    return imdb.KINDS


def _summarise(rows):
    print("by media:")
    for kind, count in report.tally(rows, "kind"):
        print(f"  {kind:<16} {count:>6,}")
    print("\nby genre:")
    for genre, count in report.tally(rows, "genres", split=",")[:12]:
        print(f"  {genre:<16} {count:>6,}")
    print("\nby country:")
    for country, count in report.country_tally(rows)[:12]:
        print(f"  {country:<16} {count:>6,}")
    print("\nby service:")
    for service, count in report.tally(rows, "top_services", split=", ")[:12]:
        print(f"  {service:<16} {count:>6,}")
    print(f"\ntop 20 by IMDb vote count:")
    for row in rows[:20]:
        print(f"  {row['imdb_rating']:>4}  {str(row['year']):<5} "
              f"{row['title'][:38]:<40}{row['top_services'][:30]:<32} "
              f"({row['country_count']} "
              f"{'country' if row['country_count'] == 1 else 'countries'})")

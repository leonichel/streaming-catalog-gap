"""Minimal TMDB v3 client: standard library only, rate limited, with retries."""
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.themoviedb.org/3"


class RateLimiter:
    """Token bucket shared across worker threads."""

    def __init__(self, rate):
        self.rate = rate
        self.tokens = rate
        self.updated = time.monotonic()
        self.lock = threading.Lock()

    def acquire(self):
        while True:
            with self.lock:
                now = time.monotonic()
                self.tokens = min(self.rate, self.tokens + (now - self.updated) * self.rate)
                self.updated = now
                if self.tokens >= 1:
                    self.tokens -= 1
                    return
                wait = (1 - self.tokens) / self.rate
            time.sleep(wait)


class Tmdb:
    def __init__(self, key=None, rate=25.0, timeout=30, language="pt-BR"):
        key = (key or os.environ.get("TMDB_API_KEY") or "").strip()
        if not key:
            raise SystemExit(
                "Missing credentials: put TMDB_API_KEY=... in .env "
                "(cp .env.example .env) or export it.\n"
                "Get one at https://www.themoviedb.org/settings/api "
                "(both the v3 API key and the v4 read access token work)."
            )
        self.key = key
        # The v4 token is a long JWT; the v3 key is 32 hex characters.
        self.bearer = len(key) > 60
        self.rl = RateLimiter(rate)
        self.timeout = timeout
        self.language = language

    def get(self, path, **params):
        params.setdefault("language", self.language)
        headers = {"Accept": "application/json", "User-Agent": "streaming-catalog-gap/1.0"}
        if self.bearer:
            headers["Authorization"] = f"Bearer {self.key}"
        else:
            params["api_key"] = self.key
        url = f"{API}{path}?{urllib.parse.urlencode(params)}"

        backoff = 1.0
        last = None
        for _ in range(6):
            self.rl.acquire()
            request = urllib.request.Request(url, headers=headers)
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    return json.loads(response.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                last = exc
                if exc.code == 429:
                    time.sleep(float(exc.headers.get("Retry-After") or 2))
                    continue
                if exc.code == 404:
                    return None
                if exc.code == 401:
                    raise SystemExit("TMDB rejected the key (401). Check TMDB_API_KEY.")
                if exc.code in (500, 502, 503, 504):
                    time.sleep(backoff)
                    backoff *= 2
                    continue
                raise
            except (urllib.error.URLError, TimeoutError, ConnectionError,
                    json.JSONDecodeError) as exc:
                last = exc
                time.sleep(backoff)
                backoff *= 2
        raise RuntimeError(f"gave up on {path} after 6 attempts: {last}")

    def find_by_imdb(self, imdb_id):
        """Resolve an IMDb id to (media_type, tmdb_id), or None if unmatched.

        TMDB returns films and shows in separate buckets, and numbers them in
        separate sequences, so the media type has to travel with the id.
        """
        data = self.get(f"/find/{imdb_id}", external_source="imdb_id") or {}
        for media_type, bucket in (("movie", "movie_results"), ("tv", "tv_results")):
            results = data.get(bucket) or []
            if results:
                return media_type, results[0]["id"]
        return None

    def title(self, media_type, tmdb_id):
        """Details plus availability in every country, in a single request."""
        return self.get(f"/{media_type}/{tmdb_id}", append_to_response="watch/providers")

    def movie(self, tmdb_id):
        return self.title("movie", tmdb_id)

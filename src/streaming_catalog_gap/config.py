"""Filter defaults, read from filters.json and overridable per command."""
import json
import os
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2]
DATA_DIR = ROOT / "data"
OUT_DIR = ROOT / "out"
DB_PATH = DATA_DIR / "streaming-catalog-gap.db"
FILTERS = ROOT / "filters.json"

DEFAULTS = {
    "home_country": "BR",
    "from_year": 2000,
    "min_rating": 6.0,
    "min_votes": 1000,
    "genres": [],
    "stale_days": 7,
}


def load_env():
    """Read .env into the environment so the key never has to be exported.

    Values already set in the environment win, and the file is gitignored.
    """
    env_file = ROOT / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def load():
    load_env()
    values = dict(DEFAULTS)
    if FILTERS.exists():
        values.update(json.loads(FILTERS.read_text(encoding="utf-8")))
    DATA_DIR.mkdir(exist_ok=True)
    OUT_DIR.mkdir(exist_ok=True)
    return values

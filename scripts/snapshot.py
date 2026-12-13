#!/usr/bin/env python3
"""Save a snapshot of every feed to the news archive (run by GitHub Actions every 30 minutes).

    DATABASE_URL=postgres://... python scripts/snapshot.py

Fetches all feeds, groups stories by event exactly as the site does, and saves
them with services/archive.py. Safe to run twice: articles are matched by their
link. Prints one JSON line; exits non-zero if the feeds came back empty, so a
broken run shows up as a failed job instead of an empty archive.
"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("GDELT_ENABLED", "0")      # the archive keeps what the site shows: RSS only

from services import archive, news  # noqa: E402

SNAPSHOT_LIMIT = 5000                             # every story group, not just the 600 the browser gets


def main():
    if not archive.enabled():
        print("DATABASE_URL is not set", file=sys.stderr)
        return 2
    stories = news._finalize(news.fetch_all_feeds(), interleave=False, limit=SNAPSHOT_LIMIT)
    if not stories:
        print(json.dumps({"error": "no stories from the feeds"}), file=sys.stderr)
        return 1
    with archive.connect(timeout=10) as conn:
        result = archive.snapshot(conn, stories)
    print(json.dumps({"ok": True, **result}))
    return 0


if __name__ == "__main__":
    sys.exit(main())

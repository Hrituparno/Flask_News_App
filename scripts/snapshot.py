#!/usr/bin/env python3
"""Save a snapshot of every feed to the news archive (GitHub Actions, every 30 minutes).

    DATABASE_URL=... python scripts/snapshot.py --via https://flask-news-app.vercel.app
    DATABASE_URL=... python scripts/snapshot.py              # run here instead

With --via, the snapshot runs on the site (POST /api/archive/snapshot, signed
with a key derived from DATABASE_URL), because some publishers block GitHub's
servers (The Guardian and The Indian Express answer them with 403). If the site
can't do it, the snapshot runs here, with whatever feeds answer.

Prints one JSON line; exits non-zero if nothing was saved.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("GDELT_ENABLED", "0")      # the archive keeps what the site shows: RSS only

from services import archive  # noqa: E402


def via_site(base):
    ts = int(time.time())
    req = urllib.request.Request(base.rstrip("/") + "/api/archive/snapshot", data=b"", method="POST", headers={
        "X-Snapshot-Time": str(ts), "X-Snapshot-Signature": archive.sign(ts), "User-Agent": "NewsFlashX-snapshot/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        return {"ok": False, "error": f"HTTP {e.code}"}
    except Exception as e:   # noqa: BLE001 - any failure means: run it here instead
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


def main(argv):
    if not archive.enabled():
        print("DATABASE_URL is not set", file=sys.stderr)
        return 2
    if "--via" in argv:
        result = via_site(argv[argv.index("--via") + 1])
        if result.get("ok"):
            print(json.dumps({**result, "ran_on": "site"}))
            return 0
        print(json.dumps({"site_failed": result.get("error"), "fallback": "running here"}), file=sys.stderr)
    result = archive.run_snapshot()
    print(json.dumps({**result, "ran_on": "github"}))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))

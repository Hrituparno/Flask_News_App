"""Shared HTTP session with conservative timeouts.

One pooled `requests.Session` is reused across invocations on a warm Vercel
instance, which saves the TLS handshake on repeat calls to the same host.
Every call site passes an explicit timeout so no request can exceed the
8-second budget we hold ourselves to.
"""
import time

import requests
from requests.adapters import HTTPAdapter

USER_AGENT = "Mozilla/5.0 (compatible; NewsFlashX/3.0; +https://github.com/Hrituparno/Flask_News_App)"

session = requests.Session()
_adapter = HTTPAdapter(pool_connections=32, pool_maxsize=32, max_retries=0)
session.mount("https://", _adapter)
session.mount("http://", _adapter)
session.headers.update({"User-Agent": USER_AGENT})

REQUEST_BUDGET = 8.0  # seconds, end to end, for any request we serve


class Deadline:
    """Tracks how much of a request's time budget is left."""

    def __init__(self, seconds=REQUEST_BUDGET - 0.5):
        self.end = time.monotonic() + seconds

    def left(self):
        return max(0.0, self.end - time.monotonic())

    def timeout(self, cap):
        """A timeout no longer than `cap` and never past the deadline."""
        return max(0.5, min(cap, self.left()))

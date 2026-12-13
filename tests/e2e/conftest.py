"""Browser tests: the real app in a local server, sample feeds, a stand-in model.

Run with:  E2E=1 pytest tests/e2e
Needs:     pip install playwright && playwright install chromium
Optional:  AXE_PATH=path/to/axe.min.js (accessibility checks; skipped without it)
           BOOTSTRAP_DIR=path/to/bootstrap/dist (offline runs; CI uses the CDN)
"""
import os
import threading
import time

import pytest

if os.environ.get("E2E") != "1":
    collect_ignore_glob = ["test_*.py"]          # the normal test run stays fast and offline
else:
    pytest.importorskip("playwright.sync_api")

HERE = os.path.dirname(__file__)

STORIES = {
    "Mint": [("RBI raises repo rate to 6% in surprise move",
              "The Reserve Bank of India tightened policy to tame inflation. Economists expect two more hikes next year."),
             ("Banks' gross NPA ratio falls to 2.5%, RBI report shows",
              "The capital adequacy ratio of scheduled banks stayed well above the Basel III minimum, the RBI said.")],
    "The Economic Times": [("Tech major announces 2,000 redundancies",
                            "Staff were told on Monday. The layoffs follow weak sales in Europe.")],
    "BBC News": [("Bus plunges into gorge in Himachal, killing 11 pilgrims",
                  "The bus carrying 40 people fell near Shimla, police said."),
                 ("Serbia blast kills 11 and injures more than 1,700", "A factory explosion near Belgrade.")],
    "The Hindu": [("Himachal bus accident: 14 pilgrims killed near Shimla",
                   "The bus carrying 40 pilgrims fell into a gorge; 25 people were injured."),
                  ("Tiger dies at Vandalur zoo in Chennai", "The Vandalur zoo tiger was 14 years old.")],
    # Only Indian outlets carry this one: a blindspot (and The Hindu had it an hour earlier)
    "Times of India": [("Vandalur zoo tiger dies of old age", "A tiger at Vandalur zoo near Chennai died.")],
    "Al Jazeera": [("Eleven dead and 1,770 injured after Serbian factory blast",
                    "At least 1,300 were injured, officials said.")],
}
ARTICLE_TEXT = " ".join([
    "A bus carrying 40 pilgrims plunged into a gorge near Shimla on Saturday night, police said.",
    "Rescue teams worked through the night to reach the wreckage at the bottom of the drop.",
    "District officials said 11 people were confirmed dead and 23 injured, several of them critically.",
    "The pilgrims were returning from a temple in Kullu when the driver lost control on a bend.",
    "Police have opened an investigation and said the bus's permit and brakes would be examined.",
    "Local residents said the stretch of road has no crash barrier despite repeated complaints.",
] * 3)


def _feed(source):
    from email.utils import formatdate
    now = time.time()
    items = "".join(
        f"<item><title>{t}</title><description>{d}</description>"
        f"<link>https://{abs(hash((source, t)))}.example/story</link>"
        f"<pubDate>{formatdate(now - 3600 * (i + 1), usegmt=True)}</pubDate></item>"
        for i, (t, d) in enumerate(STORIES.get(source, [])))
    return f'<rss version="2.0"><channel><title>{source}</title>{items}</channel></rss>'.encode()


@pytest.fixture(scope="session")
def base_url():
    from werkzeug.serving import make_server

    import app as app_module
    from services import features, news

    def fake_fetch(url, source):
        items = news.parse_feed(_feed(source), source)
        with news._lock:
            news._cache[url] = (time.time(), items)
        return items
    news._fetch = fake_fetch
    news.GDELT_ENABLED = False
    features.fetch_full_text = lambda url, deadline=None, **k: ARTICLE_TEXT
    server = make_server("127.0.0.1", 0, app_module.app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture(scope="session")
def browser():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


FAKE_MODEL = open(os.path.join(HERE, "fake_transformers.js")).read()
BOOTSTRAP_DIR = os.environ.get("BOOTSTRAP_DIR")


def _route_cdn(route):
    url = route.request.url
    if "@huggingface/transformers" in url:
        return route.fulfill(body=FAKE_MODEL, content_type="application/javascript",
                             headers={"Access-Control-Allow-Origin": "*"})
    if BOOTSTRAP_DIR and "bootstrap" in url:
        name = "js/bootstrap.bundle.min.js" if url.endswith(".js") else "css/bootstrap.min.css"
        return route.fulfill(path=os.path.join(BOOTSTRAP_DIR, name))
    return route.continue_()


class Page:
    """A fresh browser context per test: a page plus the errors it logged."""

    def __init__(self, browser, base_url, width=1280, height=850, theme="light", bypass_csp=False, js=True):
        # Every page also records Content Security Policy violations: none are
        # allowed (the policy is report-only in production until this stays clean).
        # axe needs bypass_csp: it injects an inline script and fetches stylesheets.
        self.ctx = browser.new_context(viewport={"width": width, "height": height}, service_workers="block",
                                       bypass_csp=bypass_csp, reduced_motion="reduce" if bypass_csp else "no-preference",
                                       java_script_enabled=js)
        self.ctx.grant_permissions(["clipboard-read", "clipboard-write"], origin=base_url)
        self.check_csp = not bypass_csp and js
        self.page = self.ctx.new_page()
        self.errors = []
        self.page.route("**/cdn.jsdelivr.net/**", _route_cdn)
        self.page.route("**/fonts.googleapis.com/**", lambda r: r.abort())
        self.page.route("**/api/image**", lambda r: r.fulfill(json={"image": None}))
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.add_init_script(f"localStorage.setItem('theme', '{theme}')")
        self.page.add_init_script("window.__csp = []; document.addEventListener('securitypolicyviolation', "
                                  "e => window.__csp.push(`${e.violatedDirective} ${e.blockedURI} ${e.sourceFile}:${e.lineNumber}`))")
        self.base = base_url

    def go(self, path="/?category=india", wait=".news-card"):
        self.page.goto(self.base + path)
        self.page.wait_for_selector(wait)
        return self.page

    def close_dialogs(self):
        self.page.keyboard.press("Escape")
        self.page.wait_for_function("!document.querySelector('.modal.show') && !document.querySelector('.modal-backdrop')")


@pytest.fixture
def make_page(browser, base_url):
    pages = []

    def make(**kw):
        p = Page(browser, base_url, **kw)
        pages.append(p)
        return p
    yield make
    for p in pages:
        csp = p.page.evaluate("window.__csp || []") if p.check_csp and not p.page.is_closed() else []
        # Playwright's own wait_for_function polls via eval (no source file); the app never uses eval.
        csp = [v for v in csp if not v.startswith("script-src eval :")]
        p.ctx.close()
        assert not p.errors, f"page errors: {p.errors}"
        assert not csp, f"Content Security Policy violations: {csp}"

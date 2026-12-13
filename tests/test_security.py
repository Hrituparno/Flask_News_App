"""Security headers, the CSP report endpoint and the GDELT switch."""
import base64
import hashlib
import re

import pytest

import app as app_module
from services import news


@pytest.fixture
def client():
    app_module.app.config["TESTING"] = True
    app_module._hits.clear()
    return app_module.app.test_client()


def test_html_gets_csp_and_hardening_headers(client):
    resp = client.get("/bookmarks")
    csp = resp.headers.get("Content-Security-Policy-Report-Only") or resp.headers.get("Content-Security-Policy")
    assert csp and "object-src 'none'" in csp and "frame-ancestors 'none'" in csp
    assert "'wasm-unsafe-eval'" in csp and "huggingface.co" in csp       # the on-device model can load
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert resp.headers["X-Frame-Options"] == "DENY"
    assert "strict-origin" in resp.headers["Referrer-Policy"]


def test_every_inline_script_is_allowed_by_hash(client):
    """An inline script whose hash isn't in the policy would be blocked once enforced."""
    resp = client.get("/bookmarks")
    csp = resp.headers.get("Content-Security-Policy-Report-Only") or resp.headers["Content-Security-Policy"]
    html = resp.get_data(as_text=True)
    inline = [body for attrs, body in re.findall(r"<script([^>]*)>(.*?)</script>", html, flags=re.S)
              if "src=" not in attrs and "application/json" not in attrs]
    assert inline, "expected the dark-mode boot scripts"
    for body in inline:
        digest = base64.b64encode(hashlib.sha256(body.encode()).digest()).decode()
        assert f"'sha256-{digest}'" in csp, f"inline script not allowed by CSP: {body[:60]!r}"


def test_json_gets_nosniff_but_no_csp(client):
    resp = client.get("/api/status")
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert "Content-Security-Policy" not in resp.headers and "Content-Security-Policy-Report-Only" not in resp.headers


def test_enforce_mode(monkeypatch, client):
    monkeypatch.setattr(app_module, "CSP_HEADER", "Content-Security-Policy")
    assert "Content-Security-Policy" in client.get("/bookmarks").headers


def test_csp_report_endpoint_logs_and_returns_204(client, caplog):
    body = {"csp-report": {"violated-directive": "script-src", "blocked-uri": "https://evil.example/x.js",
                           "document-uri": "https://flask-news-app.vercel.app/"}}
    with caplog.at_level("WARNING"):
        resp = client.post("/api/csp-report", json=body)
    assert resp.status_code == 204
    assert "evil.example" in caplog.text
    assert client.post("/api/csp-report", data="not json").status_code == 204


def test_gdelt_switched_off_is_never_called(monkeypatch):
    calls = []
    monkeypatch.setattr(news, "GDELT_ENABLED", False)
    monkeypatch.setattr(news.gdelt, "search", lambda kw, timeout=12.0: calls.append(kw) or [])
    monkeypatch.setattr(news, "fetch_many", lambda feeds, budget=None: [])
    _, world = news.search_with_meta("anything")
    assert not calls and world == "off"


def test_link_preview_tags_use_https_absolute_urls(client):
    html = client.get("/?category=india", headers={"X-Forwarded-Proto": "https", "X-Forwarded-Host": "news.example"}).get_data(as_text=True)
    assert 'property="og:image" content="https://news.example/static/img/og-image.png?v=' in html
    assert 'name="twitter:card" content="summary_large_image"' in html
    assert 'property="og:url" content="https://news.example/?category=india"' in html


def test_manifest_makes_the_app_installable(client):
    resp = client.get("/manifest.webmanifest")
    data = resp.get_json(force=True)
    assert resp.mimetype == "application/manifest+json"
    assert data["display"] == "standalone" and data["start_url"] == "/"
    sizes = {i["sizes"] for i in data["icons"]}
    assert {"192x192", "512x512"} <= sizes and any(i.get("purpose") == "maskable" for i in data["icons"])
    import os
    for icon in data["icons"]:
        path = icon["src"].split("?")[0].lstrip("/")
        assert os.path.exists(os.path.join(app_module.app.root_path, path)), path

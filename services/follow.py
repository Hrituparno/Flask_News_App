"""Follow a story: what's new since you last looked, and what changed. No AI, no accounts.

The reader's browser keeps the list of followed stories (title, summary,
links already seen, figures last seen). This module is stateless: given
that list, it finds today's reports of the same event with the same
matching rules as Compare Coverage, and reports:

  new      reports the reader hasn't seen yet (newest first)
  changes  figures that moved since they last looked, e.g. deaths 11 -> 14,
           with the outlet and time of the newest report. Reuses the
           numbers check from services/compare.py, so every figure is
           copied from a publisher, never generated.
"""
import time

from .cluster import RARE_NAME_MAX_DF, ensure_signature, similar
from .compare import METRIC_LABELS, display, extract_figures

MAX_FOLLOWS = 10
MAX_NEW = 8


def _seed(story):
    """A followed story as a pseudo-article the matcher can compare against."""
    return ensure_signature({
        "source": {"name": "__followed__"},       # never equal to a real outlet, so every outlet can match
        "title": story.get("title") or "",
        "description": story.get("description") or "",
        "_ts": int(time.time()),                   # look for reports from the last 48 h, not 48 h around the follow date
    })


def _stamp(iso):
    from datetime import datetime
    try:
        return int(datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp())
    except (AttributeError, ValueError):
        return 0


def latest_figures(articles):
    """{metric: {value, figure, source, publishedAt}} from the newest report of each metric.

    `articles` must be newest first. Within one report, the largest value wins
    ("toll rose from 11 to 14" -> 14).
    """
    figures = {}
    for a in articles:
        best = {}
        for metric, value, qual, _ in extract_figures(a["title"]) + extract_figures(a.get("description")):
            if metric not in best or value > best[metric][0]:
                best[metric] = (value, qual)
        for metric, (value, qual) in best.items():
            figures.setdefault(metric, {"value": value, "figure": display(value, qual, metric),
                                        "source": a["source"]["name"], "publishedAt": a.get("publishedAt")})
    return figures


def check(follows, pool, archived=None):
    """[{id, new: [...], matches, changes: [...], figures: {...}}] for each followed story.

    `archived` ({follow id: [reports]}) adds every report the news archive filed
    under the followed story's group, however its headline changed and however
    old the follow is: "tiger escapes" still finds "tiger captured after 8 days".
    """
    archived = archived or {}
    for a in pool:
        ensure_signature(a)
    df = {}
    for a in pool:
        for name in a["_sig"][2]:
            df[name] = df.get(name, 0) + 1
    rare = {n for n, k in df.items() if k <= RARE_NAME_MAX_DF}

    out = []
    for story in follows[:MAX_FOLLOWS]:
        seed = _seed(story)
        seen = set(story.get("seen") or [])
        matches, urls = [], set()
        for a in pool:
            if a["url"] not in urls and similar(seed, a, rare):
                matches.append(a)
                urls.add(a["url"])
        for a in archived.get(story.get("id"), []):
            if a["url"] not in urls:
                a.setdefault("_ts", _stamp(a.get("publishedAt")))
                matches.append(a)
                urls.add(a["url"])
        matches.sort(key=lambda a: a.get("_ts", 0), reverse=True)
        fresh = [a for a in matches if a["url"] not in seen]

        figures = latest_figures(matches) if matches else {}
        baseline = story.get("figures") or {}
        changes = []
        for metric, now in figures.items():
            before = baseline.get(metric)
            if before is None:
                if baseline or story.get("seen"):      # a figure that wasn't reported before
                    changes.append({"metric": metric, "label": METRIC_LABELS[metric], "from": None, **now})
            elif abs(float(before.get("value", 0)) - now["value"]) > 1e-9:
                changes.append({"metric": metric, "label": METRIC_LABELS[metric],
                                "from": before.get("figure"), **now})
        out.append({
            "id": story.get("id"),
            "matches": len(matches),
            "new": [{"title": a["title"], "description": a.get("description") or "", "url": a["url"],
                     "source": {"name": a["source"]["name"]}, "publishedAt": a.get("publishedAt"),
                     "urlToImage": a.get("urlToImage")} for a in fresh[:MAX_NEW]],
            "new_count": len(fresh),
            "all_urls": [a["url"] for a in matches][:200],
            "changes": changes,
            "figures": figures,
        })
    return out

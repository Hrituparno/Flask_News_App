# 📰 NewsFlash X

A news reader that does more than summarise. Built with Flask and vanilla JS, with a glassmorphic UI in light and dark mode. Three features set it apart from a typical news aggregator:

| Feature | What it does |
|---|---|
| 🌐 **360° View** | Rates an article's tone (Objective, Opinionated, Sensationalist or Mixed) with a confidence score and the phrases behind the rating. It adds 2–3 points on *what the other side says* and the context the story leaves out. |
| 🎧 **Commute Mode** | A hands-free playlist. The AI writes a 30-second spoken script for each of your saved or top stories, and the browser's own speech engine reads them back to back. Controls sit in a floating glass mini-player. |
| 💬 **Ask the Article** | A chat drawer inside each story. Ask "Explain like I'm 12" or "How does this affect tech?". Answers are based on the full article text, and each conversation is saved in your browser. |

The app also keeps its earlier features: AI summaries, bookmarks, category navigation without page reloads, infinite "load more", and caching in LocalStorage.

## How it works

- **AI:** Google Gemini, called over REST (`services/llm.py`). With no key, or if a call fails, every feature falls back to a simple offline estimate and is labelled as such, so the app never breaks.
- **Grounding:** NewsAPI's free plan cuts article text off at about 200 characters. `services/extract.py` downloads the original page and pulls out the article body with [trafilatura](https://trafilatura.readthedocs.io/). Every hop, including redirects, is checked so the server can't be pointed at private or internal addresses.
- **Audio:** the browser's Web Speech API, so audio costs nothing on the server. Scripts are read one sentence at a time, which avoids Chrome's cut-off on long speech and makes pause/resume precise. Phone lock-screen controls are wired in where the browser supports them.
- **Storage:** bookmarks, summaries, 360° results, briefing scripts and chats live in LocalStorage. When storage fills up, cached data is cleared first.

## Local setup

```bash
git clone https://github.com/Hrituparno/Flask_News_App.git
cd Flask_News_App
pip install -r requirements.txt
cp .env.example .env      # then add your keys
python app.py             # http://127.0.0.1:5000
```

| Variable | Where to get it | Needed? |
|---|---|---|
| `GEMINI_API_KEY` | [Google AI Studio](https://aistudio.google.com/apikey) (free tier) | For the AI features. Without it they run in demo mode. |
| `NEWSAPI_KEY` | [newsapi.org](https://newsapi.org/register) | For live news. Without it you get demo stories. |
| `GEMINI_MODEL` | — | Optional. Defaults to `gemini-flash-latest`. |
| `AI_RATE_LIMIT_PER_MIN` | — | Optional. AI requests allowed per IP per minute (default 30). |

Run the tests with `pip install pytest && pytest`.

## Deploying to Vercel

Add `GEMINI_API_KEY` (and optionally `NEWSAPI_KEY`) under **Project → Settings → Environment Variables**, then redeploy.

> **Note:** NewsAPI's free Developer plan only accepts requests from `localhost`. On Vercel the feed therefore shows the built-in demo stories, but every AI feature still works on them. For live news in production, use a paid NewsAPI plan or switch the feed source.

## Project structure

```
app.py                  Flask routes: pages + /api/{summarize,analyze,briefing,ask,status}
services/llm.py         Gemini REST client (JSON mode, schema, retries)
services/extract.py     Full-text extraction with SSRF protection
services/features.py    Prompts, offline fallbacks, server-side caching
services/demo_data.py   Demo stories for when NewsAPI is unavailable
templates/              base.html (modal, chat drawer, player), home.html
static/style.css        Design system + new components
static/js/core.js       Feed, navigation, bookmarks, modal, summaries
static/js/perspective.js  360° View
static/js/ask.js          Ask the Article
static/js/commute.js      Commute Mode
tests/                  pytest suite (Gemini mocked)
```

---
Built by **Hrituparno** with 💜 and AI.

# 📰 NewsFlash X

[![Tests](https://github.com/Hrituparno/Flask_News_App/actions/workflows/ci.yml/badge.svg)](https://github.com/Hrituparno/Flask_News_App/actions/workflows/ci.yml) [![Live site check](https://github.com/Hrituparno/Flask_News_App/actions/workflows/live-check.yml/badge.svg)](https://github.com/Hrituparno/Flask_News_App/actions/workflows/live-check.yml)

A free international news reader with a 360° bias check, a doomscroll filter and hands-free audio. It runs entirely on free tiers: Vercel Hobby, public RSS feeds and free AI APIs. It needs **no paid plan and no credit card**.

| Feature | What it does | Cost per use |
|---|---|---|
| 🌍 **Global feed** | Headlines from BBC, Al Jazeera, DW, NPR and The Guardian, by topic and region, plus an **India** section (The Hindu, The Indian Express, Hindustan Times, Times of India, BBC India) and Indian economy and banking news in **Business** (Mint, The Economic Times, BusinessLine) | 0 (public RSS, no key) |
| 🔎 **Search the world** | Searches the feeds and, in parallel, thousands of outlets worldwide via the **GDELT** DOC API, then merges and groups the results by event | 0 (GDELT is free and keyless) |
| 🔍 **360° Bias & Context** | Analyze any story: up to 5 key points, a **clickbait rating** (Low / Medium / High) that shows its two checks (does the article back up the headline? any headline tricks?), its tone, **the other side** and **missing context** | **1** AI call, then 0 for 24 h (cached) |
| 🌱 **Constructive filter + Global Mood** | One switch hides doomscroll stories and lifts breakthroughs, science and solutions. A gauge shows the feed's mood. | 0 (keyword scoring) |
| 🎧 **Commute audio** | A hands-free playlist read by your device's own voice, using AI summaries where they exist | 0 (Web Speech API) |
| 🗞️ **Compare Coverage** | Stories several outlets are covering are grouped into one card with a *Covered by N sources* pill. Open it to see each outlet's headline side by side, with the words only that outlet chose highlighted. | 0 (keyword + name overlap) |
| 📚 **30-day news archive** | Every visit tops it up (at most once an hour), with a scheduled GitHub Action as the backup, saving every story group to a free Neon Postgres database. Story pages keep working after a story leaves the feeds, show **how it developed** (new reports, figures that changed: "deaths 11 → 14"), search covers the **past 30 days**, and Follow keeps up even when a story's headline changes. The site never waits on it: 1.5 s budget, then the live feeds. | 0 (Neon free tier) |
| 🔗 **Share a story** | Every story has its own page (`/story/…`) showing how each outlet reported it, the numbers check and the coverage lens, readable even without JavaScript. Shared on WhatsApp or X, it shows a preview image drawn for that story: the headline plus badges like "Deaths: 11 vs 14" or "Only Indian outlets". | 0 (Pillow) |
| 🎯 **Current Affairs mode** | A daily 10-question quiz built from today's headlines (figures, rates like the repo rate, and names), each answer checked word for word against its source and shown with the outlet and link. Streak and best score, plus a **glossary of 164** economy, banking and government terms highlighted inside stories. Built for banking-exam aspirants. | 0 (rules, no AI) |
| 🔦 **Blindspots: India vs the world** | Every story group shows which **Indian** and **international** outlets covered it and **who reported first**. The Blindspots page lists one-sided stories: ones only Indian outlets carry, and India stories only international outlets carry. | 0 (publisher tags + feed timestamps) |
| 🔢 **Numbers check** | When outlets cover the same event, their figures are compared: deaths, injured, missing, arrests, evacuations, quake magnitude. Cards flag *Figures vary* or *Figures conflict*, and the panel shows each outlet's number, newest first. **Word choice** shows contested terms each outlet picked ("militants" / "fighters" / "gunmen"). | 0 (rules, deliberately no AI: models invent numbers) |
| ✨ **Ask today's news** | Search by meaning: "job cuts" finds "redundancies". Questions also get key lines quoted from different outlets. The AI model runs **in your browser**: it's downloaded once (~23 MB) and nothing is sent to an AI service. | 0 (Transformers.js, on-device) |
| 🔔 **Follow a story** | Follow any story to see new reports and changed figures since you last looked ("Deaths: 11 → 14 · The Indian Express"). No account: the list stays in your browser. | 0 (stateless check against cached feeds) |
| 📲 **Install it** | Add NewsFlash to your home screen (web app manifest + offline service worker). Shared links show a preview card on WhatsApp and X. | 0 |
| 📴 **Offline reading list** | 🔖 Save stories with their full text and 360° analysis to your browser. The Saved tab opens without a connection (service worker), and Commute Mode can read whole saved articles aloud. | 0 AI calls (one CDN-cached text fetch per story) |
| 💬 **Ask the Article** | Chat about a story ("Explain like I'm 12"). Answers are based on the full article text. | 1 AI call per question |

> **Engineering deep-dive:** see [ARCHITECTURE.md](ARCHITECTURE.md) for the design decisions, trade-offs and numbers.

## Free keys

| Key | Needed? | Get it |
|---|---|---|
| — | **News needs no key** | Publisher RSS feeds |
| `GROQ_API_KEY` | Recommended (main AI: `openai/gpt-oss-120b`, falling back to `openai/gpt-oss-20b`) | [console.groq.com/keys](https://console.groq.com/keys), free, no card |
| `GEMINI_API_KEY` | Optional backup AI | [aistudio.google.com/apikey](https://aistudio.google.com/apikey), free, no card |

**No AI key? It still works fully.** Without a key, Analyze and Ask run on `services/smart.py`, which reads the article's full text and uses no AI. Nothing is generated, so nothing can be invented:

- **Summary:** the 5 most central sentences (3 for short pages), quoted exactly and kept in article order.
- **Clickbait:** headline bait patterns, plus a check that the article body actually backs up the headline.
- **Tone:** counts of attributions, quotes, opinion markers and loaded words, and whether it's an opinion page.
- **Voices:** who is quoted or cited, plus the key figures.
- **The other side:** how the other outlets in Compare Coverage framed the same event.
- **Missing context:** concrete gaps such as unnamed sources, figures without a baseline, open allegations or live pages.
- **Ask:** answers with the most relevant passages, or says the article doesn't cover it.

Add a free `GROQ_API_KEY` and the AI takes over. The same engine then becomes its fallback if the AI quota runs out. If Groq is rate-limited or fails, the app tries Gemini, as long as there's time left in the request.

## How it stays free and fast

- **8-second budget per request.** Each feed gets 3 s and a page's feeds get 6 s combined. A slow publisher is skipped rather than holding up the page. Fetching the full article for AI gets up to 2.5 s, and each AI call stays inside what's left.
- **Three layers of caching**
  1. **Vercel's CDN:** feed responses carry `s-maxage=900, stale-while-revalidate=3600`, so all visitors share one copy for 15 minutes.
  2. **Server memory:** each feed URL is cached for 15 minutes and AI results are kept on the warm instance.
  3. **Browser LocalStorage:** analyses and chats expire after 24 hours, and old entries are cleared on every visit.
- **One AI call per analysis.** A single JSON prompt returns the summary, clickbait rating, tone, the other side and missing context together.
- **Smooth scrolling (aiming for 60fps).** Blur is used only on the navbar, modal and player. Animations move elements rather than repaint them. Off-screen cards are skipped until you scroll to them (`content-visibility`). Images lazy-load; a story without a photo is set as type instead of getting a placeholder.
- **Free AI quota.** Groq's free plan for `gpt-oss-120b` is 30 requests/min, 1,000/day, 8K tokens/min and 200K tokens/day. Each analysis sends at most ~6,000 characters of article text and asks for low reasoning effort, so it uses roughly 3K tokens, which works out to about 60 fresh analyses a day before Gemini takes over. Cached repeats are free. Override the model with `GROQ_MODEL`.
- **Rate limit.** 20 AI requests per minute per visitor (adjust with `AI_RATE_LIMIT_PER_MIN`) protects your free quota.

## Local setup

```bash
git clone https://github.com/Hrituparno/Flask_News_App.git
cd Flask_News_App
pip install -r requirements.txt
cp .env.example .env      # optional: add GROQ_API_KEY
python app.py             # http://127.0.0.1:5000
```

Run the tests with `pip install pytest && pytest`. The feeds and the AI are mocked, so no network is needed.

`/api/status?check=1` fetches every feed and lists any that are failing, with the reason.

Check a deployed site against today's real news with `python scripts/smoke_check.py https://flask-news-app.vercel.app`. It needs no install.

**Continuous checks (GitHub Actions):**
- **Tests** run lint and the full pytest suite on every push and PR.
- **Live site check** runs the smoke check against production every 6 hours and after each production deploy. It checks that sections serve live news within the 8 s budget, that search finds a word from today's top headline and every result really contains it, and that nonsense searches return nothing. Run it on demand from the Actions tab. To check another URL, set the repo variable `SMOKE_URL`.

## Deploying to Vercel (Hobby)

1. Import the repo. `vercel.json` is already set up.
2. Add `GROQ_API_KEY` (and optionally `GEMINI_API_KEY`) under **Project → Settings → Environment Variables**, then redeploy.

## Project structure

```
app.py                  Routes, CDN cache headers, rate limit
services/news.py        RSS engine: parallel fetch, 15-min cache, dedupe, source rotation, search
services/cluster.py     Compare Coverage clustering (signatures, star clustering, no AI)
services/archive.py     30-day news archive (Neon Postgres): snapshots, timelines, search, Follow
scripts/snapshot.py     Scheduled snapshot (GitHub Actions); visitors top up via /api/archive/refresh
db/schema.sql           Archive tables
services/story.py       Shareable story pages: ids, lookup, fallback for stories that left the feeds
services/story_image.py 1200×630 preview image per story (Pillow)
services/quiz.py        Current Affairs quiz: questions from headlines, answer check
services/glossary.py    164 economy, banking and government terms
services/lens.py        Coverage lens: Indian vs international outlets, blindspots, reported first
services/compare.py     Numbers check + word choice across outlets (rules, no AI)
services/follow.py      Follow a story: new reports and changed figures (stateless)
services/mood.py        Constructive / heavy keyword scoring + Global Mood index
services/llm.py         Groq → Gemini provider chain with deadline-aware timeouts
services/features.py    One-call analyzer, Ask the Article, offline fallbacks
services/extract.py     Full-text extraction (trafilatura) with SSRF protection
services/http.py        Shared pooled HTTP session + request deadline helper
templates/, static/     UI (core, analyze, ask, commute, coverage, semantic, follow JS)
static/js/semantic*.js  On-device embedding search (Transformers.js); maths unit-tested in Node
tests/                  pytest suite with fixture RSS feeds
scripts/smoke_check.py  Live check of a deployed site (stdlib only)
.github/workflows/      CI tests + scheduled live check
```

Headlines and summaries belong to their publishers. Saved full text stays in the reader's own browser for personal offline reading, always with a link to the original. NewsFlash shows them as published in their RSS feeds and links back to the original.

---
Built by **Hrituparno** with 💜 and AI.

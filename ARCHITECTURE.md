# NewsFlash X: architecture and design decisions

A news reader that helps people judge news, not just read it. It costs **$0 to run**, needs **no API keys**, and every request finishes inside **8 seconds** on Vercel's free tier.

## 1. The problem and the constraints

Most news apps are thin wrappers around a paid news API. NewsFlash X set itself three hard constraints, and most of the interesting engineering comes from respecting them:

| Constraint | Why it matters | Consequence |
|---|---|---|
| **$0 forever, no credit card** | Student project, public demo | No paid news API, no paid database, no paid AI |
| **Works with zero API keys** | Anyone can clone and run it; nothing breaks when a key is missing or a quota runs out | Every feature has a keyless path |
| **8 s per request on serverless** | Vercel Hobby functions, cold starts, no background workers | Strict per-call timeouts, parallel I/O and layered caching |

## 2. System overview

```mermaid
flowchart LR
  subgraph Browser
    UI[UI<br/>core · analyze · coverage · ask · commute · saved]
    LS[(LocalStorage<br/>24 h AI cache · saved stories)]
    SW[Service worker<br/>offline shell]
  end
  subgraph Vercel[Vercel: Flask serverless function]
    API[app.py routes<br/>rate limits · cache headers]
    NEWS[news.py<br/>RSS engine]
    CL[cluster.py<br/>Compare Coverage]
    MOOD[mood.py]
    SMART[smart.py<br/>no-AI analysis]
    LLM[llm.py<br/>Groq → Gemini, optional]
    EX[extract.py · og.py<br/>full text · lead image]
    GD[gdelt.py<br/>world search]
  end
  CDN[(Vercel CDN<br/>s-maxage)]
  UI <--> CDN <--> API
  API --> NEWS --> CL & MOOD
  API --> SMART & LLM & EX & GD
  NEWS -->|parallel, 3 s each| RSS[(BBC · Al Jazeera · DW · NPR · Guardian<br/>The Hindu · Indian Express · HT · TOI<br/>Mint · Economic Times · BusinessLine)]
  GD --> GDELT[(GDELT DOC 2.0)]
  EX --> PUB[(Publisher pages)]
  UI --- LS
  SW --- UI
```

## 3. Key decisions and their trade-offs

### 3.1 News sourcing: RSS instead of a news API
- **Decision:** read publishers' own RSS/RDF feeds in parallel. NewsAPI was removed entirely.
- **Why:** NewsAPI's free plan is development-only, forbids production use, and delays articles by 24 hours. Publisher feeds are free, real-time and meant to be consumed this way.
- **Trade-off:** I choose the outlets, and each feed has quirks. DW uses RDF with `<dc:date>`. NPR hides its photo, followed by a tracking pixel, inside `<content:encoded>` with single quotes. Guardian summaries run paragraphs together. Al Jazeera's feed has no images. Each quirk has a targeted fix and a test.
- **Search:** feeds only cover a few outlets, so search also queries **GDELT** (free, keyless, 65+ languages, updated every 15 minutes) in parallel, then merges the results.

### 3.2 Staying inside 8 seconds
- Every outbound call has its own timeout. Feeds get 3 s each and 6 s together; a slow publisher is skipped, never awaited.
- A `Deadline` object is passed down the call chain, so later steps (AI call, provider fallback) only use the time that's actually left.
- Search runs the feed scan and the GDELT call **concurrently** on a thread pool, with a 7 s overall budget.
- **Failure handling, learned in production:** from Vercel's AWS region, GDELT often never finishes the TLS handshake. Status tracing showed timeouts at 3 s and then at 8 s. The design absorbs this:
  1. GDELT runs on a worker, and the response waits only within its own budget.
  2. A late answer is cached, so the next search gets it.
  3. Partial responses get a 60 s CDN life instead of 15 min.
  4. After a network failure, a **circuit breaker** skips GDELT for 10 minutes, so users get feed results instantly instead of waiting on a dead dependency.
  5. `/api/status` shows the last GDELT error, latency and success time.
  
  On a host with reliable GDELT access (or locally), world results merge in.
- A feed that finishes after its request's deadline still warms the cache for the next visitor.

### 3.3 Three cache layers
| Layer | What | TTL | Why |
|---|---|---|---|
| Vercel CDN (`s-maxage`, `stale-while-revalidate`) | Section pages, search, article text, lead images | 15 min to 24 h | Serverless instances don't share memory; the CDN is the only cache shared by every visitor, and it's free |
| In-process memory | Per-feed results, AI/analysis results, GDELT queries | 15 min | Saves work on a warm instance |
| Browser LocalStorage | Analyses, chats (24 h, swept on each visit); saved stories (permanent) | 24 h / forever | Repeat opens cost zero requests |

### 3.4 Compare Coverage: clustering without AI
- **Goal:** group BBC, NPR and DW's versions of the same event into one card.
- **Method:** each story gets a *signature* when its feed is parsed: informative headline words (stopwords removed, light stemming) plus named entities. Two stories from different outlets match when they share enough of both, within 48 hours.
- **Star clustering:** a new story is compared only with each cluster's *seed*, never with every member. This prevents chaining, where A≈B and B≈C would wrongly pull C into A's cluster.
- **Names alone over-merge, so names are weighted by rarity.** On the live India feed, "Rahul Gandhi arrives in Jaipur…" merged with "Sitharaman hits back at Rahul Gandhi over Tata Sons", a different event that only shared famous names. The fix has three parts:
  - Two headlines must share an *event* word (ceasefire, tiger, budget) or a specific figure (7.1, 18e), not just names.
  - Names are weighted by how rare they are in today's stories, like IDF in search ranking. A name in 3 or fewer stories ("Vandalur") plus one event word is enough; a ubiquitous name ("Trump") is not.
  - A names-only match needs 4 or more shared names (RSF, El Fasher, Darfur…). A small synonym map bridges headline wording (quake/earthquake, truce/ceasefire).
- **Tuned on hard pairs from real headlines:** 18 test pairs, including look-alikes that must *not* merge (EU fines Google vs Meta; UK vs US inflation; the Rahul Gandhi stories). Hyphenated names like "Israel-Hamas" are split so they match "Israel" and "Hamas".
- **Cost:** about 30 ms cold and 11 ms warm for 150 stories plus a 600-story cached pool. Signatures are computed once per feed fetch, not per request.
- **Payoff:** the panel highlights words used by only one outlet, which makes framing differences visible. For example, on Putin's year-end press conference, NPR said he "boasts" about a "nuclear arsenal", BBC led with "conquest" being "inevitable", and DW wrote "responds to questions".

### 3.4b Coverage lens and Blindspots: India versus the world
- **Idea:** other news-bias apps compare left-leaning and right-leaning outlets. NewsFlash compares **Indian and international** outlets, which matters more to an Indian reader: what is the world not hearing about India, and what is India hearing that the world isn't?
- **Method** (`services/lens.py`, no AI): each of the 12 publishers is tagged Indian or international (a test fails if a new feed is left untagged). For every story group the clustering step already builds, the lens lists which side covered it and who reported first.
- **A blindspot is only claimed where the other side had a fair chance.** The obvious rule ("only one side covered it") was wrong for this feed set: the Indian feeds are national-news feeds, so every Gaza story would have been an "international-only blindspot". The rules:
  - *Only Indian outlets*: 2 or more Indian outlets and no international one. Fair, because BBC's India section is one of the feeds.
  - *Only international outlets*: 2 or more international outlets, no Indian one, **and the story is about India** (a word list of places, institutions and names).
  - A single outlet is never a blindspot: one report is just a story.
- **Checked against the event, not the group (found on live data, in two passes).** The first preview listed the India–Canada trade deal about 7 times as "Only Indian outlets", yet BBC News and DW had both covered it. One big story splits into several groups (Goyal's comments, potash, MSMEs…), and BBC's report joined only one of them. So before a group is called one-sided, every report from the other side in the pool is checked. The more specific proper nouns they share (not "India" or "Modi"), the fewer event words from headline and summary they need (deal/pact/CEPA count as one word):
  - 2+ names (Canada, Carney) and 2+ event words;
  - 1 name (Canada) and 3+ event words (deal, tariff, negotiation);
  - no names, 4+ event words that **almost no other report uses today** (tiger, zoo, escaped, man-eating), like IDF in search. International outlets often name no local place ("a zoo in southern India" vs "Vandalur"), so this rule is needed; rarity keeps "RBI hikes rates to fight inflation" apart from "Bank of England hikes rates to fight inflation", because many other reports that day say rate, hike and inflation. "Rare" scales with the pool: at most 1 other report per 300.

  The second live pass also caught "Tropical cyclone in **Indian** Ocean" counted as an India story. The third caught a feed artefact: BBC covered the escaped-tiger hunt on 10 December, but busy Indian feeds had already scrolled past their own reports from that day. So the other side's coverage may be up to 7 days old (a running story covered earlier still counts), and only fresh groups (newest report within 36 h) can be blindspots. Every rule has a test built from that day's real headlines, in both directions: what must match and what must not (Canada's *foreign* minister and Canada's new *foreign* spy agency share a word, not an event).
- **"Reported first" is careful with time.** It uses each outlet's earliest report in the group. Items with no date of their own borrow their feed's refresh time, so they are flagged at parse time and never "win". A lead under 10 minutes counts as a tie, because feeds refresh on different clocks.
- **The Blindspots page** runs the lens across all 42 feeds at once (the same pool ✨ Ask searches) and shows only one-sided stories, most-covered first. An empty page is a real answer, so it never falls back to the demo stories.
- **Caught by tests:** the India word list was first built with a stray empty alternative in the pattern, so *every* story counted as "about India". The "Serbia blast is not a blindspot" test failed straight away.

### 3.4c Current Affairs mode: a daily quiz from the day's real headlines
- **Audience:** banking and government exam aspirants, who study "current affairs" from the news. The page `/current-affairs` turns today's headlines into a 10-question quiz and adds a glossary of 164 economy, banking and government terms. No AI, no key, $0.
- **Questions** (`services/quiz.py`) are headlines with one piece blanked out:
  - *figure*: a number with a unit, found by its context: currency before it ($, Rs, ₹), a scale or % after it, or a count noun ("1,000 people"). Years, ordinals ("78th"), ages and durations are never asked, and neither is a bare "5 key takeaways".
  - *rate*: a percentage or basis-point figure next to a named measure (repo rate, CPI, GDP, fiscal deficit). Wrong options sit 0.25 to 1 point away (whole numbers 1 to 3 points), because "6.25% vs 12.5%" would be no test at all.
  - *name*: a place (from a gazetteer of countries, states and cities), an organisation (an acronym that is not a concept: DGCA yes, CEPA and MSMEs no) or a person. A person counts only if **two different reports** use the exact same name, so a random capitalised phrase never becomes an answer. Wrong options are the same kind from that day's news, and organisations come from the answer's own family (BSF → CRPF, NIA, ITBP; DGCA → TRAI, SEBI), so options can't be ruled out by type.
- **The answer check** (`verify`): the blanked headline must rebuild the source exactly, the answer must appear in it word for word, and **no wrong option may appear in it**. A question that fails is dropped, never shown.
- **Same quiz for everyone:** all choices are seeded by the Indian date (IST) and each story's link. A test caught the first version shuffling by input order, which would have let two CDN servers build different quizzes from the same news. `/api/quiz` is cached at the CDN for 30 minutes.
- **The glossary** (`services/glossary.py`) holds meanings only, never current values ("the repo rate is 6.5%" would go stale silently); a test enforces it. `glossary.js` marks up to 6 terms per block in story text and quiz explanations; acronyms match case-sensitively (CRR, not "crr"), and words that are ambiguous in ordinary text ("yield", "transmission") are not triggers.
- **Checked on live news:** the first preview quiz had 5 of 10 questions on the India–Canada trade deal (the answer "70" three times), "Man Utd" offered as a person, and "HT" (the outlet's own name) as an organisation answer with "XIV" and "PSG" as wrong options. Now at most 2 questions share a topic name (Canada), no answer repeats, organisation questions are asked only for organisations in a known family, and sports clubs are not people. A second pass found "Nitish Kumar" offered beside "Jacky Liang" and "James Wade", an easy guess, so wrong options for a person come first from people in reports from the same side (Indian or international). It also caught "Zoji La", a mountain pass, as a person: place endings (La, Pass, Valley, Ghat…) now rule a name out.
- **Found on the way:** the figure extractor that the numbers check also uses read "kills 11, injures 25" as **11 injured**, because its number pattern swallowed the comma. Fixed for both features, with a test.

### 3.4d Shareable story pages and WhatsApp previews
- **`/story/<id>/<slug>`** (`services/story.py`) is a server-rendered page for one story group: summary, the coverage lens, the numbers check as a table, word choice, and every outlet's report in the order they came out. It reads completely **without JavaScript** (a browser test turns JS off), so link previews, search engines and slow phones all get the content; JS only adds Share and Analyze.
- **Ids survive regrouping.** The id is a 10-character hash of an article URL, and **every** article in a group answers to its own id. A group's lead article changes as more outlets report, so a link shared at 9 am still opens at 6 pm.
- **No dead links without a database.** A story lives as long as the feeds carry it. When an id is gone, the slug in the link ("india-canada-sign-48-billion-trade-pact") is matched against today's headlines: 60%+ of its words → a redirect to the same event's current page; otherwise a page that offers a search for those words (`/?q=` now works as a shareable search link). Phase 4's archive will make links permanent.
- **Preview image per story** (`services/story_image.py`): 1200×630, drawn with Pillow in about 10 ms (60 ms for the first, which loads the font): the headline at the largest size that fits four lines, badges for what NewsFlash found ("Deaths: 11 vs 14", "Only Indian outlets", "First: Mint") and the outlets. It uses the site's colours and draws the coverage bar under the headline. Inter (SIL Open Font License) is bundled so images look the same on every server. Cached in memory and for a day at the CDN; the URL carries the outlet count, so a preview refreshes when more outlets join.
- **Safety:** feed text is escaped by Jinja, and links pass a `safe_url` filter, so a `javascript:` URL in a feed becomes `#` (tested). Ids must be 10 hex characters before any lookup.
- **Share button** (`share.js`): the phone's share sheet, else copy to clipboard, in the story pop-up and on the page.

### 3.4e News archive: 30 days in a free Neon Postgres database
- **Why:** RSS feeds only remember a day or two. The archive keeps every story group for 30 days, which unlocks story pages that outlive the feeds, a **"How this developed"** timeline, **search across 30 days**, and **Follow across days**.
- **Found in production: GitHub's schedule is not a clock.** Scheduled every 30 minutes, the Action actually ran every 5 hours on average in its first week, once 20 hours apart (26 runs, all successful). So the archive is now **topped up by visitors**: after the page loads, the browser sends `POST /api/archive/refresh` once per visit. The server does nothing if the last snapshot is under an hour old (remembered in memory, so most calls never reach the database); otherwise a Postgres advisory lock (`pg_try_advisory_lock`) lets exactly one request take the snapshot while others return at once. Nobody waits on it, and nobody can make it run more than hourly. The Action is now the backup for quiet hours, and the live site check alerts only if a whole day passes without a snapshot.
- **Found in production: the database sleeps.** Neon's free tier suspends after 5 idle minutes. Its own logs showed a wake-up at the exact time of every scheduled live check, about half a second each (87 wake-ups: median 0.5 s, 90th percentile 0.67 s). Add the connection and a status query that counted every row while the database's memory was still empty, and some checks went past the 1.5 s read budget and reported the archive "unreachable". Three changes: the status query reads Postgres's own row estimates (`pg_class.reltuples`) and the small snapshots table instead of scanning articles; `/api/status`, being a monitoring call, may wait up to 6 s; and a *timeout* now pauses the archive for 10 s rather than 60, because the connection keeps opening in the background and the database is awake a moment later. Visitors' pages keep the 1.5 s limit.
- **Writing:** a GitHub Action is scheduled every 30 minutes (at :07 and :37; GitHub delays jobs scheduled on the hour) and asks the site to take the snapshot: `POST /api/archive/snapshot`. **Found on the first real run:** The Guardian and The Indian Express answer GitHub's (Azure) servers with **403 Forbidden**, 13 of 42 feeds, while Vercel's servers get them fine. So the work runs on Vercel, and GitHub only rings the bell. The request is **signed**: both sides derive a key from the shared `DATABASE_URL` (`HMAC(DATABASE_URL, "newsflash-snapshot-v1")`) and sign a timestamp, so no new secret was needed, the address is never sent, a signature expires in 5 minutes, and anyone else gets 403. If the site can't do it, the Action runs the snapshot itself with whatever feeds answer. Either way the snapshot fetches every feed, groups stories exactly as the site does, and saves them in **one transaction with about 6 round trips** (`executemany`, not a query per story). It's safe to run twice: articles are keyed by a hash of their link. Anything older than 30 days is deleted, which keeps the free tier's 0.5 GB with room to spare (about 1,500 new reports a day).
- **A story keeps one identity.** Each article belongs to exactly one group. A snapshot reuses the group most of its articles already belong to (ties go to the older group), so a story's history accumulates under one id as outlets join and its lead headline changes. That is what lets the timeline say "BBC News changed its deaths figure: 11 → 14".
- **Figures over time:** a `figures` row is written only when an outlet's figure for a metric changes, so the table stays small and every row is news.
- **Search:** Postgres full-text search (a generated `tsvector`, headline weighted above summary, GIN index). Results already in the live feeds are skipped; the rest are added below them as "N from the past 30 days".
- **The site never waits on it.** Every read runs in a worker thread with a **1.5 s budget** and returns `None` on any failure: no `DATABASE_URL`, a sleeping database (Neon scales to zero), or a network error. Callers then fall back to the live feeds. After a failure the archive is **skipped for 60 seconds** (a circuit breaker), so a down database costs one slow request, not every request; a test points it at a blackholed address and checks both. One connection per warm function, through Neon's pooler, with prepared statements off (PgBouncer).
- **Tested against real Postgres**, not mocks: CI starts a Postgres 17 service (Neon runs 17), and 19 tests cover the signature, snapshots, identity across snapshots, figure history, retention, search, Follow across days, the story page from the archive, and the site working with the database down.
- **Secrets:** the database address lives only in Vercel's and GitHub's secret stores; it was never in chat, code or logs.
- **Also caught by lint while building this:** an invalid `\s` escape in the Phase 1 India word list (a warning in Python 3.12, a future syntax error).

### 3.5 Analysis that works with or without AI
- **No key (the default):** `smart.py` reads the full article and is purely *extractive and counted*, so it cannot invent facts:
  - the 5 most central sentences (3 for short pages), quoted exactly and kept in article order
  - a clickbait check: bait patterns, plus *does the body back up the headline?* (the share of headline key words found in the text)
  - tone from attribution, quote, opinion-marker and loaded-word rates, plus opinion-page URLs
  - who is quoted (titles stripped, "Putin" and "Vladimir Putin" merged)
  - key figures, and concrete gaps such as unnamed sources, figures without a baseline or open allegations
  - **"The other side"** comes from Compare Coverage: how the *other outlets* framed the same event
- **Ask the Article** answers from the article's own passages using BM25 retrieval. It requires the question's *distinctive* words to be covered, so it says "the article doesn't mention that" instead of returning a loosely related passage.
- **With a key:** one LLM call returns every field as JSON (Groq `openai/gpt-oss-120b`, then Gemini). The JSON parser tolerates fences, prose and stray template tokens, and a retired model falls through to the next one. If the AI fails, `smart.py` is the fallback, labelled as such.
- **Why this matters:** AI quotas, model retirements and missing keys are a *when*, not an *if*. Groq retired the model this project first used. Here, the product degrades gracefully instead of breaking.

### 3.6 Three ways of using "AI", each chosen on purpose
The project uses three different approaches, and the choice for each is the point:

| Feature | Approach | Why this and not an LLM API |
|---|---|---|
| 🔢 Numbers check | **Rules** (`compare.py`) | Its job is to catch numbers that don't match, and language models invent numbers. Every figure shown is copied from a publisher. |
| ✨ Ask today's news | **Small model in the browser** (MiniLM via Transformers.js) | Meaning-based search needs a model, but not a server one: zero cost, nothing leaves the device, no quota. |
| 🔍 Word choice / 🗞️ Compare | **Simple statistics** (word overlap, rarity weighting) | Good enough, explainable, testable, and runs in milliseconds. |

**Numbers check (`compare.py`)**
- **Extraction:** a token scanner finds a number, then looks for a metric word to its right ("11 people *killed*") or left ("*killed* at least 11"). It stops at clause breaks and at "and", so in "killed 11 and injured 1,700" each number gets the right metric. A "from 11 to 14" range carries its metric to 14.
- **Qualifiers kept:** each figure keeps its qualifier ("at least", "more than", "nearly", "about", "up to") and becomes a range. Two reports **conflict** only if their ranges can't both be true. "At least 1,300" and "1,770" **vary** but are compatible, which usually means a toll that rose.
- **Traps covered by tests:** years ("the 2001 attack"), ages ("16-year-old"), "diesel" (a naive `die` prefix would match), "Rescuers recovered three bodies" (a noun, not a rescue count), and money and percentages. Those last two are left out on purpose: "$48 billion", "C$70 billion" and "$50 billion" were all correct for the same India-Canada deal, so comparing them would raise false alarms.
- **Word choice:** this flags contested vocabulary only when at least one outlet uses a *loaded* term. "Killed" vs "dead" is just style; "killed" vs "massacred" is framing.

**On-device semantic search (`semantic.js`, `semantic-core.js`)**
- `/api/corpus` returns today's grouped stories, CDN-cached. The browser embeds each one into a 384-number vector and caches the vectors in IndexedDB, so a return visit only embeds stories it hasn't seen. The question is embedded the same way, and the closest stories win (dot product of normalised vectors, which is cosine similarity).
- For questions, it picks the best-matching sentences, **at most one per story**, so the "answer" draws on several outlets. These lines are quoted, never generated.
- **Lazy by design:** the library (pinned to `@huggingface/transformers@4.2.0`) and the model load only when the reader presses Ask. Any failure (no WebAssembly, offline, CDN down) offers keyword search instead.
- **Trade-offs, stated honestly:** the first use downloads about 23 MB, older phones are slower, and it depends on the CDN and the Hugging Face model host. Summaries stay extractive, because generative models small enough for a browser are hundreds of MB.
- The ranking maths is a pure module, unit tested in Node with a fake "bag-of-concepts" embedder. Those tests check the logic (ranking, one sentence per story, thresholds), not the model's quality.

**Follow a story (`follow.py`, `follow.js`)**
- The followed list lives in LocalStorage: title, links already seen, figures last seen. `/api/follow/check` is **stateless**. It treats each followed story as a pseudo-article, matches today's reports with the Compare Coverage rules, and diffs the newest figures against what the reader last saw.
- There's no account and no database, and it's still useful: "Deaths: 11 → 14 · The Indian Express, 38m ago".

### 3.7 Offline reading list
- Saving a story stores the article, its analysis and its full text in LocalStorage. A small service worker caches the app shell, so **the Saved tab opens with no network**.
- **A deploy trap, caught before shipping:** the service worker serves app files stale-while-revalidate. A new release's HTML would therefore load *last* release's JS and CSS once. The cache `VERSION` is now bumped per release (activation deletes old caches), and a test fails if `base.html` loads a script that `sw.js` doesn't cache.
- The full-text endpoint is GET and CDN-cached, so one extraction serves every reader. It's limited to known publishers, so it can't be used as an open proxy.

### 3.8 Security and abuse controls
- **SSRF protection:** every URL the server fetches is resolved and must be a public address, checked again on every redirect hop.
- **Allowlists** on the full-text and image endpoints.
- **Per-IP rate limits** in separate buckets, so image lookups can't consume the AI budget.
- Model output and feed text are rendered with `textContent` or escaped, never as raw HTML.
- No secrets in the repo; keys live only in Vercel environment variables.
- **Security headers:** a Content Security Policy that allows only the app, Bootstrap's CDN, Google Fonts and the on-device model's downloads. The two inline dark-mode scripts are allowed by their sha256 hashes, computed from the template at startup, and a test fails if any inline script on a rendered page isn't covered. It ships report-only first: violations post to `/api/csp-report` and land in the runtime logs, and every browser test fails on any violation. Also `nosniff`, `Referrer-Policy`, `Permissions-Policy` and `X-Frame-Options: DENY`.

### 3.9 Performance (aiming for 60fps)
- **Static files from the CDN, not Python.** An audit of the response headers found every script served by the Python function with `no-cache`, so a page view cost about 11 function runs. `vercel.json` now routes `/static/` to Vercel's static hosting, cached for a year (`immutable`). Each deploy stamps its commit into every asset URL (`?v=1a2b3c4d`) and into the service worker's cache name, so long caching never serves a mixed release, and no manual cache bump is needed.
- Blur is used only on fixed surfaces; cards are solid.
- Transitions animate `transform` and `opacity` only.
- `content-visibility: auto` skips off-screen cards, and skeleton shimmers move with `transform`.
- Images are lazy and async; a card with no photo is laid out as text, with no placeholder. Image-less cards fetch an `og:image` only when they scroll into view, 3 at a time.

### Visual design: the coverage bar

The first design used the common AI-app look: indigo-to-violet gradients, glass panels, rounded cards and emoji badges. It looked like many other apps and said nothing about what this one does. The redesign makes **the coverage bar** the one memorable element and keeps everything else quiet:

- **The bar.** Each story shows one segment per outlet: saffron for Indian outlets, left of a notch, and sea blue for international ones, right of it. A dashed gap marks a blindspot. So "only Indian papers covered this" can be seen from across the room, and it is the feature no other news app has. The same mark is the logo, the app icon and the share image.
- **Type.** Anek Latin (narrowed, for headlines) and Mukta (for text). Both are by Ek Type, a Mumbai foundry, and both families also cover Indian scripts, which keeps the door open for Hindi or Bengali.
- **Layout.** A news front page, not a grid of identical cards: one lead story, two secondary ones, then a dense list with small thumbnails. A story without a photo is set as type instead of getting a placeholder.
- **Colour.** Ink and cool paper. Saffron and sea blue appear only in the bar. Rose appears only for figures that don't match, and green only for constructive news. Each colour means one thing.
- **Checks.** axe in light and dark mode caught several labels that faded text with `opacity`; they now use a muted colour that passes contrast.

## 4. Testing

- **364 pytest tests (19 against a real Postgres) + 7 JavaScript tests**, with no network: feeds come from fixture XML, and GDELT and the AI providers are stubbed. **CI** (GitHub Actions) runs lint, pytest and the Node tests on every push and PR.
- **20 browser tests** (`tests/e2e`, a second CI job) run the real app in Chromium with sample feeds and a stand-in model. They cover keyboard use, Analyze, Escape, ✨ Ask, Follow, offline mode, 5 screen widths, zero Content Security Policy violations, and an **axe** accessibility check in light and dark mode. The first run found white-on-indigo buttons at 4.46:1 contrast (fixed to 6.3:1). CI's slower browser also caught a race: the 🔔 bell appeared only after the server answered. Adding the Blindspots page made axe catch a page note at 4.3:1 contrast.
- **Per-feed health:** `/api/status?check=1` reports every feed's last fetch. This confirmed that Business Standard returns 403 to Vercel's servers, so it was swapped for BusinessLine instead of failing silently forever. It also showed that Indian Express and Times of India feeds carry no summary in any field, so a summary-less story never leads its group: a sibling with a summary leads, and borrows the photo.
- **Live smoke check** (`scripts/smoke_check.py`, scheduled every 6 h and after each production deploy) tests the deployed site on *today's* news, which no fixture can. It checks:
  - that every section is live, not the demo fallback;
  - that responses stay within the 8 s budget;
  - **search relevance:** it searches a name from today's top headline and checks that every result contains it.
  
  This exists because of a real bug: substring matching made "RBI" match "Se**rbi**a", and "RBI repo rate" returned 60 stories about a Serbian factory blast. Every unit test passed. The checker's own tests replay that bug to prove it would fail.
- They cover feed edge cases (RDF dates, tracking pixels, run-on summaries), the clustering pairs, the budget and timeout behaviour, provider fallback and retired models, SSRF and allowlists, cache headers, and the no-AI engine.
- **Live verification on Vercel previews** caught things unit tests couldn't. DW's alternative feed had no images either, so that change was reverted. NPR's real feed gave its photos through `content:encoded`.

## 5. What I'd do next at scale

- Move the per-instance caches and rate limits to a shared store (for example a free-tier Redis) once traffic outgrows a few instances.
- Schedule feed refreshes with a cron job instead of refreshing on request.
- Learn the clustering thresholds from labelled pairs instead of hand-tuning them.
- Use the on-device embeddings for clustering too (today it's word and name overlap), with the vectors computed once in a scheduled job rather than in every browser.

## 6. Numbers at a glance

| | |
|---|---|
| Running cost | **$0**, no API keys required |
| Request budget | **8 s** (feeds 3 s each / 6 s total; search 7 s) |
| Sources | 12 publishers (5 global, 7 Indian), 42 feeds across 13 sections + GDELT worldwide search |
| Clustering cost | ~**30 ms** cold / 11 ms warm, worst case per page |
| AI calls per analysis | **1** with a key, **0** without; cached 24 h |
| Tests | **364** pytest + **7** Node + **20** browser (Chromium, axe), no network |
| Function runs per page view | **1** (was ~11 before static files moved to the CDN) |
| On-device model | all-MiniLM-L6-v2 (quantised), ~23 MB once, cached |

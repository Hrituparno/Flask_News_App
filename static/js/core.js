/* NewsFlash X — core: storage with TTL, feed rendering, navigation, Constructive
 * filter + Global Mood gauge, bookmarks and the article modal.
 * Feature modules (analyze.js, ask.js, commute.js) hook in through window.NF
 * and the `nf:article-open` / `nf:feed-rendered` / `nf:analysis` DOM events. */
(() => {
  'use strict';

  const DAY = 24 * 60 * 60 * 1000;
  const FEED_TTL = 5 * 60 * 1000;          // instant back/forward between sections
  const TTL_PREFIXES = ['ai_', 'chat_', 'feed_'];
  const LEGACY_PREFIXES = ['summary_', 'p360_', 'brief_', 'cache_']; // v1/v2 keys, no expiry

  // ---------------------------------------------------------------- utilities
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  const safeUrl = (u, fallback = '') => {
    if (!u || typeof u !== 'string') return fallback; // null would otherwise become ".../null"
    try {
      const url = new URL(u, location.href);
      return ['http:', 'https:'].includes(url.protocol) ? url.href : fallback;
    } catch { return fallback; }
  };

  const hash = (str) => { // cyrb53: short, stable keys for LocalStorage
    let h1 = 0xdeadbeef, h2 = 0x41c6ce57;
    for (let i = 0; i < str.length; i++) {
      const ch = str.charCodeAt(i);
      h1 = Math.imul(h1 ^ ch, 2654435761); h2 = Math.imul(h2 ^ ch, 1597334677);
    }
    h1 = Math.imul(h1 ^ (h1 >>> 16), 2246822507) ^ Math.imul(h2 ^ (h2 >>> 13), 3266489909);
    h2 = Math.imul(h2 ^ (h2 >>> 16), 2246822507) ^ Math.imul(h1 ^ (h1 >>> 13), 3266489909);
    return (4294967296 * (2097151 & h2) + (h1 >>> 0)).toString(36);
  };

  // Placeholder: a soft gradient whose hue is derived from the source name,
  // so image-less stories still look intentional and vary across the grid.
  const placeholderCache = {};
  const placeholder = (seed = 'NewsFlash') => {
    if (placeholderCache[seed]) return placeholderCache[seed];
    const h = parseInt(hash(seed), 36) % 360;
    const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="800" height="450" viewBox="0 0 800 450">
      <defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
        <stop offset="0" stop-color="hsl(${h},70%,58%)"/><stop offset="1" stop-color="hsl(${(h + 50) % 360},65%,45%)"/></linearGradient></defs>
      <rect width="800" height="450" fill="url(#g)"/>
      <circle cx="660" cy="80" r="160" fill="rgba(255,255,255,.10)"/><circle cx="120" cy="400" r="120" fill="rgba(255,255,255,.07)"/></svg>`;
    return (placeholderCache[seed] = 'data:image/svg+xml;utf8,' + encodeURIComponent(svg));
  };

  const timeAgo = (dateString) => {
    if (!dateString) return 'Recently';
    const seconds = Math.floor((Date.now() - new Date(dateString)) / 1000);
    if (!isFinite(seconds) || seconds < 60) return 'Just now';
    if (seconds < 3600) return Math.floor(seconds / 60) + 'm ago';
    if (seconds < 86400) return Math.floor(seconds / 3600) + 'h ago';
    return Math.floor(seconds / 86400) + 'd ago';
  };

  // LocalStorage wrapper: JSON in/out, optional expiry, never throws, frees space when full.
  const store = {
    get(key, fallback = null) {
      try {
        const raw = localStorage.getItem(key);
        if (raw === null) return fallback;
        const v = JSON.parse(raw);
        if (v && typeof v === 'object' && '__exp' in v) {
          if (Date.now() > v.__exp) { localStorage.removeItem(key); return fallback; }
          return v.value;
        }
        return v;
      } catch { return fallback; }
    },
    set(key, value, ttl = 0) {
      const data = JSON.stringify(ttl ? { __exp: Date.now() + ttl, value } : value);
      try { localStorage.setItem(key, data); return true; }
      catch {
        // Quota hit: drop disposable data (feeds first, then AI caches) and retry.
        for (const prefix of ['feed_', ...LEGACY_PREFIXES, 'ai_']) {
          Object.keys(localStorage).filter((k) => k.startsWith(prefix)).forEach((k) => localStorage.removeItem(k));
          try { localStorage.setItem(key, data); return true; } catch { /* keep freeing */ }
        }
        return false;
      }
    },
    remove(key) { try { localStorage.removeItem(key); } catch { /* ignore */ } },
    sweep() { // 24-hour auto-cleanup: drop expired entries and pre-TTL leftovers
      try {
        Object.keys(localStorage).forEach((k) => {
          if (LEGACY_PREFIXES.some((p) => k.startsWith(p))) localStorage.removeItem(k);
          else if (TTL_PREFIXES.some((p) => k.startsWith(p))) store.get(k); // get() evicts if expired
        });
      } catch { /* storage disabled */ }
    },
  };
  store.sweep();

  const aiKey = (url) => `ai_${hash(url || '')}`;
  const savedKey = (url) => `saved_${hash(url || '')}`;   // reading-list record: never expires
  const getSaved = (url) => store.get(savedKey(url));
  // The 24 h AI cache first; a saved story keeps its own copy of the analysis.
  const getAnalysis = (url) => store.get(aiKey(url)) || getSaved(url)?.analysis || null;
  const setAnalysis = (url, data) => store.set(aiKey(url), data, DAY);

  const readBookmarks = () => { const b = store.get('bookmarks', []); return Array.isArray(b) ? b : []; };

  const state = {
    bookmarks: readBookmarks(),
    theme: localStorage.getItem('theme') || 'light',
    constructive: store.get('pref_constructive', false),
    feed: [],            // all loaded articles for the current view (before filtering)
    visible: [],         // what's on screen after the Constructive filter
    mood: null,
    hasMore: false,
    page: 1,
    category: document.body.dataset.category || 'top',
    keyword: '',
    view: 'feed',        // 'feed' | 'bookmarks' | 'search'
    current: null,       // article open in the modal
  };

  const toast = (msg, isError = true) => {
    const el = document.getElementById('error-toast');
    const text = document.getElementById('error-message');
    if (!el || !text) return;
    el.classList.toggle('is-info', !isError);
    text.textContent = msg;
    el.style.display = 'block';
    clearTimeout(toast._t);
    toast._t = setTimeout(() => { el.style.display = 'none'; }, 4000);
  };

  // Only what the server needs: keeps POST bodies small.
  const slim = (a) => ({
    title: a.title, url: a.url, source: { name: a.source?.name || '' },
    description: a.description || '', content: a.content || '', demo: !!a.demo,
    // Other outlets' takes on the same event power the no-AI "other side".
    coverage: (a.coverage || []).slice(0, 5).map((c) => ({
      source: { name: c.source?.name || '' }, title: c.title, description: c.description || '',
    })),
  });

  // POST helper. Fails fast when offline and gives up after `timeoutMs`, so a
  // spinner never waits forever on a request that can't arrive (patchy mobile data).
  const OFFLINE_MSG = "You're offline. Connect to the internet and try again.";
  async function api(path, body, { timeoutMs = 15000 } = {}) {
    if (navigator.onLine === false) throw new Error(OFFLINE_MSG);
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), timeoutMs);
    let res;
    try {
      res = await fetch(path, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
        signal: ctrl.signal,
      });
    } catch (err) {
      if (navigator.onLine === false) throw new Error(OFFLINE_MSG);
      throw new Error(err.name === 'AbortError'
        ? 'This is taking too long. The connection may be slow; try again.'
        : 'Network error. Check your connection and try again.');
    } finally {
      clearTimeout(timer);
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
    return data;
  }

  const MODEL_NAMES = { 'openai/gpt-oss-120b': 'GPT-OSS 120B', 'openai/gpt-oss-20b': 'GPT-OSS 20B' };
  const modeLabel = (mode, fullText, provider, model) => {
    const name = MODEL_NAMES[model] || (model ? model.split('/').pop() : '');
    const via = provider ? ` · ${provider === 'groq' ? 'Groq' : 'Gemini'}${name ? ` ${name}` : ''}` : '';
    const basis = fullText ? 'read the full article' : 'from headline & summary';
    if (mode === 'ai') return `AI${via} · ${basis}`;
    if (mode === 'fallback') return `AI busy, so no-AI analysis · ${basis}`;
    return `No-AI analysis · extracted & counted from the article · ${basis}`;
  };

  // ------------------------------------------------------------------ theme
  function applyTheme() {
    document.body.classList.toggle('dark-mode', state.theme === 'dark');
    const btn = document.getElementById('theme-icon');
    if (btn) btn.textContent = state.theme === 'dark' ? '☀️' : '🌙';
  }
  function toggleTheme() {
    state.theme = state.theme === 'dark' ? 'light' : 'dark';
    localStorage.setItem('theme', state.theme);
    applyTheme();
  }

  // -------------------------------------------------------------- bookmarks
  const isBookmarked = (url) => state.bookmarks.some((b) => b.url === url);
  function toggleBookmark(article) {
    const i = state.bookmarks.findIndex((b) => b.url === article.url);
    if (i > -1) { state.bookmarks.splice(i, 1); toast('Removed from bookmarks', false); }
    else { state.bookmarks.push(article); toast('Saved for offline reading', false); }
    store.set('bookmarks', state.bookmarks);
    document.dispatchEvent(new CustomEvent('nf:bookmark', { detail: { article, saved: i === -1 } }));
    syncBookmarkUI();
    if (state.view === 'bookmarks') showBookmarks({ push: false });
  }
  function syncBookmarkUI() {
    document.querySelectorAll('.news-card').forEach((card) => {
      const btn = card.querySelector('.bookmark-btn');
      if (btn && card._article) {
        const on = isBookmarked(card._article.url);
        btn.classList.toggle('active', on);
        btn.setAttribute('aria-pressed', on);
      }
    });
    const mb = document.getElementById('modalBookmarkBtn');
    if (mb && state.current) {
      const on = isBookmarked(state.current.url);
      mb.classList.toggle('active', on);
      mb.textContent = on ? '✓ Saved' : '🔖 Save';
    }
    document.querySelectorAll('.saved-count').forEach((el) => {
      el.textContent = state.bookmarks.length || '';
      el.hidden = !state.bookmarks.length;
    });
  }

  // ------------------------------------------------------- chips on cards
  const BAIT_CLASS = { Low: 'bait-low', Medium: 'bait-med', High: 'bait-high' };
  function decorateCard(card) {
    const art = card._article;
    const chips = card.querySelector('.card-chips');
    if (!art || !chips) return;
    const a = getAnalysis(art.url);
    const parts = [];
    if (art.sources_count > 1) {
      parts.push(`<button type="button" class="chip chip-coverage" data-action="coverage"
        title="Compare how ${art.sources_count} outlets cover this story">🗞️ Covered by ${art.sources_count} sources</button>`);
    }
    const spot = art.lens?.blindspot;
    if (spot) {
      parts.push(`<button type="button" class="chip chip-lens" data-action="coverage"
        title="${spot === 'india' ? 'No international outlet has this story' : 'No Indian outlet has this India story'}">🔦 ${
        spot === 'india' ? 'Only Indian outlets' : 'Only international outlets'}</button>`);
    }
    const figures = art.compare?.numbers?.status;
    if (figures === 'conflict' || figures === 'varies') {
      parts.push(`<button type="button" class="chip chip-figures ${figures === 'conflict' ? 'is-conflict' : ''}" data-action="coverage"
        title="Outlets report different figures for this story">🔢 ${figures === 'conflict' ? 'Figures conflict' : 'Figures vary'}</button>`);
    }
    if (art.mood?.label === 'constructive') parts.push('<span class="chip chip-constructive">🌱 Constructive</span>');
    if (a?.clickbait) parts.push(`<span class="chip ${BAIT_CLASS[a.clickbait] || ''}">🎣 ${esc(a.clickbait)} clickbait</span>`);
    if (state.view === 'bookmarks' && getSaved(art.url)?.text) parts.push('<span class="chip chip-offline">📴 Offline</span>');
    chips.innerHTML = parts.join('');
    chips.hidden = !parts.length;
  }
  const decorateAll = () => document.querySelectorAll('.news-card').forEach(decorateCard);

  // ------------------------------------------- lead photos for image-less stories
  // Some feeds (Al Jazeera, a few DW items) carry no image. When such a card
  // nears the viewport we ask /api/image for the article's og:image (CDN-cached
  // for a day). The tinted placeholder stays until the photo has fully loaded.
  const imageMemo = new Map();      // url -> image url | null (this session)
  const imageQueue = [];
  let imageActive = 0;

  function pumpImages() {
    while (imageActive < 3 && imageQueue.length && navigator.onLine) {
      const { card, img } = imageQueue.shift();
      const art = card._article;
      if (!art || !img.isConnected) continue;
      imageActive += 1;
      const known = imageMemo.has(art.url)
        ? Promise.resolve(imageMemo.get(art.url))
        : fetch(`/api/image?url=${encodeURIComponent(art.url)}`)
          .then((r) => (r.ok ? r.json() : {})).then((d) => d.image || null).catch(() => null);
      known.then((src) => {
        imageMemo.set(art.url, src);
        const url = safeUrl(src);
        if (!url) return;
        const probe = new Image();
        probe.decoding = 'async';
        probe.onload = () => {
          if (probe.naturalWidth < 40) return;      // tracking pixel / spacer
          art.urlToImage = url;                     // modal, saved list and player reuse it
          img.src = url;
        };
        probe.src = url;
      }).finally(() => { imageActive -= 1; pumpImages(); });
    }
  }

  const imageObserver = 'IntersectionObserver' in window
    ? new IntersectionObserver((entries) => {
      entries.forEach((entry) => {
        if (!entry.isIntersecting) return;
        imageObserver.unobserve(entry.target);
        imageQueue.push({ card: entry.target, img: entry.target.querySelector('.news-image') });
      });
      pumpImages();
    }, { rootMargin: '300px 0px' })
    : null;

  // -------------------------------------------------------------- rendering
  function cardInner(art, featured) {
    const fallback = placeholder(art.source?.name);
    const img = safeUrl(art.urlToImage) || fallback;
    const imageBlock = `
      <div class="news-image-wrapper ${featured ? 'h-100' : ''}">
        <button class="bookmark-btn" type="button" aria-label="Save story for offline reading" aria-pressed="false">🔖</button>
        <img src="${esc(img)}" class="news-image" alt="" decoding="async"
             ${featured ? 'fetchpriority="high"' : 'loading="lazy"'} width="800" height="450">
        <span class="card-badge">${esc(art.source?.name || 'News')}</span>
        ${featured ? '<span class="trending-badge">Top Story</span>' : ''}
        <div class="card-chips" hidden></div>
      </div>`;
    const analyzeBtn = `<button class="btn btn-sm btn-ai w-100 py-2" data-action="analyze" type="button" aria-label="Analyze: ${esc(art.title || 'this story')}">🔍 Analyze</button>`;
    if (featured) {
      return `${imageBlock}
        <div class="featured-content">
          <h2 class="display-5 fw-bold mb-3"><button type="button" class="card-open">${esc(art.title)}</button></h2>
          <p class="opacity-75 mb-4 fs-5 d-none d-md-block">${esc(art.description || '')}</p>
          <div class="d-flex justify-content-between align-items-center gap-3">
            <span class="small opacity-75">${esc(timeAgo(art.publishedAt))}</span>
            <div class="d-flex gap-2 featured-actions">${analyzeBtn}<span class="btn btn-premium">Read</span></div>
          </div>
        </div>`;
    }
    return `${imageBlock}
      <div class="card-body p-4 d-flex flex-column">
        <h5 class="card-title"><button type="button" class="card-open">${esc(art.title)}</button></h5>
        <p class="card-text mb-4">${esc(art.description || '')}</p>
        <div class="mt-auto">
          <div class="d-flex justify-content-between align-items-center mb-3">
            <span class="small opacity-50">${esc(timeAgo(art.publishedAt))}</span>
            <span class="btn btn-premium btn-sm">Read</span>
          </div>${analyzeBtn}
        </div>
      </div>`;
  }

  function buildCard(art, { featured = false, idx = 0 } = {}) {
    const card = document.createElement('article');
    card.className = featured ? 'news-card featured-card' : 'news-card h-100';
    // The headline is the keyboard/screen-reader control (a real <button>); a
    // click anywhere on the card still opens it. A card that was itself a
    // button nested the bookmark/analyze buttons inside another control.
    card.innerHTML = cardInner(art, featured);
    card._article = art;

    const img = card.querySelector('.news-image');
    const markLoaded = () => img.classList.add('loaded');
    const usePlaceholder = () => { img.src = placeholder(art.source?.name); markLoaded(); };
    // A "photo" under 40px is a tracking pixel or spacer the server didn't recognise.
    const check = () => (img.naturalWidth && img.naturalWidth < 40 && !img.src.startsWith('data:') ? usePlaceholder() : markLoaded());
    img.addEventListener('load', check);
    img.addEventListener('error', usePlaceholder, { once: true });
    if (img.complete && img.naturalWidth) check();
    if (!safeUrl(art.urlToImage) && !art.demo && imageObserver) imageObserver.observe(card);
    decorateCard(card);

    const wrap = document.createElement('div');
    if (featured) {
      wrap.className = 'row mb-5 fade-in-up';
      wrap.innerHTML = '<div class="col-12"></div>';
      wrap.firstChild.appendChild(card);
    } else {
      wrap.className = 'col-md-6 col-lg-4 mb-3 fade-in-up feed-col';
      wrap.style.animationDelay = `${Math.min(idx, 9) * 0.04}s`;
      wrap.appendChild(card);
    }
    return wrap;
  }

  // Constructive filter: hide "heavy" stories, lift constructive ones (stable order).
  function applyFilter(articles) {
    if (!state.constructive) return articles.slice();
    const rank = { constructive: 0, neutral: 1 };
    return articles.filter((a) => a.mood?.label !== 'heavy')
      .map((a, i) => [a, i])
      .sort((x, y) => (rank[x[0].mood?.label] ?? 1) - (rank[y[0].mood?.label] ?? 1) || x[1] - y[1])
      .map(([a]) => a);
  }

  function renderMood() {
    const el = document.getElementById('moodGauge');
    if (!el) return;
    // Stories loaded on this page (drives the "N hidden" note for the filter).
    const loaded = { constructive: 0, neutral: 0, heavy: 0 };
    state.feed.forEach((a) => { loaded[a.mood?.label || 'neutral'] += 1; });
    // The gauge describes the whole section: use the server's totals across every
    // story it fetched (e.g. 60), not just the first page on screen (20).
    // Saved stories have no server summary, so they're counted locally.
    const note = document.getElementById('filterNote');
    if (note) {
      const hidden = state.constructive ? loaded.heavy : 0;
      note.hidden = !hidden;
      note.textContent = hidden ? `${hidden} heavy ${hidden === 1 ? 'story' : 'stories'} hidden` : '';
    }
    const server = state.view !== 'bookmarks' && state.mood?.total ? state.mood : null;
    const counts = server || loaded;
    const total = server ? server.total : state.feed.length;
    el.hidden = !total;
    if (!total) return;
    const index = server && Number.isFinite(server.index)
      ? server.index
      : Math.round(50 + 50 * (counts.constructive - counts.heavy) / total);
    const label = index >= 60 ? 'Upbeat' : index >= 45 ? 'Balanced' : index >= 30 ? 'Tense' : 'Heavy';
    el.querySelector('.mood-index').textContent = index;
    el.querySelector('.mood-label').textContent = label;
    el.querySelector('.mood-needle').style.left = `${Math.max(3, Math.min(97, index))}%`;
    el.querySelector('.mood-detail').textContent =
      `🌱 ${counts.constructive} constructive · ⚖️ ${counts.neutral} neutral · ⛈️ ${counts.heavy} heavy`;
    el.title = `Global Mood ${index}/100 across ${total} stories (keyword scoring, no AI)`;
  }

  function renderFeed(headingText) {
    const hero = document.getElementById('hero-section');
    const grid = document.getElementById('news-grid');
    const h1 = document.getElementById('feed-heading');
    if (headingText && h1) h1.textContent = headingText;
    state.visible = applyFilter(state.feed);
    hero.innerHTML = '';
    grid.innerHTML = '';

    if (state.visible.length) {
      hero.appendChild(buildCard(state.visible[0], { featured: true }));
      const frag = document.createDocumentFragment();
      state.visible.slice(1).forEach((a, i) => frag.appendChild(buildCard(a, { idx: i })));
      grid.appendChild(frag);
    } else {
      const msg = state.view === 'bookmarks'
        ? ['No saved stories yet', 'Tap 🔖 on any story to build your Commute playlist.']
        : state.constructive && state.feed.length
          ? ['Nothing constructive here right now', 'Try Science or Technology, or switch the 🌱 filter off.']
          : ['Feed quiet', 'No stories found. Try another section or search.'];
      grid.innerHTML = `<div class="col-12 text-center py-5 glass rounded-4" id="empty-state">
        <h3 class="fw-bold">${msg[0]}</h3><p class="opacity-50 mb-0">${msg[1]}</p></div>`;
    }

    const lm = document.getElementById('load-more-btn');
    if (lm) {
      lm.classList.toggle('d-none', !state.hasMore || state.view === 'bookmarks');
      lm.disabled = false; lm.textContent = 'Discover More'; lm.classList.remove('opacity-50');
    }
    document.querySelectorAll('.category-link').forEach((l) => {
      l.classList.toggle('active', state.view === 'feed' && l.dataset.category === state.category);
    });
    syncBookmarkUI();
    renderMood();
    document.dispatchEvent(new CustomEvent('nf:feed-rendered'));
  }

  function appendFeed(articles) {
    state.feed.push(...articles);
    const grid = document.getElementById('news-grid');
    const frag = document.createDocumentFragment();
    applyFilter(articles).forEach((a, i) => { state.visible.push(a); frag.appendChild(buildCard(a, { idx: i })); });
    grid.appendChild(frag);
    syncBookmarkUI();
    renderMood();
    document.dispatchEvent(new CustomEvent('nf:feed-rendered'));
  }

  function setConstructive(on) {
    state.constructive = on;
    store.set('pref_constructive', on);
    const t = document.getElementById('constructiveToggle');
    if (t) { t.checked = on; t.closest('.constructive-switch')?.classList.toggle('on', on); }
    renderFeed();
  }

  // ------------------------------------------------------------- navigation
  function setLoading(on) {
    document.body.classList.toggle('navigating', on);
    if (!on) document.body.classList.add('loaded');
  }

  async function getJSON(url) {
    const res = await fetch(url);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return res.json();
  }

  function applyPayload(data) {
    const note = document.getElementById('feedNote');
    if (note) { note.textContent = data.note || ''; note.hidden = !data.note; }
    state.feed = data.articles || [];
    state.hasMore = !!data.has_more;
    state.mood = data.mood || null;
    renderFeed(data.heading);
  }

  async function navigateTo(category, { push = true } = {}) {
    state.view = 'feed'; state.category = category; state.keyword = ''; state.page = 1;
    const cacheKey = `feed_${category}`;
    const cached = store.get(cacheKey);
    if (cached) applyPayload(cached);
    else {
      setLoading(true);
      try {
        const data = await getJSON(`/?category=${encodeURIComponent(category)}&ajax=1`);
        if (!data.demo) store.set(cacheKey, data, FEED_TTL);
        applyPayload(data);
      } catch { toast('The news engine is stalling. Please try again.'); }
      finally { setLoading(false); }
    }
    if (push) history.pushState({ category }, '', `/?category=${encodeURIComponent(category)}`);
    window.scrollTo({ top: 0 });
  }

  async function performSearch(keyword) {
    state.view = 'search'; state.keyword = keyword; state.page = 1;
    setLoading(true);
    try { applyPayload(await getJSON(`/api/search?q=${encodeURIComponent(keyword)}`)); }
    catch { toast('Search failed. Please try again.'); }
    finally { setLoading(false); window.scrollTo({ top: 0 }); }
  }

  function showBookmarks({ push = true } = {}) {
    state.view = 'bookmarks'; state.keyword = ''; state.hasMore = false; state.mood = null;
    const note = document.getElementById('feedNote');
    if (note) note.hidden = true;
    state.feed = state.bookmarks.slice().reverse();
    renderFeed('Your Saved Stories');
    if (push) history.pushState({ view: 'bookmarks' }, '', '/bookmarks');
    window.scrollTo({ top: 0 });
  }

  async function loadMore() {
    const btn = document.getElementById('load-more-btn');
    btn.disabled = true;
    btn.innerHTML = '<span class="spinner-border spinner-border-sm me-2"></span>Syncing...';
    state.page += 1;
    const url = state.view === 'search'
      ? `/api/search?q=${encodeURIComponent(state.keyword)}&page=${state.page}`
      : `/?category=${encodeURIComponent(state.category)}&page=${state.page}&ajax=1`;
    try {
      const data = await getJSON(url);
      state.hasMore = !!data.has_more;
      if (data.articles?.length) appendFeed(data.articles);
      btn.disabled = false; btn.textContent = 'Discover More';
      btn.classList.toggle('d-none', !state.hasMore);
    } catch {
      state.page -= 1;
      toast('Sync failed. Check connection.');
      btn.disabled = false; btn.textContent = 'Retry';
    }
  }

  // ------------------------------------------------------------------ modal
  let modal;
  function openArticle(article, { analyze = false, focus = null } = {}) {
    state.current = article;
    const $ = (id) => document.getElementById(id);
    $('modalTitle').textContent = article.title || '';
    $('modalSource').textContent = article.source?.name || '';
    $('modalDescription').textContent = article.description || 'Open the original story for the full report.';
    const content = (article.content || '').split('[+')[0].trim();
    $('modalContent').textContent = content && !article.description?.includes(content.slice(0, 40)) ? content : '';
    $('modalTime').textContent = timeAgo(article.publishedAt);
    $('modalUrl').href = safeUrl(article.url, '#');

    const img = $('modalImage');
    const src = safeUrl(article.urlToImage);
    img.classList.toggle('d-none', !src);
    if (src) img.src = src;

    syncBookmarkUI();
    document.dispatchEvent(new CustomEvent('nf:article-open', { detail: { article, analyze } }));
    modal = modal || new bootstrap.Modal($('articleModal'));
    modal.show();
    const body = document.querySelector('#articleModal .modal-body');
    if (focus) {
      const target = document.getElementById(focus === 'coverage' ? 'coverageSection' : focus);
      setTimeout(() => target && !target.hidden && target.scrollIntoView({ behavior: 'smooth', block: 'start' }), 350);
    } else if (body) body.scrollTop = 0;
  }

  // ------------------------------------------------------------------ wiring
  function initialFeed() {
    let data = {};
    try { data = JSON.parse(document.getElementById('initial-data')?.textContent || '{}'); } catch { /* default */ }
    if (!document.getElementById('news-grid')) { document.body.classList.add('loaded'); return; }   // Current Affairs page
    // The Saved page, or any page served from the offline shell, shows the reading list.
    if (location.pathname === '/bookmarks' || data.view === 'bookmarks'
        || (!navigator.onLine && !(data.articles || []).length)) showBookmarks({ push: false });
    else {
      if (data.section && !data.demo) store.set(`feed_${data.section}`, data, FEED_TTL);
      state.view = data.section ? 'feed' : 'search';
      state.keyword = new URLSearchParams(location.search).get('q') || '';
      applyPayload(data);
    }
    document.body.classList.add('loaded');
  }

  // ------------------------------------------------------------------ offline
  function setOffline(off) {
    document.body.classList.toggle('is-offline', off);
    if (off) toast("You're offline: your Saved stories still work.", false);
  }
  window.addEventListener('offline', () => setOffline(true));
  window.addEventListener('online', () => { setOffline(false); toast('Back online', false); });
  if ('serviceWorker' in navigator && location.protocol !== 'file:') {
    window.addEventListener('load', () => navigator.serviceWorker.register('/sw.js').catch(() => {}));
  }

  document.addEventListener('DOMContentLoaded', () => {
    applyTheme();
    if (!navigator.onLine) document.body.classList.add('is-offline');
    const dateEl = document.getElementById('current-date');
    if (dateEl) dateEl.textContent = new Date().toLocaleDateString(undefined, { weekday: 'long', month: 'long', day: 'numeric' });
    const toggle = document.getElementById('constructiveToggle');
    if (toggle) {
      toggle.checked = state.constructive;
      toggle.closest('.constructive-switch')?.classList.toggle('on', state.constructive);
      toggle.addEventListener('change', () => setConstructive(toggle.checked));
    }
    initialFeed();

    document.addEventListener('click', (e) => {
      const link = e.target.closest('.category-link[data-category], .navbar-brand');
      // Pages without a feed (Current Affairs) follow the link normally.
      if (link && document.getElementById('news-grid') && !e.ctrlKey && !e.shiftKey && !e.metaKey) {
        e.preventDefault();
        navigateTo(link.dataset.category || 'top');
        return;
      }
      const card = e.target.closest('.news-card');
      if (!card || !card._article) return;
      if (e.target.closest('.bookmark-btn')) { e.stopPropagation(); toggleBookmark(card._article); return; }
      if (e.target.closest('[data-action="analyze"]')) { e.stopPropagation(); openArticle(card._article, { analyze: true }); return; }
      if (e.target.closest('[data-action="coverage"]')) { e.stopPropagation(); openArticle(card._article, { focus: 'coverage' }); return; }
      openArticle(card._article);
    });

    document.getElementById('search-form')?.addEventListener('submit', (e) => {
      e.preventDefault();
      const kw = e.currentTarget.querySelector('input').value.trim();
      if (!kw) return;
      // A question ("What is happening with interest rates?") is a job for
      // meaning-based search; keyword search would come back empty.
      if (window.NF?.semantic && window.NFSemanticCore?.looksLikeQuestion(kw)) { window.NF.semantic.openPanel(kw); return; }
      performSearch(kw);
    });
    document.getElementById('theme-icon')?.addEventListener('click', toggleTheme);
    // Escape must close the open dialog even when focus fell to <body>: a button
    // disabled while it works (Analyze, Ask) drops focus, and Bootstrap only
    // hears Escape from inside the dialog.
    document.addEventListener('keydown', (e) => {
      if (e.key !== 'Escape' || document.activeElement !== document.body) return;
      const open = [...document.querySelectorAll('.modal.show')].pop();
      if (open && window.bootstrap) bootstrap.Modal.getInstance(open)?.hide();
    });
    // Phones: the two-row navbar would cover ~20% of the screen while reading.
    // Slide it away when scrolling down; bring it back on any scroll up.
    const nav = document.querySelector('nav.navbar');
    let lastY = window.scrollY;
    let ticking = false;
    window.addEventListener('scroll', () => {
      if (ticking || !nav) return;
      ticking = true;
      requestAnimationFrame(() => {
        const y = window.scrollY;
        const phone = window.innerWidth < 768;
        const typing = nav.contains(document.activeElement);
        if (!phone || typing || y < 120 || y < lastY - 4) nav.classList.remove('nav-hidden');
        else if (y > lastY + 4) nav.classList.add('nav-hidden');
        lastY = y;
        ticking = false;
      });
    }, { passive: true });
    document.querySelectorAll('[data-nav="bookmarks"]').forEach((b) => b.addEventListener('click', (e) => {
      e.preventDefault();
      if (document.getElementById('news-grid')) showBookmarks(); else location.href = '/bookmarks';
    }));
    document.getElementById('load-more-btn')?.addEventListener('click', loadMore);
    document.getElementById('modalBookmarkBtn')?.addEventListener('click', () => state.current && toggleBookmark(state.current));
    document.addEventListener('nf:analysis', decorateAll);
  });

  window.addEventListener('popstate', (e) => {
    if (e.state?.view === 'bookmarks') showBookmarks({ push: false });
    else navigateTo(e.state?.category || new URLSearchParams(location.search).get('category') || 'top', { push: false });
  });

  window.NF = {
    state, store, api, slim, esc, safeUrl, hash, timeAgo, toast, modeLabel,
    openArticle, isBookmarked, getAnalysis, setAnalysis, getSaved, savedKey, decorateAll, DAY,
  };
})();

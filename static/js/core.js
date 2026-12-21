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
    if (btn) btn.innerHTML = `<svg class="ic" aria-hidden="true"><use href="#i-${state.theme === 'dark' ? 'sun' : 'moon'}"/></svg>`;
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
      mb.lastElementChild.textContent = on ? 'Saved' : 'Save';
    }
    document.querySelectorAll('.saved-count').forEach((el) => {
      el.textContent = state.bookmarks.length || '';
      el.hidden = !state.bookmarks.length;
    });
  }

  // ------------------------------------------------------- chips on cards
  const BAIT_CLASS = { Low: 'bait-low', Medium: 'bait-med', High: 'bait-high' };
  // The coverage bar already shows who covered a story and any blindspot, so
  // the chips left are things the bar can't say, in plain coloured text.
  function decorateCard(card) {
    const art = card._article;
    const chips = card.querySelector('.card-chips');
    if (!art || !chips) return;
    const a = getAnalysis(art.url);
    const parts = [];
    const numbers = art.compare?.numbers;
    if (numbers?.status === 'conflict' || numbers?.status === 'varies') {
      const figs = [...new Set((numbers.metrics?.[0]?.reports || []).map((r) => r.figure))].slice(0, 3);
      const verb = numbers.status === 'conflict' ? 'Figures differ' : 'Figures vary';
      parts.push(`<button type="button" class="chip chip-figures ${numbers.status === 'conflict' ? 'is-conflict' : ''}" data-action="coverage"
        title="Outlets report different figures for this story">${verb}${figs.length > 1 ? `: ${esc(figs.join(' vs '))}` : ''}</button>`);
    }
    if (art.mood?.label === 'constructive') parts.push('<span class="chip chip-constructive">Constructive</span>');
    if (a?.clickbait) parts.push(`<span class="chip ${BAIT_CLASS[a.clickbait] || ''}">${esc(a.clickbait)} clickbait</span>`);
    if (state.view === 'bookmarks' && getSaved(art.url)?.text) parts.push('<span class="chip chip-offline">Saved offline</span>');
    chips.innerHTML = parts.join('');
    chips.hidden = !parts.length;
  }
  const decorateAll = () => document.querySelectorAll('.news-card').forEach(decorateCard);

  // ------------------------------------------- lead photos for image-less stories
  // Some feeds (Al Jazeera, a few DW items) carry no image. When such a card
  // nears the viewport we ask /api/image for the article's og:image (CDN-cached
  // for a day). The card stays text-only until the photo has fully loaded.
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
  /* The coverage bar: one segment per outlet that reported the story, Indian
   * outlets (saffron) left of the notch, international (sea blue) right of it.
   * A side nobody covered is a dashed gap, so a blindspot shows at a glance.
   * It is the app's signature: data, not decoration (services/lens.py). */
  function coverageBar(art) {
    const lens = art.lens || {};
    const india = lens.india || [];
    const world = lens.world || [];
    const n = Math.max(art.sources_count || 1, india.length + world.length, 1);
    const other = Math.max(0, n - india.length - world.length);   // outlets we don't tag (e.g. GDELT)
    const seg = (cls, name) => `<i class="seg ${cls}" title="${esc(name)}"></i>`;
    const side = (names, cls, empty) => (names.length
      ? names.map((x) => seg(cls, x)).join('')
      : (empty ? `<i class="seg seg-gap" title="${empty}"></i>` : ''));
    const spot = lens.blindspot;
    let label;
    if (spot === 'india') label = 'Only Indian outlets';
    else if (spot === 'world') label = 'Only international outlets';
    else if (india.length && world.length) label = `${india.length} Indian, ${world.length} international`;
    else if (n > 1) label = `${n} outlets`;
    else label = `${esc(art.source?.name || 'One outlet')} only`;
    const bar = `<span class="cov-track" aria-hidden="true">${
      side(india, 'seg-in', spot === 'world' ? 'No Indian outlet' : '')}<i class="cov-notch"></i>${
      side(world, 'seg-world', spot === 'india' ? 'No international outlet' : '')}${
      Array.from({ length: other }, () => seg('seg-other', 'Other outlet')).join('')}</span>`;
    const names = [...india, ...world].join(', ') || art.source?.name || '';
    if (n > 1 || spot) {
      return `<button type="button" class="cov-bar ${spot ? 'chip-lens is-blindspot' : ''}" data-action="coverage"
        aria-label="${esc(label)}: ${esc(names)}. Compare their coverage">${bar}<span class="cov-label">${label}</span></button>`;
    }
    return `<span class="cov-bar is-single">${bar}<span class="cov-label">${label}</span></span>`;
  }

  function metaLine(art) {
    return `<p class="card-meta"><span class="card-source">${esc(art.source?.name || 'News')}</span>
      <time datetime="${esc(art.publishedAt || '')}">${esc(timeAgo(art.publishedAt))}</time></p>`;
  }

  function cardInner(art, variant) {
    const real = safeUrl(art.urlToImage);
    const image = `<figure class="news-image-wrapper" ${real ? '' : 'data-empty'}>
        <img src="${esc(real || '')}" class="news-image" alt="" decoding="async"
             ${variant === 'lead' ? 'fetchpriority="high"' : 'loading="lazy"'} width="800" height="450">
      </figure>`;
    const actions = `<div class="card-actions">
        <button class="bookmark-btn" type="button" aria-label="Save story for offline reading" aria-pressed="false"><svg class="ic" aria-hidden="true"><use href="#i-save"/></svg></button>
        <button class="card-analyze" data-action="analyze" type="button" aria-label="Analyze: ${esc(art.title || 'this story')}">Analyze</button>
      </div>`;
    const heading = variant === 'lead' ? 'h2' : 'h3';
    const dek = variant === 'row' ? '' : `<p class="card-text">${esc(art.description || '')}</p>`;
    return `
      <div class="card-copy">
        ${metaLine(art)}
        <${heading} class="card-title"><button type="button" class="card-open">${esc(art.title)}</button></${heading}>
        ${dek}
        <div class="card-signals">${coverageBar(art)}<div class="card-chips" hidden></div></div>
        ${actions}
      </div>
      ${image}`;
  }

  function buildCard(art, { variant = 'row', idx = 0 } = {}) {
    const card = document.createElement('article');
    card.className = `news-card card-${variant}${variant === 'lead' ? ' featured-card' : ''}`;
    // The headline is the keyboard/screen-reader control (a real <button>); a
    // click anywhere on the card still opens it.
    card.innerHTML = cardInner(art, variant);
    card._article = art;

    const img = card.querySelector('.news-image');
    const fig = card.querySelector('.news-image-wrapper');
    // No photo: the card is typographic. A photo that fails or is a tracking
    // pixel leaves it that way instead of showing a placeholder.
    const hide = () => { fig.setAttribute('data-empty', ''); img.removeAttribute('src'); };
    const check = () => {
      if (img.naturalWidth && img.naturalWidth < 40) hide();
      else if (img.naturalWidth) { fig.removeAttribute('data-empty'); img.classList.add('loaded'); }
    };
    img.addEventListener('load', check);
    img.addEventListener('error', () => { if (img.getAttribute('src')) hide(); });
    if (!img.getAttribute('src')) img.removeAttribute('src');
    else if (img.complete) check();
    if (!safeUrl(art.urlToImage) && !art.demo && imageObserver) imageObserver.observe(card);
    decorateCard(card);

    const wrap = document.createElement('div');
    wrap.className = `feed-item feed-${variant}`;
    if (variant === 'row') wrap.classList.add('feed-col');
    wrap.appendChild(card);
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
    const pct = (n) => `${(100 * n) / total}%`;
    el.querySelector('.mood-c').style.width = pct(counts.constructive);
    el.querySelector('.mood-n').style.width = pct(counts.neutral);
    el.querySelector('.mood-h').style.width = pct(counts.heavy);
    el.querySelector('.mood-detail').textContent =
      `${counts.constructive} constructive, ${counts.neutral} neutral, ${counts.heavy} heavy`;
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
      hero.appendChild(buildCard(state.visible[0], { variant: 'lead' }));
      const frag = document.createDocumentFragment();
      const seconds = document.createElement('div');
      seconds.className = 'feed-seconds';
      state.visible.slice(1, 3).forEach((a, i) => seconds.appendChild(buildCard(a, { variant: 'second', idx: i })));
      if (seconds.childElementCount) frag.appendChild(seconds);
      const rest = state.visible.slice(3);
      if (rest.length) {
        const list = document.createElement('div');
        list.className = 'feed-list';
        rest.forEach((a, i) => list.appendChild(buildCard(a, { variant: 'row', idx: i })));
        frag.appendChild(list);
      }
      grid.appendChild(frag);
    } else {
      const msg = state.view === 'bookmarks'
        ? ['No saved stories yet', 'Tap the save button on any story to build your Commute playlist.']
        : state.constructive && state.feed.length
          ? ['Nothing constructive here right now', 'Try Science or Technology, or switch the 🌱 filter off.']
          : ['Feed quiet', 'No stories found. Try another section or search.'];
      grid.innerHTML = `<div class="empty-state" id="empty-state">
        <h3>${msg[0]}</h3><p>${msg[1]}</p></div>`;
    }

    const lm = document.getElementById('load-more-btn');
    if (lm) {
      lm.classList.toggle('d-none', !state.hasMore || state.view === 'bookmarks');
      lm.disabled = false; lm.textContent = 'Load more stories'; lm.classList.remove('opacity-50');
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
    let list = grid.querySelector('.feed-list');
    if (!list) { list = document.createElement('div'); list.className = 'feed-list'; grid.appendChild(list); }
    const frag = document.createDocumentFragment();
    applyFilter(articles).forEach((a, i) => { state.visible.push(a); frag.appendChild(buildCard(a, { variant: 'row', idx: i })); });
    list.appendChild(frag);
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
      btn.disabled = false; btn.textContent = 'Load more stories';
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

  // Keep the 30-day archive topped up: once per visit, after everything has
  // loaded, ask the server to snapshot the feeds if the archive is over an hour
  // old. The server does it at most once an hour; nobody waits on the answer.
  window.addEventListener('load', () => {
    try {
      if (sessionStorage.getItem('nf-archive-tick')) return;
      sessionStorage.setItem('nf-archive-tick', '1');
    } catch (_) { /* private mode: still fine to ask once */ }
    setTimeout(() => {
      fetch('/api/archive/refresh', { method: 'POST', keepalive: true }).catch(() => {});
    }, 3000);
  });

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

/* NewsFlash X — core: state, storage, feed rendering, navigation, modal, summaries.
 * Feature modules (perspective.js, ask.js, commute.js) hook in through window.NF
 * and the `nf:article-open` / `nf:feed-rendered` DOM events. */
(() => {
  'use strict';

  const CACHE_TTL = 10 * 60 * 1000;
  const CATEGORY_CACHE_PREFIX = 'cache_';
  const PLACEHOLDER = 'data:image/svg+xml;utf8,' + encodeURIComponent(
    `<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="600" viewBox="0 0 1200 600">
      <defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
        <stop offset="0" stop-color="#6366f1"/><stop offset="1" stop-color="#8b5cf6"/></linearGradient></defs>
      <rect width="1200" height="600" fill="url(#g)"/>
      <circle cx="980" cy="120" r="220" fill="rgba(255,255,255,.08)"/><circle cx="180" cy="520" r="160" fill="rgba(255,255,255,.06)"/>
    </svg>`);

  // ---------------------------------------------------------------- utilities
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  const safeUrl = (u, fallback = '') => {
    try {
      const url = new URL(u, location.href);
      return ['http:', 'https:'].includes(url.protocol) ? url.href : fallback;
    } catch { return fallback; }
  };

  const hash = (str) => { // cyrb53 — short, stable keys for LocalStorage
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
    if (!dateString) return 'Just now';
    const seconds = Math.floor((Date.now() - new Date(dateString)) / 1000);
    if (seconds < 60) return 'Just now';
    if (seconds < 3600) return Math.floor(seconds / 60) + 'm ago';
    if (seconds < 86400) return Math.floor(seconds / 3600) + 'h ago';
    return Math.floor(seconds / 86400) + 'd ago';
  };

  // LocalStorage wrapper: JSON in/out, never throws, frees space when full.
  const store = {
    get(key, fallback = null) {
      try { const v = localStorage.getItem(key); return v === null ? fallback : JSON.parse(v); }
      catch { return fallback; }
    },
    set(key, value) {
      const data = JSON.stringify(value);
      try { localStorage.setItem(key, data); return true; }
      catch {
        // Quota hit: drop disposable caches (feeds first, then AI outputs) and retry once.
        for (const prefix of [CATEGORY_CACHE_PREFIX, 'brief_', 'summary_', 'p360_']) {
          Object.keys(localStorage).filter((k) => k.startsWith(prefix)).forEach((k) => localStorage.removeItem(k));
          try { localStorage.setItem(key, data); return true; } catch { /* keep freeing */ }
        }
        return false;
      }
    },
    remove(key) { try { localStorage.removeItem(key); } catch { /* ignore */ } },
  };

  // Migrate the v1 bookmark/summary format (plain strings) transparently.
  const legacyBookmarks = (() => { try { return JSON.parse(localStorage.getItem('bookmarks') || '[]'); } catch { return []; } })();

  const state = {
    bookmarks: Array.isArray(legacyBookmarks) ? legacyBookmarks : [],
    theme: localStorage.getItem('theme') || 'light',
    feed: [],            // articles currently on screen
    page: 1,
    category: document.body.dataset.category || 'general',
    keyword: '',
    view: 'feed',        // 'feed' | 'bookmarks'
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

  // Strip fields the server doesn't need before POSTing an article.
  const slim = (a) => ({
    title: a.title, url: a.url, source: { name: a.source?.name || '' },
    description: a.description || '', content: a.content || '', demo: !!a.demo,
  });

  async function api(path, body) {
    const res = await fetch(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
    return data;
  }

  const modeLabel = (mode, fullText) => {
    if (mode === 'ai') return fullText ? 'AI · read the full article' : 'AI · from headline & standfirst';
    if (mode === 'fallback') return 'AI unavailable · offline estimate';
    return 'Demo mode · add GEMINI_API_KEY for AI';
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
    else { state.bookmarks.push(article); toast('Saved to bookmarks', false); }
    store.set('bookmarks', state.bookmarks);
    syncBookmarkUI();
    if (state.view === 'bookmarks') renderFeed(state.bookmarks, 'Your Saved Stories', { hideLoadMore: true });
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
    if (mb && state.current) mb.classList.toggle('active', isBookmarked(state.current.url));
  }

  // -------------------------------------------------------------- rendering
  function cardInner(art, featured) {
    const img = safeUrl(art.urlToImage, PLACEHOLDER) || PLACEHOLDER;
    const actions = `
      <button class="btn btn-sm btn-ai w-100 py-2 ${featured ? 'mb-2' : ''}" data-action="summary" type="button">
        <span class="ai-spinner"></span><span class="btn-text">✨ AI Summary</span>
      </button>
      <div class="summary-container"><p class="summary-text"></p></div>`;
    const imageBlock = `
      <div class="news-image-wrapper ${featured ? 'h-100' : ''}">
        <button class="bookmark-btn" type="button" aria-label="Bookmark story" aria-pressed="false">🔖</button>
        <img src="${esc(img)}" class="news-image" alt="" loading="${featured ? 'eager' : 'lazy'}">
        <span class="card-badge">${esc(art.source?.name || 'News')}</span>
        ${featured ? '<span class="trending-badge">Top Story</span>' : ''}
        <span class="tone-chip" hidden></span>
      </div>`;
    if (featured) {
      return `${imageBlock}
        <div class="featured-content">
          <h2 class="display-5 fw-bold mb-3">${esc(art.title)}</h2>
          <p class="opacity-75 mb-4 fs-5 d-none d-md-block">${esc(art.description || '')}</p>
          <div class="mt-auto">
            <div class="d-flex justify-content-between align-items-center mb-3">
              <span class="small opacity-50">${esc(timeAgo(art.publishedAt))}</span>
              <span class="btn btn-premium">Read Full Story</span>
            </div>${actions}
          </div>
        </div>`;
    }
    return `${imageBlock}
      <div class="card-body p-4 d-flex flex-column">
        <h5 class="card-title">${esc(art.title)}</h5>
        <p class="card-text mb-4">${esc(art.description || '')}</p>
        <div class="mt-auto">
          <div class="d-flex justify-content-between align-items-center mb-3">
            <span class="small opacity-50">${esc(timeAgo(art.publishedAt))}</span>
            <span class="btn btn-premium btn-sm">Read Article</span>
          </div>${actions}
        </div>
      </div>`;
  }

  function buildCard(art, { featured = false, idx = 0 } = {}) {
    const card = document.createElement('article');
    card.className = featured ? 'news-card featured-card shadow-lg' : 'news-card shadow-sm h-100';
    card.tabIndex = 0;
    card.setAttribute('role', 'button');
    card.setAttribute('aria-label', art.title || 'Open story');
    card.innerHTML = cardInner(art, featured);
    card._article = art;

    const img = card.querySelector('.news-image');
    const markLoaded = () => img.classList.add('loaded');
    img.addEventListener('load', markLoaded);
    img.addEventListener('error', () => { if (img.src !== PLACEHOLDER) img.src = PLACEHOLDER; markLoaded(); });
    if (img.complete) markLoaded();

    const cached = store.get(`summary_${art.url}`);
    if (cached) showCardSummary(card, typeof cached === 'string' ? cached : cached.summary);

    if (featured) {
      const row = document.createElement('div');
      row.className = 'row mb-5 fade-in-up';
      row.innerHTML = '<div class="col-12"></div>';
      row.firstChild.appendChild(card);
      return row;
    }
    const col = document.createElement('div');
    col.className = 'col-md-6 col-lg-4 mb-3 fade-in-up';
    col.style.animationDelay = `${Math.min(idx, 12) * 0.05}s`;
    col.appendChild(card);
    return col;
  }

  function renderFeed(articles, heading, { hideLoadMore = false } = {}) {
    const hero = document.getElementById('hero-section');
    const grid = document.getElementById('news-grid');
    const h1 = document.getElementById('feed-heading');
    if (h1) h1.textContent = heading;
    state.feed = articles.slice();
    hero.innerHTML = '';
    grid.innerHTML = '';

    if (articles.length) {
      hero.appendChild(buildCard(articles[0], { featured: true }));
      articles.slice(1).forEach((a, i) => grid.appendChild(buildCard(a, { idx: i })));
    } else {
      grid.innerHTML = `<div class="col-12 text-center py-5 glass rounded-4" id="empty-state">
        <h3 class="fw-bold">${state.view === 'bookmarks' ? 'No saved stories yet' : 'Feed quiet'}</h3>
        <p class="opacity-50 mb-0">${state.view === 'bookmarks'
          ? 'Tap 🔖 on any story to build your Commute Mode playlist.'
          : 'No stories found. Try another category or search.'}</p></div>`;
    }

    const lm = document.getElementById('load-more-btn');
    if (lm) {
      lm.classList.toggle('d-none', hideLoadMore || !articles.length);
      lm.disabled = false; lm.textContent = 'Discover More'; lm.classList.remove('opacity-50');
    }
    document.querySelectorAll('.category-link').forEach((l) => {
      l.classList.toggle('active', state.view === 'feed' && !state.keyword && l.dataset.category === state.category);
    });
    syncBookmarkUI();
    document.dispatchEvent(new CustomEvent('nf:feed-rendered'));
  }

  function appendFeed(articles) {
    const grid = document.getElementById('news-grid');
    articles.forEach((a, i) => grid.appendChild(buildCard(a, { idx: i })));
    state.feed.push(...articles);
    syncBookmarkUI();
    document.dispatchEvent(new CustomEvent('nf:feed-rendered'));
  }

  // ------------------------------------------------------------- navigation
  function setLoading(on) {
    document.body.classList.toggle('navigating', on);
    if (!on) document.body.classList.add('loaded');
  }

  async function fetchFeed(url, options = {}) {
    const res = await fetch(url, options);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return res.json();
  }

  async function navigateTo(category, { push = true } = {}) {
    state.view = 'feed'; state.category = category; state.keyword = ''; state.page = 1;
    const cached = store.get(`${CATEGORY_CACHE_PREFIX}${category}`);
    if (cached && Date.now() - cached.time < CACHE_TTL) {
      renderFeed(cached.articles, cached.heading);
    } else {
      setLoading(true);
      try {
        const data = await fetchFeed(`/?category=${encodeURIComponent(category)}&ajax=1`);
        store.set(`${CATEGORY_CACHE_PREFIX}${category}`, { articles: data.articles, heading: data.heading, time: Date.now() });
        renderFeed(data.articles || [], data.heading || category);
      } catch { toast('The news engine is stalling. Please try again.'); }
      finally { setLoading(false); }
    }
    if (push) history.pushState({ category }, '', `/?category=${encodeURIComponent(category)}`);
    window.scrollTo(0, 0);
  }

  async function performSearch(keyword) {
    state.view = 'feed'; state.keyword = keyword; state.page = 1;
    setLoading(true);
    try {
      const data = await fetchFeed('/?ajax=1', { method: 'POST', body: new URLSearchParams({ keyword }) });
      renderFeed(data.articles || [], data.heading || `Results for “${keyword}”`);
    } catch { toast('Search failed. Please try again.'); }
    finally { setLoading(false); window.scrollTo(0, 0); }
  }

  function showBookmarks({ push = true } = {}) {
    state.view = 'bookmarks'; state.keyword = '';
    renderFeed(state.bookmarks, 'Your Saved Stories', { hideLoadMore: true });
    if (push) history.pushState({ view: 'bookmarks' }, '', '/bookmarks');
    window.scrollTo(0, 0);
  }

  async function loadMore() {
    const btn = document.getElementById('load-more-btn');
    btn.disabled = true;
    btn.innerHTML = '<span class="spinner-border spinner-border-sm me-2"></span>Syncing...';
    state.page += 1;
    const url = state.keyword ? `/?ajax=1&page=${state.page}`
      : `/?category=${encodeURIComponent(state.category)}&page=${state.page}&ajax=1`;
    const options = state.keyword ? { method: 'POST', body: new URLSearchParams({ keyword: state.keyword }) } : {};
    try {
      const data = await fetchFeed(url, options);
      if (data.articles?.length) {
        appendFeed(data.articles);
        btn.disabled = false; btn.textContent = 'Stream More Stories';
      } else {
        btn.textContent = 'You have reached the horizon'; btn.classList.add('opacity-50');
      }
    } catch {
      state.page -= 1;
      toast('Sync failed. Check connection.');
      btn.disabled = false; btn.textContent = 'Retry Stream';
    }
  }

  // --------------------------------------------------------------- summaries
  function showCardSummary(card, text) {
    const cont = card.querySelector('.summary-container');
    const p = card.querySelector('.summary-text');
    const btn = card.querySelector('[data-action="summary"]');
    if (!cont || !p) return;
    p.textContent = text;
    cont.style.display = 'block';
    if (btn) btn.style.display = 'none';
  }

  async function getSummary(article) {
    const cached = store.get(`summary_${article.url}`);
    if (cached) return typeof cached === 'string' ? { summary: cached, mode: 'ai' } : cached;
    const data = await api('/api/summarize', { article: slim(article) });
    if (data.mode === 'ai') store.set(`summary_${article.url}`, { summary: data.summary, mode: data.mode, full_text: data.full_text });
    return data;
  }

  async function runSummary(article, btn, onDone) {
    const spinner = btn.querySelector('.ai-spinner');
    const label = btn.querySelector('.btn-text');
    btn.disabled = true;
    if (spinner) spinner.style.display = 'inline-block';
    if (label) label.textContent = 'Generating...';
    try {
      const data = await getSummary(article);
      onDone(data);
      document.querySelectorAll('.news-card').forEach((c) => {
        if (c._article?.url === article.url) showCardSummary(c, data.summary);
      });
    } catch (e) {
      toast(e.message || 'AI service unavailable. Try later.');
    } finally {
      btn.disabled = false;
      if (spinner) spinner.style.display = 'none';
      if (label) label.textContent = '✨ AI Summary';
    }
  }

  // ------------------------------------------------------------------ modal
  let modal;
  function openArticle(article) {
    state.current = article;
    const $ = (id) => document.getElementById(id);
    $('modalTitle').textContent = article.title || '';
    $('modalSource').textContent = article.source?.name || '';
    $('modalDescription').textContent = article.description || 'Full description not available.';
    $('modalContent').textContent = article.content ? article.content.split('[+')[0] : 'Read more at the original source.';
    $('modalTime').textContent = timeAgo(article.publishedAt);
    $('modalUrl').href = safeUrl(article.url, '#');

    const img = $('modalImage');
    const src = safeUrl(article.urlToImage);
    img.classList.toggle('d-none', !src);
    if (src) img.src = src;

    // Summary tab
    const sumBtn = $('modalAIBtn');
    const sumCont = $('modalSummaryContainer');
    const sumText = $('modalSummaryText');
    const sumMeta = $('modalSummaryMeta');
    const cached = store.get(`summary_${article.url}`);
    const showSum = (d) => {
      sumText.textContent = d.summary;
      sumMeta.textContent = modeLabel(d.mode, d.full_text);
      sumCont.style.display = 'block';
      sumBtn.style.display = 'none';
    };
    sumCont.style.display = 'none'; sumBtn.style.display = 'inline-flex';
    if (cached) showSum(typeof cached === 'string' ? { summary: cached, mode: 'ai' } : cached);
    sumBtn.onclick = () => runSummary(article, sumBtn, showSum);

    // Reset to the first tab each time.
    const firstTab = document.querySelector('#modalTabs [data-bs-target="#tab-summary"]');
    if (firstTab && window.bootstrap) bootstrap.Tab.getOrCreateInstance(firstTab).show();

    syncBookmarkUI();
    document.dispatchEvent(new CustomEvent('nf:article-open', { detail: article }));
    modal = modal || new bootstrap.Modal($('articleModal'));
    modal.show();
  }

  // ------------------------------------------------------------------ wiring
  function initialFeed() {
    const el = document.getElementById('initial-data');
    let data = { articles: [], heading: '' };
    try { data = JSON.parse(el?.textContent || '{}'); } catch { /* keep default */ }
    if (location.pathname === '/bookmarks') showBookmarks({ push: false });
    else renderFeed(data.articles || [], data.heading || 'Top Stories');
    document.body.classList.add('loaded');
  }

  document.addEventListener('DOMContentLoaded', () => {
    applyTheme();
    const dateEl = document.getElementById('current-date');
    if (dateEl) dateEl.textContent = new Date().toLocaleDateString('en-US', { weekday: 'long', year: 'numeric', month: 'long', day: 'numeric' });
    initialFeed();

    document.addEventListener('click', (e) => {
      const link = e.target.closest('.category-link[data-category], .navbar-brand');
      if (link && !e.ctrlKey && !e.shiftKey && !e.metaKey) {
        e.preventDefault();
        navigateTo(link.dataset.category || 'general');
        return;
      }
      const card = e.target.closest('.news-card');
      if (!card || !card._article) return;
      if (e.target.closest('.bookmark-btn')) { e.stopPropagation(); toggleBookmark(card._article); return; }
      const sum = e.target.closest('[data-action="summary"]');
      if (sum) { e.stopPropagation(); runSummary(card._article, sum, () => {}); return; }
      if (e.target.closest('.summary-container')) return;
      openArticle(card._article);
    });
    document.addEventListener('keydown', (e) => {
      if ((e.key === 'Enter' || e.key === ' ') && e.target.classList?.contains('news-card') && e.target._article) {
        e.preventDefault(); openArticle(e.target._article);
      }
    });

    document.getElementById('search-form')?.addEventListener('submit', (e) => {
      e.preventDefault();
      const kw = e.currentTarget.querySelector('input').value.trim();
      if (kw) performSearch(kw);
    });
    document.getElementById('theme-icon')?.addEventListener('click', toggleTheme);
    document.querySelectorAll('[data-nav="bookmarks"]').forEach((b) => b.addEventListener('click', () => showBookmarks()));
    document.getElementById('load-more-btn')?.addEventListener('click', loadMore);
    document.getElementById('modalBookmarkBtn')?.addEventListener('click', () => state.current && toggleBookmark(state.current));
  });

  window.addEventListener('popstate', (e) => {
    if (e.state?.view === 'bookmarks') showBookmarks({ push: false });
    else navigateTo(e.state?.category || new URLSearchParams(location.search).get('category') || 'general', { push: false });
  });

  window.NF = { state, store, api, slim, esc, safeUrl, hash, timeAgo, toast, modeLabel, openArticle, isBookmarked };
})();

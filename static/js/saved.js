/* NewsFlash X — Offline Reading List.
 *
 * Saving a story (🔖) writes a permanent `saved_<hash>` record to LocalStorage:
 *   { article, savedAt, analysis, text, paragraphs, status }
 * The full text comes from GET /api/article (publisher page → clean text, no AI,
 * CDN-cached), fetched in the background. The 360° analysis is copied in when
 * it exists and kept up to date, so it outlives the 24-hour AI cache.
 * Together with the service worker (/sw.js) the Saved tab works with no network:
 * read the full story, see its analysis, or listen in Commute Mode.
 */
(() => {
  'use strict';
  const NF = window.NF;
  const { store, state, esc, toast, savedKey, getSaved, getAnalysis, safeUrl } = NF;

  const MAX_TEXT_CHARS = 20000;
  const inflight = new Set();
  const queue = [];
  let active = 0;

  // ------------------------------------------------------------- records
  function writeRecord(url, patch) {
    const rec = { ...(getSaved(url) || {}), ...patch };
    const ok = store.set(savedKey(url), rec);
    if (!ok) toast('Browser storage is full. Remove a few saved stories to keep more offline.');
    return ok ? rec : null;
  }

  function createRecord(article) {
    const existing = getSaved(article.url);
    if (existing) return existing;
    return writeRecord(article.url, {
      article, savedAt: Date.now(), analysis: getAnalysis(article.url), text: null, paragraphs: [], status: 'pending',
    });
  }

  function removeRecord(url) { store.remove(savedKey(url)); }

  // ------------------------------------------------- background text fetch
  function enqueue(article) {
    const rec = getSaved(article.url);
    if (!rec || rec.text || inflight.has(article.url) || article.demo || rec.status === 'unavailable') return;
    queue.push(article);
    pump();
  }

  function pump() {
    while (active < 2 && queue.length && navigator.onLine) {
      const article = queue.shift();
      if (inflight.has(article.url)) continue;
      inflight.add(article.url);
      active += 1;
      fetchText(article).finally(() => { inflight.delete(article.url); active -= 1; pump(); });
    }
  }

  async function fetchText(article) {
    try {
      const res = await fetch(`/api/article?url=${encodeURIComponent(article.url)}`);
      if (!getSaved(article.url)) return; // unsaved while we were fetching
      if (res.status === 403) { writeRecord(article.url, { status: 'unavailable' }); return; }
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      if (!data.text) { writeRecord(article.url, { status: 'unavailable' }); refresh(); return; }
      let paragraphs = data.paragraphs || [];
      let total = 0;
      paragraphs = paragraphs.filter((p) => (total += p.length) <= MAX_TEXT_CHARS);
      writeRecord(article.url, { text: true, paragraphs, status: 'ready', chars: total });
      refresh();
    } catch {
      writeRecord(article.url, { status: 'pending' }); // retry next visit / when back online
    }
  }

  // ---------------------------------------------------------------- reader
  function renderReader(article) {
    const box = document.getElementById('readerSection');
    if (!box) return;
    const rec = getSaved(article.url);
    if (!rec) { box.hidden = true; box.innerHTML = ''; return; }
    box.hidden = false;
    if (rec.paragraphs?.length) {
      const first = rec.paragraphs.slice(0, 2);
      const rest = rec.paragraphs.slice(2);
      box.innerHTML = `
        <div class="reader-head">
          <span class="reader-kicker">📖 Saved for offline reading</span>
          <span class="small opacity-50">${rec.paragraphs.length} paragraphs · ${Math.max(1, Math.round((rec.chars || 0) / 1100))} min read</span>
        </div>
        <div class="reader-body">${first.map((p) => `<p>${esc(p)}</p>`).join('')}
          ${rest.length ? `<div class="reader-rest" hidden>${rest.map((p) => `<p>${esc(p)}</p>`).join('')}</div>
            <button type="button" class="btn btn-sm btn-glass reader-more">Continue reading</button>` : ''}
        </div>
        <p class="ai-meta mb-0">Text from ${esc(article.source?.name || 'the publisher')}, stored only in this browser.
          <a href="${esc(safeUrl(article.url, '#'))}" target="_blank" rel="noopener noreferrer">Read the original</a>.</p>`;
      box.querySelector('.reader-more')?.addEventListener('click', (e) => {
        box.querySelector('.reader-rest').hidden = false;
        e.currentTarget.remove();
      });
      if (!navigator.onLine) box.querySelector('.reader-more')?.click(); // offline: show it all
    } else if (rec.status === 'unavailable') {
      box.innerHTML = '<p class="small opacity-75 mb-0">📴 The publisher\'s page couldn\'t be saved (paywall or blocked). The summary and analysis are still kept offline.</p>';
    } else {
      box.innerHTML = '<p class="small opacity-75 mb-0"><span class="spinner-border spinner-border-sm me-2"></span>Saving the full story for offline reading…</p>';
      enqueue(article);
    }
  }

  // ----------------------------------------------------- Saved tab summary
  function savedBytes() {
    let bytes = 0;
    try {
      Object.keys(localStorage).forEach((k) => {
        if (k.startsWith('saved_') || k === 'bookmarks') bytes += (localStorage.getItem(k) || '').length * 2;
      });
    } catch { /* ignore */ }
    return bytes;
  }

  function renderSavedInfo() {
    const el = document.getElementById('savedInfo');
    if (!el) return;
    const show = state.view === 'bookmarks';
    el.hidden = !show || !state.bookmarks.length;
    if (!show) return;
    const offline = state.bookmarks.filter((a) => getSaved(a.url)?.paragraphs?.length).length;
    const kb = Math.round(savedBytes() / 1024);
    el.querySelector('.saved-stats').textContent =
      `${state.bookmarks.length} saved · ${offline} readable offline · ${kb < 1024 ? `${kb} KB` : `${(kb / 1024).toFixed(1)} MB`} on this device`;
  }

  function refresh() {
    renderSavedInfo();
    NF.decorateAll();
    if (state.current && document.getElementById('articleModal')?.classList.contains('show')) renderReader(state.current);
  }

  // ---------------------------------------------------------------- events
  document.addEventListener('nf:bookmark', (e) => {
    const { article, saved } = e.detail;
    if (saved) {
      if (createRecord(article)) enqueue(article);
    } else removeRecord(article.url);
    refresh();
  });

  // Keep the saved copy of the 360° analysis current.
  document.addEventListener('nf:analysis', (e) => {
    const { url, data } = e.detail;
    if (data?.mode === 'ai' && getSaved(url)) writeRecord(url, { analysis: data });
  });

  document.addEventListener('nf:article-open', (e) => renderReader(e.detail.article));
  document.addEventListener('nf:feed-rendered', renderSavedInfo);
  window.addEventListener('online', pump);

  document.addEventListener('DOMContentLoaded', () => {
    // Bookmarks made before the reading list existed get records (and text) now.
    state.bookmarks.forEach((a) => { createRecord(a); enqueue(a); });
    renderSavedInfo();
    document.getElementById('clearSaved')?.addEventListener('click', () => {
      if (!confirm(`Remove all ${state.bookmarks.length} saved stories from this device?`)) return;
      state.bookmarks.forEach((a) => removeRecord(a.url));
      state.bookmarks.length = 0;
      store.set('bookmarks', []);
      document.querySelector('[data-nav="bookmarks"]')?.click();
    });
  });
})();

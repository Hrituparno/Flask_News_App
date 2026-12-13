/* NewsFlash X — on-device AI: search by meaning and "Ask today's news".
 *
 * A small sentence-embedding model (all-MiniLM-L6-v2, quantised ONNX) runs in the
 * reader's browser through Transformers.js. Nothing is sent to an AI service
 * and the server cost stays at zero:
 *   1. /api/corpus gives today's stories (grouped by event, CDN-cached)
 *   2. each story becomes a vector; vectors are cached in IndexedDB, so a
 *      return visit only embeds stories it hasn't seen
 *   3. the question becomes a vector; the closest stories and sentences win
 *
 * The library and model download only when the reader asks (a button press),
 * never on page load. If anything fails (no WebAssembly, offline, CDN down)
 * the reader is sent to the normal keyword search instead.
 */
(() => {
  'use strict';
  const NF = window.NF;
  const Core = window.NFSemanticCore;
  if (!NF || !Core) return;
  const { esc, timeAgo, toast } = NF;

  const LIB_URL = 'https://cdn.jsdelivr.net/npm/@huggingface/transformers@4.2.0';
  const MODEL = 'onnx-community/all-MiniLM-L6-v2-ONNX';   // the model in Transformers.js 4.x's own examples
  const MODEL_MB = 23;
  const BATCH = 32;

  let extractorPromise = null;
  let corpusPromise = null;     // {stories, vecs}

  // ------------------------------------------------------------ IndexedDB cache
  const db = (() => {
    let open = null;
    const get = () => {
      if (!open) {
        open = new Promise((resolve) => {
          try {
            const req = indexedDB.open('nf-semantic', 1);
            req.onupgradeneeded = () => req.result.createObjectStore('vec');
            req.onsuccess = () => resolve(req.result);
            req.onerror = () => resolve(null);
          } catch { resolve(null); }
        });
      }
      return open;
    };
    const tx = async (mode, fn) => {
      const d = await get();
      if (!d) return undefined;
      return new Promise((resolve) => {
        try {
          const t = d.transaction('vec', mode);
          const result = fn(t.objectStore('vec'));
          t.oncomplete = () => resolve(result?.result);
          t.onerror = () => resolve(undefined);
        } catch { resolve(undefined); }
      });
    };
    return {
      getMany: async (keys) => {
        const d = await get();
        if (!d) return keys.map(() => undefined);
        return new Promise((resolve) => {
          const out = new Array(keys.length);
          try {
            const store = d.transaction('vec', 'readonly').objectStore('vec');
            let left = keys.length;
            if (!left) resolve(out);
            keys.forEach((k, i) => {
              const r = store.get(k);
              r.onsuccess = () => { out[i] = r.result; if (--left === 0) resolve(out); };
              r.onerror = () => { if (--left === 0) resolve(out); };
            });
          } catch { resolve(out); }
        });
      },
      putMany: (entries) => tx('readwrite', (store) => entries.forEach(([k, v]) => store.put(v, k))),
    };
  })();

  // ----------------------------------------------------------------- the model
  function getExtractor(onProgress) {
    if (!extractorPromise) {
      extractorPromise = (async () => {
        if (!('WebAssembly' in window)) throw new Error('This browser cannot run the on-device model.');
        const lib = await import(LIB_URL);
        lib.env.allowLocalModels = false;
        const files = new Map();
        return lib.pipeline('feature-extraction', MODEL, {
          device: 'wasm',          // runs everywhere; in-browser default is the quantised model
          progress_callback: (p) => {
            if (p.status === 'progress' && p.total) {
              files.set(p.file, [p.loaded, p.total]);
              let loaded = 0; let total = 0;
              files.forEach(([l, t]) => { loaded += l; total += t; });
              onProgress?.({ phase: 'download', done: loaded, total });
            }
          },
        });
      })().catch((err) => { extractorPromise = null; throw err; });
    }
    return extractorPromise;
  }

  async function embed(texts, onProgress) {
    const extractor = await getExtractor();
    const out = [];
    for (let i = 0; i < texts.length; i += BATCH) {
      const batch = texts.slice(i, i + BATCH);
      const tensor = await extractor(batch, { pooling: 'mean', normalize: true });
      tensor.tolist().forEach((v) => out.push(Float32Array.from(v)));
      onProgress?.({ phase: 'embed', done: Math.min(i + BATCH, texts.length), total: texts.length });
      await new Promise((r) => setTimeout(r, 0));   // keep the page responsive between batches
    }
    return out;
  }

  const keyFor = (text) => `${MODEL}|${NF.hash(text)}`;

  async function embedCached(texts, onProgress) {
    const keys = texts.map(keyFor);
    const cached = await db.getMany(keys);
    const missing = texts.map((t, i) => (cached[i] ? null : i)).filter((i) => i !== null);
    if (missing.length) {
      const fresh = await embed(missing.map((i) => texts[i]), onProgress);
      missing.forEach((idx, j) => { cached[idx] = fresh[j]; });
      db.putMany(missing.map((idx, j) => [keys[idx], fresh[j]]));
    }
    return cached;
  }

  function loadCorpus(onProgress) {
    if (!corpusPromise) {
      corpusPromise = (async () => {
        const res = await fetch('/api/corpus');
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const { stories } = await res.json();
        await getExtractor(onProgress);
        const vecs = await embedCached(stories.map(Core.storyText), onProgress);
        return { stories, vecs };
      })().catch((err) => { corpusPromise = null; throw err; });
      setTimeout(() => { corpusPromise = null; }, 15 * 60 * 1000);   // pick up new stories later
    }
    return corpusPromise;
  }

  async function run(query, onProgress) {
    const started = performance.now();
    const { stories, vecs } = await loadCorpus(onProgress);
    const [qvec] = await embed([query]);
    const ranked = Core.rankStories(qvec, vecs, stories);
    let answer = [];
    if (ranked.length && Core.looksLikeQuestion(query)) {
      const candidates = Core.candidateSentences(ranked);
      const svecs = await embedCached(candidates.map((c) => c.text));
      answer = Core.pickSentences(qvec, svecs, candidates);
    }
    return { ranked, answer, ms: Math.round(performance.now() - started), total: stories.length };
  }

  // ------------------------------------------------------------------------ UI
  const $ = (id) => document.getElementById(id);

  function setStatus(text, pct = null) {
    const el = $('semStatus');
    if (!el) return;
    el.hidden = !text;
    $('semStatusText').textContent = text || '';
    const bar = $('semProgress');
    bar.hidden = pct === null;
    if (pct !== null) bar.firstElementChild.style.width = `${Math.max(3, Math.min(100, pct))}%`;
  }

  function progress(p) {
    if (p.phase === 'download') {
      const mb = (n) => (n / 1048576).toFixed(1);
      setStatus(`Downloading the AI model to your device (${mb(p.done)} of ${mb(p.total)} MB, one time only)…`,
        (p.done / p.total) * 100);
    } else {
      setStatus(`Reading today's stories on your device (${p.done} of ${p.total})…`, (p.done / p.total) * 100);
    }
  }

  // Cosine similarity isn't a percentage of "correctness", so show plain labels.
  const matchLabel = (s) => (s >= 0.6 ? 'Strong match' : s >= 0.45 ? 'Good match' : 'Related');
  const matchClass = (s) => (s >= 0.6 ? 'is-strong' : s >= 0.45 ? 'is-good' : 'is-related');

  function renderResults(query, { ranked, answer, ms, total }) {
    const box = $('semResults');
    if (!ranked.length) {
      box.innerHTML = `<p class="sem-empty">Nothing in today's ${total} stories is close in meaning to “${esc(query)}”.
        Try different words, or a broader topic.</p>`;
      return;
    }
    const answerHtml = answer.length ? `<div class="sem-answer">
        <div class="sem-subhead">Key lines from today's coverage</div>
        ${answer.map((a) => `<blockquote data-url="${esc(a.story.url)}">
          <p>${esc(a.text)}</p><footer>${esc(a.story.source?.name || '')} · ${esc(timeAgo(a.story.publishedAt))}</footer>
        </blockquote>`).join('')}
        <p class="ai-meta mb-0">Quoted from the outlets, not written by AI. Picked by meaning on your device.</p>
      </div>` : '';
    box.innerHTML = `${answerHtml}
      <div class="sem-subhead">${ranked.length} related ${ranked.length === 1 ? 'story' : 'stories'}</div>
      ${listHtml(ranked)}
      <p class="ai-meta mb-0">Searched ${total} stories by meaning in ${ms} ms, on your device. Nothing was sent to an AI service.</p>`;
    wireList(ranked);
  }

  function listHtml(ranked) {
    return `<ol class="sem-list">${ranked.map(({ story, score }) => `<li data-url="${esc(story.url)}" tabindex="0">
        <div class="sem-title">${esc(story.title)}</div>
        <div class="sem-meta">${esc(story.source?.name || '')}${story.sources_count > 1 ? ` + ${story.sources_count - 1} more` : ''}
          · ${esc(timeAgo(story.publishedAt))}${score === null ? '' : ` <span class="sem-score ${matchClass(score)}" title="Similarity in meaning: ${score.toFixed(2)}">${matchLabel(score)}</span>`}</div>
      </li>`).join('')}</ol>`;
  }

  function wireList(ranked) {
    const box = $('semResults');
    const byUrl = new Map(ranked.map(({ story }) => [story.url, story]));
    box.querySelectorAll('[data-url]').forEach((el) => {
      const open = () => {
        const story = byUrl.get(el.dataset.url);
        if (!story) return;
        bootstrap.Modal.getOrCreateInstance($('semanticModal')).hide();
        NF.openArticle(story);
      };
      el.addEventListener('click', open);
      el.addEventListener('keydown', (e) => { if (e.key === 'Enter') open(); });
    });
  }

  // While the model loads (first use only), show keyword matches straight
  // away, so the reader isn't staring at a progress bar; they're replaced by
  // meaning-based results as soon as the model is ready.
  async function quickResults(query, isCurrent) {
    try {
      const res = await fetch(`/api/search?q=${encodeURIComponent(query)}`);
      const data = await res.json();
      if (!isCurrent() || !data.articles?.length) return;
      const ranked = data.articles.slice(0, 8).map((story) => ({ story, score: null }));
      $('semResults').innerHTML = `<div class="sem-subhead">Quick results (matching words)</div>${listHtml(ranked)}
        <p class="ai-meta mb-0">Upgrading to search by meaning as soon as the on-device AI is ready…</p>`;
      wireList(ranked);
    } catch { /* quick results are a bonus */ }
  }

  let busy = false;
  let runId = 0;
  async function submit(query) {
    query = (query || '').trim();
    if (!query || busy) return;
    busy = true;
    const id = ++runId;
    $('semGo').disabled = true;
    $('semResults').innerHTML = '';
    const ready = !!corpusPromise && !!extractorPromise;
    setStatus(ready ? 'Searching by meaning…' : 'Loading the on-device AI…', null);
    if (!ready) quickResults(query, () => id === runId && busy);
    try {
      const result = await run(query, progress);
      setStatus('');
      renderResults(query, result);
    } catch (err) {
      console.warn('On-device search failed:', err);
      setStatus('');
      $('semResults').innerHTML = `<p class="sem-empty">The on-device AI couldn't start here (${esc(err.message || 'unknown error')}).
        <button type="button" class="btn btn-sm btn-glass ms-1" id="semFallback">Use keyword search instead</button></p>`;
      $('semFallback')?.addEventListener('click', () => {
        bootstrap.Modal.getOrCreateInstance($('semanticModal')).hide();
        const input = document.querySelector('#search-form input');
        if (input) { input.value = query; input.form.requestSubmit(); }
      });
    } finally {
      busy = false;
      $('semGo').disabled = false;
    }
  }

  // Start downloading the model and reading the stories while the reader is
  // still typing. Skipped when the browser asks to save data.
  function warm() {
    if (navigator.connection?.saveData || navigator.onLine === false) return;
    loadCorpus(progress).then(() => { if (!busy) setStatus(''); }).catch(() => { /* shown on submit */ });
  }

  function openPanel(prefill = '') {
    const modal = $('semanticModal');
    if (!modal) return;
    if (!prefill) warm();
    $('semQuery').value = prefill;
    bootstrap.Modal.getOrCreateInstance(modal).show();
    setTimeout(() => $('semQuery').focus(), 300);
    if (prefill) submit(prefill);
  }

  // After a keyword search with few results, offer to search by meaning.
  function offerOnSearch() {
    document.getElementById('semOffer')?.remove();
    const { view, keyword, feed } = NF.state;
    if (view !== 'search' || !keyword || feed.length >= 3) return;
    const note = document.getElementById('feedNote');
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.id = 'semOffer';
    btn.className = 'btn btn-sm btn-glass sem-offer';
    btn.textContent = `✨ Search “${keyword}” by meaning`;
    btn.addEventListener('click', () => openPanel(keyword));
    note?.parentElement?.appendChild(btn);
  }

  document.addEventListener('DOMContentLoaded', () => {
    document.querySelectorAll('[data-semantic="open"]').forEach((b) => b.addEventListener('click', () => openPanel()));
    $('semForm')?.addEventListener('submit', (e) => { e.preventDefault(); submit($('semQuery').value); });
    document.querySelectorAll('[data-sem-example]').forEach((b) => b.addEventListener('click', () => {
      $('semQuery').value = b.textContent; submit(b.textContent);
    }));
    const size = $('semModelSize');
    if (size) size.textContent = `${MODEL_MB} MB`;
    document.addEventListener('nf:feed-rendered', offerOnSearch);
  });

  NF.semantic = { openPanel, run };
})();

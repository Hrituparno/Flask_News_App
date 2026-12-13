/* NewsFlash X — 360° Bias & Context Analyzer.
 * One POST /api/analyze = one AI call returning summary, clickbait rating,
 * tone, the other side and missing context. Results are cached in
 * LocalStorage for 24 h, so repeat opens cost zero API calls. */
(() => {
  'use strict';
  const { api, slim, esc, toast, modeLabel, getAnalysis, setAnalysis } = window.NF;

  const TONE = {
    Objective: { cls: 'tone-objective', icon: '⚖️' },
    Opinionated: { cls: 'tone-opinionated', icon: '🗣️' },
    Sensationalist: { cls: 'tone-sensational', icon: '🔥' },
    Mixed: { cls: 'tone-mixed', icon: '🧩' },
  };
  const LEVELS = ['Low', 'Medium', 'High'];

  let current = null;
  const pending = new Set(); // URLs currently being analysed
  const $ = (id) => document.getElementById(id);

  const list = (items) => items?.length
    ? `<ul class="p360-list">${items.map((i) => `<li>${esc(i)}</li>`).join('')}</ul>`
    : '<p class="small opacity-50 mb-0">Nothing notable.</p>';

  // The two checks behind the clickbait level, in plain words, inside its card.
  function baitChecks(d) {
    const c = d.clickbait_checks;
    const items = [];
    if (c) {
      if (c.support === null || c.support === undefined) {
        items.push(['info', 'ℹ️', 'Couldn’t compare with the article: only the headline and summary were available']);
      } else {
        const pct = Math.round(c.support * 100);
        items.push(pct >= 60
          ? ['ok', '✅', `The article backs up the headline: ${pct}% of its key words appear in the text`]
          : pct >= 40
            ? ['warn', '⚠️', `The article only partly backs up the headline (${pct}% of its key words)`]
            : ['bad', '❗', `The article doesn’t back up the headline: only ${pct}% of its key words appear`]);
      }
      items.push(c.flags?.length
        ? ['warn', '⚠️', `Headline tricks: ${c.flags.join(', ')}`]
        : ['ok', '✅', 'No headline tricks (teasers, ALL CAPS, “!”, question headlines)']);
    } else if (d.clickbait_reason) {
      items.push(['info', '💬', d.clickbait_reason]);      // AI mode: the model's one-line reason
    }
    const phrases = d.signals?.length
      ? `<div class="p360-signals">${d.signals.map((x) => `<span>“${esc(x)}”</span>`).join('')}</div>` : '';
    return `<ul class="bait-checks">${items.map(([cls, icon, text]) =>
      `<li class="is-${cls}"><span aria-hidden="true">${icon}</span> ${esc(text)}</li>`).join('')}</ul>${phrases}`;
  }

  function render(d) {
    const tone = TONE[d.tone] || TONE.Mixed;
    const level = LEVELS.indexOf(d.clickbait);
    $('analysisResult').innerHTML = `
      <section class="an-summary">
        <h6>📝 Key points</h6>
        <ol>${(d.summary || []).map((s) => `<li>${esc(s)}</li>`).join('')}</ol>
      </section>

      <div class="an-row">
        <div class="an-tile an-tile-bait">
          <div class="an-tile-label">🎣 Clickbait</div>
          <div class="bait-meter" data-level="${level}" role="img" aria-label="Clickbait ${esc(d.clickbait)}">
            ${LEVELS.map((l, i) => `<span class="${i <= level ? 'on' : ''}">${l}</span>`).join('')}
          </div>
          ${baitChecks(d)}
          <details class="bait-help">
            <summary>What is clickbait?</summary>
            <p>A headline written to get clicks rather than to inform: it teases (“you won’t believe…”), exaggerates,
            or promises more than the story delivers. NewsFlash checks two things: tricks in the headline itself, and whether
            the article actually backs up the headline’s key words. <strong>Low</strong> means neither showed up;
            <strong>High</strong> means several did.</p>
          </details>
        </div>
        <div class="an-tile">
          <div class="an-tile-label">Tone</div>
          <span class="tone-pill ${tone.cls}">${tone.icon} ${esc(d.tone)}</span>
        </div>
        ${d.mode === 'ai' ? `<div class="an-tile an-tile-grow">
          <div class="an-tile-label">Confidence</div>
          <div class="p360-meter"><span style="width:${Math.max(4, d.confidence || 0)}%"></span></div>
          <small class="opacity-50">${d.confidence || 0}%</small>
        </div>` : `<div class="an-tile an-tile-grow">
          <div class="an-tile-label">Read from</div>
          <span class="an-evidence">${!d.full_text
            ? '📰 Headline & summary only'
            : d.words_read && d.words_read < 250
              ? `📄 Short page · ${Number(d.words_read).toLocaleString()} words`
              : `📄 Full article${d.words_read ? ` · ${Number(d.words_read).toLocaleString()} words` : ''}`}</span>
        </div>`}
      </div>


      ${d.framing ? `<p class="p360-framing">${esc(d.framing)}</p>` : ''}
      ${d.voices?.length ? `<div class="an-voices"><span class="an-tile-label">🗣️ Quoted or cited</span>
        ${d.voices.map((v) => `<span class="voice-chip">${esc(v)}</span>`).join('')}</div>` : ''}
      ${d.numbers?.length ? `<div class="p360-card mt-3"><h6>🔢 Key figures</h6>${list(d.numbers)}</div>` : ''}

      <div class="row g-3 mt-1">
        <div class="col-md-6"><div class="p360-card"><h6>🔄 The other side</h6>${list(d.other_side)}</div></div>
        <div class="col-md-6"><div class="p360-card"><h6>🧭 Missing context</h6>${list(d.missing_context)}</div></div>
      </div>
      <p class="ai-meta mt-3 mb-0">${esc(modeLabel(d.mode, d.full_text, d.provider, d.model))}${d.mode !== 'fallback' ? ' · saved for 24 h' : ''} · ${d.mode === 'ai' ? 'AI checks can be wrong.' : 'Summary sentences are quoted from the article.'} Read the original too.</p>`;
    $('analysisResult').hidden = false;
    $('analysisIntro').hidden = true;
  }

  function reset() {
    $('analysisResult').hidden = true;
    $('analysisResult').innerHTML = '';
    $('analysisIntro').hidden = false;
    setBusy(false);
  }

  function setBusy(on) {
    const btn = $('analyzeBtn');
    btn.disabled = on;
    btn.querySelector('.ai-spinner').style.display = on ? 'inline-block' : 'none';
    btn.querySelector('.btn-text').textContent = on ? 'Reading the story…' : '🔍 Analyze this story';
    $('analysisSkeleton').hidden = !on;
  }

  async function run() {
    if (!current || pending.has(current.url)) return;
    const article = current;
    const cached = getAnalysis(article.url);
    if (cached) { render(cached); return; }
    setBusy(true);
    pending.add(article.url);
    try {
      const data = await api('/api/analyze', { article: slim(article) });
      // AI and no-AI results are both deterministic for 24 h; a provider fallback is not cached.
      if (data.mode === 'ai' || data.mode === 'smart') setAnalysis(article.url, data);
      if (current === article) render(data);
      document.dispatchEvent(new CustomEvent('nf:analysis', { detail: { url: article.url, data } }));
    } catch (e) {
      toast(e.message || 'Analysis failed. Try again.');
    } finally {
      pending.delete(article.url);
      if (current === article) setBusy(false);
    }
  }

  document.addEventListener('nf:article-open', (e) => {
    current = e.detail.article;
    reset();
    const cached = getAnalysis(current.url);
    if (cached) render(cached);
    else if (pending.has(current.url)) setBusy(true);
    else if (e.detail.analyze) run();
  });

  document.addEventListener('DOMContentLoaded', () => {
    $('analyzeBtn')?.addEventListener('click', run);
  });
})();

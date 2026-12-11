/* NewsFlash X — 360° View: tone/framing analysis + "what the other side says". */
(() => {
  'use strict';
  const { store, api, slim, esc, toast, modeLabel } = window.NF;

  const TONE_META = {
    Objective: { cls: 'tone-objective', icon: '⚖️', blurb: 'Mostly neutral, attributed reporting.' },
    Opinionated: { cls: 'tone-opinionated', icon: '🗣️', blurb: 'Argues a position or uses evaluative language.' },
    Sensationalist: { cls: 'tone-sensational', icon: '🔥', blurb: 'Leans on alarm, hype or emotional hooks.' },
    Mixed: { cls: 'tone-mixed', icon: '🧩', blurb: 'Blends straight reporting with framing.' },
  };

  const key = (url) => `p360_${url}`;
  let current = null;

  const list = (items) => items.length
    ? `<ul class="p360-list">${items.map((i) => `<li>${esc(i)}</li>`).join('')}</ul>`
    : '<p class="small opacity-50 mb-0">Nothing notable.</p>';

  function render(data) {
    const meta = TONE_META[data.tone] || TONE_META.Mixed;
    const out = document.getElementById('p360Result');
    out.innerHTML = `
      <div class="p360-head">
        <span class="tone-pill ${meta.cls}">${meta.icon} ${esc(data.tone)}</span>
        <div class="p360-confidence" title="Model confidence">
          <div class="p360-meter"><span style="width:${Math.max(4, data.confidence)}%"></span></div>
          <small>${data.confidence}% confidence</small>
        </div>
      </div>
      <p class="p360-framing">${esc(data.framing || meta.blurb)}</p>
      ${data.signals?.length ? `<div class="p360-signals">${data.signals.map((s) => `<span>“${esc(s)}”</span>`).join('')}</div>` : ''}
      <div class="row g-3 mt-1">
        <div class="col-md-6"><div class="p360-card"><h6>🔄 What the other side says</h6>${list(data.other_side || [])}</div></div>
        <div class="col-md-6"><div class="p360-card"><h6>🧭 Missing context</h6>${list(data.missing_context || [])}</div></div>
      </div>
      <p class="ai-meta mt-3 mb-0">${esc(modeLabel(data.mode, data.full_text))} · AI framing checks can be wrong. Read the original too.</p>`;
    out.hidden = false;
    document.getElementById('p360Intro').hidden = true;
  }

  function decorateCards() {
    document.querySelectorAll('.news-card').forEach((card) => {
      const chip = card.querySelector('.tone-chip');
      const data = card._article && store.get(key(card._article.url));
      if (!chip) return;
      if (data?.tone) {
        const meta = TONE_META[data.tone] || TONE_META.Mixed;
        chip.className = `tone-chip ${meta.cls}`;
        chip.textContent = `${meta.icon} ${data.tone}`;
        chip.hidden = false;
      } else chip.hidden = true;
    });
  }

  async function run() {
    if (!current) return;
    const btn = document.getElementById('p360Btn');
    const spinner = btn.querySelector('.ai-spinner');
    btn.disabled = true; spinner.style.display = 'inline-block';
    btn.querySelector('.btn-text').textContent = 'Reading the coverage…';
    const article = current;
    try {
      const data = await api('/api/analyze', { article: slim(article) });
      if (data.mode === 'ai') store.set(key(article.url), data);
      if (current === article) render(data);
      decorateCards();
    } catch (e) {
      toast(e.message || '360° analysis failed. Try again.');
    } finally {
      btn.disabled = false; spinner.style.display = 'none';
      btn.querySelector('.btn-text').textContent = '🌐 Run 360° analysis';
    }
  }

  document.addEventListener('nf:article-open', (e) => {
    current = e.detail;
    const cached = store.get(key(current.url));
    const out = document.getElementById('p360Result');
    out.hidden = true; out.innerHTML = '';
    document.getElementById('p360Intro').hidden = false;
    if (cached) render(cached);
  });

  // Run automatically the first time the tab is opened for an article.
  document.addEventListener('shown.bs.tab', (e) => {
    if (e.target.dataset.bsTarget === '#tab-360' && current && !store.get(key(current.url))
        && document.getElementById('p360Result').hidden) run();
  });

  document.addEventListener('nf:feed-rendered', decorateCards);
  document.addEventListener('DOMContentLoaded', () => {
    document.getElementById('p360Btn')?.addEventListener('click', run);
    decorateCards();
  });
})();

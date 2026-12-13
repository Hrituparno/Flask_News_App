/* NewsFlash X — Compare Coverage.
 * Shows every outlet that reported the same event (clustered server-side by
 * keyword/entity overlap, no AI) and highlights the words each one chose that
 * the others didn't: a quick, free look at framing differences. */
(() => {
  'use strict';
  const NF = window.NF;
  const { esc, timeAgo, safeUrl } = NF;

  const STOP = new Set(('a an the and or but of in on at to for from by with as is are was were be been it its this that ' +
    'after over amid into about says said say new how why what who will has have had not no his her their they we you ' +
    'out up more than just one two vs via between know where when while could would should before into against ' +
    'live latest update updates watch video here there next first last').split(' '));
  const norm = (w) => w.toLowerCase().replace(/['’]s$/, '').replace(/[^a-z0-9.%-]/g, '');

  function wordsOf(title) {
    return (title.match(/[\p{L}\p{N}][\p{L}\p{N}'’.%-]*/gu) || []).map(norm).filter((w) => w.length > 2 && !STOP.has(w));
  }

  // Wrap words that appear in this headline but in no other outlet's headline.
  function highlight(title, uniqueSet) {
    return esc(title).replace(/[\p{L}\p{N}][\p{L}\p{N}'’.%-]*/gu, (w) => (uniqueSet.has(norm(w)) ? `<mark>${w}</mark>` : w));
  }

  // ---- coverage intelligence (computed server-side in services/compare.py, no AI)
  const STATUS = {
    conflict: { cls: 'is-conflict', text: 'Reports conflict' },
    varies: { cls: 'is-varies', text: 'Figures vary' },
    agree: { cls: 'is-agree', text: 'Consistent' },
  };

  function numbersHtml(nums) {
    if (!nums?.metrics?.length) return '';
    const rows = nums.metrics.map((m) => {
      const st = STATUS[m.status] || STATUS.agree;
      return `<div class="numbers-row">
        <div class="numbers-label">${esc(m.label)} <span class="numbers-status ${st.cls}">${st.text}</span></div>
        <ul class="numbers-reports">${m.reports.map((r, i) => `<li>
          <span class="numbers-source">${esc(r.source)}</span>
          <strong>${esc(r.figure)}</strong>
          ${r.publishedAt ? `<span class="numbers-time">${esc(timeAgo(r.publishedAt))}${i === 0 ? ' · latest' : ''}</span>` : ''}
        </li>`).join('')}</ul>
      </div>`;
    }).join('');
    const note = nums.status === 'conflict'
      ? 'Exact counts that cannot both be true. Check the newest report and the original sources.'
      : nums.status === 'varies'
        ? 'Different values that can both be true (e.g. “at least 1,300” and “1,770”). Counts often rise as a story develops.'
        : 'Every outlet reports compatible figures.';
    return `<div class="numbers-check">
      <div class="coverage-subhead">🔢 Numbers check</div>
      ${rows}
      <p class="ai-meta mb-0">${note} Figures are copied from each outlet's headline and summary, never generated.</p>
    </div>`;
  }

  function wordChoiceHtml(groups) {
    if (!groups?.length) return '';
    return `<div class="word-choice">
      <div class="coverage-subhead">🔍 Word choice</div>
      ${groups.map((g) => `<div class="word-choice-row"><span class="word-choice-label">${esc(g.label)}</span>
        ${g.choices.map((c) => `<span class="word-choice-item"><span>${esc(c.source)}</span>
          ${c.words.map((w) => `<q>${esc(w)}</q>`).join(' ')}</span>`).join('')}</div>`).join('')}
    </div>`;
  }

  // ---- coverage lens: Indian vs international outlets, who reported first (services/lens.py)
  const fmtLead = (min) => {
    if (min < 60) return `${min} min`;
    const h = Math.floor(min / 60); const m = min % 60;
    if (h >= 36) return `${Math.round(h / 24)} days`;
    return h >= 6 || m < 5 ? `${h} h` : `${h} h ${m} min`;
  };

  function lensHtml(lens, first) {
    if (!lens && !first) return '';
    const names = (list) => (list?.length ? list.map((n) => `<span>${esc(n)}</span>`).join('') : '<em>none</em>');
    const verdict = {
      india: 'Only Indian outlets covered this. International outlets, including BBC News\'s India desk, haven\'t reported it.',
      world: 'Only international outlets covered this India story. None of the Indian outlets we follow have reported it.',
    }[lens?.blindspot] || (lens?.kind === 'both' ? 'Covered in India and abroad.'
      : lens?.elsewhere?.length ? `${lens.kind === 'india' ? 'International' : 'Indian'} outlets covered the wider story: ${
        lens.elsewhere.join(', ')}.` : '');
    return `<div class="lens-box">
      <div class="coverage-subhead">🔦 Coverage lens</div>
      ${lens ? `<div class="lens-groups">
        <div class="lens-group"><span class="lens-label">Indian outlets</span>${names(lens.india)}</div>
        <div class="lens-group"><span class="lens-label">International</span>${names(lens.world)}</div>
      </div>` : ''}
      ${verdict ? `<p class="lens-verdict ${lens?.blindspot ? 'is-blindspot' : ''}">${esc(verdict)}</p>` : ''}
      ${first ? `<p class="lens-first">⏱️ Reported first by <strong>${esc(first.source)}</strong>,
        ${esc(fmtLead(first.lead_minutes))} before ${esc(first.next)}.</p>` : ''}
      <p class="ai-meta mb-0">From each outlet's own feed and timestamps, no AI.</p>
    </div>`;
  }

  function render(article) {
    const box = document.getElementById('coverageSection');
    if (!box) return;
    const others = article.coverage || [];
    if (!others.length) { box.hidden = true; box.innerHTML = ''; return; }

    const versions = [article, ...others];
    const sets = versions.map((v) => new Set(wordsOf(v.title)));
    const counts = new Map();
    sets.forEach((set) => set.forEach((w) => counts.set(w, (counts.get(w) || 0) + 1)));
    const shared = [...counts].filter(([, n]) => n === versions.length).map(([w]) => w).slice(0, 8);

    box.hidden = false;
    box.innerHTML = `
      <div class="coverage-head">
        <span class="coverage-kicker">🗞️ Compare coverage · ${versions.length} outlets</span>
        ${shared.length ? `<span class="coverage-common">All mention: ${shared.map((w) => `<span>${esc(w)}</span>`).join('')}</span>` : ''}
      </div>
      ${lensHtml(article.lens, article.first)}
      ${numbersHtml(article.compare?.numbers)}
      ${wordChoiceHtml(article.compare?.word_choice)}
      <div class="coverage-grid">
        ${versions.map((v, i) => {
          const unique = new Set([...sets[i]].filter((w) => counts.get(w) === 1));
          return `<article class="coverage-card ${i === 0 ? 'is-current' : ''}" data-index="${i}">
            <div class="coverage-meta"><span class="coverage-source">${esc(v.source?.name || 'News')}</span>
              <span>${esc(timeAgo(v.publishedAt))}</span>${i === 0 ? '<span class="coverage-you">reading</span>' : ''}</div>
            <h6>${highlight(v.title, unique)}</h6>
            ${v.description ? `<p>${esc(v.description)}</p>` : ''}
            <div class="coverage-actions">
              ${i === 0 ? '' : '<button type="button" class="btn btn-sm btn-glass" data-open>Open here</button>'}
              <a class="btn btn-sm btn-link" href="${esc(safeUrl(v.url, '#'))}" target="_blank" rel="noopener noreferrer">${esc(v.source?.name || 'Source')} ↗</a>
            </div>
          </article>`;
        }).join('')}
      </div>
      <p class="ai-meta mt-2 mb-0">Matched by shared keywords and names, no AI. <mark>Highlighted</mark> words appear in only that outlet's headline.</p>`;

    box.querySelectorAll('[data-open]').forEach((btn) => btn.addEventListener('click', () => {
      const i = Number(btn.closest('.coverage-card').dataset.index);
      const picked = versions[i];
      // Re-open with the chosen outlet as the main story; the rest become its coverage.
      NF.openArticle({
        ...picked,
        coverage: versions.filter((_, j) => j !== i).map((v) => ({
          source: v.source, title: v.title, description: v.description, url: v.url,
          urlToImage: v.urlToImage, publishedAt: v.publishedAt,
        })),
        sources_count: article.sources_count,
        compare: article.compare,
        lens: article.lens,
        first: article.first,
      }, { focus: 'coverage' });
    }));
  }

  document.addEventListener('nf:article-open', (e) => render(e.detail.article));
})();

/* NewsFlash X: Current Affairs page (Phase 2).
 *
 * Today's quiz from /api/quiz (services/quiz.py): one question at a time, the
 * source headline after each answer, a score at the end. Progress, best score
 * and the daily streak stay in this browser only.
 * Plus the searchable glossary (services/glossary.py via glossary.js).
 */
(() => {
  'use strict';

  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));
  const safeUrl = (u) => (/^https?:\/\//i.test(u || '') ? u : '#');
  const box = () => document.getElementById('quizBox');
  const LETTERS = ['A', 'B', 'C', 'D'];

  // ------------------------------------------------------------------ storage
  const read = (k, d) => { try { return JSON.parse(localStorage.getItem(k)) ?? d; } catch { return d; } };
  const write = (k, v) => { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* private mode */ } };
  const PROGRESS = 'nfx_ca_progress';   // {date, ids, answers: [chosen index | null]}
  const STATS = 'nfx_ca_stats';         // {best, streak, lastDone, history: {date: score}}

  const dayBefore = (iso) => {
    const d = new Date(`${iso}T12:00:00Z`);
    d.setUTCDate(d.getUTCDate() - 1);
    return d.toISOString().slice(0, 10);
  };

  let quiz = null;
  let answers = [];
  let at = 0;

  function saveProgress() {
    write(PROGRESS, { date: quiz.date, ids: quiz.questions.map((q) => q.answer), answers });
  }

  function restore() {
    const p = read(PROGRESS, null);
    // Same day and the same questions (the quiz can shift when the news does).
    const same = p && p.date === quiz.date && JSON.stringify(p.ids) === JSON.stringify(quiz.questions.map((q) => q.answer));
    answers = same ? p.answers : quiz.questions.map(() => null);
    const next = answers.findIndex((a) => a === null);
    at = next === -1 ? quiz.questions.length : next;
  }

  const score = () => answers.filter((a, i) => a === quiz.questions[i].answer_index).length;

  function finish() {
    const stats = read(STATS, { best: 0, streak: 0, lastDone: null, history: {} });
    const s = score();
    if (stats.history[quiz.date] === undefined) {
      stats.streak = stats.lastDone === dayBefore(quiz.date) ? stats.streak + 1 : (stats.lastDone === quiz.date ? stats.streak : 1);
      stats.lastDone = quiz.date;
    }
    stats.history[quiz.date] = Math.max(s, stats.history[quiz.date] ?? 0);
    stats.best = Math.max(stats.best, s);
    // Keep 60 days of history.
    Object.keys(stats.history).sort().slice(0, -60).forEach((d) => delete stats.history[d]);
    write(STATS, stats);
    renderStats();
  }

  function renderStats() {
    const el = document.getElementById('caStats');
    const stats = read(STATS, null);
    if (!el || !stats?.lastDone) return;
    const live = stats.lastDone === quiz?.date || stats.lastDone === dayBefore(quiz?.date || '');
    el.innerHTML = `<span title="Days in a row you finished the quiz">🔥 ${live ? stats.streak : 0}-day streak</span>
      <span title="Your best score">🏆 Best ${stats.best}/${quiz?.count || 10}</span>`;
  }

  // ------------------------------------------------------------------ rendering
  const progressBar = () => `<div class="quiz-progress" role="progressbar" aria-label="Quiz progress"
    aria-valuemin="0" aria-valuemax="${quiz.count}" aria-valuenow="${answers.filter((a) => a !== null).length}">
    <span style="width:${(answers.filter((a) => a !== null).length / quiz.count) * 100}%"></span></div>`;

  function promptHtml(q, reveal) {
    const [before, after] = q.prompt.split('____');
    const blank = reveal ? `<mark class="quiz-fill">${esc(q.answer)}</mark>` : '<span class="quiz-blank" aria-label="blank">____</span>';
    return `${esc(before)}${blank}${esc(after ?? '')}`;
  }

  function renderQuestion() {
    const q = quiz.questions[at];
    const chosen = answers[at];
    const done = chosen !== null && chosen !== undefined;
    box().innerHTML = `
      ${progressBar()}
      <div class="quiz-meta"><span>Question ${at + 1} of ${quiz.count}</span><span>Score ${score()}</span></div>
      <p class="quiz-stem">${esc(q.stem)}</p>
      <h2 class="quiz-prompt" id="quizPrompt">${promptHtml(q, done)}</h2>
      <div class="quiz-options" role="group" aria-labelledby="quizPrompt">
        ${q.options.map((o, i) => {
          const cls = !done ? '' : i === q.answer_index ? 'is-right' : i === chosen ? 'is-wrong' : 'is-dim';
          return `<button type="button" class="quiz-option ${cls}" data-i="${i}" ${done ? 'disabled' : ''}
            aria-keyshortcuts="${i + 1}"><span class="quiz-letter">${LETTERS[i]}</span>${esc(o)}${
            done && i === q.answer_index ? '<span class="visually-hidden"> (correct answer)</span>' : ''}${
            done && i === chosen && i !== q.answer_index ? '<span class="visually-hidden"> (your answer)</span>' : ''}</button>`;
        }).join('')}
      </div>
      ${done ? explanationHtml(q, chosen) : '<p class="quiz-hint">Tip: press 1 to 4 to answer.</p>'}`;
    if (done) {
      window.NFGlossary?.load().then(() => window.NFGlossary.mark(box().querySelector('.quiz-explain')));
      box().querySelector('.quiz-next')?.focus({ preventScroll: true });
    }
  }

  function explanationHtml(q, chosen) {
    const right = chosen === q.answer_index;
    const also = q.also?.length ? `<p class="quiz-also">Also reported by ${q.also.map(esc).join(', ')}.</p>` : '';
    const last = at === quiz.count - 1;
    return `<div class="quiz-explain ${right ? 'is-right' : 'is-wrong'}">
        <p class="quiz-verdict">${right ? '✓ Correct.' : `✗ Not quite: the answer is <strong>${esc(q.answer)}</strong>.`}</p>
        <p class="quiz-source-line">From <strong>${esc(q.source.name)}</strong>:</p>
        <blockquote class="quiz-headline">${esc(q.headline)}</blockquote>
        ${q.context ? `<p class="quiz-context">${esc(q.context)}</p>` : ''}
        ${also}
        <div class="quiz-actions">
          <a class="btn btn-sm btn-glass" href="${esc(safeUrl(q.source.url))}" target="_blank" rel="noopener noreferrer">Read at ${esc(q.source.name)}</a>
          <button type="button" class="btn btn-premium quiz-next">${last ? 'See my score' : 'Next question →'}</button>
        </div>
      </div>`;
  }

  function renderEnd() {
    const s = score();
    const verdict = s >= 9 ? 'Outstanding: you really follow the news.' : s >= 7 ? 'Strong score.'
      : s >= 4 ? 'Good start. Today\'s stories are worth a closer read.' : 'Today\'s news has plenty to catch up on.';
    box().innerHTML = `
      ${progressBar()}
      <div class="quiz-end">
        <p class="quiz-score">${s}<span>/${quiz.count}</span></p>
        <p class="quiz-verdict-end">${esc(verdict)}</p>
        <p class="feed-note">Come back tomorrow for a new set, built from tomorrow's news.</p>
        <button type="button" class="btn btn-glass quiz-restart">Try again</button>
      </div>
      <h3 class="quiz-review-title">Review</h3>
      <ol class="quiz-review">
        ${quiz.questions.map((q, i) => `<li class="${answers[i] === q.answer_index ? 'is-right' : 'is-wrong'}">
          <span class="quiz-review-mark" aria-hidden="true">${answers[i] === q.answer_index ? '✓' : '✗'}</span>
          <span><span class="visually-hidden">${answers[i] === q.answer_index ? 'Correct: ' : 'Wrong: '}</span>${promptHtml(q, true)}
          <a href="${esc(safeUrl(q.source.url))}" target="_blank" rel="noopener noreferrer" class="quiz-review-src">${esc(q.source.name)}</a></span>
        </li>`).join('')}
      </ol>`;
    box().querySelector('.quiz-score')?.focus?.();
  }

  function render() {
    if (at >= quiz.count) renderEnd(); else renderQuestion();
  }

  function choose(i) {
    if (!quiz || at >= quiz.count || answers[at] !== null) return;
    answers[at] = i;
    saveProgress();
    if (answers.every((a) => a !== null)) finish();
    renderQuestion();
  }

  // ------------------------------------------------------------------ events
  document.addEventListener('click', (e) => {
    if (!box()?.contains(e.target)) return;
    const opt = e.target.closest('.quiz-option');
    if (opt && !opt.disabled) { choose(Number(opt.dataset.i)); return; }
    if (e.target.closest('.quiz-next')) { at += 1; render(); box().scrollIntoView({ block: 'nearest' }); return; }
    if (e.target.closest('.quiz-restart')) { answers = quiz.questions.map(() => null); at = 0; saveProgress(); render(); }
  });
  document.addEventListener('keydown', (e) => {
    if (!quiz || document.getElementById('panelQuiz')?.hidden || e.target.closest('input, textarea')) return;
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    if (/^[1-4]$/.test(e.key)) choose(Number(e.key) - 1);
  });

  async function loadQuiz() {
    try {
      const r = await fetch('/api/quiz');
      if (!r.ok) throw new Error(r.status);
      quiz = await r.json();
    } catch {
      box().innerHTML = `<p class="quiz-empty">${navigator.onLine ? 'Could not load today\'s quiz. Please try again in a minute.'
        : 'You\'re offline. The quiz needs today\'s news, so connect and try again.'}</p>`;
      return;
    }
    if ((quiz.count || 0) < 3) {
      box().innerHTML = '<p class="quiz-empty">Not enough fresh headlines to build a fair quiz right now. Check back in an hour.</p>';
      return;
    }
    restore();
    renderStats();
    render();
  }

  // ------------------------------------------------------------------ tabs + glossary
  function selectTab(tab) {
    document.querySelectorAll('.ca-tab').forEach((t) => {
      const on = t === tab;
      t.classList.toggle('active', on);
      t.setAttribute('aria-selected', String(on));
      t.tabIndex = on ? 0 : -1;
      document.getElementById(t.getAttribute('aria-controls')).hidden = !on;
    });
    if (tab.id === 'tabGloss') renderGlossary();
  }

  async function renderGlossary() {
    const list = document.getElementById('glossList');
    const terms = await (window.NFGlossary?.load() || Promise.resolve([]));
    const q = (document.getElementById('glossSearch')?.value || '').trim().toLowerCase();
    const hits = terms.filter((t) => !q || [t.term, t.meaning, ...(t.aliases || [])].some((s) => s.toLowerCase().includes(q)));
    const groups = {};
    hits.forEach((t) => { (groups[t.category] ||= []).push(t); });
    list.innerHTML = hits.length ? Object.entries(groups).map(([cat, items]) => `
      <section class="gloss-group"><h3>${esc(cat)} <span>${items.length}</span></h3>
        <dl>${items.map((t) => `<div class="gloss-item"><dt>${esc(t.term)}${t.aliases?.length
          ? ` <span class="gloss-alias">${t.aliases.slice(0, 2).map(esc).join(', ')}</span>` : ''}</dt><dd>${esc(t.meaning)}</dd></div>`).join('')}</dl>
      </section>`).join('') : `<p class="quiz-empty">No term matches “${esc(q)}”.</p>`;
  }

  document.addEventListener('DOMContentLoaded', () => {
    if (!box()) return;
    const tabs = [...document.querySelectorAll('.ca-tab')];
    tabs.forEach((t) => t.addEventListener('click', () => selectTab(t)));
    document.querySelector('.ca-tabs')?.addEventListener('keydown', (e) => {
      const i = tabs.indexOf(document.activeElement);
      if (i < 0 || !['ArrowLeft', 'ArrowRight'].includes(e.key)) return;
      const next = tabs[(i + (e.key === 'ArrowRight' ? 1 : tabs.length - 1)) % tabs.length];
      selectTab(next);
      next.focus();
    });
    let timer;
    document.getElementById('glossSearch')?.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(renderGlossary, 120); });
    if (location.hash === '#glossary') selectTab(document.getElementById('tabGloss'));
    loadQuiz();
  });
})();

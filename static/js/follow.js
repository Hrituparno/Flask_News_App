/* NewsFlash X — Follow a story.
 *
 * Tap 🔔 Follow on any story and NewsFlash tells you what's new since you
 * last looked: new reports from any outlet, and figures that changed
 * ("Deaths: 11 → 14 · BBC News, 5m ago").
 *
 * The followed list lives only in this browser (LocalStorage); there are no
 * accounts. /api/follow/check is stateless: it matches today's reports with
 * the Compare Coverage rules and diffs figures with the numbers check.
 */
(() => {
  'use strict';
  const NF = window.NF;
  if (!NF) return;
  const { store, esc, timeAgo, toast } = NF;

  const KEY = 'follows_v1';
  const MAX = 10;
  const RECHECK_MS = 10 * 60 * 1000;
  let results = new Map();          // id -> latest check result
  let lastCheck = 0;

  const follows = () => store.get(KEY, []) || [];
  const saveFollows = (list) => store.set(KEY, list.slice(0, MAX));
  const idFor = (article) => String(NF.hash(article.url || article.title));
  const isFollowing = (article) => !!article && follows().some((f) => f.id === idFor(article));

  async function check(list = follows()) {
    if (!list.length) return [];
    const res = await fetch('/api/follow/check', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ stories: list.map(({ id, title, description, seen, figures }) => ({ id, title, description, seen, figures })) }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    (data.stories || []).forEach((r) => results.set(r.id, r));
    lastCheck = Date.now();
    updateBadge();
    return data.stories || [];
  }

  function unread(r) {
    return r ? (r.new_count || 0) + (r.changes?.length ? 1 : 0) : 0;
  }

  function updateBadge() {
    const list = follows();
    const total = list.reduce((n, f) => n + unread(results.get(f.id)), 0);
    document.querySelectorAll('[data-follow="open"]').forEach((b) => {
      b.hidden = !list.length;
      b.setAttribute('aria-label', total ? `Followed stories, ${total} ${total === 1 ? 'update' : 'updates'}` : 'Followed stories');
    });
    document.querySelectorAll('.follow-count').forEach((el) => {
      el.textContent = total || '';
      el.hidden = !total;
    });
  }

  // ------------------------------------------------------------ follow button
  function syncButton() {
    const btn = document.getElementById('modalFollowBtn');
    const art = NF.state.current;
    if (!btn || !art) return;
    const on = isFollowing(art);
    btn.classList.toggle('active', on);
    btn.lastElementChild.textContent = on ? 'Following' : 'Follow';
    btn.title = on ? 'Stop following this story' : 'Get new reports and changed figures for this story';
  }

  async function toggleFollow() {
    const art = NF.state.current;
    if (!art) return;
    const id = idFor(art);
    let list = follows();
    if (list.some((f) => f.id === id)) {
      saveFollows(list.filter((f) => f.id !== id));
      results.delete(id);
      syncButton(); updateBadge();
      toast('Stopped following this story.', false);
      return;
    }
    if (list.length >= MAX) { toast(`You can follow up to ${MAX} stories. Unfollow one first.`); return; }
    const entry = {
      id, title: art.title, description: art.description || '', url: art.url,
      source: art.source?.name || '', followedAt: new Date().toISOString(),
      seen: [art.url, ...(art.coverage || []).map((c) => c.url)].filter(Boolean),
      figures: {},
    };
    list = [entry, ...list];
    saveFollows(list);
    syncButton();
    updateBadge();          // the bell appears now, not after the network check
    // Start "caught up": everything reported so far counts as seen, and today's
    // figures become the baseline for spotting changes.
    try {
      const [r] = await check([entry]);
      if (r) markRead(id, r, { silent: true });
    } catch { /* the next background check will set the baseline */ }
    updateBadge();
    toast('Following. The bell at the top shows new reports and changed figures.', false);
  }

  function markRead(id, r = results.get(id), { silent = false } = {}) {
    if (!r) return;
    const list = follows().map((f) => (f.id === id ? {
      ...f,
      seen: [...new Set([...(f.seen || []), ...(r.all_urls || [])])].slice(-300),
      figures: Object.fromEntries(Object.entries(r.figures || {}).map(([k, v]) => [k, { value: v.value, figure: v.figure }])),
      readAt: new Date().toISOString(),
    } : f));
    saveFollows(list);
    results.set(id, { ...r, new: [], new_count: 0, changes: [] });
    updateBadge();
    if (!silent) renderPanel();
  }

  // ----------------------------------------------------------------- panel
  function renderPanel() {
    const body = document.getElementById('followBody');
    if (!body) return;
    const list = follows();
    if (!list.length) {
      body.innerHTML = '<p class="sem-empty">You aren\'t following any stories. Open a story and tap Follow.</p>';
      return;
    }
    body.innerHTML = list.map((f) => {
      const r = results.get(f.id);
      const changes = (r?.changes || []).map((c) => `<li class="follow-change">
          <strong>${esc(c.label)}:</strong> ${c.from ? `${esc(c.from)} → ` : 'now '}<strong>${esc(c.figure)}</strong>
          <span>· ${esc(c.source)}${c.publishedAt ? `, ${esc(timeAgo(c.publishedAt))}` : ''}</span></li>`).join('');
      const fresh = (r?.new || []).map((a, i) => `<li class="follow-new" data-id="${esc(f.id)}" data-i="${i}" tabindex="0">
          <span class="follow-src">${esc(a.source?.name || '')}</span> ${esc(a.title)}
          <span class="follow-time">${esc(timeAgo(a.publishedAt))}</span></li>`).join('');
      const status = !r ? '<span class="follow-status">Checking…</span>'
        : (r.new_count || r.changes?.length)
          ? `<span class="follow-status is-new">${r.new_count ? `${r.new_count} new ${r.new_count === 1 ? 'report' : 'reports'}` : ''}${r.new_count && r.changes.length ? ' · ' : ''}${r.changes.length ? 'figures changed' : ''}</span>`
          : `<span class="follow-status">Up to date${r.matches ? ` · ${r.matches} ${r.matches === 1 ? 'report' : 'reports'} today` : ' · no reports in the last 48 h'}</span>`;
      return `<section class="follow-item">
        <div class="follow-head">
          <div><div class="follow-title">${esc(f.title)}</div>
            <div class="follow-meta">Followed ${esc(timeAgo(f.followedAt))} · ${status}</div></div>
          <div class="follow-actions">
            ${r && unread(r) ? `<button type="button" class="btn btn-sm btn-glass" data-read="${esc(f.id)}">Mark read</button>` : ''}
            <button type="button" class="btn btn-sm btn-link" data-unfollow="${esc(f.id)}">Unfollow</button>
          </div>
        </div>
        ${changes ? `<ul class="follow-changes">${changes}</ul>` : ''}
        ${fresh ? `<ul class="follow-news">${fresh}</ul>` : ''}
      </section>`;
    }).join('') + '<p class="ai-meta mb-0">Your followed stories stay in this browser. Figures are copied from the outlets, never generated.</p>';

    body.querySelectorAll('[data-read]').forEach((b) => b.addEventListener('click', () => markRead(b.dataset.read)));
    body.querySelectorAll('[data-unfollow]').forEach((b) => b.addEventListener('click', () => {
      saveFollows(follows().filter((f) => f.id !== b.dataset.unfollow));
      results.delete(b.dataset.unfollow);
      updateBadge(); renderPanel(); syncButton();
    }));
    body.querySelectorAll('.follow-new').forEach((li) => {
      const open = () => {
        const a = results.get(li.dataset.id)?.new?.[Number(li.dataset.i)];
        if (!a) return;
        bootstrap.Modal.getOrCreateInstance(document.getElementById('followModal')).hide();
        NF.openArticle(a);
      };
      li.addEventListener('click', open);
      li.addEventListener('keydown', (e) => { if (e.key === 'Enter') open(); });
    });
  }

  async function openPanel() {
    const modal = document.getElementById('followModal');
    if (!modal) return;
    renderPanel();
    bootstrap.Modal.getOrCreateInstance(modal).show();
    if (Date.now() - lastCheck > 60 * 1000) {
      try { await check(); } catch { toast("Couldn't check for updates. Try again in a moment."); }
      renderPanel();
    }
  }

  async function backgroundCheck() {
    if (!follows().length || !navigator.onLine || document.hidden) return;
    if (Date.now() - lastCheck < RECHECK_MS) return;
    try { await check(); } catch { /* quiet: try again next time */ }
  }

  document.addEventListener('DOMContentLoaded', () => {
    document.getElementById('modalFollowBtn')?.addEventListener('click', toggleFollow);
    document.querySelectorAll('[data-follow="open"]').forEach((b) => b.addEventListener('click', openPanel));
    updateBadge();
    setTimeout(backgroundCheck, 2500);              // after the feed has loaded
    setInterval(backgroundCheck, RECHECK_MS);
    document.addEventListener('visibilitychange', backgroundCheck);
  });
  document.addEventListener('nf:article-open', syncButton);

  NF.follow = { check, isFollowing, openPanel };
})();

/* NewsFlash X: glossary highlighting (Current Affairs, Phase 2).
 *
 * Marks economy, banking and government terms in story text ("repo rate",
 * "CRR", "CEPA") as small buttons; tapping one shows its one-line meaning.
 * Terms come from /api/glossary (services/glossary.py), loaded once per release.
 * Acronyms match case-sensitively (CRR, not "crr"); words match in any case.
 */
(() => {
  'use strict';

  const MAX_MARKS = 6;          // per block of text: enough to help, not enough to clutter
  const SKIP = 'a, button, code, input, textarea, .gloss, .gloss-pop';
  let terms = null;              // [{term, category, meaning, aliases}]
  let loading = null;
  let matchers = null;           // [{re, entry}] longest phrases first

  const version = () => (document.querySelector('script[src*="glossary.js"]')?.src.match(/[?&]v=([\w-]+)/) || [])[1] || 'dev';

  function load() {
    if (terms) return Promise.resolve(terms);
    if (!loading) {
      loading = fetch(`/api/glossary?v=${version()}`)
        .then((r) => (r.ok ? r.json() : { terms: [] }))
        .then((d) => { terms = d.terms || []; build(); return terms; })
        .catch(() => { loading = null; return []; });
    }
    return loading;
  }

  const escRe = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  // An acronym-like name (CRR, G-Secs, BoP, UPI) is matched exactly; a phrase in any case.
  const exact = (name) => /[A-Z].*[A-Z]|^[A-Z]{2,}/.test(name) && !/\s[a-z]/.test(name);

  function build() {
    const names = [];
    terms.forEach((entry) => [entry.term, ...(entry.aliases || [])].forEach((n) => names.push({ n, entry })));
    names.sort((a, b) => b.n.length - a.n.length);
    matchers = names.map(({ n, entry }) => ({
      entry,
      re: new RegExp(`(^|[^\\w-])(${escRe(n).replace(/\s+/g, '\\s+')})(?=$|[^\\w-])`, exact(n) ? '' : 'i'),
    }));
  }

  /* Wrap the first mention of up to MAX_MARKS terms inside `root`. */
  function mark(root) {
    if (!root || !matchers) return 0;
    const seen = new Set([...root.querySelectorAll('.gloss')].map((b) => b.dataset.term));
    let marked = 0;
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
      acceptNode: (n) => (n.nodeValue.trim().length > 2 && !n.parentElement.closest(SKIP)
        ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_REJECT),
    });
    const nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    for (const node of nodes) {
      let best = null;
      for (const m of matchers) {
        if (seen.has(m.entry.term)) continue;
        const hit = m.re.exec(node.nodeValue);
        if (hit && (!best || hit.index + hit[1].length < best.start)) {
          best = { start: hit.index + hit[1].length, text: hit[2], entry: m.entry };
        }
      }
      if (!best) continue;
      const after = node.splitText(best.start);
      after.nodeValue = after.nodeValue.slice(best.text.length);
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'gloss';
      btn.dataset.term = best.entry.term;
      btn.textContent = best.text;
      btn.setAttribute('aria-label', `${best.text}: what it means`);
      btn.setAttribute('aria-expanded', 'false');
      node.parentNode.insertBefore(btn, after);
      seen.add(best.entry.term);
      marked += 1;
      if (marked >= MAX_MARKS) break;
      nodes.push(after);   // the rest of this text may hold another term
    }
    return marked;
  }

  // ------------------------------------------------------------------ popover
  let pop = null;
  let owner = null;
  function close() {
    if (!pop) return;
    pop.remove();
    owner?.setAttribute('aria-expanded', 'false');
    owner?.removeAttribute('aria-describedby');
    pop = null;
    owner = null;
  }

  function open(btn) {
    const entry = terms?.find((t) => t.term === btn.dataset.term);
    if (!entry) return;
    close();
    pop = document.createElement('div');
    pop.className = 'gloss-pop';
    pop.id = 'glossPop';
    pop.setAttribute('role', 'tooltip');
    const strong = document.createElement('strong');
    strong.textContent = entry.term;
    const cat = document.createElement('span');
    cat.className = 'gloss-cat';
    cat.textContent = entry.category;
    const p = document.createElement('p');
    p.textContent = entry.meaning;
    pop.append(strong, cat, p);
    document.body.appendChild(pop);
    const r = btn.getBoundingClientRect();
    const w = Math.min(320, window.innerWidth - 24);
    pop.style.width = `${w}px`;
    pop.style.left = `${Math.max(12, Math.min(r.left + window.scrollX, window.scrollX + window.innerWidth - w - 12))}px`;
    const below = r.bottom + 8 + pop.offsetHeight < window.innerHeight;
    pop.style.top = `${(below ? r.bottom + 8 : r.top - pop.offsetHeight - 8) + window.scrollY}px`;
    owner = btn;
    btn.setAttribute('aria-expanded', 'true');
    btn.setAttribute('aria-describedby', 'glossPop');
  }

  document.addEventListener('click', (e) => {
    const btn = e.target.closest('.gloss');
    if (btn) {
      e.preventDefault();
      e.stopPropagation();
      if (owner === btn) close(); else open(btn);
      return;
    }
    if (!e.target.closest('.gloss-pop')) close();
  }, true);
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && pop) { e.stopPropagation(); const b = owner; close(); b?.focus(); }
  }, true);
  window.addEventListener('scroll', close, { passive: true });

  // ------------------------------------------------------- story text in the article modal
  const WATCH = ['modalDescription', 'modalContent', 'readerSection'];
  document.addEventListener('DOMContentLoaded', () => {
    const modal = document.getElementById('articleModal');
    if (!modal) return;
    const run = () => load().then(() => WATCH.forEach((id) => mark(document.getElementById(id))));
    modal.addEventListener('shown.bs.modal', run);
    // Full text and the offline reader arrive after the modal opens.
    let queued = false;
    const observer = new MutationObserver((records) => {
      if (queued || !modal.classList.contains('show')) return;
      if (records.every((r) => [...r.addedNodes].every((n) => n.classList?.contains('gloss')))) return;
      queued = true;
      requestAnimationFrame(() => { queued = false; run(); });
    });
    WATCH.forEach((id) => {
      const el = document.getElementById(id);
      if (el) observer.observe(el, { childList: true, subtree: true });
    });
    modal.addEventListener('hide.bs.modal', close);
  });

  window.NFGlossary = { load, mark, close, get terms() { return terms; } };
})();

/* NewsFlash X: share a story (Phase 3).
 *
 * Shares the story's own page (/story/<id>/<slug>), which shows every outlet's
 * version and draws a WhatsApp preview with the headline. The phone's share
 * sheet where there is one; otherwise the link is copied.
 */
(() => {
  'use strict';

  function link(article) {
    if (article?.sid) return `${location.origin}/story/${article.sid}/${article.slug || 'story'}`;
    return article?.url || location.href;   // a story saved before share links existed
  }

  function text(article) {
    const n = article.sources_count || 1;
    return n > 1 ? `${article.title}: see how ${n} outlets reported it` : article.title;
  }

  /* Returns 'shared', 'copied', 'cancelled' or 'shown' (the link printed for copying by hand). */
  async function share(article, say) {
    const url = link(article);
    if (navigator.share) {
      try {
        await navigator.share({ title: article.title, text: text(article), url });
        return 'shared';
      } catch (e) {
        if (e?.name === 'AbortError') return 'cancelled';
      }
    }
    try {
      await navigator.clipboard.writeText(url);
      say('Link copied. Paste it into WhatsApp or anywhere.');
      return 'copied';
    } catch {
      say(`Copy this link: ${url}`);
      return 'shown';
    }
  }

  window.NFShare = { link, share, text };

  // The share button in the story pop-up of the main app.
  document.addEventListener('DOMContentLoaded', () => {
    const btn = document.getElementById('modalShareBtn');
    if (!btn) return;
    btn.addEventListener('click', () => {
      const article = window.NF?.state?.current;
      if (article) share(article, (msg) => window.NF?.toast?.(msg, false));
    });
  });
})();

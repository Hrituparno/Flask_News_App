/* NewsFlash X: the story page (/story/<id>). The page is complete without
 * JavaScript; this only adds the Share and Analyze buttons. */
(() => {
  'use strict';
  document.addEventListener('DOMContentLoaded', () => {
    let data = {};
    try { data = JSON.parse(document.getElementById('initial-data')?.textContent || '{}'); } catch { return; }
    const article = data.article;
    if (!article) return;
    const note = document.getElementById('shareNote');
    const say = (msg) => { if (note) note.textContent = msg; };

    const shareBtn = document.querySelector('[data-share]');
    if (shareBtn && window.NFShare) {
      shareBtn.hidden = false;
      shareBtn.addEventListener('click', () => window.NFShare.share(article, say));
    }
    const analyzeBtn = document.querySelector('[data-story-analyze]');
    if (analyzeBtn && window.NF?.openArticle) {
      analyzeBtn.hidden = false;
      analyzeBtn.addEventListener('click', () => window.NF.openArticle(article, { analyze: true }));
    }
  });
})();

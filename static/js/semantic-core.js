/* NewsFlash X — semantic search maths (pure functions, no DOM, no model).
 *
 * The embedding model (semantic.js) turns text into 384-number vectors whose
 * direction encodes meaning; vectors are L2-normalised, so the dot product IS
 * the cosine similarity. Everything here works on those vectors and is unit
 * tested in Node (tests/js/semantic-core.test.js) with a fake embedder.
 */
(function (root) {
  'use strict';

  // Similarity floors, tuned for all-MiniLM-L6-v2 on news headlines:
  // ~0.2 is unrelated, ~0.35 is same topic, ~0.55+ is the same event.
  const STORY_MIN = 0.3;
  const SENTENCE_MIN = 0.35;

  function dot(a, b) {
    let s = 0;
    for (let i = 0; i < a.length; i += 1) s += a[i] * b[i];
    return s;
  }

  // What the model reads per story: the headline plus the summary's first
  // sentence, capped at ~32 words. The cost of running the model grows with
  // text length, and on a phone this is several times faster than the whole
  // summary while keeping what a story is about.
  const STORY_WORDS = 32;
  function storyText(s) {
    const first = (s.description || '').split(/(?<=[.!?])\s+/)[0] || '';
    const words = `${s.title || ''}. ${first}`.trim().split(/\s+/);
    return words.slice(0, STORY_WORDS).join(' ');
  }

  function splitSentences(text) {
    return (text || '')
      .replace(/…$/, '')
      .split(/(?<=[.!?])\s+(?=[A-Z0-9“"‘'])/)
      .map((t) => t.trim())
      .filter((t) => t.split(/\s+/).length >= 5 && !/…$/.test(t));
  }

  // Top stories for a query vector: [{story, score}], best first.
  function rankStories(queryVec, storyVecs, stories, { k = 12, min = STORY_MIN } = {}) {
    return stories
      .map((story, i) => ({ story, score: storyVecs[i] ? dot(queryVec, storyVecs[i]) : -1 }))
      .filter((r) => r.score >= min)
      .sort((a, b) => b.score - a.score)
      .slice(0, k);
  }

  // Candidate answer sentences from the best stories: [{text, story}].
  function candidateSentences(ranked, { stories = 6, perStory = 3 } = {}) {
    const out = [];
    ranked.slice(0, stories).forEach(({ story }) => {
      const sentences = [story.title, ...splitSentences(story.description)];
      [...new Set(sentences)].slice(0, perStory + 1).forEach((text) => out.push({ text, story }));
    });
    return out;
  }

  // Best sentences, at most one per story, so the answer draws on several outlets.
  function pickSentences(queryVec, sentenceVecs, candidates, { k = 3, min = SENTENCE_MIN } = {}) {
    const scored = candidates
      .map((c, i) => ({ ...c, score: dot(queryVec, sentenceVecs[i]) }))
      .filter((c) => c.score >= min)
      .sort((a, b) => b.score - a.score);
    const seen = new Set();
    const out = [];
    for (const c of scored) {
      const key = c.story.url;
      if (seen.has(key)) continue;
      seen.add(key);
      out.push(c);
      if (out.length === k) break;
    }
    return out;
  }

  function looksLikeQuestion(q) {
    return /\?\s*$/.test(q) || /^(what|who|why|how|when|where|which|is|are|did|does|will|can)\b/i.test(q.trim());
  }

  const api = { dot, storyText, STORY_WORDS, splitSentences, rankStories, candidateSentences, pickSentences,
    looksLikeQuestion, STORY_MIN, SENTENCE_MIN };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.NFSemanticCore = api;
}(typeof self !== 'undefined' ? self : this));

// Run with: node --test tests/js
// The real model is replaced by a tiny bag-of-concepts embedder, so these tests
// check the ranking and answer-picking logic, not the model's quality.
const test = require('node:test');
const assert = require('node:assert/strict');
const Core = require('../../static/js/semantic-core.js');

// Words that mean the same thing share a concept dimension (what an embedding model learns).
const CONCEPTS = {
  rate: 0, rates: 0, repo: 0, hike: 0, raises: 0, interest: 0, rbi: 0, tightening: 0,
  job: 1, jobs: 1, layoffs: 1, cuts: 1, redundancies: 1, fired: 1,
  tiger: 2, zoo: 2, vandalur: 2,
  protest: 3, protesters: 3, rally: 3, rallies: 3, march: 3,
};
function embed(text) {
  const v = new Array(5).fill(0);
  (text.toLowerCase().match(/[a-z]+/g) || []).forEach((w) => { if (w in CONCEPTS) v[CONCEPTS[w]] += 1; });
  v[4] = 0.05; // a little shared "news" signal so unrelated texts aren't exactly orthogonal
  const n = Math.hypot(...v);
  return v.map((x) => x / n);
}

const stories = [
  { url: 'a', title: 'RBI raises repo rate to 6%', description: 'The Reserve Bank tightened policy. Economists expect more hikes next year.', source: { name: 'Mint' } },
  { url: 'b', title: 'Tech firm announces 2,000 redundancies', description: 'Staff were told on Monday. Layoffs follow weak sales.', source: { name: 'BBC' } },
  { url: 'c', title: 'Escaped Vandalur tiger recaptured', description: 'Forest officials caught the big cat after eight days.', source: { name: 'The Hindu' } },
];
const vecs = stories.map((s) => embed(Core.storyText(s)));

test('dot product of normalised vectors is cosine similarity', () => {
  assert.ok(Math.abs(Core.dot(embed('rate'), embed('rate')) - 1) < 1e-9);
});

test('ranks by meaning, not shared words', () => {
  const ranked = Core.rankStories(embed('job cuts'), vecs, stories);
  assert.equal(ranked[0].story.url, 'b');           // "job cuts" finds "redundancies" / "layoffs"
  assert.equal(ranked.length, 1);                    // unrelated stories fall below the floor
});

test('nothing related returns nothing', () => {
  assert.deepEqual(Core.rankStories(embed('cricket world cup'), vecs, stories), []);
});

test('answer sentences come from different stories', () => {
  const twin = { ...stories[0], url: 'a2', source: { name: 'ET' } };
  const all = [...stories, twin];
  const ranked = Core.rankStories(embed('interest rate hike'), all.map((s) => embed(Core.storyText(s))), all);
  const cands = Core.candidateSentences(ranked);
  const picked = Core.pickSentences(embed('interest rate hike'), cands.map((c) => embed(c.text)), cands, { min: 0.3 });
  const urls = picked.map((p) => p.story.url);
  assert.equal(new Set(urls).size, urls.length);
  assert.ok(urls.includes('a') && urls.includes('a2'));
});

test('splits summaries into sentences and drops truncated ones', () => {
  const s = Core.splitSentences('The Reserve Bank tightened policy today. Economists expect more hikes next year. The governor said…');
  assert.deepEqual(s, ['The Reserve Bank tightened policy today.', 'Economists expect more hikes next year.']);
});

test('detects questions', () => {
  assert.ok(Core.looksLikeQuestion('What is happening with interest rates?'));
  assert.ok(Core.looksLikeQuestion('why are people protesting'));
  assert.ok(!Core.looksLikeQuestion('job cuts'));
});

test('the model reads headline + first summary sentence, capped', () => {
  const long = { title: 'RBI raises repo rate to 6%', description: `The Reserve Bank tightened policy. ${'More detail '.repeat(40)}` };
  const t = Core.storyText(long);
  assert.ok(t.startsWith('RBI raises repo rate to 6%. The Reserve Bank tightened policy.'));
  assert.ok(!t.includes('More detail'));
  const wordy = { title: 'word '.repeat(50).trim(), description: '' };
  assert.equal(Core.storyText(wordy).split(' ').length, Core.STORY_WORDS);
});

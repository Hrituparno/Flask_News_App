// Stand-in for @huggingface/transformers in browser tests: the same API,
// a tiny "bag of concepts" model instead of MiniLM (no 23 MB download in CI).
const C = { rate:0, rates:0, repo:0, hike:0, hikes:0, raises:0, interest:0, rbi:0, inflation:0, tightened:0,
  job:1, jobs:1, layoffs:1, cuts:1, redundancies:1, bus:2, gorge:2, pilgrims:2, crash:2, accident:2,
  blast:3, explosion:3, factory:3, serbia:3, serbian:3 };
function vec(t) { const v = new Array(5).fill(0); (t.toLowerCase().match(/[a-z]+/g)||[]).forEach(w => { if (w in C) v[C[w]]++; });
  v[4] = 0.05; const n = Math.hypot(...v); return v.map(x => x/n); }
export const env = {};
export async function pipeline(task, model, opts) {
  for (let i = 1; i <= 4; i++) { opts.progress_callback?.({ status:'progress', file:'model.onnx', loaded: i*6e6, total: 24e6 }); await new Promise(r=>setTimeout(r,150)); }
  return async (texts) => ({ tolist: () => texts.map(vec) });
}

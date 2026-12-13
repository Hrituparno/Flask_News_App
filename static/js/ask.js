/* NewsFlash X — "Ask the Article": a grounded chat drawer inside the article modal.
 * Conversations persist per article in LocalStorage (capped and pruned oldest-first). */
(() => {
  'use strict';
  const { store, api, slim, hash, toast, modeLabel, DAY } = window.NF;

  const INDEX_KEY = 'chat_index';
  const MAX_CHATS = 30;
  const MAX_MESSAGES = 30;
  const HISTORY_SENT = 6;

  let article = null;
  let messages = [];
  let busy = false;

  const chatKey = (url) => `chat_${hash(url || '')}`;
  const $ = (id) => document.getElementById(id);

  function save() {
    if (!article) return;
    const k = chatKey(article.url);
    if (!messages.length) { store.remove(k); return; }
    store.set(k, { url: article.url, title: article.title, messages: messages.slice(-MAX_MESSAGES) }, DAY);
    let index = store.get(INDEX_KEY, []).filter((e) => e.k !== k && Date.now() - e.t < DAY);
    index.push({ k, t: Date.now() });
    while (index.length > MAX_CHATS) store.remove(index.shift().k);
    store.set(INDEX_KEY, index);
  }

  function bubble(msg) {
    const el = document.createElement('div');
    el.className = `chat-msg chat-${msg.role}`;
    const body = document.createElement('div');
    body.className = 'chat-bubble';
    body.textContent = msg.content; // never innerHTML for model output
    el.appendChild(body);
    if (msg.role === 'assistant' && msg.mode) {
      const meta = document.createElement('div');
      meta.className = 'ai-meta';
      meta.textContent = modeLabel(msg.mode, msg.full_text, msg.provider, msg.model);
      el.appendChild(meta);
    }
    return el;
  }

  function render() {
    const log = $('chatLog');
    log.innerHTML = '';
    if (!messages.length) {
      log.innerHTML = `<div class="chat-empty">
        <div class="chat-empty-icon">💬</div>
        <p class="mb-1 fw-semibold">Ask anything about this story</p>
        <p class="small opacity-50 mb-0">${document.body.dataset.ai === '1'
          ? "Answers come from the article itself. If it doesn't cover something, the AI will say so."
          : 'Answers are passages quoted from the article. Ask about people, numbers, places or what happens next.'}</p>
      </div>`;
    } else {
      messages.forEach((m) => log.appendChild(bubble(m)));
    }
    if (busy) {
      const t = document.createElement('div');
      t.className = 'chat-msg chat-assistant';
      t.innerHTML = '<div class="chat-bubble chat-typing"><span></span><span></span><span></span></div>';
      log.appendChild(t);
    }
    log.scrollTop = log.scrollHeight;
    $('chatClear').hidden = !messages.length;
  }

  async function send(question) {
    question = (question || '').trim();
    if (!question || busy || !article) return;
    const history = messages.slice(-HISTORY_SENT).map(({ role, content }) => ({ role, content }));
    messages.push({ role: 'user', content: question });
    busy = true; render(); save();
    $('chatInput').value = '';
    const asked = article;
    try {
      const data = await api('/api/ask', { article: slim(asked), question, history });
      if (asked !== article) return; // user switched story mid-flight
      messages.push({ role: 'assistant', content: data.answer, mode: data.mode, full_text: data.full_text, provider: data.provider, model: data.model });
    } catch (e) {
      if (asked === article) messages.pop(); // let them retry the same question
      $('chatInput').value = question;
      toast(e.message || 'Could not reach the AI. Try again.');
    } finally {
      busy = false;
      if (asked === article) { render(); save(); }
    }
  }

  function open() {
    $('chatDrawer').classList.add('open');
    $('chatDrawer').setAttribute('aria-hidden', 'false');
    setTimeout(() => $('chatInput').focus(), 250);
  }
  function close() {
    $('chatDrawer').classList.remove('open');
    $('chatDrawer').setAttribute('aria-hidden', 'true');
  }

  document.addEventListener('nf:article-open', (e) => {
    article = e.detail.article;
    busy = false;
    messages = store.get(chatKey(article.url), {})?.messages || [];
    $('chatArticleTitle').textContent = article.title || '';
    $('askBtnCount').textContent = messages.length ? `· ${Math.ceil(messages.length / 2)}` : '';
    close();
    render();
  });

  document.addEventListener('DOMContentLoaded', () => {
    $('askBtn')?.addEventListener('click', open);
    $('chatClose')?.addEventListener('click', close);
    $('chatClear')?.addEventListener('click', () => { messages = []; save(); render(); });
    $('chatForm')?.addEventListener('submit', (e) => { e.preventDefault(); send($('chatInput').value); });
    $('chatInput')?.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(e.target.value); }
      if (e.key === 'Escape') { e.stopPropagation(); close(); }
    });
    document.querySelectorAll('.chat-chip').forEach((chip) => chip.addEventListener('click', () => send(chip.dataset.q)));
    $('articleModal')?.addEventListener('hidden.bs.modal', close);
  });
})();

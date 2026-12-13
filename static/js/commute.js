/* NewsFlash X — Commute Mode: hands-free audio briefings via the Web Speech API.
 *
 * Zero API calls: each ~30-second script is built in the browser from the
 * story's cached AI summary (if it has been analysed) or the publisher's own
 * summary. Because nothing is awaited, speech starts inside the tap itself,
 * which iOS Safari requires. Playback speaks one sentence per utterance: Chrome silently stops long
 * utterances after ~15 s, and short ones make pause/resume and progress precise.
 * Pause is implemented as cancel + resume-from-sentence because
 * speechSynthesis.pause() is unreliable on Android and some desktop browsers. */
(() => {
  'use strict';
  const { state: app, store, toast, safeUrl, getAnalysis, getSaved } = window.NF;

  const synth = window.speechSynthesis;
  const MAX_STORIES = 12;
  const MAX_WORDS = 80; // ≈ 30 seconds at normal speed
  const RATES = [1, 1.15, 1.3, 1.5, 0.9];
  const prefs = { rate: 1, voice: '', full: false, ...store.get('commute_prefs', {}) };
  const MAX_FULL_WORDS = 1500; // ~10 minutes: plenty for a full saved story

  const player = {
    queue: [], idx: 0, sent: 0, playing: false, token: 0,
    utter: null, watchdog: null,
  };

  const $ = (id) => document.getElementById(id);
  const sentences = (text) => (text.match(/[^.!?…]+[.!?…]+["”’')]*|\S[^.!?…]*$/g) || [text]).map((s) => s.trim()).filter(Boolean);

  // ---------------------------------------------------------------- voices
  function englishVoices() {
    return synth.getVoices().filter((v) => /^en(-|_|$)/i.test(v.lang));
  }
  function pickVoice() {
    const voices = englishVoices();
    return voices.find((v) => v.voiceURI === prefs.voice)
      || voices.find((v) => /natural|neural|online|google/i.test(v.name) && /en-(US|GB|IN)/i.test(v.lang))
      || voices.find((v) => v.default) || voices[0] || null;
  }
  function fillVoiceSelect() {
    const sel = $('cmVoice');
    if (!sel) return;
    const voices = englishVoices();
    const chosen = pickVoice();
    sel.innerHTML = '';
    voices.forEach((v) => {
      const o = document.createElement('option');
      o.value = v.voiceURI; o.textContent = `${v.name.replace(/^(Microsoft|Google)\s*/i, '')} (${v.lang})`;
      if (chosen && v.voiceURI === chosen.voiceURI) o.selected = true;
      sel.appendChild(o);
    });
    sel.disabled = !voices.length;
  }

  // ------------------------------------------------------------- briefing
  const trimWords = (text, n) => {
    const words = text.split(/\s+/).filter(Boolean);
    if (words.length <= n) return text;
    const cut = words.slice(0, n).join(' ');
    const lastStop = Math.max(cut.lastIndexOf('. '), cut.lastIndexOf('! '), cut.lastIndexOf('? '));
    return lastStop > cut.length * 0.5 ? cut.slice(0, lastStop + 1) : cut.replace(/[,;:]?$/, '.');
  };

  function scriptFor(article, playlist) {
    const source = article.source?.name || 'the newsroom';
    const title = article.title.replace(/[.!?]*$/, '.');
    const saved = getSaved(article.url);
    // Saved playlist + "full article" on: read the offline copy instead of a 30 s brief.
    if (playlist === 'saved' && prefs.full && saved?.paragraphs?.length) {
      return { script: trimWords(`From ${source}. ${title} ${saved.paragraphs.join(' ')}`, MAX_FULL_WORDS), ai: false, full: true };
    }
    const analysis = getAnalysis(article.url);
    const body = analysis?.summary?.length
      ? analysis.summary.join(' ')
      : (article.description || '').replace(/…$/, '.');
    return { script: trimWords(`From ${source}. ${title} ${body}`, MAX_WORDS), ai: !!analysis?.summary?.length };
  }

  function buildQueue(articles, playlist) {
    const limit = playlist === 'saved' ? 50 : MAX_STORIES;
    return articles.filter((a) => a && a.title).slice(0, limit).map((article) => {
      const { script, ai, full } = scriptFor(article, playlist);
      return { article, script, ai, full, parts: sentences(script) };
    });
  }

  function start(articles, label) {
    if (!synth) { toast('Audio isn’t available in this browser. Try Chrome, Edge or Safari.', false); return; }
    if (!articles.length) {
      toast(label === 'saved' ? 'No saved stories yet. Bookmark a few with 🔖 first.' : 'No stories on screen to play.');
      return;
    }
    stop(false);
    show();
    player.queue = buildQueue(articles, label);
    player.idx = 0; player.sent = 0;
    play();
  }

  // ------------------------------------------------------------- playback
  function clearTimers() { clearTimeout(player.watchdog); player.watchdog = null; }

  function speakCurrent() {
    const item = player.queue[player.idx];
    if (!item) { finish(); return; }
    const token = ++player.token;
    clearTimers();
    synth.cancel();

    const text = item.parts[player.sent];
    if (!text) { advanceStory(token); return; }
    const u = new SpeechSynthesisUtterance(text);
    const voice = pickVoice();
    if (voice) { u.voice = voice; u.lang = voice.lang; } else u.lang = 'en-US';
    u.rate = prefs.rate;
    const next = () => {
      if (token !== player.token || !player.playing) return;
      clearTimers();
      player.sent += 1;
      if (player.sent >= item.parts.length) advanceStory(token);
      else speakCurrent();
    };
    u.onend = next;
    u.onerror = (ev) => {
      if (token !== player.token || ev.error === 'interrupted' || ev.error === 'canceled') return;
      if (['not-allowed', 'synthesis-unavailable', 'synthesis-failed', 'audio-hardware', 'audio-busy', 'voice-unavailable'].includes(ev.error)) {
        // The engine itself is broken: stop rather than racing through the playlist.
        pause();
        $('commutePlayer').classList.add('expanded');
        // Common in in-app browsers and phones without a text-to-speech voice:
        // an information notice, not an error, and the transcript stays usable.
        toast('Audio isn’t available in this browser, so here’s the text instead. Try opening the site in Chrome.', false);
        return;
      }
      next();
    };
    player.utter = u; // keep a reference: Chrome can GC utterances and drop onend
    // Watchdog for engines that never fire onend.
    const ms = (text.split(/\s+/).length / (2.6 * prefs.rate)) * 1000 + 4000;
    player.watchdog = setTimeout(next, ms);
    synth.speak(u);
    updateUI();
  }

  function advanceStory(token) {
    if (token !== player.token) return;
    if (player.idx >= player.queue.length - 1) { finish(); return; }
    player.idx += 1; player.sent = 0;
    updateUI();
    setTimeout(() => { if (token === player.token && player.playing) speakCurrent(); }, 650);
  }

  function play() {
    if (!player.queue.length) return;
    player.playing = true;
    speakCurrent();
  }
  function pause() {
    player.playing = false; player.token++;
    clearTimers(); synth.cancel(); updateUI();
  }
  function toggle() { player.playing ? pause() : (player.queue.length ? play() : null); }
  function jump(delta) {
    if (!player.queue.length) return;
    // "Previous" restarts the current story if we're more than one sentence in.
    if (!(delta < 0 && player.sent > 1)) {
      player.idx = Math.max(0, Math.min(player.queue.length - 1, player.idx + delta));
    }
    player.sent = 0;
    player.playing ? speakCurrent() : updateUI();
  }
  function finish() {
    player.playing = false; player.token++; clearTimers(); synth.cancel();
    player.idx = Math.max(0, player.queue.length - 1);
    player.sent = player.queue[player.idx]?.parts.length || 0;
    updateUI();
    toast("That's your briefing. You're all caught up.", false);
  }
  function stop(hidePlayer = true) {
    player.playing = false; player.token++; clearTimers(); synth?.cancel();
    if (hidePlayer) { player.queue = []; hide(); }
  }

  // ------------------------------------------------------------------- UI
  function show() { $('commutePlayer').hidden = false; requestAnimationFrame(() => $('commutePlayer').classList.add('visible')); }
  function hide() { $('commutePlayer').classList.remove('visible'); setTimeout(() => { $('commutePlayer').hidden = true; }, 300); }

  function updateUI() {
    const el = $('commutePlayer');
    if (!el) return;
    const item = player.queue[player.idx];
    const idle = !player.queue.length;
    el.classList.toggle('is-idle', idle);
    el.classList.toggle('is-playing', player.playing);

    $('cmKicker').textContent = idle ? 'Commute Mode'
      : `Story ${player.idx + 1} of ${player.queue.length} · ${item.article.source?.name || 'News'}`;
    $('cmTitle').textContent = idle ? 'Pick a playlist to start listening' : item.article.title;
    $('cmSourceTag').textContent = item ? (item.full ? '📖 Full article' : item.ai ? '✨ AI summary' : 'Publisher summary') : '';

    const thumb = $('cmThumb');
    const src = item && safeUrl(item.article.urlToImage);
    thumb.style.backgroundImage = src ? `url("${src.replace(/"/g, '%22')}")` : '';

    $('cmPlay').textContent = player.playing ? '⏸' : '▶';
    $('cmPlay').setAttribute('aria-label', player.playing ? 'Pause' : 'Play');
    $('cmRate').textContent = `${prefs.rate}×`;
    $('cmSavedCount').textContent = app.bookmarks.length ? `(${app.bookmarks.length})` : '';

    // Progress across the whole playlist, sentence-accurate.
    let pct = 0;
    if (item) pct = ((player.idx + Math.min(1, player.sent / Math.max(1, item.parts.length))) / player.queue.length) * 100;
    $('cmProgress').style.width = `${pct}%`;

    // Transcript with the current sentence highlighted.
    const tr = $('cmTranscript');
    tr.innerHTML = '';
    if (item) item.parts.forEach((p, i) => {
      const s = document.createElement('span');
      s.textContent = p + ' ';
      if (i === player.sent && player.playing) s.className = 'now';
      tr.appendChild(s);
    });

    if ('mediaSession' in navigator && item) {
      try {
        navigator.mediaSession.metadata = new MediaMetadata({
          title: item.article.title, artist: item.article.source?.name || 'NewsFlash X', album: 'NewsFlash Commute',
          artwork: src ? [{ src, sizes: '512x512' }] : [],
        });
        navigator.mediaSession.playbackState = player.playing ? 'playing' : 'paused';
      } catch { /* optional */ }
    }
  }

  function wire() {
    if (!$('commutePlayer')) return;
    $('cmPlay').addEventListener('click', toggle);
    $('cmPrev').addEventListener('click', () => jump(-1));
    $('cmNext').addEventListener('click', () => jump(1));
    $('cmClose').addEventListener('click', () => stop(true));
    $('cmRate').addEventListener('click', () => {
      prefs.rate = RATES[(RATES.indexOf(prefs.rate) + 1) % RATES.length];
      store.set('commute_prefs', prefs);
      if (player.playing) speakCurrent(); else updateUI();
    });
    const fullToggle = $('cmFull');
    if (fullToggle) {
      fullToggle.checked = !!prefs.full;
      fullToggle.addEventListener('change', () => { prefs.full = fullToggle.checked; store.set('commute_prefs', prefs); });
    }
    $('cmVoice').addEventListener('change', (e) => {
      prefs.voice = e.target.value; store.set('commute_prefs', prefs);
      if (player.playing) speakCurrent();
    });
    $('cmMore').addEventListener('click', () => {
      const open = $('commutePlayer').classList.toggle('expanded');
      $('cmMore').setAttribute('aria-expanded', open);
    });
    $('cmTitle').addEventListener('click', () => {
      const item = player.queue[player.idx];
      if (item) window.NF.openArticle(item.article);
    });
    document.querySelectorAll('[data-commute]').forEach((b) => b.addEventListener('click', () => {
      const src = b.dataset.commute;
      if (src === 'saved') start(app.bookmarks.slice().reverse(), 'saved');
      else if (src === 'top') start(app.visible.length ? app.visible : app.feed, 'top');
      else if (src === 'open') { show(); updateUI(); }
    }));
    $('listenBtn')?.addEventListener('click', () => {
      if (!app.current) return;
      start([app.current], 'single');
      toast('Playing in Commute Mode below', false);
    });

    if ('mediaSession' in navigator) {
      const ms = navigator.mediaSession;
      try {
        ms.setActionHandler('play', play);
        ms.setActionHandler('pause', pause);
        ms.setActionHandler('nexttrack', () => jump(1));
        ms.setActionHandler('previoustrack', () => jump(-1));
      } catch { /* not all actions supported everywhere */ }
    }
    document.addEventListener('keydown', (e) => {
      if ($('commutePlayer').hidden || /input|textarea|select/i.test(e.target.tagName)) return;
      if (document.body.classList.contains('modal-open')) return;
      if (e.code === 'Space') { e.preventDefault(); toggle(); }
    });
    window.addEventListener('beforeunload', () => synth?.cancel());

    if (synth) {
      fillVoiceSelect();
      synth.addEventListener?.('voiceschanged', fillVoiceSelect);
    } else {
      $('cmVoice').disabled = true;
    }
    updateUI();
  }

  document.addEventListener('DOMContentLoaded', wire);
})();

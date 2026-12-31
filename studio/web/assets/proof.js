// Local proofreading intentionally has no access to the render queue or voice
// profiles. Keep both the text and the generated WAV transient.
const canSpeak = text => /[\p{L}\p{N}]/u.test(text);
const MAX_CHARS = 800, MAX_LINES = 16;

function fragments(input) {
  const text = input.replace(/[\x00-\x08\x0b\x0c\x0e-\x1f]/g, ' ').trim();
  if (!canSpeak(text)) return [];
  const symbols = Array.from(text);
  if (symbols.length <= MAX_CHARS) return [text];
  const parts = [];
  let first = 0;
  while (first < symbols.length) {
    let end = Math.min(first + MAX_CHARS, symbols.length);
    if (end < symbols.length) {
      for (let i = end - 1; i > first + MAX_CHARS / 2; --i) {
        if (/[\s。！？.!?；;，,]/.test(symbols[i])) { end = i + 1; break; }
      }
    }
    const part = symbols.slice(first, end).join('');
    if (canSpeak(part)) parts.push(part);
    first = end;
  }
  return parts;
}

export function proofQueue(entries) {
  return entries.flatMap(({line, index}) =>
    fragments(line.text).map(text => ({id: line.id, number: index + 1, text})));
}

export function proofBatch(queue, start) {
  let chars = 0;
  const batch = [];
  // Avoid mixing whole Chinese and English paragraphs under the same voice.
  const lang = text => /[\u3400-\u9fff]/u.test(text) ? 'zh' : 'en';
  for (let idx = start; idx < queue.length && batch.length < MAX_LINES; ++idx) {
    const item = queue[idx];
    const size = Array.from(item.text).length;
    if (size + chars > MAX_CHARS || (batch.length && lang(batch[0].text) !== lang(item.text))) break;
    chars += size;
    batch.push(item);
  }
  return batch;
}

export function readEnds(header, count) {
  const ends = (header || '').split(',').map(Number);
  if (ends.length !== count || ends.some((end, index) =>
    !Number.isSafeInteger(end) || end < 1 || (index && end <= ends[index - 1]))) {
    throw new Error('校听时间标记无效，请重新校听。');
  }
  return ends;
}

export function localVoice(voices, lang) {
  const matches = voices.filter(voice => voice.localService === true &&
    voice.lang?.toLowerCase().replaceAll('_','-').split('-')[0] === lang);
  return matches.find(voice => voice.lang?.toLowerCase() === (lang === 'zh' ? 'zh-cn' : 'en-us')) || matches[0];
}

export function installProof({icon, context, showLine, pausePlayback}) {
  const $ = id => document.getElementById(id);
  const desktop = document.documentElement.hasAttribute('data-desktop');
  const panel = $('proof-panel');
  const opener = $('proof-open');
  const player = new Audio();
  player.preload = 'auto';
  opener.setAttribute('aria-controls', 'proof-panel');
  opener.setAttribute('aria-expanded', 'false');
  panel.innerHTML = `<div class="proof-actions">
    <label class="proof-range"><span class="workbench-sr-only">校听范围</span>
      <select id="proof-scope" aria-label="校听范围">
        <option value="all">当前列表</option><option value="line">只听选中句</option><option value="from">从选中句往后</option>
      </select>
    </label>
    <div class="proof-transport" role="group" aria-label="校听控制">
      <button class="icon-button" id="proof-prev" aria-label="校听上一句" title="上一句">${icon('previous')}</button>
      <button class="button small primary" id="proof-toggle">开始校听</button>
      <button class="icon-button" id="proof-next" aria-label="校听下一句" title="下一句">${icon('next')}</button>
      <button class="icon-button" id="proof-stop" aria-label="停止校听" title="停止">${icon('stop')}</button>
    </div>
    <label class="proof-speed"><span class="workbench-sr-only">校听速度</span>
      <select id="proof-rate" aria-label="校听速度">
        <option value="0.8">0.8×</option><option value="1" selected>1×</option><option value="1.25">1.25×</option>
        <option value="1.5">1.5×</option><option value="1.75">1.75×</option><option value="2">2×</option>
      </select>
    </label>
    <label class="story-check"><input type="checkbox" id="proof-follow" checked/>跟随</label>
    <button class="icon-button" id="proof-close" aria-label="关闭校听" title="关闭校听">${icon('close')}</button>
  </div>
  <div class="proof-feedback"><span role="status" id="proof-status"></span>
  <span>系统朗读，仅供校文。不会生成配音或占用声线。</span></div>`;
  const toggle = $('proof-toggle'), status = $('proof-status');
  const scope = $('proof-scope'), rate = $('proof-rate'), follow = $('proof-follow');
  let pending = null, blobURL = '', utterance = null, generation = 0;
  let queue = [], cursor = 0, track = null, highlighted = null, owner = '';
  let phase = 'idle';

  function selected() {
    const {entries, selectedId} = context();
    const index = entries.findIndex(e => e.line.id === selectedId);
    if (scope.value === 'all') return entries;
    if (index < 0) return [];
    return scope.value === 'line' ? entries.slice(index, index + 1) : entries.slice(index);
  }

  function update() {
    if (panel.hidden) return;
    const active = phase !== 'idle';
    const entries = active ? null : selected();
    if (!active) {
      const count = entries.filter(e => canSpeak(e.line.text)).length;
      toggle.disabled = count === 0;
      status.textContent = count ? `可校听 ${count} 句` :
        (scope.value === 'all' ? '当前列表没有可朗读台词' : '请先点击要听的台词');
    } else toggle.disabled = phase === 'loading';
    $('proof-stop').disabled = !active;
    $('proof-prev').disabled = !active || queue[0]?.id === queue[cursor]?.id;
    $('proof-next').disabled = !active || queue.at(-1)?.id === queue[cursor]?.id;
    const labels = {idle:'开始校听', loading:'准备中', playing:'暂停', paused:'继续'};
    toggle.textContent = labels[phase];
    toggle.setAttribute('aria-label', labels[phase] + (phase === 'paused' || phase === 'playing' ? '校听' : ''));
  }

  function discard() {
    pending?.abort();
    pending = null;
    track = null;
    if (utterance) {
      utterance.onend = utterance.onerror = null;
      window.speechSynthesis.cancel();
      utterance = null;
    }
    if (blobURL) {
      player.pause();
      player.removeAttribute('src');
      player.load();
      URL.revokeObjectURL(blobURL);
      blobURL = '';
    }
  }

  function stop(message = '', failed = false) {
    ++generation;
    discard();
    highlighted?.classList.remove('proof-current');
    highlighted = null;
    owner = '';
    queue = [];
    cursor = 0;
    phase = 'idle';
    update();
    if (message) status.textContent = message;
    status.classList.toggle('failure', failed);
  }

  function close() {
    stop();
    panel.hidden = true;
    opener.setAttribute('aria-expanded', 'false');
    document.documentElement.style.removeProperty('--proof-space');
  }

  function current(ticket) {
    if (generation !== ticket) return false;
    if (owner !== context().bookId) { close(); return false; }
    return true;
  }

  function mark(index) {
    const item = queue[index];
    if (!item) return;
    cursor = index;
    highlighted?.classList.remove('proof-current');
    highlighted = showLine(item.id, follow.checked);
    highlighted?.classList.add('proof-current');
    status.textContent = `${phase === 'paused' ? '已暂停' : '校听中'} · 第 ${item.number} 句`;
    status.classList.remove('failure');
    update();
  }

  function advance(next) {
    if (next >= queue.length) stop('本次校听结束');
    else play(next);
  }

  function failed(ticket, error) {
    if (!current(ticket)) return;
    const message = error.name === 'NotAllowedError' ? '系统阻止播放，请点击重新开始。' :
      (error.name === 'TimeoutError' ? '本机朗读超时，请稍后重试。' : error.message);
    stop(message || '无法播放，请检查本机朗读设置。', true);
  }


  async function desktopRead(ticket) {
    const start = cursor;
    const batch = proofBatch(queue, start);
    const controller = new AbortController();
    pending = controller;
    const response = await fetch('/desktop/proof', {
      method: 'POST', credentials: 'same-origin', redirect: 'error',
      headers: {'Content-Type':'application/json', 'X-AIRead-Book':owner},
      body: JSON.stringify({lines: batch.map(row => row.text)}),
      signal: AbortSignal.any([controller.signal, AbortSignal.timeout(32000)])
    });
    if (!response.ok) {
      const body = await response.json().catch(() => ({}));
      throw new Error(body.error?.message || body.message || '系统朗读暂不可用，请检查 Windows 语音包。');
    }
    const ends = readEnds(response.headers.get('X-AIRead-Ends-Ms'), batch.length);
    const wav = await response.blob();
    if (!current(ticket)) return;
    if (!wav.type.startsWith('audio/wav') || !wav.size) throw new Error('系统没有返回校听音频。');
    pending = null;
    blobURL = URL.createObjectURL(wav);
    player.src = blobURL;
    player.playbackRate = Number(rate.value);
    track = {ticket, start, ends};
    await player.play();
    if (!current(ticket)) return;
    phase = 'playing';
    mark(start);
  }

  function browserRead(ticket) {
    const lang = /[\u3400-\u9fff]/.test(queue[cursor].text) ? 'zh' : 'en';
    const synth = window.speechSynthesis;
    const voice = synth && localVoice(synth.getVoices(), lang);
    if (!voice || !window.SpeechSynthesisUtterance) {
      throw new Error(`浏览器未提供本机${lang === 'zh' ? '中文' : '英文'}朗读，可安装系统语音或使用 Windows 桌面版。`);
    }
    const line = new SpeechSynthesisUtterance(queue[cursor].text);
    line.voice = voice;
    line.lang = voice.lang;
    line.rate = Number(rate.value);
    line.onend = () => {
      if (current(ticket)) {
        utterance = null;
        advance(cursor + 1);
      }
    };
    line.onerror = () => failed(ticket, new Error('本机浏览器朗读失败，请确认已安装系统语音。'));
    utterance = line;
    if (synth.paused) synth.resume();
    synth.speak(line);
    phase = 'playing';
    mark(cursor);
  }

  async function play(index) {
    const ticket = ++generation;
    discard();
    cursor = index;
    phase = 'loading';
    status.classList.remove('failure');
    status.textContent = `正在准备第 ${queue[index].number} 句…`;
    update();
    try {
      if (desktop) await desktopRead(ticket);
      else browserRead(ticket);
    } catch (error) { failed(ticket, error); }
  }

  player.ontimeupdate = () => {
    if (!track || phase !== 'playing' || !current(track.ticket) || player.currentSrc !== blobURL) return;
    const offset = track.ends.findIndex(end => player.currentTime * 1000 < end);
    if (offset >= 0 && track.start + offset !== cursor) mark(track.start + offset);
  };
  player.onended = () => {
    if (track && player.ended && current(track.ticket) && player.currentSrc === blobURL) {
      advance(track.start + track.ends.length);
    }
  };
  player.onerror = () => {
    if (track && player.error && player.currentSrc === blobURL) failed(track.ticket, new Error('校听音频解码失败。'));
  };
  toggle.onclick = async () => {
    if (phase === 'idle') {
      queue = proofQueue(selected());
      if (!queue.length) return update();
      owner = context().bookId;
      pausePlayback();
      await play(0);
    } else if (phase === 'playing') {
      phase = 'paused';
      if (desktop) player.pause();
      else window.speechSynthesis.pause();
      mark(cursor);
    } else if (phase === 'paused') {
      const ticket = generation;
      try {
        pausePlayback();
        if (desktop) await player.play();
        else window.speechSynthesis.resume();
        if (current(ticket)) {
          phase = 'playing';
          mark(cursor);
        }
      } catch (error) { failed(ticket, error); }
    }
  };
  $('proof-prev').onclick = () => {
    let i = cursor;
    while (i >= 0 && queue[i].id === queue[cursor].id) --i;
    while (i > 0 && queue[i - 1].id === queue[i].id) --i;
    if (i >= 0) play(i);
  };
  $('proof-next').onclick = () => {
    let i = cursor;
    while (i < queue.length && queue[i].id === queue[cursor].id) ++i;
    if (i < queue.length) play(i);
  };
  $('proof-stop').onclick = () => stop('已停止校听');
  scope.onchange = () => stop();
  rate.onchange = () => {
    player.playbackRate = Number(rate.value);
    if (!desktop && phase === 'playing') play(cursor);
  };
  $('proof-close').onclick = () => { close(); opener.focus({preventScroll:true}); };
  opener.onclick = () => {
    if (!panel.hidden) { close(); return; }
    opener.setAttribute('aria-expanded', 'true');
    panel.hidden = false;
    scope.value = context().selectedId ? 'from' : 'all';
    update();
    scope.focus({preventScroll:true});
  };
  const resize = new ResizeObserver(() => {
    const root = document.documentElement.style;
    if (!panel.hidden) root.setProperty('--proof-space', panel.offsetHeight + 'px');
    root.setProperty('--edit-space', panel.previousElementSibling.offsetHeight + 'px');
  });
  resize.observe(panel);
  resize.observe(panel.previousElementSibling);
  window.addEventListener('pagehide', close);
  document.addEventListener('play', event => {
    if (event.target !== player && phase !== 'idle') stop('校听已停止');
  }, true);
  panel.addEventListener('keydown', event => {
    if (event.key === 'Escape') $('proof-close').click();
  });
  return {update, stop, close};
}

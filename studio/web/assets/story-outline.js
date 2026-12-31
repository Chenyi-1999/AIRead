import {feelings, feelingName} from './acting.js';
import {scenes} from './story-view.js';

const pageSize = 20;

function view(icon) {
  return `<div class="outline-head modal-header"><div><h2 id="outline-title">全书情节与人物</h2>
    <p class="story-note" id="outline-source"></p></div>
    <button class="icon-button" data-outline="close" aria-label="关闭全书情节">${icon('close')}</button></div>
    <div class="outline-scroll">
      <div class="outline-filters">
        <label><span id="outline-person-label">说话人</span><select id="outline-person"><option value="">全部说话人</option></select></label>
        <label>场景<select id="outline-kind"><option value="">全部场景</option>
          ${Object.entries(scenes).map(([key, title]) => `<option value="${key}">${title}</option>`).join('')}
        </select></label>
        <label class="outline-find"><span id="outline-find-label">搜索情节</span><input type="search" id="outline-query" placeholder="章节、提要或人物名" maxlength="120" autocomplete="off"/></label>
        <label class="story-check"><input type="checkbox" id="outline-issues"/>只看有疑点的句子</label>
      </div>
      <div class="outline-pair" id="outline-pair" hidden>
        <label>对话对象<select id="outline-peer" aria-describedby="outline-pair-note"></select></label>
        <label class="story-check" id="outline-both" hidden><input type="checkbox" id="outline-replies"/>两人往来</label>
        <span class="story-note" id="outline-pair-note"></span>
      </div>
      <div id="outline-moods" role="group" aria-label="按人物外显情绪筛选"></div>
      <details id="outline-arc" hidden>
        <summary id="outline-arc-title"></summary>
        <div class="outline-arc-heading">
          <span class="story-note">每章选出建议强度最高的一句，点击定位原句。</span>
          <nav id="outline-arc-nav" aria-label="切换情绪章节">
            <button class="text-button" data-outline="arc-prev">前一组</button>
            <span id="outline-arc-range"></span>
            <button class="text-button" data-outline="arc-next">后一组</button>
          </nav>
        </div>
        <div id="outline-highlights"></div>
      </details>
      <div class="outline-bar">
        <div id="outline-view" role="group" aria-label="查看方式">
          <button data-outline="view" value="scenes" aria-pressed="true">看场景</button>
          <button data-outline="view" value="lines" aria-pressed="false">逐句看</button>
        </div>
        <span id="outline-counts" role="status"></span>
        <button class="text-button" id="outline-reset" data-outline="reset" hidden>清除筛选</button>
      </div>
      <p id="outline-error" role="alert" hidden></p>
      <div id="outline-items"></div>
    </div>
    <div class="modal-footer">
      <span class="story-note">查看各章最新分析，后续校对以剧本为准。</span>
      <div class="story-actions" id="outline-pages" hidden>
        <button class="button small" data-outline="prev">上一页</button><span id="outline-page"></span>
        <button class="button small" data-outline="next">下一页</button>
      </div>
      <button class="button" data-outline="refresh" title="重新读取本书分析记录">刷新</button>
    </div>`;
}

function marked(text, q, esc) {
  if (!q) return esc(text);
  const match = new RegExp('(' + q.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + ')', 'giu');
  return text.split(match).map((s, i) => i % 2 ? '<mark>' + esc(s) + '</mark>' : esc(s)).join('');
}

function renderScenes(rows, esc, icon, byLine, q) {
  let previous, previousScene;
  return rows.map((row, i) => {
    const {chapter, chapterId, scene, focus, stale, cue} = row;
    const heading = previous !== chapterId ? `<h3>${esc(chapter || '自由剧本')}
      <span>${esc(row.method === 'api' ? row.model : '本机初分')}</span></h3>` : '';
    const sameScene = previous === chapterId && previousScene === row.sceneIndex;
    previous = chapterId;
    previousScene = row.sceneIndex;
    const mood = feelingName(cue.emotion) + (cue.emotion !== 'auto' ? ' ' + cue.intensity + '%' : '');
    const notes = [['内心', cue.inner], ['意图', cue.intent], ['听者', cue.target]].filter(([, text]) => text);
    if (byLine && cue.direction) notes.unshift(['演法', cue.direction]);
    const warning = scene.warning || cue.warning || (cue.review ? '这句需要核对。' : '');
    const spans = scene.first === scene.last ? scene.first : scene.first + '–' + scene.last;
    const kind = esc(scenes[scene.kind] || '场景');
    const context = byLine ? sameScene ? '' : `<h4><span>${kind}</span> ${esc(scene.title)}</h4>`
      : `<h4>${esc(scene.title)}</h4>
        ${scene.title !== scene.summary ? `<p>${esc(scene.summary)}</p>` : ''}
        ${row.speakers.length ? `<div class="outline-speakers">${row.speakers.map((s,j) =>
          `<button data-outline="speaker" data-row="${i}" data-speaker="${j}" title="在全书中查找此人">${esc(s.name)} · ${s.lines} 句</button>`).join('')}</div>` : ''}`;
    return `${heading}<article class="${byLine ? 'outline-line' : 'outline-scene'}">
      ${byLine ? '' : `<div class="outline-time"><strong>${kind}</strong><span>第 ${spans} 句</span></div>`}
      <div class="outline-event">${context}
        ${stale ? `<div class="outline-stale">原文已修改，旧提要仅供参考。
          <button class="text-button" data-outline="retry" data-row="${i}">重新分析本章</button></div>`
          : `<button class="outline-quote" data-outline="open" data-row="${i}" title="回到台词核对">
            <span class="outline-cue"><strong>第 ${focus} 句 · ${esc(cue.speaker || '待指定')}</strong>
              <span class="mood" data-emotion="${esc(cue.emotion)}">${esc(mood)}</span></span>
            <span class="outline-quote-copy">${marked(row.quote, byLine ? q : '', esc)}</span>${icon('next')}</button>
          ${notes.length ? `<div class="outline-insight">${notes.map(([label, value]) => `<span><b>${label}</b>${esc(value)}</span>`).join('')}</div>` : ''}
          ${warning ? `<p class="outline-stale">${esc(warning)}</p>` : ''}`}
      </div>
    </article>`;
  }).join('');
}


export function browseBook({load, title, initial, icon, esc}) {
  const dialog = document.createElement('dialog');
  dialog.className = 'modal story-dialog';
  dialog.id = 'story-outline-dialog';
  dialog.setAttribute('aria-labelledby', 'outline-title');
  dialog.innerHTML = view(icon);
  document.getElementById('story-dialogs').append(dialog);
  const $ = id => dialog.querySelector('#outline-' + id);
  const select = $('person'), items = $('items'), error = $('error'), peer = $('peer'), both = $('replies');
  let result, selected, emotion = '', snapshot = '', offset = 0, request = 0, delay;
  let mode = initial ? 'lines' : 'scenes';
  let chain = Promise.resolve();
  if (initial) {
    select.add(new Option(initial, initial));
    select.value = initial;
  }
  const record = name => dialog.querySelector(`[data-outline="${name}"]`);
  function filters() {
    return {person: select.value, kind: $('kind').value, q: $('query').value.trim(), issues: $('issues').checked,
      peer: peer.value, includeReplies: !!peer.value && both.checked,
      emotion, offset, limit: pageSize, snapshot, view: mode};
  }

  function conversation(query) {
    const names = result.peers.map(item => new Option(
      `${item.name} · 说 ${item.outgoing} 句 / 听 ${item.incoming} 句`, item.name));
    if (query.peer && !result.peers.some(item => item.name === query.peer)) names.unshift(new Option(query.peer, query.peer));
    peer.replaceChildren(new Option('全部台词', ''), ...names);
    peer.value = query.peer;
    $('pair').hidden = !query.person || !names.length;
    $('both').hidden = !query.peer;
    both.checked = query.includeReplies;
    $('person-label').textContent = query.includeReplies ? '人物' : '说话人';
    $('pair-note').textContent = !query.peer ? '按分析中标明的听者筛选' : query.includeReplies
      ? '只看双方明确说给彼此的台词' : `只看${query.person}说给${query.peer}的话`;
  }

  function peaks(query) {
    const arc = result.arc;
    $('arc').hidden = !query.person || !arc?.total;
    $('highlights').replaceChildren();
    if ($('arc').hidden) return;
    $('arc-title').textContent = `按章看情绪 · ${arc.total} 章`;
    $('arc-nav').hidden = arc.total <= arc.limit;
    $('arc-range').textContent = `${arc.offset+1}–${arc.offset+arc.items.length} / ${arc.total}`;
    record('arc-prev').disabled = arc.offset === 0;
    record('arc-next').disabled = arc.offset + arc.limit >= arc.total;
    $('highlights').innerHTML = arc.items.map((peak, i) => {
      const mood = feelingName(peak.emotion) + (peak.emotion === 'auto' ? '' : ' ' + peak.intensity + '%');
      const label = `${peak.chapter} · 第 ${peak.n} 句 · ${peak.speaker} · ${mood}${peak.review ? ' · 待核' : ''}`;
      return `<button data-outline="peak" data-index="${i}" title="${esc(label)}" aria-label="${esc('定位 ' + label)}">
        <span class="outline-peak-name">${esc(peak.chapter || '自由剧本')}</span>
        <span class="outline-peak-mood">${esc(mood)}${peak.review ? '<small>待核</small>' : ''}</span>
        <progress max="100" value="${Number(peak.intensity)}" aria-hidden="true"></progress>
        <span class="outline-peak-line">${query.includeReplies ? esc(peak.speaker) + ' · ' : ''}第 ${peak.n} 句</span>
      </button>`;
    }).join('');
  }

  function render(next, query, focus) {
    result = next;
    snapshot = result.snapshot;
    $('source').textContent = `${title || '自由剧本'} · 已分析 ${result.analyzed} 章 · ${result.scenes} 场`;
    const people = result.people.map(row => new Option(`${row.name} · ${row.chapters} 章 / ${row.lines} 句`, row.name));
    if (query.person && !result.people.some(r => r.name === query.person)) people.unshift(new Option(query.person, query.person));
    select.replaceChildren(new Option('全部说话人', ''), ...people);
    select.value = query.person;
    conversation(query);
    peaks(query);
    const counts = result.emotions;
    const moods = feelings.filter(([key]) => counts[key] || emotion === key);
    const total = Object.values(counts).reduce((a,b) => a + b, 0);
    $('moods').innerHTML = [['', '全部情绪'], ...moods].map(([key, label]) =>
      `<button data-outline="mood" value="${key}" aria-pressed="${key === emotion}">
         ${label}<span>${key ? counts[key] || 0 : total}</span></button>`).join('');
    if (focus === 'mood') $('moods').querySelector('[aria-pressed=true]')?.focus({preventScroll: true});
    $('counts').textContent = `匹配 ${next.chapters} 章 · ${next.matchedScenes} 场 · ${next.lines} 句`;
    $('reset').hidden = !query.q && !query.person && !query.kind && !query.emotion && !query.issues;
    items.innerHTML = result.items.length ? renderScenes(result.items, esc, icon, mode === 'lines', query.q)
      : '<p class="story-empty">没有匹配的结果，请更换人物、情绪或搜索词。</p>';
    items.inert = $('arc').inert = false;
    $('pages').hidden = next.total <= pageSize;
    $('page').textContent = `${Math.floor(offset / pageSize) + 1} / ${Math.ceil(next.total / pageSize)}`;
    record('prev').disabled = offset === 0;
    record('next').disabled = !next.hasMore;
    dialog.querySelector('.outline-scroll').scrollTop = 0;
    if (focus === 'arc') {
      $('highlights').querySelector('button')?.focus({preventScroll: true});
      revealArc();
    }
    if (Number.isInteger(focus)) {
      const chosen = items.querySelector(`[data-row="${focus}"]:is([data-outline=open],[data-outline=retry])`);
      chosen?.focus({preventScroll: true});
      chosen?.scrollIntoView({block: 'center'});
    }
    if (focus === 'page') items.querySelector('button.outline-quote')?.focus({preventScroll: true});
  }


  function search({page = 0, focus = '', debounce = false, arcOffset} = {}) {
    for (const b of $('view').querySelectorAll('button')) b.setAttribute('aria-pressed', String(b.value === mode));
    $('find-label').textContent = mode === 'lines' ? '搜索台词' : '搜索情节';
    $('query').placeholder = mode === 'lines' ? '台词原文、章节或说话人' : '章节、提要或人物名';
    offset = page;
    const query = filters(), id = ++request;
    if (arcOffset !== undefined) query.arcOffset = arcOffset;
    clearTimeout(delay);
    error.hidden = true;
    $('counts').textContent = mode === 'lines' ? '正在查找台词…' : '正在查找场景…';
    items.inert = $('arc').inert = true;
    record('prev').disabled = record('next').disabled = true;
    const loadLatest = () => {
      chain = chain.then(async () => {
        if (!dialog.open || request !== id) return;
        try {
          const next = await load(query);
          if (!dialog.open || request !== id) return;
          render(next, query, focus);
        } catch (exc) {
          if (!dialog.open || request !== id) return;
          error.hidden = false;
          error.textContent = exc.message || '未能读取全书情节，请刷新重试。';
          $('arc').hidden = true;
          $('counts').textContent = '检索未完成';
          items.replaceChildren();
        }
      });
    };
    if (debounce) delay = setTimeout(loadLatest, 300);
    else loadLatest();
  }

  // When the optional summary is expanded, show the selected group together
  // with the first matching line instead of leaving a half row below filters.
  function revealArc() {
    const arc = $('arc'), panel = dialog.querySelector('.outline-scroll');
    if (!dialog.open || !arc.open || arc.hidden) return;
    const bounds = arc.getBoundingClientRect(), area = panel.getBoundingClientRect();
    if (bounds.top < area.top || bounds.bottom > area.bottom - 185) {
      panel.scrollTop += bounds.top - area.top - 6;
    }
  }
  $('arc').ontoggle = revealArc;
  const resize = new ResizeObserver(() => {
    if ($('arc').contains(document.activeElement)) revealArc();
  });
  resize.observe(dialog);

  select.onchange = () => {
    if (select.value) mode = 'lines';
    $('arc').open = false;
    emotion = peer.value = '';
    $('pair').hidden = true;
    search();
  };
  peer.onchange = () => {
    both.checked = !!peer.value;
    emotion = '';
    if (peer.value) mode = 'lines';
    search();
  };
  both.onchange = () => { emotion = ''; search(); };
  $('kind').onchange = $('issues').onchange = () => search();
  $('query').oninput = event => { if (!event.isComposing) search({debounce: true}); };
  $('query').onkeydown = event => { if (event.key === 'Enter' && !event.isComposing) search(); };
  dialog.onclick = event => {
    const button = event.target.closest('[data-outline]');
    if (!button) return;
    const action = button.dataset.outline, row = result?.items[Number(button.dataset.row)];
    if (action === 'close') dialog.close();
    else if (action === 'refresh') { snapshot = ''; search(); }
    else if (action === 'reset') {
      emotion = select.value = peer.value = $('kind').value = $('query').value = '';
      $('arc').open = false;
      $('issues').checked = false;
      mode = 'scenes';
      select.focus();
      search();
    } else if (action === 'view') {
      mode = button.value;
      search();
    } else if (action === 'mood') {
      emotion = button.value;
      search({focus: 'mood'});
    } else if (action === 'arc-prev' || action === 'arc-next') {
      const arc = result.arc;
      search({page: offset, arcOffset: arc.offset + (action === 'arc-prev' ? -arc.limit : arc.limit), focus: 'arc'});
    } else if (action === 'peak') {
      const peak = result.arc.items[Number(button.dataset.index)];
      $('arc').open = false;
      if (peak) search({page: Math.floor(peak.offset / pageSize) * pageSize, focus: peak.offset % pageSize});
    } else if (action === 'speaker' && row) {
      const name = row.speakers[Number(button.dataset.speaker)].name;
      if (![...select.options].some(o => o.value === name)) select.add(new Option(name, name));
      select.value = name;
      peer.value = '';
      mode = 'lines';
      $('query').value = '';
      emotion = '';
      select.focus({preventScroll: true});
      search();
    } else if ((action === 'open' || action === 'retry') && row) {
      selected = {row, person: peer.value ? row.cue.speaker : select.value, retry: action === 'retry'};
      dialog.close();
    } else if (action === 'prev' || action === 'next') {
      search({page: offset + (action === 'prev' ? -pageSize : pageSize), focus: 'page'});
    }
  };
  return new Promise(resolve => {
    dialog.addEventListener('close', () => {
      ++request;
      resize.disconnect();
      clearTimeout(delay);
      dialog.remove();
      resolve(selected);
    }, {once: true});
    dialog.showModal();
    search();
  });
}

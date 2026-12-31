import {arcAt, styles, peerKey, signed, samePoint, dismissed} from './arc-model.js';
import {shell, tabBar, editor, preview, pointTitle, examples} from './arc-view.js';
import {chapterPicker, chapterReady} from './arc-chapters.js';
import {analyze} from './arc-analysis.js';

// Lives outside the script form. Nothing here edits a voice, starts a render,
// checks a review row or registers a pending character in the book.
export async function editArcs({book, title, initial, chapter, suggested, post, service, configure, icon, esc, ask}) {
  const dialog = document.createElement('dialog');
  dialog.id = 'arc-dialog';
  dialog.className = 'modal arc-window';
  dialog.setAttribute('aria-labelledby', 'arc-title');
  dialog.innerHTML = shell(esc, icon, title);
  document.getElementById('story-dialogs').append(dialog);
  const $ = name => dialog.querySelector('#arc-' + name);
  const picker = $('picker'), name = $('name'), panel = $('panel'), scroll = dialog.querySelector('.arc-scroll');
  let actor, stored, profile, original, tab = 'base', expanded = new Set(), people = [], saved = false, busy = false;
  const order = new Map(book.chapters.map((r, i) => [r.id, i]));
  const free = !book.chapters[0].id;
  $('position').hidden = free;
  const moveTo = chapterPicker($('chapter'), book.chapters, order, chapter, esc);
  const top = () => { scroll.scrollTop = dialog.querySelector('.arc-editor').scrollTop = 0; };
  const who = () => ({id: actor.id, name: actor.id ? actor.name : name.value.trim()});
  const snapshot = () => JSON.stringify([who(), profile]);
  const changed = () => original !== snapshot();
  let trialVersion = 0, delay;
  function compare() {
    const version = ++trialVersion;
    clearTimeout(delay);
    if (!$('trial').open) return;
    const at = $('chapter').value, mood = $('mood').value, power = $('power');
    $('power-field').hidden = mood === 'auto';
    power.previousElementSibling.textContent = power.value + '%';
    const other = $('listener').value && profile.links.find(r => peerKey(r) === $('listener').value);
    const host = $('examples');
    if (!who().name) { host.textContent = '请先填写人物姓名。'; return; }
    if (profile.links.some(r => r.inactive)) { host.textContent = '请先修正或移除失效的人物关系。'; return; }
    host.textContent = '正在试算…';
    delay = setTimeout(async () => {
      try {
        const result = await post('arc-trial', {at, profile, token: book.token, roleId: who().id, name: who().name,
          targetId: other?.targetId || '', target: other?.target || '', emotion: mood, intensity: Number(power.value)});
        if (version === trialVersion && dialog.open) host.innerHTML = examples(result.examples, at, esc);
      } catch (error) { if (version === trialVersion && dialog.open) host.textContent = error.message; }
    }, 160);
  }
  $('trial').ontoggle = $('mood').onchange = $('power').oninput = compare;
  const rowOf = el => {
    const holder = el.closest('[data-kind]');
    return holder.dataset.kind === 'base' ? profile.base : profile[holder.dataset.kind][Number(holder.dataset.index)];
  };
  const warn = (error = '') => {
    $('error').textContent = error;
    $('error').hidden = !error;
  };
  const controls = (message = '') => {
    $('undo').hidden = !book.canUndo;
    $('reset').hidden = !stored;
    $('save').disabled = !!actor.inactive || !who().name || (!changed() && !!stored);
    $('ai').disabled = !!actor.inactive || !who().name;
    $('status').textContent = message || (changed() ? '尚未保存' : actor.inactive ? '角色已失效' :
      stored ? '已保存' : '未设置');
    compare();
  };
  function render(message = '') {
    warn();
    $('tabs').innerHTML = tabBar(tab, profile, free);
    $('pending').hidden = !actor.pending && !actor.inactive && !free;
    $('pending').textContent = actor.inactive ? '此角色已被移除或存在同名冲突，设定已停用，可移除后重新绑定。' :
      free ? '自由剧本按当前内容生效。多章作品可以增设成长节点。' :
      '姓名预设将在制本识别到此人后匹配，不会新增正式角色或生成声线。';
    const bodies = new Map();
    panel.innerHTML = editor({book, actor, profile, tab, esc, icon, order, bodies});
    panel.inert = !!actor.inactive;
    for (const el of panel.querySelectorAll('details.arc-point')) {
      const row = rowOf(el);
      const mount = () => {
        if (!bodies.has(row)) return;
        el.insertAdjacentHTML('beforeend', bodies.get(row)());
        bodies.delete(row);
        chapterPicker(el.querySelector('[data-key="chapterId"]'), book.chapters, order, row.chapterId, esc);
      };
      if (expanded.has(row)) { mount(); el.open = true; }
      el.ontoggle = () => {
        if (!el.isConnected) return;
        if (el.open) { mount(); expanded.add(row); }
        else expanded.delete(row);
      };
    }
    preview($, profile, order, esc, true);
    controls(message);
  }

  function choose(id, message = '') {
    const roster = book.people.map(p => ({...p, selector: p.id}));
    const known = new Set(roster.map(r => r.id));
    for (const person of suggested) {
      if (!known.has(person.id) && !roster.some(row => row.name === person.name)) {
        roster.push({selector: person.id, id: '', name: person.name, pending: true, candidate: true});
      }
    }
    const configured = new Set(book.profiles.filter(r => !r.inactive).map(r => r.roleId));
    people = roster.sort((a, b) => Number(configured.has(b.id)) - Number(configured.has(a.id)));
    for (const p of book.profiles.filter(p => p.inactive)) {
      people.push({id: p.storedId, name: p.name, inactive: true, selector: 'inactive:' + p.storedId});
    }
    people.push({selector: '', id: '', name: '', pending: true});
    actor = people.find(r => r.selector === id) || people[0];
    stored = book.profiles.find(r => actor.inactive ? r.storedId === actor.id : !r.inactive && r.roleId === actor.id);
    profile = structuredClone(stored ? {base: stored.base, nodes: stored.nodes, links: stored.links}
      : {base: book.defaults, nodes: [], links: []});
    picker.innerHTML = people.map(p => {
      const note = p.inactive ? ' · 未匹配' : p.candidate ? ' · 候选' :
        configured.has(p.id) ? ' · 已设定' : p.pending && p.name ? ' · 预设' : '';
      return `<option value="${esc(p.selector)}">${esc(p.name || '新人物') + note}</option>`;
    }).join('');
    picker.value = actor.selector;
    name.hidden = !!actor.id;
    name.value = actor.name;
    $('new').hidden = !actor.selector;
    $('listener').value = '';
    moveTo(chapter);
    original = snapshot();
    tab = 'base';
    expanded = new Set();
    render(message);
    top();
    $('side').scrollTop = 0;
  }

  async function discard() {
    return !changed() || await ask('放弃未保存的人物修改？', '之前保存的设定仍会保留。', '放弃修改');
  }
  async function quit() {
    if (!busy && await discard()) dialog.close();
  }
  $('close').onclick = quit;
  dialog.oncancel = e => { e.preventDefault(); quit(); };
  picker.onchange = async () => {
    const selected = picker.value;
    picker.value = actor.selector;
    if (await discard()) {
      choose(selected);
      if (!actor.id) name.focus();
    }
  };
  $('new').onclick = async () => {
    if (await discard()) { choose(''); name.focus(); }
  };
  name.oninput = () => { warn(); controls(); };
  $('jump').onclick = () => {
    $('side').scrollIntoView({block: 'start'});
    (free ? $('listener') : $('chapter')).focus({preventScroll: true});
  };
  $('return').onclick = () => {
    top();
    $('tabs').querySelector('[aria-pressed=true]').focus();
  };
  $('chapter').onchange = $('listener').onchange = () => { preview($, profile, order, esc, false); compare(); };
  $('tabs').onclick = e => {
    const button = e.target.closest('[data-arc-tab]');
    if (!button) return;
    tab = button.dataset.arcTab;
    render();
    top();
    $('tabs').querySelector('[aria-pressed=true]').focus({preventScroll: true});
  };

  function add() {
    const key = $('chapter').value;
    const rows = profile[tab];
    const isNode = tab === 'nodes';
    const person = book.people.find(p => p.id !== actor.id && !rows.some(r => r.targetId === p.id && r.chapterId === key));
    const row = {chapterId: key, label: '', direction: '', emotion: 'inherit'};
    if (isNode) {
      const available = book.chapters.filter(c => !rows.some(r => r.chapterId === c.id));
      if (!available.length) return;
      const here = order.get(key);
      const availableKey = available.find(c => order.get(c.id) >= here) || available[0];
      row.chapterId = availableKey.id;
      row.expression = arcAt(profile, order, row.chapterId).expression;
      row.transition = 'smooth';
    } else Object.assign(row, {targetId: person?.id || '', target: person?.name || '', delta: 0});
    rows.push(row);
    expanded.add(row);
    moveTo(row.chapterId);
    render();
    if (!isNode) {
      $('listener').value = peerKey(row);
      preview($, profile, order, esc, false);
    }
    const item = panel.querySelector(`[data-index="${rows.length - 1}"]`);
    item.querySelector(isNode ? '[data-key="chapterId"]' : '[data-key="targetId"]').focus();
    item.scrollIntoView({block: 'nearest'});
  }


  function sync(event) {
    const field = event.target, key = field.dataset.key;
    if (!key || (field.tagName === 'SELECT') !== (event.type === 'change')) return;
    const row = rowOf(field);
    const at = field.closest('details');
    const numeric = field.type === 'range';
    const wasSelected = row.target != null && peerKey(row) === $('listener').value;
    row[key] = numeric ? Number(field.value) : field.value;
    warn();
    if (numeric) field.previousElementSibling.textContent = key === 'delta' ? signed(row[key]) : row[key] + '%';
    if (key === 'targetId') {
      delete row.inactive;
      row.target = book.people.find(p => p.id === row.targetId)?.name || '';
    }
    if (key === 'targetId' || key === 'target' || key === 'chapterId') {
      delete row.evidence;
      at.querySelector('[data-proof]')?.remove();
    }
    if (at) {
      at.querySelector('.arc-point-name').textContent = pointTitle(row, tab === 'nodes');
      if (key === 'chapterId') at.querySelector('summary small').textContent = book.chapters[order.get(row.chapterId)].name;
      if ($('chapter').value !== row.chapterId) moveTo(row.chapterId);
    }
    if (key === 'targetId') {
      expanded.add(row);
      render();
      const next = panel.querySelector(`[data-index="${profile.links.indexOf(row)}"]`);
      next.querySelector(field.value ? '[data-key="targetId"]' : '[data-key="target"]').focus({preventScroll: true});
    }
    if (tab === 'links') {
      if (key === 'target' || key === 'targetId') preview($, profile, order, esc, true);
      if (wasSelected || at) $('listener').value = peerKey(row);
    }
    preview($, profile, order, esc, false);
    controls();
  }
  panel.onchange = panel.oninput = sync;
  panel.onclick = async event => {
    const button = event.target.closest('button');
    if (!button) return;
    if (button.id === 'arc-add') return add();
    if (button.hasAttribute('data-preset')) {
      const i = Number(button.dataset.preset);
      if (JSON.stringify(profile.base) !== JSON.stringify(book.defaults) &&
          !await ask('套用「' + styles[i][0] + '」？', '会替换当前人物底色的全部字段。成长节点与关系保留。', '套用')) return;
      profile.base = {...styles[i][1]};
      render();
      panel.querySelector(`[data-preset="${i}"]`).focus({preventScroll: true});
      return;
    }
    const row = rowOf(button);
    if (button.hasAttribute('data-remove')) {
      profile[tab].splice(profile[tab].indexOf(row), 1);
      expanded.delete(row);
      render();
      $('add').focus({preventScroll: true});
    }
    if (button.hasAttribute('data-proof')) {
      try {
        const info = await post('arc-proof', {evidence: row.evidence});
        if (button.isConnected) {
          const quote = document.createElement('p');
          quote.className = 'arc-proof-text';
          quote.textContent = info.title + ' · 第 ' + info.numbers.join('、') + ' 句　' + info.quote;
          button.replaceWith(quote);
        }
      } catch (error) { warn(error.message); }
    }
  };


  function validate() {
    for (const kind of ['nodes', 'links']) {
      const rows = profile[kind];
      for (const row of rows) {
        const link = kind === 'links';
        const missing = row.inactive ? 'targetId' : link && !peerKey(row) ? 'target' : !row.label.trim() ? 'label' :
          rows.some(r => r !== row && samePoint(kind, row, r)) ? 'chapterId' : '';
        if (!missing) continue;
        tab = kind;
        expanded.add(row);
        render();
        const item = panel.querySelector(`[data-index="${rows.indexOf(row)}"]`);
        item.querySelector(`[data-key="${missing}"]`)?.focus();
        warn(row.inactive ? '原对话对象已失效。请重新选择对象，或移除这条关系。' :
          missing === 'chapterId' ? '同一章不能重复设置同一个节点或同一位对象。' :
          missing === 'target' ? '请填写对方的姓名。' : '请填写' + (link ? '关系名称。' : '阶段名称。'));
        return false;
      }
    }
    return true;
  }
  function existing() {
    if (actor.id) return false;
    const normalize = s => s.normalize('NFKC').trim().toLowerCase().replace(/\s+/g, '');
    const found = book.people.find(r => [r.name, ...(r.aliases || [])].some(n => normalize(n) === normalize(who().name)));
    if (!found) return false;
    warn('此姓名已属于「' + found.name + '」。请在上方选择该人物，避免覆盖已有设定。');
    picker.focus();
    return true;
  }
  async function submit(action) {
    if (busy) return;
    const role = who();
    const args = {token: book.token, action, confirmed: true};
    if (action === 'save') {
      if (existing() || !chapterReady(panel) || !validate()) return;
      Object.assign(args, {roleId: role.id, name: role.name, profile});
    } else {
      const reset = action === 'reset';
      const warning = changed() ? '当前未保存的修改也将丢弃。' : '';
      if (!await ask(reset ? '移除「' + role.name + '」的人物设定？' : '撤销本书最近一次人物设定修改？',
        (reset ? '移除此人的底色、成长节点和主动关系。' : '将恢复上次保存前的本书人物设定，可能涉及其他人物。') +
        '已采用的台本、声线和音频不变。' + warning, reset ? '移除' : '撤销上次')) return;
      if (reset) args.roleId = stored.storedId;
    }
    warn();
    busy = true;
    dialog.inert = true;
    try {
      const next = await post('arcs', args);
      book = next;
      saved = true;
      const id = next.savedId || (next.people.some(p => p.id === role.id) ? role.id : undefined);
      const note = action === 'save' ? '已保存，候选台本按新设定计算' : action === 'reset' ? '已移除' : '已撤销';
      choose(id, note);
    } catch (error) { warn(error.message); }
    finally { busy = false; dialog.inert = false; }
    if ($('error').hidden) picker.focus({preventScroll: true});
    else $('close').focus({preventScroll: true});
  }
  $('save').onclick = () => submit('save');
  $('reset').onclick = () => submit('reset');
  $('undo').onclick = () => submit('undo');
  $('ai').onclick = async () => {
    if (existing()) return;
    try {
      const merged = await analyze({actor: who(), book, chapter, profile, hasBase: !!stored ||
        JSON.stringify(profile.base) !== JSON.stringify(book.defaults), post, configure, service, esc, icon});
      if (!merged) return;
      profile = merged;
      expanded = new Set([...profile.nodes, ...profile.links].filter(r => r.evidence));
      tab = 'base';
      render('建议已填入，核对后保存');
      top();
      $('tabs').querySelector('button').focus({preventScroll: true});
    } catch (error) { warn(error.message); }
  };

  choose(initial);
  dialog.showModal();
  (actor.id ? picker : name).focus({preventScroll: true});
  await dismissed(dialog);
  clearTimeout(delay);
  dialog.remove();
  return saved;
}


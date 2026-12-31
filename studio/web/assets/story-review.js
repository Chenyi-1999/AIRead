import {scenes} from './story-view.js';
import {createDraftSession} from './review-drafts.js';
import {navigationMarkup, origin, route, showSurroundings} from './review-navigation.js';
import {feelings, deliveryPresets, emotionFields, setEmotion, feelingName, deliveryName, options} from './acting.js';
import {rowKey, groupSpeakers, assignmentScope, assignRole, restoreAssignments, performance} from './story-people.js';

const PAGE_SIZE = 32;
const $ = id => document.getElementById(id);
const stateOf = row => row.applied ? 'applied' : row.locked ? 'locked' : row.review ? 'review'
  : row.protected ? 'protected' : 'suggested';
const badges = {applied: '已校对', locked: '已锁定', review: '有疑点', protected: '已有演绎', suggested: '可采用'};
const quick = [['all', '全部台词'], ['open', '未校对'], ['review', '有疑点'],
  ['protected', '已有演绎'], ['locked', '已锁定'], ['applied', '已校对']];
const editable = row => !row.applied && !row.locked;
const count = amount => amount.toLocaleString('zh-CN');

function fresh(analysis) {
  return {changes: new Map(), assignments: new Map(), projections: new Map(), projectionVersion: 0,
    projecting: false, projectionError: '', showPeople: false, surroundings: false, returnTo: null,
    selected: new Set(analysis.lines.filter(row => row.suggested).map(row => row.n)),
    page: 0, focus: 0, scene: -1, person: '', status: 'all', query: '', emotion: ''};
}

// Keep only navigation state in the tab. The saved draft belongs to this
// exact book, chapter and analysis version, including its checkbox choices.
export function createReview({escapeHTML: esc, icon, onApply, onJump, onAudition, onReanalyze, onExplore,
  onRecast, onCharacter, putDraft, reloadDraft, ask, toast, onDraftStatus}) {
  const root = $('story-review');
  let data, draft, session, visible = [], roleNames, listeners, people, running = false;
  const navigation = new Map();

  function rememberView() {
    if (!data?.meta || !draft) return;
    const {showPeople, surroundings, returnTo, focus} = draft;
    navigation.set(data.meta.id, {...origin(draft, focus), showPeople, surroundings, returnTo});
    if (navigation.size > 40) navigation.delete(navigation.keys().next().value);
  }

  function clear() {
    session?.stop();
    onDraftStatus?.(null);
    data = draft = session = null;
    visible = [];
    navigation.clear();
    root.replaceChildren();
  }

  function draftStatus({count, skipped, pending, error}) {
    onDraftStatus?.({count, pending, error});
    const box = $('review-draft');
    if (!box) return;
    box.hidden = !count && !pending && !error && !skipped;
    box.classList.toggle('failed', !!error);
    $('review-draft-info').textContent = error || (pending ? '正在保存核对草稿…'
      : [count && count + ' 句核对调整已存入本书，尚未采用', skipped && skipped + ' 句已变化，未恢复旧调整'].filter(Boolean).join('。'));
    $('review-draft-retry').hidden = $('review-draft-reload').hidden = !error;
    $('review-draft-reset').hidden = !!error || pending || !count && !skipped;
  }

  function mount(result) {
    rememberView();
    session?.stop();
    session = null;
    data = result;
    if (!data?.available || data.stale) {
      onDraftStatus?.(null);
      root.replaceChildren();
      draft = null;
      return;
    }
    draft = Object.assign(fresh(data), navigation.get(data.meta.id));
    session = createDraftSession({report: data, draft, put: putDraft, show: draftStatus});
    const available = [...data.roles, ...data.characters];
    roleNames = new Map(available.map(r => [r.id, r.name]));
    listeners = new Map([...(data.listeners || []), ...available].filter(r => r.id !== data.narratorId)
      .map(r => [r.id, r.name]));
    people = groupSpeakers(data);
    if (!people.has(draft.person)) draft.person = '';
    const version = data.meta.method === 'api' ? data.meta.model + (data.meta.compact ? ' · 本机精简' : '') : '本机初分';
    root.innerHTML = `<div class="review-grid">
      <aside class="story-panel scene-panel" aria-label="章节情节">
        <div class="review-heading"><h2>情节脉络</h2><span>${data.scenes.length} 场</span></div>
        <div class="scene-picker" role="group" aria-label="按场景核对">
          <button class="icon-button" type="button" data-review="scene-back" id="scene-back" aria-label="上一场">${icon('previous')}</button>
          <select id="scene-select" aria-label="选择场景" aria-controls="scene-focus review-rows"></select>
          <button class="icon-button" type="button" data-review="scene-next" id="scene-next" aria-label="下一场" title="下一场">${icon('next')}</button>
        </div>
        <div class="scene-list" id="scene-list"></div>
        <div class="scene-foot">
          <strong>${esc(version)}</strong>
          <span>${data.meta.method === 'api' ? '建议可逐句核对，依据链接指向原文。' : '本机提取原句和线索。需要人物动机和内心分析时，可改用 API 深读。'}</span>
          <button class="text-button" data-review="retry">重新分析这一章</button>
        </div>
      </aside>
      <section class="story-panel review-work" aria-label="台本核对">
        <div class="review-heading"><h2>台词核对</h2>
          <div class="review-totals">
            <span>已校对 ${count(data.appliedCount)} / ${count(data.lines.length)}</span>
            ${data.pendingCount ? `<button class="story-tally" data-review="pending">${count(data.pendingCount)} 句有疑点</button>` : ''}
            ${data.characters.length ? `<button class="button small" data-review="people" aria-expanded="${draft.showPeople}"
              aria-controls="review-people">${count(data.characters.length)} 位新角色 ${icon('chevron')}</button>` : ''}
          </div>
        </div>
        <div id="review-draft" class="review-draft" hidden>
          <span id="review-draft-info" role="status"></span>
          <button class="text-button" id="review-draft-retry" data-review="save-draft" hidden>重试保存</button>
          <button class="text-button" id="review-draft-reload" data-review="read-draft" hidden>载入最新草稿</button>
          <button class="text-button" id="review-draft-reset" data-review="discard-draft" hidden>清空本版草稿</button>
        </div>
        <div id="review-people" class="review-people" hidden></div>
        <div id="scene-focus" class="scene-focus" hidden></div>
        <div class="review-filters">
          <label class="review-search">${icon('search')}<input type="search" id="review-query" value="${esc(draft.query)}"
            aria-label="查找原句、人物或行号" placeholder="原句、人物或行号"/></label>
          <select id="review-person" aria-label="按建议说话人查看"><option value="">全部说话人</option>
            ${Array.from(people, ([key, p]) => `<option value="${esc(key)}">${esc(p.name)} · ${p.count} 句</option>`).join('')}
          </select>
          <select id="review-emotion" aria-label="按建议情绪筛选"><option value="">全部情绪</option>${options(feelings, 'none')}</select>
          <select id="review-status" aria-label="按校对状态筛选">${options(quick, draft.status)}</select>
          <button id="review-reset" data-review="reset" class="text-button">清除筛选</button>
        </div>
        <section id="review-profile" class="review-profile" aria-label="当前人物建议" hidden></section>
        <div id="review-arc" class="review-arc" hidden></div>
        <div class="review-bulk">
          <label class="story-check"><input id="review-select" type="checkbox" aria-label="选中本次筛选中可采用的建议"/><span id="review-visible"></span></label>
          <button class="text-button" data-review="safe">只选可采用</button>
          <button class="text-button" data-review="none">取消选择</button>
          <button class="button primary" id="review-apply" data-review="apply"></button>
          <span class="review-live" role="status" id="review-live" hidden>分析中可先校对。暂停或完成后可采用。</span>
        </div>
        <div id="review-recast" role="status" class="story-note" hidden></div>
        <div class="review-rows" id="review-rows"></div>
        <div id="review-pager" class="review-pager"></div>
        <p class="review-protect-note">原句保持不变。批量选择会跳过有疑点、已有演绎和已锁定的句子。采用后可撤销。</p>
      </section></div>`;
    $('review-person').value = draft.person;
    $('review-emotion').value = draft.emotion;
    session.render();
    const original = draft.focus;
    filter(false);
    if (original && visible.some(r => r.n === original)) expand(original, false);
    if (draft.changes.size) reproject();
  }

  const line = n => data?.lines[n - 1];

  function editedRow(row) {
    const edit = draft.changes.get(row.n);
    if (!edit) return row;
    const projection = draft.projections.get(row.n);
    const target = 'listenerId' in edit ? listeners.get(edit.listenerId) || '' : row.target;
    return {...row, target, ...projection?.fields, ...edit, speakerId: edit.role ?? row.speakerId};
  }

  async function reproject() {
    const state = draft, report = data, version = ++state.projectionVersion;
    const current = () => draft === state && report === data && version === state.projectionVersion;
    const pending = [];
    for (const n of state.projections.keys()) if (!state.changes.has(n)) state.projections.delete(n);
    for (const [n, edit] of state.changes) {
      const role = edit.role ?? line(n).speakerId;
      if (!data.arcToken || !onRecast || role === line(n).speakerId && !('listenerId' in edit)) {
        state.projections.delete(n);
        continue;
      }
      const stamp = JSON.stringify([role, edit.listenerId]);
      if (state.projections.get(n)?.stamp !== stamp) {
        state.projections.delete(n);
        pending.push({n, role, listenerId: edit.listenerId});
      }
    }
    state.projectionError = '';
    state.projecting = !!pending.length;
    selectionStatus();
    try {
      for (let i = 0; i < pending.length; i += 256) {
        const portion = pending.slice(i, i + 256);
        const response = await onRecast(report, portion);
        if (!current()) return;
        response.rows.forEach((fields, index) => {
          const {role, listenerId} = portion[index];
          state.projections.set(fields.n, {stamp: JSON.stringify([role, listenerId]), fields});
        });
      }
    } catch (error) {
      if (current()) state.projectionError = error.message || '请刷新重算人物情绪。';
    } finally {
      if (current()) {
        state.projecting = false;
        const page = visible.slice(draft.page * PAGE_SIZE, (draft.page + 1) * PAGE_SIZE);
        for (const row of page) {
          const button = $('candidate-' + row.n)?.querySelector('.review-expand');
          if (button) button.innerHTML = rowBrief(row);
        }
        const block = $('review-edit-' + draft.focus);
        if (block && !block.hidden) refreshProjection(block, line(draft.focus));
        drawArc(page);
        selectionStatus();
      }
    }
  }

  function selection(row) {
    const changes = draft.changes.get(row.n) || {};
    return changes.keep ? {n: row.n, keep: true} : {n: row.n, ...changes};
  }

  function evidence(items) {
    return items.map(n => `<button class="evidence" data-review="evidence" data-n="${n}"
      title="${esc(line(n)?.original.text?.slice(0,140))}" aria-label="查看第 ${n} 句依据">第 ${n} 句</button>`).join('');
  }

  function showScenes() {
    const option = (index, title, meta) => `<button type="button" data-review="scene" data-scene="${index}"
      aria-pressed="${draft.scene === index}">${meta}<strong>${esc(title)}</strong></button>`;
    const list = $('scene-list'), picker = $('scene-select');
    if (!list.childElementCount) {
      picker.add(new Option('全章 · ' + data.lines.length + ' 句', '-1'));
      data.scenes.forEach((item, i) => {
        const caption = [`${i + 1}/${data.scenes.length}`, scenes[item.kind], item.warning ? '待核' : '',
          item.title, `第 ${item.first}–${item.last} 句`].filter(Boolean).join(' · ');
        picker.add(new Option(caption, String(i)));
      });
      list.innerHTML = option(-1, '全章', `<span>${data.lines.length} 句</span>`) +
        data.scenes.map((scene, index) => option(index, scene.title,
          `<span>${scenes[scene.kind] || '场景'} · 第 ${scene.first}–${scene.last} 句${scene.warning ?
            '<b class="review-warning"> · 待核</b>' : ''}</span>`)).join('');
    } else {
      list.querySelector('[aria-pressed=true]')?.setAttribute('aria-pressed', 'false');
      list.querySelector(`[data-scene="${draft.scene}"]`)?.setAttribute('aria-pressed', 'true');
    }
    picker.value = String(draft.scene);
    $('scene-back').disabled = draft.scene < 0;
    $('scene-back').title = draft.scene === 0 ? '返回全章' : '上一场';
    $('scene-back').setAttribute('aria-label', $('scene-back').title);
    $('scene-next').disabled = draft.scene >= data.scenes.length - 1;
    const scene = data.scenes[draft.scene];
    const excerpt = scene?.excerpt ? '<b class="story-note">原文摘录 </b>' : '';
    const sameText = scene && scene.title.trim().replace(/[。.]$/, '') === scene.summary.trim().replace(/[。.]$/, '');
    $('scene-focus').hidden = !scene;
    $('scene-focus').innerHTML = scene ? `<strong>${sameText ? excerpt + esc(scene.summary) : esc(scene.title)}</strong>
      ${sameText ? '' : `<p>${excerpt}${esc(scene.summary)}</p>`}
      ${scene.warning ? `<p class="review-warning">${esc(scene.warning)}</p>` : ''}
      <div class="evidence-list">情节依据 ${evidence(scene.evidence)}</div>` : '';
  }

  function showPeople() {
    const host = $('review-people');
    host.hidden = !draft.showPeople || !data.characters.length;
    if (host.hidden) return;
    host.innerHTML = `<span>选择人物核对全章对白。采用台词后才建立角色。</span>
      <div class="story-actions">${data.characters.map(role =>
        `<button class="button small" data-review="person" data-person="${esc(role.id)}" aria-pressed="${role.id === draft.person}">
          ${esc(role.name)} · ${count(role.lineCount)} 句</button>`).join('')}</div>`;
  }

  function showProfile() {
    const host = $('review-profile');
    const person = people.get(draft.person);
    const freshRole = data.characters.find(role => role.id === draft.person);
    host.hidden = !person || !roleNames.has(draft.person);
    if (host.hidden) {
      host.replaceChildren();
      return;
    }
    const vocal = freshRole && [freshRole.gender, freshRole.voice, freshRole.traits].filter(Boolean).join(' · ');
    const targets = [...person.targets.entries()].sort((a, b) => b[1] - a[1]).slice(0, 4).map(([name]) => name).join('、');
    host.innerHTML = `<div class="person-heading"><strong>${esc(person.name)}</strong>
      ${freshRole ? '<span class="new-name">建议新建</span>' : ''}
      <span>本章建议归属 ${count(person.count)} 句</span>
      <button class="text-button" data-review="inspect" data-n="${person.first}">首句 · 第 ${person.first} 句</button>
      <button class="text-button" data-review="across" aria-haspopup="dialog">全书线索</button>
      ${draft.person !== data.narratorId ? `<button class="text-button" data-review="person-settings" aria-haspopup="dialog">人物设定</button>` : ''}
      <button class="text-button" data-review="everyone">全部说话人</button></div>
      ${vocal ? `<p><span>声线建议</span>${esc(vocal)}</p>` : ''}
      ${targets ? `<p><span>主要听者</span>${esc(targets)}</p>` : ''}
      ${person.cues.length ? `<details class="person-clues"><summary>人物动机与内心线索（全章前 ${person.cues.length} 处）</summary>
        ${person.cues.map(cue => `<button data-review="inspect" data-n="${cue.n}">
          <span>第 ${cue.n} 句</span>${esc([cue.intent, cue.inner].filter(Boolean).join(' · '))}</button>`).join('')}</details>` : ''}
      ${freshRole && data.roles.length ? `<div class="person-map">
        <label>实际是已有角色？<select id="assign-role" aria-label="改为本书已有角色">
          <option value="">选择本书角色</option>
          ${data.roles.map(role => `<option value="${esc(role.id)}">${esc(role.name)}</option>`).join('')}
        </select></label>
        <button class="button small" data-review="assign" disabled>暂改说话人</button>
        <button class="text-button" data-review="unassign" hidden>撤回暂改</button>
        <span id="assign-note" role="status"></span></div>` : ''}`;
  }

  function assignmentStatus() {
    const input = $('assign-role');
    if (!input) return;
    const {assignable, staged} = assignmentScope(visible, draft);
    const apply = root.querySelector('[data-review="assign"]');
    apply.hidden = !!staged.length && !assignable.length;
    apply.disabled = !input.value || !assignable.length;
    apply.textContent = `暂改已选 ${count(assignable.length)} 句`;
    root.querySelector('[data-review="unassign"]').hidden = !staged.length;
    const changed = new Map();
    for (const row of staged) {
      const name = roleNames.get(draft.assignments.get(row.n).role);
      changed.set(name, (changed.get(name) || 0) + 1);
    }
    $('assign-note').textContent = staged.length
      ? `当前筛选已暂改为 ${[...changed].map(([name, amount]) => name + ' ' + count(amount) + ' 句').join('、')}。采用所选后才会保存。`
      : '仅暂改筛选中勾选的可采用建议。保留逐句编辑，不添加别名。';
  }


  function filter(resetPage = true) {
    if (!data?.lines || !draft) return;
    const scene = data.scenes[draft.scene];
    const query = draft.query.trim().toLocaleLowerCase();
    visible = data.lines.filter(row => {
      if (scene && (row.n < scene.first || row.n > scene.last)) return false;
      if (draft.person && draft.person !== rowKey(row)) return false;
      if (draft.emotion && draft.emotion !== row.emotion) return false;
      if (draft.status === 'open' && (row.applied || row.locked)) return false;
      if (!['all', 'open'].includes(draft.status) && stateOf(row) !== draft.status) return false;
      return !query || String(row.n) === query ||
        [row.original.text, row.speaker, row.direction, row.target, row.reason].some(value => value?.toLocaleLowerCase().includes(query));
    });
    if (resetPage) {
      draft.page = 0;
      draft.focus = 0;
      draft.returnTo = null;
    }
    draft.page = Math.max(0, Math.min(draft.page, Math.ceil(visible.length / PAGE_SIZE) - 1));
    $('review-reset').hidden = !query && draft.status === 'all' && !draft.person && !draft.emotion && draft.scene < 0;
    showScenes();
    showPeople();
    showProfile();
    drawPage();
  }

  function drawArc(rows) {
    const host = $('review-arc');
    const person = people.get(draft.person);
    host.hidden = !person || !rows.some(row => {
      const item = performance(row, editedRow(row));
      return item.emotion && item.emotion !== 'auto';
    });
    if (host.hidden) {
      host.replaceChildren();
      return;
    }
    // A short horizontal sequence is easier to follow than a smoothed curve.
    // Each bar represents an actual line and jumps to its editable suggestion.
    const pieces = rows.map(row => {
      const item = performance(row, editedRow(row));
      const level = item.emotion && item.emotion !== 'auto' ? (item.intensity ?? 55) : 0;
      const label = `第 ${row.n} 句 · ${feelingName(item.emotion)}${item.emotion && item.emotion !== 'auto' ? ' ' + level + '%' : ''}`;
      return `<button data-review="expand" data-n="${row.n}" title="${esc(label)}" aria-label="${esc(label)}">
        <i class="emotion-bar" data-emotion="${item.emotion || 'auto'}" style="--level:${Math.max(4, level)}%"></i>
        <span>${row.n}</span></button>`;
    });
    const scope = visible.length > PAGE_SIZE ? `本页 ${rows.length} 句 / 筛选 ${visible.length} 句` : `当前筛选 ${visible.length} 句`;
    host.innerHTML = `<div class="arc-caption"><strong>${esc(person.name)} · 情绪强度</strong><span>${scope} · 点选查看</span></div>
      <div class="arc-bars">${pieces.join('')}</div>`;
  }

  function rowBrief(row) {
    const item = editedRow(row);
    const person = roleNames.get(item.speakerId) || '待指定';
    const name = roleNames.get(row.original.role);
    const changed = draft.changes.has(row.n);
    const mark = stateOf(row);
    const preserved = row.applied || row.locked || item.keep;
    const current = performance(row, item);
    const speaker = preserved ? name : person;
    const label = feelingName(current.emotion) + (current.emotion && current.emotion !== 'auto' ? ' ' + (current.intensity ?? 55) + '%' : '');
    return `<span class="review-ordinal">${String(row.n).padStart(2, '0')}</span>
      <span class="review-line-info">
        <span class="review-chips">
          <strong>${!preserved && speaker !== name ? `<span class="was">${esc(name)} → </span>` : ''}${esc(speaker)}</strong>
          <span class="mood" data-emotion="${current.emotion || 'auto'}">${esc(label)}</span>
          ${current.arc && !draft.changes.get(row.n)?.emotion ? `<span class="review-arc-rule">${esc([current.arc.stage, current.arc.relation].filter(Boolean).join(' · '))}</span>` : ''}
          <span class="review-tag" data-mark="${mark}">${item.keep ? '保留原句' : changed ? '已调整' : badges[mark]}</span>
        </span>
        <span class="review-quote">${esc(row.original.text || '（空句）')}</span>
        ${row.warning && !preserved && !changed ? `<span class="review-warning">${esc(row.warning)}</span>` : ''}
        ${current.direction ? `<span class="review-delivery">${esc(deliveryName(current.delivery))} · ${esc(current.direction)}</span>` : ''}
      </span>${icon('chevron')}`;
  }

  function rowMarkup(row) {
    return `<article class="review-line" data-row="${row.n}" id="candidate-${row.n}">
      <div class="review-short">
        <label class="review-pick"><input type="checkbox" aria-label="选中第 ${row.n} 句" data-pick="${row.n}"
          ${!editable(row) ? 'disabled' : ''} ${draft.selected.has(row.n) ? 'checked' : ''}/></label>
        <button type="button" class="review-expand" data-review="expand" data-n="${row.n}"
          aria-expanded="false" aria-controls="review-edit-${row.n}">${rowBrief(row)}</button>
      </div>
      <div class="review-edit" id="review-edit-${row.n}" hidden></div>
    </article>`;
  }

  function drawPage() {
    const start = draft.page * PAGE_SIZE;
    const rows = visible.slice(start, start + PAGE_SIZE);
    $('review-rows').innerHTML = rows.map(rowMarkup).join('') ||
      '<div class="story-empty"><strong>筛选范围内没有台词</strong><button class="text-button" data-review="reset">显示全章</button></div>';
    const pages = Math.ceil(visible.length / PAGE_SIZE);
    $('review-pager').hidden = pages < 2;
    $('review-pager').innerHTML = `<button class="button small" data-review="prev" ${!draft.page ? 'disabled' : ''}>上一页</button>
      <span>第 ${draft.page + 1} / ${pages} 页</span>
      <button class="button small" data-review="next" ${draft.page + 1 >= pages ? 'disabled' : ''}>下一页</button>`;
    drawArc(rows);
    selectionStatus();
  }

  function selectionStatus() {
    const chosen = visible.filter(row => editable(row) && draft.selected.has(row.n));
    const candidates = visible.filter(row => row.suggested);
    const check = $('review-select');
    check.disabled = !candidates.length;
    const total = candidates.filter(row => draft.selected.has(row.n)).length;
    check.indeterminate = !!total && total < candidates.length;
    check.checked = !!total && total === candidates.length;
    $('review-visible').textContent = `筛选 ${count(visible.length)} 句 · 已选 ${count(chosen.length)} 句`;
    $('review-apply').textContent = `采用所选 ${count(chosen.length)} 句`;
    $('review-apply').disabled = running || !chosen.length || draft.projecting || !!draft.projectionError;
    const notice = $('review-recast');
    notice.hidden = !draft.projecting && !draft.projectionError;
    notice.innerHTML = draft.projectionError ? esc(draft.projectionError) +
      ' <button class="text-button" data-review="reproject">重新计算</button>' : '正在按说话人和对话对象调整…';
    $('review-live').hidden = !running;
    assignmentStatus();
    for (const pick of root.querySelectorAll('[data-pick]')) {
      pick.checked = draft.selected.has(Number(pick.dataset.pick));
      pick.closest('article').classList.toggle('will-apply', pick.checked);
    }
  }

  function reasons(row, item) {
    const original = row.original;
    const notes = [['听者', item.target], ['内心推测', row.inner], ['说话意图', row.intent], ['判断依据', row.reason]];
    const arc = !item.keep && item.arc;
    const changes = draft.changes.get(row.n) || {};
    if (arc) {
      const originalMood = feelingName(arc.sourceEmotion) + (arc.sourceEmotion === 'auto' ? '' : ' ' + arc.sourceIntensity + '%');
      const relation = arc.relation && '对' + arc.listener + ' · ' + arc.relation + ' ' + (arc.delta > 0 ? '+' : '') + arc.delta;
      const actual = feelingName(item.emotion) + (item.emotion === 'auto' ? '' : ' ' + item.intensity + '%');
      const applied = changes.emotion ? '手动指定' : arc.held ? '保留上一句余韵' :
        !arc.limit ? '不额外渲染' : arc.sourceEmotion === 'auto' ? '按平时语气' : '按外露上限等比缩放';
      notes.push(['人物底色', arc.temperament], ['所处阶段', [arc.stage + (arc.gradual ? '（渐变中）' : '') +
        ' ' + arc.expression + '%', relation, '外露上限 ' + arc.limit + '%'].filter(Boolean).join(' · ')],
        ['本句情绪', '原建议 ' + originalMood + ' → ' + applied + ' → ' + actual]);
    }
    const prior = [roleNames.get(original.role), feelingName(original.emotion), deliveryName(original.delivery), original.direction].filter(Boolean).join(' · ');
    return `<dt>原台本</dt><dd>${esc(prior)}</dd>
      ${notes.filter(([, value]) => value).map(([label, value]) => `<dt>${label}</dt><dd>${esc(value)}</dd>`).join('')}
      <dt>依据原句</dt><dd class="evidence-list">${evidence(row.evidence)}</dd>`;
  }

  // Recalculation can arrive after the operator has moved to another field.
  // Keep the live controls, selection and IME composition in place.
  function refreshProjection(block, row) {
    const item = editedRow(row);
    const changes = draft.changes.get(row.n) || {};
    const inputs = block.querySelector('.review-inputs');
    if (!inputs) return;
    block.querySelector('.review-reasons').innerHTML = reasons(row, item);
    const target = block.querySelector('.review-target');
    if (!target?.contains(document.activeElement)) {
      target?.remove();
      inputs.insertAdjacentHTML('beforebegin', targetMarkup(row, item, changes));
    }
    if (!changes.emotion) {
      const mood = inputs.querySelector('[data-field="emotion"]');
      const level = inputs.querySelector('[data-field="intensity"]');
      mood.value = item.emotion || 'auto';
      level.value = item.intensity ?? 55;
      setEmotion({...item}, 'emotion', mood);
    }
    if (!('direction' in changes)) {
      const text = inputs.querySelector('[data-field="direction"]');
      if (text.value !== item.direction) {
        const {selectionStart, selectionEnd} = text;
        text.value = item.direction;
        if (document.activeElement === text) text.setSelectionRange(selectionStart, selectionEnd);
      }
    }
    surroundingText(row.n);
  }

  function targetMarkup(row, item, changes) {
    if (!item.speakerId || item.speakerId === data.narratorId) return '';
    const targetOptions = Array.from(listeners).filter(([id]) => id !== item.speakerId).map(([id, name]) =>
      `<option value="${esc(id)}" ${changes.listenerId === id ? 'selected' : ''}>${esc(name)}</option>`).join('');
    return `<div class="review-target">
        <label><span>对谁说</span><select data-field="listenerId" aria-label="第${row.n}句对话对象" ${item.keep ? 'disabled' : ''}>
          <option value=":auto" ${!('listenerId' in changes) ? 'selected' : ''}>按原文 · ${esc(row.target || '未确定')}</option>
          <option value="" ${changes.listenerId === '' ? 'selected' : ''}>未指定对象</option>${targetOptions}
        </select></label>
        <button class="text-button" data-review="character" aria-haspopup="dialog">${esc(roleNames.get(item.speakerId))}的人物设定</button>
      </div>`;
  }

  function details(row) {
    const item = editedRow(row), n = row.n;
    const changes = draft.changes.get(n) || {};
    const readonly = !editable(row);
    const speakerOptions = values => values.map(r =>
      `<option value="${esc(r.id)}" ${r.id === item.speakerId ? 'selected' : ''}>${esc(r.name)}</option>`).join('');
    const path = route(visible, n);
    return `${navigationMarkup({path, n, icon, show: draft.surroundings, source: draft.returnTo})}
    <dl class="review-reasons">${reasons(row, item)}</dl>
    ${readonly ? `<p class="story-note">${row.applied ? '已完成校对' : '本句受保护'}。原建议为 ${esc((row.sourceSpeaker ?? row.speaker) || '待指定')} · ${esc(feelingName(row.emotion))} · ${esc(row.direction)}</p>` : `
      ${targetMarkup(row, item, changes)}
      <fieldset class="review-inputs" ${item.keep ? 'disabled' : ''}>
        <label class="field">说话人<select data-field="role" aria-label="第${n}句建议说话人">
          <option value="">请指定</option><optgroup label="全书角色">${speakerOptions(data.roles)}</optgroup>
          ${data.characters.length ? `<optgroup label="建议新建">${speakerOptions(data.characters)}</optgroup>` : ''}
        </select></label>
        <label class="field">节奏<select data-field="delivery" aria-label="第${n}句建议节奏">${options(deliveryPresets, item.delivery)}</select></label>
        ${emotionFields(item, '第' + n + '句建议')}
        <label class="field review-direction">演绎指令<textarea data-field="direction" rows="1" maxlength="300" aria-label="第${n}句建议演绎指令">${esc(item.direction)}</textarea></label>
      </fieldset>
      <div class="story-actions review-decision">
        <label class="story-check"><input type="checkbox" data-keep="${n}" ${item.keep ? 'checked' : ''}/>保留原台本并标为已核对</label>
        <button class="text-button" data-review="restore">恢复建议</button>
      </div>`}
    <div class="story-actions review-jumps">
      ${onAudition && !readonly ? `<button class="button review-audition" data-review="audition" ${item.keep ? 'disabled' : ''}>
        ${icon('wave')}试听演绎</button>` : ''}
      <button class="text-button" data-review="jump">在剧本中查看第 ${n} 句 ${icon('next')}</button>
    </div>`;
  }

  function expand(n, move = true) {
    const target = $('candidate-' + n);
    if (!target) return;
    for (const element of root.querySelectorAll('.review-edit:not([hidden])')) {
      element.hidden = true;
      element.replaceChildren();
      element.closest('article').querySelector('.review-expand').setAttribute('aria-expanded', 'false');
    }
    draft.focus = n;
    const block = $('review-edit-' + n);
    block.hidden = false;
    block.innerHTML = details(line(n));
    surroundingText(n);
    const button = target.querySelector('.review-expand');
    button.setAttribute('aria-expanded', 'true');
    if (move) {
      button.focus({preventScroll: true});
      target.scrollIntoView({block: 'nearest'});
    }
  }

  function surroundingText(n) {
    const box = $('around-line-' + n);
    if (!box) return;
    showSurroundings(box, data.lines, n, draft.surroundings, row => {
      const edited = editedRow(row);
      return roleNames.get(row.applied || row.locked || edited.keep ? row.original.role : edited.speakerId) || '待指定';
    });
  }

  function travel(n, direction, withField = false) {
    const to = route(visible, n)?.[direction];
    if (!to) return false;
    const page = Math.floor(visible.findIndex(row => row.n === to) / PAGE_SIZE);
    if (page !== draft.page) {
      draft.page = page;
      drawPage();
    }
    expand(to, false);
    const host = $('candidate-' + to);
    const input = withField && host.querySelector('textarea[data-field="direction"]:enabled');
    (input || host.querySelector('.review-expand')).focus({preventScroll: true});
    host.scrollIntoView({block: 'start'});
    if (input) input.scrollIntoView({block: 'nearest'});
    return true;
  }

  function backToSource() {
    const back = draft.returnTo;
    if (!back) return;
    Object.assign(draft, back, {returnTo: null});
    $('review-person').value = draft.person;
    $('review-status').value = draft.status;
    $('review-query').value = draft.query;
    $('review-emotion').value = draft.emotion;
    filter(false);
    expand(back.focus);
  }

  function reset() {
    Object.assign(draft, {scene: -1, person: '', status: 'all', query: '', emotion: ''});
    $('review-person').value = $('review-emotion').value = $('review-query').value = '';
    $('review-status').value = 'all';
  }

  function locate(n, preserve = false) {
    const match = preserve ? visible.findIndex(row => row.n === n) : -1;
    if (match < 0) reset();
    draft.page = Math.floor((match < 0 ? n - 1 : match) / PAGE_SIZE);
    filter(false);
    expand(n);
  }

  function updateBrief(row) {
    $('candidate-' + row.n).querySelector('.review-expand').innerHTML = rowBrief(row);
    if (draft.surroundings && draft.focus === row.n) surroundingText(row.n);
    drawArc(visible.slice(draft.page * PAGE_SIZE, (draft.page + 1) * PAGE_SIZE));
    selectionStatus();
  }

  function edit(control, row, field) {
    const item = editedRow(row);
    draft.assignments.delete(row.n);
    if (field === 'emotion' || field === 'intensity') {
      const updated = {...item};
      setEmotion(updated, field, control);
      draft.changes.set(row.n, {...draft.changes.get(row.n), emotion: updated.emotion || 'auto', intensity: updated.intensity ?? 0});
    } else {
      const next = {...draft.changes.get(row.n), [field]: control.value};
      if (field === 'listenerId' && control.value === ':auto' ||
          field === 'role' && (next.listenerId === control.value || control.value === data.narratorId)) delete next.listenerId;
      if (Object.keys(next).length) draft.changes.set(row.n, next);
      else draft.changes.delete(row.n);
    }
    draft.selected.add(row.n);
    session.update();
    updateBrief(row);
    if (field === 'listenerId' || field === 'role') reproject();
    if (field === 'emotion' || field === 'intensity') {
      control.closest('.review-edit').querySelector('.review-reasons').innerHTML = reasons(row, editedRow(row));
    }
  }

  root.addEventListener('input', event => {
    const target = event.target;
    if (!data || !draft) return;
    if (target.id === 'review-query') {
      draft.query = target.value;
      // A click immediately following a paste must apply to the displayed
      // filter, never a larger selection from the previous query.
      filter();
    } else if (target.dataset.field) {
      const row = line(Number(target.closest('[data-row]').dataset.row));
      if (row && editable(row)) edit(target, row, target.dataset.field);
    }
  });

  root.addEventListener('change', event => {
    if (!data || !draft) return;
    const control = event.target;
    if (control.id === 'scene-select') {
      draft.scene = Number(control.value);
      filter();
    } else if (control.dataset.pick) {
      const n = Number(control.dataset.pick);
      if (!editable(line(n))) return;
      if (control.checked) draft.selected.add(n);
      else draft.selected.delete(n);
      session.update();
      selectionStatus();
      if (control.checked && !editedRow(line(n)).speakerId && !editedRow(line(n)).keep) expand(n);
    } else if (control.dataset.keep) {
      const n = Number(control.dataset.keep);
      draft.assignments.delete(n);
      draft.changes.set(n, {...draft.changes.get(n), keep: control.checked});
      draft.selected.add(n);
      session.update();
      $('review-edit-' + n).querySelector('fieldset').disabled = control.checked;
      const target = $('review-edit-' + n).querySelector('[data-field="listenerId"]');
      if (target) target.disabled = control.checked;
      const audition = $('review-edit-' + n).querySelector('.review-audition');
      if (audition) audition.disabled = control.checked;
      $('review-edit-' + n).querySelector('.review-reasons').innerHTML = reasons(line(n), editedRow(line(n)));
      updateBrief(line(n));
    } else if (control.id === 'assign-role') {
      assignmentStatus();
    } else if (control.id === 'review-select') {
      for (const row of visible) {
        if (control.checked && row.suggested) draft.selected.add(row.n);
        if (!control.checked) draft.selected.delete(row.n);
      }
      session.update();
      selectionStatus();
    } else if (['review-person','review-emotion','review-status'].includes(control.id)) {
      draft[control.id.slice(7)] = control.value;
      filter();
    }
  });

  root.addEventListener('keydown', event => {
    if (event.defaultPrevented || !event.altKey || event.metaKey || event.ctrlKey || event.shiftKey || event.isComposing ||
        !['ArrowUp', 'ArrowDown'].includes(event.key) || event.target.closest('select, input, [contenteditable]')) return;
    const item = event.target.closest('[data-row]');
    if (!data || !draft || !item) return;
    event.preventDefault();
    travel(Number(item.dataset.row), event.key === 'ArrowUp' ? 'prev' : 'next', event.target.matches('textarea'));
  });

  root.addEventListener('click', async event => {
    const button = event.target.closest('[data-review]');
    if (!button || !data || !draft) return;
    const action = button.dataset.review;
    const n = Number(button.dataset.n || button.closest('[data-row]')?.dataset.row);
    if (action === 'person-settings') {
      await onCharacter?.(draft.person);
    } else if (action === 'character') {
      await onCharacter?.(editedRow(line(n)).speakerId);
    } else if (action === 'reproject') {
      reproject();
    } else if (action === 'save-draft') {
      await session.flush();
    } else if (action === 'read-draft' || action === 'discard-draft') {
      const previous = session;
      const reload = action === 'read-draft';
      if (!await ask(reload ? '载入最新核对草稿？' : '清空本版核对草稿？',
        reload ? '将用本书已存的草稿替换窗口中的未保存修改。如需留底，请先导出核对记录。'
          : '本章这一版的未采用演绎、人物分配和勾选将恢复默认。已采用的台词、其他版本和剧本都保留。',
        reload ? '载入最新草稿' : '清空草稿') || previous !== session) return;
      if (reload) await reloadDraft(data);
      else {
        draft.assignments.clear();
        draft.changes.clear();
        reproject();
        draft.selected = fresh(data).selected;
        session.update();
        drawPage();
        if (draft.focus) expand(draft.focus, false);
        if (await session.flush()) toast('本版核对草稿已清空。');
      }
    } else if (action === 'people') {
      draft.showPeople = !draft.showPeople;
      button.setAttribute('aria-expanded', String(draft.showPeople));
      showPeople();
    } else if (action === 'person' || action === 'everyone') {
      reset();
      draft.person = button.dataset.person || '';
      $('review-person').value = draft.person;
      filter();
      $('review-person').focus({preventScroll: true});
      $('review-person').closest('.review-filters').scrollIntoView({block: 'start'});
    } else if (action === 'across') {
      onExplore(people.get(draft.person)?.name || '');
    } else if (action === 'inspect') {
      locate(n, true);
    } else if (action === 'assign' || action === 'unassign') {
      const amount = action === 'assign' ? assignRole(data, visible, draft, $('assign-role').value)
        : restoreAssignments(visible, draft);
      if (amount) {
        session.update();
        reproject();
        drawPage();
        if (draft.focus) expand(draft.focus, false);
        $('assign-role').focus({preventScroll: true});
      }
    } else if (action === 'scene-back' || action === 'scene-next') {
      draft.scene = Math.max(-1, Math.min(data.scenes.length - 1,
        draft.scene + (action === 'scene-next' ? 1 : -1)));
      filter();
      if (button.disabled) $('scene-select').focus({preventScroll: true});
    } else if (action === 'scene') {
      draft.scene = Number(button.dataset.scene);
      filter();
      $('scene-list').querySelector('[data-scene="' + draft.scene + '"]')?.focus({preventScroll: true});
    } else if (action === 'surroundings') {
      draft.surroundings = !draft.surroundings;
      button.setAttribute('aria-expanded', String(draft.surroundings));
      surroundingText(n);
      if (draft.surroundings) $('around-line-' + n).scrollIntoView({block: 'nearest'});
    } else if (action === 'back-to-source') {
      backToSource();
    } else if (action === 'previous-line' || action === 'next-line' || action === 'next-doubt') {
      travel(n, {'previous-line': 'prev', 'next-line': 'next', 'next-doubt': 'doubt'}[action]);
    } else if (action === 'evidence') {
      const caller = Number(button.closest('[data-row]')?.dataset.row);
      if (caller && caller !== n && !draft.returnTo) draft.returnTo = origin(draft, caller);
      if (draft.returnTo?.focus === n) backToSource();
      else locate(n, true);
    } else if (action === 'expand') {
      const el = $('review-edit-' + n);
      if (draft.focus === n && !el.hidden && button.classList.contains('review-expand')) {
        el.hidden = true;
        el.replaceChildren();
        button.setAttribute('aria-expanded', 'false');
        draft.focus = 0;
      } else expand(n);
    } else if (action === 'audition' && onAudition) {
      const source = data, row = line(n);
      if (!editable(row) || editedRow(row).keep) return;
      if (!editedRow(row).speakerId) {
        toast('先选择说话人，再试听这句的演绎。');
        $('review-edit-' + n).querySelector('[data-field="role"]').focus();
        return;
      }
      button.disabled = true;
      try {
        if (!await session.flush()) return toast('请先处理未保存的核对草稿。');
        if (source === data && button.isConnected) await onAudition(data, n);
      } finally {
        if (source === data && button.isConnected) {
          button.disabled = !!editedRow(row).keep;
          if (!document.querySelector('dialog[open]') && document.activeElement === document.body) {
            button.focus({preventScroll: true});
          }
        }
      }
    } else if (action === 'jump') {
      onJump(data.chapterId, n);
    } else if (action === 'retry') {
      onReanalyze(data.chapterId);
    } else if (action === 'restore') {
      draft.changes.delete(n);
      draft.assignments.delete(n);
      reproject();
      if (line(n).suggested) draft.selected.add(n);
      else draft.selected.delete(n);
      session.update();
      updateBrief(line(n));
      expand(n);
    } else if (action === 'pending') {
      reset();
      draft.status = 'review';
      $('review-status').value = 'review';
      filter();
    } else if (action === 'reset') {
      reset();
      filter();
      $('review-query').focus({preventScroll: true});
    } else if (action === 'prev' || action === 'next') {
      draft.page += action === 'prev' ? -1 : 1;
      draft.focus = 0;
      drawPage();
      $('review-rows').querySelector('.review-expand')?.focus({preventScroll: true});
      $('review-rows').scrollIntoView({block: 'start'});
    } else if (action === 'safe' || action === 'none') {
      for (const row of visible) {
        if (action === 'safe' && row.suggested) draft.selected.add(row.n);
        else draft.selected.delete(row.n);
      }
      session.update();
      selectionStatus();
    } else if (action === 'apply') {
      const chosen = visible.filter(row => editable(row) && draft.selected.has(row.n));
      const missing = chosen.find(row => !editedRow(row).speakerId && !editedRow(row).keep);
      if (missing) {
        toast('请先为第 ' + missing.n + ' 句选择说话人，或保留原台本。');
        locate(missing.n);
        $('review-edit-' + missing.n).querySelector('[data-field="role"]').focus();
        return;
      }
      const rows = chosen.map(selection);
      if (!rows.length) return;
      const roles = new Set(chosen.map(row => editedRow(row)).filter(item => !item.keep).map(item => item.speakerId));
      const added = data.characters.filter(item => roles.has(item.id)).map(item => item.name);
      const held = rows.filter(row => row.keep).length;
      const manual = chosen.filter(row => row.protected && !editedRow(row).keep).length;
      const reassigned = chosen.filter(row => {
        const item = editedRow(row);
        return !item.keep && item.speakerId !== row.speakerId;
      });
      const destinations = [...new Set(reassigned.map(row => roleNames.get(editedRow(row).speakerId)))];
      const note = [`《${data.title}》本次采用 ${rows.length - held} 句建议。`,
        reassigned.length && `其中 ${reassigned.length} 句已改为 ${destinations.join('、')}。`,
        held && `另有 ${held} 句将保留原台本并标为已校对。`,
        manual && `你明确选择了 ${manual} 句已有演绎的台词，采用将替换这些演绎。`,
        added.length && `新增角色 ${added.join('、')}。声线可在配音前确认。`,
        '原文和成片保留。可以撤销本次校对。'].filter(Boolean);
      const item = {chapterId: data.chapterId, proposalId: data.meta.id, rows};
      if (data.meta.id !== data.latestId) {
        item.latestId = data.latestId;
        note.unshift(`已选历史版本「${data.meta.model}」，请确认采用范围。`);
      }
      if (await ask('采用选中的台词建议？', note.join('\n'), '采用并保存')) onApply([item]);
    }
  });

  function exportData() {
    if (!data?.available || data.stale || !draft) return null;
    return {format: 'airead-story-review', version: 1, chapter: data.title,
      model: data.meta.model, method: data.meta.method, createdAt: data.meta.createdAt,
      roles: data.roles, characters: data.characters, scenes: data.scenes,
      lines: data.lines.map(row => {
        const item = editedRow(row);
        return {n: row.n, original: row.original, currentSpeaker: roleNames.get(row.original.role),
          state: stateOf(row), locked: row.locked, reviewed: row.applied, warning: row.warning,
          suggestion: {speaker: row.speaker, emotion: row.emotion, intensity: row.intensity, delivery: row.delivery,
            direction: row.direction, inner: row.inner, intent: row.intent, target: row.target, reason: row.reason, evidence: row.evidence},
          ...(item.arc ? {performance: {stage: item.arc.stage, relation: item.arc.relation, listener: item.target,
            limit: item.arc.limit, emotion: item.emotion, intensity: item.intensity, direction: item.direction}} : {}),
          ...(draft.changes.has(row.n) ? {unsaved: {...selection(row), speaker: roleNames.get(item.speakerId) || ''}} : {})};
      })};
  }

  function setRunning(value) {
    if (running === value) return;
    running = value;
    if (draft && $('review-apply')) selectionStatus();
  }

  function seek(item, person) {
    if (!draft || !data || data.meta.id !== item.proposalId || data.chapterId !== item.chapterId) return false;
    const row = line(item.focus);
    if (!row) return false;
    reset();
    // The search is about the proposal. Keep speaker filtering when that
    // analysis still maps unambiguously to the same character.
    if (person && people.get(rowKey(row))?.name === person) {
      draft.person = rowKey(row);
      $('review-person').value = draft.person;
    } else draft.scene = item.sceneIndex;
    filter();
    locate(item.focus, true);
    return true;
  }

  return {mount, clear, setRunning, exportData, seek, flush: () => session?.flush() ?? true,
    unsaved: () => session?.changed() ?? false, token: () => session?.token() ?? null};
}

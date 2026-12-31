// Bound both the request and the rendered list. A narrow search always
// searches the entire scope before paging; checked but invisible chapters are
// never sent for adoption.
export function batchGroups(summaries, catalog, run, query = '') {
  const places = new Map(catalog.map((row, i) => [row.id, row.chapterNumber ?? i + 1]));
  const needle = query.trim().toLocaleLowerCase();
  const interval = needle.match(/^(\d+)(?:\s*[-~—–至到]\s*(\d+))?$/);
  const first = Number(interval?.[1]), last = Number(interval?.[2] ?? first);
  if (interval && first > last) throw new Error('结束章节不能早于起始章节。');
  const groups = [];
  let total = 0;
  for (const entry of summaries) {
    if (run && entry.runId !== run || entry.applied >= entry.lineCount) continue;
    const n = places.get(entry.chapterId);
    if (needle && (interval ? n == null || n < first || n > last : !entry.title.toLocaleLowerCase().includes(needle))) continue;
    if (entry.lineCount > 50000) throw new Error('章节过长，请先拆分台词。');
    if (!groups.length || groups.at(-1).length >= 250 || total + entry.lineCount > 50000) {
      total = 0;
      groups.push([]);
    }
    groups.at(-1).push(entry);
    total += entry.lineCount;
  }
  return groups;
}

export function selectedChapters(chapters, excluded) {
  const items = [], roles = new Map();
  let chosen = 0, skipped = 0;
  for (const row of chapters) {
    if (row.stale || !row.counts.suggested || excluded.has(row.proposalId)) continue;
    const {chapterId, proposalId, draftToken} = row;
    items.push({chapterId, proposalId, draftToken});
    chosen += row.counts.suggested;
    skipped += row.lineCount - row.counts.suggested;
    for (const person of row.newRoles) roles.set(person.id, person.name);
  }
  return {items, chosen, skipped, names: [...roles.values()]};
}

const skipNames = {draft: '核对草稿', locked: '已锁定', protected: '已有演绎', review: '有疑点', applied: '已校对'};
function explanation(row) {
  if (row.stale) return '正文或角色已变化，请重新分析';
  return Object.entries(skipNames).filter(([k]) => row.counts[k]).map(([k, label]) => label + ' ' + row.counts[k]).join(' · ')
    || '全部可采用';
}

export async function confirmBatch({summaries, chapters, runId, load, icon, esc}) {
  const dialog = document.createElement('dialog');
  dialog.id = 'story-batch-dialog';
  dialog.className = 'modal story-dialog';
  dialog.setAttribute('aria-labelledby', 'story-batch-title');
  dialog.innerHTML = `<form method="dialog">
    <div class="modal-header"><h2 id="story-batch-title">批量采用台本</h2>
      <button class="icon-button" aria-label="取消批量采用" value="cancel">${icon('close')}</button></div>
    <div class="story-dialog-body">
      <div class="batch-filters">
        <select id="batch-from" aria-label="选择分析记录">
          <option value="run">本次分析</option><option value="book">本书最新分析</option>
        </select>
        <input type="search" id="batch-query" aria-label="查找章节或范围" autocomplete="off" placeholder="章号、范围 20-35 或标题"/>
      </div>
      <div id="batch-page-wrap" hidden>
        <label for="batch-page">分批核对</label><select id="batch-page"></select>
        <p class="story-note">每批最多 250 章、5 万句，只采用当前批次勾选的章节。</p>
      </div>
      <div class="batch-checkbar">
        <label class="story-check"><input id="batch-pick-all" type="checkbox" disabled/>全选可用章节</label>
        <span id="batch-progress" role="status"></span>
      </div>
      <div id="batch-preview" aria-label="逐章采用范围"></div>
      <p id="batch-new-roles" class="story-note" hidden></p>
      <p id="batch-issue" role="alert" hidden></p>
      <p class="story-note">跳过草稿中改过或取消勾选的台词。原文、声线和成片保留，可一次撤销本批采用。</p>
    </div>
    <div class="modal-footer">
      <span id="batch-totals" role="status"></span>
      <button class="button" value="cancel" autofocus>取消</button>
      <button class="button primary" id="batch-accept" value="accept" disabled>采用所选</button>
    </div>
  </form>`;
  document.getElementById('story-dialogs').append(dialog);
  const $ = id => dialog.querySelector('#batch-' + id);
  const all = $('pick-all'), accept = $('accept'), panel = $('preview'), issue = $('issue');
  const from = $('from'), query = $('query'), page = $('page');
  const excluded = new Set();
  let groups = [], answer = [], preview = null, sequence = 0, delay;
  if (!runId || !batchGroups(summaries, chapters, runId).length) {
    from.options[0].disabled = true;
    from.value = 'book';
  }
  function warn(message = '') {
    issue.hidden = !message;
    issue.textContent = message;
  }

  function totals() {
    const {items, chosen, skipped, names} = selectedChapters(preview.chapters, excluded);
    const eligible = preview.chapters.filter(row => !row.stale && row.counts.suggested).length;
    const overflow = preview.roleCount + names.length - preview.roleLimit;
    all.disabled = !eligible;
    all.checked = !!eligible && items.length === eligible;
    all.indeterminate = !!items.length && items.length < eligible;
    answer = items;
    $('totals').textContent = items.length ? `已选 ${items.length} 章 · 采用 ${chosen} 句${skipped ? ' · 跳过 ' + skipped + ' 句' : ''}` : '请选择可用章节';
    $('new-roles').hidden = !names.length;
    $('new-roles').textContent = `新增 ${names.length} 位角色　${names.join('、')}`;
    warn(overflow > 0 ? `超出全书角色上限 ${overflow} 位。请减少章节，或先把别名分配给现有角色。` : '');
    accept.disabled = !items.length || overflow > 0;
  }

  function waitForPreview() {
    sequence++;
    clearTimeout(delay);
    preview = null;
    answer = [];
    panel.replaceChildren();
    all.checked = all.indeterminate = false;
    accept.disabled = all.disabled = true;
    $('totals').textContent = '';
    $('new-roles').hidden = true;
    $('progress').textContent = '正在核对…';
    warn();
  }

  async function fetchPage() {
    waitForPreview();
    const request = sequence, group = groups[page.selectedIndex];
    if (!group) {
      $('progress').textContent = '没有匹配的未核完章节';
      return;
    }
    try {
      const result = await load(group.map(({chapterId, id}) => ({chapterId, proposalId: id})));
      if (!dialog.open || sequence !== request) return;
      preview = result;
      panel.innerHTML = result.chapters.map(row => {
        const off = row.stale || !row.counts.suggested;
        return `<label class="batch-chapter">
          <input type="checkbox" value="${esc(row.proposalId)}" ${off ? 'disabled' : excluded.has(row.proposalId) ? '' : 'checked'}/>
          <span><strong>${esc(row.title)}</strong><small>${explanation(row)}</small></span>
          <span>${off ? '跳过' : row.counts.suggested + ' / ' + row.lineCount + ' 句'}</span></label>`;
      }).join('');
      $('progress').textContent = `本批 ${group.length} 章`;
      totals();
    } catch (error) {
      if (sequence !== request || !dialog.open) return;
      $('progress').textContent = '核对未完成';
      warn(error.message);
    }
  }

  function filter() {
    waitForPreview();
    $('page-wrap').hidden = true;
    try {
      groups = batchGroups(summaries, chapters, from.value === 'run' ? runId : '', query.value);
    } catch (error) {
      $('progress').textContent = '请核对范围';
      warn(error.message);
      return;
    }
    $('page-wrap').hidden = groups.length <= 1;
    page.replaceChildren(...groups.map((group, i) => new Option(
      `第 ${i + 1} / ${groups.length} 批 · ${group[0].title} 至 ${group.at(-1).title}`, i)));
    fetchPage();
  }

  all.onchange = () => {
    if (!preview) return;
    for (const input of panel.querySelectorAll('input:enabled')) {
      input.checked = all.checked;
      if (all.checked) excluded.delete(input.value);
      else excluded.add(input.value);
    }
    totals();
  };
  panel.onchange = event => {
    if (!preview) return;
    if (event.target.checked) excluded.delete(event.target.value);
    else excluded.add(event.target.value);
    totals();
  };
  page.onchange = fetchPage;
  from.onchange = filter;
  query.oninput = () => {
    waitForPreview();
    $('page-wrap').hidden = true;
    delay = setTimeout(filter, 240);
  };
  query.onkeydown = event => {
    if (event.key === 'Enter' && !event.isComposing) {
      event.preventDefault();
      filter();
    }
  };
  return new Promise(resolve => {
    dialog.addEventListener('close', () => {
      clearTimeout(delay);
      sequence++;
      dialog.remove();
      resolve(dialog.returnValue === 'accept' && !accept.disabled && answer.length ? answer : null);
    }, {once: true});
    dialog.showModal();
    filter();
  });
}

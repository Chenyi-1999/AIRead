// Keep the route through filtered rows separate from the manuscript order.
// A character's previous line may be pages away from the previous sentence.
export function route(rows, n) {
  const index = rows.findIndex(row => row.n === n);
  if (index < 0) return null;
  let doubt = null;
  for (let i = 1; i < rows.length; i++) {
    const row = rows[(index + i) % rows.length];
    if (row.review && !row.applied && !row.locked) {
      doubt = row.n;
      break;
    }
  }
  return {at: index + 1, total: rows.length, prev: rows[index - 1]?.n, next: rows[index + 1]?.n, doubt};
}

export function origin(view, n) {
  const {scene, person, status, emotion, query, page} = view;
  return {focus: n, scene, person, status, emotion, query, page};
}

export function navigationMarkup({path, n, show, source, icon}) {
  if (!path) return '';
  const back = source && source.focus !== n ? `<button class="text-button review-citation-back"
    data-review="back-to-source">返回第 ${source.focus} 句及原筛选</button>` : '';
  const doubt = path.doubt ? `<button class="text-button" data-review="next-doubt"
    title="下一个疑点 · 第 ${path.doubt} 句">下个疑点</button>` : '';
  return `${back}<nav class="review-route" aria-label="筛选结果内逐句核对">
    <div class="review-travel">
      <button class="text-button" data-review="previous-line" title="筛选内上一句 · Alt + ↑"
        aria-label="筛选内上一句" aria-keyshortcuts="Alt+ArrowUp" ${path.prev ? '' : 'disabled'}>${icon('next')}上句</button>
      <span aria-label="筛选结果中第 ${path.at} 句，共 ${path.total} 句">${path.at}/${path.total}</span>
      <button class="text-button" data-review="next-line" title="筛选内下一句 · Alt + ↓"
        aria-label="筛选内下一句" aria-keyshortcuts="Alt+ArrowDown" ${path.next ? '' : 'disabled'}>下句${icon('next')}</button>
    </div>
    ${doubt}
    <button class="text-button" data-review="surroundings" aria-expanded="${show}" aria-controls="around-line-${n}"
      title="查看原文中相邻的台词">上下文${icon('chevron')}</button>
  </nav><div id="around-line-${n}" class="review-context" hidden></div>`;
}

export function showSurroundings(host, lines, n, show, person) {
  host.hidden = !show;
  host.replaceChildren();
  if (!show) return;
  const title = document.createElement('strong');
  title.textContent = '原文顺序 · 含筛选外的台词';
  host.append(title);
  const rows = document.createElement('div');
  rows.tabIndex = 0;
  rows.setAttribute('role', 'region');
  rows.setAttribute('aria-label', '第 ' + n + ' 句的前后文');
  for (const row of lines.slice(Math.max(n - 3, 0), n + 2)) {
    const item = document.createElement('p');
    const voice = document.createElement('b');
    voice.textContent = row.n + ' · ' + person(row);
    item.append(voice, document.createTextNode(row.original.text));
    if (row.n === n) item.setAttribute('aria-current', 'true');
    rows.append(item);
  }
  host.append(rows);
  const current = rows.querySelector('[aria-current]');
  if (current) rows.scrollTop = Math.max(0, current.offsetTop - rows.clientHeight * .35);
}

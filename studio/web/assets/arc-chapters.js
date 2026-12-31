import {chapterIndex} from './story-view.js';

// A long novel can have hundreds of settings, each with its own chapter picker.
// Keep the native control small, and let search address the entire catalog.
export function around(chapters, position) {
  if (chapters.length <= 120) return {start: 0, rows: chapters};
  const start = Math.max(0, Math.min(chapters.length - 61, position - 30));
  return {start, rows: chapters.slice(start, start + 61)};
}

export function chapterLabel({name, chapterNumber}, position) {
  return chapterNumber === position + 1 ? name : `${name}（目录第 ${position + 1} 项）`;
}

export function chapterField(title, id, point = false) {
  return `<div class="arc-field arc-chapter">
      <label for="${id}">${title}</label>
      <input type="search" hidden placeholder="章号或标题" autocomplete="off" aria-label="查找${title}">
      <small role="status" hidden>没有匹配的章节，请修改或清空搜索。</small>
      <select id="${id}"${point ? ' data-key="chapterId"' : ''}></select>
    </div>`;
}

export function chapterPicker(select, chapters, order, selected, esc) {
  const field = select.closest('.arc-chapter');
  const find = field.querySelector('input'), hint = field.querySelector('small');
  const show = position => {
    const {start, rows} = around(chapters, position);
    select.innerHTML = rows.map((row, i) => `<option value="${esc(row.id)}"${i + start === position ? ' selected' : ''}>${esc(chapterLabel(row, i + start))}</option>`).join('');
    select.title = chapterLabel(chapters[position], position);
  };
  const feedback = bad => {
    hint.hidden = !bad;
    find.setAttribute('aria-invalid', String(bad));
  };
  const move = key => {
    find.value = '';
    feedback(false);
    const pos = order.get(key) ?? 0;
    if (select.options.length && chapters.length <= 120) {
      select.value = chapters[pos].id;
      select.title = chapterLabel(chapters[pos], pos);
    } else show(pos);
  };
  move(selected);
  let searching = false;
  if (chapters.length >= 15) {
    find.hidden = false;
    find.oninput = () => {
      if (select.disabled) return;
      const pos = chapterIndex(chapters, find.value);
      feedback(pos < 0 && !!find.value.trim());
      if (pos < 0 || select.value === chapters[pos].id) return;
      show(pos);
      searching = true;
      try { select.dispatchEvent(new Event('change', {bubbles: true})); }
      finally { searching = false; }
    };
    find.onkeydown = event => {
      if (event.key === 'Enter') {
        event.preventDefault();
        if (hint.hidden) select.focus();
      }
    };
    select.addEventListener('change', () => {
      if (!searching) move(select.value);
    });
  }
  return move;
}

export function chapterReady(host) {
  const failed = host.querySelector('.arc-chapter input[aria-invalid="true"]');
  if (!failed) return true;
  const point = failed.closest('details');
  if (point) point.open = true;
  failed.focus();
  return false;
}

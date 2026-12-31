import {chapterFields, chapterIndex, scopes, selectedScope} from '/assets/story-view.js';

function safeName(value) {
  const title = [...value.replace(/[<>:"/\\|?*\u0000-\u001f\u007f]/g, '_')].slice(0, 60).join('');
  return title.trim().replace(/[. ]+$/g, '') || '未命名作品';
}

function download(blob, title, label) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = `${safeName(title)}_${safeName(label)}.airead`;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 60000);
}

export function mountScriptExport({save, context, svg}) {
  const dialog = document.createElement('dialog');
  dialog.id = 'package-dialog';
  dialog.className = 'desktop-dialog modal';
  dialog.setAttribute('aria-labelledby', 'package-title');
  dialog.innerHTML = `<div class="modal-header">
    <div><span class="eyebrow">AIRead · .airead</span><h2 id="package-title">导出台本包</h2></div>
    <button class="icon-button" data-close aria-label="关闭导出窗口">${svg('close')}</button>
  </div>
  <div class="desktop-dialog-body">
    <strong id="package-book"></strong>
    <p class="desktop-subtle">保存当前编辑，再导出完整角色表和所选章节的逐句台词、情绪、锁定状态及模型安排。</p>
    <fieldset id="package-fields">
      <label class="story-inline" for="package-scope">导出范围
        <select id="package-scope">${scopes.map(([key, text]) => `<option value="${key}">${text}</option>`).join('')}</select>
      </label>
      ${chapterFields('package')}
    </fieldset>
    <p id="package-summary" role="status"></p>
    <p class="desktop-subtle">未采用的分析建议、参考录音和成品音频不会打包。重新导入会新建作品，配音前需准备声线。</p>
    <p id="package-error" class="desktop-error" role="alert" hidden></p>
  </div>
  <div class="modal-footer desktop-dialog-footer">
    <button class="button" data-close>取消</button>
    <button class="button primary" id="package-submit">保存并导出</button>
  </div>`;
  document.body.append(dialog);
  const $ = id => document.getElementById(id);
  const mode = $('package-scope'), submit = $('package-submit');
  const start = $('package-range-start'), end = $('package-range-end');
  const error = $('package-error'), fields = $('package-fields');
  let opened, busy = false, controller;

  function preview() {
    error.hidden = true;
    $('package-range').hidden = mode.value !== 'range';
    const {chapters, chapter} = opened;
    let label = chapter || '当前剧本';
    try {
      const scope = selectedScope(mode.value, start, end);
      if (mode.value === 'all') label = `全书 · ${chapters.length} 章`;
      else if (mode.value === 'range') {
        const first = chapters[start.selectedIndex], last = chapters[end.selectedIndex];
        label = first === last ? first.name : `${first.name} 至 ${last.name} · 共 ${end.selectedIndex - start.selectedIndex + 1} 章`;
      }
      $('package-summary').textContent = label;
      submit.disabled = busy;
      return {scope, label};
    } catch (err) {
      $('package-summary').textContent = err.message;
      submit.disabled = true;
      return null;
    }
  }

  function open(id) {
    opened = context();
    const {bookId, chapterId, title, chapters} = opened;
    const other = id && id !== chapterId && chapters.some(c => c.id === id);
    $('package-book').textContent = title || '未命名作品';
    const multi = !!chapterId && chapters.length > 0;
    for (const option of mode.options) option.disabled = !multi && option.value !== 'current';
    mode.value = other ? 'range' : 'current';
    mode.disabled = !multi;
    for (const side of ['start', 'end']) {
      const select = $(`package-range-${side}`);
      $(`package-find-${side}`).value = '';
      const list = document.createDocumentFragment();
      for (const [i, row] of chapters.entries()) list.append(new Option(`${i + 1} · ${row.name}`, row.id));
      select.replaceChildren(list);
      select.value = other ? id : chapterId || '';
    }
    busy = fields.disabled = false;
    submit.textContent = '保存并导出';
    dialog.querySelector('.modal-footer [data-close]').textContent = '取消';
    preview();
    if (!bookId) {
      $('package-summary').textContent = '请等待当前作品载入后再试。';
      submit.disabled = true;
    }
    dialog.showModal();
  }

  mode.onchange = preview;
  for (const side of ['start', 'end']) {
    const input = $(`package-find-${side}`), select = $(`package-range-${side}`);
    input.oninput = () => {
      if (input.value.trim()) select.selectedIndex = chapterIndex(opened.chapters, input.value);
      preview();
    };
    select.onchange = () => { input.value = ''; preview(); };
  }
  for (const close of dialog.querySelectorAll('[data-close]')) close.onclick = () => dialog.close();
  dialog.onclose = () => { controller?.abort(); controller = null; };
  $('desktop-package-export').onclick = () => open();
  $('story-package-export').hidden = false;
  $('story-package-export').onclick = () => open($('story-chapter').value);

  submit.onclick = async () => {
    if (busy || !opened.bookId) return;
    const choice = preview();
    if (!choice) return;
    const ticket = new AbortController();
    const snapshot = opened;
    controller = ticket;
    const {bookId, chapterId} = snapshot;
    const valid = () => !ticket.signal.aborted && dialog.open && opened === snapshot;
    const matches = () => context().bookId === bookId && context().chapterId === chapterId;
    busy = submit.disabled = fields.disabled = true;
    submit.textContent = '正在导出…';
    try {
      if (!matches() || !await save() || !matches() || context().dirty) {
        throw new Error('保存未完成或作品已切换，请核对后重新导出。');
      }
      if (!valid()) return;
      const {rev, title} = context();
      const response = await fetch('/desktop/books/export', {
        method: 'POST', credentials: 'same-origin', signal: ticket.signal,
        headers: {'Content-Type': 'application/json', 'X-AIRead-Book': bookId},
        body: JSON.stringify({bookId, chapterId, rev, ...choice.scope})
      });
      if (!response.ok) {
        const problem = await response.json().catch(() => null);
        throw new Error(problem?.error || '无法打包，请缩小范围后重试。');
      }
      const blob = await response.blob();
      if (!valid()) return;
      if (!matches() || context().rev !== rev || context().dirty) throw new Error('剧本已有新的修改，请再次导出。');
      if (blob.type !== 'application/octet-stream' || !blob.size) throw new Error('台本包内容无效，请重试。');
      download(blob, title, choice.label);
      $('package-summary').textContent = `已请求保存 ${response.headers.get('X-AIRead-Chapters')} 章、${response.headers.get('X-AIRead-Lines')} 句。请在下载位置查看。`;
      dialog.querySelector('.modal-footer [data-close]').textContent = '完成';
    } catch (err) {
      if (!valid()) return;
      error.textContent = err.message || '导出失败，请重试。';
      error.hidden = false;
    } finally {
      if (controller === ticket) {
        busy = submit.disabled = fields.disabled = false;
        submit.textContent = '保存并导出';
        controller = null;
      }
    }
  };
}

// One private notebook per book. The caller opts in to a particular version
// for this visit. A later edit in another window cannot silently take its place.
const fields = [
  ['setting', '情节背景', 300, '描述当前人物已知的事实。可写“保密”让场景提要只摘录原文。'],
  ['relationships', '人物关系', 300, '例如，林舟和苏晚是师徒。苏晚当面称他老师，背后叫他老林。'],
  ['acting', '表演约定', 200, '例如，苏晚担心对方，但在安慰他时要放慢语速、压住急意。']
];

export function briefDialog({title, saved, paused, icon, ask, write}) {
  const dialog = document.createElement('dialog');
  dialog.className = 'modal story-dialog';
  dialog.id = 'brief-dialog';
  dialog.setAttribute('aria-labelledby', 'brief-title');
  dialog.innerHTML = `<form autocomplete="off">
    <div class="modal-header"><h2 id="brief-title">本书制本说明</h2>
      <button type="button" class="icon-button" id="brief-close" aria-label="关闭制本说明">${icon('close')}</button></div>
    <div class="story-dialog-body">
      <strong id="brief-book"></strong>
      <p class="story-note">说明保存在这本书里。选用后，模型每段都会读到这些内容。请勿填写密钥或私人信息。</p>
      <p id="brief-paused" class="story-note" hidden>上次未完成的分析使用了这份说明。改动后需恢复原文才能按原计划继续。</p>
      <label class="brief-label" for="brief-style">叙述风格</label>
      <select id="brief-style" aria-describedby="brief-example"></select>
      <p id="brief-example" aria-live="polite" class="story-note"></p>
      ${fields.map(([key, label, max, example]) => `<label class="brief-label" for="brief-${key}">${label}
          <span id="brief-size-${key}"></span></label>
        <textarea id="brief-${key}" rows="2" maxlength="${max}" placeholder="${example}" spellcheck="false"></textarea>`).join('')}
      <p id="brief-error" role="alert" hidden></p>
      <button type="button" class="text-button" id="brief-clear">清空填写内容</button>
    </div>
    <div class="modal-footer">
      <button class="button subtle" type="button" id="brief-cancel">取消</button>
      <button class="button" type="submit" value="only" id="brief-save">只保存</button>
      <button class="button primary" type="submit" value="use" id="brief-use">保存并选用</button>
    </div></form>`;
  const form = dialog.querySelector('form');
  const $ = id => dialog.querySelector('#brief-' + id);
  const {brief, summary, styles} = saved;
  let waiting = false, outcome = {summary};
  $('book').textContent = title || '自由剧本';
  $('paused').hidden = !paused;
  $('style').replaceChildren(...styles.map(s => new Option(s.label, s.id)));
  $('style').value = brief.style;
  for (const [key] of fields) $(key).value = brief[key];
  const read = () => ({style: $('style').value, ...Object.fromEntries(fields.map(([k]) => [k, $(k).value]))});
  const modified = () => Object.entries(read()).some(([key, value]) => brief[key] !== value);
  const any = () => $('style').value !== 'natural' || fields.some(([key]) => $(key).value.trim());
  function render() {
    $('example').textContent = styles.find(s => s.id === $('style').value)?.description ||
      '以当前原文为准，不预设节奏。下列各项按需填写。';
    for (const [key, , limit] of fields) $('size-' + key).textContent = $(key).value.length + ' / ' + limit;
    $('use').disabled = !any() || waiting;
    $('clear').disabled = !any() || waiting;
    $('save').textContent = any() ? '只保存' : '保存空白';
    $('save').disabled = !modified() || waiting;
  }
  function warnUnload(event) {
    if (waiting || modified()) { event.preventDefault(); event.returnValue = ''; }
  }
  async function cancel() {
    if (waiting) return;
    if (modified() && !await ask('放弃这次修改？', '已保存的说明保持原样。', '放弃修改')) return;
    dialog.close();
  }
  form.oninput = form.onchange = render;
  $('cancel').onclick = $('close').onclick = cancel;
  dialog.oncancel = event => { event.preventDefault(); cancel(); };
  $('clear').onclick = () => {
    for (const [key] of fields) $(key).value = '';
    $('style').value = 'natural';
    render();
    $('style').focus();
  };
  form.onsubmit = async event => {
    event.preventDefault();
    if (waiting) return;
    const chosen = event.submitter?.value === 'use';
    if (chosen && !any()) return;
    if (!any() && summary.enabled && !await ask('清空本书制本说明？', '已有的分析、台本和配音会保留。', '确认清空')) return;
    $('error').hidden = true;
    waiting = true;
    form.inert = true;
    try {
      const result = modified() ? await write({token: summary.token, brief: read()}) : saved;
      outcome = {summary: result.summary, chosen};
      dialog.close();
    } catch (exc) {
      form.inert = waiting = false;
      $('error').hidden = false;
      $('error').textContent = exc.message || '保存失败，输入内容已保留。';
      $('error').scrollIntoView({block: 'nearest'});
      $('save').focus({preventScroll: true});
    }
  };
  render();
  document.getElementById('story-dialogs').append(dialog);
  return new Promise(resolve => {
    dialog.addEventListener('close', () => {
      window.removeEventListener('beforeunload', warnUnload);
      dialog.remove();
      resolve(outcome);
    }, {once: true});
    dialog.showModal();
    window.addEventListener('beforeunload', warnUnload);
  });
}

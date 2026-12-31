const key = 'airead:reading:v1';

export function installDisplay({icon, onLayout}) {
  const dialog = document.createElement('dialog');
  dialog.className = 'modal display-dialog';
  dialog.id = 'script-display';
  dialog.setAttribute('aria-labelledby', 'display-title');
  dialog.innerHTML = `<form method="dialog">
    <div class="modal-header"><h2 id="display-title">剧本显示与快捷键</h2>
      <button class="icon-button" aria-label="关闭显示设置">${icon('close')}</button></div>
    <div class="display-content">
      <fieldset><legend>台词字号</legend>
        <div class="display-chips">${[['auto','默认'],['16','16'],['18','18'],['20','20'],['24','24']].map(([id,name]) =>
          `<label><input type="radio" name="script-size" value="${id}"><span>${name}</span></label>`).join('')}</div>
      </fieldset>
      <fieldset><legend>台词行距</legend>
        <div class="display-chips">
          <label><input type="radio" name="script-leading" value="1.55"><span>紧凑</span></label>
          <label><input type="radio" name="script-leading" value="1.82"><span>标准</span></label>
          <label><input type="radio" name="script-leading" value="2.15"><span>宽松</span></label>
        </div>
      </fieldset>
      <fieldset><legend>演绎指令</legend><div class="display-chips">
        <label><input type="radio" name="density" value="normal"><span>始终显示</span></label>
        <label><input type="radio" name="density" value="compact"><span>仅展开选中句</span></label>
      </div></fieldset>
      <p class="display-sample">“你也听见了？”<br>“嗯，两声短笛。”</p>
      <p class="display-hint">仅在本机显示，不影响配音和台本导出。</p>
      <h3>编辑快捷键</h3>
      <dl class="display-keys">
        <dt>保存剧本</dt><dd>Ctrl + S</dd>
        <dt>撤销 / 重做台词编辑</dt><dd>Ctrl + Z / Y</dd>
        <dt>从光标处拆分</dt><dd>Ctrl + Enter</dd>
        <dt>合并下一句</dt><dd>Ctrl + Shift + Enter</dd>
        <dt>上一句 / 下一句</dt><dd>Alt + ↑ / ↓</dd>
        <dt>切换专注编辑</dt><dd>Alt + Shift + F</dd>
        <dt>退出专注编辑</dt><dd>Esc</dd>
      </dl>
      <p class="display-hint">在台词框里使用拆分、合并和上下句快捷键。只合并角色、情绪和指令相同的相邻台词。切章、重新载入、导入或删除角色后会清空编辑撤销记录。</p>
    </div>
    <div class="modal-footer"><button class="button primary">完成</button></div></form>`;
  document.body.append(dialog);
  const form = dialog.querySelector('form');
  let saved;
  try { saved = JSON.parse(localStorage.getItem(key)); } catch { /* Use defaults. */ }
  const size = form.elements.namedItem('script-size');
  const leading = form.elements.namedItem('script-leading');
  const density = form.elements.namedItem('density');
  size.value = ['16','18','20','24'].includes(saved?.size) ? saved.size : 'auto';
  leading.value = ['1.55','1.82','2.15'].includes(saved?.leading) ? saved.leading : '1.82';
  density.value = saved?.density === 'compact' ? 'compact' : 'normal';
  function apply() {
    const root = document.documentElement;
    root.dataset.density = density.value;
    root.style.setProperty('--script-leading', leading.value);
    if (size.value === 'auto') root.style.removeProperty('--script-size');
    else root.style.setProperty('--script-size', size.value + 'px');
  }
  apply();
  form.onchange = () => {
    apply();
    onLayout();
    try {
      localStorage.setItem(key, JSON.stringify({size: size.value, leading: leading.value, density: density.value}));
    } catch { /* Keep this window's display choices when storage is disabled. */ }
  };
  document.getElementById('edit-display').onclick = () => dialog.showModal();
  const focus = document.getElementById('edit-focus');
  const root = document.documentElement;
  const header = document.querySelector('.topbar');
  const actions = header.querySelector('.topbar-actions');
  const add = document.getElementById('add-line');
  let reading = false;
  function updateOffset() {
    const sticky = getComputedStyle(header).position === 'sticky';
    root.style.setProperty('--editor-top', (sticky ? header.offsetHeight : 0) + 'px');
  }
  const watch = new ResizeObserver(updateOffset);
  watch.observe(header);

  // Use the very same inputs, undo stack, audio and pagination in both
  // layouts. Remounting the active editor would lose the IME or caret.
  function setReading(enabled, navigate = false) {
    if (reading === enabled) return;
    const returnFocus = document.activeElement === focus;
    const anchor = document.querySelector('.script-line:focus-within') ||
      document.querySelector('.script-line.selected');
    const visible = anchor && anchor.getBoundingClientRect().top < innerHeight &&
      anchor.getBoundingClientRect().bottom > header.offsetHeight;
    const fromTop = !visible && window.scrollY < 100;
    reading = enabled;
    root.toggleAttribute('data-script-focus', enabled);
    if (enabled) actions.prepend(focus);
    else add.before(focus);
    const title = enabled ? '退出专注编辑' : '专注编辑';
    focus.setAttribute('aria-label', title);
    focus.title = title + (enabled ? ' (Esc)' : ' (Alt+Shift+F)');
    focus.innerHTML = icon(enabled ? 'restore' : 'focus') + (enabled ? '<span>退出专注</span>' : '<span>专注</span>');
    if (returnFocus) focus.focus({preventScroll: true});
    updateOffset();
    if (navigate) return;
    onLayout();
    if (visible) anchor.scrollIntoView({block: 'nearest', behavior: 'instant'});
    else if (fromTop || enabled) window.scrollTo({top: 0, behavior: 'instant'});
    else focus.scrollIntoView({block: 'nearest', behavior: 'instant'});
  }
  focus.onclick = () => setReading(!reading);
  document.addEventListener('keydown', event => {
    if (root.dataset.activeView !== 'script' || event.defaultPrevented || event.repeat || event.isComposing ||
        event.ctrlKey || event.metaKey || document.querySelector('dialog[open]') || document.getElementById('workspace').inert) return;
    if (event.altKey && event.shiftKey && event.code === 'KeyF') {
      event.preventDefault();
      setReading(!reading);
    } else if (reading && event.key === 'Escape' && !event.altKey && !event.shiftKey) {
      if (event.target.matches('input[type=search]') && event.target.value) return;
      event.preventDefault();
      setReading(false);
    }
  });
  let timer;
  window.addEventListener('resize', () => {
    clearTimeout(timer);
    timer = setTimeout(() => { updateOffset(); onLayout(); }, 140);
  });
  return {exit: () => setReading(false, true)};
}

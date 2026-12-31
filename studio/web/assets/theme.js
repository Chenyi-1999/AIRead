// Apply the saved preference before the first paint. A blocked storage API
// must not block editing, including when the native host runs in private mode.
(() => {
  const key = 'airead.appearance.v1';
  const system = matchMedia('(prefers-color-scheme: dark)');
  const root = document.documentElement;
  let preference = 'system';
  const choices = ['system', 'light', 'dark'];

  function apply(value) {
    preference = choices.includes(value) ? value : 'system';
    const resolved = preference === 'system' ? (system.matches ? 'dark' : 'light') : preference;
    root.dataset.theme = resolved;
    document.querySelector('meta[name="theme-color"]')?.setAttribute('content',
      resolved === 'dark' ? '#15171e' : '#f5f6f9');
    for (const input of document.querySelectorAll('input[name="appearance"]')) {
      input.checked = input.value === preference;
    }
  }
  try { apply(localStorage.getItem(key)); } catch { apply('system'); }

  document.addEventListener('DOMContentLoaded', () => {
    apply(preference);
    document.getElementById('appearance')?.addEventListener('change', event => {
      if (event.target.name !== 'appearance') return;
      apply(event.target.value);
      try { localStorage.setItem(key, preference); } catch { /* In-memory selection. */ }
    });
    // This small, blocking script is independent of the editor module graph.
    // A missing import can prevent app.js (and its API error handler) from
    // running at all. The deferred editor normally binds before this event.
    if (!root.hasAttribute('data-editor-bound')) {
      const notice = document.getElementById('notice');
      const retry = document.getElementById('notice-action');
      if (!notice || !retry) return;
      document.getElementById('save-status').textContent = '页面未就绪';
      document.getElementById('notice-text').textContent = '工作室页面文件未能完整载入，请重新加载。';
      document.getElementById('notice-close').hidden = true;
      document.getElementById('workspace').inert = true;
      document.getElementById('save-button').disabled = true;
      document.getElementById('import-open').disabled = true;
      notice.setAttribute('role', 'alert');
      notice.classList.add('error');
      notice.hidden = false;
      retry.textContent = '重新加载';
      retry.onclick = () => location.reload();
      retry.hidden = false;
    }
  }, {once: true});
  system.addEventListener('change', () => { if (preference === 'system') apply('system'); });
  addEventListener('storage', event => { if (event.key === key) apply(event.newValue); });
})();

const phaseLabels = {
  missing: '等待下载', checking: '检查本地文件', downloading: '正在下载',
  verifying: '校验模型文件', ready: '本地模型已就绪', cancelled: '下载已暂停', error: '下载未完成'
};
const workingPhases = new Set(['checking', 'downloading', 'verifying']);
const comparisonModels = [
  {id: 'qwen3', label: 'Qwen3-TTS'},
  {id: 'indextts2', label: 'IndexTTS2'},
  {id: 'indextts25', label: 'IndexTTS2.5'},
  {id: 'cosyvoice3', label: 'CosyVoice3'}
];
const bookImportLimit = 32 * 1024 * 1024;
const packageImportLimit = 256 * 1024 * 1024;
const svg = name => `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${{
  model: 'M12 3 3 8v8l9 5 9-5V8z M3 8l9 5 9-5 M12 13v8',
  books: 'M4 4h7v16H4z M14 5l5-1 3 15-5 1z', close: 'M6 6l12 12 M6 18 18 6',
  folder: 'M3 6h7l2 2h9v12H3z', plus: 'M12 5v14 M5 12h14'
}[name]}"/></svg>`;
const bytes = value => {
  const size = Math.max(0, Number(value) || 0);
  return size >= 1024 ** 3 ? `${(size / 1024 ** 3).toFixed(2)} GiB`
    : size >= 1024 ** 2 ? `${(size / 1024 ** 2).toFixed(1)} MiB` : `${Math.round(size / 1024)} KiB`;
};

export async function mount({save, loadState, openChapter, activeChapterId, openVoiceReview, getLoadedBookId, getBookChapters, refreshJobs}) {
  if (document.querySelector('#desktop-tools')) return;
  const tools = document.createElement('div');
  tools.id = 'desktop-tools';
  tools.className = 'desktop-tools';
  tools.innerHTML = `<span class="desktop-tools-label">在这台电脑上</span>
    <button class="desktop-nav-button" id="desktop-models-open" aria-haspopup="dialog" title="本地模型">${svg('model')}<span>本地模型</span><i class="desktop-model-dot" aria-hidden="true"></i></button>
    <button class="desktop-nav-button" id="desktop-books-open" aria-haspopup="dialog" title="我的书库">${svg('books')}<span>我的书库</span></button>`;
  const sidebar = document.querySelector('.sidebar');
  sidebar.querySelector('nav').after(tools);
  const host = document.createElement('div');
  host.innerHTML = `<dialog id="desktop-models" class="modal desktop-dialog" aria-labelledby="desktop-models-title">
    <div class="modal-header"><div><span class="eyebrow">本机语音 · 按需下载</span><h2 id="desktop-models-title">本地语音模型</h2></div><button class="icon-button" data-desktop-close aria-label="关闭本地模型">${svg('close')}</button></div>
    <div class="desktop-dialog-body">
      <div class="desktop-model-heading"><span class="desktop-state-pill" id="desktop-model-phase" role="status">正在读取模型状态</span><button class="button subtle desktop-small" id="desktop-model-refresh">检查状态</button></div>
      <p class="desktop-description">首次使用需下载模型。Qwen3 用于全角色配音；其他模型按需下载后，可用于工作台生成和对比试听。每种模型独立检查与管理。</p>
      <div class="desktop-download"><div class="desktop-progress-caption"><strong id="desktop-progress-number">—</strong><span id="desktop-progress-bytes">正在读取…</span></div>
        <progress id="desktop-model-progress" max="1" value="0" aria-label="本地模型下载进度"></progress>
        <p id="desktop-current-file" class="desktop-subtle"></p></div>
      <ul id="desktop-model-files" class="desktop-model-files" aria-label="模型文件"></ul>
      <div class="desktop-download-actions"><button class="button primary" id="desktop-model-start">下载本地模型</button><button class="button" id="desktop-model-cancel" hidden>暂停下载</button><span id="desktop-source" class="desktop-subtle"></span></div>
      <section class="desktop-device-section" aria-labelledby="desktop-device-title"><div><h3 id="desktop-device-title">计算设备</h3><p class="desktop-subtle">自动优先使用可用的 NVIDIA 显卡，否则使用 CPU。</p></div>
        <label class="desktop-device-label" for="desktop-device">配音时使用<select id="desktop-device"><option value="auto">自动选择</option><option value="cuda">NVIDIA CUDA</option><option value="cpu">CPU</option></select></label>
        <p id="desktop-last-device" class="desktop-subtle">最近实际设备：尚未生成</p><p class="desktop-subtle">CUDA 需要兼容的 NVIDIA 显卡和驱动。没有可用显卡时可选择 CPU；生成期间不能更换设备。</p>
      </section>
      <section class="desktop-optional-models" aria-labelledby="desktop-optional-models-title"><div class="desktop-section-heading"><div><h3 id="desktop-optional-models-title">对比试听模型</h3><p class="desktop-subtle">按需下载。每种模型独立管理，不会自动下载。</p></div></div><div id="desktop-optional-model-list"></div></section>
      <p id="desktop-model-error" class="desktop-error" role="alert" hidden></p>
    </div><div class="modal-footer desktop-dialog-footer"><span class="desktop-subtle">下载可暂停，重新开始会保留已下载部分。</span><button class="button" data-desktop-close>返回工作台</button></div>
  </dialog>
  <dialog id="desktop-books" class="modal desktop-dialog" aria-labelledby="desktop-books-title">
    <div class="modal-header"><div><span class="eyebrow">每本书独立保存配音与人物声线</span><h2 id="desktop-books-title">我的书库</h2></div><button class="icon-button" data-desktop-close aria-label="关闭我的书库">${svg('close')}</button></div>
    <div class="desktop-dialog-body"><p class="desktop-description">每部作品独立保存角色、逐句剧本和成品。打开或导入前，会先保存当前编辑。</p>
      <div class="desktop-import-card"><div class="desktop-import-icon">${svg('plus')}</div><div class="desktop-import-copy"><strong>导入书稿或台本包</strong><p class="desktop-subtle">TXT / EPUB 会整理为章节目录；.airead 台本包会恢复已编排的章节与台词。</p></div><div class="desktop-import-actions"><button id="desktop-book-import" class="button">导入 TXT / EPUB</button><button id="desktop-package-import" class="button primary">导入台本包</button></div><input type="file" id="desktop-book-file" accept=".txt,.epub" hidden><input type="file" id="desktop-package-file" accept=".airead" hidden></div>
      <div class="desktop-section-heading"><h3>已保存的作品</h3><span class="desktop-subtle" id="desktop-book-count"></span></div>
      <ul id="desktop-book-list" class="desktop-book-list" aria-label="本地作品列表"></ul>
      <p id="desktop-books-busy" class="desktop-subtle" hidden>当前作品正在生成配音，完成后可切换或导入。</p>
      <p id="desktop-books-message" class="desktop-subtle" role="status"></p>
      <button id="desktop-reload-book" class="button primary" hidden>重新载入作品</button>
      <p id="desktop-books-error" class="desktop-error" role="alert" hidden></p>
      <div class="desktop-workdir"><div><span class="eyebrow">本地工作目录</span><p id="desktop-workdir" class="desktop-path">正在读取…</p></div><button class="button" id="desktop-open-folder">${svg('folder')}打开文件夹</button></div>
    </div><div class="modal-footer desktop-dialog-footer"><span class="desktop-subtle">原作品会保留，可随时回来继续创作。</span><button class="button" data-desktop-close>返回工作台</button></div>
  </dialog>`;
  document.body.append(host);
  const bookWorkspace = document.createElement('section');
  bookWorkspace.id = 'desktop-book-workspace';
  bookWorkspace.className = 'desktop-book-workspace';
  bookWorkspace.setAttribute('aria-labelledby', 'desktop-active-book');
  bookWorkspace.innerHTML = `<div class="desktop-book-context">
    <div class="desktop-book-heading"><span class="eyebrow">当前作品</span><h2 id="desktop-active-book">正在载入作品…</h2>
      <p id="desktop-book-copy" class="desktop-subtle" hidden></p><p id="desktop-book-summary" class="desktop-subtle" role="status"></p></div>
    <button class="button desktop-switch-book" id="desktop-switch-book" aria-haspopup="dialog">${svg('books')}切换作品</button></div>
    <div id="desktop-batch" class="desktop-book-production" hidden>
      <div class="desktop-production-copy"><div class="desktop-production-heading"><strong id="desktop-batch-heading">整书配音</strong><span id="desktop-batch-phase" class="desktop-production-state"></span></div>
        <div class="desktop-range-picker" aria-label="配音章节范围">
          <label class="desktop-range-mode">配音范围<select id="desktop-batch-mode"><option value="" disabled>请选择配音范围</option><option value="all">整本书</option><option value="range">指定范围</option><option value="single">单章</option></select></label>
          <div id="desktop-range-fields" class="desktop-range-fields" hidden>
            <label class="desktop-range-boundary"><span id="desktop-range-start-label">起始章节</span><input id="desktop-range-start-search" type="search" placeholder="输入章号或标题，如 50" aria-label="定位起始章节"><select id="desktop-range-start" aria-labelledby="desktop-range-start-label"></select></label>
            <label id="desktop-range-end-field" class="desktop-range-boundary"><span id="desktop-range-end-label">结束章节</span><input id="desktop-range-end-search" type="search" placeholder="输入章号或标题，如 80" aria-label="定位结束章节"><select id="desktop-range-end" aria-labelledby="desktop-range-end-label"></select></label>
          </div>
          <p id="desktop-range-summary" class="desktop-subtle" role="status"></p>
        </div>
        <p id="desktop-batch-status" role="status"></p><progress id="desktop-batch-progress" max="1" value="0" aria-label="本书章节配音进度"></progress>
        <p id="desktop-batch-detail" class="desktop-subtle"></p></div>
      <div class="desktop-production-actions">
        <button class="button primary" id="desktop-batch-start">开始整书配音</button>
        <button class="button primary" id="desktop-batch-review" hidden>确认声线并继续</button>
        <button class="button" id="desktop-batch-stop" hidden>本章完成后暂停</button></div></div>
    <section id="desktop-comparison" class="desktop-comparison" aria-labelledby="desktop-comparison-title" hidden>
      <header class="desktop-comparison-header"><div><span class="eyebrow">固定样本 · 三句原文</span><h3 id="desktop-comparison-title">多模型对比试听</h3><p class="desktop-subtle" id="desktop-comparison-chapter"></p></div><button class="button subtle desktop-small" id="desktop-comparison-reload">重新载入试听</button></header>
      <p class="desktop-comparison-note">使用作品中已有的真实台词和人物声线。试听独立生成，不会切换当前章节或影响工作台播放。</p>
      <fieldset class="desktop-comparison-models"><legend>选择已就绪模型</legend><div id="desktop-comparison-model-list"></div></fieldset>
      <div id="desktop-comparison-lines" class="desktop-comparison-lines"></div>
      <div class="desktop-comparison-actions"><button class="button primary" id="desktop-comparison-start">按顺序生成三句试听</button><button class="button" id="desktop-comparison-stop" hidden>停止试听</button><span id="desktop-comparison-status" class="desktop-subtle" role="status"></span></div>
      <p id="desktop-comparison-error" class="desktop-error" role="alert" hidden></p>
    </section>
    <p id="desktop-workspace-error" class="desktop-error" role="alert" hidden></p>`;
  document.querySelector('#workspace').prepend(bookWorkspace);
  const announcement = document.createElement('p');
  announcement.id = 'desktop-announcement';
  announcement.className = 'desktop-announcement';
  announcement.setAttribute('role', 'status');
  announcement.setAttribute('aria-live', 'polite');
  host.append(announcement);
  let announcementTimer;
  const announce = message => {
    announcement.textContent = message;
    announcement.classList.add('visible');
    clearTimeout(announcementTimer);
    announcementTimer = setTimeout(() => announcement.classList.remove('visible'), 6000);
  };
  const $ = selector => host.querySelector(selector) || tools.querySelector(selector) || bookWorkspace.querySelector(selector);
  const modelDialog = $('#desktop-models'), bookDialog = $('#desktop-books');
  let status = null, actionPending = false, needsLoad = false, pollTimer, requestSerial = 0, first = true;
  let booksKey = '';
  let statusError = false;
  let comparisonAnchors = null, comparisonBook = '', comparisonLoading = false, comparisonError = '';
  const comparisonSelection = new Set();
  let comparisonSelectionInitialized = false, comparisonModelKey = '', comparisonLinesKey = '';
  const rangeDrafts = new Map();
  let rangeViewKey = '';
  const rangeStorageKey = bookId => `airead.batch-range:${status?.workdir || ''}:${bookId}`;
  const batchRange = () => status?.batch?.bookId === status?.active ? status.batch.chapterRange || null : null;
  const sameRange = (a, b) => JSON.stringify(a || null) === JSON.stringify(b || null);
  function rangeDraft() {
    const bookId = status?.active;
    if (!rangeDrafts.has(bookId)) {
      const saved = batchRange();
      let local;
      try { local = JSON.parse(localStorage.getItem(rangeStorageKey(bookId))); } catch { /* Storage is optional. */ }
      const draft = local?.dirty && ['all', 'range', 'single'].includes(local.mode) ? local : {
        mode: saved ? (saved.startChapterId === saved.endChapterId ? 'single' : 'range') : 'all',
        start: saved?.startChapterId || '', end: saved?.endChapterId || '', dirty: false
      };
      rangeDrafts.set(bookId, draft);
    }
    const draft = rangeDrafts.get(bookId);
    if (!draft.dirty) {
      const saved = batchRange();
      draft.mode = status.batch?.rangeRecoveryRequired ? '' : saved ? (saved.startChapterId === saved.endChapterId ? 'single' : 'range') : 'all';
      draft.start = saved?.startChapterId || ''; draft.end = saved?.endChapterId || '';
    }
    return draft;
  }
  function storeRange(draft) {
    try { localStorage.setItem(rangeStorageKey(status.active), JSON.stringify(draft)); } catch { /* Continue without draft storage. */ }
  }
  function selectedRange(draft) {
    return !draft.mode || draft.mode === 'all' ? null : {startChapterId: draft.start, endChapterId: draft.mode === 'single' ? draft.start : draft.end};
  }
  function rangeSelection() {
    const draft = rangeDraft(), chapters = loadedBookMatches(status.active) ? getBookChapters?.() || [] : [];
    const range = selectedRange(draft);
    const start = range ? chapters.findIndex(chapter => chapter.id === range.startChapterId) : 0;
    const end = range ? chapters.findIndex(chapter => chapter.id === range.endChapterId) : chapters.length - 1;
    const valid = !!draft.mode && (!range || start >= 0 && end >= start);
    return {draft, chapters, range, valid, selected: valid ? chapters.slice(start, end + 1) : []};
  }
  function renderRangePicker(blocked) {
    const selection = rangeSelection(), {draft, chapters, range, valid, selected} = selection;
    const viewKey = JSON.stringify([status.active, draft.mode, draft.mode === 'all' ? [] : chapters.map(chapter => [chapter.id, chapter.name])]);
    if (viewKey !== rangeViewKey) {
      rangeViewKey = viewKey;
      for (const boundary of ['start', 'end']) {
        $(`#desktop-range-${boundary}-search`).value = '';
        // The ordinary whole-book workspace does not need thousands of hidden
        // options; create only the selectors currently in use.
        fillBoundary(boundary, draft.mode === 'all' || boundary === 'end' && draft.mode === 'single' ? [] : chapters, draft[boundary]);
      }
    }
    if (!draft.dirty && draft.mode && draft.mode !== 'all') {
      for (const boundary of draft.mode === 'single' ? ['start'] : ['start', 'end']) {
        const select = $(`#desktop-range-${boundary}`);
        if (select.value !== draft[boundary]) {
          $(`#desktop-range-${boundary}-search`).value = '';
          fillBoundary(boundary, chapters, draft[boundary]);
        }
      }
    }
    $('#desktop-batch-mode').value = draft.mode;
    $('#desktop-range-fields').hidden = !draft.mode || draft.mode === 'all';
    $('#desktop-range-end-field').hidden = draft.mode === 'single';
    $('#desktop-range-start-label').textContent = draft.mode === 'single' ? '所选章节' : '起始章节';
    for (const input of bookWorkspace.querySelectorAll('.desktop-range-picker input, .desktop-range-picker select')) input.disabled = blocked;
    const summary = $('#desktop-range-summary');
    const generated = selected.filter(chapter => chapter.audioStatus === 'generated').length;
    const empty = selected.filter(chapter => chapter.hasSpeech === false && chapter.audioStatus !== 'generated').length;
    summary.textContent = !draft.mode ? '上次范围记录无法恢复。请明确选择指定范围、单章或整本书后再开始。' : !range ? '整本书 · 已生成的章节自动跳过。'
      : !valid ? (draft.start && draft.end ? '结束章节须在起始章节之后；请按真实章名重新选择。' : '请选择本书中的章节；没有匹配章号时不会按目录序号代替。')
      : `${selected[0].name}${draft.mode === 'single' ? '' : ` 至 ${selected.at(-1).name}`} · 共 ${selected.length} 章（含首尾） · ${generated} 章已有成品，将跳过。${empty ? ` ${empty} 章无台词，将跳过。` : ''}`;
    summary.classList.toggle('desktop-production-error', !valid);
    return selection;
  }
  function fillBoundary(boundary, chapters, value) {
    const select = $(`#desktop-range-${boundary}`);
    const options = chapters.map(chapter => { const option = document.createElement('option'); option.value = chapter.id; option.textContent = chapter.name; return option; });
    const placeholder = document.createElement('option'); placeholder.value = ''; placeholder.textContent = chapters.length ? '请选择章节' : '没有匹配的章节';
    select.replaceChildren(placeholder, ...options); select.value = value;
  }
  $('#desktop-batch-mode').onchange = () => {
    const draft = rangeDraft(); draft.mode = $('#desktop-batch-mode').value; draft.dirty = true;
    if (!draft.start) draft.start = activeChapterId?.() || '';
    if (!draft.end) draft.end = draft.start;
    storeRange(draft); rangeViewKey = ''; render();
  };
  for (const boundary of ['start', 'end']) {
    $(`#desktop-range-${boundary}`).onchange = () => {
      const draft = rangeDraft(); draft[boundary] = $(`#desktop-range-${boundary}`).value; draft.dirty = true; storeRange(draft); render();
    };
    $(`#desktop-range-${boundary}-search`).oninput = () => {
      const draft = rangeDraft(), query = $(`#desktop-range-${boundary}-search`).value.trim().toLowerCase();
      const number = /^\d+$/.test(query) ? Number(query) : null;
      const matches = (getBookChapters?.() || []).filter(chapter => !query || (number !== null ? chapter.chapterNumber === number : String(chapter.name).toLowerCase().includes(query)));
      draft[boundary] = matches.some(chapter => chapter.id === draft[boundary]) ? draft[boundary] : matches.length === 1 ? matches[0].id : '';
      draft.dirty = true; fillBoundary(boundary, matches, draft[boundary]); storeRange(draft); render();
    };
  }
  function desktopModelCopy() {
    const select = document.querySelector('#model-select');
    if (!select || !document.querySelector('#connection-dot.online')) return;
    const oldModel = select.value;
    const supported = new Map(comparisonModels.map(model => [model.id, model.label]));
    for (const option of [...select.options]) {
      if (!supported.has(option.value)) { option.remove(); continue; }
      const model = desktopModelState(option.value);
      const ready = model?.ready === true;
      option.disabled = !ready;
      const label = `${supported.get(option.value)}${ready ? '' : ' · 未就绪'}`;
      if (option.textContent !== label) option.textContent = label;
    }
    if (select.options.length && select.selectedOptions[0]?.disabled) {
      const next = [...select.options].find(option => !option.disabled);
      if (next) {
        select.value = next.value;
        select.dispatchEvent(new Event('change', {bubbles: true}));
      }
    } else if (oldModel && [...select.options].some(option => option.value === oldModel)) {
      select.value = oldModel;
    }
    const selected = supported.get(select.value);
    const help = document.querySelector('#model-help'), footer = document.querySelector('#footer-model');
    const helpText = selected ? `使用本机 ${selected} 合成。对比试听可选择多个已就绪模型分别生成。` : '请先在「本地模型」中下载并校验可用模型。';
    if (help && help.textContent !== helpText) help.textContent = helpText;
    const footerText = selected ? `${selected} · 本机配音` : '尚无可用模型';
    if (footer && footer.textContent !== footerText) footer.textContent = footerText;
  }
  function desktopModelState(id) {
    return id === 'qwen3' ? status?.models : status?.optionalModels?.[id];
  }
  const modelPhaseLabel = phase => ({missing: '未安装', checking: '正在检查', downloading: '正在下载', verifying: '正在校验', ready: '已就绪', cancelled: '已暂停', error: '下载失败'})[phase] || phase || '未安装';
  function renderOptionalModels() {
    const list = $('#desktop-optional-model-list');
    if (!list) return;
    const fragment = document.createDocumentFragment();
    for (const model of comparisonModels.filter(item => item.id !== 'qwen3')) {
      const state = desktopModelState(model.id) || {};
      const phase = state.phase || (state.ready ? 'ready' : 'missing');
      const ready = state.ready === true;
      const working = workingPhases.has(phase);
      const row = document.createElement('article');
      row.className = 'desktop-optional-model';
      const copy = document.createElement('div'), title = document.createElement('strong'), detail = document.createElement('span');
      title.textContent = model.label;
      const amount = Number(state.total) > 0 ? ` · ${bytes(state.done)} / ${bytes(state.total)}` : '';
      detail.textContent = `${modelPhaseLabel(phase)}${amount}${state.message ? ` · ${state.message}` : ''}`;
      detail.className = 'desktop-subtle';
      copy.append(title, detail);
      const progress = document.createElement('progress');
      progress.max = Math.max(1, Number(state.total) || 1);
      progress.value = ready ? progress.max : Math.min(progress.max, Math.max(0, Number(state.done) || 0));
      progress.setAttribute('aria-label', `${model.label}下载进度`);
      const controls = document.createElement('div');
      controls.className = 'desktop-optional-model-actions';
      const button = document.createElement('button');
      button.className = ready ? 'button' : 'button subtle';
      button.textContent = ready ? '已就绪' : working ? '暂停下载' : ['cancelled', 'error'].includes(phase) || Number(state.done) > 0 ? '继续下载' : '下载模型';
      button.disabled = ready || actionPending || !!status.busy;
      button.onclick = () => action(working ? '/desktop/models/cancel' : '/desktop/models/start', {model: model.id});
      if (working) button.textContent = '暂停下载';
      controls.append(button);
      row.append(copy, progress, controls);
      fragment.append(row);
    }
    list.replaceChildren(fragment);
  }
  async function loadComparison(force = false) {
    const bookId = status?.active;
    if (!bookId || bookId === 'draft' || !loadedBookMatches(bookId) || needsLoad || comparisonLoading) return;
    if (!force && comparisonBook === bookId && comparisonAnchors) return;
    comparisonLoading = true;
    comparisonBook = bookId;
    comparisonError = '';
    renderComparison();
    try {
      const response = await fetch('/desktop/comparison', {credentials: 'same-origin', signal: AbortSignal.timeout(30000), headers: {'X-AIRead-Book': bookId}});
      const result = await response.json();
      if (!response.ok) throw new Error(typeof result.error === 'string' ? result.error : `载入失败（${response.status}）`);
      if (status?.active === bookId && loadedBookMatches(bookId)) comparisonAnchors = result;
    } catch (exc) {
      if (status?.active === bookId) comparisonError = exc.message || '无法载入试听台词。';
    } finally {
      comparisonLoading = false;
      renderComparison();
    }
  }
  function renderComparison() {
    const section = $('#desktop-comparison');
    if (!section) return;
    const bookId = status?.active;
    section.hidden = !bookId || bookId === 'draft' || !loadedBookMatches(bookId);
    if (section.hidden) return;
    if (comparisonBook !== bookId) {
      comparisonBook = bookId;
      comparisonAnchors = null;
      comparisonError = '';
      comparisonSelection.clear();
      comparisonSelectionInitialized = false;
      comparisonModelKey = '';
      comparisonLinesKey = '';
    }
    if (!comparisonAnchors && !comparisonLoading && !comparisonError) loadComparison();
    const anchors = comparisonAnchors;
    const lines = Array.isArray(anchors?.lines) ? anchors.lines : [];
    const anchorsValid = lines.length === 3 && lines.every(line => line?.id && line?.text && line?.roleId && line.ready === true && !line.error && !line.qualityError) && !anchors?.reason;
    const readyModels = comparisonModels.filter(model => desktopModelState(model.id)?.ready === true);
    if (anchors && !comparisonSelectionInitialized) {
      comparisonSelection.clear();
      readyModels.forEach(model => comparisonSelection.add(model.id));
      comparisonSelectionInitialized = true;
      comparisonModelKey = '';
    }
    $('#desktop-comparison-chapter').textContent = anchors?.chapter ? `${anchors.chapter} · ${lines.length} 句精选台词` : comparisonLoading ? '正在载入真实台词…' : '等待载入试听台词';
    const modelList = $('#desktop-comparison-model-list');
    const runState = status.comparison?.bookId === bookId ? status.comparison : null;
    const stale = !!runState && !!anchors?.signature && runState.signature !== anchors.signature;
    const modelKey = JSON.stringify([comparisonModels.map(model => [model.id, desktopModelState(model.id)?.ready === true]), actionPending, status.busy, runState?.phase === 'running']);
    if (modelKey !== comparisonModelKey) {
      comparisonModelKey = modelKey;
      const modelFragment = document.createDocumentFragment();
      for (const model of comparisonModels) {
        const ready = desktopModelState(model.id)?.ready === true;
        const label = document.createElement('label'), input = document.createElement('input'), text = document.createElement('span');
        input.type = 'checkbox'; input.value = model.id; input.checked = ready && comparisonSelection.has(model.id); input.disabled = !ready || actionPending || status.busy || runState?.phase === 'running';
        input.onchange = () => {
          input.checked ? comparisonSelection.add(model.id) : comparisonSelection.delete(model.id);
          $('#desktop-comparison-start').disabled = actionPending || needsLoad || statusError || status.busy || comparisonLoading || !!comparisonError || !anchorsValid || !comparisonSelection.size || readyModels.length === 0 || runState?.phase === 'running';
        };
        text.textContent = `${model.label}${ready ? '' : ' · 未就绪'}`;
        label.append(input, text); modelFragment.append(label);
      }
      modelList.replaceChildren(modelFragment);
    }
    const runByLine = new Map();
    for (const run of runState?.runs || []) {
      if (!runByLine.has(run.lineId)) runByLine.set(run.lineId, []);
      runByLine.get(run.lineId).push(run);
    }
    const runsKey = (runState?.runs || []).map(run => [run.lineId, run.model, run.status, run.url || '', run.error || '']);
    const linesKey = JSON.stringify([anchors?.signature || anchors?.chapterId || '', runsKey, stale, lines]);
    if (linesKey !== comparisonLinesKey) {
      comparisonLinesKey = linesKey;
      const lineFragment = document.createDocumentFragment();
      for (const [index, line] of lines.entries()) {
      const card = document.createElement('article'); card.className = 'desktop-comparison-line';
      const heading = document.createElement('div'); heading.className = 'desktop-comparison-line-heading';
      const number = document.createElement('strong'); number.textContent = `0${index + 1}`;
      const who = document.createElement('span'); who.textContent = `${line.roleName || line.roleId || '角色'}${line.label ? ` · ${line.label}` : ''}`;
      heading.append(number, who);
      const quote = document.createElement('p'); quote.textContent = line.text || '';
      const direction = document.createElement('p'); direction.className = 'desktop-comparison-direction'; direction.textContent = line.direction || '按角色原有演绎';
      card.append(heading, quote, direction);
      const outputs = document.createElement('div'); outputs.className = 'desktop-comparison-results';
      for (const model of comparisonModels) {
        const run = (runByLine.get(line.id) || []).find(item => item.model === model.id);
        if (!run) continue;
        const resultRow = document.createElement('div'); resultRow.className = 'desktop-comparison-result';
        const resultLabel = document.createElement('span'); resultLabel.textContent = `${model.label} · ${({queued: '排队中', running: '生成中', done: '已完成', error: '失败', skipped: '已跳过'})[run.status] || run.status}`;
        resultRow.append(resultLabel);
        if (run.status === 'done' && run.url) {
          const player = document.createElement('audio'); player.controls = true; player.preload = 'none'; player.src = run.url; player.setAttribute('aria-label', `${model.label} · ${line.roleName || '台词'}试听`); resultRow.append(player);
        } else if (run.error) {
          const detail = document.createElement('span'); detail.className = 'desktop-comparison-error-text'; detail.textContent = run.error; resultRow.append(detail);
        }
        outputs.append(resultRow);
      }
        card.append(outputs); lineFragment.append(card);
      }
      $('#desktop-comparison-lines').replaceChildren(lineFragment);
    }
    $('#desktop-comparison-error').hidden = !comparisonError && anchorsValid;
    $('#desktop-comparison-error').textContent = comparisonError || (!anchorsValid && anchors ? anchors.reason || '当前作品没有可用的三句高质量试听台词。' : '');
    $('#desktop-comparison-status').textContent = stale ? '以上结果来自上次台本试听；请重新生成以匹配当前台词。' : runState?.message || (runState?.phase === 'done' ? '三句试听已完成，可逐句播放。' : '');
    const running = runState?.phase === 'running';
    $('#desktop-comparison-start').disabled = actionPending || needsLoad || statusError || status.busy || comparisonLoading || !!comparisonError || !anchorsValid || !comparisonSelection.size || readyModels.length === 0 || running;
    $('#desktop-comparison-start').textContent = stale ? '重新生成当前台词试听' : '按顺序生成三句试听';
    $('#desktop-comparison-stop').hidden = !running;
    $('#desktop-comparison-stop').disabled = actionPending || !!runState?.stopRequested;
    $('#desktop-comparison-reload').disabled = actionPending || comparisonLoading || status.busy;
    if (comparisonLoading) $('#desktop-comparison-status').textContent = '正在载入固定试听台词…';
  }
  const modelCopyObserver = new MutationObserver(desktopModelCopy);
  for (const selector of ['#model-select', '#model-help', '#footer-model']) {
    const node = document.querySelector(selector);
    if (node) modelCopyObserver.observe(node, {childList: true, subtree: true});
  }
  desktopModelCopy();
  document.querySelector('#model-select')?.addEventListener('change', () => {
    desktopModelCopy();
    render();
  });
  // Studio's save shortcut also runs outside focused editors. Keep it away
  // from the old snapshot while a different work has not loaded successfully.
  window.addEventListener('keydown', event => {
    if ((needsLoad || (actionPending && bookDialog.open)) && (event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') {
      event.preventDefault();
      event.stopImmediatePropagation();
    }
  }, true);
  const error = (message, target = bookDialog.open ? 'books' : 'model') => {
    const node = $(`#desktop-${target}-error`);
    node.textContent = message || '';
    node.hidden = !message;
  };
  const show = dialog => {
    if (!dialog.open) dialog.showModal();
    refresh();
  };
  const close = dialog => {
    if (dialog === bookDialog && (actionPending || needsLoad)) return;
    dialog.close();
  };
  for (const dialog of [modelDialog, bookDialog]) {
    dialog.querySelectorAll('[data-desktop-close]').forEach(button => button.onclick = () => close(dialog));
    dialog.addEventListener('cancel', event => {
      if (dialog === bookDialog && (actionPending || needsLoad)) event.preventDefault();
    });
  }
  $('#desktop-models-open').onclick = () => show(modelDialog);
  $('#desktop-books-open').onclick = () => show(bookDialog);
  $('#desktop-switch-book').onclick = () => show(bookDialog);

  async function request(path, body, raw = false) {
    const ticket = ++requestSerial;
    const response = await fetch(path, {
      credentials: 'same-origin', signal: AbortSignal.timeout(raw ? 120000 : 30000),
      ...(body === undefined ? {} : {method: 'POST', headers: {'Content-Type': raw ? 'application/octet-stream' : 'application/json', 'X-AIRead-Book': getLoadedBookId?.() || ''}, body: raw ? body : JSON.stringify(body)})
    });
    let result;
    try { result = await response.json(); }
    catch { throw new Error(`本地服务响应无效（${response.status}）`); }
    if (!response.ok) throw new Error(typeof result.error === 'string' ? result.error : `操作失败（${response.status}）`);
    if (ticket === requestSerial && result.active === status?.active && result.active === getLoadedBookId()
        && result.activeBook?.completedChapters !== status?.activeBook?.completedChapters) {
      // Publish the new book count together with chapter playback, catalogue and history.
      await refreshJobs(true);
    }
    if (ticket === requestSerial) {
      status = result;
      render();
    }
    return result;
  }
  function render() {
    if (!status) return;
    const model = status.models || {}, phase = model.phase || 'missing';
    const working = workingPhases.has(phase), ready = phase === 'ready' && model.ready !== false;
    const qwenOption = document.querySelector('#model-select option[value="qwen3"]');
    if (qwenOption) {
      qwenOption.disabled = !ready;
      const label = `Qwen3 全角色 · 本机${ready ? '' : ' · 未就绪'}`;
      if (qwenOption.textContent !== label) qwenOption.textContent = label;
    }
    const progress = Math.min(1, Math.max(0, Number(model.progress) || 0));
    $('#desktop-model-phase').textContent = phaseLabels[phase] || phase;
    $('#desktop-model-phase').dataset.phase = phase;
    $('#desktop-model-progress').value = progress;
    renderOptionalModels();
    desktopModelCopy();
    $('#desktop-progress-number').textContent = `${Math.round(progress * 100)}%`;
    $('#desktop-progress-bytes').textContent = `${bytes(model.downloaded_bytes)} / ${bytes(model.total_bytes)}`;
    $('#desktop-current-file').textContent = model.current_file || (ready ? '文件校验通过，可以开始配音。' : '模型仅需下载一次，之后可离线使用。');
    $('#desktop-source').textContent = model.source ? `来源：${model.source}` : '';
    const files = document.createDocumentFragment();
    for (const file of model.files || []) {
      const row = document.createElement('li');
      const name = document.createElement('span'), detail = document.createElement('span');
      name.textContent = file.name;
      detail.textContent = file.verified ? '已校验' : `${bytes(file.downloaded_bytes)} / ${bytes(file.size)}`;
      detail.className = file.verified ? 'desktop-verified' : 'desktop-subtle';
      row.append(name, detail);
      files.append(row);
    }
    $('#desktop-model-files').replaceChildren(files);
    $('#desktop-model-start').textContent = ready ? '模型已就绪' : ['cancelled', 'error'].includes(phase) || model.downloaded_bytes > 0 ? '继续下载并校验' : '下载本地模型';
    $('#desktop-model-start').disabled = actionPending || working || ready || status.busy;
    $('#desktop-model-cancel').hidden = !working;
    $('#desktop-model-cancel').disabled = actionPending;
    if (document.activeElement !== $('#desktop-device')) $('#desktop-device').value = status.device || 'auto';
    $('#desktop-device').disabled = actionPending || status.busy;
    $('#desktop-last-device').textContent = `最近实际设备：${status.lastDevice || '尚未生成或运行时尚未报告'}`;
    const dot = tools.querySelector('.desktop-model-dot');
    dot.dataset.phase = phase;
    $('#desktop-models-open').setAttribute('aria-label', `本地模型，${phaseLabels[phase] || phase}`);
    $('#desktop-models-open').title = `本地模型 · ${phaseLabels[phase] || phase}`;
    if (model.error) error(model.error, 'model');
    $('#desktop-workdir').textContent = status.workdir || '未设置工作目录';
    $('#desktop-books-busy').hidden = !status.busy;
    const selectedModel = document.querySelector('#model-select')?.value || 'qwen3';
    renderBookWorkspace(desktopModelState(selectedModel)?.ready === true);
    $('#desktop-book-count').textContent = `${(status.books || []).length} 部`;
    const nextBooksKey = JSON.stringify([status.active, status.books]);
    if (nextBooksKey !== booksKey) {
      booksKey = nextBooksKey;
      const list = document.createDocumentFragment();
      for (const book of status.books || []) {
        const row = document.createElement('li'), info = document.createElement('div');
        const title = document.createElement('strong'), caption = document.createElement('span');
        title.textContent = book.title || '未命名作品';
        row.classList.toggle('desktop-book-current', book.id === status.active);
        const chapterCount = Number(book.totalChapters);
        const completed = Number(book.completedChapters);
        const bookProgress = Number.isFinite(chapterCount) && chapterCount > 0
          ? `已完成 ${Number.isFinite(completed) ? completed : 0} / ${chapterCount} 章` : '角色、剧本与成品独立保存';
        caption.textContent = `${book.id === status.active ? '当前作品 · ' : ''}${bookProgress}${book.shortId ? ' · ' + book.shortId : ''}`;
        info.append(title, caption);
        const open = document.createElement('button');
        open.className = 'button';
        open.dataset.bookId = book.id;
        open.textContent = book.id === status.active ? '返回工作台' : '打开作品';
        open.onclick = () => book.id === status.active ? bookDialog.close() : switchBook('/desktop/books/open', {id: book.id});
        row.append(info, open);
        list.append(row);
      }
      if (!(status.books || []).length) {
        const empty = document.createElement('li');
        empty.textContent = '还没有作品，导入一本书开始创作。';
        list.append(empty);
      }
      $('#desktop-book-list').replaceChildren(list);
    }
    for (const button of host.querySelectorAll('[data-book-id], #desktop-book-import, #desktop-package-import')) {
      button.disabled = actionPending || needsLoad || status.busy;
    }
    for (const button of bookDialog.querySelectorAll('[data-desktop-close]')) button.disabled = actionPending || needsLoad;
    $('#desktop-reload-book').hidden = !needsLoad;
    $('#desktop-reload-book').disabled = actionPending;
    renderComparison();
  }
  function renderBookWorkspace(ready) {
    const book = status.activeBook || status.books?.find(item => item.id === status.active) || {};
    const batch = status.batch?.bookId === status.active ? status.batch : {};
    const draft = status.active === 'draft';
    const total = Math.max(0, Number(book.totalChapters) || Number(batch.total) || 0);
    const completed = Math.max(0, Number(book.completedChapters) || 0);
    const pending = Number.isFinite(book.pendingChapters) ? book.pendingChapters : Math.max(0, total - completed);
    const silent = Math.max(0, total - completed - pending);
    const done = !draft && total > 0 && pending === 0 && !batch.active;
    const phase = batch.phase === 'done' && !done ? 'stopped' : batch.phase;
    const blocked = actionPending || needsLoad || statusError || !loadedBookMatches(status.active);
    const selection = renderRangePicker(blocked || !!batch.active || !!status.busy);
    const {draft: rangeState, range, valid: rangeValid, selected} = selection;
    const savedSelection = !rangeState.dirty && sameRange(range, batch.chapterRange);
    const ranged = !!range;
    const rangeCompleted = selected.filter(chapter => chapter.audioStatus === 'generated').length;
    const remaining = selected.filter(chapter => chapter.audioStatus !== 'generated' && chapter.hasSpeech !== false);
    // Actual retained audio is authoritative, including after a user deletes an
    // output. Older catalogues may only identify empty chapters in batch state.
    const rangeDone = ranged && rangeValid && selected.length > 0 && !batch.active && (!remaining.length || savedSelection && batch.phase === 'done'
      && remaining.every(chapter => chapter.hasSpeech === undefined) && remaining.length <= (Number(batch.skippedEmpty) || 0));
    const scopeDone = !rangeValid ? false : ranged ? rangeDone : done;
    const scopePhase = rangeState.dirty || !rangeValid ? 'idle' : phase;
    $('#desktop-active-book').textContent = book.title || '自由剧本';
    const copies = (status.books || []).filter(item => item.title === book.title);
    const shortId = status.books?.find(item => item.id === status.active)?.shortId;
    $('#desktop-book-copy').hidden = copies.length < 2 || !shortId;
    $('#desktop-book-copy').textContent = copies.length > 1 && shortId ? `作品编号 ${shortId}` : '';
    $('#desktop-book-summary').textContent = draft ? '编辑当前剧本，或导入一本书开始制作。'
      : `已完成 ${completed} / ${total - silent} 章 · ${pending} 章待生成${silent ? ` · ${silent} 章无需配音` : ''}`;
    $('#desktop-switch-book').disabled = blocked || status.busy;
    $('#desktop-batch').hidden = draft;
    const phases = {running: '正在配音', stopping: '准备暂停', stopped: '已暂停', paused: '生成中断', voiceReview: '等待声线确认', done: '已完成'};
    $('#desktop-batch-phase').textContent = scopeDone ? '已完成' : phases[scopePhase] || '待开始';
    $('#desktop-batch-phase').dataset.phase = scopeDone ? 'done' : scopePhase || 'idle';
    const scope = ranged ? (rangeState.mode === 'single' ? '本章' : '所选范围') : '本书';
    $('#desktop-batch-heading').textContent = batch.active ? `${scope}正在连续配音` : scopeDone ? `${scope}配音已完成` : ranged ? '范围配音' : '整书配音';
    const nextSelected = remaining[0]?.name || '';
    const target = rangeState.dirty ? nextSelected : (batch.active || ['voiceReview', 'paused'].includes(phase))
      ? batch.currentChapter || batch.nextChapter || book.nextChapter || ''
      : ranged ? nextSelected || batch.nextChapter || '' : book.nextChapter || batch.nextChapter || '';
    let line = target ? `${batch.active ? '正在生成' : scopePhase === 'voiceReview' ? '待确认章节' : '接下来生成'} · ${target}` : `按章节顺序，生成${scope}尚无成品的章节。`;
    if (!rangeValid) line = '请先选择有效的起止章节。';
    else if (scopeDone) line = ranged ? '所选章节已完成，可换一个区间，或选择整本书继续。' : completed ? '本书制作已完成，可打开章节回听成品。' : '本书章节均无需配音。';
    else if (!ready) line = '请在「本地模型」中下载并校验语音模型。';
    else if (phase === 'stopping') line = `正在完成${target ? '「' + target + '」' : '当前章节'}，随后暂停。`;
    $('#desktop-batch-status').textContent = line;
    const jobTotal = Number(batch.jobTotal) || 0, jobProgress = Number(batch.jobProgress) || 0;
    $('#desktop-batch-progress').value = scopeDone ? 1 : ranged ? savedSelection && Number.isFinite(batch.progress) ? batch.progress : selected.length ? rangeCompleted / selected.length : 0 : total - silent > 0
      ? Math.min(1, (completed + (batch.active && jobTotal ? jobProgress / jobTotal : 0)) / (total - silent)) : 0;
    const skipped = savedSelection && ranged ? `本次已处理 ${Number(batch.processed) || 0} / ${Number(batch.total) || selected.length} 章，跳过 ${Number(batch.skippedGenerated) || 0} 章已有成品、${Number(batch.skippedEmpty) || 0} 章无台词。` : '';
    $('#desktop-batch-detail').textContent = (rangeState.dirty ? '' : batch.error) || (batch.active && batch.jobLabel ? batch.jobLabel : scopeDone ? (ranged ? '到达结束章节后自动结束，不会继续生成范围外章节。' : silent ? `${silent} 章无需配音。` : '') : scopePhase === 'stopped' ? `已暂停；继续会保留${scope}范围并跳过已有成品。` : scopePhase === 'paused' ? `生成中断；重试仍只处理${scope}，已生成的章节会跳过。` : '已完成的章节会自动跳过；新角色可按需试听后确认。') + (skipped ? ` ${skipped}` : '');
    $('#desktop-batch-detail').classList.toggle('desktop-production-error', !rangeState.dirty && !!batch.error && batch.phase !== 'voiceReview');
    $('#desktop-batch-start').hidden = scopeDone || !!batch.active || scopePhase === 'voiceReview';
    $('#desktop-batch-start').textContent = ranged ? (scopePhase === 'paused' ? '重试所选范围' : rangeState.dirty ? '开始所选章节配音' : '继续所选章节配音') : scopePhase === 'paused' ? '重试并继续配音' : !rangeState.dirty && (completed || ['stopped', 'paused'].includes(scopePhase)) ? '继续本书配音' : '开始整书配音';
    $('#desktop-batch-start').disabled = blocked || status.busy || !ready || scopeDone || !rangeValid || total === 0;
    $('#desktop-batch-review').hidden = scopeDone || scopePhase !== 'voiceReview';
    $('#desktop-batch-review').disabled = blocked || status.busy;
    $('#desktop-batch-stop').hidden = !batch.active;
    $('#desktop-batch-stop').disabled = blocked || batch.stopRequested;
  }
  async function refresh() {
    if (actionPending) return;
    try {
      await request('/desktop/status');
      if (first) {
        first = false;
        if (status?.models?.phase !== 'ready' && !document.querySelector('dialog[open]')) modelDialog.showModal();
      }
      if (statusError) error('', 'workspace');
      statusError = false;
      render();
    } catch (exc) {
      statusError = true;
      error(`无法读取作品状态：${exc.message}。连接恢复后可继续。`, 'workspace');
      render();
    }
  }
  async function action(path, body = {}, target = 'model') {
    if (actionPending || needsLoad) return;
    actionPending = true;
    error('', target);
    render();
    try {
      const result = await request(path, body);
      if (target !== 'model' || !result.models?.error) error('', target);
    }
    catch (exc) { error(exc.message, target); }
    finally { actionPending = false; render(); }
  }
  async function reloadBook() {
    const active = status.active;
    const loaded = await loadState(false, active);
    if (loaded !== true || !document.querySelector('#connection-dot.online') || !loadedBookMatches(active)) throw new Error('作品已切换，但暂未载入。请重新载入后继续，当前编辑区暂不开放。');
    document.querySelector('[data-view="script"]')?.click();
    needsLoad = false;
    $('#desktop-books-message').textContent = '作品已打开，完整章节目录已载入工作台。';
    render();
  }
  async function switchBook(path, body, raw = false) {
    if (actionPending || needsLoad || status?.busy) return;
    actionPending = true;
    error('', 'books');
    $('#desktop-books-message').textContent = '正在保存当前编辑…';
    render();
    try {
      if (!await save()) throw new Error('当前编辑尚未保存，已保留在工作台。请处理保存提示后再试。');
      $('#desktop-books-message').textContent = raw
        ? (body.name?.toLowerCase().endsWith('.airead') ? '正在导入台本包并载入章节…' : '正在导入整本书并建立目录…')
        : '正在打开作品…';
      await request(path, body, raw);
      needsLoad = true;
      await reloadBook();
      bookDialog.close();
      announce(body.name?.toLowerCase().endsWith('.airead')
        ? '台本包已导入为独立副本，已打开第一章；原作品及其修改均已保留。'
        : '作品已打开，当前章节可继续编辑。');
    } catch (exc) {
      $('#desktop-books-message').textContent = '';
      error(exc.message, 'books');
    } finally { actionPending = false; render(); }
  }
  $('#desktop-reload-book').onclick = async () => {
    if (actionPending) return;
    actionPending = true;
    render();
    try { await reloadBook(); error('', 'books'); bookDialog.close(); }
    catch (exc) { error(exc.message, 'books'); }
    finally { actionPending = false; render(); }
  };
  $('#desktop-model-start').onclick = () => action('/desktop/models/start');
  $('#desktop-model-cancel').onclick = () => action('/desktop/models/cancel');
  $('#desktop-model-refresh').onclick = async () => {
    error('', 'model');
    await refresh();
  };
  $('#desktop-device').onchange = () => action('/desktop/device', {device: $('#desktop-device').value});
  $('#desktop-comparison-reload').onclick = async () => {
    comparisonError = '';
    await refresh();
    await loadComparison(true);
  };
  $('#desktop-comparison-start').onclick = async () => {
    const bookId = status?.active;
    if (actionPending || status?.busy || statusError || !bookId || !comparisonAnchors) return;
    actionPending = true;
    comparisonError = '';
    error('', 'workspace');
    render();
    try {
      assertBook(bookId);
      if (!await save()) throw new Error('当前编辑尚未保存，请处理保存提示后再开始试听。');
      assertBook(bookId);
      await loadComparison(true);
      if (comparisonError) throw new Error(comparisonError);
      const lines = comparisonAnchors?.lines || [];
      if (comparisonAnchors?.reason || lines.length !== 3 || lines.some(line => !line.id || !line.text || !line.roleId || line.ready !== true || line.error || line.qualityError))
        throw new Error(comparisonAnchors?.reason || '当前作品没有可用的三句高质量试听台词。');
      const models = comparisonModels.filter(model => comparisonSelection.has(model.id) && desktopModelState(model.id)?.ready === true).map(model => model.id);
      if (!models.length) throw new Error('请至少选择一个已就绪模型。');
      assertBook(bookId);
      await request('/desktop/comparison/start', {bookId, models});
      assertBook(bookId);
    } catch (exc) {
      comparisonError = exc.message || '试听未能开始。';
    } finally { actionPending = false; render(); }
  };
  $('#desktop-comparison-stop').onclick = () => action('/desktop/comparison/stop', {bookId: status?.active}, 'workspace');
  $('#desktop-open-folder').onclick = () => action('/desktop/open-folder', {}, 'books');
  $('#desktop-book-import').onclick = () => $('#desktop-book-file').click();
  $('#desktop-package-import').onclick = () => $('#desktop-package-file').click();
  function loadedBookMatches(bookId) {
    return !getLoadedBookId || getLoadedBookId() === bookId;
  }
  function assertBook(bookId) {
    if (!bookId || status?.active !== bookId || !loadedBookMatches(bookId) || needsLoad)
      throw new Error('当前作品已切换，请在新作品载入后继续。');
  }
  async function startBatch(bookId = status?.active, resume = false) {
    if (actionPending) throw new Error('正在处理上一步，请稍后重试。');
    if (statusError) throw new Error('正在重新连接作品状态，请稍后继续。');
    actionPending = true;
    error('', 'workspace');
    render();
    try {
      assertBook(bookId);
      const selection = rangeSelection();
      if (resume && status.batch?.rangeRecoveryRequired) throw new Error('上次范围记录无法恢复，请重新选择配音范围。');
      if (!resume && !selection.valid) throw new Error('请选择有效的起止章节后再开始配音。');
      const body = {bookId};
      if (!resume && selection.draft.dirty) body.chapterRange = selection.range;
      if (!await save()) throw new Error('当前编辑尚未保存，请处理保存提示后再开始配音。');
      assertBook(bookId);
      await request('/desktop/batch/start', body);
      assertBook(bookId);
      selection.draft.dirty = false;
      storeRange(selection.draft);
      bookWorkspace.scrollIntoView({behavior: 'auto', block: 'nearest'});
    } finally {
      actionPending = false;
      render();
    }
  }
  $('#desktop-batch-start').onclick = () => {
    const bookId = status?.active;
    startBatch(bookId).catch(exc => error(exc.message, 'workspace'));
  };
  $('#desktop-batch-review').onclick = async () => {
    if (actionPending || needsLoad || status?.busy || statusError) return;
    const bookId = status.active, chapterId = status.batch?.currentChapterId;
    if (!chapterId || status.batch.bookId !== bookId) return;
    actionPending = true;
    error('', 'workspace');
    render();
    try {
      assertBook(bookId);
      if (activeChapterId() !== chapterId) await openChapter(chapterId);
      assertBook(bookId);
      if (activeChapterId() !== chapterId) throw new Error('未能打开待确认章节，请先处理工作台的保存提示。');
      if (bookDialog.open) bookDialog.close();
      // openVoiceReview may prepare samples asynchronously. Release the desktop
      // action first so its explicit completion callback can start the batch.
      actionPending = false;
      render();
      await openVoiceReview({completeLabel: batchRange() ? '继续所选章节配音' : '继续本书配音', onComplete: () => startBatch(bookId, true)});
    } catch (exc) {
      error(exc.message, 'workspace');
    } finally { actionPending = false; render(); }
  };
  $('#desktop-batch-stop').onclick = () => action('/desktop/batch/stop', {bookId: status.active}, 'workspace');
  $('#desktop-book-file').onchange = () => {
    const file = $('#desktop-book-file').files[0];
    $('#desktop-book-file').value = '';
    if (!file) return;
    if (!/\.(txt|epub)$/i.test(file.name)) return error('请选择 TXT 或 EPUB 文件。', 'books');
    if (!file.size || file.size > bookImportLimit) return error('文件不能为空，大小上限为 32 MiB。', 'books');
    switchBook(`/desktop/books/import?name=${encodeURIComponent(file.name)}`, file, true);
  };
  $('#desktop-package-file').onchange = () => {
    const file = $('#desktop-package-file').files[0];
    $('#desktop-package-file').value = '';
    if (!file) return;
    if (!/\.airead$/i.test(file.name)) return error('请选择 .airead 台本包。', 'books');
    if (!file.size || file.size > packageImportLimit) return error('文件不能为空，大小上限为 256 MiB。', 'books');
    switchBook(`/desktop/books/import?name=${encodeURIComponent(file.name)}`, file, true);
  };
  const poll = async () => {
    await refresh();
    pollTimer = setTimeout(poll, workingPhases.has(status?.models?.phase) || status?.busy || status?.comparison?.phase === 'running' ? 1000 : 5000);
  };
  window.addEventListener('airead:catalog-changed', render);
  window.addEventListener('pagehide', () => { clearTimeout(pollTimer); clearTimeout(announcementTimer); modelCopyObserver.disconnect(); }, {once: true});
  await poll();
}

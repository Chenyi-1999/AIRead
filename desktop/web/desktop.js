import {downloadProgress, transferMeter, rateLabel, verificationProgress} from '/assets/download-rate.js';

const phaseLabels = {
  missing: '等待下载', checking: '检查本地文件', downloading: '正在下载',
  verifying: '校验模型文件', ready: '本地模型已就绪', cancelled: '下载已暂停', error: '下载未完成'
};
const workingPhases = new Set(['checking', 'downloading', 'verifying', 'extracting']);
const comparisonModels = [
  {id: 'qwen3', label: 'Qwen3-TTS'},
  {id: 'indextts2', label: 'IndexTTS2'},
  {id: 'indextts25', label: 'IndexTTS2.5'},
  {id: 'cosyvoice3', label: 'CosyVoice3'},
  {id: 'voxcpm1', label: 'VoxCPM 0.5B'}
];
const bookImportLimit = 32 * 1024 * 1024;
const packageImportLimit = 256 * 1024 * 1024;
const svg = name => `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${{
  settings: 'M4 5h16 M4 12h16 M4 19h16 M8 3v4 M16 10v4 M10 17v4',
  model: 'M12 3 3 8v8l9 5 9-5V8z M3 8l9 5 9-5 M12 13v8',
  books: 'M4 4h7v16H4z M14 5l5-1 3 15-5 1z', close: 'M6 6l12 12 M6 18 18 6',
  folder: 'M3 6h7l2 2h9v12H3z', plus: 'M12 5v14 M5 12h14'
}[name]}"/></svg>`;
const bytes = value => {
  const size = Math.max(0, Number(value) || 0);
  return size >= 1024 ** 3 ? `${(size / 1024 ** 3).toFixed(2)} GiB`
    : size >= 1024 ** 2 ? `${(size / 1024 ** 2).toFixed(1)} MiB` : `${Math.round(size / 1024)} KiB`;
};

export async function mount({save, scriptContext, loadState, openChapter, activeChapterId, openVoiceReview, getLoadedBookId, getBookChapters, refreshJobs, getAuditionSelection, ask}) {
  if (document.querySelector('#desktop-tools')) return;
  const tools = document.createElement('div');
  tools.id = 'desktop-tools';
  tools.className = 'desktop-tools';
  tools.innerHTML = `<span class="desktop-tools-label">在这台电脑上</span>
    <button class="desktop-nav-button" id="desktop-models-open" aria-haspopup="dialog" title="本地模型">${svg('model')}<span>本地模型</span><i class="desktop-model-dot" aria-hidden="true"></i></button>
    <button class="desktop-nav-button" id="desktop-books-open" aria-haspopup="dialog" title="我的书库">${svg('books')}<span>我的书库</span></button>
    <button class="desktop-nav-button" id="desktop-storage-open" aria-haspopup="dialog" title="存储设置">${svg('settings')}<span>存储设置</span></button>`;
  const sidebar = document.querySelector('.sidebar');
  sidebar.querySelector('nav').after(tools);
  const host = document.createElement('div');
  host.innerHTML = `<dialog id="desktop-models" class="modal desktop-dialog" aria-labelledby="desktop-models-title">
    <div class="modal-header"><div><span class="eyebrow">按需下载 · 本机运行</span><h2 id="desktop-models-title">本地模型</h2></div><button class="icon-button" data-desktop-close aria-label="关闭本地模型">${svg('close')}</button></div>
    <div class="desktop-dialog-body">
      <section class="desktop-device-section" aria-labelledby="desktop-device-title">
        <div class="device-heading"><h3 id="desktop-device-title">计算设备</h3><button class="button subtle small" id="desktop-model-refresh">检查状态</button></div>
        <div id="device-reading" role="status"><strong id="device-summary">正在读取本机配置…</strong><p class="desktop-subtle" id="device-details"></p></div>
        <label class="desktop-device-label" for="desktop-device">配音时使用<select id="desktop-device"><option value="auto">自动选择</option><option value="cuda">NVIDIA CUDA</option><option value="cpu">CPU</option></select></label>
        <p id="desktop-last-device" class="desktop-subtle">最近实际设备：尚未生成</p>
        <p id="device-tip" class="desktop-subtle">自动模式根据驱动、显存和模型选用设备。手动选择会保留。</p>
      </section>
      <section class="desktop-optional-models" aria-label="配音模型">
        <h3>配音模型</h3>
        <p class="desktop-description">新角色先用 Qwen3 设计声线，或导入自己的参考音。以下显存与内存为选型建议，正式制作前请试一句。</p>
        <div id="check-runtime" hidden>
          <strong>共用语音运行库</strong>
          <span class="desktop-subtle" id="check-runtime-status"></span>
          <progress max="1" id="check-runtime-progress" aria-label="共用语音运行库校验进度"></progress>
        </div>
        <div id="desktop-optional-model-list"></div>
      </section>
      <section id="desktop-reader" class="desktop-reader" aria-labelledby="desktop-reader-title" hidden>
        <h3 id="desktop-reader-title">小说情节分析</h3>
        <div class="reader-heading"><strong>Qwen3 1.7B · CPU</strong>
          <button class="button" id="desktop-reader-install" aria-describedby="desktop-reader-status">下载</button></div>
        <p id="desktop-reader-status" class="desktop-subtle" role="status"></p>
        <p id="desktop-reader-fit" class="desktop-subtle"></p>
        <progress id="desktop-reader-progress" max="1" value="0" aria-label="情节模型下载进度"></progress>
        <p class="desktop-subtle">不需要独立显卡。适合短段初稿，角色和情感需要校对。按需加载，制本结束后释放内存。</p>
        <p id="desktop-reader-use" class="desktop-subtle" hidden>在「情节制本」的「分析服务」中选择「内置 Qwen3 1.7B」。</p>
      </section>
      <p id="desktop-model-error" class="desktop-error" role="alert" hidden></p>
    </div><div class="modal-footer desktop-dialog-footer"><span class="desktop-subtle">下载可暂停，重新开始会保留已下载部分。</span><button class="button" data-desktop-close>返回工作台</button></div>
  </dialog>
  <dialog id="desktop-books" class="modal desktop-dialog" aria-labelledby="desktop-books-title">
    <div class="modal-header"><div><span class="eyebrow">每本书独立保存配音与人物声线</span><h2 id="desktop-books-title">我的书库</h2></div><button class="icon-button" data-desktop-close aria-label="关闭我的书库">${svg('close')}</button></div>
    <div class="desktop-dialog-body"><p class="desktop-description">每部作品独立保存角色、逐句剧本和成品。打开或导入前，会先保存当前编辑。</p>
      <div class="desktop-import-card"><div class="desktop-import-icon">${svg('plus')}</div><div class="desktop-import-copy"><strong>导入书稿或台本包</strong><p class="desktop-subtle">TXT / EPUB 会整理为章节目录；.airead 台本包会恢复已编排的章节与台词。</p></div><div class="desktop-import-actions"><button id="desktop-book-import" class="button">导入 TXT / EPUB</button><button id="desktop-package-import" class="button primary">导入台本包</button></div><input type="file" id="desktop-book-file" accept=".txt,.epub" hidden><input type="file" id="desktop-package-file" accept=".airead" hidden></div>
      <div id="desktop-example-row">
        <p>还没有书稿？用《两下短笛》试试分角色、标情绪。<span class="desktop-subtle">全 3 章，可在本机初分，无需下载模型。</span></p>
        <button class="button small" id="desktop-example">创建示例书</button>
      </div>
      <div class="desktop-section-heading desktop-saved-books"><h3>已保存的作品</h3><span class="desktop-subtle" id="desktop-book-count"></span><button class="button small" id="desktop-package-export" aria-haspopup="dialog">导出当前台本包</button></div>
      <ul id="desktop-book-list" class="desktop-book-list" aria-label="本地作品列表"></ul>
      <p id="desktop-books-busy" class="desktop-subtle" hidden>当前作品正在生成配音，完成后可切换或导入。</p>
      <p id="desktop-books-message" class="desktop-subtle" role="status"></p>
      <button id="desktop-reload-book" class="button primary" hidden>重新载入作品</button>
      <p id="desktop-books-error" class="desktop-error" role="alert" hidden></p>
      <div class="desktop-workdir"><div><span class="eyebrow">本地工作目录</span><p id="desktop-workdir" class="desktop-path">正在读取…</p></div><button class="button" id="desktop-open-folder">${svg('folder')}打开文件夹</button></div>
    </div><div class="modal-footer desktop-dialog-footer"><span class="desktop-subtle">原作品会保留，可随时回来继续创作。</span><button class="button" data-desktop-close>返回工作台</button></div>
  </dialog>`;
  const storage = document.createElement('dialog');
  storage.id = 'desktop-storage'; storage.className = 'modal desktop-dialog'; storage.setAttribute('aria-labelledby', 'desktop-storage-title');
  const storageFields = [['workspace','作品数据','台本、人物参考音、试听、生成音频及缓存'],['models','语音模型','配音权重及原生模型运行库'],['browser','界面数据','WebView 本地配置与缓存'],['logs','运行日志','软件运行记录']];
  storage.innerHTML = `<div class="modal-header"><h2 id="desktop-storage-title">存储设置</h2><button class="icon-button" data-desktop-close aria-label="关闭存储设置">${svg('close')}</button></div><div class="desktop-dialog-body"><section class="desktop-output-settings" aria-labelledby="desktop-output-title">
      <label id="desktop-output-title" for="desktop-path-output">成品输出目录</label>
      <p class="desktop-subtle">整章生成后按书名自动归档。相同音频只留一份，重做的章节保留旧版。单句试听不会放进来。</p>
      <div class="desktop-storage-input">
        <input id="desktop-path-output" type="text" autocomplete="off" spellcheck="false">
        <button class="button" type="button" data-pick-path="output">选择文件夹</button>
      </div>
      <div class="desktop-output-actions">
        <button type="button" class="button" id="desktop-output-show">打开目录</button>
        <button type="button" class="button" id="desktop-output-export">导出本书已有成品</button>
        <span role="status" id="desktop-output-feedback" class="desktop-subtle"></span>
      </div>
    </section><p class="desktop-description">成品目录保存后立即生效。下列目录重启后生效。作品目录可使用空文件夹或已有工作室书库；界面数据和日志的新目录须为空。已有模型的目录会直接使用；空模型目录会复制现有模型。旧目录保留。</p><div class="desktop-storage-fields">${storageFields.map(([id,label,help]) => `<label for="desktop-path-${id}"><strong>${label}</strong><span class="desktop-subtle">${help}</span><div class="desktop-storage-input"><input id="desktop-path-${id}" type="text" autocomplete="off" spellcheck="false"><button class="button" type="button" data-pick-path="${id}" aria-label="选择${label}目录">选择文件夹</button></div></label>`).join('')}</div></div><div id="desktop-storage-feedback"><p id="desktop-storage-pending" class="desktop-subtle" role="status"></p><p id="desktop-storage-error" class="desktop-error" role="alert" hidden></p></div><div class="modal-footer"><button class="button" data-desktop-close>取消</button><button class="button" id="desktop-storage-cancel" hidden>取消待生效设置</button><button class="button primary" id="desktop-storage-save">保存目录设置</button></div>`;
  host.append(storage);
  document.body.append(host);
  const bookWorkspace = document.createElement('section');
  bookWorkspace.id = 'desktop-book-workspace';
  bookWorkspace.className = 'desktop-book-workspace';
  bookWorkspace.setAttribute('aria-labelledby', 'desktop-active-book');
  bookWorkspace.innerHTML = `<div class="desktop-book-context">
    <div class="desktop-book-heading"><span class="eyebrow">当前作品</span><h2 id="desktop-active-book">正在载入作品…</h2>
      <p id="desktop-book-copy" class="desktop-subtle" hidden></p><p id="desktop-book-summary" class="desktop-subtle" role="status"></p></div>
    <button class="button" id="desktop-batch-toggle" aria-controls="desktop-batch" aria-expanded="false" hidden>${svg('settings')}<span>选章配音</span></button>
    <button class="button" id="desktop-output-open" title="打开成品输出目录">${svg('folder')}成品目录</button>
    <button class="button desktop-switch-book" id="desktop-switch-book" aria-haspopup="dialog">${svg('books')}切换作品</button></div>
    <div id="desktop-batch" class="desktop-book-production" hidden>
      <div class="desktop-production-copy"><div class="desktop-production-heading"><strong id="desktop-batch-heading">整书配音</strong><span id="desktop-batch-phase" class="desktop-production-state"></span></div>
        <div class="desktop-range-picker" aria-label="配音章节范围">
          <div class="desktop-generation-settings">
            <label class="desktop-range-mode">配音范围<select id="desktop-batch-mode"><option value="" disabled>请选择配音范围</option><option value="all">整本书</option><option value="range">指定范围</option><option value="single">单章</option></select></label>
            <label class="desktop-range-mode">生成模型<select id="desktop-batch-model" aria-describedby="desktop-batch-model-help"><option value="script">按台本调度</option></select></label>
          </div>
          <div id="desktop-range-fields" class="desktop-range-fields" hidden>
            <label class="desktop-range-boundary"><span id="desktop-range-start-label">起始章节</span><input id="desktop-range-start-search" type="search" placeholder="输入章号或标题，如 50" aria-label="定位起始章节"><select id="desktop-range-start" aria-labelledby="desktop-range-start-label"></select></label>
            <label id="desktop-range-end-field" class="desktop-range-boundary"><span id="desktop-range-end-label">结束章节</span><input id="desktop-range-end-search" type="search" placeholder="输入章号或标题，如 80" aria-label="定位结束章节"><select id="desktop-range-end" aria-labelledby="desktop-range-end-label"></select></label>
          </div>
          <p id="desktop-batch-model-help" class="desktop-subtle"></p>
          <p id="desktop-range-summary" class="desktop-subtle" role="status"></p>
        </div>
        <p id="desktop-batch-status" role="status"></p><progress id="desktop-batch-progress" max="1" value="0" aria-label="本书章节配音进度"></progress>
        <p id="desktop-batch-detail" class="desktop-subtle"></p></div>
      <div class="desktop-production-actions">
        <button class="button primary" id="desktop-batch-start">开始整书配音</button>
        <button class="button primary" id="desktop-batch-review" hidden>确认声线并继续</button>
        <button class="button" id="desktop-batch-stop" hidden>本章完成后暂停</button></div></div>
    <p id="desktop-workspace-error" class="desktop-error" role="alert" hidden></p>`;
  document.querySelector('#workspace').prepend(bookWorkspace);
  const audition = document.createElement('section');
  audition.id = 'desktop-comparison';
  audition.className = 'desktop-audition';
  audition.setAttribute('aria-label', '台词试听');
  audition.innerHTML = `<div class="desktop-audition-bar"><div><strong>台词试听</strong><span id="desktop-comparison-chapter" class="desktop-subtle"></span></div><button class="button" id="desktop-comparison-start">试听选中台词</button><button class="button" id="desktop-comparison-stop" hidden>停止试听</button><button class="button subtle" id="desktop-comparison-reload">刷新台词</button></div><p id="desktop-comparison-status" class="desktop-subtle" role="status"></p><div id="desktop-comparison-lines" class="desktop-comparison-lines"></div><p id="desktop-comparison-error" class="desktop-error" role="alert" hidden></p>`;
  document.querySelector('#script-lines').before(audition);
  const announcement = document.createElement('p');
  announcement.id = 'desktop-announcement';
  announcement.className = 'desktop-announcement';
  announcement.setAttribute('role', 'status');
  announcement.setAttribute('aria-live', 'polite');
  bookWorkspace.querySelector('.desktop-book-context').after(announcement);
  let announcementTimer;
  const dismissAnnouncement = () => {
    clearTimeout(announcementTimer);
    announcement.classList.remove('visible');
    announcement.textContent = '';
  };
  window.addEventListener('airead:view-changed', dismissAnnouncement);
  const announce = message => {
    announcement.textContent = message;
    announcement.classList.add('visible');
    clearTimeout(announcementTimer);
    announcementTimer = setTimeout(dismissAnnouncement, 6000);
  };
  const $ = selector => host.querySelector(selector) || tools.querySelector(selector) || bookWorkspace.querySelector(selector) || audition.querySelector(selector);
  const modelDialog = $('#desktop-models'), bookDialog = $('#desktop-books');
  let status = null, actionPending = false, needsLoad = false, pollTimer, requestSerial = 0;
  let deviceInfo = null, probeRequest = 0, modelListSignature = '';
  const measure = transferMeter();
  const expandedBatches = new Map();
  let lastBatchNotice = '';
  let booksKey = '', castPanel = null;
  let statusError = false;
  let comparisonAnchors = null, comparisonBook = '', comparisonLoading = false, comparisonError = '';
  let comparisonLinesKey = '', auditionKey = '';
  const auditionSelection = () => getAuditionSelection?.() || {chapterId: activeChapterId(), lineIds: []};
  const rangeDrafts = new Map();
  let rangeViewKey = '';
  const rangeStorageKey = bookId => `airead.batch-range:${status?.workdir || ''}:${bookId}`;
  const batchRange = () => status?.batch?.bookId === status?.active ? status.batch.chapterRange || null : null;
  const savedBatchModel = () => status?.batch?.bookId === status?.active ? status.batch.generationModel || 'script' : 'script';
  const sameRange = (a, b) => JSON.stringify(a || null) === JSON.stringify(b || null);
  function rangeDraft() {
    const bookId = status?.active;
    if (!rangeDrafts.has(bookId)) {
      const saved = batchRange();
      let local;
      try { local = JSON.parse(localStorage.getItem(rangeStorageKey(bookId))); } catch { /* Storage is optional. */ }
      const draft = (local?.dirty || local?.modelDirty) && ['all', 'range', 'single'].includes(local.mode) ? local : {
        mode: saved ? (saved.startChapterId === saved.endChapterId ? 'single' : 'range') : 'all',
        start: saved?.startChapterId || '', end: saved?.endChapterId || '', dirty: false
      };
      rangeDrafts.set(bookId, draft);
    }
    const draft = rangeDrafts.get(bookId);
    if (status.batch?.bookId === bookId && status.batch.active) {
      draft.dirty = false;
      draft.modelDirty = false;
    }
    if (!draft.modelDirty) draft.model = savedBatchModel();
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
    const modelSelect = $('#desktop-batch-model');
    const choices = localModels();
    const modelsKey = choices.map(model => Number(model.ready)).join('');
    if (modelSelect.dataset.modelsKey !== modelsKey) {
      const options = choices.map(({id, label, ready}) => {
        const option = new Option(ready ? label : label + ' · 未就绪', id);
        option.disabled = !ready;
        return option;
      });
      modelSelect.replaceChildren(new Option('按台本调度', 'script'), ...options);
      modelSelect.dataset.modelsKey = modelsKey;
    }
    modelSelect.value = draft.model;
    $('#desktop-batch-model-help').textContent = draft.model === 'script'
      ? '优先使用角色已采用的模型，其次使用台本指定的章节模型，最后使用作品默认模型。'
      : '所选章节的所有角色使用这个模型，并沿用各自的参考音。';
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
  $('#desktop-batch-model').onchange = event => {
    const draft = rangeDraft();
    draft.model = event.target.value;
    draft.modelDirty = draft.model !== savedBatchModel();
    storeRange(draft);
    render();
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
      const phase = model?.phase || (ready ? 'ready' : 'missing');
      if (option.dataset.phase !== phase) option.dataset.phase = phase;
      const label = `${supported.get(option.value)}${ready ? '' : ' · 未就绪'}`;
      if (option.textContent !== label) option.textContent = label;
    }
    // Checking a model or installing another one cannot change the book's model.
    if (oldModel && [...select.options].some(option => option.value === oldModel)) {
      select.value = oldModel;
    }
    const selected = supported.get(select.value);
    const help = document.querySelector('#model-help'), footer = document.querySelector('#footer-model');
    const helpText = selected ? `使用本机 ${selected} 合成。点击台词后可先试听，再生成正片。` : '请先在「本地模型」中下载并校验可用模型。';
    if (help && help.textContent !== helpText) help.textContent = helpText;
    const footerText = selected ? `${selected} · 本机配音` : '尚无可用模型';
    if (footer && footer.textContent !== footerText) footer.textContent = footerText;
  }
  function desktopModelState(id) {
    return id === 'qwen3' ? status?.models : status?.optionalModels?.[id];
  }
  function localModels() {
    return comparisonModels.map(model => ({...model, ready: desktopModelState(model.id)?.ready === true}));
  }
  const modelPhaseLabel = phase => ({missing: '未安装', checking: '正在检查', downloading: '正在下载', verifying: '正在校验', extracting: '安装运行库', ready: '已就绪', cancelled: '已暂停', error: '未完成'})[phase] || phase || '未安装';
  function renderReader() {
    const state = status?.storyReader;
    $('#desktop-reader').hidden = !state;
    if (!state) return;
    const busy = workingPhases.has(state.phase);
    const progressBytes = downloadProgress(state);
    const amount = `${progressBytes.weights ? '运行库就绪 · 权重 ' : ''}${bytes(progressBytes.done)} / ${bytes(progressBytes.total)}`;
    const runtime = state.runtime_check;
    const check = runtime ? verificationProgress({...runtime, phase: 'verifying', local_check: true}, bytes) :
      verificationProgress(state, bytes);
    const label = (runtime ? '运行库 · ' : '') + (check?.text || modelPhaseLabel(state.phase));
    const rate = rateLabel(measure('reader', state), bytes);
    $('#desktop-reader-status').textContent = [label, !check && amount, rate,
      state.error || (state.needs_runtime ? state.message : runtime?.current_file || state.current_file)].filter(Boolean).join(' · ');
    const progress = $('#desktop-reader-progress');
    if (check && check.progress == null) progress.removeAttribute('value');
    else progress.value = check ? check.progress : progressBytes.done / Math.max(1, progressBytes.total);
    progress.setAttribute('aria-label', check ? '本机情节模型校验进度' : '本机情节模型下载进度');
    $('#desktop-reader-progress').hidden = !busy && !progressBytes.done || state.ready;
    $('#desktop-reader-use').hidden = !state.ready;
    const button = $('#desktop-reader-install');
    button.disabled = state.ready || actionPending || state.active || !!status.storage?.pendingRestart || !!check?.local;
    button.textContent = state.ready ? '已就绪' : check?.action || (busy ? '暂停' : progressBytes.resume ? '继续下载' : '下载');
    window.dispatchEvent(new CustomEvent('airead:reader-status', {detail: {
      ready: state.ready, label, busy, error: state.error
    }}));
  }
  $('#desktop-reader-install').onclick = async () => {
    const state = status?.storyReader;
    if (!state || state.ready || actionPending || state.active) return;
    if (workingPhases.has(state.phase)) return action('/desktop/reader/cancel');
    if (!await ask('下载本机小说分析模型？',
        `完整下载约 ${bytes(state.total)}，存入所选模型目录下的 reading 文件夹。Qwen 官方权重优先使用魔搭，Hugging Face 备用。运行库来自 GitHub。可暂停续传，不会发送书稿。`,
        '开始下载')) return;
    await action('/desktop/reader/start', {confirmDownload: true});
  };
  function renderOptionalModels() {
    const list = $('#desktop-optional-model-list');
    if (!list) return;
    const rates = new Map(comparisonModels.map(m => [m.id, rateLabel(measure(m.id, desktopModelState(m.id)), bytes)]));
    const signature = JSON.stringify([status?.models, status?.optionalModels, actionPending, status?.busy, deviceInfo?.models, [...rates.values()]]);
    if (signature === modelListSignature) return;
    modelListSignature = signature;
    const shared = Object.values(status?.optionalModels || {}).find(m => m.runtime_check)?.runtime_check;
    $('#check-runtime').hidden = !shared;
    if (shared) {
      const check = verificationProgress({...shared, phase: 'verifying', local_check: true}, bytes);
      $('#check-runtime-status').textContent = `${check.text} · 文件 ${shared.file_index}/${shared.file_count} · ${shared.current_file}`;
      $('#check-runtime-progress').value = check.progress || 0;
    }
    const restore = list.contains(document.activeElement) ? document.activeElement.dataset.install : null;
    const fragment = document.createDocumentFragment();
    for (const model of comparisonModels) {
      const state = desktopModelState(model.id) || {};
      const phase = state.phase || (state.ready ? 'ready' : 'missing');
      const ready = state.ready === true;
      const working = workingPhases.has(phase);
      const check = verificationProgress(state, bytes);
      const row = document.createElement('article');
      row.className = 'desktop-optional-model';
      const copy = document.createElement('div'), title = document.createElement('strong'), detail = document.createElement('span');
      title.textContent = model.label;
      const {done, total, weights, resume} = downloadProgress(state);
      const amount = total > 0 ? ` · ${weights ? '运行库就绪 · 权重 ' : ''}${bytes(done)} / ${bytes(total)}` : '';
      detail.textContent = check ? [check.text, state.current_file].filter(Boolean).join(' · ')
        : `${modelPhaseLabel(phase)}${amount}${state.error ? ' · ' + state.error : ''}`;
      if (state.needs_runtime) detail.textContent = state.message;
      if (state.install_busy) detail.textContent += ' · 其他模型正在校验或安装';
      detail.className = 'desktop-subtle';
      if (rates.get(model.id)) detail.textContent += ' · ' + rates.get(model.id);
      copy.append(title, detail);
      const fit = deviceInfo?.models?.[model.id];
      if (fit) {
        const summary = document.createElement('span'), advice = document.createElement('span');
        summary.className = 'device-fit';
        summary.dataset.grade = fit.grade;
        summary.textContent = fit.note;
        advice.className = 'desktop-subtle device-advice';
        advice.textContent = [fit.use, '显存约 ' + fit.vramPlanGiB + ' GiB 或 CPU 内存约 ' + fit.ramPlanGiB + ' GiB', fit.reason].filter(Boolean).join(' · ');
        copy.append(summary, advice);
      }
      const progress = document.createElement('progress');
      progress.max = check ? 1 : Math.max(1, total);
      if (!check) progress.value = ready ? progress.max : Math.min(progress.max, Math.max(0, done));
      else if (check.progress != null) progress.value = check.progress;
      progress.setAttribute('aria-label', model.label + (check ? '校验进度' : '下载进度'));
      const controls = document.createElement('div');
      controls.className = 'desktop-optional-model-actions';
      const button = document.createElement('button');
      button.dataset.install = model.id;
      button.className = ready ? 'button' : 'button subtle';
      button.textContent = ready ? '已就绪' : check?.action || (working ? (phase === 'downloading' ? '暂停下载' : '暂停安装') :
        (resume ? '继续下载' : '下载模型'));
      button.disabled = ready || actionPending || !!status.busy || !!status.storage?.pendingRestart ||
        !!state.install_busy || (!!check?.local && !check.canPrioritize);
      if (check?.canPrioritize) button.title = '当前文件完成后，优先校验这个模型。不会下载文件。';
      if (state.needs_runtime && !working) button.textContent = '安装运行库';
      button.onclick = () => action(check?.canPrioritize ? '/desktop/models/prioritize' :
        working ? '/desktop/models/cancel' : '/desktop/models/start', model.id === 'qwen3' ? {} : {model: model.id});
      controls.append(button);
      row.append(copy, progress, controls);
      fragment.append(row);
    }
    list.replaceChildren(fragment);
    if (restore) list.querySelector('[data-install="' + CSS.escape(restore) + '"]')?.focus({preventScroll: true});
  }
  async function inspectDevice() {
    const id = ++probeRequest;
    try {
      const response = await fetch('/desktop/device-info', {credentials: 'same-origin', signal: AbortSignal.timeout(12000)});
      if (!response.ok) throw new Error();
      const info = await response.json();
      if (id !== probeRequest || !info?.models) return;
      deviceInfo = info;
      const size = mb => Number.isFinite(mb) ? (mb / 1024).toFixed(1) + ' GiB' : '未知';
      const gpu = info.gpu;
      $('#device-summary').textContent = gpu ? gpu.name + ' · ' + size(gpu.totalMiB) + ' 显存' : '未检测到可用的 CUDA 设备';
      $('#device-details').textContent = [
        info.cores && info.cores + ' 个逻辑核心', '内存 ' + size(info.ramMiB),
        Number.isFinite(info.freeRamMiB) && '可用内存 ' + size(info.freeRamMiB),
        Number.isFinite(gpu?.freeMiB) && '可用显存 ' + size(gpu.freeMiB),
        gpu?.cuda && '驱动支持 CUDA ' + gpu.cuda,
        gpu?.count > 1 && '使用 CUDA 0'
      ].filter(Boolean).join(' · ');
      $('#device-tip').textContent = info.tip;
      $('#desktop-reader-fit').textContent = info.reader ? '本机使用 ' + info.reader.threads + ' 个 CPU 线程。' + info.reader.note : '';
    } catch {
      if (id !== probeRequest) return;
      deviceInfo = null;
      $('#desktop-reader-fit').textContent = '';
      $('#device-summary').textContent = '暂时无法读取设备信息，可手动选择 CPU。';
      $('#device-details').textContent = '';
      $('#device-tip').textContent = '若使用显卡，请先核对驱动兼容性并试生成一小段。';
    }
    if (status) renderOptionalModels();
  }
  async function loadComparison(force = false) {
    const bookId = status?.active, selection = auditionSelection();
    if (!bookId || !loadedBookMatches(bookId) || needsLoad || comparisonLoading || !selection.lineIds.length) return;
    if (!force && comparisonAnchors) return;
    comparisonLoading = true;
    comparisonBook = bookId;
    comparisonError = '';
    const key = JSON.stringify([bookId, selection]);
    renderComparison();
    try {
      const query = new URLSearchParams({chapterId: selection.chapterId || '', lineIds: selection.lineIds.join(',')});
      const response = await fetch(`/desktop/comparison?${query}`, {credentials: 'same-origin', signal: AbortSignal.timeout(30000), headers: {'X-AIRead-Book': bookId}});
      const result = await response.json();
      if (!response.ok) throw new Error(typeof result.error === 'string' ? result.error : `载入失败（${response.status}）`);
      if (key === JSON.stringify([status?.active, auditionSelection()]) && loadedBookMatches(bookId)) comparisonAnchors = result;
    } catch (exc) {
      if (key === JSON.stringify([status?.active, auditionSelection()])) comparisonError = exc.message || '无法载入试听台词。';
    } finally {
      comparisonLoading = false;
      renderComparison();
    }
  }
  function renderComparison() {
    const bookId = status?.active, selection = auditionSelection();
    const key = JSON.stringify([bookId, selection]);
    if (key !== auditionKey) {
      auditionKey = key;
      comparisonAnchors = null;
      comparisonError = '';
    }
    const model = document.querySelector('#model-select')?.value;
    const label = comparisonModels.find(item => item.id === model)?.label || model || '模型未就绪';
    const run = status?.comparison;
    const matching = run?.bookId === bookId && (run.chapterId || '') === (selection.chapterId || '') && JSON.stringify(run.lineIds || []) === JSON.stringify(selection.lineIds);
    const running = run?.phase === 'running';
    $('#desktop-comparison-chapter').textContent = ` · ${label} · ${selection.lineIds.length ? '已选中 '+selection.lineIds.length+'句' : '先点击一条台词'}`;
    const blocked = actionPending || needsLoad || statusError || !loadedBookMatches(bookId) || status?.busy || comparisonLoading;
    $('#desktop-comparison-start').disabled = blocked || !selection.lineIds.length || desktopModelState(model)?.ready !== true;
    $('#desktop-comparison-reload').disabled = blocked || !selection.lineIds.length;
    $('#desktop-comparison-stop').hidden = !matching || !running;
    $('#desktop-comparison-stop').disabled = actionPending || run?.stopRequested;
    audition.hidden = !matching && !comparisonModels.some(item => desktopModelState(item.id)?.ready);
    $('#desktop-comparison-status').textContent = comparisonLoading ? '正在载入台词…' : matching ? run.message || (run.phase === 'done' ? '试听完成，可回听或更换模型再次试听。' : '') : '';
    $('#desktop-comparison-error').hidden = !comparisonError;
    $('#desktop-comparison-error').textContent = comparisonError;
    const runs = matching ? run.runs || [] : [];
    const linesKey = JSON.stringify(runs.map(r => [r.lineId,r.model,r.status,r.url,r.error]));
    if (comparisonLinesKey === linesKey) return;
    comparisonLinesKey = linesKey;
    const fragment = document.createDocumentFragment();
    for (const result of runs) {
      const row = document.createElement('div'); row.className = 'desktop-comparison-result';
      const name = comparisonModels.find(item => item.id === result.model)?.label || result.model;
      const text = document.createElement('span'); text.textContent = `${name} · ${{queued:'排队中',running:'生成中',done:'已完成',error:'失败',skipped:'已跳过'}[result.status] || result.status}`;
      row.append(text);
      if (result.status === 'done' && result.url) {
        const audio = document.createElement('audio'); audio.controls = true; audio.preload = 'none'; audio.src = result.url; audio.setAttribute('aria-label', `${name} 台词试听`); row.append(audio);
      } else if (result.error) {
        const detail = document.createElement('span'); detail.textContent = result.error; row.append(detail);
      }
      fragment.append(row);
    }
    $('#desktop-comparison-lines').replaceChildren(fragment);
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
  for (const dialog of [modelDialog, bookDialog, storage]) {
    dialog.querySelectorAll('[data-desktop-close]').forEach(button => button.onclick = () => close(dialog));
    dialog.addEventListener('cancel', event => {
      if (dialog === bookDialog && (actionPending || needsLoad)) event.preventDefault();
    });
  }
  $('#desktop-models-open').onclick = () => { show(modelDialog); inspectDevice(); };
  $('#desktop-batch-toggle').onclick = () => {
    if (!status?.active) return;
    expandedBatches.set(status.active, $('#desktop-batch').hidden);
    renderBookWorkspace(comparisonModels.some(model => desktopModelState(model.id)?.ready));
  };
  $('#desktop-books-open').onclick = () => show(bookDialog);
  $('#desktop-switch-book').onclick = () => show(bookDialog);

  const outputField = $('#desktop-path-output');
  const outputMessage = $('#desktop-output-feedback');
  function outputControls() {
    const modified = outputField.value.trim() !== (status?.storage?.outputDir || '');
    for (const button of [$('#desktop-output-export'), $('#desktop-output-show')]) {
      button.disabled = modified || actionPending || !status?.storage?.outputDir;
    }
    outputMessage.textContent = modified ? '保存新目录后即可使用。' : '';
  }
  outputField.oninput = outputControls;
  $('#desktop-output-show').onclick = () => action('/desktop/output/open', {}, 'storage');
  $('#desktop-output-open').onclick = () => action('/desktop/output/open', {}, 'workspace');
  $('#desktop-output-export').onclick = async () => {
    if (actionPending || !status || status.busy) return;
    actionPending = true;
    outputControls();
    error('', 'storage');
    outputMessage.textContent = '正在整理本书成品…';
    try {
      const {outputResult} = await request('/desktop/output/export', {bookId: status.active});
      outputMessage.textContent = '新增 ' + outputResult.saved + ' 章，已存在 ' + outputResult.unchanged + ' 章。';
    } catch (exc) {
      outputMessage.textContent = '';
      error(exc.message, 'storage');
    } finally {
      actionPending = false;
      const message = outputMessage.textContent;
      outputControls();
      outputMessage.textContent = message;
      render();
    }
  };
  $('#desktop-storage-open').onclick = () => {
    outputField.value = status?.storage?.outputDir || '';
    outputControls();
    const paths = status?.storage?.pendingPaths || status?.storage?.paths || {};
    for (const [id] of storageFields) $(`#desktop-path-${id}`).value = paths[id] || '';
    $('#desktop-storage-pending').textContent = status?.storage?.pendingRestart ? '已保存新目录，重启软件后生效。' : '';
    error(status?.storage?.error || '', 'storage');
    $('#desktop-storage-cancel').hidden = !status?.storage?.pendingRestart;
    show(storage);
  };
  for (const button of storage.querySelectorAll('[data-pick-path]')) button.onclick = async () => {
    if (actionPending || status?.busy) return;
    const field = $(`#desktop-path-${button.dataset.pickPath}`);
    button.disabled = true;
    try {
      const response = await fetch('/desktop/storage/pick', {method:'POST', credentials:'same-origin', headers:{'Content-Type':'application/json','X-AIRead-Book':getLoadedBookId?.() || ''}, body:JSON.stringify({current:field.value})});
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || '文件夹选择失败');
      if (result.path) field.value = result.path;
      if (field === outputField) outputControls();
    } catch (exc) { error(exc.message,'storage'); }
    finally { button.disabled = false; }
  };
  $('#desktop-storage-cancel').onclick = async () => {
    if (actionPending || status?.busy) return;
    actionPending = true; error('', 'storage'); render();
    try {
      await request('/desktop/storage', {paths:null});
      for (const [id] of storageFields) $(`#desktop-path-${id}`).value = status?.storage?.paths?.[id] || '';
      $('#desktop-storage-pending').textContent = '已取消，继续使用当前目录。';
      $('#desktop-storage-cancel').hidden = true;
    } catch (exc) {error(exc.message, 'storage');}
    finally {actionPending = false; render();}
  };
  $('#desktop-storage-save').onclick = async () => {
    if (actionPending || status?.busy) return;
    actionPending = true; error('', 'storage'); $('#desktop-storage-save').disabled = true;
    try {
      if (!await save()) throw new Error('请先保存当前编辑后再修改存储设置。');
      const paths = Object.fromEntries(storageFields.map(([id])=>[id,$(`#desktop-path-${id}`).value.trim()]));
      if (Object.values(paths).some(path=>!path)) throw new Error('请为每类数据选择目录。');
      const outputDir = outputField.value.trim();
      if (!outputDir && status?.storage?.outputDir) throw new Error('请选择成品输出目录。');
      const result = await request('/desktop/storage', {paths, ...(outputDir ? {outputDir} : {})});
      outputField.value = result.storage?.outputDir || outputDir;
      $('#desktop-storage-pending').textContent = result.storage?.pendingRestart
        ? '成品目录已生效。其余目录会在重新启动软件后迁移。' : '目录设置已生效。';
      $('#desktop-storage-cancel').hidden = !result.storage?.pendingRestart;
    } catch (exc) { error(exc.message, 'storage'); }
    finally { actionPending = false; $('#desktop-storage-save').disabled = false; outputControls(); render(); }
  };
  async function request(path, body, raw = false) {
    const ticket = ++requestSerial;
    const response = await fetch(path, {
      credentials: 'same-origin', signal: AbortSignal.timeout(path === '/desktop/output/export' ? 1800000 : raw ? 120000 : 30000),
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
    renderReader();
    $('#desktop-storage-open').disabled = actionPending || needsLoad || !!status.busy;
    for (const field of storage.querySelectorAll('input, button')) field.disabled = actionPending || !!status.busy;
    renderOptionalModels();
    desktopModelCopy();
    const anyReady = comparisonModels.some(model => desktopModelState(model.id)?.ready);
    const activity = comparisonModels.map(model => desktopModelState(model.id)?.phase);
    const phase = anyReady ? 'ready' : activity.includes('downloading') ? 'downloading' :
      activity.includes('extracting') ? 'extracting' : activity.includes('verifying') ? 'verifying' :
      activity.includes('checking') ? 'checking' : 'missing';
    if (document.activeElement !== $('#desktop-device')) $('#desktop-device').value = status.device || 'auto';
    $('#desktop-device').disabled = !!(actionPending || status.busy || status.storyActive);
    $('#desktop-last-device').textContent = [`最近实际设备：${status.lastDevice || '尚未生成或运行时尚未报告'}`, status.deviceNote].filter(Boolean).join(' · ');
    const dot = tools.querySelector('.desktop-model-dot');
    dot.dataset.phase = phase;
    $('#desktop-models-open').setAttribute('aria-label', `本地模型，${phaseLabels[phase] || modelPhaseLabel(phase)}`);
    $('#desktop-models-open').title = `本地模型 · ${phaseLabels[phase] || modelPhaseLabel(phase)}`;
    $('#desktop-workdir').textContent = status.workdir || '未设置工作目录';
    $('#desktop-output-open').title = '打开成品目录 ' + (status.storage?.outputDir || '');
    $('#desktop-output-open').disabled = actionPending || needsLoad;
    $('#desktop-books-busy').hidden = !status.busy;
    renderBookWorkspace(anyReady);
    $('#desktop-book-count').textContent = `${(status.books || []).length} 部`;
    const nextBooksKey = JSON.stringify([status.active, status.books, status.pendingBookDeletes]);
    if (nextBooksKey !== booksKey) {
      booksKey = nextBooksKey;
      $('#desktop-example-row').hidden = status.books?.some(book => book.example) || false;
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
        caption.textContent = `${book.id === status.active ? '当前作品 · ' : ''}${book.example ? '示例书 · ' : ''}${bookProgress}${book.shortId ? ' · ' + book.shortId : ''}`;
        info.append(title, caption);
        const open = document.createElement('button');
        open.className = 'button';
        open.dataset.bookId = book.id;
        open.textContent = book.id === status.active ? '返回工作台' : '打开作品';
        open.onclick = () => book.id === status.active ? bookDialog.close() : switchBook('/desktop/books/open', {id: book.id});
        const remove = document.createElement('button');
        remove.className = 'button desktop-delete-book';
        remove.dataset.deleteBookId = book.id;
        remove.textContent = '删除';
        remove.setAttribute('aria-label', `删除作品《${book.title || '未命名作品'}》`);
        remove.onclick = () => deleteBook(book);
        row.append(info, open, remove);
        list.append(row);
      }
      for (const book of status.pendingBookDeletes || []) {
        const row = document.createElement('li'), caption = document.createElement('span'), retry = document.createElement('button');
        caption.textContent = `《${book.title}》删除未完成`;
        retry.className = 'button desktop-delete-book'; retry.textContent = '重试删除'; retry.dataset.deleteBookId = book.id;
        retry.onclick = () => deleteBook(book); row.append(caption,retry); list.append(row);
      }
      if (!(status.books || []).length && !(status.pendingBookDeletes || []).length) {
        const empty = document.createElement('li');
        empty.textContent = '还没有作品，导入一本书开始创作。';
        list.append(empty);
      }
      $('#desktop-book-list').replaceChildren(list);
    }
    for (const button of host.querySelectorAll('[data-book-id], [data-delete-book-id], #desktop-book-import, #desktop-package-import, #desktop-example')) {
      button.disabled = actionPending || needsLoad || status.busy;
    }
    for (const button of bookDialog.querySelectorAll('[data-desktop-close]')) button.disabled = actionPending || needsLoad;
    $('#desktop-reload-book').hidden = !needsLoad;
    $('#desktop-reload-book').disabled = actionPending;
    renderComparison();
    castPanel?.update(status);
  }
  function renderBookWorkspace(anyReady) {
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
    const ready = rangeState.model === 'script' ? anyReady : desktopModelState(rangeState.model)?.ready === true;
    const savedSelection = !rangeState.dirty && sameRange(range, batch.chapterRange);
    const recasting = savedSelection && !rangeState.modelDirty && batch.recastRoleIds?.length > 0
      && ['running', 'stopping', 'stopped', 'paused', 'voiceReview'].includes(batch.phase);
    const ranged = !!range;
    const rangeCompleted = selected.filter(chapter => chapter.audioStatus === 'generated').length;
    const remaining = selected.filter(chapter => chapter.audioStatus !== 'generated' && chapter.hasSpeech !== false);
    // Actual retained audio is authoritative, including after a user deletes an
    // output. Older catalogues may only identify empty chapters in batch state.
    const rangeDone = ranged && rangeValid && selected.length > 0 && !batch.active && (!remaining.length || savedSelection && batch.phase === 'done'
      && remaining.every(chapter => chapter.hasSpeech === undefined) && remaining.length <= (Number(batch.skippedEmpty) || 0));
    const scopeDone = rangeValid && !recasting && (ranged ? rangeDone : done);
    const scopePhase = rangeState.dirty || rangeState.modelDirty || !rangeValid ? 'idle' : phase;
    $('#desktop-active-book').textContent = book.title || '自由剧本';
    const copies = (status.books || []).filter(item => item.title === book.title);
    const shortId = status.books?.find(item => item.id === status.active)?.shortId;
    $('#desktop-book-copy').hidden = copies.length < 2 || !shortId;
    $('#desktop-book-copy').textContent = copies.length > 1 && shortId ? `作品编号 ${shortId}` : '';
    $('#desktop-book-summary').textContent = draft ? '编辑当前剧本，或导入一本书开始制作。'
      : `已完成 ${completed} / ${total - silent} 章 · ${pending} 章待生成${silent ? ` · ${silent} 章无需配音` : ''}`;
    $('#desktop-switch-book').disabled = blocked || status.busy;
    const attention = !draft && (batch.active || batch.rangeRecoveryRequired && !rangeValid ||
      ['paused', 'voiceReview', 'failed'].includes(scopePhase));
    const notice = attention ? [status.active, scopePhase].join('|') : '';
    if (notice && notice !== lastBatchNotice) expandedBatches.set(status.active, true);
    lastBatchNotice = notice;
    const expanded = !draft && !!expandedBatches.get(status.active);
    $('#desktop-batch').hidden = !expanded;
    $('#desktop-batch-toggle').hidden = draft;
    $('#desktop-batch-toggle').setAttribute('aria-expanded', String(expanded));
    $('#desktop-batch-toggle').querySelector('span').textContent = expanded ? '收起配音范围'
      : batch.active ? '查看配音进度' : scopePhase === 'voiceReview' ? '待确认声线'
      : ['stopped', 'paused'].includes(scopePhase) ? '继续选章配音' : '选章配音';
    const phases = {running: '正在配音', stopping: '准备暂停', stopped: '已暂停', paused: '生成中断', voiceReview: '等待声线确认', done: '已完成'};
    $('#desktop-batch-phase').textContent = scopeDone ? '已完成' : phases[scopePhase] || '待开始';
    $('#desktop-batch-phase').dataset.phase = scopeDone ? 'done' : scopePhase || 'idle';
    const scope = ranged ? (rangeState.mode === 'single' ? '本章' : '所选范围') : '本书';
    $('#desktop-batch-heading').textContent = recasting ? '更新角色配音' : batch.active ? `${scope}正在连续配音` : scopeDone ? `${scope}配音已完成` : ranged ? '范围配音' : '整书配音';
    const nextSelected = remaining[0]?.name || '';
    const target = rangeState.dirty ? nextSelected : (recasting || batch.active || ['voiceReview', 'paused'].includes(phase))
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
    if (recasting) $('#desktop-batch-progress').value = Number(batch.progress) || 0;
    const skipped = savedSelection && ranged ? `本次已处理 ${Number(batch.processed) || 0} / ${Number(batch.total) || selected.length} 章，跳过 ${Number(batch.skippedGenerated) || 0} 章已有成品、${Number(batch.skippedEmpty) || 0} 章无台词。` : '';
    $('#desktop-batch-detail').textContent = (rangeState.dirty || rangeState.modelDirty ? '' : batch.error) || (batch.active && batch.jobLabel ? batch.jobLabel : scopeDone ? (ranged ? '到达结束章节后自动结束，不会继续生成范围外章节。' : silent ? `${silent} 章无需配音。` : '') : scopePhase === 'stopped' ? `已暂停，继续会保留${scope}范围和生成模型，并跳过已有成品。` : scopePhase === 'paused' ? `生成中断，重试仍只处理${scope}，已生成的章节会跳过。` : '已完成的章节会自动跳过，新角色可按需试听后确认。') + (skipped ? ` ${skipped}` : '');
    $('#desktop-batch-detail').classList.toggle('desktop-production-error', !rangeState.dirty && !rangeState.modelDirty && !!batch.error && batch.phase !== 'voiceReview');
    $('#desktop-batch-start').hidden = scopeDone || !!batch.active || scopePhase === 'voiceReview';
    $('#desktop-batch-start').textContent = ranged ? (scopePhase === 'paused' ? '重试所选范围' : rangeState.dirty ? '开始所选章节配音' : '继续所选章节配音') : scopePhase === 'paused' ? '重试并继续配音' : !rangeState.dirty && (completed || ['stopped', 'paused'].includes(scopePhase)) ? '继续本书配音' : '开始整书配音';
    if (recasting) {
      $('#desktop-batch-start').textContent = '继续更新角色配音';
      $('#desktop-batch-detail').textContent = batch.error || `已更新 ${Number(batch.completed) || 0} / ${Number(batch.total) || 0} 章，沿用上次选定的角色。`;
    }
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
  async function deleteBook(book) {
    if (actionPending || needsLoad || status?.busy) return;
    const title = book.title || '未命名作品';
    if (!await ask(`删除《${title}》？`, '将永久删除本机这部作品的台本、人物参考音、试听与生成音频。导入时使用的外部原始文件仍可重新导入。', '删除这部作品')) return;
    actionPending = true; error('', 'books'); render();
    try {
      await request('/desktop/books/delete', {bookId: book.id, confirmTitle: title});
      booksKey = '';
      if (getLoadedBookId() === book.id) { needsLoad = true; await reloadBook(); }
      $('#desktop-books-message').textContent = `已删除《${title}》。`;
    } catch (exc) { error(exc.message, 'books'); }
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
      announce(path === '/desktop/books/example' ? '示例书已打开。点「分析本章」，再选「本机初分」查看说话人和语气。'
        : body.name?.toLowerCase().endsWith('.airead')
        ? '台本已导入为独立副本，已打开第一章。原作品已保留。'
        : '作品已打开，可继续编辑。');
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
  $('#desktop-model-refresh').onclick = () => { refresh(); inspectDevice(); };
  $('#desktop-device').onchange = async () => {
    await action('/desktop/device', {device: $('#desktop-device').value});
    inspectDevice();
  };
  $('#desktop-comparison-reload').onclick = async () => {
    comparisonError = '';
    await refresh();
    await loadComparison(true);
  };
  $('#desktop-comparison-start').onclick = async () => {
    const bookId = status?.active;
    if (actionPending || status?.busy || statusError || !bookId) return;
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
      if (comparisonAnchors?.reason || !lines.length || lines.some(line => !line.id || !line.text || !line.roleId || line.ready !== true || line.error || line.qualityError))
        throw new Error(comparisonAnchors?.reason || '选中台词缺少可用声线，请先确认人物声线。');
      const selected = document.querySelector('#model-select')?.value;
      const models = desktopModelState(selected)?.ready ? [selected] : [];
      if (!models.length) throw new Error('请至少选择一个已就绪模型。');
      assertBook(bookId);
      const selection = auditionSelection();
      if (!selection.lineIds.length) throw new Error('请先点击要试听的台词。');
      await request('/desktop/comparison/start', {bookId, models, ...selection});
      assertBook(bookId);
    } catch (exc) {
      comparisonError = exc.message || '试听未能开始。';
    } finally { actionPending = false; render(); }
  };
  $('#desktop-comparison-stop').onclick = () => action('/desktop/comparison/stop', {bookId: status?.active}, 'workspace');
  $('#desktop-open-folder').onclick = () => action('/desktop/open-folder', {}, 'books');
  $('#desktop-book-import').onclick = () => $('#desktop-book-file').click();
  $('#desktop-package-import').onclick = () => $('#desktop-package-file').click();
  $('#desktop-example').onclick = () => switchBook('/desktop/books/example', {bookId: status?.active});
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
      if (!resume && selection.draft.modelDirty) body.generationModel = selection.draft.model;
      if (!await save()) throw new Error('当前编辑尚未保存，请处理保存提示后再开始配音。');
      assertBook(bookId);
      await request('/desktop/batch/start', body);
      assertBook(bookId);
      selection.draft.dirty = false;
      selection.draft.modelDirty = false;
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
      const completeLabel = status.batch.recastRoleIds?.length ? '继续更新角色配音'
        : batchRange() ? '继续所选章节配音' : '继续本书配音';
      await openVoiceReview({completeLabel, onComplete: () => startBatch(bookId, true)});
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
  const {mountCast} = await import('/desktop/cast.js');
  const {mountScriptExport} = await import('/desktop/script-export.js');
  mountScriptExport({save, context: scriptContext, svg});
  castPanel = mountCast({save,ask,getSelectedSample:auditionSelection,getBookId:()=>status?.active,getModel:()=>document.querySelector('#model-select')?.value,getModels:localModels,
    getRange:scope=>scope==='all'?null:scope==='chapter'?(activeChapterId()?{startChapterId:activeChapterId(),endChapterId:activeChapterId()}:undefined):rangeSelection().valid?rangeSelection().range:undefined,
    busy:()=>actionPending||needsLoad||statusError||status?.busy,refresh});
  const poll = async () => {
    await refresh();
    const downloading = workingPhases.has(status?.storyReader?.phase) ||
      comparisonModels.some(model => workingPhases.has(desktopModelState(model.id)?.phase));
    pollTimer = setTimeout(poll, downloading || status?.busy || status?.comparison?.phase === 'running' ? 1000 : 5000);
  };
  window.addEventListener('airead:catalog-changed', render);
  window.addEventListener('airead:line-selected', renderComparison);
  window.addEventListener('pagehide', () => { clearTimeout(pollTimer); clearTimeout(announcementTimer); modelCopyObserver.disconnect(); }, {once: true});
  await poll();
}

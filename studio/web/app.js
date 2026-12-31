import {installVoiceTrials} from './assets/voice-trial.js';
import {chapterTimeline, playingLine} from './assets/chapter-listen.js';
import {
  parseScriptText
} from './assets/script-parser.js';
import {deliveryPresets, emotionFields, setEmotion, feelingName, performanceGuide} from './assets/acting.js';
import {mountStory} from './assets/story.js';
import {lineHistory, splitLine, joinLines, pageForLines, pageLimit} from './assets/line-edits.js';
import {installDisplay} from './assets/display.js';
import {installProof} from './assets/proof.js';
import {roleForm, connectAliases, filterRoles} from './assets/roles.js';

const $ = (s, root = document) => root.querySelector(s);
const $$ = (s, root = document) => [...root.querySelectorAll(s)];
const icons = {
  focus: 'M3 9V4a1 1 0 0 1 1-1h5 M15 3h5a1 1 0 0 1 1 1v5 M21 15v5a1 1 0 0 1-1 1h-5 M9 21H4a1 1 0 0 1-1-1v-5 M8 10h8 M8 14h5',
  restore: 'M9 3v6H3 m12-6v6h6 M3 15h6v6 M21 15h-6v6',
  story: 'M5 4h14v16H5z M8 8h8 M8 12h3 M8 16h3 M15 11v6 M12 14h6',
  screen: 'M3 4h18v13H3z M8 21h8 M12 17v4',
  sun: 'M12 7a5 5 0 1 0 0 10 5 5 0 0 0 0-10 M12 2v2 M12 20v2 M2 12h2 M20 12h2 M5 5l1.5 1.5 M17.5 17.5 19 19 M19 5l-1.5 1.5 M5 19l1.5-1.5',
  moon: 'M20.8 13A9 9 0 0 1 11 3.2 9 9 0 1 0 20.8 13z',
  lock: 'M5 10h14v11H5z M8 10V7a4 4 0 0 1 8 0v3 M12 14v3',
  unlock: 'M5 10h14v11H5z M8 10V7a4 4 0 0 1 8 0 M12 14v3',
  undo: 'M4 9h9a6 6 0 0 1 0 12H9 M9 4 4 9l5 5',
  redo: 'M20 9h-9a6 6 0 0 0 0 12h4 M15 4l5 5-5 5',
  merge: 'M5 4v3c0 3 7 3 7 7v6 M19 4v3c0 3-7 3-7 7 M8 16l4 4 4-4',
  text: 'M4 6V4h16v2 M12 4v16 M8 20h8',
  split: 'M9 9 20 20 M9 15 20 4 M9 6a3 3 0 1 0 0 .1 M9 18a3 3 0 1 0 0 .1',
  stop: 'M5 5h14v14H5z',
  sliders: 'M4 6h16 M4 12h16 M4 18h16 M8 4v4 M16 10v4 M10 16v4',
  more: 'M5 11v2 M12 11v2 M19 11v2',
  script: 'M5 3h10l4 4v14H5z M14 3v5h5 M8 12h8 M8 16h6',
  users: 'M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2 M9 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8 M17 4a4 4 0 0 1 0 8 M22 21v-2a4 4 0 0 0-3-3.87',
  history: 'M3 11a9 9 0 1 1 2 7 M3 4v7h7 M12 7v5l3 2',
  upload: 'M12 16V3 M7 8l5-5 5 5 M4 15v6h16v-6',
  check: 'M5 12l4 4L19 6',
  refresh: 'M20 8a8 8 0 0 0-14-3L3 8 M3 3v5h5 M4 16a8 8 0 0 0 14 3l3-3 M21 21v-5h-5',
  close: 'M6 6l12 12 M6 18L18 6',
  book: 'M12 5C8 2 4 3 2 4v16c3-2 7-2 10 0 3-2 7-2 10 0V4c-2-1-6-2-10 1z M12 5v15',
  play: 'M8 4l12 8-12 8z',
  pause: 'M7 4h3v16H7z M14 4h3v16h-3z',
  download: 'M12 3v12 M7 10l5 5 5-5 M4 16v5h16v-5',
  plus: 'M12 5v14 M5 12h14',
  search: 'M21 21l-5-5 M10 17a7 7 0 1 0 0-14 7 7 0 0 0 0 14',
  info: 'M12 8h.01 M12 11v6 M12 22a10 10 0 1 0 0-20 10 10 0 0 0 0 20',
  wave: 'M3 10v4 M7 6v12 M12 2v20 M17 7v10 M21 10v4',
  chevron: 'M6 9l6 6 6-6',
  previous: 'M15 6l-6 6 6 6',
  next: 'M9 6l6 6-6 6',
  trash: 'M3 6h18 M9 6V3h6v3 M5 6l1 15h12l1-15 M10 10v7 M14 10v7',
  direction: 'M4 7h16 M4 12h10 M4 17h6',
  headphones: 'M3 14v-3a9 9 0 0 1 18 0v3 M3 13h4v8H3z M17 13h4v8h-4z',
  clock: 'M12 8v5l3 2 M12 22a10 10 0 1 0 0-20 10 10 0 0 0 0 20'
};
const icon = name => `<svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><path d="${icons[name] || icons.info}"/></svg>`;
const escapeHTML = value => String(value ?? '').replace(/[&<>"']/g, c => ({
  '&': '&amp;',
  '<': '&lt;',
  '>': '&gt;',
  '"': '&quot;',
  "'": '&#39;'
} [c]));
const uid = prefix => `${prefix}-${crypto.randomUUID ? crypto.randomUUID() : Date.now().toString(36)+Math.random().toString(36).slice(2)}`;
const palette = ['#8570ae', '#597d8c', '#b18a64', '#788b72', '#ad7290', '#687ead'];
let state = {
  rev: 0,
  title: '未命名作品',
  chapter: '当前章节',
  model: 'q4',
  roles: [],
  lines: [],
  preview: null,
  models: [],
  jobs: []
};
let loaded = false,
  connected = false,
  dirty = false,
  editVersion = 0,
  saving = null,
  operation = false,
  selectedRole = '',
  currentView = 'script';
let library = null,
  catalogStatus = 'all',
  dialogueRole = '',
  libraryRequest = 0,
  audioRequest = 0,
  serverRevision = null,
  chapterOptionsMarkup = '',
  libraryStatsMarkup = '',
  catalogMarkup = '',
  switchingChapter = false,
  stateEpoch = 0;
let jobs = [],
  selectedLine = '',
  noticeAction = null,
  previewSource = '',
  activeAudioKind = '',
  activeAudioClip = null,
  chapterCues = new Map(),
  cueRequests = new Map(),
  lineAudio = new Map(),
  jobTargets = new Map(),
  pollTimer, toastTimer, importData = null,
  importLoading = false;
let voiceReviewScope = null,
  voiceReviewMarkup = '',
  voiceReviewBusy = false,
  pendingVoiceGeneration = null;
const audio = $('#audio-player');
let story = null;
let reviewSave = null;
let proof = null;
let linePage = 0, matchingLines = [];
const history = lineHistory({notify: ({canUndo, canRedo}) => {
  $('#script-undo').disabled = !canUndo;
  $('#script-redo').disabled = !canRedo;
}});

function hydrateIcons(root = document) {
  $$('[data-icon]', root).forEach(el => {
    el.innerHTML = icon(el.dataset.icon);
  });
}
hydrateIcons();

function toast(message) {
  $('#toast').textContent = message;
  $('#toast').hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $('#toast').hidden = true, 4200);
}

function notice(message, actionLabel = '', action = null, error = false) {
  $('#notice-text').textContent = message;
  $('#notice').hidden = false;
  $('#notice').classList.toggle('error', error);
  $('#notice-action').hidden = !actionLabel;
  $('#notice-action').textContent = actionLabel;
  noticeAction = action;
}
$('#notice-close').onclick = () => $('#notice').hidden = true;
$('#notice-action').onclick = () => noticeAction?.();
async function ask(title, message, yes = '确认') {
  const dialog = $('#confirm-dialog');
  $('#confirm-title').textContent = title;
  $('#confirm-message').textContent = message;
  $('#confirm-yes').textContent = yes;
  return new Promise(resolve => {
    const finish = result => {
      dialog.close();
      resolve(result);
    };
    $('#confirm-yes').onclick = () => finish(true);
    $('#confirm-no').onclick = () => finish(false);
    dialog.oncancel = event => {
      event.preventDefault();
      finish(false);
    };
    dialog.showModal();
  });
}
function getLoadedBookId() {
  return loaded ? (state.libraryId || 'draft') : null;
}

async function api(path, options = {}) {
  const {bookId = getLoadedBookId(), ...requestOptions} = options;
  const response = await fetch(path, {
    credentials: 'same-origin',
    signal: AbortSignal.timeout(30000),
    ...requestOptions,
    headers: {
      ...(document.documentElement.hasAttribute('data-desktop') && bookId ? {'X-AIRead-Book': bookId} : {}),
      ...(options.body && typeof options.body === 'string' ? {
        'Content-Type': 'application/json'
      } : {}),
      ...options.headers
    }
  });
  let data;
  try {
    data = await response.json();
  } catch {
    throw new Error(`服务返回了无法识别的响应（${response.status}）`);
  }
  if (!response.ok) {
    const error = new Error(data.error?.message || (typeof data.error === 'string' ? data.error : data.message) || `请求失败（${response.status}）`);
    error.status = response.status;
    error.voiceReview = data.voiceReview || data.error?.voiceReview;
    throw error;
  }
  return data;
}

function connection(ok) {
  connected = ok;
  $('#connection-dot').className = `connection-dot ${ok?'online':'offline'}`;
  $('#connection-label').textContent = ok ? '工作室已连接' : '服务尚未连接';
  updateStatus();
}

function updateSaveStatus() {
  const pending = !!reviewSave?.pending;
  const failed = !!reviewSave?.error;
  const label = switchingChapter ? '正在打开章节…' : failed ? '核对草稿未保存'
    : pending ? '正在保存草稿…' : saving ? '正在保存…' : dirty ? '有未保存修改'
    : !loaded ? '尚未连接' : currentView === 'story' && reviewSave?.count ? '草稿已存，尚未采用' : '已保存';
  const info = $('#save-status'), button = $('#save-button');
  if (info.textContent !== label) info.textContent = label;
  info.classList.toggle('dirty', dirty || pending);
  button.disabled = !(dirty || pending) || !!saving || !connected || switchingChapter;
  const action = failed ? '重试保存' : saving ? '保存中' : pending ? '保存草稿' : '保存';
  if (button.getAttribute('aria-label') !== action) {
    button.setAttribute('aria-label', action);
    button.title = action;
    button.dataset.shortLabel = failed ? '重试' : '保存';
    button.innerHTML = icon(saving || failed ? 'refresh' : 'check') + '<span>' + action + '</span>';
  }
}

function updateStatus() {
  updateSaveStatus();
  $('#import-open').disabled = switchingChapter;
  $('#workspace').inert = switchingChapter;
  $('#generate-chapter').disabled = !connected || operation || switchingChapter || !state.lines.length;
  updateChapterControls();
}

function draftPayload() {
  return {
    rev: state.rev,
    ...(state.chapterId ? {chapterId: state.chapterId} : {}),
    ...(!state.chapterId && /^[a-f0-9]{64}$/.test(state.draftSourceId || '') ? {draftSourceId: state.draftSourceId} : {}),
    title: state.title,
    chapter: state.chapter,
    model: state.model,
    roles: state.roles,
    lines: state.lines
  };
}

function persistDraft() {
  try {
    localStorage.setItem(draftStorageKey(), JSON.stringify({
      ...draftPayload(),
      savedAt: Date.now()
    }));
  } catch {
    /* The visible dirty indicator remains authoritative when storage is unavailable. */
  }
}

function change() {
  followPlayback(false);
  proof?.stop();
  window.dispatchEvent(new Event('airead:script-changed'));
  dirty = true;
  editVersion++;
  persistDraft();
  updateStatus();
  updateCounts();
  renderRoleReviewStatus();
  renderPreview();
}

function removeDraft() {
  try {
    localStorage.removeItem(draftStorageKey());
  } catch {}
}
function draftStorageKey() {
  return state.chapterId ? `shengjian-draft:${state.libraryId || library?.id || 'library'}:${state.chapterId}` : 'shengjian-draft';
}

async function restoreDraft() {
  let draft;
  try { draft = JSON.parse(localStorage.getItem(draftStorageKey())); } catch {}
  if (!draft?.lines || !draft?.roles || (draft.chapterId || null) !== (state.chapterId || null)) return;
  const content = value => JSON.stringify({title: value.title, chapter: value.chapter, model: value.model, roles: value.roles, lines: value.lines, draftSourceId: value.draftSourceId});
  if (content(draft) === content(state)) { removeDraft(); return; }
  if (await ask('恢复未保存的编辑？', `找到本章 ${new Date(draft.savedAt).toLocaleString('zh-CN')} 的本机未保存内容。${draft.rev !== state.rev ? '服务器版本已变化；恢复后需核对内容再保存。' : '恢复后可继续编辑并保存。'}`, '恢复编辑')) {
    const serverRev = state.rev;
    const source = /^[a-f0-9]{64}$/.test(draft.draftSourceId || '') ? draft.draftSourceId : state.draftSourceId;
    state = {...state, ...draft, draftSourceId: source, rev: serverRev};
    selectedRole = state.roles[0]?.id || '';
    change();
    renderAll();
  } else removeDraft();
}

function resetChapterPlayback() {
  resetLineEditor();
  followPlayback(false);
  audio.pause();
  audio.removeAttribute('src');
  audio.load();
  previewSource = '';
  activeAudioKind = '';
  activeAudioClip = null;
  selectedLine = '';
  dialogueRole = '';
  $('#script-search').value = '';
}

async function loadState(force = false, expectedBookId = null) {
  if (switchingChapter) return false;
  const replacingDraft = dirty;
  if (replacingDraft && !force && !await ask('载入服务器版本？', '当前未保存的编辑会被服务器版本替换。建议先复制需要保留的文字。', '载入并替换')) return;
  const requestedVersion = editVersion;
  const requestedEpoch = stateEpoch;
  try {
    const next = await api('/api/state', {bookId: expectedBookId});
    if (requestedEpoch !== stateEpoch || switchingChapter) return false;
    if (expectedBookId && (next.libraryId || 'draft') !== expectedBookId) return false;
    if (requestedVersion !== editVersion) {
      connection(true);
      notice('连接期间产生了新编辑，当前内容已保留。请再次载入服务器版本，或继续保存当前编辑。');
      return;
    }
    if (state.chapterId !== next.chapterId || state.libraryId !== next.libraryId) {
      resetChapterPlayback();
    }
    if (state.libraryId !== next.libraryId) {
      $('#cast-query').value = '';
      $('#cast-filter').value = 'all';
      library = null;
      catalogStatus = 'all';
      chapterOptionsMarkup = libraryStatsMarkup = catalogMarkup = '';
      $('#chapter-search').value = '';
      jobTargets.clear();
      chapterCues.clear();
      cueRequests.clear();
    }
    resetLineEditor();
    state = next;
    serverRevision = next.rev;
    stateEpoch++;
    state.roles ||= [];
    state.lines ||= [];
    state.models ||= [];
    jobs = next.jobs || [];
    loaded = true;
    dirty = false;
    connection(true);
    selectedRole = state.roles[0]?.id || '';
    $('#notice').hidden = true;
    renderAll();
    loadChapterCues();
    await loadLibrary();
    if (!force && !replacingDraft && requestedVersion === editVersion) {
      await restoreDraft();
    } else if (!dirty) removeDraft();
    story?.enter();
    schedulePoll();
    return true;
  } catch (error) {
    connection(false);
    notice(`无法连接工作室：${error.message}。${loaded?'当前编辑内容仍保留。':'可以重试连接，或先导入文本整理剧本。'}`, '重新连接', () => loadState(), true);
    if (!loaded) renderAll();
    return false;
  }
}
async function save() {
  if (story?.unsaved() && !await story.flush()) {
    notice('核对草稿尚未保存，请重试或载入最新草稿。', '返回核对', () => setView('story'), true);
    return false;
  }
  if (saving) return saving;
  if (!dirty) return true;
  if (!connected) {
    notice('工作室尚未连接，编辑保存在当前浏览器。连接后再保存。', '重新连接', () => loadState());
    return false;
  }
  const epoch = stateEpoch;
  const version = editVersion,
    payload = structuredClone(draftPayload());
  // Responses started before this write cannot describe the saved manuscript.
  libraryRequest++;
  audioRequest++;
  saving = (async () => {
    try {
      const next = await api('/api/state', {
        method: 'PUT',
        body: JSON.stringify(payload)
      });
      if (epoch !== stateEpoch || ('libraryId' in next && next.libraryId !== state.libraryId)) return false;
      state.rev = next.rev;
      serverRevision = next.rev;
      if ('preview' in next) state.preview = next.preview;
      state.models = next.models || state.models;
      if ('voiceReview' in next) state.voiceReview = next.voiceReview;
      if ('roleSamples' in next) state.roleSamples = next.roleSamples;
      if (editVersion === version) {
        dirty = false;
        removeDraft();
      } else persistDraft();
      connection(true);
      renderVoiceReview();
      renderRoleReviewStatus();
      renderPreview();
      updateLineAudio();
      loadChapterCues();
      await loadLibrary();
      return !dirty;
    } catch (error) {
      if (error.status === 409) {
        notice('保存冲突：工作室已有新版本。当前编辑已保留，请载入服务器版本后重新核对。', '载入服务器版本', () => loadState(), true);
      } else notice(`保存失败：${error.message}。当前编辑仍保留。`, '重试保存', () => save(), true);
      return false;
    } finally {
      saving = null;
      updateStatus();
    }
  })();
  updateStatus();
  return saving;
}
$('#save-button').onclick = () => save();
$('#reconnect').onclick = () => loadState();
window.addEventListener('beforeunload', event => {
  if (story?.unsaved()) {
    story.flush();
    event.preventDefault();
    event.returnValue = '';
  }
  if (dirty) {
    persistDraft();
    event.preventDefault();
    event.returnValue = '';
  }
});
document.addEventListener('keydown', event => {
  if ((event.ctrlKey || event.metaKey) && event.key === 's') {
    event.preventDefault();
    save();
  }
});

function chapterRoleCounts() {
  const counts = new Map();
  for (const line of state.lines) {
    counts.set(line.role, (counts.get(line.role) || 0) + 1);
  }
  return counts;
}

function updateCounts() {
  const chapterRoles = chapterRoleCounts().size;
  $('#nav-line-count').textContent = state.lines.length;
  $('#nav-role-count').textContent = state.roles.length;
  $('#nav-job-count').textContent = jobs.length;
  $('#script-count').textContent = `${state.lines.length} 句`;
  $('#role-count').textContent = chapterRoles;
  $('#character-count').textContent = `${state.lines.reduce((sum,line)=>sum+line.text.replace(/\s/g,'').length,0).toLocaleString('zh-CN')} 字`;
  const assignedDirections = state.lines.filter(line => line.direction?.trim() ||
    (line.emotion && line.emotion !== 'auto') || (line.delivery && line.delivery !== 'auto')).length;
  const currentRole = chapterRoles === 1 && state.roles.find(role => role.id === state.lines[0].role);
  const unassigned = !assignedDirections && (currentRole?.name === '旁白' || currentRole?.id === 'narrator') &&
    state.lines.some(line => /[“「『"]/.test(line.text));
  $('#script-summary').textContent = unassigned ? '目前仅旁白 · 可先识别人物对白'
    : `本章 ${chapterRoles} 位角色 · ${assignedDirections}/${state.lines.length} 句已设演绎`;
  $('#generate-summary').textContent = `${state.lines.length} 句 · ${chapterRoles} 位角色`;
  const pendingVoices = state.voiceReview?.pendingCount;
  if (!dirty && pendingVoices > 0) $('#generate-summary').textContent += ` · ${pendingVoices} 位声线待确认`;
  $('#review-chapter-voices').hidden = !state.voiceReview;
  if (dialogueRole || $('#script-search').value.trim()) {
    const roleName = state.roles.find(role => role.id === dialogueRole)?.name;
    $('#script-summary').textContent = `${roleName ? `「${roleName}」· ` : ''}显示 ${matchingLines.length} 句 / 全章 ${state.lines.length} 句`;
  }
  $('#clear-script-filters').hidden = !dialogueRole && !$('#script-search').value;
}

function renderAll() {
  $('#sidebar-title').textContent = state.title;
  $('#sidebar-chapter').textContent = state.chapter;
  $('#delivery-note').hidden = !document.documentElement.hasAttribute('data-desktop');
  $('#breadcrumb-book').textContent = state.title;
  renderLines();
  renderRoles();
  renderRoleCards();
  renderModels();
  renderPreview();
  renderJobs();
  updateCounts();
  updateStatus();
  renderLibrary();
  renderVoiceReview();
}

async function loadLibrary() {
  const epoch = stateEpoch;
  const request = ++libraryRequest;
  try {
    const desktop = document.documentElement.hasAttribute('data-desktop');
    const result = await api(desktop ? '/api/library?summary=1' : '/api/library');
    if (epoch !== stateEpoch || request !== libraryRequest) return;
    if (result?.id && state.libraryId && result.id !== state.libraryId) return;
    const next = result?.chapters?.length ? result : null;
    if (JSON.stringify(next) === JSON.stringify(library)) return;
    library = next;
  } catch (error) {
    // Older studios remain fully usable with their single chapter.
    if (epoch !== stateEpoch || request !== libraryRequest) return;
    if (error.status === 404) library = null;
    if (error.status !== 404) toast(`目录暂时无法读取：${error.message}。当前章节仍可编辑。`);
  }
  renderLibrary();
  window.dispatchEvent(new Event('airead:catalog-changed'));
}

function activeChapterId() {
  return state.chapterId || library?.activeChapterId || '';
}

function updateChapterControls() {
  if (!library) return;
  const index = library.chapters.findIndex(chapter => chapter.id === activeChapterId());
  const unavailable = switchingChapter || operation || !connected;
  $('#chapter-previous').disabled = unavailable || index <= 0;
  $('#chapter-next').disabled = unavailable || index < 0 || index >= library.chapters.length - 1;
  $('#chapter-select').disabled = unavailable;
  $('#catalog-open').disabled = unavailable;
  $('#chapter-navigation-status').textContent = switchingChapter ? '正在保存并打开章节…' : '切换前自动保存当前编辑';
}

function renderLibrary() {
  $('#chapter-navigation').hidden = !library;
  if (!library) return;
  const active = activeChapterId();
  const index = library.chapters.findIndex(chapter => chapter.id === active);
  $('#library-title').textContent = library.title;
  $('#chapter-position').textContent = index < 0 ? `共 ${library.chapters.length} 章` : `${index + 1} / ${library.chapters.length}`;
  const options = (index < 0 ? '<option value="">当前编辑章节</option>' : '') + library.chapters.map(chapter => `<option value="${escapeHTML(chapter.id)}" ${chapter.id === active ? 'selected' : ''}>${escapeHTML(chapter.name)}</option>`).join('');
  if (options !== chapterOptionsMarkup) {
    $('#chapter-select').innerHTML = options;
    chapterOptionsMarkup = options;
  }
  const selectedChapter = index < 0 ? '' : active;
  if ($('#chapter-select').value !== selectedChapter) $('#chapter-select').value = selectedChapter;
  const generated = library.chapters.filter(chapter => chapterAudioStatus(chapter) === 'generated').length;
  const counts = {all: library.chapters.length, generated, ungenerated: library.chapters.length - generated};
  const stats = Object.entries({all: '全部章节', generated: '已生成配音', ungenerated: '尚未生成'}).map(([status, label]) => `<button class="library-stat ${status}" data-open-status="${status}"><span>${label}</span><strong>${counts[status]}<small>章</small></strong>${icon(status === 'generated' ? 'headphones' : status === 'ungenerated' ? 'clock' : 'book')}</button>`).join('');
  if (stats !== libraryStatsMarkup) {
    const focusedStatus = document.activeElement?.dataset.openStatus;
    $('#library-progress').innerHTML = stats;
    libraryStatsMarkup = stats;
    if (focusedStatus) $(`[data-open-status="${CSS.escape(focusedStatus)}"]`)?.focus({preventScroll: true});
  }
  if ($('#catalog-dialog').open) renderCatalog();
  updateChapterControls();
}

function chapterAudioStatus(chapter) {
  return chapter.audioStatus || (chapter.preview?.url ? 'generated' : 'ungenerated');
}

function renderCatalog() {
  if (!library) return;
  const query = $('#chapter-search').value.trim().toLowerCase();
  const numberQuery = /^\d+$/.test(query) ? Number(query) : null;
  const chapterNumber = chapter => {
    if ('chapterNumber' in chapter) return chapter.chapterNumber;
    const suffix = chapter.id.match(/[-_](\d+)$/);
    return suffix ? Number(suffix[1]) : null;
  };
  const hasChapterNumber = numberQuery !== null && library.chapters.some(chapter => chapterNumber(chapter) === numberQuery);
  const chapters = library.chapters.map((chapter, index) => ({chapter, index})).filter(({chapter, index}) => {
    const matchesQuery = numberQuery === null ? chapter.name.toLowerCase().includes(query) : hasChapterNumber ? chapterNumber(chapter) === numberQuery : index + 1 === numberQuery;
    return (catalogStatus === 'all' || chapterAudioStatus(chapter) === catalogStatus) && matchesQuery;
  });
  $('#catalog-title').textContent = library.title;
  $('#catalog-count').textContent = `显示 ${chapters.length} 章 · 全书 ${library.chapters.length} 章`;
  $$('[data-audio-status]').forEach(button => button.setAttribute('aria-pressed', button.dataset.audioStatus === catalogStatus));
  const markup = chapters.length ? chapters.map(({chapter, index}) => `<button class="catalog-chapter ${chapter.id === activeChapterId() ? 'active' : ''}" data-chapter-id="${escapeHTML(chapter.id)}" ${chapter.id === activeChapterId() ? 'aria-current="true"' : ''}><span class="catalog-number">${String(chapterNumber(chapter) ?? index + 1).padStart(2, '0')}</span><span class="catalog-chapter-name">${escapeHTML(chapter.name)}<small>${chapter.id === activeChapterId() ? '当前章节 · ' : ''}${chapter.lineCount != null ? `${Number(chapter.lineCount)} 句剧本` : chapter.charCount != null ? `${Number(chapter.charCount).toLocaleString('zh-CN')} 字` : '打开后编辑逐句演绎'}</small></span><span class="catalog-chapter-state ${chapterAudioStatus(chapter)}">${chapterAudioStatus(chapter) === 'generated' ? (chapter.preview?.stale === true ? '有历史音频' : chapter.preview?.stale === null ? '版本待核对' : '已生成') : '未生成'} ${icon('next')}</span></button>`).join('') : '<div class="empty-state">没有符合条件的章节。可切换配音状态或修改搜索内容。</div>';
  if (markup !== catalogMarkup) {
    const list = $('#catalog-list');
    const focusedChapter = document.activeElement?.closest('[data-chapter-id]')?.dataset.chapterId;
    const scroll = list.scrollTop;
    list.innerHTML = markup;
    catalogMarkup = markup;
    if (focusedChapter) {
      const target = $(`[data-chapter-id="${CSS.escape(focusedChapter)}"]`, list) || $('[data-chapter-id]', list) || $('#chapter-search');
      target.focus({preventScroll: true});
    }
    list.scrollTop = scroll;
  }
}

async function openChapter(chapterId) {
  if (!chapterId || !library || chapterId === activeChapterId()) return;
  if (operation || switchingChapter) return;
  if (!library.chapters.some(chapter => chapter.id === chapterId)) return;
  switchingChapter = true;
  $('#catalog-dialog').close();
  updateStatus();
  try {
    // Freeze editing through save + open: the revision must describe exactly the draft being left.
    if (!await save()) return;
    const next = await api('/api/library/open', {method: 'POST', body: JSON.stringify({chapterId, rev: state.rev})});
    stateEpoch++;
    resetChapterPlayback();
    state = next;
    serverRevision = next.rev;
    state.roles ||= [];
    state.lines ||= [];
    state.models ||= [];
    jobs = next.jobs || [];
    library.activeChapterId = chapterId;
    selectedRole = state.roles[0]?.id || '';
    dirty = false;
    loaded = true;
    $('#notice').hidden = true;
    renderAll();
    loadChapterCues();
    setView('script');
    await restoreDraft();
    schedulePoll();
    toast(`已打开「${state.chapter}」`);
  } catch (error) {
    notice(error.status === 409 ? '切换冲突：服务器章节已有新版本。当前章节和编辑已保留，请重新载入后核对。' : `无法打开章节：${error.message}。当前章节和编辑已保留。`, error.status === 409 ? '载入服务器版本' : '', error.status === 409 ? () => loadState() : null, true);
  } finally {
    switchingChapter = false;
    renderLibrary();
    updateStatus();
    $('#chapter-select').focus({preventScroll: true});
  }
}

$('#chapter-select').onchange = event => openChapter(event.target.value);
$('#chapter-previous').onclick = () => openChapter(library?.chapters[library.chapters.findIndex(chapter => chapter.id === activeChapterId()) - 1]?.id);
$('#chapter-next').onclick = () => openChapter(library?.chapters[library.chapters.findIndex(chapter => chapter.id === activeChapterId()) + 1]?.id);
function openCatalog(status = 'all') {
  if (!library || switchingChapter || operation || !connected) return;
  catalogStatus = status;
  $('#chapter-search').value = '';
  renderCatalog();
  $('#catalog-dialog').showModal();
  $('#chapter-search').focus();
  loadLibrary();
}
$('#catalog-open').onclick = () => openCatalog();
$('#library-progress').onclick = event => {
  const button = event.target.closest('[data-open-status]');
  if (button) openCatalog(button.dataset.openStatus);
};
$('#catalog-filters').onclick = event => {
  const button = event.target.closest('[data-audio-status]');
  if (!button) return;
  catalogStatus = button.dataset.audioStatus;
  renderCatalog();
};
$('#chapter-search').oninput = renderCatalog;
$('#catalog-list').onclick = event => {
  const button = event.target.closest('[data-chapter-id]');
  if (!button) return;
  if (button.dataset.chapterId === activeChapterId()) $('#catalog-dialog').close();
  else openChapter(button.dataset.chapterId);
};

function setView(view, {fromChapter = false} = {}) {
  if (view !== 'script') display.exit();
  if (view !== 'script') proof?.close();
  if (currentView !== view) window.dispatchEvent(new Event('airead:view-changed'));
  currentView = view;
  document.documentElement.dataset.activeView = view;
  updateSaveStatus();
  ['script', 'story', 'roles', 'jobs'].forEach(name => {
    $(`#${name}-view`).hidden = name !== view;
    const nav = $(`button[data-view="${name}"]`);
    nav.classList.toggle('active', name === view);
    if (name === view) nav.setAttribute('aria-current', 'page');
    else nav.removeAttribute('aria-current');
  });
  const titles = {
    script: '章节剧本',
    story: '情节制本',
    roles: '全书角色',
    jobs: '生成记录'
  };
  $('#page-title').textContent = titles[view];
  $('#view-label').textContent = titles[view];
  $('#page-subtitle').textContent = {
    script: '选择章节后，可生成整章或逐句调整。',
    story: '先核对情节和说话人，再采用演绎建议。',
    roles: '管理全书共用的人物音色、人设与混音参数。',
    jobs: '查看生成进度，回听与下载音频。'
  } [view];
  if (view === 'roles') renderRoleCards();
  if (view === 'jobs') refreshJobs();
  if (view === 'script') requestAnimationFrame(resizeAllLines);
  story?.enter(fromChapter);
}
$$('button[data-view]').forEach(button => button.onclick = () => setView(button.dataset.view));
$('#script-analyze').onclick = () => setView('story', {fromChapter: true});
$('#back-to-script').onclick = () => {
  setView('script');
  $('#workspace').focus();
};
$('#home-link').onclick = event => {
  event.preventDefault();
  setView('script');
  $('#workspace').focus();
};

function roleColor(role) {
  return /^#[0-9a-f]{6}$/i.test(role?.color) ? role.color : palette[Math.max(0, state.roles.findIndex(r => r.id === role?.id)) % palette.length];
}

function roleOptions(id) {
  return state.roles.map(role => `<option value="${escapeHTML(role.id)}" ${role.id===id?'selected':''}>${escapeHTML(role.name)}</option>`).join('');
}

function lineJob(id) {
  return lineAudio.get(id);
}

function chapterPlayback() {
  const preview = state.preview;
  if (!validMedia(preview?.url)) return null;
  const job = jobs.find(job => job.kind === 'chapter' && jobDone(job) && (job.chapterId || null) === (state.chapterId || null) && (preview.jobId ? job.id === preview.jobId : job.url === preview.url));
  if (job) return {...job, url: preview.url};
  return preview.jobId ? {id: preview.jobId, kind: 'chapter', status: 'done', chapterId: state.chapterId, url: preview.url} : null;
}

function refreshLineAudio() {
  lineAudio = new Map();
  const chapter = chapterPlayback();
  const complete = jobs.filter(job => job.kind === 'line' && !job.comparison && !job.storySample &&
    (job.chapterId || null) === (state.chapterId || null) && job.url && jobDone(job));
  if (chapter) complete.push(chapter);
  complete.sort((a, b) => String(b.createdAt || '').localeCompare(String(a.createdAt || '')));
  for (const job of complete) {
    const lineId = job.lineId || jobTargets.get(job.id);
    if (lineId && !lineAudio.has(lineId)) lineAudio.set(lineId, job);
    const mapping = chapterCues.get(job.id);
    if (mapping) for (const [id, clip] of mapping.clips) {
      if (!lineAudio.has(id)) lineAudio.set(id, {...job, url: mapping.url, clip});
    }
  }
}

async function loadChapterCues() {
  const epoch = stateEpoch;
  const job = chapterPlayback();
  if (!job || chapterCues.has(job.id)) return;
  if (!cueRequests.has(job.id)) {
    cueRequests.set(job.id, (async () => {
      try {
        const result = await api(`/api/jobs/${encodeURIComponent(job.id)}/cues`);
        const url = validMedia(result.url || job.url);
        if (!url || url !== validMedia(job.url) || (result.jobId && result.jobId !== job.id) || (result.chapterId || null) !== (job.chapterId || null)) return null;
        if (result.libraryId && result.libraryId !== state.libraryId) return null;
        return chapterTimeline(result.cues, url);
      } catch { return null; } // Older completed renders may have no timing manifest.
    })());
  }
  const pending = cueRequests.get(job.id);
  const mapping = await pending;
  if (pending !== cueRequests.get(job.id)) return;
  if (mapping) chapterCues.set(job.id, mapping);
  cueRequests.delete(job.id);
  if (epoch === stateEpoch && !switchingChapter) updateLineAudio();
}

function updateLineAudio() {
  refreshLineAudio();
  updateListenStart();
  updateListening(true);
  // Polling may add playback controls, but must never replace a focused editor or its selection.
  $$('[data-line]').forEach(row => {
    if (!lineJob(row.dataset.line)) {
      $('.line-listen', row)?.remove();
      $('.line-audio-status', row)?.remove();
      return;
    }
    if ($('.line-listen', row)) return;
    const button = document.createElement('button');
    button.className = 'icon-button line-listen';
    button.dataset.action = 'listen';
    button.setAttribute('aria-label', `试听第${Number($('.line-number', row).textContent)}句上次生成音频`);
    button.title = '试听上次音频';
    button.innerHTML = icon('headphones');
    $('.line-tools', row).prepend(button);
    const status = document.createElement('span');
    status.className = 'line-audio-status';
    status.textContent = '有上次音频';
    $('.line-bottom', row).append(status);
  });
}

function resetLineEditor() {
  proof?.close();
  history.reset();
  linePage = 0;
  matchingLines = [];
  selectedLine = '';
  clearTimeout(searchTimer);
}

function paintPager(pages) {
  const top = $('#line-pages-top');
  let bottom = $('#line-pages-bottom');
  if (!bottom) {
    bottom = document.createElement('div');
    bottom.id = 'line-pages-bottom';
    bottom.className = 'line-pages';
    $('#script-lines').after(bottom);
  }
  for (const bar of [top, bottom]) {
    bar.hidden = pages <= 1;
    if (bar.hidden) continue;
    bar.innerHTML = `<button class="button small" data-page="-1" ${linePage === 0 ? 'disabled' : ''}>上一页</button>
      <label>第 <select aria-label="跳到台词页">${Array.from({length: pages}, (_, idx) =>
        `<option value="${idx}" ${linePage === idx ? 'selected' : ''}>${idx + 1}</option>`).join('')}</select> / ${pages} 页</label>
      <span>每页最多 ${pageLimit} 句</span>
      <button class="button small" data-page="1" ${linePage + 1 === pages ? 'disabled' : ''}>下一页</button>`;
    bar.onclick = event => {
      const btn = event.target.closest('[data-page]');
      if (btn && !btn.disabled) gotoLinePage(linePage + Number(btn.dataset.page));
    };
    bar.onchange = event => gotoLinePage(Number(event.target.value));
  }
}

function gotoLinePage(page) {
  followPlayback(false);
  linePage = page;
  selectedLine = '';
  renderLines();
  $('#line-pages-top').scrollIntoView({block: 'start'});
  $('#line-pages-top select')?.focus({preventScroll: true});
}

function lockLabel(line, n) {
  return line.storyLocked ? `解除第${n}句制本锁定` : `锁定第${n}句，防止制本覆盖`;
}

function renderLines(target = '') {
  refreshLineAudio();
  renderDialogueControls();
  const query = $('#script-search').value.trim().toLowerCase();
  const roleById = new Map(state.roles.map(role => [role.id, role]));
  const optionCache = new Map();
  matchingLines = state.lines.map((line, index) => ({line, index})).filter(({line, index}) =>
    (!dialogueRole || line.role === dialogueRole) && (!query || line.text.toLowerCase().includes(query)
      || (line.direction || '').toLowerCase().includes(query)
      || (roleById.get(line.role)?.name || '').toLowerCase().includes(query)
      || feelingName(line.emotion).includes(query) || String(index + 1) === query));
  const {page, pages, shown} = pageForLines(matchingLines, linePage, target);
  linePage = page;
  if (!shown.some(({line}) => line.id === selectedLine)) selectedLine = '';
  paintPager(pages);
  $('#script-lines').innerHTML = shown.length ? shown.map(({line, index}) => {
    const role = roleById.get(line.role), job = lineJob(line.id), n = index + 1;
    if (!optionCache.has(line.role)) optionCache.set(line.role, roleOptions(line.role));
    const delivery = document.documentElement.hasAttribute('data-desktop')
      ? `<label class="delivery-picker"><span class="workbench-sr-only">第${n}句演绎节奏</span><select data-field="delivery" aria-label="第${n}句演绎节奏" title="演绎节奏只影响声音表现，不会读出选项名称">${deliveryPresets.map(([value, label]) => `<option value="${value}" ${(line.delivery || 'auto') === value ? 'selected' : ''}>${label}</option>`).join('')}</select></label>`
      : '';
    return `<article class="script-line ${selectedLine===line.id?'selected':''}" data-line="${escapeHTML(line.id)}" data-index="${index}">
      <div class="line-head">
        <span class="line-number">${String(n).padStart(2,'0')}</span>
        <label class="speaker-picker" style="--role-color:${roleColor(role)}">
          <select data-field="role" aria-label="第${n}句说话人">${optionCache.get(line.role)}</select>${icon('chevron')}
        </label>
        <span class="line-mood" ${!line.emotion || line.emotion === 'auto' ? 'hidden' : ''}>${feelingName(line.emotion)} ${line.intensity ?? 55}%</span>
        <div class="line-tools">
          <button type="button" class="icon-button line-lock" data-action="lock" aria-pressed="${!!line.storyLocked}"
            aria-label="${lockLabel(line,n)}" title="${lockLabel(line,n)}">${icon(line.storyLocked ? 'lock' : 'unlock')}</button>
          ${job?`<button class="icon-button line-listen" data-action="listen" aria-label="试听第${n}句上次生成音频" title="试听上次音频">${icon('headphones')}</button>`:''}
          <button class="icon-button line-generate" data-action="generate" aria-label="生成第${n}句" title="生成本句">${icon('wave')}<span>生成</span></button>
          <button class="icon-button" data-action="delete" aria-label="删除第${n}句" title="删除本句">${icon('trash')}</button>
        </div>
      </div>
      <textarea class="line-text" data-field="text" aria-label="第${n}句台词" rows="1" spellcheck="false" maxlength="20000">${escapeHTML(line.text)}</textarea>
      <div class="line-bottom">${icon('direction')}${delivery}${emotionFields(line, '第' + n + '句', {compact: true})}
        <textarea class="direction-input" data-field="direction" maxlength="300" rows="1" aria-label="第${n}句演绎指令" placeholder="演绎指令，如：压低声音，带着疑问">${escapeHTML(line.direction)}</textarea>
        ${job?'<span class="line-audio-status">有上次音频</span>':''}
      </div></article>`;
  }).join('') : `<div class="empty-state">${icon('script')}<p>${query || dialogueRole ? '当前筛选下没有台词。可更换说话人、修改搜索或显示全章。' : '还没有剧本。导入文本，或添加第一句。'}</p></div>`;
  updateEditor();
  updateListening(true);
  resizeAllLines();
  updateCounts();
}


function renderDialogueControls() {
  const counts = chapterRoleCounts();
  if (dialogueRole && !counts.has(dialogueRole)) {
    dialogueRole = '';
    $('#script-search').value = '';
  }
  const choices = [{id: '', name: '全部'}, ...state.roles.filter(role => counts.has(role.id))];
  $('#dialogue-role').innerHTML = choices.map(role => {
    const label = role.id ? escapeHTML(role.name) : '全部说话人';
    const lineCount = role.id ? counts.get(role.id) : state.lines.length;
    return `<option value="${escapeHTML(role.id)}">${label} · ${lineCount} 句</option>`;
  }).join('');
  $('#dialogue-role').value = dialogueRole;
  $('#role-tabs').innerHTML = choices.map(role => {
    const active = role.id === dialogueRole;
    return `<button type="button" class="role-tab${active ? ' active' : ''}" data-role="${escapeHTML(role.id)}" aria-pressed="${active}" aria-controls="script-lines">${escapeHTML(role.name)}</button>`;
  }).join('');
}

function filterDialogue(roleId, clearSearch, target = '') {
  followPlayback(false);
  clearTimeout(searchTimer);
  proof?.stop();
  linePage = 0;
  dialogueRole = roleId;
  if (roleId) selectedRole = roleId;
  if (clearSearch || !roleId) $('#script-search').value = '';
  renderLines(target);
  renderRoles();
}

$('#dialogue-role').onchange = event => filterDialogue(event.target.value, false);
$('#clear-script-filters').onclick = () => {
  filterDialogue('', true);
  $('#dialogue-role').focus({preventScroll: true});
};

function resizeAllLines() {
  const fields = $$('.line-text, .direction-input');
  fields.forEach(field => field.style.height = 'auto');
  const heights = fields.map(field => Math.max(29, field.scrollHeight));
  fields.forEach((field, index) => field.style.height = `${heights[index]}px`);
}

function resizeText(textarea) {
  textarea.style.height = 'auto';
  textarea.style.height = `${Math.max(29,textarea.scrollHeight)}px`;
}
function lineElement(id) {
  return id && $('[data-line="' + CSS.escape(id) + '"]', $('#script-lines'));
}

function updateEditor() {
  updateListenStart();
  const row = lineElement(selectedLine);
  const index = row ? Number(row.dataset.index) : -1;
  const line = state.lines[index];
  $('#edit-current').textContent = line ? `第 ${index + 1} 句${line.storyLocked ? ' · 已锁定' : ''}` : '';
  $('#script-split').disabled = !line || !!line.storyLocked;
  // Don't silently join a hidden record or a different page's first line.
  const adjacent = row && row.nextElementSibling?.dataset.index === String(index + 1);
  $('#script-join').disabled = !line || !adjacent || !!line.storyLocked;
  proof?.update();
}

function focusLine(id, offset = null, center = false) {
  const row = lineElement(id);
  if (!row) return;
  const field = $('.line-text', row);
  field.focus({preventScroll: true});
  if (offset !== null) field.setSelectionRange(offset, offset);
  row.scrollIntoView({block: center ? 'center' : 'nearest'});
}

function revealChange(id, offset) {
  if ($('#script-search').value.trim() || (dialogueRole && state.lines.find(line => line.id === id)?.role !== dialogueRole)) {
    $('#script-search').value = '';
    dialogueRole = '';
  }
  selectedLine = id;
  clearTimeout(searchTimer);
  change();
  renderLines(id);
  renderRoles();
  focusLine(id, offset);
}

function performEdit(action) {
  const row = lineElement(selectedLine);
  if (!row) return toast('请先选中一句台词。');
  const index = Number(row.dataset.index);
  const line = state.lines[index];
  if (!line || line.id !== selectedLine) return;
  try {
    if (action === 'split') {
      const field = $('.line-text', row);
      if (field.selectionStart !== field.selectionEnd) throw new Error('请单击拆分位置，不用选中文字。');
      const parts = splitLine(line, field.selectionStart, uid('line'));
      history.remember(index, [line], parts);
      state.lines.splice(index, 1, ...parts);
      revealChange(parts[1].id, 0);
    } else if (action === 'join') {
      if (row.nextElementSibling?.dataset.index !== String(index + 1)) {
        throw new Error('下一句不在当前列表中，请先显示相邻两句。');
      }
      const merged = joinLines(line, state.lines[index + 1]);
      history.remember(index, [line, state.lines[index + 1]], [merged]);
      state.lines.splice(index, 2, merged);
      revealChange(merged.id, line.text.length);
    }
  } catch (error) {
    toast(error.message);
    $('.line-text', row).focus({preventScroll: true});
  }
}

function moveHistory(forward) {
  const target = history.step(state.lines, forward);
  if (!target) return;
  revealChange(target.id);
  toast(forward ? '已重做台词编辑' : '已撤销台词编辑');
}

$('#script-split').onclick = () => performEdit('split');
$('#script-join').onclick = () => performEdit('join');
$('#script-undo').onclick = () => moveHistory(false);
$('#script-redo').onclick = () => moveHistory(true);
document.addEventListener('keydown', event => {
  if (currentView !== 'script' || switchingChapter || event.defaultPrevented || event.isComposing ||
      document.querySelector('dialog[open]') || $('#workspace').inert) return;
  const inRows = event.target.closest('#script-lines');
  const plainTarget = !event.target.closest('input,textarea,select,[contenteditable="true"]');
  if (event.altKey && inRows && ['ArrowUp','ArrowDown'].includes(event.key) && event.target.matches('.line-text')) {
    const idx = matchingLines.findIndex(({line}) => line.id === selectedLine);
    const next = matchingLines[idx + (event.key === 'ArrowUp' ? -1 : 1)]?.line;
    if (idx < 0 || !next) return;
    event.preventDefault();
    if (!lineElement(next.id)) renderLines(next.id);
    focusLine(next.id, 0);
    return;
  }
  if (!(event.ctrlKey || event.metaKey) || event.altKey) return;
  const key = event.key.toLowerCase();
  if (inRows && key === 'enter' && event.target.matches('.line-text')) {
    event.preventDefault();
    performEdit(event.shiftKey ? 'join' : 'split');
  } else if ((key === 'z' || key === 'y') && (inRows || plainTarget)) {
    const redo = key === 'y' || event.shiftKey;
    // A native textarea undo may refer to a previous load or a different
    // chapter. Keep it out of the unified, line-scoped undo stack.
    event.preventDefault();
    moveHistory(redo);
  }
});

let searchTimer;
$('#script-search').oninput = () => {
  followPlayback(false);
  clearTimeout(searchTimer);
  proof?.stop();
  linePage = 0;
  searchTimer = setTimeout(renderLines, 100);
};
$('#script-lines').addEventListener('focusin', event => {
  const row = event.target.closest('[data-line]');
  if (row) {
    if (activeAudioKind === 'preview') followPlayback(false);
    const former = $('.script-line.selected');
    selectedLine = row.dataset.line;
    if (former !== row) {
      former?.classList.remove('selected');
      row.classList.add('selected');
      if (document.documentElement.dataset.density === 'compact') {
        resizeText($('.direction-input', row));
      }
    }
    updateEditor();
    window.dispatchEvent(new Event('airead:line-selected'));
  }
});
$('#script-lines').addEventListener('input', event => {
  const row = event.target.closest('[data-line]'),
    field = event.target.dataset.field;
  if (!row || !field) return;
  const index = Number(row.dataset.index);
  const line = state.lines[index];
  if (!line || line.id !== row.dataset.line) return;
  const before = {...line};
  if (field === 'emotion' || field === 'intensity') {
    setEmotion(line, field, event.target);
    const mood = $('.line-mood', row);
    mood.hidden = !line.emotion;
    mood.textContent = feelingName(line.emotion) + ' ' + (line.intensity ?? 55) + '%';
    if (field === 'emotion') resizeText($('.direction-input', row));
  } else {
    line[field] = event.target.value;
    if (field === 'text' || field === 'direction') resizeText(event.target);
  }
  history.remember(index, [before], [line], ['text','direction','intensity'].includes(field) ? field : '');
  change();
  if (field === 'role') {
    const filtered = dialogueRole || $('#script-search').value.trim();
    if (!dialogueRole) selectedRole = line.role;
    if (filtered) {
      renderLines();
      $('#dialogue-role').focus({preventScroll: true});
    } else {
      const color = roleColor(state.roles.find(r => r.id === line.role));
      $('.speaker-picker', row).style.setProperty('--role-color', color);
      renderDialogueControls();
    }
    renderRoles();
  }
});
$('#script-lines').addEventListener('click', async event => {
  const button = event.target.closest('[data-action]'),
    row = event.target.closest('[data-line]');
  if (row && !button && !event.target.closest('input, textarea, select, label, button')) {
    $('.line-text', row)?.focus({preventScroll: true});
  }
  if (!button || !row) return;
  const id = row.dataset.line;
  const index = Number(row.dataset.index);
  const line = state.lines[index];
  if (!line || line.id !== id) return;
  if (button.dataset.action === 'lock') {
    const before = {...line};
    if (line.storyLocked) delete line.storyLocked;
    else line.storyLocked = true;
    history.remember(index, [before], [line]);
    button.title = lockLabel(line, index + 1);
    button.setAttribute('aria-label', button.title);
    button.setAttribute('aria-pressed', String(!!line.storyLocked));
    button.innerHTML = icon(line.storyLocked ? 'lock' : 'unlock');
    change();
    updateEditor();
    toast(line.storyLocked ? '已锁定，制本建议不会覆盖本句。仍可手动编辑。' : '已解除制本锁定');
  }
  if (button.dataset.action === 'delete') {
    const message = line.storyLocked ? '这句台词已锁定。确认后会从剧本移除，已生成的记录仍会保留。' :
      '该句会从当前剧本移除，已生成的记录仍会保留。';
    if (!await ask('删除这句剧本？', message, '删除这句') || state.lines[index] !== line) return;
    history.remember(index, [line], []);
    state.lines.splice(index, 1);
    change();
    renderLines();
    renderRoles();
  }
  if (button.dataset.action === 'generate') generate('line', id, button);
  if (button.dataset.action === 'listen') {
    const job = lineJob(id);
    if (job) playAudio(job.url, 'line', job.clip);
  }
});

function addLine() {
  if (!state.roles.length) addRole(false);
  const line = {id: uid('line'), role: dialogueRole || selectedRole || state.roles[0].id,
    text: '', direction: '', delivery: 'auto'};
  history.remember(state.lines.length, [], [line]);
  state.lines.push(line);
  revealChange(line.id, 0);
}
$('#add-line').onclick = addLine;
const display = installDisplay({icon, onLayout: resizeAllLines});
proof = installProof({
  icon,
  context: () => ({entries: matchingLines, selectedId: selectedLine, bookId: getLoadedBookId()}),
  showLine: (id, follow) => {
    if (follow && !lineElement(id)) renderLines(id);
    const element = lineElement(id);
    if (follow && element) element.scrollIntoView({block: 'nearest', behavior: 'instant'});
    return element;
  },
  pausePlayback: () => $$('audio,video').forEach(player => player.pause())
});


function renderRoles() {
  const counts = chapterRoleCounts();
  const cast = state.roles.filter(role => counts.has(role.id));
  if (counts.has(dialogueRole)) selectedRole = dialogueRole;
  else if (!counts.has(selectedRole)) selectedRole = cast[0]?.id || '';
  const dialog = $('#book-role-dialog');
  const roleId = dialog.open ? dialog.dataset.role : selectedRole;
  const role = state.roles.find(item => item.id === roleId);
  $('#role-editor').dataset.role = roleId || '';
  if (!role) {
    $('#role-editor').innerHTML = '<div class="empty-state compact">本章还没有分配台词。添加剧本并指定说话人后，这里会显示对应声线。</div>';
    return;
  }
  $('#role-editor').innerHTML = roleForm(role, counts.get(role.id) || 0, {icon, escapeHTML, roleColor, rangeField});
  connectAliases($('#role-editor'), role, state.roles, {icon, escapeHTML, onEdit: change});
  $('#remove-role').onclick = () => removeRole(role.id);
  const sample = validMedia(state.roleSamples?.[role.id]);
  if (sample) {
    const button = document.createElement('button');
    button.className = 'button role-sample';
    button.id = 'role-sample';
    button.innerHTML = `${icon('headphones')}试听原始声线`;
    button.setAttribute('aria-label', `试听${role.name}的角色样音`);
    button.onclick = () => playAudio(sample, 'sample');
    $('.role-intro', $('#role-editor')).after(button);
  }
  renderRoleReviewStatus();
}

function renderRoleReviewStatus() {
  $('.role-review-status', $('#role-editor'))?.remove();
  const roleId = $('#role-editor').dataset.role;
  const review = state.voiceReview?.roles.find(item => item.roleId === roleId);
  if (!review) return;
  const block = document.createElement('div');
  block.className = 'role-review-status';
  const confirmed = !dirty && review.status === 'confirmed';
  block.innerHTML = `<span class="voice-review-status ${confirmed ? 'confirmed' : ''}">${icon(confirmed ? 'check' : 'headphones')}${confirmed ? '声线已确认' : dirty ? '保存后核对声线' : '声线待确认'}</span><button class="button" type="button">${confirmed ? '查看角色样音' : '确认声线'}</button>`;
  $('button', block).onclick = () => openVoiceReview({roleIds: [roleId]});
  $('.role-intro', $('#role-editor'))?.after(block);
}

function voiceReviewRoles() {
  return (state.voiceReview?.roles || []).filter(role => !voiceReviewScope?.roleIds || voiceReviewScope.roleIds.includes(role.roleId));
}

function currentVoiceReview() {
  return voiceReviewScope && voiceReviewScope.libraryId === (state.libraryId || null)
    && voiceReviewScope.chapterId === (state.chapterId || null) && voiceReviewScope.model === state.model;
}

function voiceReviewError(message = '') {
  $('#voice-review-error').textContent = message;
  $('#voice-review-error').hidden = !message;
}

const voiceTrials = document.documentElement.hasAttribute('data-desktop') ? installVoiceTrials({
  context: () => ({roles: voiceReviewRoles(), lines: state.lines, review: state.voiceReview,
    rev: state.rev, selectedLine, generation: pendingVoiceGeneration, lastModel: chapterPlayback()?.model, jobs,
    blocked: voiceReviewBusy || !voiceReviewScope?.loaded || dirty}),
  api, validMedia, icon, error: voiceReviewError,
  refresh: async () => {await refreshJobs(); schedulePoll();}
}) : null;

function renderVoiceReview() {
  const dialog = $('#voice-review-dialog');
  if (!dialog.open || !currentVoiceReview()) return;
  const roles = voiceReviewRoles();
  const pending = roles.filter(role => role.status !== 'confirmed');
  const blocked = voiceReviewBusy || !voiceReviewScope.loaded;
  const preparing = jobs.some(job => job.id === voiceReviewScope.jobId && jobActive(job));
  const scopeLabel = pendingVoiceGeneration?.kind === 'line' ? '本句角色' : !pendingVoiceGeneration && voiceReviewScope.roleIds ? '所选角色' : '本章角色';
  const reviewTitle = state.title.endsWith(state.chapter) ? state.title : [state.title, state.chapter].filter(Boolean).join(' · ');
  $('#voice-review-summary').textContent = `${reviewTitle} · ${scopeLabel} ${roles.length} 位 · ${pending.length ? `${pending.length} 位待确认` : '已全部确认'}${preparing ? ' · 正在准备样音…' : ''}`;
  const roleCard = role => {
    const sample = validMedia(role.sampleUrl);
    const confirmed = role.status === 'confirmed';
    const status = confirmed ? '已确认' : sample ? '待确认' : preparing ? '样音准备中' : '等待生成样音';
    const guidance = confirmed ? '本书后续章节沿用' : '原始声线样音';
    const confirmButton = confirmed ? '' : `<button class="button" data-confirm-voice="${escapeHTML(role.roleId)}" ${blocked ? 'disabled' : ''}>确认此声线</button>`;
    const content = sample ? `
      <audio controls preload="none" src="${escapeHTML(sample)}" data-review-token="${escapeHTML(role.sampleToken)}" aria-label="试听${escapeHTML(role.name)}的声线"></audio>
      <div class="voice-review-card-footer"><span>${guidance}</span>${confirmButton}</div>`
      : `<p class="help-text">${preparing ? '声线生成后可在这里试听。' : '先准备声线样音，再选择是否试听。'}</p>`;
    return `<article class="voice-review-card" data-review-role="${escapeHTML(role.roleId)}">
      <div class="voice-review-card-heading"><strong>${escapeHTML(role.name)}</strong>
        <span class="voice-review-status ${confirmed ? 'confirmed' : ''}">${status}</span>
      </div>${content}</article>`;
  };
  const confirmed = roles.filter(role => role.status === 'confirmed');
  const markup = pending.map(roleCard).join('') + (confirmed.length ? `<details class="voice-review-confirmed" ${pending.length ? '' : 'open'}><summary>已确认 ${confirmed.length} 位角色</summary><div class="voice-review-list">${confirmed.map(roleCard).join('')}</div></details>` : '')
    || '<div class="empty-state compact">本次没有需要确认的有声角色。</div>';
  if (markup !== voiceReviewMarkup) {
    // Keep an in-progress sample playing while queued jobs are being polled.
    const playing = $$('audio', dialog).some(player => !player.paused);
    if (!playing || blocked || !pending.length) {
      const expanded = $('.voice-review-confirmed', dialog)?.open;
      $$('audio', dialog).forEach(player => player.pause());
      $('#voice-review-list').innerHTML = markup;
      if (expanded && $('.voice-review-confirmed', dialog)) $('.voice-review-confirmed', dialog).open = true;
      voiceReviewMarkup = markup;
    }
  }
  voiceTrials?.render();
  const missing = roles.some(role => role.status === 'missing');
  $('#voice-review-prepare').hidden = !missing;
  $('#voice-review-prepare').disabled = blocked || preparing;
  $('#voice-review-prepare').textContent = preparing ? '正在准备样音…' : '生成待试听声线';
  const ready = pending.filter(role => role.status === 'ready');
  $('#voice-review-confirm-all').hidden = !ready.length || ready.length === pending.length;
  $('#voice-review-confirm-all').disabled = blocked || dirty;
  $('#voice-review-confirm-all').textContent = `确认已就绪的 ${ready.length} 位`;
  $('#voice-review-continue').disabled = missing || blocked || dirty;
  const action = pendingVoiceGeneration ? `生成${pendingVoiceGeneration.kind === 'line' ? '本句' : '本章'}` : voiceReviewScope.completeLabel;
  $('#voice-review-continue').textContent = pending.length ? (action ? `确认全部并${action}` : `一键确认 ${ready.length} 位声线`) : action || '完成';
}

async function openVoiceReview({roleIds = null, generation = null, onComplete = null, completeLabel = ''} = {}) {
  if (switchingChapter || !connected || voiceReviewBusy) return;
  if (!await save()) return;
  pendingVoiceGeneration = generation;
  voiceReviewScope = {libraryId: state.libraryId || null, chapterId: state.chapterId || null, model: state.model, roleIds, onComplete, completeLabel, loaded: false};
  voiceReviewMarkup = '';
  voiceReviewError();
  const dialog = $('#voice-review-dialog');
  audio.pause();
  proof?.stop();
  voiceTrials?.open(voiceReviewScope);
  if (!dialog.open) dialog.showModal();
  renderVoiceReview();
  const scope = voiceReviewScope;
  const revision = state.rev;
  try {
    const result = await api(`/api/voice-review${state.chapterId ? `?chapterId=${encodeURIComponent(state.chapterId)}` : ''}`);
    if (scope !== voiceReviewScope || !currentVoiceReview() || revision !== state.rev || revision !== serverRevision) return;
    state.voiceReview = result.voiceReview || result;
    scope.loaded = true;
    renderVoiceReview();
    if (voiceReviewRoles().some(role => role.status === 'missing')) await prepareVoiceReview();
  } catch (error) {
    if (scope === voiceReviewScope) {
      scope.readError = true;
      voiceReviewError(`无法读取声线状态：${error.message}。请关闭后重试。`);
    }
  }
}

async function prepareVoiceReview() {
  if (voiceReviewBusy || !currentVoiceReview() || !voiceReviewScope.loaded) return;
  const scope = voiceReviewScope;
  const revision = state.rev;
  voiceReviewBusy = true;
  voiceReviewError();
  renderVoiceReview();
  try {
    const result = await api('/api/voice-review/prepare', {method: 'POST', body: JSON.stringify({rev: revision, libraryId: scope.libraryId, ...(state.chapterId ? {chapterId: state.chapterId} : {}), ...(scope.roleIds ? {roleIds: voiceReviewRoles().map(role => role.roleId)} : {})})});
    if (scope !== voiceReviewScope || !currentVoiceReview() || revision !== state.rev || revision !== serverRevision) return;
    scope.jobId = result.id;
    if (result.voiceReview) state.voiceReview = result.voiceReview;
    await refreshJobs();
    schedulePoll();
  } catch (error) {
    if (scope === voiceReviewScope && revision === state.rev) {
      if (error.voiceReview) state.voiceReview = error.voiceReview;
      voiceReviewError(`样音准备失败：${error.message}。可重试生成。`);
    }
  } finally {
    voiceReviewBusy = false;
    renderVoiceReview();
  }
}

$('#review-chapter-voices').onclick = () => openVoiceReview();
$('#voice-review-prepare').onclick = () => prepareVoiceReview();
$('#voice-review-list').addEventListener('play', event => {
  if (event.target.tagName !== 'AUDIO') return;
  audio.pause();
  $$('#voice-review-list audio').forEach(player => { if (player !== event.target) player.pause(); });
}, true);
$('#voice-review-list').addEventListener('error', event => {
  if (event.target.tagName === 'AUDIO') voiceReviewError('样音无法读取，请检查连接后重新打开声线试听。');
}, true);
async function confirmVoiceReview(roles) {
  if (voiceReviewBusy || !currentVoiceReview() || !voiceReviewScope.loaded || dirty || !roles.length) return false;
  const scope = voiceReviewScope;
  const revision = state.rev;
  if (roles.some(role => role.status !== 'ready' || !role.sampleToken)) return false;
  voiceReviewBusy = true;
  voiceReviewError();
  renderVoiceReview();
  try {
    const result = await api('/api/voice-review/confirm', {method: 'POST', body: JSON.stringify({rev: revision, libraryId: scope.libraryId, samples: roles.map(role => ({roleId: role.roleId, sampleToken: role.sampleToken})), ...(scope.chapterId ? {chapterId: scope.chapterId} : {})})});
    if (scope === voiceReviewScope && currentVoiceReview() && revision === state.rev && revision === serverRevision) {
      state.voiceReview = result.voiceReview || result;
      if (result.roleSamples) state.roleSamples = result.roleSamples;
      renderRoleReviewStatus();
      updateCounts();
      return true;
    }
  } catch (error) {
    if (scope === voiceReviewScope && revision === state.rev) {
      if (error.voiceReview) state.voiceReview = error.voiceReview;
      voiceReviewError(`确认失败：${error.message}。请核对当前声线后再确认。`);
    }
  } finally {
    voiceReviewBusy = false;
    renderVoiceReview();
  }
  return false;
}
$('#voice-review-list').onclick = event => {
  const button = event.target.closest('[data-confirm-voice]');
  if (!button) return;
  const role = voiceReviewRoles().find(item => item.roleId === button.dataset.confirmVoice);
  if (role) confirmVoiceReview([role]);
};
$('#voice-review-confirm-all').onclick = () => confirmVoiceReview(voiceReviewRoles().filter(role => role.status === 'ready'));
$('#voice-review-continue').onclick = async () => {
  if (!currentVoiceReview() || !voiceReviewScope.loaded || dirty || voiceReviewBusy) return;
  const pending = voiceReviewRoles().filter(role => role.status !== 'confirmed');
  if (pending.some(role => role.status !== 'ready')) return;
  if (pending.length && !await confirmVoiceReview(pending)) return;
  const generation = pendingVoiceGeneration;
  const generationModel = voiceTrials?.generationModel();
  const onComplete = voiceReviewScope?.onComplete;
  $('#voice-review-dialog').close();
  if (generation) generate(generation.kind, generation.lineId, null, generationModel);
  else if (onComplete) {
    try { await onComplete(); }
    catch (error) { notice(`无法继续配音：${error.message}`, '', null, true); }
  }
};
$('#voice-review-dialog').addEventListener('close', () => {
  voiceTrials?.close();
  $$('#voice-review-list audio').forEach(player => player.pause());
  pendingVoiceGeneration = null;
  voiceReviewScope = null;
});

function rangeField(key, label, value, min, max, step, unit, start, end) {
  const shown = key === 'speed' ? Number(value).toFixed(2) : `${key==='gain'&&value>0?'+':''}${value}`;
  return `<div class="range-field"><label for="role-${key}">${label}<output id="output-${key}">${shown}${unit}</output></label><input id="role-${key}" data-role-field="${key}" type="range" min="${min}" max="${max}" step="${step}" value="${value}"><div class="range-scale"><span>${start}</span><span>${end}</span></div></div>`;
}
$('#role-tabs').onclick = event => {
  const button = event.target.closest('[data-role]');
  if (button) showRoleDialogue(button.dataset.role);
};
$('#role-editor').addEventListener('input', event => {
  const key = event.target.dataset.roleField,
    role = state.roles.find(item => item.id === $('#role-editor').dataset.role);
  if (!key || !role) return;
  let value = event.target.value;
  if (['seed', 'speed', 'gain', 'pause'].includes(key)) {
    value = Number(value);
    if (!Number.isFinite(value)) return;
    const min = Number(event.target.min),
      max = Number(event.target.max);
    value = Math.min(max, Math.max(min, value));
    if (key === 'seed') value = Math.floor(value);
  }
  role[key] = value;
  change();
  if (['speed', 'gain', 'pause'].includes(key)) {
    const unit = {
      speed: '×',
      gain: ' dB',
      pause: ' ms'
    } [key];
    $(`#output-${key}`).textContent = `${key==='speed'?value.toFixed(2):key==='gain'&&value>0?'+'+value:value}${unit}`;
  }
});
$('#role-editor').addEventListener('change', event => {
  const key = event.target.dataset.roleField;
  const role = state.roles.find(item => item.id === $('#role-editor').dataset.role);
  if (!role) return;
  if (key === 'name') {
    role.name = role.name.trim() || '未命名角色';
    event.target.value = role.name;
    $('.role-intro strong', $('#role-editor')).textContent = role.name;
    $('.role-avatar', $('#role-editor')).textContent = role.name.slice(0,1);
    renderLines();
  } else if (key === 'seed') event.target.value = role.seed;
});

function openBookRole(roleId) {
  const dialog = $('#book-role-dialog');
  dialog.dataset.role = roleId;
  dialog.append($('#role-editor'));
  dialog.showModal();
  renderRoles();
  $('[data-role-field="name"]', dialog).select();
}
$('#book-role-dialog').addEventListener('close', () => {
  const active = document.activeElement;
  const edited = $('#book-role-dialog').dataset.role;
  $('.role-panel').append($('#role-editor'));
  renderRoles();
  if (currentView === 'roles') {
    renderRoleCards();
    if (active?.dataset.editRole) {
      $(`[data-edit-role="${CSS.escape(edited)}"]`)?.focus();
    }
  }
});

function addRole(open = true) {
  $('#cast-query').value = '';
  $('#cast-filter').value = 'all';
  const id = uid('role');
  state.roles.push({
    id,
    name: state.roles.length ? '新角色' : '旁白',
    gender: '男',
    voice: '成年男声，清晰、自然',
    traits: '',
    speed: 1,
    gain: 0,
    pause: 250,
    seed: Math.floor(Math.random() * 1000000),
    color: palette[state.roles.length % palette.length]
  });
  change();
  if (open) {
    renderLines();
    openBookRole(id);
  }
  return id;
}
$('#add-role').onclick = () => addRole();
$('#add-role-page').onclick = () => addRole();
$('#cast-arcs').onclick = () => story.openArcs();
async function removeRole(id) {
  if (state.roles.length === 1) {
    toast('至少保留一位角色。');
    return;
  }
  const count = state.lines.filter(line => line.role === id).length;
  const replacement = state.roles.find(role => role.id !== id);
  if (!await ask('删除这个角色？', `${count?`${count} 句台词将改由「${replacement.name}」演绎。`:'当前没有台词使用该角色。'}角色设置会被移除。`, '删除角色')) return;
  history.reset();
  state.lines.forEach(line => {
    if (line.role === id) line.role = replacement.id;
  });
  state.roles = state.roles.filter(role => role.id !== id);
  if ($('#book-role-dialog').open) $('#book-role-dialog').close();
  selectedRole = replacement.id;
  change();
  renderLines();
  renderRoles();
  renderRoleCards();
}

function renderRoleCards() {
  const counts = chapterRoleCounts();
  const approvals = new Map((state.voiceReview?.roles || []).map(row => [row.roleId, row.status]));
  const query = $('#cast-query').value.trim();
  const mode = $('#cast-filter').value;
  const roles = filterRoles(state.roles, query).filter(role => {
    if (mode === 'speaking') return counts.has(role.id);
    if (mode === 'other') return !counts.has(role.id);
    if (mode === 'pending') return approvals.has(role.id) && approvals.get(role.id) !== 'confirmed';
    return true;
  });
  $('#cast-filter option[value="pending"]').disabled = !state.voiceReview;
  $('#cast-clear').hidden = !query && mode === 'all';
  $('#cast-filter-count').textContent = `显示 ${roles.length} / ${state.roles.length} 位`;
  const narrator = state.roles.find(r => r.name === '旁白') || state.roles.find(r => r.id === 'narrator') || state.roles[0];
  $('#roles-grid').innerHTML = roles.map(role => {
    const hasLines = counts.has(role.id);
    const aliases = (role.aliases || []).map(alias => `<span>${escapeHTML(alias)}</span>`).join('');
    const status = approvals.get(role.id);
    const review = !status ? '' : dirty ? '保存后核对' : status === 'confirmed' ? '已确认' : '待确认';
    return `<article class="role-card">
      <div class="role-intro">
        <div class="role-avatar" style="color:${roleColor(role)}">${escapeHTML(Array.from(role.name)[0])}</div>
        <div><strong>${escapeHTML(role.name)}</strong>
        <span>${role.gender ? escapeHTML(role.gender) + ' · ' : ''}本章 ${counts.get(role.id) || 0} 句台词</span></div>
        ${review ? `<span class="cast-review" data-ready="${status === 'confirmed' && !dirty}">${review}</span>` : ''}
      </div>
      ${aliases ? `<div class="cast-aliases" aria-label="制本别名">${aliases}</div>` : ''}
      <p>${escapeHTML(role.voice)}${role.traits?`<br>${escapeHTML(role.traits)}`:''}</p>
      <div class="role-stats"><span>${Number(role.speed??1).toFixed(2)}× 语速</span>
        <span>${Number(role.gain??0)} dB</span><span>${Number(role.pause??250)} ms 停顿</span></div>
      <div class="role-card-actions">
        <button class="button" data-show-dialogue="${escapeHTML(role.id)}" ${hasLines ? '' : 'disabled'}>查看台词 ${icon('script')}</button>
        ${role.id === narrator?.id ? '' : `<button class="button" data-arc-role="${escapeHTML(role.id)}"
          aria-haspopup="dialog" aria-label="${escapeHTML(role.name)}的人物设定">人物设定</button>`}
        <button class="button subtle" data-edit-role="${escapeHTML(role.id)}">编辑声线 ${icon('chevron')}</button>
        ${document.documentElement.hasAttribute('data-desktop') ?
          `<button class="button small" data-cast-voice="${escapeHTML(role.id)}" aria-label="试配${escapeHTML(role.name)}的声线">${icon('headphones')}换声</button>` : ''}
      </div></article>`;
  }).join('') || `<div class="empty-state">${state.roles.length ? '没有匹配的角色。请更换关键词或清除筛选。' : '还没有角色。点击「新增角色」开始。'}</div>`;
}
$('#cast-query').oninput = renderRoleCards;
$('#cast-filter').onchange = renderRoleCards;
$('#cast-clear').onclick = () => {
  $('#cast-query').value = '';
  $('#cast-filter').value = 'all';
  renderRoleCards();
  $('#cast-query').focus({preventScroll: true});
};

function showRoleDialogue(roleId) {
  if (currentView !== 'script') setView('script');
  filterDialogue(roleId, true);
  $('#dialogue-role').scrollIntoView({block: 'center', behavior: 'smooth'});
  $('#dialogue-role').focus({preventScroll: true});
}

$('#roles-grid').onclick = event => {
  const arc = event.target.closest('[data-arc-role]');
  if (arc) return story.openArcs(arc.dataset.arcRole);
  const dialogue = event.target.closest('[data-show-dialogue]');
  if (dialogue) return showRoleDialogue(dialogue.dataset.showDialogue);
  const button = event.target.closest('[data-edit-role]');
  if (button) openBookRole(button.dataset.editRole);
};

function renderModels() {
  const models = state.models.length ? state.models : [{
    id: 'q4',
    label: 'Breeze · Q4',
    available: true
  }, {
    id: 'q8',
    label: 'Breeze · Q8',
    available: false
  }];
  $('#model-select').innerHTML = models.map(model => `<option value="${escapeHTML(model.id)}" ${model.id===state.model?'selected':''} ${!model.available?'disabled':''}>${escapeHTML(model.label)}${!model.available?' · 未就绪':''}</option>`).join('');
  $('#footer-model').textContent = `${models.find(model => model.id === state.model)?.label || state.model.toUpperCase()} · CPU 工作台`;
  $('#delivery-note').textContent = performanceGuide(state.model) + '，不会朗读选项名称。';
  const cloneHelp = '复用角色参考音，演绎词调整语速、停顿和已有表演参考。';
  $('#model-help').textContent = state.model === 'qwen3'
    ? '已设计的角色使用 Qwen3，其余角色沿用已有声线。演绎词调整节奏、停顿和已有参考口吻。'
    : state.model === 'zipvoice' ? cloneHelp : '依据音色、人设和逐句演绎指令生成声音。';
}
$('#model-select').onchange = event => {
  state.model = event.target.value;
  change();
  renderModels();
};

function validMedia(url) {
  if (typeof url !== 'string' || !url.trim()) return null;
  try {
    const parsed = new URL(url, location.origin);
    return parsed.origin === location.origin && ['http:', 'https:'].includes(parsed.protocol) ? parsed.href : null;
  } catch {
    return null;
  }
}

function formatTime(seconds) {
  seconds = Math.max(0, Math.floor(Number(seconds) || 0));
  return `${String(Math.floor(seconds/60)).padStart(2,'0')}:${String(seconds%60).padStart(2,'0')}`;
}

function chapterMapping() {
  const job = chapterPlayback();
  const map = job && chapterCues.get(job.id);
  return map?.url === previewSource ? map : null;
}

function updateListenStart() {
  const button = $('#listen-from-line');
  const map = chapterMapping();
  const clip = map?.clips.get(selectedLine);
  button.hidden = !previewSource;
  button.disabled = !clip || switchingChapter;
  const reason = !map ? '本章暂无可用的分句时间表' : !selectedLine ? '先选择一句台词' :
    !clip ? '上次生成的整章里没有这句' : '从 ' + formatTime(clip.start) + ' 连续播放整章成品';
  button.title = reason;
  button.setAttribute('aria-description', reason);
}

let followingChapter = false, playingLineId = '';
function followPlayback(enabled) {
  followingChapter = enabled;
  $('#listening-follow').setAttribute('aria-pressed', String(enabled));
}

function locatePlayingLine(explicit = false) {
  if (!playingLineId || currentView !== 'script') return;
  let row = lineElement(playingLineId);
  if (!row) {
    if (!state.lines.some(line => line.id === playingLineId)) return;
    if (!matchingLines.some(({line}) => line.id === playingLineId)) {
      // A filter changes the list, never the chapter audio. Only an explicit
      // locate action should clear the search or speaker selected by the user.
      if (!explicit) return;
      clearTimeout(searchTimer);
      $('#script-search').value = '';
      dialogueRole = '';
    }
    renderLines(playingLineId);
    row = lineElement(playingLineId);
  }
  if (!row) return;
  const bounds = row.getBoundingClientRect();
  const visibleTop = Math.max($('.editor-toolbar').getBoundingClientRect().bottom,
    $('#proof-panel').getBoundingClientRect().bottom);
  if (explicit || bounds.top < visibleTop + 6 || bounds.bottom > window.innerHeight - 14) {
    row.scrollIntoView({block: bounds.height > window.innerHeight - visibleTop ? 'start' : 'center', behavior: 'instant'});
  }
}

function updateListening(repaint = false) {
  const map = activeAudioKind === 'preview' && !audio.ended && !audio.error && chapterMapping();
  const panel = $('#chapter-listening');
  panel.hidden = !map;
  const id = map ? playingLine(map.timeline, audio.currentTime) : '';
  const moved = id !== playingLineId;
  if (moved || repaint) {
    const old = lineElement(playingLineId);
    if (old) {
      old.classList.remove('chapter-current');
      old.removeAttribute('aria-current');
      const tag = $('.line-audio-status', old);
      if (tag) tag.textContent = '有上次音频';
    }
    playingLineId = id;
    const row = lineElement(id);
    if (row) {
      row.classList.add('chapter-current');
      row.setAttribute('aria-current', 'true');
    }
    const index = id ? state.lines.findIndex(line => line.id === id) : -1;
    const line = state.lines[index];
    const role = line && state.roles.find(role => role.id === line.role);
    $('#listening-line').textContent = line ? '第 ' + (index + 1) + ' 句' + (role ? ' · ' + role.name : '') : '整章连听';
    $('#listening-locate').disabled = !line;
    $('#listening-text').textContent = line ? line.text : '此处没有对应台词';
    if (moved && followingChapter && !audio.paused && line) locatePlayingLine();
  }
  if (!map) return;
  const tag = $('.chapter-current .line-audio-status');
  if (tag) tag.textContent = audio.paused ? '连听暂停' : '正在连听';
  const toggle = $('#listening-toggle');
  toggle.innerHTML = icon(audio.paused ? 'play' : 'pause');
  toggle.setAttribute('aria-label', audio.paused ? '继续连听' : '暂停连听');
  $('#listening-time').textContent = formatTime(audio.currentTime) + ' / ' + formatTime(state.preview.duration);
  panel.classList.toggle('older-audio', previewChanged() || state.preview.stale === null);
}

$('#listen-from-line').onclick = () => {
  const map = chapterMapping();
  const clip = map?.clips.get(selectedLine);
  if (!clip || switchingChapter) return;
  followPlayback(true);
  playAudio(map.url, 'preview', null, clip.start);
};
$('#listening-toggle').onclick = () => $('#preview-play').click();
$('#listening-follow').onclick = () => {
  followPlayback(!followingChapter);
  if (followingChapter) locatePlayingLine();
};
$('#listening-locate').onclick = () => locatePlayingLine(true);
$('#listening-stop').onclick = () => {
  audio.pause();
  activeAudioKind = '';
  activeAudioClip = null;
  followPlayback(false);
  updateAudioUI();
  $('#listen-from-line').focus({preventScroll: true});
};

function previewChanged() {
  const preview = state.preview;
  return dirty || (preview && ('stale' in preview ? preview.stale === true
    : preview.rev !== undefined && preview.rev !== state.rev));
}

function renderPreview() {
  const preview = state.preview,
    url = preview?.url ? validMedia(preview.url) : null;
  $('#listen-title').textContent = preview?.title || state.chapter;
  const stale = url && previewChanged();
  const unverified = url && !stale && preview.stale === null;
  $('#preview-state').textContent = url ? (stale ? '上次版本' : unverified ? '版本待核对' : '可试听') : '尚未生成';
  $('#preview-caption').textContent = url ? (stale ? '剧本或设置已有修改，此处保留上次生成的音频。' : unverified ? '保留的音频可回听，生成时的书稿版本暂无法核对。' : '选中台词后，可从该句连听到章末。') : '生成本章后可回听和下载。';
  $('#preview-play').disabled = !url;
  $('#audio-seek').disabled = !url;
  $('#preview-download').hidden = !url;
  if (url) $('#preview-download').href = url;
  else $('#preview-download').removeAttribute('href');
  $('#preview-download').download = chapterPlayback()?.downloadName || `${state.title}_${state.chapter}.mp3`;
  if (previewSource !== url) {
    previewSource = url || '';
    if (activeAudioKind === 'preview') {
      audio.pause();
      audio.removeAttribute('src');
      activeAudioKind = '';
    }
    $('#audio-seek').value = 0;
  }
  updateListenStart();
  updateAudioUI();
}

function drawWave() {
  const canvas = $('#waveform'),
    ratio = window.devicePixelRatio || 1,
    width = canvas.clientWidth,
    height = canvas.clientHeight;
  if (!width) return;
  canvas.width = width * ratio;
  canvas.height = height * ratio;
  const ctx = canvas.getContext('2d');
  ctx.scale(ratio, ratio);
  const peaks = state.preview?.peaks;
  const progress = activeAudioKind === 'preview' && audio.duration ? audio.currentTime / audio.duration : 0;
  ctx.clearRect(0, 0, width, height);
  if (!Array.isArray(peaks) || !peaks.length) {
    ctx.strokeStyle = '#80718f';
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(0, height / 2);
    ctx.lineTo(width, height / 2);
    ctx.stroke();
    return;
  }
  const bars = Math.floor(width / 4);
  for (let i = 0; i < bars; i++) {
    const from = Math.floor(i * peaks.length / bars),
      to = Math.max(from + 1, Math.floor((i + 1) * peaks.length / bars));
    let peak = 0;
    for (let j = from; j < Math.min(to, peaks.length); j++) {
      const value = peaks[j];
      peak = Math.max(peak, Math.abs(Array.isArray(value) ? Math.max(...value.map(Math.abs)) : Number(value) || 0));
    }
    const barHeight = Math.max(2, Math.min(1, peak) * (height - 3));
    ctx.fillStyle = i / bars <= progress ? '#c5b2de' : '#756584';
    ctx.fillRect(i * 4, (height - barHeight) / 2, 2, barHeight);
  }
}

function updateAudioUI() {
  const previewPlaying = activeAudioKind === 'preview' && !audio.paused;
  $('#preview-play').innerHTML = icon(previewPlaying ? 'pause' : 'play');
  $('#preview-play').setAttribute('aria-label', previewPlaying ? '暂停章节试听' : '播放章节试听');
  const current = activeAudioKind === 'preview' ? audio.currentTime : 0,
    duration = activeAudioKind === 'preview' && Number.isFinite(audio.duration) ? audio.duration : state.preview?.duration || 0;
  $('#audio-time').textContent = `${formatTime(current)} / ${formatTime(duration)}`;
  $('#audio-seek').value = duration ? current / duration * 1000 : 0;
  updateListening();
  drawWave();
}
async function playAudio(url, kind, clip = null, startAt = null) {
  proof?.stop();
  const safe = validMedia(url);
  if (!safe) {
    toast('音频地址无效，必须使用当前工作室的音频。');
    return;
  }
  const sameClip = (activeAudioClip?.start ?? null) === (clip?.start ?? null) && (activeAudioClip?.end ?? null) === (clip?.end ?? null);
  if (startAt === null && audio.src === safe && activeAudioKind === kind && !audio.paused && sameClip) {
    audio.pause();
    return;
  }
  if (audio.src !== safe) audio.src = safe;
  else if (!clip && activeAudioKind !== kind) audio.currentTime = 0;
  activeAudioClip = clip || null;
  if (kind !== 'preview') followPlayback(false);
  if (startAt !== null) audio.currentTime = startAt;
  else if (clip) audio.currentTime = clip.start;
  activeAudioKind = kind;
  try {
    await audio.play();
  } catch (error) {
    if (error.name !== 'AbortError') toast(`无法播放音频：${error.message}`);
  }
  updateAudioUI();
}
$('#preview-play').onclick = () => previewSource && playAudio(previewSource, 'preview');
$('#audio-seek').oninput = event => {
  if (activeAudioKind !== 'preview' && previewSource) {
    audio.src = previewSource;
    activeAudioKind = 'preview';
    activeAudioClip = null;
  }
  if (Number.isFinite(audio.duration)) audio.currentTime = Number(event.target.value) / 1000 * audio.duration;
  updateAudioUI();
};
['play', 'pause', 'timeupdate', 'seeked', 'loadedmetadata', 'ended', 'error'].forEach(name => audio.addEventListener(name, updateAudioUI));
audio.addEventListener('timeupdate', () => {
  if (activeAudioClip && audio.currentTime >= activeAudioClip.end) {
    audio.pause();
    activeAudioClip = null;
  }
});
audio.addEventListener('error', () => toast('音频暂时无法读取，请刷新生成记录后重试。'));
new ResizeObserver(() => {
  drawWave();
  resizeAllLines();
}).observe($('#workspace'));

async function generate(kind, lineId, button, generationModel = null) {
  if (operation || switchingChapter) return;
  if (!generationModel && $('#model-select').selectedOptions[0]?.disabled && $('#desktop-models-open')) {
    $('#desktop-models-open').click();
    return;
  }
  if (kind === 'line' && !state.lines.find(line => line.id === lineId)?.text.trim()) {
    toast('请先填写这句台词。');
    return;
  }
  const selected = kind === 'line' ? state.lines.filter(line => line.id === lineId) : state.lines;
  if (selected.some(line => !line.text.trim())) {
    toast('请填写或删除空白台词后再生成。');
    return;
  }
  if (state.roles.some(role => !role.name.trim())) {
    toast('请先填写角色名称。');
    return;
  }
  const lineLimit = document.documentElement.hasAttribute('data-desktop') ? 2000 : 800;
  if (selected.length > lineLimit || selected.reduce((sum, line) => sum + line.text.length, 0) > 40000) {
    notice(`单次最多生成 ${lineLimit} 句、40,000 字。可使用逐句生成处理更长章节。`);
    return;
  }
  if (selected.some(line => line.text.length > 2400 || line.direction.length > 300)) {
    notice('单句台词最多 2,400 字，演绎指令最多 300 字。请拆分过长台词后再生成。');
    return;
  }
  operation = true;
  updateStatus();
  if (button) button.disabled = true;
  const requiredRoles = new Set(selected.filter(line => /[\p{L}\p{N}]/u.test(line.text)).map(line => line.role));
  try {
    if (!await save()) return;
    if (state.voiceReview?.roles.some(role => requiredRoles.has(role.roleId) && role.status !== 'confirmed')) {
      await openVoiceReview({roleIds: [...requiredRoles], generation: {kind, lineId}});
      return;
    }
    const rev = state.rev;
    const result = await api('/api/jobs', {
      method: 'POST',
      body: JSON.stringify({
        kind,
        ...(lineId ? {
          lineId
        } : {}),
        ...(generationModel ? {generationModel} : {}),
        rev
      })
    });
    if (lineId) jobTargets.set(result.id, lineId);
    toast(kind === 'chapter' ? '本章已加入生成队列，可在生成记录中查看进度。' : '本句已加入生成队列。');
    await refreshJobs();
    schedulePoll();
  } catch (error) {
    if (error.voiceReview) {
      state.voiceReview = error.voiceReview;
      await openVoiceReview({roleIds: [...requiredRoles], generation: {kind, lineId}});
      return;
    }
    notice(`无法开始生成：${error.message}`, '', null, true);
  } finally {
    operation = false;
    if (button) button.disabled = false;
    updateStatus();
  }
}
$('#generate-chapter').onclick = () => generate('chapter');
const doneStatuses = ['done', 'completed', 'succeeded', 'success'];

function jobDone(job) {
  return doneStatuses.includes(job.status);
}

function jobActive(job) {
  return ['queued', 'running', 'pending', 'processing'].includes(job.status);
}

function formatJobMetrics(job) {
  const parts = [];
  if (Number.isFinite(job.integratedLufs)) {
    parts.push(`整体响度 ${job.integratedLufs.toFixed(1)} LUFS`);
  }
  if (Number.isFinite(job.truePeakDbtp)) {
    parts.push(`真峰值 ${job.truePeakDbtp.toFixed(1)} dBTP`);
  }
  if (typeof job.elapsed === 'number' && Number.isFinite(job.elapsed) && job.elapsed >= 0) {
    parts.push(`耗时 ${job.elapsed.toLocaleString('zh-CN', { maximumFractionDigits: 1 })} 秒`);
  }
  if (typeof job.peakMemoryMiB === 'number' && Number.isFinite(job.peakMemoryMiB) && job.peakMemoryMiB >= 0) {
    const memory = job.peakMemoryMiB >= 1024
      ? `${(job.peakMemoryMiB / 1024).toFixed(2)} GiB`
      : `${job.peakMemoryMiB.toLocaleString('zh-CN', { maximumFractionDigits: 1 })} MiB`;
    parts.push(`峰值 RSS ${memory}`);
  }
  return parts.join(' · ');
}

function jobTitle(job) {
  if (job.voiceAudition) return '声线试读';
  const sample = job.storySample;
  if (!sample) return {chapter: '整章配音', line: '单句配音', voices: '准备声线'}[job.kind] || '配音任务';
  const borrowed = sample.borrowed ? ' · 借用' + sample.voice : '';
  const emotion = feelingName(sample.emotion) + (sample.emotion && sample.emotion !== 'auto' ? ' ' + sample.intensity + '%' : '');
  return '演绎试听 · 第 ' + sample.n + ' 句 · ' + sample.speaker + borrowed + ' · ' + emotion;
}

function renderJobs() {
  $('#nav-job-count').textContent = jobs.length;
  $('#jobs-book-label').textContent = `${state.title} · ${jobs.length} 条任务记录`;
  const sorted = [...jobs].sort((a, b) => String(b.createdAt).localeCompare(String(a.createdAt)));
  $('#jobs-list').innerHTML = sorted.length ? sorted.map(job => {
    const status = jobDone(job) ? '已完成' : ({
        queued: '排队中',
        pending: '等待中',
        running: '生成中',
        processing: '处理中',
        failed: '生成失败',
        cancelled: '已取消'
      } [job.status] || job.status),
      total = Number(job.total) || 1,
      progress = Math.min(100, Math.max(0, Number(job.progress) / total * 100 || 0)),
      url = validMedia(job.url);
    return `<article class="job-card"><div class="job-symbol">${icon(job.kind==='line'?'wave':'book')}</div><div class="job-main"><strong>${escapeHTML([job.chapter, jobTitle(job)].filter(Boolean).join(' · '))}</strong><p>${job.label ? `${escapeHTML(job.label)} · ` : ''}${escapeHTML(job.createdAt?new Date(job.createdAt).toLocaleString('zh-CN'): '刚刚创建')}${job.model?` · ${escapeHTML((job.storySample?.model || job.model).toUpperCase())}`:''}${job.duration?` · 音频 ${formatTime(job.duration)}`:''}</p>${formatJobMetrics(job)?`<p class="job-measurements">${escapeHTML(formatJobMetrics(job))}</p>`:''}${job.outputError?`<p class="form-error">${escapeHTML(job.outputError)}</p>`:job.outputName?`<p class="job-measurements">已保存成品 · ${escapeHTML(job.outputName)}</p>`:''}${job.error?`<p class="form-error">${escapeHTML(typeof job.error==='string'?job.error:job.error.message||'生成失败')}</p>`:''}${jobActive(job)?`<div class="job-progress" role="progressbar" aria-label="生成进度" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.round(progress)}"><span style="width:${progress}%"></span></div>`:''}</div><span class="job-status ${job.status==='failed'?'failed':''}">${escapeHTML(status)}${jobActive(job)?` ${Number(job.progress)||0}/${total}`:''}</span>${url?`<div class="job-actions"><button class="icon-button" data-play-job="${escapeHTML(job.id)}" aria-label="试听${escapeHTML(job.storySample ? jobTitle(job) : job.label||'生成音频')}" title="试听">${icon('play')}</button><a class="icon-button" href="${escapeHTML(url)}" download="${escapeHTML(job.downloadName || state.title + ' - ' + jobTitle(job) + '.mp3')}" aria-label="下载${escapeHTML(job.storySample ? jobTitle(job) : job.label||'生成音频')}" title="下载">${icon('download')}</a></div>`:''}</article>`;
  }).join('') : `<div class="empty-state">${icon('headphones')}<p>还没有生成记录。先从一句台词开始试听。</p></div>`;
}
$('#jobs-list').onclick = event => {
  const button = event.target.closest('[data-play-job]');
  if (button) {
    const job = jobs.find(job => job.id === button.dataset.playJob);
    if (job?.url) playAudio(job.url, 'job');
  }
};
async function refreshJobs(forceLibrary = false) {
  const epoch = stateEpoch;
  const chapterId = state.chapterId;
  const revision = state.rev;
  const request = ++audioRequest;
  try {
    const remote = await api('/api/state');
    if (request !== audioRequest || epoch !== stateEpoch || switchingChapter || saving || revision !== state.rev) return;
    if ((remote.libraryId || null) !== (state.libraryId || null)) return;
    const nextJobs = remote.jobs || [];
    const voiceFailure = nextJobs.find(job => job.kind === 'voices' && job.status === 'failed' && !jobs.some(old => old.id === job.id && old.status === 'failed'));
    const jobsChanged = JSON.stringify(nextJobs) !== JSON.stringify(jobs);
    const newChapterAudio = nextJobs.some(job => job.kind === 'chapter' && jobDone(job) && job.url && !jobs.some(old => old.id === job.id && jobDone(old) && old.url === job.url));
    const versionChanged = remote.rev !== serverRevision;
    serverRevision = remote.rev;
    if (jobsChanged) {
      const outputFailure = nextJobs.find(job => job.outputError && !jobs.some(old => old.id === job.id && old.outputError));
      if (outputFailure) notice(outputFailure.outputError, '', null, true);
      jobs = nextJobs;
      renderJobs();
    }
    let previewChanged = false;
    if ((remote.chapterId || null) === (chapterId || null)) {
      if (!dirty && remote.rev === state.rev && remote.model === state.model
          && (remote.libraryId || null) === (state.libraryId || null) && 'voiceReview' in remote) {
        const reviewChanged = JSON.stringify(state.voiceReview) !== JSON.stringify(remote.voiceReview);
        state.voiceReview = remote.voiceReview;
        if (remote.roleSamples) state.roleSamples = remote.roleSamples;
        if (reviewChanged) {
          renderRoleReviewStatus();
          updateCounts();
        }
        if (currentVoiceReview()) {
          voiceReviewScope.loaded = true;
          if (voiceReviewScope.readError) {
            voiceReviewScope.readError = false;
            voiceReviewError();
          }
        }
        renderVoiceReview();
        if ($('#voice-review-dialog').open) {
          if (voiceFailure && voiceFailure.id === voiceReviewScope?.jobId) voiceReviewError(`样音生成失败：${typeof voiceFailure.error === 'string' ? voiceFailure.error : voiceFailure.error?.message || '请重试生成样音。'}`);
        }
      } else if (currentVoiceReview()) {
        voiceReviewScope.loaded = false;
        voiceReviewError('书稿或声线已在其他窗口更新，请关闭试听并重新载入后核对。');
        renderVoiceReview();
      }
      const nextPreview = remote.preview && remote.rev !== state.rev ? {...remote.preview, stale: null} : remote.preview;
      previewChanged = JSON.stringify(nextPreview) !== JSON.stringify(state.preview);
      if (previewChanged) {
        state.preview = nextPreview;
        renderPreview();
      }
      if (previewChanged || jobsChanged) updateLineAudio();
      loadChapterCues();
    }
    if (forceLibrary || versionChanged || previewChanged || newChapterAudio) await loadLibrary();
    if (!connected) connection(true);
  } catch (error) {
    if (currentVoiceReview()) {
      voiceReviewScope.loaded = false;
      voiceReviewScope.readError = true;
      voiceReviewError(`声线状态暂时无法核对：${error.message}。连接恢复后可继续。`);
      renderVoiceReview();
    }
    if (currentView === 'jobs') notice(`生成记录读取失败：${error.message}`, '重试', () => refreshJobs(), true);
  }
}

function schedulePoll() {
  clearTimeout(pollTimer);
  pollTimer = setTimeout(async () => {
    await refreshJobs();
    schedulePoll();
  }, jobs.some(jobActive) || $('#voice-review-dialog').open ? 2000 : 7000);
}
$('#refresh-jobs').onclick = () => refreshJobs(true);
window.addEventListener('focus', () => {
  if (loaded && !switchingChapter && !saving) refreshJobs(true);
});

function importError(message) {
  $('#import-error').textContent = message;
  $('#import-error').hidden = !message;
}
$('#import-open').onclick = () => {
  $('#import-dialog').showModal();
};
$('#import-cancel').onclick = () => $('#import-dialog').close();
$('#import-text').oninput = () => {
  importData = null;
  $('#import-chapter-wrap').hidden = true;
  $('#import-stats').textContent = `${$('#import-text').value.length.toLocaleString('zh-CN')} 字`;
  importError('');
};
$('#import-file').onchange = async event => {
  const file = event.target.files[0];
  if (!file) return;
  importLoading = true;
  $('#import-apply').disabled = true;
  $('#import-stats').textContent = '正在解析文件…';
  importError('');
  try {
    const result = await api(`/api/import?name=${encodeURIComponent(file.name)}`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/octet-stream'
      },
      body: file
    });
    if (!result.chapters?.length) throw new Error('文件中没有可导入的章节');
    importData = result;
    $('#import-chapter').innerHTML = result.chapters.map((chapter, index) => `<option value="${index}">${escapeHTML(chapter.name)} · ${chapter.text.length.toLocaleString('zh-CN')} 字</option>`).join('');
    $('#import-chapter-wrap').hidden = false;
    $('#import-text').value = result.chapters[0].text;
    $('#import-stats').textContent = `已解析「${result.title||file.name}」，共 ${result.chapters.length} 章`;
  } catch (error) {
    importData = null;
    importError(`导入失败：${error.message}`);
    $('#import-stats').textContent = '';
  } finally {
    importLoading = false;
    $('#import-apply').disabled = false;
  }
};
$('#import-chapter').onchange = event => {
  if (importData) $('#import-text').value = importData.chapters[Number(event.target.value)].text;
};

$('#import-apply').onclick = async () => {
  if (importLoading) return;
  const text = $('#import-text').value.trim();
  if (!text) {
    importError('请选择文件或粘贴章节文本。');
    return;
  }
  const replace = $('input[name="import-mode"]:checked').value === 'replace';
  if (replace && state.lines.length) {
    $('#import-dialog').close();
    if (!await ask('替换当前剧本？', `当前 ${state.lines.length} 句剧本会被导入内容替换，角色设置和生成记录会保留。`, '替换剧本')) {
      $('#import-dialog').showModal();
      return;
    }
  }
  if (!state.roles.length) addRole(false);
  const {
    lines,
    unassignedQuotes
  } = parseScriptText(text, state.roles, () => uid('line'));
  resetLineEditor();
  state.lines = replace ? lines : [...state.lines, ...lines];
  dialogueRole = '';
  $('#script-search').value = '';
  if (importData && replace) {
    if (!state.chapterId) {
      state.title = importData.title || state.title;
      state.chapter = importData.chapters[Number($('#import-chapter').value)]?.name || state.chapter;
    }
    if (!state.chapterId && /^[a-f0-9]{64}$/.test(importData.draftSourceId || '')) state.draftSourceId = importData.draftSourceId;
  }
  change();
  renderAll();
  setView('script');
  $('#import-dialog').close();
  toast(`已${replace?'导入':'追加'} ${lines.length} 句剧本，请检查说话人后保存。`);
  if (unassignedQuotes) {
    notice(`${unassignedQuotes} 处引文没有明确的已知说话人，已单独拆句并暂交旁白。请逐句检查并分配角色。`);
  }
};
async function editFromStory(chapterId, number) {
  if (operation || switchingChapter || document.querySelector('dialog[open]')) return false;
  if (chapterId && chapterId !== state.chapterId) await openChapter(chapterId);
  if ((state.chapterId || null) !== chapterId) return false;
  setView('script');
  if (number && state.lines[number - 1]) {
    selectedLine = state.lines[number - 1].id;
    filterDialogue('', true, selectedLine);
    const row = $('[data-line="' + CSS.escape(selectedLine) + '"]', $('#script-lines'));
    if (row) {
      $('.line-text', row).focus({preventScroll: true});
      row.scrollIntoView({block: 'center'});
    }
  } else $('#workspace').scrollIntoView({block: 'start'});
  return true;
}

// A story edit can affect multiple chapters. Keep imports, keyboard saves and
// book switches out of the short interval between the commit and its reload.
async function writeStoryScript(send) {
  if (operation || switchingChapter || dirty || saving) throw new Error('请等当前编辑保存完毕，再校对台本。');
  const book = getLoadedBookId();
  const surfaces = [$('.sidebar'), $('.topbar'), $('#workspace')];
  const before = surfaces.map(el => el.inert);
  operation = true;
  updateStatus();
  surfaces.forEach(el => { el.inert = true; });
  try {
    const result = await send();
    if (getLoadedBookId() !== book || !await loadState(true, book)) {
      throw new Error('本次校对已保存，当前界面未能重新载入。请刷新后核对，不要重复采用。');
    }
    return result;
  } finally {
    operation = false;
    surfaces.forEach((el, i) => { el.inert = before[i]; });
    updateStatus();
  }
}

const scriptContext = () => ({bookId: !loaded ? null : state.chapterId ? state.libraryId : 'draft',
    chapterId: state.chapterId || null, title: state.title, chapter: state.chapter,
    rev: state.rev, chapters: library?.chapters || [], view: currentView, lineCount: state.lines.length,
    draftId: state.chapterId ? '' : state.draftSourceId || state.title, dirty});
story = mountStory({
  api, save, ask, toast, icon, escapeHTML, writeScript: writeStoryScript, jump: editFromStory,
  context: scriptContext, refreshJobs,
  onDraftStatus: status => { reviewSave = status; updateSaveStatus(); },
  importText: () => $('#import-open').click(),
  openRoles: async chapterId => { if (await editFromStory(chapterId)) await openVoiceReview(); }
});
setView('script');
document.documentElement.setAttribute('data-editor-bound', '');
loadState();
if (document.documentElement.hasAttribute('data-desktop')) {
  const getBookChapters = () => library?.chapters || [];
  import('/desktop/desktop.js').then(module => module.mount({save, scriptContext, loadState, openChapter, activeChapterId, openVoiceReview, getLoadedBookId, refreshJobs, getBookChapters, ask, getAuditionSelection: () => ({chapterId: activeChapterId(), lineIds: state.lines.some(line => line.id === selectedLine) ? [selectedLine] : []})})).catch(() => {
    // The editor can still work. Its successful state fetch must not erase
    // this separate warning or leave the user without a way to reload tools.
    $('#desktop-unavailable').hidden = false;
    $('#retry-desktop').onclick = async () => {
      if (await save()) location.reload();
    };
  });
}

import {mountStoryView, chapterIndex, selectedScope} from './story-view.js';
import {createReview} from './story-review.js';
import {mountConnection, confirmSend, usageText} from './story-service.js';
import {confirmBatch} from './story-batch.js';
import {browseBook} from './story-outline.js';
import {briefDialog} from './story-brief.js';
import {auditionDialog} from './story-audition.js';
import {stepDialog} from './story-step.js';
import {editArcs} from './character-arcs.js';
import {dismissed} from './arc-model.js';

const $ = id => document.getElementById(id);
const pretty = number => Number(number || 0).toLocaleString('zh-CN');
const labels = {running: '分析中', pausing: '正在暂停', paused: '已暂停', failed: '分析中断', done: '分析完成'};

export function mountStory({api, context, save, ask, toast, icon, escapeHTML: esc, writeScript, jump, openRoles, importText, refreshJobs, onDraftStatus}) {
  const root = $('story-view');
  mountStoryView(root, icon);
  let scopeKey = '', catalogKey = '', status = null, result = null;
  let selected = undefined, request = 0, runTimer = 0, pending = false, hasRange = false;
  let after = null, reviewRev = null, version = '';
  let glanced = '';
  let briefToken = '';
  const current = () => context().view === 'story';
  const method = () => root.querySelector('[name="story-method"]:checked').value;
  const target = () => {
    const {bookId, chapterId, rev} = context();
    return {bookId, chapterId, rev};
  };
  const identity = () => {
    const {bookId, draftId} = context();
    return JSON.stringify([bookId, draftId || '']);
  };
  const post = (path, value) => api('/api/story/' + path, {method: 'POST', body: JSON.stringify(value),
    bookId: context().bookId, signal: AbortSignal.timeout(path === 'check'
      ? (status?.profile?.managedReader ? 165000 : status?.profile?.compact ? 65000 : 30000)
      : path === 'arc-suggest' ? 650000 : 120000)});

  function problem(message = '') {
    const notice = $('story-alert');
    notice.replaceChildren();
    notice.hidden = !message;
    if (!message) return;
    notice.textContent = message;
    if (current()) notice.scrollIntoView({block: 'nearest'});
  }

  function empty(title = '', message = '', action = '', callback = null) {
    const el = $('story-wait');
    el.hidden = !title;
    el.replaceChildren();
    if (!title) return;
    const heading = document.createElement('strong');
    heading.textContent = title;
    const copy = document.createElement('p');
    copy.textContent = message;
    el.append(heading);
    if (message) el.append(copy);
    if (action && callback) {
      const button = document.createElement('button');
      button.className = 'button';
      button.textContent = action;
      button.onclick = callback;
      el.append(button);
    }
  }

  const connection = mountConnection({getStatus: () => status, post, ask, updateProfile: profile => {
    if (!status) return;
    status.profile = profile;
    root.querySelector('[name="story-method"][value="' + (profile.configured ? 'api' : 'rules') + '"]').checked = true;
    controls();
  }});
  const review = createReview({escapeHTML: esc, icon, ask, toast, onDraftStatus,
    onCharacter: id => openArcs(id),
    onRecast: (report, rows) => post('recast', {...target(), reviewChapterId: report.chapterId,
      proposalId: report.meta.id, arcToken: report.arcToken, rows}),
    onAudition: document.documentElement.hasAttribute('data-desktop') ?
      (report, n) => work(() => rehearse(report, n)) : null,
    putDraft: (report, payload) => {
      const anchor = target();
      if (anchor.bookId !== report.bookId || anchor.rev !== report.rev || scopeKey !== identity()) {
        throw new Error('台本版本已变化，请先导出核对记录，再重新载入。');
      }
      return post('draft', {...anchor, ...payload});
    },
    reloadDraft: report => work(async () => {
      if (report !== result) return;
      await refresh({force: true, discard: true});
    }),
    onApply: items => work(() => apply(items)), onJump: (id, n) => jump(id, n), onExplore: explore, onReanalyze: reanalyze});

  async function rehearse(report, n) {
    const anchor = target();
    const same = () => current() && result === report && !context().dirty && scopeKey === identity() &&
      anchor.bookId === report.bookId && report.rev === anchor.rev &&
      JSON.stringify(anchor) === JSON.stringify(target());
    if (!same()) throw new Error('台本或作品已更新，请重新打开要试听的句子。');
    const item = {...anchor, reviewChapterId: report.chapterId, proposalId: report.meta.id,
      latestId: report.latestId, draftToken: review.token(), arcToken: report.arcToken, n};
    const spec = await post('audition-options', item);
    if (!same()) return;
    const next = await auditionDialog({n, spec, icon, current: same, refreshJobs,
      submit: choices => post('audition', {...item, ...choices}),
      fetchJob: id => api('/api/jobs/' + encodeURIComponent(id), {bookId: anchor.bookId})});
    if (next === 'prepare' && same()) await openRoles(report.chapterId);
  }

  function reset() {
    clearTimeout(runTimer);
    request++;
    scopeKey = identity();
    selected = undefined;
    glanced = '';
    $('chapter-story-label').textContent = '分析本章';
    version = '';
    $('story-versions').hidden = $('story-version-note').hidden = true;
    status = result = after = null;
    briefToken = '';
    $('brief-dialog')?.close();
    catalogKey = '';
    hasRange = false;
    $('story-scope').value = 'current';
    $('story-parts').value = '16';
    $('story-skip').checked = true;
    $('story-find-start').value = $('story-find-end').value = '';
    root.querySelector('[name="story-method"][value="rules"]').checked = true;
    $('story-chapter').replaceChildren();
    $('nav-story-count').hidden = true;
    $('story-queue').hidden = $('story-results-bar').hidden = $('story-after').hidden = true;
    for (const id of ['story-confirm', 'story-profile-dialog']) if ($(id).open) $(id).close();
    problem();
    review.clear();
  }

  function chooseRange(id) {
    const {chapters, chapterId} = context();
    const signature = JSON.stringify(chapters.map(row => [row.id, row.name, row.chapterNumber]));
    if (signature !== catalogKey) {
      const prior = [$('story-range-start').value, $('story-range-end').value];
      const markup = chapters.map((row, i) => `<option value="${esc(row.id)}">${i + 1} · ${esc(row.name)}</option>`).join('');
      for (const [index, boundary] of ['start', 'end'].entries()) {
        const select = $('story-range-' + boundary);
        select.innerHTML = markup;
        select.value = chapters.some(row => row.id === prior[index]) ? prior[index] : chapterId;
      }
      catalogKey = signature;
    }
    if (id || !hasRange) {
      $('story-range-start').value = $('story-range-end').value = id || chapterId || '';
      $('story-find-start').value = $('story-find-end').value = '';
    }
    for (const option of $('story-scope').options) option.disabled = option.value !== 'current' && (!chapterId || !chapters.length);
    if (!chapterId || !chapters.length) $('story-scope').value = 'current';
  }

  function searchEndpoint(boundary) {
    const input = $('story-find-' + boundary);
    const text = input.value.trim().toLowerCase();
    if (!text) return;
    $('story-range-' + boundary).selectedIndex = chapterIndex(context().chapters, text);
    hasRange = true;
    controls();
  }

  function scope() {
    return selectedScope($('story-scope').value, $('story-range-start'), $('story-range-end'));
  }

  function reanalyze(chapterId) {
    if (chapterId && chapterId !== context().chapterId) {
      $('story-scope').value = 'range';
      hasRange = true;
      chooseRange(chapterId);
    } else $('story-scope').value = 'current';
    $('story-skip').checked = false;
    controls();
    $('story-form').scrollIntoView({block: 'nearest'});
    $('story-plan').focus({preventScroll: true});
  }

  function controls() {
    const ctx = context();
    const service = status?.profile;
    const llm = method() === 'api';
    const enabled = !!ctx.bookId && !!status && !pending;
    const range = $('story-scope').value === 'range';
    $('story-source').textContent = `${ctx.chapter || '自由剧本'} · ${pretty(ctx.lineCount)} 句${ctx.dirty ? ' · 有未保存修改' : ''}`;
    $('story-options').disabled = !enabled || !!status?.active;
    $('story-profile-open').disabled = !enabled;
    $('story-arcs').disabled = !enabled;
    const people = status?.arcSettings?.count || 0;
    $('story-arc-count').hidden = !people;
    $('story-arc-count').textContent = people ? String(people) : '';
    $('story-outline').disabled = !enabled;
    $('story-outline').hidden = !status?.chapters?.length;
    $('story-refresh').disabled = pending;
    $('story-parts-label').hidden = !llm || !!service?.compact;
    const brief = status?.brief;
    if (briefToken && briefToken !== brief?.token) briefToken = '';
    $('story-brief').hidden = !llm;
    $('story-brief-open').textContent = brief?.enabled ? `本书说明 · ${brief.style} · ${brief.characters} 字` : '添加本书说明';
    $('story-brief-label').hidden = !brief?.enabled;
    $('story-brief-check').checked = !!briefToken;
    $('story-range').hidden = !range;
    $('story-plan').querySelector('span').textContent = !llm ? '开始初分' : !service?.configured
      ? '设置分析服务' : service.managedReader ? '核对本机分析范围' : '核对发送范围';
    const rangeInfo = range ? `将分析 ${Math.max(0, $('story-range-end').selectedIndex - $('story-range-start').selectedIndex + 1)} 章。` : '';
    const explanation = !llm ? '在本机提取线索，标注说话人和语气。不会发送正文。'
      : service?.managedReader ? `${service.model} · 仅在本机运行，结束后释放内存。`
      : service?.configured ? `${service.model} · ${service.destination}  ｜ 确认范围后才发送正文。`
      : service?.error || '接入兼容服务后，可分析情节、人物关系、内心和演绎。';
    $('story-method-copy').textContent = rangeInfo + explanation + (llm && service?.compact ? ' 本机精简，每段最多 4 句。' : '');
    $('story-refresh').title = '刷新本书分析记录';
    $('story-go-roles').disabled = pending;
    $('story-review').inert = pending;
    review.setRunning(!!status?.active);
    const locked = !!status?.active || pending;
    $('story-undo').disabled = $('story-batch').disabled = locked;
    $('story-chapter').disabled = $('story-locate').disabled = pending;
    $('story-version').disabled = $('story-latest').disabled = pending;
    if ($('story-profile-dialog').open) connection.render();
  }

  function indicators(info) {
    const job = info?.job;
    const hasResult = info?.chapters?.some(item => item.chapterId === context().chapterId) ?? info?.currentResult;
    $('chapter-story-label').textContent = hasResult ? '核对本章' : '分析本章';
    $('script-analyze').title = hasResult ? '打开本章最近一次分析结果' : '识别本章的说话人、情节和人物语气';
    $('nav-story-count').hidden = !job;
    if (!job) return;
    $('nav-story-count').dataset.phase = job.status;
    $('nav-story-count').title = job.currentTitle || '';
    const percentage = Math.min(100, Math.floor(job.completedParts / Math.max(1, job.parts) * 100));
    $('nav-story-count').textContent = info.active ? percentage + '%' : job.status === 'done'
      ? `${job.completed} 章` : job.status === 'failed' ? '中断' : '暂停';
  }

  function queue() {
    const job = status?.job;
    $('story-queue').hidden = !job;
    indicators(status);
    if (!job) return;
    // Put the recovery controls first in both reading order and tab order.
    // Move the form instead of the live region so retry inputs keep focus.
    const form = $('story-form'), progress = $('story-queue');
    const interrupted = job.status === 'failed' || job.status === 'paused';
    if (interrupted && progress.previousElementSibling === form) progress.after(form);
    if (!interrupted && form.previousElementSibling === progress) progress.before(form);
    const finished = job.status === 'done';
    const completedRange = job.total > 1 ? [job.first, job.last].filter(Boolean).join(' 至 ') : job.first;
    const sampled = !status.active && !finished && job.stepResult;
    $('story-run-state').textContent = job.waitingForVoice ? '等待配音结束' :
      job.limitReached && job.status === 'paused' ? '达到上限，已暂停' :
      sampled && job.status === 'paused' ? '试制完成，已暂停' : job.stepOnly && status.active ? '正在试制一段' : labels[job.status] || '制本任务';
    const partial = !status.active && !finished && job.method === 'api' && job.currentPart > 0;
    $('story-step-open').hidden = !sampled && !partial;
    $('story-step-open').textContent = sampled ? '查看试制结果' : '查看已存分段';
    $('story-step-open').disabled = pending;
    $('story-run-detail').textContent = [
      finished ? completedRange : job.currentTitle, `${job.completed} / ${job.total} 章`,
      job.method === 'api' && `${job.completedParts} / ${job.parts} 段`,
      job.requestLimit && `本轮 ${job.limitUsed} / ${job.requestLimit} 次`,
      job.waitingForVoice && '已让出内存，配音完成后自动继续',
      !finished && job.method === 'api' && job.nextLine && `第 ${job.nextLine} 句起`,
      job.localParts && `本机初分 ${job.localParts} 段待核`,
      job.skipped && '跳过 ' + job.skipped + ' 章', job.status === 'pausing' && '当前分段完成后暂停'
    ].filter(Boolean).join(' · ');
    const usage = usageText(job);
    const totals = $('story-usage');
    totals.hidden = !usage;
    if (totals.dataset.run !== job.id) {
      totals.open = false;
      totals.dataset.run = job.id;
    }
    $('story-usage-title').textContent = usage?.title || '';
    $('story-usage-info').textContent = usage?.info || '';
    $('story-progress').max = Math.max(1, job.parts);
    $('story-progress').value = job.completedParts;
    $('story-run-error').textContent = job.error || '';
    $('story-run-error').hidden = !job.error;
    $('story-pause').hidden = !status.active;
    $('story-pause').disabled = pending || job.status === 'pausing';
    $('story-resume').hidden = status.active || finished;
    $('story-resume').disabled = pending;
    const retry = $('story-retry');
    retry.hidden = status.active || finished || job.method !== 'api';
    if (retry.hidden) delete retry.dataset.version;
    else {
      const key = [job.id,job.status,job.completedParts,job.chunkLines].join('/');
      const size = $('story-retry-size');
      const local = $('story-retry-local');
      if (key !== retry.dataset.version) {
        retry.dataset.version = key;
        const choices = [job.chunkLines, ...[24, 16, 12, 8, 4, 2, 1].filter(n => n < job.chunkLines)];
        size.replaceChildren(...choices.map((n, index) =>
          new Option(`${n} 句${index ? '' : ' · 保持当前'}`, String(n))));
        local.checked = false;
      }
      size.disabled = local.disabled = pending;
      $('story-retry-local-option').hidden = job.status !== 'failed' || job.nextLine === null;
    }
    $('story-queue').dataset.phase = job.status;
  }

  function arrange() {
    const ctx = context();
    const list = status.chapters || [];
    const order = new Map(ctx.chapters.map((c, index) => [c.id, index]));
    list.sort((a, b) => (order.get(a.chapterId) ?? 0) - (order.get(b.chapterId) ?? 0));
    const entry = id => list.some(row => row.chapterId === id);
    if (selected === undefined || selected !== ctx.chapterId && !entry(selected)) {
      version = '';
      selected = entry(ctx.chapterId) || !list.length ? ctx.chapterId : list[0].chapterId;
    }
    $('story-results-bar').hidden = !list.length && !status.undo;
    $('story-chapter').innerHTML = list.map(item => {
      const prefix = item.chapterId === ctx.chapterId ? '当前 · ' : '';
      return `<option value="${esc(item.chapterId || '')}">${prefix}${esc(item.title || '自由剧本')}（已核 ${item.applied}/${item.lineCount}）</option>`;
    }).join('');
    if (list.length && selected === ctx.chapterId && !entry(ctx.chapterId)) {
      $('story-chapter').add(new Option(`当前 · ${ctx.chapter}（未分析）`, ctx.chapterId || ''), 0);
    }
    $('story-chapter').value = selected || '';
    $('story-locate').hidden = selected === ctx.chapterId;
    $('story-undo').hidden = !status.undo;
    $('story-batch').hidden = !!version || list.length < 2 || !list.some(item => item.applied < item.lineCount);
    $('story-after').hidden = !after || selected !== after.chapterId;
    $('story-after-summary').textContent = after?.text || '';
    $('story-go-roles').hidden = !after?.newRoles;
  }

  function displayVersions(report) {
    const versions = report?.versions || [];
    $('story-versions').hidden = versions.length < 2;
    $('story-version').innerHTML = versions.map((item, idx) => {
      const name = item.method === 'api' ? item.model : '本机初分';
      const date = new Date(item.createdAt);
      const at = Number.isFinite(+date) ? date.toLocaleString('zh-CN', {hour12: false, month:'2-digit',
        day:'2-digit', hour:'2-digit', minute:'2-digit', second:'2-digit'}) : '';
      const label = (idx === 0 ? '最新' : '前 ' + idx + ' 次') + ' · ' + name + ' · ' + at;
      return `<option value="${idx ? esc(item.id) : ''}">${esc(label)}</option>`;
    }).join('');
    $('story-version').value = version;
    const notes = [];
    if (version) notes.push('正在查看历史分析，仅采用这次选中的句子。');
    if (report?.editedCount) notes.push(`分析后有 ${pretty(report.editedCount)} 句改过，已从自动选择中排除。`);
    $('story-version-note').hidden = !notes.length;
    $('story-version-info').textContent = notes.join(' ');
    $('story-latest').hidden = !version;
  }

  async function readReview(sequence, force = false, discard = false) {
    const id = selected;
    const ctx = context();
    const exists = status.chapters.find(item => item.chapterId === id);
    const same = result?.available && !result.stale && result.chapterId === id && exists &&
      result.latestId === exists.id && result.meta.id === (version || exists.id) && reviewRev === status.rev &&
      result.arcToken === status.arcSettings?.token;
    if (!force && same) return;
    if (review.unsaved() && !discard) {
      const saved = await review.flush();
      if (sequence !== request) return;
      if (!saved) {
        selected = result?.chapterId;
        version = result?.meta?.id === result?.latestId ? '' : result?.meta?.id || '';
        arrange();
        displayVersions(result);
        throw new Error('核对草稿尚未保存，请先处理草稿提示。');
      }
    }
    $('story-export').hidden = true;
    if (!exists) {
      result = null;
      displayVersions(null);
      review.mount(null);
      if (!ctx.lineCount && !ctx.chapterId) {
        empty('先准备一段正文', '导入 TXT、EPUB 或粘贴一段小说，保存后即可分析。', '导入文本', importText);
      } else if (status.active) {
        empty(status.job?.stepOnly ? '正在试制一段' : '正在分析首章',
          status.job?.stepOnly ? '完成这一段后会自动暂停。' : '每完成一章就会保留结果。可以切回剧本，稍后再来核对。');
      } else if (status.job?.stepResult && !status.job.stepResult.proposalId) {
        empty('已保存本段试制结果', '点击「查看试制结果」核对原文和建议。整章分析完成后，可以逐句修改和采用。');
      } else if (status.job?.currentPart && status.job.method === 'api') {
        const job = status.job;
        const next = job.nextLine ? `下次从第 ${job.nextLine} 句继续。` : '下次继续时会整理为整章。';
        empty(`${job.currentTitle} · 已存 ${job.currentPart} 段`,
          next + '现在可以查看已存分段。整章完成后，可逐句修改和采用。');
      } else if (status.job && ['paused', 'failed'].includes(status.job.status)) {
        empty('制本任务已停下', '可在上方核对剩余范围，再继续分析。完整章节会自动出现在这里。');
      } else if (status.chapters.length && ctx.chapterId === selected) {
        const prior = status.chapters.find(item => item.chapterId === status.job?.lastChapterId);
        empty('当前章还没有分析结果', '上方可选择分析方式。其他章节的结果仍保留在「查看结果」中。',
          prior ? '核对上次完成的章节' : '', () => {
            selected = prior.chapterId;
            version = '';
            refresh();
            $('story-chapter').focus();
          });
      } else {
        empty('从当前章节开始', '本机初分适合先理清旁白和对白。API 深读会给出人物意图、情节依据和演绎指令。采用前不会改动剧本。',
          '查看当前剧本', () => jump(ctx.chapterId));
      }
      return;
    }
    const query = new URLSearchParams();
    if (id) query.set('chapterId', id);
    if (version) query.set('proposalId', version);
    if (!discard && (result?.chapterId !== id || result?.meta?.id !== (version || exists.id))) {
      review.mount(null);
      displayVersions(null);
      result = null;
      empty('正在读取候选台本…');
    }
    const next = await api('/api/story/review' + (query.size ? '?' + query : ''));
    if (sequence !== request || ctx.bookId !== context().bookId || scopeKey !== identity() || id !== selected) return;
    if (next.bookId !== ctx.bookId || next.chapterId !== id) throw new Error('作品或章节已变化，请重新载入。');
    if (review.unsaved() && !discard) {
      $('story-export').hidden = false;
      return;
    }
    result = next;
    reviewRev = status.rev;
    displayVersions(next);
    if (next.stale || !next.available) {
      review.mount(null);
      empty('原台本有新修改', '已保留你的编辑。本章建议与当前台词不再完全对应，请换一个版本或重新分析。',
        '重新分析本章', () => reanalyze(id));
      return;
    }
    empty();
    review.mount(next);
    $('story-export').hidden = false;
  }

  function schedule() {
    clearTimeout(runTimer);
    if (!status?.active) return;
    runTimer = setTimeout(() => refresh({compact: true}), document.hidden ? 4500 : 1250);
  }

  async function refresh({compact = false, showLast = false, force = false, discard = false} = {}) {
    if (scopeKey !== identity()) reset();
    if (!context().bookId) return;
    const sequence = ++request;
    const key = scopeKey;
    const {chapterId, bookId} = context();
    try {
      const next = await api('/api/story/status' + (compact ? '?compact=1' : ''));
      if (sequence !== request || key !== identity() || chapterId !== context().chapterId) return;
      if (next.bookId !== bookId || next.chapterId !== chapterId) throw new Error('作品已切换，请重新载入再核对。');
      const previous = status?.job;
      if (compact && (!next.active || next.job?.completed !== previous?.completed)) {
        return refresh({showLast: !previous?.completed || !next.active});
      }
      status = compact ? {...status, ...next} : next;
      queue();
      schedule();
      if (!current() || compact) return;
      problem();
      chooseRange();
      if (showLast && status.job && 'lastChapterId' in status.job) {
        const candidates = status.chapters.filter(c => c.runId === status.job.id);
        if (candidates.length && !candidates.some(c => c.chapterId === selected)) {
          selected = candidates.find(c => c.chapterId === chapterId)?.chapterId ?? candidates[0].chapterId;
        }
      }
      arrange();
      controls();
      await readReview(sequence, force, discard);
    } catch (error) {
      if (sequence !== request || key !== identity()) return;
      if (result?.available && !result.stale) $('story-export').hidden = false;
      problem(error.message);
      if (!status) empty('暂时无法载入分析记录', '脚本编辑仍可使用。', '重新连接', () => refresh());
      schedule();
    }
  }

  async function work(fn) {
    if (pending) return;
    pending = true;
    const key = scopeKey;
    problem();
    controls();
    queue();
    try { await fn(); }
    catch (error) {
      if (key === identity()) {
        if (error.status === 409 && current()) await refresh();
        problem(error.message);
      }
    } finally {
      pending = false;
      controls();
      queue();
      schedule();
    }
  }

  async function ensureSaved() {
    if (context().dirty && !await ask('先保存当前编辑？', '分析和采用都以已保存的剧本为准。请核对刚才修改的文字和角色。', '保存并继续')) return false;
    if (!await save()) return false;
    if (!current() || context().dirty || scopeKey !== identity()) throw new Error('剧本已变化，请重新核对。');
    return true;
  }

  let editingArcs = false;
  async function openArcs(initial) {
    if (editingArcs || pending || !context().bookId) return;
    editingArcs = true;
    try {
      if (context().dirty && !await ask('先保存当前编辑？', '人物设定以已保存的剧本和角色为准。', '保存并继续')) return;
      if (!await save()) return;
      const key = identity(), anchor = target();
      const same = () => key === identity() && JSON.stringify(anchor) === JSON.stringify(target()) && !context().dirty;
      if (scopeKey !== key) reset();
      const [book, info] = await Promise.all([post('arcs', anchor), api('/api/story/status')]);
      if (!same() || info.bookId !== anchor.bookId || info.chapterId !== anchor.chapterId) throw new Error('作品已变化，请重新打开人物设定。');
      status = info;
      const active = current() && result?.available && !result.stale && result.bookId === anchor.bookId ? result : null;
      const changed = await editArcs({book, initial, title: context().title, icon, ask, esc,
        chapter: active?.chapterId || anchor.chapterId || '', suggested: active?.characters || [],
        service: () => status?.profile || {},
        configure: () => {
          connection.open();
          return dismissed($('story-profile-dialog'));
        },
        post: async (path, values) => {
          if (!same()) throw new Error('作品或原文有变化，请重新打开人物设定。');
          const value = await post(path, {...anchor, ...values});
          if (!same()) throw new Error('作品或原文有变化，请重新打开人物设定。');
          return value;
        }
      });
      if (same() && changed) {
        await refresh({force: true});
        if (!current()) toast('人物设定已更新，正式台本和声线保持不变。');
      }
    } catch (error) {
      if (current()) problem(error.message);
      else toast(error.message);
    } finally { editingArcs = false; }
  }

  async function openBrief() {
    const anchor = target();
    const same = () => current() && scopeKey === identity() && JSON.stringify(anchor) === JSON.stringify(target());
    const saved = await post('brief', anchor);
    if (!same()) return;
    const paused = !!status.job?.briefId && status.job.status !== 'done';
    const {summary, chosen} = await briefDialog({
      title: context().title, saved, paused, icon, ask,
      write: values => {
        if (!same()) throw new Error('已切换作品，请保留输入并重新打开。');
        return post('brief', {...anchor, ...values});
      }
    });
    if (!same()) return;
    status.brief = summary;
    if (chosen !== undefined) {
      briefToken = chosen ? summary.token : '';
      toast(chosen ? '本次分析会附带这份说明，可在确认前取消。' :
        summary.enabled ? '已保存在本书，本次分析不附带。' : '已清空本书制本说明。');
    }
  }

  async function launch(resume = false) {
    const service = status?.profile;
    const job = status?.job;
    const useApi = (resume ? job.method : method()) === 'api';
    if (useApi && (!service?.configured || resume && job.profileId !== service.profileId)) {
      connection.open();
      if (resume) problem('请恢复这次分析使用的服务、模型与 JSON 设置。原服务为 ' + job.destination + ' · ' + job.model + '。');
      return;
    }
    if (!await ensureSaved()) return;
    const anchor = target();
    const profileId = useApi ? service.profileId : '';
    if (!resume && job && ['paused','failed'].includes(job.status)) {
      if (!await ask('改为开始新的制本任务？', '新任务将接替本书当前的续跑入口。已完成章节和采用过的台本会保留，未完成章节需要重新分析。', '开始新任务')) return;
    }
    let plan;
    if (resume) {
      plan = useApi ? await post('replan', {...anchor, runId: job.id, profileId,
        chunkLines: Number($('story-retry-size').value),
        localOnce: !$('story-retry-local-option').hidden && $('story-retry-local').checked
      }) : job;
    } else {
      plan = await post('plan', {
        ...anchor, method: method(), ...scope(), profileId, skipExisting: $('story-skip').checked,
        ...(useApi && briefToken ? {briefToken} : {}),
        chunkLines: service?.compact && useApi ? 4 : Number($('story-parts').value)
      });
    }
    if (!current() || JSON.stringify(anchor) !== JSON.stringify(target())) return;
    const confirmation = useApi || resume ? await confirmSend(plan, resume) : {choice: 'accept'};
    if (!confirmation) return;
    const {choice, requestLimit} = confirmation;
    if (!current() || JSON.stringify(anchor) !== JSON.stringify(target()) || context().dirty) {
      throw new Error('预览后剧本有变化，请重新核算。');
    }
    const started = await post(resume ? 'resume' : 'start', {
      ...(useApi ? {stepOnly: choice === 'step', requestLimit} : {}),
      ...(choice === 'step' ? {requestKey: plan.stepPreview.requestKey} : {}),
      ...anchor, profileId, shareText: useApi, ...(resume ? {runId: plan.id} : {planId: plan.planId}),
      ...(plan.briefId ? {briefId: plan.briefId} : {}),
      ...(plan.retryPlanId ? {retryPlanId: plan.retryPlanId} : {})
    });
    if (scopeKey !== identity()) return;
    after = null;
    version = '';
    if (useApi) briefToken = '';
    status = {...status, active: true, job: started};
    $('story-skip').checked = true;
    queue();
    await refresh({showLast: true});
  }

  async function apply(items, arcToken = result?.arcToken) {
    if (!await ensureSaved()) return;
    if (status.active) throw new Error('请先暂停分析，或等本次分析完成后再采用。');
    for (const item of items) if (item.rows) {
      if (item.proposalId !== result?.meta?.id) throw new Error('候选版本已切换，请重新核对。');
      item.draftToken = review.token();
    }
    const answer = await writeScript(() => post('apply', {...target(), items, arcToken}));
    if (!answer) return;
    const roles = answer.newRoles.length;
    after = {chapterId: selected, newRoles: roles, text:
      `已核对 ${pretty(answer.selected)} 句，更新 ${pretty(answer.changed)} 句${roles ? '，新增 ' + roles + ' 位角色' : ''}。原文与成片已保留。`};
    toast(after.text);
    await refresh();
  }

  async function explore(initial = '') {
    let selectedItem = null;
    await work(async () => {
      if (!await review.flush()) throw new Error('请先处理未保存的核对草稿。');
      const anchor = target();
      const chosen = await browseBook({initial, title: context().title, icon, esc,
        load: query => post('outline', {...anchor, ...query})});
      if (!chosen || !current() || JSON.stringify(anchor) !== JSON.stringify(target())) return;
      if (chosen.retry) {
        reanalyze(chosen.row.chapterId);
        return;
      }
      selected = chosen.row.chapterId;
      const newest = status.chapters.find(c => c.chapterId === selected)?.id;
      version = newest === chosen.row.proposalId ? '' : chosen.row.proposalId;
      await refresh();
      selectedItem = chosen;
    });
    if (!current() || !selectedItem) return;
    if (!review.seek(selectedItem.row, selectedItem.person)) {
      problem('对应版本已变化。请重新打开全书情节，核对最新结果。');
    }
  }

  async function batch() {
    if (!await ensureSaved()) return;
    const anchor = target();
    const arcToken = status.arcSettings?.token;
    const chosen = await confirmBatch({
      summaries: status.chapters, chapters: context().chapters, runId: status.job?.id, icon, esc,
      load: items => post('batch-preview', {...anchor, items, arcToken})
    });
    if (!chosen) return;
    if (!current() || JSON.stringify(anchor) !== JSON.stringify(target()) || context().dirty) {
      throw new Error('预览后剧本有变化，请重新核对要采用的章节。');
    }
    await apply(chosen, arcToken);
  }
  async function undo() {
    const info = status.undo;
    if (!info || !await ensureSaved()) return;
    if (!await ask('撤销上次采用？',
      `恢复上次校对的 ${info.chapters} 章、${info.lines} 句。若这些章节后来又被编辑，将停止撤销，保留新修改。录音和已有成片不变。`,
      '撤销采用')) return;
    const answer = await writeScript(() => post('undo', {...target(), editionId: info.id}));
    if (!answer) return;
    after = null;
    review.clear();
    result = null;
    toast(`已撤销 ${answer.chapters} 章的校对。`);
    await refresh();
  }

  function exportScript() {
    const payload = review.exportData();
    if (!payload) return;
    const link = document.createElement('a');
    const content = {book: context().title, ...payload};
    const url = URL.createObjectURL(new Blob([JSON.stringify(content, null, 2)], {type: 'application/json'}));
    link.href = url;
    link.download = (content.book + '-' + content.chapter).replace(/[<>:"/\\|?*\u0000-\u001f]/g, '_').slice(0, 125) + '-校对台本.json';
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 30000);
    toast('已准备当前章的原句、情节和逐句建议，文件不含密钥或音频。');
  }

  $('story-form').onsubmit = event => { event.preventDefault(); work(() => launch()); };
  $('story-brief-open').onclick = () => work(openBrief);
  $('story-arcs').onclick = () => openArcs();
  $('story-options').addEventListener('change', event => {
    if (event.target.id === 'story-brief-check') briefToken = event.target.checked ? status.brief.token : '';
    if (event.target.id.startsWith('story-range-')) {
      hasRange = true;
      $('story-find-' + event.target.id.slice(12)).value = '';
    }
    controls();
  });
  for (const boundary of ['start','end']) $('story-find-' + boundary).oninput = () => searchEndpoint(boundary);
  $('story-refresh').onclick = () => work(() => refresh({force: true}));
  $('story-pause').onclick = () => work(async () => {
    await post('pause', {...target(), runId: status.job.id});
    await refresh();
  });
  $('story-resume').onclick = () => work(() => launch(true));
  $('story-step-open').onclick = () => work(async () => {
    const anchor = target(), job = status.job;
    const same = () => current() && scopeKey === identity() && JSON.stringify(anchor) === JSON.stringify(target());
    const read = partNumber => post('step-result', {...anchor, runId: job.id, completedParts: job.completedParts, partNumber});
    const result = await read(job.stepResult ? undefined : job.currentPart);
    if (!same()) return;
    const choice = await stepDialog(result, icon, read);
    if (!same()) return;
    if (choice === 'continue') await launch(true);
    else if (choice === 'review' && result.proposalId) {
      selected = result.chapterId;
      version = result.proposalId;
      await refresh({force: true});
      $('story-results-bar').scrollIntoView({block: 'start'});
    }
  });
  $('story-chapter').onchange = () => { selected = $('story-chapter').value || null; version = ''; refresh(); };
  $('story-version').onchange = () => { version = $('story-version').value; refresh(); };
  $('story-latest').onclick = () => { version = ''; refresh(); };
  $('story-locate').onclick = () => {
    const active = context().chapterId;
    selected = active;
    version = '';
    if (!status.chapters.some(row => row.chapterId === active)) {
      $('story-scope').value = 'current';
      controls();
      $('story-plan').focus();
      toast('当前章还没有分析结果。请在上方选择分析方式。');
    }
    refresh();
  };
  $('story-batch').onclick = () => work(batch);
  $('story-outline').onclick = () => explore();
  $('story-undo').onclick = () => work(undo);
  $('story-export').onclick = exportScript;
  $('story-go-script').onclick = () => jump(selected);
  $('story-go-roles').onclick = () => openRoles(selected);
  window.addEventListener('pagehide', () => clearTimeout(runTimer));
  document.addEventListener('visibilitychange', () => { if (document.hidden) review.flush(); });
  window.addEventListener('airead:catalog-changed', () => { if (current() && scopeKey === identity()) chooseRange(); });

  // Restore the navigation badge at launch without fetching a full book
  // index, selecting a service, resuming a job or opening a draft.
  async function glimpse() {
    const ctx = context();
    if (!ctx.bookId || ctx.view !== 'script' || pending) return;
    const key = JSON.stringify([scopeKey, ctx.chapterId]);
    if (glanced === key) return;
    glanced = key;
    $('chapter-story-label').textContent = '分析本章';
    const before = request;
    try {
      const value = await api('/api/story/status?compact=1');
      if (request !== before || key !== glanced || current() || value.bookId !== context().bookId ||
          value.chapterId !== context().chapterId) return;
      indicators(value);
      if (value.active) {
        clearTimeout(runTimer);
        runTimer = setTimeout(() => refresh({compact: true}), 1250);
      }
    } catch {
      if (glanced === key) glanced = '';
    }
  }

  function enter(fromChapter = false) {
    if (scopeKey !== identity()) reset();
    if (!current()) { review.flush(); glimpse(); return; }
    glanced = '';
    if (fromChapter || status && status.chapterId !== context().chapterId) {
      selected = context().chapterId;
      version = '';
      $('story-scope').value = 'current';
    }
    controls();
    if (!pending) refresh();
  }
  return {enter, reset, openArcs, flush: review.flush, unsaved: review.unsaved};
}

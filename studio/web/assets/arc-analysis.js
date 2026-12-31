import {chapterField, chapterPicker, chapterReady} from './arc-chapters.js';
import {mergeChecked, samePoint, signed, recovery, dismissed} from './arc-model.js';
import {feelingName} from './acting.js';

const passage = r => r.contextN > r.n ? r.quote + r.context : r.context + r.quote;

function profileSummary(kind, row) {
  const mood = row.emotion === 'inherit' ? '沿用语气' : feelingName(row.emotion);
  if (kind === 'base') {
    return [row.temperament, mood, '外露上限 ' + row.expression + '%', '敏感度 ' + row.sensitivity + '%',
      '语调起伏 ' + row.variation + '%', recovery.find(([id]) => id === row.recovery)?.[1], row.direction].filter(Boolean).join(' · ');
  }
  return [row.label, kind === 'links' ? '外露上限 ' + signed(row.delta) :
    (row.transition === 'smooth' ? '渐变至 ' : '突变至 ') + row.expression + '%', mood, row.direction].filter(Boolean).join(' · ');
}

function advice(plan, data, profile, hasBase, esc) {
  const rows = [];
  function add(kind, row, id, existing) {
    const evidence = plan.samples.find(r => r.digest === row.evidence.digest);
    const head = kind === 'base' ? '人物底色' : kind === 'nodes' ? '成长节点' : '对 ' + row.target;
    const from = kind === 'base' ? '' : ' · ' + evidence.title + ' 起';
    rows.push(`<label class="arc-suggestion">
        <input type="checkbox" data-suggestion="${id}" ${existing ? '' : 'checked'} aria-label="选用${esc(head + from)}">
        <span><strong><span class="arc-suggestion-kind">${existing ? '替换' : '新增'}</span> ${esc(head + from)}</strong>
          <span>${esc(profileSummary(kind, row))}</span>
          ${existing ? `<span class="arc-replace">勾选后替换原设定 · ${esc(profileSummary(kind, existing))}</span>` : ''}
          <span class="arc-citation">依据 · ${esc(evidence.title)} · 第 ${evidence.n} 句 · ${esc(evidence.kind)}</span>
          <q>${esc(passage(evidence))}</q>
        </span></label>`);
  }
  add('base', data.base, 'base', hasBase && profile.base);
  for (const key of ['nodes', 'links']) {
    data[key].forEach((row, i) => add(key, row, key + i, profile[key].find(r => samePoint(key, r, row))));
  }
  return rows.join('');
}

export async function analyze({actor, book, chapter, profile, hasBase, post, configure, service, esc, icon}) {
  const dialog = document.createElement('dialog');
  dialog.id = 'arc-analysis';
  dialog.className = 'modal arc-window';
  dialog.setAttribute('aria-labelledby', 'arc-ai-title');
  dialog.innerHTML = `<header class="arc-heading"><div><h2 id="arc-ai-title">AI 分析人物</h2><span>${esc(actor.name)}</span></div>
      <button class="icon-button" id="arc-ai-close" aria-label="关闭人物分析">${icon('close')}</button></header>
    <div class="arc-ai-content">
      <div class="arc-ai-source"><span id="arc-ai-destination"></span><button class="text-button" id="arc-ai-config">分析服务</button></div>
      <div id="arc-ai-range">
        <div class="arc-pair">${chapterField('起始章节', 'arc-ai-from')}${chapterField('结束章节', 'arc-ai-to')}</div>
        <div class="arc-presets"><button id="arc-ai-one">只看当前章</button><button id="arc-ai-all">全书</button></div>
      </div>
      <div id="arc-ai-details"></div>
      <p id="arc-ai-error" role="alert" hidden></p>
    </div>
    <footer class="arc-foot"><button class="button" id="arc-ai-back">取消</button>
      <span role="status" id="arc-ai-status"></span><button class="button primary" id="arc-ai-next">预览样本</button></footer>`;
  document.getElementById('story-dialogs').append(dialog);
  const $ = name => dialog.querySelector('#arc-ai-' + name);
  const from = $('from'), to = $('to'), details = $('details'), next = $('next');
  const order = new Map(book.chapters.map((row, i) => [row.id, i]));
  const startAt = chapterPicker(from, book.chapters, order, book.chapters[0].id, esc);
  const endAt = chapterPicker(to, book.chapters, order, book.chapters.at(-1).id, esc);
  const inputs = [...$('range').querySelectorAll('input,select'), $('one'), $('all'), $('back'), $('config')];
  let busy = false, plan = null, result = null, answer = null;
  const free = !book.chapters[0].id;
  const warn = (text = '') => { $('error').textContent = text; $('error').hidden = !text; };
  function start() {
    plan = result = null;
    warn();
    const info = service();
    $('range').hidden = free;
    $('config').hidden = info.editable === false;
    $('destination').textContent = info.configured ? info.model + ' · ' + info.destination : '还没有配置分析服务';
    $('back').textContent = '取消';
    $('status').textContent = '';
    next.textContent = info.configured ? '预览样本' : '配置分析服务';
    next.disabled = !info.configured && !info.editable;
    details.innerHTML = `<p class="arc-note">先在本机按章节选取代表性片段，最多 ${info.compact ? 8 : 24} 条。核对后由你决定是否发送。仅分析当前人物，不发送已有设定、声线和录音。</p>
      ${info.compact ? '<p class="arc-note">本机精简模式每次最多建议一个成长节点和一位对话对象。</p>' : ''}`;
  }

  function showPlan() {
    $('range').hidden = $('config').hidden = true;
    $('back').textContent = '重选范围';
    next.textContent = plan.loopback ? '确认分析' : '确认发送并分析';
    $('status').textContent = '只调用 1 次';
    details.innerHTML = `<h3>核对本次分析内容</h3><p class="arc-note">${plan.chapters} 章中有 ${plan.matched} 章提及此人，从其中 ${plan.sampled} 章选出 ${plan.samples.length} 条。分析结论仅代表这些片段。</p>
      <div class="arc-samples">${plan.samples.map(r => `<section>
        <strong>${r.sample} · ${esc(r.title)} · 第 ${r.n} 句</strong>
        <span>${esc(r.kind + (r.listener ? ' · 对 ' + r.listener : ''))}</span>
        <p>${esc(passage(r))}</p></section>`).join('')}</div>
      <details class="arc-raw"><summary>核对发给模型的原文数据 · ${plan.inputCharacters} 字符</summary><pre>${esc(JSON.stringify(plan.input, null, 2))}</pre></details>`;
  }
  const choices = () => new Set(Array.from(details.querySelectorAll('[data-suggestion]:checked'), el => el.dataset.suggestion));
  function refreshCount() {
    const size = choices().size;
    next.disabled = !size;
    $('status').textContent = '已选 ' + size + ' 项';
  }
  function showResult() {
    $('back').textContent = '放弃建议';
    next.textContent = '填入所选建议';
    details.innerHTML = `<h3>逐项核对建议</h3>
      <p class="arc-note">默认只选新增项。已有设定需勾选才能替换。填入后仍可修改，点「确认保存」才生效。</p>
      ${advice(plan, result.candidate, profile, hasBase, esc)}
      <p class="arc-note">${result.candidate.nodes.length ? '' : '本次未建议新的成长节点。'}${result.candidate.links.length ? '' : '本次未建议新的人物关系。'}</p>`;
    details.onchange = refreshCount;
    refreshCount();
  }


  function select(first, last) {
    startAt(first);
    endAt(last);
  }
  $('one').onclick = () => select(chapter, chapter);
  $('all').onclick = () => select(book.chapters[0].id, book.chapters.at(-1).id);
  $('config').onclick = async () => { await configure(); if (dialog.open) start(); };
  $('close').onclick = () => dialog.close();
  $('back').onclick = () => plan && !result ? start() : dialog.close();
  next.onclick = async () => {
    if (busy) return;
    warn();
    if (result) {
      answer = mergeChecked(profile, result.candidate, choices());
      dialog.close();
      return;
    }
    if (!service().configured) return $('config').click();
    if (!plan && !chapterReady($('range'))) return;
    if (!free && order.get(from.value) > order.get(to.value)) {
      warn('结束章节不能早于起始章节。');
      from.focus();
      return;
    }
    busy = true;
    dialog.setAttribute('aria-busy', 'true');
    for (const el of [...inputs, next]) el.disabled = true;
    $('status').textContent = plan ? '正在分析，关闭后不保留结果' : '正在本机取样…';
    try {
      if (!plan) {
        const bounds = free ? {} : {chapterRange: {startChapterId: from.value, endChapterId: to.value}};
        plan = await post('arc-plan', {...bounds, roleId: actor.id, name: actor.name, profileId: service().profileId, token: book.token});
        if (dialog.open) showPlan();
      } else {
        result = await post('arc-suggest', {profileId: plan.profileId, planId: plan.planId, token: book.token, shareText: true});
        if (dialog.open) showResult();
      }
      if (dialog.open) {
        dialog.querySelector('.arc-ai-content').scrollTop = 0;
        const heading = details.querySelector('h3');
        heading.tabIndex = -1;
        heading.focus({preventScroll: true});
      }
    } catch (error) {
      if (!dialog.open) return;
      start();
      warn(error.message);
    } finally {
      busy = false;
      dialog.removeAttribute('aria-busy');
      for (const el of inputs) el.disabled = false;
      if (!result) next.disabled = false;
    }
  };
  start();
  dialog.showModal();
  await dismissed(dialog);
  dialog.remove();
  return answer;
}


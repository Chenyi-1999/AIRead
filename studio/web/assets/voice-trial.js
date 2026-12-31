// A reference sample is not a model rendition. Auditions are comparison
// jobs and can never approve a voice or replace a published chapter.
export function trialLine(lines, roleId, preferredId) {
  const choices = [];
  lines.forEach((line, index) => {
    if (line.role === roleId && line.text.length <= 2400 && /[\p{L}\p{N}]/u.test(line.text)) {
      choices.push({id: line.id, text: line.text, n: index + 1});
    }
  });
  const selected = choices.find(item => item.id === preferredId)
    || choices.find(item => item.text.length >= 8 && item.text.length <= 32)
    || choices[0];
  return {choices, selected};
}

export function trialJob(jobs, scope, role, lineId, model, rev) {
  return jobs.find(job => job.comparison && job.kind === 'line' && job.model === model
    && job.lineId === lineId && job.voiceAudition?.roleId === role.roleId
    && job.voiceAudition.sampleToken === role.sampleToken && job.voiceAudition.rev === rev
    && (job.libraryId || null) === scope.libraryId && (job.chapterId || null) === scope.chapterId);
}

export function installVoiceTrials({context, api, validMedia, refresh, icon, error}) {
  const dialog = document.querySelector('#voice-review-dialog');
  const find = selector => dialog.querySelector(selector);
  const picker = find('#voice-review-model');
  const apply = find('#voice-review-apply');
  const source = document.querySelector('#model-select');
  const cards = find('#voice-review-list');
  let active = null, choice = 'script', key = '', preferred = '', autoplay = null, sending = false;
  const lineChoices = new Map();
  const supported = ['qwen3', 'indextts2', 'indextts25', 'cosyvoice3', 'voxcpm1'];
  const options = () => [...source.options].filter(option => supported.includes(option.value));
  const label = value => options().find(option => option.value === value)?.textContent
    .replace(/\s*·\s*(未就绪|本机|CPU).*$/, '') || value;
  const ready = value => options().some(option => option.value === value && !option.disabled);
  const checking = value => ['checking', 'verifying'].includes(options().find(o => o.value === value)?.dataset.phase);
  const pause = () => cards.querySelectorAll('audio').forEach(player => player.pause());
  const base = () => context().review?.scriptModel || active.model;
  const effective = role => choice === 'script' ? role.boundModel || base() : choice;

  function open(scope) {
    active = scope;
    const {selectedLine, generation, review} = context();
    preferred = generation?.lineId || selectedLine;
    lineChoices.clear();
    sending = false;
    autoplay = null;
    apply.checked = false;
    key = 'airead-voice-review:' + JSON.stringify([scope.libraryId, scope.chapterId, review?.scriptModel || '']);
    choice = 'script';
    try {
      const saved = localStorage.getItem(key);
      if (supported.includes(saved)) choice = saved;
    } catch { /* The picker still works without browser storage. */ }
    find('#voice-trial-settings').hidden = false;
  }

  function renderModel(roles, blocked) {
    const defaults = new Set(roles.map(role => role.boundModel || base()));
    const manual = choice !== 'script';
    const selected = [...defaults][0] || base();
    const origin = defaults.size > 1 ? '按各角色设定' : roles.some(role => role.boundModel)
      ? '沿用已选声线' : context().review?.scriptModel ? '按台本' : '跟随合成模型';
    const description = defaults.size > 1 ? origin : origin + ' · ' + label(selected);
    const opts = [new Option(description, 'script'), ...options().map(option => {
      const copy = new Option(label(option.value) + (checking(option.value) ? ' · 校验中' : option.disabled ? ' · 未就绪' : ''), option.value);
      copy.disabled = option.disabled;
      return copy;
    })];
    const signature = JSON.stringify(opts.map(o => [o.value, o.text, o.disabled]));
    if (picker.dataset.options !== signature) {
      picker.replaceChildren(...opts);
      picker.dataset.options = signature;
    }
    if (!opts.some(o => o.value === choice)) choice = 'script';
    picker.value = choice;
    picker.disabled = blocked || !roles.length;
    const missing = roles.some(role => !ready(effective(role)));
    const {generation, lastModel} = context();
    const applying = !!generation && manual;
    const previous = find('#voice-trial-previous');
    previous.hidden = !lastModel || applying;
    previous.textContent = lastModel ? '上次整章 · ' + label(lastModel) : '';
    find('#voice-trial-use').hidden = !applying;
    apply.disabled = blocked || missing || !applying;
    find('#voice-trial-hint').textContent = roles.some(role => checking(effective(role)))
      ? '本机正在校验模型，完成后即可试读。' : missing
      ? '有模型尚未就绪。可切换模型，或到「本地模型」检查。'
      : applying && apply.checked ? '本次配音也将使用 ' + label(choice) + '，台本保持不变。'
      : '选一句本章台词，比较不同模型的读法。试听不改变正式配音。';
  }

  function controls(card, role) {
    let row = card.querySelector('.voice-trial');
    if (row) return row;
    const original = card.querySelector('audio[data-review-token]');
    if (original) {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'voice-original';
      button.setAttribute('aria-label', '试听' + role.name + '的原始声线');
      const update = () => {
        button.innerHTML = icon(original.paused ? 'headphones' : 'pause') + (original.paused ? '听原声' : '暂停原声');
      };
      for (const name of ['pause', 'play', 'ended']) original.addEventListener(name, update);
      update();
      button.onclick = () => {
        autoplay = null;
        if (!original.paused) original.pause();
        else original.play().catch(() => error('原始声线无法播放，请检查音频文件。'));
      };
      card.querySelector('.voice-review-card-heading').append(button);
    }
    row = document.createElement('div');
    row.className = 'voice-trial';
    const {lines} = context();
    const {choices, selected} = trialLine(lines, role.roleId, lineChoices.get(role.roleId) || preferred);
    if (!selected) {
      row.textContent = '本章暂无可试读的台词。';
      card.append(row);
      return row;
    }
    lineChoices.set(role.roleId, selected.id);
    row.innerHTML = '<div class="trial-controls"><select data-trial-line></select>'
      + '<button type="button" class="button small" data-trial-start></button></div>'
      + '<div class="trial-result" hidden><span></span><audio preload="none" controls></audio></div>'
      + '<p class="trial-note" role="status" hidden></p>';
    const select = row.querySelector('select');
    select.setAttribute('aria-label', '选择' + role.name + '的试听台词');
    for (const item of choices) {
      select.add(new Option('第 ' + item.n + ' 句　' + item.text.slice(0, 100) + (item.text.length > 100 ? '…' : ''), item.id));
    }
    select.value = selected.id;
    select.onchange = () => {
      autoplay = null;
      pause();
      lineChoices.set(role.roleId, select.value);
      render();
    };
    const player = row.querySelector('audio');
    player.setAttribute('aria-label', role.name + '的模型试读');
    for (const type of ['play', 'pause']) player.addEventListener(type, () => {
      if (row.isConnected && active) updateCard(card, role, context().blocked);
    });
    card.append(row);
    return row;
  }

  function updateCard(card, role, blocked) {
    if (!role.sampleToken) return;
    const row = controls(card, role);
    const select = row.querySelector('select');
    if (!select) return;
    const model = effective(role), lineId = select.value;
    const {jobs, rev} = context();
    const job = trialJob(jobs, active, role, lineId, model, rev);
    const busy = ['running', 'queued'].includes(job?.status);
    const url = job?.status === 'done' && validMedia(job.url);
    const button = row.querySelector('[data-trial-start]');
    const player = row.querySelector('audio');
    const note = row.querySelector('.trial-note');
    select.disabled = blocked;
    select.title = select.selectedOptions[0]?.text || '';
    const result = row.querySelector('.trial-result');
    result.hidden = !url;
    if (url && url !== player.src) {
      player.src = url;
      result.querySelector('span').textContent = label(model);
    } else if (!url && player.hasAttribute('src')) {
      player.pause();
      player.removeAttribute('src');
      player.load();
    }
    const reason = busy ? label(model) + ' 正在试读…'
      : job?.status === 'failed' ? job.error?.message || job.error || '试读失败，可重试。'
      : !url && !ready(model) && !checking(model) ? label(model) + ' 未就绪' : '';
    note.textContent = reason;
    note.hidden = !reason;
    button.disabled = blocked || busy || !role.sampleToken || (!url && (!ready(model) || sending));
    button.title = '使用 ' + label(model) + ' 试读这句台词';
    button.innerHTML = icon(url && !player.paused ? 'pause' : 'play')
      + (busy ? '试读中' : url ? player.paused ? '播放试读' : '暂停试读' : '试听台词');
    button.onclick = () => {
      if (url) {
        autoplay = null;
        if (!player.paused) player.pause();
        else player.play().catch(() => error('请使用下方播放器重试。'));
      } else submit(role, lineId, model);
    };
    if (job && autoplay?.id === job.id && (url || job.status === 'failed')) {
      autoplay = null;
      if (url) player.play().catch(() => { /* Native controls remain available. */ });
    }
  }

  function render() {
    if (!active || !dialog.open) return;
    const {roles, blocked} = context();
    renderModel(roles, blocked);
    const byId = new Map(roles.map(role => [role.roleId, role]));
    for (const card of cards.querySelectorAll('[data-review-role]')) {
      const role = byId.get(card.dataset.reviewRole);
      if (role) updateCard(card, role, blocked);
    }
  }

  async function submit(role, lineId, model) {
    const scope = active;
    const {rev, blocked} = context();
    if (!scope || sending || blocked || !ready(model)) return;
    pause();
    sending = true;
    const ticket = {};
    autoplay = ticket;
    error('');
    render();
    try {
      const job = await api('/api/jobs', {method: 'POST', body: JSON.stringify({
        rev, kind: 'line', lineId, modelOverride: model, voiceAudition: {
          chapterId: scope.chapterId, libraryId: scope.libraryId,
          roleId: role.roleId, sampleToken: role.sampleToken
        }
      })});
      ticket.id = job.id;
      await refresh();
    } catch (exc) {
      if (scope === active) error('试读失败，' + exc.message);
    } finally {
      if (scope === active) {
        sending = false;
        render();
      }
    }
  }

  picker.onchange = () => {
    choice = picker.value;
    try {
      if (choice === 'script') localStorage.removeItem(key);
      else localStorage.setItem(key, choice);
    } catch { /* Temporary preference only. */ }
    autoplay = null;
    apply.checked = false;
    pause();
    error('');
    render();
  };
  apply.onchange = render;
  new MutationObserver(render).observe(source, {subtree: true, childList: true, attributes: true, attributeFilter: ['disabled', 'data-phase']});
  return {open, render, close() {active = null; autoplay = null; pause();},
    generationModel() {return !apply.disabled && apply.checked && choice !== 'script' ? choice : null;}};
}

import {providers} from './story-view.js';

const $ = id => document.getElementById(id);

// Tokens live only in the password input and the single POST body. A GET
// returns presence and an opaque profile ID, never a credential or a URL path.
export function mountConnection({getStatus, post, updateProfile, ask}) {
  const dialog = $('story-profile-dialog');
  const form = $('story-profile-form');
  let busy = false, changing = false, serial = 0, reader = null, connectionId;
  const remember = $('story-remember');
  const change = $('story-change-connection');
  const list = $('story-model-list'), model = $('story-model');
  const loadModels = $('story-load-models'), modelInfo = $('story-model-info');
  const reuse = () => $('story-provider').value === 'current';
  function manual() {
    list.replaceChildren();
    modelInfo.classList.remove('failure');
    modelInfo.textContent = reuse() ? '沿用当前地址和密钥。读取列表不会发送书稿。'
      : '读取时向此地址发送所填密钥，不发送书稿。也可直接填模型 ID。';
  }
  const native = () => $('story-provider').value === 'embedded';
  window.addEventListener('airead:reader-status', event => {
    const old = reader;
    reader = event.detail;
    if (dialog.open && (reader?.ready !== old?.ready || reader?.label !== old?.label)) render();
  });

  function message(text = '', error = false) {
    const result = $('story-check-result');
    result.hidden = !text;
    result.textContent = text;
    result.classList.toggle('failure', error);
  }

  function render() {
    const status = getStatus();
    const profile = status?.profile || {};
    const editable = !!profile.editable;
    $('story-connection').textContent = profile.managedReader ? `${profile.model} · 内置模型 · 仅在本机处理` : profile.configured
      ? [profile.model, profile.destination, profile.hasKey ? '已设密钥' : '无密钥', profile.compact ? '本机精简' : profile.jsonMode ? 'JSON 模式' : '普通模式'].join(' · ')
      : profile.error || '尚未配置服务。本机初分不需要 API 密钥。';
    const entry = !profile.configured || changing;
    const allowed = editable && !busy && !status?.active;
    if (profile.configured && profile.canRemember) {
      $('story-connection').textContent += profile.remembered ? ' · 已在本机记住' : ' · 仅本次';
    }
    if (changing) $('story-connection').textContent = '当前使用 ' + $('story-connection').textContent;
    change.hidden = !editable || !profile.configured;
    change.disabled = !allowed;
    change.setAttribute('aria-expanded', String(changing));
    change.textContent = changing ? '取消更换' : '更换连接';
    $('story-profile-edit').hidden = !editable || !entry;
    $('story-remember-box').hidden = !editable || !profile.canRemember;
    remember.disabled = !allowed || !profile.canRemember;
    $('story-remember-note').textContent = profile.remembered && !remember.checked
      ? '保存后会移除已记住的连接。当前连接只使用到退出。'
      : remember.checked
        ? 'Windows 会为当前用户加密保存连接和密钥。重启后仍需确认分析范围。'
        : '默认仅本次运行有效。勾选后由 Windows 为当前用户加密保存。';
    $('story-managed').hidden = editable;
    const save = $('story-profile-save');
    save.hidden = !editable || (!entry && !profile.canRemember);
    save.textContent = !entry ? '保存设置' : remember.checked ? '保存并记住' : '保存本次设置';
    save.disabled = !allowed || (!entry && remember.checked === !!profile.remembered);
    $('story-profile-clear').hidden = !editable || (!profile.configured && !profile.remembered);
    $('story-profile-clear').disabled = !allowed;
    $('story-check').disabled = busy || changing || !profile.configured || !!status?.active;
    $('story-check').closest('.story-check-actions').hidden = !profile.configured || changing;
    const ready = reader?.ready ?? profile.readerReady;
    const useReader = native();
    $('story-custom-service').hidden = $('story-custom-service').disabled = useReader;
    $('story-reader-info').hidden = !useReader;
    $('story-reader-state').textContent = ready ? '文件已校验，可保存并测试。'
      : reader?.busy ? '正在准备模型，完成后可保存。' : '请先在本地模型中下载并完成校验。';
    if (entry && useReader && !ready) save.disabled = true;
    if (profile.managedReader && !ready) $('story-check').disabled = true;
    for (const control of $('story-profile-edit').querySelectorAll('input,select')) {
      control.disabled = !allowed || !entry;
    }
    const activeForm = allowed && entry && !useReader;
    $('story-endpoint-note').hidden = reuse();
    for (const id of ['story-key', 'story-endpoint']) {
      $(id + '-field').hidden = reuse();
      $(id).disabled = !activeForm || reuse();
    }
    const hasList = !!list.options.length;
    loadModels.disabled = !activeForm || (!reuse() && !$('story-endpoint').value.trim());
    loadModels.textContent = hasList ? '手动填写' : '读取模型';
    $('story-model-field').hidden = hasList;
    $('story-model-choices').hidden = !hasList;
    model.disabled = !activeForm || hasList;
    list.disabled = !activeForm || !hasList;
    const compact = $('story-compact').checked;
    $('story-compact-hint').hidden = !compact;
    if (compact) {
      $('story-json').checked = true;
      $('story-json').disabled = true;
    }
  }

  async function run(action) {
    if (busy) return;
    const revision = ++serial;
    busy = true;
    message();
    render();
    try {
      const {profile, text} = await action();
      if (profile) updateProfile(profile);
      if (revision === serial && dialog.open) {
        if (profile) fill(profile);
        message(text);
      }
    } catch (error) {
      if (revision === serial && dialog.open) message(error.message, true);
    } finally {
      busy = false;
      render();
    }
  }

  function fill(profile, replace = false) {
    form.reset();
    changing = replace;
    connectionId = profile?.connectionId;
    remember.checked = !replace && !!profile?.configured && !!profile?.remembered;
    const picker = $('story-provider');
    if (profile?.readerAvailable && !picker.querySelector('option[value="embedded"]')) {
      picker.add(new Option('内置 Qwen3 1.7B · 纯 CPU', 'embedded'), 1);
    }
    picker.querySelector('option[value="current"]')?.remove();
    picker.value = 'custom';
    if (profile?.configured && profile.editable && !profile.managedReader && profile.connectionId) {
      picker.add(new Option('沿用当前地址和密钥', 'current'), 1);
      picker.value = 'current';
      remember.checked = !!profile.remembered;
    }
    if (profile?.managedReader) picker.value = 'embedded';
    manual();
    $('story-model').placeholder = providers[0][3];
    if (profile?.configured) {
      $('story-model').value = profile.managedReader ? '' : profile.model;
      $('story-json').checked = profile.jsonMode;
      $('story-compact').checked = !!profile.compact;
      $('story-endpoint').placeholder = '要替换设置，请输入完整地址';
    } else {
      $('story-endpoint').placeholder = 'https://…/v1';
    }
  }

  function open() {
    if (dialog.open) return;
    const status = getStatus();
    fill(status?.profile);
    message(status?.active ? '请先暂停分析，再更改或测试服务。' : '');
    render();
    dialog.showModal();
  }

  change.onclick = () => {
    fill(getStatus().profile, !changing);
    message();
    render();
    (changing ? $('story-provider') : change).focus();
  };

  dialog.addEventListener('close', () => {
    serial++;
    form.reset();
    $('story-key').value = '';
    $('story-endpoint').value = '';
    $('story-model').value = '';
    manual();
    changing = false;
    connectionId = undefined;
    message();
  });
  form.addEventListener('input', () => {
    message();
    render();
  });
  $('story-provider').onchange = () => {
    const profile = getStatus()?.profile;
    const [, , endpoint, placeholder] = providers.find(([id]) => id === $('story-provider').value) || providers[0];
    $('story-endpoint').value = endpoint;
    $('story-model').value = reuse() ? profile.model : '';
    $('story-model').placeholder = placeholder;
    $('story-key').value = '';
    $('story-json').checked = reuse() ? profile.jsonMode : true;
    $('story-compact').checked = reuse() ? !!profile.compact : $('story-provider').value === 'llama';
    remember.checked = reuse() && !!profile.remembered;
    manual();
    render();
  };
  $('story-reader-manage').onclick = () => {
    $('desktop-models-open')?.click();
    requestAnimationFrame(() => {
      $('desktop-reader')?.scrollIntoView({block: 'center'});
      $('desktop-reader-install')?.focus({preventScroll: true});
    });
  };
  $('story-endpoint').addEventListener('input', () => {
    // Never carry an entered secret across a destination change.
    if ($('story-key').value) {
      $('story-key').value = '';
      message('地址已变化，请重新填写密钥。');
    }
    manual();
  });
  $('story-key').addEventListener('input', manual);
  list.onchange = () => { model.value = list.value; };
  loadModels.onclick = async () => {
    if (busy || loadModels.disabled) return;
    if (list.options.length) {
      manual();
      render();
      model.focus();
      return;
    }
    if (!reuse() && !$('story-endpoint').reportValidity()) return;
    const revision = ++serial;
    const data = reuse() ? {connectionId} : {endpoint: $('story-endpoint').value.trim(), key: $('story-key').value.trim()};
    busy = true;
    render();
    message();
    modelInfo.classList.remove('failure');
    modelInfo.textContent = '正在读取可选模型…';
    try {
      const response = await post('models', data);
      if (revision !== serial || !dialog.open) return;
      const values = response.models;
      list.replaceChildren(new Option('请选择对话模型', ''), ...values.map(value => new Option(value, value)));
      list.value = values.includes(model.value) ? model.value : '';
      modelInfo.textContent = `已读取${response.truncated ? '前 ' : ' '}${values.length} 个模型。请选择支持对话的模型，保存后可测试连接。`;
    } catch (error) {
      if (revision !== serial || !dialog.open) return;
      modelInfo.textContent = error.message;
      modelInfo.classList.add('failure');
    } finally {
      busy = false;
      render();
      if (revision === serial && dialog.open) (list.options.length ? list : model).focus();
    }
  };
  form.onsubmit = async event => {
    event.preventDefault();
    if (busy || !getStatus()?.profile.editable || getStatus()?.active) return;
    const active = getStatus().profile;
    const settings = active.configured && !changing ? {} : native() ? {managedReader: true} : {
      ...(reuse() ? {reuseConnection: true} : {endpoint: $('story-endpoint').value.trim(), key: $('story-key').value.trim()}),
      model: list.options.length ? list.value : model.value.trim(), jsonMode: $('story-json').checked, compact: $('story-compact').checked};
    if (connectionId) settings.connectionId = connectionId;
    if (active.canRemember) settings.remember = remember.checked;
    if (active.remembered && !settings.remember &&
      !await ask('移除记住的连接？', '保存后，连接只在本次运行中有效。原来记住的设置和密钥会从这台电脑移除。', '移除并保存')) return;
    if (!dialog.open || busy) return;
    $('story-key').value = '';
    run(async () => {
      const profile = await post('profile', settings);
      return {profile, text: profile.remembered ? '已保存并记住连接。分析前仍会确认发送范围。'
        : '本次设置已保存。可以测试连接，或关闭后预览分析范围。'};
    });
  };
  $('story-profile-clear').onclick = async () => {
    const profile = getStatus().profile;
    const token = connectionId;
    const scope = profile.remembered ? '同时移除当前连接和本机记住的设置及密钥。' : '移除本次运行的服务地址和密钥。';
    if (!await ask('清除分析连接？', scope + '已有分析和校对保留。', '清除连接')) return;
    run(async () => {
      const profile = await post('profile', {clear: true, connectionId: token});
      return {profile, text: '服务已清除，本机初分仍可使用。'};
    });
  };
  $('story-check').onclick = () => run(async () => {
    const profileId = getStatus().profile.profileId;
    message('正在测试连接…');
    if (getStatus().profile.managedReader) message('正在加载本机模型，本次只测试连接，不发送书稿。');
    const result = await post('check', {profileId});
    if (!result?.ok || result.profileId !== profileId) throw new Error('设置已变更，请重新测试。');
    return {text: '连接成功，模型返回了有效的测试 JSON。'};
  });
  $('story-profile-open').onclick = open;
  return {open, render};
}

function duration(ms) {
  if (ms < 1000) return '不到 1 秒';
  if (ms < 60000) return Math.round(ms / 1000) + ' 秒';
  if (ms < 3600000) return Math.ceil(ms / 60000) + ' 分钟';
  return (ms / 3600000).toFixed(1) + ' 小时';
}

export function usageText(job) {
  const usage = job.usage;
  if (!usage?.attempts) return null;
  const {attempts, reported, successful, inputTokens, outputTokens, elapsedMs, successfulMs} = usage;
  const total = (inputTokens + outputTokens).toLocaleString();
  const tally = reported ? `${reported < attempts ? '已知 ' : ''}${total} tokens` : '服务未返回用量';
  const left = Math.max(0, job.parts - job.completedParts);
  const remaining = job.requestLimit ? Math.min(left, job.requestLimit - job.limitUsed)
    : job.stepOnly ? 0 : left;
  const estimate = successful >= 2 && remaining > 0 && job.status === 'running' && !job.waitingForVoice
    ? ' · 本轮约余 ' + duration(successfulMs * remaining / successful) : '';
  const known = reported ? `输入 ${inputTokens.toLocaleString()}、输出 ${outputTokens.toLocaleString()} tokens。` : '';
  return {
    title: `分析用时 ${duration(elapsedMs)} · ${tally}${estimate}`,
    info: `尝试分析 ${attempts} 次，${reported} 次返回完整用量。${known}` +
      (job.managedReader ? '内置模型在本机运行。' : '包含失败时已报告的用量，实际计费请以服务账单为准。') +
      '用时不含暂停。' + (estimate ? '按已通过核对的平均分段耗时估算。' : '')
  };
}

export function confirmSend(plan, resume = false) {
  const dialog = $('story-confirm');
  const details = $('story-confirm-details');
  details.replaceChildren();
  const local = plan.method === 'rules';
  const add = (label, value) => {
    const term = document.createElement('dt'), description = document.createElement('dd');
    term.textContent = label;
    description.textContent = value;
    details.append(term, description);
  };
  $('story-confirm-title').textContent = resume ? '核对续跑范围' : '核对分析范围';
  if (!local) add('目标服务', plan.destination);
  add('分析方式', plan.model + (plan.compact ? ' · 本机精简制本' : ''));
  add('原定范围', plan.first === plan.last ? plan.first : plan.first + ' 至 ' + plan.last);
  add('正文', `${plan.total} 章 · ${plan.lines.toLocaleString()} 句 · ${plan.characters.toLocaleString()} 字`);
  if (plan.skipped || plan.silent) add('已跳过', `已有结果 ${plan.skipped} 章 · 无正文 ${plan.silent} 章`);
  if (resume) add('继续位置', plan.currentTitle + (plan.nextLine ? ` · 第 ${plan.nextLine} 句起` : '') +
    ` · 已完成 ${plan.completedParts} 段`);
  if (resume && plan.usage?.attempts) add('已用', usageText(plan).title);
  if (resume && plan.remainingLines !== undefined) {
    add('剩余正文', `${plan.remainingLines.toLocaleString()} 句 · ${plan.remainingChars.toLocaleString()} 字`);
  }
  if (plan.localOnce) add('本机初分', `第 ${plan.nextLine}–${plan.nextEnd} 句，需逐句核对`);
  if (!local) {
    add('人物', plan.compact ? '每段至多 24 个本段相关姓名及说话人' : `${plan.castCount} 个角色名 · ${plan.aliasCount || 0} 个别名`);
    add(plan.managedReader ? '本机推理' : '预计请求', `${plan.remainingRequests ?? Math.max(0, plan.requests - (plan.completedParts || 0))} 次，每段最多 ${plan.chunkLines} 句`);
    if (plan.briefId && plan.remainingRequests !== 0) {
      add('本书说明', '每段都会附带下列说明');
      for (const [name, text] of Object.entries(plan.briefPreview)) add(name, text);
      if (plan.protectPlot) add('情节保护', '说明涉及尚未揭晓的信息。场景标题和提要将直接摘录原文，逐句演绎仍由模型分析。');
    }
  }
  $('story-confirm-note').textContent = local
    ? '在本机继续处理，完成后可逐句核对再采用。'
    : plan.compact ? '向所选本机服务发送原句、相关人物名、语气线索、相邻原句和上文摘要。存疑的说话人需人工核对。请确认本机服务的转发设置。'
    : '按段发送章节名、原句及相邻句、说话人、角色名和别名、上文摘要。不会发送录音、声线或其他书稿。服务可能按量收费，失败后暂停。';
  $('story-confirm-start').textContent = local ? '继续初分' : resume ? '确认继续发送' : '确认并发送';
  if (plan.managedReader) {
    if (plan.readerPolicy) add('设备安排', 'CPU · ' + plan.readerPolicy.threads + ' 线程。' + plan.readerPolicy.note);
    $('story-confirm-note').textContent = '本机 CPU 会加载已校验的情节模型。只在本机读取所选章节、人物名和上文摘要。分析后仍需要核对台词。';
    $('story-confirm-start').textContent = resume ? '继续本机分析' : '开始本机分析';
  }
  if (resume && !local) {
    if (plan.remainingRequests === 0) {
      $('story-confirm-note').textContent = '本次只在本机处理剩余内容并保存候选台本，不会调用分析服务。';
      $('story-confirm-start').textContent = '确认在本机完成';
    } else if (!plan.managedReader) {
      $('story-confirm-note').textContent += ' 已核段不重做，相邻原句仍可能发送。失败的请求也可能计费。';
    }
  }
  const sample = plan.stepPreview;
  $('step-preview').hidden = $('story-confirm-step').hidden = !sample;
  $('step-disclosure').open = false;
  if (sample) {
    $('step-range').textContent = `${sample.title} · 第 ${sample.first}–${sample.last} 句 · 正文 ${sample.characters} 字。只请求一次，保留结果并暂停，不附带后文。`;
    $('step-content').textContent = JSON.stringify(JSON.parse(sample.content), null, 2);
    if (!plan.managedReader) {
      $('story-confirm-start').textContent = `${resume ? '继续' : '分析'} ${plan.remainingRequests ?? plan.requests} 段`;
    }
  }
  const limit = $('story-limit');
  const calls = plan.remainingRequests ?? plan.requests;
  const button = $('story-confirm-start');
  const original = button.textContent;
  limit.disabled = $('story-limit-box').hidden = local || !(calls > 1);
  limit.max = String(calls || 0);
  limit.placeholder = String(calls || 0);
  limit.value = plan.requestLimit && !limit.disabled ? String(Math.min(plan.requestLimit, calls)) : '';
  limit.oninput = () => {
    const count = limit.valueAsNumber;
    const paused = !limit.disabled && limit.validity.valid && count < calls;
    button.textContent = paused ? `${plan.managedReader ? '本机' : ''}分析 ${count} 段` : original;
    $('story-limit-hint').textContent = paused ? `达到 ${count} 次后自动暂停，保留进度。仍附带相邻原句。`
      : `留空将分析剩余全部 ${calls} 段。可设较小的次数，到达后暂停。`;
  };
  limit.oninput();
  const body = $('story-confirm-body'), more = $('story-more');
  function hint() {
    more.hidden = body.scrollHeight <= body.clientHeight + 2;
    const end = body.scrollTop + body.clientHeight >= body.scrollHeight - 2;
    more.textContent = end ? '回到顶部 ↑' : '向下查看 ↓';
  }
  const observer = new ResizeObserver(hint);
  dialog.returnValue = '';
  return new Promise(resolve => {
    dialog.addEventListener('close', () => {
      observer.disconnect();
      body.onscroll = more.onclick = null;
      more.hidden = true;
      const choice = dialog.returnValue;
      $('step-content').textContent = '';
      $('step-range').textContent = '';
      details.replaceChildren();
      const requestLimit = choice === 'accept' && !limit.disabled ? limit.valueAsNumber || 0 : 0;
      limit.oninput = null;
      resolve(choice === 'accept' || choice === 'step' && sample ? {choice, requestLimit} : null);
    }, {once: true});
    dialog.showModal();
    body.scrollTop = 0;
    body.onscroll = hint;
    more.onclick = () => {
      const end = body.scrollTop + body.clientHeight >= body.scrollHeight - 2;
      body.scrollTop = end ? 0 : body.scrollTop + Math.max(1, body.clientHeight - 36);
      hint();
    };
    for (const block of [body, ...body.children]) observer.observe(block);
    hint();
  });
}

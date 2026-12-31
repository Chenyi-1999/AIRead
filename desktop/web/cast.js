const $ = selector => document.querySelector(selector);
const labels = {queued:'待试配',running:'正在试配',done:'可试听',error:'失败',interrupted:'已中断',stopped:'已暂停'};
const modelName = id => ({qwen3:'Qwen3-TTS',indextts2:'IndexTTS2',indextts25:'IndexTTS2.5',cosyvoice3:'CosyVoice3',voxcpm1:'VoxCPM 0.5B'}[id] || id);
const safe = text => String(text ?? '').replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));

export function mountCast({save, ask, getBookId, getModel, getModels, getRange, getSelectedSample, busy, refresh}) {
  const section = document.createElement('section');
  section.id = 'desktop-cast'; section.className = 'desktop-cast';
  section.innerHTML = `<div class="desktop-cast-heading"><div><h2>角色试配</h2><p class="desktop-subtle">选定模型和角色，试听满意后采用。采用后可手动更新受影响章节。</p></div><button class="button" id="cast-refresh">载入角色</button></div>
  <div class="desktop-cast-controls"><label>角色范围<select id="cast-scope"><option value="all">全书</option><option value="chapter">当前章节</option><option value="range">工作台所选章节范围</option></select></label><label>批量生成模型<select id="cast-model" aria-label="批量生成模型"></select></label><label><input type="checkbox" id="cast-missing">仅未试配角色</label><button class="button subtle" id="cast-check-all">全选</button><button class="button subtle" id="cast-check-none">清空勾选</button></div>
  <div class="desktop-cast-actions"><button class="button primary" id="cast-start">试配勾选角色</button><button class="button" id="cast-stop" hidden>暂停试配</button><button class="button" id="cast-resume" hidden title="继续上次未完成角色，沿用任务中已选的模型">继续上次试配</button><button class="button" id="cast-adopt-all">采用已就绪候选</button><button class="button" id="cast-recast">更新受影响章节</button></div>
  <p id="cast-status" class="desktop-subtle" role="status"></p><p id="cast-error" class="desktop-error" role="alert" hidden></p><div id="cast-roles" class="desktop-cast-roles"></div>`;
  const directory = $('#roles-directory');
  const tab = $('#cast-studio-open');
  const visible = () => !$('#roles-view').hidden && !section.hidden;
  if (directory && tab) {
    directory.after(section);
    section.hidden = true;
    $('#roles-mode').hidden = false;
  } else $('#roles-grid').before(section);
  let focusedRole = '';
  const focusNote = document.createElement('div');
  focusNote.id = 'cast-single';
  focusNote.hidden = true;
  focusNote.innerHTML = '<strong></strong><button type="button" class="text-button" id="cast-show-all">返回批量试配</button>';
  section.querySelector('.desktop-cast-controls').before(focusNote);
  let bookId = '', operationBook = '', roles = [], state = {}, pending = false, dirtyScope = true, key = '', lastRead = 0, reading = false, loadRequested = true, batchModel = '', loadedScope = '', observedScope = '';
  const chosen = new Set(), references = new Map(), samples = new Map(), roleModels = new Map();
  const inSection = selector => section.querySelector(selector);
  const failure = exc => {inSection('#cast-error').textContent = exc?.message || String(exc); inSection('#cast-error').hidden = false;};
  async function api(path, body) {
    const requestBook = getBookId();
    if (pending && operationBook !== requestBook) throw new Error('作品已切换，请在新作品中重新选择角色。');
    const res = await fetch('/desktop/voice-cast'+path, {credentials:'same-origin', headers:{'Content-Type':'application/json','X-AIRead-Book':getBookId()}, ...(body === undefined ? {} : {method:'POST',body:JSON.stringify({bookId:getBookId(),...body})})});
    const result = await res.json();
    if (requestBook !== getBookId()) throw new Error('作品已切换，请在新作品中重新选择角色。');
    if (!res.ok) throw new Error(result.error || '角色试配操作失败');
    return result;
  }
  function scope() {
    const range = getRange(inSection('#cast-scope').value);
    if (range === undefined) throw new Error('请先在工作台选择有效的章节范围。');
    return range;
  }
  function scopeKey() {
    const mode = inSection('#cast-scope').value;
    const range = getRange(mode);
    return JSON.stringify([getBookId(),mode,range === undefined ? 'invalid' : range]);
  }
  function checkScope() {
    const current = scopeKey();
    if (observedScope !== current) {observedScope=current;dirtyScope=true;loadRequested=true;}
  }
  function requireCurrentScope() {
    checkScope();
    if (loadedScope !== scopeKey()) throw new Error('章节范围已变化，请待角色重新载入后再操作。');
  }
  const models = () => getModels?.() || [{id:getModel(),label:modelName(getModel()),ready:true}];
  const modelFor = role => roleModels.get(role.id) || batchModel;
  function modelOptions(selected) {
    return models().map(model=>`<option value="${safe(model.id)}" ${model.id===selected?'selected':''} ${model.ready?'':'disabled'}>${safe(model.label || modelName(model.id))}${model.ready?'':' · 未就绪'}</option>`).join('');
  }
  function options() {return {model:batchModel,roleModels:Object.fromEntries(roleModels),chapterRange:scope(),onlyMissing:inSection('#cast-missing').checked,referenceIds:Object.fromEntries(references),samples:Object.fromEntries(samples)};}
  async function act(callback) {
    if (pending || busy()) return;
    operationBook = getBookId();
    pending = true; inSection('#cast-error').hidden = true; render();
    try {await callback(); await refresh();}
    catch (exc) {failure(exc);}
    finally {pending = false; render();}
  }
  async function selectRoles() {
    loadRequested = false;
    const selectedBook = getBookId();
    if (!await save()) throw new Error('请先保存当前编辑。');
    const selectedScope = scopeKey();
    const preserveSelection = loadedScope === selectedScope;
    const previousSelection = new Set(chosen);
    if (!preserveSelection) samples.clear();
    const result = await api('/select',options());
    if (selectedBook !== getBookId() || selectedScope !== scopeKey()) {checkScope();return;}
    roles = result.roles || [];
    state = {...state,...result};
    loadedScope = selectedScope;
    dirtyScope = false; loadRequested = false; chosen.clear();
    roles.filter(role=>focusedRole ? role.id === focusedRole :
      !preserveSelection || previousSelection.has(role.id)).forEach(role=>chosen.add(role.id));
    if (focusedRole && !chosen.size) failure(new Error('未找到这个角色的代表句。请先在章节剧本中分配台词，再试配。'));
    key = '';
  }
  const candidateFor = role => {
    if (dirtyScope || !role.signature) return null;
    const expectedReference = references.get(role.id) || role.referenceId || null;
    const candidates = [...(role.candidate ? [role.candidate] : []), ...(state.candidates || [])];
    return candidates.reverse().find(c=>c.roleId===role.id && c.model===modelFor(role)
      && c.signature===role.signature && c.chapterId===role.chapterId && c.lineId===role.lineId
      && (c.referenceId || null)===expectedReference) || null;
  };
  const adoptionFor = role => state.adoptions ? state.adoptions[role.id] : role.adoption;
  const readyCandidates = () => roles.filter(role=>chosen.has(role.id)).map(role=>({role,candidate:candidateFor(role)})).filter(({role,candidate})=>candidate?.status==='done' && adoptionFor(role)?.candidateId!==candidate.id).map(item=>item.candidate);
  function render() {
    checkScope();
    const blocked = pending || busy();
    if (tab) $('#cast-task-note').hidden = !state.active;
    if (section.hidden) return;
    if (!batchModel && !$('#roles-view').hidden) {
      const recommended = models().find(model=>model.id===getModel() && model.ready);
      batchModel = recommended?.id || models().find(model=>model.ready)?.id || getModel() || '';
    }
    const picker = inSection('#cast-model');
    const modelMarkup = modelOptions(batchModel);
    if (picker.dataset.options !== modelMarkup) {picker.innerHTML = modelMarkup;picker.dataset.options = modelMarkup;}
    picker.value = batchModel;
    for (const button of section.querySelectorAll('button')) button.disabled = blocked || button.dataset.unavailable === 'true';
    for (const field of section.querySelectorAll('select,input,textarea')) field.disabled = blocked;
    inSection('#cast-stop').hidden = !state.active;
    inSection('#cast-stop').disabled = pending;
    inSection('#cast-resume').hidden = !['stopped','paused','error'].includes(state.phase);
    inSection('#cast-resume').disabled = blocked || dirtyScope;
    inSection('#cast-start').disabled = blocked || dirtyScope || !chosen.size || roles.some(role=>chosen.has(role.id) && !models().some(model=>model.id===modelFor(role) && model.ready));
    const ready = readyCandidates();
    inSection('#cast-adopt-all').disabled = blocked || !ready.length;
    inSection('#cast-recast').disabled = blocked || dirtyScope || !chosen.size;
    const single = roles.find(role => role.id === focusedRole);
    focusNote.hidden = !focusedRole;
    focusNote.querySelector('strong').textContent = single ? `单人试配 · ${single.name}` : '单人试配';
    for (const selector of ['.desktop-cast-controls','#cast-start','#cast-adopt-all']) {
      inSection(selector).hidden = !!focusedRole;
    }
    inSection('#cast-status').textContent = dirtyScope ? (pending ? '正在载入本书角色…' : '设置或台本已调整，点击「载入角色」重新核对代表句和候选声线。') :
      `${focusedRole ? '只处理当前角色' : roles.length + ' 位角色'} · 已勾选 ${chosen.size} 位${state.phase ? ' · '+(labels[state.phase] || state.phase) : ''}`;
    const markup = JSON.stringify([roles,state.candidates,state.adoptions,state.history,dirtyScope,batchModel,Object.fromEntries(roleModels),Object.fromEntries(references),[...chosen],models(),focusedRole]);
    if (key === markup) return;
    key = markup;
    const fragment = document.createDocumentFragment();
    for (const role of roles) {
      if (focusedRole && role.id !== focusedRole) continue;
      const row = document.createElement('article'); row.className = 'desktop-cast-role'; row.dataset.roleId = role.id;
      const candidate = candidateFor(role);
      const adopted = adoptionFor(role);
      const history = (state.history || []).filter(item=>item.roleId===role.id);
      row.innerHTML = `<div class="desktop-cast-role-heading"><label><input type="checkbox" data-cast-select ${chosen.has(role.id)?'checked':''}> ${safe(role.name)}</label><span class="desktop-subtle">${safe(candidate ? labels[candidate.status] || candidate.status : '待试配')}${adopted?' · 已采用候选':''}</span></div><p class="desktop-subtle">${safe(role.text || '暂无代表台词')}</p><div class="desktop-cast-audio"><div><span>原角色参考音</span>${role.referenceUrl?`<audio controls preload="none" src="${safe(role.referenceUrl)}" aria-label="${safe(role.name)}原角色参考音"></audio>`:'<span class="desktop-subtle">尚未建立参考音</span>'}</div><div><span>候选声线${candidate?.model?' · '+safe(modelName(candidate.model)):''}</span>${candidate?.status==='done'&&candidate.url?`<audio controls preload="none" src="${safe(candidate.url)}" aria-label="${safe(role.name)}候选声线"></audio>`:`<span class="desktop-subtle">${safe(candidate?.error || '试配后可试听')}</span>`}</div></div><div class="desktop-cast-row-actions"><button class="button" data-sample>改用工作台选中台词</button><button class="button" data-adopt ${candidate?.status==='done' && adopted?.candidateId!==candidate?.id?'':'disabled'}>${adopted?.candidateId===candidate?.id && candidate?'已采用':'采用此声线'}</button><button class="button" data-rollback ${adopted?'':'disabled'}>恢复原声线</button>${history.length?`<label>历史声线<select data-history><option value="">选择历史版本</option>${history.map((h,i)=>`<option value="${safe(h.id)}">${safe(modelName(h.model))} · ${safe(h.at || i+1)}</option>`).join('')}</select></label><button class="button" data-history-restore>恢复所选版本</button>`:''}</div><details class="desktop-cast-reference"><summary>重新选角</summary><p class="desktop-subtle">上传参考 WAV 并填写原文，或使用已安装 Qwen 按描述制作参考音，然后再试配。</p><label>参考 WAV<input type="file" data-reference-file accept=".wav"></label><label>参考音原文<textarea data-reference-text rows="2"></textarea></label><label>声音描述<textarea data-reference-design rows="2" placeholder="如：成年女性，柔和中低音，自然克制"></textarea></label><button class="button" data-reference-save>准备新参考音</button><span class="desktop-subtle" data-reference-message></span></details>`;
      row.querySelector('[data-cast-select]').onchange = e=>{e.target.checked?chosen.add(role.id):chosen.delete(role.id); render();};
      const modelControls = document.createElement('div');
      modelControls.className = 'desktop-cast-role-model';
      const modelId = modelFor(role);
      const modelReady = models().some(model => model.id === modelId && model.ready);
      const reasonId = `cast-unavailable-${fragment.childElementCount}`;
      modelControls.innerHTML = `<label>生成模型<select data-role-model aria-label="${safe(role.name)}生成模型">
        <option value="">跟随批量 · ${safe(modelName(batchModel))}</option>${modelOptions(roleModels.get(role.id))}</select></label>
        <button class="button" data-role-start ${dirtyScope || !modelReady ? 'disabled' : ''}
          ${!modelReady ? `aria-describedby="${reasonId}"` : ''}>生成此角色候选</button>
        ${modelReady ? '' : `<div class="cast-model-missing"><span id="${reasonId}">${safe(modelName(modelId) || '所选模型')} 未就绪</span>
          <button class="button" data-cast-manage aria-haspopup="dialog">管理模型</button></div>`}
        <span class="desktop-subtle">${adopted?'当前声线 · '+safe(modelName(adopted.model)):'当前声线 · 台本原声线'}</span>`;
      modelControls.querySelector('[data-cast-manage]')?.addEventListener('click', () => {
        document.querySelector('#desktop-models-open')?.click();
      });
      row.querySelector('.desktop-cast-role-heading').after(modelControls);
      modelControls.querySelector('[data-role-model]').value = roleModels.get(role.id) || '';
      modelControls.querySelector('[data-role-model]').onchange = event=>{
        if(event.target.value)roleModels.set(role.id,event.target.value);else roleModels.delete(role.id);
        key='';if(inSection('#cast-missing').checked)reloadRoles();else render();
      };
      modelControls.querySelector('[data-role-start]').onclick = ()=>startRoles([role.id],false);
      row.querySelector('[data-sample]').onclick=()=>act(async()=>{
        const selected=getSelectedSample?.();
        if (!selected?.chapterId || selected.lineIds?.length!==1) throw new Error('请先在章节剧本中选中这位角色的一句台词。');
        const old=samples.get(role.id);
        samples.set(role.id,{chapterId:selected.chapterId,lineId:selected.lineIds[0]});
        try {await selectRoles();} catch(exc) {if(old)samples.set(role.id,old);else samples.delete(role.id);throw exc;}
      });
      row.querySelector('[data-adopt]').onclick = ()=>act(async()=>{state=await api('/adopt',{candidateIds:[candidate.id]}); key='';});
      row.querySelector('[data-rollback]').onclick = ()=>act(async()=>{state=await api('/rollback',{roleId:role.id,versionId:'original'}); key='';});
      row.querySelector('[data-history-restore]')?.addEventListener('click',()=>act(async()=>{const id=row.querySelector('[data-history]').value;if(!id)throw new Error('请选择历史版本。');state=await api('/rollback',{roleId:role.id,versionId:id});key='';}));
      row.querySelector('[data-reference-save]').onclick = ()=>act(async()=>{
        const file = row.querySelector('[data-reference-file]').files[0];
        const text = row.querySelector('[data-reference-text]').value.trim();
        const design = row.querySelector('[data-reference-design]').value.trim();
        const body = {roleId:role.id};
        if (file) {
          if (!/\.wav$/i.test(file.name) || file.size>9*1024*1024 || !text) throw new Error('请选择9 MiB以内的 WAV，并填写参考音原文。');
          body.audio = await new Promise((resolve,reject)=>{const reader=new FileReader();reader.onload=()=>resolve(String(reader.result).split(',')[1]);reader.onerror=()=>reject(new Error('参考音读取失败'));reader.readAsDataURL(file);});body.text=text;
        } else {if(!design)throw new Error('请上传参考音或填写声音描述。');body.design=design;}
        const result = await api('/reference',body); references.set(role.id,result.referenceId); dirtyScope=true; key='';
        row.querySelector('[data-reference-message]').textContent='新参考音已准备，将在下次试配时使用。';
      });
      for (const button of row.querySelectorAll('button')) {button.dataset.unavailable = String(button.disabled);button.disabled ||= blocked;}
      for (const field of row.querySelectorAll('select,input,textarea')) field.disabled = blocked;
      fragment.append(row);
    }
    inSection('#cast-roles').replaceChildren(fragment);
  }
  function reloadRoles() {dirtyScope=true;loadRequested=true;render();}
  function startRoles(roleIds,onlyMissing=inSection('#cast-missing').checked) {
    return act(async()=>{
      requireCurrentScope();
      if(!await save())throw new Error('请先保存当前编辑。');
      requireCurrentScope();
      const selectedModels = Object.fromEntries(roleIds.filter(id=>roleModels.has(id)).map(id=>[id,roleModels.get(id)]));
      state=await api('/start',{...options(),roleIds,roleModels:selectedModels,onlyMissing});key='';
    });
  }
  window.addEventListener('airead:script-changed',reloadRoles);
  inSection('#cast-show-all').onclick=()=>{
    focusedRole='';key='';render();
    inSection('#cast-model').focus({preventScroll:true});
  };
  inSection('#cast-model').onchange=event=>{batchModel=event.target.value;key='';if(inSection('#cast-missing').checked)reloadRoles();else render();};
  inSection('#cast-check-all').onclick=()=>{focusedRole='';roles.forEach(role=>chosen.add(role.id));key='';render();};
  inSection('#cast-check-none').onclick=()=>{chosen.clear();key='';render();};
  inSection('#cast-refresh').onclick = ()=>act(selectRoles);
  for (const field of ['#cast-scope','#cast-missing']) inSection(field).onchange=()=>{focusedRole='';reloadRoles();};
  inSection('#cast-start').onclick = ()=>startRoles([...chosen]);
  inSection('#cast-resume').onclick = ()=>act(async()=>{state=await api('/resume',{});key='';});
  inSection('#cast-stop').onclick = async()=>{try{state=await api('/stop',{});key='';render();}catch(exc){failure(exc);}};
  inSection('#cast-adopt-all').onclick = ()=>act(async()=>{
    const candidates=readyCandidates();
    if(!await ask('采用勾选角色的候选声线？',`将采用 ${candidates.length} 份候选声线，可恢复历史版本。已有章节需要手动选择更新。`,'采用候选'))return;
    state=await api('/adopt',{candidateIds:candidates.map(c=>c.id)});key='';
  });
  inSection('#cast-recast').onclick = ()=>act(async()=>{
    requireCurrentScope();
    const chapterRange=scope();
    if(!await ask('更新受影响章节？','在当前所选范围内，重新制作声线已变化角色所在的已有成片章节。','开始更新'))return;
    const res=await fetch('/desktop/batch/recast',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json','X-AIRead-Book':getBookId()},body:JSON.stringify({bookId:getBookId(),roleIds:[...chosen],chapterRange})});
    const r=await res.json();if(!res.ok)throw new Error(r.error||'更新章节失败');
  });
  function mode(casting) {
    if (!tab) return;
    section.hidden = !casting;
    directory.hidden = casting;
    $('#add-role-page').hidden = casting;
    $('#cast-directory-open').setAttribute('aria-pressed', String(!casting));
    tab.setAttribute('aria-pressed', String(casting));
    if (!casting) {
      for (const player of section.querySelectorAll('audio')) player.pause();
      return;
    }
    checkScope();
    render();
    if (dirtyScope && !pending && !busy()) act(selectRoles);
  }
  if (tab) {
    $('#cast-directory-open').onclick = () => mode(false);
    tab.onclick = () => {focusedRole = ''; key = ''; mode(true);};
    directory.addEventListener('click', event => {
      const button = event.target.closest('[data-cast-voice]');
      if (!button) return;
      if (pending || busy()) {
        mode(true);
        failure(new Error('请等待当前任务完成后再切换角色。'));
        return;
      }
      focusedRole = button.dataset.castVoice;
      inSection('#cast-scope').value = 'all';
      inSection('#cast-missing').checked = false;
      chosen.clear();
      if (roles.some(role => role.id === focusedRole)) chosen.add(focusedRole);
      key = '';
      dirtyScope = loadRequested = true;
      mode(true);
      tab.focus({preventScroll: true});
      $('#roles-mode').scrollIntoView({block: 'start'});
    });
  }
  document.querySelector('[data-view="roles"]')?.addEventListener('click',()=>{
    if (tab) mode(false);
    else { checkScope(); if (dirtyScope && !pending && !busy()) act(selectRoles); }
  });
  return {async update(status) {
    const current = getBookId();
    if (bookId!==current) {bookId=current;roles=[];state={};chosen.clear();references.clear();samples.clear();roleModels.clear();batchModel='';loadedScope='';observedScope='';key='';dirtyScope=true;loadRequested=true;inSection('#cast-error').hidden=true;
      focusedRole=''; mode(false); inSection('#cast-roles').replaceChildren();
      inSection('#cast-scope').value='all';inSection('#cast-missing').checked=false;}
    checkScope();
    if (loadRequested && visible() && !reading && !pending && !busy()) await act(selectRoles);
    if (!reading && !pending && (visible() || state.active || status.voiceCastActive) && Date.now()-lastRead>1500) {
      reading=true;lastRead=Date.now();
      try {const result=await api('');if(current===getBookId())state=result;}
      catch(exc){if(visible())failure(exc);}
      finally{reading=false;}
    }
    render();
  }};
}

// A role belongs to the book, even when the editor is showing only one
// speaker or one chapter. Nicknames affect attribution, never the voice seed.
const normalize = text => (text || '').normalize('NFKC').trim().toLowerCase();

export function aliasChanges(role, roles, input) {
  const additions = input.split(/[\n、，,;；]/).map(s => s.trim()).filter(Boolean);
  const seen = new Set([role.name, ...(role.aliases || [])].map(normalize));
  const occupied = new Map();
  for (const other of roles) {
    if (other.id === role.id) continue;
    for (const label of [other.name, ...(other.aliases || [])]) occupied.set(normalize(label), other.name);
  }
  const aliases = [...(role.aliases || [])];
  for (const name of additions) {
    if (Array.from(name).length > 80) throw new Error('每个别名最多 80 个字。');
    const key = normalize(name);
    if (seen.has(key)) continue;
    if (occupied.has(key)) throw new Error(`“${name}”已属于${occupied.get(key)}，请先核对角色。`);
    seen.add(key);
    aliases.push(name);
  }
  if (aliases.length > 64) throw new Error('每个角色最多 64 个别名。');
  return aliases;
}

export function connectAliases(root, role, roles, {icon, escapeHTML: esc, onEdit}) {
  const slot = root.querySelector('.role-aliases');
  const list = slot.querySelector('.alias-list');
  const input = slot.querySelector('[data-alias-input]');
  const status = slot.querySelector('.alias-status');
  function render() {
    list.innerHTML = (role.aliases || []).map((name, index) =>
      `<span class="alias-chip">${esc(name)}<button type="button" data-remove-alias="${index}" aria-label="移除别名${esc(name)}">${icon('close')}</button></span>`).join('');
    slot.querySelector('.alias-count').textContent = role.aliases?.length ? `${role.aliases.length} 个` : '添加';
  }
  function message(text, fail = false) {
    status.textContent = text;
    status.classList.toggle('failure', fail);
    input.setAttribute('aria-invalid', String(fail));
  }
  function add() {
    if (!input.value.trim()) return input.focus();
    try {
      const aliases = aliasChanges(role, roles, input.value);
      const count = aliases.length - (role.aliases || []).length;
      if (count) {
        role.aliases = aliases;
        render();
        onEdit();
      }
      message(count ? `已添加 ${count} 个别名，保存剧本后生效。` : '这个名字已属于当前角色。');
      input.value = '';
      input.focus();
    } catch (error) {
      message(error.message, true);
      input.focus();
    }
  }
  list.onclick = event => {
    const button = event.target.closest('[data-remove-alias]');
    if (!button) return;
    const index = Number(button.dataset.removeAlias);
    role.aliases.splice(index, 1);
    if (!role.aliases.length) delete role.aliases;
    onEdit();
    render();
    message('已移除一个别名，保存剧本后生效。');
    (list.querySelector('[data-remove-alias="' + index + '"]') || input).focus({preventScroll:true});
  };
  slot.querySelector('[data-add-alias]').onclick = add;
  input.oninput = () => message(input.value ? '按回车或点添加，支持用逗号分隔。' : '');
  input.onkeydown = event => {
    if (event.key === 'Enter' && !event.isComposing) { event.preventDefault(); add(); }
  };
  render();
}

export function roleForm(role, count, {icon, escapeHTML: esc, roleColor, rangeField}) {
  const genders = Array.from(new Set(['', '男', '女', '中性', role.gender || '']));
  return `<div class="role-form">
    <div class="role-intro"><div class="role-avatar" style="color:${roleColor(role)}">${esc(Array.from(role.name)[0])}</div>
      <div><strong>${esc(role.name)}</strong><span>本章 ${count} 句台词</span></div>
    </div>
    <div class="two-fields">
      <label class="field">角色名称<input data-role-field="name" value="${esc(role.name)}" maxlength="80"></label>
      <label class="field">性别<select data-role-field="gender">${genders.map(gender =>
        `<option value="${esc(gender)}" ${gender===(role.gender || '')?'selected':''}>${esc(gender || '未指定')}</option>`).join('')}</select></label>
    </div>
    <details class="role-aliases">
      <summary>制本别名 <span class="alias-count"></span></summary>
      <div class="alias-list"></div>
      <div class="alias-add"><input type="text" data-alias-input autocomplete="off" placeholder="例如 阿舟、小林" maxlength="320" aria-label="角色别名"/>
        <button type="button" class="button small" data-add-alias>添加</button>
      </div>
      <p class="alias-status" role="status"></p>
      <p class="help-text">供本书后续分析识别称呼。同一角色共用声线，已生成的音频不受影响。</p>
    </details>
    <label class="field">音色特征<input data-role-field="voice" maxlength="300" value="${esc(role.voice)}" placeholder="如：成年男中音，沉稳、温暖"></label>
    <label class="field">角色人设<textarea data-role-field="traits" maxlength="300" rows="2" placeholder="描述年龄、性格和常态情绪">${esc(role.traits)}</textarea></label>
    <div class="form-section-title">声线与演绎</div>
    <label class="field">固定随机种子<input type="number" data-role-field="seed" min="0" max="2147483647" step="1" value="${Number(role.seed)||0}"></label>
    <p class="help-text">音色和人设用于制作角色参考音，固定随机种子可提高同角色的一致性。</p>
    <div class="form-section-title">后期混音</div>
    ${rangeField('speed','语速',role.speed??1,.65,1.6,.01,'×','0.65×','1.60×')}
    ${rangeField('gain','音量',role.gain??0,-18,12,.1,' dB','−18 dB','+12 dB')}
    ${rangeField('pause','句尾停顿',role.pause??250,0,2500,5,' ms','0 ms','2500 ms')}
    <div class="role-help">${icon('info')}<span>混音在合成后处理，不改变人物演绎。语速与停顿会影响成品时长。</span></div>
    <button class="role-remove" id="remove-role">删除角色</button>
  </div>`;
}

export function filterRoles(roles, query) {
  const value = normalize(query);
  return !value ? roles : roles.filter(role => [role.name, ...(role.aliases || []), role.traits, role.voice]
    .some(label => normalize(label).includes(value)));
}

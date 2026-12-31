export function performanceGuide(model) {
  if (model === 'indextts25' || model === 'indextts2') return 'IndexTTS 按八类情绪和强度控制语气';
  if (model === 'cosyvoice3') return 'CosyVoice3 将情绪与读法合成中文表演指令';
  if (model === 'qwen3' || model === 'voxcpm1') return '情绪通过语速、音高和停顿轻微表现';
  return '演绎只控制声音表现';
}

// Names are the wire values in studio/acting.py, in native Index vector order.
export const feelings = [
  ['auto', '自然'], ['happy', '喜悦'], ['angry', '愤怒'], ['sad', '悲伤'], ['afraid', '恐惧'],
  ['disgusted', '厌恶'], ['melancholic', '低落'], ['surprised', '惊讶'], ['calm', '平静']
];

export const deliveryPresets = [
  ['auto', '跟随场景'], ['plain', '常规'], ['watch', '对峙'],
  ['action', '交锋'], ['urgent', '急令'], ['turn', '转折'], ['release', '收势']
];

export const feelingName = emotion => feelings.find(([id]) => id === emotion)?.[1] || '自然';
export const deliveryName = value => deliveryPresets.find(([id]) => id === value)?.[1] || '跟随场景';

export function options(values, selected) {
  return values.map(([id, label]) => `<option value="${id}" ${(selected || 'auto') === id ? 'selected' : ''}>${label}</option>`).join('');
}

export function emotionFields(line, label, {compact = false} = {}) {
  const active = line.emotion && line.emotion !== 'auto';
  const value = active ? (line.intensity ?? 55) : 55;
  return `<div class="emotion-fields${compact ? ' inline' : ''}">
    <label class="emotion-choice"><span class="${compact ? 'workbench-sr-only' : ''}">情绪</span>
      <select data-field="emotion" aria-label="${label}情绪" title="选择外显情绪，选择自然可让模型按语境处理">${options(feelings, line.emotion)}</select>
    </label>
    <label class="intensity-choice" ${active ? '' : 'hidden'}><span class="workbench-sr-only">强度</span>
      <input type="range" data-field="intensity" min="0" max="100" step="1" value="${value}"
        aria-label="${label}情绪强度" aria-valuetext="${value}%" title="情绪强度，不会改变音量"/>
      <output>${value}%</output>
    </label>
  </div>`;
}

export function setEmotion(line, field, control) {
  const root = control.closest('.emotion-fields');
  const slider = root.querySelector('[data-field="intensity"]');
  if (field === 'emotion') {
    if (control.value === 'auto') {
      delete line.emotion;
      delete line.intensity;
      slider.value = '55';
    } else {
      line.emotion = control.value;
      line.intensity = Number(slider.value);
    }
    root.querySelector('.intensity-choice').hidden = !line.emotion;
  } else {
    line.intensity = Number(control.value);
  }
  slider.setAttribute('aria-valuetext', slider.value + '%');
  root.querySelector('output').value = slider.value + '%';
}

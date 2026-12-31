import {deliveryName, feelingName} from './acting.js';

function controlText(model, spec) {
  if (!model) return '';
  if (spec.emotion === 'auto') return '跟随台词和场景自然演绎。';
  if (!spec.intensity) return '强度为零，不额外增强情绪。';
  if (model.startsWith('indextts')) return '用情绪向量控制表现强度，保留参考音色。';
  if (model === 'cosyvoice3') return '使用自然语言提示传达情绪，具体表现由模型决定。';
  return '通过语速、音高和停顿表现情绪，效果较轻。';
}

// The server supplies the full rendered line and verifies the saved draft
// again before queuing. The selected voice never becomes a cast assignment.
export function auditionDialog({n, spec, icon, submit, fetchJob, refreshJobs, current}) {
  const dialog = document.createElement('dialog');
  dialog.id = 'story-audition';
  dialog.className = 'modal story-dialog';
  dialog.setAttribute('aria-labelledby', 'sample-title');
  dialog.innerHTML = `
    <form autocomplete="off">
      <div class="modal-header">
        <h2 id="sample-title">演绎试听 · 第 ${n} 句</h2>
        <button type="button" id="sample-x" class="icon-button" aria-label="关闭试听">${icon('close')}</button>
      </div>
      <div class="story-dialog-body">
        <div class="sample-script">
          <strong id="sample-speaker"></strong>
          <blockquote id="sample-quote"></blockquote>
          <p class="story-note" id="sample-direction"></p>
        </div>
        <div class="sample-choices">
          <label class="field">试听声线<select id="sample-voice"></select></label>
          <label class="field">生成模型<select id="sample-model"></select></label>
        </div>
        <p id="sample-guide" class="story-note"></p>
        <p id="sample-control" class="story-note"></p>
        <p id="sample-status" role="status" aria-live="polite"></p>
        <audio id="sample-audio" controls hidden preload="metadata" aria-label="播放演绎试听"></audio>
        <p class="story-note" id="sample-scope">仅保留在本书的生成记录中，不覆盖正式音频。</p>
      </div>
      <div class="modal-footer">
        <button type="button" class="button" id="sample-return">返回校对</button>
        <button type="button" class="button primary" id="sample-prepare" hidden>去准备本章声线</button>
        <button type="button" class="button primary" id="sample-play" hidden>${icon('play')}播放试听</button>
        <button class="button primary" id="sample-create">${icon('wave')}生成试听</button>
      </div>
    </form>`;
  document.getElementById('story-dialogs').append(dialog);
  const $ = id => dialog.querySelector('#sample-' + id);
  const voice = $('voice'), model = $('model'), player = $('audio'), start = $('create');
  const ours = spec.voices.some(v => v.id === spec.speakerId);
  const known = new Map(spec.models.map(m => [m.id, m.label.replace(/ · 本机$/, '')]));
  const voiced = spec.voices.length > 0;
  const available = known.size > 0;
  const status = $('status');
  const selection = () => spec.voices.find(v => v.id === voice.value);
  let timer = 0, pending = false, retryCount = 0;
  const valid = () => dialog.open && current();
  const feeling = feelingName(spec.emotion) + (spec.emotion === 'auto' ? '' : ' ' + spec.intensity + '%');
  $('speaker').textContent = [spec.speaker, feeling, deliveryName(spec.delivery)].join(' · ');
  $('quote').textContent = spec.text;
  $('direction').textContent = spec.direction;
  $('direction').hidden = !spec.direction;
  if (!ours) voice.add(new Option(voiced ? '请选择借用的声线' : '暂无已确认声线', ''));
  for (const v of spec.voices) {
    const self = v.id === spec.speakerId;
    voice.add(new Option((self ? '' : '借用 · ') + v.name, v.id, self, self));
  }
  model.add(new Option('按台本调度', 'script'));
  for (const [id, label] of known) model.add(new Option(label, id));
  $('prepare').hidden = voiced;
  $('scope').hidden = !voiced || !available;
  dialog.querySelector('.sample-choices').hidden = !voiced;
  $('x').onclick = $('return').onclick = () => dialog.close();
  $('prepare').onclick = () => dialog.close('prepare');

  function configure() {
    const selected = selection();
    const standard = selected?.model;
    const actual = model.value === 'script' ? standard : model.value;
    model.options[0].text = '按台本调度' + (standard ? ' · ' + (known.get(standard) || '未就绪') : '');
    start.hidden = !voiced || !available || !player.hidden;
    $('play').hidden = player.hidden;
    $('scope').hidden = !voiced || !available || !player.hidden;
    start.disabled = pending || !selected || !known.has(actual);
    voice.disabled = pending;
    model.disabled = pending || !available;
    $('control').textContent = known.has(actual) ? controlText(actual, spec) : '';
    let guide = '使用角色已确认的声线。';
    if (!voiced) guide = '本章还没有可用的声线。可先准备并确认旁白或已有角色，再回来试听。';
    else if (!available) guide = '本地配音模型还未就绪，请到「本地模型」完成安装和校验。';
    else if (!selected) guide = spec.speaker + ' 暂无已确认的声线。可以借用本章声线听语气。';
    else if (!known.has(actual)) guide = '台本调度的模型尚未就绪，请选择其他已安装的模型。';
    else if (selected.id !== spec.speakerId) guide = '借用' + selected.name + '试听，' + spec.speaker + '的正式声线不变。';
    $('guide').textContent = guide;
  }
  function clearPlayer() {
    player.pause();
    player.hidden = true;
    if (player.hasAttribute('src')) {
      player.removeAttribute('src');
      player.load();
    }
  }
  voice.onchange = model.onchange = () => {
    clearPlayer();
    message('');
    configure();
  };
  function message(text, error = false) {
    if (status.textContent !== text) status.textContent = text;
    status.classList.toggle('form-error', error);
  }
  function finish() {
    pending = false;
    configure();
    refreshJobs();
  }
  async function progress(receipt) {
    if (!valid()) return;
    try {
      const job = await fetchJob(receipt.id);
      if (!valid()) return;
      retryCount = 0;
      if (!job.storySample || job.id !== receipt.id) throw new Error('请到本书的生成记录中重新查看。');
      if (job.status === 'done') {
        if (job.url !== '/audio/' + receipt.id + '.mp3') throw new Error('试听地址无效，请重新载入。');
        player.src = job.url;
        player.hidden = false;
        message(receipt.reused ? '已载入相同演绎的试听。' : '试听已保存到本书的生成记录。');
        finish();
        if (document.activeElement === document.body || document.activeElement === start) {
          $('play').focus({preventScroll: true});
        }
        player.scrollIntoView({block: 'nearest'});
        return;
      }
      if (job.status === 'failed' || job.status === 'cancelled') {
        message(job.error || '试听中断，可以重试。', true);
        finish();
        return;
      }
      message((job.label || '正在生成试听') + '。可以关闭此窗口，稍后在生成记录中收听。');
    } catch (error) {
      if (!valid()) return;
      if (error.status === 404 || ++retryCount >= 3) {
        message(error.message + ' 请在生成记录中查看进度。', true);
        finish();
        return;
      }
      message('连接中断，正在重新读取进度…');
    }
    timer = setTimeout(() => progress(receipt), 1800);
  }
  player.onplay = () => {
    $('play').innerHTML = icon('pause') + '暂停试听';
    for (const audio of document.querySelectorAll('audio,video')) if (audio !== player) audio.pause();
  };
  player.onpause = player.onended = () => {
    $('play').innerHTML = icon('play') + (player.ended ? '重新播放' : '播放试听');
  };
  $('play').onclick = async () => {
    if (!player.paused) return player.pause();
    try { await player.play(); }
    catch { if (valid() && !player.hidden) message('无法播放，请到生成记录中检查音频。', true); }
  };
  player.onerror = () => {
    if (valid() && player.hasAttribute('src')) message('音频暂时无法播放，请到生成记录中检查。', true);
  };
  dialog.querySelector('form').onsubmit = async event => {
    event.preventDefault();
    if (start.disabled || pending || !valid()) return;
    pending = true;
    clearPlayer();
    configure();
    message('正在核对声线和模型…');
    try {
      const receipt = await submit({choiceToken: spec.choiceToken, voiceId: voice.value, generationModel: model.value});
      if (!/^[0-9a-f]{32}$/.test(receipt.id)) throw new Error('未收到有效的试听回执。');
      refreshJobs();
      if (valid()) progress(receipt);
    } catch (error) {
      if (!valid()) return;
      message(error.message, true);
      finish();
      if (error.status === 409) start.disabled = true;
    }
  };
  configure();
  return new Promise(resolve => {
    dialog.addEventListener('close', () => {
      clearTimeout(timer);
      clearPlayer();
      dialog.remove();
      resolve(dialog.returnValue);
    }, {once: true});
    dialog.showModal();
    (voiced ? ours ? model : voice : $('prepare')).focus({preventScroll: true});
  });
}

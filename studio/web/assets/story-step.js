import {feelingName, deliveryName} from './acting.js';
import {scenes} from './story-view.js';

function text(root, tag, value, css = '') {
  const el = document.createElement(tag);
  if (css) el.className = css;
  el.textContent = value;
  root.append(el);
  return el;
}

function renderLine(parent, row) {
  const article = document.createElement('article');
  const top = document.createElement('header');
  text(top, 'span', String(row.n).padStart(2, '0'), 'step-number');
  text(top, 'strong', (row.speaker || '待指定') + (row.target ? ' → ' + row.target : ''));
  const level = row.emotion && row.emotion !== 'auto' ? ' ' + row.intensity + '%' : '';
  text(top, 'span', feelingName(row.emotion) + level, 'mood');
  if (row.arc) text(top, 'span', [row.arc.stage, row.arc.relation, '上限 ' + row.arc.limit + '%']
    .filter(Boolean).join(' · '), 'review-arc-rule');
  if (row.review) text(top, 'span', '待核对', 'review-warning');
  article.append(top);
  text(article, 'blockquote', row.text);
  text(article, 'p', [deliveryName(row.delivery), row.direction].filter(Boolean).join(' · '), 'step-direction');
  if (row.warning) text(article, 'p', row.warning, 'review-warning');
  const extra = document.createElement('details');
  text(extra, 'summary', '内心、意图和判断依据');
  const dl = document.createElement('dl');
  dl.className = 'review-reasons';
  for (const [key, value] of [['内心', row.inner], ['意图', row.intent], ['依据', row.reason],
    ['对应原句', row.evidence?.map(n => '第 ' + n + ' 句').join('、')]]) {
    if (!value) continue;
    text(dl, 'dt', key);
    text(dl, 'dd', value);
  }
  if (dl.childElementCount) {
    extra.append(dl);
    article.append(extra);
  }
  parent.append(article);
}

export function stepDialog(sample, icon, read) {
  const dialog = document.createElement('dialog');
  dialog.id = 'story-step-result';
  dialog.setAttribute('aria-labelledby', 'step-result-title');
  dialog.className = 'modal story-dialog';
  dialog.innerHTML = `<form method="dialog">
    <div class="modal-header">
      <h2 id="step-result-title">试制结果</h2>
      <button class="icon-button" value="close" aria-label="关闭结果">${icon('close')}</button>
    </div>
    <div class="story-dialog-body">
      <nav id="step-segments" aria-label="已存分段">
        <button class="button small" type="button" id="step-earlier">上一段</button>
        <span id="step-ordinal" role="status"></span>
        <button class="button small" type="button" id="step-later">下一段</button>
      </nav>
      <p id="step-segment-error" role="alert" hidden></p>
      <strong id="step-result-chapter" tabindex="-1"></strong><p class="story-note" id="step-result-meta"></p>
      <div id="step-result-scenes"></div>
      <div id="step-result-lines"></div>
    </div>
    <div class="modal-footer">
      <button class="button" value="close">关闭</button>
      <button id="step-open-review" class="button" value="review">核对本章</button>
      <button class="button primary" id="step-go-on" value="continue">查看续跑范围</button>
    </div>
  </form>`;
  const $ = id => dialog.querySelector('#' + id);
  let loading = false;
  function navigation() {
    $('step-segments').hidden = !(sample.savedParts > 1);
    $('step-ordinal').textContent = `第 ${sample.partNumber} / ${sample.savedParts} 段`;
    $('step-earlier').disabled = loading || sample.partNumber <= 1;
    $('step-later').disabled = loading || sample.partNumber >= sample.savedParts;
    $('step-go-on').disabled = loading;
  }
  function show() {
    navigation();
    $('step-result-title').textContent = sample.sample ? '试制结果' : '已存分段';
    $('step-result-chapter').textContent = sample.title + ' · 第 ' + sample.first + '–' + sample.last + ' 句';
    $('step-result-meta').textContent = [sample.model, sample.lines.length + ' 句',
      sample.reviewCount ? sample.reviewCount + ' 句待核对' : '建议核对人物和语气',
      sample.proposalId ? '本章已可逐句校对' : '完成整章后可编辑和采用'].join(' · ');
    $('step-result-scenes').replaceChildren();
    $('step-result-lines').replaceChildren();
    for (const scene of sample.scenes) {
      const section = document.createElement('section');
      text(section, 'strong', (scenes[scene.kind] || '场景') + ' · ' + scene.title);
      text(section, 'p', scene.summary);
      if (scene.warning) text(section, 'p', scene.warning, 'review-warning');
      $('step-result-scenes').append(section);
    }
    for (const row of sample.lines) renderLine($('step-result-lines'), row);
    $('step-open-review').hidden = !sample.proposalId;
  }
  async function move(delta) {
    if (loading) return;
    loading = true;
    navigation();
    $('step-segment-error').hidden = true;
    try {
      const value = await read(sample.partNumber + delta);
      if (!dialog.open) return;
      sample = value;
      show();
      $('step-result-chapter').focus({preventScroll: true});
      dialog.querySelector('.story-dialog-body').scrollTop = 0;
    } catch (error) {
      $('step-segment-error').textContent = error.message;
      $('step-segment-error').hidden = false;
    } finally {
      loading = false;
      navigation();
    }
  }
  $('step-earlier').onclick = () => move(-1);
  $('step-later').onclick = () => move(1);
  show();
  document.getElementById('story-dialogs').append(dialog);
  return new Promise(resolve => {
    dialog.addEventListener('close', () => {
      dialog.remove();
      resolve(dialog.returnValue);
    }, {once: true});
    dialog.showModal();
  });
}

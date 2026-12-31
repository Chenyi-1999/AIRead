import {feelings, options, feelingName} from './acting.js';
import {arcAt, styles, recovery, peerKey, signed, sortedAt} from './arc-model.js';
import {chapterField} from './arc-chapters.js';

const moods = [['inherit', '沿用上一层'], ...feelings];
const tabs = [['base', '人物底色'], ['nodes', '成长曲线'], ['links', '人物关系']];

export function shell(esc, icon, title) {
  return `<header class="arc-heading">
      <div><h2 id="arc-title">人物设定</h2><span>${esc(title)}</span></div>
      <button class="icon-button" id="arc-close" aria-label="关闭人物设定">${icon('close')}</button></header>
    <div class="arc-actor">
      <label><span>当前人物</span><select id="arc-picker" aria-label="选择人物"></select></label>
      <input type="text" id="arc-name" aria-label="原文中的人物姓名" maxlength="30" placeholder="输入原文姓名" autocomplete="off" hidden>
      <button class="button" id="arc-new">${icon('plus')}按姓名添加</button>
      <button class="button" id="arc-ai" aria-haspopup="dialog">${icon('search')}AI 分析</button>
    </div>
    <div class="arc-scroll">
      <div class="arc-editor">
        <nav aria-label="人物设定分区" id="arc-tabs"></nav>
        <p id="arc-pending" class="arc-note" hidden></p>
        <div id="arc-panel"></div>
      </div>
      <aside id="arc-side" aria-label="分章预览">
        <div class="arc-preview-head"><h3>分章预览</h3><span>本书生效</span></div>
        <div id="arc-position">${chapterField('所在章节', 'arc-chapter')}</div>
        <label class="arc-field">对谁说<select id="arc-listener"></select></label>
        <div id="arc-chart"></div>
        <div id="arc-result" aria-live="polite" aria-atomic="true"></div>
        <details id="arc-trial" class="arc-trial">
          <summary>试算同一句对白</summary>
          <div class="arc-trial-content">
            <label class="arc-field">原建议情绪<select id="arc-mood">${options(feelings, 'happy')}</select></label>
            <label class="arc-slider" id="arc-power-field"><span>原建议强度</span><output>58%</output>
              <input type="range" id="arc-power" min="0" max="100" value="58" aria-label="试算原建议强度"></label>
            <div id="arc-examples" role="status"></div>
            <p class="arc-note">本机按独立一句计算。未保存的设定也可试算，不发给模型。</p>
          </div>
        </details>
        <p class="arc-note">先根据敏感度和语调计算反应，再按外露上限等比缩放。手动情绪优先，声线和音量保持不变。</p>
        <button class="button arc-return" id="arc-return">返回设定</button>
      </aside>
    </div>
    <p role="alert" id="arc-error" hidden></p>
    <footer class="arc-foot">
      <button class="text-button" id="arc-undo" title="撤销本书上一次人物设定修改">${icon('undo')}撤销上次</button>
      <button class="text-button" id="arc-reset">移除设定</button>
      <button class="text-button" id="arc-jump" aria-controls="arc-side">预览</button>
      <span role="status" id="arc-status"></span>
      <button class="button primary" id="arc-save">确认保存</button>
    </footer>`;
}

export function tabBar(tab, value, free) {
  return tabs.map(([id, title]) => `<button data-arc-tab="${id}" aria-pressed="${id === tab}" aria-controls="arc-panel"
    ${id === 'nodes' && free ? 'disabled title="多章作品可设置成长曲线"' : ''}>${title}${id !== 'base' && value[id].length ? `<small>${value[id].length}</small>` : ''}</button>`).join('');
}

const slider = (row, key, title, min = 0) =>
  `<label class="arc-slider"><span>${title}</span><output>${min ? signed(row[key]) : row[key] + '%'}</output>
    <input aria-label="${title}" data-key="${key}" type="range" min="${min}" max="100" step="1" value="${row[key]}"></label>`;
const choice = (row, key, title, list) =>
  `<label class="arc-field">${title}<select data-key="${key}">${options(list, row[key])}</select></label>`;

export function editor({book, actor, profile, tab, esc, icon, order, bodies}) {
  const {chapters} = book;
  const evidence = row => {
    const ref = row.evidence;
    return ref ? `<button type="button" class="text-button arc-ref" data-proof title="核对本书原句">分析依据 · ${esc(chapters[order.get(ref.chapterId)]?.name || '原章节')} · 第 ${ref.n} 句</button>` : '';
  };
  const text = (row, key, name, max, placeholder) => `<label class="arc-field">${name}<input type="text" data-key="${key}"
    value="${esc(row[key])}" maxlength="${max}" placeholder="${placeholder}" autocomplete="off"></label>`;
  if (tab === 'base') {
    const row = profile.base;
    return `<section data-kind="base" class="arc-base">
      <div class="arc-presets"><span>快速填入</span>${styles.map(([label], i) => `<button data-preset="${i}">${label}</button>`).join('')}</div>
      <label class="arc-field">性情与习惯<textarea data-key="temperament" maxlength="120" rows="2"
        placeholder="例如，遇事先观察，很少让旁人看出情绪。">${esc(row.temperament)}</textarea></label>
      <div class="arc-pair">${choice(row, 'emotion', '平时语气', feelings)}${choice(row, 'recovery', '情绪平复', recovery)}</div>
      ${slider(row, 'expression', '情绪外露上限')}
      <div class="arc-pair">${slider(row, 'sensitivity', '情绪敏感度')}${slider(row, 'variation', '语调起伏')}</div>
      ${text(row, 'direction', '平时读法', 80, '例如，起音放轻，句尾收住。')}
      ${evidence(row)}
      <p class="arc-note">性情用于记录人物理解。制本时按语气、滑杆和读法调整对白。无明确情绪的句子采用平时语气。</p>
    </section>`;
  }
  const nodes = tab === 'nodes';
  const points = profile[tab];
  const title = nodes ? '成长节点' : '人物关系';
  const chapter = row => esc(chapters[order.get(row.chapterId)]?.name || '原章节已移除');
  const listener = row => {
    const values = book.people.filter(p => p.id !== actor.id);
    const custom = !row.inactive && (!row.targetId || !values.some(p => p.id === row.targetId));
    return `<label class="arc-field">对话对象<select data-key="targetId">
      ${row.inactive ? `<option disabled selected value="${esc(row.targetId)}">${esc(row.target)} · 已失效，请重选</option>` : ''}
      <option value=""${custom ? ' selected' : ''}>按原文姓名填写</option>
      ${values.map(p => `<option value="${esc(p.id)}"${p.id === row.targetId ? ' selected' : ''}>${esc(p.name)}${p.pending ? ' · 预设' : ''}</option>`).join('')}
    </select></label>${custom ? text(row, 'target', '对方姓名', 30, '姓名或已登记的别名') : ''}`;
  };
  const rows = sortedAt(points, order).map(row => {
    const index = points.indexOf(row);
    bodies.set(row, () => `<div class="arc-point-body">
        <div class="arc-pair">${chapterField(nodes ? '到达章节' : '生效章节', 'arc-point-' + index, true)}
        ${nodes ? choice(row, 'transition', '如何到达', [['smooth', '逐渐过渡'], ['step', '到本章突变']]) : listener(row)}</div>
        <div class="arc-pair">
          ${text(row, 'label', nodes ? '阶段名称' : '关系名称', 32, nodes ? '例如，开始流露' : '例如，亲近又克制')}
          ${choice(row, 'emotion', nodes ? '阶段语气' : '对话语气', moods)}
        </div>
        ${nodes ? slider(row, 'expression', '阶段外露上限') : slider(row, 'delta', '外露上限增减', -100)}
        ${text(row, 'direction', nodes ? '阶段读法' : '对话读法', 64, nodes ? '例如，语尾允许微微上扬。' : '例如，说到对方名字时轻一点。')}
        <div class="arc-row-tools">${evidence(row)}<button class="text-button" data-remove>${icon('trash')}移除这条</button></div>
      </div>`);
    return `<details class="arc-point" data-kind="${tab}" data-index="${index}">
      <summary><span class="arc-point-name">${esc(pointTitle(row, nodes))}</span><small>${chapter(row)}</small></summary></details>`;
  });
  const note = nodes ? '渐变只改变外露上限。阶段语气和读法从到达章节起生效。' :
    '只影响此人对指定对象的对白。同一对象可分章设置，后面的关系接替前面的关系。';
  return `<p class="arc-note">${note}</p>
    <div class="arc-point-list">${rows.join('') || `<p class="arc-empty">${nodes ? '尚无成长节点，全书沿用人物底色。' : '尚未区分对象，所有对白沿用所在阶段。'}</p>`}</div>
    <button class="button" id="arc-add" ${nodes && points.length >= chapters.length ? 'disabled' : ''}>${icon('plus')}添加${title}</button>`;
}

export function pointTitle(row, nodes) {
  return (row.inactive ? '已失效 · ' : '') + (nodes ? '' : (row.target || '待选对象') + ' · ') +
    (row.label || (nodes ? '新阶段' : '新关系')) +
    '  ' + (nodes ? row.expression + '%' : signed(row.delta));
}


// Plot the baseline only. A relationship offset may change it in the result
// below, but should never move an actual growth point when switching listener.
function graph(profile, order, key, current) {
  const last = order.size - 1;
  if (!last) return '';
  const x = i => 20 + (i * 250 / last);
  const y = n => 88 - n * .75;
  let line = `M20,${y(profile.base.expression)}`;
  let dots = '';
  for (const point of sortedAt(profile.nodes, order)) {
    const pos = order.get(point.chapterId);
    if (pos == null) continue;
    line += point.transition === 'step' ? ` H${x(pos)} V${y(point.expression)}` : ` L${x(pos)},${y(point.expression)}`;
    dots += `<circle cx="${x(pos)}" cy="${y(point.expression)}" r="3.4" fill="currentColor"/>`;
  }
  line += ' H270';
  const here = x(order.get(key));
  return `<figure class="arc-curve">
      <figcaption>成长曲线 · 关系调整前</figcaption>
      <svg viewBox="0 0 290 100" role="img" aria-label="目录第 ${order.get(key) + 1} 项外露上限 ${current.expression}%，共 ${profile.nodes.length} 个节点">
        <path d="M20 13H270 M20 50H270 M20 88H270" fill="none" stroke="var(--control-line)" stroke-dasharray="3 4"/>
        <path d="${line} V88 H20 Z" fill="currentColor" opacity=".09"/>
        <path d="${line}" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linejoin="round" stroke-linecap="round"/>
        <path d="M${here} 6 V94" fill="none" stroke="currentColor" opacity=".6" stroke-dasharray="3 2"/>
        ${dots}<circle cx="${here}" cy="${y(current.expression)}" r="5" fill="var(--surface)" stroke="currentColor" stroke-width="2.8"/>
      </svg><div><span>开篇</span><span>末章</span></div></figure>`;
}

export function preview($, profile, order, esc, rebuild) {
  const key = $('chapter').value;
  const listener = $('listener');
  if (rebuild) {
    const selected = listener.value;
    const peers = new Map(profile.links.filter(r => peerKey(r)).map(r => [peerKey(r), r.target]));
    listener.innerHTML = '<option value="">未指定对象</option>' + Array.from(peers, ([id, name]) =>
      `<option value="${esc(id)}">${esc(name)}</option>`).join('');
    if (peers.has(selected)) listener.value = selected;
  }
  const current = arcAt(profile, order, key, listener.value);
  const {stage, link, expression, limit, gradual, emotion} = current;
  $('jump').textContent = '预览 ' + limit + '%';
  $('chart').innerHTML = graph(profile, order, key, current);
  const phase = [stage?.label || '人物底色', gradual && '过渡中'].filter(Boolean).join(' · ');
  const other = link ? (link.label || link.target) + ' ' + signed(link.delta) : listener.value ? '本章尚无关系' : '无调整';
  $('result').innerHTML = `<div class="arc-total"><span>外露上限</span><strong>${limit}%</strong></div>
    <dl><dt>当前阶段</dt><dd>${esc(phase)} · ${expression}%</dd>
        <dt>人物关系</dt><dd>${esc(other)}</dd>
        <dt>平时语气</dt><dd>${feelingName(emotion)}</dd></dl>`;
}

export function examples(rows, selected, esc) {
  const reading = rows.find(r => r.chapterId === selected);
  return rows.map(r => `<div class="arc-example" data-current="${r === reading}"><span title="${esc(r.title)}">${!r.chapterId ? '本句' : r.chapterNumber == null ? '目录 ' + r.ordinal : '第 ' + r.chapterNumber + ' 章'}</span>
    <span>上限 ${r.limit}%</span><strong>${feelingName(r.emotion)}${r.emotion === 'auto' ? '' : ' ' + r.intensity + '%'}</strong></div>`).join('') +
    (reading?.direction ? `<p class="arc-example-direction">${esc(reading.direction)}</p>` : '');
}


// A numeric view of the exact chapter rules in story_performance.stage.
// No passage, voice setting or suggestion is submitted by this preview.
export const styles = [
  ['冷静克制', {emotion: 'calm', expression: 10, sensitivity: 35, variation: 22, recovery: 'fast',
    temperament: '习惯先观察，遇事很少显露情绪。', direction: '保持平稳，句尾收住，短暂停顿后再回应。'}],
  ['温和内敛', {emotion: 'calm', expression: 38, sensitivity: 55, variation: 42, recovery: 'normal',
    temperament: '体察对方感受，说话留有余地。', direction: '起音放轻，句尾留一点气息。'}],
  ['坦率外放', {emotion: 'auto', expression: 85, sensitivity: 70, variation: 74, recovery: 'slow',
    temperament: '感受鲜明，愿意直接表达。', direction: '重音清楚，回应时语调自然起伏。'}],
];
export const recovery = [['fast', '很快平复'], ['normal', '正常'], ['slow', '保留余韵']];
export const signed = n => n > 0 ? '+' + n : String(n);
export const peerKey = link => link.inactive ? '' :
  link.targetId || (link.target.trim() ? 'name:' + link.target.trim().normalize('NFKC') : '');

// Hidden WebView2 windows postpone dialog "close" until the next rendered
// frame. The open property changes immediately, even when the app is minimized.
export function dismissed(dialog) {
  return new Promise(resolve => {
    const observer = new MutationObserver(() => {
      if (!dialog.open) {
        observer.disconnect();
        resolve();
      }
    });
    observer.observe(dialog, {attributes: true, attributeFilter: ['open']});
  });
}

export function sortedAt(rows, order) {
  return rows.slice().sort((a, b) => order.get(a.chapterId) - order.get(b.chapterId));
}

export function arcAt(profile, order, key, listener = '') {
  const pos = order.get(key);
  let {expression, emotion} = profile.base;
  let start = 0, stage = null, gradual = false;
  for (const node of sortedAt(profile.nodes, order)) {
    const end = order.get(node.chapterId);
    if (end == null) continue;
    if (end > pos) {
      if (node.transition === 'smooth' && pos > start && node.expression !== expression) {
        // Match story_performance.stage, including exact half points on long ramps.
        const weighted = expression * (end - pos) + node.expression * (pos - start);
        expression = Math.round(weighted / (end - start));
        gradual = true;
      }
      break;
    }
    if (node.emotion !== 'inherit') emotion = node.emotion;
    stage = node;
    start = end;
    expression = node.expression;
  }
  const link = listener && sortedAt(profile.links, order).filter(r => peerKey(r) === listener &&
    order.get(r.chapterId) <= pos).at(-1);
  if (link && link.emotion !== 'inherit') emotion = link.emotion;
  const limit = Math.max(0, Math.min(100, expression + (link?.delta || 0)));
  return {stage, link, gradual, expression, limit, emotion};
}

export function samePoint(kind, row, item) {
  if (item.chapterId !== row.chapterId) return false;
  if (kind === 'nodes') return true;
  return item.targetId && row.targetId ? item.targetId === row.targetId
    : !!item.target.trim() && item.target.trim().normalize('NFKC') === row.target.trim().normalize('NFKC');
}

export function mergeChecked(profile, candidate, picked) {
  const next = structuredClone(profile);
  if (picked.has('base')) next.base = structuredClone(candidate.base);
  for (const kind of ['nodes', 'links']) {
    candidate[kind].forEach((item, i) => {
      if (!picked.has(kind + i)) return;
      const found = next[kind].findIndex(row => samePoint(kind, row, item));
      if (found >= 0) next[kind][found] = structuredClone(item);
      else next[kind].push(structuredClone(item));
    });
  }
  return next;
}


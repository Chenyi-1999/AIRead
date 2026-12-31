// Only store the changed run, never a second copy of a whole book or its voices.
// The owner clears this stack on chapter load, import and cast deletion.
const clone = values => structuredClone(values);
const equal = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const limit = 100;

export function lineHistory({notify = () => {}, now = () => Date.now()} = {}) {
  const undo = [], redo = [];
  const status = () => notify({canUndo: !!undo.length, canRedo: !!redo.length});
  function reset() {
    undo.length = redo.length = 0;
    status();
  }

  function remember(index, before, after, field = '') {
    if (equal(before, after)) return;
    const at = now();
    const last = undo.at(-1);
    if (field && last?.field === field && last.index === index && at - last.at < 950 &&
        equal(last.after, before)) {
      last.at = at;
      last.after = clone(after);
      if (equal(last.before, last.after)) undo.pop();
    } else {
      undo.push({index, before: clone(before), after: clone(after), field, at});
      if (undo.length > limit) undo.shift();
    }
    redo.length = 0;
    status();
  }

  function step(lines, forward = false) {
    const [from, to] = forward ? [redo, undo] : [undo, redo];
    const item = from.at(-1);
    if (!item) return null;
    const {index, before, after} = item;
    const [expected, wanted] = forward ? [before, after] : [after, before];
    if (index < 0 || index > lines.length || !equal(lines.slice(index, index + expected.length), expected)) {
      reset();
      return null;
    }
    lines.splice(index, expected.length, ...clone(wanted));
    from.pop();
    item.field = '';
    to.push(item);
    status();
    return {index, id: lines[index]?.id || lines.at(-1)?.id || ''};
  }
  return {reset, remember, step};
}

export function splitLine(line, at, newId) {
  if (line.storyLocked) throw new Error('先解除这句的制本锁定，再拆分。');
  const text = line.text;
  // selectionStart is a UTF-16 index. Do not cut a surrogate pair, a
  // combining sequence, CRLF or a family emoji in half.
  if (!Number.isInteger(at) || at <= 0 || at >= text.length ||
      !text.slice(0, at).trim() || !text.slice(at).trim()) {
    throw new Error('请先把光标放在台词中间，再拆分。');
  }
  let valid = !/[\uDC00-\uDFFF]/.test(text[at]);
  if (valid && typeof Intl.Segmenter === 'function') {
    const segments = new Intl.Segmenter('zh-CN', {granularity: 'grapheme'}).segment(text);
    valid = segments.containing(at)?.index === at;
  }
  if (!valid) throw new Error('请把光标移到完整字符之后。');
  return [{...line, text: text.slice(0, at)}, {...line, id: newId, text: text.slice(at)}];
}

export function joinLines(first, second) {
  if (!second) throw new Error('已经是最后一句了。');
  if (first.storyLocked || second.storyLocked) throw new Error('有台词已锁定，请先解除制本锁定。');
  if (first.role !== second.role) throw new Error('下一句由其他角色说话，无法合并。');
  if (first.text.length + second.text.length > 20000) throw new Error('合并后台词过长，请先拆短。');
  const acting = line => [line.direction || '', line.delivery || 'auto',
    line.emotion || 'auto', line.emotion && line.emotion !== 'auto' ? (line.intensity ?? 55) : 0];
  if (!equal(acting(first), acting(second))) {
    throw new Error('两句的情绪或演绎不同，请先统一后合并。');
  }
  return {...first, text: first.text + second.text};
}

export const pageLimit = 300;
export function pageForLines(all, current = 0, target = '') {
  const targetIndex = target && all.findIndex(({line}) => line.id === target);
  const pages = Math.max(1, Math.ceil(all.length / pageLimit));
  const page = Math.max(0, Math.min(pages - 1, target && targetIndex >= 0 ? Math.floor(targetIndex / pageLimit) : current));
  return {pages, page, shown: all.slice(page * pageLimit, (page + 1) * pageLimit)};
}

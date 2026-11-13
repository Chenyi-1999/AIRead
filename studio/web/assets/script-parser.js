// Imports never infer a speaker from a quote alone. Only an unambiguous named
// attribution immediately before it can assign a known character. Every other
// quotation remains editable under the narrator, and is reported for review.
const quotePairs = new Map([['“', '”'], ['‘', '’'], ['「', '」'], ['『', '』']]);
const attribution = /(?:解释道|回答道|回答|说道|问道|答道|喊道|叫道|笑道|叹道|低声道|感慨道|道|说|问|喊|答)[：:]?\s*$/;
const objectMarker = /(?:看向|望向|看着|盯着|面对|对着|对|向|朝|给|告诉)\s*$/;

function attributedRole(prefix, roles) {
  if (!attribution.test(prefix)) return null;
  // Limit attribution lookup to the current sentence; commas may connect an
  // action and its speech verb, as in “楚秋河呵呵一笑，随意解释道：”.
  const sentence = prefix.split(/[。！？!?]/).pop();
  const mentions = roles.filter(role => role.name && sentence.includes(role.name))
    .map(role => ({ role, index: sentence.lastIndexOf(role.name) }))
    .sort((a, b) => b.index - a.index);
  const candidate = mentions[0];
  if (!candidate || objectMarker.test(sentence.slice(0, candidate.index))) return null;
  if (sentence.length - candidate.index > 60) return null;
  return candidate.role;
}

function quotedRanges(text) {
  const ranges = [];
  const stack = [];
  let start = -1;
  for (let index = 0; index < text.length; index++) {
    const character = text[index];
    if (quotePairs.has(character)) {
      if (!stack.length) start = index;
      stack.push(quotePairs.get(character));
    } else if (stack.length && character === stack[stack.length - 1]) {
      stack.pop();
      if (!stack.length) ranges.push([start, index + 1]);
    }
  }
  return ranges;
}

export function parseScriptText(text, roles, makeId) {
  if (!roles.length) throw new Error('请先添加旁白角色。');
  const narrator = roles.find(role => role.name === '旁白') || roles[0];
  const lines = [];
  let unassignedQuotes = 0;
  const add = (value, role = narrator) => {
    if (value.trim()) lines.push({ id: makeId(), role: role.id, text: value, direction: '' });
  };
  for (const paragraph of text.replace(/^\uFEFF/, '').split(/\r?\n/).map(line => line.trim()).filter(Boolean)) {
    const explicit = paragraph.match(/^([^：:\n]{1,80})[：:]\s*(.+)$/);
    const explicitRole = explicit && roles.find(role => role.name === explicit[1].trim());
    if (explicitRole) {
      add(explicit[2], explicitRole);
      continue;
    }
    const ranges = quotedRanges(paragraph);
    if (!ranges.length) {
      add(paragraph);
      continue;
    }
    let cursor = 0;
    for (const [start, end] of ranges) {
      const prefix = paragraph.slice(cursor, start);
      add(prefix);
      const role = attributedRole(prefix, roles);
      add(paragraph.slice(start, end), role || narrator);
      if (!role) unassignedQuotes++;
      cursor = end;
    }
    add(paragraph.slice(cursor));
  }
  return { lines, unassignedQuotes };
}

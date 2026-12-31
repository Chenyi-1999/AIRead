// Filter by the speaker in the proposal even when a correction is staged.
// Rows must not vanish under the pointer while the reader auditions options.
export const rowKey = row => row.speakerId || 'unknown';

export function groupSpeakers(data) {
  const people = new Map();
  const names = new Map([...data.roles, ...data.characters].map(role => [role.id, role.name]));
  for (const row of data.lines) {
    const key = rowKey(row);
    if (!people.has(key)) people.set(key, {
      name: names.get(key) || '待指定', count: 0, first: row.n, targets: new Map(), cues: []
    });
    const person = people.get(key);
    person.count++;
    if (row.target) person.targets.set(row.target, (person.targets.get(row.target) || 0) + 1);
    if ((row.intent || row.inner) && person.cues.length < 3) {
      person.cues.push({n: row.n, inner: row.inner, intent: row.intent});
    }
  }
  return people;
}

// Staging is local to the current review version. A row with an individual
// edit (including a keep decision) never participates in a batch correction.
export function assignmentScope(visible, draft) {
  const assignable = [], staged = [];
  for (const row of visible) {
    if (!draft.person || rowKey(row) !== draft.person || !row.suggested ||
        row.applied || row.review || row.locked || row.protected) continue;
    const edit = draft.changes.get(row.n);
    if (edit && draft.assignments.get(row.n) === edit) staged.push(row);
    if (!edit && draft.selected.has(row.n)) assignable.push(row);
  }
  return {assignable, staged};
}

export function assignRole(data, visible, draft, id) {
  if (!data.characters.some(role => role.id === draft.person) ||
      !data.roles.some(role => role.id === id) || id === draft.person) return 0;
  const {assignable} = assignmentScope(visible, draft);
  for (const row of assignable) {
    const edit = {role: id};
    draft.assignments.set(row.n, edit);
    draft.changes.set(row.n, edit);
  }
  return assignable.length;
}

export function restoreAssignments(visible, draft) {
  const {staged} = assignmentScope(visible, draft);
  for (const row of staged) {
    draft.assignments.delete(row.n);
    draft.changes.delete(row.n);
  }
  return staged.length;
}

// The arc and the expanded row describe the same performance, including
// locked lines and checked "keep current script" decisions.
export function performance(row, item) {
  return row.applied || row.locked || item.keep ? row.original : item;
}

import {test} from 'node:test';
import assert from 'node:assert/strict';
import {createDraftSession, draftRows, restoreDraft} from '../assets/review-drafts.js';

function setup() {
  const report = {chapterId: 'a', meta: {id: 'edition'}, lines: [
    {n: 1, suggested: true}, {n: 2, suggested: true},
    {n: 3, suggested: false, locked: true}, {n: 4, suggested: false, applied: true},
    {n: 5, suggested: false, review: true}
  ]};
  const draft = {changes: new Map(), assignments: new Map(), selected: new Set([1, 2])};
  return {report, draft};
}

test('only checkbox and performance differences are restored, never locked or applied lines', () => {
  const {report, draft} = setup();
  const staged = {n: 1, pick: true, edit: {role: 'line-role'}, assigned: true};
  const manual = {n: 5, pick: true, edit: {direction: '短促', intensity: 33}};
  report.draft = {rows: [staged, manual], skipped: [2], token: 'first'};
  restoreDraft(report, draft);
  draft.selected.add(3);
  draft.changes.set(4, {keep: true});
  assert.equal(draft.assignments.get(1), draft.changes.get(1));
  assert.deepEqual(draftRows(report, draft), [staged, {n: 2, pick: false}, manual]);
});

test('rapid slider updates during a save are serialized behind the new token', async () => {
  const {report, draft} = setup();
  const events = [], requests = [];
  let complete;
  const session = createDraftSession({report, draft, put: async (doc, body) => {
    assert.equal(doc, report);
    requests.push(body);
    if (requests.length === 1) await new Promise(resolve => { complete = resolve; });
    return {token: 'version-' + requests.length, proposalId: report.meta.id};
  }, show: s => events.push(s)});
  draft.changes.set(1, {intensity: 21});
  session.update();
  const first = session.flush();
  for (let n = 22; n <= 76; n++) {
    draft.changes.set(1, {intensity: n});
    session.update();
  }
  const second = session.flush();
  complete();
  assert.deepEqual(await Promise.all([first, second]), [true, true]);
  assert.equal(requests.length, 2);
  assert.equal(requests[0].rows[0].edit.intensity, 21);
  assert.equal(requests[1].rows[0].edit.intensity, 76);
  assert.equal(requests[1].token, 'version-1');
  assert.equal(session.token(), 'version-2');
  assert.equal(events.at(-1).pending, false);
  assert.equal(session.changed(), false);
  session.stop();
});

test('late replies cannot replace the new chapter’s draft status', async () => {
  const {report, draft} = setup();
  const shown = [];
  let complete;
  const session = createDraftSession({report, draft,
    put: () => new Promise(resolve => { complete = resolve; }),
    show: status => shown.push(status)});
  draft.changes.set(2, {intensity: 56});
  session.update();
  const saved = session.flush();
  session.stop();
  complete({proposalId: report.meta.id, token: 'saved-elsewhere'});
  assert.equal(await saved, true);
  assert.equal(session.token(), 'saved-elsewhere');
  assert.deepEqual(shown.map(s => s.pending), [true]);
});

test('a conflicting save retains edits until the operator retries', async () => {
  const {report, draft} = setup();
  let attempts = 0, shown;
  const session = createDraftSession({report, draft, put: async () => {
    if (!attempts++) throw new Error('another editor');
    return {token: 'accepted', proposalId: 'edition'};
  }, show: s => { shown = s; }});
  draft.selected.delete(2);
  session.update();
  assert.equal(await session.flush(), false);
  assert.equal(shown.error, 'another editor');
  assert.equal(session.changed(), true);
  assert.equal(draft.selected.has(2), false);
  assert.equal(report.draft, undefined);
  assert.equal(await session.flush(), true);
  assert.deepEqual(report.draft.rows, [{n: 2, pick: false}]);
  assert.equal(shown.error, '');
  session.stop();
});

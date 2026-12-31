import {test} from 'node:test';
import assert from 'node:assert/strict';
import {batchGroups, selectedChapters} from '../assets/story-batch.js';

const entries = Array.from({length: 1605}, (_, i) => ({
  id: 'version' + i, chapterId: 'a' + i, lineCount: 156, applied: 0,
  title: i === 401 ? '海上的灯' : '第' + (i + 1) + '章', runId: i > 199 ? 'later' : 'first'
}));
const catalog = entries.map((row, i) => ({id: row.chapterId, chapterNumber: i + 101}));

test('filter across all chapter groups using real chapter numbers and titles', () => {
  const groups = batchGroups(entries, catalog);
  assert.deepEqual(groups.map(group => group.length), [250,250,250,250,250,250,105]);
  assert.equal(batchGroups(entries, catalog, 'first')[0].length, 200);
  assert.equal(batchGroups(entries, catalog, '', '455 - 505')[0][0].chapterId, 'a354');
  assert.equal(batchGroups(entries, catalog, '', '455至505')[0].length, 51);
  assert.equal(batchGroups(entries, catalog, '', '海上')[0][0].id, 'version401');
  assert.equal(batchGroups(entries, catalog, 'first', '海上').length, 0);
  assert.throws(() => batchGroups(entries, catalog, '', '30-20'), /结束章节/);
});

test('chapter boundaries are retained at the transaction limit', () => {
  const items = entries.slice(0, 126).map(row => ({...row, lineCount: 2000}));
  assert.deepEqual(batchGroups(items, catalog).map(group => group.length), [25,25,25,25,25,1]);
  items[0].applied = 2000;
  items[9].applied = 2000;
  assert.equal(batchGroups(items, catalog).flat().length, 124);
});

test('stale and unchecked chapters are excluded and matching roles are deduplicated', () => {
  const chapters = entries.slice(0, 6).map((row, i) => ({...row, counts: {suggested: i ? 4 : 0},
    proposalId: row.id, draftToken: 'tok' + i, stale: i === 4, newRoles: [{id:'r',name:'苏晚'}]}));
  const proposed = selectedChapters(chapters, new Set(['version2']));
  assert.equal(proposed.chosen, 12);
  assert.deepEqual(proposed.names, ['苏晚']);
  assert.equal(proposed.skipped, 456);
  assert.deepEqual(proposed.items.map(row=>row.draftToken), ['tok1','tok3','tok5']);
});

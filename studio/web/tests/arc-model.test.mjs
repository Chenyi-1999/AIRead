import {test} from 'node:test';
import assert from 'node:assert/strict';
import {arcAt, samePoint, mergeChecked, peerKey, styles} from '../assets/arc-model.js';
import {around, chapterLabel} from '../assets/arc-chapters.js';
import {chapterIndex} from '../assets/story-view.js';

const order = new Map(['z', 'm', 'a', 's', 'b'].map((key, i) => [key, i]));

test('long books use actual chapter numbers and a bounded range of native choices', () => {
  const chapters = Array.from({length: 10000}, (_, i) => ({id: 'ch-' + i, name: '第' + (i + 50) + '章', chapterNumber: i + 50}));
  chapters.unshift({id: 'preface', name: '序章', chapterNumber: null});
  assert.equal(chapterIndex(chapters, '100'), 51);
  assert.equal(chapterIndex(chapters, '第100章'), 51);
  assert.equal(chapterLabel(chapters[51], 51), '第100章（目录第 52 项）');
  assert.equal(chapterLabel(chapters[51], 99), '第100章');
  for (const i of [0, 1, 100, 1500, 9977, 10000]) {
    const {rows, start} = around(chapters, i);
    assert.equal(rows.length, 61);
    assert.equal(rows[i - start], chapters[i]);
  }
  assert.equal(around(chapters.slice(0, 5), 1).rows.length, 5);
});
const sample = {
  base: {...styles[0][1]},
  nodes: [
    {chapterId: 'b', label: '戒备', transition: 'step', expression: 5, emotion: 'inherit'},
    {chapterId: 'a', label: '初次信任', transition: 'smooth', expression: 50, emotion: 'auto'},
  ],
  links: [
    {chapterId: 's', targetId: 'wan', target: '苏晚', delta: -20, label: '误会', emotion: 'inherit'},
    {chapterId: 'm', targetId: 'wan', target: '苏晚', delta: 15, label: '老友', emotion: 'happy'},
  ],
};

test('preview mirrors chapter evaluation and never discloses the next phase', () => {
  const at = [...order.keys()].map(key => arcAt(sample, order, key, 'wan'));
  assert.deepEqual(at.map(r => r.expression), [10, 30, 50, 50, 5]);
  assert.deepEqual(at.map(r => r.limit), [10, 45, 65, 30, 0]);
  assert.deepEqual(at.map(r => r.emotion), ['calm', 'happy', 'happy', 'auto', 'auto']);
  assert.deepEqual(at.map(r => r.gradual), [false, true, false, false, false]);
  assert.equal(at[1].stage, null);
  assert.equal(arcAt(sample, order, 'm', 'somebody-else').limit, 30);
  assert.equal(sample.nodes[0].label, '戒备');
});

test('long rising and falling curves round exact half points up', () => {
  const chapters = new Map(Array.from({length: 101}, (_, i) => ['c' + i, i]));
  for (const [start, end] of [[10, 60], [60, 10]]) {
    const profile = {base: {expression: start, emotion: 'calm'}, links: [],
      nodes: [{chapterId: 'c100', transition: 'smooth', expression: end, emotion: 'inherit'}]};
    for (const [key, offset] of chapters) {
      const expected = Math.round(start + (end > start ? 0.5 : -0.5) * offset);
      assert.equal(arcAt(profile, chapters, key).expression, expected, key);
    }
  }
});

test('explicit choices preserve other edits, replace the right relationship and copy evidence', () => {
  const changes = {base: {expression: 100}, nodes: [],
    links: [{chapterId: 'm', targetId: '', target: '苏晚', delta: 20, evidence: {n: 2}},
      {chapterId: 'm', targetId: '', target: '林舟', delta: -5}]};
  const next = mergeChecked(sample, changes, new Set(['links0']));
  assert.equal(next.base.expression, 10);
  assert.equal(next.links.length, 2);
  assert.equal(next.links[1].delta, 20);
  assert.equal(sample.links[1].delta, 15);
  next.links[1].evidence.n = 9;
  assert.equal(changes.links[0].evidence.n, 2);
  assert.equal(peerKey(next.links[1]), 'name:苏晚');
  assert.equal(samePoint('links', sample.links[1], {...sample.links[1], targetId: 'other'}), false);
});

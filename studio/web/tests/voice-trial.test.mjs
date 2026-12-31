import test from 'node:test';
import assert from 'node:assert/strict';
import {trialJob, trialLine} from '../assets/voice-trial.js';

test('model trial uses the selected line only for its own speaker, otherwise a short spoken line', () => {
  const lines = [
    {id: 'silent', role: 'a', text: '……？！'},
    {id: 'long', role: 'a', text: '很长的一段话'.repeat(16)},
    {id: 'other', role: 'b', text: '我听见了。'},
    {id: 'short', role: 'a', text: '先听我把这句话说完。'}
  ];
  const {choices, selected} = trialLine(lines, 'a', 'other');
  assert.deepEqual(choices.map(item => item.id), ['long', 'short']);
  assert.equal(selected.id, 'short');
  assert.equal(selected.n, 4);
  assert.equal(trialLine(lines, 'a', 'long').selected.id, 'long');
  assert.equal(trialLine(lines, 'c', 'long').selected, undefined);
});

test('never substitute a stale voice, different model, chapter, line or unrelated comparison', () => {
  const scope = {libraryId: 'book', chapterId: 'one'};
  const role = {roleId: 'r', sampleToken: 'new'};
  const job = {...scope, kind: 'line', model: 'qwen3', comparison: true, lineId: 'selected',
    voiceAudition: {...role, rev: 3}};
  const pick = other => trialJob([other], scope, role, 'selected', 'qwen3', 3);
  assert.equal(pick(job), job);
  for (const delta of [{libraryId: 'no'}, {chapterId: 'two'}, {comparison: false}, {kind: 'chapter'},
    {model: 'indextts2'}, {lineId: 'other'}, {voiceAudition: null}, {voiceAudition: {...role, rev: 2}},
    {voiceAudition: {...role, rev: 3, sampleToken: 'old'}}]) assert.equal(pick({...job, ...delta}), undefined);
});

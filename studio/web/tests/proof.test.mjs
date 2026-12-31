import {test} from 'node:test';
import assert from 'node:assert/strict';
import {proofQueue, proofBatch, readEnds, localVoice} from '../assets/proof.js';

const entries = texts => texts.map((text, index) => ({line: {text, id: String(index)}, index}));
test('long sentences, punctuation, empty and unusual characters do not lose the source ordinal', () => {
  const txt = '啊'.repeat(503) + '，' + '听到了。'.repeat(92) + '𠮷';
  const queue = proofQueue(entries(['…', '', txt, '到了。', 'English.']));
  assert.equal(queue[0].number, 3);
  assert.equal(queue[1].number, 3);
  assert.equal(queue[1].id,'2');
  assert.equal(queue[0].text + queue[1].text,txt);
  assert.deepEqual(proofBatch(queue, 0),queue.slice(0,1));
  assert.deepEqual(proofBatch(queue, 1),queue.slice(1,3));
  assert.equal(proofBatch(queue,3)[0].number,5);
  const many = proofQueue(entries(Array(55).fill('你好。')));
  assert.equal(proofBatch(many,2).length,16);
  const max = proofQueue(entries(['看'.repeat(800), '啊']));
  assert.equal(proofBatch(max, 0).length,1);
});
test('untrusted or nonlocal voices are never selected by the web proofreader', () => {
  const all = [{lang:'zh-CN',localService:false}, {lang:'zh-CN'}, {lang:'zh_HK',localService:true},
    {lang:'en-US',localService:true}, {lang:'zh-CN', localService:true}];
  assert.equal(localVoice(all,'zh'),all[4]);
  assert.equal(localVoice(all.slice(0,3),'zh'),all[2]);
  assert.equal(localVoice(all.slice(0,2),'zh'),undefined);
  assert.equal(localVoice(all,'en'),all[3]);
});
test('invalid or incomplete WAV timings never become line highlights', () => {
  assert.deepEqual(readEnds('12,500,975', 3),[12,500,975]);
  for (const s of [null,'','0,1','20','20,20','50,49','1,NaN','3,-1','3,Infinity','88,89.3']) {
    assert.throws(() => readEnds(s,2));
  }
})

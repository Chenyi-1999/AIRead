import assert from 'node:assert/strict';
import {test} from 'node:test';
import {lineHistory, splitLine, joinLines, pageForLines, pageLimit} from '../assets/line-edits.js';

const line = () => ({id:'01',role:'林舟',text:'“别急，  稍等。”',direction:'保持克制',emotion:'calm',intensity:34});
test('split and rejoin preserve every character, direction and voice', () => {
  const orig = line();
  const parts = splitLine(orig, 4, 'two');
  assert.equal(parts[0].id, orig.id);
  assert.equal(parts[1].id, 'two');
  assert.equal(parts[1].text, '  稍等。”');
  assert.equal(parts[1].intensity, 34);
  assert.deepEqual(joinLines(...parts), orig);
  assert.throws(() => splitLine({...orig,storyLocked:true}, 3, 'two'), /锁定/);
  for (const at of [0, -1, orig.text.length, undefined, 1.1]) assert.throws(() => splitLine(orig, at, 'two'));
});
test('grapheme-safe boundaries and conflicting speaker/acting guard', () => {
  for (const text of ['🤔嗯','a\u0301b','\r\n下']) assert.throws(() => splitLine({...line(), text}, 1, 'n'));
  for (const b of [{storyLocked:true},{role:'v2'},{direction:''},{intensity:57},{emotion:'happy'},{delivery:'action'}]) {
    assert.throws(() => joinLines(line(), {...line(),id:'02',...b}));
  }
  assert.throws(() => joinLines(line(), undefined));
});
test('edits are coalesced by field and time, undo and redo work on isolated copies', () => {
  let time=10;
  let flags = {};
  const h=lineHistory({notify:v=>flags=v, now:()=>time});
  const lines=[line()];
  for(const word of ['我', '我来', '我来。']) {
    const before = {...lines[0]};
    lines[0].text = word;
    h.remember(0,[before],lines,'text');
    time+=100;
  }
  assert.deepEqual(flags,{canUndo:true,canRedo:false});
  time+=1000;
  h.remember(0,lines,[{...line(),text:'后来'}],'text');
  lines[0].text = '后来';
  h.step(lines);
  assert.equal(lines[0].text,'我来。');
  h.step(lines);
  assert.deepEqual(lines,[line()]);
  h.step(lines,true);
  assert.equal(lines[0].text,'我来。');
  const parts=splitLine(lines[0],1,'two');
  h.remember(0,lines,parts);
  lines.splice(0,1,...parts);
  assert.equal(h.step(lines,true),null);
  h.step(lines);
  assert.equal(lines[0].text,'我来。');
  h.step(lines,true);
  assert.equal(lines[1].id,'two');
  h.remember(1,[lines[1]],[]);
  lines.pop();
  h.step(lines);
  assert.deepEqual(lines,parts);
  h.reset();
  assert.equal(h.step(lines),null);
  assert.deepEqual(flags,{canUndo:false,canRedo:false});
});
test('undo never replaces a changed line, paging always reveals the supplied evidence', () => {
  const h=lineHistory();
  const lines=[line()];
  h.remember(0,[],lines);
  lines[0].id='changed';
  assert.equal(h.step(lines),null);
  assert.equal(lines.length,1);
  const rows=Array.from({length:pageLimit*3+5},(_,index)=>({line:{id:'line-'+index},index}));
  assert.equal(pageForLines(rows,5).shown.length,5);
  assert.equal(pageForLines(rows,0,'line-'+(pageLimit+3)).page,1);
  assert.deepEqual(pageForLines([],1),{page:0,pages:1,shown:[]});
})

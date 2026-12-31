import {test} from 'node:test';
import assert from 'node:assert/strict';
import {groupSpeakers, assignmentScope, assignRole, restoreAssignments, performance} from '../assets/story-people.js';

const data = {
  characters: [{name:'阿舟', id:'new'}], roles:[{name:'林舟', id:'known'}],
  lines: [{target:'苏晚', inner:'惊讶'}, {target:'苏晚', intent:'试探'}, {locked:true}, {review:true},
    {applied:true}, {protected:true}, {speakerId:'known', speaker:'小林'}, {}, {}, {}, {}]
    .map((item,i) => ({n:i+1, suggested:true, speaker:'阿舟', speakerId:'new', ...item}))
};
const fresh = () => ({person:'new', changes:new Map([[8, {keep:true}], [9, {direction:'读轻一点'}]]),
  assignments:new Map(),selected:new Set([1,2,3,4,5,6,7,8,9,11])});

test('character summary points back to the same lines, displayed by canonical role', () => {
  const people=groupSpeakers(data);
  assert.equal(people.get('new').count,10);
  assert.equal(people.get('new').targets.get('苏晚'),2);
  assert.equal(people.get('new').cues[1].n,2);
  assert.equal(people.get('known').name,'林舟');
  assert.equal(people.get('known').first,7);
});

test('temporary correction is limited to the current safe, untouched selection', () => {
  const draft=fresh();
  const shown=data.lines.slice(0,-1);
  assert.deepEqual(assignmentScope(shown,draft).assignable.map(row=>row.n),[1,2]);
  assert.equal(assignRole(data,shown,draft,'wrong'),0);
  assert.equal(assignRole(data,shown,draft,'new'),0);
  assert.equal(assignRole(data,shown,draft,'known'),2);
  assert.equal(assignRole(data,shown,draft,'known'),0);
  assert.deepEqual(draft.changes.get(2),{role:'known'});
  assert.equal(draft.changes.get(8).keep,true);
  assert.equal(draft.changes.has(11),false);
  assert.equal(data.lines[0].speakerId,'new');
  draft.changes.set(2, {role:'known',emotion:'calm'});
  assert.equal(restoreAssignments(shown,draft),1);
  assert.deepEqual(draft.changes.get(2),{role:'known',emotion:'calm'});
  assert.equal(draft.changes.has(1),false);
});

test('arc preserves the actual performance for protected, adopted and kept lines', () => {
  const row={original:{emotion:'surprised',intensity:40}};
  const edit={emotion:'angry',intensity:70};
  assert.equal(performance({...row,locked:true},edit),row.original);
  assert.equal(performance({...row,applied:true},edit),row.original);
  assert.equal(performance(row,{...edit,keep:true}),row.original);
  assert.equal(performance(row,edit),edit);
});

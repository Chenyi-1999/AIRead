import {test} from 'node:test';
import assert from 'node:assert/strict';
import {aliasChanges, filterRoles} from '../assets/roles.js';
const roles = [{id: 'a', name: '苏晚', aliases: ['小晚','Lucy'],voice:'轻柔的成年女声'},
  {id: 'b', name: '林舟', traits:'说话温吞'}];
test('canonical aliases are deduplicated and do not change the existing cast', () => {
  assert.deepEqual(aliasChanges(roles[1],roles,' 林舟、阿舟,小林，阿舟;  小林  '),['阿舟','小林']);
  for (const item of ['苏晚','小晚','ＬＵＣＹ']) assert.throws(() => aliasChanges(roles[1],roles,item), /苏晚/);
  assert.throws(() => aliasChanges(roles[1],roles,'大'.repeat(81)), /80/);
  assert.throws(() => aliasChanges(roles[1],roles,Array.from({length:65}, (_,n)=>'甲'+n).join(',')), /64/);
  assert.equal(roles[1].aliases, undefined);
});
test('book search includes alternate names, spoken timbre and personality', () => {
  for(const q of ['小晚','Ｌｕｃｙ','女声','苏晚']) assert.deepEqual(filterRoles(roles,q),[roles[0]]);
  assert.deepEqual(filterRoles(roles,'温吞'),[roles[1]]);
  assert.equal(filterRoles(roles,'未知').length,0);
  assert.deepEqual(filterRoles(roles,''),roles);
});

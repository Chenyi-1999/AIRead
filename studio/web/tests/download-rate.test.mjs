import {test} from 'node:test';
import assert from 'node:assert/strict';
import {downloadProgress, transferMeter, rateLabel, verificationProgress} from '../assets/download-rate.js';

test('a reusable runtime is never presented as a partial weight download', () => {
  const row = {runtime_ready: true, total: 110, done: 10, weight_bytes: 0, weight_total_bytes: 100};
  assert.deepEqual(downloadProgress(row), {done: 0, total: 100, weights: true, resume: false});
  assert.equal(downloadProgress({...row, weight_bytes: 33}).resume, true);
  assert.equal(downloadProgress({...row, weight_bytes: 100}).resume, false);
  assert.deepEqual(downloadProgress({downloaded_bytes: 10, total_bytes: 110}),
    {done: 10, total: 110, weights: false, resume: true});
  assert.equal(downloadProgress({...row, ready: true, done: 110}).weights, false);
});

test('legacy verification without byte counters keeps its phase and has no guessed percentage', () => {
  const state = {phase:'verifying', progress:1};
  const check = verificationProgress(state);
  assert.equal(check.progress, null);
  assert.equal(check.text, '正在校验');
  assert.equal(check.action, '暂停安装');
  assert.equal(verificationProgress({...state,local_check:true}).action, '校验中');
  assert.equal(verificationProgress({phase:'checking'}).text, '检查本地文件');
});

test('a queued local check is never reported as a download or approval', () => {
  const info = {phase: 'checking', check_position: 2, local_check: true, done: 900, total: 1000};
  assert.equal(verificationProgress(info).action, '优先校验');
  assert.equal(verificationProgress({...info,check_position:1}).canPrioritize, false);
  const active = {...info, phase: 'verifying', checked_bytes: 300, check_total_bytes: 600};
  const result = verificationProgress(active);
  assert.equal(result.text, '本地校验 50% · 300 / 600');
  assert.equal(result.progress, .5);
  assert.equal(verificationProgress({...active,local_check:false}).action, '暂停安装');
  assert.equal(verificationProgress({...active,ready:true}), null);
  assert.equal(verificationProgress({...active,phase:'downloading'}), null);
  assert.equal(verificationProgress({...active,checked_bytes:700}).progress, 1);
});

test('tracks real bytes and distinguishes slow sources from verifying weights', () => {
  let time = 1000;
  const meter = transferMeter(() => time);
  const state = {phase: 'downloading', done: 0, total: 80000, current_file: 'download.gguf'};
  assert.equal(meter('r', state).rate, 0);
  time += 1000;
  state.done = 3000;
  assert.equal(meter('r', state).rate, 3000);
  time += 5000;
  state.done = 18000;
  assert.match(rateLabel(meter('r', state), String), /3000.秒.*不到 1 分钟/);
  time += 14000;
  assert.match(rateLabel(meter('r', state), String), /等待数据 14 秒/);
  assert.equal(meter('r', {...state,phase:'verifying'}), null);
  time += 1000;
  assert.equal(meter('r', {...state,done:20000}).rate, 0);
  assert.equal(meter('r', {...state,ready:true}), null);
});

test('paused, replaced or resumed file bytes never count as recent bandwidth', () => {
  let time = 1000;
  const meter = transferMeter(() => time);
  const tick = (id, amount, file='test') => meter(id, {phase:'downloading',downloaded_bytes:amount,total_bytes:25000,current_file:file});
  tick('a', 3000);
  tick('b', 2000);
  time += 2000;
  assert.equal(tick('a', 5000).rate, 1000);
  assert.equal(tick('b', 6000).rate, 2000);
  time += 1000;
  assert.equal(tick('a', 100).rate, 0);
  assert.equal(tick('b', 14000, 'new').rate, 0);
  assert.equal(meter('b', {phase:'cancelled'}), null);
  assert.equal(tick('b', 24000).rate, 0);
  assert.equal(tick('b', 25000), null);
});

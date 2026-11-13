import assert from 'node:assert/strict';
import { test } from 'node:test';
import { parseScriptText } from '../assets/script-parser.js';

const roles = [
  { id: 'narrator', name: '旁白' },
  { id: 'chu', name: '楚秋河' },
  { id: 'bai', name: '白真真' },
];
const parse = text => parseScriptText(text, roles, () => 'test-id');

test('splits real prose attributions without dropping original words or punctuation', () => {
  const original = '一旁的楚秋河呵呵一笑，随意解释道：“自从玉星寒拿了年级第一以后就这样了。”';
  const { lines, unassignedQuotes } = parse(original);
  assert.deepEqual(lines.map(line => line.role), ['narrator', 'chu']);
  assert.equal(lines.map(line => line.text).join(''), original);
  assert.equal(unassignedQuotes, 0);
});

test('supports single curly quotes, corner quotes, and nested quotes', () => {
  for (const [open, close] of [['‘', '’'], ['「', '」'], ['『', '』'], ['“', '”']]) {
    const original = `白真真皱眉道：${open}谁超了他，他就要偷袭谁？${close}`;
    const { lines } = parse(original);
    assert.equal(lines[1].role, 'bai');
    assert.equal(lines.map(line => line.text).join(''), original);
  }
  const nested = parse('楚秋河说道：“他只说了‘你好’。”');
  assert.equal(nested.lines.length, 2);
  assert.equal(nested.lines[1].text, '“他只说了‘你好’。”');
});

test('ambiguous quotations remain separate narrator rows for manual assignment', () => {
  const original = '她想了一下。“为什么？”远处传来脚步声。';
  const { lines, unassignedQuotes } = parse(original);
  assert.deepEqual(lines.map(line => line.role), ['narrator', 'narrator', 'narrator']);
  assert.equal(unassignedQuotes, 1);
  assert.equal(lines.map(line => line.text).join(''), original);
  assert.equal(parse('有人看向白真真说道：“你好。”').unassignedQuotes, 1);
  assert.equal(parse('楚秋河对白真真说道：“你好。”').unassignedQuotes, 1);
});

test('uses nearest named subject only when the attribution is clear', () => {
  assert.equal(parse('楚秋河走近，白真真皱眉道：“什么？”').lines[1].role, 'bai');
  assert.equal(parse('楚秋河闭上眼睛。“什么？”').unassignedQuotes, 1);
});

test('structured speaker labels remain supported; unknown labels are preserved', () => {
  assert.equal(parse('楚秋河：你好').lines[0].role, 'chu');
  assert.equal(parse('楚秋河：你好').lines[0].text, '你好');
  assert.equal(parse('陌生人：你好').lines[0].text, '陌生人：你好');
  assert.equal(parse('开头“缺失闭引号').lines[0].text, '开头“缺失闭引号');
  assert.equal(parse('\uFEFF旁白：开场\r\n\r\n白真真：你好').lines.length, 2);
});

import test from 'node:test';
import assert from 'node:assert/strict';
import {chapterTimeline, playingLine} from '../assets/chapter-listen.js';

test('chapter playback starts at the first beat and follows pauses to the last sentence', () => {
  const {clips, timeline} = chapterTimeline([
    {lineId: 'a', start: 0, end: 3.3},
    {lineId: 'b', start: 3.3, end: 5.1}, {lineId: 'b', start: 5.1, end: 9.25},
    {lineId: 'c', start: 9.25, end: 10, pauseOnly: true},
    {lineId: 'd', start: 10.5, end: 18},
  ], '/audio/book.mp3');
  assert.equal(clips.get('a').start, 0);
  assert.equal(clips.get('b').start, 3.3);
  assert.equal(clips.get('b').end, 9.25);
  assert.deepEqual([0, 3.3, 5.1, 9.249, 9.25, 10.1, 17.999, 18].map(t => playingLine(timeline, t)),
    ['a', 'b', 'b', 'b', 'c', '', 'd', '']);
});

test('broken, disordered or overlapping sentence maps never seek unrelated audio', () => {
  const a = {lineId: 'a', start: 0, end: 2};
  const b = {lineId: 'b', start: 2, end: 4};
  for (const cues of [null, {}, [], [{...a, start: -1}], [a, {...b, end: NaN}], [a, a], [b, a],
    [a, b, {...a, start: 4, end: 6}], [{...a, start: '0'}], [{...a, lineId: ''}]]) {
    assert.equal(chapterTimeline(cues, '/audio/book.mp3'), null);
  }
});

// The line-only player may use a newer standalone take. Continuous playback
// always seeks the published chapter and its own immutable timing map.
export function chapterTimeline(cues, url) {
  const clips = new Map(), timeline = [];
  if (!Array.isArray(cues)) return null;
  let end = 0;
  for (const cue of cues) {
    if (!cue?.lineId || !Number.isFinite(cue.start) || !Number.isFinite(cue.end)
        || cue.start < end || cue.end <= cue.start) return null;
    end = cue.end;
    const previous = clips.get(cue.lineId);
    if (previous) {
      if (timeline.at(-1) !== previous) return null;
      previous.end = end;
    } else {
      const span = {lineId: cue.lineId, start: cue.start, end};
      clips.set(cue.lineId, span);
      timeline.push(span);
    }
  }
  return timeline.length ? {url, clips, timeline} : null;
}

export function playingLine(timeline, time) {
  let lo = 0, hi = timeline.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (timeline[mid].end <= time) lo = mid + 1;
    else hi = mid;
  }
  const line = timeline[lo];
  return line && line.start <= time ? line.lineId : '';
}

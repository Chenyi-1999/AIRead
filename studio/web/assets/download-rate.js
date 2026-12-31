// Once the shared runtime is verified, only the model file is left to fetch.
// Older servers and the three-file Qwen adapter report aggregate bytes only.
export function downloadProgress(state) {
  const weights = state.runtime_ready === true && Number(state.weight_total_bytes) > 0 && !state.ready;
  const total = Number(weights ? state.weight_total_bytes : state.total_bytes ?? state.total) || 0;
  const done = Number(weights ? state.weight_bytes : state.downloaded_bytes ?? state.done) || 0;
  return {done, total, weights, resume: done > 0 && done < total};
}

// A moving estimate, derived from actual changes in byte counts. Verification
// reads, shared runtime installs and resumed files do not count as bandwidth.
export function transferMeter(clock = () => performance.now()) {
  const downloads = new Map();
  return function measure(id, state = {}) {
    const done = Number(state.downloaded_bytes ?? state.done) || 0;
    const total = Number(state.total_bytes ?? state.total) || 0;
    const at = clock();
    if (state.phase !== 'downloading' || state.ready || total && done >= total) {
      downloads.delete(id);
      return null;
    }
    let flow = downloads.get(id);
    const file = state.current_file || '';
    if (!flow || flow.file !== file || flow.done > done || flow.total !== total || at < flow.at || at - flow.at > 22000) {
      flow = {file, total, done, at, changed: at, samples: []};
      downloads.set(id, flow);
    }
    if (done > flow.done) flow.changed = at;
    flow.at = at;
    flow.done = done;
    if (!flow.samples.length || at - flow.samples.at(-1).at >= 400) {
      flow.samples.push({at, done});
      while (flow.samples.length > 2 && at - flow.samples[1].at >= 14000) flow.samples.shift();
    }
    const idle = Math.floor((at - flow.changed) / 1000);
    const elapsed = (at - flow.samples[0].at) / 1000;
    const rate = elapsed < 1 || idle >= 12 ? 0 : Math.max(0, (done - flow.samples[0].done) / elapsed);
    // Wait for several polls before presenting a time estimate. Quantize it
    // enough to avoid promising second-by-second accuracy on a slow network.
    const seconds = rate > 0 && elapsed >= 6 && total > done ? Math.ceil((total - done) / rate) : 0;
    return {rate, seconds, idle};
  };
}

export function rateLabel(snapshot, format) {
  if (!snapshot) return '';
  const {rate, seconds, idle} = snapshot;
  if (idle >= 12) return '等待数据 ' + idle + ' 秒，可暂停后续传';
  if (!rate) return '正在连接下载源';
  const left = seconds <= 0 ? '' : seconds < 60 ? ' · 预计不到 1 分钟'
    : seconds < 3600 ? ' · 约需 ' + Math.ceil(seconds / 60) + ' 分钟'
    : ' · 约需 ' + Math.ceil(seconds / 360) / 10 + ' 小时';
  return format(rate) + '/秒' + left;
}

// The verification bar measures the file being read locally. It must not
// imply network traffic, cloud consent or availability before the checksum.
export function verificationProgress(state = {}, format = String) {
  if (state.ready || !['checking', 'verifying'].includes(state.phase)) return null;
  const total = Number(state.check_total_bytes);
  const checked = Number(state.checked_bytes);
  const local = !!state.local_check;
  if (state.phase === 'verifying' && total > 0 && Number.isFinite(checked)) {
    const done = Math.max(0, Math.min(total, checked));
    const percent = Math.floor(done / total * 100);
    const amount = `${format(done)} / ${format(total)}`;
    const label = state.disk_wait ? '等待磁盘 · 已校验' : local ? '本地校验' : '文件校验';
    return {local, progress: done / total, canPrioritize: false,
      text: `${label} ${percent}% · ${amount}`, action: local ? '校验中' : '暂停安装'};
  }
  const position = Number(state.check_position);
  if (local && position >= 1) {
    const next = position === 1;
    return {local, progress: 0, canPrioritize: !next, text: next ? '下一项本地校验' : '等待本地校验 · 队列第 ' + position + ' 位',
      action: next ? '下一项' : '优先校验'};
  }
  // Older model services expose the phase without byte counters. Preserve
  // the actual phase and use an indeterminate bar until measurements arrive.
  const verifying = state.phase === 'verifying';
  return {local, progress: null, canPrioritize: false, text: verifying ? '正在校验' : '检查本地文件',
    action: local ? (verifying ? '校验中' : '检查中') : '暂停安装'};
}

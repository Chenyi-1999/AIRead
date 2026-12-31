// Drafts are bound to one proposal, kept in the book database, and never
// submitted to the analysis provider. A draft is not a renderable script.
export function draftRows(report, draft) {
  const rows = [];
  for (const row of report.lines) {
    if (row.locked || row.applied) continue;
    const n = row.n, edit = draft.changes.get(n), pick = draft.selected.has(n);
    if (edit || pick !== row.suggested) {
      rows.push({n, pick, ...(edit && {edit}), ...(edit && draft.assignments.get(n) === edit && {assigned: true})});
    }
  }
  return rows;
}

export function restoreDraft(report, draft) {
  const state = report.draft || {token: null, rows: [], skipped: []};
  for (const n of state.skipped) draft.selected.delete(n);
  for (const row of state.rows) {
    if (row.pick) draft.selected.add(row.n);
    else draft.selected.delete(row.n);
    if (row.edit) draft.changes.set(row.n, row.edit);
    if (row.assigned && row.edit) draft.assignments.set(row.n, row.edit);
  }
  return state;
}

export function createDraftSession({report, draft, put, show}) {
  let state = restoreDraft(report, draft);
  let generation = 0, saved = 0, saving, timer, error = '', stopped = false;
  const changed = () => generation > saved;
  const token = () => state.token;
  const render = () => {
    if (!stopped) show({count: state.rows.length, skipped: state.skipped.length, pending: changed(), error});
  };
  function update() {
    generation++;
    clearTimeout(timer);
    if (!error) timer = setTimeout(flush, 550);
    render();
  }

  async function write() {
    // A slider can change again before the previous save completes. Serialize
    // the latest snapshot behind it, using the new token for every request.
    while (changed()) {
      const writing = generation, rows = draftRows(report, draft);
      try {
        const response = await put(report, {reviewChapterId: report.chapterId,
          proposalId: report.meta.id, token: token(), rows});
        if (response.proposalId !== report.meta.id || !response.token) throw new Error('未收到草稿保存回执。');
        state = report.draft = {token: response.token, rows, skipped: []};
        saved = writing;
        error = '';
      } catch (exc) {
        error = exc.message || '草稿未保存，请重试。';
        render();
        return false;
      }
    }
    render();
    return true;
  }

  async function flush() {
    clearTimeout(timer);
    if (!changed()) return true;
    if (!saving) saving = write().finally(() => { saving = null; });
    return saving;
  }

  function stop() {
    stopped = true;
    clearTimeout(timer);
  }

  return {render, changed, update, flush, stop, token, isSaving: () => !!saving};
}

/* A single instance is mounted beside the script. All remote and manuscript
   values are assigned separately via textContent or escaped by the caller. */
export const scenes = {present: '现场', memory: '回忆', reported: '转述', hypothesis: '假设', dream: '梦境', extra: '题外'};
export const scopes = [
  ['current', '当前章节'], ['range', '指定范围'], ['all', '整本书']
];

export function chapterFields(prefix) {
  return `<div class="story-range" id="${prefix}-range" hidden>
    ${['start','end'].map((key, i) => `<div class="story-boundary">
      <label for="${prefix}-range-${key}">${i ? '结束章节' : '起始章节'}</label>
      <input id="${prefix}-find-${key}" placeholder="章号或标题" type="search" autocomplete="off" aria-label="查找${i ? '结束' : '起始'}章节"/>
      <select id="${prefix}-range-${key}"></select>
    </div>`).join('')}
  </div>`;
}

export function chapterIndex(chapters, raw) {
  const text = raw.trim().toLowerCase();
  if (!text) return -1;
  if (/^\d+$/.test(text)) {
    const number = Number(text);
    const exact = chapters.findIndex(row => row.chapterNumber === number);
    return exact < 0 && chapters[number - 1] ? number - 1 : exact;
  }
  return chapters.findIndex(row => row.name.toLowerCase().includes(text));
}

export function selectedScope(mode, first, last) {
  if (mode === 'current') return {};
  if (mode === 'all') return {chapterRange: null};
  if (!first.value || !last.value) throw new Error('请分别选中起始章节和结束章节。');
  if (first.selectedIndex > last.selectedIndex) throw new Error('结束章节不能早于起始章节。');
  return {chapterRange: {startChapterId: first.value, endChapterId: last.value}};
}

export const providers = [
  ['custom', '自定义服务', '', '填写已部署的模型 ID'],
  ['llama', 'llama.cpp · 本机小模型', 'http://127.0.0.1:8080/v1', '填写本地服务的模型别名'],
  ['ollama', 'Ollama · 本机', 'http://127.0.0.1:11434/v1', '填写 ollama list 中的模型名'],
  ['lmstudio', 'LM Studio · 本机', 'http://127.0.0.1:1234/v1', '填写已加载的模型标识'],
  ['deepseek', 'DeepSeek', 'https://api.deepseek.com/v1', '填写服务支持的对话模型 ID']
];

export function mountStoryView(root, icon) {
  root.innerHTML = `
    <header class="story-heading">
      <div><h1 id="story-title">情节制本</h1><p id="story-source"></p></div>
      <div class="story-actions">
        <button class="button" id="story-outline" hidden aria-haspopup="dialog">${icon('book')}全书情节</button>
        <button class="button" id="story-arcs" aria-haspopup="dialog">${icon('users')}人物设定<span id="story-arc-count" hidden></span></button>
        <button class="button" id="story-profile-open" aria-haspopup="dialog">${icon('sliders')}分析服务</button>
        <button class="button" id="story-refresh" aria-label="刷新制本记录" title="刷新制本记录">${icon('refresh')}</button>
      </div>
    </header>
    <div id="story-alert" class="story-alert" role="alert" hidden></div>
    <div class="story-panel story-setup">
      <form id="story-form">
        <fieldset id="story-options">
          <div class="story-form-main">
            <div class="story-methods" role="radiogroup" aria-label="分析方式">
              <label><input type="radio" name="story-method" value="rules" checked/><span>本机初分</span></label>
              <label><input type="radio" name="story-method" value="api"/><span>API 深读</span></label>
            </div>
            <label class="story-inline" for="story-scope">分析范围
              <select id="story-scope">${scopes.map(([key, title]) => `<option value="${key}">${title}</option>`).join('')}</select>
            </label>
            <label class="story-check" title="比较此章最近一次的分析方式、服务、模型和原文"><input type="checkbox" id="story-skip" checked/>跳过相同分析</label>
            <button type="submit" id="story-plan" class="button primary">${icon('story')}<span>开始初分</span></button>
          </div>
          ${chapterFields('story')}
          <div class="story-form-note"><p id="story-method-copy"></p>
            <div class="story-actions" id="story-brief" hidden>
              <button type="button" class="text-button" id="story-brief-open" aria-haspopup="dialog">本书制本说明</button>
              <label class="story-check" id="story-brief-label" hidden><input type="checkbox" id="story-brief-check"/>附带说明</label>
            </div>
            <label class="story-inline" id="story-parts-label" hidden>每段最多
              <select id="story-parts" aria-label="每段最多分析句数">
                <option value="4">4 句</option><option value="8">8 句</option><option value="12">12 句</option>
                <option value="16" selected>16 句</option><option value="24">24 句</option><option value="32">32 句</option>
              </select>
            </label>
          </div>
        </fieldset>
      </form>
      <div class="story-queue" id="story-queue" role="region" aria-label="本书分析进度" hidden>
        <div class="story-queue-info">
          <strong id="story-run-state"></strong><span id="story-run-detail" role="status"></span>
          <details id="story-usage" hidden>
            <summary id="story-usage-title"></summary>
            <p id="story-usage-info"></p>
          </details>
        </div>
        <progress id="story-progress" max="1" value="0" aria-label="本次分析进度"></progress>
        <button class="button small" id="story-pause" hidden>${icon('pause')}暂停</button>
        <div class="story-failure" id="story-run-error" hidden></div>
        <div class="story-retry" id="story-retry" hidden>
          <label class="story-inline">剩余分段<select id="story-retry-size" aria-label="续跑每段最多分析句数"></select></label>
          <label class="story-check" id="story-retry-local-option"><input type="checkbox" id="story-retry-local"/>下一段改用本机初分，逐句待核</label>
        </div>
        <button class="button small" id="story-resume" hidden>${icon('play')}继续分析</button>
        <button class="button small primary" id="story-step-open" hidden>查看试制结果</button>
      </div>
    </div>
    <section class="story-actions story-results-bar" id="story-results-bar" hidden aria-label="本书制本结果">
      <label class="story-select-chapter"><span>查看结果</span><select id="story-chapter" aria-label="查看已分析章节"></select></label>
      <button type="button" id="story-locate" class="text-button">回到当前章</button>
      <label class="story-select-chapter" id="story-versions" hidden><span>分析版本</span>
        <select id="story-version" aria-label="查看此章的分析版本" title="此章最近 30 个分析版本"></select>
      </label>
      <div class="story-actions story-history">
        <button class="button small" id="story-undo" hidden>${icon('undo')}撤销上次采用</button>
        <button class="button small" id="story-batch" hidden aria-haspopup="dialog">${icon('check')}批量采用</button>
        <button class="button small" id="story-export" hidden title="含本章分析依据和未采用建议的 JSON 文件">导出核对记录</button>
        <button class="button small" id="story-package-export" hidden aria-haspopup="dialog">${icon('download')}导出台本包</button>
      </div>
    </section>
    <div class="story-actions story-version-note" id="story-version-note" hidden>
      <span id="story-version-info"></span><button class="text-button" id="story-latest">查看最新版本</button>
    </div>
    <div id="story-wait" class="story-panel story-empty" role="status">正在读取这部作品的分析记录…</div>
    <div class="story-actions" id="story-after" hidden>
      <span id="story-after-summary" role="status"></span>
      <button class="button small" id="story-go-script">查看章节剧本</button>
      <button class="button small primary" id="story-go-roles">检查角色声线</button>
    </div>
    <div id="story-review"></div>`;

  const dialogs = document.createElement('div');
  dialogs.id = 'story-dialogs';
  dialogs.innerHTML = `
    <dialog id="story-profile-dialog" aria-labelledby="story-profile-title" class="modal story-dialog">
      <form id="story-profile-form" autocomplete="off">
        <div class="modal-header"><h2 id="story-profile-title">分析服务</h2>
          <button type="button" class="icon-button" data-story-close aria-label="关闭分析服务">${icon('close')}</button>
        </div>
        <div class="story-dialog-body">
          <section class="story-current">
            <p id="story-connection"></p>
            <button type="button" id="story-change-connection" class="text-button"
              aria-expanded="false" aria-controls="story-profile-edit" hidden>更换连接</button>
          </section>
          <div id="story-profile-edit">
            <label class="field">接口类型
              <select id="story-provider">${providers.map(([id, title]) => `<option value="${id}">${title}</option>`).join('')}</select>
            </label>
            <section id="story-reader-info" aria-label="内置情节模型" hidden>
              <strong>Qwen3 1.7B · CPU</strong>
              <p>用本机处理短段情节和人物语气，每段最多 4 句。无需 API 密钥。分析完成后自动释放内存。</p>
              <p id="story-reader-state" class="story-note" role="status"></p>
              <button id="story-reader-manage" class="button" type="button" aria-haspopup="dialog">管理本地模型</button>
            </section>
            <fieldset id="story-custom-service">
            <label class="field" id="story-endpoint-field">服务地址
              <input id="story-endpoint" autocomplete="off" spellcheck="false" type="url" maxlength="512" placeholder="https://…/v1" required/>
            </label>
            <label class="field" id="story-key-field">API 密钥 · 本机服务可留空
              <input id="story-key" type="password" maxlength="4096" autocomplete="new-password" spellcheck="false" placeholder="不会回显已保存的密钥"/>
            </label>
            <div class="story-model-entry">
              <label class="field" id="story-model-field">分析模型
                <input id="story-model" autocomplete="off" spellcheck="false" maxlength="180" placeholder="填写已部署的模型 ID" required/>
              </label>
              <label class="field" id="story-model-choices" hidden>分析模型
                <select id="story-model-list" aria-describedby="story-model-info" required disabled></select>
              </label>
              <button type="button" id="story-load-models" class="button" aria-describedby="story-model-info">读取模型</button>
            </div>
            <p id="story-model-info" role="status" class="story-note"></p>
            <label class="story-check"><input id="story-json" type="checkbox" checked/>要求服务返回 JSON 对象</label>
            <label class="story-check"><input id="story-compact" type="checkbox" aria-describedby="story-compact-hint"/>本机小模型精简制本</label>
            <p id="story-compact-hint" class="story-note" hidden>每段最多 4 句。本机先识别说话人，模型分析情节、内心和读法。服务需要支持 JSON Schema，建议使用 llama.cpp。</p>
            <p id="story-endpoint-note" class="story-note">支持 Chat Completions。远程地址须使用 HTTPS。新连接不会沿用旧密钥。</p>
            </fieldset>
          </div>
          <section id="story-remember-box" hidden>
            <label class="story-check"><input id="story-remember" type="checkbox"
              aria-describedby="story-remember-note"/>下次启动时使用这个连接</label>
            <p id="story-remember-note" class="story-note"></p>
          </section>
          <p id="story-managed" class="story-note" hidden>由工作室启动环境管理。请配置 AIREAD_STORY_URL、AIREAD_STORY_MODEL 与可选的 AIREAD_STORY_KEY。未配置时可使用本机初分。</p>
          <div class="story-actions story-check-actions">
            <button class="button small" type="button" id="story-check">测试连接</button>
            <span>只发固定测试句，服务可能计费。</span>
          </div>
          <p id="story-check-result" role="status" hidden></p>
        </div>
        <div class="modal-footer">
          <button class="text-button" id="story-profile-clear" type="button">清除连接</button>
          <button class="button" type="button" data-story-close>关闭</button>
          <button class="button primary" id="story-profile-save" type="submit">保存本次设置</button>
        </div>
      </form>
    </dialog>
    <dialog id="story-confirm" aria-labelledby="story-confirm-title" class="modal story-dialog">
      <form method="dialog">
        <div class="modal-header"><h2 id="story-confirm-title">核对分析范围</h2>
          <button id="story-more" class="text-button" type="button" aria-controls="story-confirm-body" hidden>向下查看 ↓</button>
          <button class="icon-button" aria-label="取消发送" value="cancel" formnovalidate>${icon('close')}</button>
        </div>
        <div class="story-dialog-body" id="story-confirm-body" tabindex="0" role="region" aria-label="分析范围与发送说明">
          <p id="story-confirm-note" class="story-note"></p>
          <dl id="story-confirm-details"></dl>
          <section id="story-limit-box" hidden>
            <label for="story-limit">本轮最多调用</label>
            <input id="story-limit" type="number" min="1" step="1" inputmode="numeric" aria-describedby="story-limit-hint"/>
            <span>次</span>
            <p id="story-limit-hint" class="story-note"></p>
          </section>
          <section id="step-preview" hidden>
            <strong>先看一段的效果</strong>
            <p id="step-range"></p>
            <details id="step-disclosure"><summary>查看试制提交的内容</summary>
              <pre id="step-content" tabindex="0" aria-label="本段提交的数据"></pre>
            </details>
          </section>
        </div>
        <div class="modal-footer"><button class="button" value="cancel" autofocus formnovalidate>返回修改</button>
          <button id="story-confirm-step" class="button" value="step" formnovalidate hidden>只试一段</button>
          <button id="story-confirm-start" class="button primary" value="accept">确认并发送</button>
        </div>
      </form>
    </dialog>`;
  document.body.append(dialogs);
  for (const button of dialogs.querySelectorAll('[data-story-close]')) {
    button.addEventListener('click', () => button.closest('dialog').close());
  }
}

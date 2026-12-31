# 情节制本 API

本文描述当前源码中工作室编辑端的接口。访问前先看[工作室 API](API.md)的登录和版本说明。`/api/v1` 的小程序只读凭据不能用于修改小说或配置分析服务。

## 工作室和模型服务

- 编辑端调用同源的 `/api/story/*`，采用 JSON 和 UTF-8。工作室服务端再按选择请求 `/chat/completions`。浏览器无需保存模型密钥或直接跨域请求模型。
- 独立网页服务可用登录会话或编辑访问码。桌面版只在本机回环端口提供服务，需要窗口会话和匹配的 Origin。桌面修改请求带 `X-AIRead-Book`，值为当前打开的作品 ID。不要把临时会话链接、端口或访问码打进客户程序。
- 用 `GET /api/story/status` 取得 `bookId`、`chapterId`、`rev`、`profile`、`job`、`chapters` 和 `undo`。前三项合称“当前定位”，下文要求带定位时，将它们作为 JSON 顶层字段原样传回。自由剧本的 `chapterId` 是 `null`。核对其他章节时，当前定位仍指向编辑器打开的那一章。
- 保存剧本、换书、换章、采用或撤销后重读定位。冲突返回 HTTP 409，先载入新状态并核对差异。不要在失败后替换版本号强行重试。`GET /api/story/status?compact=1` 适合轮询，省略按章列表、上下文和原文。

## 可执行的当前章示例

以下代码用于已登录的工作室页面。先打开并保存一章示例书稿，再在同源环境运行。它新增一份本机初分结果，遇到已有相同结果或进行中的任务时停止。不会请求外部模型、采用建议或生成音频。

```js
(async () => {
  async function call(name, data) {
    const options = {credentials: 'same-origin', cache: 'no-store'};
    if (data) {
      options.method = 'POST';
      options.headers = {'Content-Type': 'application/json', 'X-AIRead-Book': data.bookId};
      options.body = JSON.stringify(data);
    }
    const response = await fetch('/api/story/' + name, options);
    const value = await response.json();
    if (!response.ok) throw new Error(value.error || value.message || String(response.status));
    return value;
  }

  const {bookId, chapterId, rev, active, job} = await call('status');
  if (active || (job && job.status !== 'done')) throw new Error('请先处理已有任务');
  const target = {bookId, chapterId, rev};
  const plan = await call('plan', {...target, method: 'rules'});
  const started = await call('start', {...target, planId: plan.planId});
  for (let i = 0; i < 120; ++i) {
    const result = await call('status?compact=1');
    if (result.bookId !== bookId || result.chapterId !== chapterId || result.job?.id !== started.id) {
      throw new Error('作品、章节或任务已切换');
    }
    if (!result.active) {
      if (result.job.status !== 'done') throw new Error(result.job.error || result.job.status);
      const review = await call('review');
      if (review.bookId !== bookId || review.chapterId !== chapterId || !review.available || review.stale) {
        throw new Error('请重新读取当前章节');
      }
      return {title: review.title, scenes: review.scenes, suggestions: review.lines};
    }
    await new Promise(resolve => setTimeout(resolve, 1000));
  }
  throw new Error('查询超时，后台可能仍在运行。请先查看进度');
})()
```

## 配置分析服务

网页服务启动时可设置 `AIREAD_STORY_URL`、`AIREAD_STORY_MODEL` 和可选的 `AIREAD_STORY_KEY`。`AIREAD_STORY_JSON=0` 时不发送 `response_format`，返回值仍须可解析为 JSON 对象。`AIREAD_STORY_COMPACT=1` 仅用于支持 JSON Schema 的本机模型。使用管理员环境配置时，网页不能更换服务。Windows 源码预览入口有意隔离这些变量，使用界面连接。

以下均为 `POST /api/story/` 下的操作。先核对 `status.profile.editable`。不要将服务密钥写入地址、URL 查询串、书稿、控制台或提交到仓库。

| 路径 | 请求体和结果 |
| --- | --- |
| `profile` | 新连接传 `{endpoint, model, key?, jsonMode?, compact?, remember?}`。内置情节模型传 `{managedReader:true}`。返回公开的 `profileId`、目的服务、模型和状态，不返回密钥 |
| `models` | 新地址用 `{endpoint,key?}`，已有连接用 `{connectionId}`，两种方式不能混用。只读模型列表，不提交正文。服务不支持时可手填模型 |
| `profile` | 沿用地址和密钥只换模型时传 `{reuseConnection:true,connectionId,model,jsonMode?,compact?,remember?}`。只改保存选项时传 `{connectionId,remember}`。每次修改后刷新 `connectionId` |
| `check` | `{profileId}`。用固定内容检查 JSON 输出。该调用也可能计费，不计入某本书的分段请求 |

地址可填服务根地址、带版本前缀的路径或完整的 `/chat/completions`。仅 `localhost`、`127.0.0.1`、`[::1]` 允许 HTTP，其他主机需要 HTTPS。不会跟随重定向。按需使用 `GET /models`，最多接收 512 个模型 ID。传输限制为单请求正文 128 KiB、响应 1 MiB。标准非流式请求默认 150 秒，本机精简模式默认 480 秒。服务仍须在 `choices[0].message.content` 中给出完整 JSON。

Windows 可选记住连接。每次替换已保存的连接都要传最新 `connectionId`，要继续保存时显式带 `remember:true`。本机存储文件为 `story-connection.dat`，使用当前 Windows 用户的 [DPAPI](https://learn.microsoft.com/en-us/windows/win32/api/dpapi/nf-dpapi-cryptprotectdata) 保护。`profileId` 识别地址、模型和输出方式，密钥轮换可保持此标识。`connectionId` 在更改设置后更新，不能跨启动复用。


## 制本、暂停和续跑

下表路径均在 `/api/story/` 下。除 GET 外，先带当前定位。请求中使用实际 ID，不能直接把第 50 章的序号当 ID。通常最先读取 `GET /api/library`。

| 操作 | 关键字段 |
| --- | --- |
| `POST brief` | 只带定位时获取说明、预设和 `summary.token`。保存时加 `token` 和 `brief`。说明可含 `style`、`setting`（300 字）、`relationships`（300 字）和 `acting`（200 字）。默认样式 `natural`，其他可用值取响应 `styles` |
| `POST plan` | `method` 取 `rules` 或 `api`。省略 `chapterRange` 分析当前章，传 `null` 表示整本书，或传 `{startChapterId,endChapterId}` 选择闭区间。`skipExisting` 默认 true。API 方式传 `profileId`。显式传 `briefToken` 才附带说明。此步骤只预览 |
| `POST start` | 传 `planId`。API 另传 `shareText:true` 和原 `profileId`，使用说明时还要原 `briefId`。返回 HTTP 202 和任务 `id`。预览约 10 分钟有效，新预览替换旧预览 |
| `POST pause` | 传 `runId`，值为任务 `id`。返回 HTTP 202，等待 `active=false` 再操作。当前分段可能仍在运行 |
| `POST step-result` | 已暂停或失败的 API 任务传 `runId`、`completedParts`。按需传 `partNumber`（当前未完成章节内从 1 计数）。试制恰好完成整章时省略分段编号。读取不改变进度 |
| `POST replan` | API 续跑先传 `runId`、`profileId`。可调小 `chunkLines`，最低支持 1 或 2 句。只有失败时可请求 `localOnce:true`，让下一段转本机初分。使用响应里的剩余范围和 `retryPlanId` 再确认 |
| `POST resume` | 传 `runId`。API 方式传 `retryPlanId`、`profileId`、`shareText:true` 及适用的 `briefId`，另带本轮选择。调整分段和本机替代只在 `replan` 提交。返回 HTTP 202 |

标准 API 每段默认 16 句，可设 4–32 句。单句最多 2,400 字，每段正文最多 3,000 字。精简模式每段最多 4 句。模型按原句编号给出场景、角色、证据、听者、意图、内心、节奏、读法和语气建议。原句由工作室持有。缺号、重复、格式错误或截断不会作为成功结果继续处理。

- **只试一段**。预览存在 `stepPreview` 时，展示其中的 `content`，在开始或续跑请求中附 `stepOnly:true` 及对应 `requestKey`。下一次必须重新预览并明确传 `stepOnly`。如果决定完整续跑，传 `stepOnly:false` 并去掉 `requestKey`。
- **限制请求**。`requestLimit` 取 0 到本轮预计请求数的整数，0 为不设上限。只试一段时省略或传 0。上次限次后继续，必须重新预览和明确本轮限次。限次的普通请求仍可以含相邻原句。
- **进度**。`job.status` 取 `running / pausing / paused / failed / done`。`completedParts` 和 `completed` 是已保存分段数、整章数。`job.usage` 可含 `attempts / successful / reported / inputTokens / outputTokens / elapsedMs / successfulMs`。只读取服务在最外层报告的有效 token 统计，失败的请求也可能有用量。接口返回的预计请求数和 token 数不能直接作为账单。
- **服务切换**。原请求与服务、模型、素材、角色表和已确认说明关联。续跑不会转向新服务。清除桌面连接用 `POST profile` 加 `{clear:true,connectionId}`。


## 人物设定与逐句演绎

以下路径以 `/api/story/` 开头，均用 POST 并附上当前定位。人物设定按作品保存，与模型配置、本书说明、核对草稿各自有独立版本。先读 `arcs`，取回的 `token` 即本书人物设定版本。新书尚未保存时值为空字符串。保存、移除或撤销后，重新读取有关候选台本。正式剧本的 `rev` 不会因为这些操作增加。

| 操作 | 请求和结果 |
| --- | --- |
| `arcs` | 只传定位，返回 `people,profiles,defaults,chapters,count,token,canUndo`。章节含 `id,name,chapterNumber`，按目录顺序排列。`status.arcSettings` 只给出版本、数量及能否撤销 |
| `arcs` 保存 | 加 `action:"save",confirmed:true,token,profile`。已有人物传 `roleId`。按原文姓名预设时传 `name`，省略 `roleId`。返回新状态与 `savedId`。`pending` 为预设，`inactive` 表示原绑定已失效 |
| `arcs` 移除或撤销 | 移除用 `action:"reset",roleId,token,confirmed:true`，`roleId` 取原记录的 `storedId`。恢复全书上次人物修改用 `action:"undo",token,confirmed:true`，不传角色。与正式台本的 `POST undo` 分开 |
| `arc-trial` | 加 `token,profile,at,emotion,intensity`、人物 `roleId` 或 `name`，可带 `targetId` 或 `target`。`at` 是试算章节 ID。返回 `examples`，最多三个位置，只在本地试算，不写入、不合成 |
| `arc-plan` | 加 `token,profileId`、`roleId` 或 `name`，范围 `chapterRange` 与制本相同。预览含接收服务、`planId`、`samples`、`input` 以及匹配章数。此时尚未向模型发送请求 |
| `arc-suggest` | 用户核对后带 `token,profileId,planId,shareText:true`，10 分钟内使用一次。返回 `candidate:{base,nodes,links}`、`usage` 和 `saved:false`。候选不自动保存。将用户选择的部分合并入当前人物的完整配置，展示给用户确认，再调用 `arcs` 保存 |
| `arc-proof` | 加 `evidence`，返回校验后的原文、章名和句号列表 `numbers`。请保留建议携带的依据。手工改变生效章或对象时移除原依据。原文变化会使旧依据失效 |
| `recast` | 加 `reviewChapterId,proposalId,arcToken,rows`，一次 1–256 句。每行传 `n`，按需附 `role` 或 `listenerId`。只返回调整后的候选字段，保存到核对草稿需再调用 `draft` |

下面演示手动保存一个姓名预设。先核对目标书、角色是否已经存在和原设定。`profile` 是该人物所有字段的完整替换。对已有角色用 `roleId`，对已有听者可用 `targetId`。示例的 ID、版本、章号只作展示。

```json
{
  "bookId": "current-book",
  "chapterId": "ch-1",
  "rev": 7,
  "token": "",
  "action": "save",
  "confirmed": true,
  "name": "李追远",
  "profile": {
    "base": {
      "temperament": "遇事先观察，极少流露情绪。",
      "emotion": "calm",
      "expression": 10,
      "sensitivity": 50,
      "variation": 50,
      "recovery": "fast",
      "direction": "语调平稳，句尾轻收。"
    },
    "nodes": [
      {"chapterId": "ch-101", "label": "愿意表达", "transition": "smooth", "expression": 55, "emotion": "auto", "direction": "语尾略抬，带一点笑意。"}
    ],
    "links": [
      {"chapterId": "ch-51", "target": "苏晚", "label": "彼此信任", "delta": 15, "emotion": "inherit", "direction": "轻声起句。"},
      {"chapterId": "ch-51", "target": "林舟", "label": "还在试探", "delta": -10, "emotion": "inherit", "direction": "尾音放平。"}
    ]
  }
}
```

- `expression` 是情绪外露上限，`sensitivity` 是敏感度，`variation` 是强弱反差，均为 0–100 的整数。`recovery` 取 `fast / normal / slow`。`temperament` 最多 120 字，底色读法最多 80 字。设定和读法都不会改写说话人的声纹或原句。
- 每人最多 100 个节点、160 条单向关系。阶段和关系名必填，最多 32 字，读法最多 64 字。`transition` 取 `smooth` 或 `step`。同一节点或同一对象在一章中只设一次。关系按该对象最近的生效章取值，`delta` 是 −100 至 100 的整数。节点和关系的 `emotion` 另可用 `inherit` 沿用。自由剧本定位 `chapterId:null`，设定内部章节 ID 和试算 `at` 用空字符串，不设节点。
- `GET review` 提供 `arcToken`、`listeners`、`narratorId`。已命中人物设定的句子含 `arc`，其中 `sourceEmotion,sourceIntensity,sourceDirection` 是应用设定前的建议，`stage,expression,listener,relation,delta,limit,held` 解释计算过程。行的 `emotion,intensity,direction` 才是本次候选值。
- `listenerId` 取本书其他人物的 ID，空字符串明确移除听者，省略表示依原文。可在 `draft.rows[].edit` 或 `apply.items[].rows[]` 中使用。修改听者会按原始建议重新计算，不会在已经调整的强度上反复缩放。逐句手动指定的字段优先。
- 在 `batch-preview`、`apply`、`audition-options`、`audition` 请求顶层传读取时的 `arcToken`。跨章采用传本次预览返回的版本。人物设定已变化时重读并确认。未保存过设定的旧书仍兼容原请求。`draftToken` 是另一独立版本，没有草稿时为 `null`。

## 查询、核对和写回

所有 `POST` 均带当前定位。只有采用和撤销会改变正式剧本。生成中的作品可阅读已经完整保存的章节。

| 操作 | 关键字段 |
| --- | --- |
| `GET review` | 默认当前章。可用 `?chapterId=…&proposalId=…`。先检查 `available`、`stale`，再看 `meta.id`、`latestId`、`versions`、`scenes`、`characters`、`lines`、`draft`。`n` 为章内 1 起的原句编号 |
| `POST outline` | `view` 可为 `scenes` 或 `lines`。筛选项有 `q / person / peer / includeReplies / kind / emotion / issues`。指定 `peer` 时必须同时选不同的 `person`。`offset` 从 0 开始，`limit` 取 1–50，默认 24。翻页带前次 `snapshot`。`arcOffset` 用于每组 8 章的情绪概览。结果按每章最新分析汇总 |
| `POST draft` | `reviewChapterId, proposalId, token, rows`。`token` 来自 `review.draft.token`，`rows` 为本版全部暂存改动，例如 `[{n:3,pick:true,edit:{emotion:"calm",intensity:35}}]`。保存返回新 `token`，清空传空数组。冲突时先加载最新草稿 |
| `POST batch-preview` | `items` 是 `{chapterId,proposalId}` 数组，只看最新版本。每次 1–250 章，总量不超过 50,000 句。返回各章待采用及跳过情况，尚未写入 |
| `POST apply` | `items` 中每项带 `chapterId,proposalId`，建议同时带 `latestId,draftToken`。只有用户核对后才提交。省略 `rows` 只采用本版可安全选中的建议，跳过含暂存修改的行。历史版必须传 `latestId` 和明确选择的 `rows`。返回新 `rev`、`undo.id` 和改动统计 |
| `POST undo` | 先重读定位，传 `editionId`，取自最近一次 `undo.id`。仅在当前剧本与可撤销记录相符时执行。失败时不强制写回 |

下面只采用第 3 句并调整情感。将示例标识与版本号换成实际响应值。`keep:true` 可以保留原台本并标为已校对。显式指定 `role` 时用角色 ID。还可修改 `delivery`、`direction`（最多 300 字）、`emotion`、`intensity`（整数 0–100）。采用接口不接受替换正文的字段。

```json
{
  "bookId": "current-book",
  "chapterId": "ch-1",
  "rev": 7,
  "arcToken": "",
  "items": [
    {
      "chapterId": "ch-1",
      "proposalId": "selected-version",
      "latestId": "latest-version",
      "draftToken": null,
      "rows": [{"n": 3, "emotion": "calm", "intensity": 35}]
    }
  ]
}
```

- 情绪可选 `auto / happy / angry / sad / afraid / disgusted / melancholic / surprised / calm`。`auto` 沿用自动推断。原句 `storyLocked:true` 时，制本不能覆盖该句。
- 节奏可选 `auto / plain / watch / action / urgent / turn / release`。场景分类为 `present / memory / reported / hypothesis / dream / extra`。场景的 `first` 和 `last` 包含首尾句。`evidence` 指向原句。`review` 和 `warning` 标记需要人工查看的建议。
- 服务端会重新核对原文、已采用状态和撤销条件。遇到依据不足、人物冲突或台本变化时，建议先对照原文。写入时使用核对结果的版本号和所选句子的编号，避免直接转交模型的原始响应。

## 桌面扩展

| 接口 | 说明 |
| --- | --- |
| `POST /desktop/books/example` | `{bookId}` 指当前作品。第一次创建本机示例书，后续复用该作品。客户端切换前先保存，响应中读取新 `active` |
| `POST /desktop/reader/start` 或 `/desktop/reader/cancel` | 准备或暂停内置情节模型，状态见 `GET /desktop/status` 的 `storyReader`。下载是独立操作 |
| `POST /api/story/audition-options` | 带当前定位及 `reviewChapterId,proposalId,latestId,n,draftToken,arcToken`。先保存核对草稿。返回本书可用声音、模型与 `choiceToken` |
| `POST /api/story/audition` | 原样带以上字段，另加 `choiceToken,voiceId,generationModel`。新任务 HTTP 202，复用已有任务 HTTP 200。用 `GET /api/jobs` 查询。试听不改变角色声线和已发布成片 |
| `POST /desktop/proof` | `{lines,rate?,language?}`。使用本机语音校听，每次最多 16 句、800 字。返回 WAV 和 `X-AIRead-Ends-Ms` 逐句结束位置 |
| `POST /desktop/books/export` | 带当前定位和 `chapterRange`，整本传 `null`。下载可重新导入的 `.airead` 台本包。没有声音和分析服务密钥 |

每部作品的制本记录保存于数据目录的 `story.sqlite3`。复制书库前请停止正在运行的任务并关闭程序，按项目归档规则使用一致性快照。不要单独替换一个数据库文件。

# 声间工作室 API

工作室可通过 `https://188.68.41.4:443` 访问。网页使用登录会话。脚本可在每个请求中发送 `Authorization: Bearer <工作室访问码>`。浏览器和脚本编辑的是同一份书稿。

| 请求 | 用途 |
| --- | --- |
| `GET /api/state` | 读取当前书名、章节、角色、台词、模型、试听和版本号 `rev` |
| `GET /api/library` | 读取已导入小说的目录、章节 ID、当前章节和生成状态 |
| `POST /api/library/open` | 用 `{"chapterId":"ls-0001","rev":当前版本号}` 切换到指定章节；切换前应先保存编辑 |
| `PUT /api/state` | 发送当前版本号与完整的 `title,chapter,model,roles,lines`。保存成功后使用返回的新版本号。遇到 HTTP 409 时重新读取并核对其他编辑 |
| `POST /api/import?name=书名.epub` | 以 `application/octet-stream` 发送 TXT 或 EPUB 文件，返回书名与章节正文；选择章节后再保存。查询参数中的文件名需 URL 编码 |
| `POST /api/jobs` | 发送 `{"rev":当前版本号,"kind":"line","lineId":"n2"}` 生成一句，或发送 `{"rev":当前版本号,"kind":"chapter"}` 生成整段 |
| `GET /api/jobs` | 通过返回的任务 ID 追踪排队、进度及错误。状态为 `done` 时，使用任务的 `url` 播放或下载 MP3 |
| `GET /api/jobs/<id>/cues` | 取得完成章节的逐句时间，用同一份 MP3 跳到某句回听。角色独立样音地址见当前状态的 `roleSamples` |

## 小说分析、情感与台本

当前源码提供[情节制本 API](STORY_API.md)，包含本机规则、Chat Completions 服务、范围预览、试制、分段恢复、逐句核对、试听、采用和撤销。先用 `GET /api/story/status` 获取当前定位。编辑 `PUT /api/state` 时保留角色的 `aliases` 和逐句的 `emotion`、`intensity`、`delivery`、`direction`、`storyLocked`，避免全量保存时丢失已校对的内容。

## Windows 桌面端的模型选择

桌面端的连续配音接口 `POST /desktop/batch/start` 接收 `bookId`、`chapterRange` 和 `generationModel`。起止章节使用当前作品目录中实际的章节 ID，范围包含首尾。示例中的两个 ID 需替换为目录查询结果。

```json
{"bookId":"当前作品ID","chapterRange":{"startChapterId":"ch-20","endChapterId":"ch-30"},"generationModel":"cosyvoice3"}
```

`generationModel` 可选 `script`、`qwen3`、`indextts2`、`indextts25`、`cosyvoice3` 或 `voxcpm1`。`script` 使用角色已采用的模型，其余角色沿用各章节台本模型。指定引擎会覆盖该次生成中所有角色的模型，继续使用各人的参考音。省略范围和模型可继续上次任务，传 `chapterRange: null` 表示整本书。普通范围任务跳过已有成品。桌面端正式逐句和单章任务 `POST /api/jobs` 也支持 `generationModel`。

在 `.airead` v1 包中，可选的 `book.chapters[].model` 字段指定该章的合成模型，例如 `"model": "cosyvoice3"`。支持上述五种引擎 ID。采用了模型的角色优先使用自己的模型。没有设置章节模型的台本继续沿用作品默认模型。

角色候选通过 `POST /desktop/voice-cast/select` 查询，通过 `POST /desktop/voice-cast/start` 生成。`model` 设置批量默认值，可选的 `roleModels` 对象按角色 ID 指定例外。`roleIds` 只传一个 ID 即可单独试配。采用候选时向 `POST /desktop/voice-cast/adopt` 提交本书的 `candidateIds`。

```json
{"bookId":"当前作品ID","roleIds":["narrator","hero"],"model":"cosyvoice3","roleModels":{"hero":"indextts25"},"onlyMissing":false}
```

## 小程序与独立客户端读取接口

在工作室成员输入访问码后，小程序可通过 HTTPS 向 `POST /login` 发送 JSON。浏览器表单登录继续返回会话 Cookie。JSON 登录签发有效期一小时的只读 Bearer 令牌，示例如下。

```javascript
wx.request({
  url: getApp().globalData.apiBaseUrl + '/login',
  method: 'POST',
  header: { 'content-type': 'application/json' },
  data: { code: inputCode },
  success({ statusCode, data }) {
    if (statusCode === 200) {
      getApp().globalData.accessToken = data.accessToken;
    } else {
      wx.showToast({ title: data.error || '登录失败', icon: 'none' });
    }
  }
});
```

响应包含 `accessToken`、`tokenType: "Bearer"`、`expiresIn: 3600` 和 `scope: "library:read"`。令牌可读取 v1 书库、成片逐句时间轴及音频，不能读取编辑状态、保存书稿或提交生成任务。访问码本身拥有编辑权限，适用于工作室成员输入。面向公众的客户端应由自有服务端管理工作室凭据和用户权限。访问码和令牌都不要写入小程序包、URL 或日志。收到 401 后清除内存中的令牌并重新登录。错误访问码和网页登录共享限流，429 时五分钟后重试。

正式小程序需要在微信后台分别配置 HTTPS request 和 downloadFile 域名，公网 IP 不能直接作为合法服务器域名。[微信小程序网络说明](https://developers.weixin.qq.com/miniprogram/dev/framework/ability/network.html)

以下 v1 接口按稳定的章节 ID 读取数据，支持 GET 和 HEAD。读取其他章节会保留工作室当前选中的章节、编辑版本与保存状态，可用于小程序目录、章节阅读和人物对白列表。网页编辑与生成继续使用上表中的带 `rev` 接口。

| 请求 | 参数与结果 |
| --- | --- |
| `GET /api/v1/library/chapters` | `audioStatus=all\|generated\|ungenerated`，默认 `all`。`q` 搜索章节名或精确章号。`offset` 默认 0，`limit` 默认 50、最大 200。返回 `libraryId,title,activeChapterId,counts,chapters,total,offset,limit,hasMore` |
| `GET /api/v1/library/chapters/<chapterId>` | `roleId` 按人物 ID 过滤台词，省略时返回全部。`q` 搜索台词正文。`offset` 默认 0，`limit` 默认 100、最大 500。返回 `libraryId,chapter,rev,model,roles,lines,total,offset,limit,hasMore` |

筛选先于分页，多个筛选条件同时生效。`q` 最长 120 字。页码位置必须是非负整数，`limit` 必须大于零。不存在的章节返回 HTTP 404，未知人物、重复参数、未知参数或无效分页返回 HTTP 400，超出结果范围的 `offset` 返回空列表。错误响应沿用 `{"error":"说明"}`。

目录的 `counts` 包含全书的 `all,generated,ungenerated` 数量，`total` 是当前筛选后的数量。每章的 `number` 是原目录中从 1 开始的序号，`chapterNumber` 是从章节 ID 最后一个 `-数字` 或 `_数字` 段解析的章号，无法解析时为 `null`。纯数字查询优先精确匹配实际章号，全书不存在该章号时再精确匹配目录序号。因此存在前言时，`q=208` 仍命中 `ls-0208`，其目录序号可能为 209。其他查询按章节名包含匹配，筛选和网页目录保持一致。`chapter.audioStatus` 和目录条目的 `audioStatus` 均取下列值。

- `generated` 表示存在已完成的整章任务，且其 MP3 文件真实存在并且非空。后续生成失败或排队仍保留历史成片。`preview.url` 提供该章最近一份可用成片，`preview.jobId` 可用于逐句时间轴接口。
- `ungenerated` 表示尚无可用整章成片。单句生成结果计入逐句试听与生成记录，整章分类仍显示未生成。丢失或空的成片文件也归入此状态。

`status` 继续表示最近一次整章任务的 `queued,running,done,failed` 或 `unrendered`，它与是否存在历史成片是两个独立字段。`preview.stale=true` 表示当前书稿、人物或模型已发生变化，`false` 表示内容指纹相符，`null` 表示历史记录缺少可供核对的指纹或快照。声音仍可回听，客户端应将历史音频标识展示给使用者。未生成时省略 `preview`。原 `GET /api/library` 同样增加 `audioStatus`、`preview.stale` 和 `counts`。

当前状态、打开章节、目录和章节详情统一使用该章最近一份实际可播放成片。最近任务的文件丢失时会回退到更早的可用成片，并返回该成片的 `preview.jobId`。客户端应以此 ID 请求逐句时间轴，保留 `preview.stale` 对历史音频的提示。仅内容指纹相符时将 `preview.rev` 映射为当前编辑版本，历史或无法核对的成片保留原生成版本。旧任务缺少 `contentHash` 时可从完整快照计算指纹，以检测正文、模型及共享角色设置的变更。缺少音频或必要快照的时间轴返回 HTTP 404。

v1 目录在筛选分页后才核对返回页的内容指纹，章节详情仅读取目标章节的剧本。其他章节的正文不会因读取一页对白而被分段、复制或计算内容指纹。

章节详情的 `roles` 返回角色配置及其当前章节 `lineCount`，计数涵盖整章，选择人物时使用稳定的 `id`。每条 `lines` 保留 `id,role,text,direction`，并增加原始剧本中从 1 开始的 `number`。过滤人物后原句序号保持连续剧本中的位置，便于回听和编辑定位。未打开的章节按编辑器相同规则生成台词，歧义引文暂归旁白，`chapter.unassignedQuotes` 记录待人工分配的数量。`rev` 是本次一致读取时的工作室全局版本，可用于判断是否需要刷新。

下例以登录流程取得的运行时凭据请求李追远的对白，人物 ID 从章节详情的 `roles` 中选取。示例中的域名和凭据需在小程序接入时配置。

```javascript
const page = this;  // 在 Page 的事件或生命周期方法中调用
const baseUrl = getApp().globalData.apiBaseUrl;
const credential = getApp().globalData.accessToken;
wx.request({
  url: `${baseUrl}/api/v1/library/chapters/${encodeURIComponent(chapterId)}`,
  method: 'GET',
  header: { Authorization: `Bearer ${credential}` },
  data: { roleId: selectedRoleId, offset: 0, limit: 100 },
  success(response) {
    if (response.statusCode !== 200) {
      wx.showToast({ title: response.data.error || '读取失败', icon: 'none' });
      return;
    }
    page.setData({
      chapter: response.data.chapter,
      roles: response.data.roles,
      dialogue: response.data.lines,
      hasMore: response.data.hasMore
    });
  },
  fail() {
    wx.showToast({ title: '网络连接失败', icon: 'none' });
  }
});
```

音频 URL 为站内相对路径，客户端需要拼接相同的 HTTPS 服务地址，下载和 Range 请求同样需要通过门禁。小程序可以带相同认证头调用 `wx.downloadFile`，确认 HTTP 200 后将返回的 `tempFilePath` 交给音频组件播放。凭据只应通过认证头传输，客户端应在运行时取得凭据，发布包中避免包含工作室访问码。小程序正式接入还需配置其后台认可的 HTTPS 请求及下载域名；当前 IP 工作室地址用于现有网页访问，微信端域名与真机播放需在接入时验证。相关平台接口见[微信请求接口](https://developers.weixin.qq.com/miniprogram/dev/api/network/request/wx.request.html)与[微信下载接口](https://developers.weixin.qq.com/miniprogram/dev/api/network/download/wx.downloadFile.html)。

《捞尸人》已按 EPUB 目录预装，第一章 ID 为 `ls-0001`。`qwen3` 模式的旁白、主角和配角全部使用 Qwen3 Base 1.7B 生成。首次使用的角色根据当前人物设定通过 Qwen3 VoiceDesign 制作参考音，之后复用与人物设定绑定的参考音、试听和 Qwen3 台词缓存。`zipvoice` 模式统一用 ZipVoice 复用角色参考录音。两个模式均可按演绎词调整语速、停顿，并使用同一人的已有表演参考音。选择 `q8` 或 `q4` 时，整句演绎指令直接交给 Breeze。角色默认增益均为 0 dB，每句按约 −18 LUFS 对齐，最终 MP3 的实测值见生成记录。

将角色的 `voice` 用于描述年龄、声区、共鸣与音质，用 `traits` 记录持续的人物性格。每句的 `direction` 单独描述该句的情绪和重音。角色字段 `speed` 使用倍率，`gain` 使用 dB，`pause` 使用毫秒。保存音色或人设后，下一次生成会制作对应的新声线参考。仅调混音可以保留原有声线参考。

Qwen3 CPU 运行时默认位于项目的 `studio/qwen-cpu/build/qwen-tts`，模型为同目录 `models/qwen-talker-1.7b-base-Q4_K_M.gguf` 和 `models/qwen-tokenizer-12hz-Q8_0.gguf`。部署可分别用 `AIREAD_QWEN_BINARY`、`AIREAD_QWEN_MODEL`、`AIREAD_QWEN_CODEC` 覆盖路径。角色安装时，在 `voice-anchors/<角色身份哈希>/qwen3.json` 写入 `{"version":1,"sha256":"当前原始参考WAV的SHA256"}`，与该角色的有效参考录音完全对应时启用 Qwen3。Qwen3 Base 按参考音克隆声线，人物性格和口吻须在制作角色参考音时落实。审核通过的逐句录音沿用 `reviewed-takes` 机制，Qwen3 角色使用 `reviewed_key(..., "qwen3")`。

需要为角色指定参考示例句时，可登记数据目录的 `qwen-cast.json`，结构为 `{"version":1,"roles":{"角色ID":{"name":"精确角色名","sample":"该角色的参考示例句"}}}`。角色 ID 和名字匹配后，`qwen3` 模式会在新人物设定缺少有效参考音时用登记示例调用 VoiceDesign，再用 Base 生成正文。未登记角色使用默认参考句“我听见了。你慢慢说，我在这里听着。”，音色设计同样采用该角色的声线、性格、性别和 seed。VoiceDesign 默认使用 `models/qwen-talker-1.7b-voicedesign-Q4_K_M.gguf`，可由 `AIREAD_QWEN_DESIGN_MODEL` 覆盖。缺少角色设计模型时，首次制作或修改人物声线会明确报错。已有有效参考音的生成仅需 Base 和 codec，Qwen3 可用状态独立于 ZipVoice 安装情况。新参考音对应的试听会原子写入 `voice-anchors/<角色身份哈希>/sample.mp3`，状态接口返回包含该身份哈希的试听地址。已修改但尚未生成的声线没有当前试听。首次安装已有声线时，也应把其试听放到对应身份目录。

正在使用本项目的常驻 Qwen3 服务时，可原子发布数据目录下的 `qwen-resident.json`，结构为 `{"version":1,"pid":服务PID,"port":本机端口,"voices":{"参考WAV的SHA256":{"name":"已注册声线名","text":"精确参考原文"}}}`。渲染器核对进程属于本项目的 `build/tts-server`，向固定的 `127.0.0.1` 请求匹配声线，复用模型队列。该服务存活期间，未注册声线或请求超时会让本句生成失败，等待更新注册或服务退出后再重试。需要重新设计声线时，会提示等待当前章节录制完成后再生成。常驻服务退出后再移除元数据。生成记录中的请求进程 RSS 需要结合常驻模型进程的内存记录查看。

下列 PowerShell 示例提交当前书稿的第一句并等待生成完成。先把工作室访问码设在当前进程的 `AIREAD_ACCESS` 环境变量中。

```powershell
$studioUrl = 'https://188.68.41.4:443'
$auth = @{ Authorization = "Bearer $env:AIREAD_ACCESS" }
$scriptState = Invoke-RestMethod "$studioUrl/api/state" -Headers $auth
$payload = @{ kind = 'line'; lineId = $scriptState.lines[0].id; rev = $scriptState.rev } | ConvertTo-Json
$ticket = Invoke-RestMethod "$studioUrl/api/jobs" -Headers $auth -Method Post -ContentType 'application/json' -Body $payload
do {
    Start-Sleep -Seconds 3
    $records = Invoke-RestMethod "$studioUrl/api/jobs" -Headers $auth
    $job = $records.jobs | Where-Object id -eq $ticket.id
} while ($job.status -in 'queued', 'running')
if ($job.status -eq 'done') {
    Invoke-WebRequest "$studioUrl$($job.url)" -Headers $auth -OutFile "$($job.id).mp3"
} else {
    throw $job.error
}
```

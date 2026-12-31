# 制作入口

脚本位于此技能的 `scripts/`。使用 Python 3.11 或更新版本。下例中 `<工作室>` 是含有 `desktop/script_pack.py` 和 `studio/book_import.py` 的 AIRead 源码目录。选择空闲的新交付目录以便和旧版并存。

## 从已有台本开始

```text
python make_script.py "底本.airead" "新版目录" --studio-root "<工作室>" --title "书名 · 情节版" --review "本书校读.json"
```

`--review` 可省略。已有台本若记录每章的 EPUB 成员路径和 SHA，可加 `--epub "原书.epub"`，核对原始成员指纹与正文，按底本记录扣除纯排版的说话人前缀。工作室导入器验证可朗读文字、角色标记偏移和锚点 WAV。可在其他目录运行离线脚本；仅生成时可省略 `--studio-root`，此时要在交付前单独验收导入。

## 新书只有原文

```text
python prepare_source.py extract "新书.epub" "章稿.jsonl" --studio-root "<工作室>"
python prepare_source.py pack "新书.epub" "底本.airead" --lines "已标注章稿.jsonl" --cast "角色表.json" --studio-root "<工作室>"
```

只做用户指定的选章时，`extract` 和 `pack` 同时加同一组 `--select 2,4-6`。编号是从 1 开始的原书条目顺序，可能包含独立卷首诗。先按目录核对范围，原章 ID 保持不变。选章底本也能用整份 EPUB 验证，报告会列出原书条目总数和实际核对的原章序号。后续 `director.py` 的起止位置按这份底本内部的顺序计算。

TXT 使用相同入口。提取后先查看目录和章节首尾；封面、书前介绍、作者感言如需删节，先取得清楚的版次范围，或保留并标为非剧情。每行 JSON 是一章，保留提取器写入的章名、正文、顺序、来源。在 `lines` 内填入 `id, role, text, direction`。同段内叙述和直接引语可以分成不同的行，但逐句拼回必须覆盖正文。若段首角色排版标签不读，登记 `nonSpoken` 的零起段号、字符起止偏移、原标签文本、绑定角色和 `reason:"speaker_label"`。不确定的配角使用已约定的普通声线，并在校读记录标出疑点。

角色表用 `{"roles":[...],"voices":[...]}`。每个角色提供 `id,name,gender,voice,traits,speed,gain,pause,seed,color`，必要时补 `aliases`。每个已确认的音频填 `{"roleId":"角色ID","wav":"相对角色表的路径.wav","text":"参考录音的准确转录"}`。工作室接收单声道、24 kHz、16 位 PCM WAV。尚无参考音时可交付空 `voices` 并说明。沿用同书已有角色和声线时，`--cast` 也可以直接指向它的 `.airead`。完成底本后运行上一节的命令生成事件与演绎。

长篇可按章分成多份已标注 JSONL。每行保留提取的原章对象，分批使用同一角色表。用多个 `--lines` 参数一次合并，按原书 ID 排序，缺章、重章、原文变化和空行表会拒绝打包。只传单个文件仍检查原顺序。参考音请使用角色表同目录或子目录里的 WAV。

```text
python prepare_source.py pack "新书.epub" "底本.airead" --lines "卷一.jsonl" --lines "卷二.jsonl" --cast "角色表.json" --model indextts25 --studio-root "<工作室>"
```

可选的 `--model` 只填补未指定生成模型的章节。支持 qwen3、indextts2、indextts25、cosyvoice3、voxcpm1。已有章模型优先。作品默认模型保持与工作室 v1 格式一致。用本工具生成的 EPUB 底本也可以在重编时加 `--epub` 对照同版原书的指纹、全书章序和正文。

## 写校读

需要输入上下文、指定听话人、校验人物当时已知的信息或逐句指定模型情绪时，使用[精读与导演校读](directing.md)。锁定行保持原状，若用户明确要修改，须先在工作室解锁并导出新底本。

校读文件是 UTF-8 JSON。顶层 `chapters` 按章 ID 对应 `{"note":"本章校读到的具体情节","entries":[...]}`。每个 entry 的 `line` 是目标原句 ID，`text` 逐字复制该句，`direction` 是给演员的短指令，`note` 说明为何这样读。可补 `evidence` 指向同章的相邻证据句、`delivery` 指定预设。人物有证据充分的变化时再填 `before,after`，缺少前态时记“未判定”。旁白叙述写演绎即可。预设包括 `auto/plain/watch/action/urgent/turn/release`。下面是虚构示例。

```json
{"chapters":{"ch-0002":{"note":"守夜人听见旧门响，先稳住来人再叫人退后。","entries":[{"line":"c2-018","text":"“我听见了。你往后站。”","direction":"前句轻轻应答；停半拍，后句压稳，在‘后’字落住。","delivery":"watch","note":"她已经听见门轴响，指令是保护对方，重音落在去向。","before":"倾听","after":"戒备中护人","evidence":["c2-017","c2-018"]}]}}}
```

遇到原稿认错说话人时，在校读条目填 `original_role`（原声线 ID）、`role`（已确认阵容中正确的声线 ID）、`speaker_name`（原文人物名）和同章 `evidence`。同一人物跨句说完时检查整段边界。几人共用一个配角音色时，可用说话人署名、自称和上下文判断当前一句；跨场追踪要依人物身份。多个校读文件可重复传 `--review`，每句只保留一个定稿。

底本说话人待核时，单改读法会保留待核提示。确认原角色正确须在条目中提供 `speaker_confirmed` 布尔值 true 和原句证据。需要检查没有显式待核说话人的版本可启用 `--require-resolved`。

要拆开被合并的事件、改证据或改剧情摘要，在同章的 `events` 数组中填校读片段，程序会补齐前后其余原句。例如 `{"first":"c2-017","last":"c2-018","title":"门响后她叫同伴退开","summary":"听见旧门的动静，她先答话，再让同伴退后。","phase":"tension","evidence":["c2-017","c2-018"],"participants":["守夜人"]}`。可填 `neutral/tension/combat/urgent/turn/release`。一个事件的第一句与最后一句都计入范围；同一章内的校读片段不能重叠。章内事件 ID 取自首句，可从情绪表回查。

有实际照应的跨章事件，可用 `--links 跨章校读.json` 传入数组。每项填 `title,character,from_chapter,from_line,from_text,to_chapter,to_line,to_text,connection,performance`。前后原句逐字核对；说明联系属于承诺兑现、旧事复现、误会澄清或只在人物表现上形成对照，并给出两次如何读。脚本把原句映射到重编后的事件 ID，生成独立的 `跨章情节对照.csv`。

## 交付与核验

* `全书情节版.airead` 供工作室导入。逐句修改 `direction` 和 `delivery` 即可调演绎。需要沿用声线时，比对 WAV 字节、转录和角色设定。
* `全书事件.csv` 可按章或事件 ID 筛选，范围起止均含本句，表中序号从 1 开始。看证据原句再判断动作与后果，校读栏保留独立判断。
* `人物视角.csv` 仅记录明确标注过的听者、关系、意图、表里差异与已知依据。没有视角校读时只有表头。
* `人物情绪变化.csv` 按人物、章序查阅。前态是前一条有依据的记录，若隔章或隔场面应回看证据；“未判定”表示缺少先前判断。置信是规则提示或人工标注来源，无法用作统计概率。
* `逐章台本与事件数据.zip` 内的 TXT 可脱离工作室排演。两个 JSONL 分别以一行一个事件、一行一条人物记录存放。事件 `start,end` 是从 0 开始的闭区间，`first_line,last_line,evidence` 是原句标识；人物记录以 `event_id` 相联。`待核说话人.csv` 列出底本原标“说话人待复核”而此次尚未校读的句子及上下文。`制作核验.json` 记录规模、输入版次及输出 SHA-256。

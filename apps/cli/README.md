# Deva Python CLI

独立 Python Agent 首版，Python 3.11+，基础运行时无第三方依赖，不需要 Electron、Node 或已运行的 Deva 服务。
沿用桌面版的模型 → 工具 → 结果回灌流程及工具名称，独立保存 CLI 会话。

框架解析、执行流程、数据格式和迁移边界见 [ARCHITECTURE.md](ARCHITECTURE.md)。`glob`/`grep` 需要系统 PATH 中有 ripgrep（`rg`），MCP 扩展使用可选的官方 Python MCP SDK，浏览器扩展使用 Playwright 与 Chromium，系统凭据解密使用可选 cryptography；其余基础功能使用 Python 标准库。

## 直接运行

在仓库根目录执行（模型名称替换成服务商实际提供且支持工具调用的模型）：

```bash
export OPENAI_API_KEY='你的密钥'
export DEVA_MODEL='你的模型名称'
export OPENAI_BASE_URL='https://api.openai.com/v1'
PYTHONPATH=apps/cli python3 -m deva_cli --workspace "$PWD"
```

可选安装入口：`python3 -m pip install ./apps/cli`，安装后使用 `deva` 命令。
本地兼容服务允许不设置密钥；base URL 应包含服务需要的 `/v1` 前缀，不包含 `/chat/completions`。
配置只读命令参数和环境变量，密钥不写入会话文件。

也可显式指定桌面数据目录，或设置 `DEVA_HOME`，读取桌面默认模型及自定义请求头：

```bash
PYTHONPATH=apps/cli python3 -m deva_cli --deva-home /path/to/deva-data '查看项目'
PYTHONPATH=apps/cli python3 -m deva_cli --deva-home /path/to/deva-data --desktop-model providerId:modelId '查看项目'
PYTHONPATH=apps/cli python3 -m deva_cli --deva-home /path/to/deva-data --list-desktop-sessions
PYTHONPATH=apps/cli python3 -m deva_cli --deva-home /path/to/deva-data --workspace /original/workspace --import-desktop-session 会话ID '继续'
```

配置适配目前支持 `config.json` 的 `models.activeModelId`、服务商 `apiHost`、`adapter`、模型 `maxOutput`、模型引用和自定义请求头。显式 `--model` / `DEVA_MODEL` 使用原有独立模式；覆盖地址时也必须显式指定模型，避免把桌面服务商的请求头发到另一个地址。

桌面会话可导入文本、用户图片/PDF、函数调用、Gemini 工具签名、角色和成员名单，按桌面压缩边界提取模型上下文。导入创建独立 CLI 会话并记录来源，展示边车与旧压缩归档仍保留。成员通过主会话继续；工具结果图片和音视频仍受限。恢复时继续传入同一 `--deva-home`。

本分支以 `origin/main` 为基线，仅新增 `apps/cli/`；不修改桌面、Web、部署、CI 或根目录配置。可选集成说明见 [桌面集成边界](integrations/desktop/README.md)。

## 离线写回桌面会话

完成 CLI 续聊后，关闭桌面及其他写入者，显式同步新增消息：

```bash
PYTHONPATH=apps/cli python3 -m deva_cli --workspace /original/workspace \
  --deva-home /path/to/deva-data --desktop-write-offline \
  --sync-desktop-session CLI会话ID
```

这是独立的数据操作，不需要模型或 API 密钥。参数是导入后产生的 **CLI 会话 ID**；仅支持带新同步基线的导入会话，早期版本导入的会话需重新导入。独立 CLI 会话可用下节的 `--exchange-desktop-session` 导出为新桌面会话。

同步只追加导入后新增的文本、用户图片/PDF、普通函数调用及工具结果，保留桌面原消息、未知字段、边车和压缩归档，更新 `_index.json`；新增消息取消归档并清零旧输入 token 统计。原会话的模型等配置不自动改写。写回完成后再启动桌面载入会话。

源文件自导入/上次同步后改变，或已同步的 CLI 历史被修改时，会拒绝覆盖。重复同步没有新增内容时不重复追加。中断后的同步意图保存在 CLI 会话中，再执行同一命令可补齐会话或索引写入；若两端同时变动则报冲突，不自动合并。

含原生推理状态、签名工具、工具图片或音视频等尚无法无损转换的历史会拒绝写回。仅支持离线追加同步，不是桌面与 CLI 同时打开的实时双向同步；CLI 写入者共用数据目录独占锁；原版 main 桌面不接入此锁，写入前必须退出桌面。

## 双向交换与桌面在线模式

关闭桌面时，导出新 CLI 会话，或拉取桌面续聊并追加本地更新：

```bash
PYTHONPATH=apps/cli python3 -m deva_cli --workspace /project \
  --deva-home /path/to/deva-data --desktop-write-offline \
  --exchange-desktop-session CLI会话ID
```

仅当桌面显式接入 `integrations/desktop/cli-bridge.ts` 并启动存储桥时，才能使用在线模式；原版 main 桌面不提供此服务：

```bash
PYTHONPATH=apps/cli python3 -m deva_cli --workspace /project \
  --deva-home /path/to/deva-data --desktop-live --mcp --stream '继续处理项目'
```

在线模式每轮前拉取桌面历史并刷新模型配置、角色指令、密钥和 MCP 配置，每轮结束自动同步会话、成员和子智能体记录。`--resume CLI会话ID` 继续同一记录；可组合 `--import-desktop-session 桌面会话ID`。只同步、不调用模型时用 `--desktop-live --exchange-desktop-session CLI会话ID`。在线与离线写模式互斥。

桌面只监听 127.0.0.1 的随机端口，认证令牌放在权限 0600 的 `.cli-bridge.json`，请求绕过环境 HTTP 代理。会话写入先检查 historyLocked 与版本，再经桌面 chat-store 落盘、更新索引和缓存、发布会话刷新事件；读取不使用陈旧文件缓存。每次写入保存幂等回执，丢失响应或索引失败可重试。此接口只做存储交换，模型推理和工具循环仍在 Python。

新记录保留角色/模型和成员父子关系。已有记录保留未知字段、压缩归档、媒体和展示边车。CLI 原生推理状态通过 `cliState` 保留；桌面修改对应正文后该状态失效。双方同时改历史或成员名单时保留两端并报冲突，不做自动历史合并；删除/按轮回滚与全部媒体格式还不能视为完整双向兼容。

## 桌面角色

```bash
PYTHONPATH=apps/cli python3 -m deva_cli --deva-home /path/to/deva-data --list-personas
PYTHONPATH=apps/cli python3 -m deva_cli --deva-home /path/to/deva-data --persona engineer --workspace /project '分析项目'
PYTHONPATH=apps/cli python3 -m deva_cli --deva-home /path/to/deva-data --workspace /project --resume 会话ID
```

`--persona` 接受角色文件 ID，读取 `personas/<id>.md` 的正文作为附加指令。未指定时，如果桌面有 `general.md`，新会话使用 general；没有则保持无角色模式。与桌面会话按 ID 绑定的行为一致，不使用旧 `personas.enabled` 开关作为会话访问闸门。

每条 CLI 会话固定角色 ID 和来源目录，保存角色模型引用；续聊读取该角色最新指令，保留会话已有模型引用。偏好模型被删除时回落桌面默认模型；显式指定不存在的 `--desktop-model` 则报错。导入会话优先使用原会话模型。恢复时拒绝更换角色或来源目录；角色已删除时当前 CLI 报错，不做桌面的 general 自动回退。

技能遵循当前角色的 `skills.roles` 过滤；记忆包含全局、当前角色及当前项目三层。角色 `workspace` 字段只列出，不自动更改 CLI 工作目录，仍使用 `--workspace` 或当前目录。角色创建/修改、默认角色工作区、头像尚未迁移；成员协作见下文。

桌面 `secrets.json` 可通过原生系统凭据适配器读取，安装 `pip install './apps/cli[credentials]'`。环境密钥优先；未设置时，按所选服务商解密原密文。模型与 MCP secretRef 共用读取器，明文仅在内存中使用，不修改密钥库，也不进入日志或会话。

格式按本仓库 Electron 33.4.11：Linux Secret Service 使用 `secret-tool lookup application <原应用名>`，KWallet 使用 qdbus；macOS 使用 `security` 定位 Safe Storage 项；Windows 使用当前账户 DPAPI 解开 Electron Local State 密钥并进行 AES-GCM 解密。如外部桌面提供非敏感 `credentials-context.json`，CLI 可据此定位应用名、后端及 userData；原版 main 不生成此文件，可用 `--credential-app`，Windows 可用 `--desktop-user-data` 指定原目录。系统钥匙环可能要求本机授权；缺依赖、密钥错误或拒绝授权均报错。Linux/macOS 密文参数及 Windows 密钥封装逻辑已通过夹具测试，真实 Windows/macOS/KWallet/Secret Service 授权仍需平台实测。

## MCP 工具

安装可选依赖并显式开启桌面已启用的 MCP 服务：

```bash
python3 -m pip install './apps/cli[mcp,credentials]'
PYTHONPATH=apps/cli python3 -m deva_cli --deva-home /path/to/deva-data --mcp '使用已配置的工具检查项目'
```

读取桌面 `mcp.json.mcpServers`，遵循 `config.mcp.enabled` 和当前角色的 `config.mcp.roles`。支持 stdio、SSE、Streamable HTTP；stdio 以 CLI workspace 为 cwd，读取配置的 args/env，网络传输读取 url/headers。工具按桌面规则命名为 `server__tool`，支持分页发现、长名称截断和冲突后缀。

MCP 调用每次均需批准，`--yes` 可显式放行；参数先按服务公布的 JSON Schema 校验。连接和调用默认超时 30 秒，超时不自动重试，因为远端副作用可能已经发生。进程退出时关闭连接、HTTP 会话及托管的 stdio 子进程。服务启动失败会终止本次启动，不会静默少加载工具。

当前支持文本、结构化结果及资源文本；图片、音频和二进制资源仅返回带 `unsupportedByCli` 标记的元数据。支持加密 `secretRef`，每轮刷新配置并在变更后重新连接。OAuth、断线自动重连、配置编辑仍未迁移。MCP 服务拥有自身的系统权限，CLI 的工作区路径检查不约束远端工具。

## 子智能体

主会话自动提供 `run_subagent` 和 `send_to_subagent`。支持 General、Explore、Research、Plan 和 fork；继承当前模型和工作区，General/Explore/Research/Plan 从独立上下文开始，fork 继承派发前的主会话上下文。子智能体结论附 ID，父会话恢复后仍可通过 `send_to_subagent` 续聊。

默认后台派发，最多四个子任务同时工作；`foreground:true` 等待结果。`subagent_status` 查看状态，`stop_subagent` 请求取消。主回合结束前收集后台结果，需要时继续模型汇总；CLI 不会退出后把任务遗留为无人管理进程。Explore/Research/Plan 不提供文件写入工具；Shell 和 MCP 仍可能有副作用，因此每次操作沿用主会话批准回调，这不是沙箱。子智能体不能再派发子智能体、加载技能或改写记忆。

子会话保存于 `.deva/cli/sessions/sub-*.json`，绑定父会话并保存系统提示、工具名称范围和历史。不要直接用 `--resume` 续聊子会话，必须从所属父会话发消息。中断不自动重放，重复派发同一调用 ID 会提示已有子会话。交换主会话时同步 `data/subagents/<主会话ID>/` 及索引；可按 ID 导入和继续桌面已有子智能体。结果在父线程安全边界只交付一次；异常退出后将原运行标记为 interrupted，不自动重做。

主会话提供 `create_member`、`member_send`、`member_status`、`member_stop`。成员保留独立目录/历史、职责与最近结果，最多十个；忙碌时追加任务先持久保存，再在下一个完整工具批次边界插入；未能及时送达的任务在本轮结束后续跑。成员可 `read_main` 分页查看主对话、`report_to_main` 请求主 Agent 处理、`reply_task` 在多项已送达任务中先交回一项，结论由父线程在安全边界即时交付，成员继续其余工作。普通成功交差直接输出，report_to_me 或错误交由主 Agent。成员关系和独立会话可与桌面双向交换。

当前后台范围是 CLI 进程生命周期：终端审批由主线程统一处理，取消会拦截后续工具并结束运行中的 Shell；已发出的模型请求等待响应或超时。成员已有终端提问；桌面选目录及计划卡片、@角色自动加入、自动模型与思考等级跟随仍属于后续等价迁移范围。阶段结论使用派发 ID 去重，重启从子会话恢复已保存结果，不重放已送达任务；结果不确定的任务标记 interrupted。

## 模型协议

三种适配器均支持非流式及显式 `--stream` 的流式文本与函数工具调用，可从桌面模型配置读取，也可独立指定：

```bash
PYTHONPATH=apps/cli python3 -m deva_cli --adapter anthropic --model 你的模型 --base-url https://api.anthropic.com '检查项目'
PYTHONPATH=apps/cli python3 -m deva_cli --adapter responses --model 你的模型 --base-url https://api.openai.com/v1 '检查项目'
```

端点规则与桌面一致：OpenAI 追加 `/chat/completions`，Responses 追加 `/responses`，Anthropic 追加 `/v1/messages`（Anthropic 根地址不要重复附加 `/v1`）。`--max-output` 覆盖桌面模型的 `maxOutput`；Anthropic 未设置时默认 8192，其他协议未设置时由服务端决定。

Responses 使用 `store:false`，会话保存原始输出项供后续请求回传，包括推理项；Anthropic 保存返回的思考/签名块并在同协议后续请求中回传。CLI 内部 `_native` 字段不会发送给 Chat Completions。当前不主动开启扩展思考，也未迁移桌面的模型专属思考参数、自动重试。跨模型/跨协议切换时仅迁移通用文本与函数调用历史，原协议的思考状态不保证可用，建议使用新会话。

截断、未完成、未知输出类型和重复工具 ID 会报错，避免执行不完整的工具调用。使用本地 HTTP 夹具验证协议结构与恢复，真实服务商兼容性仍需联调。

```bash
# 单次任务；默认写入和执行命令需确认
PYTHONPATH=apps/cli python3 -m deva_cli '检查当前项目并解释入口'

# 自动化：显式授权文件修改和命令执行
PYTHONPATH=apps/cli python3 -m deva_cli --yes '创建 hello.py 并运行验证'

# 会话列表和恢复（使用同一个 workspace）
PYTHONPATH=apps/cli python3 -m deva_cli --list-sessions
PYTHONPATH=apps/cli python3 -m deva_cli --resume 会话ID

# 管道输入；没有 --yes 时拒绝写入和命令执行
echo '列出目录并说明结构' | PYTHONPATH=apps/cli python3 -m deva_cli
```

交互命令：`/exit` 退出，`/session` 显示会话 ID。Ctrl+C 结束进程，退出码 130。
正文输出至 stdout，会话 ID、授权提示、错误输出至 stderr。

## 终端提问

交互终端中，主 Agent 和项目成员可调用 `ask_user`，支持多个问题、单选、多选、自由输入及可跳过问题。输入编号选择选项，多选编号以逗号分隔；直接输入文字回答，`/text 123` 可将数字作为原文，`/cancel` 取消整组问题。必答题空输入会重新提示，可选题留空会明确回灌“未作答”。EOF 视为取消，Ctrl+C 沿用进程中断行为。

问题和选项输出到 stderr，答案作为工具结果保存于对应会话。成员提问统一由父线程展示并标注成员名，后台线程不读取 stdin；已取消或关闭中的排队问题不再展示。恢复旧成员时按当前终端状态更新提问能力。普通子智能体、管道输入和无人值守定时任务不提供此工具；`--yes` 仅用于已有操作授权，不自动回答问题。

这是桌面正式 `questions` 参数结构的终端实现，暂不支持桌面旧式输入别名、提问卡片边车和远程回答界面；计划审阅仍待迁移。

## 流式输出与上下文预算

```bash
PYTHONPATH=apps/cli python3 -m deva_cli --stream --context-budget 24000 '继续项目任务'
```

`--stream` 适用于三种协议，正文到达即写 stdout，不重复打印最终全文。工具参数按增量组装，必须收到完整结束状态并通过校验才执行。Anthropic 的思考签名和 Responses 的原生推理项继续保存；推理片段不作为正文显示。断流、截断或无效参数报错，不执行尚未验证的工具；已经显示的半截正文不会记作完成的 assistant 响应。子智能体只回传结论，默认不把其正文流输出到终端。

`--context-budget` 是**输入预算的近似 token 数**，按 UTF-8 JSON 字节估算，不是服务商 tokenizer。未提供时不自动压缩。请预留模型输出空间；达到预算时按完整工具批次选择边界，分块总结旧记录，保留当前用户请求与最新完整交换。摘要调用使用同一模型且不提供工具，会额外消耗模型请求。

会话完整 messages 保持不变，摘要和边界保存到单独 context 字段；恢复时核验原历史摘要，防止使用过期压缩结果。离线同步仍追加完整消息，不把 CLI 摘要写入桌面压缩归档。摘要失败、摘要过大或单条记录/工具表已超过预算时明确报错，原始历史保留。暂未迁移精确用量统计、模型窗口自动推断、自动重试与溢出恢复。

## 文件检查点与回滚

CLI 主会话中批准的 `write_file` / `edit_file` 在写入前保存原字节及写入意图，完成后记录新内容摘要。子智能体通过文件工具产生的写入归属父级派发调用。检查点随会话保存，不需要 Git。

```bash
# 不需要模型密钥，先取得 call_id
PYTHONPATH=apps/cli python3 -m deva_cli --workspace /project --resume 会话ID --list-checkpoints
# 恢复该调用及其后文件工具修改；交互确认，自动化可加 --yes
PYTHONPATH=apps/cli python3 -m deva_cli --workspace /project --resume 会话ID --rollback-files 调用ID
```

恢复旧文件字节及权限，删除原先不存在的新文件；保留已创建目录。文件被外部修改时拒绝整次预检，不提供强制覆盖；符号链接、硬链接、路径漂移或备份损坏也拒绝。逐文件保存恢复状态，中途失败后可用同一命令补齐。单个原文件超过 5 MiB 时拒绝带检查点写入；检查点尚未做自动清理，长期使用会增加会话文件大小。

这是**文件回滚**：不删改旧对话，完成后追加状态说明提醒模型重新检查文件。Shell、MCP、记忆写入和其他外部副作用不追踪、不撤销。尚未迁移桌面检查点格式、完整按轮回退、撤销回滚和保留配额。回滚需要会话锁；其冲突检查不能代替所有外部编辑器共同参与的锁协议。

## 附件与桌面媒体

```bash
PYTHONPATH=apps/cli python3 -m deva_cli --attach diagram.png --attach notes.md '结合附件分析'
PYTHONPATH=apps/cli python3 -m deva_cli --adapter responses --attach manual.pdf '解释文档'
```

`--attach` 可重复，读取当前 workspace 内的文件或目录，附带附件时运行单次任务。图片支持 PNG/JPEG/GIF/WebP，单文件上限 5 MiB；PDF 上限 20 MiB，需 Anthropic 或 Responses。Chat Completions 遇到 PDF 明确报错，避免仅传文件名却误以为模型读到了内容。模型本身仍需支持相应媒体输入。

UTF-8 文本不超过 512 KiB 时注入正文；其他文件、超大文本和目录只传位置，由模型按需使用文件工具读取。类型按字节签名识别；越出 workspace 的路径、媒体类型不符或超大图片/PDF 会拒绝。当前没有图片缩放、PDF 解析/OCR、粘贴截图或音视频输入。

桌面会话导入可读取用户图片/PDF 的内联 base64 和 `data/media/<hash>` 引用；按桌面算法验证 blob，缺失、损坏或越界时拒绝导入。CLI 会话内联保存媒体，因此恢复时不依赖原附件路径。离线追加同步保留原桌面 blob 引用，新媒体以桌面可读取的内联块追加，后续桌面保存可自行外置。工具结果中的图片、MCP 多媒体结果及桌面媒体 GC 尚未迁移。

## 离线定时任务执行

```bash
PYTHONPATH=apps/cli python3 -m deva_cli --deva-home /path/to/deva-data --list-tasks
PYTHONPATH=apps/cli python3 -m deva_cli --workspace /project --deva-home /path/to/deva-data \
  --desktop-write-offline --yes --run-due-tasks
```

沿用桌面 `tasks.json` 中已创建且 active、已到期的任务，单次扫描串行执行；可以由外部定时器周期调用该命令，CLI 本身不安装系统服务。必须关闭桌面调度器，显式提供 `--desktop-write-offline --yes`。沿用任务授权中的模型和角色，忽略交互环境的 DEVA_MODEL/OPENAI_BASE_URL 覆盖；所有任务在本次 --workspace 执行，与已有任务会话的工作区冲突时拒绝。

支持 once 和五段 cron、IANA 时区、桌面夏令时行为；错过多次只补跑一次，记录 skipped。任务会话在 CLI 侧持久恢复，并离线追加同步回桌面；无任务会话时创建桌面格式空会话后导入。成功清零错误计数，周期任务连续五次错误暂停，一次性任务无论成败不自动重试；运行记录保留最近 50 条，未知字段保留。

执行前记录持久运行意图。进程崩溃后的下一次扫描把结果不确定的任务标记 error/aborted，需检查后恢复，不自动重跑。CLI 运行器之间通过数据目录锁互斥，运行前须退出原版桌面。启用决策门或主会话交接的任务明确报告 unsupported 并保持原状态，不绕过规则。无人值守任务不提供 memory_write/delete。尚未迁移任务创建编辑、常驻调度进程、桌面通知/交接、动态角色重绑定。

## 浏览器核心操作

在独立 Python 环境中安装可选扩展及 Chromium：

```bash
python3 -m pip install './apps/cli[browser]'
python3 -m playwright install chromium --only-shell
PYTHONPATH=apps/cli python3 -m deva_cli --browser '打开网页并读取页面结构'
```

`--browser` 向模型提供同名 browser 工具，首次调用才启动 headless Chromium。支持 open、snapshot、click/type/select、press、scroll、back/forward/reload、wait、evaluate、screenshot、tabs/switch_tab/close_tab。点击和输入使用最新页面结构中的 e 编号；操作后重新生成结构，旧编号拒绝重用。弹出页自动登记为新标签。截图返回本地 PNG 路径，当前不会自动作为图片回灌给模型。

每个浏览器操作均经过批准，`--yes` 显式放行。网页内容是数据，不构成工具授权；工具不能替代操作系统沙箱。浏览器配置保存在 `.deva/cli/browser/<会话ID>/profile`，同一 CLI 会话恢复后保留其 cookies/localStorage；配置目录有互斥锁。退出关闭浏览器和驱动，自动拒绝网页对话框，不自动接收下载。

这使用独立 Chromium 和 Playwright 自带驱动，不代理桌面 Electron。**桌面登录态、已打开标签、show/handoff/dialog 人工接管 UI 尚未迁移**；不应复用桌面正在使用的浏览器配置目录。当前不提供全页截图、文件上传下载管理、录屏或 iframe 引用编号。定时任务可以显式加 --browser 使用相同核心工具。

## 首版能力与边界

- OpenAI Chat Completions、Anthropic Messages 和 OpenAI Responses，支持多次工具调用，默认非流式，可用 `--stream` 增量输出。
- `read_file`、`list_dir`、`write_file`、`edit_file`、`run_command`、`glob`、`grep`；工具返回文本最多 24,000 字符。grep 使用 ripgrep 正则，语法和非法表达式处理与桌面不完全一致。
- 指定桌面目录时提供 `skill` 和 `memory_read`：发现当前角色可用且已启用的自定义技能，按需加载正文；读取全局/当前角色/当前项目记忆。无角色时不暴露角色限定技能。技能加载后可只读访问其资源目录。尚不支持内置元技能及 `/技能名` 展开。
- 文件工具拒绝越出 workspace 的路径（包括符号链接）。Shell 命令以 workspace 为工作目录，**不是沙箱**；批准后可访问进程拥有权限的资源。命令输出当前在内存中收集，避免运行无限输出的命令。
- 默认逐次确认写入和命令；非交互输入默认拒绝这些操作，`--yes` 显式授权。
- 自动读取 workspace 根目录 `AGENTS.md`；子目录规则需 Agent 按任务读取。
- 会话保存至 workspace 下 `.deva/cli/sessions/`，原子替换保存；回合持有进程锁，另一个 CLI 同时运行会被拒绝。加载后的磁盘数据被修改时拒绝覆盖，需重新恢复会话。
- 中断留下的未完成工具调用在恢复时标记为结果未知，不自动重放；已经发生的文件或命令副作用不会自动撤销。
- `--max-steps` 默认 20，达到上限报错并保存会话；接口错误退出码 1。`--timeout` 默认 120 秒，`--command-timeout` 默认 60 秒。
- POSIX 命令超时或中断会终止进程组；其他平台仅终止直接子进程。

仍未完整覆盖：双端历史改写合并、模型专属思考参数、MCP 多媒体、完整技能管理、角色管理及记忆自动归纳、成员计划与角色邀请、桌面精确 token 预算与溢出恢复、桌面检查点格式与完整按轮回滚、桌面浏览器登录态及人工接管、工具图片与音视频附件、定时任务管理及决策/通知/交接。可通过 `--context-budget` 开启摘要压缩；尚无服务端上下文超限后的自动恢复。

## 记忆写入与并发边界

默认只读桌面数据。关闭桌面及其他非 CLI 写入者后，可以显式启用写入：

```bash
PYTHONPATH=apps/cli python3 -m deva_cli --deva-home /path/to/deva-data \
  --desktop-write-offline --persona engineer '记住：本项目修改后需要运行回归测试'
```

此时向模型提供 `memory_write` 和 `memory_delete`，操作仍需终端批准，或由 `--yes` 显式放行。`--desktop-write-offline` 是用户对其他写入者已停止的声明，不是自动进程检测。CLI 检查数据目录锁，遇到占用拒绝写入；原版 main 桌面不识别此锁，必须手动关闭。

写入沿用桌面 v2 JSON 格式和 ID 前缀，支持 global/role/project、按 ID 更新、同标题去重、时间戳及未知字段保留。标题/正文和条数/索引预算按桌面规则限制；达到上限会报错，自动归纳尚未迁移。旧格式或损坏数据拒绝写入。

CLI 使用操作系统咨询锁和原子替换；锁文件保留，进程退出时系统释放锁，不按锁文件存在与否判断忙碌。POSIX 已有跨进程测试，Windows 分支尚未实机验证；网络文件系统锁语义也未验证。

## 验证

仓库根目录运行，无需模型密钥：

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=apps/cli python3 -m unittest discover -s apps/cli/tests -v
```

测试通过本地 HTTP 模型夹具覆盖真实 CLI 子进程、工具调用回灌、会话恢复、拒绝操作、路径越界、命令超时、步数限制和接口错误。临时夹具位于仓库 `out/agent-tmp/python-cli/`。

启用完整 MCP 集成测试时，使用独立环境安装 `[mcp]`；当前适配并固定 SDK 1.26.0，不与宿主的 MCP 2.x 混用：

```bash
python3 -m venv out/agent-tmp/cli-test/venv
out/agent-tmp/cli-test/venv/bin/python -m pip install './apps/cli[mcp,credentials]'
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=apps/cli out/agent-tmp/cli-test/venv/bin/python -m unittest discover -s apps/cli/tests -v
```

没有兼容 SDK 时，基础测试跳过 MCP 三项传输集成测试；这不代表 MCP 验收通过。完整测试会启动本地模型 HTTP/SSE 夹具和本地 MCP 服务器，不调用真实模型服务或使用用户密钥。

没有安装 `[credentials]` 时跳过凭据加密格式集成测试；这不代表操作系统凭据已验收。完整回归使用 `[mcp,browser,credentials]`，系统钥匙环授权还需要在对应操作系统实测。

浏览器集成验证还需安装 `[browser]` 与 Chromium，并设置 `DEVA_TEST_BROWSER=1`。如需让浏览器下载及临时文件均留在仓库，可设置 `PLAYWRIGHT_BROWSERS_PATH="$PWD/out/agent-tmp/cli-browser/browsers"` 和 `TMPDIR="$PWD/out/agent-tmp/cli-package/tmp"`（先创建目录）；测试时使用同样的环境变量。未显式开启时跳过真实浏览器测试。

## 桌面与 CLI 的数据目录独占锁

CLI 使用 `<DEVA_HOME>/.deva-writer-lock/`。可选的 `integrations/desktop/data-home-lock.ts` 提供相同协议，供外部桌面接入；原版 main 桌面未启用。CLI 使用 `--desktop-write-offline` 时持锁至命令结束，会话写回、记忆写入和任务扫描的内部入口也自行取得锁，嵌套调用可重入。只读 CLI 配置/会话查询不取得写锁，也不保证多个文件的快照一致性。

锁使用原子创建目录取得所有权，owner.json 记录版本、随机 token、PID、主机名和运行时。遇到已存在目录即拒绝，不按文件年龄或 PID 判断而强抢。正常退出核验 token 后移除所有权记录和空锁目录；SIGKILL、断电或初始化途中失败可能留下锁，两端都会保持拒绝状态。

异常恢复：先完全退出桌面（含托盘）及所有使用该数据目录的 CLI，检查 owner.json 中的主机和进程信息，确认没有仍运行的写入者并备份数据。确认后仅删除锁目录中的 owner.json，再删除空的 `.deva-writer-lock` 目录；若其中还有其他文件，先检查其来源，不递归清空。PID 可能复用，不能只据一个 PID 或时间戳判断可删除。恢复锁只恢复访问，不代表被中断的任务已经完成；任务运行意图和会话同步意图仍按原规则恢复。

这是直接文件写入时的轮流写入协议；`--desktop-live` 使用桌面进程代写并刷新缓存，可与桌面同时运行。双方在同一基线上产生新历史仍报冲突，不自动重排工具副作用。保护要求桌面与 CLI 都使用此分支版本；旧版桌面、外部脚本和用户手动修改不会遵守它。跨运行时进程互斥已在 Linux 本地文件系统验证，Windows/macOS 和网络文件系统尚未实机验证。凭据格式与后台协作已有实现，完整平台验证与其余桌面差异仍按上文边界推进。

## Studio Model API 实测

使用 `scripts/studio_api_smoke.py` 单独执行真实模型测试，不随普通 unittest 运行。每种协议最多发起四次模型请求（普通文本、流式文本、工具调用和结果回传），会使用模型额度。仅发送固定探针文本，不读取项目文件，不执行模型返回的任意工具。

通过环境变量设置 `STUDIO_MODEL_BASE_URL`（Studio 地址加 `/api/ekko-studio/models/v1`）、`STUDIO_MODEL_ID`（模型列表返回的完整 provider/model ID）、`STUDIO_MODEL_API_KEY`（在当前终端安全设置，勿写入仓库）。然后运行：

```bash
python3 apps/cli/scripts/studio_api_smoke.py --adapter responses
# 也可指定 openai、anthropic，或 all 验证三种协议
```

脚本复用 CLI Provider、流式解析和工具历史转换；Anthropic 自动去掉 Base URL 最后的 `/v1`，避免重复路径。缺少配置返回退出码 2，任何探针失败返回 1，全部通过返回 0；只输出检查状态及异常类型，不输出密钥或服务器错误正文。模型未按要求调用探针工具时判失败，不把纯文本回复视为工具支持。

Studio MCP 连接器的已登录授权与 Python 直连 Model API Key 是两条认证路径：连接器测试通过不能替代本脚本的直连验证。已有 CLI 连接 Studio 时，Chat Completions/Responses 使用上述完整 Base URL；Anthropic 的 CLI `--base-url` 使用去掉末尾 `/v1` 的路径。

### 0.1.18 上下文行为

交互终端支持 `/context` 查看系统、内置工具、MCP、清单、子智能体和消息的估算占用；
`/context 128000` 调整本进程的输入预算，`/compact` 主动摘要已完成的历史（包括长工具回合）。
摘要不删除会话原文，失败不替换已有摘要。命令行 `--context-budget` 或交互预算优先；
未覆盖时读取桌面模型 `contextWindow`，下一轮刷新桌面配置后生效。
分项为估算，不是服务商实际 token 计费数据；窗口缩放和手机页面呈现仍属桌面/宿主界面。

### 开发目录

源码按 `interfaces`（入口）、`application`（编排）、`core`（核心规则）、
`capabilities`（工具能力）和 `infrastructure`（模型、持久化、桌面、MCP）组织。
新增功能的落位规则、依赖方向和验证步骤见 [框架解析](ARCHITECTURE.md#2-模块与依赖方向)。
命令入口仍为 `deva` / `python -m deva_cli`；内部模块导入使用新的完整路径。

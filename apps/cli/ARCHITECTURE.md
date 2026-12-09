# Python CLI 框架解析

本文描述当前实际实现。目标是在独立 Python 运行时中迁移桌面 Agent 的能力，并逐步兼容配置和数据；当前仍是部分迁移，不能作为桌面版的完整替代。

## 1. 技术选型与运行边界

主程序使用 Python 3.11+ 标准库，入口是 `python -m deva_cli` 或安装后的 `deva`。没有引入 Agent SDK，模型与工具执行不依赖 Node/Electron；在线数据模式通过桌面本地存储接口保持缓存一致。模型通信使用 `urllib`，会话使用 JSON 文件，命令执行使用 `subprocess`。新增 `glob` 和 `grep` 使用系统 `rg` 可执行文件；缺少它时返回工具错误。

这意味着桌面 TypeScript 逻辑不会自动变成 Python 能力。每项功能都需要迁移协议、运行行为、状态存储和测试。名称相同只表示入口对应，不代表参数与副作用完全一致。

## 2. 模块与依赖方向

目录按职责分为五层；“开发步骤”写在下方流程中，不用步骤编号给源码命名。

```text
deva_cli/
├── __main__.py                 # python -m deva_cli
├── interfaces/                 # 参数、终端交互、定时任务 CLI 适配
├── application/                # 回合配置、后台任务、子智能体与成员编排
├── core/                       # Agent 循环、上下文、附件消息、时间规则
├── capabilities/               # 工具执行、浏览器、检索、记忆写入、问答协议
└── infrastructure/
    ├── models/                 # 模型 HTTP、协议映射、SSE
    ├── persistence/            # 会话、原子写入、锁、文件检查点
    ├── desktop/                # 桌面配置、身份、技能、凭据、双向交换
    └── mcp_client.py           # MCP 连接与工具发现
```

静态依赖规则：`interfaces → application → capabilities → infrastructure → core`，允许跳过中间层。
核心通过传入的 provider、tools、session 对象工作，不导入具体 HTTP、存储或终端模块。
运行时工具对象可以持有应用层注入的子智能体服务；这不是反向模块导入。
同层允许协作；桌面交换适配器保留已有的延迟导入来处理互相协作的读写流程。
`tests/test_architecture.py` 检查所有导入（包括函数内导入），防止低层再次导入入口或编排层。

定时任务的 `application/tasks.py` 只接收 runner；复用 CLI 参数的桥接代码位于
`interfaces/task_runner.py`。问答校验在 `capabilities/interaction.py`，终端输入在
`interfaces/terminal.py`，工具层通过回调请求用户回答。

后续开发流程：
1. 明确输入、输出、副作用和验收场景，先确定所属层。
2. 纯规则放 core；外部协议或文件格式放 infrastructure；工具行为放 capabilities。
3. application 组合用例；interfaces 增加参数、终端命令并注入依赖。
4. 添加对应行为测试，运行分层检查和全量回归。
5. 涉及入口或打包时验证 wheel 安装后的 `deva` 与 `python -m deva_cli`，同步本文。

包内引用统一使用绝对路径。命令、参数和磁盘数据格式保持不变；旧的平铺 Python 模块路径
属于内部接口，测试、脚本和入口声明均已更新到新路径，不保留平铺转发模块。

| 文件 | 责任 | 对应桌面模块 |
| --- | --- | --- |
| `interfaces/cli.py` | 配置优先级、单次与交互入口、操作批准、退出码 | 外壳、配置、部分 IPC 调用方 |
| `core/agent.py` | 系统提示、循环、工具结果回灌、逐步保存 | `agent-loop.ts`、部分 `chat-turns.ts` |
| `infrastructure/models/provider.py` | HTTP、鉴权、超时、统一响应校验 | providers 入口与请求层 |
| `infrastructure/models/streaming.py` | SSE 分帧、增量正文、三协议完整响应组装 | provider SSE 与事件转换 |
| `core/context.py` | 近似输入预算、分块摘要、完整历史上的活动视图 | `model-view.ts`、上下文压缩的部分职责 |
| `infrastructure/models/protocols.py` | Chat Completions、Messages、Responses 请求与响应转换 | 三个桌面 provider 适配器 |
| `capabilities/tools.py` | 工具 schema、参数检查、授权和分派 | `tool-catalog.ts`、`tools.ts` |
| `capabilities/search.py` | 工作区搜索、排除目录、执行超时 | 桌面 glob/grep 实现的部分行为 |
| `infrastructure/persistence/session.py` | CLI 历史、原子保存、中断修复 | `chat-store.ts` 的部分职责，格式不同 |
| `infrastructure/desktop/desktop.py` | 模型配置、会话列表、受限导入、压缩视图 | `model-resolve.ts`、`model-view.ts` |
| `infrastructure/desktop/extensions.py` | 按角色筛选自定义技能、全局/角色/项目记忆只读访问 | `skills.ts`、`frontmatter.ts`、`memory.ts` 的部分行为 |
| `infrastructure/desktop/personas.py` | 角色列表、会话身份绑定、角色模型选择 | `personas.ts`、`model-resolve.ts` 的部分行为 |
| `capabilities/browser.py` | 可选 Chromium 生命周期、元素引用、交互、标签和截图 | `browser/` 核心操作子集；配置独立 |
| `core/schedule.py` / `application/tasks.py` | cron/时区、离线到期任务执行、运行日志和任务会话回写 | `schedule.ts`、`scheduler.ts`、`tasks.ts` 的执行子集 |
| `core/attachments.py` | 工作区附件、桌面媒体引用校验和三协议内容映射 | `attachments.ts`、`media-store.ts` 的用户附件子集 |
| `infrastructure/persistence/checkpoints.py` | 文件写入前日志、冲突检查、可重试的文件回滚 | `checkpoints.ts` 的文件恢复子集 |
| `infrastructure/persistence/storage.py` | 原子 JSON 写入、CLI 写入者间咨询锁 | CLI 细粒度存储锁；跨端使用 data-home-lock |
| `capabilities/memory_write.py` | 桌面 v2 记忆写入、更新、删除及配额校验 | `memory.ts`，不含自动归纳 |
| `application/subagents.py` | 内置子智能体类型、独立/fork 历史、工具收窄和持久续聊 | `subagents.ts`、`subagent-run.ts` 的前台/后台执行 |
| `infrastructure/mcp_client.py` | 桌面 MCP 配置过滤、SDK 连接、工具发现和调用 | `mcp-config.ts`、`mcp.ts` 的传输子集 |
| `infrastructure/desktop/credentials.py` | safeStorage 解密、操作系统凭据定位，模型/MCP 共用 | `secrets.ts`、Electron OSCrypt |
| `infrastructure/desktop/desktop_live.py` / `infrastructure/desktop/desktop_exchange.py` | 在线/离线双向交换、版本冲突、可恢复导出 | `cli-bridge.ts`、`chat-store.ts` |
| `application/jobs.py` / `application/members.py` | 并发子任务、主线程审批、成员持久状态 | `subagent-run.ts`、`chat-members.ts` |
| `infrastructure/desktop/collaboration_store.py` / `infrastructure/desktop/subagent_exchange.py` | 成员关系、桌面子智能体记录与索引双向交换 | `members.ts`、`subagent-store.ts` |
| `application/runtime.py` | 每轮配置、角色、凭据、MCP 刷新和同步 | 桌面状态读取入口 |
| `infrastructure/desktop/desktop_sync.py` | 导入来源增量写回、索引更新、冲突检查与中断恢复 | `chat-store.ts` 格式的离线适配 |

## 3. 一次任务如何执行

1. `interfaces.cli.main()` 解析参数，确定工作区、CLI 会话、模型协议与地址，创建 `Provider` 和 `Tools`。
2. 有 `--deva-home` 时建立桌面只读适配和扩展读取器；有导入参数时把支持的桌面模型上下文转换为新 CLI 历史。
3. `run_turn()` 追加用户消息，构建系统提示，读取工作区根 `AGENTS.md`。扩展启用时加入技能摘要与记忆索引。
4. 保存会话，然后向模型发送系统消息、历史和当前工具 schema。
5. 收到响应后先验证，再保存 assistant 消息。只有完整且通过验证的工具调用才进入执行阶段。
6. 有文本则输出到 stdout；有工具则按顺序验证参数、确认必要操作、执行，并逐个保存 tool 结果。
7. 将结果加入历史继续请求；模型不再调用工具时结束。达到 `max_steps` 时抛出错误并保存状态。
8. 退出循环的 `finally` 修复悬空工具调用并保存。修复记录“结果未知”，不自动重放已经可能产生副作用的命令。

主循环工具调用顺序分派；子智能体默认提交到四线程工作池并立即返回 ID，可并行工作。父线程只在完整工具批次之间插入通知；主回合收尾收集任务结果、按需继续汇总。子任务无权从线程直接修改父历史或读取终端输入。

## 4. 内部消息与三种协议

CLI 的通用消息结构接近 Chat Completions：`role`、`content`、`tool_calls`、`tool_call_id`。这与桌面 `Message[]` 的内容块结构不同，桌面工具结果放在 `user.content[]` 中。

- **Chat Completions**：通用结构直接映射到 `messages`，去除 CLI 私有 `_native` 字段。
- **Anthropic Messages**：系统提示放顶层 `system`；工具调用变为 `tool_use`，结果变为 `user` 消息内的 `tool_result`；相邻同角色消息合并。
- **Responses**：系统提示放 `instructions`；历史映射到 `input`；函数结果为 `function_call_output`，通过 `call_id` 关联。

Anthropic 返回的内容块和 Responses 返回的 output 项分别存入 assistant 消息的 `_native`。同协议后续请求优先回传它们，保留思考签名或推理状态。切换协议时只能使用通用文本与工具历史，不保证原思考状态可迁移。

三种协议均可显式开启流式；输入近似预算可触发旧上下文摘要。没有迁移模型专属思考参数、自动重连、服务端上下文溢出恢复、缓存用量统计或服务商特殊请求行为。检测到截断、未完成响应或重复工具 ID 时终止本轮，不执行其中的工具。

## 5. 配置解析与密钥

桌面数据目录必须显式提供 `--deva-home` 或 `DEVA_HOME`，当前不会自动搜索用户目录。

- 显式 `--model` 或 `DEVA_MODEL` 使用独立模型模式。
- 否则从桌面配置解析 `--desktop-model`、导入来源模型引用或 `models.activeModelId`。
- 服务商读取 `adapter`、`apiHost` 和自定义请求头；模型读取 `maxOutput`。HTTP 鉴权头和网络栈保留头不能通过自定义头覆盖。
- `--max-output` 覆盖模型输出上限；Anthropic 缺省为 8192。
- OpenAI/Responses 使用 `OPENAI_API_KEY`，Anthropic 使用 `ANTHROPIC_API_KEY`。

`infrastructure/desktop/credentials.py` 按仓库锁定的 Electron 33.4.11 / Chromium 130 实现 safeStorage 解密。Linux v11 从 Secret Service/KWallet 取应用密码，PBKDF2-HMAC-SHA1(saltysalt,1) 派生 AES-128-CBC 密钥；macOS Keychain 对应迭代 1003；Windows v10 用当前用户 DPAPI 解开 Local State 中的 AES-256-GCM 主密钥。仅解密兼容既有 Linux v10，不创建弱加密凭据。使用可选 cryptography，失败不降级为明文。桌面 ready 后、Linux 改 appName 前记录非敏感定位信息；旧数据可显式指定原 appName/userData。密钥不进入持久 Session 或日志。系统原生授权仍需跨平台实测。

## 6. 数据保存与兼容边界

CLI 会话位于工作区 `.deva/cli/sessions/<id>.json`，包含：

```json
{
  "version": 1,
  "workspace": "/absolute/workspace",
  "messages": [],
  "desktop_origin": null,
  "persona": null
}
```

导入时 `desktop_origin` 记录来源目录、桌面会话 ID 和模型引用。保存采用目标同目录的临时文件、flush/fsync、原子替换。`run_turn` 在追加用户消息或调用模型前取得会话锁，持有至回合结束；其他 CLI 写入者立即收到忙碌错误。加载时保留磁盘字节快照，每次保存前比较，旧实例不会覆盖新状态。

锁由 POSIX `flock` 或 Windows `msvcrt.locking` 实现，锁文件不删除，内核在句柄关闭或进程退出时释放锁。磁盘快照检查能发现多数外部改动，但不参与锁的其他写入者仍存在检查与替换间的竞争窗口；跨端缓存互斥另由数据目录独占锁保护，见第 17 节。

桌面会话位于 `<DEVA_HOME>/data/chats/`，有 `_index.json`、压缩历史 JSONL、媒体引用及各种展示/业务边车。导入读取支持的活动模型上下文并转换成新 CLI 会话，平时续聊只写 CLI 格式；原边车与归档留在原文件中。

显式 `--sync-desktop-session` 可在 `--desktop-write-offline` 条件下追加写回导入来源。`desktop_origin` 记录源文件 SHA-256、已同步 CLI 消息数及前缀摘要。同步依次取得 CLI 会话、桌面索引和源会话锁，比较基线后转换新增消息；旧消息和边车保持原样，`compacted` 及归档文件不重写。更新源会话后刷新索引中的对应条目，保留其他条目及未知元数据。

写源文件前先原子保存 `sync_pending`，其中包含预期写入目标、前后摘要及消息数。中断后若源文件仍为原始摘要则重做目标写入；若已是目标摘要则只补索引。最后更新同步基线并删除 pending。第三种摘要视为冲突，拒绝自动覆盖。该流程可重试，但三个文件不是一个原子事务，必须在桌面退出时执行；桌面内存缓存不接受实时外部刷新。

同步转换 `assistant.tool_calls` 为桌面 `tool_use`，独立 tool 消息变成 user 中的 `tool_result`。检查重复调用 ID、孤立结果及未完成调用。Gemini thought_signature 对应桌面 signature；其他原生推理数据作为 assistant.cliState 边车保存，附对应正文快照以防桌面改写后重用旧状态。支持新会话导出和反向拉取；删除/改写旧轮、双端编辑合并尚未完成。

可导入角色绑定、成员名单及工具签名，成员会话由父会话按原 sessionId 按需导入。工具结果图片、音视频仍受限。双向同步保留已有字段与归档；成员关系写回桌面 members/parentId，CLI 的本地成员索引不进入桌面名单。

角色绑定保存在 `persona: {id, home, model}` 中。新会话显式选择 `--persona`，或在桌面存在 general 时采用它。恢复读取原角色最新正文，但保留模型引用；来源目录或角色更换被拒绝，已删除角色报错。角色正文经固定前言作为用户附加指令注入，不改变文件/工具权限。`personas.enabled` 是桌面遗留启用态，按 ID 绑定会话不将其作为授权闸门。

角色模型优先级为显式模型参数、显式桌面模型引用、导入会话模型、已保存角色模型引用、桌面默认模型；不存在的隐式偏好模型回落默认。角色工作区、创建/删除、头像、已删除角色自动回退尚未迁移，CLI 工作区仍由参数或 cwd 决定。

## 7. 技能和记忆如何接入

技能读取 `<DEVA_HOME>/skills/<id>/SKILL.md`，遵循 `config.skills.enabled`。`skills.roles[id]` 没有数组时对所有角色开放；有数组时仅当前绑定角色位于其中才可用。无角色的 CLI 不暴露角色限定技能。桌面内置创建类元技能暂不提供。

常驻上下文只包含 ID、名称、描述。模型调用 `skill` 时按名称或 ID 加载正文，并获知资源目录。加载成功后，`read_file` 和 `list_dir` 可读取该技能目录；写文件的边界仍是工作区。符号链接解析后仍必须落在允许的读取根内。新进程恢复时应再次加载技能以建立资源读取范围。

frontmatter 解析复用桌面的有限语法：标量、内联数组、缩进列表和单层映射。不是完整 YAML 解析器。`allowed-tools` 当前随技能返回作为提示，不改变权限；`/技能名` 自动展开尚未实现。

记忆读取 `memory.json` 和 `projects/<key>/memory.json`。项目 key 与桌面相同：工作区 realpath、去末尾分隔符、Windows/macOS 转小写，SHA-1 前 24 位。`memory_read` 不带 IDs 返回索引，feedback 条目附正文；带 IDs 返回所选完整条目。

有角色时额外读取 `personas/memory/<id>.json`，不读取其他角色记忆。旧版 content-only 格式需要先由桌面迁移，CLI 不静默转换。技能筛选与记忆范围是模型工具的可见性规则，不是 Shell 或操作系统的权限隔离。

`--desktop-write-offline` 或 `--desktop-live` 向模型提供 `memory_write` / `memory_delete`。它不是自动进程检测。工具先请求批准，然后加锁、读取最新原文件、检查 scope 与 ID、更新条目、复核磁盘快照、原子替换。保留未知字段，并按桌面 v2 写入 version、root/personaId、entries。UTF-16 长度限制、同标题去重、条数和索引预算按桌面实现；超限仅报错，尚未迁移模型自动归纳。重复删除为幂等操作。写入后的完整结果回灌模型，下一回合重新读取记忆索引。

## 8. 工具权限和搜索差异

- 文件路径解析后检查工作区范围；技能资源仅增加只读范围。
- 写入、编辑和命令执行需要批准；`--yes` 显式放行，非交互输入未授权时拒绝。
- Shell 只设置 cwd，**不是操作系统沙箱**。权限仍取决于启动 CLI 的账户。
- `glob`、`grep` 用参数数组调用 `rg`，不拼接 shell；不跟随遍历中的符号链接，显式搜索根需要通过范围检查。
- 搜索排除 `.git`、`node_modules`、`dist`、`.deva`，并采用 ripgrep 的忽略文件规则。glob 支持花括号分支并按修改时间倒序。
- grep 采用 ripgrep 正则语法，与桌面 JavaScript 正则不完全一致；非法正则返回错误，不做桌面的字面量回退。
- 搜索有 30 秒超时；grep 单文件上限 2 MB、每文件最多 200 条匹配。输出经工具层截断。命令和搜索当前先在内存收集输出，超大量结果仍需改进。

## 9. 验证方法与后续迁移

`tests/test_cli.py` 覆盖基础执行与恢复；`test_desktop.py` 覆盖配置与受限导入；`test_protocols.py` 通过本地 HTTP 夹具检查协议回灌与原生状态；`test_extensions.py` 覆盖技能权限、记忆范围、检索和扩展工具闭环。测试只在仓库 `out/agent-tmp/python-cli/` 生成临时夹具，不访问真实用户数据。

`test_personas.py` 额外覆盖角色绑定与恢复、模型引用快照、角色限定技能/记忆、单角色导入与成员拒绝，以及路径边界。

`test_storage.py` 通过实际 Python 子进程验证锁互斥和释放，检查旧会话覆盖拒绝、外部改动检测、记忆格式和未知字段保留、拒绝操作与容量边界。

`test_desktop_sync.py` 验证追加往返、压缩归档与元数据保留、重复执行、源冲突及两个写入故障点恢复，并通过 Node 加载真实桌面 `chat-store.ts`（只替换 Electron 环境）读取 Python 写回产物。该项需要开发环境有支持 TypeScript type stripping 的 Node；不增加 CLI 的运行时 Node 依赖。

这些测试验证当前实现，不代表桌面等价验收。真实服务商、跨操作系统凭据、Windows/网络文件系统锁仍需要专项验证；双向打开使用真实 Node 桌面存储模块与 Python 进程验证，尚未进行完整 Electron GUI 操作验收。

剩余迁移包括：双端历史改写合并、系统凭据原生平台验证、记忆自动归纳与角色管理、MCP OAuth/重连、多媒体工具结果、成员计划与角色邀请、精确上下文用量及溢出恢复、桌面检查点互通与按轮回退、桌面浏览器登录态与人工接管，以及定时任务管理/决策/通知。每项验收同时检查行为、数据保留和失败路径；整体目标在所有必要项验证前保持未完成。

## 10. MCP 生命周期

基础 CLI 不导入第三方库；仅在传入 `--mcp` 且存在可用服务器时加载可选 `mcp` 依赖。连接由专用线程中的单个 asyncio 主任务持有，AsyncExitStack 以逆序释放客户端会话和传输；同步 Agent 通过队列和 Future 请求调用。SDK 的异步上下文进入/退出保持在同一任务，避免跨任务取消域破坏清理。

启动顺序是配置启用/角色筛选、通过 Credentials 解密 secretRef、初始化连接、分页发现工具、加入工具表。MCP 与内置工具统一经过 Tools 分派，调用前校验 JSON Schema 并走主会话批准回调。结果保留 MCP 的 isError、文本和 structuredContent，二进制内容明确标记尚不支持。连接/调用超时不会自动重放。仅支持当前进程生命周期，不提供桌面后台重连和 OAuth 管理。

`test_mcp.py` 使用官方 SDK 启动真实本地 stdio、SSE、Streamable HTTP 服务器，验证发现、结果、参数、拒绝、超时、错误和清理。基础无扩展环境会跳过传输测试；完整验证需安装 `[mcp]`。Python 3.14 下当前 SDK 的测试服务会发出 Pydantic 前向引用警告，不影响已验证的协议行为。

## 11. 子智能体隔离与恢复

`Subagents` 持有父会话、Provider 和 Tools。派发建立独立 CLI Session，ID 从父会话 ID 和调用 ID 派生，同一调用重复提交不会隐式重跑。子会话的 subagent 字段保存父 ID、类型、定格的系统提示与工具名称范围；send_to_subagent 校验所属父会话，在同一锁机制下继续历史。

非 fork 仅携带任务描述与工作区规则；fork 复制父历史并去掉正在派发的 assistant 工具批次及其结果，防止把未闭合调用送给模型。工具表收窄后，执行入口再次检查可用名称，模型猜到隐藏工具名也无法绕过。每次实际写入、命令和 MCP 操作仍使用父会话批准回调。子会话禁止递归派发、技能加载与记忆写入。

子会话逐步保存完整过程，父会话只收到最后结论和子 ID；失败返回明确的未完成结果，Ctrl+C 则穿透结束进程，两层历史分别修复未完成调用。默认后台并行，显式 foreground=true 前台执行。桌面 data/subagents 可双向交换，独立历史、工具定义、system 和 toolIds 保留。`test_subagents.py` 覆盖父子闭环、上下文隔离、fork、工具收窄、批准继承、恢复、越权续聊、重复调用和失败保存。

## 12. 流式与上下文视图

Provider.complete 接受可选增量回调，发送 stream:true。infrastructure/models/streaming.py 按 SSE 空行划分事件，忽略注释并支持多行 data；Chat Completions 按工具 index 合并参数，Anthropic 按 content block index 保留思考签名和工具输入，Responses 以 response.completed 中的最终 output 为准。正文立即交给 TerminalOutput，完整消息继续走统一校验和保存流程，然后才执行工具。异常断流不提交不完整 assistant 消息，也不自动重试副作用。

core/context.py 在每个模型步骤前估算系统提示、活动历史及工具表占用；显式预算超限时按完整工具批次选择边界。分块摘要把历史编码成数据交给同一 Provider，无工具、非流式请求。新的 context 记录保存 through、summary、prefix_digest；messages 完整保留，下一次模型调用使用摘要和边界后历史。若当前用户请求被折叠，仍以原文附上。摘要未通过大小和结果检查不会替换旧视图；活动工具表或单条记录超限会报错。

这不是精确 token 计数器，也没有实现服务商上下文超限重试。摘要是一种有损模型视图，但完整记录与桌面追加同步基线不受改写。fork 继承父会话活动视图。test_streaming.py 用真实 HTTP/SSE 夹具验证提前输出、碎片参数、签名、原生状态、断流和不重复打印；test_context.py 验证分块预算、工具批次边界、恢复、历史保留、摘要失败和过期检测。

## 13. 文件修改日志与回滚

CLI 创建 Tools 时绑定主 Session。write_file/edit_file 已批准且内容变化时，infrastructure/persistence/checkpoints.py 保存 before 的 base64、before_hash、after_hash、mode、call_id 和 pending 状态，再原子替换文件，最后保存 written。前台子智能体的调用使用父级派发 ID 归属。后台子智能体写自己的检查点，结束后由父线程按时间顺序合并父工作区内的文件记录，并保留子会话原始日志。文件工具不允许改写 CLI 自身的数据目录。

回滚先持有会话锁，按指定调用及后续记录聚合同一路径：最早 before 是目标，最后 after_hash 是当前状态基线。预检所有文件并请求用户批准，再复检磁盘，持久保存 rollback_pending 意图，逐个恢复并标记 restored。进程中断后允许磁盘匹配日志中目标状态以完成恢复；第三种状态报冲突。此设计可重试，不是多个文件之间的原子事务，也不能阻止不参与锁的外部编辑器在检查后改动。

只支持文件工具修改，不覆盖命令、远程工具、记忆或桌面检查点。完整历史继续保留，回滚完成后追加一条文件状态通知。单文件备份限制 5 MiB；当前内联保存备份，不做内容寻址去重和 GC。test_checkpoints.py 覆盖重复写入、新文件删除、权限、拒绝与冲突、链接、备份损坏、写后崩溃、回滚后崩溃及无需模型的 CLI 入口。

## 14. 附件表示与协议转换

用户多媒体 content 使用桌面的 text/image/document 块结构，图片/PDF 内含 mediaType 与 data base64。附件加载检查工作区真实路径、字节签名及类型大小上限；文本和路径标记沿用桌面前缀。用户显式 --attach 不扩展文件工具可写范围。

协议转换由 attachments.wire_content 处理：Chat Completions 映射 image_url，Anthropic 映射 base64 source，Responses 映射 input_image/input_file。Chat Completions 的 PDF 无原生通道，CLI 明确拒绝。导入桌面 blob 时注意其 hash 实际取自 base64 字符串，而非原始文件字节；验证后在 CLI 内联存储，源媒体不修改。追加同步接受相同的用户内容块，原数据和原 blob 引用保持不变。

当前不支持工具结果图片、音视频、缩放/OCR 和外置媒体去重回收。近似上下文估算会把 base64 计入预算，大媒体可能超过显式预算而报错，不自动丢弃。test_attachments.py 验证 CLI 请求到达模型、三协议结构、PDF 闸门、桌面媒体导入/恢复/追加往返、大小/路径/损坏检查。

## 15. 离线任务调度

core/schedule.py 按桌面五段 cron 语法、dom/dow OR 规则、UTC 分钟扫描及 DST 缺口处理求 next_run，once 使用桌面两次偏移修正。测试直接调用真实 schedule.ts 比较夏令时、闰年与墙钟结果。不同系统时区数据库版本仍可能产生差异。

tasks.run_due 在 tasks.json 上持有进程锁，检查 active 和到期时间，先持久写 _cliRun 意图，再执行一次；进程中断后拒绝重放不确定任务。每次写入前比较磁盘快照，保存未知字段、最近 50 条 runs、错误次数和下一触发时间。已启用决策门或 ownerSessionId 的任务不执行，直到相应桌面机制迁移。

run_task_cli 复用正常 CLI 模型与工具循环，沿用任务授权，禁用无人值守记忆写入；绑定 task sessionId 的独立 CLI 会话，前后通过离线同步检查和回写桌面源。任务会话缺失时先创建桌面空记录。该入口单次扫描，可接外部定时器；未安装常驻服务，不迁移桌面通知、创建编辑和主角色交接。test_tasks.py 验证真实桌面日程对照、追赶去重、错误暂停、一次性完成、未完成运行保护、锁互斥和 CLI 回写闭环。

## 16. 独立浏览器运行时

Browser 对象绑定主 CLI 会话，首次已批准调用才加载 Playwright、取得配置锁并启动 persistent headless Chromium。Python Agent 仍独立运行；浏览器可选依赖附带驱动，不通过 Electron 执行桌面业务。每个会话使用自己的 profile，因此 cookies/localStorage 在 CLI 恢复后持续存在，但与桌面分区不互通。

snapshot 提取正文及可见交互元素，编号绑定真实 ElementHandle；每次快照清空映射并递增编号，拒绝旧引用。click/fill/select_option/keyboard 走浏览器真实事件。弹出页加入标签表；页内 JS evaluate 结果与新快照一起返回。截图写入会话浏览器目录并返回路径，尚无自动图片回灌。对话框自动 dismiss，下载默认关闭；show/handoff/dialog 交互尚不支持。

浏览器关闭顺序是 context、Playwright 驱动和配置锁。test_browser.py 使用真实本地 HTTP 页面和 Chromium 验证页面结构、输入点击、选择框、弹出标签、截图、引用失效、持久 localStorage、并发拒绝和关闭。需显式 DEVA_TEST_BROWSER=1；未装浏览器时基础套件不把这部分视为通过。

## 17. 跨运行时数据目录所有权

Python infrastructure/persistence/data_lock.py 与可选集成 integrations/desktop/data-home-lock.ts 共同实现 `.deva-writer-lock` 协议：原子 mkdir 决定唯一持有者，owner.json 记录 version/token/pid/host/runtime；释放前必须核验 token，随后 unlink owner 和 rmdir 空目录。已有目录、未知 owner、崩溃遗留锁都不自动接管，避免 PID 复用或延迟进程造成双写。

原版 main 不挂接该锁。外部桌面若采用此协议，必须在读写数据前取得锁、退出时释放；本分支不修改桌面启动入口。CLI offline 命令整个生命周期持锁，sync_session/mutate_memory/run_due 同时保护直接调用入口；线程 RLock 串行化，进程和真实目录组成的 key 支持同进程嵌套操作。已有每会话和每文件的 OS 锁、磁盘快照校验继续生效。

离线独占范围是整个桌面数据目录，防止桌面模块级缓存覆盖 Python 写入。在线模式由桌面承担唯一写入职责，见下一节；双方同时追加的历史仍需冲突处理，不自动合并。只读 CLI 可继续访问，读取不是多文件原子快照。异常锁需确认所有写入者退出后人工恢复，操作步骤见 README。

test_data_lock.py 以显式取得可选集成锁的 Node 进程和 Python 子进程验证两个方向互斥、桌面正常退出后释放、三种 CLI 写入口被阻止、Python 嵌套调用、异常清理、强杀后拒绝抢锁以及所有权改变后保留锁。Linux 本地文件系统通过；跨系统和网络文件系统的行为仍需专项验收。


## 18. 在线存储、并发与恢复

`--desktop-live` 连接已显式接入 integrations/desktop/cli-bridge.ts 的桌面 127.0.0.1 随机端口服务；原版 main 不默认启用。`.cli-bridge.json` 通过权限 0600 的临时文件原子落盘，包含端口和随机令牌。Python 禁用代理，服务拒绝浏览器 Origin 与错误鉴权。此接口不执行模型或命令，仅交换数据；接入者必须在服务生命周期内持有数据目录写锁。

会话写入采用快照 revision + 幂等 token。桌面检查 historyLocked，验证新增消息和完整工具批次，调用既有 chat-store.save，确认会话文件与索引都已写入，发布 sessions/step/member_report 事件。消息持久化成功但索引失败时保留内存回执，重试重新保存并确认索引；已写入但响应丢失不会重复追加。正在运行、压缩或回滚的桌面会话拒绝交换。

离线交换沿用目录独占锁和文件锁；export_pending/sync_pending 先记录写入意图。反向拉取可接收桌面新的历史视图，CLI 保留未同步追加时只能接受远端元数据变化；双方改历史则报冲突。未知字段、旧压缩归档保持在桌面原文件中。交换成员/子智能体是逐条可恢复操作，不是整个关系图的单次事务。

`application.runtime.refresh_runtime` 在新回合前收集上一轮因步数上限或异常遗留的后台结果，然后重读配置、角色正文和凭据；MCP 配置变化时关闭旧连接、重新发现工具。记忆在线写入调用桌面的 writeMemory/deleteMemory，直接使用桌面格式和配额逻辑；读请求经过桌面缓存所有者。离线模式仍走 Python memory_write。新 CLI 会话固定所选 desktop_model，防止导出后悄悄切换模型。

## 19. 后台任务与成员生命周期

`Jobs` 管理四线程执行池、Future、取消 Event 和审批 Queue。每个子任务拥有独立 Session、Tools、Provider 快照及可选浏览器。线程把审批请求排队，主线程在模型步骤间与收尾阶段处理，避免争抢 stdin。MCP 共享连接的调用队列，审批仍回到父线程。子任务不得改写父 Session；父线程收集结果、合并检查点、标记 delivered 后落盘。

运行状态持久保存；重启先核验子会话的派发 ID，恢复已落盘的终态及阶段结论，其余 queued/running/cancelling 标为 interrupted，不重放工具。取消在每个模型步骤和工具前检查；Shell 轮询取消并终止进程组，模型 HTTP 等待超时。正常单次 CLI 在后台任务收尾前不退出；这不是脱离 CLI 的守护进程。

成员使用桌面名字/职责/根目录/角色及 parentId 关系。create_member 建持久会话；member_send 后台派发，忙时后续请求先进入持久队列，再由工作线程在完整工具批次之间插入；member_stop 清理队列并取消，member_status 返回状态与结论。read_main 分页读取主对话正文；report_to_main 控制是否唤醒主 Agent；普通成功交差写入桌面成员通知标记及 assistant 结论，不要求主 Agent 转述。reply_task 只接受至少两项已送达任务中的一项，结果先存子会话，再经事件队列交给父线程写历史与输出，按派发 ID 去重。未送达的任务可在收尾后续跑；重启恢复已保存结论，已送达任务不重放。终端提问通过主线程队列处理；尚未实现计划卡片、@邀请与自动模型/思考等级跟随。

测试：test_credentials 使用独立 Node crypto 加密夹具和 Python 解密对照；test_desktop_exchange 启动真实桌面 TypeScript 存储服务验证缓存、通知、配置、记忆、成员/子智能体往返及写后断线/索引失败；test_jobs 用线程屏障证明任务重叠，验证审批线程、取消、历史隔离、检查点归属和异常恢复。操作系统凭据授权、真实桌面窗口刷新和跨平台进程行为仍需实机验证。

## 20. 终端交互与后台输入串行化

capabilities/interaction.py 定义桌面 questions 格式工具及校验、终端选项解析和结果文本。Tools 仅在注册 ask_user 回调后暴露工具；CLI 只为交互终端且非无人值守运行注册它，--yes 不影响是否提问。问题显示到 stderr，回答经工具结果进入 Session 的原子持久化流程。

Jobs 复用父线程队列传递成员问题；工作线程只等待 Event，父线程在 pump 中展示问题。请求携带取消标记，停止成员或关闭进程时跳过未展示的请求并唤醒等待方。成员恢复时重新确定 ask_user 可用性；普通子智能体通过 EXCLUDED 限制提问。终端已在等待用户输入时，Ctrl+C 中断整个 CLI；取消成员不会强行打断父线程正在进行的终端读取。

测试覆盖选项、多选去重、自由文本、可选空答、必答重试、取消/EOF、错误参数、答案回灌和保存、管道加 --yes 不暴露提问、成员在父线程提问及取消队列。尚未迁移桌面的容错别名输入、asks 提问卡片边车和远程回答界面。

## 21. Studio 模型网关验证

`scripts/studio_api_smoke.py` 是显式执行的真实 API 检查入口，复用 Provider 的 HTTP 请求、SSE 解析与协议转换；每协议检查普通文本、流式增量、工具调用参数及结果回传，失败退出非零。使用环境变量传入网关 Base URL、完整模型 ID 和独立 Model API Key；不复用 Studio MCP 的登录令牌，不自动创建或修改账号密钥。普通回归测试仅验证脚本的控制流程、缺失凭据和输出脱敏，不发起计费请求。

通过 Studio 连接器完成真实请求时，可把返回正文作为临时夹具交给 Python 原有解析器核验，但这只能证明网关响应与协议适配兼容，不能替代 Python 直连认证及网络环境验证。真实服务调用的结果和边界记入对应 Git 提交。

### 0.1.18 上下文入口

`core.agent.build_system` 共用于对话和终端上下文命令；`core.context.context_breakdown` 只读计算分项，
`prepare_context(force=True)` 提供手动压缩。`/compact` 在会话锁内执行，复用摘要失败回退与
历史指纹校验，不将管理命令写成用户消息。`Desktop.model` 读取并校验 `contextWindow`，
`application.runtime.refresh_runtime` 每轮刷新；显式 CLI 预算优先。预算只影响模型视图，不截断磁盘记录。

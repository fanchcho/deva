# Deva for Ekko Studio

把 Deva 这个仓库做成一个 **Ekko Studio 插件 Agent**：装进 Studio 后，它在 Agent 列表里叫
`Deva`（宿主 id `plugin:deva/deva`），选中即可对话——读代码、改代码、跑 `pnpm typecheck` /
`pnpm build`。scoped 会话直接使用 Studio 会话所选的模型与宿主注入的模型代理；global 模式才使用
Deva 设置中的桌面共享模型路由和当前账号凭据。

**身份可选**：同一个 Agent 可以按所选身份说话，目前两个身份都取自本仓库的角色定义——

| 身份 id | 显示名 | 来源 | 适合 |
| --- | --- | --- | --- |
| `general`（默认，旧别名 `deva`） | Deva | `apps/desktop/src/main/services/deva-personas.ts` | 改代码、跑检查、写文档 |
| `xiaomajiang` | 小码酱 | `apps/desktop/src/main/services/xiaomajiang-personas.ts` | 安全研究、逆向、强度更高的执行 |

- 插件 id：`deva`（`plugin.json`）· 包名：`studio-plugin-deva` · 版本跟随 Deva 桌面 `apps/desktop/package.json`，当前为 **0.1.22**；插件两份清单保持一致
- 头像：`icon.png` 直接取自 `apps/desktop/build/icon.png`（Deva 的应用图标），宿主加载时内联成
  `data:image/png;base64,…` 写进插件记录；Agent 描述符的 `icon` 回落到它，所以 Studio 里显示的是
  Deva 的图标，不再是宿主默认头像
- 入口：`server.mjs` 的 `apply(ctx)`——只注册**一个**通用 Deva Agent（`ctx.extensions.agents.register(...)`），
  外加身份、模型、MCP、Skill、记忆与运行诊断 RPC，以及一条身份命令
- 只暴露一个 Agent：插件不再按身份各注册一个固定 Agent；身份在会话内切换（见下）
- 通过 **Agent 管理 → Deva → 设置** 打开设置页；插件不注册单独的主导航快捷入口：
  - **身份**（`views: identity`，icon `book`）：新增、编辑身份直接写 `~/.deva/personas/*.md`（保留桌面专属字段）；默认/会话选择写在桌面 `config.json → personas.selected/sessionSelected`
  - **MCP**（`views: mcp`，icon `mcp`）：所有者使用桌面与 Studio 的合并清单，新增/编辑/启停/测试/删除；无 Agent 勾选控件，运行时按启用态连接
  - **Skill**（`views: skills`，icon `book`）：查看、创建、编辑、启停和删除宿主允许管理的技能；读取支持文件、注册 Deva 外部技能目录。
  - **模型**（`views: model`，icon `settings`）：读写桌面模型与身份绑定、获取供应商模型列表；密钥只回显状态。
  - **记忆**（`views: memory`，icon `book`）：单列表查看可用的全局/角色/项目记忆，同页新增、编辑、删除；与桌面共用文件，见下方共享记忆说明。

## Studio 0.8.44 兼容基线

插件 0.1.18 使用 Studio 0.8.44 的 SDK 1.0.0。插件版本从本次起跟随 Deva，不再沿用 0.8.x 独立编号；Studio 与 SDK 版本保持各自含义。插件与 Agent 均使用 API v1，Node 要求 ≥20，manifest 未指定宿主 semver 下限。
Agent 声明 `full_access` 和 `ask` 两种权限模式。单聊选择 `ask` 时，高风险工具执行前会请求宿主审批，
同一操作可按工具名及完整参数的摘要复用会话授权。权限切换从下一轮生效。
Global 模式显式声明 `modelSwitching: true`，同一会话下一轮使用 `run.model` 中最新的模型和推理强度。
SDK 与宿主指南已核对官方 `v0.8.44`（`e2e613327c24545e19c0053ca68f76f84e3f018e`），保留 SDK 1.0.0 版本及 MIT 许可。
在 Global 模式下，若所有启用的模型提供商均超时且本地没有候选，Deva 返回 `timeout`，由 Studio 在保存预设时判断能否复用最近确认过的模型和推理强度。存在本地候选时仍返回可用列表。鉴权失败、明确的空列表和取消操作不会触发超时回退。
身份、MCP、Skill、模型和记忆五个设置视图通过 `mount(root, ctx)` 与 `ctx.rpc.call` 接入宿主。

升级步骤、开发监听与回滚见 [INSTALL.md](INSTALL.md)。后端加载、RPC 或测试成功
不能证明 Desktop 已打开新页面；界面验收必须在已授权的真实 Studio Desktop 上另行确认。

### Deva 0.1.18 功能覆盖

此分支已合入上游 `cae2d88`。合并桌面源码与迁移插件行为是两项工作；当前覆盖如下，不表示两种宿主的全部功能等价。

| 上游更新 | 插件实现与边界 |
| --- | --- |
| 上下文窗口滑块 | 模型设置页提供分档、精确输入、当前值，双向联动。Global 使用所选桌面模型的窗口；scoped 仍由 Studio 注入模型窗口 |
| 上下文分项 | 每步通过状态消息显示系统、工具、MCP、记忆清单、子智能体、消息的估算与窗口占比；估算不是供应商 usage，也不是桌面原生上下文卡片 |
| 长工具回合压缩 | 自动在已知窗口 80% 预算前构造摘要视图，保留原始请求、最新交换、完整历史和 checkpoint；显示压缩中状态。没有手动压缩入口，也不改写 Studio 历史 |
| 记忆操作显示标题 | 读、写、删事件携带标题；状态消息显示待处理的记忆标题，实际工具调用仍按原始参数执行。工具行如何渲染由 Studio 控制 |
| 手机端只显示最终回复、隐藏过程 | 尚未实现与桌面相同的呈现规则；插件继续输出完整流式过程，返回结果包含中间说明；需要 Studio 界面支持 |
| 桌面窗口禁用缩放与菜单 | 属于 Deva Electron 窗口代码；插件没有修改 Studio 窗口的接口 |

上述页面行为由 DOM 桩测试、运行时由自动化测试验证；尚未完成真实 Studio Desktop/手机界面的视觉验收。其它尚未提供的能力见下文，不能仅凭版本号一致判断功能全量对齐。

## 开发流程与官方 demo

本分支以远程 `origin/main` 为基线，仅新增 `plugins/deva-agent/`。版本检查、lint、安装辅助脚本均在本目录，运行时不导入桌面源码或宿主内部代码。

保留 Studio **v0.8.44 / SDK 1.0.0** 官方模板与指南：`sdk/template/server.mjs`、`client.mjs`、`contracts/plugin.json` 和 `plugin.harness.json`。服务端使用 `apply(ctx)` 注册、契约校验和生命周期清理；前端使用自包含 `mount(root, ctx)` 与 RPC；manifest 声明 API v1、权限和 12 种语言。`.mjs` 已是可执行入口，无需额外 build。模板可在 [Studio 官方 SDK](https://github.com/EKKOLearnAI/ekko-studio/tree/v0.8.44/packages/plugin-sdk/template) 对照。

在插件目录执行：

```bash
npm install --ignore-scripts --no-audit --no-fund
npm run harness:check
npm run lint
npm test
npm run dev
```

`dev` 使用官方 `ekko-studio plugins dev .`，需目标环境已安装 Studio CLI；开发登记、重载、unlink 均由 Studio 管理。按需发行使用 `npm run package:artifact`，或 `npm pack --pack-destination <输出目录>`；安装只使用包含入口、契约、SDK 和资源的成品。独立解包目录的 harness 不依赖 Deva 仓库。

嵌套的 `.github/workflows/check.yml` 是独立插件仓库示例，在当前仓库不会自动触发；根 CI 保持 main 原样。

## 它怎么跑

```
Studio 选中 Agent「Deva」并选模型
  → 宿主按会话选择注入 scoped 模型代理（provider/model/apiMode + baseUrl + token，仅本轮有效）
  → 本插件运行一轮 agent loop（lib/loop.mjs）；scoped 用该代理，global 用 Deva 设置的直连配置
      ├─ 系统提示词：Deva 人设 + 工具纪律 + 记忆规则段 + 本轮读到的项目事实
      │        （lib/prompt.mjs、lib/memory-prompt.mjs、lib/project.mjs；记忆索引随消息下发，不进 system）
      ├─ 模型调用：chat_completions / anthropic_messages / codex_responses 三种协议（lib/model.mjs）
      ├─ 工具：read_file / write_file / edit_file / list_dir / glob / grep / run_command / deva_project
      │        / web_fetch / browser / ask_user / todo_write / memory_* / skill_view / skill_manage
      │        / run_subagent / send_to_subagent
      │        （lib/tools.mjs、web.mjs、browser.mjs、interact.mjs、memory.mjs、skills.mjs、subagents.mjs）
      │        超长输出落盘：lib/spill.mjs；复读检测：lib/repetition.mjs
      │        记忆写满自动归纳：lib/memory-consolidate.mjs；DSML 兜底：lib/dsml.mjs；打转检测：lib/loop.mjs
      └─ MCP：连接合并清单中已启用的 MCP 服务，工具以 mcp__<服务>__<工具> 并入本轮（lib/mcp.mjs）
  → 文本增量、工具起止事件实时回传 Studio；结束返回完整结果与用量
```

### 桌面模型

模型页读取桌面模型与身份绑定，按当前调用账号及配置所有者边界展示；明确配置的 `sharedDevaUserId` 优先。写入与直连路由授权由 `sharedDevaWritePath` 检查：未配置 owner 时仅激活账号、默认本机 `~/.deva` 且文件路径检查通过时允许；其它共享目录需显式 owner。网络批准与本地保存分离，只有实际访问本机/内网/HTTP 地址需要 `modelTrustedBases` 精确批准。无权限、失效引用和读取异常分别展示，不承诺任意账号都能镜像。

共享根优先级为 `sharedDevaHome` → `DEVA_HOME` → Studio 进程用户的 `~/.deva`。远程 Studio 的目录不是浏览器所在机器的目录。桌面主进程缓存配置，外部保存后需重载桌面配置；插件页面重新进入或下一轮读取新值。密钥优先使用 Studio 账号级保存值（兼容旧 Profile 凭据），也可按需只读解密同机同 OS 用户的桌面 `secrets.json`；不写回桌面密文，不回传明文。跨机器/账号或平台解密失败会给出诊断，不能保证可直接复用。详见 [模型配置与故障排查](INSTALL-STUDIO-MODEL.md)。

**scoped 与 global 的模型来源不同**：scoped 会话以 Studio 会话所选模型为唯一依据，直接使用宿主注入的 `run.model`（provider/model/apiMode + 短期 `baseUrl`/`token` 代理），不读取身份模型绑定或桌面默认；即使桌面默认是另一个模型也不会替换会话选择。`run.model` 缺模型名、代理地址或令牌时明确报错并说明缺什么，绝不退回桌面默认或另一个模型。global 模式（以及模型页/身份绑定）才使用 Deva 桌面模型配置：直连只支持有明确 Base URL 的 OpenAI Chat Completions 模型，公网 HTTPS 可用；本机、内网和 HTTP 必须由管理员在 `modelTrustedBases` 批准确切地址，页面不能自行放行；直连失败直接报错。详见 [契约](docs/CONTRACTS.md#自定义模型-apirpc存储与推理)。

### 会话模型选择器

scoped 模式下，会话的模型选择完全由 Studio 提供并原样注入；插件不会用 Deva 模型页或身份绑定覆盖它。global 模式下，插件 `global.listModels` 返回桌面本地模型与各 provider 远端 `/models` 的合并结果；目录读取只发 `GET /models`，不再为了鉴权额外发 chat/completions 探测。“Agent 默认模型”表示跟随当前身份/桌面默认，点具体模型固定当前会话，不改桌面默认。弹窗“刷新”重新获取目录，失败保留本地项；详细批准/连接错误在 Deva 设置 → 模型查看。会话弹窗的保存方式和按钮可用性由宿主版本决定，本插件源码不能保证具体宿主 UI 行为。

## Agent 能力

| 工具 | 用途 |
| --- | --- |
| `read_file` | 带行号读文件，支持 `offset`/`limit` 分段 |
| `write_file` | 新建或整份覆盖（局部改动用 `edit_file`） |
| `edit_file` | 精确字符串替换；命中多处时报错，要求更长的上下文或 `replace_all` |
| `list_dir` | 列目录，目录在前并带大小 |
| `glob` | `**`/`*` 通配查找，跳过 `node_modules`、`.git`、`out`、`dist` |
| `grep` | 正则搜索内容，返回 `文件:行号:内容`，可 `include` 过滤；`path` 可指定搜索根（含运行目录里的落盘结果） |
| `run_command` | 工作区根目录跑 `bash -lc`，返回退出码与 stdout/stderr，默认 120s、上限 600s；输出上限 8 MiB（超出截断并标注），超长结果落盘只回首尾预览；超时/取消终止整个进程组 |
| `deva_project` | 项目速览：版本、常用脚本、文档入口、git 分支与未提交改动 |
| `web_fetch` | 抓取 http/https 页面（30s 超时、5MB 上限），HTML 转文本；超过 10 万字符写进运行目录并给出路径 |
| `browser` | 操作 Studio 已授权共享的桌面浏览器（CDP）：打开、读取结构、点击、输入、截图、执行 JS、管理标签 |
| `ask_user` | 走 `run.interactions.clarify` 真正询问用户；关闭/超时如实返回 dismissed/timeout，不当作同意 |
| `todo_write` | 整份覆盖本会话待办清单，下一轮自动附在系统提示词里；同一时间最多一个 `in_progress` |
| `memory_read` / `memory_write` / `memory_delete` | 长期记忆三层（global 用户偏好 / role 当前身份的经验 / project 当前工作区私有经验），带类型（user / feedback / project / reference）、标题与正文；索引随消息下发，正文按 id 读取；写满时先用本轮模型自动归纳旧条目 |
| `skill_view` | 读取 Studio 技能的完整 SKILL.md（渐进式披露：清单里只有名字与描述）；传 `file` 读技能内的支持文件 |
| `skill_manage` | 创建 / 更新 / 启停 / 删除 Studio 技能；只写 SKILL.md 正文，内置技能只读 |
| `run_subagent` | 在隔离上下文里跑一个子智能体（General / Explore / Research / Plan / fork），只把结论交回主轮；前台执行，可并行发起多个 |
| `send_to_subagent` | 给已派出的子智能体续聊，让它在保留自己上下文的基础上继续；记录存在本会话（最近 20 个） |
| `mcp__<服务>__<工具>` | 本轮连接的 MCP 服务工具（stdio / Streamable HTTP / 旧版 SSE），来自合并清单中已启用的服务 |

工程事实里的 `docs/PROJECT-MAP.md` 与 `docs/FUNCTION-INDEX.md` 是本地生成物，不入库；
工作区里存在时才会出现在系统提示词与 `deva_project` 速览里，不存在就静默跳过，不影响其他能力。

## MCP 配置

入口为 **Agent 管理 → Deva → 设置 → MCP**。当前 `server.mjs` 与 `lib/agent.mjs` 都通过 `mergedMcpHost` 获取清单：共享目录所有者合并桌面 `mcp.json` 与 Studio 服务，桌面已有记录及启用位优先，宿主缺项补入桌面；非所有者只访问其 Studio 清单。读清单可能补齐共享文件，不是只读展示。新增、编辑、启停、测试及删除的同步边界见 [MCP 合并规则](docs/MCP-MERGED.md)。

页面不再提供「保存勾选」。兼容 RPC `save-mcp-selection` 仍保存账号/Profile 名单，`get-mcp-servers.selected` 仍返回兼容字段，但当前 Agent 不用它过滤：只按合并清单的 enabled 位连接；历史空名单也不代表断开所有服务。停用全部服务才会断开。详情 env/headers 用固定掩码，原掩码保留原值，null 清除；无法解引用的桌面 secretRef 会明确报告不可用。工具计数只累计成功探测结果，失败显示未知。
配置里的 `${VAR}`（环境变量与请求头的值）从插件进程环境展开；变量缺失时该服务连接失败并在
系统提示词的「MCP 连接状态」里点名缺哪个变量，不会静默跳过。连接失败只影响该服务，不中断对话。

插件对外**只注册一个 `Deva` Agent**（`plugin:deva/deva`），它出现在 Agent 选择器里；不再为每个身份各注册一个固定 Agent。身份在会话内切换，或由设置页给默认值。

两种切换方式，按使用场景挑：

| 场景 | 做法 | 生效范围 |
| --- | --- | --- |
| 会话里换身份 | 输入框发 `@deva:xiaomajiang 你的问题` 或 `deva:identity xiaomajiang` | 只影响当前会话 |
| 改默认 | **Studio → Agent 管理 → Deva → 设置 → 身份**，或用下面的 RPC | 与桌面共用的 Deva 默认值 |

备注：带斜杠的 `/deva:identity` 会被 Studio 当内置命令拦截（宿主的命令面板只认自己的列表），
所以输入框里请用不带斜杠的 `deva:identity …` 或 `@deva:<id>` 前缀；斜杠形式只在插件
`invoke` 接口（`kind:"command"`）里直接调用。

`write_file`、`edit_file` 的写入路径以会话工作区为界（符号链接按 `realpath` 解析后再校验，指向外部的链接会直接报错）；
只读的 `read_file`、`grep` 另接受本轮运行目录（`web_fetch` 落盘的正文、工具结果落盘文件要能读回、搜索）。
`run_command` 只把工作区设为 bash 的当前目录，不提供文件系统沙箱；命令和子进程仍拥有宿主进程的文件访问权限。
MCP 工具的权限由对应服务决定，文件工具的路径校验不会限制 shell 或 MCP。read_file 默认及最高 2000 行。文件与检索类结果单条
上限 20000 字符（超长标注原长）；`run_command` 与 MCP 的超长结果在各自上限内**全文落盘 + 首尾预览**，路径在运行
目录的 `tool-results/` 下——命令报错常在结尾，只留开头会看不出为什么失败。
一轮默认不设步数上限：模型自己决定何时收尾，跑多少步就多少步。每 24 步追加一次进度检查（提醒 +
一条 `status` 事件），它不收尾——任务没做完就接着做。只有显式给出正整数 `maxSteps` 才有硬上限，
到顶才发收尾请求并返回 `finishReason: tool_limit`，那一步不向模型提供工具，模型只能写结论。
同一步里的只读工具和多个子智能体会并发跑，结果按模型给出的调用顺序回灌。

不设上限不等于放任打转：防死循环靠行为守卫而不是砍步数——同一个工具用相同参数、结果又始终不变时，
第 3 次起在工具结果后附提醒，第 5 次起停止执行工具、改发收尾请求让模型说明卡在哪里；正文逐字复读
则掐断本步（详见下文）。收尾请求里模型若仍给工具调用，一律不执行并如实回灌「已停止」。

模型流里漏出的 DeepSeek DSML 工具调用会在正文层被扣留并解析回真正的工具调用（`lib/dsml.mjs`）：只认正文末尾的一整段、代码块里的不算、只在带工具的请求里启用；参数没写完的调用
打上 broken 标记，不执行并如实告知，而不是当成一次成功的写入。

插件 Gemini 适配器会把收到的思考签名原样回放，取不到时补
占位值 `skip_thought_signature_validator`，且只对 Gemini 请求发 `extra_content`。兼容端点不给 `index` 的
并行调用按 id 归位，避免参数被拼成一串坏 JSON。

模型输出退化、结尾开始逐字复读时，本轮会掐断这一步的流并重试一次；重试后仍复读就截到第一次重复处收尾
（`finishReason: length`，回复末尾说明原因）。带序号的列表、逐行不同的表格不误伤。
宿主没有 `stream_reset` 事件，已经发出的增量无法撤回，界面预览在最终结果覆盖前会短暂留着重复段。

### 技能与子智能体的边界

- **技能**走 Studio 自己的技能接口（`host.request`，需要清单里的 `api.read` / `api.write` 权限）：
  已启用技能的 name + description 按会话缓存（`skill_manage` 成功后下一轮立即重读，外部改动最多延迟 30 秒），
  模型命中后用 `skill_view` 取全文。该接口只能写 SKILL.md 正文，**不能写支持文件**；内置技能只读。
  失败时把宿主原始报错交回模型，不缓存失败提示，下一轮重试。
- **子智能体**支持 General / Explore / Research / Plan / fork，工具表只做收窄。
  插件运行期内没有「子任务结束后唤醒主轮」的通道，所以 `run_subagent` **一律前台执行**：等它跑完
  再返回结论，不提供 `foreground` 参数，也不假装它在后台继续跑。子轮事件不外发（Studio 没有 Task 卡），
  只有结论回到主轮；派发记录存在本会话，供 `send_to_subagent` 续聊（最近 20 个）。

### 未提供的能力

插件没有内置 `present_files`、`create_task`、`propose_agent`、`create_mcp`、`exit_plan`、`tool_search`。
其中 MCP 服务的新建、编辑、启停、删除可在插件设置页通过 Studio RPC 完成，但不是名为 `create_mcp` 的模型工具。
当前 Agent SDK 没有改写宿主历史的通道，插件不会执行宿主侧历史压缩或清理旧工具结果；`compressing` 状态不代表历史已被修改。
记忆 v1 条目在读取时兼容为 v2，尚无 `memory-tidy` 后台模型迁移。

## 身份与 `~/.deva`

`~/.deva` 中的配置及记忆文件可按操作创建：
`config.json`、`personas/`、`mcp.json`、`skills/`、`data/`、`secrets.json`、`read-state.json`、`memory.json`、`projects/` 等。

| 数据 | 桌面位置（插件同读同写） |
| --- | --- |
| persona 内容 | `personas/<id>.md`（frontmatter `name/description/avatar/model/workspace` + 正文） |
| 默认 persona | `config.json → personas.selected`（personas 段内的扩展键；桌面 `getConfig()` 可读，`writeEnabledMap` 合并保留） |
| 会话选择 | `config.json → personas.sessionSelected[sessionId]` |
| persona 启停/排序 | `config.json → personas.enabled/order` |
| MCP | 所有者合并桌面 `mcp.json` 与 Studio 服务；启用位在 `config.json → mcp.enabled` |
| 模型 | `config.json → models.providers/activeModelId` |
| 密钥 | 桌面 `secrets.json` 按需只读解密；插件不写回，手填密钥在 Studio 账号级保存，兼容旧 Profile 凭据 |

- **迁移**：旧 `deva-agent/` 整目录先备份到 `~/.deva-backups/`（`DEVA_BACKUP_ROOT` 可改），把
  `identity.json.selected` → `personas.selected`、`sessions.json` → `personas.sessionSelected`、
  `mcp-servers.json` → `mcp.json`/`mcp.enabled`，成功后删除 `deva-agent/`，不再创建。
- **persona 唯一真源**：插件不保存 persona 正文副本；`identities` 历史副本只备份、不写回、不覆盖用户文件。
- **新增、编辑**：填写名称、单行描述和 Markdown 提示词；新增默认启用并追加至桌面排序，但不改变默认身份。编辑保留同一 id、桌面专属字段和未知元数据。身份所有者可以增改；不提供删除。
- **会话内选身份**：默认取 `personas.selected`；`@deva:<id>` / `/deva:identity <id>` 写宿主会话存储 +
  `config.json.personas.sessionSelected`，只影响该会话，后续回合立即生效。
- **头像**：读 `personas/avatars/<id>.<webp|png|jpg>`（只读 data URI），无图回退首字母；`avatar` frontmatter 只是 Humation spec。
- **出错/权限**：坏 JSON、persona 不可读、路径/软链/大小异常都明确报错；身份/记忆私有目录 0700、文件写入 0600（POSIX）；MCP 合并写保留原文件 mode/uid/gid，详见合并文档。

## 身份与 Studio MCP 的 RPC

```bash
POST /api/studio/plugins/deva/invoke  {"kind":"rpc","name":"get-identities","input":null}
POST /api/studio/plugins/deva/invoke  {"kind":"rpc","name":"save-selection","input":{"identity":"xiaomajiang"}}
POST /api/studio/plugins/deva/invoke  {"kind":"rpc","name":"get-mcp-servers","input":null}
POST /api/studio/plugins/deva/invoke  {"kind":"rpc","name":"save-mcp-selection","input":{"servers":["files"]}}
POST /api/studio/plugins/deva/invoke  {"kind":"rpc","name":"get-mcp-server","input":{"name":"files"}}
POST /api/studio/plugins/deva/invoke  {"kind":"rpc","name":"create-mcp-server","input":{"name":"files","config":{"type":"stdio","command":"npx","args":["-y","@modelcontextprotocol/server-filesystem","/data"]}}}
POST /api/studio/plugins/deva/invoke  {"kind":"rpc","name":"update-mcp-server","input":{"name":"files","config":{"type":"stdio","command":"npx","args":["/data"]}}}
POST /api/studio/plugins/deva/invoke  {"kind":"rpc","name":"set-mcp-server-enabled","input":{"name":"files","enabled":false}}
POST /api/studio/plugins/deva/invoke  {"kind":"rpc","name":"test-mcp-server","input":{"name":"files"}}
POST /api/studio/plugins/deva/invoke  {"kind":"rpc","name":"delete-mcp-server","input":{"name":"files"}}
```

所有注册 RPC 的输入必填/可选字段、输出字段和参数上限见 [RPC 与工具字段表](docs/RPC-TOOLS.md)，依据当前注册点与 `contracts/plugin.json` 核对。

`get-identities` 除 identities/selected 外还返回 filePath、personasDir、created、migrated、permissionRepaired、canEdit；身份条目可含头像、绑定模型/工作区、启用位和提示词摘要。身份编辑使用 `{id,name,description,prompt,revision}` 乐观版本字段，具体以字段表为准。

MCP 列表返回 `{servers,selected}`；servers 除 name/transport/managed/enabled 外包含成功探测的 tools/toolCount 或失败时 toolCountUnavailable。详情配置经过掩码。CRUD 返回公开 server、删除返回 `{ok,name}`、测试返回 `{ok,tools}`。`save-mcp-selection` 是兼容接口，最多 32 个有效且已启用的服务名，当前运行时不消费其过滤语义。

### 共享记忆与 Skill 存储边界

记忆页与 `memory_*` 工具共用同一个解析后的 Deva 根，默认路径：

| 作用域 | 文件 |
| --- | --- |
| global | `~/.deva/memory.json` |
| role | `~/.deva/personas/memory/<personaId>.json`，旧别名 deva 映射 general |
| project | `~/.deva/projects/<key>/memory.json`，key 为工作区 realpath 规范化后 SHA-1 前 24 位 |

记忆不另存宿主 state 副本。旧 Studio 记忆原样保留但不自动合并；当前页面和工具只读写共享文件。无角色/工作区上下文时不显示相应层；保存/删除必须携带 scope，id 前缀须匹配。所有者校验在 memory-page RPC 执行。标题最多 60 字、正文 1500 字；global/role 各 100 条与 4000 字索引，project 60 条与 3000 字索引。

记忆目录逐层检查，拒绝作用域中间软链；文件拒绝软链/硬链/错误所有者。POSIX 目录 0700、写入文件 0600；坏 JSON/坏条目只读保护，恢复原文件后重启插件再操作。写入用独占临时文件、fsync、锁内原文比对及 rename，陈旧快照返回并发错误。此锁只协调采用同一协议的写入者，不宣称与任意桌面外部写进程形成跨应用事务。

Skill 页通过 Studio API 操作技能，不自行保存正文副本，也不自行修改桌面 `config.json.skills.enabled`。注册 Deva 外部目录只把解析后的 `<root>/skills` 追加到宿主目录列表，不创建文件、不授予访问权限。正文/支持文件的落盘、权限、软链和路径越界校验由宿主负责；当前插件只将文件路径作为 query 参数传递。支持文件只读；启停后再次读取 enabled 验证。内置与 external 的编辑限制由宿主返回，插件不绕过。
## 开发检查

```bash
cd plugins/deva-agent
mkdir -p ../../out/agent-tmp/readme-check
export TMPDIR="$PWD/../../out/agent-tmp/readme-check"
# 测试 helper 按进程创建隔离 DEVA_HOME；避免继承真实应用目录覆盖。
unset DEVA_HOME
node scripts/plugin-harness.mjs check   # 清单/契约/i18n/文档/SDK 完整性
npm test
```

## 安装到 Studio

跨设备安装、升级和回滚见 [安装指南](INSTALL.md)。普通安装使用 `npm --prefix plugins/deva-agent run package:artifact` 的固定包解包成品，
不链接开发源码；新版本使用覆盖安装，不能用「重载」替代。

## 文档

- `docs/ARCHITECTURE.md`、`docs/STUDIO_CTX.md`、`docs/STUDIO_RETURNS.md`、`docs/HOST_API.md`、
  `docs/FIELD_REFERENCE.md`、`docs/DEVELOPMENT.md`：随 SDK 分发的宿主说明
- `docs/CONTRACTS.md`：本插件的运行契约（输入、事件、结果、模型代理、失败行为）
- `sdk/src/*.ts`：宿主类型（`agents.ts` 是 AgentDefinition / AgentRunContext 的准确定义）

### SDK 与发布内容

本插件以 Studio SDK v1 的 Agent 运行时为接入点。官方开发手册：
https://github.com/EKKOLearnAI/ekko-studio/blob/e2e613327c24545e19c0053ca68f76f84e3f018e/docs/plugins.md 。

`package.json.files` 列出发布所需入口、运行模块、身份、契约、SDK（含许可/署名）、文档与测试；
本地证据、审计报告、临时缓存和基线副本不进入 npm 包。安装使用已构建的 `.mjs`，不依赖宿主执行安装脚本。
开发链接仍指向源码目录；不要把包含本地证据的整个工作目录当作精简发布包。

## 附件、恢复与可选策略

历史附件与本轮附件统一做授权根/预算/过期校验；二进制仅返回明确的 metadata_only 和绝对路径。MCP 配置编辑对 env/headers 采用固定掩码：未改保留、新字符串替换、null 清除。Agent 已实现 checkpoint 恢复，完成调用不重放，结果未知时先核对。

插件设置新增附件预算与显式授权根；高风险工具按本轮宿主权限模式审批，Hermes/Ekko 普通单聊 compression 默认关闭。详细默认值、错误码、迁移、审批覆盖面、恢复限制与发布条件见 [运行说明](docs/OPERATIONS.md)。

## Skill 设置页

技能页读写 Studio 技能接口，展示来源、真实路径（未提供时明确提示）、诊断和正文。启停后读回确认；过滤规则不会被自动删除。支持文件仍通过 skill_view 读取，不支持写入。外部目录按钮保留已有目录并追加由 sharedDevaHome / DEVA_HOME / 用户 home 推导的 skills 目录。注册不会创建文件或授予文件权限。

MCP 汇总分别为总计、已启用、Studio 托管、工具数；托管是宿主 managed 标志，与启用独立。非托管服务仍在 Studio 保存，不表示插件自存。

## Skill 接口边界与安装可见性

`importSkill` **未支持**：当前宿主 OpenAPI 的 `/api/ekko/skills/import` 没有明确请求体，插件不猜测参数。
外部目录注册只保存目录清单，不创建目录或技能，也不保证索引成功。请核对目录 exists/isDir 警告与技能列表。实际外部来源可提供 `sourcePath`（来源根目录，不是 SKILL.md 文件路径），页面按宿主原值展示。支持文件只能位于 references/、templates/、scripts/、assets/ 下；技能根目录的其它文件不会列出且读取会被拒绝。
安装成品应先解压，选择包含 plugin.json/package.json 的 package 目录作为安装来源；不能把 zip/tgz 路径直接作为来源。安装后重新加载设置页面，才能让已有界面重新读取包含 Skill 页的 manifest/client；服务端热装不代表其他设备已经加载新页面。

external 技能可读取正文及 references 下的支持文件；停用后条目仍在清单，enabled=false。外部技能应在来源目录维护；编辑/删除限制由宿主返回。新建接口没有已确认的目标目录参数，插件不提供向指定外部目录新建文件的能力。

## 按需生产分发包

在仓库根执行 `npm --prefix plugins/deva-agent run package:artifact`。产物固定为 `out/artifacts/studio-plugin-deva.tgz` 和同名 `.sha256`；版本以插件 `package.json` / 包内清单为准。旧分发包会被覆盖，插件根的旧版本 tgz 会被清理。普通 test、harness、dev 不生成分发包。历史 ref 安装器中的 npm pack 属于显式安装时的隔离中间步骤，不是发布入口。

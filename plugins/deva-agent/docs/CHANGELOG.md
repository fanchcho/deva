# 0.1.22（不设步数上限）

- 取消一轮工具步数的硬上限：默认 `maxSteps = 0` 即无上限，模型自己决定何时收尾，跑多少步就多少步，不会再在 24 / 72 步被 `tool_limit` 截断。每 24 步发一次进度检查（`status` 事件 + 提醒「没有步数上限，够用就继续做完，已有结果足够回答就直接给结论」），它不结束本轮，工具照旧可用。
- 防死循环改为纯行为守卫：同工具同参数同结果连续 5 次即停工具并发收尾请求，正文逐字复读按复读检测掐断，用户取消随时生效。显式传正整数 `maxSteps` 才启用硬上限，收尾步不向模型提供工具。

# 0.1.21（步数分段，不再一到 24 步就收尾）

- 修复「工具调用次数已达上限」仍然截断工作：24 步对一次大范围排查太短，实测 24 步常全花在检索上，只能草草收尾。现在一轮工具步数按段计（每段 24 步 × 3 段，子智能体固定 1 段）；到段上限只追加一条继续提示并给 UI 发一条状态说明，工具照旧可用，只有整轮 72 步用完才收尾并返回 `finishReason: tool_limit`。
- 收尾模型请求不再向模型提供工具（此前只是提示「不要再调用工具」，端点不守约束时仍会返回工具调用、正文为空）：现在这一步物理上无法调用工具，结论一定落在正文里；万一仍返回则一律丢弃。

# 0.1.20（达到工具步数上限后收尾）

- 修复达到工具步数上限后无最终答复：此前插件直接以 `tool_limit` 返回，最后一步若是空正文工具调用，Studio 只看到运行结束、没有结论。现在追加一次带收尾指令的模型请求，基于已有检查结果回答用户；该收尾请求若仍返回工具调用，一律不执行。

# 0.1.19（单步重连与流空闲看门狗）

- 修复「插件工作过程中莫名断开」：模型流式中途失败（连接被切、空闲僵死、429/408/5xx、HTTP 200 后的带内 error 帧、流未收尾就结束）现在整步重发——丢弃本步残缺尾部，1s→2s→4s… 退避（封顶 30s，`retry-after` 优先），单步最多 6 次；不再把整轮判死。凭据/参数类错误仍立即报错且不换模型。
- 新增 60s 流空闲看门狗：半开连接（socket 不报错也不再吐数据）不再让整轮挂到宿主掐断运行；`fetch failed`、`terminated` 这类底层错误统一归为可重试网络错误。
- 带内 error 帧保留上游原文（此前只有一句「在流中返回错误」无从排查），并区分可重试与鉴权/参数错误。
- 插件版本从 0.8.60 改为跟随 `apps/desktop/package.json` 的 0.1.18；两份插件清单、Web 包及仓库版本检查统一，Studio 0.8.39 / SDK 1.0.0 不变。历史条目保留原编号。
- 模型页诊断读取宿主传入的实际插件版本，移除固定的 0.8.52；窗口滑块与精确输入双向同步，显示当前值并保留自定义值，清空后显示未设置。
- 上下文分项使用可读状态消息显示估算、窗口与占比；摘要前发送压缩状态。记忆读、写、删在状态消息展示标题，执行参数保持原样。
- 明确自动摘要与宿主历史的区别；手机最终回复展示、桌面上下文卡片、手动压缩和窗口操作尚无等价插件入口，详见 README 的覆盖表。
- 0.1.18 数值低于旧 0.8.x，更新需显式替换同 ID 插件并检查实际安装版本，不能假定自动升级提示有效；步骤见 INSTALL.md。

# 0.8.52

- 发布前清理排查期调试信息：移除模型页「钥匙串诊断」按钮、`get-keychain-diagnostics` RPC、密文指纹字段与 `model-ui-trace` 调试落盘；移除 `diagnostics/model-ui.jsonl*` 日志与一次性 `model-ui-selfcheck.ps1`。
- 保留用户可见能力：Key 来源「已设置（插件）」「已设置（桌面 Secrets，只读）」、可操作错误码、`secrets.json` 确切路径、手动填写覆盖；错误提示不再展示机器名/用户名/加密细节。
- macOS 钥匙串 account 修复保持：`<app> Key`（普通）/<app> App Store Key（MAS）/无后缀 legacy 依次尝试；Windows v10 GCM 路径与 0.8.47/0.8.48 错误码不变。
- 版本统一为 0.8.52。

# 0.8.51

- macOS 钥匙串 account 修复：Electron 33 的 Chromium 补丁把 account 从 `<app>` 改为 `<app> Key`（MAS 为 `<app> App Store Key`），旧 `<app>` 作为 legacy 兜底；现在按 `Key` → `App Store Key` → 无后缀 依次尝试，`@deva/desktop Safe Storage` 能命中 `@deva/desktop Key`。

# 0.8.50

- macOS 钥匙串查找：四个 app-name 候选都未命中时，以只读属性枚举（`security dump-keychain`，不带 `-d`）匹配 service/account，再按「精确 service+account → 仅 service」重试；不读取/输出任何 Key 或密文。
- 拆分 `mac-keychain-item-missing`（属性中也没有条目）与 `mac-keychain-item-invisible`（条目存在但当前进程读不到密码，Data Protection keychain/access group/ACL 未授权）。

# 0.8.49

- 统一 safeStorage 解码器：Windows 与 macOS 共用 `lib/safe-storage.mjs` 的 v10 格式层（Windows=AES-256-GCM，macOS=AES-128-CBC，二者前缀同为 v10 但密码不同）。
- Windows 真机修复：不再把 `secrets.json` 的 v10 值直接喂 DPAPI。新链路为 `<userData>/Local State` → `os_crypt.encrypted_key`（base64(`DPAPI`+DPAPI(32B key))）→ DPAPI 解出 32B AES key → v10 AES-256-GCM 解密；依据 Chromium 130 `os_crypt_win.cc:42-48,191-240`。
- 归因修复：`0x80131501`「参数无效」只说明“不是合法 DPAPI blob”，不再推断跨用户/跨机器；新增 `blob-not-dpapi`、`local-state-missing`、`encrypted-key-invalid`、`key-unprotect-failed`、`gcm-auth-failed`、`legacy-raw-dpapi-ok`、`v10-detected`、`foreign-blob-proven`（仅同机不同用户且已确证时）。
- 用户/机器归属改为规范化比较（域\用户、机器名大小写不敏感；有 SID 比 SID），`EXAMPLE-PC\example` 与 `example-pc\example` 判为同一用户，不再误报。
- 诊断仅输出路径/大小/条目/前缀类型/Local State 是否存在与 encrypted_key 长度和 DPAPI 前缀/owner 对比，不含密文、明文、encrypted_key 值或 SID 原文。

# 0.8.48

- 修复 macOS：桌面密钥在 darwin 上一律报 `platform-unsupported` —— 现在真正实现 macOS 解密链路（纯 Node：`security find-generic-password` 取 safeStorage 主密钥 → PBKDF2-SHA1(`saltysalt`, 1003, 128bit) → AES-128-CBC(IV=16×0x20) → 去 PKCS#7），依据 Electron 33 与 Chromium 130 源码。
- 修掉错误归因：`platform-unsupported` 不再被解释成「服务端不在那台 Windows 上」；darwin 失败按钥匙串真实原因给码（`mac-keychain-item-missing` / `mac-keychain-denied` / `mac-keychain-no-session` / `mac-keychain-timeout` / `mac-keychain-tool-missing` / `mac-keychain-error` / `mac-key-mismatch` / `mac-ciphertext-truncated` / `mac-unsupported-format`）。
- 修掉 `aclReadable:false` 的误判：非 Windows 平台改用真实可读性 + uid 判定（macOS 上 mode=600 且同用户应判为可读），不再拿 Windows ACL 口径套 POSIX。
- 安全边界不变：明文只留内存（TTL + 上限），不写回 `~/.deva`、不进插件状态、不进日志、不回前端；插件侧 Key 优先，手填可覆盖；账号级 `state.user` 凭据作用域保持（换 Profile/重启仍可读）。

# 0.8.47

- 修复 0.8.46 在 Windows 上「读到了桌面 secrets.json、条目也对，但解密仍报 dpapi-failed」：解码器现在**真的把 powershell.exe 与 pwsh.exe 都试到**（0.8.46 在第一个变体非 ENOENT 失败就 break，pwsh 永远轮不到），并按运行时自适应程序集（PS5.1 用 `System.Security`，PS7 用 `System.Security.Cryptography.ProtectedData`）。
- stdout 只接受可校验的 base64（去 BOM/CR/噪声行）；输出被污染算独立原因码 `decrypt-output-invalid`，不再静默解成乱码或误报 dpapi-failed。
- 新增 DPAPI 自检（固定假字符串 protect→unprotect 往返，不碰用户密文），采集服务端进程身份、容器/WSL 检测、PowerShell 变体与版本、程序集/语言模式、往返结果；把「工具链坏了」与「密文属于别的用户/机器」彻底分开。
- 原因码细化：`decrypt-tool-missing` / `decrypt-assembly-unavailable` / `decrypt-language-mode-restricted` / `decrypt-output-invalid` / `decrypt-roundtrip-failed` / `dpapi-foreign-blob` / `ciphertext-invalid` / `platform-unsupported`；stderr 脱敏后只进诊断。
- 模型页与 401 报错按三类失败给不同下一步：工具链不可用（说缺什么）、自检成功但该密文解不开（明确「不是当前 Studio 进程这个 Windows 用户/机器存的，Studio 内部绕不过去」）、都没保存（维持原文案）。
- 「获取模型列表」结果新增 `authProbe`：列表请求不带 Authorization 时明确说「列表 200 不代表对话可用」；同一凭据在 `chat/completions` 被拒时单独给出结论。页面同步显示，不再把「能拉模型」当成凭据可用的证明。

# 0.8.46

- 无可用 Key 时把可操作原因（路径/结构/条目/原因码）直接放状态行，不再只藏在折叠诊断里。

# 0.8.45

- Key 输入框占位改短（只显示「已设置」），完整来源仍写在状态行，避免窄屏截断；无其它行为变化。

# 0.8.44

- 自定义模型 401 的根因修复：Windows 下桌面端已保存的 Key 现在由插件**只读**取用（`~/.deva/secrets.json`，按需 DPAPI 解密，明文只留内存、不落盘、不进日志、不回前端），用户不必两端各填一遍；插件侧显式保存的 Key 仍优先。
- 修掉「Studio 保存过、重开就丢」：插件凭据从 `state.profile`（userId + 会话 Profile）改为 `state.user`（账号级）；旧 Profile 作用域的记录读到后自动迁移。
- 模型页显示密钥来源（已设置（插件）/ 已设置（桌面端 Secrets，只读）/ 未设置），只显示状态不显示值；未设置时区分「没保存」「保存了读不回」「桌面有但解不开」，并给出 secrets.json 确切路径、是否存在、大小/结构、原因码。
- 401 报错改为按来源给下一步：桌面只读 Key 被拒 → 桌面端更新或手动覆盖；插件 Key 被拒 → Studio 侧更新；都没有 → 说明两端都查过以及桌面文件的实际状态。

# 0.8.43

- 零候选直接显示实际配置路径、缺失/解析错误、提供方与模型计数及重试，不再只藏在折叠诊断中。

# 0.8.42

- 记录实际直连请求序列化后的模型名和强度（缺省标为 omitted），不记录消息、请求头或凭据；采集失败不影响推理。

# 0.8.41

- 分开记录普通候选按钮和折叠原生 select 的几何信息，增加 bottom 字段，避免把折叠 select 当成列表不可见。
- 服务端日志版本从包清单读取；客户端下发版本从模块元数据识别，不依赖已移除的正文版本号。

# 0.8.40

- Studio 会话模型选择器改为展示桌面已启用模型与远端 `/models` 的去重目录，复用管理员批准与服务端凭据规则，远端失败保留本地项。
- “Agent 默认模型”跟随桌面/身份默认；选择具体模型只固定当前会话，运行时按对应 provider 路由，不再忽略会话选择。兼容旧 `deva-direct` 会话。
- 导航仍为“模型”，版本不出现在正文；不改桌面默认，不另存模型配置真源。

# 0.8.39

- 导航只显示视图名，主状态行不再显示版本。
- 增加管理员批准路径、完整地址复制与追加JSON说明；不自动批准、不改变网络策略。

# 0.8.38

- 获取模型列表一次读取桌面配置并刷新远端，合并去重；远端失败保留本地候选。
- 候选以普通按钮展示，原生选择器保留在折叠区。顶部保留版本、计数、阶段与失败摘要。

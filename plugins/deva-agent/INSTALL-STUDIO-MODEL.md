# 模型配置与故障排查

入口：Agent 管理 → Deva → 设置 → 模型。安装和升级见 [安装指南](INSTALL.md)；版本以插件 package.json / plugin.json 为准。

## 配置所有者与路径

保存授权与实际网络请求分离。未显式配置所有者时，只有宿主 PluginContext.identity.userId 与当前 RunContext.identity.userId 相同的账号可以自动保存，并且根必须是 os.homedir()/.deva、真实路径一致、目录与 config.json 不为符号链接、文件无硬链接。其他目录不能自动放行。显式 sharedDevaUserId 始终优先，不允许激活账号绕过它。宿主未提供激活账号时保持拒绝，并显示缺失原因。远程账号不能仅凭知道路径获得权限。

路径优先级 sharedDevaHome → Studio 进程 DEVA_HOME → os.homedir()/.deva；Windows 的 homedir 通常来自 USERPROFILE。DEVA_HOME 指向其他目录时需管理员显式指定所有者。远程 Linux Studio 不会读取另一台 Windows 的文件。

被拦提示列出实际 userId、sharedDevaUserId（unset 表示未配置）及 activationUserId。管理员确认账号与路径后在 Studio 插件配置中设置 sharedDevaUserId，保存配置，关闭并重新打开模型页。不知道账号时以页面返回值为准；缺失时说明宿主未提供，不能猜 1。实际直连本机、内网或 HTTP 地址另需把完整地址加入 modelTrustedBases。保存模型本身无需批准此地址。运行授权与网络策略保持不变；API Key 在服务端按账号存储（兼容旧 Profile 凭据），页面只收到 hasApiKey，桌面密文不会导出。

## 保存与默认模型

新增 Chat Completions 提供方时填写 Base URL、模型名及所需 Key；可获取模型列表后选择，也可手填。点击「保存所选模型并设为默认」或底部保存按钮。成功读回后才清空 Key 草稿，失败保留草稿。不会把 Key 写入日志或 config.json。

默认路由先解析当前身份 personas/<id>.md 的 model，再使用 config 的 activeModelId。会话选择具体模型可固定当前会话；不要把身份绑定、会话选择与全局默认混同。请求由插件直连 Base URL + /chat/completions；127.0.0.1 指 Studio 服务所在机器。

**同时编辑限制**：桌面进程缓存配置，并可能整份写回 config.json，覆盖插件保存的新值。使用插件编辑时先退出独立 Deva 桌面应用，保留 Studio 运行。仅立即读回不能保证未来不被另一进程覆盖。

保存失败时检查页面错误、save-model-selection 的 HTTP 状态，以及 get-model-selection 的 desktopWriteRequired、desktopWriteMessage、desktopConfigPath。不要导出包含 Key 的请求体。正确所有者字段是 sharedDevaUserId；网络批准不授予文件写权限。

Windows 可在 Studio 服务所在账号下核对实际配置路径与修改时间；若设置了 sharedDevaHome 或 DEVA_HOME，下面的路径需相应替换：

```powershell
$file = Join-Path $env:USERPROFILE '.deva/config.json'
Get-Item $file | Select-Object FullName,LastWriteTimeUtc,Length
$c = Get-Content $file -Raw | ConvertFrom-Json
$c.models.activeModelId
$c.models.activeEffort
$c.models.providers | Where-Object enabled | Select-Object id,name,apiHost
```

无改动保存是幂等操作，mtime 不一定变化。若提示保存后读回不一致，退出独立桌面端并重试；重开仍丢失时检查是否有其他进程重写 config。

## 管理员批准模型地址

管理员在当前 PowerShell 进程设置 STUDIO_API_TOKEN，不放命令参数或提交。将下面的 Studio 地址和模型 Base URL 换成实际值：

```powershell
node .\package\scripts\approve-model-base.mjs "http://localhost:3000" "http://127.0.0.1:7863/v1"
Remove-Item Env:STUDIO_API_TOKEN
```

脚本经官方 GET /api/studio/plugins → PATCH /api/studio/plugins/deva 写入合并后的 modelTrustedBases，并 GET 读回校验；保留其他配置，使用 revision 防并发覆盖。拒绝通配、带认证信息/查询/片段的地址，只批准完整规范化 URL。403 表示当前 token 不是有权管理员，没有伪造批准。不自动设置 owner，也不收集模型 Key。成功输出 approvedBase 和 revisionBefore/revisionAfter。此操作只证明批准已生效，不代表网络端口连通。

也可在 Studio 插件 Deva 配置中保留原数组并加入：

```json
{"modelTrustedBases":["http://127.0.0.1:7863/v1"]}
```

本机单用户账号无需再专门配置 sharedDevaUserId；自定义 sharedDevaHome、其他 OS 用户或管理员显式 owner 场景仍按提示设置正确账号，不能自动信任任意目录。

批准后重开模型页；needsNetworkApproval 应消失。批准仅允许访问完整地址，不代表端口可达或 Key 有效。Windows 可用 Test-NetConnection 检查监听；模型可用性仍以实际对话结果为准。上游拒绝所选强度时，在页面选择该提供方支持的值。

## 从供应商获取模型及长度

请求为 `GET {规范化 Base URL}/models`，有凭据时使用 `Authorization: Bearer`。表单新填 Key 只发往插件服务端并用于本次请求，获取操作不保存 Key；点击保存才按既有方式保存到当前账号的服务端凭据。已有 Key 由服务端按相同 provider + Base URL 读取，前端只见「已设置」。不同地址、不同账号不能复用原 Key。错误不回传上游正文，避免上游回显凭据；模型 ID 回显当前 Key 时整批拒绝。无自动跳转，响应上限 2 MiB，获取超时 15 秒。

支持 `{data:[{id,...}]}` 与裸数组。仅接受实际返回的正安全整数，忽略未知字段、无效条目和重复 ID：

| 返回字段 | 表单/桌面记录 | 含义 |
| --- | --- | --- |
| context_length / max_model_len / context_window / top_provider.context_length（按序取首个有效值） | contextWindow | 上下文总长度 |
| max_output_tokens / max_completion_tokens / top_provider.max_completion_tokens | maxOutput | 最大输出长度 |
| max_input_tokens | maxInput | 最大输入长度，不等同总上下文 |

OpenAI 官方 `/models` 的标准响应只提供基本模型信息，不保证长度；OpenRouter 的模型目录有 `context_length` 和 `top_provider` 等元数据。兼容代理是否透传这些字段，以该地址实测返回为准。缺失时显示「未提供，可手动填写」，不会按模型名查表或猜数值。切换模型或修改地址会清掉旧的长度草稿；手动填写仍可保存。长度仅用于本插件展示和记录，不增加/更改 `/chat/completions` 的 `max_tokens`、`max_completion_tokens` 或其他负载字段。

网络边界不变：公网 HTTPS 在通过 DNS 公网地址检查后可请求；本机/内网/HTTP 需管理员将**完整 Base URL** 精确加入 `modelTrustedBases`，沿用上方批准脚本和配置位置。`/models` 与 `/chat/completions` 共用同一批准项，不需另加 `/models`，不允许通配。只读桌面配置依旧免网络批准。401/403 明确报 Key/权限错误，404 提示检查 Base URL 或手填，超时/非 JSON 明确报错；空数组显示空列表，不当作成功选中模型。

获取后可过滤并选择模型，有长度则回填，没有则手填。保存后重开页面，核对模型、长度与 hasApiKey。身份绑定仍优先于全局默认。

## 配置来源与密钥诊断

打开模型页，先核对桌面默认模型下拉和读取诊断，再点「获取模型列表」。该按钮重新读取桌面配置；「刷新远端模型列表」才发起网络请求。无 Key 或远端失败仍可选择已有模型并保存。

Windows 请比较桌面与 Studio 进程的 DEVA_HOME，以及运行账号的用户目录。若 Studio 在另一机器，默认 ~/.deva 指的是 Studio 服务器，无法读取 Windows 本地配置；必须使用在该设备运行的宿主或明确配置其可访问的 sharedDevaHome。核对页面 path、exists、stat、providerCount、modelCount；不存在、权限拒绝或 JSON 错误均按页面诊断处理，不要提交 secrets.json 或 API Key。同一 OS 用户、同一台机器上，插件会在服务端按需只读解密桌面 `secrets.json` 里同一 provider 的密文（Windows DPAPI CurrentUser；明文只在内存、不写回、不进日志、不回前端），因此桌面端存过的 Key 不必在 Studio 再填一遍。跨用户/跨机器仍不可解，页面会给出原因码（`dpapi-failed` 等）与确切路径；此时手填即可。

### Windows safeStorage v10

Windows 上 Electron safeStorage 使用 `v10` + AES-256-GCM，AES 密钥由 DPAPI 保护后放在 `<userData>/Local State` 的 `os_crypt.encrypted_key`（base64 带 `DPAPI` 前缀）。插件按两层解密；诊断字段：

- `decryptCode=local-state-missing`：找不到 Local State（`%APPDATA%\<App>\Local State` 等候选）→ 确认桌面端启动过、Studio 与桌面同一 Windows 用户；
- `encrypted-key-invalid`：`os_crypt.encrypted_key` 缺失/不是 DPAPI 格式；
- `key-unprotect-failed`：DPAPI 解不开该密钥（用户/机器或文件损坏）；
- `gcm-auth-failed`：v10 载荷 GCM 校验失败（Local State 密钥与密文不匹配，桌面端重装常导致）；
- `blob-not-dpapi`：密文既不是 v10 也不是合法 DPAPI blob（`0x80131501` 参数无效属于这一类的表现，**不代表**跨用户）；
- `foreign-blob-proven`：仅当同一台机器、不同 Windows 用户被规范化确证时才出现。

`aclReadable`/`fileOwner` 按真实可读性与规范化 owner 判定；`EXAMPLE-PC\example` 与 `example-pc\example` 视为同一用户。

### macOS Keychain

macOS 上插件现在能直接从 Keychain 取 Electron safeStorage 主密钥解密 `~/.deva/secrets.json`（`v10` + AES-128-CBC）。看不出来源时按 `decryptCode` 处理：

1. `mac-keychain-item-missing`：钥匙串里没有 `<App> Safe Storage` 条目（桌面端被重装/换签名，或应用名不同）→ 在桌面端重新保存一次 Key，或在模型页手填一次。
2. `mac-keychain-denied` / `mac-keychain-no-session` / `mac-keychain-timeout`：keychain 需要授权但无法弹框（Studio 可能跑在无图形会话的守护进程里）→ 在已登录的桌面会话里打开 Studio 并在系统提示中允许访问，或手填一次。
3. `mac-key-mismatch`：钥匙串里的密钥与这份密文不匹配（桌面端重装后生成了新 Safe Storage 密钥）→ 桌面端重新保存该 Key。
4. `platform-unsupported`：Studio 服务端既不是 Windows 也不是 macOS（例如 Linux 容器），跨平台不可解 → 手填一次。

### Windows 工具链

**`decrypt-assembly-unavailable` / `decrypt-language-mode-restricted` / `decrypt-tool-missing` / `decrypt-roundtrip-failed` / `decrypt-output-invalid`**：Studio 所在 Windows 机器上的 PowerShell/DPAPI 工具链有问题（缺程序集、Constrained Language、或被组策略限制）。这是**环境问题**，不是 Key 无效；管理员修好 PowerShell 5.1 或 7 后可重试。

跨用户、跨机器或跨平台的密文可能无法解密；在模型页手动填写 Key，或在同机同账号的桌面端重新保存。

「获取模型列表」成功不代表对话可用：列表请求在没有 Key 时**不带 Authorization**，有的网关允许匿名列清单。页面会显示 `authProbe` 结论；以 `chat/completions` 的结果为准。

## 页面加载与只读诊断

模型页路由为 /#/studio/plugin-agent-settings/deva/model。升级后重新进入该页面；旧内容或空白页需检查宿主 iframe/模块加载错误。插件脚本尚未执行时无法控制 iframe 正文。

模型 RPC 保留 HTTP 状态与错误码；配置路径、条数和错误由服务端返回，不将未知计数当成零。

只读命令行（不依赖页面）：`node scripts/list-desktop-models.mjs --studio http://127.0.0.1:8648`。认证从 STUDIO_TOKEN 环境变量读取，勿把凭据写命令参数或日志。支持 STUDIO_PROFILE。`--config` 指定实际文件；默认沿用插件路径解析。仅调用 get-model-selection，不调用保存/远端模型刷新。若使用现有认证 MCP 传输，可将刚收到的完整 JSON 响应送入 `--rpc-stdin`；此模式不是脚本自行联网，输出不应声称它自行完成了 HTTP 请求。两种模式均独立读取本地配置并打印 provider/model 引用，不输出Key。

## 按需生产分发包

在仓库根执行 `npm --prefix plugins/deva-agent run package:artifact`。产物固定为 `out/artifacts/studio-plugin-deva.tgz` 和同名 `.sha256`；版本以插件 `package.json` / 包内清单为准。旧分发包会被覆盖，插件根的旧版本 tgz 会被清理。普通 test、harness、dev 不生成分发包。历史 ref 安装器中的 npm pack 属于显式安装时的隔离中间步骤，不是发布入口。

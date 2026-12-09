# Deva Agent 安装、更新和回滚

Git 推送与镜像更新不会自动替另一台 Studio 安装插件；请使用目标服务端可访问的已解包目录升级。

**Studio 不支持把源码 bundle 或 `.tgz` 直接上传、导入为插件。** 安装入口是「插件中心」或管理 API：把**已解包的成品目录放到 Studio 服务端**，让 Studio 从其绝对路径复制和注册。Git bundle 能恢复源码，不是即装即用的离线安装包。

插件 ID `deva`，Agent ID `plugin:deva/deva`。Windows 请看 [INSTALL-WINDOWS.md](INSTALL-WINDOWS.md)。

## 1. Studio 实际支持哪些入口

| 入口 | 前置条件和格式 |
| --- | --- |
| 插件中心 → 安装插件 | 使用 Studio 超级管理员账号登录，填写服务端成品目录并确认信任；浏览器所在机器的路径不等于 Studio 服务器路径。 |
| 服务端绝对目录（UI 或 API） | 目录包含同版本的 package.json、plugin.json、client/server 入口及依赖文件。宿主复制目录，不代跑 npm build/install；容器内需使用挂载目录的绝对路径。 |
| npm registry | 宿主要求精确版本；本插件 private=true，不使用公共 npm 源安装。 |
| Git / 插件市场 | 本插件位于 monorepo 子目录，不把本仓库 URL、SSH 地址、tag URL 或子目录 URL 直接作为安装源。 |
| CLI / 开发模式 | create/link/list/dev/unlink 管理开发项目；link 后仍需信任并启用。无通用 plugins install <tgz> 命令。 |

依据：[Studio 安装手册](https://github.com/EKKOLearnAI/ekko-studio/blob/v0.8.30/docs/plugins.md)、[installer.ts:13–76](https://github.com/EKKOLearnAI/ekko-studio/blob/v0.8.30/packages/server/src/modules/studio/services/plugins/installer.ts#L13-L76)、[manager.ts:91–177](https://github.com/EKKOLearnAI/ekko-studio/blob/v0.8.30/packages/server/src/modules/studio/services/plugins/manager.ts#L91-L177)、[GitHub 解析源码](https://github.com/EKKOLearnAI/ekko-studio/blob/v0.8.30/packages/server/src/modules/studio/services/plugins/source.ts)。

## 2. 联网构建，再安装成品

在仓库根准备 Node ≥20、npm 和 tar，按需打包。Studio 服务必须已启动且可由管理员登录；远程部署需将包传到服务端解包。

```bash
npm --prefix plugins/deva-agent run package:artifact
(cd out/artifacts && sha256sum -c studio-plugin-deva.tgz.sha256)
OUT="$PWD/out/agent-tmp/deva-agent-package"
mkdir -p "$OUT"
tar -xzf out/artifacts/studio-plugin-deva.tgz -C "$OUT"
test -f "$OUT/package/plugin.json"
printf '%s\n' "$OUT/package"
```

固定包会覆盖旧包；版本查看包内 package.json / plugin.json。上述步骤只准备安装来源，不注册插件。

**UI 安装**：目标 Studio → 插件中心 → 安装插件 → 填解包的目录 → 信任 → 安装 → 启用。更新已有同 ID 插件时在详情里选升级，不用当作首装再安装。

**用仓库脚本调官方 API**：在含 `plugins/deva-agent/scripts/install-deva-agent.mjs` 的仓库根执行，`OUT` 可以指向上述目录。地址是目标 Studio 的 HTTPS origin（仅 loopback 可为 HTTP），密码在终端输入，不进入日志：

```bash
set +x
export STUDIO_URL=http://127.0.0.1:8648
SOURCE="$OUT/package"
read -rsp '目标 Studio 超管密码: ' STUDIO_ADMIN_PASSWORD; printf '\n'
export STUDIO_ADMIN_PASSWORD
node plugins/deva-agent/scripts/install-deva-agent.mjs --username admin --password-env STUDIO_ADMIN_PASSWORD --package "$SOURCE" &&
node plugins/deva-agent/scripts/install-deva-agent.mjs --username admin --password-env STUDIO_ADMIN_PASSWORD --package "$SOURCE" --check
unset STUDIO_ADMIN_PASSWORD
```

已有目标 Studio 超管的 Bearer 时可用环境变量 `STUDIO_API_TOKEN`，省略 username/password 参数。脚本 `--package` 跳过 Git、npm、tar 构建，但 **仍通过 Studio HTTP API 安装，不会直接写 registry**（`plugins/deva-agent/scripts/install-deva-agent.mjs:77–90,120–160,169–213,226–247`）。

管理 API 使用 `GET /api/studio/plugins` 取 registry revision；`POST /api/studio/plugins/install` JSON 传 `source`（绝对目录）、最新 `revision`、`trusted:true`、`expectedVersion`；覆盖已有插件带 `pluginId:"deva"`。新装默认 disabled，`PATCH /api/studio/plugins/deva` 传最新 revision 与 `enabled:true`，再 GET 验证 `version`、`active`、`enabled=true`。不可用普通 Agent 运行令牌替代超管。插件详情/管理 API 负责注册、启停与回滚，不要手工写 `state.json`。

## 3. 离线安装条件

已运行的 Studio 可从服务端本地成品目录安装。需要可访问的管理 API、超级管理员凭据和目录权限；单个 bundle/tgz 不包含 Studio 服务。源码构建还需要 Git、Node、npm、tar 及依赖。将包或已解包目录转运到目标机，不复制现用 registry、账号库或整个配置目录。模型和 MCP 的网络可用性需分别检查。

## 4. 首次配置

打开「Agent 管理 → Deva → 设置」。默认用 Studio 当前会话模型，或录入该账号/Profile 的自定义模型 Base URL（OpenAI 兼容）和 Key；**本机/内网/HTTP 地址先经目标管理员批准**。MCP 需要在目标机逐项配置、启用和测试；插件 MCP 合并规则见 [MCP 配置](docs/MCP-MERGED.md)，不复制未审阅的旧机凭据。身份从宿主运行账号的 `~/.deva/personas` 读取，仅迁移审阅过的身份 Markdown 与必要非密钥字段；会话、模型凭据、历史和权限不随包。设置页顶部标题由 Studio 宿主渲染（「Agent 管理 / Deva」），不在本插件交付范围内，也不改 Studio 部署目录。

## 5. 更新、回滚与排错

本次插件从独立编号 **0.8.60** 切换为跟随 Deva 的 **0.1.18**，SDK 仍为 1.0.0、Studio 兼容基线仍为 0.8.39。这是编号策略调整，不是回滚到旧源码，也不迁移插件数据。
由于数字变小，不要依赖宿主的“发现更高版本”提示。按上面的本地成品安装方式显式替换同 ID 插件；仓库安装脚本以版本是否相等判断是否替换，并传入 `pluginId: "deva"` / `expectedVersion: "0.1.18"`。完成后用 `--check` 核实实际安装版本和启用状态，刷新页面。这里不承诺具体 Studio 版本的自动升级界面会接受此编号切换。

Studio 0.8.39 使用 API v1、同源 `plugin-frame.html`、`studio.plugin.init` 和 `rpc` 桥。
Deva 0.8.57 保留本轮 `permissionMode`。单聊要逐次确认高风险操作，请在宿主选择 `ask`。

升级前备份注册表 `plugins/global/state.json` 与该插件记录的 `directory` 全目录。
若记录有 `developmentDirectory`，先通过上述 PATCH 接口传 `action:"stop-development"`
及刚读取的 revision 停止源码监听，再编辑、测试和安装，避免未验证的中间代码自动热载。
此操作保留当前运行副本；随后正式安装得到独立副本，若需要恢复开发监听，再在插件中心启用开发链接。
回滚优先用宿主 `action:"rollback"`；也可将备份副本作为脚本 `--package` 的来源重新安装并 `--check`。
`state.json` 备份用于灾难恢复，不应在宿主运行时直接覆盖，以免回退其它插件的并发修改。

联网更新：在来源仓库将 `NEXT` 设为实际已发布的新 tag，使用上面的目标 Studio 超管凭据；以下采用 Bearer 环境变量。保留旧 tag 或旧成品。

```bash
git fetch origin tag "$NEXT" &&
node plugins/deva-agent/scripts/install-deva-agent.mjs --ref "$NEXT" &&
node plugins/deva-agent/scripts/install-deva-agent.mjs --ref "$NEXT" --check
```

不联网或不想在宿主构建：传送新成品、解包、改用 `--package` 安装并检查。真正跨版本写入提高 revision，同版检查不提高；保留上一版可用时以旧 ref 回滚，示例：

```bash
OLD='已保留的可信旧版本ref'
node plugins/deva-agent/scripts/install-deva-agent.mjs --rollback --ref "$OLD" &&
node plugins/deva-agent/scripts/install-deva-agent.mjs --check --ref "$OLD"
```

也可在插件详情使用宿主「回滚」。API 是 `PATCH /api/studio/plugins/deva` 传 `action:"rollback"` 和最新 revision；没有保留副本时重新安装可信旧包。回滚的是安装版本，不是 Profile、凭据或用户数据；卸载前先备份，并从 UI/官方 PATCH 操作，不直接删注册表。

401/403 查登录和角色；409 重新取 revision，不覆盖状态；版本不符核对两份 manifest 和 expectedVersion；查插件日志 `GET /api/studio/plugins/deva/logs`（超级管理员），或目标实例 `HERMES_WEB_UI_HOME/plugins/global/logs/`；前端仍见旧静态资源时硬刷新。不要把「重载」当成取新版本，或把模型 API 401 当插件安装失败。

## 按需生产分发包

在仓库根执行 `npm --prefix plugins/deva-agent run package:artifact`。产物固定为 `out/artifacts/studio-plugin-deva.tgz` 和同名 `.sha256`；版本以插件 `package.json` / 包内清单为准。旧分发包会被覆盖，插件根的旧版本 tgz 会被清理。普通 test、harness、dev 不生成分发包。历史 ref 安装器中的 npm pack 属于显式安装时的隔离中间步骤，不是发布入口。

Deva 0.8.57 同步 Studio 0.8.36 官方 SDK，声明 Global 会话支持逐轮切换模型及推理强度；无需迁移插件存储。

当前 Deva 0.1.18 保留原插件 0.8.60 引入的 Studio 0.8.39 官方 SDK 与宿主指南。页面脚本与发送前钩子为宿主可选能力，本插件继续使用现有 Agent 和设置页接口，无需迁移插件存储。

# 设置页入口与宿主边界

manifest 声明 identity、mcp、skills、model、memory 五个 agent-settings 页，路由为 `/studio/plugin-agent-settings/deva/<viewId>`。client.mjs 的 mountContent 分派到对应页面，没有独立通用页。

- 身份：默认/会话选择、身份新增与编辑；写入需要配置所有者权限。
- 模型：提供方、身份绑定、密钥与网络批准；API Key 只回显状态。
- MCP：服务配置、启停、连接测试与工具列表。
- 技能：目录注册、正文、支持文件读取与启停；写入限制由宿主决定。
- 记忆：全局/角色/项目条目在同一列表展示，同页编辑与删除。

页面外层的「Agent 管理 / Deva」标题和返回入口由 Studio 宿主控制。插件不能通过 manifest 开关移除宿主外壳，也不向 parent DOM 注入覆盖。

信任、升级与回滚的操作边界见 [插件管理](STUDIO-MANAGEMENT-EVIDENCE.md)。

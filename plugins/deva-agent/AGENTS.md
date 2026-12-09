# 插件开发指引

先读 README.md、docs/ARCHITECTURE.md、docs/STUDIO_CTX.md、docs/STUDIO_RETURNS.md、
docs/FIELD_REFERENCE.md、docs/HOST_API.md、docs/DEVELOPMENT.md 和 docs/CONTRACTS.md。
精确宿主类型见 sdk/src/index.ts 及其导出的模块；可选 JSON 字段不用时省略，不传 undefined。

- 跨边界及持久化数据结构声明在 contracts/plugin.json，写清每个字段及操作的含义。
- 使用契约校验实际输入、输出和存储，不在 handler 中另定义未登记的公开结构。
- 数据结构变化时直接修改相关 Markdown 和字段说明，解释默认值及兼容/迁移行为，并补充测试。
- 文档可直接编辑，与代码一起提交；无需生成命令或修改哈希记录。
- 完成前运行 npm run harness:check 和 npm test；存在 build 时也运行它。
- 宿主指南由 Studio 维护；升级 SDK 时一起更新，不修改宿主类型来绕过契约。
- 使用真实 run.identity 分区数据；登记资源清理并响应 signal。
- UI、工具及 Agent 使用已声明的 Studio 通道；不依赖宿主源码、数据库或登录凭证。
- 临时文件、测试日志、依赖缓存及隔离测试目录统一放仓库根 `out/agent-tmp/`，不再写入 `.tmp/`；测试进程的 `TMPDIR` 也设为该目录下的隔离子目录。临时产物不提交，验收结论整理到插件 `docs/`。
- 测试与提交检查完成后，按 `docs/DEVELOPMENT.md` 的发布流程提交并推送 `develop-agent`；验收受阻或失败的项目如实保留，不以推送成功代替功能验收。

- 新版插件必须在 manifest.i18n 中为 PLUGIN_LOCALES 列出的每种语言提供名称、描述和页面标题；只有显式注册 `navigation.main`/`navigation.settings` 时才需要对应的导航标题，不注册导航就省略 `navigation`（本插件不注册主导航快捷入口）。界面按 ctx.locale 国际化，保留 fallback 字符串及稳定 ID，升级 SDK 时补齐翻译。

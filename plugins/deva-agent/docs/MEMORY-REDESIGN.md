# 记忆页统一列表

入口：Studio → Agent 管理 → Deva → 记忆；manifest view id=`memory`，slot=`agent-settings`。

## 行为与兼容

- 一个 list 请求（省略 scope）返回全部可用层，每条带 scope/scopeLabel，按全局、当前角色、当前项目顺序展示，各层内部保持文件原顺序。
- 每行显示标题、作用域、最多两行正文预览，只保留「编辑」文字操作。页头新增；新增/编辑均在同页。编辑已有条目不能改变 scope；新增可选 scope。删除需确认，失败保留草稿与可见错误。
- 旧账号数据保留提示收进「旧记忆数据」展开项，不删除提示或旧数据。
- 无作用域切换 tab、分组标题、多层卡片。共用宿主明暗主题和既有设置页控件。
- 文件仍为 `~/.deva/memory.json`、`~/.deva/personas/memory/<personaId>.json`、`~/.deva/projects/<key>/memory.json`；`deva` 角色沿用既有 `general` 文件别名。合并仅发生于返回值，不写合并副本。
- scoped list 保持兼容；save/delete 必须提供 scope 并校验 ID。写入受 owner 检查、32/128 RPC 门禁、原子写与损坏保护约束。全部可用层中任一层损坏时整体列表明确报错，不伪装成空列表或不完整成功。

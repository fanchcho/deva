# 可选桌面集成

此目录属于 CLI 的互操作支持，不会自动修改或启动桌面。`develop-cli` 除 `apps/cli/` 外与上游 main 一致。

- `cli-bridge.ts`：供外部 Electron 主进程接入的本地存储服务，复用上游桌面会话与记忆模块。必须传入真实的 historyLocked 检查，关闭时调用返回的清理函数。
- `data-home-lock.ts`：供外部进程参与 CLI 数据目录锁协议。必须在读取数据或缓存前取得锁，在退出时释放；不要只在单次 HTTP 请求期间持锁。

原版 main 未挂接上述入口，无法直接使用 `--desktop-live`；离线写入前需退出桌面，包括托盘进程。
Python CLI 本身不需要 Node/Electron。这里的 TypeScript 仅供源码集成和互操作测试，不随 Python wheel 安装。
测试通过 CLI 自有 Node 加载器调用上游存储模块及可选桥，不代表原版桌面已启用在线桥或互斥锁。

# Deva Python CLI

独立 Python Agent 首版，Python 3.11+，运行时无第三方依赖，不需要 Electron、Node 或已运行的 Deva 服务。
沿用桌面版的模型 → 工具 → 结果回灌流程及工具名称，独立保存 CLI 会话。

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

## 首版能力与边界

- OpenAI 兼容 Chat Completions，支持多次工具调用，当前使用非流式响应。
- `read_file`、`list_dir`、`write_file`、`edit_file`、`run_command`；工具返回文本最多 24,000 字符。
- 文件工具拒绝越出 workspace 的路径（包括符号链接）。Shell 命令以 workspace 为工作目录，**不是沙箱**；批准后可访问进程拥有权限的资源。命令输出当前在内存中收集，避免运行无限输出的命令。
- 默认逐次确认写入和命令；非交互输入默认拒绝这些操作，`--yes` 显式授权。
- 自动读取 workspace 根目录 `AGENTS.md`；子目录规则需 Agent 按任务读取。
- 会话保存至 workspace 下 `.deva/cli/sessions/`，原子替换保存；同一会话不支持多个进程同时写入。
- 中断留下的未完成工具调用在恢复时标记为结果未知，不自动重放；已经发生的文件或命令副作用不会自动撤销。
- `--max-steps` 默认 20，达到上限报错并保存会话；接口错误退出码 1。`--timeout` 默认 120 秒，`--command-timeout` 默认 60 秒。
- POSIX 命令超时或中断会终止进程组；其他平台仅终止直接子进程。

尚未迁移：桌面会话导入、Anthropic/Responses 原生协议、流式输出、MCP、Skills、记忆管理、子智能体、自动压缩、检查点回滚、浏览器和定时任务。长对话超过模型上下文时会报告接口错误，需要新建会话。

## 验证

仓库根目录运行，无需模型密钥：

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=apps/cli python3 -m unittest discover -s apps/cli/tests -v
```

测试通过本地 HTTP 模型夹具覆盖真实 CLI 子进程、工具调用回灌、会话恢复、拒绝操作、路径越界、命令超时、步数限制和接口错误。临时夹具位于仓库 `out/agent-tmp/python-cli/`。

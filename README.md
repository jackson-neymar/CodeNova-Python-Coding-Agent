# CodeNova

> 面向真实代码仓库的通用 Coding Agent：理解代码、定位问题、执行修改，并通过测试形成验证闭环。

CodeNova 是一个以终端为主要交互界面的仓库级编程助手。它将符号索引、代码图检索、文件与 Shell 工具、权限控制、上下文管理和可恢复运行时整合在一起，让 Agent 能够在大型代码库中完成分析、开发、调试和代码审查任务。

## 核心能力

- **仓库智能检索**：结合 AST 符号图、BM25、Personalized PageRank、traceback 和测试关联定位相关代码。
- **Token 预算控制**：在有限上下文内优先返回高价值的函数、类、签名和符号关系。
- **代码操作闭环**：支持文件读取、搜索、编辑、Shell 命令执行，并将修改结果交给测试或静态检查验证。
- **多模型协议**：支持 Anthropic、OpenAI 和 OpenAI-compatible 服务。
- **上下文管理**：自动压缩长对话、限制工具结果占用，并支持手动整理上下文。
- **安全控制**：提供权限模式、规则系统、危险命令检测、路径约束和可选的系统级沙箱。
- **可恢复执行**：通过运行日志、检查点和会话记录保存执行状态，可查看或恢复历史工作。
- **扩展能力**：支持 MCP、Skills、生命周期 Hooks、子 Agent、Agent Team 和 Git Worktree。
- **多种入口**：提供交互式 TUI、非交互命令和远程 WebSocket 模式。

## 工作流程

```text
任务描述 / Issue / traceback
             │
             ▼
      仓库索引与相关代码检索
             │
             ▼
       Agent 分析与工具调用
             │
             ▼
        文件修改与命令执行
             │
             ▼
       测试 / lint / 类型检查
             │
             ▼
        结果总结与状态保存
```

## Repository Intelligence

主 Agent 在交互模式和非交互模式下默认拥有以下只读工具：

| 工具 | 用途 |
|---|---|
| `RepoSearch(query, max_tokens)` | 混合排序并返回 Token 预算内的关键源码片段 |
| `FindSymbol(name)` | 按名称或限定名查找模块、类、函数和方法 |
| `FindReferences(symbol)` | 查找调用、引用、导入和继承位置 |
| `GetDependencies(symbol, depth)` | 按指定深度展开符号的出向依赖关系 |
| `GetRepoMap(query, max_tokens)` | 生成与当前问题相关的仓库签名图和一跳关系 |

索引会按仓库复用，并根据文件路径、修改时间和大小判断源码是否变化。Python 代码通过标准库 AST 提取结构；JavaScript、TypeScript、Java、Go、Rust、C/C++、C#、Ruby 和 PHP 使用轻量定义提取作为回退方案。

## 环境要求

- Python 3.11+
- 推荐使用 [uv](https://docs.astral.sh/uv/) 管理环境
- 一个可用的 Anthropic、OpenAI 或 OpenAI-compatible 模型服务

## 安装

克隆仓库并进入项目目录：

```bash
git clone https://github.com/jackson-neymar/CodeNova-Python-Coding-Agent.git
cd CodeNova-Python-Coding-Agent
uv sync --dev
```

也可以使用 pip 进行可编辑安装：

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e .
```

## 配置

在项目目录或用户目录创建 `.codenova/config.yaml`：

```yaml
providers:
  - name: openai
    protocol: openai
    base_url: https://api.openai.com/v1
    model: YOUR_MODEL

permission_mode: default
```

通过环境变量提供密钥：

```bash
export OPENAI_API_KEY="YOUR_API_KEY"
```

Anthropic 服务可以改用 `protocol: anthropic` 和 `ANTHROPIC_API_KEY`；兼容 OpenAI API 的服务使用 `protocol: openai-compat`。也可以在 provider 中显式设置 `context_window`、`max_output_tokens` 和 `thinking`。

配置读取顺序如下，后面的配置会覆盖或扩展前面的配置：

1. `~/.codenova/config.yaml`
2. `<项目目录>/.codenova/config.yaml`
3. `<项目目录>/.codenova/config.local.yaml`

建议将本地密钥和仅供个人使用的配置放在 `config.local.yaml`，不要提交真实 API Key。

## 快速开始

启动交互式终端界面：

```bash
uv run codenova
```

直接执行一次任务并在标准输出中返回结果：

```bash
uv run codenova -p "定位当前测试失败的原因并修复"
```

以 NDJSON 事件流输出非交互任务：

```bash
uv run codenova -p "审查当前工作区改动" --output-format stream-json
```

启动远程模式，默认监听 `0.0.0.0:18888`：

```bash
uv run codenova --remote
```

可以通过 `--mode` 临时覆盖配置中的权限模式：

```bash
uv run codenova --mode acceptEdits
```

支持的模式包括：

| 模式 | 行为 |
|---|---|
| `default` | 自动允许只读操作，写文件和执行命令前询问 |
| `acceptEdits` | 自动允许读取和文件修改，执行命令前询问 |
| `plan` | 以分析和方案设计为主，写入与命令仍需确认 |
| `bypassPermissions` | 自动允许读取、写入和命令执行，请仅在可信环境使用 |

## 交互命令

在 TUI 中输入 `/help` 可以查看完整命令列表。常用命令包括：

| 命令 | 用途 |
|---|---|
| `/status` | 查看模型、上下文和当前会话状态 |
| `/plan` | 切换到 Plan 模式 |
| `/compact` | 手动压缩当前对话上下文 |
| `/session` | 新建、查看、恢复或删除会话 |
| `/rewind` | 回到之前的检查点 |
| `/memory` | 查看、编辑或清理记忆 |
| `/permission` | 查看或调整权限模式与规则 |
| `/sandbox` | 查看或切换沙箱设置 |
| `/mcp` | 查看 MCP 服务连接状态 |
| `/skill` | 查看和重新加载 Skills |
| `/worktree` | 创建、进入、退出或检查 Git Worktree |
| `/tasks` | 查看和管理后台 Agent 任务 |
| `/trace` | 查看 Agent 父子调用树 |

## MCP 配置

CodeNova 支持 stdio 和 HTTP 两类 MCP Server。下面是一个 stdio 配置示例：

```yaml
mcp_servers:
  - name: example
    command: npx
    args: ["-y", "@example/mcp-server"]
    env:
      EXAMPLE_TOKEN: "${EXAMPLE_TOKEN}"
```

HTTP Server 使用 `url` 和可选的 `headers`，同一个 Server 不能同时配置 `command` 与 `url`。

## 多 Agent 与 Worktree

在配置中启用子 Agent 和验证 Agent：

```yaml
enable_fork: true
enable_verification_agent: true
teammate_mode: in-process
enable_coordinator_mode: true

worktree:
  symlink_directories: [node_modules, .venv, vendor]
  stale_cleanup_interval: 3600
  stale_cutoff_hours: 24
```

子 Agent 可以执行独立的探索或验证任务；Agent Team 可以通过共享任务和邮箱协作。Git Worktree 为并行任务提供隔离工作区，并可复用体积较大的本地目录。

## 项目结构

```text
codenova/
├── repository/      # AST 符号索引、代码图、BM25 与图排序
├── context/         # Token 预算、工具结果裁剪与上下文压缩
├── runtime/         # 调度、运行日志、Checkpoint 与结果重放
├── permissions/     # 权限模式、规则、路径约束与危险操作检查
├── tools/           # 文件、Shell、仓库检索、Agent 与任务工具
├── commands/        # TUI 斜杠命令
├── agents/          # 子 Agent 定义、加载与追踪
├── teams/           # 多 Agent 协作、任务和消息系统
├── worktree/        # Git Worktree 创建、切换与清理
├── memory/          # 项目指令、会话记忆与自动提取
├── skills/          # Skill 加载、解析和执行
├── hooks/           # 生命周期 Hook 配置与执行
└── mcp/             # MCP 客户端与工具封装
```

Python 导入包和命令行入口统一使用 `codenova`，运行数据与项目配置保存在 `.codenova/`。

## 开发与测试

运行完整测试：

```bash
uv run pytest
```

只验证仓库智能检索：

```bash
uv run pytest tests/test_repository_intelligence.py
```

运行不调用外部 API 的 Runtime 微基准：

```bash
uv run python benchmarks/runtime_benchmark.py
```

## 安全提示

- 建议在版本控制清晰的工作区中运行 Agent，并在提交前审查 diff。
- 首次使用命令执行或文件写入能力时，优先选择 `default` 或 `acceptEdits` 模式。
- 只有在隔离且可信的环境中才使用 `bypassPermissions`。
- 不要提交 `.codenova/config.local.yaml`、API Key、会话记录或本地运行日志。
- Agent 的修改不能替代针对业务行为的人工审查和集成测试。

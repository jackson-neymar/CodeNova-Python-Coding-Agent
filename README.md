# 🧠 CodeNova · Harness²

> **让 Coding Agent 在完成任务的同时，用执行证据改进自己的工作方式。**

![Version](https://img.shields.io/badge/version-0.2.0-2563eb?style=flat-square)
![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)
![Harness²](https://img.shields.io/badge/Harness%C2%B2-P0%20%E2%80%93%20P2-8b5cf6?style=flat-square)
![Verification](https://img.shields.io/badge/Verification-Fixed%20Checks-16a34a?style=flat-square)
![Interface](https://img.shields.io/badge/Interface-TUI%20%7C%20CLI%20%7C%20Web-0891b2?style=flat-square)

CodeNova 是一个以 **Harness² 为核心设计亮点**的仓库级编程助手。在显式改进模式下，它通过 **Propose → Probe → Compose → Adopt**，在同一起点的独立副本中比较执行策略，把行为变化、验收结果和最终补丁关联起来。

**当前已实现：执行观测 → 隔离试跑 → 单轮策略改进 → 独立验收 → 补丁交付。** 跨任务经验库与自动失败触发仍在规划中。

[🧬 Harness² 设计](#harness-design) · [🔄 改进流程](#harness-flow) · [🚀 快速开始](#quick-start) · [🧪 Harness² 使用指南](#harness-guide) · [🗂️ 项目结构](#project-structure)

<a id="harness-design"></a>

## 🧬 核心设计：Harness²

Harness² 将“执行编码任务”和“改进执行方式”组织为两层职责。模型权重保持不变，当前改进对象是已审阅的提示词策略与仓库检索工具指导。

| 层次 | 负责什么 | CodeNova 实现 |
|---|---|---|
| 🛠️ **Execution Harness · 执行层** | 检索代码、调用工具、修改源码、运行检查 | `Agent`、仓库检索、工具注册表、权限与运行日志 |
| 🧬 **Improvement Harness · 改进层** | 提出策略、隔离试跑、比较证据、组合与采用 | `HarnessController`、`HarnessSpec`、对照报告与补丁交付 |

### ✨ Harness² 的工程落点

| 机制 | 实际行为 |
|---|---|
| 📸 **同一起点** | 冻结源码、对话、指令和权限规则；基线与候选从同一快照执行 |
| 🧫 **隔离试跑** | 每次构建独立 Agent、client、工具集合、检索索引和工作副本；候选按顺序执行 |
| 🎯 **可归因提案** | 每个候选只调整一个已审阅策略，当前支持减少重复搜索与 Python traceback 优先定位 |
| 📊 **行为证据对照** | 比较重复搜索、首次读取前的搜索次数、Token 用量及固定检查结果 |
| 🧩 **组合后再验证** | 有支持的策略才参与组合；新组合重新执行，等价配置复用已有运行 |
| ✅ **独立验收** | 在新副本中应用冻结的源码补丁，保留起点测试与配置，执行用户固定的验收命令 |
| 📦 **受控交付** | 选择通过验收的结果；交付前检查工作区变化，保留补丁、采用理由与执行证据 |
| ⏱️ **预算约束** | 控制 Token、总时长与单次执行迭代数，为最终执行和验收预留预算 |

只有**独立验收通过，且观察到预期行为变化**，才记录某项策略获得支持；没有测得收益时优先保留基线。当前证据限定在单个任务内。

<a id="harness-flow"></a>

## 🔄 Harness² 如何工作

```mermaid
flowchart TD
    Task["🎯 编码任务 + 固定验收命令"] --> Snapshot["📸 冻结任务起点与执行边界"]
    Snapshot --> Baseline["🛠️ 执行基线 · 采集行为与验收证据"]
    Baseline --> Propose["💡 Propose · 提出通用 / 领域策略"]
    Propose --> Probe["🧫 Probe · 同一起点逐个隔离试跑并验收"]
    Probe --> Contrast["📊 Contrast · 比较行为、用量与验收结果"]
    Contrast --> Compose["🧩 Compose · 组合获得支持的策略"]
    Compose --> Changed{"配置是否已有等价运行？"}
    Changed -->|否| Final["🔬 新组合重新执行并独立验收"]
    Changed -->|是| Reuse["♻️ 复用已有运行证据"]
    Final --> Adopt["✅ Adopt · 选择通过验收的结果"]
    Reuse --> Adopt
    Adopt -->|有合格结果| Deliver["📦 检查工作区变化 · 交付冻结补丁"]
    Adopt -->|无合格结果| Retain["📋 保留工件 · 不修改用户工作区"]
    Adopt --> Evidence["🗃️ 保存提案、对照、采用理由与工件"]

    classDef improve fill:#f3e8ff,stroke:#8b5cf6,color:#3b0764
    classDef verify fill:#dcfce7,stroke:#16a34a,color:#14532d
    classDef artifact fill:#dbeafe,stroke:#2563eb,color:#1e3a8a
    class Propose,Probe,Contrast,Compose improve
    class Final,Adopt verify
    class Snapshot,Deliver,Retain,Evidence artifact
```

### 🚧 实现进度

| 阶段 | 状态 | 内容 |
|---|---|---|
| **P0 · Observe** | ✅ 已实现 | 执行配置、命令退出码、用量与运行证据归档 |
| **P1 · Isolation** | ✅ 已实现 | 起点快照、独立副本、冻结执行边界与中断状态核对 |
| **P2 · Improvement** | ✅ 已实现 | 单轮提案、试跑、对照、组合、采用与补丁交付 |
| **P3–P4 · 后续扩展** | 🗓️ 规划中 | 跨任务经验库、`on_failure` 触发、TUI / remote 接入 |

## 🛠️ 编码执行底座

| 能力 | 实现 |
|---|---|
| 🔎 **仓库智能检索** | AST 符号图、BM25、Personalized PageRank、traceback 与测试关联；按 Token 预算返回源码和签名 |
| ✍️ **代码操作闭环** | 文件读取、搜索、编辑与 Shell 执行，结合测试、lint 和类型检查验证修改 |
| ⚡ **资源感知运行时** | 无冲突工具调用并行、冲突操作串行，运行日志、检查点和已提交结果恢复 |
| 🧠 **上下文管理** | 自动压缩长对话、裁剪工具输出、手动整理上下文与会话记忆 |
| 🛡️ **权限与隔离** | 权限模式、规则、危险命令检测、路径约束，以及可选的系统级沙箱 |
| 🔌 **模型与扩展** | Anthropic、OpenAI、OpenAI-compatible；MCP、Skills、Hooks、子 Agent、Team 与 Git Worktree |
| 💻 **交互入口** | Textual TUI、非交互 CLI 与远程 WebSocket；各入口的接入范围见下文 |

## 📋 环境要求

- Python 3.11+
- 推荐使用 [uv](https://docs.astral.sh/uv/) 管理环境
- 一个可用的 Anthropic、OpenAI 或 OpenAI-compatible 模型服务
- 使用 Git Worktree 或 Harness² 的 Git 快照时，需要本机可执行 `git`

## 📥 安装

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
python -m pip install -e .
```

Windows PowerShell 可直接使用虚拟环境中的 Python，无需激活：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m codenova --help
```

开发依赖由 `uv sync --dev` 安装；使用 pip 的开发环境还需安装 `pytest` 和 `pytest-asyncio`。

## ⚙️ 配置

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

Windows PowerShell 使用：

```powershell
$env:OPENAI_API_KEY = "YOUR_API_KEY"
```

Anthropic 服务使用 `protocol: anthropic`、`base_url: https://api.anthropic.com` 和 `ANTHROPIC_API_KEY`；兼容 OpenAI API 的服务使用 `protocol: openai-compat`，并填写服务方的地址和模型名称。也可以在 provider 中显式设置 `context_window`、`max_output_tokens` 和 `thinking`。

配置读取顺序如下，后面的配置按字段合并到前面的配置：

1. `~/.codenova/config.yaml`
2. `<项目目录>/.codenova/config.yaml`
3. `<项目目录>/.codenova/config.local.yaml`

非空 `providers` 列表整体替换；MCP 服务按名称合并，Hooks 追加。多数布尔开关只有后层启用时才覆盖，不能统一用 `false` 重置；`harness` 按显式提供的字段覆盖，支持后层使用 `enabled: false` 关闭。

当前每个配置文件都必须包含非空的 `providers` 列表。后文的 YAML 示例是配置片段，应合入完整配置后使用。

建议将本地密钥和仅供个人使用的配置放在 `config.local.yaml`，不要提交真实 API Key。

<a id="quick-start"></a>

## 🚀 快速开始

在需要处理的仓库目录中启动 CodeNova；若从其他仓库运行，先将本项目安装到当前可用的 Python 环境，并将通用模型配置放入 `~/.codenova/config.yaml`。`uv run` 示例适用于本项目已执行 `uv sync --dev` 的环境。

启动交互式终端界面：

```bash
uv run codenova
```

直接执行一次任务并在标准输出中返回结果：

```bash
uv run codenova -p "定位当前测试失败的原因并修复"
```

普通 `-p` 模式（含 `--harness observe`）会自动批准运行中产生的权限确认请求；该模式不会等待人工确认，适合已明确授权的任务。需要逐次确认时使用交互式 TUI。

以 NDJSON 事件流输出非交互任务：

```bash
uv run codenova -p "审查当前工作区改动" --output-format stream-json
```

启动远程模式，默认监听 `0.0.0.0:18888`：

```bash
uv run codenova --remote
```

启动后访问 `http://localhost:18888`。远程入口与 TUI 的配置接线不同，不能假定 `--mode`、Worktree 或沙箱配置在远程模式下全部生效。

可以通过 `--mode` 临时覆盖配置中的权限模式：

```bash
uv run codenova --mode acceptEdits
```

交互模式支持的权限策略如下，显式规则、危险命令检测和路径检查还会参与最终决策：

| 模式 | 行为 |
|---|---|
| `default` | 自动允许只读操作，写文件和其他命令通常需要确认 |
| `acceptEdits` | 自动允许读取和文件修改，其他命令通常需要确认 |
| `plan` | 以分析和方案设计为主，写入与命令仍需确认 |
| `bypassPermissions` | 自动允许读取、写入和命令执行，请仅在可信环境使用 |

运行 `codenova --help` 或 `python -m codenova --help` 查看全部 CLI 参数。`--output-format` 作用于 `-p` 模式；普通任务的 `stream-json` 包括文本、思考、工具调用、用量、压缩和最终结果等事件。

<a id="harness-guide"></a>

## 🧪 Harness² 使用指南

Harness² 已实现 P0 观测、P1 隔离执行和 P2 单轮改进，默认关闭，目前仅支持非交互 `-p` 入口，且不支持 coordinator 模式。

| 模式 | 执行方式 | 验收与交付 |
|---|---|---|
| `off` | 普通 Agent 任务 | 不生成 Harness 工件 |
| `observe` | 一次普通 Agent 任务并记录证据 | 不做独立验收，直接在当前工作区执行 |
| `explicit` | 同一起点的独立副本中比较基线与候选策略 | 固定命令独立验收后选择并交付补丁 |

### 👁️ 观测模式 · Observe

`observe` 将任务起点内容指纹、执行策略、工具配置指纹、真实命令退出码、用量与运行日志关联保存：

```bash
codenova -p "定位并修复测试失败" --harness observe
codenova -p "分析当前仓库" --harness off
```

也可在配置中设置；后层配置的 `enabled: false` 可以显式关闭前层设置：

```yaml
harness:
  enabled: true
  trigger: observe
```

工件保存在 `.codenova/harness/runs/<task-id>/`，包含 `manifest.json`、
`snapshot.json`、`harness.json`、`verification.json`、`evidence.json` 和命令输出。
路径提示写入 stderr，原有 text / stream-json 输出格式保持兼容。工件仅保存在本地；
任务文本与命令输出可能包含项目敏感信息，分享前应检查。

`execution_status: completed` 只表示执行入口返回；P0 的 `outcome` 保持 `not_run`，
模型自报“测试通过”以及 Agent 自选命令均不构成独立验收。observe 的 `snapshot.json`
是内容清单与哈希，不用于重建试跑目录。子 Agent 成本与外部状态不计入 P0 证据。

### 🧬 显式改进模式 · Explicit

当前 CLI 开放 `off / observe / explicit`。经验库、`on_failure` 和 TUI/remote 接入仍待 P3–P4 实现。

P2 单轮闭环使用相同起点，顺序执行基线、通用候选和 Python 领域候选，输出行为及验收对照，
再组合有支持的策略。新组合必须重新执行；等价配置复用已有运行。
提案使用固定的已审阅策略协议，当前开放减少重复搜索与 Python traceback 定位策略。
只有独立验收通过并观察到预期行为变化才记录策略支持；不自动晋升跨任务经验。

```bash
codenova -p "修复仓库检索相关的 Python 错误" --mode acceptEdits --harness explicit --harness-check "python -m pytest -q tests/test_repository_intelligence.py"
```

将任务和检查命令替换为目标仓库的实际内容。隔离 Agent 会拒绝需要确认的操作；示例的 `acceptEdits` 允许源码修改，候选所需的其他命令应事先通过权限规则授权。独立验收由控制器运行固定命令。

`--harness-check` 可重复指定。检查命令必须由用户预先固定，候选不能改写协议。
验证器在新副本中应用已冻结的源码补丁，保留原测试目录、test_*.py、*_test.py、conftest 和 pytest 配置。
自定义检查脚本用 `--harness-protect scripts/accept.py` 或 API 的 `VerificationContract.protected_paths` 固定。
测试变更单独报告，
零测试、未运行或基础设施错误不算通过。检查只能覆盖其声明的行为。

预算字段放在 `harness` 下，下面展示默认额度；CLI 覆盖模式时保留预算配置：

```yaml
harness:
  enabled: true
  trigger: explicit
  total_tokens: 120000
  wall_seconds: 900
  per_execution_iterations: 20
  final_reserve_fraction: 0.25
```

控制器为最终执行及验收保留预算。没有合格结果时保留工件，不修改用户工作区或宣告成功。
组合失败时可采用已经验证的候选；无显著收益时优先基线。

explicit 的工件目录包含 proposals.json、contrast.json、composition.json、adoption.json、delivery.json，
以及各运行的 harness、日志、验证结果、命令输出和相对任务快照的 patch.json / patch-blobs。
交付直接应用已冻结并验证的补丁；用户工作区有新变化时阻止自动交付，保留补丁供人工合并。
text / stream-json 会报告验收、采用运行和交付状态，工件路径输出到 stderr。

Python API 在下述初始化后调用 `await controller.improve(factory, component_hash=...)`；
`deliver_result=False` 可只生成审查结果。P2 中断后保留工件，不自动重放整轮或命令。

### 🧫 隔离执行 API 与边界

P1 提供三个主要模块：

- `codenova.harness.workspace.ProbeWorkspace`：`capture(source)` 保存内容寻址快照、
  Git bundle 和暂存差异，`create(run_id)` 重建独立副本。保留已暂存、未暂存、删除和
  未跟踪文件；每个 Git 副本使用独立对象库和索引，不修改用户分支、索引或工作树。
  `source_unchanged()` 检查交付前用户是否已有新修改。
- `codenova.harness.factory.ProbeAgentFactory`：冻结任务对话、指令、记忆文本及权限规则，
  每次构建独立 Agent、client、registry、检索索引、文件缓存、权限检查器、日志、临时目录
  和缓存目录。文件工具的相对路径绑定到候选根目录；不注册 Team、子 Agent、MCP、
  安装工具或 hooks，普通记忆不写回。需要确认的操作默认拒绝。
- `codenova.harness.controller.HarnessController`：初始化时核对 TaskEnvelope 的快照和
  验证协议哈希；执行意图先落盘，记录状态转移、配置、日志引用和预算。
  `execute()` 顺序执行候选并持有进程间锁；`recover()` 核对快照、模型、环境、权限与
  组件版本，遇到中断中的执行标记 `uncertain`，保留工作目录，禁止自动重放及继续消耗
  未核清的预算。已完成执行不复用为新的执行。

调用顺序为：创建 `HarnessController(directory)`，通过其 `workspace.capture(repo)`
取得快照，将 `snapshot.content_hash` 写入 TaskEnvelope，再 `initialize(task, contract)`，
最后 `await execute(run_id, runtime, factory, component_hash=...)`。工件目录应放在
`.codenova/harness/` 下，避免被起点快照重复收录。工厂需要任务开始时尚未注入环境和记忆
锚点的 ConversationManager，以及生成独立 client 的回调。
父执行器限制过工具时，应传入 `tool_registry`，工厂会冻结其启用集合并只开放交集；
不传时使用内置基础工具集合。

P1 副本是文件隔离层，Shell 仍受现有权限机制约束，并非 OS 沙箱；因此不用于重复部署、
发信或外部服务写入。依赖目录不链接、不复制；缺少依赖需显式准备候选环境。
符号链接、junction、子模块、冲突／稀疏／intent-to-add 索引及过大的资源会拒绝快照。
非 Git 目录支持受控内容副本。
预算按响应及回合边界计量，包括缓存与压缩调用；已在途的模型响应可能超出 token 额度，
未知用量不推断为零。单独使用 P1 `execute()` 时验收状态保持 `not_run`。

Harness 专项测试使用替身客户端，不调用外部模型 API：

```bash
python -m pytest -q tests/test_harness.py tests/test_harness_isolation.py tests/test_harness_loop.py
```

## 🔎 Repository Intelligence

主 Agent 在交互模式和非交互模式下默认拥有以下只读工具：

| 工具 | 用途 |
|---|---|
| `RepoSearch(query, max_tokens)` | 混合排序并返回 Token 预算内的关键源码片段 |
| `FindSymbol(name)` | 按名称或限定名查找模块、类、函数和方法 |
| `FindReferences(symbol)` | 查找调用、引用、导入和继承位置 |
| `GetDependencies(symbol, depth)` | 按指定深度展开符号的出向依赖关系 |
| `GetRepoMap(query, max_tokens)` | 生成与当前问题相关的仓库签名图和一跳关系 |

索引会按仓库复用，并根据文件路径、修改时间和大小判断源码是否变化。Python 代码通过标准库 AST 提取结构；JavaScript、TypeScript、Java、Go、Rust、C/C++、C#、Ruby 和 PHP 使用轻量定义提取作为回退方案。

## ⚡ 资源感知运行时

工具调用进入 `ResourceAwareScheduler` 后，根据读取、写入和独占副作用建立依赖图：读读与无冲突写入可并行，访问冲突则串行。调度不要求模型额外声明资源，由工具契约与参数推断。

`ExecutionJournal` 为 CLI、TUI 和远程会话保存追加式 JSONL 日志，位置为 `.codenova/runtime/<session>.jsonl`。日志使用单调序号和 SHA-256 哈希链，检查点通过原子写入保存，并关联确切的日志哈希；大型工具结果放入内容寻址的 blob 存储，读取时校验完整性。

恢复时可按工具调用 ID 复用已提交结果，避免重复执行已记录完成的操作。该机制依赖对应会话和日志中的提交记录，不保证外部副作用在任意崩溃时刻恰好执行一次。普通 `stream-json` 最终结果的 `scheduler` 字段包含提交数量、依赖边数量、冲突调用数与实际最大并行度。

## ⌨️ 交互命令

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

## 🔌 MCP 配置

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

## 🧰 项目指令与扩展

- **项目指令**：加载用户目录 `~/.codenova/` 下的 `CODENOVA.md`、`AGENTS.md`，再加载从 Git 根目录到当前目录的同名文件，最后加载 `.codenova/INSTRUCTIONS.md` 与 `CODENOVA.local.md`。指令支持 `@./path`、`@~/path` 和 `@include path` 引入文件。
- **Skills**：从项目 `.codenova/skills/`、用户 `~/.codenova/skills/` 和内置目录加载，同名时项目级优先；可在 TUI 中用 `/skill` 查看或重新加载。
- **自定义命令**：在 `.codenova/commands/` 或 `~/.codenova/commands/` 中放置 Markdown 文件，文件名对应斜杠命令；正文支持 `$ARGUMENTS`，子目录形成如 `/git:log` 的命名空间。
- **Hooks**：在配置的 `hooks` 列表中声明生命周期钩子，由 `codenova/hooks/` 加载与执行。

MCP、Skills 和沙箱等能力按入口接入；普通 `-p` 当前未初始化 MCP 服务或 Skill 加载器，Harness `explicit` 则使用前述隔离工厂的受限工具集合。

## 🤝 多 Agent 与 Worktree

以下配置启用对话分叉、内置验证 Agent，并选择进程内团队后端：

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

`enable_coordinator_mode` 启用协调模式，按需设置；使用 Harness 时需将其关闭。普通非交互入口的团队后端固定为 `in-process`。

<a id="project-structure"></a>

## 🗂️ 项目结构

```text
codenova/
├── __main__.py      # CLI：TUI、非交互任务与远程入口
├── agent.py         # Agent 事件循环、工具调用与恢复
├── app.py           # Textual 终端界面
├── client.py        # 多模型协议适配
├── config.py        # 配置加载与分层合并
├── remote.py        # WebSocket 服务与浏览器界面
├── repository/      # AST 符号索引、代码图、BM25 与图排序
├── context/         # Token 预算、工具结果裁剪与上下文压缩
├── runtime/         # 调度、运行日志、Checkpoint 与结果重放
├── harness/         # 任务快照、隔离试跑、策略比较、独立验收与补丁交付
├── permissions/     # 权限模式、规则、路径约束与危险操作检查
├── sandbox/         # macOS Seatbelt / Linux bubblewrap
├── filehistory/     # 文件版本记录与回退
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
测试位于 `tests/`，Runtime 微基准位于 `benchmarks/`，模型连接诊断脚本位于 `scripts/`。

## 🧪 开发与测试

运行完整测试：

```bash
uv run pytest
```

只验证仓库智能检索：

```bash
uv run pytest tests/test_repository_intelligence.py
```

验证运行日志、资源调度与恢复：

```bash
uv run pytest tests/test_runtime_journal.py tests/test_runtime_scheduler.py tests/test_recovery.py
```

运行不调用外部 API 的 Runtime 微基准：

```bash
uv run python benchmarks/runtime_benchmark.py
```

微基准覆盖独立 I/O 并行、同资源写入冲突、日志截断恢复与篡改检测，输出 JSON 指标；结果反映本机的合成工作负载表现。

诊断 OpenAI 或兼容服务的连接与协议问题，可先查看诊断脚本参数：

```bash
uv run python scripts/diagnose_openai_provider.py --help
```

## 🛡️ 安全提示

- 建议在版本控制清晰的工作区中运行 Agent，并在提交前审查 diff。
- 首次使用命令执行或文件写入能力时，优先选择 `default` 或 `acceptEdits` 模式。
- 上述确认行为适用于交互入口；普通 `-p` 自动批准确认请求，Harness `explicit` 的隔离 Agent 则默认拒绝需要确认的操作。要允许隔离候选修改源码和执行必要命令，需预先配置相应权限规则或选择合适的 `--mode`。
- 只有在隔离且可信的环境中才使用 `bypassPermissions`。
- OS 沙箱当前提供 macOS `sandbox-exec` 和 Linux `bwrap` 后端；Windows 没有对应实现。路径权限检查和 Harness 文件副本不能替代系统级隔离。
- 不要提交 `.codenova/config.local.yaml`、API Key、会话记录或本地运行日志。
- Agent 的修改不能替代针对业务行为的人工审查和集成测试。

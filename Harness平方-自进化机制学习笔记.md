# Harness² 自进化机制学习笔记：沿着代码读懂 Propose–Probe–Compose–Adopt

这份笔记以当前仓库代码为准，结合 `README.md` 和《Harness平方-CodeNova改造方案.md》解释实现。设计方案里包含未来规划，不能把其中的伪代码当成已经落地的功能。

读完要能回答：系统究竟改进什么？如何公平试跑？谁判断成功？为什么策略有效还不一定被最终采用？

## 1. 先抓住核心：让 Agent 尝试不同的做题方法

假设你让 Agent 修复一个 Python 错误。普通 Agent 会搜索、读文件、改代码、跑命令，直到执行结束。如果它一直重复搜索，你可以在提示词里提醒：“先看上次搜索结果，别反复搜同一个内容。”

但这句话真的有用吗？会不会少搜了，却修错了？Harness² 给这类改进加上实验过程：

> 保存任务起点 → 用原方法做一遍 → 提出方法调整 → 在独立副本里试做 → 比较行为和测试结果 → 组合有证据的方法 → 选择并交付合格补丁。

这里同时存在两类“改动”，先分清楚：

| 改动对象 | 本项目中的表示 | 例子 |
|---|---|---|
| Agent 的执行方法 | `HarnessSpec`，以及描述方法调整的 `HarnessPatch` | 加入“避免重复搜索”的提示词策略 |
| 任务产生的代码修改 | `patch.json` 和 `patch-blobs/` | 修复 `value.py` |

**HarnessPatch 是策略改动，不是源码补丁。** 策略影响 Agent 怎么行动；源码补丁是它执行任务后产生的结果。

当前自进化不训练模型权重，主要在已审阅的提示词与检索指导之间做受限搜索。可以把一次任务理解为：

```text
同一个任务、同一个代码起点、冻结的执行条件
  ├─ 原策略 H0       → 基线运行 → 基线源码补丁 + 证据
  ├─ H0 + 通用策略   → 通用运行 → 通用源码补丁 + 证据
  ├─ H0 + 领域策略   → 领域运行 → 领域源码补丁 + 证据
  └─ 获得支持的组合 → 必要时重新运行 → 组合源码补丁 + 证据
                                      ↓
                             从合格运行中选择交付结果
```

所有分支从共同起点开始。领域候选不会接着通用候选改过的文件继续做。

## 2. 为什么叫两层 Harness

Harness 可以理解为围绕模型的执行支撑系统：提示词、工具、权限、上下文和运行控制共同决定模型如何完成任务。

本项目把职责分成两层：

| 层次 | 主要问题 | 核心实现 |
|---|---|---|
| 执行层 Execution Harness | “这次代码任务怎么完成？” | `Agent` 的运行循环、工具调用和源码操作 |
| 改进层 Improvement Harness | “换一种执行方法是否更好？” | `HarnessController.improve()` 编排策略实验 |

可以类比成学生和教练：学生按方法做题；教练设计实验，比较方法有没有带来可观察的改善。当前教练的提案与组合主要是确定性 Python 逻辑，并不是另一个模型自由生成策略。

入口位置：[controller.py：improve](codenova/harness/controller.py#L259)。理解这套机制，优先读它，而不是先通读整个 Agent。

## 3. 四个数据结构，把实验的边界说清楚

定义集中在 [models.py](codenova/harness/models.py)。

### 3.1 TaskEnvelope：这到底是哪一次实验

它记录任务目标，以及源码快照、模型配置、对话、指令、环境、权限、验收协议的哈希。

哈希就是内容指纹。两个候选如果使用不同测试，或者中途换了权限和上下文，就不能直接当成同条件对照。控制器用这些指纹检查起点和执行边界是否一致。

注意：记录环境指纹不等于复制了完整操作系统和依赖。当前 CLI 的环境指纹主要来自 Python 版本和平台信息。

### 3.2 HarnessSpec：Agent 本次按什么方法执行

源码中的关键字段如下，省略了部分版本与标识字段：

```python
class HarnessSpec(ContractModel):
    prompt_fragments: tuple[str, ...] = ()
    repository_strategy: Literal[
        "baseline", "traceback_then_symbol_then_references"
    ] = "baseline"
    repo_search_max_tokens: int | None = Field(default=None, ge=1, le=32000)
    verification_policy: Literal["observe-only"] = "observe-only"
    recursive_harness_search: Literal[False] = False
```

默认 `HarnessSpec()` 就是公共基线 H0：没有额外提示词片段，检索策略为 baseline。

`recursive_harness_search=False` 限定了递归搜索能力，避免试跑 Agent 再发起一轮自我改进。`verification_policy="observe-only"` 描述执行配置；P2 的独立验收另由控制器调用，因此这个字段不代表 explicit 模式不验收。

这些模型使用 `frozen=True, extra="forbid", strict=True`，约束字段赋值、拒绝未知字段并严格校验类型。哈希核对仍然必要，尤其是字段里还有字典等嵌套内容。

### 3.3 HarnessPatch：提出一个可以验证的假设

它不仅保存 `changes`，还保存：问题 `problem`、证据引用 `evidence_ids`、假设 `hypothesis`、预期行为 `expected_behavior`、证伪条件 `falsification`、适用范围和新增成本。

例如：“加入避免重复搜索的提示，应该减少相同查询的重复次数，同时通过固定测试；如果次数没减少或测试失败，就没有得到支持。”

这让提案从一句模糊建议变成了可检查的实验假设。

### 3.4 VerificationContract：提前固定的验收规则

它包含检查命令、工作目录、超时、来源和额外保护路径。CLI 的 `--harness-check` 会生成其中的 `VerificationCheck`。

**规则在试跑前固定。候选可以执行自己的诊断命令，但不能替换控制器的验收协议。**

## 4. 开始比较之前：先保存同一个起点

看 [workspace.py：capture / create](codenova/harness/workspace.py#L123) 和 [factory.py：create](codenova/harness/factory.py#L114)。这里解决两种不同的隔离。

### 4.1 文件隔离：保存你眼前的仓库，而不只是 HEAD

用户开始任务时可能有已暂存、未暂存、未跟踪的文件，也可能删除了某些文件。单纯从 Git HEAD 新建工作树会遗漏这些状态，试跑的任务就变了。

`ProbeWorkspace.capture()` 保存文件内容及哈希、暂存差异；Git 仓库还保存独立的 bundle。`create(run_id)` 根据这些工件重建候选目录，每个副本有自己的 Git 对象库和索引。

因此，基线、候选和验收副本共享的是冻结起点，各自的后续写入互不接续。`.codenova/harness/` 等运行工件会被排除，避免实验把自己反复收录。

### 4.2 运行对象隔离：不能只换目录、还共用 Agent

工厂每次构建新的 Agent、client、工具注册表、权限检查器、对话副本、日志和缓存目录。检索工具也随新 Agent 绑定候选目录。普通记忆通过只读文本提供，当前试跑不开放 Team、子 Agent、MCP 和 hooks 等扩展执行链路。

相对文件路径会绑定到当前候选根目录，文件工具的越界路径会被拒绝。控制器收到 `PermissionRequest` 时直接返回 `DENY`，不会在非交互试跑中等待人工批准。

这里实现的是文件与运行对象隔离，**不是完整 OS 沙箱**；Shell 仍依赖已有权限机制，依赖目录也不会自动复制或共享链接。这是理解“隔离试跑”实际能力的必要边界。

## 5. Propose：当前代码如何提出策略

实现位置：[search.py：propose / candidate](codenova/harness/search.py#L10)。

当前提案生成方式很明确：

| 候选 | 何时提出 | 修改内容 | 观察什么 |
|---|---|---|---|
| general 通用候选 | 当前总会提出 | `prompt_fragments=("avoid-repeat-search-v1",)` | 重复搜索是否减少 |
| domain 领域候选 | 任务目标或基线验收信息含 traceback、`.py` 或 python | `repository_strategy="traceback_then_symbol_then_references"` | 首次读源码前的搜索是否减少 |

领域识别目前是关键词启发式，不是复杂的任务分类器。通用候选即使面对零重复搜索的基线也可能提出，但后续严格下降的判据不会给它正面支持。

`candidate()` 的核心约束是：

```python
if len(patch.changes) != 1 or set(patch.changes) - {
    "prompt_fragments", "repository_strategy", "repo_search_max_tokens"
}:
    raise ValueError("P2 proposals may change one reviewed strategy only")
```

每个候选只调整一个允许的策略字段，便于解释行为差异。当前 proposer 实际使用前两个字段；搜索 token 上限虽然被允许，还不是当前自动生成的候选。

### 策略如何真的影响 Agent

调用链为：

```text
HarnessPatch
  → candidate(H0, patch) 生成 HarnessSpec
  → HarnessCompiler.compile(spec) 生成 HarnessRuntime
  → ProbeAgentFactory.create(..., runtime, ...) 注入 Agent
  → Agent 构建系统提示词时读取 runtime.prompt_policy
  → 模型按新增指导执行任务
```

[compiler.py](codenova/harness/compiler.py#L34) 只接受 `FRAGMENTS` 中已审阅的片段 ID，未知片段会报错。例如通用策略的含义是：重复查询前检查上次结果，优先改进查询或读取已经定位的文件。

`traceback_then_symbol_then_references` 会追加 traceback 优先定位的指导。**它主要通过提示词影响模型选择，并没有在这里重写检索算法或强制每一步工具顺序。**

可以对照 [agent.py 的策略注入](codenova/agent.py#L639) 和 [prompts.py 的 Execution Policy 拼接](codenova/prompts.py#L364)。另一个执行入口也有相同接线。`HarnessRuntime.tool_arguments()` 则能对 `RepoSearch.max_tokens` 做实际参数上限约束。

## 6. Probe：执行候选，同时收集行为证据

实现位置：[controller.py：_execute](codenova/harness/controller.py#L146)。控制器顺序执行候选，并通过锁防止同一个控制器同时运行。

一次执行大致做这些事：

1. 检查 run_id、任务状态、组件指纹、工厂上下文和剩余预算。
2. 先把 `status="running"` 和配置写入 manifest，保存执行意图。
3. 创建独立工作区与 Agent，用 `BudgetClient` 包装模型 client。
4. 消费 Agent 事件，记录输出、工具行为和 token 用量。
5. 保存执行结果；独立验收在下一步进行。

### 当前具体统计哪些行为

| 指标 | 代码里的定义 | 能说明什么 |
|---|---|---|
| `repeated_searches` | Grep、Glob、RepoSearch、RepoLocate 的工具名与参数组合重复出现的次数 | 是否减少完全相同的重复调用 |
| `searches_before_read` | 首次出现 ReadFile 或 RepoRead 之前的搜索调用数 | 是否更早开始读取源码 |
| `tool_calls` | ToolUseEvent 的总数 | 执行动作数量 |
| `used_tokens` | 包装 client 累加的输入、输出和缓存 token | 本轮模型用量 |

重复查询通过 `content_hash({"name": ..., "args": ...})` 识别，不理解语义相近的不同查询。“重复”也不自动等于“无用”；这是一个可计算的行为代理指标。

指标按指定工具事件统计。通过 Bash 读文件或搜索，不会自动被识别成 ReadFile 或 RepoSearch 的等价行为。因此当前指标能解释部分行为，不能完整衡量所有定位效率。

最关键的一点是，`_execute()` 收尾会写：

```python
record["acceptance"] = "not_run"
```

**Agent 执行结束，只能说明执行入口返回，不能说明问题修好了。**

## 7. 独立验收：拿冻结的源码补丁去新副本考试

这是闭环成立的基础。看 [controller.py 内的 evaluate](codenova/harness/controller.py#L283)、[delivery.py：freeze_changes](codenova/harness/delivery.py#L12) 和 [verification.py：verify](codenova/harness/verification.py#L44)。

执行完成后，控制器先计算相对起点的文件变化，保存为 `patch.json` 与按哈希存放的 `patch-blobs/`，并记录补丁哈希。之后：

```text
冻结任务起点
  → 新建 verify-<run_id> 副本
  → 应用候选的非保护路径改动
  → 使用起点里的原测试与配置执行固定命令
  → 保存退出码、输出、耗时和验收结论
```

验收不会直接相信候选执行目录中的测试，因为候选可能删除断言、跳过测试或改配置。下面是 `verify()` 的关键逻辑：

```python
root = workspace.create(f"verify-{run_id}")
apply_changes(
    root,
    [c for c in changes if not protected_path(c["path"], contract)],
    directory / "patch-blobs",
)
```

默认保护 `tests/`、`test/`、`test_*` 文件、`*_test.py`、`conftest.py`，以及 `pyproject.toml`、pytest 等配置。自定义脚本可通过 `--harness-protect` 保护。

这些路径上的候选改动会单独列在 `protected_changes` 中，不进入验收副本。交付函数应用的是冻结的完整补丁，所以“独立验收通过”证明的是源码在起点测试下通过检查，不能据此认定候选对测试文件的改动也得到了验证。

验收结论区分：

| 结果 | 含义 |
|---|---|
| `pass` | 所有固定检查都通过 |
| `fail` | 存在失败检查；pytest 零测试的退出码 5 也不会算通过 |
| `partial` | 部分检查通过，其余未完成 |
| `not_run` | 没有已完成的有效验收 |
| `infrastructure_error` | 超时、命令不可执行等基础设施问题 |

判定依据是命令的结构化结果，不是模型最后说“测试全部通过”。当前检查范围由命令决定，也不等于证明所有需求都正确。

## 8. Contrast：测试通过，还要看到预期行为变化

实现位置：[search.py：eligible / contrast](codenova/harness/search.py#L38)。

先看运行资格：

```python
def eligible(run: dict) -> bool:
    return (
        run.get("status") == "completed"
        and run.get("usage_complete", False)
        and run.get("acceptance") == "pass"
        and bool(run.get("patch_hash"))
    )
```

这里的 `patch_hash` 是冻结变更列表的哈希，即使列表为空也会有哈希，不能把它理解成“必须改了至少一个文件”。

之后计算策略支持：

```python
key = "repeated_searches" if patch.scope == "general" else "searches_before_read"
observed = after[key] < before[key]
supported = eligible(run) and observed
```

因此，**策略获得支持 = 候选具备合格运行证据 + 对应行为指标严格改善。**

| 情况 | 能否支持策略 |
|---|---|
| 测试通过，重复搜索从 4 次降到 1 次 | 通用策略获得本任务支持 |
| 测试通过，重复搜索仍为 4 次 | 没观察到预期变化，不支持 |
| 重复搜索降到 1 次，但测试失败 | 不支持 |
| 定位更早，但运行中断或用量不完整 | 不支持 |

当前 `supported` 没有要求 token 必须下降，也没有要求基线先通过。`token_delta` 会记录在报告里，最终选择还会考虑成本。这是当前规则的实际范围。

单次改善只是当前任务的支持证据。模型执行存在随机性，代码里没有做统计显著性检验，也没有由此建立跨任务泛化结论。

## 9. Compose：组合的是方法，然后重新做题

实现位置：[search.py：compose](codenova/harness/search.py#L56) 和 [controller.py 的组合编排](codenova/harness/controller.py#L348)。

`compose()` 从 H0 出发，只把 `report["supported"]` 为真的策略变更写入组合配置，同时记录保留或舍弃的理由。

**它组合的是 HarnessSpec，不会把两个候选各自改过的源码拼在一起。** 新组合仍然从原始快照执行任务。

为什么组合后还要跑？因为 A 单独有效、B 单独有效，A+B 也可能相互干扰。例如两条指导改变了工具调用顺序，反而让修复失败。

控制器用 `strategy_key(spec)` 比较配置是否等价，该函数排除 `id` 字段：

```python
def strategy_key(spec: HarnessSpec) -> dict:
    return spec.model_dump(exclude={"id"})
```

| 组合情况 | 后续动作 |
|---|---|
| 没有策略获得支持 | 组合等价于基线，复用基线运行 |
| 只有一个策略获得支持 | 组合等价于该候选，复用已有运行 |
| 两个策略均获支持，产生新配置 | 重新执行 composed，再独立验收 |
| 新配置没有预算执行 | 排除未执行配置，从已有合格结果中选择 |

不能仅因配置改名就多跑一次，也不能用旧结果替新配置背书。

## 10. Adopt：从合格结果里选交付对象

实现位置：[search.py：adopt](codenova/harness/search.py#L73)。它与 `supported` 是不同判断。

当前选择规则是：

1. 先用 `eligible()` 过滤不合格运行。
2. 没有合格结果时，返回基线工件引用、`success=False`，保留产物。
3. 基线合格就先选基线；基线不合格则先选第一个合格运行。
4. 后续运行只有“重复搜索严格更少，且 token 不比当前选择多”时才能替换当前选择。

对应的替换条件是：

```python
if (
    run["metrics"]["repeated_searches"] < chosen["metrics"]["repeated_searches"]
    and run.get("used_tokens", 0) <= chosen.get("used_tokens", 0)
):
    best = name
```

这不是通用的加权评分器。当前最终选择直接比较重复搜索和 token，并不直接使用 `searches_before_read`。领域策略可以获得行为支持，却不一定赢得最终采用；两个运行重复搜索一样时，即使后者更早读源码，也不会触发这里的替换。

反过来，候选没有获得策略支持，也可能交付源码补丁：例如基线验收失败，候选通过了固定检查，但对应行为指标没有改善。任务修复结果可用，与方法是否有改进证据，是两件事。

当前采用结果始终包含 `promote=False`：**交付当前补丁不等于把策略晋升成跨任务经验。**

## 11. 用项目现有测试完整走一遍

最值得跟读的是 [test_harness_loop.py](tests/test_harness_loop.py#L13)。它用确定性替身执行器，配合真实快照、验收与交付，验证整条链路。

### 11.1 任务设置

`value.py` 的初始内容是 `bad`，固定检查脚本 `test_fixed.py` 要求它变成 `good`：

```python
from pathlib import Path
assert Path('value.py').read_text() == 'good'
```

这不是生产业务修复，只是把闭环缩小到一眼能看懂的规模。替身模型每次产生 10 个输入 token 和 5 个输出 token，总计 15。

### 11.2 测试故意安排了这些行为

| 运行 | 动作顺序 | 重复搜索 | 首次读取前搜索数 | 文件结果 | 验收 |
|---|---|---:|---:|---|---|
| baseline | 相同查询搜索 3 次，再读取 | 2 | 3 | bad | fail |
| general | 相同查询搜索 2 次，再读取 | 1 | 2 | good | pass |
| domain | 先读取，再相同查询搜索 3 次 | 2 | 0 | good | pass |
| composed | 先读取，再相同查询搜索 2 次 | 1 | 0 | 故意设为 bad | fail |

“搜索 3 次”对应“重复 2 次”，因为第一次不是重复。

看 [test_new_composition_reexecutes_and_failure_falls_back_to_verified_probe](tests/test_harness_loop.py#L77)：

```python
assert factory.created == ["baseline", "general", "domain", "composed"]
assert control.manifest["runs"]["composed"]["acceptance"] == "fail"
assert result["adoption"]["run_id"] == "general"
assert result["adoption"]["success"] and not result["adoption"]["promote"]
assert (source / "value.py").read_text() == "good"
```

逐步解释：

1. 基线没修好，但留下对照行为。
2. general 测试通过，重复搜索 2→1，因此支持通用策略。
3. domain 测试通过，首次读取前搜索 3→0，因此支持领域策略。
4. 两个策略组合后是新配置，所以真实执行 composed。
5. composed 的行为指标好看，但测试失败，失去采用资格。
6. general 与 domain 都合格；general 先成为选择，domain 的重复搜索没有更少，不能替换。
7. 最终交付 general 已冻结、已验收的补丁，用户文件变成 good。

还有一个容易误判的细节：如果 composed 也写成 good，它虽然两个行为指标都更好，但相对 general 的重复搜索仍是 1，当前 `adopt()` 仍会保留 general。这由选择规则决定，不能笼统说“组合通过就必选组合”。

这些测试验证的是工程流程和保护机制，不代表真实模型在实际任务上的成功率已经提高。

## 12. Delivery：交付同一个冻结补丁

看 [delivery.py：deliver](codenova/harness/delivery.py#L50)。交付不重新运行 Agent，因为新的一次生成可能产生另一份未经比较的补丁。

交付前先核对选中补丁的哈希，再检查 `source_unchanged()`：用户工作区相对于起点是否发生变化。

```python
if not workspace.source_unchanged():
    return {
        "status": "conflict",
        "reason": "User workspace changed; patch retained for manual merge.",
    }
apply_changes(Path(workspace.load().source), changes, directory / "patch-blobs")
```

未变化就应用冻结补丁；有变化就保留补丁，交给用户处理。当前实现没有自动三方合并，设计方案中的相关设想不能当成现有行为。

因此要分别读三个结论：

| 字段或结论 | 回答的问题 |
|---|---|
| `acceptance="pass"` | 这次运行的补丁通过固定检查了吗？ |
| `supported=True` | 这项策略在当前任务中出现了预期行为改善吗？ |
| `adoption.success=True` | 找到可采用的合格运行了吗？ |
| `delivery.status="delivered"` | 补丁真正写回用户工作区了吗？ |
| `promote=False` | 当前没有晋升跨任务策略经验 |

验收成功但交付 conflict 是可能的：实验已经得到可用结果，只是用户又编辑了文件，不能直接覆盖。

## 13. 预算、中断与工件：让闭环可控、可追溯

### 13.1 不让试跑花光最后的预算

默认配置为 120000 token、900 秒、每次执行最多 20 轮、最终预留比例 0.25。`improve()` 为最终执行和验收留预算，候选不够额度时会记为 skipped，不会跳过验收后宣布成功。

`BudgetClient` 把输入、输出、缓存读取和缓存创建 token 都计入用量，也覆盖经过该 client 的压缩调用。这是用量统计，不是按价格折算的费用。

额度在调用和事件边界检查，已发出的响应可能超出剩余额度。测试中特意验证了预算为 1、响应实际使用 15 token 时，系统如实记录 15，并且不交付不合格结果。

### 13.2 中断后不盲目重放

`recover()` 核对快照、协议、模型、环境、权限与组件指纹，把中断时仍为 running 的运行标为 uncertain。控制器不会自动恢复 Agent 后继续重放命令；未核清副作用和用量时，也会阻止新执行。

原因很实际：程序可能在 Shell 命令执行成功后、日志落盘前崩溃，不能默认“没看到完成记录就再做一次”。P2 也要求使用尚未执行过的任务快照进入完整闭环。

### 13.3 去哪里查看证据

explicit 的目录大致如下，snapshot 和 runs 是不同用途：

```text
.codenova/harness/runs/<task-id>/
  manifest.json                 # 状态、预算、各运行记录
  snapshot/                     # 起点清单、内容 blobs、Git 工件及隔离目录
  proposals.json                # 提案与假设
  contrast.json                 # 行为变化、验收、token 差值与支持结论
  composition.json              # 组合配置与保留理由
  adoption.json                 # 采用哪个运行、是否合格
  delivery.json                 # 是否交付、是否冲突
  runs/<run-id>/
    harness.json                # 本轮策略配置
    patch.json                  # 相对起点的文件变化
    patch-blobs/                # 冻结的文件内容
    verification.json           # 独立验收结果
    evidence.json               # 本轮证据
    check-*.txt                 # 固定命令的原始输出
```

推荐先读 adoption 和 delivery 知道结果，再读 contrast 和 verification 理解依据，最后对照 patch 检查交付内容。

## 14. 如何在项目中使用与验证

已配置模型服务并安装项目后，可在目标仓库运行 README 中的示例：

```powershell
codenova -p "修复仓库检索相关的 Python 错误" --mode acceptEdits --harness explicit --harness-check "python -m pytest -q tests/test_repository_intelligence.py"
```

验收命令应替换为能覆盖目标问题的实际检查，可重复指定 `--harness-check`。自定义验收脚本使用 `--harness-protect scripts/accept.py` 固定。

`acceptEdits` 允许源码编辑；试跑里需要确认的其他操作仍会被拒绝，所需命令应通过项目权限规则事先授权。固定验收命令则由控制器执行。

三个模式要区分：

| 模式 | 实际含义 |
|---|---|
| off | 普通执行，没有 Harness 工件 |
| observe | 在当前工作区执行并记录证据，不试跑、不做独立验收 |
| explicit | 隔离执行完整的单轮策略比较与独立验收 |

当前默认关闭；闭环只接入非交互 `-p`，不支持 coordinator。`on_failure` 虽然出现在配置类型中，但自动失败触发、跨任务经验库和 TUI/remote 闭环接入仍是后续规划。

项目自带的专项验证命令是：

```powershell
python -m pytest -q tests/test_harness.py tests/test_harness_isolation.py tests/test_harness_loop.py
```

其中 `test_harness.py` 覆盖配置、策略接线与观测；`test_harness_isolation.py` 覆盖隔离、预算、恢复与权限冻结；`test_harness_loop.py` 覆盖组合重跑、原测试保护、交付冲突与失败回退。它们使用替身客户端，不需要真实模型 API。

本次笔记依据源码和测试用例静态核对；尝试运行专项测试时，当前可用 Python 环境缺少 `pytest_asyncio`，未完成测试运行。上面的测试结果表是根据确定性用例逻辑展开，不是本次实测报告。

## 15. 读完后，用这几个问题检查自己

**为什么不能直接重试几次，选一个测试通过的？**

重试可以找到可用补丁，但不能说明哪项执行策略改善了什么。这里增加了固定起点、单变量提案和行为对照，用于积累当前任务的方法证据；要证明收益超出等预算重试，还需要额外的任务集实验。

**为什么既要测试，又要行为指标？**

测试约束任务结果，行为指标检验方法假设。只看速度或工具次数，可能奖励一个很快做错的执行器；只看测试通过，又不能知道“避免重复搜索”这条策略是否起效。

**为什么组合后不能直接沿用两个候选的成功结果？**

组合改变了完整执行条件，策略间可能相互干扰。新配置必须产生自己的运行和验收证据。

**为什么候选没有策略支持也可能交付？**

当前补丁可用与方法得到支持是两个决定。基线失败而候选验收通过时，即使没有观察到对应行为改善，补丁仍可能被采用。

**当前是不是运行越多就会自动积累经验、永久变强？**

当前代码没有实现这件事。每轮从默认 H0 开始，做单任务比较，保存证据，并保持 `promote=False`。跨任务检索、经验晋升与反证淘汰属于后续阶段。

**如何准确解释这项项目机制？**

> CodeNova 把编码执行与执行策略改进分为两层。改进层在冻结的任务起点和验收协议下，提出单变量的提示词或检索指导调整，创建独立 Agent 与工作副本试跑；结合行为对照和独立测试决定哪些策略获得支持，再组合并验证新配置，最后选择合格运行并交付冻结补丁。当前实现的是受预算约束的单任务闭环，证据尚不自动晋升为跨任务经验。

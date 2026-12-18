# ShadowGauge

**在真实开发中，比较原生子代理与候选 API 对同一项工作的执行效果。** 用户选择的主模型负责规划、匿名评审、写入和验证。ShadowGauge 协调两路执行并在本机记录结果。

*Evaluate coding subagents and LLM API services on everyday development tasks.*

**VS Code Copilot 建议先用 [M1 持续配对](docs/user-guide.md)**。启用 `--paired`，照常提需求。一条请求可以产生多次对照，同一会话中的追问也能继续配对。另一项可选的 M2 试验按完整会话比较 Native 和 Hybrid，单独研究实际卸载的效果。详见[三个里程碑](docs/roadmap.md)。

## 三步看一次结果

在仓库根目录使用 Python 3.11 或更高版本。核心程序只依赖标准库。

```powershell
python build.py
python ShadowGauge.pyz demo
```

打开终端最后打印的 `report.html`，逐条数据在同目录的 `pairs.csv`。演示使用本机回环服务和固定响应，无需 API 密钥。接入真实服务前，请先阅读[安装和数据范围](POC.md)。

第一次在自己的项目中使用 VS Code Copilot 和 ExampleAPI，请看[个人使用指南](docs/user-guide.md)。使用 `--all-tasks` 可以让主模型尝试评测每个独立子任务，包括文档、配置、小改动和只读问答。使用 `--allow` 可以限定允许发送的源码路径。

想比较 Copilot 自己检索和 ExampleAPI 先做检索的效果，请看 [M2 上下文卸载试验](docs/context-offload.md)。该模式需要单独启用。

## M1 的一次配对如何工作

```text
普通开发需求
  ↓
主模型选取可独立验收的子任务，固定需求和相关文件的初始版本
  ├─ A  客户端原生子代理       ─┐
  └─ B  固定模型或 ExampleAPI 路由 ─┘ 并行生成
  ↓
主模型匿名评审 X、Y，决定采用、综合或拒绝
  ↓
宿主编辑文件并回读核对，ShadowGauge 记录结果
```

例如，修改运费规则需要同步更新计价函数、发票计算和测试。这三个文件可以组成一个子任务。两路分别提交完整的三文件改动，主模型整体评审一次。只有所有文件都与所选方案一致且至少一处发生变更，才算该路被采纳。混用两路改动记为综合。

VS Code 的 M1 还可以评审[生成的图片、文档和数据文件](docs/user-guide.md#生成图片文档和数据)。两路各交一份生成代码，主模型审查后在各自目录运行，比较实物。脚本和多个输出可以一起验收。

同一个服务可以在不同请求上路由到不同模型。报告按请求的服务与策略分组，并在服务返回模型名称时保留该字段。也可以用两套 Chat Completions 接口进行对照，两路都使用同一个请求适配器。

**胜出和采纳分别统计。** 例如两份实现都正确，主模型判平局后选用 A。文件回读与 A 一致且有实际变更，A 记一次采纳，双方都不记独胜。这里的采纳指宿主写入了该版本，无法说明用户后来是否保留了它。

## 客户端进展

截至 2026 年 12 月 18 日，VS Code Copilot 已在 ShadowGauge 项目本身试用，其他客户端使用隔离样例。真实模型测试验证了调用流程，样本量尚不足以判断服务优劣。

| 入口 | 观察到的结果 |
|---|---|
| VS Code Copilot | 三轮普通开发需求触发了 10 个独立子任务的配对，10 项均完成文件核验。6 项进入[随机鼓励组](docs/user-guide.md#50-随机鼓励选模)，其中 3 项实际切换了原生子代理型号。 |
| Codex CLI | 真实主模型委派原生子代理，与 ExampleAPI 双路执行，选择和回读均完成。 |
| Cursor CLI | 使用 `--cursor-cli` 配置原生 Task，指定独立执行模型后完成三文件配对、盲评和整组回读。 |
| Cursor 桌面端 | 新建 Agent 对话后，普通运费需求自动触发三文件配对。原生子代理与 ExampleAPI 均返回候选，主模型选定原生方案，三个文件全部回读匹配。 |

安装或更新 Cursor 项目配置后，请确认 `shadowgauge` 服务已连接，再新建 Agent 对话。此次测试中，旧对话沿用了早期文件范围，直接完成开发，未产生配对。

目前 [M1 子任务配对](docs/personal-evaluation.md) 依赖主模型主动委派。[M2 检索试验](docs/context-offload.md) 用于隔离副本同题复测。Pilot 用于日常分组试用。每个工作树只能启用其中一种配置。候选请求会增加等待和用量，实际收益取决于任务、主模型和路由。

## 继续使用

- [试用指南](POC.md) 包含安装、模型选择、首次启用、故障排查和卸载方式。
- [评测方法](docs/personal-evaluation.md) 说明什么样的配对可以比较，以及如何解读计数和成本。
- [ExampleAPI 输出截断复现](docs/exampleapi-output-budget.md) 记录输出预算对多文件交付的影响和复测方法。
- [相关工作与研究方向](docs/related-work.md) 保留最初的后台回放方案及可复用组件调研。

开发时运行 `python -m unittest discover -s tests -v`。本地配置、样例工作区、评测数据库、报告和构建产物默认不提交。

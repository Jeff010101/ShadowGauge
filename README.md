# ShadowGauge

**在真实开发中，衡量哪些工作值得交给另一个模型或 API。** 主模型由开发者选择，负责理解需求、设计和验收。ShadowGauge 提供两种试验方式，分别比较子任务的实现方案和完整开发任务的检索流程。

*Evaluate coding subagents and LLM API services on everyday development tasks.*

**VS Code Copilot 的日常评测**请从[个人试用指南](docs/user-guide.md)开始。Pilot 可在同一项目的新会话间随机比较 Native 与 Hybrid。ExampleAPI 可以做检索、评审、代码实现、测试编写或故障诊断。主模型负责实际写入和执行命令。[产品路线图](docs/roadmap.md) 记录开发顺序和验收缺口。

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

同一个服务可以在不同请求上路由到不同模型。报告按请求的服务与策略分组，并在服务返回模型名称时保留该字段。也可以用两套 Chat Completions 接口进行对照，两路都使用同一个请求适配器。

**胜出和采纳分别统计。** 例如两份实现都正确，主模型判平局后选用 A。文件回读与 A 一致且有实际变更，A 记一次采纳，双方都不记独胜。这里的采纳指宿主写入了该版本，无法说明用户后来是否保留了它。

## 客户端进展

截至 2026 年 12 月 17 日，VS Code Copilot 已在 ShadowGauge 项目本身试用，其他客户端使用隔离样例。真实模型测试验证了调用流程，样本量尚不足以判断服务优劣。

| 入口 | 观察到的结果 |
|---|---|
| VS Code Copilot | 普通的统计功能需求自动触发实现和测试两个文件的整组评审。首次允许 MCP 工具后，原生子代理和 ExampleAPI 均返回方案。主模型选中原生方案，两个文件回读均匹配。 |
| Codex CLI | 真实主模型委派原生子代理，与 ExampleAPI 双路执行，选择和回读均完成。 |
| Cursor CLI | 使用 `--cursor-cli` 配置原生 Task，指定独立执行模型后完成三文件配对、盲评和整组回读。 |
| Cursor 桌面端 | 新建 Agent 对话后，普通运费需求自动触发三文件配对。原生子代理与 ExampleAPI 均返回候选，主模型选定原生方案，三个文件全部回读匹配。 |

安装或更新 Cursor 项目配置后，请确认 `shadowgauge` 服务已连接，再新建 Agent 对话。此次测试中，旧对话沿用了早期文件范围，直接完成开发，未产生配对。

目前 [M1 子任务配对](docs/personal-evaluation.md) 依赖主模型主动委派。[M2 检索试验](docs/context-offload.md) 用于隔离副本同题复测。Pilot 用于日常分组试用。每个工作树只能启用其中一种配置。候选请求会增加等待和用量，实际收益取决于任务、主模型和路由。

## 继续使用

- [试用指南](POC.md) 包含安装、模型选择、首次启用、故障排查和卸载方式。
- [评测方法](docs/personal-evaluation.md) 说明什么样的配对可以比较，以及如何解读计数和成本。
- [相关工作与研究方向](docs/related-work.md) 保留最初的后台回放方案及可复用组件调研。

开发时运行 `python -m unittest discover -s tests -v`。本地配置、样例工作区、评测数据库、报告和构建产物默认不提交。

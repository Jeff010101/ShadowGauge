# ShadowGauge

**在日常开发中，用同一个子任务比较原生子代理和候选 API。** 主模型负责理解需求、拆分任务和匿名评审。开发者照常描述需求，ShadowGauge 在本地记录两路结果、耗时、用量和最终采用的实现。

*Paired evaluation of coding subagents and LLM API services on everyday development tasks.*

## 三步看一次结果

在仓库根目录使用 Python 3.11 或更高版本。核心程序只依赖标准库。

```powershell
python build.py
python ShadowGauge.pyz demo
```

打开终端最后打印的 `report.html`，逐条数据在同目录的 `pairs.csv`。演示使用本机回环服务和固定响应，无需 API 密钥。接入真实服务前，请先阅读[安装和数据范围](POC.md)。

## 一次配对如何工作

```text
普通开发需求
  ↓
主模型选取已获授权的单文件任务，固定需求和初始源码
  ├─ A  客户端原生子代理       ─┐
  └─ B  固定模型或 ExampleAPI 路由 ─┘ 并行生成
  ↓
主模型匿名评审 X、Y，决定采用、综合或拒绝
  ↓
宿主编辑文件并回读核对，ShadowGauge 记录结果
```

同一个服务可以在不同请求上路由到不同模型。报告按请求的服务与策略分组，并在服务返回模型名称时保留该字段。也可以用两套 Chat Completions 接口进行对照，两路都使用同一个请求适配器。

**胜出和采纳分别统计。** 例如两份实现都正确，主模型判平局后选用 A。文件回读与 A 一致且有实际变更，A 记一次采纳，双方都不记独胜。这里的采纳指宿主写入了该版本，无法说明用户后来是否保留了它。

## 客户端进展

截至 2026 年 12 月 17 日，以下结果来自隔离样例。真实模型测试验证了调用流程，样本量尚不足以判断服务优劣。

| 入口 | 观察到的结果 |
|---|---|
| VS Code Copilot | 普通开发请求触发原生子代理与 ExampleAPI，主模型完成盲评和写入核对。 |
| Codex CLI | 真实主模型委派原生子代理，与 ExampleAPI 双路执行，选择和回读均完成。 |
| Cursor CLI | 使用 `--cursor-cli` 配置原生 Task，指定独立执行模型后完成双路评审和回读。 |
| Cursor 桌面端 | 启用项目 MCP 服务后连接成功，注册了 8 个工具。普通请求能否自动触发双路执行并完成采纳仍待验证。 |

当前版本是 [M1 · Personal Evaluation](docs/personal-evaluation.md) 的原型。自动委派取决于客户端、模型和工具权限。候选 API 可能带来等待与额外费用，主模型选中的实现会影响交付。跨项目触发率、长期保留率和日常开发开销仍待测量。

## 继续使用

- [试用指南](POC.md) 包含安装、模型选择、首次启用、故障排查和卸载方式。
- [评测方法](docs/personal-evaluation.md) 说明什么样的配对可以比较，以及如何解读计数和成本。
- [相关工作与研究方向](docs/related-work.md) 保留最初的后台回放方案及可复用组件调研。

开发时运行 `python -m unittest discover -s tests -v`。本地配置、样例工作区、评测数据库、报告和构建产物默认不提交。

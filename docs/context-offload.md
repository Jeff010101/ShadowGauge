# M2 · VS Code Copilot 上下文卸载试验

目标是让 ExampleAPI 先读项目资料，主模型根据已有证据决定是否补读。评测单位是一条新会话中的完整开发任务。M1 的采纳率和胜率不能直接用于这项试验。

## 执行路径

| 路线 | 优点 | 局限 |
|---|---|---|
| 原生子代理或 MCP 检索工具 | 主模型可随时提出具体问题 | 主模型可能完全不委派 |
| 读取工具完成后补充说明 | 可以跟踪检索过程 | 原文也进入上下文，可能增加用量 |
| 读取工具完成后替换返回值 | 可以缩短单次返回 | 容易改变精确读取的语义，需要处理重读和遗漏 |
| 新会话启动时检索，M2 当前实现 | 主模型第一次规划前即可取得证据 | 首轮需要等待一次服务请求，后续追问不会重复触发 |

本机选择 [VS Code 的 Copilot 会话](https://code.visualstudio.com/docs/agent-customization/hooks)。项目仅安装一个 [sessionStart 钩子](https://docs.github.com/en/copilot/reference/hooks-reference)，不改写工具返回内容。主模型仍可读取任意获准的原文。ExampleAPI 只负责阅读、定位和归纳，不能运行命令或编辑文件。

## 运行一次对照

1. 在同一提交上准备两个干净的 Git 副本，分别用于 Native 和 Hybrid。都不要安装 M1。保留相同的项目指令、模型、推理档位、工具权限和验收要求。先固定测试，再发任务。
2. Native 直接打开原生 Copilot。仅在 Hybrid 副本的根目录执行下列命令。首次从源码使用时先在 ShadowGauge 目录执行 `python build.py`。也可把第一行指向单独构建的 M2 包。

```powershell
$sg = "$HOME\projects\ShadowGauge\ShadowGauge.pyz"
$setup = @(
    'install', 'vscode', '.', '--exampleapi', '--context-first',
    '--allow', 'shadowgauge/*.py', '--allow', 'tests/*.py',
    '--max-source-bytes', '42000', '--timeout', '45', '--limit', '1'
)
python -I $sg @setup --dry-run
# 核对授权范围后执行
python -I $sg @setup
```

3. 分别在两个副本中新建本地 Copilot Agent 会话，逐字发送同一份需求，等一组结束再启动另一组。无需在提示里点名 ExampleAPI。每次比较只用一条用户消息，独立跑同一套验收。重复实验时交换先后顺序。
4. 依据工作区和时间定位本机 `$HOME\.copilot\session-state\<会话编号>\events.jsonl`。日志可能含源码和对话，仅本机使用。按 Native、Hybrid 的顺序传入，安装时若设置了 `--data`，报告和卸载也要使用同一目录。

```powershell
python -I $sg context-report $nativeEvents $hybridEvents
python -I $sg uninstall vscode .
```

## 数据与回退

- **自动发送**。新会话命中检索条件后，会把首条需求和选中的完整文件内容（含路径、行号）发送至指定服务。使用 ExampleAPI 时沿用本地密钥。范围必须由 `--allow` 明确指定，使用 Git 索引中的路径和磁盘上的当前版本，可能包含未提交的编辑。只在允许共享这些内容的项目中启用。首次需求中写“这次不要使用 ShadowGauge”可以跳过。敏感信息检测无法覆盖所有秘密。
- **预算**。使用本地增量关键词索引，优先匹配明确提及的路径和文件名，最多选 5 个文件。首条需求和源码预算默认为 12,000、64,000 字节，超限不截断文件。示例限制每个工作区每天一次请求，按 UTC 重置。每个会话最多调用一次，恢复会话不调用。失败也占用次数。
- **证据**。服务选择文件编号和行号范围。ShadowGauge 从本地重建原文，并单独标记未经核实的分析。上下文包最多 120 行源码、总计 6,800 字节。超时、无匹配、非法定位或源文件变化时保留正常 Copilot 流程。单独的请求台账只存会话摘要和统计数据，客户端自己的会话记录可能包含原文。

## 读数

`clean_pair` 检查提示、主模型、推理档位、会话完成状态、交互和报错，并核对 Hybrid 的本地投递记录和钩子回执。它无法证明两份工作树相同、主模型采信了哪些信息或代码正确。检查 `read_telemetry_complete` 后再比较 `view`、`grep`、`glob` 的工具返回 Token。这里不包含钩子注入内容、命令输出、缓存或模型生成的 Token。

`wall_s` 从用户消息计到最后一轮模型结束，含钩子等待，不含外部验收。`first_edit_s` 计到首次编辑工具调用。会话未写出模型用量时，`copilot_usage` 为 `null`。单独记录 Copilot 的原始用量字段和 ExampleAPI 报告的输入、输出，不能直接相加当作费用。回退也应保留在实际部署的成本与可用性统计中。

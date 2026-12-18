# ShadowGauge 个人使用指南

[项目概览](../README.md) · [其他客户端和完整参数](../POC.md) · [指标口径](personal-evaluation.md)

## M1 子任务配对

以下以 Windows、PowerShell、VS Code Copilot 和 ExampleAPI 为例。**每个项目按客户端安装一次，之后照常提开发需求。** Codex、Cursor 和 Claude Code 的参数见下方。新的克隆或工作树使用单独的配置。已经装好的项目可直接跳到第 2 步。

每次新需求和追问都可产生多次配对。主模型先识别能独立验收的工作，相关的实现和测试可放在同一组。项目指令和会话钩子引导主模型主动委派。每轮读代码、改代码时，若还没有开始配对，各阶段至多提醒一次。每次评审结束也会提示继续处理下一项工作。提醒本身不调用 API，不限制配对数量。

## 1. 在想要开发的项目里启用

在 VS Code 打开目标仓库的根目录，再打开 PowerShell 终端。以下示例假定 ShadowGauge 放在 `$HOME\projects\ShadowGauge`。如果放在别处，只改第一行。`.` 代表当前终端的工作目录。

```powershell
$sg = "$HOME\projects\ShadowGauge\ShadowGauge.pyz"
Get-Location
Test-Path -LiteralPath $sg
Test-Path -LiteralPath "$HOME\.config\exampleapi\key"
```

两个检查都应返回 `True`。如果是刚克隆的 ShadowGauge 仓库，用 Python 3.11 或更高版本运行 `python "$HOME\projects\ShadowGauge\build.py"` 生成发行包。保留发行包位置。ExampleAPI 密钥文件只存一行令牌，安装和日常运行无需把密钥粘贴到聊天、命令或项目配置。

### 选择评测范围，先预览

希望每条需求都尝试 A/B 时，使用 `--all-tasks`。主模型会尝试配对每个能独立验收的子任务，包括小改动、只读问答、代码评审、方案设计、文档、脚本、配置和测试。一个子任务可以涉及多个文件。

**实际发送范围**由本次子任务决定。原生子代理领取任务时，ExampleAPI 会收到完整的子任务说明和所选文件的相对路径、完整文本。纯问答可以只发问题。安装时不会上传仓库。只有在项目允许这样共享内容时才使用全任务模式。

```powershell
$setup = @(
    'install', 'vscode', '.', '--exampleapi', '--paired', '--replace',
    '--all-tasks',
    '--max-output-tokens', 'auto', '--timeout', '600', '--limit', '0'
)
python -I $sg @setup --dry-run
```

- `--replace` 可从 Pilot 切换，保存原配置供回滚。受管文件有外部改动时会停止。切换后新开对话，既有对话不会自动加载新的 MCP 工具。
- `--dry-run` 只预览配置文件，不验证匹配到了哪些源码，也不调用模型。
- `--all-tasks` 允许在项目中修改和新增 UTF-8 文本文件，包含常见的项目隐藏路径，如 `.github/workflows` 和 `.gitignore`。在 Git 仓库根目录使用时，需要能运行 `git` 检查忽略规则。Git 忽略的本地文件、其他未开放的隐藏路径、链接和检测到的敏感材料会被跳过。二进制文件可在本地参与产物评测，不随源码发送给两路。检测不能识别所有秘密。删除、重命名和执行命令可比较两份建议，具体操作由主模型负责。
- 如果只允许发送指定范围内的文本，把 `'--all-tasks',` 这一行换成 `'--allow', 'src/*.py', '--allow', 'tests/*.py',`，按项目修改路径。`*` 可跨子目录。连续配对模式仍可评测问答和小改动，涉及的文件必须都在指定范围内。两种模式互斥。
- `--worker-model` 可在安装时指定 A 路原生子代理。未指定时参与下方的随机选模实验。主模型在聊天窗口选择。Copilot 的子代理可能继承主模型，也可能使用角色或调用指定的型号。B 路默认使用 `exampleapi/code`。要按评审型号分组无需改变任何模型设置。
- **`--limit 0` 关闭本地每日配对次数限制，可能增加用量和等待时间。** 连续配对模式默认不限每天、每会话的配对数。可用正整数设置每日预算，按 UTC 日界重置。
- 示例用 `auto` 申请 ExampleAPI 当前路由公布的最大输出量，给长任务预留 600 秒。收到回复就继续，评审、编辑和测试另计。可以用 `--timeout` 调整等待时间。

候选服务的上下文和输出能力仍有限。默认不截断需求或源码，也不指定输出 Token 上限。未领取的票据 15 分钟后过期，待评审内容最多保留 24 小时，之后访问数据库时清理。单份文本输出最多 1 MiB，服务响应最多 8 MiB。超出时跳过或记录失败。双跑会增加用量和等待。即使无需重复提醒，匹配的读取和编辑事件也会启动本地钩子。

确认当前目录、发送范围和模型后，在**同一个终端**执行安装。

```powershell
python -I $sg @setup
git status --short
```

安装会创建或更新以下文件。个人试用时检查 Git 差异，避免把个人路径和配置提交给团队。对于原本没有、仅供自己使用的文件，可将对应路径逐行放进本仓库的 `.git/info/exclude`。已经由 Git 跟踪的文件仍需检查差异。

| 项目文件 | 用途 |
|---|---|
| `.vscode/mcp.json` | 启动本地 ShadowGauge 服务 |
| `.github/copilot-instructions.md` | 告诉主模型何时自动委派 |
| `.github/agents/shadowgauge.agent.md` | 默认的原生执行代理 |
| `.github/hooks/shadowgauge.json` | 会话启动、后续提问和工具执行后的本地提醒与请求关联 |

### 在 Codex、Cursor 和 Claude Code 中使用 M1

在目标仓库根目录运行上面的 PowerShell 示例，把 `$setup` 里的 `vscode` 换成对应参数。每次都先预览发送范围。下表是安装后要在客户端核对的内容。

| 入口 | 客户端参数 | 首次使用要检查的内容 |
|---|---|---|
| Codex CLI / 桌面 | `codex` | 打开同一项目根目录，确认项目 MCP 和两个[项目钩子](https://developers.openai.com/codex/hooks/)都已获信任。命令行能用时，桌面会话的信任状态仍需单独核对。 |
| Cursor 桌面 | `cursor` | 在 Customize → MCPs 确认 `shadowgauge` 已连接，使用 Agent 模式。更新程序后如果出现 `Connection closed`，打开该服务点 Reload，再新建对话。 |
| Cursor CLI | `cursor`，并向 `$setup` 追加 `'--cursor-cli'` | 用 `agent mcp list` 和 `agent mcp list-tools shadowgauge` 检查连接和工具，再确认当前进程允许调用。该模式使用通用 Task，项目配置会增加 ShadowGauge 工具许可，保留已有拒绝项。 |
| Claude Code | `claude` | 核对项目 `.mcp.json`、[钩子](https://code.claude.com/docs/en/hooks)和 `shadowgauge` 子代理。运行 Claude Code 的机器需要分别能访问主模型和候选服务。 |

Cursor 桌面和 CLI 使用不同的委派配置。在同一目录用 `--replace` 切换，或在两个工作树分别配置。Cursor CLI 非交互测试中，只有在独立目录确认服务器清单仅包含 ShadowGauge 后，才给测试进程使用了 `--approve-mcps`。这个选项会批准所有已配置的 MCP 服务，不建议加入通用启动命令。

用相同的客户端参数查询结果，例如 `python -I $sg status cursor .`。查看 `hook_seen`、`latest` 里的 `stage`、`selected` 和 `trigger`。仅收到会话启动事件时，Cursor CLI 可以按当前会话发起配对，但无法核实每条用户输入。此时仍会检查委派说明和文件范围。`session_only` 计入配对结果，不纳入请求覆盖率。需要确保某个请求完全不外发时，可以先用 `python -I $sg pause cursor .` 暂停。

使用远程客户端前，请分别确认两路服务都能从目标环境访问。

若远端已有通过环境变量提供的 ExampleAPI 凭据，可以将 `--exampleapi` 换为 `--url https://api.example.invalid/v1/chat/completions --model exampleapi/code --key-env SHADOWGAUGE_B_KEY`，保留 `--max-output-tokens auto`。自动查询预算只对这个完整地址生效。用 `status` 中的 `key_available` 确认当前进程能读到密钥，再检查 `latest`。

- `native_status` 和 `candidate_status` 分别表示原生子代理与候选服务的交付状态。`candidate_connection_reason=reset` 表示连接被重置，单凭这个字段无法判断是哪一端导致的。
- 对编辑任务，`selected=a` 表示评审选中原生，`selected=b` 表示选中候选。只有 `stage=verified` 且 `readback=match` 才能确认整组改动已经写入并匹配。多文件回读不符时，`sg_confirm` 向当前主模型返回 `differing_paths` 方便检查，不自动覆盖工作区。

### Copilot 子代理长时间没有反馈

在 VS Code 本地 Copilot 中，权限确认可能让已经完成的后台任务迟迟无法通知主模型。M1 在发起新配对前检查同一工作区、同一会话的本地代理状态。若普通后台代理仍在运行，钩子会跳过这次 `sg_prepare`，提示主模型直接完成当前工作。已有配对仍可继续，代理结束后即可评测新的子任务。跳过的工作不计为任一路失败。

这个检查依赖[项目钩子](https://code.visualstudio.com/docs/agent-customization/hooks)和本地会话记录。缺少记录时仍走客户端原有权限流程。升级后在新对话中使用，已有的待确认请求不会被自动处理。若看到 `confirmation pending`，先核对请求，按需要允许或拒绝。拒绝后可继续常规开发，无需寻找或补填评测编号。

运行 `python -I $sg status vscode .`，查看 `last_request`。下列字段只在能关联到本工作树、本次请求的 Copilot 事件时提供。没有记录时无法判断是否仍在运行。查询只读取本地事件，不会启动模型或批准工具。

- `pending_tools` 列出仍在等权限的 ShadowGauge 工具。`pending_tool_since_ts` 是最早一项开始等待的 Unix 时间戳。`max_sg_permission_wait_ms` 是本次请求中已经结束的单次 SG 权限等待的最长毫秒数，和 ExampleAPI 推理耗时分开统计。
- `pending_other_permissions` 列出其他仍在等待的权限类别。比如 `shell` 表示终端命令在等确认，即使没有 SG 工具在等待，也可能影响主对话。这里不显示命令或文件内容。
- `active_subagents` 是已观察到启动、尚未观察到结束的子代理数。其中能明确认出名称为 `shadowgauge` 的数量见 `active_named_sg_workers`。`nested_task_calls` 统计子代理自己发起的委派次数。
- `session_lock_timeouts` 只统计主会话报告的锁超时。对照 `last_parent_message_ts` 和 `last_subagent_completed_ts` 两个 Unix 时间戳，判断是否出现了子代理已完成、主会话却没有后续消息的情况。日志反映宿主记录的事件，不能证明界面收到了消息。
- 如果子代理已经结束，先检查工作区差异和测试，再让主模型汇总已有结果。不要直接重跑整组任务。若会话无法接收消息，先保存当前工作，再另开会话从已有改动继续。

### 同一仓库的其他工作树

对已在一个工作树启用 M1 的项目，可选择另一个已存在的 Git 工作树，沿用相同客户端、服务、范围和预算。先确认目标路径，再去掉 `--dry-run` 安装。

```powershell
python -I $sg install-worktree vscode . ..\my-feature --dry-run
```

每个工作树有自己的会话、票据、指标和暂停开关。不会自动启用其他工作树。源配置暂停时无法复制，已安装的目标需要单独暂停。预览不会写入项目，也不会调用模型。

## 2. 日常开发

1. 安装后重新打开目标项目，按 `Ctrl+Alt+I` 打开聊天。在会话选择器里选 **Copilot**，新建 **Agent** 对话，选择你常用的主模型。
2. 照常提需求，例如“给订单总价加上满额免邮规则，保留原有接口，补上门槛上下和空订单的测试并验证。”无需点名 ShadowGauge 或要求使用子代理。
3. 若弹出工具确认，核对服务名是 `shadowgauge` 和请求内容。愿意允许本次会话时选 **Allow in this Session**。客户端可能按工具分别提示，新会话也可能再次询问。
4. 按平时的流程查看代码差异与测试。模型会匿名比较两份方案，决定采用、综合或拒绝。全任务模式通过项目指令和会话启动钩子引导主模型，实际委派仍由主模型决定。工具、权限或模型不可用时，开发流程可以照常继续。

若客户端支持逐轮提示钩子，可以在需求里加一句“这次不要使用 ShadowGauge”。钩子收到这条请求后会停用本轮的配对标识。仅有会话事件的 CLI 无法保证识别这句话，需要停用时先暂停。暂停整个工作树可用 `python -I $sg pause vscode .`，已发请求可能完成。恢复使用 `python -I $sg resume vscode .` 并新开对话。

### 50% 随机鼓励选模

各客户端的 `--paired` 默认按**每个可独立验收的子任务**随机分组。同一次请求可以同时出现两种策略。未指定 `--worker-model` 时生效，已指定的执行型号保持不变。无需修改主模型、配置新服务或在需求里提示代理。

- `default` 由客户端照常委派。主模型可以选用不同型号。
- `encouraged` 让主模型查看当前会话里原生委派工具的 `model` 选项，排除自定义端点和路由。对应工具分别为 Copilot 的 `task`、Codex 的 `spawn_agent`、Cursor 的 `Task` 和 Claude Code 的 `Agent`。主模型根据难度、能力和成本自主选择，可保留当前型号。它通过本地 `sg_dispatch` 回报列表和选择，再将选定 ID 显式传给原生委派工具。

两组使用同一个没有型号偏好的原生子代理。ShadowGauge 不预选、排序或随机抽取具体型号。50% 是进入鼓励组的概率。看不到列表、未选择或选项不匹配时，委派沿用客户端默认行为。

仅在 VS Code Copilot 中，主模型选好型号后，如果在调用原生子代理时漏填了 `model`，`preToolUse` 钩子会尝试补上它自己选的型号。补填仅匹配当前会话、本轮任务和原样转发的 ShadowGauge 票据。已有的显式型号保持不变。升级已有安装时，用原参数执行 `--replace` 更新项目钩子，再新建 Agent 会话。若缺少 `sg_dispatch`，重启 ShadowGauge MCP 服务。

两组都在原生代理领取任务后调用 ExampleAPI。重试沿用原分组，不重复发起候选请求。提示只发给负责委派的主模型，两路收到相同的任务说明和源码。已安装过带型号偏好的附加代理时，用原范围和服务参数按第 1 步执行 `--replace`，重新加载 VS Code 窗口并新建 Agent 对话，防止沿用旧配置和上下文。

报告「随机鼓励 · 自主选模」只比较 `catalog_dispatch` 的两组。历史策略单列。命令行状态下分别查看 `worker_experiment.default.by_policy.catalog_dispatch` 和 `worker_experiment.encouraged.by_policy.catalog_dispatch`。有已启动任务后才会出现对应版本。

- `catalogs_reported` 统计主模型回报非空列表的任务数。列表来自主模型对客户端选项的读取，可能不完整。ShadowGauge 只保存去重后的候选数量和选择，Copilot 自己的工具日志可能保留调用参数。
- `parent_choices` 是主模型在选型步骤报告的选择，`requested_models` 取自宿主记录的委派参数，`executed_models` 是客户端实际执行的型号。宿主可能先记录参数再应用钩子，因此出现「未指定」时仍应核对执行型号。三者不一致时保留原分组。
- `choices_matched / choices_observed` 统计明确选型且能识别实际执行型号的任务里，两者相符的比例。回报了列表却没有作出选择的任务仍计入鼓励组和换型率。
- `different_rate` 只统计能同时核实委派时主模型和实际执行型号的任务。未明确传参时，仍以执行记录为准。
- 各组顶层的 `assigned` 和 `started` 用于检查所有版本的分配与启动总量。CSV 保留策略版本、分组、委派、执行和评审记录。

### 排查候选输出截断

对 ExampleAPI 长任务，建议用第 1 步的 `--max-output-tokens auto`。ShadowGauge 在每次生成前查询同一服务的 `GET /v1/models`，只取所选路由的 `max_output_tokens` 作为请求的 `max_tokens`。查询不含任务和源码。该值是单次上限，实际生成量见 B 路输出 Token 计数。长回复可能增加时间和费用。

`status` 显示配置和最近配对的 `candidate_output_budget`、`candidate_budget_source`。来源为 `exampleapi_catalog` 表示使用了目录值。若目录不可用或缺少有效上限，来源为 `catalog_unavailable`，本次省略参数，沿用服务默认值。CSV 也记录自动模式的预算与来源。显式设置正整数可指定固定预算。省略安装选项或设置 `0` 使用服务默认值，仍可能截断。

服务返回 `finish_reason=length` 时，ShadowGauge 记录 `output_limit`，不采纳残缺结果，不计入有效胜率。请求超时单独记录为 `timeout`。自动模式无法突破实际模型的上下文、输出能力或网关超时。

多文件改动需要返回完整文件，即使只改几行也可能触及输出上限。截断的候选无法被选中。若原生方案完整，主模型仍可采用它并核验写入，也可以拒绝候选后继续处理。已发生的等待和用量仍计入运行记录。分析日常效果时请同时查看候选交付率和有效配对胜率，避免漏看失败的请求。详见 [ExampleAPI 复测记录](exampleapi-output-budget.md)。

### 生成图片、文档和数据

照常描述需要交付的文件和验收要求。VS Code 的 M1 连续配对支持只交付生成结果，也支持同时交付生成脚本和多个输出。无需额外开启开关。已有服务升级后，若工具列表缺少 `sg_inspect`，在 VS Code 的 MCP 服务列表中重启 `shadowgauge` 并新建 Agent 对话。

两路根据同一份任务和选定的文本源码编写生成代码。作为 `assets` 的本地输入和已有输出仅发送相对路径，文件本身复制到两个独立目录。目录不是安全沙箱。主模型先检查两份代码，只在安全、获准且条件相同时运行。宿主可能要求确认。无法安全执行时可以跳过，原任务继续。

超长图和大表格宜用脚本在本地按目标尺寸或行数生成。这样模型只需返回生成代码。评审缩略图不改变交付原图的尺寸。

| 交付物 | 检查内容 |
|---|---|
| PNG、JPEG 等常见位图 | 检查能否解码和尺寸，返回标有 X、Y 的 PNG 缩略图供主模型看图。动图和多页图仅预览首帧 |
| PDF、DOCX、XLSX、PPTX | 检查页数或文档内部结构，统计段落、工作表或幻灯片。排版、公式和业务结果仍需主模型用合适的工具核验 |
| JSON、CSV、TSV、SVG、XML | 解析并返回结构信息。主模型另行核对实际数据、图形和需求 |
| 其他格式 | 只核对文件存在、非空、内容变化与最终字节。没有可验证的验收依据就跳过胜负统计 |

位图和 PDF 分别需要运行 MCP 的 Python 环境可导入 `Pillow` 和 `pypdf`。缺库、文件损坏或有任一产物缺失时，这一对不计入有效胜负。Office 检查只读压缩包中的 XML，累计超过 128 MiB 时停止解析。原始素材不会由 ShadowGauge 作为附件上传到 ExampleAPI。生成的图片预览会交给宿主主模型，可能进入客户端日志。不要用敏感素材评测。需要两路直接看原图才能理解的任务暂不适用。

## 3. 查看实际采纳结果

在目标仓库根目录运行。打开输出路径中的 `report.html`，同目录的 `pairs.csv` 有逐次记录。

```powershell
$sg = "$HOME\projects\ShadowGauge\ShadowGauge.pyz"
python -I $sg status vscode .
python -I $sg report vscode . --days 30
```

状态按本次安装统计。先看`eligible_requests`初筛通过的用户请求数、`requests_with_pairs`已启动配对的请求数、`pairs_started`启动的子任务数、`valid_pairs`可比盲评数及`verified_edits`文件回读确认数。覆盖率按请求计算，一条请求可以产生多次盲评。默认报告显示本次安装近 30 天的数据。切换模式保留本地历史。

排查一次任务时先看 `last_request`。它只汇总最近一条被记录的用户请求。`screening=opt_out` 表示检测到禁止外发的措辞，例如 `no network`。即使这句话可能只在描述脚本，当前也会跳过整轮。`eligible` 且 `pairs_started=0` 表示还没有子代理领取任务，可能正在等工具授权，也可能没有委派。若 `pending_tools` 列出 `sg_prepare` 等工具，最近这条请求的本地日志里有未结束的确认。以客户端实际弹窗为准，日志缺失时此字段为 null。`latest` 显示最近启动的几对，可能来自更早的请求。

`artifacts` 分别统计启动、已检查、有效评审和完成写入核对的配对数。

### 看主模型的选择倾向

个人报告先展示**评审与两路执行模型均不同**的主要对照。状态里的 `judge_groups.neither` 对应这一组，CSV 可筛选「计入主要对照」为「是」。只统计真实、有效且三方型号可核实的原生配对。若客户端一直沿用主模型，主要对照可能为空。未知或只返回路由名的样本不补入该组。

其余分组为 `native_only`（仅 A 与评审同型号）、`candidate_only`（仅 B 相同）、`both`（三方同型号）和 `unknown`（无法核实）。`judge_overlap` 保留只看 A 与评审的旧口径。展开报告中的任务与型号明细，可以对照同类任务、同一对执行模型在不同评审下的选择。

选择率按各组全部有效盲评计算，平局后选用也算一次选择，综合和均拒绝保留在分母。独胜、选用和文件写入分别记录。没有有效样本时选择率显示为空。分组结果描述使用表现，无法单独证明评审偏好。

状态和报告按工作区和配对 ID 读取本地 Copilot 事件。缺失或冲突记为未知，配置的 `--worker-model` 不代替实测值。宿主记录的子代理总 Token 可能含缓存，与 API 的输入、输出分别展示。

在 `by_arm` 中，a 为原生执行，b 为候选 API。`attempts` 只计已收到状态的执行结果，`with_usage` 是同时报告输入和输出用量的结果数，失败返回的有效用量也会计入。没有用量时显示 null。不要把缺失值当成零，也不要把双跑期间的消耗直接当成替换后的节省。

| CSV 记录 | 如何理解 |
|---|---|
| `选择=A` 且 `文件状态=verified` | 已回读确认采纳客户端原生子代理的整组改动 |
| `选择=B` 且 `文件状态=verified` | 已回读确认采纳 ExampleAPI 的整组改动 |
| `类型=answer` 且 `文件状态=decided` | 只读评审已结束。`选择` 显示主模型选中的一路，综合或拒绝可留空。可比样本计入胜率，所有只读任务都排除在文件采纳率之外 |
| `文件状态=selected` | 已选择，尚未确认整组文件写入一致。查看 `readback` 或 CSV 的「回读结果」列。`pending` 表示尚未核对，`text_mismatch` 表示文本不同，`artifact_mismatch` 表示产物或本地输入不符。旧记录缺少此字段时无法细分。 |
| `计入胜率=否` | 查看排除原因。某一路可能被采用，但这次不适合比较胜负 |

盲评标签 X、Y 每次随机分配。实际来源以报告的 A、B 为准。原生子代理的 Token 数据可能为空，不能按零计算。默认数据在发行包旁的 `.shadowgauge` 目录，每个工作区和客户端分开保存。

## 4. 修改范围或停用

先等正在运行的任务结束，在目标仓库根目录执行以下命令，然后重新打开项目。

```powershell
$sg = "$HOME\projects\ShadowGauge\ShadowGauge.pyz"
python -I $sg uninstall vscode .
```

卸载会还原安装前的项目配置，保留本地评测记录。若受管文件已被修改，卸载会停止，先核对并保存自己的改动。调整范围、模型或预算时可按第 1 步预览并替换配置。如需回到前一份配置，在卸载前使用 `python -I $sg restore vscode .`。

## 没有产生配对时

- **没有工具**。核对打开的目录和安装目录是否一致，确认使用 Copilot 会话，检查 `shadowgauge` 服务是否已连接，并在配置更新后新建对话。
- **能看到工具但没有评测记录**。检查本次会话是否加载了当前项目规则、原生子代理和指定模型是否可用。限定模式还要检查文件是否满足 `--allow`。只有 `sg_prepare` 表示刚准备好需求，原生子代理首次成功领取后才会启动双路执行。
- **B 路失败**。检查本机密钥文件、服务连通性和每日额度。不要把密钥或含源码的完整日志发到聊天中。
- **显示 `No data for this workspace`**。确认终端路径、客户端和安装使用的 `--data` 目录一致。尚未启动服务的项目也可能暂无数据。

## M2 会话级对照 · Pilot

如需评估直接卸载对完整开发会话的影响，可另行选择 **compare + adaptive**。配置后在当前工作树新建 Copilot Agent 会话，直接描述需求。主模型负责决定怎么改、写入和运行测试。Hybrid 可以在主模型规划前并行准备实现和测试，并在后续编辑、验证失败或启动原生子代理后追加分析。Native 只做本地观察。

下例每 4 个符合条件的新会话随机选 3 个 Hybrid、1 个 Native。**75% 是分组比例**，实际交付、采纳和用量另计。一个会话只跑一条工作流。想给同一子任务同时生成两份实现做匿名评审，请使用上方 M1 指南。

### 首次使用

在目标项目根目录的 PowerShell 终端运行。这里假设 ShadowGauge 仓库放在 `$HOME\projects\ShadowGauge`。新工作树单独安装。已具备 Pilot 包时可以略过构建。

```powershell
$repo = "$HOME\projects\ShadowGauge"
$sg = "$repo\ShadowGauge-Pilot.pyz"
python "$repo\build.py" --pilot
python -I $sg status vscode .
```

**先选数据范围。** 只想本机记录时运行 `python -I $sg install vscode . --pilot observe`。在允许向 ExampleAPI 分享当轮用户需求和所选文件完整内容的项目里，可直接使用下面的对照配置。ExampleAPI 密钥沿用 `~/.config/exampleapi/key`，不要把密钥写进聊天、项目或命令。

```powershell
$setup = @(
    'install', 'vscode', '.', '--pilot', 'compare', '--strategy', 'adaptive',
    '--hybrid-percent', '75', '--defer-validation', '--exampleapi', '--all-tasks', '--wait', '30', '--timeout', '35',
    '--limit', '0', '--session-limit', '0', '--max-output-tokens', '6000',
    '--replace'
)
python -I $sg @setup --dry-run
python -I $sg @setup
python -I $sg preview vscode . "检查模型配置的默认值和边界测试"
```

- `--replace` 只迁移当前工作树由 ShadowGauge 管理且完整的配置，保留上一次配置供 `restore` 恢复。遇到用户改动会拒绝覆盖。`--dry-run` 预览配置文件，`preview` 在已安装项目离线显示选中的相对路径、字节数和索引统计。两者均不请求模型。
- `--all-tasks` 开放项目内合格文本。若要缩小范围，改用一个或多个 `'--allow', 'src/*.py'`。自动检索只读取 Git 已跟踪文件的当前磁盘内容，可能包含未提交修改。按关键词推断时最多选 5 个，`adaptive` 对用工作区相对路径点名的文件可超过 5 个，仍受总字节数约束。默认单条需求上限 32,000 字节，选中文本总计 64,000 字节。可用 `--max-task-bytes` 和 `--max-source-bytes` 调整。Pilot 使用 0 表示采用默认预算。大文件跳过，不截断。链接、敏感内容、二进制等会被过滤，自动检测无法保证识别所有私密信息。
- `--wait` 是每次触发的检索和请求合计等待预算，默认 12 秒，示例为 30 秒。首轮并行的两个请求共享等待预算，各占一次请求额度。后续触发会再产生等待。另有宿主、进程和数据库开销。超时、无匹配或输出无效时继续原生开发。每日上限按 UTC 重置，0 为不限次数。失败也占用请求额度。请求超时不保证服务端停止计费。
- 建议检查 `git status --short`，个人配置不要提交到团队仓库。重新加载窗口，新建本地 **Copilot Agent** 会话。照常选择主模型、描述需求，不用提工具名。旧会话可能仍有旧指令。

设计调研和评审默认只请求带文件依据的分析。比如“先梳理 cache 扩展的设计和开发目标”会优先查找架构文档和接口契约，“按设计实现 cache 扩展并补测试”可以请求补丁。明确提到的文件仍优先，且须通过同样的范围与内容检查。ShadowGauge 不会自动把旧聊天发给 ExampleAPI。若结论依赖旧讨论，主模型仍需在本机补查。

可以用上面的 `preview` 离线查看分类、选中的文件和各类材料字节数。`adaptive_initial_if_hybrid` 显示若分到 Hybrid，首轮各自将读取和允许提议修改的文件。预览不会发起调用或占用分组名额。分类和检索采用关键词规则，建议用不含敏感信息的典型任务检查效果。

### 选用执行方式

| 配置 | 适用情形 |
|---|---|
| `--pilot observe` 或 `--pilot native` | 仅本地记录。前者用于先观察，后者用于固定原生对照。 |
| `--pilot compare` | 默认每 2 个合格会话随机分配 1 个 Hybrid。`--hybrid-percent 75` 仅用于 compare，改为每 4 个分配 3 个 Hybrid。首条需求为空、过长、敏感、明确拒绝或暂停时跳过。分组之后的失败留在原组。 |
| `--pilot hybrid` | 所有符合条件的新会话都尝试 Hybrid，适合验证服务接入。 |
| `--strategy adaptive --session-limit 0` | 长会话。无会话总次数上限，不设置每分钟次数，也不会因为会话超过 24 小时而停止。仍按有效事件触发。 |
| `--strategy adaptive --session-limit 5` | 适合短期试验。整个 Hybrid 会话共用 5 次，含追问和失败。用完后本会话不再请求。 |
| `--strategy inline` | 默认，仅首轮一次。不注册 MCP，不需要额外确认 ShadowGauge 工具。主模型自己的文件和终端权限仍由客户端决定。 |
| `--strategy execute --session-limit 4` | 在首轮建议之外开放 `sg_work` 和 `sg_verify`，允许主模型继续委派实现、测试、调试、评审和检索。工具是否调用取决于主模型和宿主授权。客户端可能询问 Allow in this Session。 |
| `--strategy research` | 仅提取定位、原文和分析，不请求编辑。 |

`execute` 中的主模型还可以把子任务说明、诊断摘要和明确指定的项目文件发送给服务，包含符合范围且未被忽略的新增文件。新文件需要列为目标。候选服务不能直接写文件或运行命令。主模型可采用、调整或弃用建议，再由宿主运行测试。会话票据只用于当前工作树的 Hybrid 工具，有效期 24 小时，暂停、卸载和检测到退出请求会撤销。不要分享票据。

### 长对话中哪些情况会让 ExampleAPI 停下来

- **次数与费用**。示例的 `--session-limit 0 --limit 0` 分别取消会话和项目每日请求次数上限。连续开发时请求次数、累计等待和 Token 用量可能明显增加。需要控制成本时可自行设置正整数。只升级包不会清除已保存的限额，用 `status` 看实际的 `session_limit` 和 `daily_limit`，显示 `unlimited` 才表示该项不限。更换配置时用 `--replace`。若只把现有 `adaptive` 的固定会话限制改为 0，且程序入口、钩子和其余配置完全相同，仍有效的 Hybrid 会话可以原地继续。升级前后都有请求的会话在报告中标为 `mixed-`，单独统计。其他配置变更后请新建会话。
- **对照组**。分到 Native 的长对话全程不会请求 ExampleAPI，追问不重新抽签。需要所有合格新会话都尝试 ExampleAPI 时，可选 `--pilot hybrid` 并去掉 `--hybrid-percent`，代价是没有同期随机原生对照。
- **没有触发事件**。开场以后的纯聊天、只读查询和没有对应工具事件的操作可能完全没有委派。主模型仍然决定是否采用方案。自动读取以当前用户消息和选中的文件为准，“继续”之类的短追问可能缺少上下文。
- **材料和返回内容**。本地选择只看当前工作树，可能跳过大文件、新建未跟踪文件或找不到匹配。示例每次请求最多输出 6,000 Token，补丁最多 32 处且编辑数据最多 48,000 字节。后续钩子当前对超过 9,500 UTF-8 字节的返回内容不注入。超时、结构校验失败、文件变化或宿主未收到结果，均可能已消耗 Token。查看报告时应把请求数、回执数和回读匹配数分开。

### adaptive 在什么时候委派

- **首轮**通过 [Copilot 钩子](https://docs.github.com/en/copilot/reference/hooks-reference)的 `sessionStart` 提供上下文。实现并补测试、修复缺陷等需求同时命中实现与测试文件时，可分给两路，各自只提本组文件的改动。设计调研同时命中文档和代码时，可分开分析需求与可行性。材料不足时可能只分一路或跳过。
- **后续**通过 `postToolUse` 识别工作树内可定位的成功编辑、原生子代理委派、以及能确认非零退出码的简单测试或检查命令。分别请求代码复核、独立验证方案和失败诊断。长会话按用户轮次、文件路径和内容版本去重。相同事件重复上报只处理一次，同一文件有新版本、编辑其他已跟踪文件、新验证失败或新子任务可以继续触发。下一轮消息可重新复核同一文件。固定总数模式对同一需求的每种事件只请求一次。并非每种客户端事件都提供路径或退出码。候选只提建议，所有写入、命令和权限仍由 Copilot 管理。
- **终端密集型项目**建议保留 `--defer-validation`。ShadowGauge 不为每次 shell 调用启动进程，等同一轮的下一次合格编辑再检查本机最新验证退出码。仍显示失败时优先请求诊断，若没有后续编辑就不触发。去掉此选项可在检测到验证失败时即时请求诊断，频繁使用终端时会增加本机开销。
- **追问和退出**由 `userPromptSubmitted` 识别。追问本身不会立即请求模型，后续工具事件可使用新的需求。只在本机工作树和会话均吻合、当前用户消息与登记摘要匹配时才发出。发送所选文件的当前完整内容，可能包含刚刚编辑的代码。不会附带整段对话、子代理提示、命令或终端输出。日志缺失、消息不符、暂停、退出或额度耗尽时会跳过后续委派。已分组的 Hybrid 会话中，过长或含敏感内容的追问只暂停当轮，下一条合格的用户消息可继续。已撤销的会话不会因追问重新启用。
- **控制等待和用量**时可以降低 `--wait` 或所选的请求额度。只想在开场调用一次可以选 `inline`。回到上次受管配置可运行 `python -I $sg restore vscode .`，然后新建会话。

### 查看、停用与恢复

```powershell
python -I $sg status vscode .
python -I $sg report vscode . --days 30
python -I $sg pause vscode .
python -I $sg resume vscode .
```

`status` 和 `report` 按工作树自动关联本机 Copilot 的会话日志及请求台账，无须手找日志文件。报告为本机 `pilot.html` 和同目录的 `pilot.json`。新会话关闭前部分用量可能不可见。ShadowGauge 的试用台账和导出保留摘要、统计和哈希，不保留需求或源码原文。宿主自己的日志可能包含上下文。一次会话内的追问仍归同组，独立任务建议新建会话。

- 会话状态中的 `no_hook` 表示找到宿主日志，但尚未关联分组。先检查工作树、会话创建时间和钩子加载。缺失日志不代表没有开发任务。
- “异常与待确认调用”列出最近 30 条记录。JSON 的 `incidents` 包含报告期内所有异常或待确认调用。`http_429` 表示收到限流响应，`http_5xx` 表示上游返回错误，`deadline` 表示本地等待时间用尽，`output_limit` 表示输出被截断，`started` 可能仍在执行。超时、内容校验失败和源文件变化都需单独判断，不能直接归为 ExampleAPI 故障。
- Copilot 原生子代理的任务消息和轮次与主会话分开统计。子代理的启动、完成和失败依据宿主事件计数。仍有子代理运行时显示“后台处理中”。此时的中途用量检查点不纳入完成耗时，需等到子代理结束后的主会话检查点或关闭记录。工具开销包含子代理。JSON 中 `writes` 是写工具调用次数，`workspace_writes` 仅统计能定位到当前工作树的成功写入，`linked_worktree_writes` 单列查看报告时仍在同仓库 Git 工作树列表中的其他工作树写入。统计不包含终端命令，关联工作树不参与本工作树的自动回读或外发。JSON 的 `subagent_usage` 列出宿主在每个子代理完成时返回的模型、总令牌、工具次数和耗时。总令牌可能包含缓存或重复上下文，不能直接换算费用。宿主按模型合并用量时，不要把它再加到主模型用量上。
- 优先看“提交至完成”和“提交至首轮”，从首条需求对应的提交钩子开始计时，缺少匹配事件时留空。普通完成耗时和首轮等待从第一条消息入账开始，可能漏掉前面的钩子开销。各项时间有重叠，不能相加。nanoAIU 是宿主报告的原始计量值，不能直接换算成 Token 或费用。
- “Hybrid 工作卸载”分开统计请求、收到结果的会话、同一会话收到至少两份结果的比例、首轮之后收到结果的比例和整份补丁回读匹配。会话比例保留已分到 Hybrid 但调用失败的会话。新增行重合仅比较同一文件里先收到的候选与可识别的成功编辑，按路径和去掉首尾空白后的行去重，忽略不足 8 个字符的行。未计命令行写入和删除。它可以帮助判断改写程度，无法证明主模型的选择或实际节省。
- 文件读取、历史查询和终端工具的返回令牌单独统计，不与模型账单相加。某类工具缺少返回量时，该会话对应的完整令牌统计留空。JSON 的 `tool_results` 仍保留该类工具的调用次数、已测次数和已知返回令牌，方便识别缺失值。请在同一策略版本下比较 Native 和 Hybrid。检索规则升级后会重新分组，旧记录保留。
- `proposed` 表示完整补丁通过本地结构及定位校验，`advice` 表示分析，`packet` 代表宿主收到提示。只有对应文件内容整体匹配才计回读匹配。自动回读依赖同一会话的可识别成功写入和查看报告时的文件状态，后续编辑可能使结果无法核实。匹配不能证明长期保留或业务正确。
- 已识别的简单测试或检查命令以退出码计数。可选运行 `python -I $sg feedback vscode . 会话短编号 pass --source independent` 记录独立验收。模型新增测试用 `--source generated`，个人判断用 `--source user`。接受 `pass`、`fail`、`unknown`。统计不把缺失用量当成免费。
- 单次跳过可以在首条需求写“这次不要使用 ShadowGauge”。需要确保停止新外发时用 `pause`，已发出的请求不能撤回。恢复后请新建会话。
- 恢复迁移前的配置用 `python -I $sg restore vscode .`。彻底移除当前接入用 `python -I $sg uninstall vscode .`。两种操作均保留本地历史，随后重新加载窗口。

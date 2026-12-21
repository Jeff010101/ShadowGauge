# ShadowGauge 用户指南

[中文项目介绍](overview.zh-CN.md) · [English](user-guide.md) · [指标说明](personal-evaluation.md)

拿到试用压缩包后，可直接按 [试用安装指南](quickstart.zh-CN.md) 配置。之后正常开发即可。需要交接统计时，运行 `python3 -I ShadowGauge.pyz contribute codex /path/to/project`，客户端也可换成 `claude` 或 `vscode`。仅交接打印出的 JSON 文件。汇总方运行 `python3 -I ShadowGauge.pyz pool submissions/contribution-*.json`，同一序列只取最新版本，按客户端和候选路由分组。序列数不代表人数。

## 1. 构建与演示

需要 Python 3.11 或更高版本。

```sh
python build.py
python -I ShadowGauge.pyz demo
```

应输出 `PASS` 和本地 `report.html` 路径。演示无需账号、密钥或编辑器。

## 2. 准备候选服务

- 准备以 `/chat/completions` 结尾的完整 HTTPS 地址（仅字面回环地址可用 HTTP）、模型或路由 ID 和 Bearer 令牌。
- 设置 `SHADOWGAUGE_B_KEY`，或用 `--key-env 变量名` 指定其他变量。客户端及其子进程必须继承它，必要时重启客户端。
- 如果已有本地服务配置，可用 `--local-profile NAME` 替代 `--url` 和 `--key-env`，保留 `--model`。仅使用自己管理的配置。`~/.config/NAME/setup.json` 中的 `base_url` 接受 HTTPS 主机地址，可带 `/v1`，例如 `{"base_url":"https://api.example.com/v1"}`。单行密钥存放在同目录的 `key` 文件中。每次读取密钥前会核对安装时的端点，更换密钥无需重装。旧版安装脚本中的服务商专用选项请改用这一通用选项，已保存的配置仍可使用。
- 保持压缩包、解释器和配置路径稳定。默认配置保存在程序包旁的 `.shadowgauge/`。如需另存，请在每条命令的子命令前加 `--data PATH`，并选用被测项目之外的私有目录。
- `--timeout` 默认每次请求 30 秒。可按服务情况调整。一次对照可能发出多次请求。
- `--max-output-tokens 0` 默认由服务决定输出预算。正整数会请求相应预算。对 HTTPS 的 `/v1/chat/completions`，选择 `auto` 会携带同一凭据请求同源的 `/v1/models`，若未查到该路由的有效上限则沿用服务默认值。
- 统一模式下可加 `--judge-model 模型名` 指定复评模型，默认沿用候选服务的地址和凭据。如果另设 `--judge-url`，请通过 `SHADOWGAUGE_JUDGE_KEY` 或 `--judge-key-env 变量名` 提供独立凭据。请先确认评审服务能接收任务、初始源码、双方答案和检查结果。

## 3. 统一模式 `--unified`

适用于 VS Code、Codex 和 Claude Code，客户端 ID 依次为 `vscode`、`codex`、`claude`。以下以 `codex` 为例，先加 `--dry-run` 预览。

```sh
python -I ShadowGauge.pyz install codex ../my-project --unified \
  --url https://api.example.com/v1/chat/completions \
  --model your-model-or-route \
  --allow 'src/*.py' --allow 'tests/*.py' --timeout 180 --dry-run
```

确认预览后去掉 `--dry-run` 再安装。`--dry-run` 只检查安装计划，不会验证凭据，也不会联系服务。`--unified` 默认不设每日启动上限，可用 `--limit N` 按 UTC 日设置上限，`--limit 0` 取消，一次对照可能包含多次 API 调用。`--limit` 不是完整交付评测的预算。安装后执行 `python -I ShadowGauge.pyz status codex ../my-project` 查看状态。VS Code 需要本地 Agent 会话，安装后请重新加载窗口。其他客户端直接开启新会话。之后像平时一样提任务，无需特殊命令。Copilot 运行期间追加的说明，在原始提示与交互 ID 匹配时会并入同一请求。

在 VS Code 统一模式下，如果一次委派同时列出项目外的临时依赖和项目内的文件，原生任务会照常执行。ShadowGauge 只保存已列出且允许读取的项目文件的初始状态。即使脚本批量写入，只要这些文件发生变化，回合结束后就可以做后台评审。此类记录在 `shadow.csv` 中标为 `Partial inputs`，单独统计。脚本改写未列出的文件时仍可能漏测。

## 4. 各客户端的配对方式

沿用同一端点和 `--allow` 范围，把 `--unified` 换成下表参数。status、report 和卸载使用同一客户端 ID。

| 客户端 | ID 与参数 |
| --- | --- |
| VS Code Copilot | `vscode` · `--unified`，只用 MCP 配对时选 `--paired` |
| Codex CLI | `codex` · `--unified` |
| Cursor 桌面版 | `cursor` · `--paired` |
| Cursor CLI | `cursor` · `--paired --cursor-cli` |
| Claude Code | `claude` · `--unified` |

在远程环境开发时，把 ShadowGauge 安装在代理实际运行的机器上，确认从该环境能够访问候选服务。

Codex CLI 和 Claude Code 使用统一模式时，原生子代理先返回配对 ID。主模型第一次调用 `sg_review` 时，如果两份方案都已就绪，就直接盲评。只有一份时立即继续，不等待另一路。再次查看时保持原来的方案和标签。之后到达的结果仅供后台评测。需要渲染和检查的生成产物走单独的配对流程，可能等到候选服务超时。

如果某次 CLI 评审没有计入同条件对比，请查看 `shadow.csv` 的 `Input gaps` 列。输入是否一致取决于该子任务的要求和工作上下文。两份方案写法不同，留给质量评审判断。各项含义见 [CLI 证据说明](personal-evaluation.md#cli-evidence)。

离线复算时，`review_timing` 反映对照结果相对首次评审的到达时间。`native_only_reasons` 区分迟到、未提供给主模型、执行未成功和导出时尚无结果。迟到结果可在后台评审，实际采纳记录保持不变。`judge_usage` 和 `audit_usage` 统计已知评审用量，包含重试和未计入质量评分的评审。

两个 CLI 都会自动分页传递较长的任务材料和评审结果。取下一页不会再次启动 API 任务。缺页的样本会保留记录，但不计入同条件对比。

要核对原生子代理用量，请查看导出 CSV 的 `A usage source` 列。ShadowGauge 在本地读取对应子代理的记录，只提取用量和模型信息，不复制对话内容。缺失的用量保留为未知，报告会区分哪一路缺少完整计数。若 `Native redispatched` 为 `True`，原生侧只计入最后一次执行的用量，报告会单独列出。已安装 Claude Code 集成的用户，请等当前任务结束，在原安装命令后加 `--replace --dry-run` 预览，再用 `--replace` 注册 `SubagentStop` 钩子并新开会话。

对已有文件做小改动时，两路都可以只提交要替换的原文和新内容。ShadowGauge 在盲评前基于同一份快照还原完整文件，仍然支持直接提交完整文件，无需额外配置。

CLI 子任务可以并行执行。如果两项修改涉及同一文件，主模型应先写入并确认先完成的一项，再评审下一项。`parallel_changes` 会标出方案中已保留的、经核验的并行改动，包括在同一位置新增的不同 Python 函数或方法。主模型判断改动能否配合使用，并决定写入哪些内容。若两项改动合并写入后才确认，文件可能与两份原方案都不完全匹配。保留正确的合并结果，无需为了测评重写文件。

主模型通常先调用 `sg_choose`，写入后再调用 `sg_confirm`。如果选择时文件已经改变，系统会保留评分和逐文件核对结果，不再返回旧补丁。只有全部文件与选中的方案完全一致才算核验成功。事后选择不计入盲评胜率。如果漏掉确认，Stop 钩子会在本轮结束时核对文件。合并两路结果或打平且未选定一路时，只记录逐文件匹配情况，双方都不计为采纳。CSV 中的 `CLI configured origin vs B` 仅提示两个配置地址是否同源，无法证明实际供应商相同或不同。详见 [CLI 证据说明](personal-evaluation.md#cli-evidence)。

如果原生子代理已经启动但没返回配对 ID，主模型可以调用一次 `sg_recover`。候选方案已就绪时直接交给主模型审阅，否则原生子代理可以用原始输入继续执行。单路恢复单独统计，不算盲评获胜。文件回读确认之前，不会记录为已采纳。

安装后开启新会话，在 status 中查看 `latest` 和 `last_request`。

报告中的 **Delegation coverage** 分别显示配对启动率、主模型决策数和后台评审数。同一项任务只计入评审覆盖率一次。`shadow.launch_gaps` 会列出暂未启动对照的委派，也能看到同轮并行任务中有几项漏测。`untracked_dispatch` 表示没有对应记录，原因未知。CLI 能关联到原任务的重试只算一次委派，重试次数另计。**Matched worker comparisons** 对比同一批可比任务的用量和时间。两路都有完整用量的任务才计入 token 汇总，不能据此推断整个开发会话节省了多少。Copilot 并行任务交付前会核对全部输入，交付后只核对两份方案实际涉及的全部改动，其他任务修改共享参考文件不会让已采纳的结果失去记录。

在 **Native worker model selection** 中对比默认组和鼓励组。分别看主模型是否提名、是否请求指定型号，以及子代理实际报告的型号是否与主模型不同。每一项都按有证据的任务数统计。VS Code 对未指定型号的合格子任务逐项随机抽取，概率为 50%。主模型自行选择合适的内置型号，未提名时沿用客户端选择。

### 对照完整交付（试用）

全项目授权后，在现有会话的下一条请求前启动观察器。使用与客户端相同的本机账号和会话根目录，按客户端选一条命令。

```sh
python -I ShadowGauge.pyz outcomes vscode ../my-project --session SESSION_UUID --watch
python -I ShadowGauge.pyz outcomes codex ../my-project --session SESSION_UUID --watch
python -I ShadowGauge.pyz outcomes claude ../my-project --session SESSION_UUID --watch
```

使用主会话 UUID。Copilot 在 `~/.copilot/session-state` 中查找。Codex 取 `$CODEX_HOME/sessions` 下 rollout 文件名末尾的 UUID，默认目录是 `~/.codex/sessions`。Claude Code 取 `$CLAUDE_CONFIG_DIR/projects` 下会话文件名去掉 `.jsonl` 的部分，默认目录是 `~/.claude/projects`。CLI 日志格式可能随版本变化，先检查首条任务。日志缺失或工作区不匹配时无法观察。

关联工作树可加 `--checkout 工作树路径`。`--scope tests/framework` 限定文件范围，用户请求和最终答复仍会参与评审。

默认只在本机观察。加 `--send` 后对新请求发起付费测评。规划服务接收用户请求和允许的文件名，候选从起点源码独立完成工作，另一次评审会收到任务、证据和两份交付，包括文件变更及附带的说明。子代理可以随补丁提交验证说明，文件采纳只按实际文件比对。仅在允许共享这些材料的项目使用。观察器不改编辑器配置、不应用补丁、不替主模型投票。按 Ctrl+C 停止。

全项目连续测评时，请求中明确点名的 Git 忽略文件可以进入起点快照。文件仍须在观察范围内，并通过原有的文本和敏感信息检查。同目录下其他被忽略的文件不会自动加入。

后台候选可以在任务开始时的快照中搜索文本，包括尚未打开的合规文件。搜索只返回命中路径和行号。读取内容需要另行打开文件，沿用现有源码预算。搜索能看到候选自己的暂存修改，不读取工作区中的后续改动。

开启全任务模式后，子代理可能明确使用了 Git 忽略且原请求未点名的文档。观察器只在已授权范围内复核该路径。文件内容必须与两路收到的内容一致，修改时间不能晚于请求开始时间。

用 `paired_by_route` 查看各组的对照对象。`delegate` 比较两份子任务提案，`background` 将已记录的交付与后台独立生成的候选比较。混合任务可能走其中任一路，无法识别的来源记作 `unknown`。各组的计数之和等于该组有效配对数。主模型实际采纳了哪一路需另看采纳记录。

主模型自己完成的工作单独统计。先看 `parent_usage.tokens.measured` 有多少项具备两路完整的 token 数据。`parent_usage.copilot` 并列展示同一批任务的 Copilot 计费增量和候选用量。两者单位不同，无法直接计算节省了多少 token。

比较两路用量时，先看 `paired_usage.metered` 有多少项，再比较这些委派的 `native` 和 `candidate`。Copilot 可能在会话关闭后才报告子代理用量。用相同的 `--since` 去掉 `--send` 和 `--watch` 即可复查。缺少用量的任务仍保留质量判定。`copilot_usage` 包含主模型和子代理，不能和两路用量相加。详见[统计口径](personal-evaluation.md#complete-deliverables)。

对允许测试的 Python 实现任务，规划阶段可选取已有的 `unittest` 测试。安装可选的 WebAssembly 运行时后，观察器用同一套起始测试分别检查原版和两份交付，按盲评顺序提供结果状态。`initial_tests` 每组只统计一次。缺依赖或仅做语法检查不能说明测试通过或失败。

在 Copilot 的 `client_hooks` 中，`within_completed_ms` 除以 `completed_request_ms` 表示已完成请求期间有客户端钩子运行的时间占比。并行时间只计一次。其他扩展和并行开发也可能占用这段时间，估算额外延迟仍需做开启和关闭对照。

看最后一行 JSON。`coverage.all` 和 `coverage.parent` 分别统计总体和无子代理的任务。每条请求先暂计一项，若规划建议拆为多项，会再复核各项能否独立验收，相关用量记在 `usage.boundary_check`。只有双方交付均已记录且完成有效评审才计入覆盖率。跨轮返工仍需核账。漏测保留在 `gaps`，没有样本的覆盖率为空。`offline` 是后台判定，`parent_votes` 是主模型明确选择，`judge_matches` 显示评审型号重合情况。选择和实际落盘分开核实。复用委派的用量不重复加总。去掉 `--watch` 并加 `--since` 和带时区的 ISO 时间可查看历史窗口。

在同一观察窗口内，规划模型可以看到上一项单独的验收标准。用户明确要求修正或重做时，模型需引用当前请求中的原话来关联两个版本。修订时采用更新后的标准和本轮开始时的文件。候选看不到上一轮的回答和投票。覆盖率和质量只计最后一版，所有已记录尝试的用量都保留。跨多项、非相邻或含义模糊的追问仍需核对。观察器重启会清空内存中的上一项标准。

两路可以自行决定在观察范围内新建文件。原生一侧调用终端时，若已记录的编辑与范围内全部文件变更一致，仍可单独评审交付文件。`artifact_only` 列出这类结果，不计入执行环境匹配的覆盖率。`verified_choices` 记录已回读确认的采纳，`inconclusive_reasons` 区分证据不足、格式错误和判定矛盾。

### 自动完整交付评测（`install --outcomes`）

在已授权完整项目的统一安装命令后加 `--outcomes`（先加 `--dry-run` 预览），提示钩子会在每条新请求后自动启动与上文相同的 `--send` 观察器。无需手动运行 `outcomes`，但也受同样限制。

- 只处理安装后新提交的请求，不回放历史。日志缺失、工作区不匹配，或同一会话已有发送方时，不会重复启动。暂停、卸载或配置变化后，观察器停止。空闲约一分钟后退出。
- 会发送给你配置的服务：用户请求、符合条件的相对路径清单、所选起点文件内容。后台候选只拿到原请求和冻结的起点源码，可按需打开清单中的其他合规文件。评审会收到任务、证据、两份交付（文件变更和最终答复）。候选不会收到原生一侧的答复。命中敏感信息检查的请求不会发送，计为 `sensitive`，但筛查无法识别所有密钥。
- 安装即表示同意共享上述内容，每条符合条件的请求都会额外产生付费调用，`--limit` 并非这些调用的预算。明确要求仅本地或禁止共享的请求会跳过，计为 `opt_out`。仅在获准共享的项目使用，处理涉密工作前请先运行 `pause`。
- `delegate` 是主模型能看到的两份子任务提案，仅比较提案，选择与落盘分开记录。只有文件与某一方提案完全一致时，才计入 `readback` 的逐文件匹配，否则按 `proposal_only` 统计。`background` 是把已记录的交付与后台独立生成的候选比较。查看 `evidence` 和 `file_matches` 了解各类数量。
- 结果是测得的，不是保证的。漏测、中断、未核验的工具、附件、无法追踪的编辑或文件漂移都保留在 `gaps`，不计入覆盖率。只用终端改文件时，只评审落盘文件，标为 `artifact_only`，不算执行环境匹配。
- 观察器重启或退出时，尚在登记、规划或评审中的请求记为 `interrupted`，不会续跑，也不计入配对。

### 可选的 v3 贡献计数

`contribute` 在存在完整交付记录时写入 v3 快照的 `outcomes` 部分，否则版本不变。它只含固定名称的整数计数，不含任务文本、路径或型号。涵盖按 `all`、`parent`（仅主模型完成）、`mixed`、`delegated` 分组的总数与配对数，各路径的配对数、`by_judge`（评审型号与两路执行型号的重合关系）、评审票数、采纳与逐文件核对、仅终端证据（`artifact_only`）以及各类 `gaps`（含 `interrupted`）。`pool` 同一序列只取最新版本，并分开统计 `outcome_series`。导出后再有新记录时，修订版可能降低计数。

### 没有完整日志时的下一步对照

在获准共享任务及进度的项目中，可直接使用本机已有的 Copilot 会话事件。无需开启 OTel 或更改企业设置。

```sh
python -I ShadowGauge.pyz decisions vscode ../my-project --task-context --watch
```

在发出下一条请求前启动。它会观察本项目已有和新建对话中启动后提交的任务。只想观察一个对话时加 `--session UUID`。默认只读。使用 `--all-tasks` 安装的项目可加 `--send`，每个符合条件的决策会额外消耗一次候选请求。发送内容包括本轮用户或委派任务、该代理之前的动作类型、工具完成标记和允许的相对文件名。任务本身可能含有敏感信息。候选不会得到当前动作、工具原始输出或模型推理，也不会执行操作。

按 Ctrl+C 停止。单次查询指定会话且不加时间范围时会包含整个历史，可用 `--since` 加带时区的时间戳选择起点。只看每个会话最新一行。[动作一致率](personal-evaluation.md#next-action-agreement)与完整上下文对照、代码质量和实际采纳分开统计，同一次调用不能重复加总。

### 可选的 Copilot 调用级对照

为覆盖主模型自行完成的工作，可以独立运行[调用级对照](user-guide.md#optional-copilot-decision-replay)。按英文指南在 VS Code 用户设置中临时开启本机文件导出，再运行下方命令，最后在目标项目里新开本地 Agent 对话。将路径替换成同一个私人文件的绝对路径。

```sh
python -I ShadowGauge.pyz decisions vscode ../my-project --trace /absolute/private/copilot.jsonl --watch
```

若显示“由组织管理”，请核对实际导出路径。仅开启总开关不保证生成文件。默认只读，检查 `observed`、`matched`、`ready`。已授权完整项目的 `--all-tasks` 配置可加 `--send`，将系统指令、过往对话、工具结果及工具定义发给候选服务。首次运行可同时加 `--judge`，将上下文及双方提案发给离线评审。每次重放都可能增加费用，不会执行候选动作。每个会话只看最新一行，`coverage` 是发起率，`usable_rate` 是双方都有可解析提案的比例。离线票数与主模型采纳情况分别统计。

原始日志可能包含其他工作区内容或敏感信息。只在获准的范围内临时采集，勿提交或分享。按 Ctrl+C 仅停止读取。结束后还要恢复原来的导出设置，按要求处理日志。

## 5. 隐私

- 实时评测可能把任务文本、所选文件和提案发送到你的端点。请只在允许共享的项目中使用。
- 完整项目的结果评测会先在本机读取已跟踪和未跟踪文件，再按任务选择要发送的内容。`--all-tasks` 选入的内容可包含隐藏文件和被 Git 忽略的文件。
- `--allow` 只限制文件访问，不过滤提示词内容。
- 回放输入包含任务、快照和提案。它们会在 24 小时后过期，下次访问时清理。暂停或卸载也会清除回放输入。
- 指标和报告留在本地，含时间、模型 ID、计数和检查结果，请视为私有。
- 如需清除留存数据，请先卸载并等进行中的请求结束，核对并只删除当前客户端和项目的配置目录，以及不再需要的报告和导出文件。多个项目可能共用数据根目录。

## 6. 信任

- 安装前先预览，再检查生成的项目文件与钩子。
- 按客户端提示确认项目信任，必要时批准项目服务。
- 生成文件可能含本地绝对路径，提交前请查看 `git status`。
- 已修改的受管文件不会被覆盖，需要先自行合并。

## 7. 报告

```sh
python -I ShadowGauge.pyz report codex ../my-project --days 30
```

打开输出的 HTML 路径，也可查看同目录的 `reliability.csv`。对照 **Failed work (ms)** 和 **Failures with duration** 查看失败耗时。若后者为 2/3，总耗时只包含有计时的两次失败。直接调用失败时，如果服务返回可识别的请求 ID，表中会记录该 ID 和发送时间。评审重试前的请求另列在 `retry_of_id` 和 `retry_of_time` 中。请求 ID 仅用于私下排查，不能单凭它判定责任。CLI 重试时，如果客户端提供了关联信息，可以按配对 ID 同时查到首次失败和最终交付。统一模式下，`shadow.csv` 里的 `Files` 列按文件统计哪些改动原样落盘。只匹配部分文件时，整项任务不计入已验证采纳。配对客户端另有 `pairs.csv`。

**Recoverable events** 统计 Copilot 标记为可恢复的模型调用异常。可在 `reliability.csv` 的 `reason` 列查看原因。仅凭这类通知无法判断客户端是否重试或任务最终是否失败。

查看失败或中断的尝试时，按 `reliability.csv` 的 `token_source` 区分用量来源。`observed_tokens` 留空表示用量未知，0 表示实际记录为零。这些用量与配对对比单独统计。

`Review offered` 表示两份方案已可供评审。主模型是否表态要看 `Live decisions`。只有 API 交付时，即使它的结果被采纳，也无法据此判断主模型偏好。

`Worker usage across all delegations`（导出评分中的 `worker_usage`）统计所有委派中计数完整的执行用量，包括交付失败或仅一路交付的情况。`Matched worker comparisons` 只统计两路结果可比的子集。两张表的用量不能相加，差额也不代表节省量。

`shadow.hook_skips` 里的 `prepare_sensitive_source` 表示源码检查在发送给对照服务前拦下了这次尝试。重试按次记录，不计入 API 失败或质量评分。对照没有启动时，可在 `status` 里查看 `shadow.requests.unmeasured_with_skips`，了解其中有多少个请求出现过跳过记录。`skips_by_request` 按原因分别统计请求数，同一个请求可能涉及多个原因。

运行 `python -I ShadowGauge.pyz score-pairs /path/to/shadow.csv` 可从单份导出文件[离线复算](personal-evaluation.md#recompute-a-saved-comparison)。JSON 按交付方式统计已验证的落盘结果，与主模型的选择分开。`file_matches` 复算报告中的逐文件匹配数。如果没有符合条件且统计完整的记录，或旧版导出缺少这些列，结果为 `null`。只交付一路时，即使已验证落盘，也不记为胜出。`late_distinct` 只计入条件可比且后台评审模型明确区别于两路执行模型的结果。要查触发覆盖率请在原工作区查看 `status`。

主模型直接修改工作区后触发的后台对照单列在 `parent` 下。它区分未记录评审和已评审但无结论两种情况，不计入委派或主模型采纳。比较用量时，请同时检查执行和评审各有多少次上报了 Token 数。

两项选中的修改合并写入时，`combined_files` 按评审记录统计已核验的贡献。同一文件可以在两次评审中各计一次，双方都不会因此获得整项采纳。数值为空表示没有足够证据确认合并。

`distinct_reviewer` 要求评分时有明确的评审型号记录，且与两路执行型号均不同。只有派工时的型号，无法确认谁做了评审。这类选择仍保留在总体统计中。

报告会标出同一请求中任务和文件快照完全相同的重复派发。每次派发仍分别计入用量和覆盖率。改写过的任务说明可能无法识别为重复，分析时请勿把派发数当作独立样本数。

请分开看评审结论（`Parent decision`）、实际选择（`Parent choice`）和落盘核对（`Readback`）。两路结果完全相同时，仍保留选择和质量评分，任何一路都不单独记为采纳。模型分组依据客户端和服务上报的型号，不同名称可能指向同一个后端。

如果在 VS Code 启用了 [M2 会话实验](context-offload.md)，请在 `pilot.html` 或 `pilot.json` 中按最初的分配策略查看 Native 和 Hybrid 两组。每项指标都显示已测会话数和分配总数。任一组缺少数据时，报告会留空该项差值。差值按 Native 均值减去 Hybrid 均值计算，正值表示 Hybrid 在这项指标上用得更少。

报告还按原始分配顺序统计每个随机区组。每组包含一次 Native 和一次或三次 Hybrid 会话，分别对比主模型和全部模型的 token 用量。跨过时间窗口边界的残缺组仍计入会话汇总。只有组内数据齐全，才统计 Hybrid 均值比 Native 更低、持平或更高的次数。报告还会统计有多少完整区组的实际主模型和任务类型一致、有差异或无法确认。模型或策略中途改变时记为无法确认。所有会话仍按最初的分组参加汇总。即使模型和任务类型一致，任务难度也可能不同。

报告还按独立验收结果列出完整区组的主模型和总用量。只要有一次明确失败，就归入有失败的组。每次都通过才归入全部通过，其余记为未知。用量缺失单独计数。评估节省时要保留全部分配，避免只看成功的任务。

使用生成报告时的版本运行 `python -I ShadowGauge.pyz verify-report /path/to/pilot.json`，可离线复算异常、对比和汇总数据。命令不会修改文件。结果一致仅表示汇总与保存的会话记录相符，无法证明原始记录完整。

Copilot 的用量已包含主模型和子代理。总 token 数只再加一次外部 API 用量，其中包括有记录的失败调用。Copilot 的 nanoAIU 和外部 API 估算费用分别列出。独立验收缺失时记为未知。判断成本和质量时，还要核对两组任务是否可比。

## 8. 升级和卸载

如有配置冲突，先单独保存自己做过的修改，核对受管文件和 JSON 格式。请保留原来的客户端设置。

1. 等当前评测完成，关闭使用该程序包的客户端。直接覆盖正在使用的 `.pyz` 可能导致 Python 进程按旧位置加载模块而出错。
2. 备份旧程序包，把新版放到原路径，保留原配置目录。在原安装命令后加 `--replace --dry-run` 预览，确认后改用 `--replace`。
3. 重新打开客户端，新建会话并运行 `status`。如需回退，先关闭客户端。受管配置有变化时可用 `restore` 恢复上个版本，程序包需另行换回备份。

VS Code 统一模式支持在同一目录保留旧包，给新包另起文件名。用原解释器、安装选项和配置目录运行新包，先加 `--replace --dry-run` 预览，再用 `--replace` 更新。兼容的路径或说明更新会保留会话关联与测评记录。已启动的进程在重启前可能仍使用旧版本。更改服务、权限或工具参数可能中断评测。

```sh
python -I ShadowGauge.pyz pause codex ../my-project
python -I ShadowGauge.pyz resume codex ../my-project
python -I ShadowGauge.pyz uninstall codex ../my-project
```

`pause` 停止新评测并清除回放输入，`resume` 恢复，`uninstall` 移除受管配置。已发出的请求仍可能完成。本地指标和报告不会被自动删除。详见 [数据与控制](user-guide.md#data-and-controls)。

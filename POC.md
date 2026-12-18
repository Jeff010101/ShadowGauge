# ShadowGauge 0.3 · 本地试用

[项目概览](README.md) · [个人使用指南](docs/user-guide.md) · [评测方法](docs/personal-evaluation.md)

用户照常描述需求。主模型选取一个可独立验收的子任务，将相关文件编为一组，先在本地冻结完整要求，再把一次性编号交给原生子代理。子代理与候选 API 收到同一份要求和初始文件。主模型评审匿名候选，应用所选内容并回读文件。报告分别统计真实采纳和可比样本中的胜率。

## 升级已有安装

从 0.1 或 0.2 原型升级时，需要同步更新协议和项目规则。先保留旧安装参数，然后用同一个数据目录执行 `uninstall`，再用新发行包执行 `install`。不能只替换可执行文件。已修改过的受管文件需要先自行合并。卸载会保留历史评测。缺少输入一致性证据的旧记录会保留实际采纳和用量，但不纳入独胜率。

## 先看一次完整流程

需要 Python 3.11 或更高版本，无第三方依赖。以下命令从项目根目录执行。源代码入口 `python sg.py` 与发行包支持同样的参数。

```powershell
python build.py
python ShadowGauge.pyz demo
python ShadowGauge.pyz demo --codex
```

`demo` 模拟独胜、平局、综合、限流和双 API 对照，输出 HTML 和 CSV。可选的 `demo --codex` 还需 Git 和本机 Codex CLI。演示使用全新的临时项目、独立 CODEX_HOME 和回环 HTTP 服务，脚本提供固定模型响应。它实际检查 Codex 能否读取项目说明、创建原生子智能体、发现工具、收发两份实现、使用 apply_patch 编辑文件，并通过回读和 5 个边界样例。只对隔离演示项目的模拟 MCP 工具设置预先许可。

两次演示都使用模拟响应，不能据此判断真实模型的委派频率或服务质量。数据默认保存在程序旁的 `.shadowgauge` 目录。若 Windows 仍占用文件，脚本会提示保留的缓存路径。若在系统临时目录运行时 `apply_patch` 报访问被拒绝，改用当前用户和 Codex 沙箱可访问的开发目录，例如 `python ShadowGauge.pyz --data C:\work\sg-data demo --codex`。自定义 `--data` 要放在子命令前，安装、报告和卸载时使用同一目录。

## 在 VS Code Copilot 中接入 ExampleAPI

在目标仓库根目录执行以下预览命令。请使用已获准发送到 ExampleAPI 的文件路径，并根据本机可用模型调整 `--worker-model`。如果省略该参数，原生子代理使用宿主默认设置。

```powershell
python ShadowGauge.pyz install vscode . --exampleapi --allow "shadowgauge/metrics.py" --allow "tests/test_metrics.py" --worker-model "GPT-6.1 Sol" --timeout 90 --dry-run
```

希望项目内每条需求、每个可独立验收的子任务都尝试配对时，将全部 `--allow` 参数及对应路径替换成 `--all-tasks`。此选项会扩大可发送给服务的内容范围。安装示例和数据边界见[个人使用指南](docs/user-guide.md)。

确认范围后去掉 `--dry-run`。安装时检查当前用户的 `~/.config/exampleapi/key`，实际请求时重新读取，支持密钥轮换。文件应仅包含一行令牌。安装器和 MCP 服务不会把令牌写入工作区、环境变量或报告。`--exampleapi` 固定使用 ExampleAPI 的 HTTPS 地址，默认请求 `exampleapi/code`，可通过 `--model` 指定其他可用路由。它不能和 `--url` 或 `--key-env` 同用。

在 VS Code 的 Chat 窗口选择本机运行的 **Copilot** 会话，新建 Agent 对话，照常描述需求。若使用手动权限，客户端可能分别确认准备、提交、评审和核对工具。检查服务名与发送范围后，可只允许当前会话。首次 `sg_worker` 领取会向 ExampleAPI 发送这次任务和所选文件的完整源码。没有可用密钥时跳过配对。查看最近 30 天的结果可运行 `python ShadowGauge.pyz report vscode . --days 30`。

## 使用其他 Chat Completions 服务

保留发行包位置，安装器会写入它与当前 Python 的绝对路径。先用明确授权的小文件，避免含内部代码、密钥或敏感需求的项目。示例域名不可用，替换成服务方确认的完整 Chat Completions 地址与请求模型名。服务需要支持 Bearer 认证、非流式请求和 JSON 文本回答。密钥从启动客户端的进程环境读取，默认变量名为 `SHADOWGAUGE_B_KEY`。命令行参数仅传变量名。

```powershell
python ShadowGauge.pyz install codex C:\work\trial --allow "tariff.py" --allow "invoice.py" --allow "test_invoice.py" --url "https://provider.example.invalid/v1/chat/completions" --model "route-name" --limit 8 --dry-run
```

每个 `--allow` 增加一个允许的路径或匹配模式。上述命令允许主模型在同一组里比较计价逻辑、发票入口和测试。实际发送范围由该子任务的路径列表决定。

确认文件列表、发送范围和费用后，去掉 `--dry-run` 重新执行。重开目标项目，依客户端要求审核项目、MCP 工具和钩子。主模型、登录方式和系统权限保持原样。项目配置保留本机路径，提交到共享仓库前请检查差异。

| 客户端参数 | 项目内配置 | 验证范围 |
|---|---|---|
| `codex` | AGENTS.md、.codex/config.toml、.codex/agents/shadowgauge.toml、.codex/hooks.json | Codex CLI 已用真实模型完成原生委派、ExampleAPI 对照、盲评和回读。 |
| `vscode` | .vscode/mcp.json、.github/agents/shadowgauge.agent.md、.github/copilot-instructions.md、.github/hooks/shadowgauge.json | 普通开发请求已触发 Copilot 原生子代理与 ExampleAPI 对照，完成评审与回读。 |
| `claude` 加 `--paired` | .mcp.json、.claude/settings.json、.claude/rules/shadowgauge.md、.claude/agents/shadowgauge.md | 已在 Linux 上用真实模型完成原生委派、盲评和双文件回读。此次测试由本机代发 ExampleAPI 请求，远端直连仍需核对网络。 |
| `cursor` | .cursor/mcp.json、.cursor/agents/shadowgauge.md、.cursor/rules/shadowgauge.mdc | 新 Agent 对话的普通开发需求已自动触发原生委派和 ExampleAPI 对照，三个文件作为一组通过评审与写入核对。 |
| `cursor` 加 `--cursor-cli` | .cursor/mcp.json、.cursor/cli.json、.cursor/rules/shadowgauge.mdc | Cursor CLI 已用通用 Task 子代理和指定执行模型完成真实双路评审与回读。 |

使用 M1 `--paired` 时，Cursor 两种入口还会合并 `.cursor/hooks.json`。各客户端的试用步骤和实测边界见[个人使用指南](docs/user-guide.md)。

### 模型与权限

- 主模型由开发者在客户端选择。`--model` 指定 B 的服务模型或路由名。原生 A 默认沿用宿主设置，`--worker-model` 可指定客户端支持的具体模型名称。指定后，项目规则要求模型不可用时跳过配对。该设置只表示请求的模型，宿主实际执行的模型和 Token 用量未必可见。
- `--cursor-cli` 仅用于 Cursor CLI。它通过通用 Task 传入执行模型，不创建桌面端的命名子代理。该选项会向项目的 `.cursor/cli.json` 追加工具许可，原生模式包括 `sg_prepare`、`sg_worker`、`sg_recover`、`sg_review`、`sg_choose`、`sg_confirm`。双 API 模式用 `sg_compare` 代替前三项。这包含发送文件和任务到候选服务的权限，原有许可和拒绝项保留。`--paired` 额外开放 `sg_inspect`，未固定型号时还包括 `sg_dispatch`。MCP 服务本身仍需按客户端要求启用。
- Cursor 桌面端打开安装时指定的项目根目录，检查设置中的 MCP 服务列表。首次试验里主模型读到了项目规则，但服务尚未连接。启用该项目的 `shadowgauge` 后，连接日志出现 `conn=connected`，原生模式的工具列表包含 `sg_prepare` 和 `sg_worker`。服务配置更新后可能需要重新启用。已有对话可能沿用之前的文件范围。安装、升级或修改白名单后，请等工具就绪再新建 Agent 对话。0.3 生成的[项目子代理](https://cursor.com/docs/subagents)使用 `readonly: false`，避免 Ask 模式拦截会发起请求和提交候选的 `sg_worker`。子代理的任务说明仅允许领取和提交，文件编辑与验证交给主模型。该约束依赖模型遵循指令，客户端原有权限仍生效。服务已连接只能证明工具可用，是否产生配对和采纳要看实际记录。

### 卸载与报告

安装器可合并已有标准 JSON 和 TOML，遇到冲突或不支持的 JSONC 会停止。卸载时若用户改过任一受管文件，先保留所有文件并提示冲突。安装前的文件副本、设置和实验数据存在程序旁的本地数据目录。卸载恢复项目配置，保留个人数据和备份以供复核。

```powershell
python ShadowGauge.pyz report codex C:\work\trial --days 30
python ShadowGauge.pyz uninstall codex C:\work\trial
```

## 默认交互和自动触发

- 进度与最终回复聚焦开发结果、验证情况和影响工作的限制。默认规则将常规评测详情留在本地报告中。安装时可选 `--verbose` 请求展示摘要。用户主动询问、必要披露、失败影响交付或需要授权时仍须说明。原生工具卡片和确认提示由客户端控制，桌面端安装不会更改客户端的自动批准设置。
- 使用 `--allow` 时，项目指令在每次有实质改动的需求里优先拆出第一个可独立验收的子任务，将耦合的实现、接口和测试放入同一组。最多并行委派两个文件范围不重叠的子任务。跳过纯问答、微小改动、敏感内容、用户明确禁止以及依赖未解决的工作。工具不可用时继续正常开发。委派由主模型决定，无法保证每次触发。
- `--all-tasks` 要求主模型在编辑或回答前尝试配对每个独立子任务，包含微小改动、文档、配置、问答与评审。使用 `kind=edit` 可提交一般文本改动，新增文件在共享输入中记为 `content=null`。`kind=answer` 可省略路径，或用已有文件作为只读参考。两路接收同一份 `sources`，在 `content` 中提交回答。主模型选定回答后结束该配对，无需 `sg_confirm`。删除、重命名或运行命令可先比较建议，实际操作由宿主完成。
- VS Code 的 Copilot 会话使用 [工作区钩子](https://code.visualstudio.com/docs/agent-customization/hooks) 的 [sessionStart 事件](https://docs.github.com/en/copilot/reference/hooks-reference)。新建或恢复会话时，钩子返回当前配置生成的父模型规则、文件范围与显示偏好。若怀疑客户端缓存旧指令，应核对当前项目指令，范围冲突时跳过。该钩子只写本地时间标记 `session-started`，不记录用户输入，不替换提示词。工作区信任、客户端支持和组织策略会影响执行。
- Codex 的 UserPromptSubmit 钩子在本地判断用户需求是否适合委派，只记录分类、时间和编号。提示关联率取决于机会编号是否传回。VS Code 的会话启动不等于一次开发机会，因此不据此计算触发率。M1 `--paired` 需要钩子。Codex 和 Claude Code 使用 `UserPromptSubmit` 与 `PostToolUse`，[Cursor](https://cursor.com/docs/hooks) 使用 `sessionStart`、`beforeSubmitPrompt` 与 `postToolUse`。部分 CLI 只产生会话事件，此类配对单独标记。旧模式可使用 `--no-nudge`。

## 执行与评审

1. 原生模式中，主模型调用 `sg_prepare(paths=[...], task=..., kind=...)`，给出所有与该子任务相关的边界、约束和例子。一次只提交一个子任务，`paths` 列出本次涉及的所有已授权文件。单个文件也可沿用 `path` 参数。工具把需求、相对路径与整组源码摘要暂存于本地。它不调用外部模型。每个编号限领取一次，有效期 15 分钟。
2. 主模型在新上下文中委派原生子代理，原样转交 `sg_prepare` 返回的 `worker_message`，不附加私有要求。子代理领取编号时，工具重新核对源码，将同一份任务说明、路径和源码发给 B 并返回给 A，记录共享输入的 SHA-256。文件已变更、编号已用或过期则停止配对。
3. Codex 命名子代理使用 `sg_begin(ticket)` 和 `sg_submit(pair, content, context)`。VS Code、Claude Code 与 Cursor 子代理在同一服务上调用两次 `sg_worker`，第一次只传 `ref=ticket`，第二次传 `ref=pair`、候选和 `context`。两种客户端协议都以收到的 `brief` 为准。对于 `brief.files`，用 `files` 数组提交整组补丁，每项包含原始 `path` 和完整替换文本 `content`，未改动的文件也要提交。对于 `brief.path`，沿用单个 `content`。`shared_only` 表示仅收到共享要求，收到额外要求标为 `extra`，不确定用 `unknown`。这些声明无法证明宿主未注入额外上下文。
   - 如果子代理找不到工具或没有返回配对编号，主模型可用原始编号调用一次 `sg_recover`。已汇合时直接评审，拿到替代编号时按返回说明再委派一次。未使用的编号更换后不延长有效期。恢复会尽量复用已有请求和结果，不重新发起 API 请求。拒绝授权、用户退出或明确拒绝时不重试。
4. 主模型调用 `sg_review` 取回 X、Y 和共享需求，依据原始验收条件进行核对。调用 `sg_choose` 时给出 `alignment`。只有共享需求完整且两路没有额外要求才用 `matched`。已知不同用 `different`，不能判断用 `unknown`。仍可选择对项目有用的方案、平局指定采用一份、综合或拒绝。逐文件混用两份候选时选择 `combined`。整组写完后调用一次 `sg_confirm`，所有文件在统一换行后完全匹配且至少一份有变化才记实际采纳。宿主负责编辑，工具不能保证多个写入操作的原子性。
5. 双 API 模式安装时追加 `--baseline-url <完整地址> --baseline-model <模型>`。此模式不使用原生执行模型，不能同时设置 `--worker-model`。基线密钥来自 `SHADOWGAUGE_A_KEY`。主模型直接调用 `sg_compare`，两端使用相同的请求适配器并发执行，再按相同方式评审。可用 `--price 1 3`、`--baseline-price 2 5` 指定每百万输入和输出 Token 的美元示例费率。缺少用量时不估算费用。两种模式分开统计。

## 报告与输入边界

- 独胜率只计入两端均返回可用候选、输入摘要存在、主模型确认一致且原生子代理声明仅使用共享条件的已评审样本。排除原因和输入摘要可在 HTML、CSV 逐项查看。文件采纳率按已决策的编辑配对计算，保留单边失败与不可比样本。文件回读不能衡量长期保留。
- 新安装默认不设任务和源码的字节上限，不裁剪。可用 `--max-task-bytes`、`--max-source-bytes` 自定上限，0 表示不设本地上限。若超出用户预算，跳过整次配对，不能压缩一侧的要求。每次可能发送所有选中文件的完整内容。源码预算按整组累计，建议明确列出允许的文件名。`--allow` 支持修改已有源码文件，路径使用 fnmatch，星号可跨目录。全任务模式支持新增和修改 UTF-8 文本。在 Git 仓库根目录下会用 Git 排除忽略的本地文件。两种模式都会拒绝链接、二进制内容和部分密钥模式。全任务模式额外允许 `.github`、`.agents`、`.gitignore`、`.gitattributes`、`.dockerignore` 和 `.editorconfig`，保留对工具自身受管文件的保护。正则无法识别所有敏感信息。
- `--max-output-tokens` 默认 0，按服务端默认输出预算处理。正整数会传为 `max_tokens`。用 `--exampleapi --max-output-tokens auto` 可按所选路由公布的上限请求，目录不可用时沿用服务默认值。独立的基线 API 在此模式下沿用自己的默认值。服务端上下文、客户端工具消息长度及本机内存仍可能限制输入。程序对不可信的返回体保留 8 MiB 和每个候选文件 1 MiB 的保护上限。HTTP 413、输出被截断和超时分别记录，残缺结果不能获胜。非连续配对模式每个项目和客户端默认每天 12 对，以 UTC 日界计算。`--limit` 可设为 1 到 200，显式设置 `--limit 0` 可关闭本地每日次数限制。候选 API 的请求超时默认 30 秒，`--timeout` 可指定正整数秒数。实际端到端耗时还包括原生子代理执行、评审与写入。
- 编号被领取时删除临时需求记录，过期编号在下次准备、领取或存储初始化时清理。运行中的共享任务、源码和提案临时存在本地 SQLite，选定后移除正文。未完成配对在满 24 小时后的下一次存储初始化时清理正文。本地数据库没有额外加密。标准报告不包含源码、原始任务或密钥。客户端和服务商的数据保留策略独立生效。

## 路线取舍与验证

直接改 Codex Rust 的启动与完成通知路径可以更严格地控制委派，但需要长期维护定制发行版。仅观察启动钩子无法确保两份结果会在父模型继续前一起返回。通用 API 代理还要处理主模型认证和多轮工具状态。当前选择原生角色配合本地 MCP 和项目指令，用同一套执行与测量代码适配多个客户端。关键参考包括 [Codex 子智能体](https://learn.chatgpt.com/docs/agent-configuration/subagents)、[Codex Hooks](https://learn.chatgpt.com/docs/hooks)、[Codex 0.153.4 完成通知实现](https://github.com/openai/codex/blob/rust-v0.153.4/codex-rs/core/src/agent/control.rs#L537-L630)、[VS Code 子智能体](https://code.visualstudio.com/docs/agents/run/subagents) 和 [Cursor 项目规则](https://cursor.com/docs/context/rules)。

```powershell
python -m unittest discover -s tests -v
python build.py
```

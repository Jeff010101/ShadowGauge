# ShadowGauge 个人使用指南

[项目概览](../README.md) · [其他客户端和完整参数](../POC.md) · [指标口径](personal-evaluation.md)

## VS Code Copilot 日常评测 · Pilot

日常使用建议选 **compare + inline**。在同一个工作树照常新建 Copilot Agent 会话。符合条件的会话按两次为一组随机先后分给 Native 和 Hybrid。Native 保留原生流程，Hybrid 在主模型首次规划前向 ExampleAPI 请求一份实现、测试、诊断或分析。每条需求只在当前项目实际执行一遍。想同时拿两份实现做匿名评审，请跳到下方 M1 指南。

### 首次使用

在目标项目根目录的 PowerShell 终端运行。这里假设 ShadowGauge 仓库放在 `$HOME\projects\ShadowGauge`。新工作树单独安装。已具备 Pilot 包时可以略过构建。

```powershell
$repo = "$HOME\projects\ShadowGauge"
$sg = "$repo\ShadowGauge-Pilot.pyz"
python "$repo\build.py" --pilot
python -I $sg status vscode .
```

**先选数据范围。** 只想本机记录时运行 `python -I $sg install vscode . --pilot observe`。在允许向 ExampleAPI 分享首条需求和所选文件完整内容的项目里，可直接使用下面的对照配置。ExampleAPI 密钥沿用 `~/.config/exampleapi/key`，不要把密钥写进聊天、项目或命令。

```powershell
$setup = @(
    'install', 'vscode', '.', '--pilot', 'compare', '--strategy', 'inline',
    '--exampleapi', '--all-tasks', '--wait', '25', '--timeout', '35',
    '--limit', '12', '--session-limit', '1', '--max-output-tokens', '6000',
    '--replace'
)
python -I $sg @setup --dry-run
python -I $sg @setup
python -I $sg preview vscode . "检查模型配置的默认值和边界测试"
```

- `--replace` 只迁移当前工作树由 ShadowGauge 管理且完整的配置，保留上一次配置供 `restore` 恢复。遇到用户改动会拒绝覆盖。`--dry-run` 预览配置文件，`preview` 在已安装项目离线显示选中的相对路径、字节数和索引统计。两者均不请求模型。
- `--all-tasks` 开放项目内合格文本。若要缩小范围，改用一个或多个 `'--allow', 'src/*.py'`。首轮仅从 Git 已跟踪的路径选最多 5 个文件，读取磁盘当前文本，可能包含未提交修改。默认首条需求上限 32,000 字节，选中文本总计 64,000 字节。可用 `--max-task-bytes` 和 `--max-source-bytes` 调整。Pilot 使用 0 表示采用默认预算。大文件跳过，不截断。链接、敏感内容、二进制等会被过滤，自动检测无法保证识别所有私密信息。
- `--wait` 是首轮检索和请求的合计等待预算，默认 12 秒，示例放宽为 25 秒。另有宿主、进程和数据库开销。超时、无匹配或输出无效时继续原生开发。每日上限按 UTC 重置，0 为不限次数。失败也占用请求额度。请求超时不保证服务端停止计费。
- 建议检查 `git status --short`，个人配置不要提交到团队仓库。重新加载窗口，新建本地 **Copilot Agent** 会话。照常选择主模型、描述需求，不用提工具名。旧会话可能仍有旧指令。

### 选用执行方式

| 配置 | 适用情形 |
|---|---|
| `--pilot observe` 或 `--pilot native` | 仅本地记录。前者用于先观察，后者用于固定原生对照。 |
| `--pilot compare` | 按会话随机分组。首条需求为空、过长、敏感、明确拒绝或暂停时跳过。分组之后的失败留在原组。 |
| `--pilot hybrid` | 所有符合条件的新会话都尝试 Hybrid，适合验证服务接入。 |
| `--strategy inline` | 默认，仅首轮一次。不注册 MCP，不需要额外确认 ShadowGauge 工具。主模型自己的文件和终端权限仍由客户端决定。 |
| `--strategy execute --session-limit 4` | 在首轮建议之外开放 `sg_work` 和 `sg_verify`，允许主模型继续委派实现、测试、调试、评审和检索。工具是否调用取决于主模型和宿主授权。客户端可能询问 Allow in this Session。 |
| `--strategy research` | 仅提取定位、原文和分析，不请求编辑。 |

`execute` 中的主模型还可以把子任务说明、诊断摘要和明确指定的项目文件发送给服务，包含符合范围且未被忽略的新增文件。新文件需要列为目标。候选服务不能直接写文件或运行命令。主模型可采用、调整或弃用建议，再由宿主运行测试。会话票据只用于当前工作树的 Hybrid 工具，有效期 24 小时，暂停、卸载和检测到退出请求会撤销。不要分享票据。

首轮通过 [Copilot 的 sessionStart 钩子](https://docs.github.com/en/copilot/reference/hooks-reference)提供额外上下文。在支持后续工具的模式中，`userPromptSubmitted` 用于检测退出意图，后续委派由主模型发起。

### 查看、停用与恢复

```powershell
python -I $sg status vscode .
python -I $sg report vscode . --days 30
python -I $sg pause vscode .
python -I $sg resume vscode .
```

`status` 和 `report` 按工作树自动关联本机 Copilot 的会话日志及请求台账，无须手找日志文件。报告为本机 `pilot.html` 和同目录的 `pilot.json`。新会话关闭前部分用量可能不可见。ShadowGauge 的试用台账和导出保留摘要、统计和哈希，不保留需求或源码原文。宿主自己的日志可能包含上下文。一次会话内的追问仍归同组，独立任务建议新建会话。

- 会话状态中的 `no_hook` 表示找到宿主日志，但尚未关联分组。先检查工作树、会话创建时间和钩子加载。缺失日志不代表没有开发任务。
- `proposed` 表示完整补丁通过本地结构及定位校验，`advice` 表示分析，`packet` 代表宿主收到提示。只有对应文件内容整体匹配才计回读匹配。自动回读依赖同一会话的可识别成功写入和查看报告时的文件状态，后续编辑可能使结果无法核实。匹配不能证明长期保留或业务正确。
- 已识别的简单测试或检查命令以退出码计数。可选运行 `python -I $sg feedback vscode . 会话短编号 pass --source independent` 记录独立验收。模型新增测试用 `--source generated`，个人判断用 `--source user`。接受 `pass`、`fail`、`unknown`。统计不把缺失用量当成免费。
- 单次跳过可以在首条需求写“这次不要使用 ShadowGauge”。需要确保停止新外发时用 `pause`，已发出的请求不能撤回。恢复后请新建会话。
- 恢复迁移前的配置用 `python -I $sg restore vscode .`。彻底移除当前接入用 `python -I $sg uninstall vscode .`。两种操作均保留本地历史，随后重新加载窗口。

## M1 子任务配对

适用于 Windows、PowerShell、VS Code Copilot 和 ExampleAPI。**每个项目首次安装一次，之后照常在 Copilot 提开发需求。** 新的克隆或工作树使用单独的配置。已经装好的项目可直接跳到第 2 步。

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
    'install', 'vscode', '.', '--exampleapi',
    '--all-tasks',
    '--worker-model', 'GPT-6.1 Sol',
    '--timeout', '90', '--limit', '0'
)
python -I $sg @setup --dry-run
```

- `--dry-run` 只预览配置文件，不验证匹配到了哪些源码，也不调用模型。
- `--all-tasks` 允许在项目中修改和新增 UTF-8 文本文件，包含常见的项目隐藏路径，如 `.github/workflows` 和 `.gitignore`。在 Git 仓库根目录使用时，需要能运行 `git` 检查忽略规则。Git 忽略的本地文件、其他未开放的隐藏路径、链接、二进制内容和检测到的敏感材料会被跳过。检测不能识别所有秘密。删除、重命名和执行命令可比较两份建议，具体操作由主模型负责。
- 如果只允许发送部分已有源码，把 `'--all-tasks',` 这一行换成 `'--allow', 'src/*.py', '--allow', 'tests/*.py',`，按项目修改路径。`*` 可跨子目录。这种模式优先评测第一个适合的实现子任务，跳过纯问答和微小修改。两种模式互斥。
- `--worker-model` 指定 A 路原生子代理。若账号里没有这个模型，删去这一整行，让 Copilot 自行选择。主模型在聊天窗口选择。B 路默认使用 `exampleapi/code`。
- **`--limit 0` 关闭本地每日配对次数限制，可能增加用量和等待时间。** 省略时每天最多启动 12 对，按 UTC 日界重置。可改成 1 到 200 之间的整数。90 秒是候选 API 的请求超时，评审、编辑和测试还需要额外时间。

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
| `.github/agents/shadowgauge.agent.md` | 配置原生执行模型和工具 |
| `.github/hooks/shadowgauge.json` | 在新会话中加载项目规则 |

## 2. 日常开发

1. 安装后重新打开目标项目，按 `Ctrl+Alt+I` 打开聊天。在会话选择器里选 **Copilot**，新建 **Agent** 对话，选择你常用的主模型。
2. 照常提需求，例如“给订单总价加上满额免邮规则，保留原有接口，补上门槛上下和空订单的测试并验证。”无需点名 ShadowGauge 或要求使用子代理。
3. 若弹出工具确认，核对服务名是 `shadowgauge` 和请求内容。愿意允许本次会话时选 **Allow in this Session**。客户端可能按工具分别提示，新会话也可能再次询问。
4. 按平时的流程查看代码差异与测试。模型会匿名比较两份方案，决定采用、综合或拒绝。全任务模式通过项目指令和会话启动钩子引导主模型，实际委派仍由主模型决定。工具、权限或模型不可用时，开发流程可以照常继续。

只想跳过某次评测时，在需求里加一句“这次不要使用 ShadowGauge”。这是一条给主模型的指令。需要完全停用时按第 4 步卸载。

## 3. 查看实际采纳结果

在目标仓库根目录运行。打开输出路径中的 `report.html`，同目录的 `pairs.csv` 有逐次记录。

```powershell
$sg = "$HOME\projects\ShadowGauge\ShadowGauge.pyz"
python -I $sg report vscode . --days 30
```

| CSV 记录 | 如何理解 |
|---|---|
| `选择=A` 且 `文件状态=verified` | 已回读确认采纳 Copilot 原生子代理的整组改动 |
| `选择=B` 且 `文件状态=verified` | 已回读确认采纳 ExampleAPI 的整组改动 |
| `类型=answer` 且 `文件状态=decided` | 只读评审已结束。`选择` 显示主模型选中的一路，综合或拒绝可留空。可比样本计入胜率，所有只读任务都排除在文件采纳率之外 |
| `文件状态=selected` | 已选择，尚未确认整组文件写入一致 |
| `计入胜率=否` | 查看排除原因。某一路可能被采用，但这次不适合比较胜负 |

盲评标签 X、Y 每次随机分配。实际来源以报告的 A、B 为准。原生子代理的 Token 数据可能为空，不能按零计算。默认数据在发行包旁的 `.shadowgauge` 目录，每个工作区和客户端分开保存。

## 4. 修改范围或停用

先等正在运行的任务结束，在目标仓库根目录执行以下命令，然后重新打开项目。

```powershell
$sg = "$HOME\projects\ShadowGauge\ShadowGauge.pyz"
python -I $sg uninstall vscode .
```

卸载会还原安装前的项目配置，保留本地评测记录。若受管文件已被修改，卸载会停止，先核对并保存自己的改动。要修改文件范围、模型或预算，卸载后调整第 1 步参数重新安装。

## 没有产生配对时

- **没有工具**。核对打开的目录和安装目录是否一致，确认使用 Copilot 会话，检查 `shadowgauge` 服务是否已连接，并在配置更新后新建对话。
- **能看到工具但没有评测记录**。检查本次会话是否加载了当前项目规则、原生子代理和指定模型是否可用。限定模式还要检查文件是否满足 `--allow`。只有 `sg_prepare` 表示刚准备好需求，原生子代理首次成功领取后才会启动双路执行。
- **B 路失败**。检查本机密钥文件、服务连通性和每日额度。不要把密钥或含源码的完整日志发到聊天中。
- **显示 `No data for this workspace`**。确认终端路径、客户端和安装使用的 `--data` 目录一致。尚未启动服务的项目也可能暂无数据。

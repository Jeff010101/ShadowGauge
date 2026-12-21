# 安装 ShadowGauge

[English](quickstart.md)

ShadowGauge 帮你判断哪些开发任务可以交给另一个模型或 API。你照常使用编程助手，ShadowGauge 会把符合条件的交付和候选服务的独立方案进行比较。最终采用什么仍由你的编程助手决定。

当前试用关注交付质量、服务可靠性和评测覆盖率。后台评分无法代表主模型的选择。双路运行会产生额外调用，不能直接证明节省了成本。你可以只贡献汇总数据，无需阅读报告或逐条打分。

**准备环境**　需要 Python 3.11 或以上版本、已登录的客户端，以及支持非流式 Chat Completions 的服务。使用 Git 项目时还需安装 Git。客户端参数分别为本地 VS Code Copilot 的 `vscode`、Codex CLI 的 `codex` 和 Claude Code 的 `claude`。

在运行客户端的机器上，将 ZIP 解压到目标项目之外。如果你拿到的是源码，请在其根目录运行 `python build.py`。将 `ShadowGauge.pyz` 放在固定路径，并在其所在目录运行命令。

## 选择哪些内容可以离开项目

两种方式都可能产生额外的 API 费用。一个任务可能触发多次调用。如需限制开支，请使用服务提供方的预算设置。请先确认项目允许向候选服务发送以下内容。评审默认使用候选服务。如果另选评审服务，也要确认允许它接收任务、路径、初始源码、双方答案和检查结果。自动筛查可能漏掉敏感信息。

| 选择 | 启用的功能 |
| --- | --- |
| **指定路径** | 只允许选取与路径规则匹配的文件。任务描述和提案仍可能发送给服务，路径规则无法过滤提示词里的敏感信息。 |
| **完整交付评测** | 还包括主模型独立完成的任务，新对话也会自动采集。程序先在本机读取符合条件的文件，再按需发送任务描述、相对路径清单、选中文件的内容、拟拆分的工作单元、双方交付、检查结果和最终答复。选中的文件可能包含隐藏文件和被 Git 忽略的文件。 |

请通过你的密钥管理器，在启动客户端的环境中设置 `SHADOWGAUGE_B_KEY`。切勿将其值粘贴到聊天、命令或文件中。如果客户端已在运行，请从该环境重启。集成终端无法更改其父进程。

## 使用 AI 助手安装

填写方括号内容，选择一种范围，然后粘贴此请求。如需手动安装，请跳到下一节。

> 请按 [压缩包解压目录或源码目录] 里的中文安装指南，给 [项目绝对路径] 的 [客户端] 安装 ShadowGauge。候选服务为 [完整 HTTPS Chat Completions 地址]，模型或路由为 [名称]。我允许的评测范围是 [指定路径规则，或完整交付评测]。只使用环境变量名 SHADOWGAUGE_B_KEY，不要显示或保存密钥值。检查 Python 版本，按需构建，先跑离线演示，再用 --dry-run 预览。列明评测范围、会发送哪些数据、接收地址和受管文件。只应用我已批准的配置。如有冲突，保留原设置并说明。最后运行 status，告诉我怎样确认首个任务已被记录。信任确认和数据分享由我处理。

## 手动安装

任选一种终端，替换项目路径、客户端、服务地址、模型和示例路径规则。默认示例只允许选取 `src/` 中的 Python 文件。如已批准完整交付评测，取消对应 `scope` 行前的注释即可。示例将每次请求的超时时间设为 600 秒。

### PowerShell

```powershell
python -I ShadowGauge.pyz demo
$sg = (Resolve-Path ./ShadowGauge.pyz).Path
$client = 'vscode'
$project = (Resolve-Path 'C:\path\to\project').Path
$scope = @('--allow', 'src/*.py')
# $scope = @('--all-tasks', '--outcomes')
$setup = @('install', $client, $project, '--unified',
  '--url', 'https://api.example.com/v1/chat/completions',
  '--model', 'your-route', '--timeout', '600') + $scope
python -I $sg @setup --dry-run
```

### Bash

```bash
python3 -I ShadowGauge.pyz demo
sg="$PWD/ShadowGauge.pyz"
client=codex
project=/path/to/project
scope=(--allow 'src/*.py')
# scope=(--all-tasks --outcomes)
setup=(install "$client" "$project" --unified
  --url https://api.example.com/v1/chat/completions
  --model your-route --timeout 600 "${scope[@]}")
python3 -I "$sg" "${setup[@]}" --dry-run
```

### 检查预览并应用

演示应输出两行 `PASS`。确认预览列出的目的地、范围和文件。预览不会联系你的服务。在同一个 shell 中应用。

```powershell
python -I $sg @setup
python -I $sg status $client $project
```

```bash
python3 -I "$sg" "${setup[@]}"
python3 -I "$sg" status "$client" "$project"
```

## 验证首个任务

1. 在安装所用的 shell 中确认 `key_available` 为 true。这只检查密钥是否存在。如果为 false，请先修复环境再测试。
2. 打开已安装的项目根目录。检查生成的文件并审阅信任提示。在 VS Code 中重新加载窗口，并开启新的 Copilot Agent 聊天。在 Codex 中以交互方式启动，并在使用 `codex exec` 之前，将项目钩子与工作区信任分开审阅。在 Claude Code 中审阅钩子和 MCP 工具。
3. 请求一项范围内的普通修改。响应后运行同一条 `status` 命令。`hook_seen` 应变为 true。如果仍为 false，请检查项目路径和钩子权限。
4. 完整交付评测启用后，`automatic_outcomes` 应为真，`outcomes.total` 会随工作逐步增长。如果总数始终为零，检查本地会话历史。VS Code 还需要 `~/.copilot/session-state` 下的事件记录。`outcomes.paired` 是已完成的配对数，`outcomes.gaps` 包含在途任务和漏测原因。后台评审结束后可以再次查看。使用指定路径模式时，主模型独立完成的任务可能没有配对。

## 控制与自愿共享

| 操作 | PowerShell | Bash |
| --- | --- | --- |
| 导出摘要 | `python -I $sg contribute $client $project` | `python3 -I "$sg" contribute "$client" "$project"` |
| 本地报告 | `python -I $sg report $client $project` | `python3 -I "$sg" report "$client" "$project"` |
| 暂停 | `python -I $sg pause $client $project` | `python3 -I "$sg" pause "$client" "$project"` |
| 恢复 | `python -I $sg resume $client $project` | `python3 -I "$sg" resume "$client" "$project"` |
| 卸载 | `python -I $sg uninstall $client $project` | `python3 -I "$sg" uninstall "$client" "$project"` |

有了可导出的记录后，`contribute` 会显示本地 JSON 路径，不会自动上传。若愿意参加汇总，检查后只分享这个文件。它包含计数、可用的 token 合计、客户端类型、路由指纹、序列 ID 和修订号，不包含任务原文、源码、密钥或本地路径。同一序列的多次导出可以关联，已知路由也可能通过指纹识别。

请将报告和配置文件保密。生成的文件可能包含本地路径。提交前检查 `git status`。处理机密工作前先暂停。进行中的调用可能仍会完成。卸载会保留本地指标。提供方的数据保留政策仍然适用。

**升级时** 请先完成进行中的工作，并关闭使用该压缩包的客户端。备份旧的可执行文件，在同一路径替换它，然后使用 `--replace` 重复原来的预览和安装。请先检查范围是否有变化。重新打开客户端并验证一个新任务。

**遇到配置冲突时**，请先另存自己的修改，与受管版本核对后再重试升级或卸载。如果预览无法解析客户端配置，检查 JSON 格式，保留已有设置。

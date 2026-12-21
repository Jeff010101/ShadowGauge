# 在 Codex CLI、Claude Code 或 VS Code Copilot 中使用 ShadowGauge

[English](quickstart.md)

照常使用你的开发助手。ShadowGauge 会对照原生子代理与候选 API 的工作成果。启用 `--outcomes` 后，主模型独立完成的任务也能参与对照。测评数据保存在本机。参与者无需打分或阅读报告。

## 一次性安装

使用 Python 3.11 或更高版本，以及已登录、支持子代理的客户端。在运行客户端的机器上，把压缩包解压到项目以外的固定目录。保留程序包，在解压目录运行以下命令。

**升级已有安装时**，先等当前任务结束，关闭使用该程序包的客户端，备份旧 `.pyz`，再解压到原位置。保留原有设置，安装预览和正式安装两条命令都加上 `--replace`。旧版安装和 v1/v2 导出仍受支持。要启用结果观察，在同样的命令中补上 `--outcomes`，完成后新开对话。

候选服务可能收到任务说明、选中的完整文件和提案。两路都可能产生费用。请在允许向该服务发送数据的项目中使用。示例中的 `--all-tasks` 也允许选中隐藏文件和被 Git 忽略的文件。`--outcomes` 需要显式选择加入，且只能与 `--unified --all-tasks` 一起使用。它会在后台观察每个新提示对应的、已授权的新主模型请求，并自动调用候选和评审，无需手动运行观察命令。如需窄范围模式，去掉 `--all-tasks` 和 `--outcomes`，在 PowerShell 中加入 `'--allow', 'src/*.py'`，在 Bash 中加入 `--allow 'src/*.py'`。

通过密钥管理工具将 `SHADOWGAUGE_B_KEY` 注入启动客户端的环境。不要把密钥写入命令和项目文件。如果 VS Code 已经打开，请从配置好的环境重启编辑器。只在集成终端设置变量，只有该终端及其子进程能读到。

**任选一种终端**。将客户端设为 `vscode`、`codex` 或 `claude`，替换项目根目录、完整的 Chat Completions 地址和模型或路由名称。示例为长任务预留了 600 秒的 API 调用时间，可按需调整 `--timeout`。候选结果较慢时，主模型可先继续开发。

### PowerShell

```powershell
python -I ShadowGauge.pyz demo
$sg = (Resolve-Path ./ShadowGauge.pyz).Path
$client = 'vscode'
$project = 'C:\path\to\project'
$setup = @('install', $client, $project, '--unified', '--all-tasks', '--outcomes',
  '--url', 'https://api.example.com/v1/chat/completions',
  '--model', 'your-route', '--timeout', '600')
python -I $sg @setup --dry-run
```

### Bash

```bash
python3 -I ShadowGauge.pyz demo
sg="$PWD/ShadowGauge.pyz"
client=codex
project=/path/to/project
setup=(install "$client" "$project" --unified --all-tasks --outcomes
  --url https://api.example.com/v1/chat/completions --model your-route --timeout 600)
python3 -I "$sg" "${setup[@]}" --dry-run
```

## 核对后安装

离线自检应显示两行 PASS。核对预览列出的文件后，在同一终端安装并确认 `key_available` 为真。

```powershell
python -I $sg @setup
python -I $sg status $client $project
```

```bash
python3 -I "$sg" "${setup[@]}"
python3 -I "$sg" status "$client" "$project"
```

## 正常开发

- **VS Code Copilot** — 在本地窗口打开安装时指定的项目根目录。会话事件应保存在本机的 `~/.copilot/session-state`。核对信任提示和钩子，在命令面板运行 **Developer: Reload Window**，然后新开一个 Copilot Agent 对话。
- **Codex CLI** — 首次请从项目目录交互式启动，分别检查工作区和项目钩子的信任状态，再使用 `codex exec`。实测中，仅信任工作区时，开发任务可以成功，但未获信任的钩子不会采集数据。需要实时委派时请启用子代理。
- **Claude Code** — 从项目目录启动，按提示核对钩子和 MCP 工具。拒绝工具调用可能使实时对照无法启动。

照常提出开发需求。收到第一次回复后，再运行状态命令，确认 `hook_seen` 为真。用 `--outcomes` 安装后，`outcomes.total` 应随着开发逐步增长，`outcomes.paired` 代表有效对照数量。`outcomes.gaps` 中包括正在处理的任务（`planning`、`planned`、`reviewing`）和未配对原因。后台评审需要时间，稍后再查即可。

若总数一直为零，请确认当前打开的是安装时指定的项目目录，并检查项目是否受信任、钩子是否启用，以及本地会话记录是否可用。更改配置后请新开对话。自动生成的本地配置无需提交。

## 使用 `--outcomes` 的范围与隐私

- **观察对象**：安装后新提示产生的、已授权范围内的新主模型请求。不回溯安装前已有的请求，也不改动编辑器设置、不应用补丁、不替主模型投票。
- **发送内容**：同意发送任务描述、相对文件清单、已批准的文件内容、最终答复和两份提案，供候选服务和评审使用。每个被观察的请求都会产生额外的候选与评审费用。只在允许共享这些材料的项目中使用。
- **局限**：客户端日志缺失、格式变化或工作区不匹配时无法观察。后台评审反映两份交付的相对质量，不能据此推断主模型实际采纳了哪份，也不能直接推算节省量。
- **撤销**：`pause` 停止新的观察，`uninstall` 移除受管配置。去掉 `--outcomes` 并加 `--replace` 重新安装，可回到不含结果观察的配置。已发出的请求仍可能完成，本地指标不会被自动删除，已交接的 JSON 也无法收回。

## 可选的数据交接与管理

| 操作 | PowerShell | Bash |
| --- | --- | --- |
| 导出计数 | `python -I $sg contribute $client $project` | `python3 -I "$sg" contribute "$client" "$project"` |
| 本地报告 | `python -I $sg report $client $project` | `python3 -I "$sg" report "$client" "$project"` |
| 暂停 | `python -I $sg pause $client $project` | `python3 -I "$sg" pause "$client" "$project"` |
| 恢复 | `python -I $sg resume $client $project` | `python3 -I "$sg" resume "$client" "$project"` |
| 卸载 | `python -I $sg uninstall $client $project` | `python3 -I "$sg" uninstall "$client" "$project"` |

`contribute` 会在本机生成累计统计文件并打印路径，不会上传任何内容。使用 `--outcomes` 时导出为 v3，增加累计的请求结果计数（包括仅由主模型完成的请求），不含自由文本。即使没有任何委派也能导出。旧版 v1/v2 路径仍可使用。如愿参与汇总，只需交接这一份 JSON。它包含计数、客户端类型、路由指纹、随机序列标识和版本号。同一序列的多次导出可以关联。请将日志和原始报告留在本机。

未使用 `--outcomes` 时，VS Code 还可以单独启动下一步动作对照，观察主模型直接完成的工作。在下一次请求前启动即可，已有对话也能使用，无需更改编辑器设置。即使没有委派，也能导出实时观察的计数。每次请求候选服务会额外产生费用。动作一致率不能说明哪一份交付更好。

运行 `python -I ShadowGauge.pyz decisions vscode "$project" --task-context --watch` 在本地预览。项目已获全范围共享授权并以 `--all-tasks` 安装时，可追加 `--send` 对比新任务并纳入导出。会发送任务描述、之前的动作类型、完成标记和允许的相对文件名。按 Ctrl+C 停止。

可在授权范围内让自己的 AI 解读本地报告。请分开看质量、主模型偏好和实际落盘。仅凭双路数据无法推算替换服务的节省量。卸载会保留本地指标。请先卸载再移除程序包。

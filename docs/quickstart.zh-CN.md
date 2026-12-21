# 在 Codex CLI、Claude Code 或 VS Code Copilot 中使用 ShadowGauge

[English](quickstart.md)

照常开发即可。ShadowGauge 会把原生子代理和候选 API 在同一子任务上的表现记录到本机。参与者无需打分或阅读报告。

## 一次性安装

使用 Python 3.11 或更高版本，以及已登录、支持子代理的客户端。在运行客户端的机器上，把压缩包解压到项目以外的固定目录。保留程序包，在解压目录运行以下命令。

**升级已有安装时**，先等当前任务结束，关闭使用该程序包的客户端，备份旧 `.pyz`，再解压到原位置。保留原有设置，安装预览和正式安装两条命令都加上 `--replace`。

候选服务可能收到任务说明、选中的完整文件和提案。两路都可能产生费用。请在允许向该服务发送数据的项目中使用。示例中的 `--all-tasks` 也允许选中隐藏文件和被 Git 忽略的文件。如需缩小文件范围，在 PowerShell 中将它换成 `'--allow', 'src/*.py'`，在 Bash 中换成 `--allow 'src/*.py'`。

通过密钥管理工具将 `SHADOWGAUGE_B_KEY` 注入启动客户端的环境。不要把密钥写入命令和项目文件。如果 VS Code 已经打开，请从配置好的环境重启编辑器。只在集成终端设置变量，只有该终端及其子进程能读到。

**任选一种终端**。将客户端设为 `vscode`、`codex` 或 `claude`，替换项目根目录、完整的 Chat Completions 地址和模型或路由名称。示例为长任务预留了 600 秒的 API 调用时间，可按需调整 `--timeout`。候选结果较慢时，主模型可先继续开发。

### PowerShell

```powershell
python -I ShadowGauge.pyz demo
$sg = (Resolve-Path ./ShadowGauge.pyz).Path
$client = 'vscode'
$project = 'C:\path\to\project'
$setup = @('install', $client, $project, '--unified', '--all-tasks',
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
setup=(install "$client" "$project" --unified --all-tasks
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
- **Codex CLI 或 Claude Code** — 从项目目录启动客户端。使用 Codex 时请启用子代理。按提示核对信任设置、钩子和 MCP 工具，然后新开对话。

照常提出开发需求即可。委派子任务时可能触发盲评，主模型独立完成的任务可能没有配对。再次运行状态命令可检查 `hook_seen`。自动生成的本机配置无需提交。

## 可选的数据交接与管理

| 操作 | PowerShell | Bash |
| --- | --- | --- |
| 导出计数 | `python -I $sg contribute $client $project` | `python3 -I "$sg" contribute "$client" "$project"` |
| 本地报告 | `python -I $sg report $client $project` | `python3 -I "$sg" report "$client" "$project"` |
| 暂停 | `python -I $sg pause $client $project` | `python3 -I "$sg" pause "$client" "$project"` |
| 恢复 | `python -I $sg resume $client $project` | `python3 -I "$sg" resume "$client" "$project"` |
| 卸载 | `python -I $sg uninstall $client $project` | `python3 -I "$sg" uninstall "$client" "$project"` |

观察到委派后，`contribute` 会在本机生成累计统计文件并打印路径，不会上传任何内容。如愿参与汇总，只需交接这一份 JSON。它包含计数、客户端类型、路由指纹、随机序列标识和版本号。同一序列的多次导出可以关联。请将日志和原始报告留在本机。

VS Code 还可以单独启动下一步动作对照，观察主模型直接完成的工作。在下一次请求前启动即可，已有对话也能使用，无需更改编辑器设置。即使没有委派，也能导出实时观察的计数。每次请求候选服务会额外产生费用。动作一致率不能说明哪一份交付更好。

运行 `python -I ShadowGauge.pyz decisions vscode "$project" --task-context --watch` 在本地预览。项目已获全范围共享授权并以 `--all-tasks` 安装时，可追加 `--send` 对比新任务并纳入导出。会发送任务描述、之前的动作类型、完成标记和允许的相对文件名。按 Ctrl+C 停止。

可在授权范围内让自己的 AI 解读本地报告。请分开看质量、主模型偏好和实际落盘。仅凭双路数据无法推算替换服务的节省量。卸载会保留本地指标。请先卸载再移除程序包。

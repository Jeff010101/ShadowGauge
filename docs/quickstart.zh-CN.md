# 在 Codex CLI 或 Claude Code 中使用 ShadowGauge

[English](quickstart.md)

照常开发即可。ShadowGauge 会把原生子代理和候选 API 在同一子任务上的表现记录到本机。参与者无需打分或阅读报告。

## 一次性安装

使用 Python 3.11 或更高版本，以及已登录、支持子代理的客户端。在运行客户端的机器上，把压缩包解压到项目以外的固定目录。在该目录运行 `python3 -I ShadowGauge.pyz demo`，离线自检应显示两行 PASS。

候选服务可能收到任务说明、选中的完整文件和提案。两路都可能产生费用。请在允许向该服务发送数据的项目中使用。通过密钥管理工具将 `SHADOWGAUGE_B_KEY` 注入启动客户端的环境，不把密钥写入命令和项目文件。

在 Bash 中将客户端设为 `codex` 或 `claude`，按试用配置替换项目路径、完整的 Chat Completions 地址和模型或路由名称。

```bash
sg="$PWD/ShadowGauge.pyz"
client=codex
project=/path/to/project
setup=(install "$client" "$project" --unified --all-tasks
  --url https://api.example.com/v1/chat/completions --model your-route)
python3 -I "$sg" "${setup[@]}" --dry-run
```

核对预览中的文件。如需缩小范围，可将 `--all-tasks` 换成一个或多个 `--allow 'src/*.py'` 规则。安装后确认 `key_available` 为真。

```bash
python3 -I "$sg" "${setup[@]}"
python3 -I "$sg" status "$client" "$project"
cd "$project"
"$client"
```

按客户端提示核对项目信任、钩子和 MCP 工具。使用 Codex 时请启用子代理。新开对话后正常开发，有委派时可能触发盲评。候选结果较慢时，主模型可直接继续。主模型独立完成的请求可能没有配对。完成任务后可再运行 `status` 检查 `hook_seen`。自动生成的本机配置无需提交。

## 可选的数据交接

在同一终端运行 `python3 -I "$sg" contribute "$client" "$project"`。命令只在本机生成累计统计文件并打印路径。如愿参与汇总，只需交接这一份 JSON。它包含计数、客户端类型、路由指纹、随机序列标识和版本号。同一序列的多次导出可以关联。请将日志和原始报告留在本机。

需要个人解读时，运行 `python3 -I "$sg" report "$client" "$project"`，可在授权范围内让自己的 AI 解读本地报告。请分开看质量评价、主模型选择和实际落盘。双路并行的用量无法直接推算替换服务能节省多少。

## 停用

运行 `python3 -I "$sg" pause "$client" "$project"` 停止新的评测。将 `pause` 换成 `resume` 可恢复，换成 `uninstall` 可卸载。卸载保留本地指标。请先卸载再移除程序包。

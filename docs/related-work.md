# 现有工作与复用判断

[项目概览](../README.md) · [M1 方案](personal-evaluation.md)

这份立项调研记录了 2026 年 12 月 17 日对完整任务后台回放的研究。以下复用判断来自公开文档和论文。当前 [M1 原型](personal-evaluation.md) 以可独立验收的子任务为单位，支持跨文件的双路执行与匿名择优。表中的整段会话还原、独立沙箱与自动验收仍属于研究方向。

## 优先验证的三个环节

| 环节 | 已有工作 | 在 ShadowGauge 里验证什么 |
|---|---|---|
| 捕获任务起点 | [Codex Hooks](https://learn.chatgpt.com/docs/hooks) 与 [Claude Code Hooks](https://code.claude.com/docs/en/hooks) 支持后台命令钩子。 | 异步通知与编程助手首次写文件之间有竞争。验证能否凭已有快照和事件还原起点。钩子静默退出，不向主会话追加上下文。 |
| 构造可验收任务 | [evals-from-sessions](https://github.com/ibragim-bad/evals-from-sessions) 把历史会话转为 Harbor 任务，并安排人工审核。[RELAI](https://github.com/relai-ai/agent-eval-loop) 能从合并的 PR 构造带隐藏测试的用例。 | 借用验收器校准和防止答案泄漏的方法。先确定哪些任务能自动通过质量检查，避免每次都要求开发者审核。 |
| 隔离和比较 | [Harbor](https://www.harborframework.com/) 提供沙箱任务框架。[Pairmark](https://github.com/Hemanshu-Upadhyay/pairmark) 演示同题双跑、盲评和报告。[SessionBench](https://github.com/akuik/sessionbench-swe) 对多轮任务做配对比较。 | 优先验证 Harbor 能否运行同一助手的两套服务配置，保留独立工具轨迹、失败信息和用量。先复用可用组件，再补缺口。 |

## 相近方案的区别

- [Tkngate](https://github.com/tkngate/tkngate/blob/main/docs/shadow-mode.md) 在请求层异步复制部分流量。适合测服务延迟和状态。对完整代码任务，候选模型需要基于自己修改后的文件继续行动。
- [Effortlane](https://github.com/itscloud0/effortlane) 的影子模式能记录路由建议，同时保留前台执行方式。ShadowGauge 还需要在后台真正执行候选路径，才能观察它是否解决了任务。
- [bon-arena](https://github.com/jacksuzuki/bon-arena) 支持多份实现的比较、组合与采纳。这些交互可供当前子任务择优流程参考。纯后台回放需要单独区分模型偏好和真实采纳。

## 研究问题与阅读顺序

1. **真实任务能自动还原到什么程度？** [REAP](https://arxiv.org/abs/2604.01527) 讨论从生产会话筛选任务和验证测试稳定性。[Trace2Eval](https://arxiv.org/abs/2611.06506) 讨论从交互轨迹恢复工作环境。优先统计失败原因和覆盖偏差。
2. **多轮交互怎样公平重演？** [SWE-WhatIf](https://arxiv.org/abs/2611.21095) 讨论候选路径发生变化后如何处理后续反馈。[SWE-SessionSift](https://arxiv.org/abs/2612.20146) 区分任务类型和需求出现时刻。仍需交互才能明确要求的任务暂不配对，后续单独研究。
3. **后台评分能否预测真实体验？** [Copilot Arena](https://proceedings.mlr.press/v267/chi25a.html) 提供开发环境中采集用户偏好的参照。有明确自愿参与的验证样本后，才能估算后台评分与人类选择的一致性。
4. **同一个模型经不同 API 交付，结果会相差多少？** [When Is the Same Model Not the Same Service?](https://arxiv.org/abs/2605.02821) 研究托管服务间的差异。记录服务、时间、任务分布和可观测的路由信息，避免将差异一概归因于模型。

## 后台回放实验需要的证据

对一个有已知答案的本地小任务，记录任务能否还原、候选是否隔离、验收能否区分正确与错误实现、前台有无可测开销。对每个拟复用组件给出一项结论和依据，注明直接复用、需要适配或暂缓。

"""Shared intent hints for first-turn routing and evidence ranking."""

import re

DESIGN = re.compile(
    r"设计|架构|调研|技术选型|需求分析|可行性|开发目标|梳理.{0,12}(?:方案|目标)"
    r"|\b(?:design|architecture|architectural|feasibility|research|trade[- ]?offs?)\b",
    re.IGNORECASE,
)
ACTION = re.compile(
    r"实现(?!方案|思路|原理|方式|细节|路径)|改造|新增(?!测试)|重构|落地|"
    r"更新|修改|改成|改为|改好|添加|编写(?!测试)|写一个|增加(?!测试)|补充.{0,8}文档|"
    r"(?:按|基于|参考|依据|根据).{0,16}(?:设计|架构).{0,8}开发(?!目标|计划|流程|方案|方向)|"
    r"开发(?:一个|出|新)|"
    r"\b(?:implement|refactor|build|write|add|update|create|modify|develop)\b|"
    r"(?<!a )\bchange\b",
    re.IGNORECASE,
)


def category(prompt):
    if re.search(
        r"(?i)只读|只分析|(?:不要改(?:变|动)?|不修改|不改动)(?!\s*(?:原始?|输入|已有)?(?:数据|输入|参数|对象|顺序|行|行为|接口))|不(?:要|用)?(?:写代码|实现)|"
        r"解释|为什么|如何|\b(explain|read.only|why|how|do not edit|no code)\b",
        prompt,
    ):
        return "research"
    if re.search(
        r"(?i)(?:只|仅)(?:编写|修改|补充|新增|写|改|补|加)(?:回归|单元|集成)?测试|"
        r"\b(?:tests? only|only (?:write|change|update|add) (?:\w+ )?tests?)\b",
        prompt,
    ):
        return "test"
    if re.search(
        r"(?i)修复|排查|报错|调试|异常|失败|\b(fix|debug|failure|traceback|bug|error)\b",
        prompt,
    ):
        return "debug"
    if re.search(r"(?i)评审|审查|检查一下|\breview\b", prompt):
        return "review"
    if (
        DESIGN.search(prompt) or re.search(r"(?i)先讨论|\bdiscuss\b", prompt)
    ) and not ACTION.search(prompt):
        if re.search(r"(?i)(?:写|补|加|新增)测试", prompt):
            return "test"
        return "research"
    if re.search(
        r"(?i)(?:增加|添加|写一个|编写)(?!\s*(?:回归|单元|集成)?(?:测试|用例))[^。；\n]{1,120}(?:并|同时|，)|实现|功能|改造|新增(?!测试)|重构|优化|支持|开发|\b(implement|refactor|build|feature|support|improve)\b"
        r"|\b(?:add|create|modify|update)\s+(?!(?:\w+\s+){0,2}tests?\b)[^\n.;]{1,120}?\b(?:and|with)\b.{0,32}\btests?\b",
        prompt,
    ):
        return "implement"
    if re.search(r"(?i)测试|用例|\b(tests?|testing|pytest)\b", prompt):
        return "test"
    if ACTION.search(prompt):
        return "implement"
    return "research"

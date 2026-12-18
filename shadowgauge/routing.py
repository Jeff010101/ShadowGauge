"""Partition distinct responsibilities. The host always integrates and runs checks."""

import re

from .intent import DESIGN

NO_TESTS = re.compile(
    r"不(?:要|用|需要)?(?:写|生成|添加|新增)?测试|无需测试|"
    r"\b(?:no|without|skip)\s+tests?\b|\b(?:do not|don't|dont)\s+(?:write|add|generate|create)\s+(?:any\s+)?tests?\b",
    re.IGNORECASE,
)
WANT_TESTS = re.compile(r"测试|回归|用例|\b(?:tests?|testing|regression|pytest)\b", re.IGNORECASE)
WANT_DOCS = re.compile(r"文档|\b(?:docs?|documentation|readme|changelog)\b", re.IGNORECASE)
DOC_EXT = (".md", ".rst", ".txt", ".adoc")


def _is_test(path):
    p = path.replace("\\", "/").lower()
    parts = p.split("/")
    name = parts[-1]
    return (
        any(x in ("test", "tests", "__tests__") for x in parts[:-1])
        or name.startswith("test_")
        or re.search(r"(_test|\.test|\.spec)\.[a-z0-9]+$", name) is not None
    )


def _is_doc(path):
    p = path.replace("\\", "/").lower()
    return p.endswith(DOC_EXT) or "docs" in p.split("/")[:-1]


def plan(kind, prompt, files, budget):
    tests = [p for p in files if _is_test(p)]
    docs = [p for p in files if _is_doc(p) and p not in tests]
    code = [p for p in files if p not in tests and p not in docs]
    if kind in ("review", "research"):
        if kind == "research" and budget != 1 and DESIGN.search(prompt) and docs and code:
            return [
                (
                    "research",
                    "Derive goals, constraints and unresolved decisions from the docs.",
                    [],
                ),
                (
                    "research",
                    "Check interface feasibility in code. Propose a concrete validation experiment and failure criteria. No edits.",
                    [],
                ),
            ]
        return [(kind, "", [])]
    if NO_TESTS.search(prompt):
        tests = []
    if kind == "test":
        return [("test", "Only propose regression tests for the requested behavior.", tests)]
    targets = code + (docs if WANT_DOCS.search(prompt) else [])
    if budget != 1 and code and tests and (kind == "debug" or WANT_TESTS.search(prompt)):
        return [
            (
                kind,
                "Implement the requested behavior only. A separate worker handles tests.",
                targets,
            ),
            (
                "test",
                "Independently implement runnable regression tests for the specified public behavior. Another worker changes the source. Use compact table-driven cases, preferably under 60 added lines unless the user requests otherwise.",
                tests,
            ),
        ]
    return [(kind, "", targets + tests)]


def units(kind, prompt, files, budget):
    work = plan(kind, prompt, files, budget)
    for index, (role, guidance, targets) in enumerate(work):
        sources = files
        if len(work) > 1 and kind == "research":
            sources = {p: text for p, text in files.items() if _is_doc(p) == (index == 0)}
        elif len(work) > 1 and role != "test":
            sources = {p: text for p, text in files.items() if not _is_test(p)}
        yield role, guidance, sources, targets

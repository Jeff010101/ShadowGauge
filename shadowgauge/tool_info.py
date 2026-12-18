"""Normalize Copilot events without retaining arguments, commands or results."""

import json
import re

VALIDATION = re.compile(
    r"(?i)^\s*(?:(?:python3?|py)(?:\s+-B)?\s+-m\s+)?"
    r"(?:pytest|unittest|ruff\s+check|cargo\s+test|go\s+test|npm\s+test)\b"
)


def arguments(value):
    if isinstance(value, str) and len(value) <= 1024 * 1024:
        try:
            value = json.loads(value)
        except (ValueError, RecursionError):
            return {}
    return value if isinstance(value, dict) else {}


def validation(cmd):
    return (
        isinstance(cmd, str)
        and not re.search(r"[\r\n;&|><\x60$]", cmd)
        and VALIDATION.match(cmd) is not None
    )


def exit_code(value):
    if type(value) is int or (type(value) is float and value.is_integer()):
        return int(value)
    return None

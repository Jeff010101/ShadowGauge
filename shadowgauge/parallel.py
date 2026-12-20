"""Exact in-memory composition for parallel edit review and readback."""

import ast
import json
from contextlib import suppress

from .checkouts import location
from .core import _replacements, digest
from .provider import expand


def _parallel_definitions(path, old, now, proposal):
    """Keep verified definitions first when both workers insert at the same boundary."""
    if not path.endswith(".py"):
        return None
    base, first, second = (s.splitlines(True) for s in (old, now, proposal))
    at = next((i for i, (a, b) in enumerate(zip(base, first)) if a != b), len(base))
    middle = at + len(first) - len(base)
    end = at + len(second) - len(base)
    if not (at < middle and at < end and first[middle:] == second[end:] == base[at:]):
        return None
    if second[:at] != base[:at] or not first[middle - 1].endswith(("\n", "\r")):
        return None
    merged = "".join(first[:middle] + second[at:])
    last = middle + end - at
    try:
        tree = ast.parse(merged)
        for scope in [tree, *(n for n in tree.body if isinstance(n, ast.ClassDef))]:
            body = scope.body
            left = [n for n in body if at < n.lineno <= middle]
            right = [n for n in body if middle < n.lineno <= last]
            if not left or not right:
                continue
            added = left + right
            names = {getattr(n, "name", None) for n in body if n not in added}
            for node in ast.walk(scope):
                if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                    names.add(node.id)
                if isinstance(node, ast.alias):
                    names.add(node.asname or node.name.split(".")[0])
            for node in added:
                if (
                    not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                    or node.name in names
                    or node.decorator_list
                    or any(isinstance(n, ast.Call) for n in ast.walk(node.args))
                ):
                    return None
                names.add(node.name)
            # Each side must survive intact, including indentation and scope.
            for removed, source in ((left, proposal), (right, now), (added, old)):
                scope.body = [n for n in body if n not in removed]
                if ast.dump(tree) != ast.dump(ast.parse(source)):
                    return None
            return merged
    except (SyntaxError, ValueError, RecursionError):
        return None
    return None


def combine(path, old, first, second):
    """Apply disjoint edits in either order, or distinct definitions in the given order."""
    try:
        a, b = _replacements(old, first), _replacements(old, second)
        if expand(old, a) != first or expand(old, b) != second:
            return None
        with suppress(ValueError):
            combined = expand(second, a)
            if expand(first, b) == combined:
                return combined
        return _parallel_definitions(path, old, first, second)
    except ValueError:
        return None


def record_combinations(store, units, unmatched, *, cli=False):
    """Count exact two-edit compositions without promoting either choice to adoption."""
    if len(unmatched) < 2:
        return
    table = "runs" if cli else "shadows"
    shared = {}
    with store.db() as db:
        rows = {
            rid: raw
            for rid in unmatched
            for (raw,) in db.execute(f"SELECT data FROM {table} WHERE id=?", (rid,))
        }
    # Do not hold the ledger lock while comparing source text.
    for rid, raw in rows.items():
        current = unmatched[rid]
        row = json.loads(raw)
        choice = row.get("selected" if cli else "parent_vote")
        if choice not in ("a", "b") or row.get("handoff") != "review":
            continue
        if (
            row.get("applied_before_choice")
            or row.get("verified")
            or (cli and row["stage"] != "selected")
        ):
            continue
        if not (row.get("file_matches") or {}).get("other"):
            continue
        unit = units[rid]
        if not all((unit.get(k) or {}).get("files") for k in "ab"):
            continue
        for path, proposed in unit[choice]["files"].items():
            old = unit["base"].get(path)
            now = current.get(path)
            if not old or not now or not proposed or proposed == old or now == old:
                continue
            if cli:
                offered = row.get("payload", {}).get("offered", {})
                if offered.get("base", {}).get(path) != digest(old):
                    continue
                if offered.get(choice, {}).get(path) != digest(proposed):
                    continue
            key = (unit["_turn"], *location(unit, path))
            shared.setdefault(key, []).append((rid, old, proposed, now))
    # One whole proposal can explain the file on its own, even from a third task.
    for unit in units.values():
        if unit.get("source") != "delegate":
            continue
        for arm in ("a", "b"):
            for path, text in (unit.get(arm) or {}).get("files", {}).items():
                key = (unit["_turn"], *location(unit, path))
                if key in shared and shared[key][0][-1] == text:
                    del shared[key]
    counts = {}
    for (_, _, path), changes in shared.items():
        if len(changes) != 2:
            continue
        (left, old, a, now), (right, base, b, current) = changes
        if left == right or old != base or a == b or now != current:
            continue
        if combine(path, old, a, b) == now or combine(path, old, b, a) == now:
            for rid in (left, right):
                counts[rid] = counts.get(rid, 0) + 1
    if counts:
        with store.db() as db:
            db.executemany(
                f"UPDATE {table} SET data=json_set(data,'$.combined_files',?) WHERE id=? AND data=?",
                [(n, rid, rows[rid]) for rid, n in counts.items()],
            )

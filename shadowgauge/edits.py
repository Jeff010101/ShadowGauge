import itertools
import json

MAX_EDITS = 32
MAX_BYTES = 48000
KEYS = {"path", "before", "after"}


def _fail():
    raise ValueError("invalid edits")


def _norm(s):
    if not isinstance(s, str) or "\x00" in s:
        _fail()
    return s.replace("\r\n", "\n")


def _safe_path(p):
    if not isinstance(p, str) or not p:
        return False
    if any(ord(c) < 32 or ord(c) == 127 for c in p) or "\\" in p:
        return False
    if p.startswith("/"):
        return False
    parts = p.split("/")
    if (
        len(parts[0]) >= 2
        and parts[0][1] == ":"
        and parts[0][0].isascii()
        and parts[0][0].isalpha()
    ):
        return False
    return all(seg not in ("", ".", "..") for seg in parts)


def validate_edits(files, edits, targets):
    try:
        if not isinstance(edits, list) or not isinstance(targets, list):
            _fail()
        if not hasattr(files, "get") or len(edits) > MAX_EDITS:
            _fail()
        if not all(isinstance(t, str) for t in targets):
            _fail()
        if len(json.dumps(edits, ensure_ascii=False).encode("utf-8")) > MAX_BYTES:
            _fail()
        allowed, spans = set(targets), {}
        for e in edits:
            if not isinstance(e, dict) or set(e) != KEYS:
                _fail()
            path, before, after = e["path"], _norm(e["before"]), _norm(e["after"])
            if not _safe_path(path):
                _fail()
            if path not in allowed or path not in files:
                _fail()
            if before == after:
                _fail()
            orig = files[path]
            if orig is not None and not isinstance(orig, str):
                _fail()
            text = "" if orig is None else _norm(orig)
            if before == "":
                if text != "" or path in spans:
                    _fail()
                start = 0
            else:
                start = text.find(before)
                if start < 0 or text.find(before, start + 1) != -1:
                    _fail()
            lst = spans.setdefault(path, [])
            if any(s == 0 and t == "" for s, _, t, _ in lst):
                _fail()  # an empty-anchor create must be the only edit
            lst.append((start, start + len(before), before, after))
        result = {}
        for path, lst in spans.items():
            orig = files[path]
            text = "" if orig is None else _norm(orig)
            lst.sort(key=lambda x: (x[0], x[1]))
            for a, b in itertools.pairwise(lst):
                if b[0] < a[1] or b[0] == a[0]:
                    _fail()  # overlap or duplicate
            new = text
            for s, end, _, after in reversed(lst):
                new = new[:s] + after + new[end:]
            if new == "" and text != "":
                _fail()  # no whole-file deletes
            if new == text:
                _fail()
            result[path] = new
        return result
    except (ValueError, TypeError, RecursionError):
        raise ValueError("invalid edits") from None

"""In-memory replay of Copilot child-agent events on frozen sources."""

import posixpath
import re
from pathlib import Path

from . import tool_info
from .reliability import diagnose, model_label

SHELL_TOOLS = {
    "bash",
    "powershell",
    "shell",
    "sh",
    "read_bash",
    "write_bash",
    "read_powershell",
    "write_powershell",
}


class NativeTrace:
    def __init__(self, root, base):
        self.root = Path(root)
        self.state = dict(base) if isinstance(base, dict) else {}
        self.files = {}
        self.answer = ""
        self.uncertain = False
        self.extra_sources = False
        self.unwrapped = False
        self.shell = False
        self.metrics = {}
        self._error = None
        self._pending = {}
        self.tool_count = 0

    def feed(self, kind, data):
        try:
            if not isinstance(kind, str) or not isinstance(data, dict):
                return
            if kind == "user.message":
                # A timed-out host hook can leave the original manifest in the
                # child prompt. Retain only the signal, never the prompt itself.
                content = data.get("content")
                if isinstance(content, str) and re.search(
                    r"(?:^|\s)SG_FILES[ \t]+\[[^\r\n]*\]\s*\Z", content
                ):
                    self.unwrapped = True
            elif kind == "tool.execution_start":
                self.tool_count += 1
                self._start(data)
            elif kind == "tool.execution_complete":
                self._complete(data)
            elif kind == "assistant.message":
                content = data.get("content")
                if isinstance(content, str) and content.strip():
                    self.answer = content
            elif kind == "session.error":
                self._error = diagnose(data.get("message"), data.get("statusCode"), host=True)
            elif kind in ("subagent.completed", "subagent.failed"):
                self._metrics(data)
                if kind == "subagent.failed":
                    error = diagnose(data.get("error"), host=True)
                    if self._error:
                        error = (
                            {**error, **self._error}
                            if self._error["reason"] != "unknown"
                            else {**self._error, **error}
                        )
                    self.metrics["failure"] = error
        except (ValueError, TypeError, KeyError):
            self.uncertain = True

    def _start(self, data):
        name = data.get("toolName")
        if not isinstance(name, str):
            return
        name = name.lower()
        if name in SHELL_TOOLS:
            self.shell = True
        elif name == "view":
            key = self._key(tool_info.arguments(data.get("arguments")).get("path"))
            if key not in self.state:
                self.extra_sources = True
        elif name in {"grep", "glob", "read_file", "search_text", "list_dir", "semantic_search"}:
            self.extra_sources = True
        elif name not in ("edit", "create"):
            self.uncertain = True
        else:
            call_id = data.get("toolCallId")
            if not isinstance(call_id, str):
                self.uncertain = True
                return
            self._pending[call_id] = (name, tool_info.arguments(data.get("arguments")))

    def _complete(self, data):
        call_id = data.get("toolCallId")
        item = self._pending.pop(call_id, None) if isinstance(call_id, str) else None
        if item is None or data.get("success") is not True:
            return
        name, args = item
        key = self._key(args.get("path"))
        if key is None or key not in self.state:
            self.uncertain = True
            return
        if name == "create":
            text = args.get("file_text")
            if not isinstance(text, str) or self.state[key] is not None:
                self.uncertain = True
                return
        else:
            old, new = args.get("old_str"), args.get("new_str")
            current = self.state.get(key)
            if (
                not (isinstance(old, str) and isinstance(new, str) and isinstance(current, str))
                or not old
                or current.count(old) != 1
            ):
                self.uncertain = True
                return
            text = current.replace(old, new, 1)
        self.state[key] = text
        self.files[key] = text

    def _key(self, path):
        if not isinstance(path, str) or not path or "\0" in path:
            return None
        path = path.replace("\\", "/")
        root = self.root.as_posix().rstrip("/")
        if path.casefold().startswith(root.casefold() + "/"):
            path = path[len(root) + 1 :]
        elif path.startswith("/") or re.match(r"^[A-Za-z]:", path):
            return None
        rel = posixpath.normpath(path)
        if rel == "." or rel == ".." or rel.startswith("../"):
            return None
        return rel

    def _metrics(self, data):
        src = data.get("metrics") if isinstance(data.get("metrics"), dict) else data
        out = {}
        duration = src.get("durationMs")
        tokens = src.get("totalTokens")
        model = src.get("model", data.get("model"))
        if type(duration) is int and duration >= 0:
            out["ms"] = duration
        if type(tokens) is int and tokens >= 0:
            out["host_total_tokens"] = tokens
        if model_label(model):
            out["model"] = model
        self.metrics = out

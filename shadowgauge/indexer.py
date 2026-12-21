"""Local evidence selection: Git-tracked, allowed, safe files only. No edits, no network."""

import contextlib
import fnmatch
import hashlib
import json
import math
import re
import shutil
import sqlite3
import subprocess
import time
from collections import Counter
from pathlib import Path

from .core import PRIVATE_VALUE, SENSITIVE, _read_source, in_git_worktree
from .intent import DESIGN, category

MAX_FILES = 5
DOCS = {".md", ".mdx", ".rst", ".adoc"}
CONTRACT = re.compile(
    r"(?:^|[/_.-])(?:contracts?|interfaces?|protocols?|schemas?|api|specs?)(?:[/_.-]|$)"
)
OVERVIEW = re.compile(
    r"(?:^|[/_.-])(?:architecture|overview|design|roadmap|direction|goals|rfc|adr)(?:[/_.-]|$)"
)
PACKAGING = {
    "package.json",
    "package-lock.json",
    "pyproject.toml",
    "setup.py",
    "hatch_build.py",
    "pnpm-lock.yaml",
}


def _design_weight(name, prompt):
    """Prefer design evidence over incidental matches in prose and build metadata."""
    path = Path(name.lower())
    if path.suffix in {".vtt", ".srt"} and not re.search(
        r"字幕|subtitle|caption|vtt|srt", prompt, re.IGNORECASE
    ):
        return 0
    if (path.name in PACKAGING or path.suffix == ".lock") and not re.search(
        r"打包|构建|依赖|锁文件|packag|build|dependenc|lockfile", prompt, re.IGNORECASE
    ):
        return 0
    if path.suffix in DOCS:
        if OVERVIEW.search(path.stem):
            return 3 + bool(OVERVIEW.search(path.parent.as_posix()))
        return 1.5 if OVERVIEW.search(name.lower()) else 1.1
    if CONTRACT.search(name.lower()) and path.stem != "__init__":
        return 2 + bool(CONTRACT.search(path.stem))
    return 1


def source_mix(files):
    """Summarize the input composition without persisting filenames or source."""
    mix = {}
    for name, content in files.items():
        path = Path(name.lower())
        if path.suffix in DOCS:
            kind = "docs"
        elif path.suffix in {".vtt", ".srt"}:
            kind = "subtitles"
        elif path.name in PACKAGING or path.suffix == ".lock":
            kind = "packaging"
        elif CONTRACT.search(name.lower()):
            kind = "interfaces"
        else:
            kind = "other"
        counts = mix.setdefault(kind, {"files": 0, "bytes": 0})
        counts["files"] += 1
        counts["bytes"] += len((content or "").encode())
    return mix


def _h(value, salt):
    return hashlib.sha256((salt + "\0" + value).encode()).hexdigest()[:24]


def _expired(deadline):
    return deadline is not None and time.monotonic() >= deadline


def _bump(stats, key, n=1):
    if isinstance(stats, dict):
        stats[key] = stats.get(key, 0) + n


def _tracked(root, deadline, *, untracked=False):
    git = shutil.which("git")
    if not git or Path(git).resolve().is_relative_to(root) or not in_git_worktree(root):
        return None
    wait = 3 if deadline is None else min(3, deadline - time.monotonic())
    if wait <= 0:
        return None
    try:
        raw = subprocess.check_output(
            [
                git,
                "ls-files",
                "-z",
                "--cached",
                *(["--others", "--exclude-standard"] if untracked else []),
            ],
            cwd=root,
            timeout=wait,
            stderr=subprocess.DEVNULL,
        )
        return sorted({n for n in raw.decode("utf-8").split("\0") if n})
    except (subprocess.SubprocessError, OSError, UnicodeDecodeError):
        return None


def _stat(root, name):
    path = root / name
    # Reject symlinks anywhere along the tracked path.
    for part in [path, *path.parents]:
        if part == root:
            break
        if part.is_symlink() or (hasattr(part, "is_junction") and part.is_junction()):
            return None
    try:
        st = path.stat()
    except OSError:
        return None
    return f"{st.st_size}:{st.st_mtime_ns}:{st.st_ino}" if path.is_file() else None


def select(cfg, prompt, folder=None, deadline=None, stats=None):
    """Return {path: text}. Any failure or expired deadline returns {} (fail closed)."""
    from .context import keywords  # lazy: avoid import cycle

    root = Path(cfg["root"])
    names = _tracked(root, deadline)
    words = keywords(prompt)
    if not names or not prompt.strip() or _expired(deadline):
        return {}
    allowed = [
        n
        for n in names
        if any(fnmatch.fnmatchcase(n, p) for p in cfg["allow"])
        and not SENSITIVE.search(n)
        and not PRIVATE_VALUE.search(n)
    ]
    _bump(stats, "eligible", len(allowed))
    # Explicit mentions by full path or basename (works inside Chinese text too).
    exact = {n for n in allowed if n.casefold() in prompt.casefold() and "/" in n}
    explicit = {
        n for n in allowed if len(Path(n).name) > 2 and Path(n).name.casefold() in prompt.casefold()
    }
    design = DESIGN.search(prompt) and category(prompt) in {"research", "review"}
    if design:
        allowed = [n for n in allowed if n in explicit or _design_weight(n, prompt)]
    title = {n: words & keywords(Path(n).stem) for n in allowed}
    order = sorted(allowed, key=lambda n: (n not in exact, n not in explicit, -len(title[n]), n))
    limit = cfg.get("max_source_bytes") or 64000
    scope = _h(json.dumps([sorted(cfg["allow"]), limit, str(root)]), "scope")
    salt = scope
    db = None
    if folder is not None:
        try:
            db = sqlite3.connect(Path(folder) / "index.sqlite", timeout=1)
            db.execute(
                "CREATE TABLE IF NOT EXISTS terms (k TEXT PRIMARY KEY, st TEXT, size INT, t TEXT)"
            )
        except sqlite3.Error:
            db = None
    safe = {**cfg, "all_tasks": True}
    candidates, freq = [], Counter()
    hw = {_h(w, salt): w for w in words}
    with contextlib.closing(db) if db else contextlib.nullcontext():
        for name in order:
            if _expired(deadline):
                if db:
                    db.commit()
                _bump(stats, "timeout")
                return {}
            st = _stat(root, name)
            if st is None:
                continue
            key = _h(name, salt)
            row = (
                db.execute("SELECT st,size,t FROM terms WHERE k=?", (key,)).fetchone()
                if db
                else None
            )
            if row and row[0] == st:
                size, terms = row[1], set(json.loads(row[2]))
                _bump(stats, "cache_hits")
            else:
                try:
                    text, size = _read_source(safe, name, limit)
                except (OSError, ValueError):
                    continue
                _bump(stats, "scanned")
                if not text:
                    continue
                terms = {_h(w, salt) for w in keywords(text)}
                if db:
                    with contextlib.suppress(sqlite3.Error):
                        db.execute(
                            "INSERT OR REPLACE INTO terms VALUES(?,?,?,?)",
                            (key, st, size, json.dumps(sorted(terms))),
                        )
            _bump(stats, "indexed")
            match = title[name] | {hw[t] for t in terms & hw.keys()}
            if match or name in explicit:
                candidates.append((name, size, title[name], match))
                freq.update(match)
        if db:
            with contextlib.suppress(sqlite3.Error):
                db.commit()

    # A mixed-language topic such as "cache extension" is a stronger signal than
    # conversational bigrams. Keep Chinese-only queries and explicit paths usable.
    focus = set()
    if design:
        focus = {w for w in freq if w.isascii()} - {
            "design",
            "architecture",
            "research",
            "please",
            "discuss",
            "plan",
            "review",
            "help",
            "how",
            "our",
            "can",
            "could",
            "should",
            "would",
            "what",
            "about",
        }

    def score(row):
        name, size, ttl, match = row
        if design:
            if focus:
                match = match & focus
                ttl = ttl & focus
            # Do not bias planning towards tiny stubs over complete documents.
            weight = _design_weight(name, prompt) * min(1, size / 800)
            rel = sum(math.log(1 + len(candidates) / freq[t]) for t in sorted(match))
            return (name in exact, name in explicit, weight * rel + 3 * len(ttl), -size)
        rel = sum(
            (1 if t.isascii() else 0.2) * math.log(1 + len(candidates) / freq[t])
            for t in sorted(match)
        )
        return (
            name in exact,
            name in explicit,
            rel / math.sqrt(1 + size / 5000) + 3 * len(ttl),
        )

    result, remaining = {}, limit
    for name, size, _, match in sorted(candidates, key=score, reverse=True):
        # Only explicit workspace-relative names may go beyond the search
        # shortlist. Matching a basename alone could include unrelated copies.
        named = name in exact or ("/" not in name and name in explicit)
        if len(result) >= MAX_FILES and (cfg.get("strategy") != "adaptive" or not named):
            continue
        if focus and not match & focus and name not in explicit:
            continue
        if _expired(deadline):
            return {}
        if size > remaining or _stat(root, name) is None:
            _bump(stats, "over_budget")
            continue
        try:
            text, real = _read_source(safe, name, remaining)
        except (OSError, ValueError):
            continue
        if not text or real > remaining:
            continue
        result[name] = text
        remaining -= real
    return {} if _expired(deadline) else result

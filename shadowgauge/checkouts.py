"""Resolve editor paths against one session's approved Git checkouts."""

import os
import shutil
import subprocess
from functools import cached_property
from pathlib import Path

from .core import digest


class OutsideCheckout(ValueError):
    """The target is outside all configured checkout roots."""


def location(unit, path):
    """Map a proposal path back to its checkout without persisting absolute paths."""
    if unit.get("mounts"):
        prefix, name = path.split("/", 1)
        return unit["mounts"][prefix], name
    return unit.get("tree", ""), path


def _common(root):
    """Reject stale registrations, replacement repositories and directory aliases."""
    git = shutil.which("git")
    if not git or root.resolve(strict=True) != root or Path(git).resolve().is_relative_to(root):
        raise ValueError("Cannot verify checkout.")
    try:
        raw = subprocess.check_output(
            [git, "rev-parse", "--show-toplevel", "--path-format=absolute", "--git-common-dir"],
            cwd=root,
            timeout=2,
            stderr=subprocess.DEVNULL,
            env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("Cannot verify Git worktree.") from exc
    top, common = raw.decode("utf8").splitlines()
    if Path(top) != root or not Path(common).is_absolute():
        raise ValueError("Git worktree root changed.")
    return Path(common).resolve(strict=True)


def _registered(main, linked):
    """Verify a Git-listed checkout via the standard reciprocal registration files."""
    common, marker = main / ".git", linked / ".git"
    try:
        if (
            not common.is_dir()
            or common.resolve(strict=True) != common
            or (common / "commondir").exists()
            or not marker.is_file()
            or marker.resolve(strict=True) != marker
        ):
            return False
        pointer = marker.read_text("utf8").rstrip("\r\n")
        if not pointer.startswith("gitdir: "):
            return False
        admin = linked / pointer[len("gitdir: ") :]
        if admin.parent != common / "worktrees" or admin.resolve(strict=True) != admin:
            return False
        return (
            (admin / "gitdir").read_text("utf8").rstrip("\r\n") == marker.as_posix()
            and (admin / "commondir").read_text("utf8").strip() == "../.."
            and (admin / "HEAD").is_file()
        )
    except (OSError, ValueError, RuntimeError):
        return False


class Checkouts:
    """One short-lived resolver per hook. Never take a checkout root from an agent."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.root = Path(cfg["root"])
        self.verified = {"": cfg}

    @cached_property
    def roots(self):
        from .observe import _linked_worktrees

        roots = {"": self.root}
        if self.cfg.get("include_worktrees"):
            for root in _linked_worktrees(self.root):
                roots[digest(os.path.normcase(str(root)))] = root
        return roots

    def scope(self, key):
        if key not in self.verified:
            root = self.roots.get(key)
            # Git already listed the root for this hook. Avoid launching two more
            # processes on the dispatch path. Ask Git for nonstandard layouts.
            if root is None or (
                not _registered(self.root, root) and _common(root) != _common(self.root)
            ):
                raise ValueError("Checkout is no longer linked to this workspace.")
            self.verified[key] = {**self.cfg, "root": str(root)}
        return self.verified[key]

    def verify(self, unit):
        for key in unit.get("mounts", {}).values():
            self.scope(key)
        if unit.get("tree"):
            self.scope(unit["tree"])

    def group(self, paths):
        groups, outside = self.partition(paths)
        if outside:
            raise OutsideCheckout("Path outside the authorized checkouts.")
        return groups

    def partition(self, paths):
        """Resolve nested checkouts first. Never open or retain external paths."""
        groups = {}
        outside = False
        for raw in paths:
            path = Path(raw)
            if not path.parts or ".." in path.parts or (path.anchor and not path.is_absolute()):
                raise ValueError("Invalid project path.")
            full = self.root / path
            key, match = max(
                ((k, p) for k, p in self.roots.items() if full.is_relative_to(p)),
                key=lambda entry: len(entry[1].parts),
                default=(None, None),
            )
            if not match:
                outside = True
                continue
            if full == match:
                raise ValueError("Expected a file within the checkout.")
            groups.setdefault(key, []).append(full.relative_to(match).as_posix())
        return groups, outside

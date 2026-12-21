"""Project-level controls. Refuse to replace a modified installation."""

import json
import secrets
import time
from pathlib import Path

from . import pilot_store as store
from .integrations import dump, install, load, managed, render, sha, uninstall
from .provider import key_available


def check(folder, cfg):
    root = Path(cfg["root"])
    for path, item in cfg["manifest"].items():
        dest = managed(root, path)
        if not dest.exists() or sha(dest.read_bytes()) != item["hash"]:
            raise ValueError(f"Managed file changed: {path}. No files replaced.")
        if item["backup"]:
            (folder / cfg["backup"] / item["backup"]).read_bytes()


def migrate(folder, entry, cfg, hook, preview=False):
    root = Path(cfg["root"])
    old = load(folder)
    if old["root"] != str(root) or old["client"] != cfg["client"]:
        raise ValueError("Profile mismatch.")
    check(folder, old)
    if bool(cfg.get("pilot")) == bool(cfg.get("paired")) or cfg.get("context_first"):
        raise ValueError("Migration requires --paired or a single Pilot mode.")

    def original(path):
        item = old["manifest"].get(path)
        if item:
            return (
                (folder / old["backup"] / item["backup"]).read_text("utf-8-sig")
                if item["backup"]
                else ""
            )
        dest = managed(root, path)
        return dest.read_text("utf-8-sig") if dest.exists() else ""

    paths = render(cfg, folder, Path(entry).resolve(), original, hook)
    for path in paths:
        if (
            path not in old["manifest"]
            and managed(root, path).exists()
            and path
            not in (
                ".vscode/mcp.json",
                ".github/copilot-instructions.md",
                ".codex/hooks.json",
                ".cursor/hooks.json",
                ".claude/settings.json",
            )
        ):
            raise ValueError("Already in use: " + path)
    if preview:
        return list(paths)
    same_profile = (
        all(old.get(k) == v for k, v in cfg.items())
        and all(
            old.get(k) == cfg.get(k)
            for k in (
                "worker_model",
                "a",
                "cursor_cli",
                "defer_validation",
                "shadow",
                "unified",
                "include_worktrees",
                "outcomes",
                "judge",
            )
        )
        and paths.keys() == old["manifest"].keys()
        and old.get("hook") == hook
    )
    refresh = False
    if same_profile:
        changed = {p: s for p, s in paths.items() if sha(s.encode()) != old["manifest"][p]["hash"]}
        new_entry = str(entry.resolve())
        if not changed and old.get("entry") == new_entry:
            return list(paths)
        # A versioned archive can coexist with the previous running MCP process.
        # Re-render the same installation with its original entry to prove that
        # the switch changes no tool arguments, permissions or agent behavior.
        switching = old.get("entry") != new_entry
        if cfg["client"] == "vscode" and cfg.get("unified"):
            before = render(cfg, folder, Path(old["entry"]), original, hook) if switching else paths
            refresh = all(
                sha(text.encode()) == old["manifest"][path]["hash"]
                or _guidance_only(root, path, text)
                for path, text in before.items()
            ) and (
                not switching
                or (
                    Path(old["entry"]).suffix == entry.suffix == ".pyz"
                    and entry.is_file()
                    and set(changed) >= {".github/hooks/shadowgauge.json", ".vscode/mcp.json"}
                )
            )
    # A compatible refresh preserves the backup ID that detached workers use.
    archive = folder / old["backup"]
    if refresh:
        archive = folder / ("install-" + secrets.token_hex(5))
        archive.mkdir()
    for i, (path, spec) in enumerate(old["manifest"].items()):
        body = managed(root, path).read_bytes()
        if sha(body) != spec["hash"]:
            raise ValueError("Concurrent change to " + path)
        (archive / f"active-{i}").write_bytes(body)
        if refresh and (name := spec["backup"]):
            (archive / name).write_bytes((folder / old["backup"] / name).read_bytes())
    old["previous_paused"] = (folder / "paused").exists()
    (archive / "previous.json").write_text(dump(dict(old, backup=archive.name)), "utf-8")
    if refresh:
        _refresh_profile(folder, root, old, archive, changed, new_entry)
        return list(paths)
    # Removing only a session count limit requires no hook, scope or service
    # changes. Preserve the original group and keep opt-outs revoked.
    if (
        old.get("strategy") == cfg.get("strategy") == "adaptive"
        and old.get("budget")
        and cfg.get("budget") == 0
        and old.get("entry") == str(entry.resolve())
        and old.get("hook") == hook
        and all(old.get(k) == v for k, v in cfg.items() if k != "budget")
        and paths.keys() == old["manifest"].keys()
        and all(sha(body.encode()) == old["manifest"][p]["hash"] for p, body in paths.items())
    ):
        _remove_session_limit(folder, old, archive)
        return list(paths)
    if (
        old.get("paired")
        and cfg.get("paired")
        and all(
            old.get(key) == cfg.get(key)
            for key in ("client", "cursor_cli", "allow", "all_tasks", "worker_model", "unified")
        )
        and all(
            old["b"].get(key) == cfg["b"].get(key)
            for key in ("url", "model", "key_source", "key_env")
        )
    ):
        cfg = {**cfg, "since": old["since"]}
    uninstall(folder, root)
    try:
        return install(folder, entry, {**cfg, "previous": old["backup"]}, hook)
    except Exception:
        _restore(folder, root, old)
        raise


def _guidance_only(root, path, body):
    if path == ".github/copilot-instructions.md":
        return True
    if path not in (".github/agents/sg-developer.agent.md", ".github/agents/shadowgauge.agent.md"):
        return False

    # Only the description in the agent's YAML header may change.
    def behavior(text):
        header, _, instructions = text.partition("\n---\n")
        return [s for s in header.splitlines() if not s.startswith("description: ")], instructions

    return behavior(managed(root, path).read_text("utf-8")) == behavior(body)


def _refresh_profile(folder, root, old, archive, changed, entry):
    old.pop("previous_paused")
    written = {}
    try:
        for i, (path, item) in enumerate(old["manifest"].items()):
            if path not in changed:
                continue
            dest = managed(root, path)
            if sha(dest.read_bytes()) != item["hash"]:
                raise ValueError("Concurrent change to " + path)
            written[dest] = archive / f"active-{i}"
            body = changed[path].encode()
            temp = dest.with_name(dest.name + "." + secrets.token_hex(6))
            try:
                temp.write_bytes(body)
                temp.replace(dest)
            finally:
                temp.unlink(missing_ok=True)
            item["hash"] = sha(body)
        staging = archive / "settings.new"
        staging.write_text(dump(dict(old, previous=archive.name, entry=entry)), "utf-8")
        staging.replace(folder / "settings.json")
    except Exception:
        for dest, backup in written.items():
            dest.write_bytes(backup.read_bytes())
        raise


def _remove_session_limit(folder, old, archive):
    backup = folder / ("install-" + secrets.token_hex(5))
    backup.mkdir()
    for item in old["manifest"].values():
        name = item["backup"]
        if name:
            (backup / name).write_bytes((archive / name).read_bytes())
    state = dict(old, budget=0, previous=archive.name, backup=backup.name)
    state.pop("previous_paused", None)
    with store.ledger(folder) as db:
        state["continued_sessions"] = {
            row[0]: old["budget"]
            for row in db.execute(
                """SELECT session FROM sessions WHERE mode=? AND arm='hybrid'
                AND policy=? AND capability IS NOT NULL AND started>=?""",
                (old["pilot"], store.policy(old), time.time() - 86400),
            )
        }
        staging = backup / "settings.new"
        staging.write_text(dump(state), "utf-8")
        staging.replace(folder / "settings.json")


def _restore(folder, root, old):
    archive = folder / old["backup"]
    payload = {}
    for i, (path, spec) in enumerate(old["manifest"].items()):
        dest = managed(root, path)
        expect = (archive / spec["backup"]).read_bytes() if spec["backup"] else None
        body = (archive / f"active-{i}").read_bytes()
        if sha(body) != spec["hash"] or (dest.read_bytes() if dest.exists() else None) != expect:
            raise ValueError("Refusing to overwrite changed file " + path)
        payload[dest] = body
    for path, body in payload.items():
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(body)
    if old.pop("previous_paused", False):
        (folder / "paused").touch()
    else:
        (folder / "paused").unlink(missing_ok=True)
    (folder / "settings.json").write_text(dump(old), "utf-8")


def restore(folder, root, cfg):
    if not cfg.get("previous"):
        raise ValueError("No previous profile.")
    archive = folder / cfg["previous"]
    old = json.loads((archive / "previous.json").read_text("utf-8"))
    if old["root"] != str(root) or old["backup"] != archive.name:
        raise ValueError("Profile mismatch.")
    check(folder, cfg)
    for i, (path, spec) in enumerate(old["manifest"].items()):
        dest = managed(root, path)
        expect = (archive / spec["backup"]).read_bytes() if spec["backup"] else None
        if path not in cfg["manifest"] and (dest.read_bytes() if dest.exists() else None) != expect:
            raise ValueError("Refusing to replace " + path)
        if sha((archive / f"active-{i}").read_bytes()) != spec["hash"]:
            raise ValueError("Damaged restore copy.")
    uninstall(folder, root)
    _restore(folder, root, old)


def manage(folder, root, args):
    from .indexer import MAX_FILES, select, source_mix
    from .intent import category
    from .pilot import blocked

    if not (folder / "settings.json").exists():
        if args.action == "status":
            print("Not installed for this worktree.")
            return
        raise ValueError("Missing installation.")
    cfg = load(folder)
    if cfg["root"] != str(root):
        raise ValueError("Workspace mismatch.")
    action = args.action
    if action == "restore":
        restore(folder, root, cfg)
        print("Previous profile restored. Reload the workspace.")
        return
    if cfg.get("paired"):
        from .continuous import manage_paired

        return manage_paired(folder, cfg, action)
    if not cfg.get("pilot"):
        if action == "status":
            check(folder, cfg)
            print(
                "Installed",
                "M2 context-first" if cfg.get("context_first") else "M1 paired",
                "scope",
                cfg["allow"],
            )
            return
        raise ValueError("This command requires --pilot. Use --replace to migrate.")
    paused = folder / "paused"
    if action == "pause":
        paused.touch()
        with store.ledger(folder) as db:
            db.execute("UPDATE sessions SET capability=NULL")
        print("Paused. Existing tickets revoked. In-flight requests may finish.")
    elif action == "resume":
        check(folder, cfg)
        paused.unlink(missing_ok=True)
        print("Resumed for new sessions.")
    elif action == "preview":
        reason = blocked(cfg, args.task)
        stats = {}
        files = {} if reason else select(cfg, args.task, folder, stats=stats)
        roles = []
        if files and cfg["strategy"] == "adaptive" and cfg["pilot"] in ("compare", "hybrid"):
            from .routing import units

            roles = [
                {"kind": role, "sources": list(sources), "targets": targets}
                for role, _, sources, targets in units(
                    category(args.task), args.task, files, cfg["budget"]
                )
            ]
        print(
            dump(
                {
                    "offline": True,
                    "adaptive_initial_if_hybrid": roles,
                    "blocked": reason or None,
                    "category": "skipped" if reason else category(args.task),
                    "source_mix": source_mix(files),
                    "index": stats,
                    "selected_utf8_bytes": {p: len(t.encode()) for p, t in files.items()},
                }
            )
        )
    elif action == "feedback":
        store.feedback(folder, args.session, args.result, args.source)
        print("Updated local quality feedback.")
    else:
        seen = store.sync(folder, cfg)
        days = getattr(args, "days", 30)
        if days < 1:
            raise ValueError("Use a positive reporting period.")
        rows = store.rows(folder, time.time() - days * 86400)
        if action == "report":
            from .pilot_report import make_report

            print(make_report(rows, folder))
            return
        check(folder, cfg)
        marker = folder / "session-started"
        with store.ledger(folder) as db:
            used = db.execute(
                "SELECT count(*) FROM calls WHERE started>=?", (store.utc_day(),)
            ).fetchone()[0]
        print(
            dump(
                {
                    "mode": cfg["pilot"],
                    "strategy": cfg["strategy"],
                    "policy": store.policy(cfg),
                    "hybrid_percent": cfg.get("hybrid_percent", 50)
                    if cfg["pilot"] == "compare"
                    else None,
                    "paused": paused.exists(),
                    "scope": cfg["allow"],
                    "entry": cfg.get("entry"),
                    "key_available": key_available(cfg["b"])
                    if cfg["pilot"] in ("compare", "hybrid")
                    else None,
                    "used_today": used,
                    "daily_limit": cfg["limit"] or "unlimited",
                    "session_limit": cfg["budget"] or "unlimited",
                    "max_task_bytes": cfg.get("max_task_bytes") or 32000,
                    "max_source_bytes": cfg.get("max_source_bytes") or 64000,
                    "inferred_file_limit": MAX_FILES,
                    "explicit_files_can_exceed_limit": cfg["strategy"] == "adaptive",
                    "tracked_files_only_for_automatic_requests": True,
                    "max_output_tokens": cfg["b"].get("max_tokens") or None,
                    "api_timeout_seconds": cfg["b"]["timeout"],
                    "followups_require_tool_event": cfg["strategy"] == "adaptive",
                    "assignment_unit": "session",
                    "wait_seconds": cfg["wait"],
                    "defer_validation": cfg.get("defer_validation", False),
                    "discovered": seen,
                    "hook_seen": marker.is_file() and marker.stat().st_mtime >= cfg["since"],
                    "latest": rows[:1],
                }
            )
        )

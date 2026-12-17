"""ShadowGauge CLI. Run python sg.py --help."""

import argparse
import json
import sqlite3
import sys
from pathlib import Path

from shadowgauge.core import Engine, Store
from shadowgauge.integrations import (
    CLIENTS,
    install,
    load,
    nudge,
    profile,
    session_start,
    uninstall,
)
from shadowgauge.protocol import serve
from shadowgauge.provider import EXAMPLEAPI_MODEL, EXAMPLEAPI_URL, api_key


def parser():
    p = argparse.ArgumentParser(prog="shadowgauge")
    p.add_argument("--data", type=Path, default=Path(sys.argv[0]).resolve().parent / ".shadowgauge")
    actions = p.add_subparsers(dest="action", required=True)
    compare = actions.add_parser(
        "context-report", help="Compare two isolated Copilot event logs locally"
    )
    compare.add_argument("native", type=Path, help="Native events.jsonl")
    compare.add_argument("hybrid", type=Path, help="Hybrid events.jsonl")
    for name in ("serve", "nudge", "session-start", "pilot-prompt"):
        cmd = actions.add_parser(name, help="Internal MCP or prompt-hook entry point")
        cmd.add_argument("folder", type=Path)
    demo = actions.add_parser("demo", help="Offline fixtures, no API key")
    demo.add_argument(
        "--codex",
        action="store_true",
        help="Exercise the installed Codex CLI via a loopback model fixture",
    )
    for name in (
        "install",
        "uninstall",
        "report",
        "status",
        "pause",
        "resume",
        "preview",
        "feedback",
        "restore",
    ):
        cmd = actions.add_parser(name)
        cmd.add_argument("client", choices=CLIENTS)
        cmd.add_argument("workspace", type=Path)
        if name == "install":
            cmd.add_argument(
                "--pilot",
                choices=["observe", "native", "compare", "hybrid"],
                help="VS Code development sessions. Observe/native never send a candidate request.",
            )
            cmd.add_argument(
                "--strategy",
                choices=["inline", "execute", "research"],
                default="inline",
                help="inline: automatic patch or advice; execute: also offer follow-up tools; research: retrieval only",
            )
            cmd.add_argument(
                "--session-limit",
                type=int,
                default=4,
                help="Pilot service calls per Hybrid session, 1-25",
            )
            cmd.add_argument(
                "--wait",
                type=int,
                default=12,
                help="Pilot initial work budget including indexing, in seconds",
            )
            cmd.add_argument(
                "--replace",
                action="store_true",
                help="Migrate a managed VS Code profile to Pilot and retain one-step restore",
            )
            scope = cmd.add_mutually_exclusive_group()
            scope.add_argument(
                "--allow",
                action="append",
                help="Relative source path or fnmatch pattern. Repeatable.",
            )
            scope.add_argument(
                "--all-tasks",
                action="store_true",
                help="Request pairing for every unit, including answers and workspace-wide UTF-8 text edits. Sends the task and selected file contents.",
            )
            cmd.add_argument(
                "--context-first",
                action="store_true",
                help="VS Code M2. Automatically send the initial prompt and selected tracked text matching --allow on new sessions. Replaces M1 pairing.",
            )
            provider = cmd.add_mutually_exclusive_group()
            provider.add_argument("--url", help="Full HTTPS Chat Completions URL")
            provider.add_argument(
                "--exampleapi",
                action="store_true",
                help="Use ExampleAPI and its local ~/.config/exampleapi/key credential.",
            )
            cmd.add_argument(
                "--model",
                help="Request model, defaults to exampleapi/code for --exampleapi",
            )
            cmd.add_argument(
                "--worker-model",
                help="Native subagent model ID or display name. Omit to use client defaults. Does not change the parent.",
            )
            cmd.add_argument(
                "--cursor-cli",
                action="store_true",
                help="Use Cursor CLI Task and allow the required ShadowGauge MCP calls, including API requests, in the project's .cursor/cli.json.",
            )
            cmd.add_argument(
                "--key-env",
                help="Candidate key environment variable for --url (default SHADOWGAUGE_B_KEY)",
            )
            cmd.add_argument(
                "--price",
                nargs=2,
                type=float,
                metavar=("IN", "OUT"),
                help="Estimated USD per million input / output tokens",
            )
            cmd.add_argument(
                "--baseline-url",
                help="Optional controlled comparison using a second Chat Completions URL",
            )
            cmd.add_argument("--baseline-model")
            cmd.add_argument("--baseline-key-env", default="SHADOWGAUGE_A_KEY")
            cmd.add_argument("--baseline-price", nargs=2, type=float, metavar=("IN", "OUT"))
            cmd.add_argument(
                "--limit",
                type=int,
                default=12,
                help="Pair starts per UTC day (default 12, 0 disables this cap)",
            )
            cmd.add_argument("--timeout", type=int, default=30)
            cmd.add_argument(
                "--max-task-bytes",
                type=int,
                default=0,
                help="Optional UTF-8 task budget, 0 for no local cap",
            )
            cmd.add_argument(
                "--max-source-bytes",
                type=int,
                default=0,
                help="Optional total source budget across all files in a pair, 0 for no local cap",
            )
            cmd.add_argument(
                "--max-output-tokens",
                type=int,
                default=0,
                help="0 uses the provider default",
            )
            cmd.add_argument(
                "--verbose",
                action="store_true",
                help="Include comparison notes in development replies",
            )
            cmd.add_argument(
                "--nudge",
                action=argparse.BooleanOptionalAction,
                default=None,
                help="Codex prompt or VS Code session-start reminder, enabled by default on those clients.",
            )
            cmd.add_argument("--dry-run", action="store_true")
        elif name == "report":
            cmd.add_argument("--days", type=int, default=30)
        elif name == "feedback":
            cmd.add_argument(
                "--source", choices=["user", "independent", "generated"], default="user"
            )
            cmd.add_argument("session")
            cmd.add_argument("result", choices=["pass", "fail", "unknown"])
        elif name == "preview":
            cmd.add_argument("task")
    return p


def main():
    args = parser().parse_args()
    if args.action == "context-report":
        from shadowgauge.context_report import compare

        print(
            json.dumps(
                compare(args.native, args.hybrid, args.data),
                indent=2,
                ensure_ascii=False,
            )
        )
        return
    if args.action == "serve":
        cfg = load(args.folder)
        if cfg.get("pilot"):
            from shadowgauge.pilot import Worker

            serve(Worker(args.folder))
        else:
            serve(Engine(cfg, args.folder))
        return
    if args.action in ("nudge", "session-start", "pilot-prompt"):
        try:
            event = json.load(sys.stdin.buffer)
            result = (
                nudge(args.folder, event)
                if args.action == "nudge"
                else session_start(args.folder, event, args.action == "pilot-prompt")
            )
        except (
            OSError,
            sqlite3.Error,
            TypeError,
            ValueError,
            AttributeError,
            RuntimeError,
            KeyError,
        ):
            result = {}
        print(json.dumps(result))
        return
    entry = Path(sys.argv[0]).resolve()
    if args.action == "demo":
        from shadowgauge.demo import run

        return run(args.data.resolve(), entry, args.codex)
    workspace = args.workspace.resolve(strict=True)
    folder = profile(args.data, workspace, args.client)
    if args.action == "install":
        local = args.pilot in ("observe", "native")
        if local and not args.url:
            args.exampleapi = True
        if local and not (args.allow or args.all_tasks):
            args.allow = ["*"]
        if not (args.allow or args.all_tasks) or not (args.exampleapi or args.url):
            raise ValueError("Choose --allow or --all-tasks and --exampleapi or --url.")
        if args.replace and (not args.pilot or args.client != "vscode"):
            raise ValueError("Migration is only available for VS Code Pilot.")
        if args.exampleapi and args.key_env is not None:
            raise ValueError("Use --key-env with --url. ExampleAPI uses its own local credential.")
        if not args.exampleapi and not args.model:
            raise ValueError("Specify --model with --url.")
        cfg = {
            "client": args.client,
            "root": str(workspace),
            "allow": ["*"] if args.all_tasks else args.allow,
            "all_tasks": args.all_tasks,
            "limit": args.limit,
            "max_task_bytes": args.max_task_bytes,
            "max_source_bytes": args.max_source_bytes,
            "verbose": args.verbose,
            "b": {
                "url": EXAMPLEAPI_URL if args.exampleapi else args.url,
                "model": args.model if args.model is not None else EXAMPLEAPI_MODEL,
                **(
                    {"key_source": "exampleapi"}
                    if args.exampleapi
                    else {"key_env": args.key_env or "SHADOWGAUGE_B_KEY"}
                ),
                "max_tokens": args.max_output_tokens,
                "timeout": args.timeout,
            },
        }
        if args.pilot:
            cfg.update(
                pilot=args.pilot,
                strategy=args.strategy,
                budget=args.session_limit,
                wait=args.wait,
            )
        if args.exampleapi and not local and not args.dry_run and not api_key(cfg["b"]):
            raise ValueError(
                "ExampleAPI credential unavailable. Check ~/.config/exampleapi/key. No files changed."
            )
        if args.worker_model is not None:
            cfg["worker_model"] = args.worker_model
        if args.context_first:
            cfg["context_first"] = True
        if args.cursor_cli:
            cfg["cursor_cli"] = True
        if args.price:
            cfg["b"]["price"] = args.price
        if args.baseline_url or args.baseline_model or args.baseline_price:
            if not args.baseline_url or not args.baseline_model:
                raise ValueError("Provide both --baseline-url and --baseline-model.")
            cfg["a"] = {
                "url": args.baseline_url,
                "model": args.baseline_model,
                "key_env": args.baseline_key_env,
                "max_tokens": args.max_output_tokens,
                "timeout": args.timeout,
            }
            if args.baseline_price:
                cfg["a"]["price"] = args.baseline_price
        hook = args.client in ("codex", "vscode") if args.nudge is None else args.nudge
        if args.replace and (folder / "settings.json").exists():
            from shadowgauge.control import migrate

            paths = migrate(folder, entry, cfg, hook, args.dry_run)
        else:
            paths = install(folder, entry, cfg, hook, args.dry_run)
        if args.pilot:
            print("Preview only" if args.dry_run else "Installed. Start a new Copilot Agent chat.")
            print("Pilot", args.pilot, args.strategy)
            if local:
                print("No candidate requests.")
            else:
                print(
                    "Hybrid sends task and selected full text files to",
                    cfg["b"]["url"],
                    "Scope",
                    cfg["allow"],
                    "Daily limit",
                    cfg["limit"] or "unlimited",
                    "Session limit",
                    cfg["budget"],
                )
            print(*paths, sep="\n")
            return
        if args.all_tasks:
            print(
                "All tasks: questions and small edits included. Eligible text across the workspace may be shared."
            )
        print(
            "Daily context request limit (UTC):"
            if args.context_first
            else "Daily pair limit (UTC):",
            args.limit or "unlimited",
        )
        if args.dry_run:
            print("Preview only")
        elif args.context_first:
            print("Installed a VS Code sessionStart hook only. Open a new local Copilot session.")
        elif args.client == "cursor" and not args.cursor_cli:
            first = "sg_compare" if "a" in cfg else "sg_prepare"
            print(
                "Cursor project files written. Open this folder in Cursor and check "
                "Settings > Tools & MCP > shadowgauge. Enable this project's server if needed. "
                f"Start a new Agent chat once {first} is listed."
            )
        else:
            print(
                "Installed locally. Review project trust and MCP tools, then reopen the workspace."
            )
        for arm in ("a", "b"):
            if arm in cfg:
                print(
                    "Approved files and task sent to",
                    cfg[arm]["url"],
                    "automatically on new Copilot sessions. Key source:"
                    if args.context_first
                    else "when delegated. Key source:",
                    cfg[arm].get("key_env", "~/.config/exampleapi/key"),
                )
        if args.cursor_cli:
            print(
                "Cursor CLI project permissions include ShadowGauge tool calls. Server approval is separate."
            )
        print(*paths, sep="\n")
    elif args.action == "uninstall":
        print("Restored", *uninstall(folder, workspace), sep="\n")
    elif args.action != "report" or (
        (folder / "settings.json").exists() and load(folder).get("pilot")
    ):
        from shadowgauge.control import manage

        manage(folder, workspace, args)
    else:
        from shadowgauge.report import generate

        if not (folder / "metrics.sqlite").exists():
            raise ValueError("No data for this workspace.")
        print(generate(Store(folder), args.days))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, sqlite3.Error) as err:
        sys.exit(str(err))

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
    for name in ("serve", "nudge", "session-start"):
        cmd = actions.add_parser(name, help="Internal MCP or prompt-hook entry point")
        cmd.add_argument("folder", type=Path)
    demo = actions.add_parser("demo", help="Offline fixtures, no API key")
    demo.add_argument(
        "--codex",
        action="store_true",
        help="Exercise the installed Codex CLI via a loopback model fixture",
    )
    for name in ("install", "uninstall", "report"):
        cmd = actions.add_parser(name)
        cmd.add_argument("client", choices=CLIENTS)
        cmd.add_argument("workspace", type=Path)
        if name == "install":
            scope = cmd.add_mutually_exclusive_group(required=True)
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
            provider = cmd.add_mutually_exclusive_group(required=True)
            provider.add_argument("--url", help="Full HTTPS Chat Completions URL")
            provider.add_argument(
                "--exampleapi",
                action="store_true",
                help="Use ExampleAPI and its local ~/.config/exampleapi/key credential.",
            )
            cmd.add_argument(
                "--model", help="Request model, defaults to exampleapi/code for --exampleapi"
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
                "--max-output-tokens", type=int, default=0, help="0 uses the provider default"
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
    return p


def main():
    args = parser().parse_args()
    if args.action == "serve":
        serve(Engine(load(args.folder), args.folder))
        return
    if args.action in ("nudge", "session-start"):
        try:
            handler = nudge if args.action == "nudge" else session_start
            result = handler(args.folder, json.load(sys.stdin.buffer))
        except (OSError, sqlite3.Error, TypeError, ValueError, AttributeError):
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
        if args.exampleapi and not args.dry_run and not api_key(cfg["b"]):
            raise ValueError(
                "ExampleAPI credential unavailable. Check ~/.config/exampleapi/key. No files changed."
            )
        if args.worker_model is not None:
            cfg["worker_model"] = args.worker_model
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
        paths = install(folder, entry, cfg, hook, args.dry_run)
        if args.all_tasks:
            print(
                "All tasks: questions and small edits included. Eligible text across the workspace may be shared."
            )
        print("Daily pair limit (UTC):", args.limit or "unlimited")
        if args.dry_run:
            print("Preview only")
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
                    "when delegated. Key source:",
                    cfg[arm].get("key_env", "~/.config/exampleapi/key"),
                )
        if args.cursor_cli:
            print(
                "Cursor CLI project permissions include ShadowGauge tool calls. Server approval is separate."
            )
        print(*paths, sep="\n")
    elif args.action == "uninstall":
        print("Restored", *uninstall(folder, workspace), sep="\n")
    else:
        from shadowgauge.report import generate

        if not (folder / "metrics.sqlite").exists():
            raise ValueError("No data for this workspace.")
        print(generate(Store(folder), args.days))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, FileNotFoundError, PermissionError) as err:
        sys.exit(str(err))

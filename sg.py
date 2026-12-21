"""ShadowGauge CLI. Run python sg.py --help."""

import argparse
import json
import sqlite3
import sys
from pathlib import Path

from shadowgauge.integrations import (
    CLIENTS,
    install,
    load,
    nudge,
    profile,
    session_start,
    uninstall,
)


def _output_budget(value):
    return "auto" if value == "auto" else int(value)


def parser():
    p = argparse.ArgumentParser(prog="shadowgauge")
    p.add_argument("--data", type=Path, default=Path(sys.argv[0]).resolve().parent / ".shadowgauge")
    actions = p.add_subparsers(dest="action", required=True)
    verify = actions.add_parser("verify-report", help="Recompute saved pilot.json metrics offline")
    verify.add_argument("report", type=Path)
    outcomes = actions.add_parser("outcomes", help="Observe complete development deliverables")
    outcomes.add_argument("client", choices=["vscode", "codex", "claude"])
    outcomes.add_argument("workspace", type=Path)
    outcomes.add_argument("--session", required=True)
    outcomes.add_argument("--checkout", type=Path)
    outcomes.add_argument("--scope", type=Path, help="Directory relative to the checkout")
    outcomes.add_argument("--watch", action="store_true")
    outcomes.add_argument("--since", help="Include previous requests from this ISO timestamp")
    outcomes.add_argument(
        "--send", action="store_true", help="Run background comparisons for new requests"
    )
    decisions = actions.add_parser(
        "decisions", help="Inspect or replay a scoped Copilot Agent Host trace"
    )
    decisions.add_argument("client", choices=["vscode"])
    decisions.add_argument("workspace", type=Path)
    inputs = decisions.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--trace", type=Path)
    inputs.add_argument(
        "--task-context",
        action="store_true",
        help="Compare action classes from shared tasks and progress markers, separately from full trace replay.",
    )
    decisions.add_argument(
        "--since", help="ISO timestamp with UTC offset. Start with tasks after this time."
    )
    decisions.add_argument(
        "--session", help="Existing Copilot session UUID. Otherwise watch new chats."
    )
    decisions.add_argument(
        "--send",
        action="store_true",
        help="Send scoped visible prefixes to the configured candidate",
    )
    decisions.add_argument(
        "--judge", action="store_true", help="Request randomized offline reviews"
    )
    decisions.add_argument(
        "--watch", action="store_true", help="Follow new calls until interrupted"
    )
    score = actions.add_parser(
        "score-pairs", help="Recompute aggregate evidence from a local shadow.csv"
    )
    score.add_argument("report", type=Path)
    pool = actions.add_parser("pool", help="Combine cumulative contributions offline")
    pool.add_argument("files", type=Path, nargs="+")
    compare = actions.add_parser(
        "context-report", help="Compare two isolated Copilot event logs locally"
    )
    compare.add_argument("native", type=Path, help="Native events.jsonl")
    compare.add_argument("hybrid", type=Path, help="Hybrid events.jsonl")
    for name in (
        "serve",
        "nudge",
        "session-start",
        "pilot-prompt",
        "pilot-tool",
        "pilot-request",
        "pair-prompt",
        "pair-tool",
    ):
        cmd = actions.add_parser(name, help="Internal MCP or prompt-hook entry point")
        cmd.add_argument("folder", type=Path)
    observer = actions.add_parser("outcome-run", help="Internal session outcome observer")
    observer.add_argument("folder", type=Path)
    observer.add_argument("session")
    observer.add_argument("launch", type=float)
    observer.add_argument("prompt")
    unit = actions.add_parser("unit-run", help="Internal scoped parent evaluation")
    unit.add_argument("folder", type=Path)
    unit.add_argument("unit")
    pair = actions.add_parser("pair-run", help="Internal CLI candidate or review")
    pair.add_argument("folder", type=Path)
    pair.add_argument("pair")
    pair.add_argument("--review", action="store_true")
    replay = actions.add_parser(
        "replay", help="Rerun one retained M1 unit against the configured API"
    )
    replay.add_argument("client", choices=["vscode", "codex", "claude"])
    replay.add_argument("workspace", type=Path)
    replay.add_argument("unit", help="Full observed unit id from status")
    worker = actions.add_parser("shadow-run", help="Internal isolated Copilot evaluation")
    worker.add_argument("folder", type=Path)
    worker.add_argument("session")
    worker.add_argument("fingerprint")
    worker.add_argument("launch", type=float)
    worker.add_argument("--enrolled", action="store_true")
    linked = actions.add_parser(
        "install-worktree",
        help="Install an existing M1 setup in one explicitly selected linked Git worktree.",
    )
    linked.add_argument("client", choices=CLIENTS)
    linked.add_argument("source", type=Path)
    linked.add_argument("workspace", type=Path)
    linked.add_argument("--dry-run", action="store_true")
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
        "contribute",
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
                "--paired",
                action="store_true",
                help="Continuous native vs API pairing, including follow-up requests.",
            )
            cmd.add_argument(
                "--outcomes",
                action="store_true",
                help="Observe new parent sessions and compare full deliverables in the background.",
            )
            cmd.add_argument(
                "--unified",
                action="store_true",
                help="Compare proposals without waiting for late candidates in VS Code, Codex or Claude Code.",
            )
            cmd.add_argument(
                "--include-worktrees",
                action="store_true",
                help="Unified: include explicitly targeted files in registered Git worktrees of this project.",
            )
            cmd.add_argument(
                "--shadow",
                action="store_true",
                help="Also evaluate ordinary Copilot delegations asynchronously. Sends the delegated prompt, scoped sources and both outputs to the configured API for blind judging.",
            )
            cmd.add_argument(
                "--pilot",
                choices=["observe", "native", "compare", "hybrid"],
                help="VS Code development sessions. Observe/native never send a candidate request.",
            )
            cmd.add_argument(
                "--strategy",
                choices=["inline", "execute", "research", "adaptive"],
                default="inline",
                help="adaptive: parallel work and milestone review; inline: automatic patch or advice; execute: also offer follow-up tools; research: retrieval only",
            )
            cmd.add_argument(
                "--hybrid-percent",
                type=int,
                choices=(50, 75),
                help="For --pilot compare: 50 (1 of 2) or 75 (3 of 4) in randomized blocks.",
            )
            cmd.add_argument(
                "--defer-validation",
                action="store_true",
                help="Adaptive: check the last validation exit at the next edit instead of hooking every shell command.",
            )
            cmd.add_argument(
                "--session-limit",
                type=int,
                help="Adaptive: 0 for unlimited (default), or a positive total per Hybrid session. Other strategies default to 4.",
            )
            cmd.add_argument(
                "--wait",
                type=int,
                default=12,
                help="Pilot work budget per trigger including indexing, in seconds",
            )
            cmd.add_argument(
                "--replace",
                action="store_true",
                help="Switch a managed profile to --paired or VS Code --pilot and keep one-step restore",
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
                help="Allow project-wide selection of eligible text, including hidden and Git-ignored files. This does not guarantee a pair.",
            )
            cmd.add_argument(
                "--context-first",
                action="store_true",
                help="VS Code M2. Automatically send the initial prompt and selected tracked text matching --allow on new sessions. Replaces M1 pairing.",
            )
            provider = cmd.add_mutually_exclusive_group()
            provider.add_argument("--url", help="Full HTTPS Chat Completions URL")
            provider.add_argument(
                "--local-profile",
                metavar="NAME",
                help="Use the HTTPS endpoint and credential in ~/.config/NAME instead of --url.",
            )
            cmd.add_argument(
                "--model",
                help="Model or routing ID for the Chat Completions endpoint.",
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
                "--judge-model",
                help="Unified: optional background reviewer model. Uses the candidate endpoint unless --judge-url is set.",
            )
            cmd.add_argument(
                "--judge-url", help="Unified: separate Chat Completions endpoint for blind review."
            )
            cmd.add_argument(
                "--judge-key-env",
                help="Reviewer credential variable for --judge-url (default SHADOWGAUGE_JUDGE_KEY)",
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
                help="Starts per UTC day. Default unlimited for --paired, otherwise 12. 0 disables the cap.",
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
                type=_output_budget,
                default=0,
                help="Request a positive output budget, 0 for the service default or auto for the HTTPS /v1 model catalog.",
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
                help="Host hooks. Required for --paired, enabled by default on Codex and VS Code.",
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
    # The host starts a process on each matching tool. Skip constructing
    # unrelated command parsers for the installer's fixed invocation.
    if (
        len(sys.argv) == 3
        and sys.argv[1] in ("pair-tool", "pair-prompt", "session-start")
        and not sys.argv[2].startswith("-")
    ):
        args = argparse.Namespace(action=sys.argv[1], folder=Path(sys.argv[2]))
    else:
        args = parser().parse_args()
    if args.action == "score-pairs":
        from shadowgauge.score import score_export

        print(json.dumps(score_export(args.report), indent=2, sort_keys=True))
        return
    if args.action == "pool":
        from shadowgauge.contribution import pool

        print(json.dumps(pool(args.files), indent=2, sort_keys=True))
        return
    if args.action == "verify-report":
        from shadowgauge.pilot_report import verify_report

        try:
            changed = verify_report(json.loads(args.report.read_text(encoding="utf-8")))
        except (ValueError, TypeError, AttributeError, OverflowError, KeyError) as err:
            raise ValueError("Cannot read session records from this pilot report.") from err
        if changed:
            raise ValueError("Report differs in " + ", ".join(changed))
        print("Report matches the saved session rows.")
        return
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
    if args.action == "pilot-request":
        from shadowgauge.pilot_request import run

        return run(args.folder)
    if args.action == "pair-run":
        from shadowgauge.cli_pairs import run

        return run(args.folder, args.pair, args.review)
    if args.action == "outcome-run":
        from shadowgauge.outcome_watch import automatic

        return automatic(args.folder, args.session, args.launch, args.prompt)
    if args.action == "unit-run":
        from shadowgauge.handoff import run_unit

        run_unit(args.folder, args.unit)
        return
    if args.action == "shadow-run":
        from shadowgauge.shadow import run

        return run(args.folder, args.session, args.fingerprint, args.launch, enrolled=args.enrolled)
    if args.action == "serve":
        from shadowgauge.core import Engine
        from shadowgauge.protocol import serve

        cfg = load(args.folder)
        if cfg.get("pilot"):
            from shadowgauge.pilot import Worker

            serve(Worker(args.folder))
        else:
            serve(Engine(cfg, args.folder))
        return
    if args.action in (
        "nudge",
        "session-start",
        "pilot-prompt",
        "pilot-tool",
        "pair-prompt",
        "pair-tool",
    ):
        try:
            event = json.load(sys.stdin.buffer)
            if args.action == "pilot-tool":
                from shadowgauge.adaptive import after_tool

                print(json.dumps(after_tool(args.folder, event)))
                return
            result = (
                nudge(args.folder, event)
                if args.action == "nudge"
                else session_start(
                    args.folder,
                    event,
                    args.action in ("pilot-prompt", "pair-prompt"),
                    tool=args.action == "pair-tool",
                )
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
    if args.action == "outcomes":
        from shadowgauge.outcome_watch import run

        try:
            return run(args, folder, workspace)
        except KeyboardInterrupt:
            return
    if args.action == "decisions":
        from shadowgauge.decisions import run as run_decisions

        try:
            return run_decisions(args, folder, workspace)
        except KeyboardInterrupt:
            return
    if args.action == "contribute":
        from shadowgauge.contribution import contribute

        print(contribute(folder, load(folder)))
        return
    if args.action == "replay":
        from shadowgauge.handoff import run_unit

        print(json.dumps(run_unit(folder, args.unit, replay=True)))
        return
    if args.action == "install-worktree":
        from shadowgauge.integrations import install_worktree

        return install_worktree(
            args.data, entry, args.client, args.source.resolve(strict=True), workspace, args.dry_run
        )
    if args.action == "install":
        from shadowgauge.provider import api_key, check_service, local_endpoint

        if args.unified:
            args.paired = args.shadow = True
        if args.include_worktrees and not args.unified:
            raise ValueError("--include-worktrees requires --unified.")
        if args.limit is None:
            args.limit = 0 if args.paired else 12
        local = args.pilot in ("observe", "native")
        if local and not (args.url or args.local_profile):
            args.url = "https://example.invalid/v1/chat/completions"
            args.model = "local"
        if local and not (args.allow or args.all_tasks):
            args.allow = ["*"]
        if not (args.allow or args.all_tasks) or not (args.local_profile or args.url):
            raise ValueError(
                "Choose --allow or --all-tasks and provide --url or --local-profile with --model."
            )
        if args.replace and not (args.paired or (args.pilot and args.client == "vscode")):
            raise ValueError("Migration requires --paired or VS Code --pilot.")
        if args.local_profile and args.key_env is not None:
            raise ValueError(
                "Use --key-env with --url. A local profile supplies its own credential."
            )
        if not args.model:
            raise ValueError("Specify the candidate model or route with --model.")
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
                "url": local_endpoint(args.local_profile) if args.local_profile else args.url,
                "model": args.model,
                **(
                    {"key_source": args.local_profile}
                    if args.local_profile
                    else {"key_env": args.key_env or "SHADOWGAUGE_B_KEY"}
                ),
                "max_tokens": args.max_output_tokens,
                "timeout": args.timeout,
            },
        }
        if args.outcomes:
            if (
                not args.unified
                or not args.all_tasks
                or args.client not in ("vscode", "codex", "claude")
            ):
                raise ValueError(
                    "--outcomes needs --unified --all-tasks on VS Code, Codex CLI or Claude Code."
                )
            cfg["outcomes"] = True
            print(
                "Background comparisons of new parent requests can send task text, file names, "
                "approved sources, final answers and proposals. They incur additional calls."
            )
        if args.include_worktrees:
            cfg["include_worktrees"] = True
            print(
                "Registered Git worktrees share the project's file scope for explicitly targeted tasks."
            )
        if args.judge_model or args.judge_url or args.judge_key_env:
            if (
                not args.unified
                or not args.judge_model
                or (args.judge_key_env and not args.judge_url)
            ):
                raise ValueError(
                    "Use --unified and --judge-model. --judge-key-env requires --judge-url."
                )
            cfg["judge"] = (
                {
                    "url": args.judge_url,
                    "model": args.judge_model,
                    "key_env": args.judge_key_env or "SHADOWGAUGE_JUDGE_KEY",
                    "timeout": args.timeout,
                }
                if args.judge_url
                else dict(cfg["b"], model=args.judge_model)
            )
            check_service(cfg["judge"])
            print(
                "Preview: blind review would send the approved task, source and both proposals to"
                if args.dry_run
                else "Blind review sends the approved task, source and both proposals to",
                cfg["judge"]["url"],
                "using",
                args.judge_model,
            )
        if args.hybrid_percent is not None and args.pilot != "compare":
            raise ValueError("--hybrid-percent requires --pilot compare.")
        if args.shadow:
            supported = args.client == "vscode" or (
                args.unified and args.client in ("codex", "claude")
            )
            if not args.paired or not supported or args.pilot or args.baseline_url:
                raise ValueError(
                    "Use --unified with VS Code, Codex or Claude Code and a native baseline. Standalone --shadow requires --paired vscode."
                )
            cfg["shadow"] = True
            if args.unified:
                cfg["unified"] = True
                print(
                    "M1 can send eligible tasks, approved source and proposals to the configured service. Local replay snapshots expire after 24 hours."
                )
            else:
                print(
                    "Background evaluation enabled. Sends ordinary delegated prompts, selected sources and anonymized proposals for independent review. No automatic adoption."
                )
        if args.paired:
            if args.session_limit is not None or args.strategy != "inline":
                raise ValueError("--session-limit and --strategy are Pilot settings.")
            cfg["paired"] = True
        if args.defer_validation:
            if args.strategy != "adaptive" or args.pilot not in ("compare", "hybrid"):
                raise ValueError("--defer-validation requires adaptive compare or hybrid.")
            cfg["defer_validation"] = True
        if args.pilot == "compare":
            cfg["hybrid_percent"] = args.hybrid_percent or 50
        if args.pilot:
            cfg.update(
                pilot=args.pilot,
                strategy=args.strategy,
                budget=args.session_limit
                if args.session_limit is not None
                else (0 if args.strategy == "adaptive" else 4),
                wait=args.wait,
            )
        if args.local_profile and not local and not args.dry_run and not api_key(cfg["b"]):
            raise ValueError(
                "Local credential unavailable. Check the selected profile. No files changed."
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
                "max_tokens": 0 if args.max_output_tokens == "auto" else args.max_output_tokens,
                "timeout": args.timeout,
            }
            if args.baseline_price:
                cfg["a"]["price"] = args.baseline_price
        hook = (
            (args.paired or args.client in ("codex", "vscode"))
            if args.nudge is None
            else args.nudge
        )
        if args.replace and (folder / "settings.json").exists():
            from shadowgauge.control import migrate

            for arm in ("a", "b"):
                if arm in cfg:
                    check_service(cfg[arm])
            paths = migrate(folder, entry, cfg, hook, args.dry_run)
        else:
            paths = install(folder, entry, cfg, hook, args.dry_run)
        if args.shadow and not args.dry_run:
            from shadowgauge.shadow_agent import warmup

            print("Isolated Python checks:", warmup())
        if args.pilot:
            print(
                "Preview only. Nothing was installed or sent."
                if args.dry_run
                else "Installed. Start a new Copilot Agent chat."
            )
            print("Pilot", args.pilot, args.strategy)
            if args.pilot == "compare":
                print("Planned Hybrid share", cfg["hybrid_percent"], "percent")
            if args.strategy == "adaptive" and not local:
                print(
                    "Adaptive may also send the current user request and eligible tracked text at follow-up milestones."
                )
            if local:
                print("No candidate requests.")
            else:
                print(
                    "Hybrid would send task and selected full text files to"
                    if args.dry_run
                    else "Hybrid sends task and selected full text files to",
                    cfg["b"]["url"],
                    "Scope",
                    cfg["allow"],
                    "Daily limit",
                    cfg["limit"] or "unlimited",
                    "Session limit",
                    cfg["budget"] or "unlimited",
                )
            print(*paths, sep="\n")
            return
        if args.paired:
            print(
                "Continuous pairing. Start a fresh agent session. No session cap. Scope",
                cfg["allow"],
            )
        if args.all_tasks:
            print(
                "Continuous pairing can share selected hidden and Git-ignored project text."
                if cfg.get("paired")
                else "All tasks include answers and eligible project text."
            )
        print(
            "Daily context request limit (UTC):"
            if args.context_first
            else "Daily pair limit (UTC):",
            args.limit or "unlimited",
        )
        if args.dry_run:
            print("Preview only. Nothing was installed or sent.")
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
                "Installed locally. Review hooks and artifact tools, reload the window, then start a new Copilot chat."
                if cfg.get("unified") and args.client == "vscode"
                else "Installed locally. Review project trust and MCP tools, then reopen the workspace."
            )
        for arm in ("a", "b"):
            if arm in cfg:
                print(
                    "After installation, approved files and task would be sent to"
                    if args.dry_run
                    else "Approved files and task sent to",
                    cfg[arm]["url"],
                    "automatically on new Copilot sessions. Key source:"
                    if args.context_first
                    else "for eligible tasks and reviews. Key source:"
                    if args.unified
                    else "when delegated. Key source:",
                    cfg[arm].get("key_env") or f"~/.config/{cfg[arm]['key_source']}/key",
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
        from shadowgauge.core import Store
        from shadowgauge.report import generate

        if not (folder / "metrics.sqlite").exists():
            raise ValueError("No data for this workspace.")
        cfg = load(folder) if (folder / "settings.json").exists() else {}
        print(
            generate(
                Store(folder),
                args.days,
                since=cfg.get("since", 0) if cfg.get("paired") else 0,
                paired_root=cfg["root"] if cfg.get("paired") else None,
                unified=cfg.get("unified", False),
                client=cfg.get("client"),
            )
        )


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, sqlite3.Error) as err:
        sys.exit(str(err))

"""Auditable offline demonstrations. Only a scripted loopback server ever receives data."""

import contextlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .core import Engine, Store
from .integrations import install, nudge, profile, uninstall

BASE = "def clamp(n):\n    return n\n"
LOW = "def clamp(n):\n    return max(0, n)\n"
HIGH = "def clamp(n):\n    return min(100, n)\n"
BOTH = "def clamp(n):\n    return min(100, max(0, n))\n"
ALSO = "def clamp(n):\n    return max(0, min(100, n))\n"
TASK = "Fix clamp in scale.py. Preserve numbers inside the inclusive 0..100 range and clip both extremes."
KEY = "SG_LOOPBACK_DEMO"
DUMMY = "fixture-no-real-credentials"
BRIEF = {"path": "scale.py", "task": TASK, "kind": "fix"}


def call(name, **args):
    return {
        "type": "function_call",
        "call_id": "call_" + name,
        "name": name,
        "namespace": "mcp__shadowgauge" if name.startswith("sg_") else "collaboration",
        "arguments": json.dumps(args),
    }


def answer(text):
    return {
        "type": "message",
        "id": "msg_" + secrets.token_hex(4),
        "role": "assistant",
        "content": [{"type": "output_text", "text": text}],
    }


def search():
    return {
        "type": "tool_search_call",
        "status": "completed",
        "call_id": "find_sg",
        "execution": "client",
        "arguments": {"query": "shadowgauge"},
    }


def output(history, name):
    ev = next(
        item
        for item in reversed(history)
        if item.get("call_id") == "call_" + name and item["type"] == "function_call_output"
    )
    result = ev["output"]
    if isinstance(result, str):
        result = json.loads(result)
    if isinstance(result, dict) and "content" in result and isinstance(result["content"], list):
        result = result["content"]
    if isinstance(result, list):
        return json.loads(result[-1]["text"])
    return result


class Script:
    """Scripted Responses API decisions test transport, not model quality."""

    def __init__(self):
        self.steps = {"parent": 0, "worker": 0}
        self.trace = []
        self.errors = []
        self.rid = None

    def next(self, data):
        hist = data["input"]
        worker = "native proposal worker" in str(data)
        actor = "worker" if worker else "parent"
        n = self.steps[actor]
        self.steps[actor] += 1
        if not worker and n == 0:
            assert "proactively decompose" in str(data), "Project instructions not loaded"
            return search()
        if not worker and n == 1:
            return call("sg_prepare", **BRIEF)
        if not worker and n == 2:
            self.ticket = output(hist, "sg_prepare")["ticket"]
            return call(
                "spawn_agent",
                task_name="clip",
                agent_type="shadowgauge",
                fork_turns="none",
                message=self.ticket,
            )
        if n == 0:
            return search()
        if worker:
            if n == 1:
                assert self.ticket in str(data)
                return call("sg_begin", ticket=self.ticket)
            if n == 2:
                result = output(hist, "sg_begin")
                assert result["brief"]["content"] == BASE
                return call("sg_submit", pair=result["pair"], content=LOW, context="shared_only")
            if n == 3:
                return answer(output(hist, "sg_submit")["pair"])
        else:
            n -= 2
            if n == 1:
                return call("wait_agent", timeout_ms=10000)
            if n == 2:
                message = next(m for m in reversed(hist) if m["type"] == "agent_message")
                self.rid = re.search(r"[0-9a-f]{24}", message["content"][0]["text"])[0]
                return search()
            if n == 3:
                return call("sg_review", pair=self.rid)
            if n == 4:
                proposals = output(hist, "sg_review")["candidates"]
                label = next(k for k, v in proposals.items() if v and v["content"] == BOTH)
                return call(
                    "sg_choose",
                    pair=self.rid,
                    decision=label,
                    reason="Clips both bounds.",
                    alignment="matched",
                )
            if n == 5:
                assert output(hist, "sg_choose")["content"] == BOTH
                return {
                    "type": "custom_tool_call",
                    "call_id": "apply_selected",
                    "name": "apply_patch",
                    "input": "*** Begin Patch\n*** Update File: scale.py\n@@\n-    return n\n+    return min(100, max(0, n))\n*** End Patch",
                }
            if n == 6:
                return call("sg_confirm", pair=self.rid)
            if n == 7:
                assert output(hist, "sg_confirm")["verified"]
                return answer("SHADOWGAUGE_VERIFIED")
        raise ValueError("Unexpected continuation")


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        script = self.server.script
        if self.path.endswith("/chat/completions"):
            if self.headers.get("Authorization") != "Bearer " + DUMMY:
                self.send_error(401)
                return
            script.requests.append(body)
            which = body["model"]
            script.trace.append("local:" + which)
            time.sleep(0.04)
            if which == "unavailable":
                self.send_error(429)
                return
            if which == "delay":
                time.sleep(1.4)
            text = {"native-api": LOW, "low": LOW, "high": HIGH, "ok": BOTH, "alt": ALSO}.get(
                which, BOTH
            )
            response = getattr(script, "responses", {}).get(which, {"content": text})
            data = {
                "choices": [{"message": {"content": json.dumps(response)}}],
                "model": "demo-" + which,
                "usage": {"prompt_tokens": 96, "completion_tokens": len(text.split())},
            }
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            with contextlib.suppress(OSError):
                self.wfile.write(json.dumps(data).encode())
            return
        if self.path != "/v1/responses" or self.headers.get("Authorization"):
            self.send_error(404)
            return
        try:
            item = script.next(body)
        except (LookupError, ValueError, TypeError, AssertionError, StopIteration) as exc:
            script.errors.append((type(exc).__name__, str(exc), str(body["input"][-1])[:750]))
            item = answer("FIXTURE_FAILED")
        script.trace.append(item.get("name", item["type"]))
        rid = "resp_" + secrets.token_hex(6)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        events = [
            {"type": "response.created", "response": {"id": rid, "status": "in_progress"}},
            {"type": "response.output_item.done", "item": item},
            {
                "type": "response.completed",
                "response": {
                    "id": rid,
                    "status": "completed",
                    "usage": {"input_tokens": 10, "output_tokens": 6, "total_tokens": 16},
                },
            },
        ]
        for ev in events:
            self.wfile.write(f"event: {ev['type']}\ndata: {json.dumps(ev)}\n\n".encode())


@contextlib.contextmanager
def fixture():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
    server.script = Script()
    server.script.requests = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    old = os.environ.get(KEY)
    os.environ[KEY] = DUMMY
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        if old is None:
            del os.environ[KEY]
        else:
            os.environ[KEY] = old


def config(root, server, name="ok"):
    return {
        "client": "codex",
        "root": str(root),
        "limit": 20,
        "allow": ["scale.py"],
        "fixture": True,
        "b": {
            "url": f"http://127.0.0.1:{server.server_port}/v1/chat/completions",
            "model": name,
            "key_env": KEY,
            "timeout": 8,
        },
    }


def codex_demo(entry, project, folder, server):
    exe = shutil.which("codex")
    if not exe:
        raise ValueError("Codex CLI is required for --codex.")
    home = project.parent / "isolated-home"
    home.mkdir()
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    file = project / "scale.py"
    file.write_text(BASE, encoding="utf8")
    cfg = config(project, server)
    (home / "config.toml").write_text(
        f"""model="gpt-5.4"
model_provider="fixture"
approval_policy="never"
web_search="disabled"
[features]
multi_agent_v2=true
[model_providers.fixture]
name="Fixture"
base_url="http://127.0.0.1:{server.server_port}/v1"
wire_api="responses"
request_max_retries=0
stream_max_retries=0
[analytics]
enabled=false
[windows]
prefer_mxc=true
sandbox="unelevated"
[projects.{json.dumps(str(project))}]
trust_level="trusted"
""",
        encoding="utf-8",
    )
    # This test doesn't reuse the user's CODEX_HOME, secrets or provider settings.
    carry = {
        "PATH",
        "SYSTEMROOT",
        "COMSPEC",
        "WINDIR",
        "PATHEXT",
        "TEMP",
        "TMP",
        "LOCALAPPDATA",
        "APPDATA",
        "USERPROFILE",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "HOMEPATH",
        "HOMEDRIVE",
        "USERNAME",
        "USERDOMAIN",
        "NUMBER_OF_PROCESSORS",
        "PROCESSOR_ARCHITECTURE",
        "HOME",
        "LANG",
        "TMPDIR",
    }
    env = {k: v for k, v in os.environ.items() if k.upper() in carry}
    env.update(
        {
            KEY: DUMMY,
            "CODEX_HOME": str(home),
            "NO_PROXY": "127.0.0.1,localhost",
            "DO_NOT_TRACK": "1",
        }
    )
    install(folder, entry, cfg)
    try:
        # Explicit consent is scoped to the temporary synthetic workspace's loopback tools.
        with (project / ".codex/config.toml").open("a", encoding="utf-8") as f:
            f.write('default_tools_approval_mode = "approve"\n')
        result = subprocess.run(
            [exe, "exec", "--json", "--ephemeral", "--sandbox", "workspace-write", TASK],
            stdin=subprocess.DEVNULL,
            cwd=project,
            env=env,
            capture_output=True,
            timeout=70,
            check=False,
        )
        script = server.script
        print(" -> ".join(script.trace))
        if (
            result.returncode
            or b"SHADOWGAUGE_VERIFIED" not in result.stdout
            or file.read_text() != BOTH
        ):
            raise RuntimeError((script.errors, result.stdout[-1500:], result.stderr[-900:]))
        assert Store(folder).metrics()[0][0]["stage"] == "verified"
    finally:
        conf = project / ".codex/config.toml"
        conf.write_bytes(conf.read_bytes().split(b"default_tools_approval_mode")[0])
        uninstall(folder, project)
        # Codex unpacks its Windows sandbox helper into this disposable home.
        if home.resolve() == project.parent.resolve() / "isolated-home" and not home.is_symlink():
            for _ in range(3):
                shutil.rmtree(home, ignore_errors=True)
                if not home.exists():
                    break
                time.sleep(0.4)
            if home.exists():
                print("Some isolated CLI cache files remain in", home)
    # Only the exact, fixed local fixture above can reach this check.
    verify(file)


def verify(file):
    if file.read_text(encoding="utf-8") != BOTH:
        raise ValueError("Unexpected demo source")
    subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            BOTH + "assert [clamp(i) for i in (-4,0,5,100,105)] == [0,0,5,100,100]",
        ],
        check=True,
    )
    print("PASS verified source and 5 boundary checks")


def offline(project, folder, server):
    file = project / "scale.py"
    for prompt in [
        "Explain this function",
        "Fix a typo",
        "Discuss only the interface design",
        "Implement a feature using the existing API",
    ]:
        nudge(folder, {"hook_event_name": "UserPromptSubmit", "prompt": prompt})
    for index, (model, native, decision) in enumerate(
        [
            ("ok", LOW, "correct"),
            ("low", BOTH, "correct"),
            ("alt", BOTH, "tie"),
            ("high", LOW, "combined"),
            ("unavailable", BOTH, "correct"),
            ("ok", HIGH, "correct"),
        ]
    ):
        file.write_text(BASE, encoding="utf-8")
        e = Engine(config(project, server, model), folder)
        prompt = nudge(folder, {"hook_event_name": "UserPromptSubmit", "prompt": TASK})
        tag = prompt["hookSpecificOutput"]["additionalContext"].split()[2].rstrip(".")
        rid = e.begin(e.prepare(**BRIEF, opportunity=tag)["ticket"])["pair"]
        time.sleep(0.02)
        e.submit(rid, native, "shared_only")
        parent = Engine(e.cfg, folder)
        opts = parent.review(rid)["candidates"]
        if decision == "correct":
            decision = next(k for k, v in opts.items() if v and v["content"] == BOTH)
        chosen = parent.choose(
            rid,
            decision,
            "Fixture criteria",
            alignment="matched",
            take="X" if decision == "tie" else "",
        )
        if "content" in chosen:
            file.write_text(chosen["content"], encoding="utf-8")
            assert parent.confirm(rid)["verified"]
        print(f"Pair {index + 1}: {decision}")
    verify(file)
    # Exercise the comparable, two-API mode as a distinct report cohort.
    cfg = config(project, server)
    cfg["a"] = dict(cfg["b"], model="native-api", price=[2.0, 5.0])
    cfg["b"]["price"] = [1.0, 3.0]
    engine = Engine(cfg, folder)
    file.write_text(BASE, encoding="utf-8")
    rid = engine.compare(**BRIEF)["pair"]
    choices = engine.review(rid)["candidates"]
    label = next(k for k in choices if choices[k]["content"] == BOTH)
    file.write_text(
        engine.choose(rid, label, "Fixture oracle", alignment="matched")["content"],
        encoding="utf-8",
    )
    assert engine.confirm(rid)["verified"]
    print("PASS paired Chat Completions requests with synthetic prices")


def run(data, entry, codex):
    root = data / ("codex-" if codex else "demo-")
    root = root.with_name(root.name + secrets.token_hex(4))
    project = root / "workspace"
    project.mkdir(parents=True)
    folder = profile(root, project, "codex")
    print("Synthetic loopback fixture. No external models. Scope:", project)
    with fixture() as server:
        if codex:
            codex_demo(entry, project, folder, server)
        else:
            offline(project, folder, server)
    from .report import generate

    print("Report:", generate(Store(folder)))

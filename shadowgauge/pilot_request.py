"""Isolate a single adaptive call so its meter can outlive the hook."""

import json
import os
import sqlite3
import subprocess
import sys
import time
from contextlib import closing, suppress
from pathlib import Path

from .core import collect, digest, start_request
from .integrations import load
from .pilot_store import policy


def bridge(folder, cfg, ref, deadline):
    """Use private pipes. Neither source nor credentials belong in the command line."""
    entry = Path(cfg["entry"])
    cmd = [
        sys.executable,
        "-I" if entry.suffix == ".pyz" else "-E",
        str(entry),
        "pilot-request",
        str(folder),
    ]

    def request(_service, brief):
        packet = [ref, cfg["backup"], policy(cfg), deadline, brief]
        try:
            process = subprocess.run(
                cmd,
                input=json.dumps(packet).encode(),
                check=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                start_new_session=os.name != "nt",
            )
        except OSError:
            # The pipe can fail after the child claimed the request. Keep the
            # dispatch flag in the ledger, which also covers a failed spawn.
            return {"status": "internal_error"}
        if process.returncode or not process.stdout:
            return {"status": "internal_error"}
        return json.loads(process.stdout)

    return request


def _open(folder):
    # Removing a profile while a request is in flight must never recreate its ledger.
    uri = (folder / "pilot.sqlite").resolve().as_uri() + "?mode=rw"
    return sqlite3.connect(uri, uri=True, timeout=0.4)


def _call(folder, ref, backup, version, deadline, brief):
    cfg = load(folder)
    if cfg["backup"] != backup or policy(cfg) != version or (folder / "paused").exists():
        return {"status": "paused", "dispatched": False}
    with closing(_open(folder)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if time.monotonic() >= deadline:
            return {"status": "deadline", "dispatched": False}
        claimed = db.execute(
            """UPDATE calls SET data=json_patch(data,'{"claim":null,"dispatched":true}')
            WHERE id=? AND json_extract(data,'$.status')='started'
            AND json_extract(data,'$.claim')=? AND session IN
            (SELECT session FROM sessions WHERE arm='hybrid' AND capability IS NOT NULL)""",
            (ref, digest(brief)),
        ).rowcount
    if not claimed:
        return {"status": "deadline", "dispatched": False}
    service = cfg["b"]
    start = time.monotonic()
    reply = collect(start_request(service, brief), start, service["timeout"])
    # Keep provider completion distinct from the parent's delivery and edit decisions.
    meter = {"request_status": reply["status"], "request_ms": reply.get("ms")}
    for key in ("input", "output", "estimated_usd", "model"):
        if key in reply:
            meter[key] = reply[key]
    if reply["status"] != "ok":
        for key in (
            "request_id",
            "request_time",
            "failure",
            "connection_reason",
            "format_reason",
            "json_error",
        ):
            if key in reply:
                meter[key] = reply[key]
    with suppress(sqlite3.Error), closing(_open(folder)) as db, db:
        db.execute(
            """UPDATE calls SET data=json_patch(data,?) WHERE id=?
            AND json_extract(data,'$.status') IN ('started','deadline')""",
            (json.dumps(meter), ref),
        )
    return reply if time.monotonic() < deadline else None


def run(folder):
    reply = _call(folder, *json.load(sys.stdin.buffer))
    if reply is not None:
        with suppress(BrokenPipeError):
            sys.stdout.buffer.write(json.dumps(reply).encode())
            sys.stdout.buffer.flush()

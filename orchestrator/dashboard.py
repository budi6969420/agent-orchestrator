#!/usr/bin/env python3
"""Local page that shows every running agent and the usage left on each account, and lets the user act on them.

It reads files that Claude Code and delegate.py already write, and makes no model calls itself.
From the page the user can open a new Claude Code chat, open a project folder, stop a delegated run and edit the rules in taste.md.
Each of these is a POST that needs the page's own origin and the random token of this server. A GET never changes anything.
It listens on 127.0.0.1 only. Other devices can watch through share.py if the user switches that on, but never act.
It stops by itself about 30 minutes after the last window is closed.
"""
import hmac
import json
import os
import re
import secrets
import shutil
import signal
import statistics
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import cost
import delegate as d
import learn
import memory
import share

HERE = Path(__file__).resolve().parent
PORT = int(os.environ.get("ORCH_PORT") or 4777)
APP = "agent-orchestrator-dashboard"
CLAUDE = d.env_path("CLAUDE_CONFIG_DIR", "~/.claude")
USAGE_SECONDS = 60  # each check starts a program per account
USAGE_LOW_MEMORY_SECONDS = 120
USAGE_FRESH_SECONDS = 30  # for a page that was just opened or is looked at again
CHECK_SECONDS = 3
IDLE_EXIT_SECONDS = 1800
DONE_SECONDS = 180  # how long a finished run or subagent stays under its chat
TAIL_BYTES = 4 * 1024 * 1024  # screenshots in a transcript take a lot of room
SUBAGENT_QUIET_SECONDS = 1800
HISTORY = 15
HOUR = 3600
PAUSE_SECONDS = 180  # a longer silence in a transcript means Claude was not working
FIRST_READ_BYTES = 32 * 1024 * 1024
MAX_BODY_BYTES = 64 * 1024
MAX_TASK_CHARS = 8000
MAX_REPORT_CHARS = 40_000
MAX_PROJECTS = 30
TOKEN = secrets.token_urlsafe(32)
PHONE = d.LOG_DIR / "phone.json"  # which calls the user wants, see phone.py
CALLING = d.LOG_DIR / "calling.json"  # the call that is running or was the last one
CALL_KINDS = ("memory", "question", "finished")
CALL_PAUSE_SECONDS = 120
MIN_BATTERY = 30  # percent, below that the PC may go to sleep although a television shows the page
KEEP_USAGE_SECONDS = 600  # how long the last numbers of an account stay while checks bring none
COUNT_SECONDS = 5  # how often new work is added to what everything cost
READING_SECONDS = 150  # a usage check this long before or after a run still counts as fresh
LOOK_AGAIN_SECONDS = 300  # how often the biggest programs are looked up while memory is low


# ---------------------------------------------------------------- reading


def load(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def tail(path, limit=TAIL_BYTES):
    """Return the JSON objects in the last part of a JSONL file."""
    try:
        with open(path, "rb") as f:
            size = f.seek(0, 2)
            f.seek(max(0, size - limit))
            lines = f.read().split(b"\n")[1 if size > limit else 0:]
    except OSError:
        return []
    events = []
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def process_start(pid):
    """Return when a Windows process was created, as a FILETIME number, or None if it is not running."""
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32")
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        code, times = wintypes.DWORD(), [wintypes.FILETIME() for _ in range(4)]
        kernel.GetExitCodeProcess(handle, ctypes.byref(code))
        if code.value != 259 or not kernel.GetProcessTimes(handle, *map(ctypes.byref, times)):
            return None
        return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
    finally:
        kernel.CloseHandle(handle)


def alive(pid, started=None):
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":  # os.kill(pid, 0) would send Ctrl+C there
        created = process_start(pid)
        return created is not None and (not str(started or "").isdigit() or created == int(started))
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


# ---------------------------------------------------------------- what an agent is doing


def one_line(text, limit=1000):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 3] + "..."


def file_name(path):
    return re.split(r"[\\/]", str(path or "").rstrip("\\/"))[-1]


def without_cd(command):
    """Drop a leading `cd PATH &&` or `cd PATH;`, the folder is shown already."""
    return re.sub(r'''^\s*cd\s+(?:/d\s+)?(?:"[^"]*"|'[^']*'|[^"';&]+?)\s*(?:&&|;)\s*''', "", command, flags=re.I)


def command_text(command):
    """Drop the shell wrapper Codex puts around each command."""
    match = re.match(r'^"?[^"]*(?:powershell|pwsh|bash|zsh|sh)(?:\.exe)?"?\s+(?:-NoProfile\s+)?-l?c(?:ommand)?\s+(.*)$', command, re.I | re.S)
    return without_cd((match[1] if match else command).replace("'\"'\"'", "'").strip().strip("'\""))


def tool_step(name, args):
    path = next((args[k] for k in ("file_path", "Path", "path", "notebook_path", "AbsolutePath") if args.get(k)), None)
    command = args.get("command") or args.get("CommandLine")
    if name.split("__")[-1] in ("manage_task", "command_status"):  # agy checking on a command it started
        return "Waiting for a command"
    if name == "SubagentHandback":
        return "Handing in its report"
    if args.get("description"):
        return one_line(args["description"])
    if command:
        return "Running " + one_line(without_cd(str(command)))
    label = name.split("__")[-1].replace("_", " ")
    if path:
        verb = next((v for k, v in (("read", "Reading"), ("edit", "Editing"), ("write", "Writing")) if k in label.lower()), label)
        return f"{verb} {file_name(path)}"
    detail = next((args[k] for k in ("pattern", "query", "url", "skill") if args.get(k)), "")
    return one_line(f"{label[:1].upper()}{label[1:]} {detail}")


def steps_of(events):
    """Return (last steps, model) from a Claude transcript, a Codex stream or an agy stream."""
    steps, model = [], None
    for event in events:
        try:
            found, model = read_event(event, model)
            steps += found
        except (AttributeError, TypeError):
            continue  # a format we do not know must not take the page down
    return [s for i, s in enumerate(steps) if i == 0 or s != steps[i - 1]][-8:], model


def read_event(event, model):
    found, steps = None, []
    message = event.get("message")
    if event.get("type") == "assistant" and isinstance(message, dict):
        if not str(message.get("model") or "<").startswith("<"):
            model = message["model"]
        for part in message.get("content") or []:
            if isinstance(part, dict) and part.get("type") == "tool_use":
                steps.append(tool_step(str(part.get("name")), part.get("input") or {}))
    elif event.get("event") == "init":
        model = (event.get("init") or {}).get("model") or model
    elif event.get("event") == "step_update":
        update = event.get("step_update") or {}
        if update.get("step_type") == "tool":
            found = tool_step(str(update.get("tool_name")), (update.get("tool_info") or {}).get("parameters") or {})
        elif update.get("text_delta"):
            found = "Writing the answer"
    elif event.get("type") in ("item.started", "item.completed"):
        item = event.get("item") or {}
        if item.get("type") == "command_execution":
            found = "Running " + one_line(command_text(item.get("command", "")))
        elif item.get("type") == "file_change":
            found = "Editing " + ", ".join(file_name(c.get("path")) for c in item.get("changes") or [])
        elif item.get("type") == "agent_message":
            found = one_line(item.get("text"))
        elif item.get("type") == "web_search":
            found = one_line(f"Searching the web {item.get('query', '')}")
    return steps + [found] if found else steps, model


_cache = {}


def activity(path):
    """steps_of() for a file, parsed again only when the file changed."""
    try:
        info = os.stat(path)
    except OSError:
        return [], None
    key = (info.st_mtime_ns, info.st_size)
    if _cache.get(str(path), (None,))[0] != key:
        _cache[str(path)] = (key, steps_of(tail(path)))
    return _cache[str(path)][1]


# ---------------------------------------------------------------- agents


def agent(kind, engine, model, title, cwd, state, since, steps, ident, parent=None):
    return {
        "id": ident, "kind": kind, "engine": engine, "model": model, "title": one_line(title), "cwd": cwd,
        "state": state, "since": since, "steps": steps, "parent": parent,
    }


_starts = {}


def subagent_start(log):
    """When a subagent got its prompt. Background ones begin with older entries copied from the parent chat."""
    if log not in _starts:
        first = None
        with open(log, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    event = json.loads(line)
                    at = datetime.fromisoformat(event["timestamp"].replace("Z", "+00:00")).timestamp()
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue
                if event.get("type") == "user":
                    _starts[log] = at
                    break
                first = first or at
            else:
                return first  # the prompt may still be on its way, so look again next time
    return _starts[log]


def subagents(folder, session, cwd):
    """Return the subagents of a chat that are working or ended within the last hour, at any depth."""
    found = []
    for path in folder.glob("agent-*.meta.json"):
        log = path.with_name(path.name.replace(".meta.json", ".jsonl"))
        try:
            changed = log.stat().st_mtime
            if time.time() - changed > HOUR:
                continue
            meta, since = load(path), subagent_start(log)
            # shortcut: an interrupted subagent never gets "finished", so a long silence counts as stopped.
            if not meta or since is None or not meta.get("finished") and time.time() - changed > SUBAGENT_QUIET_SECONDS:
                continue
            steps, model = activity(log)
            title = meta.get("description") or meta.get("agentType") or "Subagent"
            entry = agent("subagent", "claude", model or meta.get("model"), title, cwd, "working", since, steps, log.stem, session)
            if meta.get("finished"):
                end = max(timestamps(log) or [changed])
                entry.update(state="done", end=end, duration=max(0, end - since))
        except OSError:
            continue
        found.append(entry)
    return found


def subagent_report(log):
    """The report a subagent handed in, or the last thing it wrote."""
    for event in reversed(tail(log)):
        message = event.get("message")
        content = message.get("content") if event.get("type") == "assistant" and isinstance(message, dict) else None
        for part in reversed(content if isinstance(content, list) else []):
            if not isinstance(part, dict):
                continue
            handed = part.get("input") if part.get("name") == "SubagentHandback" else None
            text = handed.get("message") if isinstance(handed, dict) else part.get("text")
            if isinstance(text, str) and text.strip():
                return text.strip()
    return ""


def claude_agents():
    found = []
    for path in (CLAUDE / "sessions").glob("*.json"):
        s = load(path)
        if not s or not s.get("sessionId") or not alive(s.get("pid"), s.get("procStart")):
            continue
        ident, cwd = str(s["sessionId"]), str(s.get("cwd") or "")
        if not d.valid_session(ident) or file_name(cwd).startswith(d.CALL_PREFIX):  # the caller is shown under its chat
            continue
        log = next((CLAUDE / "projects").glob(f"*/{ident}.jsonl"), None)
        if not log and s.get("entrypoint") == "sdk-cli":
            continue  # our own usage check
        steps, model = activity(log) if log else ([], None)
        working = s.get("status") == "busy"
        since = (s.get("statusUpdatedAt") or s.get("startedAt") or 0) / 1000
        found.append(agent(
            "session", "claude", model, s.get("name") or "New chat", cwd, "working" if working else "waiting",
            since, steps, ident,
        ))
        if log:
            found += [a for a in subagents(log.with_suffix("") / "subagents", ident, cwd)
                      if a["state"] == "working" or time.time() - a["end"] <= DONE_SECONDS]
    return found


def usual_time(past, engine, task_type):
    """The median length of successful runs of this kind, or None with fewer than 3 of them."""
    times = [r["duration_s"] for r in past if (r["engine"], r["task_type"], r["status"]) == (engine, task_type, "success")]
    return statistics.median(times) if len(times) >= 3 else None


def run_file(name):
    """A file that a run wrote, or None unless it lies in the folder for them. The log could name any path."""
    try:
        path, runs = Path(name).resolve(), (d.LOG_DIR / "runs").resolve()
        return path if runs in path.parents and path.is_file() else None
    except (TypeError, ValueError, OSError, RuntimeError):
        return None


def naming(run):
    """What share.py needs to know before it may show the title. Older entries do not say, so they count as the prompt."""
    return {"task_type": run.get("task_type"), "titled": run.get("titled") is True,
            "own_copy": bool(run.get("copy_id") or run.get("own_copy"))}


FOREVER = 1e12


def session_of(stream):
    """The conversation of a run that is still going, which its engine names at the start."""
    try:
        with open(run_file(stream) or "", encoding="utf-8", errors="replace") as f:
            return d.read_result(0, f.read(64 * 1024), "", None)[3]
    except OSError:
        return None


def delegated_agents(past):
    found = []
    for path in (d.LOG_DIR / "active").glob("*.json"):
        run = load(path)
        # A killed run leaves its file behind, and its process number may be reused later.
        if not run or time.time() > run.get("deadline", 0) or not alive(run.get("pid")):
            continue
        steps, model = activity(run_file(run["stream"]) or "")
        found.append(agent(
            "delegate", run["engine"], run.get("model") or model, run["title"], run["cwd"], "working", run["started"],
            steps, run["id"], run.get("parent"),
        ))
        found[-1].update(usual=usual_time(past, run["engine"], run.get("task_type")), unchanged=path.with_suffix(".unchanged").exists(), **naming(run),
                         task=run.get("task"), work=(session_of(run["stream"]), run["started"] - 1, FOREVER))
    phoning = load(CALLING)
    if phoning and on_the_phone(phoning):
        found.append(agent("call", "claude", None, "Calling you", str(phoning.get("cwd") or ""), "working", phoning["started"],
                           ["On the phone with you"], phoning["id"], phoning.get("parent")))
    return found


# ---------------------------------------------------------------- phone calls


def call_settings():
    """Return {kind: wanted}, or None if the file cannot be read. All are on until the user changes one."""
    try:
        saved = json.loads(PHONE.read_text(encoding="utf-8"))
        return {kind: saved[kind] for kind in CALL_KINDS} if all(isinstance(saved[kind], bool) for kind in CALL_KINDS) else None
    except FileNotFoundError:
        return dict.fromkeys(CALL_KINDS, True)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def on_the_phone(call):
    return not call.get("ended") and time.time() < call.get("deadline", 0) and alive(call.get("pid"))


def call_expired(path):
    """Whether a new call may take over the marker: no call is running and none began a moment ago."""
    try:
        if time.time() - path.stat().st_mtime < 5:  # it may be half written
            return False
    except OSError:
        return False
    call = load(path)
    return not call or not on_the_phone(call) and time.time() - call.get("started", 0) > CALL_PAUSE_SECONDS


# ---------------------------------------------------------------- memory


class Memory:
    """Watches the memory in its own thread, because looking for the biggest programs takes seconds."""

    def __init__(self):
        self.watch, self.free, self.biggest, self.looked = memory.Watch(), 0, None, 0

    def check(self):
        short = memory.short_of(memory.free())
        self.watch.update(short is not None, time.monotonic())
        if not self.watch.low:
            self.biggest, self.looked = None, 0
        elif short is not None:
            self.free = short
        if self.watch.low and time.time() - self.looked > LOOK_AGAIN_SECONDS:
            self.looked = time.time()
            self.biggest = next(iter(memory.suggestions()), None)

    def line(self):
        big = self.biggest
        return f"Memory is low, {self.free:.1f} GB free." + (f" {big['name']} uses {big['gb']:g} GB." if big else "") if self.watch.low else ""

    def keep_checking(self):
        while True:
            try:
                self.check()
            except Exception:
                pass  # the next check tries again
            time.sleep(memory.CHECK_SECONDS)


spare = Memory()


# ---------------------------------------------------------------- awake for the television


def battery():
    """The charge in percent while the PC runs on battery, 0 if that is unknown, or None if it is plugged in or the source is unknown."""
    if os.name != "nt":
        return None
    import ctypes

    class Status(ctypes.Structure):
        _fields_ = [("plugged", ctypes.c_ubyte), ("flag", ctypes.c_ubyte), ("percent", ctypes.c_ubyte), ("saver", ctypes.c_ubyte),
                    ("left", ctypes.c_uint32), ("full", ctypes.c_uint32)]

    status = Status()
    known = ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status))
    if not known or status.plugged != 0:
        return None
    return status.percent if status.percent <= 100 else 0


def hold_awake(on):
    """Ask Windows not to go to sleep by itself, or take that back. It belongs to this thread and ends with it at the latest."""
    if os.name != "nt":
        return False
    import ctypes
    call = ctypes.windll.kernel32.SetThreadExecutionState
    call.argtypes, call.restype = [ctypes.c_uint32], ctypes.c_uint32
    return call(0x80000000 | on) != 0  # ES_CONTINUOUS, with ES_SYSTEM_REQUIRED while it is on


def keep_awake():
    left = battery()
    wanted = sharing.tv_watches() and (left is None or left > MIN_BATTERY)
    if wanted != sharing.awake and hold_awake(wanted):
        sharing.awake = wanted


# What the page says about a failed run. Any other status shows its own reason.
FAILURES = {
    "rate_limit": "ran out of usage", "timeout": "took longer than allowed", "auth": "not signed in",
    "empty_output": "ended without an answer", "stalled": "stopped responding", "denied": "was not allowed to run a command",
    "model_unavailable": "this account cannot use the model",
}


def work_of(row):
    """(conversation, start, end) of an ended run. The log only has whole seconds."""
    return row["session"], row["start"] - 1, row["end"] + 1


def ended_run(row):
    ok = row["status"] == "success"
    until = re.match(r"cooldown until (\S+): ", row["reason"] or "") if row["status"] == "rate_limit" else None
    return {
        **agent("delegate", row["engine"], row["model"], row["title"] or row["task_type"], row["cwd"] or "",
                "done" if ok else "failed", row["start"], [], row["id"], row["parent"]),
        "duration": row["duration_s"], "status": row["status"], "reason": None if ok else one_line(row["reason"]),
        "failure": FAILURES.get(row["status"]), "until": learn.parse_timestamp(until[1]) if until else None,
        **naming(row), "task": row["task"], "work": work_of(row),
    }


def finished(past, agents):
    """Delegated runs that ended a few minutes ago, kept under their chat while it is open."""
    chats = {a["id"] for a in agents if a["kind"] == "session"}
    return [ended_run(row) for row in past
            if row["parent"] in chats and row["duration_s"] >= 1 and time.time() - row["end"] <= DONE_SECONDS]


def history():
    rows = []
    for line in tail(d.LOG_DIR / "delegate.log.jsonl")[::-1]:
        row = {k: line.get(k) for k in ("time", "engine", "model", "title", "titled", "task_type", "cwd", "status", "reason", "duration_s", "parent", "session", "task")}
        row["own_copy"] = bool(line.get("copy_id"))
        try:
            row["end"] = datetime.fromisoformat(row["time"]).timestamp()
            row["start"] = row["end"] - row["duration_s"]
        except (TypeError, ValueError):
            continue
        # The same id the run had while it was going, so the page keeps its element.
        output = row["output"] = line.get("output_path")
        row["id"] = Path(output).stem if isinstance(output, str) and output else f"{row['start']}-{row['engine']}"
        rows.append(row)
    return rows


# ---------------------------------------------------------------- the last hour

_stamps = {}
_stamps_lock = threading.Lock()


def timestamps(path):
    """Return when each entry of a transcript was written. Reads only what was added since the last call."""
    with _stamps_lock:
        at, found = _stamps.get(path, (None, []))
        with open(path, "rb") as f:
            size = f.seek(0, 2)
            if at is None or at > size:
                at, found = max(0, size - FIRST_READ_BYTES), []
            f.seek(at)
            added = f.read()
        whole = added.rfind(b"\n") + 1  # the last line may still be half written
        for stamp in re.findall(rb'"timestamp":"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)', added[:whole]):
            found.append(datetime.fromisoformat(stamp.decode() + "+00:00").timestamp())
        found = [t for t in found if t > time.time() - HOUR]
        _stamps[path] = (at + whole, found)
        return sorted(found)


def spans(times):
    """Join moments that lie close together into (start, end) stretches of work."""
    joined = []
    for t in times:
        if joined and t - joined[-1][1] <= PAUSE_SECONDS:
            joined[-1][1] = t
        else:
            joined.append([t, t])
    return joined


def last_hour(agents, past):
    """Return one entry per stretch of work, with "end" set to None while it is still going on."""
    since, runs = time.time() - HOUR, []
    chats = {a["id"]: a for a in agents if a["kind"] == "session"}
    for log in (CLAUDE / "projects").glob("*/*.jsonl"):
        if d.CALL_PREFIX in log.parent.name:
            continue
        try:
            if log.stat().st_mtime < since:
                continue
            stretches = spans(timestamps(log))
        except OSError:
            continue
        chat = chats.get(log.stem)
        for i, (start, end) in enumerate(stretches):
            going = chat and chat["state"] == "working" and i == len(stretches) - 1
            runs.append({
                "id": f"{log.stem}-{start}", "engine": "claude", "title": chat["title"] if chat else "Closed chat",
                "cwd": chat["cwd"] if chat else "", "start": start, "end": None if going else end, "parent": None,
            })
        for a in subagents(log.with_suffix("") / "subagents", log.stem, chat["cwd"] if chat else ""):
            if a["state"] == "done":
                runs.append({"id": a["id"], "engine": "claude", "title": one_line(a["title"], 160), "cwd": a["cwd"],
                             "start": a["since"], "end": a["end"], "parent": a["parent"]})
    for a in agents:
        if a["kind"] != "session" and a["state"] == "working":
            runs.append({"id": a["id"], "engine": a["engine"], "title": a["title"], "cwd": a["cwd"], "start": a["since"],
                         "end": None, "parent": a["parent"], **(naming(a) if a["kind"] == "delegate" else {})})
    for row in past:
        if row["end"] > since and row["duration_s"] >= 1:
            title = row["title"] or row["task_type"]
            runs.append({"id": row["id"], "title": title, **naming(row),
                         **{k: row.get(k) for k in ("engine", "cwd", "start", "end", "parent")}})
    return runs


# ---------------------------------------------------------------- usage


class Usage:
    def __init__(self):
        self.lock, self.busy, self.accounts, self.at = threading.Lock(), False, {}, 0
        self.cfg, self.readings = {}, deque(maxlen=2000)  # (asked, answered, engine, percent left, label, reset time) of the 5-hour limits

    def get(self, oldest=USAGE_SECONDS):
        with self.lock:
            if not self.busy and time.time() - self.at > (USAGE_LOW_MEMORY_SECONDS if spare.watch.low else oldest):
                self.busy = True
                threading.Thread(target=self.refresh, daemon=True).start()
            # The page shows one time for all accounts, so it is the one of the oldest numbers.
            return {"accounts": list(self.accounts.values()), "at": min([self.at, *(a["at"] for a in self.accounts.values() if a.get("kept"))])}

    def show(self, key, name, rows):
        with self.lock:
            old = self.accounts.get(key)
            definite = any(isinstance(r, tuple) or r.startswith(("not installed", "not signed in")) for r in rows)
            if old and old["windows"] and not definite and time.time() - old["at"] <= KEEP_USAGE_SECONDS:
                old["kept"] = True
                return
            self.accounts[key] = {
                "name": name, "at": time.time(),
                "windows": [{"left": r[0], "label": r[1], "resets": r[2]} for r in rows if isinstance(r, tuple)],
                "note": " ".join(r for r in rows if isinstance(r, str)),
            }

    def check(self, cfg, key, name):
        asked, rows = time.time(), d.account_usage(cfg, key)
        self.show(key, name, rows)
        self.readings.extend((asked, time.time(), key, *row) for row in rows if isinstance(row, tuple) and row[1].endswith("5h"))

    def share(self, a, work):
        """How much of the 5-hour limit an ended run used, or None unless it was alone between two fresh checks of the same window."""
        if a["engine"] not in self.cfg.get("engines", {}):
            return None
        start, end = min(since for _, since, _ in work) + 1, max(until for _, _, until in work) - 1
        pool = d.pool_of(self.cfg, a["engine"], a["model"])
        rows = [r for r in list(self.readings) if r[2] == a["engine"] and (not pool or re.search(pool["quota_row_pattern"], r[4], re.I))]
        before = next((r for r in rows[::-1] if start - READING_SECONDS <= r[0] and r[1] <= start), None)
        after = next((r for r in rows if end <= r[0] and r[1] <= end + READING_SECONDS), None)
        if not before or not after or not before[5] or before[5] != after[5] or after[3] > before[3]:
            return None
        return before[3] - after[3] if costs.alone(a["engine"], pool["model"] if pool else "", before[0], after[1], work) else None

    def refresh(self):
        """Ask all accounts at once and show each as soon as it answers. Claude takes about 15 seconds."""
        try:
            cfg = d.load_config()
            names, self.cfg = d.account_names(cfg), cfg
            with self.lock:
                self.accounts = {key: a for key, a in self.accounts.items() if key in names}
            if not self.accounts:
                for key, name in names.items():
                    self.show(key, name, ["Checking"])
            with ThreadPoolExecutor(len(names)) as pool:
                list(pool.map(lambda key: self.check(cfg, key, names[key]), names))
        except Exception as e:  # a broken config must not leave the page loading forever
            self.show("error", "Usage", [str(e)])
        finally:
            with self.lock:
                self.at, self.busy = time.time(), False


usage = Usage()
idle_rounds = 0  # checks since the last request, so time the PC slept does not count


# ---------------------------------------------------------------- what it was worth

costs = cost.Costs()


def with_costs(agents, past):
    """Add what each agent's work cost. The attempts of one task are one amount, on the last of them."""
    tasks = [(a, a.pop("task", None), a.pop("work", None) or (a["id"], 0, FOREVER)) for a in agents]
    for a, task, work in tasks:
        work = [work] if work[0] or a.get("duration", 1) >= 1 else []
        if task:
            attempts = [r for r in past if r["task"] == task and r["id"] != a["id"]]
            if any(r["duration_s"] >= 1 and r["start"] > a["since"] for r in attempts) or any(t == task and b["since"] > a["since"] for b, t, _ in tasks):
                continue
            work += [work_of(r) for r in attempts if r["session"] or r["duration_s"] >= 1]
        found = a["cost"] = costs.of_task(work)
        if found and a["kind"] == "delegate" and a["state"] != "working" and len(found["lines"]) == 1:
            a["share"] = usage.share(a, work)
    return agents


def keep_counting():
    while True:
        try:
            cost.update()
        except Exception:
            pass  # the next round tries again
        time.sleep(COUNT_SECONDS if idle_rounds * CHECK_SECONDS < 60 else 60)


def page_version():
    try:
        return str((HERE / "dashboard.html").stat().st_mtime_ns)
    except OSError:
        return None


def state():
    past = history()
    agents = claude_agents() + delegated_agents(past)
    agents = [{**a, "title": one_line(a["title"], 160), "steps": [one_line(step, 160) for step in a["steps"]],
               "cost": a.get("cost") and {k: a["cost"][k] for k in ("usd", "about")}}
              for a in with_costs(agents + finished(past, agents), past)]
    return {
        "app": APP, "page": page_version(), "now": time.time(), "agents": agents,
        "history": [{k: v for k, v in row.items() if k not in ("output", "session", "task")} for row in past[:HISTORY]],
        "runs": last_hour(agents, past), "usage": usage.get(), "asking": len(sharing.still_waiting()),
        "memory": spare.line(),
        "worth": costs.worth(),
    }


# ---------------------------------------------------------------- details


def find_agent(ident):
    """Return (agent, its log row), also for a run that is no longer on the map. Either can be None."""
    past = history()
    row = next((r for r in past if r["id"] == ident), None)
    agents = claude_agents() + delegated_agents(past)
    found = next((a for a in agents if a["id"] == ident), None) or (ended_run(row) if row else None)
    if found:
        with_costs([found, *(a for a in agents if a is not found)], past)
    return found, row


def answer_of(path):
    """The answer in an output file of delegate.py, which also holds everything else the engine printed."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read(MAX_REPORT_CHARS + 1000)
    except OSError:
        return ""
    return text.partition("# answer\n")[2].partition("\n\n# stdout\n")[0].strip()


def details(ident):
    found, row = find_agent(ident)
    if not found:
        return None
    report = ""
    if found["kind"] == "subagent" and found["state"] == "done":
        log = next((CLAUDE / "projects").glob(f"*/{found['parent']}/subagents/{found['id']}.jsonl"), None)
        report = subagent_report(log) if log else ""
    elif found["state"] != "working" and row:
        output = run_file(row["output"])
        if output:
            report, found["steps"] = answer_of(output), activity(output)[0]
    return {**found, "report": report[:MAX_REPORT_CHARS], "cut": len(report) > MAX_REPORT_CHARS}


_folders = {}


def last_folder(log, changed):
    """The folder a chat worked in last, read again only when the chat went on."""
    if _folders.get(log, (None,))[0] != changed:
        cwd = next((e["cwd"] for limit in (64 * 1024, TAIL_BYTES) for e in reversed(tail(log, limit))
                    if isinstance(e.get("cwd"), str) and e["cwd"]), None)
        _folders[log] = (changed, cwd)
    return _folders[log][1]


def projects():
    """The folders of recent Claude Code chats that still exist, newest first."""
    newest = []
    for folder in (CLAUDE / "projects").glob("*"):
        if d.CALL_PREFIX in folder.name:
            continue
        try:
            logs = sorted(((log.stat().st_mtime, log) for log in folder.glob("*.jsonl")), reverse=True)
        except OSError:
            continue
        newest += next(([(changed, cwd)] for changed, log in logs for cwd in [last_folder(log, changed)] if cwd), [])
    found = {}
    for _, cwd in sorted(newest, reverse=True):
        if len(found) < MAX_PROJECTS and os.path.normcase(cwd) not in found and os.path.isabs(cwd) and os.path.isdir(cwd):
            found[os.path.normcase(cwd)] = {"name": file_name(cwd) or cwd, "path": cwd}
    return list(found.values())


def rules():
    _, sections = learn.read_taste()
    problems = [{k: str(row.get(k) or "") for k in ("date", "problem", "quote")} for row in tail(learn.PROBLEMS)[::-1]]
    return {
        "sections": [{"name": head, "rules": [learn.rule_text(line) for line in lines]} for head, lines in sections if lines],
        "problems": [p for p in problems if p["problem"]],
        "calls": call_settings() or dict.fromkeys(CALL_KINDS, False),  # a broken file means no calls
    }


# ---------------------------------------------------------------- actions


class Refused(Exception):
    """An action that cannot be done. The text tells the user what to do."""


def field(data, name, problem, limit=1000):
    value = data.get(name)
    if not isinstance(value, str) or not value.strip() or "\0" in value or len(value) > limit:
        raise Refused(problem)
    return value


def start_task(data):
    """Open a new terminal window with Claude Code. The text is one argument and never passes through a shell."""
    folder = field(data, "project", "Choose a project first.")
    text = field(data, "text", f"Write what should be done, in at most {MAX_TASK_CHARS:,} characters.", MAX_TASK_CHARS)
    project = next((p for p in projects() if p["path"] == folder), None)
    if not project:
        raise Refused("This project is not in the list any more. Close this panel, open it again and choose another one.")
    if os.name != "nt":
        raise Refused("Starting a task from here only works on Windows for now. Run claude in the project folder instead.")
    claude = shutil.which("claude")
    if not claude:
        raise Refused("Claude Code was not found. Install it, then type /dispo again.")
    if claude.lower().endswith((".cmd", ".bat")):  # cmd.exe would interpret the text
        raise Refused("Claude Code is installed as a script that cannot take the text safely. Install its Windows version from claude.com/code, then try again.")
    try:
        subprocess.Popen([claude, "--", text], cwd=folder, env=d.own_chat_env(), creationflags=subprocess.CREATE_NEW_CONSOLE)
    except OSError as e:
        raise Refused(f"Claude Code did not start: {e.strerror or 'unknown reason'}.")
    return {"project": project["name"]}


def open_folder(data):
    found, _ = find_agent(field(data, "id", "Choose an agent first."))
    if not found:
        raise Refused("This agent is not known any more.")
    folder = found["cwd"]
    if not os.path.isabs(folder) or not os.path.isdir(folder):  # opening a file would run it
        raise Refused("This folder does not exist any more.")
    try:
        if os.name == "nt":
            os.startfile(folder)
        else:
            d.detach(["open" if sys.platform == "darwin" else "xdg-open", folder])
    except OSError:
        raise Refused("The folder could not be opened.")
    return {}


def started_at(pid):
    """Return when a process was created in Unix time, or None."""
    if os.name == "nt":
        created = process_start(pid)
        return created and created / 1e7 - 11644473600
    shown = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True,
                           env={**os.environ, "LC_ALL": "C"}, creationflags=d.NO_WINDOW)
    try:
        return datetime.strptime(" ".join(shown.stdout.split()), "%a %b %d %H:%M:%S %Y").timestamp()
    except ValueError:
        return None


def stop_run(data):
    """End a delegated run with everything it started, and write the log row it can no longer write."""
    ident = field(data, "id", "Choose a run first.")
    live, run = next(((p, r) for p in (d.LOG_DIR / "active").glob("*.json") for r in [load(p)] if r and r.get("id") == ident), (None, None))
    if not run or not alive(run.get("pid")):
        raise Refused("This run has already ended.")
    pid, started = run["pid"], run["started"]
    # The run can begin long after its process, first come usage checks and other engines. But whatever got the
    # number of an ended process was created after the run began.
    created = started_at(pid)
    if created is None or created > started + 2:
        raise Refused("This run has already ended, another program has its process number now. Nothing was stopped.")
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, creationflags=d.NO_WINDOW)
    else:
        os.kill(pid, signal.SIGTERM)  # delegate.py then ends its engine, which has its own process group
    end = time.time() + 10
    while alive(pid) and (os.name == "nt" or live.exists()):
        if time.time() > end:
            raise Refused("The run did not stop. Try again, or end it in the chat that started it.")
        time.sleep(0.1)
    if not any(row["id"] == ident for row in history()):
        attempt = {"engine": run["engine"], "status": "stopped", "reason": "Stopped from Dispo",
                   "duration_s": round(max(time.time() - started, 0.1), 1)}
        model = run.get("model") or activity(run_file(run["stream"]) or "")[1]
        d.log_attempt(run.get("task_type"), run["cwd"], run["title"], model, attempt, run["stream"], run.get("parent"),
                      session_of(run["stream"]), titled=run.get("titled") is True, task=run.get("task"), copy_id=run.get("copy_id"))
    d.discard(live)  # the marker in running/ stays, as after any kill: the next run must not take half-finished edits for the user's
    return {}


_removed = {}


def change_rules(edit):
    """Run edit(sections, learned rules) and save both. learn.py keeps its own copy while it works, so wait for its lock."""
    if not learn.claim_lock():
        raise Refused("Your rules are being updated right now. Try again in a few minutes.")
    try:
        preamble, sections = learn.read_taste()
        memory = learn.load_state()
        result = edit(sections, memory["rules"])
        learn.save_state(memory)
        learn.write_atomic(d.TASTE, learn.render_taste(preamble, sections))
        return result
    finally:
        d.discard(learn.LOCK)


def remove_rule(data):
    section = field(data, "section", "Choose a rule first.")
    rule = field(data, "rule", "Choose a rule first.", MAX_BODY_BYTES)

    def edit(sections, learned):
        for at, (head, lines) in enumerate(sections):
            for i, line in enumerate(lines):
                if head == section and learn.rule_text(line) == rule:
                    del lines[i]
                    # learn.py only treats rules it remembers as rejected, so it has to know a handwritten one too.
                    by_hand = all(r["rule"] != rule for r in learned)
                    if by_hand:
                        learned.append({"rule": rule, "quote": "", "date": d.stamp()[:10]})
                    return section, at, i, line, by_hand
        raise Refused("This rule is not in the list any more. Close this panel and open it again.")

    result, ident = change_rules(edit), secrets.token_hex(8)
    _removed[ident] = result
    return {"undo": ident}


def restore_rule(data):
    ident = field(data, "undo", "Choose a rule first.")
    if ident not in _removed:
        raise Refused("This can no longer be undone. Add the rule again instead.")
    section, at, i, line, by_hand = _removed[ident]

    def edit(sections, learned):
        lines = next((lines for head, lines in sections if head == section), None)
        if lines is None:
            lines = []
            sections.insert(at, (section, lines))
        if line not in lines:
            lines.insert(i, line)
        if by_hand:
            learned[:] = [r for r in learned if r["rule"] != learn.rule_text(line)]

    change_rules(edit)
    del _removed[ident]
    return {}


def add_rule(data):
    rule = learn.clean_sentence(learn.rule_text(field(data, "rule", "Write the rule first.", MAX_BODY_BYTES)))
    if not rule or len(rule.splitlines()) != 1 or not re.search(r"\w", rule):
        raise Refused(f"Write the rule in one line of at most {learn.MAX_RULE_CHARS} characters, without < > or `.")

    def edit(sections, learned):
        if any(learn.norm(learn.rule_text(line)) == learn.norm(rule) for head, lines in sections if head == "Everywhere" for line in lines):
            raise Refused("This rule is already in the list.")
        learn.add_to_section(sections, "Everywhere", f"- {rule}", first=True)
        # A rule that learn.py does not remember counts as the user's own, so it never replaces it.
        learned[:] = [r for r in learned if learn.norm(r["rule"]) != learn.norm(rule)]

    change_rules(edit)
    return {"rule": rule}


def switch_calls(data):
    kind, on = field(data, "kind", "Choose a kind of call first."), data.get("on")
    if kind not in CALL_KINDS or not isinstance(on, bool):
        raise Refused("Choose a kind of call and on or off.")
    settings = {**(call_settings() or dict.fromkeys(CALL_KINDS, False)), kind: on}
    learn.write_atomic(PHONE, json.dumps(settings, indent=2) + "\n")
    return settings


def page(token=""):
    """The page. Without a token it is the view-only one."""
    return (HERE / "dashboard.html").read_bytes().replace(b"__TOKEN__", token.encode())


def somebody_watches(just_now=False):
    global idle_rounds
    idle_rounds = 0
    if just_now:
        usage.get(USAGE_FRESH_SECONDS)


sharing = share.Share(PORT + 1, page, (HERE / "dashboard.woff2").read_bytes, state, somebody_watches)


def switch_sharing(data):
    if not isinstance(data.get("on"), bool):
        raise Refused("Choose on or off.")
    sharing.switch(data["on"])
    return sharing.shown()


def share_here(data):
    sharing.share_here()
    return sharing.shown()


def new_link(data):
    sharing.new_link()
    return sharing.shown()


def allow_device(data):
    if not sharing.decide(field(data, "id", "Choose a device first."), True):
        raise Refused("This device is not waiting any more. Open the address on it again.")
    return sharing.shown()


def ignore_device(data):
    sharing.decide(field(data, "id", "Choose a device first."), False)
    return sharing.shown()


def remove_device(data):
    sharing.remove(field(data, "id", "Choose a device first."))
    return sharing.shown()


ACTIONS = {
    "/api/start": start_task, "/api/open": open_folder, "/api/stop": stop_run,
    "/api/rules/remove": remove_rule, "/api/rules/restore": restore_rule, "/api/rules/add": add_rule,
    "/api/calls": switch_calls,
    "/api/share/switch": switch_sharing, "/api/share/here": share_here, "/api/share/new-link": new_link,
    "/api/share/allow": allow_device, "/api/share/ignore": ignore_device, "/api/share/remove": remove_device,
}
_acting = threading.Lock()


# ---------------------------------------------------------------- server


class Handler(share.Page):
    def own_host(self):
        # Refuse other host names, so a website cannot reach this page through DNS rebinding.
        return self.headers.get("Host") in (f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}")

    def do_GET(self):
        if not self.own_host():
            return self.reply(403, "text/plain", b"forbidden")
        url = urlsplit(self.path)
        somebody_watches(url.path == "/" or self.path == share.FRESH)
        if url.path == "/":
            return self.reply(200, "text/html; charset=utf-8", page(TOKEN))
        if self.path == "/font.woff2":
            return self.reply(200, "font/woff2", (HERE / "dashboard.woff2").read_bytes())
        if self.path in share.ICONS:
            return self.icon()
        if self.path == "/dispo.webmanifest":
            return self.manifest()
        if self.path == "/api/ping":
            return self.answer(200, {"app": APP})
        if self.path in ("/api/state", share.FRESH):
            return self.answer(200, state())
        if self.path == "/api/projects":
            return self.answer(200, projects())
        if self.path == "/api/rules":
            return self.answer(200, rules())
        if self.path == "/api/share":
            return self.answer(200, sharing.shown())
        if url.path == "/api/agent":
            found = details(parse_qs(url.query).get("id", [""])[0])
            return self.answer(200, found) if found else self.answer(404, {"error": "This agent is not known any more."})
        self.reply(404, "text/plain", b"not found")

    def trusted(self, size, body):
        """Only the page this server sent out may act: a website has another origin and cannot read the token."""
        return (
            self.own_host() and self.headers.get("Origin") == f"http://{self.headers.get('Host')}"
            and self.headers.get("Content-Type", "").split(";")[0].strip().lower() == "application/json"
            and hmac.compare_digest(self.headers.get("X-Token", "").encode("utf-8", "replace"), TOKEN.encode())
            and 0 < size <= MAX_BODY_BYTES and len(body) == size
        )

    def do_POST(self):
        global idle_rounds
        length = self.headers.get("Content-Length", "")
        size = int(length) if re.fullmatch("[0-9]{1,12}", length) else 0
        body = self.rfile.read(min(size, 16 * MAX_BODY_BYTES))  # closing with unread data would cut off the reply
        if not self.trusted(size, body):
            return self.reply(403, "text/plain", b"forbidden")
        idle_rounds = 0
        action = ACTIONS.get(self.path)
        if not action:
            return self.reply(404, "text/plain", b"not found")
        try:
            data = json.loads(body)
        except ValueError:
            data = None
        try:
            if not isinstance(data, dict):
                raise Refused("The request was not understood.")
            with _acting:
                result = action(data)
        except Refused as e:
            return self.answer(400, {"error": str(e)})
        except Exception:
            return self.answer(500, {"error": "That did not work. Look at the map before you try again."})
        self.answer(200, result)


def watch():
    """Wait until nobody looked at the page for a while, or an update replaced the code.

    Returns True for an update, once the files stayed the same for one check, so a half finished install is not started.
    """
    global idle_rounds
    files = [Path(__file__), HERE / "cost.py", HERE / "delegate.py", HERE / "learn.py", HERE / "memory.py", HERE / "share.py"]

    def versions():
        try:
            return [f.stat().st_mtime_ns for f in files]
        except OSError:
            return None  # an install may be replacing the file right now

    before = seen = versions()
    while idle_rounds * CHECK_SECONDS < IDLE_EXIT_SECONDS:
        time.sleep(CHECK_SECONDS)
        idle_rounds += 1
        now = versions()
        if now is not None and now != before and now == seen:
            return True
        seen = now
    return False


def serve():
    server, replace = share.Server(("127.0.0.1", PORT), Handler), []

    def stop():
        replace.append(watch())
        server.shutdown()

    def keep_sharing():
        while True:
            try:
                sharing.refresh()
            except Exception:
                sharing.close()  # better no network page than one in the wrong network
            try:
                keep_awake()  # always from this thread
            except Exception:
                pass  # the next round tries again
            time.sleep(CHECK_SECONDS)

    threading.Thread(target=stop, daemon=True).start()
    threading.Thread(target=keep_sharing, daemon=True).start()
    threading.Thread(target=spare.keep_checking, daemon=True).start()
    threading.Thread(target=keep_counting, daemon=True).start()
    server.serve_forever()
    sharing.lock.acquire()  # for good, so that nothing opens it again
    sharing.close()
    server.server_close()  # free the port before the new server takes it
    if replace[0]:
        d.detach([sys.executable, str(HERE / "dashboard.py"), "--serve"])


def running():
    try:
        direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with direct.open(f"http://127.0.0.1:{PORT}/api/ping", timeout=2) as r:
            return json.loads(r.read()).get("app") == APP
    except (OSError, ValueError, AttributeError):
        return False


def open_window(url):
    """Open the page in its own window if a Chromium browser is installed, otherwise in a browser tab."""
    programs = [os.environ.get(v) for v in ("ProgramFiles", "ProgramFiles(x86)", "LocalAppData")]
    places = [Path(p, *rest) for rest in (("Google", "Chrome", "Application", "chrome.exe"), ("Microsoft", "Edge", "Application", "msedge.exe")) for p in programs if p]
    browser = next((str(p) for p in places if p.is_file()), None) or shutil.which("google-chrome") or shutil.which("chromium")
    if browser:
        d.detach([browser, f"--app={url}", "--window-size=1180,820"])
    else:
        webbrowser.open(url)


def main(argv):
    if argv == ["--serve"]:
        serve()
        return 0
    if argv not in ([], ["--no-window"]):
        print("usage: dashboard.py [--serve | --no-window]")
        return 4
    url = f"http://127.0.0.1:{PORT}/"
    if not running():
        d.detach([sys.executable, str(HERE / "dashboard.py"), "--serve"])
        end = time.time() + 10
        while not running():
            if time.time() > end:
                print(f"Dispo did not start. Port {PORT} may be in use, set ORCH_PORT to another one.")
                return 1
            time.sleep(0.2)
    if not argv:
        open_window(url)
    print(f"Dispo: {url}")
    return 0


if __name__ == "__main__":
    os.environ[d.NO_CWD_LOOKUP] = "1"
    sys.exit(main(sys.argv[1:]))

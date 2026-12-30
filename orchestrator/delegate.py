#!/usr/bin/env python3
"""Delegate one coding task to a logged-in agent CLI, falling back when one is out of quota.

Exit codes: 0 success, 2 use a Claude subagent, 3 every engine failed, 4 config or usage error.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

OK, DELEGATE, ALL_FAILED, USAGE = 0, 2, 3, 4
SUBAGENT = "claude_subagent"
TASK_TYPES = (
    "architecture_or_multifile",
    "fast_boilerplate_or_small_edit",
    "windows_or_test_and_debug",
    "code_review_second_opinion",
)
# Removed from every child process so the CLIs can only use their subscription login.
API_KEY_VARS = {
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "CODEX_API_KEY",
    "GEMINI_API_KEY", "GOOGLE_API_KEY", "ANTIGRAVITY_API_KEY",
}
# Every program we start gets this. Without a console of our own, Windows would open a window for each of them.
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
CALLER = "ORCH_CALLER"  # set for the Claude that phones the user, so that our hooks leave it alone
CALL_PREFIX = "orch-call-"  # its folder, which also tells its transcript from those of real chats
CMD_UNSAFE = r'[\r\n"%&|<>^]'  # what cmd.exe cuts off or interprets
NO_CWD_LOOKUP = "NoDefaultCurrentDirectoryInExePath"
MAX_SCAN_FILES = 20000
KEEP_RUNS_DAYS = 30
MAX_PREFERENCES_CHARS = 5000
MODEL_COOLDOWN_HOURS = 6
STALL_SECONDS = 480  # longer than a normal long test run
UNCHANGED_SECONDS, LOOK_AGAIN_SECONDS = 300, 60  # when to say that a write run changed no file yet, and how often to look again
SLOW_GIT_SECONDS = 20  # when the look at a running engine gives up
MAX_HANDOVER_CHARS = 3000  # for file names. agy gets its prompt on the command line, which has a limit
MAX_LISTED = 200
STALLED = "stalled"
ENDED = "ended"
DENIED = "stopped halfway, it was not allowed to use: "
# For a routes.json that is older than these settings.
MIN_REMAINING_BY_TASK = {"architecture_or_multifile": 25}
PROMPT_NOTES = {
    "agy": "Ignore your plugin skills, use only what the project and this prompt give you, including files it names, and do not download tools."
}
SKILL_TASK = "browser_or_apps"  # works through a skill, so it gets no such note
DEFAULT_PREFERENCES = ("~/.claude/orchestrator/taste.md",)
TASTE_PREAMBLE = (
    "# How you like things\n"
    "Learned from your own messages. Change or delete any line, a deleted rule does not come back."
)


class UsageError(Exception):
    pass


def env_path(name, default):
    return Path(os.environ.get(name) or default).expanduser()


ROUTES = env_path("ORCH_ROUTES", Path(__file__).resolve().with_name("routes.json"))
COOLDOWNS = env_path("ORCH_COOLDOWNS", "~/.cache/agent-cooldowns.json")
LOG_DIR = env_path("ORCH_LOG_DIR", "~/.cache/agent-orchestrator")
TASTE = env_path("ORCH_TASTE", Path(__file__).resolve().with_name("taste.md"))


def stamp(epoch=None):
    return datetime.fromtimestamp(time.time() if epoch is None else epoch).astimezone().isoformat(timespec="seconds")


# ---------------------------------------------------------------- config


def load_config():
    try:
        cfg = json.loads(ROUTES.read_text(encoding="utf-8-sig"))
    except OSError as e:
        raise UsageError(f"cannot read config {ROUTES}: {e.strerror}")
    except ValueError as e:
        raise UsageError(f"{ROUTES} is not valid JSON: {e}")
    problems = config_problems(cfg)
    if problems:
        raise UsageError(f"invalid config {ROUTES}: " + "; ".join(problems))
    return cfg


def config_problems(cfg):
    def strings(value):
        return isinstance(value, list) and bool(value) and all(isinstance(v, str) and v for v in value)

    if not isinstance(cfg, dict):
        return ["top level must be an object"]
    bad = []
    if cfg.get("version") != 1:
        bad.append("version must be 1")
    if "worktrees_dir" in cfg and (not isinstance(cfg["worktrees_dir"], str) or not cfg["worktrees_dir"].strip()):
        bad.append("worktrees_dir must be a non-empty path")

    def number(value):
        return not isinstance(value, bool) and isinstance(value, (int, float)) and value >= 0

    minimums = {key for key in cfg if key.endswith("_min_remaining_pct")}
    for key in sorted(minimums | ({"save_below_pct"} & cfg.keys()) | {"cooldown_minutes", "agy_min_remaining_pct", "timeout_seconds", "max_output_chars"}):
        if not number(cfg.get(key)):
            bad.append(f"{key} must be a non-negative number")
    for key in ("rate_limit_patterns", "auth_error_patterns"):
        if not strings(cfg.get(key)):
            bad.append(f"{key} must be a list of strings")
    if "model_error_patterns" in cfg and not strings(cfg["model_error_patterns"]):
        bad.append("model_error_patterns must be a list of strings")
    engines, routes = cfg.get("engines"), cfg.get("routes")
    if not isinstance(engines, dict) or not isinstance(routes, dict):
        return bad + ["engines and routes must be objects"]
    by_task = cfg.get("min_remaining_pct_by_task", {})
    if not isinstance(by_task, dict) or any(task not in routes or not number(value) for task, value in by_task.items()):
        bad.append("min_remaining_pct_by_task must map existing routes to non-negative numbers")
    for name, spec in engines.items():
        if not isinstance(spec, dict) or not strings(spec.get("write")) or not strings(spec.get("read_only")):
            bad.append(f"engine '{name}' needs 'write' and 'read_only' command lists")
            continue
        if spec["write"][0] != spec["read_only"][0]:
            bad.append(f"engine '{name}' must use the same binary for 'write' and 'read_only'")
        unknown = set(re.findall(r"\{(\w+)\}", " ".join(spec["write"] + spec["read_only"])))
        unknown -= {"prompt", "cwd", "outfile"}
        if unknown:
            bad.append(f"engine '{name}' has unknown placeholders: {', '.join(sorted(unknown))}")
        for key in ("quota_command", "login_check", "resume_args"):
            if key in spec and not strings(spec[key]):
                bad.append(f"engine '{name}' {key} must be a command list")
            elif key in spec:
                placeholders = set(re.findall(r"\{(\w+)\}", " ".join(spec[key])))
                if key == "resume_args":
                    unknown = placeholders - {"prompt", "cwd", "outfile", "session"}
                    if unknown:
                        bad.append(f"engine '{name}' has unknown resume_args placeholders: {', '.join(sorted(unknown))}")
                elif "session" in placeholders:
                    bad.append(f"engine '{name}' session placeholder is only allowed in resume_args")
        if spec.get("quota_protocol") not in (None, "codex_app_server"):
            bad.append(f"engine '{name}' has an unknown quota_protocol")
        stall = spec.get("stall_seconds", 1)
        if isinstance(stall, bool) or not isinstance(stall, (int, float)) or stall <= 0:
            bad.append(f"engine '{name}' stall_seconds must be a positive number")
        if not isinstance(spec.get("prompt_note", ""), str):
            bad.append(f"engine '{name}' prompt_note must be text")
        if not valid_pools(spec.get("pools", [])):
            bad.append(f"engine '{name}' pools must be a list of objects with a name, and valid patterns for model and quota_row_pattern")
        task_args = spec.get("task_args", {})
        if not isinstance(task_args, dict) or any(t not in routes or not strings(a) for t, a in task_args.items()):
            bad.append(f"engine '{name}' task_args must map existing routes to argument lists")
        elif any("{session}" in a for args in task_args.values() for a in args):
            bad.append(f"engine '{name}' session placeholder is only allowed in resume_args")
    for task in TASK_TYPES:
        if task not in routes:
            bad.append(f"missing route '{task}'")
    for task, ranks in routes.items():
        if not strings(ranks):
            bad.append(f"route '{task}' must be a list of engine names")
            continue
        unknown = [e for e in ranks if e != SUBAGENT and e not in engines]
        if unknown:
            bad.append(f"route '{task}' has unknown engines: {', '.join(unknown)}")
    read_only = cfg.get("read_only_task_types")
    if not isinstance(read_only, list) or any(t not in routes for t in read_only):
        bad.append("read_only_task_types must list existing routes")
    memory, phone = cfg.get("memory", {}), cfg.get("phone", {})
    if not isinstance(memory, dict) or any(not number(v) for v in memory.values()):
        bad.append("memory must map min_free_gb and min_commit_gb to numbers")
    if not isinstance(phone, dict) or any(not isinstance(v, str) or not v for v in phone.values()):
        bad.append("phone must map model and effort to names")
    if not valid_prices(cfg.get("prices")):
        bad.append("prices must have a checked date and map models to input, cached and output prices")
    monthly = cfg.get("monthly_price_usd", {})
    if not isinstance(monthly, dict) or any(k not in ("claude", *engines) or isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0 for k, v in monthly.items()):
        bad.append("monthly_price_usd must map claude or an engine to positive numbers")
    prefs = cfg.get("preferences_files", [])
    if not isinstance(prefs, list) or any(not isinstance(p, str) or not p for p in prefs):
        bad.append("preferences_files must be a list of paths")
    return bad


def valid_prices(prices):
    """Whether cost.py can calculate with this table. Without one it uses its own."""
    def numbers(price, *needed):
        return all(name in price for name in needed) and all(
            isinstance(n, (int, float)) and not isinstance(n, bool) and n >= 0 for name, n in price.items() if name != "long")

    try:
        return prices is None or bool(datetime.strptime(prices["checked"], "%Y-%m-%d")) and all(
            numbers(p, "input", "cached", "output") and ("long" not in p or numbers(p["long"], "over", "input", "cached", "output"))
            for p in prices["models"].values())
    except (TypeError, KeyError, ValueError, AttributeError):
        return False


def valid_pools(pools):
    try:
        for pool in pools:
            re.compile(pool["model"])
            re.compile(pool["quota_row_pattern"])
        return isinstance(pools, list) and all(re.fullmatch(r"[\w-]+", pool["name"]) for pool in pools)
    except (TypeError, KeyError, re.error):
        return False


def preference_paths(cfg):
    default = [str(TASTE)] if os.environ.get("ORCH_TASTE") else list(DEFAULT_PREFERENCES)
    raw = cfg["preferences_files"] if "preferences_files" in cfg else default
    return [TASTE if os.environ.get("ORCH_TASTE") and p == DEFAULT_PREFERENCES[0] else Path(p).expanduser() for p in raw]


def is_taste_file(path):
    return path.name == "taste.md" or (bool(os.environ.get("ORCH_TASTE")) and path == TASTE)


def parse_taste(text):
    """Return (preamble, [(heading, [non-empty lines]), ...]) from taste.md."""
    preamble, sections, current = [], [], None
    for raw in text.splitlines():
        if raw.startswith("## ") and raw[3:].strip():
            current = []
            sections.append((raw[3:].strip(), current))
        elif current is None:
            preamble.append(raw)
        elif raw.strip():
            current.append(raw)
    return "\n".join(preamble).strip(), sections


def load_preferences(cfg, project):
    chunks = []
    wanted = {"Everywhere", f"Only in {project}"} if project else {"Everywhere"}
    for path in preference_paths(cfg):
        try:
            text = path.read_text(encoding="utf-8-sig")
        except OSError:
            continue
        if is_taste_file(path):
            _, sections = parse_taste(text)
            parts = [f"## {head}\n" + "\n".join(lines) for head, lines in sections if head in wanted and lines]
            chunk = "\n\n".join(parts)
        else:
            chunk = text.strip()
        if chunk:
            chunks.append(chunk)
    text = "\n\n".join(chunks)
    return text if len(text) <= MAX_PREFERENCES_CHARS else text[:MAX_PREFERENCES_CHARS + 1].rpartition("\n")[0]


# ---------------------------------------------------------------- processes


def child_env():
    return {k: v for k, v in os.environ.items() if k.upper() not in API_KEY_VARS | {NO_CWD_LOOKUP.upper()}}


def own_chat_env():
    """The environment for a new Claude Code that must not count as part of the chat it is started from."""
    return {k: v for k, v in child_env().items()
            if not k.upper().startswith("CLAUDE_CODE_") and k.upper() not in ("CLAUDECODE", "CLAUDE_PID", "CLAUDE_EFFORT")}


def kill_tree(proc):
    """Killing only the direct child would leave the real CLI running behind its .cmd or node wrapper."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, creationflags=NO_WINDOW)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    proc.wait(10)


def wait_while_active(proc, out, timeout, stall, finished):
    """Wait for the exit code. Returns None after the timeout, STALLED once the output has been silent for too long,
    or ENDED once finished() says that nothing more is needed.

    Silence only counts after the first output, because some programs print nothing until they are done.
    It adds up the waiting itself instead of reading the clock, so time the PC slept does not count.
    """
    end, size, silent = time.time() + timeout, 0, 0
    while silent < stall:
        step = min(1, max(end - time.time(), 0))
        try:
            return proc.wait(step)
        except subprocess.TimeoutExpired:
            if time.time() >= end:
                return None
        if finished and finished():
            return ENDED
        now = os.fstat(out.fileno()).st_size
        silent, size = silent + step if now and now == size else 0, now
    return STALLED


def run(argv, cwd=None, timeout=30, stdin_text=None, stdout_path=None, stall=float("inf"), env=None, finished=None):
    """Return (exit code, None on timeout, STALLED or ENDED; stdout; stderr).

    Output goes to files, not pipes, so a leftover grandchild holding a pipe open cannot hang us.
    With stdout_path the dashboard can read along while the engine works.
    """
    out_file = open(stdout_path, "w+b") if stdout_path else tempfile.TemporaryFile()
    with out_file as out, tempfile.TemporaryFile() as fin, tempfile.TemporaryFile() as err:
        if stdin_text is not None:
            fin.write(stdin_text.encode("utf-8"))
            fin.seek(0)
        proc = subprocess.Popen(
            argv, cwd=cwd, env=env or child_env(), stdout=out, stderr=err,
            stdin=subprocess.DEVNULL if stdin_text is None else fin,
            start_new_session=os.name != "nt", creationflags=NO_WINDOW,
        )
        try:
            code = wait_while_active(proc, out, timeout, stall, finished)
            if code in (None, STALLED, ENDED):
                kill_tree(proc)
        except BaseException:
            kill_tree(proc)
            raise
        texts = []
        for f in (out, err):
            f.seek(0)
            texts.append(f.read().decode("utf-8", "replace"))
        return (code, *texts)


def detach(argv):
    """Start a program that outlives this one, holds none of its pipes and opens no console window."""
    null = subprocess.DEVNULL
    subprocess.Popen(argv, stdin=null, stdout=null, stderr=null, cwd=str(Path(__file__).resolve().parent),
                     start_new_session=os.name != "nt", creationflags=NO_WINDOW)


def build_argv(template, binary, values):
    """Fill placeholders in one pass, so a prompt that contains "{cwd}" stays untouched."""
    argv = [binary] + [re.sub(r"\{(prompt|cwd|outfile|session)\}", lambda m: values[m[1]], a) for a in template[1:]]
    if binary.lower().endswith((".cmd", ".bat")):
        # cmd.exe cuts arguments at a newline and executes what follows an ampersand.
        unsafe = next((a for a in argv[1:] if re.search(CMD_UNSAFE, a)), None)
        if unsafe is not None:
            raise ValueError(
                f"refusing to pass {unsafe[:60]!r} to a .cmd file, cmd.exe would mangle it; "
                "drop {prompt} from the command template to send the prompt on stdin"
            )
    return argv


# ---------------------------------------------------------------- results


def stream_events(stdout):
    events = []
    try:
        events = [json.loads(stdout)]
    except ValueError:
        for line in stdout.splitlines():
            if line.startswith("{"):
                try:
                    events.append(json.loads(line))
                except ValueError:
                    pass
    return [e for e in events if isinstance(e, dict)]


def read_result(code, stdout, stderr, outfile_text):
    """Return (failed, answer, error text, session) from a Codex JSONL stream, an agy envelope, or plain text."""
    events = stream_events(stdout)
    failed, answer, errors, session = code != 0, "" if events else stdout, [], None
    for event in events:
        if event.get("type") == "thread.started":
            session = valid_session(event.get("thread_id")) or session
        elif event.get("event") in ("init", "step_update"):
            # After a timeout there is no result, but every step names the conversation.
            inner = event.get(event["event"])
            for source in (event, inner if isinstance(inner, dict) else {}):
                session = valid_session(source.get("conversation_id")) or session
        if event.get("event") == "result":
            event = event.get("result") or {}
            if not isinstance(event, dict):
                continue
        if "status" in event and "response" in event:
            session = valid_session(event.get("conversation_id")) or session
            answer = event["response"] or ""
            if event["status"] != "SUCCESS":
                failed = True
                errors.append(str(event.get("error") or f"status {event['status']}"))
            elif not answer and event.get("denied_actions"):
                # After a denied command agy gives up without an answer, but still reports SUCCESS.
                failed = True
                denied = ", ".join(str(a.get("action")) for a in event["denied_actions"])
                errors.append(DENIED + denied)
        elif event.get("type") == "turn.failed":
            failed = True
            errors.append(str((event.get("error") or {}).get("message", "turn failed")))
        elif event.get("type") == "error":
            errors.append(str(event.get("message", "")))
    if outfile_text is not None:
        answer = outfile_text
    tail = stderr[-2000:] if events else stderr[-2000:] + "\n" + stdout[-2000:]
    return failed, answer.strip(), "\n".join(dict.fromkeys(errors)) or tail.strip(), session


def open_command(stdout):
    """The command an engine started last and never got back, or an empty string."""
    started = {}
    for event in stream_events(stdout):
        step, item = event.get("step_update"), event.get("item")
        if isinstance(step, dict):
            info = step.get("tool_info")
            args = info.get("parameters") if isinstance(info, dict) else None
            ident, command = step.get("step_index"), args.get("CommandLine") if isinstance(args, dict) else None
            going = step.get("state") == "ACTIVE"
        elif isinstance(item, dict):
            ident, command, going = item.get("id"), item.get("command"), event.get("type") == "item.started"
        else:
            continue
        started.pop(str(ident), None)
        if going and isinstance(command, str):
            started[str(ident)] = command
    return " ".join(list(started.values())[-1].split())[:200] if started else ""


def continuation(status, reason, command):
    """What an engine is told when its cut off conversation goes on."""
    text = "You were cut off: " + reason.partition(", it was running: ")[0] + "."
    if status == "denied":
        text += " Do not try that command again, find another way."
    elif command:
        # Without what cmd.exe would interpret, see build_argv().
        shown = re.sub(CMD_UNSAFE, " ", command)
        text += f" This command never came back: {shown} . Run long commands in the foreground with their own time limit."
    return text + " Continue from where you are and finish the task."


def matches(patterns, text):
    # Status codes need digit boundaries, otherwise "429" matches inside a request id.
    return any(
        re.search(rf"(?<!\d){re.escape(p)}(?!\d)" if p.isdigit() else re.escape(p), text, re.I) for p in patterns
    )


def classify(cfg, code, failed, answer, error, stall, command):
    running = f", it was running: {command}" if command else ""
    if code is None:
        return "timeout", f"no result after {cfg['timeout_seconds']}s{running}"
    if code == STALLED:
        return "stalled", f"no sign of life for {f'{stall / 60:g} minutes' if stall >= 60 else f'{stall:g}s'}{running}"
    if failed:
        kind = "other_error"
        if error.startswith(DENIED):
            kind = "denied"
        elif matches(cfg.get("model_error_patterns", []), error):
            kind = "model_unavailable"
        elif matches(cfg["rate_limit_patterns"], error):
            kind = "rate_limit"
        elif matches(cfg["auth_error_patterns"], error):
            kind = "auth"
        return kind, error[-500:] or f"exit code {code}"
    if not answer:
        return "empty_output", "exit code 0 but no answer"
    return "success", "ok"


UNIT_SECONDS = {"d": 86400, "h": 3600, "m": 60, "s": 1}
DURATION = r"\d+(?:\.\d+)?\s*(?:days?|hours?|hrs?|minutes?|mins?|seconds?|secs?|[dhms])(?![a-z])"


def reset_time(text, now):
    """Find when a rate limit ends. Returns an epoch, or None if the text does not say."""

    def find(pattern, flags=re.I):
        return re.search(pattern, text, flags)

    when = None
    if m := find(r"resets?_in_seconds\D{1,4}(\d+)"):
        when = now + int(m[1])
    elif m := find(r"resets?_?at\D{1,4}(\d{10})(?!\d)"):
        when = int(m[1])
    elif m := find(r"(?:reset|again|until)[^\n]{0,30}?(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d+)?(Z|[+-]\d\d:\d\d)"):
        when = datetime.fromisoformat(m[1] + m[2].upper().replace("Z", "+00:00")).timestamp()
    elif m := find(rf"(?:again|reset\w*|retry\w*|wait)\W{{0,4}}(?:in|after)?\W{{0,4}}((?:{DURATION}[\s,]*(?:and\s+)?)+)"):
        parts = re.findall(r"(\d+(?:\.\d+)?)\s*([dhms])", m[1], re.I)
        when = now + sum(float(n) * UNIT_SECONDS[unit.lower()] for n, unit in parts)
    elif m := find(r"retry[-_ ]after\D{0,4}(\d+)"):
        when = now + int(m[1])
    elif m := find(
        r"(?:again|resets?) at (?:([A-Z][a-z]{2}) (\d{1,2})(?:st|nd|rd|th)?, (\d{4}),? )?(\d{1,2}:\d\d [AP]M)", 0
    ):
        today = datetime.fromtimestamp(now)
        day = f"{m[1]} {m[2]} {m[3]}" if m[1] else today.strftime("%b %d %Y")
        try:
            at = datetime.strptime(f"{day} {m[4]}", "%b %d %Y %I:%M %p")
        except ValueError:
            return None
        # A bare clock time well in the past means tomorrow.
        if not m[1] and at < today - timedelta(minutes=5):
            at += timedelta(days=1)
        when = at.timestamp()
    if when is None or when > now + 31 * 86400:
        return None
    return max(when, now + 60)


# ---------------------------------------------------------------- cooldowns and logs


def read_cooldowns():
    try:
        data = json.loads(COOLDOWNS.read_text(encoding="utf-8"))
        return {k: v for k, v in data.items() if float(v["until"]) > time.time()}
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return {}


def write_cooldowns(data):
    COOLDOWNS.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=COOLDOWNS.parent, prefix=COOLDOWNS.name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, COOLDOWNS)
    except BaseException:
        os.unlink(tmp)
        raise


def log_attempt(task_type, cwd, title, model, attempt, output_path, parent, session=None, resumed=False, bench=False, titled=False, task=None, copy_id=None):
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    line = {
        "time": stamp(), "task_type": task_type, "cwd": str(cwd), "title": title, "titled": titled, "model": model, **attempt,
        "output_path": output_path, "parent": parent, "session": session, "task": task,
    }
    if resumed:
        line["resumed"] = True
    if bench:
        line["bench"] = True
    if copy_id:
        line["copy_id"] = copy_id
    with open(LOG_DIR / "delegate.log.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(line, ensure_ascii=False) + "\n")


def discard(path):
    """Delete a file. Windows refuses while the dashboard reads it, so try again, but never fail the run over it."""
    for _ in range(10):
        try:
            return path.unlink()
        except FileNotFoundError:
            return
        except OSError:
            time.sleep(0.05)


def claim_file(path, text, expired):
    """Create a file that only one process can own. An old one is taken over once expired(path) says so."""
    path.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            with open(path, "x", encoding="utf-8") as f:
                f.write(text)
            return True
        except FileExistsError:
            if not expired(path):
                return False
        except PermissionError:  # Windows is just deleting it
            return False
        old = path.with_name(f"{path.name}.{os.getpid()}-{time.monotonic_ns()}")
        try:
            os.replace(path, old)
            if not expired(old):  # somebody else was faster, so this is theirs
                os.replace(old, path)
                return False
        except OSError:
            return False
        discard(old)
    return False


def valid_session(session):
    return session if isinstance(session, str) and re.fullmatch(r"[\w-]+", session) else None


def done_marker(session):
    """The file that tells done.py this Claude Code chat has delegated work, or None outside a chat."""
    return LOG_DIR / "done" / session if valid_session(session) else None


def resume_from_log(cfg, session):
    if not valid_session(session):
        raise UsageError(f"invalid session id: {session!r}")
    found = None
    try:
        with open(LOG_DIR / "delegate.log.jsonl", encoding="utf-8") as f:
            for line in f:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict) and row.get("session") == session:
                    found = row
    except FileNotFoundError:
        pass
    if found is None:
        raise UsageError(f"unknown session '{session}'")
    engine, task_type = found.get("engine"), found.get("task_type")
    if not isinstance(engine, str) or engine == SUBAGENT or engine not in cfg["engines"]:
        raise UsageError(f"session '{session}': engine '{engine}' no longer exists")
    if not isinstance(task_type, str) or task_type not in cfg["routes"]:
        raise UsageError(f"session '{session}': route '{task_type}' no longer exists")
    if not cfg["engines"][engine].get("resume_args"):
        raise UsageError(f"engine '{engine}' has no resume_args for session '{session}'")
    return found


def delete_old_runs(runs):
    for old in runs.iterdir():
        try:
            expired = old.stat().st_mtime < time.time() - KEEP_RUNS_DAYS * 86400
        except OSError:
            continue  # another run deleted it first
        if expired:
            discard(old)


# ---------------------------------------------------------------- working tree


def git(root, *args, env=None, timeout=None, data=None):
    """Return stripped stdout, or None if git is missing, the command fails or takes longer than the timeout."""
    binary = shutil.which("git")
    if not binary:
        return None
    try:
        r = subprocess.run([binary, "-C", str(root), *args], capture_output=True, input=data,
                           stdin=subprocess.DEVNULL if data is None else None, env=env, timeout=timeout,
                           creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired:
        return None
    return r.stdout.decode("utf-8", "replace").strip() if r.returncode == 0 else None


def snapshot(root, cwd, timeout=None):
    """Identify the state of the working tree. None means unknown, also when one git command takes longer than the timeout.

    In git this is a tree hash built in a throwaway index, so edits show up even if the tree was already dirty.
    """
    if root:
        with tempfile.TemporaryDirectory() as tmp:
            index = Path(tmp) / "index"
            name = git(root, "rev-parse", "--git-path", "index", timeout=timeout)
            if not name:
                return None
            real = Path(root) / name
            if real.is_file():
                shutil.copy2(real, index)
            env = {**os.environ, "GIT_INDEX_FILE": str(index)}
            return None if git(root, "add", "-A", env=env, timeout=timeout) is None else git(root, "write-tree", env=env, timeout=timeout)
    files = {}
    for folder, _, names in os.walk(cwd):
        for name in names:
            path = os.path.join(folder, name)
            try:
                info = os.lstat(path)
            except OSError:
                continue
            files[os.path.relpath(path, cwd)] = (info.st_mtime_ns, info.st_size)
            if len(files) > MAX_SCAN_FILES:
                return None
    return files


def describe_changes(root, before, after):
    if before is None or after is None:
        return "unknown"
    if root:
        return git(root, "diff", "--stat", before, after) or ""
    return "\n".join(sorted(p for p in before.keys() | after.keys() if before.get(p) != after.get(p))[:200])


CHANGES = {"A": "added", "D": "deleted"}


def changed_files(root, before, after):
    """Return {path: added, modified or deleted} between two snapshots, or None if one is unknown. In git the paths start at its root."""
    if before is None or after is None:
        return None
    if not root:
        return {p: "added" if p not in before else "deleted" if p not in after else "modified"
                for p in sorted(before.keys() | after.keys()) if before.get(p) != after.get(p)}
    listed = git(root, "diff-tree", "-r", "--no-renames", "--name-status", "-z", before, after)
    if listed is None:
        return None
    parts = listed.split("\0")
    return {path: CHANGES.get(kind, "modified") for kind, path in zip(parts[::2], parts[1::2])}


def dirty_files(root, head, before):
    """The paths that differed from HEAD in this snapshot, or None if that is unknown."""
    if not root or before is None:
        return None
    if head:
        found = changed_files(root, head, before)
        return None if found is None else list(found)
    listed = git(root, "ls-tree", "-r", "--name-only", "-z", before)  # nothing is committed yet
    return None if listed is None else [path for path in listed.split("\0") if path]


def capped(name, found):
    """A list for the result, which goes into the context of a chat. What does not fit is counted, never dropped silently."""
    if not found or len(found) <= MAX_LISTED:
        return {name: found}
    first = list(found)[:MAX_LISTED]
    return {name: {path: found[path] for path in first} if isinstance(found, dict) else first, name + "_not_shown": len(found) - MAX_LISTED}


def handover_text(runs, dirty):
    """What the next agent is told about unfinished edits. runs holds (engine, status, reason, {path: change})."""
    told, dirty, room = [], set(dirty), MAX_HANDOVER_CHARS
    for engine, status, reason, files in runs:
        # On one line and without what cmd.exe would interpret, see build_argv().
        why = " ".join(re.sub(CMD_UNSAFE, " ", reason.partition(", it was running: ")[0]).split())
        names = []
        for path, change in files.items():
            name = f"{path} ({change}{', had uncommitted edits before' if path in dirty else ''})"
            if len(name) <= room and not re.search(CMD_UNSAFE, name):
                names.append(name)
                room -= len(name) + 2
        more = [f"{len(files) - len(names)} more, see git status"] if len(names) < len(files) else []
        told.append(f"{engine} ended with {status} ({why}). These files changed while it ran: {' and '.join([', '.join(names)] * bool(names) + more)}.")
    return ("The task below was started before you in this same folder and is not finished. " + " ".join(told)
            + " The paths start at the top of the project. Check these edits first, keep what is right and finish the task."
            + " Some edits may be the user's: never revert or delete what does not belong to the task.")


def put_before(text, prompt):
    """On one line if the prompt is one, because a .cmd file cannot take more."""
    return text + ("\n\n" if "\n" in prompt else " ") + prompt


def watch_for_changes(root, cwd, before, flag, stop, say, first, again):
    """Say once if a write run has changed no file yet. The file `flag` exists for Dispo as long as that is so."""
    wait = first
    while not stop.wait(wait):
        began = time.monotonic()
        try:
            after = snapshot(root, cwd, SLOW_GIT_SECONDS)
            wait = max(again, 10 * (time.monotonic() - began))  # in a large project a look takes the disk away from the engine
            if stop.is_set() or after is None:
                continue
            if after != before:
                break
            if not flag.exists():
                flag.touch()
                say()
        except OSError:
            wait = again  # the engine may be writing that file right now, so look again later
    discard(flag)


def claim(tree, optional=False, copy=None):
    """Reserve a tree for one write run. A killed run leaves the marker, so its edits are not taken for the user's."""
    marker = LOG_DIR / "running" / hashlib.sha256(str(tree).encode()).hexdigest()[:16]

    def interrupted(path):
        # Only recovery of this exact apply may take over its dead process's two markers.
        if not copy or copy["state"] != "applying":
            return False
        import dashboard
        owner = path.read_text(encoding="utf-8").rpartition("\n")[2]
        run, _, pid = owner.partition(" ")
        return run == copy["run_id"] and pid.isdecimal() and not dashboard.alive(int(pid))

    text = f"{tree} since {stamp()}"
    if copy:
        text += f"\n{copy['run_id']} {os.getpid()}"
    if not claim_file(marker, text, interrupted):
        if optional and marker.is_file():
            return None
        raise UsageError(
            f"another write run on {tree} is active or was interrupted; "
            f"once no engine is running, inspect the tree and delete {marker}"
        )
    return marker


def copy_record(ident):
    if not isinstance(ident, str) or not re.fullmatch(r"[0-9]{8}-[0-9]{6}-[0-9]{6}-[0-9]+", ident):
        raise UsageError("invalid worktree run id")
    return LOG_DIR / "worktrees" / f"{ident}.json"


def save_copy(info, state):
    path = copy_record(info["run_id"])
    info["state"] = state
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(info), encoding="utf-8")
    tmp.replace(path)


def load_copy(ident):
    path = copy_record(ident)
    try:
        info = json.loads(path.read_text(encoding="utf-8"))
        if info["state"] == "applying":
            paths = info["restore_paths"]
            if (not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", info["before_apply"])
                    or not isinstance(paths, list) or not all(isinstance(p, str) and p for p in paths)):
                raise ValueError
        if info["run_id"] == ident and all(isinstance(info[k], str) and info[k] for k in
                                           ("root", "worktree", "base", "gitdir", "state", "title")):
            return info
    except (OSError, ValueError, TypeError, KeyError):
        pass
    raise UsageError(f"unknown or damaged worktree record for {ident}")


def check_copy(info):
    root, tree = info["root"], Path(info["worktree"])
    expected = "\n".join((info["worktree"], info["gitdir"], "HEAD"))
    if (tree.name != f"{Path(root).name}-{info['run_id']}" or tree.resolve() != tree
            or not tree.is_dir() or tree.stat().st_ino != info.get("directory_id")
            or git(root, "rev-parse", "--show-toplevel") != root
            or git(tree, "rev-parse", "--show-toplevel", "--absolute-git-dir", "--abbrev-ref", "HEAD") != expected
            or git(tree, "merge-base", "--is-ancestor", info["base"], "HEAD") is None
            or f"worktree {info['worktree']}" not in (git(root, "worktree", "list", "--porcelain", "-z") or "").split("\0")):
        raise UsageError(f"Cannot verify the original detached worktree at {tree}. Left it alone.")


def snapshot_commit(root, tree, message, parent):
    return tree and git(root, "-c", "user.name=orchestrator", "-c", "user.email=agent@example.invalid",
                        "commit-tree", tree, "-m", message, *(["-p", parent] if parent else []))


def remove_unused_copy(info):
    """Only for setup failures and runs that never started. Even ignored files must be absent."""
    tree = Path(info["worktree"])
    if not tree.is_dir() or tree.resolve() != tree or tree.stat().st_ino != info["directory_id"]:
        return False
    if not any(tree.iterdir()):
        tree.rmdir()
        return True
    if (not info.get("gitdir") or git(tree, "rev-parse", "HEAD") != info["base"]
            or git(tree, "--no-optional-locks", "status", "--porcelain", "--ignored", "--untracked-files=all") != ""):
        return False
    check_copy(info)
    return git(info["root"], "worktree", "remove", str(tree)) is not None


def make_copy(cfg, root, title):
    repo = Path(root)
    folder = repo.parent if repo.parent.name == "worktrees" else repo.parent / "worktrees"
    if "worktrees_dir" in cfg:
        folder = repo.parent / Path(cfg["worktrees_dir"]).expanduser()
    ident = f"{datetime.now():%Y%m%d-%H%M%S-%f}-{os.getpid()}"
    tree = folder.resolve() / f"{repo.name}-{ident}"
    if repo in tree.parents:
        raise UsageError("worktrees_dir must be outside the project")
    start = snapshot(root, root)
    base = snapshot_commit(root, start, f"Start of {ident}", git(root, "rev-parse", "--verify", "HEAD"))
    if not base:
        raise UsageError(f"Cannot snapshot {root} for --parallel.")
    tree.mkdir(parents=True)
    info = {"run_id": ident, "root": root, "worktree": tree.as_posix(), "base": base,
            "directory_id": tree.stat().st_ino, "title": title, "created": time.time(), "state": "running"}
    try:
        added = git(root, "-c", "core.hooksPath=" + os.devnull, "worktree", "add", "--detach", str(tree), base)
        info["gitdir"] = git(tree, "rev-parse", "--absolute-git-dir") if tree.is_dir() else None
        if added is None or not info["gitdir"]:
            raise UsageError(f"Cannot create the detached worktree at {tree}.")
        if not claim_file(copy_record(ident), json.dumps(info), lambda path: False):
            raise UsageError(f"Cannot record the worktree at {tree}.")
    except (OSError, UsageError) as e:
        if tree.exists() and not remove_unused_copy(info):
            raise UsageError(f"{e} Cannot safely remove {tree}.") from e
        raise
    return info


def recover_apply(info):
    """Only put back missing paths from this apply. checkout-index without -f never replaces a file."""
    root, commit = info["root"], info["before_apply"]
    ref = f"refs/orchestrator/{info['run_id']}"
    if git(root, "rev-parse", "--show-toplevel") != root or git(root, "rev-parse", "--verify", ref) != commit:
        raise UsageError(f"Cannot verify the pre-apply commit {commit} at {ref}. Kept the copy.")
    warning = "Apply did not finish. Restored missing files only."
    with tempfile.TemporaryDirectory() as tmp:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(tmp) / "index")}
        missing = [p for p in info["restore_paths"] if not os.path.lexists(Path(root) / p)]
        if missing:
            paths = b"".join(os.fsencode(p) + b"\0" for p in missing)
            if (git(root, "read-tree", commit, env=env) is None
                    or git(root, "checkout-index", "-z", "--stdin", env=env, data=paths) is None):
                warning = "Apply did not finish and some missing files could not be restored."
    changed = changed_files(root, commit, snapshot(root, root))
    if changed is not None and not any(changed.get(p) == "deleted" for p in missing):
        save_copy(info, "incomplete")
    return {"before_apply": commit, "changed_since_apply": changed,
            "warning": f"{warning} Inspect the changes against {commit} before retrying."}


def write_merged(info, current, merged, patch, env):
    root, ident = info["root"], info["run_id"]
    paths = changed_files(root, current, merged)
    if not paths:
        raise UsageError("Cannot check which files would be replaced. Kept the copy.")
    for name in paths:
        path = Path(root) / name
        if os.path.lexists(path):
            try:
                if os.name == "nt":
                    os.rename(path, path)
                elif not os.access(path.parent, os.W_OK | os.X_OK):
                    raise PermissionError("directory is not writable")
            except OSError as e:
                return {"conflicts": [name], "warning": f"Cannot replace {name}: {e}. Nothing applied."}

    # Keep earlier recovery points reachable if another attempt also fails.
    previous = info.get("before_apply", "")
    commit = snapshot_commit(root, current, f"Before applying {ident}", previous)
    if not commit or git(root, "update-ref", "--no-deref", f"refs/orchestrator/{ident}", commit, previous) is None:
        raise UsageError("Cannot save the project before applying. Kept the copy.")
    info.update(before_apply=commit, restore_paths=[p for p in paths if paths[p] != "added"])
    save_copy(info, "applying")
    try:
        if git(root, "apply", "--whitespace=nowarn", "--index", patch, env=env) is not None and snapshot(root, root) == merged:
            return {}
    except OSError:
        pass  # the writer or verification failed, so recover as for a nonzero exit
    return recover_apply(info)


def merge_copy(info, after):
    """Merge entirely in a spare index. Only the checked diff from the current files may reach disk."""
    root, base = info["root"], info["base"]
    current = snapshot(root, root)
    if not current or not after:
        raise UsageError("Cannot read both working trees. Kept the copy.")
    with tempfile.TemporaryDirectory() as tmp:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(tmp) / "index")}
        patch = str(Path(tmp) / "changes.patch")
        diff = ("diff", "--binary", "--full-index", "--no-renames", "--no-ext-diff", "--no-textconv",
                "--src-prefix=a/", "--dst-prefix=b/", "--output=" + patch)
        apply = ("apply", "--whitespace=nowarn")
        if (git(root, *diff, base, after) is None or git(root, "read-tree", current, env=env) is None
                or git(root, "update-index", "--refresh", env=env) is None):
            raise UsageError("Cannot prepare the worktree changes. Kept the copy.")
        if not os.path.getsize(patch):
            return {}
        if git(root, *apply, "--cached", "--3way", patch, env=env) is not None:
            merged = git(root, "write-tree", env=env)
            if merged == current:
                return {}
            if not merged or git(root, *diff, current, merged) is None or git(root, "read-tree", current, env=env) is None:
                raise UsageError("Cannot prepare the merged changes. Kept the copy.")
            if (git(root, "update-index", "--refresh", env=env) is not None
                    and git(root, *apply, "--index", "--check", patch, env=env) is not None):
                return write_merged(info, current, merged, patch, env)
        conflicts = git(root, "diff", "--cached", "--name-only", "--diff-filter=U", "-z", current, env=env)
        if conflicts:
            return {"conflicts": conflicts.rstrip("\0").split("\0")}
        # A delete/modify conflict or an obstruction can stop apply before it writes any merge stages.
        ours = changed_files(root, base, after) or {}
        theirs = changed_files(root, base, current) or {}
        return {"conflicts": sorted(ours.keys() & theirs.keys()) or list(ours) or ["unknown"]}


def bring_back(info):
    """The caller holds the copy's marker. Never wait for the other writer."""
    ident, root, tree = info["run_id"], info["root"], info["worktree"]
    result = {"run_id": ident, "worktree": tree}
    marker = claim(root, optional=True, copy=info)
    if not marker:
        if info["state"] != "applying":
            save_copy(info, "waiting")
        return {**result, "apply_with": f"delegate.py --apply {ident}"}
    try:
        if info["state"] == "applying":
            return {**result, **recover_apply(info)}
        check_copy(info)
        after = snapshot(tree, tree)
        problem = merge_copy(info, after)
        if "conflicts" in problem:
            save_copy(info, "conflict")
        if problem:
            return {**result, **problem}
        info.pop("restore_paths", None)
        save_copy(info, "applied")
        result["applied"] = True
        if info.get("before_apply"):
            ref = f"refs/orchestrator/{ident}"
            if git(root, "update-ref", "--no-deref", "-d", ref, info["before_apply"]) is None:
                return {**result, "warning": f"Applied the changes but could not remove {ref}. Kept the copy."}
        # Git normally refuses to remove a dirty tree. Only discard exactly the edits just applied.
        check_copy(info)
        ignored = git(tree, "ls-files", "--others", "--ignored", "--exclude-standard", "-z")
        if ignored is None:
            return {**result, "warning": f"Kept {tree} because Git could not list its ignored files."}
        if ignored:
            names = ignored.rstrip("\0").split("\0")
            result["ignored_files"] = len(names)
            for name in names:
                path = Path(tree) / name
                if path.parent.name != "__pycache__" or path.suffix not in (".pyc", ".pyo") or path.is_symlink():
                    return {**result, "warning": f"Kept the copy because ignored file {name} may not be cache output."}
        if (git(tree, "diff", "--cached", "--quiet") is not None
                and not any(p.parent != Path(tree) for p in Path(tree).rglob(".git"))
                and snapshot(tree, tree) == after
                and git(root, "worktree", "remove", "--force", tree) is not None):
            del result["worktree"]
        else:
            result["warning"] = "Applied the changes but could not safely remove the copy."
        return result
    finally:
        discard(marker)


def apply_copy(ident):
    info = load_copy(ident)
    marker = claim(info["worktree"], copy=info)
    try:
        info = load_copy(ident)
        if info["state"] == "applied":
            return {"run_id": ident, "applied": True, "message": "already applied"}
        return bring_back(info)
    finally:
        discard(marker)


def remaining_copies():
    copies = []
    for path in (LOG_DIR / "worktrees").glob("*.json"):
        try:
            info = load_copy(path.stem)
            if Path(info["worktree"]).is_dir():
                copies.append({**{k: info[k] for k in ("run_id", "title", "worktree", "state")},
                               "age_s": int(time.time() - info["created"])})
        except (UsageError, OSError, KeyError, TypeError):
            continue
    return copies


# ---------------------------------------------------------------- engine checks


def probe(cfg, engine, key):
    """Run an optional check command from the config. Returns (exit code, stdout), or (None, "") if it did not finish."""
    command = cfg["engines"][engine].get(key)
    binary = command and shutil.which(command[0])
    if not binary:
        return None, ""
    try:
        return run([binary, *command[1:]])[:2]
    except OSError:
        return None, ""


def codex_limits(argv):
    """Ask `codex app-server` for the usage windows. It only answers while stdin stays open, so run() does not fit."""
    messages = (
        {"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "agent-orchestrator", "version": "1"}}},
        {"method": "initialized"},
        {"id": 2, "method": "account/rateLimits/read"},
    )
    with subprocess.Popen(
        argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0,
        env=child_env(), start_new_session=os.name != "nt", creationflags=NO_WINDOW,
    ) as proc:
        timer = threading.Timer(20, kill_tree, [proc])
        timer.start()
        try:
            proc.stdin.write("".join(json.dumps(m) + "\n" for m in messages).encode())
            for line in proc.stdout:
                reply = json.loads(line)
                if reply.get("id") == 2:
                    limits = reply["result"]["rateLimits"]
                    return [w for w in (limits.get("primary"), limits.get("secondary")) if w]
            return []
        finally:
            timer.cancel()
            proc.stdin.close()
            try:
                proc.wait(3)
            except subprocess.TimeoutExpired:
                kill_tree(proc)


def codex_windows(spec, show_reset):
    """Return (remaining percent, length, reset time) per usage window, or [] if codex did not report them."""
    try:
        return [
            (
                100 - w["usedPercent"],
                f"{mins // 1440}d" if (mins := w["windowDurationMins"]) % 1440 == 0 else f"{mins // 60}h",
                show_reset(w["resetsAt"]),
            )
            for w in codex_limits([shutil.which(spec["quota_command"][0]), *spec["quota_command"][1:]])
        ]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []


def pool_of(cfg, engine, model):
    """The usage pool a model counts against, or None if the engine has one limit for everything."""
    return next((p for p in cfg["engines"][engine].get("pools", []) if model and re.search(p["model"], model, re.I)), None)


def pool_key(engine, pool):
    return f"{engine}:{pool['name']}" if pool else engine


def of_engine(key, engine):
    """Whether a cooldown belongs to this engine, one of its pools or one of its models."""
    return key.partition(":")[0] == engine


def model_key(engine, model):
    return f"{engine}:model={model or 'default'}"


def ask_quota(cfg, engine):
    """Run the engine's quota check once. quota() reads the part of a pool from it."""
    spec = cfg["engines"][engine]
    if "quota_command" not in spec:
        return None
    return codex_windows(spec, stamp) if spec.get("quota_protocol") == "codex_app_server" else probe(cfg, engine, "quota_command")


def quota(cfg, engine, answer, pool=None):
    """Return (remaining percent or None, explanation). Anything unclear counts as unknown."""
    spec = cfg["engines"][engine]
    if "quota_command" not in spec:
        return None, "unknown: no quota command"
    if spec.get("quota_protocol") == "codex_app_server":
        if not answer:
            return None, "unknown: codex did not report its limits"
        return min(answer)[0], ", ".join(
            f"{left:g}% left of {length} limit (resets {reset})" for left, length, reset in answer
        )
    code, out = answer
    if code != 0:
        return None, "unknown: quota command " + ("did not finish" if code is None else f"exited {code}")
    pattern = (pool or spec).get("quota_row_pattern", "")
    rows = [r for r in out.splitlines() if re.search(pattern, r, re.I) and not re.search(r"\bused\b", r, re.I)]
    left = [float(n) for r in rows for n in re.findall(r"(\d+(?:\.\d+)?)\s*%", r)]
    return (min(left), f"{min(left):g}% left") if left else (None, "unknown: no percentage in quota output")


def cooling(cooldowns, cfg, engine, model):
    """Return (status, reason) if a cooldown stops this model. The plain engine name stops all of its models."""
    until = [cooldowns[k]["until"] for k in {engine, pool_key(engine, pool_of(cfg, engine, model))} if k in cooldowns]
    if until:
        return "cooldown", f"cooling down until {stamp(max(until))}"
    refused = cooldowns.get(model_key(engine, model))
    if refused:
        return "model_unavailable", f"this account cannot use the model {model or 'that ' + engine + ' picks'}, next try after {stamp(refused['until'])}"
    return None


def precheck(cfg, engine, models):
    """Return {model: check}, each ((status, reason) if it must be skipped, else None; quota explanation; remaining percent)."""
    cooldowns = read_cooldowns()
    checks = {m: (cooling(cooldowns, cfg, engine, m), "not checked", None) for m in models}
    open_models = [m for m in checks if not checks[m][0]]
    if not open_models:
        return checks
    binary, skip = cfg["engines"][engine]["write"][0], None
    if not shutil.which(binary):
        skip = "not_installed", f"'{binary}' is not on PATH"
    # A signed-out agy does not fail: it waits a minute for someone to finish a browser login.
    elif probe(cfg, engine, "login_check")[0] not in (0, None):
        skip = "auth", "not signed in"
    if skip:
        return {**checks, **{m: (skip, "not checked", None) for m in open_models}}
    answer, minimum = ask_quota(cfg, engine), cfg.get(f"{engine}_min_remaining_pct", 0)
    for m in open_models:
        left, note = quota(cfg, engine, answer, pool_of(cfg, engine, m))
        low = left is not None and left < minimum
        checks[m] = ("low_quota", f"{note}, minimum is {minimum}%") if low else None, note, left
    return checks


def for_task(cfg, task_type, check):
    """Apply the higher minimum of a task type to a result of precheck()."""
    skip, note, left = check
    minimum = cfg.get("min_remaining_pct_by_task", MIN_REMAINING_BY_TASK).get(task_type, 0)
    if not skip and left is not None and left < minimum:
        skip = "low_quota", f"{note}, minimum is {minimum}% for {task_type}"
    return skip, note, left


def check_all(cfg, wanted):
    """Check {engine: models} at once. Returns {engine: {model: check}}."""
    with ThreadPoolExecutor(max(len(wanted), 1)) as pool:
        return dict(zip(wanted, pool.map(lambda engine: precheck(cfg, engine, wanted[engine]), wanted)))


def before_subagent(ranks):
    return ranks[:ranks.index(SUBAGENT)] if SUBAGENT in ranks else ranks


def prefer(cfg, ranks, checks):
    """Move engines that are running low behind the ones with quota to spare. The subagent entry stays where it is."""
    low = cfg.get("save_below_pct", 0)
    engines = before_subagent(ranks)
    saved = [e for e in engines if checks[e][2] is not None and checks[e][2] < low]
    if all(e in saved or checks[e][0] for e in engines):
        return ranks  # nothing better is available
    return [e for e in engines if e not in saved] + saved + ranks[len(engines):]


def model_of(engine, argv):
    """Name the model a command will use, or None if the CLI decides."""
    named = [value for flag, value in zip(argv, argv[1:]) if flag in ("-m", "--model")]
    if named or engine != "codex":
        return named[-1] if named else None
    try:
        config = (env_path("CODEX_HOME", "~/.codex") / "config.toml").read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return None
    found = re.search(r"""^model\s*=\s*["']([^"']+)["']""", re.split(r"^\[", config, maxsplit=1, flags=re.M)[0], re.M)
    return found and found[1]


def command_template(cfg, engine, task_type, requested_model=None, resume=None):
    """The command for a task with its placeholders still in it."""
    spec = cfg["engines"][engine]
    template = spec["read_only" if task_type in cfg["read_only_task_types"] else "write"]
    if resume and template[-1] == "-":
        template = template[:-1]
    template = template + spec.get("task_args", {}).get(task_type, [])
    if requested_model is not None:
        flags = ("-m", "--model")
        template = [a for i, a in enumerate(template) if a not in flags and (i == 0 or template[i - 1] not in flags)]
        at = len(template) - (template[-1] == "-")
        template[at:at] = ["--model", requested_model]
    if resume:
        if template[-1] == "-":
            template = template[:-1]
        template += spec["resume_args"]
    return template


# ---------------------------------------------------------------- commands


def delegate(cfg, task_type, prompt, cwd, allow_dirty, title, only_engine=None, requested_model=None, resume=None, bench=False, titled=False, copy_info=None):
    """Run a task. titled says that the title was given and is not the start of the prompt."""
    read_only = task_type in cfg["read_only_task_types"]
    root = git(cwd, "rev-parse", "--show-toplevel")
    project, copy_id = cwd, None
    if not resume:
        prefs = load_preferences(cfg, Path(root or cwd).name)
        if prefs:
            trimmed = prompt.rstrip("\r\n")
            prompt = (
                f"{trimmed}\n\n"
                f"How the user likes things. Follow it where it applies, the task above wins if they conflict:\n{prefs}"
            )
    if copy_info:
        copy_id, root = copy_info["run_id"], copy_info["worktree"]
        cwd = Path(root) / project.relative_to(copy_info["root"])
        if not cwd.is_dir() or not cwd.resolve().is_relative_to(root):
            raise UsageError(f"Project directory missing in the copy: {cwd}")
        allow_dirty = True  # preserve partial edits for fallback and resume, never stash in the shared repository
        prompt = put_before("Other files may be somebody else's unfinished work, so change only the files named in the task"
                            " (ignored files such as node_modules and .env are absent from this copy).", prompt)
    attempts, stashes, warnings = [], [], []
    start = dirty = files = None  # before the first engine: the snapshot and what was dirty. After the last one: what changed
    unfinished, ran, warned = [], False, []
    task = copy_id if copy_id and not resume else f"{datetime.now():%Y%m%d-%H%M%S-%f}-{os.getpid()}"
    parent = valid_session(os.environ.get("CLAUDE_CODE_SESSION_ID"))

    def record(engine, status, reason, duration=0.0, output_path=None, model=None, session=None, continued=False):
        elapsed = max(round(duration, 1), 0.1) if duration > 0 else 0.0
        attempts.append({"engine": engine, "status": status, "reason": reason, "duration_s": elapsed})
        if continued:
            attempts[-1]["continued"] = True
        log_attempt(task_type, project, title, model or requested_model, attempts[-1], output_path,
                    parent, session or resume, bool(resume), bench, titled, task, copy_id)
        if status == "auth":
            login = cfg["engines"][engine].get("login_command", f"the {engine} login command")
            warnings.append(f"{engine} is not logged in: run `{login}` in a terminal")

    def report():
        """The exact files, for write runs."""
        if read_only or not ran:
            return {}
        before = set(dirty or ())
        mixed = [path for path in files or () if path in before]
        return {**capped("files_changed_by_run", files), **capped("dirty_before", dirty),
                **(capped("changed_by_run_and_dirty_before", mixed) if mixed else {})}

    def failure(reason, **more):
        if resume:
            reason += "; start again with a complete prompt and without --resume"
        return ALL_FAILED, {
            "engine_used": None, "fallback_triggered": several_engines(), "attempts": attempts, "reason": reason,
            "output": "", "output_path": None, "files_changed": "", "stash_refs": stashes, "warnings": warnings, **report(), **more,
        }

    def several_engines():
        return len({a["engine"] for a in attempts}) > 1

    def say_unchanged():
        if not warned:
            warned.append(True)
            print("no file changed yet after 5 minutes", file=sys.stderr, flush=True)

    def attempt(engine, text, session, before, continued=False):
        """Run the engine once and log it. before is the snapshot to compare with. Returns (status, reason, answer, output file, session, command that hangs)."""
        stall = cfg["engines"][engine].get("stall_seconds", STALL_SECONDS)
        template = command_template(cfg, engine, task_type, requested_model, session)
        model, started = model_of(engine, template), time.time()
        runs, active = LOG_DIR / "runs", LOG_DIR / "active"
        for folder in (runs, active):
            folder.mkdir(parents=True, exist_ok=True)
        run_id = f"{datetime.now():%Y%m%d-%H%M%S-%f}-{os.getpid()}-{engine}"
        stream, live = runs / f"{run_id}.jsonl", active / f"{run_id}.json"
        live.write_text(json.dumps({
            "id": run_id, "engine": engine, "model": model, "task_type": task_type, "title": title, "titled": titled, "cwd": str(project),
            "copy_id": copy_id,
            "pid": os.getpid(), "started": started, "deadline": started + cfg["timeout_seconds"] + 60,
            "stream": str(stream), "parent": parent, "task": task,
        }), encoding="utf-8")
        ended, watcher = threading.Event(), None
        if not read_only and before is not None:
            watcher = threading.Thread(target=watch_for_changes, daemon=True, args=(
                root, cwd, before, live.with_suffix(".unchanged"), ended, say_unchanged, UNCHANGED_SECONDS, LOOK_AGAIN_SECONDS))
            watcher.start()
        with tempfile.TemporaryDirectory(prefix="orch-") as tmp:
            outfile = Path(tmp) / "answer.txt"
            values = {"prompt": text, "cwd": str(cwd), "outfile": str(outfile), "session": session}
            on_stdin = not any("{prompt}" in a for a in template)
            try:
                argv = build_argv(template, shutil.which(template[0]), values)
                code, out, err = run(argv, cwd, cfg["timeout_seconds"], text if on_stdin else None, stream, stall)
            except (OSError, ValueError) as e:
                reason = f"could not start: {e}"
                record(engine, "other_error", reason, model=model, session=session, continued=continued)
                return "other_error", reason, "", None, session, ""
            finally:
                ended.set()
                if watcher:
                    watcher.join(0.5)  # it ends by itself after the look it is taking, and then removes its file
                discard(live)
            answer_text = None
            if any("{outfile}" in a for a in template):
                answer_text = outfile.read_text(encoding="utf-8", errors="replace") if outfile.exists() else ""
        duration = max(time.time() - started, 0.1)

        failed, answer, error, named = read_result(code, out, err, answer_text)
        session, command = named or session, open_command(out)
        status, reason = classify(cfg, code, failed, answer, error, stall, command)
        delete_old_runs(runs)
        delete_old_runs(active)
        output_path = runs / f"{run_id}.txt"
        output_path.write_text(
            f"# exit code: {code}\n# answer\n{answer}\n\n# stdout\n{out}\n\n# stderr\n{err}\n", encoding="utf-8"
        )
        discard(stream)
        if status in ("rate_limit", "model_unavailable"):
            if status == "rate_limit":
                key = pool_key(engine, pool_of(cfg, engine, model))
                until = reset_time(error, time.time()) or time.time() + cfg["cooldown_minutes"] * 60
                told = f"cooldown until {stamp(until)}: {reason}"
            else:
                key, until = model_key(engine, model), time.time() + MODEL_COOLDOWN_HOURS * 3600
                told = f"skipped until {stamp(until)}: {reason}"
            write_cooldowns({**read_cooldowns(), key: {"until": until, "expires": stamp(until), "reason": reason}})
            reason = told
        record(engine, status, reason, duration, str(output_path), model, session, continued)
        return status, reason, answer, output_path, session, command

    if not root and not read_only:
        warnings.append("not a git repository: partial edits cannot be stashed")

    ranks = [only_engine] if only_engine else cfg["routes"][task_type]
    models = {e: model_of(e, command_template(cfg, e, task_type, requested_model, resume)) for e in before_subagent(ranks)}
    needed = (lambda check: check) if resume else (lambda check: for_task(cfg, task_type, check))
    checks = {e: needed(found[models[e]]) for e, found in check_all(cfg, {e: [m] for e, m in models.items()}).items()}
    order = prefer(cfg, ranks, checks)
    first = "first choice for this task type"
    if only_engine:
        first = "resuming conversation" if resume else "engine selected explicitly"
    elif order != ranks:
        first = "chosen to save quota on: " + ", ".join(e for e in checks if order.index(e) > list(checks).index(e))

    may_continue = True
    for engine in order:
        tried = ", ".join(f"{a['engine']} {a['status']}" for a in attempts)
        why = f"fell back after: {tried}" if tried else first
        if engine == SUBAGENT:
            handed = {"engine": SUBAGENT, "status": "handed_over", "reason": why, "duration_s": 0.0}
            log_attempt(task_type, project, title, None, handed, None, parent, bench=bench, titled=titled, task=task, copy_id=copy_id)
            return DELEGATE, {
                "delegate_to": SUBAGENT, "task_type": task_type, "reason": why, "attempts": attempts,
                "stash_refs": stashes, "warnings": warnings, **report(),
                **({"handover": handover_text(unfinished, dirty or ())} if unfinished else {}),
            }
        # An earlier engine may have run for a long time, so its fallback needs a fresh check.
        skip = (needed(precheck(cfg, engine, [models[engine]])[models[engine]]) if any(a["duration_s"] for a in attempts) else checks[engine])[0]
        if skip:
            record(engine, *skip)
            continue

        clean = bool(root) and git(root, "--no-optional-locks", "status", "--porcelain") == ""
        if root and not read_only and not clean and not allow_dirty:
            raise UsageError(f"{root} has uncommitted changes; commit or stash them, or pass --allow-dirty")
        head, before = root and git(root, "rev-parse", "HEAD"), snapshot(root, cwd)
        if not ran:
            start, dirty = before, None if read_only else dirty_files(root, head, before)
        text, note = prompt, cfg["engines"][engine].get("prompt_note", PROMPT_NOTES.get(engine))
        if note and not resume and task_type != SKILL_TASK:
            text = put_before(note, text)
        if unfinished:
            text = put_before(handover_text(unfinished, dirty or ()), text)
        status, reason, answer, output_path, session, command = attempt(engine, text, resume, before)
        if output_path is None:
            continue  # it could not start
        moved = root and git(root, "rev-parse", "HEAD") != head
        if status in ("timeout", "stalled", "denied") and session and may_continue and not moved and "resume_args" in cfg["engines"][engine]:
            may_continue = False
            again = attempt(engine, continuation(status, reason, command), session, before, True)
            status, reason, answer, output_path, session, command = (*again[:3], again[3] or output_path, *again[4:])

        after, ran = snapshot(root, cwd), True
        changes = describe_changes(root, before, after)
        files = None if read_only else changed_files(root, start, after)
        if read_only and changes:
            warnings.append("files in the project changed during this read-only task, check whether that was you")
        if status == "success":
            limit = int(cfg["max_output_chars"])
            note = f"\n[truncated, full output in {output_path}]" if len(answer) > limit else ""
            return OK, {
                "engine_used": engine, "fallback_triggered": several_engines(), "attempts": attempts, "reason": why,
                "output": answer[:limit] + note, "output_path": str(output_path), "files_changed": changes,
                "stash_refs": stashes, "warnings": warnings, "session": session, **report(),
            }
        partial = {} if read_only or not changes else {"partial": True, **({"session": session} if session else {})}
        if root and git(root, "rev-parse", "HEAD") != head:
            return failure(f"{engine} failed after moving HEAD from {head}; inspect {root} before continuing", **partial)
        if allow_dirty and root and not read_only:
            own = changed_files(root, before, after)
            if clean and git(root, "status", "--porcelain") != git(root, "status", "--porcelain", "--ignore-submodules=dirty"):
                own = files = None  # edits inside a submodule, which a snapshot does not contain
                partial = {"partial": True, **({"session": session} if session else {})}
            if own is None:
                return failure(f"{engine} failed and what it changed in {cwd} is unknown, so no other engine ran", **partial)
            if own:
                unfinished.append((engine, status, reason, own))
                left = partial
        elif clean and not read_only:
            if git(root, "status", "--porcelain") == "":
                continue
            message = f"orchestrator: partial {engine} {output_path.stem}"
            git(root, "stash", "push", "-u", "-m", message)
            if git(root, "status", "--porcelain") != "":
                return failure(f"{engine} left partial edits in {root} that could not be stashed", **partial)
            # Worktrees share one stash list, so the newest entry may belong to another run.
            listed = (git(root, "stash", "list", "--format=%H %gs") or "").splitlines()
            commit = next((line.split()[0] for line in listed if line.endswith(message)), None)
            stashes.append({"commit": commit, "message": message})
            files = {}
        elif changes:
            # These may be the user's own edits, so leave them alone. Outside git there is no stash at all.
            return failure(f"{engine} failed and may have left partial edits in {cwd}, so no other engine ran: {changes}", **partial)
    if unfinished:
        return failure(f"all engines failed or were skipped, and {unfinished[-1][0]} left partial edits in {cwd}", **left)
    return failure("all engines failed or were skipped")


def version(binary):
    path = shutil.which(binary)
    if not path:
        return None
    try:
        code, out, err = run([path, "--version"])
    except OSError:
        return "unknown"
    text = (out or err).strip()
    return text.splitlines()[0] if code == 0 and text else "unknown"


def routed_engines(cfg):
    return [engine for engine in cfg["engines"] if any(engine in ranks for ranks in cfg["routes"].values())]


def dry_run(cfg, task_type):
    tasks = [task_type] if task_type else list(cfg["routes"])
    models = {(e, t): model_of(e, command_template(cfg, e, t)) for t in cfg["routes"] for e in cfg["routes"][t] if e != SUBAGENT}
    found = check_all(cfg, {e: list(dict.fromkeys(m for (name, _), m in models.items() if name == e)) for e in routed_engines(cfg)})
    cooldowns = read_cooldowns()
    engines = {}
    for engine, by_model in found.items():
        binary = cfg["engines"][engine]["write"][0]
        notes = {pool_key(engine, pool_of(cfg, engine, m)): note for m, (_, note, _) in by_model.items()}
        until = [c["until"] for key, c in cooldowns.items() if of_engine(key, engine)]
        engines[engine] = {
            "available": any(skip is None for skip, _, _ in by_model.values()), "path": shutil.which(binary), "version": version(binary),
            "quota": next(iter(notes.values())) if len(notes) == 1 else notes,
            "cooldown_until": stamp(max(until)) if until else None,
        }
    routes = {}
    for task in tasks:
        checks = {e: for_task(cfg, task, found[e][models[e, task]]) for e in cfg["routes"][task] if e != SUBAGENT}
        chosen, why = None, []
        for engine in prefer(cfg, cfg["routes"][task], checks):
            skip = None if engine == SUBAGENT else checks[engine][0]
            if not skip:
                chosen = engine
                break
            why.append(f"{engine} skipped: {skip[1]}")
        routes[task] = {
            "chosen": chosen, "reason": "; ".join(why) or "first choice", "ranks": cfg["routes"][task],
            "mode": "read_only" if task in cfg["read_only_task_types"] else "write",
        }
    return {"config": str(ROUTES), "engines": engines, "routes": routes}


def read_log_rows():
    rows = []
    try:
        with open(LOG_DIR / "delegate.log.jsonl", encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    rows.append(row)
    except OSError:
        pass
    return rows


def track_record(rows):
    buckets = {}
    for row in rows:
        if row.get("bench"):
            continue
        engine, task = row.get("engine"), row.get("task_type")
        duration = row.get("duration_s")
        if not isinstance(engine, str) or not engine or not isinstance(task, str) or not task:
            continue
        if isinstance(duration, bool) or not isinstance(duration, (int, float)) or duration <= 0:
            continue
        stats = buckets.setdefault(engine, {}).setdefault(task, {"runs": 0, "failures": 0, "corrections": 0, "durations": []})
        stats["runs"] += 1
        if row.get("status") != "success":
            stats["failures"] += 1
        if row.get("resumed"):
            stats["corrections"] += 1
        stats["durations"].append(float(duration))
    return {
        engine: {
            task: {
                "runs": s["runs"],
                "failures": s["failures"],
                "corrections": s["corrections"],
                "median_duration_s": round(statistics.median(s["durations"]), 1),
            }
            for task, s in tasks.items()
        }
        for engine, tasks in buckets.items()
    }


def typical_durations(rows):
    """How long whole tasks took from start to success, per engine and task type. Corrections with --resume are no whole tasks."""
    times, cut = {}, {}
    for row in rows:
        engine, task, duration, session = (row.get(key) for key in ("engine", "task_type", "duration_s", "session"))
        if row.get("bench") or row.get("resumed") or not isinstance(engine, str) or not isinstance(task, str):
            continue
        if isinstance(duration, bool) or not isinstance(duration, (int, float)) or duration <= 0:
            continue
        if row.get("continued"):
            duration += cut.pop((engine, session), 0)
        if row.get("status") == "success":
            times.setdefault(engine, {}).setdefault(task, []).append(duration)
        elif isinstance(session, str):
            cut[engine, session] = duration
    found = {
        engine: {
            task: {"runs": len(t), "median_s": round(statistics.median(t)), "slow_s": round(statistics.quantiles(t, n=10, method="inclusive")[-1])}
            for task, t in tasks.items() if len(t) >= 3
        }
        for engine, tasks in times.items()
    }
    return {engine: tasks for engine, tasks in found.items() if tasks}


def status_report(cfg):
    rows = read_log_rows()
    installed = {name: bool(shutil.which(cfg["engines"][name]["write"][0])) for name in routed_engines(cfg)}
    left = {}
    for name in filter(installed.get, installed):
        answer = ask_quota(cfg, name)
        for pool in cfg["engines"][name].get("pools") or [None]:
            left[pool_key(name, pool)] = quota(cfg, name, answer, pool)[1]
    return {
        "config": str(ROUTES), "cooldown_file": str(COOLDOWNS), "log_dir": str(LOG_DIR),
        "installed": installed, "quota": left,
        "worktrees": remaining_copies(),
        "cooldowns": read_cooldowns(), "track_record": track_record(rows), "typical_durations": typical_durations(rows), "recent_attempts": rows[-5:],
    }


def short_date(epoch):
    """Format a time the way `claude -p /usage` does, for example "Dec 20, 2:10am". Codex may send None."""
    if epoch is None:
        return ""
    t = datetime.fromtimestamp(epoch)
    minutes = f":{t:%M}" if t.minute else ""
    return f"{t:%b} {t.day}, {t.hour % 12 or 12}{minutes}{'am' if t.hour < 12 else 'pm'}"


def claude_windows():
    """Return the same rows as codex_windows() for the Claude subscription."""
    try:
        # From the home directory, so a project's own hooks and settings do not run.
        # Safe mode, because a user's own skill named "usage" would turn this into a billed prompt.
        out = run([shutil.which("claude"), "--safe-mode", "--no-session-persistence", "-p", "/usage"], Path.home(), 60)[1]
    except OSError:
        return []
    rows = re.findall(r"^Current (session|week)(?: \((.+?)\))?: ([\d.]+)% used(?:.*? resets ([^(\r\n]+))?", out, re.M)
    return [
        (100 - float(used), "5h" if kind == "session" else "week" if model in ("", "all models") else model, reset.strip())
        for kind, model, used, reset in rows
    ]


def quota_rows(text):
    """Turn the tab-separated rows of `agy usage` into the same rows as codex_windows()."""
    rows = []
    for line in text.splitlines():
        cells = [cell.strip() for cell in line.split("\t")]
        if len(cells) < 3 or not re.fullmatch(r"[\d.]+%", cells[2]):
            continue
        group = re.sub(r"\s*models$", "", cells[0], flags=re.I)
        length = "week" if "week" in cells[1].lower() else "5h" if "five hour" in cells[1].lower() else cells[1]
        try:
            reset = short_date(datetime.fromisoformat(cells[3].replace("Z", "+00:00")).timestamp())
        except (IndexError, ValueError):
            reset = ""
        rows.append((float(cells[2][:-1]), f"{group} {length}", reset))
    return sorted(rows, key=lambda row: (row[1].rsplit(" ", 1)[0] != "Gemini", row[1].rsplit(" ", 1)[0], row[1]))


def account_usage(cfg, name):
    """Return (remaining percent, label, reset time) rows, or plain lines if there are no numbers to draw."""
    spec = cfg["engines"].get(name, {})
    if not shutil.which("claude" if name == "claude" else spec["write"][0]):
        return ["not installed"]
    login = "claude auth login" if name == "claude" else spec.get("login_command", f"the {name} login command")
    if name == "claude":
        lines = claude_windows()
    elif probe(cfg, name, "login_check")[0] not in (0, None):
        return [f"not signed in - run: {login}"]
    elif spec.get("quota_protocol") == "codex_app_server":
        lines = [(left, "week" if length == "7d" else length, reset) for left, length, reset in codex_windows(spec, short_date)]
    else:
        code, out = probe(cfg, name, "quota_command")
        lines = quota_rows(out) or [line.rstrip() for line in out.splitlines() if line.strip()] if code == 0 else []
    return lines or [f"could not read usage - if you are signed out, run: {login}"]


def account_names(cfg):
    names = dict.fromkeys(["claude", *cfg["engines"]])
    return {name: {"claude": "Claude", "codex": "Codex", "agy": "Antigravity"}.get(name, name) for name in names}


def usage_report(cfg):
    names = account_names(cfg)
    with ThreadPoolExecutor(len(names)) as pool:
        accounts = list(zip(names.values(), pool.map(lambda name: account_usage(cfg, name), names)))
    width = max((len(line[1]) for _, lines in accounts for line in lines if isinstance(line, tuple)), default=0)
    blocks = []
    for name, lines in accounts:
        block = [name]
        for line in lines:
            if isinstance(line, tuple):
                left, label, reset = line
                bar = ("\u2588" * max(round(left / 5), left > 0)).ljust(20, "\u2591")
                line = f"{label:<{width}}   {bar}  {left:3.0f}% left" + (f"   resets {reset}" if reset else "")
            block.append(f"  {line}")
        blocks.append("\n".join(block))
    return "\n\n".join(blocks)


def clear_cooldown(cfg, engine):
    if engine != "all" and engine not in cfg["engines"]:
        raise UsageError(f"unknown engine '{engine}', expected one of: all, {', '.join(cfg['engines'])}")
    write_cooldowns({k: v for k, v in read_cooldowns().items() if engine != "all" and not of_engine(k, engine)})
    return {"cleared": engine, "cooldowns": read_cooldowns()}


def read_prompt(args):
    try:
        if args.prompt_file:
            text = Path(args.prompt_file).expanduser().read_text(encoding="utf-8-sig")
        elif args.prompt is not None:
            text = args.prompt
        elif sys.stdin.isatty():
            raise UsageError("no prompt: pass --prompt, --prompt-file, or pipe it on stdin")
        else:
            text = sys.stdin.buffer.read().decode("utf-8-sig")
    except (OSError, UnicodeDecodeError) as e:
        raise UsageError(f"cannot read prompt: {e}")
    if not text.strip():
        raise UsageError("the prompt is empty")
    return text


class Parser(argparse.ArgumentParser):
    def error(self, message):  # argparse exits with 2, which already means "use a subagent" here
        raise UsageError(message)


def main(argv=None):
    p = Parser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--task-type", help="one of the routes in routes.json")
    source = p.add_mutually_exclusive_group()
    source.add_argument("--prompt")
    source.add_argument("--prompt-file")
    p.add_argument("--title", help="a few words on the task for the dashboard (default: first line of the prompt)")
    p.add_argument("--cwd", help="project directory (default: current)")
    p.add_argument("--resume", metavar="SESSION_ID", help="continue a conversation from the log")
    p.add_argument("--engine", help="use only this engine, without fallback")
    p.add_argument("--model", help="model to use with --engine")
    p.add_argument("--allow-dirty", action="store_true", help="run a write task although the git tree has changes")
    p.add_argument("--parallel", action="store_true", help="use a detached copy if another run is writing to the project")
    p.add_argument("--apply", metavar="RUN_ID", help="bring a copy's changes back to the project")
    p.add_argument("--dry-run", action="store_true", help="show which engine would be used, without model calls")
    p.add_argument("--status", action="store_true", help="show remaining quota, cooldowns and recent attempts")
    p.add_argument("--usage", action="store_true", help="show the remaining usage of every account as text, uses no quota")
    p.add_argument("--clear-cooldown", metavar="ENGINE|all")
    p.add_argument("--self-test", action="store_true", help="test routing with fake CLIs, uses no quota")
    code = OK
    try:
        args = p.parse_args(argv)
        if args.self_test:
            import selftest
            return selftest.main()
        cfg = load_config()
        if args.apply is not None and any(v is not None and v is not False for k, v in vars(args).items() if k != "apply"):
            raise UsageError("--apply takes only a run id")
        if args.resume is not None and any(v is not None for v in (args.task_type, args.cwd, args.engine, args.model)):
            raise UsageError("--resume cannot be combined with --task-type, --cwd, --engine or --model")
        if args.model is not None and args.engine is None:
            raise UsageError("--model requires --engine")
        if args.engine is not None and (args.engine == SUBAGENT or args.engine not in cfg["engines"]):
            raise UsageError(f"unknown engine '{args.engine}', expected one of: {', '.join(cfg['engines'])}")
        if (args.resume is not None or args.engine is not None) and (args.usage or args.status or args.dry_run or args.clear_cooldown):
            raise UsageError("--resume and --engine are only for running a task")
        if args.task_type and args.task_type not in cfg["routes"]:
            raise UsageError(f"unknown task type '{args.task_type}', expected one of: {', '.join(cfg['routes'])}")
        if args.usage:
            print(usage_report(cfg))
            return OK
        if args.apply is not None:
            result = apply_copy(args.apply)
        elif args.clear_cooldown:
            result = clear_cooldown(cfg, args.clear_cooldown)
        elif args.status:
            result = status_report(cfg)
        elif args.dry_run:
            result = dry_run(cfg, args.task_type)
        else:
            copy_info = None
            if args.resume is not None:
                row = resume_from_log(cfg, args.resume)
                args.engine, args.task_type, args.cwd, args.model = (
                    row["engine"], row["task_type"], row.get("cwd"), row.get("model"),
                )
                if not isinstance(args.cwd, str) or not args.cwd:
                    raise UsageError(f"session '{args.resume}' has no project directory in the log")
                if args.model is not None and not isinstance(args.model, str):
                    raise UsageError(f"session '{args.resume}' has an invalid model in the log")
                if row.get("copy_id"):
                    info = load_copy(row["copy_id"])
                    if info["state"] != "applied":
                        if args.task_type in cfg["read_only_task_types"]:
                            raise UsageError("Cannot resume a write run with a read-only route.")
                        copy_info = info
            if not args.task_type:
                raise UsageError("--task-type is required")
            cwd = Path(args.cwd if args.cwd is not None else ".").expanduser().resolve()
            if not cwd.is_dir():
                raise UsageError(f"--cwd is not a directory: {cwd}")
            prompt, marker = read_prompt(args), None
            import memory
            low = memory.short_of(memory.free()) is not None
            title = ((args.title or "").strip() or prompt.strip()).splitlines()[0][:120]
            if args.task_type not in cfg["read_only_task_types"]:
                root = git(cwd, "rev-parse", "--show-toplevel")
                if args.parallel and not root:
                    raise UsageError("--parallel requires a Git repository for write runs.")
                if not copy_info:
                    marker = claim(root or cwd, optional=args.parallel)
                    if not marker:
                        copy_info = make_copy(cfg, root, title)
                if copy_info:
                    marker = claim(copy_info["worktree"], copy=copy_info)
            try:
                if copy_info:
                    if root != copy_info["root"]:
                        raise UsageError("The session's project has changed. Kept the copy.")
                    if copy_info["state"] == "applying":
                        raise UsageError(f"Recover the interrupted apply first with --apply {copy_info['run_id']}.")
                    check_copy(copy_info)
                    save_copy(copy_info, "running")
                code, result = delegate(cfg, args.task_type, prompt, cwd, args.allow_dirty, title,
                                        args.engine, args.model, args.resume, titled=bool((args.title or "").strip()), copy_info=copy_info)
                if copy_info:
                    if code == OK:
                        try:
                            brought = bring_back(copy_info)
                        except (UsageError, OSError) as e:
                            brought = {"run_id": copy_info["run_id"], "worktree": copy_info["worktree"], "warning": str(e)}
                        if "warning" in brought:
                            result["warnings"].append(brought.pop("warning"))
                        result.update(brought)
                    elif (code == ALL_FAILED and not args.resume and "files_changed_by_run" not in result
                          and remove_unused_copy(copy_info)):
                        discard(copy_record(copy_info["run_id"]))
                    else:
                        result.update(run_id=copy_info["run_id"], worktree=copy_info["worktree"])
                        if code == DELEGATE:
                            result["apply_with"] = f"delegate.py --apply {copy_info['run_id']}"
                        save_copy(copy_info, "failed" if code != DELEGATE else "handed_over")
                done = done_marker(os.environ.get("CLAUDE_CODE_SESSION_ID"))
                if done:
                    done.parent.mkdir(exist_ok=True)
                    done.touch()
            except UsageError as e:
                code, result = USAGE, {"error": str(e)}
                if copy_info:
                    result.update(run_id=copy_info["run_id"], worktree=copy_info["worktree"])
            if low:
                result["memory_low"] = True  # the chat should start nothing else in parallel
            # Not in a finally block: after a kill or a crash the marker has to stay.
            if marker:
                marker.unlink(missing_ok=True)
    except (UsageError, OSError) as e:
        code, result = USAGE, {"error": str(e)}
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return code


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    # Windows looks in the current directory first, so a repo could ship its own codex.cmd.
    # shortcut: Python honours this only from 3.12, so use 3.12+ on Windows in repos you do not trust.
    os.environ[NO_CWD_LOOKUP] = "1"
    # Turn a kill into an exception so run() also stops the engine instead of orphaning it.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    sys.exit(main())

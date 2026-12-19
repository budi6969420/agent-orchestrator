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
NO_CWD_LOOKUP = "NoDefaultCurrentDirectoryInExePath"
MAX_SCAN_FILES = 20000
KEEP_RUNS_DAYS = 30


class UsageError(Exception):
    pass


def env_path(name, default):
    return Path(os.environ.get(name) or default).expanduser()


ROUTES = env_path("ORCH_ROUTES", Path(__file__).resolve().with_name("routes.json"))
COOLDOWNS = env_path("ORCH_COOLDOWNS", "~/.cache/agent-cooldowns.json")
LOG_DIR = env_path("ORCH_LOG_DIR", "~/.cache/agent-orchestrator")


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
    minimums = {key for key in cfg if key.endswith("_min_remaining_pct")}
    for key in sorted(minimums | {"cooldown_minutes", "agy_min_remaining_pct", "timeout_seconds", "max_output_chars"}):
        value = cfg.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
            bad.append(f"{key} must be a non-negative number")
    for key in ("rate_limit_patterns", "auth_error_patterns"):
        if not strings(cfg.get(key)):
            bad.append(f"{key} must be a list of strings")
    engines, routes = cfg.get("engines"), cfg.get("routes")
    if not isinstance(engines, dict) or not isinstance(routes, dict):
        return bad + ["engines and routes must be objects"]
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
        for key in ("quota_command", "login_check"):
            if key in spec and not strings(spec[key]):
                bad.append(f"engine '{name}' {key} must be a command list")
        if spec.get("quota_protocol") not in (None, "codex_app_server"):
            bad.append(f"engine '{name}' has an unknown quota_protocol")
        task_args = spec.get("task_args", {})
        if not isinstance(task_args, dict) or any(t not in routes or not strings(a) for t, a in task_args.items()):
            bad.append(f"engine '{name}' task_args must map existing routes to argument lists")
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
    return bad


# ---------------------------------------------------------------- processes


def child_env():
    return {k: v for k, v in os.environ.items() if k.upper() not in API_KEY_VARS | {NO_CWD_LOOKUP.upper()}}


def kill_tree(proc):
    """Killing only the direct child would leave the real CLI running behind its .cmd or node wrapper."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    proc.wait(10)


def run(argv, cwd=None, timeout=30, stdin_text=None):
    """Return (exit code or None on timeout, stdout, stderr).

    Output goes to files, not pipes, so a leftover grandchild holding a pipe open cannot hang us.
    """
    with tempfile.TemporaryFile() as fin, tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        if stdin_text is not None:
            fin.write(stdin_text.encode("utf-8"))
            fin.seek(0)
        proc = subprocess.Popen(
            argv, cwd=cwd, env=child_env(), stdout=out, stderr=err,
            stdin=subprocess.DEVNULL if stdin_text is None else fin,
            start_new_session=os.name != "nt",
        )
        try:
            code = proc.wait(timeout)
        except subprocess.TimeoutExpired:
            kill_tree(proc)
            code = None
        except BaseException:
            kill_tree(proc)
            raise
        texts = []
        for f in (out, err):
            f.seek(0)
            texts.append(f.read().decode("utf-8", "replace"))
        return (code, *texts)


def build_argv(template, binary, values):
    """Fill placeholders in one pass, so a prompt that contains "{cwd}" stays untouched."""
    argv = [binary] + [re.sub(r"\{(prompt|cwd|outfile)\}", lambda m: values[m[1]], a) for a in template[1:]]
    if binary.lower().endswith((".cmd", ".bat")):
        # cmd.exe cuts arguments at a newline and executes what follows an ampersand.
        unsafe = next((a for a in argv[1:] if re.search(r'[\r\n"%&|<>^]', a)), None)
        if unsafe is not None:
            raise ValueError(
                f"refusing to pass {unsafe[:60]!r} to a .cmd file, cmd.exe would mangle it; "
                "drop {prompt} from the command template to send the prompt on stdin"
            )
    return argv


# ---------------------------------------------------------------- results


def read_result(code, stdout, stderr, outfile_text):
    """Return (failed, answer, error text) from a Codex JSONL stream, an agy envelope, or plain text."""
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
    events = [e for e in events if isinstance(e, dict)]
    failed, answer, errors = code != 0, "" if events else stdout, []
    for event in events:
        if event.get("event") == "result":
            event = event.get("result") or {}
        if "status" in event and "response" in event:
            answer = event["response"] or ""
            if event["status"] != "SUCCESS":
                failed = True
                errors.append(str(event.get("error") or f"status {event['status']}"))
        elif event.get("type") == "turn.failed":
            failed = True
            errors.append(str((event.get("error") or {}).get("message", "turn failed")))
        elif event.get("type") == "error":
            errors.append(str(event.get("message", "")))
    if outfile_text is not None:
        answer = outfile_text
    tail = stderr[-2000:] if events else stderr[-2000:] + "\n" + stdout[-2000:]
    return failed, answer.strip(), "\n".join(dict.fromkeys(errors)) or tail.strip()


def matches(patterns, text):
    # Status codes need digit boundaries, otherwise "429" matches inside a request id.
    return any(
        re.search(rf"(?<!\d){re.escape(p)}(?!\d)" if p.isdigit() else re.escape(p), text, re.I) for p in patterns
    )


def classify(cfg, code, failed, answer, error):
    if code is None:
        return "timeout", f"no result after {cfg['timeout_seconds']}s"
    if failed:
        kind = "other_error"
        if matches(cfg["rate_limit_patterns"], error):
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


def log_attempt(task_type, cwd, attempt, output_path):
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    line = {"time": stamp(), "task_type": task_type, "cwd": str(cwd), **attempt, "output_path": output_path}
    with open(LOG_DIR / "delegate.log.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(line, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------- working tree


def git(root, *args, env=None):
    """Return stripped stdout, or None if git is missing or the command fails."""
    binary = shutil.which("git")
    if not binary:
        return None
    r = subprocess.run([binary, "-C", str(root), *args], capture_output=True, stdin=subprocess.DEVNULL, env=env)
    return r.stdout.decode("utf-8", "replace").strip() if r.returncode == 0 else None


def snapshot(root, cwd):
    """Identify the state of the working tree. None means unknown.

    In git this is a tree hash built in a throwaway index, so edits show up even if the tree was already dirty.
    """
    if root:
        with tempfile.TemporaryDirectory() as tmp:
            index = Path(tmp) / "index"
            real = Path(root) / (git(root, "rev-parse", "--git-path", "index") or "")
            if real.is_file():
                shutil.copy2(real, index)
            env = {**os.environ, "GIT_INDEX_FILE": str(index)}
            return None if git(root, "add", "-A", env=env) is None else git(root, "write-tree", env=env)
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


def claim(tree):
    """Reserve a tree for one write run. A killed run leaves the marker, so its edits are not taken for the user's."""
    marker = LOG_DIR / "running" / hashlib.sha256(str(tree).encode()).hexdigest()[:16]
    marker.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(marker, "x", encoding="utf-8") as f:
            f.write(f"{tree} since {stamp()}")
    except FileExistsError:
        raise UsageError(
            f"another write run on {tree} is active or was interrupted; "
            f"once no engine is running, inspect the tree and delete {marker}"
        )
    return marker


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
        env=child_env(), start_new_session=os.name != "nt",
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


def quota(cfg, engine):
    """Return (remaining percent or None, explanation). Anything unclear counts as unknown."""
    spec = cfg["engines"][engine]
    if "quota_command" not in spec:
        return None, "unknown: no quota command"
    if spec.get("quota_protocol") == "codex_app_server":
        windows = codex_windows(spec, stamp)
        if not windows:
            return None, "unknown: codex did not report its limits"
        return min(windows)[0], ", ".join(
            f"{left:g}% left of {length} limit (resets {reset})" for left, length, reset in windows
        )
    code, out = probe(cfg, engine, "quota_command")
    if code != 0:
        return None, "unknown: quota command " + ("did not finish" if code is None else f"exited {code}")
    pattern = cfg["engines"][engine].get("quota_row_pattern", "")
    rows = [r for r in out.splitlines() if re.search(pattern, r, re.I) and not re.search(r"\bused\b", r, re.I)]
    left = [float(n) for r in rows for n in re.findall(r"(\d+(?:\.\d+)?)\s*%", r)]
    return (min(left), f"{min(left):g}% left") if left else (None, "unknown: no percentage in quota output")


def precheck(cfg, engine):
    """Return ((status, reason) if the engine must be skipped, else None; quota explanation)."""
    cooldown = read_cooldowns().get(engine)
    if cooldown:
        return ("cooldown", f"cooling down until {stamp(cooldown['until'])}"), "not checked"
    binary = cfg["engines"][engine]["write"][0]
    if not shutil.which(binary):
        return ("not_installed", f"'{binary}' is not on PATH"), "not checked"
    # A signed-out agy does not fail: it waits a minute for someone to finish a browser login.
    if probe(cfg, engine, "login_check")[0] not in (0, None):
        return ("auth", "not signed in"), "not checked"
    left, note = quota(cfg, engine)
    minimum = cfg.get(f"{engine}_min_remaining_pct", 0)
    if left is not None and left < minimum:
        return ("low_quota", f"{note}, minimum is {minimum}%"), note
    return None, note


# ---------------------------------------------------------------- commands


def delegate(cfg, task_type, prompt, cwd, allow_dirty):
    read_only = task_type in cfg["read_only_task_types"]
    root = git(cwd, "rev-parse", "--show-toplevel")
    attempts, stashes, warnings = [], [], []

    def record(engine, status, reason, duration=0.0, output_path=None):
        attempts.append({"engine": engine, "status": status, "reason": reason, "duration_s": round(duration, 1)})
        log_attempt(task_type, cwd, attempts[-1], output_path)
        if status == "auth":
            login = cfg["engines"][engine].get("login_command", f"the {engine} login command")
            warnings.append(f"{engine} is not logged in: run `{login}` in a terminal")

    def failure(reason):
        return ALL_FAILED, {
            "engine_used": None, "fallback_triggered": len(attempts) > 1, "attempts": attempts, "reason": reason,
            "output": "", "output_path": None, "files_changed": "", "stash_refs": stashes, "warnings": warnings,
        }

    if not root and not read_only:
        warnings.append("not a git repository: partial edits cannot be stashed")

    for engine in cfg["routes"][task_type]:
        tried = ", ".join(f"{a['engine']} {a['status']}" for a in attempts)
        why = f"fell back after: {tried}" if tried else "first choice for this task type"
        if engine == SUBAGENT:
            return DELEGATE, {
                "delegate_to": SUBAGENT, "task_type": task_type, "reason": why, "attempts": attempts,
                "stash_refs": stashes, "warnings": warnings,
            }
        skip, _ = precheck(cfg, engine)
        if skip:
            record(engine, *skip)
            continue

        clean = bool(root) and git(root, "status", "--porcelain") == ""
        if root and not read_only and not clean and not allow_dirty:
            raise UsageError(f"{root} has uncommitted changes; commit or stash them, or pass --allow-dirty")
        head, before = root and git(root, "rev-parse", "HEAD"), snapshot(root, cwd)
        spec = cfg["engines"][engine]
        template = spec["read_only" if read_only else "write"] + spec.get("task_args", {}).get(task_type, [])
        started = time.time()
        with tempfile.TemporaryDirectory(prefix="orch-") as tmp:
            outfile = Path(tmp) / "answer.txt"
            values = {"prompt": prompt, "cwd": str(cwd), "outfile": str(outfile)}
            on_stdin = not any("{prompt}" in a for a in template)
            try:
                argv = build_argv(template, shutil.which(template[0]), values)
                code, out, err = run(argv, cwd, cfg["timeout_seconds"], prompt if on_stdin else None)
            except (OSError, ValueError) as e:
                record(engine, "other_error", f"could not start: {e}")
                continue
            answer_text = None
            if any("{outfile}" in a for a in template):
                answer_text = outfile.read_text(encoding="utf-8", errors="replace") if outfile.exists() else ""
        duration = time.time() - started

        failed, answer, error = read_result(code, out, err, answer_text)
        status, reason = classify(cfg, code, failed, answer, error)
        runs = LOG_DIR / "runs"
        runs.mkdir(parents=True, exist_ok=True)
        for old in runs.glob("*.txt"):
            if old.stat().st_mtime < time.time() - KEEP_RUNS_DAYS * 86400:
                old.unlink()
        output_path = runs / f"{datetime.now():%Y%m%d-%H%M%S-%f}-{engine}.txt"
        output_path.write_text(
            f"# exit code: {code}\n# answer\n{answer}\n\n# stdout\n{out}\n\n# stderr\n{err}\n", encoding="utf-8"
        )
        if status == "rate_limit":
            until = reset_time(error, time.time()) or time.time() + cfg["cooldown_minutes"] * 60
            write_cooldowns({**read_cooldowns(), engine: {"until": until, "expires": stamp(until), "reason": reason}})
            reason = f"cooldown until {stamp(until)}: {reason}"
        record(engine, status, reason, duration, str(output_path))

        changes = describe_changes(root, before, snapshot(root, cwd))
        if status == "success":
            limit = int(cfg["max_output_chars"])
            note = f"\n[truncated, full output in {output_path}]" if len(answer) > limit else ""
            return OK, {
                "engine_used": engine, "fallback_triggered": len(attempts) > 1, "attempts": attempts, "reason": why,
                "output": answer[:limit] + note, "output_path": str(output_path), "files_changed": changes,
                "stash_refs": stashes, "warnings": warnings,
            }
        if root and git(root, "rev-parse", "HEAD") != head:
            return failure(f"{engine} failed after moving HEAD from {head}; inspect {root} before continuing")
        if clean and not read_only:
            if git(root, "status", "--porcelain") == "":
                continue
            message = f"orchestrator: partial {engine} {stamp()}"
            git(root, "stash", "push", "-u", "-m", message)
            if git(root, "status", "--porcelain") != "":
                return failure(f"{engine} left partial edits in {root} that could not be stashed")
            stashes.append({"commit": git(root, "rev-parse", "stash@{0}"), "message": message})
        elif changes:
            # These may be the user's own edits, so leave them alone. Outside git there is no stash at all.
            return failure(f"{engine} failed and may have left partial edits in {cwd}, so no other engine ran: {changes}")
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
    checks = {engine: precheck(cfg, engine) for engine in routed_engines(cfg)}
    cooling = read_cooldowns()
    engines = {}
    for engine, (skip, note) in checks.items():
        binary = cfg["engines"][engine]["write"][0]
        engines[engine] = {
            "available": skip is None, "path": shutil.which(binary), "version": version(binary), "quota": note,
            "cooldown_until": stamp(cooling[engine]["until"]) if engine in cooling else None,
        }
    routes = {}
    for task in [task_type] if task_type else cfg["routes"]:
        chosen, why = None, []
        for engine in cfg["routes"][task]:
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


def status_report(cfg):
    try:
        recent = (LOG_DIR / "delegate.log.jsonl").read_text(encoding="utf-8").splitlines()[-5:]
    except OSError:
        recent = []
    installed = {name: bool(shutil.which(cfg["engines"][name]["write"][0])) for name in routed_engines(cfg)}
    return {
        "config": str(ROUTES), "cooldown_file": str(COOLDOWNS), "log_dir": str(LOG_DIR),
        "installed": installed, "quota": {name: quota(cfg, name)[1] for name, found in installed.items() if found},
        "cooldowns": read_cooldowns(), "recent_attempts": [json.loads(line) for line in recent],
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
        out = run([shutil.which("claude"), "--safe-mode", "-p", "/usage"], Path.home(), 60)[1]
    except OSError:
        return []
    rows = re.findall(r"^Current (session|week)(?: \((.+?)\))?: ([\d.]+)% used(?:.*? resets ([^(\r\n]+))?", out, re.M)
    return [
        (100 - float(used), "5h" if kind == "session" else "week" if model in ("", "all models") else model, reset.strip())
        for kind, model, used, reset in rows
    ]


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
        lines = [line.rstrip() for line in out.splitlines() if line.strip()] if code == 0 else []
    return lines or [f"could not read usage - if you are signed out, run: {login}"]


def usage_report(cfg):
    accounts = list(dict.fromkeys(["claude", *cfg["engines"]]))
    with ThreadPoolExecutor(len(accounts)) as pool:
        usage = list(pool.map(lambda name: account_usage(cfg, name), accounts))
    width = max((len(line[1]) for lines in usage for line in lines if isinstance(line, tuple)), default=0)
    blocks = []
    for name, lines in zip(accounts, usage):
        block = [{"claude": "Claude", "codex": "Codex", "agy": "Antigravity"}.get(name, name)]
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
    write_cooldowns({k: v for k, v in read_cooldowns().items() if engine != "all" and k != engine})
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
    p.add_argument("--cwd", default=".", help="project directory (default: current)")
    p.add_argument("--allow-dirty", action="store_true", help="run a write task although the git tree has changes")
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
        if args.task_type and args.task_type not in cfg["routes"]:
            raise UsageError(f"unknown task type '{args.task_type}', expected one of: {', '.join(cfg['routes'])}")
        if args.usage:
            print(usage_report(cfg))
            return OK
        if args.clear_cooldown:
            result = clear_cooldown(cfg, args.clear_cooldown)
        elif args.status:
            result = status_report(cfg)
        elif args.dry_run:
            result = dry_run(cfg, args.task_type)
        else:
            if not args.task_type:
                raise UsageError("--task-type is required")
            cwd = Path(args.cwd).expanduser().resolve()
            if not cwd.is_dir():
                raise UsageError(f"--cwd is not a directory: {cwd}")
            prompt, marker = read_prompt(args), None
            if args.task_type not in cfg["read_only_task_types"]:
                marker = claim(git(cwd, "rev-parse", "--show-toplevel") or cwd)
            try:
                code, result = delegate(cfg, args.task_type, prompt, cwd, args.allow_dirty)
            except UsageError as e:
                code, result = USAGE, {"error": str(e)}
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

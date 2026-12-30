"""Zero-quota tests for delegate.py. Fake `codex`, `agy` and `claude` commands are put first on PATH."""
import ast
import datetime as dt
import http.client
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

import bench
import cost
import dashboard
import delegate as d
import done
import memory
import phone
import projects
import share

HERE = Path(__file__).resolve().parent
STUB = r'''
import os, sys, time  # the rest only where it is needed, because this starts hundreds of times
name, args = sys.argv[1], sys.argv[2:]
mode = os.environ.get("STUB_" + name.upper(), "ok")
if args == ["--version"]:
    print(name, "0.0-stub"); sys.exit()
if args == ["login", "--status"]:
    sys.exit(mode == "auth")
if args == ["app-server"]:
    used = os.environ.get("STUB_CODEX_USED")
    if used: import json
    for line in sys.stdin:
        if used and json.loads(line).get("id") == 2:
            window = {"usedPercent": int(used), "windowDurationMins": 10080, "resetsAt": 1800000000}
            print(json.dumps({"id": 2, "result": {"rateLimits": {"primary": None, "secondary": window}}}), flush=True)
        if not used: sys.exit()
    sys.exit()
if args == ["usage"]:
    print(os.environ.get("STUB_USAGE", "")); sys.exit()
import json, pathlib
if name == "claude":
    assert "ANTHROPIC_API_KEY" not in os.environ
    if "--json-schema" in args:
        i = args.index("--system-prompt-file")
        assert args[:7] == ["--safe-mode", "--no-session-persistence", "-p", "--model", "sonnet", "--tools", ""]
        assert pathlib.Path(args[i + 1]).is_file() and json.loads(args[args.index("--json-schema") + 1])["type"] == "object"
        if os.environ.get("STUB_LEARN_IN"):
            pathlib.Path(os.environ["STUB_LEARN_IN"]).write_bytes(sys.stdin.buffer.read())
        if os.environ.get("STUB_LEARN_TASTE"):  # somebody edits the file meanwhile
            pathlib.Path(os.environ["ORCH_TASTE"]).write_text(os.environ["STUB_LEARN_TASTE"])
        if mode == "fail":
            sys.stderr.write("claude failed"); sys.exit(1)
        out = {"type": "result", "is_error": False, "structured_output": json.loads(os.environ["STUB_CLAUDE"])}
        sys.stdout.buffer.write(json.dumps(out).encode()); sys.exit()
    assert args == ["--safe-mode", "--no-session-persistence", "-p", "/usage"]
    sys.stdout.buffer.write(os.environ["STUB_CLAUDE"].encode()); sys.exit()
prompt = args[args.index("-p") + 1] if "-p" in args else sys.stdin.buffer.read().decode()
answer, error, code = "done", "", 0
if mode == "quota_word": answer = "I fixed the quota check, it returned 429 and rate limit errors"
if mode == "echo":
    keys = [k for k in os.environ if k in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY")]
    answer = json.dumps({"prompt": prompt, "args": args, "keys": keys})
if mode == "long": answer = "x" * 9000
if mode == "rate": error, code = "You've hit your usage limit. Try again in 2 hours 30 minutes.", 1
if mode == "429": error, code = "HTTP 429", 1
if mode == "auth": error, code = "401 Unauthorized", 1
if mode == "envelope_error": error = "RESOURCE_EXHAUSTED"
if mode in ("empty", "denied"): answer = ""
if mode == "wait_write":
    end = time.time() + 20
    while time.time() < end and not pathlib.Path(__file__).with_name("second").exists(): time.sleep(0.1)
if mode in ("write", "wait_write"): pathlib.Path("new.txt").write_text("new")
if mode == "copy":
    p = pathlib.Path
    assert "unfinished work" in prompt and "ignored files" in prompt
    assert p("a.txt").read_text() == "unstaged" and p("started.txt").is_file()
    assert not p(".env").exists() and not p("node_modules").exists()
    p("a.txt").unlink()
    p("neu ä.txt").write_bytes(b"new\r\n")
    p("data.bin").write_bytes(b"\x00\xff\x01")
    p("lines.txt").write_bytes(b"one\r\ntwo\r\nthree\r\nlast\r\n")
if mode == "bench": pathlib.Path("saw_hidden.txt").write_text(str(pathlib.Path("check_task.py").exists()))
if mode == "partial":
    pathlib.Path("partial.txt").write_text("half")
    error, code = "boom, request id 1429401", 1
if mode in ("nested", "nested_and_outer"):
    pathlib.Path("sub/x.txt").write_text("half")
    if mode != "nested": pathlib.Path("partial.txt").write_text("half")
    error, code = "boom", 1
if mode == "sleep":
    pathlib.Path("started.txt").write_text(str(os.getpid()))
    end = time.time() + 14
    while time.time() < end and not pathlib.Path(__file__).with_name("go").exists(): time.sleep(0.1)
    pathlib.Path("survived.txt").write_text("the timeout did not kill me")
again = "--conversation" in args
if mode == "hang" or mode == "hang_once" and not again:
    step = {"conversation_id": "agy-session", "step_index": 1, "state": "ACTIVE", "step_type": "tool", "tool_name": "run_command",
            "tool_info": {"parameters": {"CommandLine": 'npm test && "x"'}}}
    print(json.dumps({"event": "init", "conversation_id": "agy-session", "init": {"model": "stub"}}))
    print(json.dumps({"event": "step_update", "step_update": step}), flush=True)
    time.sleep(60)
if mode == "denied_once":
    mode, answer = ("ok", "done after: " + prompt) if again else ("denied", "")
if mode == "hang_once": answer = "done after: " + prompt
if mode == "unsupported": error, code = "The 'gpt-x' model is not supported when using Codex with a ChatGPT account.", 1
if name == "codex":
    print(json.dumps({"type": "thread.started", "thread_id": "codex-session"}))
    if error:
        print(json.dumps({"type": "turn.failed", "error": {"message": error}}))
    else:
        pathlib.Path(args[args.index("--output-last-message") + 1]).write_text(answer)
        print(json.dumps({"type": "turn.completed"}))
else:
    print(json.dumps({"event": "init", "init": {"model": "stub", "conversation_id": "agy-session"}}))
    print(json.dumps({"event": "result", "result": {"status": "ERROR" if error else "SUCCESS", "response": "" if error else answer, "error": error,
                      "conversation_id": "agy-session",
                      "denied_actions": [{"action": "command"}] if mode == "denied" else []}}))
sys.exit(code)
'''
WARM = r"""
import io, json, os, runpy, sys, tempfile, traceback
sys.path.insert(0, sys.argv[1])
here, jobs, answers = sys.argv[1], sys.stdin, sys.stdout
for line in jobs:
    job = json.loads(line)
    for name in [n for n, m in sys.modules.items() if os.path.dirname(getattr(m, "__file__", None) or "") == here]:
        del sys.modules[name]  # our own files read the environment when they are imported
    os.environ.clear()
    os.environ.update(job["env"])
    tempfile.tempdir = None
    sys.argv = job["argv"]
    out, err = io.BytesIO(), io.BytesIO()
    sys.stdin = io.TextIOWrapper(io.BytesIO(job["stdin"].encode()), encoding="utf-8")
    sys.stdout, sys.stderr = io.TextIOWrapper(out), io.TextIOWrapper(err)
    code = 0
    try:
        runpy.run_path(job["argv"][0], run_name="__main__")
    except SystemExit as e:
        code = 1 if isinstance(e.code, str) else e.code or 0
        if code != e.code and e.code: print(e.code, file=sys.stderr)
    except BaseException:
        traceback.print_exc()
        code = 1
    sys.stdout.flush(), sys.stderr.flush()
    answers.write(json.dumps([code, out.getvalue().decode("utf-8"), err.getvalue().decode("utf-8")]) + "\n")
    answers.flush()
"""
_warm, _warm_all = threading.local(), []


class Ran(NamedTuple):
    returncode: int
    stdout: str
    stderr: str


def run_warm(script, *args, env, stdin=""):
    """Run one of our scripts from its first line like a new process, in an interpreter that already loaded the standard library.

    That start takes longer than most of the scripts.
    """
    worker = getattr(_warm, "worker", None)
    if not worker or worker.poll() is not None:
        worker = _warm.worker = subprocess.Popen(
            [sys.executable, "-c", WARM, str(HERE)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8", creationflags=d.NO_WINDOW)
        _warm_all.append(worker)
    timer = threading.Timer(180, d.kill_tree, [worker])  # a hang must fail one test, not stop them all
    timer.start()
    try:
        worker.stdin.write(json.dumps({"argv": [str(HERE / script), *args], "env": env, "stdin": stdin}) + "\n")
        worker.stdin.flush()
        line = worker.stdout.readline()
    finally:
        timer.cancel()
    assert line, f"{script} did not finish: {args}"
    return Ran(*json.loads(line))


CODEX_FIRST, AGY_FIRST = ["codex", "agy"], ["agy", "codex"]
WRITE, REVIEW, SMALL = "windows_or_test_and_debug", "code_review_second_opinion", "fast_boilerplate_or_small_edit"


class Sandbox:
    """A temp dir with stub CLIs, an empty project, and its own config, cooldown file and logs.

    On Windows the .cmd answers the usual checks before each run itself, which saves starting Python for them.
    """

    def __init__(self, tmp):
        self.tmp = Path(tmp)
        self.bin, self.cwd = self.tmp / "bin", self.tmp / "project"
        self.cooldowns, self.logs = self.tmp / "cooldowns.json", self.tmp / "logs"
        self.claude = self.tmp / "claude"
        self.home = self.tmp / "home"
        self.taste = self.claude / "orchestrator" / "taste.md"
        self.bin.mkdir()
        self.cwd.mkdir()
        self.home.mkdir()
        (self.bin / "stub.py").write_text(STUB, encoding="utf-8")
        for name in (*CODEX_FIRST, "claude"):
            if os.name == "nt":
                (self.bin / f"{name}.cmd").write_text(
                    f'@if "%~1"=="login" if not defined STUB_{name.upper()}_AUTH exit /b 0\n'
                    '@if "%~1"=="usage" if not defined STUB_USAGE exit /b 0\n'
                    '@if "%~1"=="app-server" if not defined STUB_CODEX_USED exit /b 0\n'
                    f'@"{sys.executable}" -I -S "%~dp0stub.py" {name} %*\n')
            else:
                script = self.bin / name
                script.write_text(f'#!/bin/sh\n"{sys.executable}" -I -S "{self.bin}/stub.py" {name} "$@"\n')
                script.chmod(0o755)
        self.env = {
            **os.environ, "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "ORCH_ROUTES": str(self.tmp / "routes.json"), "ORCH_COOLDOWNS": str(self.cooldowns),
            "ORCH_LOG_DIR": str(self.logs), "ORCH_TASTE": str(self.taste), "CLAUDE_CONFIG_DIR": str(self.claude),
            "HOME": str(self.home), "USERPROFILE": str(self.home), "CODEX_HOME": str(self.home / ".codex"),
            "OPENAI_API_KEY": "x", "ANTHROPIC_API_KEY": "x",
            "CLAUDE_CODE_SESSION_ID": "chat-1",
            **dict.fromkeys(("TMPDIR", "TEMP", "TMP"), str(self.tmp)),
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
        }

    def git(self, *args):
        command = ["git", "-C", str(self.cwd), "-c", "commit.gpgsign=false", *args]
        return subprocess.run(command, capture_output=True, text=True, check=True, env=self.env, creationflags=d.NO_WINDOW).stdout.strip()

    def repo(self):
        self.git("init", "-q")
        (self.cwd / "a.txt").write_text("a")
        self.git("add", "-A")
        self.git("commit", "-qm", "init")

    def stub_env(self, codex="ok", agy="ok", usage="", codex_used="", claude=""):
        optional = {"STUB_USAGE": usage, "STUB_CODEX_USED": codex_used, "STUB_CODEX_AUTH": codex == "auth" and "1", "STUB_AGY_AUTH": agy == "auth" and "1"}
        return {**self.env, "STUB_CODEX": codex, "STUB_AGY": agy, "STUB_CLAUDE": claude, **{k: v for k, v in optional.items() if v}}

    def let_go(self):
        """Let an engine in "sleep" mode finish now."""
        (self.bin / "go").touch()

    def run(self, *args, prompt="hi", **options):
        code, out, err = run_warm("delegate.py", *self.prepare(*args, **options), env=self.run_env, stdin=prompt)
        try:
            return code, json.loads(out)
        except ValueError:
            raise AssertionError(f"no JSON on stdout: {out!r} {err[-800:]}")

    def start(self, *args, **options):
        """Run delegate.py in a process of its own."""
        return subprocess.Popen(
            [sys.executable, str(HERE / "delegate.py"), *self.prepare(*args, **options)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=self.run_env, creationflags=d.NO_WINDOW,
        )

    def prepare(self, *args, codex="ok", agy="ok", ranks=CODEX_FIRST, task=WRITE, timeout=30, edit=None, usage="", codex_used="", claude=""):
        cfg = json.loads((HERE / "routes.json").read_text(encoding="utf-8-sig"))
        cfg.update(timeout_seconds=timeout, max_output_chars=6000, cooldown_minutes=60, agy_min_remaining_pct=10, codex_min_remaining_pct=5)
        cfg["routes"][task] = ranks
        if edit:
            edit(cfg)
        Path(self.env["ORCH_ROUTES"]).write_text(json.dumps(cfg), encoding="utf-8")
        self.run_env = self.stub_env(codex, agy, usage, codex_used, claude)
        return args or ("--task-type", task, "--cwd", str(self.cwd))

    def cooldown_left(self):
        return json.loads(self.cooldowns.read_text())["codex"]["until"] - time.time()


def wait_for(found):
    end = time.time() + 40
    while not found():
        assert time.time() < end, "timed out"
        time.sleep(0.2)


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return str(probe.getsockname()[1])


def answers(port):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=5) as r:
            return r.read()
    except OSError:
        return False


def statuses(result):
    return [a["status"] for a in result["attempts"]]


def first_choice_succeeds(s):
    code, r = s.run()
    assert (code, r["engine_used"], r["fallback_triggered"], r["output"]) == (0, "codex", False, "done"), r
    assert Path(r["output_path"]).is_file(), r
    line = json.loads((s.logs / "delegate.log.jsonl").read_text())
    assert line["parent"] == "chat-1" and line["session"] == r["session"] == "codex-session", line


def rate_limit_cools_down_and_falls_back(s):
    code, r = s.run(codex="429")
    assert (code, r["engine_used"], statuses(r)) == (0, "agy", ["rate_limit", "success"]), r
    tasks = [json.loads(line)["task"] for line in (s.logs / "delegate.log.jsonl").read_text().splitlines()]
    assert len(tasks) == 2 and tasks[0] and tasks[0] == tasks[1], "both attempts are one task"
    assert 3500 < s.cooldown_left() <= 3600, s.cooldown_left()
    assert statuses(s.run()[1]) == ["cooldown", "success"]
    assert s.run("--clear-cooldown", "all")[1]["cooldowns"] == {}
    assert statuses(s.run()[1]) == ["success"]


def rate_limit_uses_the_stated_reset_time(s):
    s.run(codex="rate")
    assert 8900 < s.cooldown_left() <= 9000, s.cooldown_left()


def reset_time_formats(s):
    now = datetime(2026, 3, 5, 14, 0).timestamp()
    for text, expected in {
        "or try again at 3:30 PM.": 5400,
        "try again at 1:00 PM.": 23 * 3600,
        "try again at Mar 7th, 2026 2:00 PM.": 2 * 86400,
        "Your quota will reset after 1h2m3s.": 3723,
        "try again in 3 days 4 hours": 3 * 86400 + 4 * 3600,
        '"resets_in_seconds":90,': 90,
        f'"resets_at": {int(now) + 500}': 500,
        "Retry-After: 120": 120,
        "quota resets at " + datetime.fromtimestamp(now + 600).astimezone().isoformat(): 600,
        "try again later": None,
    }.items():
        got = d.reset_time(text, now)
        assert (got if got is None else round(got - now)) == expected, (text, got and got - now)


def auth_error_has_no_cooldown(s):
    code, r = s.run(codex="auth")
    assert (code, statuses(r)) == (0, ["auth", "success"]), r
    assert not s.cooldowns.exists() and "codex login" in r["warnings"][-1], r


def signed_out_agy_is_skipped_before_it_runs(s):
    code, r = s.run(agy="auth", ranks=AGY_FIRST)
    assert (code, statuses(r)) == (0, ["auth", "success"]) and r["attempts"][0]["duration_s"] == 0, r
    assert "agy login" in r["warnings"][-1], r
    assert all(json.loads(line)["parent"] == "chat-1" for line in (s.logs / "delegate.log.jsonl").read_text().splitlines())


def timeout_kills_the_process_tree(s):
    _, r = s.run(codex="sleep", timeout=6, ranks=["codex"])
    assert statuses(r) == ["timeout"] and not s.cooldowns.exists(), r
    wait_for(lambda: not dashboard.alive(int((s.cwd / "started.txt").read_text())))
    s.let_go()
    time.sleep(1)
    assert not (s.cwd / "survived.txt").exists(), "the engine kept running after the timeout"


def empty_output_is_a_failure(s):
    code, r = s.run(codex="empty")
    assert (code, statuses(r)) == (0, ["empty_output", "success"]) and not s.cooldowns.exists(), r


def answer_mentioning_quota_is_a_success(s):
    code, r = s.run(codex="quota_word")
    assert (code, statuses(r)) == (0, ["success"]) and not s.cooldowns.exists(), r


def error_envelope_with_exit_0_is_a_failure(s):
    _, r = s.run(agy="envelope_error", ranks=AGY_FIRST)
    assert statuses(r) == ["rate_limit", "success"], r


def denied_command_is_not_a_success(s):
    _, r = s.run(agy="denied", ranks=AGY_FIRST)
    assert statuses(r) == ["denied", "denied", "success"] and "not allowed to use: command" in r["attempts"][0]["reason"], r
    assert [a.get("continued", False) for a in r["attempts"]] == [False, True, False], "one continuation, then the next engine"


def cut_off_run_is_continued_once(s):
    def short_silence(cfg):
        cfg["engines"]["agy"]["stall_seconds"] = 2

    code, r = s.run(agy="denied_once", ranks=AGY_FIRST)
    assert (code, statuses(r), r["fallback_triggered"]) == (0, ["denied", "success"], False), r
    assert "Do not try that command again" in r["output"] and "Continue from where you are" in r["output"] and "hi" != r["output"], r
    code, r = s.run(agy="hang_once", ranks=AGY_FIRST, edit=short_silence)
    assert (code, statuses(r), r["session"]) == (0, ["stalled", "success"], "agy-session"), r
    assert r["attempts"][0]["reason"] == 'no sign of life for 2s, it was running: npm test && "x"', r
    assert "This command never came back: npm test" in r["output"] and "in the foreground" in r["output"], r


def second_cut_ends_the_run(s):
    code, r = s.run(agy="hang", ranks=["agy"], timeout=4)
    assert (code, statuses(r)) == (3, ["timeout", "timeout"]) and "partial" not in r, r
    rows = [json.loads(line) for line in (s.logs / "delegate.log.jsonl").read_text().splitlines()]
    assert [row.get("continued", False) for row in rows] == [False, True] and not any("resumed" in row for row in rows), rows
    assert all(row["session"] == "agy-session" for row in rows) and not list((s.logs / "running").iterdir()), rows


def a_limit_only_stops_its_own_pool(s):
    def models(cfg):
        cfg["save_below_pct"] = 0
        cfg["engines"]["agy"]["task_args"] = {WRITE: ["--model", "claude-x"], SMALL: ["--model", "gemini-x"]}

    cfg = json.loads((HERE / "routes.json").read_text(encoding="utf-8"))
    models(cfg)
    rows = 0, "Gemini Models\tWeekly\t50%\nClaude and GPT models\tWeekly\t0%"
    left = {m: d.quota(cfg, "agy", rows, d.pool_of(cfg, "agy", m))[0] for m in ("claude-x", "gpt-x", "gemini-x", None)}
    assert left == {"claude-x": 0, "gpt-x": 0, "gemini-x": 50, None: 50}, left
    assert statuses(s.run(ranks=AGY_FIRST, edit=models, agy="envelope_error")[1]) == ["rate_limit", "success"]
    assert list(json.loads(s.cooldowns.read_text())) == ["agy:claude-gpt"]
    assert s.run(ranks=AGY_FIRST, edit=models, task=SMALL)[1]["engine_used"] == "agy", "Gemini has its own limit"
    r = s.run("--dry-run", ranks=AGY_FIRST, edit=models)[1]
    assert r["engines"]["agy"]["available"] and r["routes"][WRITE]["chosen"] == "codex", r
    assert s.run("--clear-cooldown", "agy")[1]["cooldowns"] == {}
    old = {"agy": {"until": time.time() + 99}}
    assert d.cooling(old, cfg, "agy", "gemini-x")[0] == d.cooling(old, cfg, "agy", "claude-x")[0] == "cooldown", "an older file stops all of agy"
    for bad in ([{"name": "a"}], {"name": "a"}, [{"name": "a:b", "model": "x", "quota_row_pattern": "x"}], [{"name": "a", "model": "(", "quota_row_pattern": "x"}]):
        cfg["engines"]["agy"]["pools"] = bad
        assert len(d.config_problems(cfg)) == 1, bad
    del cfg["engines"]["agy"]["pools"]
    assert d.pool_key("agy", d.pool_of(cfg, "agy", "claude-x")) == "agy" and not d.config_problems(cfg)


def a_model_the_account_cannot_use_is_skipped(s):
    def pinned(cfg):
        cfg["engines"]["codex"]["task_args"] = {WRITE: ["-m", "gpt-x"]}

    r = s.run(codex="unsupported", edit=pinned)[1]
    assert statuses(r) == ["model_unavailable", "success"] and "not supported" in r["attempts"][0]["reason"], r
    assert 21500 < json.loads(s.cooldowns.read_text())["codex:model=gpt-x"]["until"] - time.time() <= 21600
    r = s.run(edit=pinned)[1]
    assert statuses(r) == ["model_unavailable", "success"] and "cannot use the model gpt-x" in r["attempts"][0]["reason"], r
    assert r["attempts"][0]["duration_s"] == 0 and s.run(task=REVIEW)[1]["engine_used"] == "codex", "other models still work"
    s.cooldowns.unlink()
    assert statuses(s.run(codex="unsupported", edit=lambda c: (pinned(c), c.pop("model_error_patterns")))[1]) == ["other_error", "success"]


def nothing_opens_a_window(s):
    """Without a console of its own, Windows opens one for every program that is started without this flag."""
    starters, allowed = {"run", "Popen", "call", "check_call", "check_output"}, 0
    for path in HERE.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            owner = getattr(node.func.value, "id", None)
            assert (owner, node.func.attr) not in (("os", "system"), ("os", "popen")), (path.name, node.lineno)
            if owner != "subprocess" or node.func.attr not in starters:
                continue
            flags = [ast.unparse(k.value) for k in node.keywords if k.arg == "creationflags"]
            if flags == ["subprocess.CREATE_NEW_CONSOLE"] and path.name == "dashboard.py":
                allowed += 1  # New task opens its window on purpose
            else:
                assert flags in (["NO_WINDOW"], ["d.NO_WINDOW"]), (path.name, node.lineno)
    assert allowed == 1 and (os.name != "nt" or d.NO_WINDOW == 0x08000000)


def engine_that_runs_low_goes_last(s):
    assert s.run(codex_used="80")[1]["engine_used"] == "agy"
    assert s.run(codex_used="70")[1]["engine_used"] == "codex"
    assert s.run(codex_used="80", usage="Gemini 20% left")[1]["engine_used"] == "codex", "both low keeps the order"
    r = s.run(codex_used="80", agy="auth")[1]
    assert (r["engine_used"], r["fallback_triggered"]) == ("codex", False), "a signed-out engine is no reason to move"
    assert s.run(edit=lambda cfg: cfg.update(save_below_pct="25"))[0] == 4
    code, r = s.run(codex_used="80", ranks=["codex", d.SUBAGENT])
    assert (code, r["engine_used"]) == (0, "codex"), "a low engine still goes before the subagent"


def subagent_handover_is_logged(s):
    s.run("--task-type", WRITE, "--cwd", str(s.cwd), "--title", "Fix it", ranks=[d.SUBAGENT])
    line = json.loads((s.logs / "delegate.log.jsonl").read_text())
    assert (line["engine"], line["status"], line["title"]) == (d.SUBAGENT, "handed_over", "Fix it"), line
    assert line["parent"] == "chat-1"
    s.env["CLAUDE_CODE_SESSION_ID"] = "../chat-1"
    s.run(ranks=[d.SUBAGENT])
    assert json.loads((s.logs / "delegate.log.jsonl").read_text().splitlines()[-1])["parent"] is None


def changes_during_a_review_are_reported(s):
    s.repo()
    assert "read-only" in s.run(codex="write", task=REVIEW)[1]["warnings"][-1]
    assert s.run(task=REVIEW)[1]["warnings"] == []


def blank_title_falls_back_to_the_prompt(s):
    s.run("--task-type", WRITE, "--cwd", str(s.cwd), "--title", " ", prompt="First line\nsecond")
    s.run("--task-type", WRITE, "--cwd", str(s.cwd), "--title", "Mine", prompt="First line\nsecond")
    rows = [json.loads(line) for line in (s.logs / "delegate.log.jsonl").read_text().splitlines()]
    assert [(r["title"], r["titled"]) for r in rows] == [("First line", False), ("Mine", True)], rows


STOPS = r"""
import json, sys
sys.path.insert(0, sys.argv[1])
import delegate, done
got = []
for event, delegated in json.load(sys.stdin):
    marker = delegate.done_marker(event["session_id"])
    if delegated: marker.touch()
    got.append([done.finished(event), bool(marker and marker.exists())])
print(json.dumps(got))
"""


def stops(s, *steps):
    """Run the end of a turn for every (event, whether the chat delegated just before). Returns [plays, marker left] for each."""
    r = subprocess.run([sys.executable, "-c", STOPS, str(HERE)], input=json.dumps(steps), capture_output=True, text=True, env=s.env, creationflags=d.NO_WINDOW)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def sound_waits_for_the_last_agent(s):
    s.run()
    assert (s.logs / "done" / "chat-1").exists()

    def stop(session, *tasks):
        return {"session_id": session, "background_tasks": tasks}, False

    assert stops(
        s, stop("chat-1", {"type": "shell", "status": "running", "command": "python3 ~/.claude/orchestrator/delegate.py --x"}),
        stop("chat-1", {"type": "subagent", "status": "running"}), stop("chat-2"), stop("../chat-1"),
        stop("chat-1", {"type": "shell", "status": "running", "command": "npm run dev"}), stop("chat-1"),
    ) == [[False, True], [False, True], [False, False], [False, False], [True, False], [False, False]], "it must play once per task"


def sound_plays_once_per_request(s):
    done_folder = s.logs / "done"
    done_folder.mkdir(parents=True)
    old = done_folder / "gone.announced"
    old.write_text("x")
    os.utime(old, (time.time() - 40 * 86400,) * 2)

    def entry(ago, content="Do it", kind="human", **more):
        at = datetime.fromtimestamp(time.time() - ago, timezone.utc).isoformat()
        return {"type": "user", "timestamp": at, "origin": {"kind": kind}, "message": {"content": content}, **more}

    def chat(name, *entries, running=False, delegated=False):
        log = s.tmp / f"{name}.jsonl"
        if entries:
            log.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
        tasks = [{"type": "subagent", "status": "running"}] if running else []
        return {"session_id": name, "transcript_path": str(log), "background_tasks": tasks}, delegated

    notice = entry(5, "<task-notification>x</task-notification>", "task-notification")
    tool = {**entry(3, [{"type": "tool_result", "content": 'says "human"'}]), "origin": None}
    during = {"type": "attachment", "timestamp": entry(9)["timestamp"], "attachment": {"type": "queued_command", "prompt": "also this", "origin": {"kind": "human"}}}
    filler = {"type": "assistant", "message": {"content": [{"type": "text", "text": "x" * 2 ** 20}]}}
    silent, plays = [False, False], [True, False]
    chat("long", entry(300), notice, tool, during)
    for name, expected, *steps in (
        ("own work", [silent, plays, silent], chat("long", running=True), chat("long"), chat("long")),
        ("a later wake-up of an announced message", [silent], chat("long", delegated=True)),
        ("quick answer", [silent], chat("quick", entry(300), entry(5, '<pasted_content id="1">x</pasted_content>'))),
        ("quick but delegated", [plays, silent], chat("handed", entry(5), delegated=True), chat("handed")),
        ("far from the end", [plays], chat("far", entry(300), filler, filler)),
        ("no log", [silent, plays], chat("none"), chat("none", delegated=True)),
    ):
        assert (got := stops(s, *steps)) == expected, (name, got)
    assert stops(s, chat("long", entry(300), entry(5))) == [silent], "a new message starts a new request"
    assert stops(s, chat("long", entry(300), entry(200))) == [plays]
    assert not old.exists() and sorted(p.name for p in done_folder.iterdir()) == ["far.announced", "handed.announced", "long.announced"]


def model_names(s):
    assert d.model_of("agy", ["agy", "--model", "a", "--model", "b"]) == "b" and d.model_of("agy", ["agy"]) is None
    assert d.model_of("codex", ["codex", "-m", "x"]) == "x"
    (s.tmp / "config.toml").write_text("model = 'gpt-x'\n[profiles.a]\nmodel = \"other\"\n", encoding="utf-8-sig")
    code = "import delegate; print(delegate.model_of('codex', ['codex']))"
    env = {**s.env, "CODEX_HOME": str(s.tmp)}
    assert subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, cwd=HERE,
                          creationflags=d.NO_WINDOW).stdout.strip() == "gpt-x"


def agy_quota_rows(s):
    text = "Claude and GPT models\tFive Hour Limit Remaining\t100%\t\nGemini Models\tWeekly Limit Remaining\t72%\t2027-01-04T17:31:26Z\n"
    reset = d.short_date(datetime.fromisoformat("2027-01-04T17:31:26+00:00").timestamp())
    assert d.quota_rows(text) == [(72.0, "Gemini week", reset), (100.0, "Claude and GPT 5h", "")], d.quota_rows(text)


def steps_from_every_stream(s):
    claude = [{"type": "assistant", "message": {"model": "m", "content": [
        {"type": "tool_use", "name": "Edit", "input": {"file_path": "C:\\x\\a.py"}},
        {"type": "tool_use", "name": "Bash", "input": {"command": "ls", "description": "List files"}}]}}]
    assert dashboard.steps_of(claude) == (["Editing a.py", "List files"], "m")
    item = {"type": "command_execution", "command": "\"C:\\\\powershell.exe\" -Command 'python -m unittest'"}
    codex = [{"type": "item.started", "item": item}, {"type": "item.completed", "item": item}]
    assert dashboard.steps_of(codex) == (["Running python -m unittest"], None), dashboard.steps_of(codex)
    agy = [{"event": "init", "init": {"model": "g"}}, {"event": "step_update", "step_update": {
        "step_type": "tool", "tool_name": "read_file", "tool_info": {"parameters": {"Path": "/x/b.py"}}}}]
    assert dashboard.steps_of(agy) == (["Reading b.py"], "g")
    odd = [{"type": "assistant", "message": {"content": None}}, {"event": "init"}, {"type": "item.started"},
           {"type": "item.started", "item": {"type": "command_execution", "command": None}},
           {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "X", "input": "text"}]}}]
    assert dashboard.steps_of(odd) == ([], None)
    assert dashboard.tool_step("Bash", {"command": "cd /x/shop && npm test"}) == "Running npm test"
    assert dashboard.tool_step("run_command", {"CommandLine": 'cd "C:\\a b"; python x.py'}) == "Running python x.py"
    assert dashboard.tool_step("Bash", {"command": "cd x"}) == "Running cd x"
    assert dashboard.command_text("/bin/bash -lc 'cd /x && ls'") == "ls"
    assert dashboard.tool_step("manage_task", {"Action": "status"}) == dashboard.tool_step("command_status", {}) == "Waiting for a command"


def ended_runs_and_usual_time(s):
    t = time.time()

    def row(**changes):
        r = {"engine": "codex", "model": None, "title": "T", "task_type": WRITE, "cwd": None, "status": "success", "reason": "ok",
             "duration_s": 60, "parent": "chat", "id": "r", "end": t - 600, "session": None, "task": None, **changes}
        return {**r, "start": r["end"] - r["duration_s"]}

    past = [row(id="ok", end=t - 30, duration_s=492), row(id="bad", end=t - 60, status="timeout", reason="no result\n  after 30s"),
            row(id="tiny", end=t - 10, duration_s=0.5), row(id="old", end=t - 400), row(id="closed", end=t - 10, parent="gone"),
            row(id="terminal", end=t - 10, parent=None)]
    ended = {a["id"]: a for a in dashboard.finished(past, [{"kind": "session", "id": "chat"}])}
    assert set(ended) == {"ok", "bad"}, ended
    assert ended["ok"]["state"] == "done" and ended["ok"]["duration"] == 492 and ended["ok"]["reason"] is None, ended
    assert ended["bad"]["state"] == "failed" and ended["bad"]["reason"] == "no result after 30s" and ended["bad"]["cwd"] == "", ended
    usual = [row(duration_s=x) for x in (300, 540, 600)] + [row(duration_s=9999, status="timeout"), row(engine="agy"), row(task_type=REVIEW)]
    assert dashboard.usual_time(usual, "codex", WRITE) == 540 and dashboard.usual_time(usual[1:], "codex", WRITE) is None


def idle_counts_checks_not_the_clock(s):
    saved = dashboard.CHECK_SECONDS, dashboard.IDLE_EXIT_SECONDS, dashboard.idle_rounds
    assert saved[:2] == (3, 1800)
    dashboard.CHECK_SECONDS, dashboard.IDLE_EXIT_SECONDS = 0.01, 0.045
    try:
        dashboard.idle_rounds = 0
        assert dashboard.watch() is False and dashboard.idle_rounds == 5, dashboard.idle_rounds
        dashboard.idle_rounds = 3  # three checks since the last request, however long they took
        assert dashboard.watch() is False and dashboard.idle_rounds == 5, dashboard.idle_rounds
    finally:
        dashboard.CHECK_SECONDS, dashboard.IDLE_EXIT_SECONDS, dashboard.idle_rounds = saved


def dashboard_replaces_itself_after_an_update(s):
    app, port, pidfile = s.tmp / "app", free_port(), s.tmp / "pid"
    app.mkdir()
    for name in ("cost.py", "delegate.py", "learn.py", "memory.py", "share.py", "dashboard.html"):
        shutil.copy(HERE / name, app / name)
    # The copy writes its process number once it noted the file versions.
    code = (HERE / "dashboard.py").read_text(encoding="utf-8").replace(
        "    before = seen = versions()\n", "    before = seen = versions()\n    Path(os.environ['STUB_PIDFILE']).write_text(str(os.getpid()))\n", 1)
    (app / "dashboard.py").write_text(code, encoding="utf-8")
    env = {**s.env, "ORCH_PORT": port, "STUB_PIDFILE": str(pidfile)}
    first, pids = subprocess.Popen([sys.executable, str(app / "dashboard.py"), "--serve"], env=env, creationflags=d.NO_WINDOW), []

    def new_pid():
        text = pidfile.read_text() if pidfile.exists() else ""
        if text.isdigit() and int(text) not in pids:
            pids.append(int(text))
            return True

    try:
        wait_for(new_pid)
        wait_for(lambda: answers(port))
        (app / "dashboard.py").write_text(code + "\n", encoding="utf-8")
        wait_for(new_pid)
        first.wait(10)
        assert json.loads(answers(port))["app"] == dashboard.APP
        (app / "dashboard.py").write_text("this is not python(\n", encoding="utf-8")
        wait_for(lambda: not answers(port) and not dashboard.alive(pids[1]))
    finally:
        first.kill()
        first.wait()
        for pid in pids:
            if dashboard.alive(pid):
                os.kill(pid, signal.SIGTERM)
            wait_for(lambda: not dashboard.alive(pid))

        def removed():  # Windows keeps the folder while a process still runs in it, such as the broken copy
            shutil.rmtree(app, ignore_errors=True)
            return not app.exists()

        wait_for(removed)


def stretches_of_work(s):
    assert dashboard.spans([0, 60, 200, 900, 910]) == [[0, 200], [900, 910]] and dashboard.spans([]) == []
    log = s.tmp / "t.jsonl"

    def line(seconds_ago):
        at = datetime.fromtimestamp(time.time() - seconds_ago, timezone.utc)
        return json.dumps({"timestamp": f"{at:%Y-%m-%dT%H:%M:%S}.123Z"}, separators=(",", ":"))

    log.write_text(line(7200) + "\n" + line(600) + "\n" + line(30)[:20])
    assert len(dashboard.timestamps(log)) == 1, "older than an hour or half written lines do not count"
    log.write_text(log.read_text()[:-20] + line(30) + "\n")
    assert len(dashboard.timestamps(log)) == 2 == len(dashboard.timestamps(log))


def dashboard_shows_what_runs(s):
    claude, port = s.tmp / "claude", free_port()
    log = claude / "projects" / "p" / "abc.jsonl"
    for folder in (claude / "sessions", log.parent / "abc" / "subagents"):
        folder.mkdir(parents=True)
    session = {"sessionId": "abc", "cwd": "/x/shop", "status": "busy", "name": "Chat", "startedAt": 1000}
    (claude / "sessions" / "1.json").write_text(json.dumps({**session, "pid": os.getpid()}))
    (claude / "sessions" / "2.json").write_text(json.dumps({**session, "pid": 2 ** 22 + 1}))
    (claude / "sessions" / "3.json").write_text("{broken")
    first = json.dumps({"timestamp": datetime.now(timezone.utc).isoformat()}, separators=(",", ":")) + "\n"
    log.write_text(first)
    for name, finished in (("one", False), ("two", True)):
        (log.parent / "abc" / "subagents" / f"agent-{name}.jsonl").write_text(first)
        meta = {"description": name, "model": "m", "finished": finished}
        (log.parent / "abc" / "subagents" / f"agent-{name}.meta.json").write_text(json.dumps(meta))

    def get(path, host=None):
        request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers={"Host": host} if host else {})
        with urllib.request.urlopen(request, timeout=20) as r:
            return r.read()

    def up():
        try:
            return get("/api/ping")
        except OSError:
            return False

    s.env["CLAUDE_CODE_SESSION_ID"] = "abc"
    s.logs.mkdir()
    usual = [{"time": d.stamp(time.time() - 7200), "engine": "codex", "task_type": WRITE, "status": "success", "duration_s": x} for x in (30, 50, 70)]
    (s.logs / "delegate.log.jsonl").write_text("".join(json.dumps(r) + "\n" for r in usual) + json.dumps({
        "time": d.stamp(time.time() - 60), "engine": "agy", "title": "Old run", "duration_s": 2,
    }) + "\n")
    env = {**s.env, "ORCH_PORT": port, "CLAUDE_CONFIG_DIR": str(claude), "STUB_CLAUDE": ""}
    with s.start("--task-type", WRITE, "--cwd", str(s.cwd), "--title", "<b>Slow</b>", codex="sleep") as run:
        run.stdin.write(b"hi")
        run.stdin.close()
        server = subprocess.Popen([sys.executable, str(HERE / "dashboard.py"), "--serve"], env=env, creationflags=d.NO_WINDOW)
        try:
            wait_for(up)
            wait_for(lambda: (s.cwd / "started.txt").exists())
            state = json.loads(get("/api/state"))
            agents = {a["title"]: a for a in state["agents"]}
            assert set(agents) == {"Chat", "one", "two", "<b>Slow</b>"} and agents["two"]["state"] == "done", agents
            assert agents["one"]["parent"] == "abc" and agents["<b>Slow</b>"]["engine"] == "codex", agents
            assert agents["<b>Slow</b>"]["parent"] == json.loads(next((s.logs / "active").glob("*.json")).read_text())["parent"] == "abc"
            assert agents["<b>Slow</b>"]["usual"] == 50 and state["page"] == str((HERE / "dashboard.html").stat().st_mtime_ns), state
            assert {r["title"]: r["parent"] for r in state["runs"]} == {"Chat": None, "one": "abc", "two": "abc", "<b>Slow</b>": "abc", "Old run": None}
            assert b"<title>Dispo<" in get("/") and get("/?view=large") == get("/"), "an old address shows the page"
            try:
                get("/api/state", host="evil.test")
                raise AssertionError("a foreign host name was accepted")
            except urllib.error.HTTPError as e:
                assert e.code == 403
            time.sleep(1)  # the duration checked below
            s.let_go()
            run.wait()
            after = json.loads(get("/api/state"))
            ended = next((a for a in after["agents"] if a["title"] == "<b>Slow</b>"), None)
            assert ended and ended["state"] == "done" and ended["duration"] >= 1 and ended["id"] == agents["<b>Slow</b>"]["id"], after
            assert after["history"][0]["status"] == "success" and [a["state"] for a in after["agents"]].count("working") == 2, after
            assert [r["end"] is None for r in after["runs"] if r["engine"] == "codex"] == [False], after["runs"]
            assert [r["parent"] for r in after["history"]] == ["abc", None, None, None, None], after
            assert next(r for r in after["runs"] if r["engine"] == "codex")["id"] == ended["id"]
            assert next(r for r in after["runs"] if r["engine"] == "codex")["parent"] == "abc"
            assert get("/font.woff2")[:4] == b"wOF2"
            assert get("/dispo.svg")[:4] == b"<svg" and get("/dispo-32.png")[:4] == b"\x89PNG"
            for icon in json.loads(get("/dispo.webmanifest"))["icons"]:
                assert get(icon["src"]), icon
        finally:
            server.kill()
            server.wait()


HUB = r"""
import json, os, sys
sys.path.insert(0, sys.argv[1])
import dashboard, delegate, memory, share

def network():  # stands in for the real one: "address name", or nothing while offline
    try:
        with open(sys.argv[3], encoding="utf-8") as f:
            return tuple(f.read().split(" ", 1))
    except OSError:
        return None

share.find_network, share.addresses = network, lambda: set(network() or ())
memory.free, memory.LOW_SECONDS = lambda: (1.14 if os.environ.get("STUB_LOW") else 9.0, 9.0), 0
memory.suggestions = lambda: [{"name": "Docker", "text": "Stop it.", "gb": 3.7, "undo": True}]
dashboard.sharing.port = int(sys.argv[4])
dashboard.CHECK_SECONDS, dashboard.IDLE_EXIT_SECONDS = 0.2, float(sys.argv[5])

def record(argv, **options):
    with open(sys.argv[2], "a", encoding="utf-8") as f:
        f.write(json.dumps({"argv": argv, "cwd": options.get("cwd"), "flags": options.get("creationflags"), "env": list(options.get("env") or [])}) + "\n")

class Recorder:  # everything of subprocess except starting a window
    Popen = staticmethod(record)
    def __getattr__(self, name): return getattr(sys.modules["subprocess"], name)

dashboard.subprocess = Recorder()
os.startfile = lambda path: record(["open", path])
delegate.detach = lambda argv: record(["open", *argv[1:]])
dashboard.hold_awake = lambda on: False
dashboard.serve()
"""


class Hub:
    """The dashboard in its own process, where a started window or an opened folder is only written down."""

    def __init__(self, s, idle=1800):
        self.port, self.shared, self.opened, self.network = free_port(), free_port(), s.tmp / "opened.jsonl", s.tmp / "network"
        self.server = subprocess.Popen([sys.executable, "-c", HUB, str(HERE), str(self.opened), str(self.network), self.shared, str(idle)],
                                       env={**s.env, "ORCH_PORT": self.port}, creationflags=d.NO_WINDOW)

    def __enter__(self):
        try:
            wait_for(lambda: answers(self.port))
            self.token = re.search(r'name="token" content="([\w-]{40,})"', self.request("GET", "/")[1].decode())[1]
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *_):
        self.server.kill()
        self.server.wait()

    def request(self, method, path, body=None, headers=None, port=None, full=False):
        """Send exactly these headers. None leaves one out."""
        port = port or self.port
        c = http.client.HTTPConnection("127.0.0.1", int(port), timeout=30)
        try:
            c.putrequest(method, path, skip_host=True)
            for name, value in {"Host": f"127.0.0.1:{port}", "Content-Length": None if body is None else str(len(body)), **(headers or {})}.items():
                if value is not None:
                    c.putheader(name, value)
            c.endheaders(body)
            r = c.getresponse()
            assert not any(name.lower().startswith("access-control") for name, _ in r.getheaders())
            return (r.status, r.read(), r) if full else (r.status, r.read())
        finally:
            c.close()

    def visit(self, path="/", cookie=None, **headers):
        """Open a path on the network listener. Returns (status, text, cookie it set, response)."""
        code, body, r = self.request("GET", path, None, {"Cookie": cookie, **headers}, self.shared, True)
        assert r.getheader("Referrer-Policy") == "no-referrer"
        given = r.getheader("Set-Cookie")
        assert not given or "HttpOnly" in given and "SameSite=Strict" in given, given
        return code, body.decode("utf-8", "replace"), given and given.split(";")[0], r

    def share(self, action, **data):
        code, r = self.post(f"/api/share/{action}", data)
        assert code == 200, (action, r)
        return r

    def shared_up(self):
        try:
            return self.visit("/nothing")
        except OSError:
            return False

    def get(self, path):
        code, body = self.request("GET", path)
        assert code == 200, (path, code, body)
        return json.loads(body)

    def post(self, path, data, **changes):
        headers = {"Origin": f"http://127.0.0.1:{self.port}", "Content-Type": "application/json", "X-Token": self.token}
        headers.update({k.replace("_", "-"): v for k, v in changes.items()})
        code, body = self.request("POST", path, data if isinstance(data, bytes) else json.dumps(data).encode(), headers)
        return code, json.loads(body) if code in (200, 400, 500) else body

    def windows(self):
        return [json.loads(line) for line in self.opened.read_text(encoding="utf-8").splitlines()] if self.opened.exists() else []


def add_chat(s, name="chat-1", cwd=None, status="busy"):
    """A Claude Code chat that is open right now. Returns its transcript."""
    log = s.claude / "projects" / f"folder-{name}" / f"{name}.jsonl"
    for folder in (s.claude / "sessions", log.parent):
        folder.mkdir(parents=True, exist_ok=True)
    session = {"sessionId": name, "cwd": str(cwd or s.cwd), "status": status, "name": name, "startedAt": 1000, "pid": os.getpid()}
    (s.claude / "sessions" / f"{name}.json").write_text(json.dumps(session))
    log.write_text(json.dumps({"type": "user", "cwd": str(cwd or s.cwd), "timestamp": utc(5)}, separators=(",", ":")) + "\n")
    return log


def utc(seconds_ago):
    return f"{datetime.fromtimestamp(time.time() - seconds_ago, timezone.utc):%Y-%m-%dT%H:%M:%S}.000Z"


def only_the_page_itself_may_act(s):
    s.taste.parent.mkdir(parents=True)
    s.taste.write_text("## Everywhere\n- Keep me\n", encoding="utf-8")
    before, add = s.taste.read_bytes(), "/api/rules/add"
    with Hub(s) as hub:
        rule = {"rule": "Be brief"}
        refused = {
            "host": dict(Host="evil.test"), "host and origin": dict(Host="evil.test", Origin="http://evil.test"),
            "origin": dict(Origin="http://evil.test"), "no origin": dict(Origin=None), "null origin": dict(Origin="null"),
            "other port": dict(Origin="http://127.0.0.1:1"), "other name": dict(Origin=f"http://localhost:{hub.port}"),
            "type": dict(Content_Type="text/plain"), "no type": dict(Content_Type=None), "form": dict(Content_Type="application/x-www-form-urlencoded"),
            "token": dict(X_Token="x" * 43), "no token": dict(X_Token=None), "odd token": dict(X_Token="\u00e9"),
            "no length": dict(Content_Length=None), "odd length": dict(Content_Length="-5"),
        }
        for name, changes in refused.items():
            assert hub.post(add, rule, **changes) == (403, b"forbidden"), name
        for size in (64 * 1024 + 1, 900_000):
            assert hub.post(add, json.dumps({"rule": "x"}).encode().ljust(size)) == (403, b"forbidden"), size
        for path in ("/api/start", "/api/open", "/api/stop", "/api/calls", add, "/api/rules/remove", "/api/rules/restore"):
            assert hub.request("GET", path)[0] == 404 and hub.post(path, {}, X_Token="no")[0] == 403, path
            assert hub.post(path, {})[0] == 400 and hub.post(path, {"id": 5, "rule": [], "text": None})[0] == 400, path
        assert hub.request("OPTIONS", add)[0] == 501 and hub.post("/api/state", {})[0] == 404
        for body in (b"{broken", b"[]", b'"x"', b"\xff"):
            assert hub.post(add, body)[0] == 400, body
        assert s.taste.read_bytes() == before and not hub.windows() and not (s.logs / "learned.json").exists()
        assert hub.post(add, json.dumps(rule).encode().ljust(64 * 1024)) == (200, rule) and b"Be brief" in s.taste.read_bytes()


def task_starts_as_plain_arguments(s):
    other = s.tmp / "other"
    other.mkdir()
    os.utime(add_chat(s, "older", other), (time.time() - 900,) * 2)
    os.utime(add_chat(s, "twice", other), (time.time() - 800,) * 2)
    add_chat(s, "gone", s.tmp / "missing")
    log = add_chat(s)
    log.write_text(json.dumps({"cwd": str(other)}) + "\n" + json.dumps({"cwd": str(s.cwd)}) + "\n{half")
    s.env.update(CLAUDECODE="1", CLAUDE_CODE_ENTRYPOINT="cli")
    text = '--help "a" & calc %PATH% ^| <x>\n\u00fc'
    task = {"project": str(s.cwd), "text": text}
    with Hub(s) as hub:
        assert hub.get("/api/projects") == [{"name": "project", "path": str(s.cwd)}, {"name": "other", "path": str(other)}]
        for bad in ({"project": str(s.tmp)}, {"project": ""}, {"text": " \n"}, {"text": "x" * 8001}, {"text": "a\0b"}, {"text": 5}):
            code, r = hub.post("/api/start", {**task, **bad})
            assert code == 400 and r["error"], bad
        code, r = hub.post("/api/start", task)
        assert code == 400 and ("installed as a script" if os.name == "nt" else "only works on Windows") in r["error"], r
        assert not hub.windows()
        if os.name != "nt":
            return
        (s.bin / "claude.exe").write_bytes(b"")
        assert hub.post("/api/start", task) == (200, {"project": "project"})
        [window] = hub.windows()
        assert window["argv"][1:] == ["--", text] and Path(window["argv"][0]) == s.bin / "claude.exe", window
        assert window["cwd"] == str(s.cwd) and window["flags"] == subprocess.CREATE_NEW_CONSOLE, window
        kept = {name.upper() for name in window["env"]}
        assert "CLAUDE_CONFIG_DIR" in kept and not kept & {"CLAUDECODE", "ANTHROPIC_API_KEY"}, kept
        assert not any(name.startswith("CLAUDE_CODE_") for name in kept), kept


def runs_stop_only_when_it_is_that_run(s):
    add_chat(s)
    sleeper = [sys.executable, "-c", "import time; time.sleep(60)"]
    with Hub(s) as hub, s.start(codex="sleep") as run, ThreadPoolExecutor(1) as pool:
        child = subprocess.Popen(sleeper, creationflags=d.NO_WINDOW)
        reaped = pool.submit(child.wait)
        try:
            run.stdin.write(b"hi")
            run.stdin.close()
            wait_for(lambda: (s.cwd / "started.txt").exists() and (s.cwd / "started.txt").read_text())
            engine = int((s.cwd / "started.txt").read_text())
            [live] = (s.logs / "active").glob("*.json")
            real, [marker] = json.loads(live.read_text(encoding="utf-8")), (s.logs / "running").iterdir()
            log = s.logs / "delegate.log.jsonl"

            # The number of an ended run now belongs to another program.
            fake = {**real, "id": "reused", "pid": child.pid, "started": time.time() - 1000, "stream": str(s.logs / "runs" / "reused.jsonl")}
            other = live.with_name("reused.json")
            other.write_text(json.dumps(fake))
            code, r = hub.post("/api/stop", {"id": "reused"})
            assert code == 400 and "another program" in r["error"] and dashboard.alive(child.pid) and other.exists() and not log.exists(), r
            for ident in ("chat-1", "unknown", "../active/reused"):
                assert hub.post("/api/stop", {"id": ident})[0] == 400, ident

            # A run may begin long after its process, once other engines failed.
            other.write_text(json.dumps({**fake, "started": time.time() + 100}))
            assert hub.post("/api/stop", {"id": "reused"}) == (200, {})
            reaped.result(10)
            assert not other.exists() and len(log.read_text(encoding="utf-8").splitlines()) == 1

            assert hub.post("/api/stop", {"id": real["id"]}) == (200, {})
            run.wait(10)
            wait_for(lambda: not dashboard.alive(engine))
            row = json.loads(log.read_text(encoding="utf-8").splitlines()[-1])
            assert (row["status"], row["reason"], row["engine"], row["parent"], row["task"]) == ("stopped", "Stopped from Dispo", "codex", "chat-1", real["task"]), row
            assert not live.exists() and marker.exists(), "a killed write run keeps its marker"
            shown = next(a for a in hub.get("/api/state")["agents"] if a["id"] == real["id"])
            assert (shown["state"], shown["status"]) == ("failed", "stopped"), shown
            assert hub.post("/api/stop", {"id": real["id"]})[0] == 400
            assert len(log.read_text(encoding="utf-8").splitlines()) == 2
        finally:
            if child.poll() is None:
                child.kill()
            run.kill()


def rules_are_removed_restored_and_added(s):
    learned = s.logs / "learned.json"
    s.taste.parent.mkdir(parents=True)
    s.logs.mkdir()
    s.taste.write_text("# Mine\n\n## Everywhere\n- Learned one\n- By `hand`\n\n## Only in shop\n- Shop rule\n", encoding="utf-8")
    start = s.taste.read_text(encoding="utf-8")
    memory = {"last_run": 5.0, "since": 7.0, "rules": [{"rule": "Learned one", "quote": "q", "date": "x"}, {"rule": "Rejected one", "quote": "q", "date": "x"}]}
    learned.write_text(json.dumps(memory), encoding="utf-8")
    (s.logs / "problems.jsonl").write_text('{"date": "1", "problem": "Old"}\n{broken\n{"date": "2", "problem": "New", "quote": "q"}\n')

    def remembered():
        state = json.loads(learned.read_text(encoding="utf-8"))
        assert (state["last_run"], state["since"]) == (5.0, 7.0)
        return [r["rule"] for r in state["rules"]]

    with Hub(s) as hub:
        assert hub.get("/api/rules") == {
            "sections": [{"name": "Everywhere", "rules": ["Learned one", "By `hand`"]}, {"name": "Only in shop", "rules": ["Shop rule"]}],
            "problems": [{"date": "2", "problem": "New", "quote": "q"}, {"date": "1", "problem": "Old", "quote": ""}],
            "calls": {"memory": True, "question": True, "finished": True}}
        for section, rule in (("Everywhere", "Learned one"), ("Everywhere", "By `hand`"), ("Only in shop", "Shop rule")):
            code, r = hub.post("/api/rules/remove", {"section": section, "rule": rule})
            assert code == 200 and rule not in s.taste.read_text(encoding="utf-8"), rule
            assert rule in remembered(), "learn.py must know that this rule was rejected"
            assert hub.post("/api/rules/remove", {"section": section, "rule": rule})[0] == 400
            assert hub.post("/api/rules/restore", r) == (200, {}) and hub.post("/api/rules/restore", r)[0] == 400
            assert s.taste.read_text(encoding="utf-8") == start and remembered() == ["Learned one", "Rejected one"], rule

        for bad in ("two\nlines", "x" * 201, "<b>", "- ", "learned ONE", "a\u2028## b", "a\0"):
            assert hub.post("/api/rules/add", {"rule": bad})[0] == 400, bad
        assert s.taste.read_text(encoding="utf-8") == start
        assert hub.post("/api/rules/add", {"rule": " - Rejected one "}) == (200, {"rule": "Rejected one"})
        assert hub.get("/api/rules")["sections"][0]["rules"] == ["Learned one", "By `hand`", "Rejected one"]
        assert remembered() == ["Learned one"], "a rule added by hand is the user's own"

        (s.logs / "learn.lock").write_text("busy")
        now = s.taste.read_bytes()
        code, r = hub.post("/api/rules/add", {"rule": "Later"})
        assert code == 400 and "being updated" in r["error"] and s.taste.read_bytes() == now and (s.logs / "learn.lock").exists()
        (s.logs / "learn.lock").unlink()
        s.taste.write_bytes(b"## Everywhere\n- caf\xe9\n")
        assert hub.post("/api/rules/add", {"rule": "Later"})[0] == 500 and s.taste.read_bytes() == b"## Everywhere\n- caf\xe9\n"


def details_and_reports(s):
    add_chat(s)
    first = s.run(codex="echo", prompt="Hello")[1]
    secret, runs = s.tmp / "secret.txt", s.logs / "runs"
    secret.write_text("# answer\nsecret")
    (runs / "long.txt").write_text("# exit code: 0\n# answer\n" + "y" * 50_000 + "\n\n# stdout\n")
    base = {"time": d.stamp(), "engine": "codex", "title": "T", "duration_s": 5, "cwd": str(s.cwd), "parent": "chat-1"}
    limit = "cooldown until 2026-12-30T18:43:38+01:00: 5-hour limit reached"
    with open(s.logs / "delegate.log.jsonl", "a", encoding="utf-8") as f:
        for name, more in (("secret.txt", {"output_path": str(secret)}), ("up", {"output_path": str(runs / ".." / ".." / "secret.txt")}),
                           ("long.txt", {"output_path": str(runs / "long.txt")}), ("file", {"output_path": str(runs / "file"), "cwd": str(secret)}),
                           ("bad", {"output_path": str(runs / "bad.txt"), "status": "rate_limit", "reason": limit})):
            f.write(json.dumps({**base, "status": "success", **more}) + "\n")
    with Hub(s) as hub:
        state = hub.get("/api/state")
        agents = {a["id"]: a for a in state["agents"]}
        assert "output" not in state["history"][0]
        ident = Path(first["output_path"]).stem
        found = hub.get(f"/api/agent?id={ident}")
        assert json.loads(found["report"])["prompt"].startswith("Hello") and not found["cut"] and found["cwd"] == str(s.cwd), found
        assert "secret" in agents and hub.get("/api/agent?id=secret")["report"] == "", "a path outside the log folder was read"
        found = hub.get("/api/agent?id=long")
        assert len(found["report"]) == 40_000 and found["cut"]
        assert agents["bad"]["failure"] == "ran out of usage" and agents["bad"]["until"] == datetime.fromisoformat("2026-12-30T18:43:38+01:00").timestamp()
        assert agents["bad"]["reason"] == limit
        for ident in ("nobody", "", "..%2Fsecret"):
            assert hub.request("GET", f"/api/agent?id={ident}")[0] == 404, ident
        assert hub.post("/api/open", {"id": "nobody"})[0] == 400 and hub.post("/api/open", {"id": "file"})[0] == 400 and not hub.windows()
        assert hub.post("/api/open", {"id": "long"}) == (200, {}) and hub.windows()[0]["argv"] == ["open", str(s.cwd)]


def subagents_are_shown(s):
    chat = add_chat(s)
    folder = chat.with_suffix("") / "subagents"
    folder.mkdir(parents=True)

    def add(name, lines, quiet=0, **meta):
        log = folder / f"agent-{name}.jsonl"
        log.write_text("".join(json.dumps(line, separators=(",", ":")) + "\n" for line in lines))
        (folder / f"agent-{name}.meta.json").write_text(json.dumps({"description": name, "model": "m", **meta}))
        os.utime(log, (time.time() - quiet,) * 2)

    def said(ago, *parts):
        return {"type": "assistant", "timestamp": utc(ago), "message": {"model": "claude-opus-5-6", "content": list(parts)}}

    copied, prompt = {"type": "attachment", "timestamp": utc(1800)}, {"type": "user", "timestamp": utc(100)}
    text, handed = {"type": "text", "text": "Last words"}, {"type": "tool_use", "name": "SubagentHandback", "input": {"message": "My report"}}
    command = {"type": "tool_use", "name": "Bash", "input": {"command": "x" * 500}}
    add("background", [copied, prompt, said(5, command)])
    add("fork", [{"type": "fork-context-ref"}, said(50, text)], spawnDepth=2)
    add("done", [copied, prompt, said(70, text), said(62, handed)], finished=True)
    add("talker", [prompt, said(80, text), said(70, command)], finished=True, spawnDepth=2)
    add("earlier", [prompt | {"timestamp": utc(900)}, said(600, text)], quiet=600, finished=True)
    add("stuck", [prompt | {"timestamp": utc(3000)}], quiet=1900)
    add("old", [prompt | {"timestamp": utc(9000)}], quiet=8000, finished=True)
    with Hub(s) as hub:
        state = hub.get("/api/state")
        shown = {a["title"]: a for a in state["agents"] if a["kind"] == "subagent"}
        assert {t: a["state"] for t, a in shown.items()} == {"background": "working", "fork": "working", "done": "done", "talker": "done"}, shown
        assert all(a["parent"] == "chat-1" and a["model"] == "claude-opus-5-6" for a in shown.values())
        assert abs(state["now"] - shown["background"]["since"] - 100) < 15, "copied entries are older than the subagent"
        assert abs(shown["done"]["duration"] - 38) <= 2 and len(shown["background"]["steps"][-1]) == 160, shown
        bars = {r["title"]: r for r in state["runs"] if r["parent"] == "chat-1"}
        assert set(bars) == {"background", "fork", "done", "talker", "earlier"} and all(r["engine"] == "claude" for r in bars.values()), bars
        assert bars["background"]["end"] is None and abs(bars["earlier"]["end"] - bars["earlier"]["start"] - 300) <= 2, bars
        assert hub.get("/api/agent?id=agent-done")["report"] == "My report"
        assert hub.get("/api/agent?id=agent-talker")["report"] == "Last words"
        found = hub.get("/api/agent?id=agent-background")
        assert found["report"] == "" and found["steps"] == ["Running " + "x" * 500], found
        assert hub.post("/api/stop", {"id": "agent-background"})[0] == 400


SCRUBBED = r"""
import json, os, sys
sys.path.insert(0, sys.argv[1])
import share
chat = {"id": "x", "kind": "session", "engine": "claude", "title": "Fix it", "cwd": os.path.expanduser("~"), "state": "working", "since": 1, "steps": [], "parent": None}
run = {**chat, "kind": "delegate", "title": "secret prompt", "task_type": "code_review_second_opinion", "titled": False}
usage = {"at": 1, "accounts": [{"name": "Codex", "note": "Signed in as bob@example.com", "windows": []}]}
state = {"app": "a", "page": "p", "now": 1, "memory": "", "worth": None, "agents": [chat, run], "runs": [{**run, "start": 1, "end": 2}],
         "history": [{**run, "status": "success", "end": 2}], "usage": usage}
print(json.dumps([[share.scrub(text) for text in json.load(sys.stdin)], share.reduced(state)]))
"""


def free_text_on_the_network_page_is_scrubbed(s):
    home = s.tmp / "Jane Doe"
    texts = {
        "Mail bob@example.com about C:\\Users\\Jane Doe\\Documents\\x.py": "Mail about", "Look at C:/Users/Jane Doe/x.py and more": "Look at",
        "See https://x.test/a?token=abc now": "See now", "Open \\\\server\\Jane Doe\\x": "Open", "Fix ~/Jane Doe/x.py": "Fix", "Fix ~jane/x": "Fix",
        "Read /home/Jane Doe/x": "Read", 'Read "/etc/x y"': "Read", "Read file:///C:/Users/Jane Doe/x": "Read", "Read $HOME/Jane Doe/x": "Read",
        "Test Users/Jane Van Doe/x.py today": "Test today", "Open x?token=abc": "Open", "Clean up for jane doe": "Clean up for Home",
        "Add login, 50% faster": "Add login, 50% faster", "Ping intra.example.com now": "Ping now", "Ping db.corp:5432 now": "Ping now",
        "Ping localhost:3000 now": "Ping now", "Ping 192.168.1.20 now": "Ping now", "Ping 10.0.0.7:8080.": "Ping .",
        "Mail bob @ example.com now": "Mail now", "Rename Jane Does and xjane doe2": "Rename Home and Home",
        **{same: same for same in ("Fix cart.ts, README.md and cart.test.tsx", "Fix cart.ts:42 at 10:30", "Update to 2.1.358 or v3.12", "Edit .env.local")}}
    r = subprocess.run([sys.executable, "-c", SCRUBBED, str(HERE)], input=json.dumps(list(texts)), capture_output=True, text=True,
                       env={**s.env, "HOME": str(home), "USERPROFILE": str(home)}, creationflags=d.NO_WINDOW)
    assert r.returncode == 0, r.stderr
    got, state = json.loads(r.stdout)
    assert dict(zip(texts, got)) == texts, got
    assert not re.search("jane|bob|secret", json.dumps(state), re.I), state
    assert [(a["title"], a["cwd"]) for a in state["agents"]] == [("Fix it", "Home"), ("Code review", "Home")], state
    assert state["runs"][0]["title"] == state["history"][0]["title"] == "Code review" and state["usage"]["accounts"][0]["note"] == "Not available", state


def network_page_only_shows(s):
    chat = add_chat(s, cwd=s.tmp / "secret-place" / "shop")
    with open(chat, "a", encoding="utf-8") as f:
        f.write(json.dumps({"type": "assistant", "timestamp": utc(5), "message": {
            "id": "one", "model": "claude-opus-5-6", "usage": {"input_tokens": 250000, "output_tokens": 0}, "content": [{"type": "tool_use", "name": "Grep", "input": {"pattern": "hunter2"}}]}}) + "\n")
    for step in ("Grep hunter2", "The error was hunter2", "Reading the hunter2 file", "Searching the web hunter2", "Editing a.py, hunter2"):
        assert share.public_step(step) == "Working", step
    assert share.public_step("Editing cart.ts") == "Editing cart.ts" and share.public_step("Running x") == "Running a command"
    run_file, active = s.logs / "runs" / "r.jsonl", s.logs / "active"
    for folder in (run_file.parent, active):
        folder.mkdir(parents=True)
    run_file.write_text(json.dumps({"type": "item.started", "item": {"type": "command_execution", "command": "deploy --password hunter2"}}))
    (active / "r.json").write_text(json.dumps({
        "id": "r", "engine": "codex", "model": "m", "task_type": WRITE, "titled": True, "title": f"Look at {s.tmp / 'secret-place' / 'shop'} and /etc/secret-place/x", "pid": os.getpid(),
        "cwd": str(s.tmp / "secret-place" / "shop"), "copy_id": "hunter2", "started": time.time(), "deadline": time.time() + 99, "stream": str(run_file), "parent": "chat-1"}))
    (active / "r.unchanged").touch()
    (s.logs / "delegate.log.jsonl").write_text(json.dumps({
        "time": d.stamp(), "engine": "agy", "title": "Broken hunter2", "task_type": WRITE, "status": "other_error", "duration_s": 5, "parent": "chat-1",
        "reason": "hunter2 in /secret-place", "cwd": str(s.tmp / "secret-place" / "shop"), "output_path": str(s.logs / "runs" / "bad.txt")}) + "\n")
    paths = ("/", "/?key=", "/?key=wrong", "/?wait", "/api/state", "/api/share", "/api/rules", "/api/projects", "/api/agent?id=r", "/font.woff2", "/x", "/dispo.webmanifest", "/dispo.svg?x", "/dispo.svg/../share.py", "/share.py")
    with Hub(s) as hub:
        assert hub.get("/api/share")["status"] == "off" and not hub.shared_up(), "sharing must be off until it is switched on"
        hub.network.write_text("127.0.0.1 Home")
        shown = hub.share("switch", on=True)
        assert (shown["status"], shown["network"], shown["address"]) == ("on", "Home", f"http://127.0.0.1:{hub.shared}"), shown
        key = shown["link"].partition("/?key=")[2]
        assert re.fullmatch("[a-hjkmnp-z2-9]{14}", key), key
        for path in paths:
            for cookie in (None, "dispo=wrong", f"dispo={hub.token}", "dispo=\u00e9;;="):
                code, text, given, _ = hub.visit(path, cookie)
                assert code == 403 and "hunter2" not in text and "agents working" not in text and hub.token not in text and key not in text, (path, cookie)
        for path in share.ICONS:
            assert hub.visit(path)[0] == 200 and hub.visit(path, Host="evil.test")[0] == 403, path
        for host in (f"localhost:{hub.shared}", "evil.test", "127.0.0.1", f"127.0.0.1:{hub.port}"):
            assert hub.visit(f"/?key={key}", Host=host)[0] == 403, host
        assert hub.request("GET", "/", None, {"Host": f"127.0.0.1:{hub.shared}"})[0] == 403, "the local listener has its own address"

        code, text, cookie, _ = hub.visit(f"/?key={key}")
        assert code == 200 and cookie and 'url=/"' in text and 'name="token"' not in text, "a redirect would lose the cookie after a link on another website"
        code, text, _, _ = hub.visit("/", cookie)
        assert code == 200 and 'name="token" content=""' in text and hub.token not in text and hub.visit("/font.woff2", cookie)[0] == 200 == hub.visit("/dispo.webmanifest", cookie)[0]
        for path in paths[5:9] + ("/x",):
            assert hub.visit(path, cookie)[0] == 404, path
        wait_for(lambda: hub.get("/api/state")["worth"].get("engines"))
        code, text, _, _ = hub.visit("/api/state", cookie)
        state = json.loads(text)
        assert next(a["cost"] for a in state["agents"] if a["id"] == "chat-1") == {"usd": 1, "about": False}, "no tokens and no models"
        assert state["worth"].keys() == {"month", "total", "since", "about_month", "about"} and hub.get("/api/agent?id=chat-1")["cost"]["lines"][0]["input"] == 250000
        assert code == 200 and "secret-place" not in text and "hunter2" not in text and "deploy" not in text, text
        assert {a["title"]: a["steps"] for a in state["agents"]} == {"chat-1": ["Working"], "Look at": ["Running a command"], "Tests and debugging": []}, state
        assert [a["title"] for a in state["agents"] if a["unchanged"]] == ["Look at"], state
        assert all([(a["id"], a["cwd"]) for a in state[key] if a.get("own_copy")] == [("r", "shop")] for key in ("agents", "runs")), state
        assert all("reason" not in a for a in state["agents"]) and "asking" not in state

        before = (s.logs / "share.json").read_bytes()
        actions = ("start", "open", "stop", "rules/add", "rules/remove", "rules/restore", "share/switch", "share/allow", "share/new-link", "share/remove")
        own = {"Origin": f"http://127.0.0.1:{hub.shared}", "Content-Type": "application/json", "X-Token": hub.token, "Cookie": cookie}
        for action in actions:
            for method in ("POST", "PUT", "DELETE"):
                try:
                    assert hub.request(method, f"/api/{action}", None, own, hub.shared)[0] == 501, action
                except OSError:
                    pass
            assert hub.visit(f"/api/{action}", cookie)[0] == 404, action
        assert (s.logs / "share.json").read_bytes() == before and not hub.windows() and chat.exists()

        for _ in range(25):
            code = hub.visit("/?key=wrong")[0]
        assert code == 429 and hub.visit(f"/?key={key}")[0] == 429 and hub.visit("/api/state", cookie)[0] == 200
        assert hub.share("new-link")["link"].partition("/?key=")[2] != key and hub.visit("/api/state", cookie)[0] == 403


def removing_a_device_from_the_link_stops_the_link(s):
    with Hub(s) as hub:
        hub.network.write_text("127.0.0.1 Home")
        old = hub.share("switch", on=True)["link"].partition(str(hub.shared))[2]
        cookies = [hub.visit(old)[2] for _ in range(2)]
        device = hub.get("/api/share")["devices"][0]
        shown = hub.share("remove", id=device["id"])
        assert not shown["link"].endswith(old) and hub.visit(old)[0] == 403, "the removed device still has the link"
        assert [hub.visit("/api/state", cookie)[0] for cookie in cookies] == [403, 200], "other devices stay allowed"


def devices_wait_to_be_allowed(s):
    with Hub(s) as hub:
        hub.network.write_text("127.0.0.1 Home")
        hub.share("switch", on=True)
        code, text, cookie, _ = hub.visit("/")
        assert code == 403 and "url=/?ask" in text and not cookie and hub.get("/api/state")["asking"] == 0
        code, text, cookie, _ = hub.visit("/?ask", **{"User-Agent": "Mozilla Linux Android AFTMM Silk/1"})
        number = re.search(r"<b>(\d{4})</b>", text)[1]
        assert code == 403 and "http-equiv" in text and hub.get("/api/state")["asking"] == 1
        [waiting] = hub.get("/api/share")["waiting"]
        assert (waiting["code"], waiting["name"], waiting["address"]) == (number, "Fire TV", "127.0.0.1") and cookie.split("=")[1] not in json.dumps(waiting)
        assert number in hub.visit("/?wait", cookie)[1] and len(hub.get("/api/share")["waiting"]) == 1
        for guess in (f"dispo={number}", f"dispo={waiting['id']}"):
            assert hub.visit("/api/state", guess)[0] == 403
        assert hub.visit("/api/state", cookie)[0] == 403, "waiting is not allowed yet"
        assert hub.post("/api/share/allow", {"id": number})[0] == 400 and hub.post("/api/share/allow", {"id": waiting["id"]}, X_Token="x")[0] == 403
        [device] = hub.share("allow", id=waiting["id"])["devices"]
        assert hub.visit("/?wait", cookie)[0] == 303 and hub.visit("/", cookie)[0] == 200 and hub.visit("/api/state", cookie)[0] == 200
        saved = (s.logs / "share.json").read_text(encoding="utf-8")
        assert cookie.split("=")[1] not in saved and hub.post("/api/share/allow", {"id": waiting["id"]})[0] == 400

        # Another network closes it, the old one opens it again, and the device is still known.
        hub.network.write_text("127.0.0.1 Cafe")
        wait_for(lambda: not hub.shared_up())
        shown = hub.get("/api/share")
        assert (shown["status"], shown["network"], shown["link"]) == ("paused", "Cafe", ""), shown
        hub.network.unlink()
        wait_for(lambda: hub.get("/api/share")["status"] == "no network")
        hub.network.write_text("127.0.0.1 Home")
        wait_for(hub.shared_up)
        assert hub.visit("/api/state", cookie)[0] == 200
        hub.network.write_text("127.0.0.1 Cafe")
        wait_for(lambda: hub.get("/api/share")["status"] == "paused")
        assert hub.share("here")["status"] == "on" and hub.shared_up()

    with Hub(s) as hub:  # a restart keeps the setting and the device
        hub.network.write_text("127.0.0.1 Home")
        wait_for(lambda: (now := hub.get("/api/share"))["network"] == "Home" and now["status"] == "on")  # it was on in the other one too
        assert hub.visit("/api/state", cookie)[0] == 200
        assert hub.share("remove", id=device["id"])["devices"] == [] and hub.visit("/api/state", cookie)[0] == 403
        assert "<b>" not in hub.visit("/?ask", cookie)[1], "a removed device cannot ask again right away"
        assert hub.share("switch", on=False)["status"] == "off" and not hub.shared_up()


def waiting_devices_are_limited(s):
    """In a process of its own, because share.py reads its settings from the log folder at import."""
    check = r"""
import sys, time
sys.path.insert(0, sys.argv[1])
import share
x = share.Share(1, None, None, None, None)
one = x.request("a", "A")
assert x.waiting_code(one[0]) == one[1] and x.waiting_code(one[1]) is None and x.waiting_code("") is None
again = x.request("a", "A")
assert len(x.waiting) == 1 and x.waiting_code(one[0]) is None and x.waiting_code(again[0])
assert x.request("b", "B")[1] and x.request("c", "C")[1] and x.request("d", "D") == (None, None) and len({w["code"] for w in x.waiting}) == 3
b = next(w["id"] for w in x.waiting if w["address"] == "b")
assert x.decide(b, False) and not x.decide(b, True) and x.request("b", "B") == (None, None) and x.request("d", "D")[1]
x.waiting[0]["at"] -= share.WAIT_SECONDS
late = x.waiting[0]["id"]
assert not x.decide(late, True) and len(x.waiting) == 2 and not x.settings["devices"]
import threading
with x.lock:  # as while another device is asking
    reader = threading.Thread(target=x.still_waiting)
    reader.start()
    reader.join(0.3)
    assert reader.is_alive(), "the list was changed without the lock"
reader.join()
"""
    done = subprocess.run([sys.executable, "-c", check, str(HERE)], env=s.env, capture_output=True, text=True, creationflags=d.NO_WINDOW)
    assert done.returncode == 0, done.stderr


def a_hiccup_of_the_network_is_short(s):
    check = r"""
import sys
sys.path.insert(0, sys.argv[1])
import share
clock, looks, home, own = [1000.0], [], ("127.0.0.1", "Home"), {"127.0.0.1"}
share.time.time = lambda: clock[0]
place = {"found": home, "addresses": own}
def look():
    looks.append(bool(x.server))
    return place["found"]
share.find_network, share.addresses = look, lambda: set(place["addresses"])
def later(seconds):  # the server looks every 3 seconds
    for _ in range(seconds // 3):
        clock[0] += 3
        x.refresh()
x = share.Share(0, None, None, None, None)
x.settings.update(on=True, networks=["Home"])
x.refresh()
first = x.server
assert first and looks == [False]

place["addresses"] = own | {"10.9.9.9"}
later(3)
assert x.server is first and looks == [False, True], "another adapter must not close it"

place.update(found=None, addresses=own)
later(3)
assert not x.server, "an unknown network closes it"
place["found"] = home
later(9)
assert x.server, "it must be back within seconds"

place.update(found=None, addresses=own | {"10.9.9.9"})
later(60)
quick = len(looks)
later(180)
assert quick < 20 and len(looks) - quick <= 4, "later it looks once a minute"
place.update(found=home, addresses=own)
later(3)
assert x.server

clock[0] += 100
x.refresh()
assert x.server and looks[-1] is False, "after standby it closes before it looks"
place["addresses"] = {"10.9.9.9"}
later(3)
assert looks[-1] is False, "without its own address it closes before it looks"

place.update(found=home, addresses=own)
later(3)
assert x.server
place.update(found=("127.0.0.1", "Cafe"), addresses=own | {"10.9.9.9"})
later(3)
assert not x.server and x.shown()["status"] == "paused", "the same address in another network"
"""
    r = subprocess.run([sys.executable, "-c", check, str(HERE)], env=s.env, capture_output=True, text=True, creationflags=d.NO_WINDOW)
    assert r.returncode == 0, r.stderr


ASK = r"""
import http.client, os, sys, threading, time
sys.path.insert(0, sys.argv[1])
import dashboard, share
empty = {"app": "a", "page": "p", "now": 1, "memory": "", "worth": None, "agents": [], "runs": [], "history": [], "usage": {"at": 1, "accounts": []}}
x = dashboard.sharing = share.Share(0, lambda: b"page", None, lambda: empty, lambda just_now: None)
x.settings.update(on=True, networks=["Home"])
share.find_network, share.addresses = lambda: ("127.0.0.1", "Home"), lambda: {"127.0.0.1"}
x.refresh()
host = "%s:%s" % x.server.server_address
for name in ("Fire TV", "iPhone"):
    x.allow_device(share.digest(name), "127.0.0.1", name, "code")
def ask(secret, path="/api/state", own_host=None, method="GET"):
    c = http.client.HTTPConnection(host, timeout=10)
    try:
        c.request(method, path, headers={"Cookie": f'dispo="{secret}"', "Host": own_host or host})
        return c.getresponse().status
    except (OSError, http.client.HTTPException):
        return None
    finally:
        c.close()
"""


def nobody_gets_an_answer_before_it_is_clear_where_the_pc_is(s):
    check = ASK + r"""
def all_kinds():
    return [ask("iPhone"), ask("", "/dispo.svg"), ask("", "/", "Host"), ask("", "/", method="POST"), ask("", "/" + "x" * 70000)]
assert all_kinds() == [200, 200, 403, 501, 414]
x.checked -= 3600
assert all_kinds() == [None] * 5, "after standby"
x.refresh()
host = "%s:%s" % x.server.server_address
def during_a_lookup(network):
    def look():  # takes a while, and devices ask meanwhile
        for t in waiting: t.start()
        time.sleep(0.5)
        return "127.0.0.1", network
    got = []
    waiting = [threading.Thread(target=lambda a=a: got.append(ask(*a))) for a in (("iPhone",), ("", "/dispo.svg"))]
    share.find_network, share.addresses = look, lambda: {"127.0.0.1", network}
    x.refresh()
    for t in waiting: t.join(10)
    return got
import socket
with socket.create_connection(x.server.server_address) as slow:
    slow.sendall(b"GET / HTTP/1.0\r\n")  # and never the rest
    time.sleep(0.3)
    began = time.monotonic()
    assert ask("iPhone") == 200 and time.monotonic() - began < 3, "a slow device must not hold up the others"
assert during_a_lookup("Home") == [200, 200], "a lookup only delays the answer"
assert during_a_lookup("Cafe") == [None, None] and not x.server
"""
    r = subprocess.run([sys.executable, "-c", check, str(HERE)], env=s.env, capture_output=True, text=True, creationflags=d.NO_WINDOW)
    assert r.returncode == 0, r.stderr


def only_a_watching_television_keeps_the_pc_awake(s):
    check = ASK + r"""
if os.name == "nt":
    import ctypes
    class Windows:
        def GetSystemPowerStatus(self, status):
            status._obj.plugged, status._obj.percent = power
            return 1
    ctypes.windll.kernel32, real = Windows(), ctypes.windll.kernel32
    for power, left in (((0, 80), 80), ((0, 255), 0), ((1, 255), None), ((255, 255), None)):
        assert dashboard.battery() == left, power
    ctypes.windll.kernel32 = real
calls, left, clock = [], [None], [time.time()]
share.time.time = lambda: clock[0]
dashboard.hold_awake, dashboard.battery = lambda on: calls.append(on) or True, lambda: left[0]
def after(seconds, *devices):
    clock[0] += seconds
    x.checked = clock[0]
    for name in devices:
        ask(name)
    dashboard.keep_awake()
    return x.awake
for _ in range(3):
    assert not after(2, "iPhone", "stranger")
assert not after(2, "Fire TV") and after(2, "Fire TV") and calls == [True] and x.shown()["awake"]
assert after(40) and not after(10) and calls == [True, False], "it stops asking"
for _ in range(3):
    assert not after(60, "Fire TV"), "a page in the background asks once a minute"
assert after(2, "Fire TV")
for percent, awake in ((31, True), (30, False), (None, True)):
    left[0] = percent
    assert after(1, "Fire TV") is awake, percent
x.settings["on"] = False
x.refresh()
assert not after(1)
x.settings["on"] = True
x.refresh(force=True)
host = "%s:%s" % x.server.server_address
assert after(2, "Fire TV", "Fire TV")
x.remove(x.settings["devices"][0]["id"])
assert not after(1) and calls[-1] is False
"""
    r = subprocess.run([sys.executable, "-c", check, str(HERE)], env=s.env, capture_output=True, text=True, creationflags=d.NO_WINDOW)
    assert r.returncode == 0, r.stderr


def usage_is_checked_once_a_minute_or_when_somebody_looks(s):
    check = r"""
import sys, threading
sys.path.insert(0, sys.argv[1])
import dashboard
clock, checks, go = [1000.0], [], threading.Event()
dashboard.time.time = lambda: clock[0]
dashboard.d.load_config, dashboard.d.account_names = dict, lambda cfg: {"codex": "Codex"}
def ask(cfg, key):
    checks.append(key)
    go.wait(10)
    return []
dashboard.d.account_usage = ask
def looks(seconds, just_now=False):
    clock[0] += seconds
    before = threading.active_count()
    dashboard.somebody_watches(just_now)
    dashboard.usage.get()
    started = dashboard.usage.busy
    for t in threading.enumerate():
        if go.is_set() and t is not threading.main_thread():
            t.join(10)
    return started
assert looks(0, True) and looks(500, True) and len(checks) <= 1, "never two at once"
go.set()
looks(0)
assert len(checks) == 1
assert not looks(29, True) and not looks(20) and looks(2, True) and not looks(59) and looks(2)
dashboard.spare.watch.low = True
assert not looks(119, True) and looks(2)
"""
    r = subprocess.run([sys.executable, "-c", check, str(HERE)], env=s.env, capture_output=True, text=True, creationflags=d.NO_WINDOW)
    assert r.returncode == 0, r.stderr


COSTS = r"""
import json, os, sqlite3, sys, time
from datetime import datetime, timedelta, timezone
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import cost, delegate as d
chats, sessions, talks = Path(os.environ["CLAUDE_CONFIG_DIR"], "projects", "p"), Path(os.environ["CODEX_HOME"], "sessions"), Path.home() / ".gemini" / "antigravity-cli" / "conversations"
for folder in (chats, sessions, talks):
    folder.mkdir(parents=True)
prices = {"checked": "2100-01-01", "models": {
    "claude-a": {"input": 10, "cached": 1, "write_5m": 20, "write_1h": 30, "output": 100, "fast": 2}, "claude-b": {"input": 1, "cached": 1, "output": 1},
    "gpt-a": {"input": 10, "cached": 1, "output": 100, "long": {"over": 1000, "input": 20, "cached": 2, "output": 200}}, "gemini-a": {"input": 10, "cached": 1, "output": 100}}}
cfg = {**json.loads(Path(sys.argv[1], "routes.json").read_text(encoding="utf-8")), "prices": prices, "monthly_price_usd": {"claude": 5}}
d.ROUTES.write_text(json.dumps(cfg))
NOW, ALL, worth = time.time(), 1e12, cost.Costs()

def utc(at): return datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")

def said(ident, output, at=NOW, model="claude-a", **usage):
    return json.dumps({"type": "assistant", "timestamp": utc(at), "message": {"id": ident, "model": model, "usage": {"input_tokens": 0, "output_tokens": output, **usage}}}) + "\n"

def told(total, new, cached, output, at=NOW):  # what Codex writes after a request
    usage = {"input_tokens": new + cached, "cached_input_tokens": cached, "output_tokens": output, "total_tokens": new + cached + output}
    return json.dumps({"type": "event_msg", "timestamp": utc(at), "payload": {"type": "token_count", "info": {"total_token_usage": {"total_tokens": total}, "last_token_usage": usage}}}) + "\n"

def turn(model="gpt-a"):
    return json.dumps({"type": "event_msg", "timestamp": utc(NOW), "payload": {"type": "task_started"}}) + "\n" + json.dumps({"type": "turn_context", "timestamp": utc(NOW), "payload": {"model": model}}) + "\n"

def write(path, *lines, mode="a"):
    with open(path, mode, newline="") as f:
        f.write("".join(lines))

def dollars(*parts):  # of whole conversations, in millionths
    found = worth.of_task([(p, 0, ALL) if isinstance(p, str) else p for p in parts])
    return found and found["usd"] and round(found["usd"] * 1e6)

def total(): return round(worth.worth()["total"] * 1e6)

"""


def count_costs(s, check):
    r = subprocess.run([sys.executable, "-c", COSTS + check, str(HERE)], env=s.env, capture_output=True, text=True, creationflags=d.NO_WINDOW)
    assert r.returncode == 0, r.stderr


def each_claude_request_costs_once(s):
    count_costs(s, r"""
split = {"cache_creation_input_tokens": 5, "cache_creation": {"ephemeral_5m_input_tokens": 3, "ephemeral_1h_input_tokens": 2}}
assert worth.worth() == {"counting": True}
write(chats / "chat.jsonl", said("one", 1), said("one", 4, input_tokens=3, cache_read_input_tokens=7, **split), said("one", 4), said("quick", 1, speed="fast"), said("two", 1)[:-9])
write(chats / "agent-x.jsonl", said("one", 4, input_tokens=3, cache_read_input_tokens=7, **split), said("three", 2))
os.utime(chats / "agent-x.jsonl", (1, 1))
cost.update()
one = 3 * 10 + 7 * 1 + 3 * 20 + 2 * 30 + 4 * 100
assert dollars("chat") == one + 200 and dollars("agent-x") == 200, "a copy belongs to the chat it came from, half a line has to wait"
write(chats / "chat.jsonl", said("two", 1)[-9:])
cost.update()
assert dollars("chat") == one + 300 and total() == one + 500

# The totals of a message leave out its advisor.
steps = [{"type": "message", "input_tokens": 1, "output_tokens": 1}, {"type": "advisor_message", "model": "claude-b", "input_tokens": 900, "output_tokens": 9}]
write(chats / "advised.jsonl", said("four", 1, input_tokens=1, iterations=steps))
write(chats / "strange.jsonl", "[1]\n", '{"type": "assistant", "message": {"usage": 5}}\n', said("five", 1, NOW - 9, "claude-new"), said("six", 1))
cost.update()
assert dollars("advised") == 110 + 909
found = worth.of_task([("strange", 0, ALL)])
assert found["usd"] is None and [line["usd"] is None for line in found["lines"]] == [True, False], "without a price there is no amount, and never 0"
assert worth.worth()["unpriced"] == ["claude-new"] and dollars("nothing") is None

before = total()
for path in chats.iterdir():
    path.unlink()
cost.update()
assert total() == before and dollars("chat") == one + 300, "it stays when Claude Code deletes a transcript"
""")


def codex_sessions_cost_what_is_new_in_them(s):
    count_costs(s, r"""
ident = "00000000-0000-0000-0000-00000000000%d"
file = sessions / f"rollout-{ident % 1}.jsonl"
write(file, turn(), told(100, 50, 40, 10, NOW - 500), told(100, 50, 40, 10, NOW - 499))
cost.update()
assert dollars(ident % 1) == 500 + 40 + 1000, "a repeated total is no new request"
write(file, turn(), told(1300, 901, 100, 10, NOW - 100))
cost.update()
assert dollars((ident % 1, NOW - 200, ALL)) == 901 * 20 + 200 + 2000, "a resumed session costs only what is new, long requests have their own price"
assert dollars((ident % 1, 0, NOW - 200)) == 1540 and dollars(ident % 1) == 1540 + 20220

write(sessions / f"rollout-{ident % 2}.jsonl", told(1300, 901, 100, 10), turn(), told(1311, 1, 0, 10))
cost.update()
assert dollars(ident % 2) == 1010, "the first total came from another session"

# Codex compresses old sessions. One raw block is a valid zstd file.
data = file.read_bytes()
write(file, turn(), told(1400, 0, 0, 1))
data = file.read_bytes()
file.unlink()
packed = b"\x28\xb5\x2f\xfd\xa0" + len(data).to_bytes(4, "little") + (len(data) << 3 | 1).to_bytes(3, "little") + data
file.with_name(file.name + ".zst").write_bytes(packed)
(sessions / f"rollout-{ident % 3}.jsonl.zst").write_bytes(packed)
with sqlite3.connect(sessions.parent / "state_5.sqlite") as db:
    db.execute("create table threads (id text, model text, created_at integer, tokens_used integer, thread_source text)")
    db.executemany("insert into threads values (?, 'gpt-a', ?, 1000, ?)", [(ident % 3, NOW, "user"), (ident % 4, NOW, "guardian_review")])
db.close()
before = dollars(ident % 1)
cost.update()
able = sys.version_info >= (3, 14) or cost.unpacker()
assert dollars(ident % 1) == before + 100 * bool(able), "it is still the same session"
found = worth.of_task([(ident % 3, 0, ALL)])
assert found["usd"] > 0 and found["about"] == (not able), found

# The total of a review can contain the one of an earlier review.
cost.unpacker = lambda: None
sys.modules["compression"] = None
(sessions / f"rollout-{ident % 4}.jsonl.zst").write_bytes(packed)
before = total()
cost.update()
assert total() == before and worth.worth()["unpriced"] == ["older compressed Codex reviews"]
""")


def several_attempts_are_one_amount(s):
    count_costs(s, r"""
import dashboard
def row(ident, engine, session, start, seconds, task="t"):
    return {"id": ident, "engine": engine, "model": "m", "title": ident, "cwd": "/x", "status": "success", "reason": "", "parent": "chat", "task_type": "review",
            "start": start, "end": start + seconds, "duration_s": seconds, "session": session, "task": task, "titled": True}
session = "00000000-0000-0000-0000-000000000001"
write(sessions / f"rollout-{session}.jsonl", turn(), told(10, 0, 0, 1, NOW - 900), told(20, 0, 0, 2, NOW - 100))
write(chats / "chat.jsonl", said("one", 5, NOW - 50))
write(chats / "agent-a.jsonl", said("two", 1, NOW - 50))
cost.update()
past = [row("second", "codex", session, NOW - 120, 60), row("first", "codex", session, NOW - 1000, 200), row("skipped", "agy", None, NOW - 1001, 0), row("other", "codex", None, NOW - 2000, 60, None)]
agents = [dashboard.agent("session", "claude", None, "", "/x", "working", NOW, [], "chat"), dashboard.agent("subagent", "claude", None, "", "/x", "working", NOW, [], "agent-a", "chat")]
shown = {a["id"]: a.get("cost") and round(a["cost"]["usd"] * 1e6) for a in dashboard.with_costs(agents + [dashboard.ended_run(r) for r in past], past)}
assert shown == {"chat": 500, "agent-a": 100, "second": 300, "first": None, "skipped": None, "other": None}, shown
def about(*others): return dashboard.with_costs([dashboard.ended_run(past[0])], [*past, *others])[0]["cost"]["about"]
assert not about() and about(row("lost", "agy", None, NOW - 500, 60)), "an attempt without a session is missing in the sum"
""")


def share_of_the_limit_needs_the_window_alone(s):
    count_costs(s, r"""
import dashboard
session, usage = "00000000-0000-0000-0000-000000000001", dashboard.usage
usage.cfg = cfg
agent = {"engine": "codex", "model": "gpt-a"}
work = [(session, NOW - 601, NOW - 299)]  # a run from 600 to 300 seconds ago
write(sessions / f"rollout-{session}.jsonl", turn(), told(10, 0, 0, 1, NOW - 400))
cost.update()
def share(*readings):
    usage.readings.clear()
    usage.readings.extend((NOW - ago - 2, NOW - ago, "codex", left, "5h", reset) for ago, left, reset in readings)
    return usage.share(agent, work)
assert share((610, 80, "9pm"), (290, 76, "9pm")) == 4
assert share((610, 80, "9pm"), (400, 78, "9pm"), (290, 76, "9pm"), (100, 50, "9pm")) == 4, "the checks right before and after"
for reason, readings in {"another window": [(610, 80, "9pm"), (290, 99, "2am")], "it began anew": [(610, 80, "9pm"), (290, 90, "9pm")], "no reset time": [(610, 80, ""), (290, 76, "")],
                         "too old": [(800, 80, "9pm"), (290, 76, "9pm")], "too late": [(610, 80, "9pm"), (100, 76, "9pm")], "only one": [(610, 80, "9pm")]}.items():
    assert share(*readings) is None, reason
write(sessions / "rollout-00000000-0000-0000-0000-000000000002.jsonl", turn(), told(10, 0, 0, 1, NOW - 295))
cost.update()
assert share((610, 80, "9pm"), (290, 76, "9pm")) is None, "another session used the limit too"
""")


def totals_follow_the_local_month(s):
    count_costs(s, r"""
def day(ago): return (datetime.now() - timedelta(days=ago)).strftime("%Y-%m-%d")
midnight = datetime.now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
write(chats / "chat.jsonl", said("last", 1, midnight.timestamp() - 1), said("first", 10, midnight.timestamp() + 1))
# Claude Code counted both requests in its own sums, and more from the time before.
known, old = {"claude-a": 1}, (midnight - timedelta(days=70)).strftime("%Y-%m-%d")
(chats.parent.parent / "stats-cache.json").write_text(json.dumps({"firstSessionDate": f"{old}T12:00:00.000Z", "lastComputedDate": datetime.now().strftime("%Y-%m-%d"),
    "dailyModelTokens": [{"date": (midnight - timedelta(days=1)).strftime("%Y-%m-%d"), "tokensByModel": {"claude-a": 1}}, {"date": midnight.strftime("%Y-%m-%d"), "tokensByModel": {"claude-a": 10}}],
    "modelUsage": {"claude-a": {"inputTokens": 5, "outputTokens": 11 + 100, "cacheReadInputTokens": 50, "cacheCreationInputTokens": 0}}}))
cost.update()
older = 5 * 10 + 50 * 1 + 100 * 100
found = worth.worth()
[line] = found["engines"]
assert round(found["month"] * 1e6) == 1000 and round(line["before"] * 1e6) == older + 100, found
assert (found["about_month"], found["about"], found["since"], line["price"]) == (False, True, old, 5), found
cost.update()
assert total() == older + 1100, "the old sums count once"
later = worth.totals((midnight + timedelta(days=40)).strftime("%Y-%m-%d"))
assert later["month"] == 0 and round(later["total"] * 1e6) == older + 1100, "a new month begins at 0"
""")


def first_scan_survives_a_restart_and_a_second_process(s):
    count_costs(s, r"""
import subprocess
for n in range(3):
    write(chats / f"chat-{n}.jsonl", *(said(f"{n}-{i}", 1) for i in range(300)))
cost.SAVE_BYTES, count, seen = 1, cost.Scan.claude, []
def dies(self, *args):
    seen.append(args)
    if len(seen) == 450:
        raise KeyboardInterrupt
    count(self, *args)
cost.Scan.claude = dies
try:
    cost.update()
    raise AssertionError("not interrupted")
except KeyboardInterrupt:
    pass
assert worth.worth() == {"counting": True} and dollars("chat-0") == 30000 and dollars("chat-1") == 14900
both = [subprocess.Popen([sys.executable, str(Path(sys.argv[1], "cost.py")), "--scan"], creationflags=d.NO_WINDOW) for _ in range(2)]
assert [p.wait() for p in both] == [0, 0]
assert total() == 90000 and [dollars(f"chat-{n}") for n in range(3)] == [30000] * 3
with sqlite3.connect(cost.RECORD) as db:
    assert db.execute("select count(*) from done").fetchone() == (1,)
db.close()
""")


def only_unread_parts_start_a_scan_process(s):
    count_costs(s, r"""
ident, started = "00000000-0000-0000-0000-000000000001", []
cost.BIG_BYTES = 2000
class Result: returncode = 0
cost.subprocess.run = lambda *args, **options: started.append(1) or Result
write(chats / "chat.jsonl", *(said(str(n), 1) for n in range(50)))
file = sessions / f"rollout-{ident}.jsonl"
write(file, turn(), *(told(n, 0, 0, 1) for n in range(50)))
cost.update()
assert started == [1]
cost.update(own_process=True)
write(chats / "chat.jsonl", said("new", 1))
file.unlink()
file.with_name(file.name + ".zst").write_bytes(b"x" * 3000)
with cost.closing(cost.connect()) as db:
    assert {name: size for name, _, size, _, _ in cost.changed_files(db)} == {"chat": len(said("new", 1)), ident: 0}
""")


def a_damaged_record_is_counted_anew(s):
    count_costs(s, r"""
import subprocess
write(chats / "chat.jsonl", *(said(str(n), 1) for n in range(300)))
cost.update()
assert total() == 30000
size = cost.RECORD.stat().st_size
aside = lambda: sorted(p.name for p in cost.RECORD.parent.glob("*.broken-?"))
for n, damage in enumerate((b"this is not a database " * 200, None), 1):
    if damage:
        worth.close()
        cost.RECORD.write_bytes(damage)
    else:  # pages in the middle, while the page has it open
        with cost.closing(cost.connect()) as db:
            db.execute("pragma wal_checkpoint(truncate)")
        with open(cost.RECORD, "r+b") as f:
            f.seek(4096)
            f.write(b"\xff" * (size - 4096))
    if os.name == "posix":
        scan = subprocess.run([sys.executable, str(Path(sys.argv[1], "cost.py")), "--scan"], capture_output=True, creationflags=d.NO_WINDOW)
        assert scan.returncode != 0 and len(aside()) == n - 1
        cost.update()
        assert cost.broken and len(aside()) == n - 1
        if worth.db:
            cost.update()
            assert cost.broken and len(aside()) == n - 1
        assert worth.worth() is None and worth.db is None
    for _ in range(4):
        worth.worth()
        try:
            cost.update()
        except OSError:
            pass  # still open on Windows
    assert total() == 30000 and aside() == [f"cost.sqlite.broken-{i}" for i in range(1, n + 1)], aside()

# One that is only locked stays.
with cost.closing(cost.connect()) as db:
    db.execute("begin exclusive")
    connect = sqlite3.connect
    cost.sqlite3.connect = lambda *args, **options: connect(*args, **{**options, "timeout": 0})
    write(chats / "chat.jsonl", said("new", 1))
    try:
        cost.update()
        raise AssertionError("not locked")
    except sqlite3.OperationalError:
        pass
assert len(aside()) == 2 and not cost.broken

cfg["prices"] = None
d.ROUTES.write_text(json.dumps(cfg))
assert cost.settings()[0]["models"] == cost.PRICES["models"]
""")


def agy_conversations_are_counted(s):
    count_costs(s, r"""
def field(n, value):
    def varint(v): return bytes([v & 127 | 128]) + varint(v >> 7) if v > 127 else bytes([v])
    return varint(n << 3) + varint(value) if isinstance(value, int) else varint(n << 3 | 2) + varint(len(value)) + value
def step(model, new, output, cached): return field(1, field(19, model) + field(4, field(2, new) + field(3, output) + field(5, cached))) + field(2, bytes([1]))
with sqlite3.connect(talks / "talk.db") as db:
    db.execute("create table steps (idx integer, metadata blob)")
    db.execute("create table gen_metadata (idx integer, data blob)")
    db.execute("insert into steps values (1, ?)", (field(1, field(1, int(NOW))),))
    db.executemany("insert into gen_metadata values (?, ?)", [(0, step(b"gemini-a-high", 300, 5, 0)), (1, step(b"gemini-a-high", 7, 1, 300))])
db.close()
(talks / "broken.db").write_bytes(b"not a database, but long enough to be looked at")
names = sorted(os.listdir(talks))
cost.update()
found = worth.of_task([("talk", 0, ALL)])
assert round(found["usd"] * 1e6) == 3000 + 500 + 70 + 100 + 300 and not found["about"], found
assert worth.worth()["total"] and sorted(os.listdir(talks)) == names, "a broken record does not stop the count, and nothing is left next to one"
""")


def one_failed_usage_check_keeps_the_last_numbers(s):
    usage, good, failed = dashboard.Usage(), [(62, "5h", "9pm")], ["could not read usage - if you are signed out, run: x"]
    usage.busy = True  # so that nothing is asked for real
    for rows, age, left in ((failed, 500, 1), (failed, 700, 0), (["not signed in - run: x"], 60, 0), (["not installed"], 60, 0)):
        usage.show("claude", "Claude", good)
        usage.at, then = time.time(), time.time() - age
        usage.accounts["claude"]["at"] = then
        assert usage.get()["at"] == usage.at
        usage.show("claude", "Claude", rows)
        shown = usage.get()
        assert len(shown["accounts"][0]["windows"]) == left and (shown["at"] == then) == bool(left), (rows, age, shown)
    usage.show("claude", "Claude", good)
    assert usage.get()["at"] == usage.at, "new numbers have the time of the check again"


def a_viewer_keeps_the_dashboard_running(s):
    with Hub(s, idle=2) as hub:
        hub.network.write_text("127.0.0.1 Home")
        cookie = hub.visit("/?key=" + hub.share("switch", on=True)["link"].partition("=")[2])[2]
        end = time.time() + 5
        while time.time() < end:
            assert hub.visit("/api/state", cookie)[0] == 200
            time.sleep(0.3)
        end = time.time() + 30
        while hub.server.poll() is None:
            assert time.time() < end, "devices that are not allowed must not keep it running"
            try:
                hub.visit("/?ask")
            except OSError:
                pass
            time.sleep(0.3)


def all_engines_fail(s):
    code, r = s.run(codex="auth", agy="empty")
    assert code == 3 and r["engine_used"] is None and statuses(r) == ["auth", "empty_output"], r
    code, r = s.run("--task-type", WRITE, "--cwd", str(s.cwd), "--engine", "codex", codex="empty", ranks=["agy", d.SUBAGENT])
    assert code == 3 and statuses(r) == ["empty_output"] and not r["fallback_triggered"], r
    code, r = s.run("--task-type", WRITE, "--cwd", str(s.cwd), "--engine", "agy", agy="auth")
    assert code == 3 and statuses(r) == ["auth"], r


def subagent_route(s):
    code, r = s.run(ranks=[d.SUBAGENT, "codex"])
    assert (code, r["delegate_to"], r["attempts"]) == (2, d.SUBAGENT, []), r
    code, r = s.run(codex="auth", ranks=["codex", d.SUBAGENT])
    assert (code, statuses(r)) == (2, ["auth"]), r


def no_saving(cfg):
    cfg["save_below_pct"] = 0


def low_agy_quota_is_skipped(s):
    usage = "Gemini models  weekly  4% left\nClaude and GPT models  weekly  0% left"
    assert statuses(s.run(ranks=AGY_FIRST, usage=usage, edit=no_saving)[1]) == ["low_quota", "success"]
    assert statuses(s.run(ranks=AGY_FIRST, usage=usage.replace("4%", "40%"))[1]) == ["success"]
    assert statuses(s.run(ranks=AGY_FIRST, usage="Gemini models  4% used")[1]) == ["success"]


def low_codex_quota_is_skipped(s):
    _, r = s.run(codex_used="96", edit=no_saving)
    assert statuses(r) == ["low_quota", "success"] and "4% left of 7d limit" in r["attempts"][0]["reason"], r
    assert statuses(s.run(codex_used="95", edit=no_saving)[1]) == ["success"]
    assert "5% left" in s.run("--status", codex_used="95")[1]["quota"]["codex"]


def larger_tasks_need_more_quota(s):
    large = "architecture_or_multifile"
    for edit in (no_saving, lambda cfg: (no_saving(cfg), cfg.pop("min_remaining_pct_by_task"))):  # an older routes.json has no such key
        r = s.run(codex_used="80", task=large, edit=edit)[1]
        assert statuses(r) == ["low_quota", "success"] and "minimum is 25% for " + large in r["attempts"][0]["reason"], r
    assert statuses(s.run(codex_used="75", task=large, edit=no_saving)[1]) == statuses(s.run(codex_used="80", edit=no_saving)[1]) == ["success"]
    routes = s.run("--dry-run", codex_used="80", ranks=CODEX_FIRST, edit=no_saving)[1]["routes"]
    assert (routes[large]["chosen"], routes[WRITE]["chosen"]) == ("agy", "codex") and "minimum is 25%" in routes[large]["reason"], routes
    r = s.run("--task-type", large, "--cwd", str(s.cwd), "--engine", "codex", edit=no_saving)[1]
    assert s.run("--resume", r["session"], codex_used="80", edit=no_saving)[0] == 0, "a running conversation keeps the normal minimum"
    for bad in (25, {"nope": 1}, {large: -1}, {large: True}):
        assert "min_remaining_pct_by_task" in s.run(edit=lambda cfg: cfg.update(min_remaining_pct_by_task=bad))[1]["error"], bad


def only_agy_is_told_to_ignore_its_plugins(s):
    def prompt(engine, task=WRITE, edit=None, **options):
        return json.loads(s.run(ranks=[engine], task=task, edit=edit, **{engine: "echo"}, **options)[1]["output"])["prompt"]

    note = d.PROMPT_NOTES["agy"]
    assert json.loads((HERE / "routes.json").read_text(encoding="utf-8"))["engines"]["agy"]["prompt_note"] == note
    assert prompt("agy") == prompt("agy", edit=lambda cfg: cfg["engines"]["agy"].pop("prompt_note")) == note + " hi"
    assert prompt("codex") == prompt("agy", "browser_or_apps") == prompt("agy", edit=lambda cfg: cfg["engines"]["agy"].update(prompt_note="")) == "hi"
    assert "prompt_note" in s.run(edit=lambda cfg: cfg["engines"]["agy"].update(prompt_note=5))[1]["error"]


def task_args_apply_to_their_task_only(s):
    def edit(cfg):
        cfg["engines"]["codex"]["task_args"] = {WRITE: ["-c", "effort=low"]}

    assert json.loads(s.run(codex="echo", edit=edit)[1]["output"])["args"][-2:] == ["-c", "effort=low"]
    assert "effort=low" not in json.loads(s.run(codex="echo", edit=edit, task=REVIEW)[1]["output"])["args"]

    def models(cfg):
        cfg["engines"]["codex"]["task_args"] = {WRITE: ["--model", "task-model"]}
        cfg["engines"]["codex"]["write"][2:2] = ["-m", "template-model"]

    code, r = s.run("--task-type", WRITE, "--cwd", str(s.cwd), "--engine", "codex", "--model", "picked", codex="echo", edit=models)
    args = json.loads(r["output"])["args"]
    assert code == 0 and args.count("--model") == 1 and args[args.index("--model") + 1] == "picked", args
    assert not any(a in args for a in ("-m", "task-model", "template-model")), args
    assert json.loads((s.logs / "delegate.log.jsonl").read_text().splitlines()[-1])["model"] == "picked"
    code, r = s.run("--resume", r["session"], codex="echo", edit=models)
    args = json.loads(r["output"])["args"]
    assert code == 0 and args[-3:] == ["resume", "codex-session", "-"] and args.count("-") == 1, r
    assert args.count("--model") == 1 and args[args.index("--model") + 1] == "picked", args
    assert args[args.index("-C") + 1] == str(s.cwd) and "workspace-write" in args, args


def old_run_files_are_deleted(s):
    old = s.logs / "runs" / "old.txt"
    old.parent.mkdir(parents=True)
    old.write_text("x")
    os.utime(old, (time.time() - 40 * 86400,) * 2)
    _, r = s.run()
    assert not old.exists() and Path(r["output_path"]).exists()


def prompt_arrives_intact_and_api_keys_do_not(s):
    prompt = 'line one\nline "two" & %PATH% {cwd} \u00fc'
    got = json.loads(s.run(codex="echo", prompt=prompt)[1]["output"])
    assert got["prompt"] == prompt and got["keys"] == [], got


def cmd_shim_rejects_an_unsafe_prompt(s):
    prompt = "one\ntwo & three"
    code, r = s.run(ranks=["agy"], agy="echo", prompt=prompt)
    if os.name == "nt":
        assert code == 3 and "refusing" in r["attempts"][0]["reason"], r
    else:
        assert json.loads(r["output"])["prompt"].endswith("\n\n" + prompt), r


def long_output_is_truncated(s):
    _, r = s.run(codex="long")
    assert r["output"].startswith("x" * 6000 + "\n[truncated"), len(r["output"])


def partial_edits_are_stashed(s):
    s.repo()
    code, r = s.run(codex="partial", agy="write")
    assert (code, statuses(r)) == (0, ["other_error", "success"]), r
    assert "new.txt" in r["files_changed"] and "partial.txt" not in r["files_changed"], r
    assert not (s.cwd / "partial.txt").exists() and "orchestrator: partial codex" in s.git("stash", "list")
    assert r["stash_refs"][0]["commit"] == s.git("rev-parse", "stash@{0}"), r


def dirty_tree_is_protected(s):
    s.repo()
    (s.cwd / "a.txt").write_text("my own edit")
    code, r = s.run()
    assert code == 4 and "--allow-dirty" in r["error"], r
    args = ("--task-type", WRITE, "--cwd", str(s.cwd), "--allow-dirty")
    code, r = s.run(*args, codex="partial", ranks=["codex"])
    assert code == 3 and statuses(r) == ["other_error"] and s.git("stash", "list") == "" and r["partial"] and r["session"] == "codex-session", r
    assert (r["files_changed_by_run"], r["dirty_before"]) == ({"partial.txt": "added"}, ["a.txt"]) and "changed_by_run_and_dirty_before" not in r, r
    assert (s.cwd / "a.txt").read_text() == "my own edit"
    (s.cwd / "partial.txt").unlink()
    code, r = s.run(*args, codex="write")
    assert code == 0 and "new.txt" in r["files_changed"] and "a.txt" not in r["files_changed"], r


def unfinished_edits_are_handed_over(s):
    s.repo()
    args = ("--task-type", WRITE, "--cwd", str(s.cwd), "--allow-dirty")
    (s.cwd / "partial.txt").write_text("mine")
    (s.cwd / "\u00fc b.txt").write_text("mine")
    code, r = s.run(*args, agy="partial", codex="echo", ranks=AGY_FIRST)
    assert (code, statuses(r)) == (0, ["other_error", "success"]) and (s.cwd / "partial.txt").read_text() == "half" and not s.git("stash", "list"), r
    assert r["files_changed_by_run"] == {"partial.txt": "modified"} and sorted(r["dirty_before"]) == ["partial.txt", "\u00fc b.txt"], r
    assert r["changed_by_run_and_dirty_before"] == ["partial.txt"], r
    told = json.loads(r["output"])["prompt"]
    assert told.endswith(" hi") and "agy ended with other_error (boom, request id 1429401)" in told, told
    assert "partial.txt (modified, had uncommitted edits before)" in told and "b.txt" not in told and "keep what is right" in told, told

    (s.cwd / "partial.txt").unlink()
    (s.cwd / "\u00fc b.txt").unlink()
    code, r = s.run(*args, agy="partial", ranks=["agy", d.SUBAGENT])  # the tree was clean, but --allow-dirty never stashes
    assert code == 2 and "partial.txt (added)" in r["handover"] and r["files_changed_by_run"] == {"partial.txt": "added"} and not s.git("stash", "list"), r
    assert "handover" not in s.run(*args, agy="empty", ranks=["agy", d.SUBAGENT])[1]
    assert "changed while it ran" in r["handover"] and "never revert or delete" in r["handover"], r
    names = {"R&D 100%.txt": "added", **{f"{i:04}.txt": "added" for i in range(5000)}}
    told = d.handover_text([("agy", "timeout", 'x, it was running: a "b"', names), ("codex", "timeout", "x", {"R&D.txt": "added"})], ())
    shown = told.count(".txt (added)")
    assert 100 < shown < 200 and len(told) < 4000 and f" and {5001 - shown} more, see git status." in told and "ran: 1 more, see git status." in told, told
    assert not re.search(d.CMD_UNSAFE, told)

    for i in range(203):
        (s.cwd / f"{i}.txt").write_text("mine")
    (s.cwd / "partial.txt").write_text("mine")  # sorted behind the paths that are shown
    r = s.run(*args, agy="partial", ranks=["agy"])[1]
    assert (len(r["dirty_before"]), r["dirty_before_not_shown"], r["changed_by_run_and_dirty_before"]) == (200, 4, ["partial.txt"]), r
    assert "files_changed_by_run_not_shown" not in r and d.capped("x", names)["x_not_shown"] == 4801 and len(d.capped("x", names)["x"]) == 200
    s.git("clean", "-fdq")

    inner = s.cwd / "sub"  # a snapshot does not see into a repository inside the project
    inner.mkdir()
    (inner / "x.txt").write_text("x")
    for command in (("init", "-q"), ("add", "-A"), ("commit", "-qm", "init")):
        s.git("-C", "sub", *command)
    s.git("add", "-A")
    s.git("commit", "-qm", "sub")
    for mode in ("nested", "nested_and_outer"):
        s.git("-C", "sub", "checkout", "-q", ".")
        code, r = s.run(*args, agy=mode, ranks=AGY_FIRST)
        assert code == 3 and statuses(r) == ["other_error"] and "unknown" in r["reason"] and r["partial"] and r["files_changed_by_run"] is None, r

    (s.cwd / ".git" / "index").write_text("broken")  # now nobody knows what a run changes
    code, r = s.run(*args, agy="partial", ranks=AGY_FIRST)
    assert code == 3 and statuses(r) == ["other_error"] and "unknown" in r["reason"] and r["files_changed_by_run"] is None, r


def a_run_without_changes_is_pointed_out(s):
    s.repo()
    flag, stop, said = s.tmp / "r.unchanged", threading.Event(), []
    watcher = threading.Thread(target=d.watch_for_changes, args=(s.cwd, s.cwd, d.snapshot(s.cwd, s.cwd), flag, stop, lambda: said.append(1), 0.1, 0.1))
    watcher.start()
    wait_for(flag.exists)
    time.sleep(0.5)
    (s.cwd / "a.txt").write_text("changed")
    watcher.join(20)
    assert said == [1] and not flag.exists() and not watcher.is_alive(), "said once, and taken back after the first change"

    assert d.snapshot(s.cwd, s.cwd, 0.0001) is None, "a git that hangs is given up"

    code = "import sys; sys.path.insert(0, sys.argv.pop(1)); import delegate as d; d.UNCHANGED_SECONDS = 0.2; sys.exit(d.main(sys.argv[1:]))"

    def run(task, code=code):
        args = s.prepare("--task-type", task, "--cwd", str(s.cwd), "--allow-dirty", "--prompt", "hi", agy="hang", ranks=["agy"], task=task,
                         edit=lambda cfg: cfg["engines"]["agy"].update(stall_seconds=2))
        return subprocess.Popen([sys.executable, "-c", code, str(HERE), *args], env=s.run_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                creationflags=d.NO_WINDOW)

    # In a huge project a look takes long. It is then taken less often, and the end of a run does not wait for it.
    slow = ("import sys, threading, time; sys.path.insert(0, sys.argv[1]); import delegate as d; from pathlib import Path; looks, stop = [], threading.Event()\n"
            "d.snapshot = lambda *_: (looks.append(1), time.sleep(0.4))\n"
            "threading.Timer(2.5, stop.set).start(); d.watch_for_changes(None, None, 1, Path('no-such-flag'), stop, None, 0.1, 0.1); print(len(looks))")
    slower = code.replace("sys.exit(", "import time; real = d.snapshot; d.snapshot = lambda *a: time.sleep(9) if a[2:] else real(*a); sys.exit(")
    looks = subprocess.Popen([sys.executable, "-c", slow, str(HERE)], stdout=subprocess.PIPE, text=True, creationflags=d.NO_WINDOW)
    with run(WRITE, slower) as p:
        assert all(a["duration_s"] < 6 for a in json.loads(p.communicate()[0])["attempts"]), "the run waited for the look"
    assert looks.communicate()[0].strip() == "1"

    add_chat(s)
    with Hub(s) as hub, run(WRITE) as p:
        shown = lambda: next((a for a in hub.get("/api/state")["agents"] if a["kind"] == "delegate" and a["state"] == "working"), {})
        wait_for(lambda: shown().get("unchanged"))
        out, err = p.communicate()
    assert err.splitlines() == ["no file changed yet after 5 minutes"] and len(json.loads(out)["attempts"]) == 2, err
    assert not list((s.logs / "active").iterdir())
    with run(REVIEW) as p:
        assert p.communicate()[1] == "", "a read-only run changes nothing"


def review_is_read_only_and_allows_a_dirty_tree(s):
    s.repo()
    (s.cwd / "a.txt").write_text("my own edit")
    code, r = s.run(codex="echo", task=REVIEW)
    assert code == 0 and "read-only" in json.loads(r["output"])["args"], r
    code, resumed = s.run("--resume", r["session"], codex="echo", prompt="correct this")
    got = json.loads(resumed["output"])
    assert code == 0 and got["prompt"] == "correct this" and "read-only" in got["args"], resumed
    assert got["args"][-3:] == ["resume", "codex-session", "-"] and got["args"].count("-") == 1, got


def resumes_keep_the_engine_and_model(s):
    args = ("--task-type", WRITE, "--cwd", str(s.cwd), "--engine", "agy", "--model", "picked")
    code, r = s.run(*args, agy="echo")
    assert code == 0 and r["session"] == "agy-session", r
    code, r = s.run("--resume", r["session"], agy="echo", prompt="fix it")
    got = json.loads(r["output"])
    assert code == 0 and got["prompt"] == "fix it" and got["args"][-2:] == ["--conversation", "agy-session"], r
    assert got["args"].count("--model") == 1 and got["args"][got["args"].index("--model") + 1] == "picked", got
    assert r["session"] == "agy-session"
    code, r = s.run("--resume", r["session"], agy="empty", ranks=["agy", "codex", d.SUBAGENT])
    assert code == 3 and statuses(r) == ["empty_output"] and r["reason"].endswith("start again with a complete prompt and without --resume"), r
    code, r = s.run("--resume", "agy-session", agy="auth")
    assert code == 3 and statuses(r) == ["auth"] and r["reason"].endswith("start again with a complete prompt and without --resume"), r
    rows = [json.loads(line) for line in (s.logs / "delegate.log.jsonl").read_text().splitlines()]
    assert len(rows) == 4 and all(row["session"] == "agy-session" and row["model"] == "picked" for row in rows), rows
    assert [row.get("resumed", False) for row in rows] == [False, True, True, True], rows
    code, r = s.run("--resume", "agy-session", edit=lambda c: c["engines"]["agy"].pop("resume_args"))
    assert code == 4 and "resume_args" in r["error"], r
    s.cwd.rmdir()
    code, r = s.run("--resume", "agy-session")
    assert code == 4 and "not a directory" in r["error"], r


def failed_review_leaves_the_users_edits_alone(s):
    s.repo()
    code, r = s.run(codex="partial", task=REVIEW)
    assert code == 3 and (s.cwd / "partial.txt").exists() and s.git("stash", "list") == "", r


def project_state(s):
    return s.git("rev-parse", "HEAD"), (s.cwd / ".git/index").read_bytes(), s.git("stash", "list")


def copy_case(s, code, exit_code=0):
    """Run with this project's own log and Git settings, including when interrupting one Git command."""
    s.repo()
    s.prepare()
    setup = """
import os, sys, json
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import delegate as d
root = d.git('.', 'rev-parse', '--show-toplevel')
"""
    r = subprocess.run([sys.executable, "-c", setup + code, str(HERE)], cwd=s.cwd, env=s.env, capture_output=True, creationflags=d.NO_WINDOW)
    assert r.returncode == exit_code, r.stderr
    return json.loads(r.stdout) if r.stdout else None


def locked_path_stops_the_whole_apply(s):
    if os.name != "nt":
        return
    info = copy_case(s, """
Path('b.txt').write_text('my edits')
info = d.make_copy({}, root, 'locked')
tree = Path(info['worktree'])
(tree / 'a.txt').write_text('change')
(tree / 'b.txt').unlink()
print(json.dumps(info))
""")
    before = project_state(s)
    with (s.cwd / "b.txt").open("rb"):
        code, result = s.run("--apply", info["run_id"])
    assert code == 0 and result.get("conflicts") == ["b.txt"] and not result.get("applied"), result
    assert (s.cwd / "a.txt").read_text() == "a" and (s.cwd / "b.txt").read_text() == "my edits"
    assert Path(info["worktree"]).exists() and project_state(s) == before


def interrupted_apply_restores_only_missing_files(s):
    info = copy_case(s, """
Path('b.txt').write_text('old')
Path('c.txt').write_text('dirty')
info = d.make_copy({}, root, 'interrupted')
tree = Path(info['worktree'])
for name in ('a.txt', 'b.txt', 'c.txt'):
    (tree / name).write_text('new')
Path('later.txt').write_text('added after the copy')
git = d.git
def interrupt(folder, *args, **kw):
    if args[0] == 'apply' and '--index' in args and '--check' not in args:
        assert git(folder, *args[:-1], '--include=a.txt', args[-1], **kw) is not None
        Path('b.txt').unlink()
        Path('c.txt').unlink()
        print(json.dumps(info), flush=True)
        os._exit(23)  # die without releasing either marker
    return git(folder, *args, **kw)
d.git = interrupt
d.apply_copy(info['run_id'])
""", exit_code=23)
    before = project_state(s)
    ident = info["run_id"]
    ref = "refs/orchestrator/" + ident
    assert not (s.cwd / "c.txt").exists()
    (s.cwd / "b.txt").write_text("edited after interruption")
    code, r = s.run("--apply", ident)
    assert code == 0 and r.get("before_apply") == s.git("rev-parse", ref) and not r.get("applied"), r
    assert r["changed_since_apply"] == {"a.txt": "modified", "b.txt": "modified"}, r
    assert (s.cwd / "c.txt").read_text() == "dirty" and (s.cwd / "a.txt").read_text() == "new"
    assert (s.cwd / "b.txt").read_text() == "edited after interruption"
    assert s.git("show", ref + ":later.txt") == "added after the copy" and Path(info["worktree"]).is_dir()
    assert project_state(s) == before


def skipped_deletion_is_not_a_success(s):
    result = copy_case(s, """
info = d.make_copy({}, root, 'deletion')
tree = Path(info['worktree'])
(tree / 'a.txt').unlink()
(tree / 'new.txt').write_text('new')
git = d.git
def skip(folder, *args, **kw):
    if args[0] == 'apply' and '--index' in args and '--check' not in args:
        args = (*args[:-1], '--exclude=a.txt', args[-1])
    return git(folder, *args, **kw)
d.git = skip
print(json.dumps(d.apply_copy(info['run_id'])))
""")
    assert not result.get("applied") and result["changed_since_apply"] == {"new.txt": "added"}, result
    ref = "refs/orchestrator/" + result["run_id"]
    assert Path(result["worktree"]).is_dir() and s.git("rev-parse", ref) == result["before_apply"]
    assert (s.cwd / "a.txt").exists() and s.run("--apply", result["run_id"])[1].get("applied")
    assert not (s.cwd / "a.txt").exists() and not s.git("for-each-ref", ref)


def committed_copy_keeps_history_and_discards_only_cache(s):
    info = copy_case(s, """
Path('.gitignore').write_text('__pycache__/')
print(json.dumps(d.make_copy({}, root, 'commit')))
""")
    before = project_state(s)
    tree = Path(info["worktree"])
    assert s.git("-C", str(tree), "rev-parse", "HEAD^") == before[0]
    (tree / "a.txt").write_text("committed")
    s.git("-C", str(tree), "commit", "-qam", "edit")
    (tree / "__pycache__").mkdir()
    (tree / "__pycache__/module.cpython-313.pyc").write_bytes(b"cache")
    code, r = s.run("--apply", info["run_id"])
    assert code == 0 and r.get("applied") and r.get("ignored_files") == 1 and not tree.exists(), r
    assert (s.cwd / "a.txt").read_text() == "committed" and project_state(s) == before


def unused_copies_are_removed(s):
    copy_case(s, """
from unittest.mock import patch
git = d.git
def failed_add(root, *args, **kw):
    return None if 'worktree' in args and 'add' in args else git(root, *args, **kw)
for failure in (patch.object(d, 'git', failed_add), patch.object(d, 'claim_file', return_value=False)):
    with failure:
        try:
            d.make_copy({}, root, 'setup failed')
            raise AssertionError('setup should have failed')
        except d.UsageError:
            pass
    assert not list(Path('../worktrees').iterdir())
d.claim(root)
""")
    args = ("--cwd", str(s.cwd), "--parallel", "--task-type", WRITE, "--engine", "agy")
    code, r = s.run(*args, agy="auth")
    assert code == 3 and "worktree" not in r and not list((s.tmp / "worktrees").iterdir()), r


def apply_warning_keeps_the_answer_and_private_files(s):
    marker = copy_case(s, "print(json.dumps(str(d.claim(root))))")
    (s.cwd / ".gitignore").write_text(".env")
    code, r = s.run("--cwd", str(s.cwd), "--parallel", "--task-type", WRITE, "--engine", "codex")
    assert code == 0 and "worktree" in r, r
    Path(marker).unlink()
    tree = Path(r["worktree"])
    (tree / ".env").write_text("keep")
    ref = "refs/orchestrator/" + r["run_id"]
    s.git("update-ref", ref, "HEAD")  # the backup cannot safely be made
    code, resumed = s.run("--resume", r["session"], codex="write")
    assert code == 0 and resumed["session"] == r["session"] and resumed["output"] == "done", resumed
    assert resumed["files_changed_by_run"] == {"new.txt": "added"} and resumed["warnings"], resumed
    assert Path(resumed["worktree"]) == tree and not (s.cwd / "new.txt").exists()
    s.git("update-ref", "-d", ref, "HEAD")
    code, applied = s.run("--apply", r["run_id"])
    assert code == 0 and applied["applied"] and applied["ignored_files"] == 1 and ".env" in applied["warning"], applied
    assert (tree / ".env").read_text() == "keep" and not (s.cwd / ".env").exists()


def parallel_writers_keep_the_index_and_bring_every_change_back(s):
    s.cwd = s.tmp / "worktrees" / "Grünes Haus"
    s.cwd.mkdir(parents=True)
    s.repo()
    s.git("config", "core.autocrlf", "true")
    (s.cwd / "a.txt").write_text("saved")
    s.git("stash", "push", "-q")
    (s.cwd / "a.txt").write_text("staged")
    s.git("add", "a.txt")
    (s.cwd / "a.txt").write_text("unstaged")
    (s.cwd / ".gitignore").write_text(".env\nnode_modules/\n")
    (s.cwd / ".env").write_text("ignored")
    (s.cwd / "node_modules").mkdir()
    (s.cwd / "node_modules/x").touch()
    (s.cwd / "data.bin").write_bytes(b"\x00old")
    (s.cwd / "lines.txt").write_bytes(b"one\r\ntwo\r\nthree\r\nfour\r\n")
    before = project_state(s)
    args = ("--task-type", WRITE, "--cwd", str(s.cwd), "--parallel", "--engine", "codex")
    with s.start(*args, "--allow-dirty", "--prompt", "first", codex="sleep") as first:
        try:
            wait_for(lambda: (s.cwd / "started.txt").exists() or first.poll() is not None)
            assert s.run("--status")[1]["worktrees"] == []
            code, r = s.run(*args, "--title", "Second", codex="copy")
            assert code == 0 and r.get("apply_with") == "delegate.py --apply " + r["run_id"], r
            copy = s.cwd.parent / f"{s.cwd.name}-{r['run_id']}"
            assert Path(r["worktree"]) == copy and (copy / "neu ä.txt").exists(), r
            assert set(r["files_changed_by_run"]) == {"a.txt", "data.bin", "neu ä.txt", "lines.txt"}, r
            assert (s.cwd / "a.txt").read_text() == "unstaged" and not (s.cwd / "neu ä.txt").exists()
            item, = s.run("--status")[1]["worktrees"]
            assert item["title"] == "Second" and item["state"] == "waiting" and item["age_s"] >= 0
            assert s.run("--apply", r["run_id"])[1]["apply_with"] == r["apply_with"]
        finally:
            s.let_go()
        out, err = first.communicate()
        assert first.returncode == 0 and "worktree" not in json.loads(out), (out, err)
    (s.cwd / "lines.txt").write_bytes(b"first\r\ntwo\r\nthree\r\nfour\r\n")
    code, applied = s.run("--apply", r["run_id"])
    assert code == 0 and applied.get("applied") and not copy.exists(), applied
    assert s.run("--apply", r["run_id"])[1]["message"] == "already applied"
    assert (s.cwd / "survived.txt").exists() and not (s.cwd / "a.txt").exists()
    assert (s.cwd / "neu ä.txt").read_bytes() == b"new\r\n"
    assert (s.cwd / "lines.txt").read_bytes() == b"first\r\ntwo\r\nthree\r\nlast\r\n"
    assert (s.cwd / "data.bin").read_bytes() == b"\x00\xff\x01" and (s.cwd / ".env").read_text() == "ignored"
    assert project_state(s) == before and not s.run("--status")[1]["worktrees"]


def failed_copy_resumes_and_conflicts_leave_every_file_alone(s):
    s.repo()
    args = ("--task-type", WRITE, "--cwd", str(s.cwd), "--parallel", "--engine", "codex")
    with s.start(*args[:-1], "agy", "--prompt", "first", agy="sleep") as first:
        try:
            wait_for(lambda: (s.cwd / "started.txt").exists() or first.poll() is not None)
            code, r = s.run(*args, codex="partial", edit=lambda cfg: cfg.update(worktrees_dir=str(s.tmp / "copies")))
            assert code == 3 and r.get("partial") and r["session"] == "codex-session", r
            copy = Path(r["worktree"])
            assert copy.parent == s.tmp / "copies" and (copy / "partial.txt").read_text() == "half"
            assert not (s.cwd / "partial.txt").exists() and not s.git("stash", "list")
        finally:
            s.let_go()
        first.communicate()
    (copy / "a.txt").write_text("from copy")
    (s.cwd / "a.txt").write_text("from project")
    def contents():
        return {p.name: p.read_bytes() for p in s.cwd.iterdir() if p.is_file()}, project_state(s)
    before = contents()
    code, resumed = s.run("--resume", r["session"], codex="write")
    assert code == 0 and resumed.get("conflicts") == ["a.txt"] and Path(resumed["worktree"]) == copy, resumed
    assert contents() == before and (copy / "new.txt").exists() and (copy / "partial.txt").exists()
    assert s.run("--apply", r["run_id"])[1]["conflicts"] == ["a.txt"] and contents() == before
    assert s.run("--apply", str(s.cwd))[0] == 4
    # Even a replacement directory with the original Git link does not belong to the run.
    saved = s.tmp / "saved"
    copy.rename(saved)
    copy.mkdir()
    shutil.copyfile(saved / ".git", copy / ".git")
    (copy / "mine").write_text("keep")
    assert s.run("--apply", r["run_id"])[0] == 4 and (copy / "mine").read_text() == "keep" and contents() == before
    copy.rename(s.tmp / "replacement")
    saved.rename(copy)
    (s.cwd / "a.txt").write_text("a")
    assert s.run("--apply", r["run_id"])[1].get("applied") and not copy.exists()
    assert (s.cwd / "new.txt").exists() and (s.cwd / "partial.txt").read_text() == "half"


def parallel_only_needs_git_for_writes(s):
    args = ("--cwd", str(s.cwd), "--parallel", "--task-type")
    code, r = s.run(*args, WRITE)
    assert code == 4 and "Git repository" in r["error"], r
    assert s.run(*args, REVIEW, task=REVIEW)[0] == 0


def copy_applies_when_the_project_is_free_again(s):
    s.repo()
    before = project_state(s)
    args = ("--cwd", str(s.cwd), "--parallel", "--task-type", WRITE, "--prompt", "first")
    with s.start(*args, codex="sleep") as first:
        wait_for(lambda: (s.cwd / "started.txt").exists() or first.poll() is not None)
        with s.start(*args, codex="wait_write") as second:
            wait_for(lambda: (s.tmp / "worktrees").exists() or second.poll() is not None)
            s.let_go()
            first.communicate()
            (s.bin / "second").touch()
            out, err = second.communicate()
            assert first.returncode == second.returncode == 0, (out, err)
    result = json.loads(out)
    assert result.get("applied") and "worktree" not in result, result
    assert (s.cwd / "new.txt").exists() and (s.cwd / "survived.txt").exists() and project_state(s) == before


def second_write_run_is_refused_until_the_first_is_settled(s):
    with s.start(codex="sleep") as first:
        first.stdin.write(b"hi")
        first.stdin.close()
        wait_for(lambda: list((s.logs / "running").glob("*")))
        code, r = s.run()
        assert code == 4 and "another write run" in r["error"], r
        assert s.run(task=REVIEW)[0] == 0
        wait_for(lambda: (s.cwd / "started.txt").exists())
        first.kill()
    assert s.run()[0] == 4, "a killed run must keep the tree reserved"
    s.let_go()
    wait_for(lambda: (s.cwd / "survived.txt").exists())
    next((s.logs / "running").glob("*")).unlink()
    assert s.run()[0] == 0 and s.run(prompt=" ")[0] == 4 and s.run()[0] == 0


def stopped_run_kills_its_engine_and_keeps_the_marker(s):
    if os.name == "nt":
        return  # Windows has no SIGTERM: terminate() is the hard kill tested above
    with s.start(codex="sleep") as p:
        p.stdin.write(b"hi")
        p.stdin.close()
        wait_for(lambda: (s.cwd / "started.txt").exists())
        p.terminate()
    assert s.run()[0] == 4, "a stopped run must keep the tree reserved"
    s.let_go()
    time.sleep(1)
    assert not (s.cwd / "survived.txt").exists(), "the engine outlived the stopped run"


def result_survives_a_deleted_marker(s):
    with s.start(codex="sleep") as p:
        p.stdin.write(b"hi")
        p.stdin.close()
        wait_for(lambda: (s.cwd / "started.txt").exists())
        next((s.logs / "running").glob("*")).unlink()
        s.let_go()
        assert json.loads(p.stdout.read())["engine_used"] == "codex"


def no_fallback_after_a_partial_edit_outside_git(s):
    code, r = s.run(codex="partial")
    assert code == 3 and statuses(r) == ["other_error"] and "partial.txt" in r["reason"] and r["warnings"], r
    assert r["partial"] is True and r["session"] == "codex-session", "the next step can build on the edits"


def corrupt_cooldown_file_is_ignored(s):
    for content in ("{broken", "[]", '{"codex": 5}'):
        s.cooldowns.write_text(content)
        assert statuses(s.run()[1]) == ["success"], content


def missing_binary_is_skipped(s):
    def edit(cfg):
        for mode in ("write", "read_only"):
            cfg["engines"]["codex"][mode][0] = "no-such-cli"

    assert statuses(s.run(edit=edit)[1]) == ["not_installed", "success"]


def bad_config_and_usage_exit_4(s):
    code, r = s.run(edit=lambda c: c["routes"].update({REVIEW: ["gpt"]}))
    assert code == 4 and "unknown engines: gpt" in r["error"], r
    code, r = s.run(edit=lambda c: c["routes"].pop(REVIEW))
    assert code == 4 and "missing route" in r["error"], r
    with s.start("--nonsense") as own_process:
        assert json.loads(own_process.communicate(b"", 60)[0])["error"] and own_process.returncode == 4
    assert [s.run("--nonsense")[0], s.run("--task-type", "x")[0], s.run(prompt=" ")[0]] == [4, 4, 4]
    code, r = s.run("--resume", "unknown")
    assert code == 4 and "unknown session" in r["error"], r
    for args in (("--task-type", WRITE), ("--cwd", str(s.cwd)), ("--engine", "codex"), ("--model", "picked")):
        assert s.run("--resume", "unknown", *args)[0] == 4
    assert s.run("--engine", "unknown")[0] == 4 and s.run("--model", "picked")[0] == 4
    assert s.run(edit=lambda c: c["engines"]["codex"].update(resume_args="resume"))[0] == 4
    assert s.run(edit=lambda c: c["engines"]["codex"]["write"].append("{session}"))[0] == 4
    assert s.run(edit=lambda c: c["engines"]["codex"].update(resume_args=["{unknown}"]))[0] == 4
    assert s.run(edit=lambda c: c.update(preferences_files="bad"))[0] == 4
    shipped = json.loads((HERE / "routes.json").read_text(encoding="utf-8"))
    assert shipped["prices"] == cost.PRICES and "monthly_price_usd" not in shipped and not d.config_problems(shipped)
    for change in ({"prices": {}}, {"prices": {"checked": "soon", "models": {}}}, {"prices": {"checked": "2026-01-01", "models": {"m": {"input": 1, "cached": "1", "output": 1}}}},
                   {"monthly_price_usd": 20}, {"monthly_price_usd": {"claude": 0}}, {"monthly_price_usd": {"gpt": 20}}):
        assert len(d.config_problems({**shipped, **change})) == 1, change
    assert d.read_result(0, '{"type":"thread.started","thread_id":"../bad"}', "", "ok")[-1] is None
    s.logs.write_text("a file where the log directory should be")
    assert s.run(codex="write")[0] == 4 and not (s.cwd / "new.txt").exists(), "must fail before the engine runs"


def dry_run_and_status(s):
    code, r = s.run("--dry-run", ranks=CODEX_FIRST)
    assert code == 0 and len(r["routes"]) >= 4 and r["routes"][WRITE]["chosen"] == "codex", r
    assert r["engines"]["agy"]["version"] == "agy 0.0-stub" and not s.logs.exists(), r
    assert s.run("--status")[1]["installed"] == {"codex": True, "agy": True}

    def codex_only(cfg):
        cfg["routes"] = {task: ["codex"] for task in cfg["routes"]}

    assert s.run("--status", edit=codex_only)[1]["installed"] == {"codex": True}
    assert list(s.run("--dry-run", edit=codex_only)[1]["engines"]) == ["codex"]


def usage_shows_every_account(s):
    claude = (
        "You are currently using your subscription\n\n"
        "Current session: 50% used \u00b7 44m of 5h \u00b7 resets Dec 20, 2:10am (Europe/Berlin)\n"
        "Current week (all models): 73% used \u00b7 day 5 of 7 \u00b7 resets Dec 22, 2pm (Europe/Berlin)\n"
        "Current week (Sonnet only): 99% used\n\n"
        "What's contributing to your usage?\n  78%  Start fresh\n  Top skills: /x 3%\n"
    )

    def show(**options):
        out, err = (p := s.start("--usage", codex_used="99", **options)).communicate()
        assert p.returncode == 0, err
        return out.decode().replace("\r\n", "\n")

    def bar(cells):
        return "\u2588" * cells + "\u2591" * (20 - cells)

    codex = f"{bar(1)}    1% left   resets {d.short_date(1800000000)}"
    assert show(claude=claude, agy="auth") == (
        f"Claude\n  5h            {bar(10)}   50% left   resets Dec 20, 2:10am\n"
        f"  week          {bar(5)}   27% left   resets Dec 22, 2pm\n  Sonnet only   {bar(1)}    1% left\n\n"
        f"Codex\n  week          {codex}\n\nAntigravity\n  not signed in - run: agy login\n"
    )
    out = show(usage="Gemini models  weekly  40% left\n\nGPT models  3 left")
    assert out.startswith("Claude\n  could not read usage") and f"Codex\n  week   {codex}\n" in out, out
    assert out.endswith("Antigravity\n  Gemini models  weekly  40% left\n  GPT models  3 left\n"), out
    for name in ("claude", "codex"):
        for file in s.bin.glob(f"{name}*"):
            file.unlink()
    s.env["PATH"] = str(s.bin)
    assert show(agy="auth") == (
        "Claude\n  not installed\n\nCodex\n  not installed\n\nAntigravity\n  not signed in - run: agy login\n"
    )


def short_dates(s):
    assert d.short_date(None) == ""
    for at, expected in ((datetime(2026, 12, 20, 0, 5), "Dec 20, 12:05am"), (datetime(2026, 12, 3, 12), "Dec 3, 12pm")):
        assert d.short_date(at.timestamp()) == expected, d.short_date(at.timestamp())


def learning_filters_checks_and_updates_taste(s):
    proj = s.claude / "projects" / "p"
    proj.mkdir(parents=True)
    chat = proj / "c1.jsonl"
    sent_file = s.tmp / "learn_in.json"
    base = time.time() - 600

    def iso(offset):
        return datetime.fromtimestamp(base + offset, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")

    def user(offset, content, cwd="/repos/shop", kind="human", **flags):
        return json.dumps({
            "type": "user", "timestamp": iso(offset), "cwd": cwd,
            "origin": None if kind is None else {"kind": kind},
            "message": {"content": content}, **flags,
        })

    def assistant(offset, text, **flags):
        return json.dumps({"type": "assistant", "timestamp": iso(offset), "message": {"content": [{"type": "text", "text": text}]}, **flags})

    def run_learn(*args, reply=None):
        if sent_file.exists():
            sent_file.unlink()
        env = {
            **s.env, "STUB_LEARN_IN": str(sent_file),
            "STUB_CLAUDE": reply if isinstance(reply, str) else json.dumps(reply or {"rules": [], "problems": []}),
        }
        return run_warm("learn.py", *args, env=env)

    # Filtered out: older than 14d, meta, sidechain, compact, non-human/missing origin, wrappers, "<...", "[Request...".
    noise = [
        user(-20 * 86400, "Too old to read on first run"),
        user(1, "Meta line", isMeta=True),
        user(2, "Sidechain line", isSidechain=True),
        user(3, "Compact summary", isCompactSummary=True),
        user(4, "Tool output", kind="tool"),
        user(5, "Missing origin", kind=None),
        user(6, "<system-reminder>secret</system-reminder>\n<command-name>/clear</command-name>"),
        user(7, "<local-command-caveat>x</local-command-caveat><task-notification>y</task-notification>"),
        user(8, "<ide_opened_file>foo.py</ide_opened_file>"),
        user(9, "[Request interrupted by user]"),
        assistant(10, "A" * 200),
        assistant(11, "ignored sidechain reply", isSidechain=True),
        user(12, [
            {"type": "text", "text": "<system-reminder>ignore</system-reminder>"},
            {"type": "text", "text": '<pasted_content id="9">pasted</pasted_content> Always use pathlib instead of os.path.'},
        ]),
        user(13, "Use pnpm, never npm, in this repo.", cwd="C:\\work\\shop"),
        user(14, "Keep functions short and flat." + ("x" * 800), cwd="/repos/api"),
    ]
    chat.write_text("\n".join(noise) + "\n", encoding="utf-8")
    r = run_learn()
    assert r.returncode == 0 and not sent_file.exists() and not (s.logs / "learned.json").exists(), r.stdout

    more = [
        user(15, "Write plain tests without mocks when a temp dir works.", cwd="/repos/api"),
        user(16, "The orchestrator should retry transient network glitches itself.", cwd="/repos/api"),
    ]
    with open(chat, "a", encoding="utf-8") as f:
        f.write("\n".join(more) + "\n")

    first_reply = {
        "rules": [
            {"rule": "Use pathlib instead of os.path.", "quote": "ALWAYS use   pathlib instead of os.path", "scope": "everywhere", "project": "shop", "replaces": ""},
            {"rule": "Use pnpm instead of npm.", "quote": "Use pnpm, never npm", "scope": "project", "project": "shop", "replaces": ""},
            {"rule": "Invented rule.", "quote": "words nobody ever typed", "scope": "everywhere", "project": "", "replaces": ""},
            {"rule": "Wrong project quote.", "quote": "Use pnpm, never npm", "scope": "project", "project": "api", "replaces": ""},
            {"rule": "No `backticks` allowed.", "quote": "Keep functions short", "scope": "everywhere", "project": "", "replaces": ""},
            {"rule": "No <tags> allowed.", "quote": "Keep functions short", "scope": "everywhere", "project": "", "replaces": ""},
            {"rule": "Keep functions short.", "quote": "Keep functions short and flat", "scope": "everywhere", "project": "", "replaces": ""},
        ],
        "problems": [
            {"problem": "Retry transient network glitches automatically.", "quote": "orchestrator should retry transient network"},
            {"problem": "Fake problem.", "quote": "not in any message"},
        ],
    }
    r = run_learn(reply=first_reply)
    assert r.returncode == 0 and "Use pathlib instead of os.path." in r.stdout and "Problems:" in r.stdout, r.stdout
    sent = json.loads(sent_file.read_text(encoding="utf-8"))
    assert len(sent["messages"]) == 5 and sent["messages"][0]["assistant"] == "A" * 160, sent
    assert sent["messages"][0]["text"] == "Always use pathlib instead of os.path.", sent["messages"][0]
    assert sent["messages"][1]["project"] == "shop" and len(sent["messages"][2]["text"]) == 700, sent["messages"]
    taste = s.taste.read_text(encoding="utf-8")
    assert "## Everywhere\n- Use pathlib instead of os.path.\n- Keep functions short." in taste, taste
    assert "## Only in shop\n- Use pnpm instead of npm." in taste and "Invented" not in taste and "Wrong project" not in taste, taste
    assert len((s.logs / "problems.jsonl").read_text(encoding="utf-8").splitlines()) == 1

    # Not due right after a run.
    assert run_learn("--if-due").returncode == 0 and not sent_file.exists()

    # Edit taste.md by hand: delete "Keep functions short." and add a hand-written line.
    s.taste.write_text(
        taste.replace("- Keep functions short.\n", "- Never wrap one function in a class.\n"),
        encoding="utf-8",
    )
    saved_since = json.loads((s.logs / "learned.json").read_text(encoding="utf-8"))["since"]

    batch2 = [
        user(20, "Actually use bun instead of pnpm here.", cwd="/repos/shop"),
        user(21, "Keep functions short and flat please.", cwd="/repos/shop"),
        user(22, "The orchestrator should retry transient network glitches itself.", cwd="/repos/shop"),
        user(23, "Prefer stdlib json over third-party parsers.", cwd="/repos/shop"),
        user(24, "Check exit codes explicitly.", cwd="/repos/shop"),
    ]
    with open(chat, "a", encoding="utf-8") as f:
        f.write("\n".join(batch2) + "\n")

    # Failure keeps the start point, and marks the run as tried today so --if-due waits a day.
    state = json.loads((s.logs / "learned.json").read_text(encoding="utf-8"))
    state["last_run"] = time.time() - 90000
    (s.logs / "learned.json").write_text(json.dumps(state), encoding="utf-8")
    assert run_learn(reply="fail").returncode == 1
    after_fail = json.loads((s.logs / "learned.json").read_text(encoding="utf-8"))
    assert after_fail["since"] == saved_since and after_fail["last_run"] > time.time() - 30, after_fail
    assert run_learn("--if-due").returncode == 0 and not sent_file.exists()

    # Manual run picks up from saved_since: deleted rule is rejected, hand-written line is kept, replaces works.
    second_reply = {
        "rules": [
            {"rule": "Keep functions short.", "quote": "Keep functions short and flat", "scope": "everywhere", "project": "shop", "replaces": ""},
            {"rule": "Use bun instead of pnpm.", "quote": "use bun instead of pnpm", "scope": "project", "project": "shop", "replaces": "Use pnpm instead of npm."},
            {"rule": "Try to overwrite hand-written rule.", "quote": "Check exit codes explicitly", "scope": "everywhere", "project": "shop", "replaces": "Never wrap one function in a class."},
        ],
        "problems": [
            {"problem": "Retry transient network glitches automatically.", "quote": "orchestrator should retry transient network"},
        ],
    }
    r = run_learn(reply=second_reply)
    assert r.returncode == 0 and "Replaced rules:" in r.stdout, r.stdout
    sent2 = json.loads(sent_file.read_text(encoding="utf-8"))
    assert len(sent2["messages"]) == 5 and "Keep functions short." in sent2["rejected"], sent2
    assert "Never wrap one function in a class." in sent2["known"], sent2
    taste2 = s.taste.read_text(encoding="utf-8")
    assert "Keep functions short." not in taste2 and "Use pnpm instead of npm." not in taste2, taste2
    assert "- Never wrap one function in a class." in taste2 and "- Use bun instead of pnpm." in taste2, taste2
    assert len((s.logs / "problems.jsonl").read_text(encoding="utf-8").splitlines()) == 1, "exact problem repeat skipped"

    # done.py triggers learn.py --if-due when due (even without delegated work), and respects no-learning.
    batch3 = [user(30 + i, f"Message number {i} with distinct preference quote {i}.") for i in range(5)]
    with open(chat, "a", encoding="utf-8") as f:
        f.write("\n".join(batch3) + "\n")
    state = json.loads((s.logs / "learned.json").read_text(encoding="utf-8"))
    state["last_run"] = time.time() - 90000
    (s.logs / "learned.json").write_text(json.dumps(state), encoding="utf-8")
    written = (s.logs / "learned.json").stat().st_mtime_ns
    no_learn = s.taste.with_name("no-learning")
    no_learn.write_text("", encoding="utf-8")
    hook_env = {**s.env, "STUB_LEARN_IN": str(sent_file), "STUB_CLAUDE": json.dumps({"rules": [], "problems": []})}
    if sent_file.exists():
        sent_file.unlink()
    subprocess.run([sys.executable, str(HERE / "done.py")], input='{"session_id":"none"}', text=True, check=True, env=hook_env, creationflags=d.NO_WINDOW)
    assert run_learn("--if-due").returncode == 0 and not sent_file.exists()
    no_learn.unlink()
    subprocess.run([sys.executable, str(HERE / "done.py")], input='{"session_id":"none"}', text=True, check=True, env=hook_env, creationflags=d.NO_WINDOW)
    # Windows refuses to replace a file that somebody reads, so only look at its date until the learner is done.
    wait_for(lambda: (s.logs / "learned.json").stat().st_mtime_ns != written)
    wait_for(lambda: not (s.logs / "learn.lock").exists())
    assert json.loads((s.logs / "learned.json").read_text(encoding="utf-8"))["last_run"] > time.time() - 30

    # A full list takes no new rule, but a better one may replace a learned one, never one typed by hand.
    s.taste.write_text("## Everywhere\n- Learned rule.\n" + "".join(f"- Typed rule {i}.\n" for i in range(27)), encoding="utf-8")
    state = json.loads((s.logs / "learned.json").read_text(encoding="utf-8"))
    state["rules"].append({"rule": "Learned rule.", "quote": "q", "date": "x"})
    (s.logs / "learned.json").write_text(json.dumps(state), encoding="utf-8")
    batch4 = [user(40 + i, f"Cap check message {i} asking for simplicity {i}.") for i in range(5)]
    with open(chat, "a", encoding="utf-8") as f:
        f.write("\n".join(batch4) + "\n")
    full_reply = {"rules": [{"rule": rule, "quote": "asking for simplicity 0", "scope": "everywhere", "project": "", "replaces": old}
                            for rule, old in (("One too many.", ""), ("Not by hand.", "Typed rule 1."), ("Merged rule.", "Learned rule."))], "problems": []}
    r = run_learn(reply=full_reply)
    taste3, sent3 = s.taste.read_text(encoding="utf-8"), json.loads(sent_file.read_text(encoding="utf-8"))
    assert r.returncode == 0 and "full" in r.stdout.lower() and "One too many." not in taste3 and "Not by hand." not in taste3, r.stdout
    assert "- Merged rule." in taste3 and "Learned rule." not in taste3 and taste3.count("Typed rule") == 27, taste3
    assert (sent3["replaceable"], sent3["room"]) == (["Learned rule."], 0), sent3


def learning_keeps_what_changed_meanwhile(s):
    chat = s.claude / "projects" / "p" / "c.jsonl"
    chat.parent.mkdir(parents=True)
    state_file = s.logs / "learned.json"

    def say(count):
        chat.write_text("".join(json.dumps({"type": "user", "timestamp": utc(60 - i), "cwd": "/x/shop", "origin": {"kind": "human"},
                                            "message": {"content": f"Always keep it simple {i}"}}) + "\n" for i in range(count)), encoding="utf-8")

    say(2)
    assert run_warm("learn.py", "--if-due", env=s.env).returncode == 0
    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert state["last_run"] > time.time() - 60 and state["since"] is None, "too few messages wait a day, and are read again then"

    say(5)
    state_file.write_text(json.dumps({"last_run": 0, "since": None, "rules": [{"rule": "Deleted meanwhile.", "quote": "q", "date": "x"}]}), encoding="utf-8")
    s.taste.parent.mkdir(parents=True, exist_ok=True)
    s.taste.write_text("## Everywhere\n- Typed before.\n- Deleted meanwhile.\n", encoding="utf-8")
    rules = [{"rule": rule, "quote": "Always keep it simple", "scope": "everywhere", "project": "", "replaces": ""} for rule in ("Keep it simple.", "Deleted meanwhile.", "Typed meanwhile.")]
    env = {**s.env, "STUB_CLAUDE": json.dumps({"rules": rules, "problems": []}),
           "STUB_LEARN_TASTE": "# Mine\n\n## Everywhere\n- Typed before.\n- Typed meanwhile.\n\n## Only in empty\n"}
    r = run_warm("learn.py", env=env)
    assert r.returncode == 0, r
    assert s.taste.read_text(encoding="utf-8") == "# Mine\n\n## Everywhere\n- Typed before.\n- Typed meanwhile.\n- Keep it simple.\n\n## Only in empty\n"


def only_one_learner_takes_over_an_old_lock(s):
    """The other one gets the lock right after this one saw that it is old."""
    check = r"""
import os, sys, time
sys.path.insert(0, sys.argv[1])
import learn
learn.LOCK.parent.mkdir(parents=True)
learn.LOCK.write_text("old")
os.utime(learn.LOCK, (1, 1))
real, looks = learn.lock_active, []
def active(*path):
    found = real(*path)
    if not looks:
        learn.LOCK.write_text("theirs")
    looks.append(found)
    return found
learn.lock_active = active
assert not learn.claim_lock() and learn.LOCK.read_text() == "theirs", learn.LOCK.read_text()
os.utime(learn.LOCK, (1, 1))
assert learn.claim_lock() and not learn.claim_lock()
"""
    r = subprocess.run([sys.executable, "-c", check, str(HERE)], env=s.env, capture_output=True, text=True, creationflags=d.NO_WINDOW)
    assert r.returncode == 0, r.stderr


def preferences_reach_prompts_except_on_resume(s):
    s.repo()
    sub = s.cwd / "sub"
    sub.mkdir()
    s.taste.parent.mkdir(parents=True, exist_ok=True)
    s.taste.write_text(
        "# How you like things\nLearned from your own messages. Change or delete any line, a deleted rule does not come back.\n\n"
        "## Everywhere\n- Prefer plain functions.\n\n"
        "## Only in project\n- Stick to Python 3.9 stdlib.\n\n"
        "## Only in other-app\n- Use Django ORM.\n",
        encoding="utf-8",
    )
    extra = s.tmp / "extra-prefs.md"
    extra.write_text("Always run tests before finishing.", encoding="utf-8")

    def with_prefs(cfg):
        cfg["preferences_files"] = ["~/.claude/orchestrator/taste.md", str(extra), str(s.tmp / "missing.md")]

    code, r = s.run("--task-type", WRITE, "--cwd", str(sub), codex="echo", prompt="Implement parser\nsecond line", edit=with_prefs)
    assert code == 0, r
    got = json.loads(r["output"])["prompt"]
    assert got.startswith("Implement parser\nsecond line\n\nHow the user likes things. Follow it where it applies, the task above wins if they conflict:\n"), got
    assert "- Prefer plain functions." in got and "- Stick to Python 3.9 stdlib." in got and "Always run tests before finishing." in got, got
    assert "Django ORM" not in got, got
    assert json.loads((s.logs / "delegate.log.jsonl").read_text(encoding="utf-8").splitlines()[-1])["title"] == "Implement parser"

    # Resumed runs do not get preferences appended again.
    code, resumed = s.run("--resume", r["session"], codex="echo", prompt="Fix off-by-one", edit=with_prefs)
    assert code == 0 and json.loads(resumed["output"])["prompt"] == "Fix off-by-one", resumed

    # Missing preferences_files key in routes.json behaves like the default taste.md list, and the text ends at a line end within 5,000 characters.
    s.taste.write_text("## Everywhere\n" + "".join(f"- rule {i:03} {'w' * 90}\n" for i in range(99)), encoding="utf-8")
    code, r2 = s.run(codex="echo", prompt="Short task", edit=lambda c: (c.pop("preferences_files", None), c.update(max_output_chars=20000)))
    got2 = json.loads(r2["output"])["prompt"]
    header = "Short task\n\nHow the user likes things. Follow it where it applies, the task above wins if they conflict:\n"
    assert code == 0 and got2.startswith(header) and 4850 < len(got2) - len(header) <= 5000 and re.search(r"\n- rule \d{3} w{90}$", got2), len(got2)


def status_reports_track_record(s):
    s.logs.mkdir(parents=True, exist_ok=True)
    lines = [
        "{broken json line",
        json.dumps({"engine": "codex", "task_type": WRITE, "status": "cooldown", "duration_s": 0.0}),
        json.dumps({"engine": d.SUBAGENT, "task_type": WRITE, "status": "handed_over", "duration_s": 0.0}),
        json.dumps({"engine": "codex", "task_type": WRITE, "status": "success", "duration_s": 10.0}),
        json.dumps({"engine": "codex", "task_type": WRITE, "status": "other_error", "duration_s": 30.0}),
        json.dumps({"engine": "codex", "task_type": WRITE, "status": "success", "duration_s": 14.0, "resumed": True}),
        json.dumps({"engine": "agy", "task_type": REVIEW, "status": "success", "duration_s": 4.0}),
        json.dumps({"engine": "agy", "task_type": REVIEW, "status": "success", "duration_s": 8.0}),
        "{another broken line at the tail",
    ]
    (s.logs / "delegate.log.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    code, r = s.run("--status")
    assert code == 0, r
    assert r["track_record"] == {
        "codex": {WRITE: {"runs": 3, "failures": 1, "corrections": 1, "median_duration_s": 14.0}},
        "agy": {REVIEW: {"runs": 2, "failures": 0, "corrections": 0, "median_duration_s": 6.0}},
    }, r["track_record"]
    assert r["typical_durations"] == {}, "too few runs to tell"

    def row(seconds, **more):
        return {"engine": "codex", "task_type": WRITE, "status": "success", "duration_s": seconds, "session": None, **more}

    rows = [row(100), row(200), row(300, status="timeout", session="x"), row(100, continued=True, session="x"),
            row(5, resumed=True), row(9999, status="other_error"), row(9999, bench=True), row(50, engine="agy"), row(60, engine="agy")]
    assert d.typical_durations(rows) == {"codex": {WRITE: {"runs": 3, "median_s": 200, "slow_s": 360}}}, "a continued run counts as a whole"


WATCHER = r"""
import os, sys
sys.path.insert(0, sys.argv[1])
import memory
def free():
    return (9, 1.5) if os.path.exists(sys.argv[2]) else (9, 9)
memory.free, memory.CHECK_SECONDS, memory.LOW_SECONDS, memory.FINE_SECONDS = free, 0.1, 0.5, 0.5
memory.suggestions = lambda: [{"name": "Docker", "text": "Stop it.", "gb": 3.7, "undo": True}]
print("ready", flush=True)
memory.watch()
"""


def watchers_share_one_low_line(s):
    level, logs = s.tmp / "level", [s.tmp / "w1", s.tmp / "w2"]

    said = lambda: "".join(log.read_text() for log in logs)
    s.logs.mkdir()
    (s.logs / "memory-low").write_text("chat-1")  # from a watcher that ended while memory was low
    outs = [open(log, "w") for log in logs]
    watchers = [subprocess.Popen([sys.executable, "-c", WATCHER, str(HERE), str(level)], env=s.env, stdout=out, creationflags=d.NO_WINDOW) for out in outs]
    try:
        wait_for(lambda: said().count("ready") == 2)
        wait_for(lambda: "FINE AGAIN" in said() and not (s.logs / "memory-low").exists())
        time.sleep(1)
        assert "LOW" not in said()
        earlier = said().count("FINE AGAIN")
        level.touch()
        wait_for(lambda: "LOW" in said())
        time.sleep(1)
        assert said().count("LOW MEMORY") == 1 and said().count("FINE AGAIN") == earlier, said()
        line = next(line for line in said().splitlines() if line.startswith("LOW"))
        assert json.loads(line[len("LOW MEMORY "):])["suggestions"][0]["name"] == "Docker", line
        level.unlink()
        wait_for(lambda: said().count("FINE AGAIN") > earlier)
        time.sleep(1)
        assert said().count("FINE AGAIN") == earlier + 1 and not (s.logs / "memory-low").exists(), said()
    finally:
        for watcher, out in zip(watchers, outs):
            watcher.kill()
            watcher.wait()
            out.close()


def memory_is_read_and_short_peaks_do_not_count(s):
    assert memory.meminfo_free("MemTotal: 9 kB\nMemAvailable:  1048576 kB\nSwapFree: 2097152 kB\n") == (1, 3) and memory.meminfo_free("x") == (None, None)
    assert memory.vm_stat_free("(page size of 16384 bytes)\nPages free:  65536.\nPages active: 5.\nPages inactive: 65536.\n") == 2
    assert memory.short_of((None, None)) is None and memory.short_of((1.1, 9)) == 1.1 and memory.short_of((9, 2.4)) == 2.4
    w = memory.Watch()
    assert not any([w.update(True, 0), w.update(True, 14), w.update(False, 15), w.update(True, 16), w.update(True, 30)]) and w.update(True, 31) and w.low
    assert not any([w.update(False, 40), w.update(True, 95), w.update(False, 100), w.update(False, 159)]) and w.update(False, 160) and not w.low


def suggestions_leave_protected_programs_alone(s):
    gb = 2 ** 30

    def p(pid, parent, name, size, shown="", window=True):
        return {"pid": pid, "parent": parent, "name": name, "shown": shown, "window": window, "bytes": int(size * gb)}

    table = [
        p(1, 0, "explorer", 5), p(2, 1, "Code", 5, "Visual Studio Code"), p(3, 2, "claude", 5), p(4, 3, "chrome", 5), p(5, 1, "WindowsTerminal", 5),
        p(6, 1, "chrome", 1.5, "Google Chrome"), p(7, 6, "chrome", 1, window=False), p(8, 1, "Discord", 0.5), p(9, 1, "svchost", 5, window=False),
        p(10, 1, "yap-fc", 5), p(11, 1, "tiny", 0.1), p(20, 3, "python", 0.3, window=False), p(21, 20, "node", 0.4, window=False), p(12, 1, "Claude", 5)]
    active = s.logs / "active"
    active.mkdir(parents=True)
    for pid in (20, 99):
        (active / f"{pid}.json").write_text(json.dumps({"pid": pid, "title": "Fix it", "deadline": time.time() + 99}))
    code = ("import json, sys, memory; got = json.load(sys.stdin); memory.processes = lambda: got\n"
            "memory.containers = lambda: [('db', 'postgres', 3.7, True), ('old', 'x', 0.01, True)]\nprint(json.dumps(memory.suggestions()))\n"
            "memory.docker = lambda *a: {'ps': [{'ID': 'a' * 12, 'Names': 'db', 'Image': 'pg'}, {'ID': 'b' * 12, 'Names': 'tmp', 'Image': 'x'}],"
            " 'inspect': [{'id': 'a' * 64, 'rm': False}, {'id': 'b' * 64, 'rm': True}],"
            " 'stats': [{'ID': 'a' * 12, 'MemUsage': '1.5GiB / 7GiB'}, {'ID': 'b' * 12, 'MemUsage': '512MiB / 7GiB'}]}[a[0]]")
    code = code.replace("memory.containers =", "real, memory.containers = memory.containers,", 1) + "\nprint(json.dumps(real()))"
    r = subprocess.run([sys.executable, "-c", code], input=json.dumps(table), capture_output=True, text=True, env=s.env, cwd=HERE, creationflags=d.NO_WINDOW)
    assert r.returncode == 0, r.stderr
    found, docker = map(json.loads, r.stdout.splitlines())
    assert [(f["name"], f["gb"]) for f in found] == [
        ("The Docker container db", 3.7), ("Google Chrome", 2.5), ('The task "Fix it"', 0.7), ("Discord", 0.5)], found
    assert docker == [["db", "pg", 1.5, True], ["tmp", "x", 0.5, False]], "a container that deletes itself cannot be undone"


def low_memory_never_stops_a_run(s):
    code, r = s.run(edit=lambda c: c.update(memory={"min_free_gb": 10 ** 6}))
    assert (code, r["engine_used"], r["memory_low"]) == (0, "codex", True), r
    assert "memory_low" not in s.run(edit=lambda c: c.update(memory={"min_free_gb": 0, "min_commit_gb": 0}))[1]


CALLER = r"""
import json, os, sys, time
sys.path.insert(0, sys.argv[1])
import phone
phone.find_claude = lambda: [sys.executable, sys.argv[2]]
phone.idle_seconds = lambda: int(os.environ.get("STUB_IDLE", 999))
phone.CALL_SECONDS = 5 if os.environ["STUB_CALL"] == "hang" else 60
for path, text, idle, brief in json.load(sys.stdin):  # what is refused, one after the other
    if path:
        with open(path, "w") as f: f.write(text)
    phone.idle_seconds = lambda: idle
    phone.main(["--call", "memory", "--brief-file", brief])
if len(sys.argv) > 3: sys.exit(phone.main(sys.argv[3:]))
"""
FAKE_CALLER = r"""
import json, os, sys, time
args = sys.argv[1:]
config = args[args.index("--mcp-config") + 1]
with open(os.environ["STUB_SEEN"], "w", encoding="utf-8") as f:
    json.dump({"args": args, "config": json.load(open(config)), "cwd": os.getcwd(), "files": os.listdir(), "env": sorted(os.environ), "pid": os.getpid(), "stdin": sys.stdin.read()}, f)
def result(text): print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": text}), flush=True)
print(json.dumps({"type": "system", "subtype": "init"}), flush=True)
result("Waiting for the line.")  # only the end of a turn
while not os.path.exists(os.environ["STUB_SEEN"] + ".go"): time.sleep(0.1)
result('Done.\n```json\n{"answered": true, "choice": "stop the database", "said": "just stop it"}\n```')
time.sleep(300)  # like the real one, it stays while its listener runs
"""


def unclear_answers_count_as_none(s):
    def read(*texts, **more):
        return phone.read_answer("".join(json.dumps({"type": "result", "result": text, **more}) + "\n" for text in texts))

    good = '{"answered": true, "choice": "wait", "said": "later"}'
    assert read("Hm.", good, "Bye.") == ({"answered": True, "choice": "wait", "said": "later"}, "Bye.")
    assert read('{"answered": false, "choice": "x", "said": ""}')[0] == {"answered": False, "choice": "", "said": ""}
    assert read(good, is_error=True) == (None, good)
    for text in ("The line was {bad", '{"answered": "yes"}', "[1]"):
        assert read(text) == (None, text), text
    assert phone.read_answer("no json") == (None, "no json") and phone.read_answer('{"type": "system"}\n{"type": "resu') == (None, "")


def the_phone_rings_only_when_it_may(s):
    fake, seen, notes = s.tmp / "fake_caller.py", s.tmp / "seen.json", s.tmp / "brief.txt"
    fake.write_text(FAKE_CALLER)
    notes.write_text("Memory is short. {Options}: stop the database, or wait.")
    s.claude.mkdir()
    s.logs.mkdir()
    s.run("--clear-cooldown", "all")  # writes the config
    settings, calling, own = s.logs / "phone.json", s.logs / "calling.json", s.claude / ".claude.json"
    env = {**s.env, "STUB_SEEN": str(seen), "STUB_CLAUDE": "", "CLAUDECODE": "1", "CLAUDE_CODE_X": "1", "ANTHROPIC_AUTH_TOKEN": "x"}

    def start(*args, mode="ok", idle=999):
        call_env = {**env, "STUB_CALL": mode, "STUB_IDLE": str(idle)}
        return subprocess.Popen([sys.executable, "-c", CALLER, str(HERE), str(fake), *args], env=call_env, cwd=s.cwd, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=d.NO_WINDOW)

    def ring(*extra, mode="ok", idle=999):
        p = start("--call", "memory", "--brief-file", str(notes), *extra, mode=mode, idle=idle)
        p.stdin.write(b"[]")
        p.stdin.close()
        return p

    def result(p):
        out, err = p.stdout.read(), p.stderr.read()
        p.wait(60)
        assert out.count(b"\n") == 1, (out, err)
        return json.loads(out)

    long, brief = s.tmp / "long.txt", str(notes)
    long.write_text("x" * 4001)
    entry = {"yap-fc": {"command": "C:\\x y\\yap-fc-mcp.exe", "args": []}}
    steps = [
        ("not set up", None, "", 999, brief),
        ("at the PC", str(own), json.dumps({"mcpServers": {**entry, "other": {"command": "z"}}}), 299, brief),
        ("switched off", str(settings), json.dumps({"memory": False, "question": True, "finished": True}), 999, brief),
        *(("cannot be read", str(settings), broken, 999, brief) for broken in ("{broken", '{"memory": "yes"}', "[]")),
        ("4,000", None, "", 999, str(long)), ("cannot be read", None, "", 999, str(s.tmp / "missing"))]
    out, err = start().communicate(json.dumps([step[1:] for step in steps]).encode(), 120)
    refused = [json.loads(line) for line in out.splitlines()]
    assert len(refused) == len(steps) and all(r["called"] is False and step[0] in r["reason"] for r, step in zip(refused, steps)), (refused, err)
    assert not calling.exists() and not seen.exists()
    settings.unlink()

    add_chat(s)
    first = ring()
    wait_for(seen.exists)
    assert "another call" in result(ring())["reason"]
    add_chat(s, "caller", s.tmp / "orch-call-abc")
    with Hub(s) as hub:
        agents = hub.get("/api/state")["agents"]
        [shown] = [a for a in agents if a["kind"] == "call"]
        assert (shown["title"], shown["parent"], shown["steps"]) == ("Calling you", "chat-1", ["On the phone with you"]) and len(agents) == 2, agents
        assert hub.post("/api/stop", {"id": shown["id"]})[0] == 400
        Path(f"{seen}.go").touch()
        out = result(first)
        assert out == {"called": True, "answered": True, "choice": "stop the database", "said": "just stop it"}, out
        assert not any(a["kind"] == "call" for a in hub.get("/api/state")["agents"])
    got = json.loads(seen.read_text(encoding="utf-8"))
    seen.unlink()
    assert got["config"] == {"mcpServers": entry} and sorted(got["files"]) == ["phone.json", "stream.jsonl"], got
    wait_for(lambda: not dashboard.alive(got["pid"]))
    assert got["stdin"] == "" and Path(got["cwd"]).name.startswith("orch-call-") and not Path(got["cwd"]).exists()
    assert not [k for k in got["env"] if k.startswith(("CLAUDE_CODE_", "ANTHROPIC_")) or k in ("CLAUDECODE", "OPENAI_API_KEY")] and "ORCH_CALLER" in got["env"], got["env"]
    assert 'Monitor("C:/x y/yap-fc-mcp.exe" watch:*)' in got["args"] and got["args"][-2] == "--", got["args"]
    assert "{Options}: stop the database" in got["args"][-1] and "Agents working" in got["args"][-1], got["args"][-1]

    d.discard(calling)
    # --asked rings although the user is at the PC or switched that kind off; without --asked both still stop the call.
    no_pc = result(ring(idle=5))
    assert no_pc["called"] is False and "at the PC" in no_pc["reason"], no_pc
    settings.write_text(json.dumps({"memory": False, "question": True, "finished": True}), encoding="utf-8")
    no_kind = result(ring(idle=999))
    assert no_kind["called"] is False and "switched off" in no_kind["reason"], no_kind
    asked_ok = result(ring("--asked", idle=5))
    assert asked_ok == {"called": True, "answered": True, "choice": "stop the database", "said": "just stop it"}, asked_ok
    seen.unlink()
    settings.unlink()

    d.discard(calling)
    Path(f"{seen}.go").unlink()
    r = result(ring(mode="hang"))
    assert r["called"] and r["answered"] is False and "ended after" in r["reason"] and r["said"] == "Waiting for the line.", r
    assert not list(s.tmp.glob("orch-call-*/*")), "the folder with the phone settings must go"

    # Its own hooks leave it alone.
    marker = s.logs / "done" / "chat-1"
    marker.parent.mkdir(exist_ok=True)
    marker.touch()
    subprocess.run([sys.executable, str(HERE / "done.py")], input='{"session_id":"chat-1"}', text=True, check=True, env={**env, "ORCH_CALLER": "1"}, creationflags=d.NO_WINDOW)
    assert marker.exists() and not (s.logs / "learned.json").exists() and not (s.logs / "learn.lock").exists()


def calls_are_chosen_on_the_local_page_only(s):
    s.env["STUB_LOW"] = "1"
    file = s.logs / "phone.json"
    with Hub(s) as hub:
        assert hub.post("/api/calls", {"kind": "question", "on": False}) == (200, {"memory": True, "question": False, "finished": True})
        for bad in ({"kind": "other", "on": True}, {"kind": "memory", "on": "yes"}, {"kind": "memory"}):
            assert hub.post("/api/calls", bad)[0] == 400, bad
        wait_for(lambda: hub.get("/api/state")["memory"])
        assert hub.get("/api/state")["memory"] == "Memory is low, 1.1 GB free. Docker uses 3.7 GB."
        hub.network.write_text("127.0.0.1 Home")
        cookie = hub.visit("/?key=" + hub.share("switch", on=True)["link"].partition("/?key=")[2])[2]
        assert json.loads(hub.visit("/api/state", cookie)[1])["memory"] == "Memory is low"
        own = {"Origin": f"http://127.0.0.1:{hub.shared}", "Host": f"127.0.0.1:{hub.shared}", "Content-Type": "application/json", "X-Token": hub.token, "Cookie": cookie}
        before = file.read_bytes()
        assert hub.visit("/api/calls", cookie)[0] == 404 and hub.request("POST", "/api/calls", b'{"kind": "memory", "on": false}', own, hub.shared)[0] == 501
        assert file.read_bytes() == before
    with Hub(s) as hub:
        assert hub.get("/api/rules")["calls"] == {"memory": True, "question": False, "finished": True}, "it must survive a restart"
        file.write_text("{broken")
        assert set(hub.get("/api/rules")["calls"].values()) == {False}, "a broken file means no calls"


def bench_runs_in_a_fresh_export_without_touching_the_repo(s):
    s.repo()
    (s.cwd / "a.txt").write_text("v1", encoding="utf-8")
    s.git("add", "-A")
    s.git("commit", "-qm", "v1")
    commit_v1 = s.git("rev-parse", "HEAD")
    (s.cwd / "a.txt").write_text("v2", encoding="utf-8")
    s.git("add", "-A")
    s.git("commit", "-qm", "v2")
    head_before = s.git("rev-parse", "HEAD")
    (s.cwd / "dirty.txt").write_text("keep me", encoding="utf-8")

    Path(s.env["ORCH_ROUTES"]).write_text((HERE / "routes.json").read_text(encoding="utf-8-sig"), encoding="utf-8")
    task_dir = s.claude / "orchestrator" / "bench" / "fix-one"
    hidden_dir = task_dir / "hidden"
    hidden_dir.mkdir(parents=True)
    (task_dir / "prompt.md").write_text("Fix a.txt\n", encoding="utf-8")
    (hidden_dir / "check_task.py").write_text(
        "import pathlib, subprocess, sys\n"
        "assert pathlib.Path('saw_hidden.txt').read_text() == 'False'\n"
        "assert pathlib.Path('a.txt').read_text() == 'v1'\n"
        "assert pathlib.Path.cwd().resolve() != pathlib.Path(sys.argv[1]).resolve()\n"
        "assert subprocess.check_output(['git', 'rev-list', '--count', 'HEAD']).strip() == b'1'\n"
        "assert subprocess.check_output(['git', 'remote']).strip() == b''\n",
        encoding="utf-8",
    )
    (task_dir / "task.json").write_text(
        json.dumps({
            "repo": str(s.cwd),
            "commit": commit_v1,
            "task_type": WRITE,
            "check": [sys.executable, "check_task.py", str(s.cwd)],
            "timeout_s": 30,
        }),
        encoding="utf-8",
    )

    def run_bench(*args, codex="bench", agy="ok", codex_used="25"):
        return run_warm("bench.py", *args, env=s.stub_env(codex, agy, codex_used=codex_used))

    listed = run_bench("--list")
    assert listed.returncode == 0 and "fix-one" in listed.stdout and WRITE in listed.stdout and "(+hidden)" in listed.stdout, listed.stdout

    preview = run_bench("--run", "--engine", "codex", "--model", "gpt-bench")
    assert preview.returncode == 0 and "75% left" in preview.stdout and "fix-one" in preview.stdout and "--yes" in preview.stdout, preview.stdout
    assert not (s.logs / "bench.jsonl").exists() and not (s.logs / "delegate.log.jsonl").exists()

    passed = run_bench("--run", "--engine", "codex", "--model", "gpt-bench", "--yes")
    assert passed.returncode == 0 and "PASS" in passed.stdout, (passed.stdout, passed.stderr)
    assert s.git("rev-parse", "HEAD") == head_before and (s.cwd / "a.txt").read_text(encoding="utf-8") == "v2"
    assert (s.cwd / "dirty.txt").read_text(encoding="utf-8") == "keep me"
    assert not (s.cwd / "saw_hidden.txt").exists() and not (s.cwd / "check_task.py").exists()
    assert not list(s.tmp.glob("orch-bench-*"))
    assert not (s.logs / "done" / "chat-1").exists()
    assert s.run("--status")[1]["track_record"] == {}

    failed = run_bench("--run", "--engine", "codex", "--model", "gpt-bench", "--task", "fix-one", "--yes", codex="empty")
    assert failed.returncode == 0 and "FAIL" in failed.stdout, (failed.stdout, failed.stderr)

    rows = [json.loads(line) for line in (s.logs / "bench.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 2, rows
    assert (rows[0]["task"], rows[0]["engine"], rows[0]["model"], rows[0]["status"]) == ("fix-one", "codex", "gpt-bench", "pass"), rows[0]
    assert rows[0]["seconds"] >= 0.1 and re.fullmatch(r"\d{4}-\d\d-\d\d", rows[0]["date"]), rows[0]
    assert (rows[1]["task"], rows[1]["engine"], rows[1]["status"]) == ("fix-one", "codex", "fail"), rows[1]

    # An engine that got no fair chance leaves no row, and the other tasks do not run.
    shutil.copytree(task_dir, task_dir.with_name("fix-two"))
    for mode, engine, reason in (("auth", "agy", "auth: not signed in"), ("ok", "agy", "could not start"), ("rate", "codex", "rate_limit")):
        skipped = run_bench("--run", "--engine", engine, "--yes", agy=mode, codex=mode)
        assert skipped.returncode == 3 and "SKIP  fix-one" in skipped.stdout and reason in skipped.stdout, (skipped.stdout, skipped.stderr)
        assert "1 more task(s) not run" in skipped.stdout and "fix-two" not in skipped.stdout, skipped.stdout
    assert len((s.logs / "bench.jsonl").read_text(encoding="utf-8").splitlines()) == 2
    for status in ("cooldown", "low_quota", "not_installed", "auth", "model_unavailable", "other_error"):
        assert bench.no_fair_chance({"status": status, "duration_s": 0.0}), status
    for status in ("timeout", "stalled", "empty_output", "denied", "other_error"):
        assert not bench.no_fair_chance({"status": status, "duration_s": 5.0}), status
    assert all(bench.no_fair_chance({"status": status, "duration_s": 5.0}) for status in ("rate_limit", "auth", "model_unavailable"))

    table = run_bench("--results")
    assert table.returncode == 0 and "gpt-bench" in table.stdout and "1/2 (50%)" in table.stdout, table.stdout

    for bad in (("--run",), ("--run", "--engine", "unknown"), ("--run", "--engine", "codex", "--task", "../x"), ("--list", "--yes")):
        assert run_bench(*bad).returncode == 4, bad


def bench_explains_a_repository_it_cannot_export(s):
    if not hasattr(tarfile, "data_filter"):
        return  # an older Python has its own check
    s.repo()
    (s.tmp / "target").write_text(s.tmp.resolve().as_posix())
    s.git("update-index", "--add", "--cacheinfo", f"120000,{s.git('hash-object', '-w', str(s.tmp / 'target'))},link")
    s.git("commit", "-qm", "absolute link")
    Path(s.env["ORCH_ROUTES"]).write_text((HERE / "routes.json").read_text(encoding="utf-8-sig"), encoding="utf-8")
    task = s.claude / "orchestrator" / "bench" / "one"
    task.mkdir(parents=True)
    (task / "prompt.md").write_text("Fix it")
    (task / "task.json").write_text(json.dumps({"repo": str(s.cwd), "commit": "HEAD", "task_type": WRITE, "check": ["x"], "timeout_s": 9}))
    r = run_warm("bench.py", "--run", "--engine", "codex", "--yes", env=s.stub_env())
    assert r.returncode == 4 and "error: cannot export" in r.stderr and "Traceback" not in r.stderr, r


def installer_keeps_files_it_did_not_write(s):
    if not (HERE.parent / "install.py").is_file():
        return  # the installed copy has no installer
    source, computer = s.tmp / "source", s.claude / "skills" / "computer" / "SKILL.md"
    for folder in ("orchestrator", "skills"):
        shutil.copytree(HERE.parent / folder, source / folder, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(HERE.parent / "install.py", source)
    shipped = source / "skills" / "computer" / "SKILL.md"

    def install(text):
        shipped.write_text(text, encoding="utf-8")
        r = run_warm(str(source / "install.py"), env=s.env)
        assert r.returncode == 0 and computer.read_text(encoding="utf-8") == text, r
        return sorted((p.name, p.read_text(encoding="utf-8")) for p in s.claude.rglob("*.bak*"))

    computer.parent.mkdir(parents=True)
    computer.write_text("somebody else's")
    first = ("SKILL.md.bak", "somebody else's")
    assert install("version 1") == [first]
    assert install("version 2") == install("version 2") == [first], "a file that the installer wrote needs no backup"
    computer.write_text("edited")
    routes = s.claude / "orchestrator" / "routes.json"
    routes.write_text("{}")
    assert install("version 3") == [first, ("SKILL.md.bak2", "edited")] and routes.read_text() == "{}"


def projects_list_survives_a_missing_last_line_break(s):
    watched, old = s.tmp / "watched", s.tmp / "old"
    old.mkdir()
    (old / "x").write_text("x")
    os.utime(old / "x", (time.time() - 90 * 86400,) * 2)
    (watched / "one" / ".git").mkdir(parents=True)
    md = s.tmp / "LIST.md"
    md.write_text(f"Folders: {watched.as_posix()}", encoding="utf-8")
    assert projects.refresh(md) == 0
    (watched / "two" / ".git").mkdir(parents=True)
    assert projects.refresh(md) == 0
    text = md.read_text(encoding="utf-8")
    assert f"Folders: {watched.as_posix()}\n## Active\n### one\n" in text and "\n### two\n" in text, text
    md.write_text(f"## Active\n### old\n- Where: {old.as_posix()}\n- Agents: yes\n\n## Paused", encoding="utf-8")
    assert projects.refresh(md) == 0
    assert "\n## Paused\n### old\n" in md.read_text(encoding="utf-8"), md.read_text(encoding="utf-8")


def projects_list_refreshes_and_preserves_hand_written_lines(s):
    def run_git(cwd, *args, extra=None):
        env = {**s.env, **(extra or {})}
        subprocess.run(["git", "-c", "commit.gpgsign=false", *args], cwd=str(cwd), env=env, check=True,
                       capture_output=True, creationflags=d.NO_WINDOW)

    def make_repo(path, commit_date, unsaved=0):
        path.mkdir(parents=True, exist_ok=True)
        run_git(path, "init", "-q")
        (path / "README.md").write_text("hello\n", encoding="utf-8")
        run_git(path, "add", "README.md")
        stamp = f"{commit_date}T12:00:00+00:00"
        run_git(path, "commit", "-qm", "init", extra={"GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp})
        for i in range(unsaved):
            (path / f"dirty_{i}.txt").write_text("x\n", encoding="utf-8")

    def make_plain_dir(path, file_date):
        path.mkdir(parents=True, exist_ok=True)
        f = path / "note.txt"
        f.write_text("data\n", encoding="utf-8")
        ts = dt.datetime.combine(file_date, dt.time(12, 0)).timestamp()
        os.utime(f, (ts, ts))

    today = dt.date(2026, 12, 30)
    repos = s.tmp / "repos"
    repos.mkdir()
    alpha = repos / "alpha"
    make_repo(alpha, "2026-12-25", unsaved=2)
    beta = repos / "beta"
    make_repo(beta, "2026-10-01", unsaved=0)
    gamma = repos / "gamma"
    make_plain_dir(gamma, dt.date(2026, 12, 20))
    done_repo = repos / "done-proj"
    make_repo(done_repo, "2026-12-29", unsaved=0)
    brand_new = repos / "brand-new"
    make_repo(brand_new, "2026-12-28", unsaved=0)
    make_repo(repos / "skip-me", "2026-12-28", unsaved=0)

    unborn = repos / "unborn"
    unborn.mkdir()
    run_git(unborn, "init", "-q")
    (unborn / "first.txt").write_text("hi\n", encoding="utf-8")
    ts = dt.datetime.combine(dt.date(2026, 12, 22), dt.time(12, 0)).timestamp()
    os.utime(unborn / "first.txt", (ts, ts))

    gone_path = (repos / "missing").as_posix()
    md = s.tmp / "PROJECTS.md"
    initial = (
        "# Projects\n"
        "Hand-written intro line.\n"
        "Agents: yes is set only by the user.\n"
        "Activity lines are updated by script.\n"
        f"Folders: {repos.as_posix()}\n"
        "Ignore: skip-me\n\n"
        "## Active\n"
        "### alpha\n"
        "- What: Custom hand-written description.\n"
        "- Custom: keep me byte for byte\n"
        f"- Where: {alpha.as_posix()}\n"
        "- Next: First step\n"
        "- Next: Second step\n"
        "- Agents: yes\n"
        "- Activity: stale text\n\n"
        "### beta\n"
        "- What: Old repo that should move to Paused.\n"
        f"- Where: {beta.as_posix()}\n"
        "- Next: not known yet\n"
        "- Agents: no\n"
        "- Activity: last commit 2026-12-20, 0 unsaved files\n\n"
        "### missing\n"
        "- What: Folder is gone.\n"
        f"- Where: {gone_path}\n"
        "- Next: not known yet\n"
        "- Agents: no\n"
        "- Activity: old\n\n"
        "### unborn\n"
        "- What: Repo with no commits yet.\n"
        f"- Where: {unborn.as_posix()}\n"
        "- Next: Make first commit.\n"
        "- Agents: no\n"
        "- Activity: old\n\n"
        "### broken-entry\n"
        "This entry has no Where line so leave it untouched.\n\n"
        "## Paused\n"
        "### gamma\n"
        "- What: Plain folder that should move to Active.\n"
        f"- Where: {gamma.as_posix()}\n"
        "- Next: not known yet\n"
        "- Agents: yes\n"
        "- Activity: changed 2026-01-01\n\n"
        "## Done\n"
        "### done-proj\n"
        "- What: Finished project stays in Done.\n"
        f"- Where: {done_repo.as_posix()}\n"
        "- Next: not known yet\n"
        "- Agents: no\n"
        "- Activity: old\n"
    )
    md.write_bytes(initial.encode("utf-8"))

    assert projects.refresh(md, today=today) == 0
    after = md.read_text(encoding="utf-8")
    assert "- What: Custom hand-written description.\n" in after
    assert "- Custom: keep me byte for byte\n" in after
    assert "- Agents: yes\n" in after
    assert "This entry has no Where line so leave it untouched.\n" in after

    assert "- Activity: last commit 2026-12-25, 2 unsaved files\n" in after
    assert "- Activity: last commit 2026-10-01, 0 unsaved files\n" in after
    assert "- Activity: changed 2026-12-20\n" in after
    assert "- Activity: folder not found\n" in after
    assert "- Activity: no commits yet, 1 unsaved file\n" in after
    assert "- Activity: last commit 2026-12-29, 0 unsaved files\n" in after

    active_part, rest = after.split("## Paused\n", 1)
    paused_part, done_part = rest.split("## Done\n", 1)
    assert "### alpha\n" in active_part and "### gamma\n" in active_part and "### beta\n" not in active_part
    assert "### beta\n" in paused_part and "### gamma\n" not in paused_part
    assert "### done-proj\n" in done_part and "### broken-entry\n" in active_part
    assert "### brand-new\n" in active_part and after.count("### brand-new\n") == 1
    assert "### skip-me" not in after
    assert "- What: not described yet\n" in active_part and "- Next: not known yet\n" in active_part

    bytes_after_first = md.read_bytes()
    mtime_before = md.stat().st_mtime_ns
    assert projects.refresh(md, today=today) == 0
    assert md.read_bytes() == bytes_after_first and md.stat().st_mtime_ns == mtime_before
    assert md.read_text(encoding="utf-8").count("### brand-new\n") == 1

    shown = subprocess.run([sys.executable, str(HERE / "projects.py"), "--allowed", str(md)],
                           capture_output=True, text=True, env=s.env, creationflags=d.NO_WINDOW)
    assert shown.returncode == 0, shown.stderr
    rows = [json.loads(line) for line in shown.stdout.splitlines() if line.strip()]
    assert {r["name"]: r for r in rows} == {
        "alpha": {"name": "alpha", "paths": [alpha.as_posix()], "next": ["First step", "Second step"]},
        "gamma": {"name": "gamma", "paths": [gamma.as_posix()], "next": ["not known yet"]},
    }, rows

    # Missing file is never created, and a concurrent edit mid-refresh aborts the write.
    missing = s.tmp / "NOPE.md"
    for flag in ("--refresh", "--allowed"):
        res = subprocess.run([sys.executable, str(HERE / "projects.py"), flag, str(missing)],
                             capture_output=True, text=True, env=s.env, creationflags=d.NO_WINDOW)
        assert res.returncode != 0 and not missing.exists()

    race_md = s.tmp / "RACE.md"
    race_md.write_text(
        "# Projects\n\n## Active\n### alpha\n- What: test\n"
        f"- Where: {alpha.as_posix()}\n- Next: not known yet\n- Agents: no\n- Activity: stale\n",
        encoding="utf-8",
    )
    race_code = (
        "import datetime as dt, pathlib, sys; sys.path.insert(0, sys.argv[1]); import projects\n"
        "md = pathlib.Path(sys.argv[2]); orig = projects._entry_activity\n"
        "def mut(paths):\n"
        "    res = orig(paths); md.write_text(md.read_text(encoding='utf-8') + '\\n# external edit\\n', encoding='utf-8'); return res\n"
        "projects._entry_activity = mut\n"
        "sys.exit(projects.refresh(md, today=dt.date(2026, 12, 30)))\n"
    )
    raced = subprocess.run([sys.executable, "-c", race_code, str(HERE), str(race_md)],
                           capture_output=True, text=True, env=s.env, creationflags=d.NO_WINDOW)
    assert raced.returncode != 0
    final_race = race_md.read_text(encoding="utf-8")
    assert "# external edit" in final_race and "- Activity: stale\n" in final_race

    # done.py integration: skips missing ~/PROJECTS.md and ORCH_CALLER, claims at most once a day across concurrent ends, never fails the hook.
    s.taste.parent.mkdir(parents=True, exist_ok=True)
    s.taste.with_name("no-learning").write_text("", encoding="utf-8")
    home_md = s.home / "PROJECTS.md"
    stamp_file = s.logs / "projects-refresh"

    def run_done(env_extra=None):
        return run_warm("done.py", env={**s.env, **(env_extra or {})}, stdin='{"session_id":"none"}')[0]

    def start_done():
        return subprocess.Popen(
            [sys.executable, str(HERE / "done.py")],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, env=s.env, creationflags=d.NO_WINDOW,
        )

    assert run_done() == 0 and not home_md.exists() and not stamp_file.exists()

    stale_doc = (
        "# Projects\n\n## Active\n### alpha\n- What: test\n"
        f"- Where: {alpha.as_posix()}\n- Next: First step\n- Agents: no\n- Activity: stale\n"
    )
    home_md.write_text(stale_doc, encoding="utf-8")

    assert run_done({d.CALLER: "1"}) == 0 and not stamp_file.exists() and "- Activity: stale\n" in home_md.read_text(encoding="utf-8")

    # Concurrent stops claim the daily refresh only once.
    once_code = (
        "import sys; sys.path.insert(0, sys.argv[1])\n"
        "from concurrent.futures import ThreadPoolExecutor\n"
        "import delegate as d, done\n"
        "started = []\n"
        "d.detach = lambda argv: started.append(argv)\n"
        "with ThreadPoolExecutor(4) as pool:\n"
        "    list(pool.map(lambda _: done.start_projects(), range(4)))\n"
        "assert len(started) == 1, started\n"
    )
    once = subprocess.run([sys.executable, "-c", once_code, str(HERE)], capture_output=True, text=True, env=s.env, creationflags=d.NO_WINDOW)
    assert once.returncode == 0, once.stderr
    stamp_file.unlink()

    p1, p2 = start_done(), start_done()
    for proc in (p1, p2):
        proc.stdin.write('{"session_id":"none"}')
        proc.stdin.close()
    for proc in (p1, p2):
        proc.wait(30)
        assert proc.returncode == 0
    wait_for(lambda: "2 unsaved files" in home_md.read_text(encoding="utf-8"))
    assert stamp_file.is_file()

    # Second stop on the same day does not refresh again; expired stamp refreshes again; broken log dir does not fail the hook.
    home_md.write_text(stale_doc, encoding="utf-8")
    assert run_done() == 0 and "- Activity: stale\n" in home_md.read_text(encoding="utf-8")

    os.utime(stamp_file, (time.time() - 90000,) * 2)
    assert run_done() == 0
    wait_for(lambda: "2 unsaved files" in home_md.read_text(encoding="utf-8"))

    bad_logs = s.tmp / "blocked-logs"
    bad_logs.write_text("file", encoding="utf-8")
    assert run_done({"ORCH_LOG_DIR": str(bad_logs)}) == 0


CASES = [  # the slow ones first, so that the last seconds are not spent waiting for one of them
    parallel_writers_keep_the_index_and_bring_every_change_back, failed_copy_resumes_and_conflicts_leave_every_file_alone,
    parallel_only_needs_git_for_writes, copy_applies_when_the_project_is_free_again,
    locked_path_stops_the_whole_apply, interrupted_apply_restores_only_missing_files, skipped_deletion_is_not_a_success,
    committed_copy_keeps_history_and_discards_only_cache, unused_copies_are_removed, apply_warning_keeps_the_answer_and_private_files,
    bench_runs_in_a_fresh_export_without_touching_the_repo, a_run_without_changes_is_pointed_out, unfinished_edits_are_handed_over, projects_list_refreshes_and_preserves_hand_written_lines,
    learning_filters_checks_and_updates_taste, bad_config_and_usage_exit_4, second_write_run_is_refused_until_the_first_is_settled,
    the_phone_rings_only_when_it_may, watchers_share_one_low_line, cut_off_run_is_continued_once, second_cut_ends_the_run, a_limit_only_stops_its_own_pool,
    first_choice_succeeds, rate_limit_cools_down_and_falls_back, rate_limit_uses_the_stated_reset_time,
    reset_time_formats, auth_error_has_no_cooldown, signed_out_agy_is_skipped_before_it_runs,
    timeout_kills_the_process_tree, empty_output_is_a_failure,
    answer_mentioning_quota_is_a_success, error_envelope_with_exit_0_is_a_failure,
    denied_command_is_not_a_success,
    a_model_the_account_cannot_use_is_skipped, nothing_opens_a_window, engine_that_runs_low_goes_last, subagent_handover_is_logged,
    changes_during_a_review_are_reported, blank_title_falls_back_to_the_prompt,
    sound_waits_for_the_last_agent, sound_plays_once_per_request, model_names,
    agy_quota_rows, steps_from_every_stream, ended_runs_and_usual_time, idle_counts_checks_not_the_clock, stretches_of_work,
    dashboard_shows_what_runs, dashboard_replaces_itself_after_an_update, only_the_page_itself_may_act, task_starts_as_plain_arguments,
    runs_stop_only_when_it_is_that_run, rules_are_removed_restored_and_added, details_and_reports, subagents_are_shown,
    network_page_only_shows, free_text_on_the_network_page_is_scrubbed, removing_a_device_from_the_link_stops_the_link, devices_wait_to_be_allowed, waiting_devices_are_limited, a_hiccup_of_the_network_is_short,
    nobody_gets_an_answer_before_it_is_clear_where_the_pc_is, only_a_watching_television_keeps_the_pc_awake,
    usage_is_checked_once_a_minute_or_when_somebody_looks, one_failed_usage_check_keeps_the_last_numbers, a_viewer_keeps_the_dashboard_running,
    first_scan_survives_a_restart_and_a_second_process, each_claude_request_costs_once, codex_sessions_cost_what_is_new_in_them, several_attempts_are_one_amount,
    share_of_the_limit_needs_the_window_alone, totals_follow_the_local_month, only_unread_parts_start_a_scan_process, a_damaged_record_is_counted_anew, agy_conversations_are_counted,
    all_engines_fail, subagent_route,
    larger_tasks_need_more_quota, only_agy_is_told_to_ignore_its_plugins,
    low_agy_quota_is_skipped, low_codex_quota_is_skipped, task_args_apply_to_their_task_only,
    old_run_files_are_deleted, prompt_arrives_intact_and_api_keys_do_not, cmd_shim_rejects_an_unsafe_prompt,
    long_output_is_truncated, partial_edits_are_stashed, dirty_tree_is_protected,
    review_is_read_only_and_allows_a_dirty_tree, resumes_keep_the_engine_and_model, failed_review_leaves_the_users_edits_alone,
    stopped_run_kills_its_engine_and_keeps_the_marker,
    result_survives_a_deleted_marker, no_fallback_after_a_partial_edit_outside_git,
    corrupt_cooldown_file_is_ignored, missing_binary_is_skipped, dry_run_and_status,
    usage_shows_every_account, short_dates,
    memory_is_read_and_short_peaks_do_not_count, suggestions_leave_protected_programs_alone, low_memory_never_stops_a_run,
    unclear_answers_count_as_none, calls_are_chosen_on_the_local_page_only,
    preferences_reach_prompts_except_on_resume, status_reports_track_record,
    learning_keeps_what_changed_meanwhile, only_one_learner_takes_over_an_old_lock, bench_explains_a_repository_it_cannot_export,
    installer_keeps_files_it_did_not_write, projects_list_survives_a_missing_last_line_break,
]


def check(case):
    folder, problem = tempfile.TemporaryDirectory(prefix="orch-test-"), None
    try:
        case(Sandbox(folder.name))
    except Exception as e:
        problem = f"{type(e).__name__}: {e}"
    for _ in range(40):  # an engine that was just ended may still hold it for a moment
        try:
            folder.cleanup()
            break
        except OSError:
            time.sleep(0.25)
    return problem


def main():
    try:
        with ThreadPoolExecutor(8) as pool:
            results = list(pool.map(check, CASES))
    finally:
        for worker in _warm_all:
            worker.kill()
            worker.wait()
    for case, problem in zip(CASES, results):
        print(f"FAIL {case.__name__}: {problem}" if problem else f"PASS {case.__name__}")
    print(f"{results.count(None)}/{len(CASES)} passed")
    return 1 if any(results) else 0

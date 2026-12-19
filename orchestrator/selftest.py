"""Zero-quota tests for delegate.py. Fake `codex`, `agy` and `claude` commands are put first on PATH."""
import json
import os
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import delegate as d

HERE = Path(__file__).resolve().parent
STUB = r'''
import json, os, pathlib, sys, time
name, args = sys.argv[1], sys.argv[2:]
mode = os.environ.get("STUB_" + name.upper(), "ok")
if args == ["--version"]:
    print(name, "0.0-stub"); sys.exit()
if args == ["login", "--status"]:
    sys.exit(mode == "auth")
if args == ["app-server"]:
    used = os.environ.get("STUB_CODEX_USED")
    for line in sys.stdin:
        if used and json.loads(line).get("id") == 2:
            window = {"usedPercent": int(used), "windowDurationMins": 10080, "resetsAt": 1800000000}
            print(json.dumps({"id": 2, "result": {"rateLimits": {"primary": None, "secondary": window}}}), flush=True)
        if not used: sys.exit()
    sys.exit()
if args == ["usage"]:
    print(os.environ.get("STUB_USAGE", "")); sys.exit()
if name == "claude":
    assert args == ["--safe-mode", "-p", "/usage"] and "ANTHROPIC_API_KEY" not in os.environ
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
if mode == "empty": answer = ""
if mode == "write": pathlib.Path("new.txt").write_text("new")
if mode == "partial":
    pathlib.Path("partial.txt").write_text("half")
    error, code = "boom, request id 1429401", 1
if mode == "sleep":
    pathlib.Path("started.txt").write_text("")
    time.sleep(14)
    pathlib.Path("survived.txt").write_text("the timeout did not kill me")
if name == "codex":
    if error:
        print(json.dumps({"type": "turn.failed", "error": {"message": error}}))
    else:
        pathlib.Path(args[args.index("--output-last-message") + 1]).write_text(answer)
        print(json.dumps({"type": "turn.completed"}))
else:
    print(json.dumps({"status": "ERROR" if error else "SUCCESS", "response": "" if error else answer, "error": error}))
sys.exit(code)
'''
CODEX_FIRST, AGY_FIRST = ["codex", "agy"], ["agy", "codex"]
WRITE, REVIEW = "windows_or_test_and_debug", "code_review_second_opinion"


class Sandbox:
    """A temp dir with stub CLIs, an empty project, and its own config, cooldown file and logs."""

    def __init__(self, tmp):
        self.tmp = Path(tmp)
        self.bin, self.cwd = self.tmp / "bin", self.tmp / "project"
        self.cooldowns, self.logs = self.tmp / "cooldowns.json", self.tmp / "logs"
        self.bin.mkdir()
        self.cwd.mkdir()
        (self.bin / "stub.py").write_text(STUB, encoding="utf-8")
        for name in (*CODEX_FIRST, "claude"):
            if os.name == "nt":
                (self.bin / f"{name}.cmd").write_text(f'@"{sys.executable}" "%~dp0stub.py" {name} %*\n')
            else:
                script = self.bin / name
                script.write_text(f'#!/bin/sh\n"{sys.executable}" "{self.bin}/stub.py" {name} "$@"\n')
                script.chmod(0o755)
        self.env = {
            **os.environ, "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "ORCH_ROUTES": str(self.tmp / "routes.json"), "ORCH_COOLDOWNS": str(self.cooldowns),
            "ORCH_LOG_DIR": str(self.logs), "OPENAI_API_KEY": "x", "ANTHROPIC_API_KEY": "x",
            **dict.fromkeys(("TMPDIR", "TEMP", "TMP"), str(self.tmp)),
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
        }

    def git(self, *args):
        command = ["git", "-C", str(self.cwd), "-c", "commit.gpgsign=false", *args]
        return subprocess.run(command, capture_output=True, text=True, check=True, env=self.env).stdout.strip()

    def repo(self):
        self.git("init", "-q")
        (self.cwd / "a.txt").write_text("a")
        self.git("add", "-A")
        self.git("commit", "-qm", "init")

    def run(self, *args, prompt="hi", **options):
        p = self.start(*args, **options)
        out, err = p.communicate(prompt.encode())
        try:
            return p.returncode, json.loads(out)
        except ValueError:
            raise AssertionError(f"no JSON on stdout: {out!r} {err.decode(errors='replace')[-800:]}")

    def start(self, *args, codex="ok", agy="ok", ranks=CODEX_FIRST, task=WRITE, timeout=30, edit=None, usage="", codex_used="", claude=""):
        cfg = json.loads((HERE / "routes.json").read_text(encoding="utf-8-sig"))
        cfg.update(timeout_seconds=timeout, max_output_chars=6000, cooldown_minutes=60, agy_min_remaining_pct=10, codex_min_remaining_pct=5)
        cfg["routes"][task] = ranks
        if edit:
            edit(cfg)
        Path(self.env["ORCH_ROUTES"]).write_text(json.dumps(cfg), encoding="utf-8")
        args = args or ("--task-type", task, "--cwd", str(self.cwd))
        return subprocess.Popen(
            [sys.executable, str(HERE / "delegate.py"), *args],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env={**self.env, "STUB_CODEX": codex, "STUB_AGY": agy, "STUB_USAGE": usage, "STUB_CODEX_USED": codex_used,
                 "STUB_CLAUDE": claude},
        )

    def cooldown_left(self):
        return json.loads(self.cooldowns.read_text())["codex"]["until"] - time.time()


def wait_for(found):
    end = time.time() + 40
    while not found():
        assert time.time() < end, "timed out"
        time.sleep(0.2)


def statuses(result):
    return [a["status"] for a in result["attempts"]]


def first_choice_succeeds(s):
    code, r = s.run()
    assert (code, r["engine_used"], r["fallback_triggered"], r["output"]) == (0, "codex", False, "done"), r
    assert Path(r["output_path"]).is_file(), r
    assert len((s.logs / "delegate.log.jsonl").read_text().splitlines()) == 1


def rate_limit_cools_down_and_falls_back(s):
    code, r = s.run(codex="429")
    assert (code, r["engine_used"], statuses(r)) == (0, "agy", ["rate_limit", "success"]), r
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


def timeout_kills_the_process_tree(s):
    _, r = s.run(codex="sleep", timeout=6, ranks=["codex"])
    assert statuses(r) == ["timeout"] and not s.cooldowns.exists(), r
    time.sleep(10)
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


def all_engines_fail(s):
    code, r = s.run(codex="auth", agy="empty")
    assert code == 3 and r["engine_used"] is None and statuses(r) == ["auth", "empty_output"], r


def subagent_route(s):
    code, r = s.run(ranks=[d.SUBAGENT, "codex"])
    assert (code, r["delegate_to"], r["attempts"]) == (2, d.SUBAGENT, []), r
    code, r = s.run(codex="auth", ranks=["codex", d.SUBAGENT])
    assert (code, statuses(r)) == (2, ["auth"]), r


def low_agy_quota_is_skipped(s):
    usage = "Gemini models  weekly  4% left\nClaude and GPT models  weekly  0% left"
    assert statuses(s.run(ranks=AGY_FIRST, usage=usage)[1]) == ["low_quota", "success"]
    assert statuses(s.run(ranks=AGY_FIRST, usage=usage.replace("4%", "40%"))[1]) == ["success"]
    assert statuses(s.run(ranks=AGY_FIRST, usage="Gemini models  4% used")[1]) == ["success"]


def low_codex_quota_is_skipped(s):
    _, r = s.run(codex_used="96")
    assert statuses(r) == ["low_quota", "success"] and "4% left of 7d limit" in r["attempts"][0]["reason"], r
    assert statuses(s.run(codex_used="95")[1]) == ["success"]
    assert "5% left" in s.run("--status", codex_used="95")[1]["quota"]["codex"]


def task_args_apply_to_their_task_only(s):
    def edit(cfg):
        cfg["engines"]["codex"]["task_args"] = {WRITE: ["-c", "effort=low"]}

    assert json.loads(s.run(codex="echo", edit=edit)[1]["output"])["args"][-2:] == ["-c", "effort=low"]
    assert "effort=low" not in json.loads(s.run(codex="echo", edit=edit, task=REVIEW)[1]["output"])["args"]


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
        assert json.loads(r["output"])["prompt"] == prompt, r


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
    code, r = s.run(*args, codex="partial")
    assert code == 3 and statuses(r) == ["other_error"] and s.git("stash", "list") == "", r
    assert (s.cwd / "a.txt").read_text() == "my own edit"
    (s.cwd / "partial.txt").unlink()
    code, r = s.run(*args, codex="write")
    assert code == 0 and "new.txt" in r["files_changed"] and "a.txt" not in r["files_changed"], r


def review_is_read_only_and_allows_a_dirty_tree(s):
    s.repo()
    (s.cwd / "a.txt").write_text("my own edit")
    code, r = s.run(codex="echo", task=REVIEW)
    assert code == 0 and "read-only" in json.loads(r["output"])["args"], r


def failed_review_leaves_the_users_edits_alone(s):
    s.repo()
    code, r = s.run(codex="partial", task=REVIEW)
    assert code == 3 and (s.cwd / "partial.txt").exists() and s.git("stash", "list") == "", r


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
    time.sleep(15)
    assert not (s.cwd / "survived.txt").exists(), "the engine outlived the stopped run"


def result_survives_a_deleted_marker(s):
    with s.start(codex="sleep") as p:
        p.stdin.write(b"hi")
        p.stdin.close()
        wait_for(lambda: (s.cwd / "started.txt").exists())
        next((s.logs / "running").glob("*")).unlink()
        assert json.loads(p.stdout.read())["engine_used"] == "codex"


def no_fallback_after_a_partial_edit_outside_git(s):
    code, r = s.run(codex="partial")
    assert code == 3 and statuses(r) == ["other_error"] and "partial.txt" in r["reason"] and r["warnings"], r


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
    assert [s.run("--nonsense")[0], s.run("--task-type", "x")[0], s.run(prompt=" ")[0]] == [4, 4, 4]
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


CASES = [
    first_choice_succeeds, rate_limit_cools_down_and_falls_back, rate_limit_uses_the_stated_reset_time,
    reset_time_formats, auth_error_has_no_cooldown, signed_out_agy_is_skipped_before_it_runs,
    timeout_kills_the_process_tree, empty_output_is_a_failure,
    answer_mentioning_quota_is_a_success, error_envelope_with_exit_0_is_a_failure, all_engines_fail, subagent_route,
    low_agy_quota_is_skipped, low_codex_quota_is_skipped, task_args_apply_to_their_task_only,
    old_run_files_are_deleted, prompt_arrives_intact_and_api_keys_do_not, cmd_shim_rejects_an_unsafe_prompt,
    long_output_is_truncated, partial_edits_are_stashed, dirty_tree_is_protected,
    review_is_read_only_and_allows_a_dirty_tree, failed_review_leaves_the_users_edits_alone,
    second_write_run_is_refused_until_the_first_is_settled, stopped_run_kills_its_engine_and_keeps_the_marker,
    result_survives_a_deleted_marker, no_fallback_after_a_partial_edit_outside_git,
    corrupt_cooldown_file_is_ignored, missing_binary_is_skipped, bad_config_and_usage_exit_4, dry_run_and_status,
    usage_shows_every_account, short_dates,
]


def check(case):
    with tempfile.TemporaryDirectory(prefix="orch-test-") as tmp:
        try:
            case(Sandbox(tmp))
            return None
        except Exception as e:
            return f"{type(e).__name__}: {e}"


def main():
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(check, CASES))
    for case, problem in zip(CASES, results):
        print(f"FAIL {case.__name__}: {problem}" if problem else f"PASS {case.__name__}")
    print(f"{results.count(None)}/{len(CASES)} passed")
    return 1 if any(results) else 0

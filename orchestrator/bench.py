#!/usr/bin/env python3
"""Run private benchmark tasks in ~/.claude/orchestrator/bench/NAME/ against chosen models.

--list shows the tasks.
--run --engine E [--model M] [--task NAME] previews what would run and the quota left; add --yes to run it.
--results prints a table per model and task type from LOG_DIR/bench.jsonl.
"""
import argparse
import json
import os
import re
import shutil
import signal
import stat
import statistics
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

import delegate as d

CLAUDE = d.env_path("CLAUDE_CONFIG_DIR", "~/.claude")
BENCH_DIR = CLAUDE / "orchestrator" / "bench"
RESULTS = d.LOG_DIR / "bench.jsonl"
TASK_NAME = re.compile(r"[\w][\w.-]*")


def git_env():
    return {
        **d.child_env(),
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_AUTHOR_NAME": "bench",
        "GIT_AUTHOR_EMAIL": "bench@example.invalid",
        "GIT_COMMITTER_NAME": "bench",
        "GIT_COMMITTER_EMAIL": "bench@example.invalid",
    }


def resolve_commit(repo, rev):
    binary = shutil.which("git")
    if not binary:
        raise d.UsageError("'git' is not on PATH")
    r = subprocess.run(
        [binary, "-C", str(repo), "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}"],
        capture_output=True, stdin=subprocess.DEVNULL, env=git_env(), creationflags=d.NO_WINDOW,
    )
    out = r.stdout.decode("utf-8", "replace").strip()
    return out if r.returncode == 0 and out else None


def load_task(cfg, folder):
    name = folder.name
    spec_path = folder / "task.json"
    prompt_path = folder / "prompt.md"
    try:
        spec = json.loads(spec_path.read_text(encoding="utf-8-sig"))
    except OSError as e:
        raise d.UsageError(f"task '{name}': cannot read {spec_path}: {e.strerror}")
    except ValueError as e:
        raise d.UsageError(f"task '{name}': invalid JSON in {spec_path}: {e}")
    if not isinstance(spec, dict):
        raise d.UsageError(f"task '{name}': task.json must be an object")
    try:
        prompt = prompt_path.read_text(encoding="utf-8-sig")
    except OSError as e:
        raise d.UsageError(f"task '{name}': cannot read {prompt_path}: {e.strerror}")
    if not prompt.strip():
        raise d.UsageError(f"task '{name}': prompt.md is empty")

    repo_raw = spec.get("repo")
    if not isinstance(repo_raw, str) or not repo_raw.strip():
        raise d.UsageError(f"task '{name}': 'repo' must be a path")
    repo = Path(repo_raw.strip()).expanduser().resolve()
    if not repo.is_dir():
        raise d.UsageError(f"task '{name}': repo is not a directory: {repo}")

    commit = spec.get("commit")
    if not isinstance(commit, str) or not commit.strip() or commit.strip().startswith("-"):
        raise d.UsageError(f"task '{name}': 'commit' must be a valid revision")
    commit = commit.strip()
    sha = resolve_commit(repo, commit)
    if not sha:
        raise d.UsageError(f"task '{name}': commit '{commit}' not found in {repo}")

    task_type = spec.get("task_type")
    if not isinstance(task_type, str) or task_type not in cfg["routes"]:
        raise d.UsageError(f"task '{name}': unknown task_type {task_type!r}")

    check = spec.get("check")
    if not isinstance(check, list) or not check or not all(isinstance(a, str) and a for a in check):
        raise d.UsageError(f"task '{name}': 'check' must be a non-empty list of strings")

    timeout_s = spec.get("timeout_s")
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)) or timeout_s <= 0:
        raise d.UsageError(f"task '{name}': 'timeout_s' must be a positive number")

    hidden = folder / "hidden"
    if hidden.exists() and not hidden.is_dir():
        raise d.UsageError(f"task '{name}': 'hidden' must be a directory")

    return {
        "name": name,
        "repo": repo,
        "commit": commit,
        "sha": sha,
        "task_type": task_type,
        "check": check,
        "timeout_s": timeout_s,
        "prompt": prompt,
        "hidden": hidden if hidden.is_dir() else None,
    }


def load_tasks(cfg, only=None):
    if only is not None:
        if not TASK_NAME.fullmatch(only):
            raise d.UsageError(f"invalid task name: {only!r}")
        folder = BENCH_DIR / only
        if not folder.is_dir():
            raise d.UsageError(f"unknown bench task '{only}' in {BENCH_DIR}")
        return [load_task(cfg, folder)]
    if not BENCH_DIR.is_dir():
        return []
    folders = sorted((p for p in BENCH_DIR.iterdir() if p.is_dir() and TASK_NAME.fullmatch(p.name)), key=lambda p: p.name)
    return [load_task(cfg, folder) for folder in folders]


def format_table(headers, rows):
    widths = [max(len(h), *(len(r[i]) for r in rows)) for i, h in enumerate(headers)]
    lines = ["  ".join(h.ljust(w) for h, w in zip(headers, widths)).rstrip()]
    for row in rows:
        lines.append("  ".join(cell.ljust(w) for cell, w in zip(row, widths)).rstrip())
    return "\n".join(lines)


def list_tasks(cfg):
    tasks = load_tasks(cfg)
    if not tasks:
        print(f"No bench tasks in {BENCH_DIR}")
        return d.OK
    rows = [
        (t["name"], t["task_type"], f"{t['timeout_s']:g}s", t["sha"][:7], str(t["repo"]) + (" (+hidden)" if t["hidden"] else ""))
        for t in tasks
    ]
    print(format_table(("Task", "Task type", "Timeout", "Commit", "Repo"), rows))
    return d.OK


def effective_model(cfg, engine, task_type, requested_model):
    return requested_model or d.model_of(engine, d.command_template(cfg, engine, task_type, requested_model))


def export_commit(repo, sha, dest):
    binary = shutil.which("git")
    if not binary:
        raise d.UsageError("'git' is not on PATH")
    env = git_env()
    archive = dest.parent / "export.tar"
    r = subprocess.run(
        [binary, "-C", str(repo), "archive", "--format=tar", "-o", str(archive), sha],
        capture_output=True, stdin=subprocess.DEVNULL, env=env, creationflags=d.NO_WINDOW,
    )
    if r.returncode != 0:
        raise d.UsageError(f"git archive failed for {sha} in {repo}: {r.stderr.decode('utf-8', 'replace').strip()}")
    dest.mkdir(parents=True, exist_ok=True)
    base = dest.resolve()
    try:
        with tarfile.open(archive, "r") as tf:
            if hasattr(tarfile, "data_filter"):
                tf.extractall(dest, filter="data")
            else:
                for member in tf.getmembers():
                    target = (dest / member.name).resolve()
                    if member.isdev() or (base != target and base not in target.parents):
                        raise d.UsageError(f"unsafe path in archive: {member.name}")
                tf.extractall(dest)
    except tarfile.TarError as e:  # such as a symlink to an absolute path
        raise d.UsageError(f"cannot export {sha[:7]} of {repo}: {e}")
    archive.unlink(missing_ok=True)
    for args in (("init", "-q"), ("add", "-A"), ("-c", "commit.gpgsign=false", "commit", "-qm", "init", "--allow-empty")):
        step = subprocess.run(
            [binary, "-C", str(dest), *args],
            capture_output=True, stdin=subprocess.DEVNULL, env=env, creationflags=d.NO_WINDOW,
        )
        if step.returncode != 0:
            raise d.UsageError(f"git {args[0]} failed in temp repo: {step.stderr.decode('utf-8', 'replace').strip()}")


def copy_hidden(hidden, workdir):
    base = workdir.resolve()
    for root, dirs, files in os.walk(hidden):
        rel = Path(root).relative_to(hidden)
        target_dir = workdir / rel
        if target_dir.is_symlink() or target_dir.is_file():
            target_dir.unlink()
        target_dir.mkdir(parents=True, exist_ok=True)
        resolved_dir = target_dir.resolve()
        if base != resolved_dir and base not in resolved_dir.parents:
            raise d.UsageError(f"refusing to write outside workdir: {target_dir}")
        for dname in dirs:
            sub = target_dir / dname
            if sub.is_symlink() or sub.is_file():
                sub.unlink()
        for fname in files:
            dst = target_dir / fname
            if dst.is_symlink() or dst.exists():
                if dst.is_dir() and not dst.is_symlink():
                    remove_tree(dst)
                else:
                    dst.unlink()
            shutil.copy2(Path(root) / fname, dst)


def remove_tree(folder):
    def writable(func, path, _):
        try:
            os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
            func(path)
        except OSError:
            pass

    for _ in range(40):
        shutil.rmtree(folder, onerror=writable)
        if not os.path.exists(folder):
            return
        time.sleep(0.25)


def run_check(check_argv, workdir, timeout_s):
    cmd0 = check_argv[0]
    if "/" in cmd0 or os.path.sep in cmd0:
        candidate = workdir / cmd0
        binary = str(candidate) if not os.path.isabs(cmd0) and candidate.exists() else cmd0
    else:
        binary = shutil.which(cmd0) or cmd0
    try:
        code, _, _ = d.run([binary, *check_argv[1:]], cwd=workdir, timeout=timeout_s)
        return code == 0
    except OSError:
        return False


def no_fair_chance(attempt):
    """Whether the engine was skipped, could not start, or was turned away, which says nothing about the model."""
    return not attempt["duration_s"] or attempt["status"] in ("rate_limit", "auth", "model_unavailable")


def run_bench(cfg, engine, requested_model, only_task, yes):
    tasks = load_tasks(cfg, only_task)
    if not tasks:
        raise d.UsageError(f"no bench tasks in {BENCH_DIR}")
    models = list(dict.fromkeys(effective_model(cfg, engine, t["task_type"], requested_model) for t in tasks))
    checks = d.precheck(cfg, engine, models)
    if not yes:
        seen = {}
        for m in models:
            skip, note, _ = checks[m]
            key = d.pool_key(engine, d.pool_of(cfg, engine, m))
            seen[key] = f"{note} ({skip[0]}: {skip[1]})" if skip else note
        for label, note in seen.items():
            print(f"Quota ({label}): {note}")
        rows = [
            (t["name"], t["task_type"], engine, effective_model(cfg, engine, t["task_type"], requested_model) or "default", f"{t['timeout_s']:g}s")
            for t in tasks
        ]
        print("\n" + format_table(("Task", "Task type", "Engine", "Model", "Timeout"), rows))
        print(f"\nPass --yes to run {len(tasks)} task(s).")
        return d.OK

    RESULTS.parent.mkdir(parents=True, exist_ok=True)
    for i, t in enumerate(tasks):
        model = effective_model(cfg, engine, t["task_type"], requested_model) or "default"
        tmp = Path(tempfile.mkdtemp(prefix=f"orch-bench-{t['name']}-"))
        try:
            workdir = tmp / (t["repo"].name or t["name"])
            export_commit(t["repo"], t["sha"], workdir)
            task_cfg = {**cfg, "timeout_seconds": t["timeout_s"]}
            started = time.time()
            code, result = d.delegate(
                task_cfg, t["task_type"], t["prompt"], workdir, False,
                f"bench: {t['name']}", only_engine=engine, requested_model=requested_model, bench=True, titled=True,
            )
            last, passed = result["attempts"][-1], False
            if code == d.OK:
                if t["hidden"]:
                    copy_hidden(t["hidden"], workdir)
                passed = run_check(t["check"], workdir, t["timeout_s"])
            seconds = round(max(time.time() - started, 0.1), 1)
        finally:
            remove_tree(tmp)
        if code != d.OK and no_fair_chance(last):
            print(f"SKIP  {t['name']}  {engine} ({model})  {last['status']}: {last['reason']}")
            print(f"No result written, {len(tasks) - i - 1} more task(s) not run.")
            return d.ALL_FAILED
        row = {
            "task": t["name"],
            "task_type": t["task_type"],
            "engine": engine,
            "model": model,
            "status": "pass" if passed else "fail",
            "seconds": seconds,
            "date": d.stamp()[:10],
        }
        with open(RESULTS, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(f"{row['status'].upper():4}  {row['task']}  {row['engine']} ({row['model']})  {row['seconds']:.1f}s")
    return d.OK


def task_type_from_disk(name):
    if not isinstance(name, str) or not TASK_NAME.fullmatch(name):
        return None
    try:
        spec = json.loads((BENCH_DIR / name / "task.json").read_text(encoding="utf-8-sig"))
        value = spec.get("task_type") if isinstance(spec, dict) else None
        return value if isinstance(value, str) and value else None
    except (OSError, ValueError):
        return None


def show_results():
    buckets = {}
    try:
        with open(RESULTS, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(row, dict):
                    continue
                engine, status = row.get("engine"), row.get("status")
                seconds = row.get("seconds")
                task_type = row.get("task_type") or task_type_from_disk(row.get("task"))
                if not isinstance(engine, str) or not engine or not isinstance(task_type, str) or not task_type:
                    continue
                if status not in ("pass", "fail"):
                    continue
                if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or seconds < 0:
                    continue
                model = row.get("model") if isinstance(row.get("model"), str) and row.get("model") else "default"
                date = row.get("date") if isinstance(row.get("date"), str) else ""
                cell = buckets.setdefault((engine, model, task_type), {"runs": 0, "passed": 0, "times": [], "last": ""})
                cell["runs"] += 1
                if status == "pass":
                    cell["passed"] += 1
                cell["times"].append(float(seconds))
                if date > cell["last"]:
                    cell["last"] = date
    except FileNotFoundError:
        pass
    if not buckets:
        print("No bench results yet.")
        return d.OK
    ordered = sorted(
        buckets.items(),
        key=lambda item: (item[0][2], -item[1]["passed"] / item[1]["runs"], statistics.median(item[1]["times"]), item[0][0], item[0][1]),
    )
    rows = [
        (
            engine,
            model,
            task_type,
            f"{s['passed']}/{s['runs']} ({round(100 * s['passed'] / s['runs'])}%)",
            f"{statistics.median(s['times']):.1f}s",
            s["last"],
        )
        for (engine, model, task_type), s in ordered
    ]
    print(format_table(("Engine", "Model", "Task type", "Pass", "Median", "Last"), rows))
    return d.OK


def main(argv=None):
    p = d.Parser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--list", action="store_true", help="show configured bench tasks")
    mode.add_argument("--run", action="store_true", help="preview or run bench tasks")
    mode.add_argument("--results", action="store_true", help="print pass rates per model and task type")
    p.add_argument("--engine", help="engine to benchmark (required with --run)")
    p.add_argument("--model", help="override model for --engine")
    p.add_argument("--task", metavar="NAME", help="run only one bench task")
    p.add_argument("--yes", action="store_true", help="confirm and execute --run")
    try:
        args = p.parse_args(argv)
        if not args.run and (args.engine or args.model or args.task or args.yes):
            raise d.UsageError("--engine, --model, --task and --yes are only for --run")
        if args.results:
            return show_results()
        cfg = d.load_config()
        if args.list:
            return list_tasks(cfg)
        if not args.engine:
            raise d.UsageError("--run requires --engine")
        if args.engine == d.SUBAGENT or args.engine not in cfg["engines"]:
            raise d.UsageError(f"unknown engine '{args.engine}', expected one of: {', '.join(cfg['engines'])}")
        return run_bench(cfg, args.engine, args.model, args.task, args.yes)
    except (d.UsageError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return d.USAGE


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    os.environ[d.NO_CWD_LOOKUP] = "1"
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    sys.exit(main())

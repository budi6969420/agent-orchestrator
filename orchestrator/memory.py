#!/usr/bin/env python3
"""Tells when this PC runs short of memory, and what the user could close.

--watch prints one line when memory gets low and one when it is fine again. Of several watchers only one speaks.
--status prints the current state once. Nothing here ever closes or stops anything.
"""
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

import delegate as d

CLAIM = d.LOG_DIR / "memory-low"
CHECK_SECONDS = 5
LOW_SECONDS, FINE_SECONDS = 15, 60
CLAIM_SECONDS = 1800
DOCKER_SECONDS = 10
MIN_GB = 0.2  # closing anything smaller does not help
GB = 2 ** 30

# Never suggested: Claude Code and the phone, terminals, and what Windows itself shows.
PROTECTED = re.compile(
    r"claude|yap-?fc|terminal|^(?:cmd|powershell|pwsh|conhost|openconsole|wezterm.*|alacritty|mintty|bash|zsh|kitty|iterm2?|konsole|xterm|hyper"
    r"|tabby|ghostty|warp|explorer|applicationframehost|textinputhost|systemsettings|shellexperiencehost|startmenuexperiencehost|searchhost"
    r"|shellhost|lockapp|taskmgr|widgets|dwm|csrss|winlogon|python\w*|finder|dock|loginwindow|gnome-shell|plasmashell|xorg|docker desktop)$", re.I)
# Without a list of windows, only programs known to have one count as apps.
APPS = re.compile(r"chrome|chromium|firefox|safari|msedge|microsoft edge|brave|opera|vivaldi|slack|discord|teams|spotify|telegram|signal|whatsapp|zoom", re.I)

WINDOWS_PROCESSES = """
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$parents = @{}
Get-CimInstance Win32_Process -Property ProcessId, ParentProcessId | ForEach-Object { $parents[[int]$_.ProcessId] = [int]$_.ParentProcessId }
ConvertTo-Json -Compress @(Get-Process | ForEach-Object {
  @{ pid = $_.Id; parent = $parents[[int]$_.Id]; name = $_.ProcessName; shown = "$($_.Description)"; window = $_.MainWindowHandle -ne 0
     bytes = [Math]::Min($_.WorkingSet64, $_.PrivateMemorySize64) }
})
"""


# ---------------------------------------------------------------- how much is free


def free():
    """Return free (physical memory, commit) in GB. Commit is what programs can still reserve. None means unknown."""
    try:
        if os.name == "nt":
            return windows_free()
        if sys.platform == "darwin":
            return vm_stat_free(d.run(["vm_stat"], timeout=5)[1]), None
        return meminfo_free(Path("/proc/meminfo").read_text(encoding="utf-8"))
    except (OSError, ValueError, AttributeError):
        return None, None


def windows_free():
    import ctypes

    class Status(ctypes.Structure):
        _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [(name, ctypes.c_ulonglong) for name in (
            "total", "free", "total_commit", "free_commit", "total_virtual", "free_virtual", "free_extended")]

    status = Status(length=ctypes.sizeof(Status))
    if not ctypes.WinDLL("kernel32").GlobalMemoryStatusEx(ctypes.byref(status)):
        return None, None
    return status.free / GB, status.free_commit / GB


def meminfo_free(text):
    kb = {name: int(n) for name, n in re.findall(r"^(\w+):\s+(\d+) kB", text, re.M)}
    if "MemAvailable" not in kb:
        return None, None
    return kb["MemAvailable"] / 2 ** 20, (kb["MemAvailable"] + kb.get("SwapFree", 0)) / 2 ** 20


def vm_stat_free(text):
    size = re.search(r"page size of (\d+) bytes", text)
    pages = re.findall(r"^Pages (?:free|inactive|speculative|purgeable):\s+(\d+)", text, re.M)
    return sum(map(int, pages)) * int(size[1]) / GB if size and pages else None


def limits():
    try:
        own = d.load_config().get("memory", {})
    except d.UsageError:
        own = {}
    return own.get("min_free_gb", 1.2), own.get("min_commit_gb", 2.5)


def short_of(values):
    """Return the free GB of the kind that is short, or None. Unknown counts as enough."""
    return next((have for have, least in zip(values, limits()) if have is not None and have < least), None)


class Watch:
    """Turns single readings into "low" and "fine again", so that a short peak changes nothing."""

    def __init__(self):
        self.low, self.since = False, None

    def update(self, short, now):
        """Return True if the state changed with this reading."""
        if short == self.low:
            self.since = None
            return False
        if self.since is None:
            self.since = now
        if now - self.since < (FINE_SECONDS if self.low else LOW_SECONDS):
            return False
        self.low, self.since = short, None
        return True


# ---------------------------------------------------------------- what could be closed


def processes():
    """Return {pid, parent, name, shown, window, bytes} per process, or [] if they cannot be listed."""
    try:
        if os.name == "nt":
            out = d.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", WINDOWS_PROCESSES])[1]
            return [p for p in json.loads(out) if isinstance(p, dict)]
        rows = [line.split(None, 3) for line in d.run(["ps", "-axo", "pid=,ppid=,rss=,comm="])[1].splitlines()]
    except (OSError, ValueError, TypeError):
        return []
    found = []
    for pid, parent, rss, command in (row for row in rows if len(row) == 4):
        name = command.rpartition("/")[2]
        found.append({"pid": int(pid), "parent": int(parent), "name": name, "shown": "", "window": bool(APPS.search(name)), "bytes": int(rss) * 1024})
    return found


def docker(*args):
    """Return the JSON rows a docker command prints, or [] without Docker or if it does not answer."""
    binary = shutil.which("docker")
    if not binary:
        return []
    try:
        code, out, _ = d.run([binary, *args], timeout=DOCKER_SECONDS)
        return [json.loads(line) for line in out.splitlines() if line.strip()] if code == 0 else []
    except (OSError, ValueError):
        return []


def containers():
    """Return (name, image, GB, whether it survives being stopped) per running container."""
    running = {row["ID"]: row for row in docker("ps", "--format", "{{json .}}")}
    if not running:
        return []
    # One that was started with --rm is deleted as soon as it stops.
    kept = {row["id"][:12] for row in docker("inspect", "--format", '{"id":{{json .Id}},"rm":{{json .HostConfig.AutoRemove}}}', *running) if row["rm"] is False}
    units = {"B": 1, "KIB": 2 ** 10, "MIB": 2 ** 20, "GIB": GB}
    found = []
    for row in docker("stats", "--no-stream", "--format", "{{json .}}"):
        used = re.match(r"([\d.]+)\s*([KMG]?i?B)", row.get("MemUsage", ""), re.I)
        if used and row.get("ID") in running:
            name, image = running[row["ID"]]["Names"], running[row["ID"]]["Image"]
            found.append((name, image, float(used[1]) * units.get(used[2].upper(), 0) / GB, row["ID"] in kept))
    return found


def delegated_runs():
    """The tasks that delegate.py says are running, as (process number, title)."""
    for path in (d.LOG_DIR / "active").glob("*.json"):
        try:
            run = json.loads(path.read_text(encoding="utf-8"))
            if time.time() < run["deadline"]:
                yield run["pid"], " ".join(str(run["title"]).split())[:80]
        except (OSError, ValueError, KeyError, TypeError):
            continue


def suggestions():
    """Return at most 4 things that would free memory, biggest first: {name, text, gb, undo}."""
    table = {p["pid"]: p for p in processes()}
    children = {}
    for p in table.values():
        children.setdefault(p["parent"], []).append(p["pid"])

    def below(pid):
        seen, todo = set(), [pid]
        while todo:
            at = todo.pop()
            if at in table and at not in seen:
                seen.add(at)
                todo += children.get(at, [])
        return seen

    # What a chat started belongs to it, and closing what it runs in would close the chat.
    ours = {pid for pid, p in table.items() if re.search(r"claude|yap-?fc", p["name"], re.I)} | {os.getpid()}
    around = set()
    for pid in ours:
        while pid in table and pid not in around:
            around.add(pid)
            pid = table[pid]["parent"]
    hosts = {table[pid]["name"] for pid in around}
    started = set().union(*map(below, ours))

    found = []
    for name, image, gb, kept in containers():
        text = f"Stop the Docker container {name} ({image}), " + ("its data stays" if kept else "it is deleted when it stops")
        found.append({"name": f"The Docker container {name}", "text": text + ".", "gb": gb, "undo": kept})
    for name in {p["name"] for p in table.values() if p["window"]} - hosts:
        mine = [p for p in table.values() if p["name"] == name and p["pid"] not in started]
        shown = next((p["shown"] for p in mine if p["window"] and p["shown"].strip()), name)
        if not PROTECTED.search(name) and not PROTECTED.search(shown):
            found.append({"name": shown, "text": f"Ask {shown} to close normally, so that it can save open work.",
                          "gb": sum(p["bytes"] for p in mine) / GB, "undo": True})
    found = [s for s in found if s["gb"] >= MIN_GB]
    for pid, title in delegated_runs():
        if pid in table:
            found.append({"name": f'The task "{title}"', "text": f'Wait until the task "{title}" is done.',
                          "gb": sum(table[p]["bytes"] for p in below(pid)) / GB, "undo": True})
    return [{**s, "gb": round(s["gb"], 1)} for s in sorted(found, key=lambda s: -s["gb"])[:4]]


# ---------------------------------------------------------------- commands


def shown(values, **more):
    ram, commit = (None if v is None else round(v, 1) for v in values)
    return json.dumps({"ram_free_gb": ram, "commit_free_gb": commit, **more}, ensure_ascii=False, separators=(",", ":"))


def claim_expired(path):
    try:
        return time.time() - path.stat().st_mtime > CLAIM_SECONDS
    except OSError:
        return False


def claimed_by():
    """The chat that got the last low line while it is still valid, or None."""
    try:
        return None if claim_expired(CLAIM) else CLAIM.read_text(encoding="utf-8")
    except OSError:
        return None


def watch():
    state, chat, owner = Watch(), os.environ.get("CLAUDE_CODE_SESSION_ID", ""), claimed_by()
    # An earlier watcher may have ended while memory was low. This one goes on from there.
    state.low, mine = owner is not None, bool(chat) and owner == chat
    while True:
        values = free()
        if state.update(short_of(values) is not None, time.monotonic()):
            if state.low:
                mine = d.claim_file(CLAIM, chat, claim_expired)
                if mine:
                    try:
                        found = suggestions()
                    except Exception:  # the warning matters more
                        found = []
                    print("LOW MEMORY", shown(values, suggestions=found), flush=True)
            else:
                d.discard(CLAIM)
                if mine:
                    print("MEMORY IS FINE AGAIN", shown(values), flush=True)
                mine = False
        time.sleep(CHECK_SECONDS)


def main(argv):
    if argv == ["--watch"]:
        watch()
    elif argv == ["--status"]:
        values = free()
        print(shown(values, low=short_of(values) is not None, suggestions=suggestions()))
    else:
        print("usage: memory.py --watch | --status")
        return 4
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    os.environ[d.NO_CWD_LOOKUP] = "1"
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        pass

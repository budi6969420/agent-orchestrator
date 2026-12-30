"""Keep PROJECTS.md Activity lines, Active/Paused sections, and new git repos in sync."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

DEFAULT_FILE = "~/PROJECTS.md"
GIT_TIMEOUT_SECONDS = 15
ACTIVE_DAYS = 30
MANAGED_SECTIONS = ("Active", "Paused", "Done")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass
class Entry:
    name: str
    lines: list[str]
    where: list[str] = field(default_factory=list)
    activity_idx: Optional[int] = None
    agents: str = ""
    next_items: list[str] = field(default_factory=list)

    @property
    def readable(self) -> bool:
        return bool(self.where)


@dataclass
class Section:
    name: str
    header_lines: list[str]
    entries: list[Entry]


def _normalize_path(raw: str) -> str:
    expanded = os.path.expanduser(raw.strip())
    return os.path.normcase(os.path.realpath(os.path.abspath(expanded)))


def _detect_eol(data: bytes) -> str:
    return "\r\n" if b"\r\n" in data else "\n"


def _strip_eol(line: str) -> str:
    return line.rstrip("\r\n")


def _line_eol(line: str, default: str) -> str:
    if line.endswith("\r\n"):
        return "\r\n"
    if line.endswith("\n"):
        return "\n"
    return default


def _parse_entry(lines: list[str]) -> Entry:
    heading = _strip_eol(lines[0])
    name = heading[4:].strip()
    entry = Entry(name=name, lines=list(lines))
    for i, raw in enumerate(lines[1:], start=1):
        s = _strip_eol(raw)
        if s.startswith("- Where:"):
            val = s[len("- Where:"):].strip()
            entry.where = [p.strip() for p in val.split(", ") if p.strip()]
        elif s.startswith("- Activity:"):
            entry.activity_idx = i
        elif s.startswith("- Agents:"):
            entry.agents = s[len("- Agents:"):].strip()
        elif s.startswith("- Next:"):
            entry.next_items.append(s[len("- Next:"):].strip())
    return entry


def _parse_doc(text: str) -> tuple[list[str], list[Section]]:
    lines = text.splitlines(keepends=True)
    preamble: list[str] = []
    sections: list[Section] = []
    cur_section: Optional[Section] = None
    cur_entry_lines: Optional[list[str]] = None

    def flush_entry() -> None:
        nonlocal cur_entry_lines
        if cur_section is not None and cur_entry_lines is not None:
            cur_section.entries.append(_parse_entry(cur_entry_lines))
            cur_entry_lines = None

    for line in lines:
        s = _strip_eol(line)
        if s.startswith("## "):
            flush_entry()
            cur_section = Section(name=s[3:].strip(), header_lines=[line], entries=[])
            sections.append(cur_section)
        elif cur_section is None:
            preamble.append(line)
        elif s.startswith("### "):
            flush_entry()
            cur_entry_lines = [line]
        elif cur_entry_lines is not None:
            cur_entry_lines.append(line)
        else:
            cur_section.header_lines.append(line)

    flush_entry()
    return preamble, sections


def _parse_header_list(preamble: list[str], key: str) -> list[str]:
    prefix = f"{key}:"
    for line in preamble:
        s = _strip_eol(line)
        if s.startswith(prefix):
            raw = s[len(prefix):].strip()
            return [item.strip() for item in raw.split(",") if item.strip()]
    return []


def _run_git(folder: Path, args: list[str]) -> Optional[subprocess.CompletedProcess[str]]:
    env = os.environ.copy()
    env["GIT_OPTIONAL_LOCKS"] = "0"
    try:
        return subprocess.run(
            ["git", *args],
            cwd=str(folder),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=GIT_TIMEOUT_SECONDS,
            creationflags=NO_WINDOW,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None


def _newest_change(folder: Path) -> Optional[dt.date]:
    newest: Optional[float] = None
    try:
        with os.scandir(folder) as it:
            for item in it:
                try:
                    mtime = item.stat(follow_symlinks=False).st_mtime
                    if newest is None or mtime > newest:
                        newest = mtime
                except OSError:
                    continue
    except OSError:
        return None
    if newest is None:
        return None
    return dt.date.fromtimestamp(newest)


def _format_unsaved(count: int) -> str:
    word = "file" if count == 1 else "files"
    return f"{count} unsaved {word}"


def _path_activity(raw_path: str) -> tuple[str, Optional[dt.date]]:
    folder = Path(os.path.expanduser(raw_path))
    if not folder.is_dir():
        return "folder not found", None

    if (folder / ".git").exists():
        status = _run_git(folder, ["status", "--porcelain"])
        if status is None or status.returncode != 0:
            return "git error", None
        unsaved = sum(1 for ln in status.stdout.splitlines() if ln.strip())

        log = _run_git(folder, ["log", "-1", "--format=%cs"])
        if log is None:
            return "git error", None
        commit_str = log.stdout.strip()
        if log.returncode == 0 and commit_str:
            try:
                commit_date = dt.date.fromisoformat(commit_str)
            except ValueError:
                commit_date = None
            return f"last commit {commit_str}, {_format_unsaved(unsaved)}", commit_date

        # Repo exists but has no commits yet.
        fallback_date = _newest_change(folder)
        return f"no commits yet, {_format_unsaved(unsaved)}", fallback_date

    changed = _newest_change(folder)
    if changed is None:
        return "empty folder", None
    return f"changed {changed.isoformat()}", changed


def _entry_activity(paths: list[str]) -> tuple[str, Optional[dt.date]]:
    if len(paths) == 1:
        return _path_activity(paths[0])

    parts: list[str] = []
    dates: list[dt.date] = []
    basenames = [os.path.basename(os.path.normpath(p)) for p in paths]
    unique_names = len(set(basenames)) == len(basenames)

    for raw, base in zip(paths, basenames):
        text, when = _path_activity(raw)
        label = base if unique_names else raw
        parts.append(f"{text} ({label})")
        if when is not None:
            dates.append(when)

    return "; ".join(parts), (max(dates) if dates else None)


def _set_activity_line(entry: Entry, activity_text: str, default_eol: str) -> bool:
    if entry.activity_idx is not None:
        old = entry.lines[entry.activity_idx]
        eol = _line_eol(old, default_eol)
        new_line = f"- Activity: {activity_text}{eol}"
        if new_line == old:
            return False
        entry.lines[entry.activity_idx] = new_line
        return True

    # No Activity line yet: append after the last non-blank line in the entry.
    insert_at = len(entry.lines)
    while insert_at > 0 and _strip_eol(entry.lines[insert_at - 1]) == "":
        insert_at -= 1
    if insert_at > 0 and not entry.lines[insert_at - 1].endswith("\n"):
        entry.lines[insert_at - 1] += default_eol
    entry.lines.insert(insert_at, f"- Activity: {activity_text}{default_eol}")
    entry.activity_idx = insert_at
    return True


def _ensure_trailing_blank(lines: list[str], eol: str) -> None:
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += eol
    if lines and _strip_eol(lines[-1]) != "":
        lines.append(eol)


def _strip_trailing_blanks(lines: list[str]) -> list[str]:
    out = list(lines)
    while out and _strip_eol(out[-1]) == "":
        out.pop()
    return out


def _get_or_create_section(sections: list[Section], name: str, eol: str) -> Section:
    for sec in sections:
        if sec.name == name:
            return sec
    new_sec = Section(name=name, header_lines=[f"## {name}{eol}"], entries=[])
    if name == "Active":
        sections.insert(0, new_sec)
    elif name == "Paused":
        idx = next((i + 1 for i, s in enumerate(sections) if s.name == "Active"), 0)
        sections.insert(idx, new_sec)
    else:
        sections.append(new_sec)
    return new_sec


def _discover_new_entries(
    watch_dirs: list[str],
    ignore_names: set[str],
    known_paths: set[str],
    eol: str,
) -> list[Entry]:
    new_entries: list[Entry] = []
    for raw_dir in watch_dirs:
        expanded = Path(os.path.expanduser(raw_dir))
        if not expanded.is_dir():
            continue
        try:
            children = sorted(os.scandir(expanded), key=lambda e: e.name.casefold())
        except OSError:
            continue
        for child in children:
            try:
                if not child.is_dir(follow_symlinks=False):
                    continue
                if not (Path(child.path) / ".git").exists():
                    continue
            except OSError:
                continue
            if child.name.casefold() in ignore_names:
                continue
            norm = _normalize_path(child.path)
            if norm in known_paths:
                continue
            known_paths.add(norm)
            if raw_dir.startswith("~"):
                where_str = raw_dir.rstrip("/\\") + "/" + child.name
            else:
                where_str = Path(child.path).as_posix()
            act_text, _ = _path_activity(where_str)
            entry_lines = [
                f"### {child.name}{eol}",
                f"- What: not described yet{eol}",
                f"- Where: {where_str}{eol}",
                f"- Next: not known yet{eol}",
                f"- Agents: no{eol}",
                f"- Activity: {act_text}{eol}",
            ]
            new_entries.append(_parse_entry(entry_lines))
    return new_entries


def _render_doc(preamble: list[str], sections: list[Section], eol: str) -> str:
    out: list[str] = list(preamble)
    for s_idx, sec in enumerate(sections):
        if s_idx > 0:
            _ensure_trailing_blank(out, eol)
        out.extend(sec.header_lines)
        for e_idx, entry in enumerate(sec.entries):
            if e_idx > 0:
                _ensure_trailing_blank(out, eol)
            out.extend(entry.lines)
    return "".join(out)


def _atomic_write(target: Path, data: bytes) -> None:
    tmp_path: Optional[str] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=str(target.parent),
            prefix=".projects-",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_path = tmp.name
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp_path, target)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def refresh(file_path: Path, today: Optional[dt.date] = None) -> int:
    if not file_path.is_file():
        print(f"File not found: {file_path}", file=sys.stderr)
        return 1

    orig_bytes = file_path.read_bytes()
    eol = _detect_eol(orig_bytes)
    text = orig_bytes.decode("utf-8")
    if text and not text.endswith("\n"):
        text += eol  # or whatever is added would continue the last line
    preamble, sections = _parse_doc(text)

    if today is None:
        today = dt.date.today()
    cutoff = today - dt.timedelta(days=ACTIVE_DAYS)

    changed = False
    known_paths: set[str] = set()
    moves: list[tuple[Section, Entry, str]] = []

    for sec in sections:
        for entry in sec.entries:
            for p in entry.where:
                known_paths.add(_normalize_path(p))
            if sec.name not in MANAGED_SECTIONS or not entry.readable:
                continue
            act_text, act_date = _entry_activity(entry.where)
            if _set_activity_line(entry, act_text, eol):
                changed = True
            if sec.name in ("Active", "Paused") and act_date is not None:
                target_name = "Active" if act_date >= cutoff else "Paused"
                if target_name != sec.name:
                    moves.append((sec, entry, target_name))

    for src_sec, entry, target_name in moves:
        src_sec.entries.remove(entry)
        entry.lines = _strip_trailing_blanks(entry.lines)
        dst_sec = _get_or_create_section(sections, target_name, eol)
        dst_sec.entries.append(entry)
        changed = True

    watch_dirs = _parse_header_list(preamble, "Folders")
    ignore_names = {n.casefold() for n in _parse_header_list(preamble, "Ignore")}
    new_entries = _discover_new_entries(watch_dirs, ignore_names, known_paths, eol)
    if new_entries:
        active_sec = _get_or_create_section(sections, "Active", eol)
        active_sec.entries.extend(new_entries)
        changed = True

    if not changed:
        return 0

    new_bytes = _render_doc(preamble, sections, eol).encode("utf-8")
    if new_bytes == orig_bytes:
        return 0

    try:
        current_bytes = file_path.read_bytes()
    except FileNotFoundError:
        print(f"File disappeared while refreshing: {file_path}", file=sys.stderr)
        return 1
    if current_bytes != orig_bytes:
        print(f"File changed while refreshing, not writing: {file_path}", file=sys.stderr)
        return 1

    _atomic_write(file_path, new_bytes)
    return 0


def allowed(file_path: Path) -> int:
    if not file_path.is_file():
        print(f"File not found: {file_path}", file=sys.stderr)
        return 1

    text = file_path.read_bytes().decode("utf-8")
    _, sections = _parse_doc(text)
    for sec in sections:
        for entry in sec.entries:
            if entry.agents == "yes":
                record = {
                    "name": entry.name,
                    "paths": entry.where,
                    "next": entry.next_items,
                }
                print(json.dumps(record))
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Maintain PROJECTS.md.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--refresh", nargs="?", const=DEFAULT_FILE, metavar="FILE")
    group.add_argument("--allowed", nargs="?", const=DEFAULT_FILE, metavar="FILE")
    args = parser.parse_args(argv)

    if args.refresh is not None:
        return refresh(Path(os.path.expanduser(args.refresh)))
    return allowed(Path(os.path.expanduser(args.allowed)))


if __name__ == "__main__":
    raise SystemExit(main())

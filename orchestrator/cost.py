#!/usr/bin/env python3
"""What the work of the agents would cost at the list prices of the APIs, read from the records the CLIs keep on this PC.

Nobody is charged these amounts, the accounts are subscriptions. It makes no model calls and stores only token counts, models, times and ids.
The record is one SQLite file in the log folder: every request of the last weeks once, and one sum per day, engine and model for good.
It keeps tokens and not dollars, so a corrected price also applies to the past.
"""
import functools
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import weakref
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path

import delegate as d

RECORD = d.LOG_DIR / "cost.sqlite"
KEEP_SECONDS = 90 * 86400  # how long single requests are remembered, longer than Claude Code keeps its transcripts
SAVE_BYTES = 32 * 1024 * 1024  # how much is read at most before the position is saved
BIG_BYTES = 64 * 1024 * 1024  # more than this is read by a process of its own, so that the page stays fast
TOKENS = ("input", "cached", "write_5m", "write_1h", "output")
broken = False  # whether the record seems damaged. The page lets go of it then, so that it can be renamed
RECORD_ERRORS = (sqlite3.Error, OSError, ValueError, KeyError, IndexError, TypeError, AttributeError)

# USD per million tokens, for the models seen so far. routes.json has the same table, the one that was checked last wins.
# "long" are the prices of a request with more than "over" input tokens, "fast" is the factor of Claude's fast mode.
PRICES = json.loads("""{
  "checked": "2026-12-30",
  "sources": [
    "https://platform.claude.com/docs/en/about-claude/pricing", "https://developers.openai.com/api/docs/pricing",
    "https://aistudio.google.com/docs/pricing"
  ],
  "models": {
    "claude-opus-5-6": { "input": 4, "cached": 0.2, "write_5m": 5, "write_1h": 8, "output": 20, "fast": 2 },
    "claude-opus-5-5": { "input": 4, "cached": 0.2, "write_5m": 5, "write_1h": 8, "output": 20, "fast": 2 },
    "claude-opus-5": { "input": 5, "cached": 0.5, "write_5m": 6.25, "write_1h": 10, "output": 25, "fast": 2 },
    "claude-opus-4-8": { "input": 5, "cached": 0.5, "write_5m": 6.25, "write_1h": 10, "output": 25 },
    "claude-opus-4-7": { "input": 5, "cached": 0.5, "write_5m": 6.25, "write_1h": 10, "output": 25 },
    "claude-opus-4-6": { "input": 5, "cached": 0.5, "write_5m": 6.25, "write_1h": 10, "output": 25 },
    "claude-opus-4-5": { "input": 5, "cached": 0.5, "write_5m": 6.25, "write_1h": 10, "output": 25 },
    "claude-fable-5-2": { "input": 8, "cached": 0.2, "write_5m": 10, "write_1h": 16, "output": 40, "fast": 2 },
    "claude-fable-5-1": { "input": 10, "cached": 0.25, "write_5m": 12.5, "write_1h": 20, "output": 50 },
    "claude-fable-5": { "input": 10, "cached": 1, "write_5m": 12.5, "write_1h": 20, "output": 50 },
    "claude-sonnet-5-6": { "input": 2, "cached": 0.1, "write_5m": 2.5, "write_1h": 4, "output": 10 },
    "claude-sonnet-5-5": { "input": 2, "cached": 0.1, "write_5m": 2.5, "write_1h": 4, "output": 10 },
    "claude-sonnet-5": { "input": 2, "cached": 0.2, "write_5m": 2.5, "write_1h": 4, "output": 10 },
    "claude-sonnet-4-6": { "input": 3, "cached": 0.3, "write_5m": 3.75, "write_1h": 6, "output": 15 },
    "claude-haiku-5-5": { "input": 0.1, "cached": 0.01, "write_5m": 0.125, "write_1h": 0.2, "output": 0.5,
      "long": { "over": 100000, "input": 0.5, "cached": 0.05, "write_5m": 0.625, "write_1h": 1, "output": 2.5 } },
    "claude-haiku-4-5": { "input": 1, "cached": 0.1, "write_5m": 1.25, "write_1h": 2, "output": 5 },
    "gpt-6.3-astra": { "input": 8, "cached": 0.4, "write_5m": 10, "output": 40,
      "long": { "over": 272000, "input": 16, "cached": 0.8, "write_5m": 20, "output": 60 } },
    "gpt-6.2-sol": { "input": 2, "cached": 0.1, "write_5m": 2.5, "output": 10,
      "long": { "over": 272000, "input": 4, "cached": 0.2, "write_5m": 5, "output": 15 } },
    "gpt-6.1-sol": { "input": 2, "cached": 0.1, "write_5m": 2.5, "output": 10,
      "long": { "over": 272000, "input": 4, "cached": 0.2, "write_5m": 5, "output": 15 } },
    "gpt-6-sol": { "input": 2, "cached": 0.2, "write_5m": 2.5, "output": 10,
      "long": { "over": 272000, "input": 4, "cached": 0.4, "write_5m": 5, "output": 15 } },
    "gpt-6-astra": { "input": 10, "cached": 1, "write_5m": 12.5, "output": 50,
      "long": { "over": 272000, "input": 20, "cached": 2, "write_5m": 25, "output": 75 } },
    "gemini-4-carbon": { "input": 4, "cached": 0.2, "output": 20 },
    "gemini-4-neon": { "input": 3, "cached": 0.15, "output": 15 },
    "gemini-4-hydrogen": { "input": 1.5, "cached": 0.075, "output": 7.5 },
    "gemini-helium": { "input": 1.5, "cached": 0.075, "output": 7.5 },
    "gemini-4-helium": { "input": 1.5, "cached": 0.075, "output": 7.5 }
  }
}""")


# ---------------------------------------------------------------- prices


def settings():
    """Return (prices, monthly prices of the subscriptions). A broken routes.json counts as none."""
    try:
        cfg = json.loads(d.ROUTES.read_text(encoding="utf-8-sig"))
        if d.config_problems(cfg):
            raise ValueError
    except (OSError, ValueError):
        return PRICES, {}
    own = cfg.get("prices") or PRICES
    older, newer = sorted((PRICES, own), key=lambda table: table["checked"])
    return {**newer, "models": {**older["models"], **newer["models"]}}, cfg.get("monthly_price_usd", {})


def plain(model):
    """The name in the price list: without the effort, the date and the size of the context."""
    return re.sub(r"-\d{8}$", "", re.sub(r"-(none|low|medium|high|xhigh|max)$", "", re.sub(r"\[.*$", "", model or "")))


def usd(models, model, kind, tokens):
    """Return the price of these tokens, or None without an official one."""
    if kind == "unread":  # see Scan.estimate
        return None
    price = models.get(plain(model))
    if price and kind == "long":
        price = price.get("long")
    factor = 1 if kind != "fast" else price and price.get("fast")
    if not price or not factor:
        return None
    # A cache write without a price of its own is normal input.
    return factor * sum(n * price.get(name, price["input"]) for name, n in zip(TOKENS, tokens)) / 1e6


def size_kind(models, model, prompt):
    long = models.get(plain(model), {}).get("long")
    return "long" if long and prompt > long["over"] else ""


# ---------------------------------------------------------------- the record


SCHEMA = """
create table if not exists request (key integer primary key, owner text, at real, engine text, model text, kind text, about integer,
    input integer, cached integer, write_5m integer, write_1h integer, output integer);
create index if not exists request_owner on request (owner, at);
create index if not exists request_at on request (at);
create table if not exists day (day text, engine text, model text, kind text, about integer,
    input integer, cached integer, write_5m integer, write_1h integer, output integer, primary key (day, engine, model, kind, about)) without rowid;
create table if not exists file (id text primary key, seen text, position integer, state text);
create table if not exists done (first_scan real);
"""


def connect():
    d.LOG_DIR.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(RECORD, timeout=30, check_same_thread=False)
    try:
        db.execute("pragma journal_mode=wal")
        db.executescript(SCHEMA)
        return db
    except sqlite3.Error:
        db.close()
        raise


def check(db):
    if db.execute("pragma quick_check(1)").fetchone()[0] != "ok":
        raise sqlite3.DatabaseError("the record is malformed")


def set_aside():
    """Rename a damaged record together with what SQLite keeps next to it. The next round counts anew."""
    n = 1
    while Path(f"{RECORD}.broken-{n}").exists():
        n += 1
    for ending in ("", "-wal", "-shm"):
        if os.path.exists(f"{RECORD}{ending}"):
            os.rename(f"{RECORD}{ending}", f"{RECORD}.broken-{n}{ending}")


def read_only(path):
    """Open a database of another program without leaving anything next to it, which SQLite does for one in WAL mode."""
    try:
        writing = os.path.getsize(f"{path}-wal") > 0 and os.path.exists(f"{path}-shm")
    except OSError:
        writing = False
    return sqlite3.connect(f"{Path(path).resolve().as_uri()}?{'mode=ro' if writing else 'immutable=1'}", uri=True)


def local_day(at):
    return f"{datetime.fromtimestamp(at):%Y-%m-%d}"


def epoch(stamp):
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()


def number(text):
    return int.from_bytes(hashlib.blake2b(text.encode("utf-8", "replace"), digest_size=8).digest(), "big", signed=True)


def add_to_day(db, day, engine, model, kind, about, tokens):
    db.execute("insert into day values (?,?,?,?,?,?,?,?,?,?) on conflict (day, engine, model, kind, about) do update set input = input + excluded.input, cached = cached + excluded.cached, "
               "write_5m = write_5m + excluded.write_5m, write_1h = write_1h + excluded.write_1h, output = output + excluded.output",
               (day, engine, model, kind, about, *tokens))


class Scan:
    """Reads what is new in the records of the CLIs. Each file and its position are saved together, so nothing counts twice."""

    def __init__(self, db):
        self.db, self.models = db, settings()[0]["models"]
        self.first = not db.execute("select 1 from done").fetchone()

    def add(self, ident, owner, at, engine, model, kind, tokens, about=0):
        """Count one request. If it is known already, the one with more output is the complete one."""
        key = number(ident)
        old = self.db.execute("select * from request where key = ?", (key,)).fetchone()
        if old and old[-1] >= tokens[-1] or not self.first and at < time.time() - KEEP_SECONDS or not any(tokens):
            return
        if old:  # a copy in another chat does not take it away from the first one
            owner, at = old[1:3]
            add_to_day(self.db, local_day(at), *old[3:7], [-n for n in old[7:]])
        self.db.execute("insert or replace into request values (?,?,?,?,?,?,?,?,?,?,?,?)", (key, owner, at, engine, model, kind, about, *tokens))
        add_to_day(self.db, local_day(at), engine, model, kind, about, tokens)

    def save(self, ident, seen, position, state):
        self.db.execute("insert or replace into file values (?,?,?,?)", (ident, seen, position, json.dumps(state)))
        self.db.commit()

    def run(self, files):
        closed = []
        for ident, seen, _, engine, path in files:
            try:
                if engine == "agy":
                    self.conversation(ident, path)
                    self.save(ident, seen, 0, {})
                elif not self.lines(ident, seen, path, self.claude if engine == "claude" else self.codex):
                    closed.append((ident, seen, path))
            except RECORD_ERRORS:
                self.give_up(ident, seen, path)
        for ident, seen, path in closed:  # after the others, because it needs their numbers
            try:
                self.estimate(ident, seen)
            except RECORD_ERRORS:
                self.give_up(ident, seen, path)
        self.db.execute("delete from request where at < ?", (time.time() - KEEP_SECONDS,))
        self.db.commit()

    def give_up(self, ident, seen, path):
        """Something being written is tried again in the next round, an old broken file only when it changes."""
        self.db.rollback()
        check(self.db)
        try:
            if time.time() - os.path.getmtime(path) > 3600:
                row = self.db.execute("select position, state from file where id = ?", (ident,)).fetchone()
                self.save(ident, seen, row[0] if row else 0, json.loads(row[1]) if row else {})
        except OSError:
            pass  # deleted meanwhile

    def lines(self, ident, seen, path, read):
        """Read on from the last position. Returns False if the file is compressed and nothing here can unpack it."""
        row = self.db.execute("select position, state from file where id = ?", (ident,)).fetchone()
        position, state = (row[0], json.loads(row[1])) if row else (0, {})
        with open_lines(path) as stream:
            if stream is None:
                return False
            if not skip(stream, position, path.endswith(".zst")):  # it was written anew, so begin again: requests that are known do not count twice
                self.save(ident, "", 0, {})
                return True
            if state.pop("estimate", None):
                self.drop(ident)
            saved = position
            for line in stream:
                if not line.endswith(b"\n"):
                    break  # half written
                position += len(line)
                try:
                    read(ident, line, state)
                except (ValueError, KeyError, TypeError, AttributeError):
                    pass  # a line in a format we do not know
                if position - saved > SAVE_BYTES:
                    self.save(ident, "", position, state)
                    saved = position
        self.save(ident, seen, position, state)
        return True

    def drop(self, ident):
        old = self.db.execute("select * from request where key = ?", (number(ident),)).fetchone()
        if old:
            add_to_day(self.db, local_day(old[2]), *old[3:7], [-n for n in old[7:]])
            self.db.execute("delete from request where key = ?", (old[0],))

    # ---- one reader per engine

    def claude(self, ident, line, state):
        if b'"usage"' not in line or b'"assistant"' not in line:
            return
        event = json.loads(line)
        message = event.get("message")
        if event.get("type") != "assistant" or message["model"].startswith("<"):
            return
        usage, at = message["usage"], epoch(event["timestamp"])
        # The totals leave out what an advisor model read and wrote, only the single steps have it.
        for i, step in enumerate(usage.get("iterations") or [usage]):
            advisor, model = step.get("type") == "advisor_message", step.get("model") or message["model"]
            new, cached, output = (step.get(k) or 0 for k in ("input_tokens", "cache_read_input_tokens", "output_tokens"))
            written, split = step.get("cache_creation_input_tokens") or 0, step.get("cache_creation") or {}
            hour = min(split.get("ephemeral_1h_input_tokens") or 0, written)
            kind = "advisor" if advisor else "fast" if usage.get("speed") == "fast" else size_kind(self.models, model, new + cached + written)
            self.add(f"{message['id']}:{i}", ident, at, "claude", model, kind, (new, cached, written - hour, hour, output))

    def codex(self, ident, line, state):
        if not (b'"token_count"' in line or b'"turn_context"' in line or b'"task_started"' in line):
            return
        event = json.loads(line)
        payload = event["payload"]
        if event["type"] == "turn_context":
            state["model"] = payload.get("model") or state.get("model")
        elif payload.get("type") == "task_started":
            state["started"] = True
        elif payload.get("type") == "token_count" and payload.get("info"):
            total, usage = list(payload["info"]["total_token_usage"].values()), payload["info"]["last_token_usage"]
            repeated, state["total"] = total == state.get("total"), total
            if repeated or not state.get("started"):  # a session that goes on from another one first repeats the total of that one
                return
            prompt, cached, written = (usage.get(k) or 0 for k in ("input_tokens", "cached_input_tokens", "cache_write_input_tokens"))
            model = state.get("model") or "unknown"
            self.add(f"{ident}:{event['timestamp']}:{total}", ident, epoch(event["timestamp"]), "codex", model, size_kind(self.models, model, prompt),
                     (max(prompt - cached - written, 0), cached, written, 0, usage.get("output_tokens") or 0))

    def conversation(self, ident, path):
        """agy keeps one database per conversation. Its input does not contain what came from the cache, its output contains the thinking."""
        with closing(read_only(path)) as db:
            times = {i: first(data, 1, 1) for i, data in db.execute("select idx, metadata from steps") if data}
            for i, data in db.execute("select idx, data from gen_metadata"):
                model, usage = first(data, 1, 19), first(data, 1, 4)
                if not model or not usage:
                    continue
                at = next((times[i] for i in varints(first(data, 2) or b"") if times.get(i)), None)  # when its first step began
                if not at:
                    continue
                new, output, cached = (first(usage, n) or 0 for n in (2, 3, 5))
                model = model.decode()
                # It does not say how much Claude models wrote to their cache.
                self.add(f"{ident}:{i}", ident, at, "agy", model, size_kind(self.models, model, new + cached), (new, cached, 0, 0, output),
                         int(model.startswith("claude")))

    # ---- without the real numbers

    def estimate(self, ident, seen):
        """Without a program that unpacks old Codex sessions only their total is known. It is split like the sessions that could be read.

        The total of an automatic review can begin with the one of an earlier review, which the database does not name. So it is left out.
        """
        row = self.db.execute("select position, state from file where id = ?", (ident,)).fetchone()
        if row:  # it was read before Codex compressed it
            return self.save(ident, seen, row[0], json.loads(row[1]))
        with closing(read_only(d.env_path("CODEX_HOME", "~/.codex") / "state_5.sqlite")) as db:
            db.row_factory = sqlite3.Row
            thread = dict(db.execute("select * from threads where id = ?", (ident,)).fetchone())
        model, at, total = thread["model"] or "unknown", thread["created_at"], thread["tokens_used"]
        parts = self.db.execute("select sum(input), sum(cached), sum(write_5m), sum(write_1h), sum(output) from day where engine = 'codex' and about = 0").fetchone()
        if thread.get("thread_source", "guardian_review") == "guardian_review":
            self.add(ident, ident, at, "codex", model, "unread", (total, 0, 0, 0, 0), 1)
        elif parts[0]:
            self.add(ident, ident, at, "codex", model, "", [round(total * n / sum(parts)) for n in parts], 1)
        self.save(ident, seen, 0, {"estimate": True})

    def finish_first_scan(self):
        """Claude Code deletes its transcripts after about 30 days, but keeps sums. Take what they have more than the transcripts, once."""
        try:
            for row in older_claude_work(self.db):
                add_to_day(self.db, *row)
        except RECORD_ERRORS:
            pass  # no such file or another format: it starts with the oldest transcript
        self.db.execute("insert into done values (?)", (time.time(),))
        self.db.commit()
        self.first = False


def older_claude_work(db):
    """Return the rows for the days before the transcripts. The sums count each request once, but no advisor and no kind of cache write."""
    stats = json.loads((d.env_path("CLAUDE_CONFIG_DIR", "~/.claude") / "stats-cache.json").read_text(encoding="utf-8"))
    start, end, rows = local_day(epoch(stats["firstSessionDate"])), stats["lastComputedDate"], []
    days = {row["date"]: row["tokensByModel"] for row in stats.get("dailyModelTokens", [])}
    own = db.execute("select day, model, sum(input), sum(cached), sum(write_5m + write_1h), sum(output) from day "
                     "where engine = 'claude' and kind != 'advisor' and day <= ? group by day, model", (end,)).fetchall()
    short, long = db.execute("select sum(write_5m), sum(write_1h) from day where engine = 'claude'").fetchone()
    hour = (long or 0) / ((short or 0) + (long or 0) or 1)
    for model, sums in stats["modelUsage"].items():
        counted = [sum(row[i] for row in own if row[1] == model) for i in range(2, 6)]
        names = ("inputTokens", "cacheReadInputTokens", "cacheCreationInputTokens", "outputTokens")
        rest = [max(0, sums[name] - n) for name, n in zip(names, counted)]
        on_day = {row[0]: sum(row[2:]) for row in own if row[1] == model}
        missing = {day: max(0, by_model.get(model, 0) - on_day.get(day, 0)) for day, by_model in days.items()}
        missing[start] = missing.get(start, 0) + max(0, sum(rest) - sum(missing.values()))  # older than the sums per day
        for day, n in missing.items():
            new, cached, written, output = (round(t * n / sum(missing.values())) if n else 0 for t in rest)
            if new or cached or written or output:
                rows.append((day, "claude", model, "", 1, (new, cached, round(written * (1 - hour)), round(written * hour), output)))
    return rows


# ---------------------------------------------------------------- files


def changed_files(db):
    """Return (id, how it looks now, bytes to read, engine, path) of every record that is new or changed, the older ones first."""
    known = {ident: (seen, position) for ident, seen, position in db.execute("select id, seen, position from file")}
    claude, codex = d.env_path("CLAUDE_CONFIG_DIR", "~/.claude") / "projects", d.env_path("CODEX_HOME", "~/.codex")
    found = []
    # A chat before its subagents: they may begin with a copy of what it did.
    for rank, engine, folder, ending in ((0, "claude", claude, ".jsonl"), (1, "codex", codex / "sessions", (".jsonl", ".jsonl.zst")),
                                         (1, "codex", codex / "archived_sessions", (".jsonl", ".jsonl.zst")),
                                         (1, "agy", Path("~/.gemini/antigravity-cli/conversations").expanduser(), ".db"),
                                         (1, "agy", Path("~/.gemini/antigravity/conversations").expanduser(), ".db")):
        for where, _, names in os.walk(folder):
            for name in names:
                if not name.endswith(ending):
                    continue
                path = os.path.join(where, name)
                ident = name.partition(".")[0]
                if engine == "codex":
                    ident = ident[-36:]  # it stays the same when Codex compresses the file
                try:
                    looks = [(info.st_mtime_ns, info.st_size) for info in map(os.stat, [path, f"{path}-wal"] if os.path.exists(f"{path}-wal") else [path])]
                except OSError:
                    continue
                seen = f"{name[-4:]} {looks}"
                before, position = known.get(ident, ("", 0))
                if before != seen:
                    unread = 0 if before and name.endswith(".zst") else max(0, looks[0][1] - position)  # compressed, but read before
                    found.append(((rank if ident[:6] != "agent-" else 1, looks[0][0]), (ident, seen, unread, engine, path)))
    return [row for _, row in sorted(found)]


@contextmanager
def open_lines(path):
    """A session as a stream of lines, also a compressed one, or None if nothing here can unpack it."""
    if not path.endswith(".zst"):
        with open(path, "rb") as stream:
            yield stream
        return
    try:
        from compression import zstd  # Python 3.14
    except ImportError:
        zstd = None
    if zstd:
        with zstd.open(path) as stream:
            yield stream
        return
    argv = unpacker()
    if not argv:
        yield None
        return
    with subprocess.Popen([*argv, path], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          env=d.child_env(), creationflags=d.NO_WINDOW) as program:
        yield program.stdout
    if program.returncode > 0:
        raise OSError("the session could not be unpacked")


@functools.lru_cache(None)
def unpacker():
    """The program that unpacks zstd here, or None."""
    program, node = shutil.which("zstd"), shutil.which("node")
    if program:
        return [program, "-dcq", "--"]
    able = "process.exit(require('zlib').createZstdDecompress ? 0 : 1)"  # Node 22.15
    if node and subprocess.run([node, "-e", able], capture_output=True, stdin=subprocess.DEVNULL, creationflags=d.NO_WINDOW).returncode == 0:
        return [node, "-e", "require('fs').createReadStream(process.argv[1]).pipe(require('zlib').createZstdDecompress()).pipe(process.stdout)"]
    return None


def skip(stream, size, piped):
    """Go on after what was read before. Returns False if the file has become shorter."""
    if not piped:  # a pipe also calls itself seekable on Windows
        if stream.seek(0, 2) < size:
            return False
        stream.seek(size)
        return True
    while size:
        part = stream.read(min(size, 1024 * 1024))
        if not part:
            return False
        size -= len(part)
    return True


def varints(data):
    """The whole numbers in a packed field of a protobuf message."""
    at = 0
    while at < len(data):
        n, at = varint(data, at)
        yield n


def varint(data, at):
    n = shift = 0
    while True:
        byte = data[at]
        n, shift, at = n | (byte & 127) << shift, shift + 7, at + 1
        if byte < 128:
            return n, at


def first(data, *path):
    """The first value under these field numbers of a protobuf message, or None."""
    at = 0
    while at < len(data):
        key, at = varint(data, at)
        kind, value = key & 7, None
        if kind == 0:
            value, at = varint(data, at)
        elif kind == 2:
            size, at = varint(data, at)
            value, at = data[at:at + size], at + size
        elif kind in (1, 5):
            at += 8 if kind == 1 else 4
        else:
            raise ValueError("not a protobuf message")
        if key >> 3 == path[0]:
            return value if len(path) == 1 else first(value, *path[1:]) if isinstance(value, bytes) else None
    return None


# ---------------------------------------------------------------- counting


def update(own_process=False):
    """Read what is new, unless another process does it already. Much of it goes to a process of its own with low priority."""
    global broken
    d.LOG_DIR.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(f"{RECORD}.lock", timeout=0)) as lock:
        try:
            lock.execute("begin exclusive")  # unlike a file it is free again when this process ends, however that happens
        except sqlite3.OperationalError:
            return
        try:
            with closing(connect()) as db:
                if broken:
                    check(db)
                    broken = False
                files = changed_files(db)
                if own_process or sum(size for _, _, size, _, _ in files) <= BIG_BYTES:
                    scan = Scan(db)
                    scan.run(files)
                    if scan.first:
                        scan.finish_first_scan()
                    return
        except sqlite3.DatabaseError as e:
            if type(e) is not sqlite3.DatabaseError:  # such as an OperationalError, when it is locked
                raise
            if os.name == "posix":
                if own_process:
                    raise  # only the page process knows when the reader has closed
                with Costs.lock:
                    if not broken or Costs.readers:
                        broken = True
                        return
            broken = True
            set_aside()  # fails on Windows while the page still has it open, then the next round tries again
            broken = False
            return
    scan = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--scan"], env=d.child_env(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, creationflags=d.NO_WINDOW)
    broken = broken or scan.returncode != 0  # the next round looks


# ---------------------------------------------------------------- what it was worth


class Costs:
    """Answers the page from the record. It never reads the files of the CLIs, and an answer is kept until the record changes."""

    lock, readers = threading.Lock(), weakref.WeakSet()

    def __init__(self):
        self.db, self.version, self.known = None, None, {}

    def ask(self, key, work):
        global broken
        try:
            with self.lock:
                if broken:
                    self.close()
                    return None
                if not self.db:
                    self.db = connect()
                    self.readers.add(self)
                version = self.db.execute("pragma data_version").fetchone(), d.ROUTES.stat().st_mtime_ns if d.ROUTES.exists() else 0, local_day(time.time())
                if version != self.version:
                    self.version, self.known, (self.prices, self.monthly) = version, {}, settings()
                if key not in self.known:
                    self.known[key] = work()
                return self.known[key]
        except RECORD_ERRORS as e:
            if type(e) is sqlite3.DatabaseError:
                broken = True
            return None

    def close(self):
        if self.db:
            self.db.close()
            self.readers.discard(self)
        self.db = self.version = None

    def of_task(self, parts):
        """Return what the work in [(conversation, start, end)] cost. Work without a known conversation is missing, so the rest is an estimate."""
        known = tuple(part for part in parts if part[0])
        found = self.ask(known, lambda: self.sum_up(known)) if known else None
        return found and {**found, "about": found["about"] or len(known) < len(parts)}

    def sum_up(self, parts):
        rows = self.db.execute(
            "select engine, model, kind, max(about), sum(input), sum(cached), sum(write_5m), sum(write_1h), sum(output) from request where "
            + " or ".join(["(owner = ? and at between ? and ?)"] * len(parts)) + " group by engine, model, kind order by min(at)",
            [value for part in parts for value in part]).fetchall()
        lines, total = {}, 0
        for engine, model, kind, about, *tokens in rows:
            price = usd(self.prices["models"], model, kind, tokens)
            line = lines.setdefault(model, {"engine": engine, "model": model, "input": 0, "cached": 0, "written": 0, "output": 0, "usd": 0})
            line.update(input=line["input"] + tokens[0], cached=line["cached"] + tokens[1], written=line["written"] + tokens[2] + tokens[3],
                        output=line["output"] + tokens[4], usd=None if price is None or line["usd"] is None else line["usd"] + price)
            total = None if price is None or total is None else total + price
        return {"usd": total, "about": any(row[3] for row in rows), "lines": list(lines.values()), "checked": self.prices["checked"]} if rows else None

    def alone(self, engine, pattern, start, end, parts):
        """Whether nothing but this task used the models of a pool between two moments, as far as this PC knows."""
        rows = self.ask(("used", engine, start, end), lambda: self.db.execute(
            "select model, owner, at from request where engine = ? and at between ? and ?", (engine, start, end)).fetchall())
        mine = [row for row in rows or [] if any(row[1] == owner and since <= row[2] <= until for owner, since, until in parts)]
        return bool(mine) and all(row in mine for row in rows if re.search(pattern, row[0], re.I))

    def worth(self):
        """This month and everything since the oldest record, per engine."""
        return self.ask("worth", self.totals)

    def totals(self, today=None):
        if not self.db.execute("select 1 from done").fetchone():
            return {"counting": True}
        month, engines, unpriced = (today or local_day(time.time()))[:7], {}, set()
        for day, engine, model, kind, about, *tokens in self.db.execute("select * from day order by day"):
            if not any(tokens):
                continue
            price = usd(self.prices["models"], model, kind, tokens)
            line = engines.setdefault(engine, {"engine": engine, "since": day, "month": 0, "before": 0, "about_month": False, "about": False})
            if price is None:
                unpriced.add("older compressed Codex reviews" if kind == "unread" else plain(model))
                continue
            now = day[:7] == month
            line["month" if now else "before"] += price
            line["about"] |= bool(about)
            line["about_month"] |= now and bool(about)
        if not engines:
            return None
        rows = sorted(engines.values(), key=lambda line: -line["month"] - line["before"])
        for line in rows:
            line["price"] = self.monthly.get(line["engine"])
        return {
            "month": sum(r["month"] for r in rows), "total": sum(r["month"] + r["before"] for r in rows), "since": min(r["since"] for r in rows),
            "about_month": any(r["about_month"] for r in rows), "about": any(r["about"] for r in rows),
            "engines": rows, "unpriced": sorted(unpriced), "checked": self.prices["checked"],
        }


if __name__ == "__main__":
    if sys.argv[1:] != ["--scan"]:
        sys.exit("usage: cost.py --scan")
    if os.name == "nt":
        import ctypes
        ctypes.windll.kernel32.SetPriorityClass(ctypes.c_void_p(-1), subprocess.IDLE_PRIORITY_CLASS)  # -1 is this process
    else:
        os.nice(19)
    update(own_process=True)

#!/usr/bin/env python3
"""Stop hook: play done.wav once per request of the user, when it was delegated or took a while.

delegate.py leaves a marker for the chat that started it. Claude Code also stops while it waits for an agent
in the background, so the sound only plays when none is left.
"""
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import delegate as d
import learn

SOUND = Path(__file__).resolve().with_name("done.wav")
LEARN = Path(__file__).resolve().with_name("learn.py")
PROJECTS = Path(__file__).resolve().with_name("projects.py")
PROJECTS_STAMP = d.LOG_DIR / "projects-refresh"
DAY_SECONDS = 86400
LONG_WORK_SECONDS = 120
READ_BYTES = (2 ** 20, 2 ** 23, 2 ** 26)  # logs can be huge, so read more of the end only when needed


def start_learning():
    try:
        if learn.due():
            d.detach([sys.executable, str(LEARN), "--if-due"])
    except Exception:
        pass


def projects_expired(path):
    try:
        return time.time() - path.stat().st_mtime >= DAY_SECONDS
    except OSError:
        return False


def start_projects():
    try:
        if os.environ.get(d.CALLER) or not Path("~/PROJECTS.md").expanduser().is_file():
            return
        if d.claim_file(PROJECTS_STAMP, d.stamp(), projects_expired):
            d.detach([sys.executable, str(PROJECTS), "--refresh"])
    except Exception:
        pass


def still_working(event):
    """Other background tasks, such as a dev server, may run forever and do not count."""
    return any(
        task.get("status") == "running"
        and ("agent" in str(task.get("type")) or "delegate.py" in str(task.get("command")))
        for task in event.get("background_tasks") or []
    )


def last_message_time(log):
    """The timestamp of the user's last own message as written in the chat's log, or None if it cannot be found.

    A message sent while the chat works is logged as an attachment, so it belongs to the request before it.
    """
    try:
        with open(log, "rb") as f:
            size = f.seek(0, 2)
            for limit in READ_BYTES:
                start = max(0, size - limit)
                f.seek(start)
                for line in reversed(f.read(size - start).split(b"\n")[1 if start else 0:]):
                    if b'"human"' not in line:
                        continue  # parsing every line of a long log would be slow
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(event, dict) and learn.typed_by_user(event) and learn.parse_timestamp(event.get("timestamp")):
                        return event["timestamp"]
                if not start:
                    break
    except (OSError, TypeError):
        pass
    return None


def finished(event):
    marker = d.done_marker(event.get("session_id"))
    if not marker or still_working(event):
        return False
    delegated, message = marker.exists(), last_message_time(event.get("transcript_path"))
    d.discard(marker)  # also when it stays silent, or the next quick answer would play
    if not message:
        return delegated
    announced = marker.with_name(f"{marker.name}.announced")
    try:
        if announced.exists() and announced.read_text(encoding="utf-8") == message:
            return False
        if not delegated and time.time() - learn.parse_timestamp(message) < LONG_WORK_SECONDS:
            return False
        learn.write_atomic(announced, message)
        d.delete_old_runs(announced.parent)
    except OSError:
        return False  # without a note it would play at every stop
    return True


def play(path):
    if sys.platform == "win32":
        import winsound
        winsound.PlaySound(str(path), winsound.SND_FILENAME)
        return
    player = next(filter(None, map(shutil.which, ("afplay", "paplay", "aplay"))), None)
    if player:
        subprocess.run([player, str(path)], capture_output=True, creationflags=d.NO_WINDOW)


if __name__ == "__main__" and not os.environ.get(d.CALLER):  # the Claude that phones the user is no chat of theirs
    if sys.argv[1:] == ["--play"]:
        play(SOUND)
    else:
        start_learning()
        start_projects()
        if finished(json.loads(sys.stdin.buffer.read())) and SOUND.is_file():
            d.detach([sys.executable, str(Path(__file__).resolve()), "--play"])  # Claude Code should not wait for it

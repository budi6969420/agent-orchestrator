#!/usr/bin/env python3
"""Copy the orchestrator and its skills into ~/.claude. Run it again to update.

Your own routes.json is never overwritten, and settings.json is never touched.
Any other file that this installer did not write itself is kept as NAME.bak before it is replaced.
"""
import hashlib
import itertools
import json
import os
import shutil
import sys
from pathlib import Path

SOURCE = Path(__file__).resolve().parent
TARGET = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
FILES = (
    "orchestrator/delegate.py",
    "orchestrator/bench.py",
    "orchestrator/cost.py",
    "orchestrator/learn.py",
    "orchestrator/projects.py",
    "orchestrator/memory.py",
    "orchestrator/phone.py",
    "orchestrator/selftest.py",
    "orchestrator/dashboard.py",
    "orchestrator/share.py",
    "orchestrator/dashboard.html",
    "orchestrator/dashboard.woff2",
    "orchestrator/dashboard-font-OFL.txt",
    "orchestrator/dispo.webmanifest",
    "orchestrator/dispo.svg",
    "orchestrator/dispo-32.png",
    "orchestrator/dispo-180.png",
    "orchestrator/dispo-192.png",
    "orchestrator/dispo-512.png",
    "orchestrator/done.py",
    "orchestrator/routes.json",
    "orchestrator/always-on.md",
    "skills/orchestrator/SKILL.md",
    "skills/quota/SKILL.md",
    "skills/dispo/SKILL.md",
    "skills/crew/SKILL.md",
    "skills/computer/SKILL.md",
    "skills/beautiful-ui-design/SKILL.md",
    "skills/beautiful-ui-design/THIRD_PARTY_NOTICES.md",
    "skills/beautiful-ui-design/references/ai-tells.md",
    "skills/beautiful-ui-design/references/design-systems.md",
    "skills/beautiful-ui-design/references/pre-flight-checklist.md",
)

if sys.version_info < (3, 9):
    sys.exit("Python 3.9 or newer is required")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def back_up(target, data):
    for number in itertools.count(1):
        backup = target.with_name(f"{target.name}.bak{number if number > 1 else ''}")
        try:
            with open(backup, "xb") as f:
                f.write(data)
            return backup
        except FileExistsError:
            continue


RECORD = TARGET / "orchestrator" / "installed.json"  # the hash of each file as it was installed, to recognise older versions
try:
    written = json.loads(RECORD.read_text(encoding="utf-8"))
except (OSError, ValueError):
    written = {}
if not isinstance(written, dict):
    written = {}

for name in FILES:
    source, target = SOURCE / name, TARGET / name
    old = target.read_bytes() if target.exists() else None
    if old == source.read_bytes():
        print("unchanged", target)
    elif old is not None and target.name == "routes.json":
        print("kept your", target, "- compare it with", source)
        continue
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        if old is not None and written.get(name) != digest(old):
            print("backed up", back_up(target, old))
        shutil.copyfile(source, target)
        print("installed", target)
    written[name] = digest(source.read_bytes())
RECORD.write_text(json.dumps(written, indent=2) + "\n", encoding="utf-8")

print("\nNext: python3 ~/.claude/orchestrator/delegate.py --dry-run")

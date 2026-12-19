#!/usr/bin/env python3
"""Copy the orchestrator and its skills into ~/.claude. Run it again to update.

Your own routes.json is never overwritten, and settings.json is never touched.
"""
import os
import shutil
import sys
from pathlib import Path

SOURCE = Path(__file__).resolve().parent
TARGET = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
FILES = (
    "orchestrator/delegate.py",
    "orchestrator/selftest.py",
    "orchestrator/routes.json",
    "orchestrator/always-on.md",
    "skills/orchestrator/SKILL.md",
    "skills/quota/SKILL.md",
)

if sys.version_info < (3, 9):
    sys.exit("Python 3.9 or newer is required")

for name in FILES:
    source, target = SOURCE / name, TARGET / name
    if target.exists() and target.read_bytes() == source.read_bytes():
        print("unchanged", target)
    elif target.exists() and target.name == "routes.json":
        print("kept your", target, "- compare it with", source)
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        print("installed", target)

print("\nNext: python3 ~/.claude/orchestrator/delegate.py --dry-run")

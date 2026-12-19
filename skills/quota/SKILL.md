---
name: quota
description: Show the remaining subscription usage of every connected account (Claude, Codex, Antigravity).
disable-model-invocation: true
allowed-tools: Bash(python3 ~/.claude/orchestrator/delegate.py --usage)
---

Repeat the output below exactly as it is, in a code block, with nothing before it.
If an account has less than 20% left, add at most one short sentence about that after the block.
Otherwise add nothing.

!`python3 ~/.claude/orchestrator/delegate.py --usage`

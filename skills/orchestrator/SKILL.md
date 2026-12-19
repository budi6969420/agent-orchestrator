---
name: orchestrator
description: Delegates coding subtasks to other logged-in agent CLIs (OpenAI Codex, Google Antigravity) or to a native subagent, based on task type and remaining quota. Use for requests to implement a feature, refactor code, write or fix tests, debug a failure, or review code, and whenever the user mentions codex, agy, delegating, or a second opinion.
---

# Orchestrator

You stay the only agent the user talks to.
Other engines do bounded subtasks, and you check their work.

## When to delegate

- Do trivial edits (a few lines) yourself. The overhead is not worth it.
- Never delegate a task that involves secrets or credentials.
- Never run two engines on the same working tree at once, and do not edit it yourself while one is running.

## Steps

1. Pick one task type for the subtask.

   | Task type | Use for |
   | --- | --- |
   | `architecture_or_multifile` | design decisions, changes across many files |
   | `fast_boilerplate_or_small_edit` | scaffolding, repetitive or small well-defined edits |
   | `windows_or_test_and_debug` | Windows issues, writing or fixing tests, debugging |
   | `code_review_second_opinion` | reviewing a diff or design, read-only |

2. Write a self-contained prompt to a temporary file outside the repository.
   The engine starts cold and sees none of this conversation.
   Include the goal, the relevant file paths, constraints, acceptance criteria and the exact test command.
   On Windows, write `python` instead of `python3` in that command, because `python3` is usually missing in the Codex sandbox.
   For a review, say which diff to read, for example `git diff main...HEAD`.

3. Run the command below with the Bash tool's timeout set to 600000 ms.
   Each engine gets up to 9 minutes, so if the task is long or may fall back, run it in the background and check back.

   ```bash
   python3 ~/.claude/orchestrator/delegate.py --task-type TYPE --prompt-file FILE --cwd PROJECT_DIR
   ```

4. Act on the exit code.

   | Exit | Meaning | What to do |
   | --- | --- | --- |
   | 0 | an engine finished | verify the work, see below |
   | 2 | `delegate_to: claude_subagent` | give the same prompt to your native subagent with the Agent tool |
   | 3 | every engine failed | tell the user briefly which failed and why, then do the task yourself |
   | 4 | config or usage error | fix the problem in `error` and retry |

   On exit 3, read `reason` first.
   If it mentions partial edits, inspect them with the user's work in mind before you change anything.

   Exit 4 on a dirty tree means the user has uncommitted work.
   Ask them to commit it, or pass `--allow-dirty` if they agree.

5. Never trust a claim of success.
   Read `git diff`, run the tests yourself, and fix or redo what is wrong.
   `agy` cannot run shell commands in this setup, so its changes are always untested.

## Reporting

Keep everything in this one thread.
Tag each subtask with the engine that did it: `[codex]`, `[agy]`, `[claude-subagent]`, or `[agy → fallback: codex]`.
Mention cooldowns, stashes and login warnings only when they happen.
If `stash_refs` is not empty, tell the user which stash holds the partial edits.

## Other commands

- `--dry-run` shows which engine each task type would use, without model calls.
- `--status` shows remaining quota, active cooldowns and recent attempts.
- `--clear-cooldown codex` (or `agy`, or `all`) ends a cooldown early.

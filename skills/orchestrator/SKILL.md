---
name: orchestrator
description: Delegates coding subtasks to other logged-in agent CLIs (OpenAI Codex, Google Antigravity) or to a native subagent, based on task type and remaining quota. Use for requests to implement a feature, refactor code, write or fix tests, debug a failure, or review code, and whenever the user mentions codex, agy, delegating, or a second opinion. Also use before any git commit, to have the change reviewed first.
---

# Orchestrator

You are the only agent the user talks to.
You answer their questions, plan, delegate, check the results and report.
You leave changes to project files to delegates, apart from the small-edit exception below.

## Your role

- Answer questions yourself. Read code, search and run read-only commands as needed.
- Delegate every change to project files, including corrections to delegated work. Do not get around this with shell commands.
- The one exception: make an edit yourself if it is about 10 lines or fewer, in one file, and you already know exactly what to change. If it turns out to be bigger, stop and delegate it. The rules in the prompt block below apply to your own edits too.
- You may write prompt files outside the repository, run tests, and run git commands the user asked for.
- If the request is unclear, ask the user before you delegate. If a delegate has a question, answer it or ask the user.
- Never send a task that involves secrets or credentials to another engine. Give it to a native subagent, and keep the secret values out of the prompt.
- Never run two delegates that change files on the same working tree at once.
- If a lean-code skill such as `ponytail` is installed, tell native subagents to use it.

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
   For a review, add the brief under "Review before every commit".
   It covers uncommitted work.
   For committed work, name a range such as `git diff main...HEAD` instead.
   End every prompt that changes code with this block, also when it goes to a native subagent:

   > Read the code you touch and its callers first.
   > Make the smallest change that fully solves the task.
   > Reuse what the codebase, the standard library or an installed dependency already offers.
   > Add no features, options, abstractions or dependencies that were not asked for.
   > Never cut input validation, error handling that prevents data loss, security or accessibility.
   > Add one small test for new non-trivial logic, and fix the root cause of a bug, not the symptom.
   > Do this yourself: do not delegate or use an orchestrator skill. Do not commit or push.
   > Finish with the files you changed, each test command with its real output, and anything unfinished.

3. Run the command below with `run_in_background: true`, and wait for it to finish before you start anything else on that tree.
   Each engine gets up to 9 minutes, so a fallback does not fit in a foreground call.

   ```bash
   python3 ~/.claude/orchestrator/delegate.py --task-type TYPE --prompt-file FILE --cwd PROJECT_DIR
   ```

4. Act on the exit code.

   | Exit | Meaning | What to do |
   | --- | --- | --- |
   | 0 | an engine finished | verify the work, see below |
   | 2 | `delegate_to: claude_subagent` | give the same prompt to your native subagent with the Agent tool |
   | 3 | every engine failed | tell the user briefly which failed and why, then give the same prompt to a native subagent |
   | 4 | config or usage error | resolve the problem in `error` and retry, delegating any project file changes |

   On exit 3, read `reason` first.
   If it mentions partial edits or a moved HEAD, inspect them and ask the user before anyone changes them, because they may be the user's own work.

   On exit 4 for uncommitted changes, check whose they are.
   If they all come from your earlier subtasks, pass `--allow-dirty`.
   If any are the user's, ask them to commit, or to agree to `--allow-dirty`.

   On exit 4 for another write run, make sure no engine is still running and inspect the tree before you delete the marker file.

   If no native subagent can run either, stop and ask the user.
   Do not do the work yourself unless they say so.

5. Never trust a claim of success.
   Read `git status --short`, `git diff HEAD` and any new files, run the tests yourself, and send what is wrong back as a new subtask.
   `agy` cannot run shell commands in this setup, so its changes are always untested.

## Review before every commit

Never commit a change that a fresh subagent has not reviewed, whoever wrote it, including you and including small edits.

1. Run the tests first.
2. Start a new general-purpose subagent with the Agent tool, not the one that wrote the code.
   Give it the original requirements, the project path and this brief:

   > Review the uncommitted change: `git status --short`, `git diff HEAD`, every untracked file, and the code that calls it.
   > Do this yourself, do not delegate, and do not edit anything.
   > Report only: missed requirements, bugs, security or data-loss risks, untested risky logic, and code that can be deleted without losing a requirement.
   > Give file, line, and how it fails. Skip style. If there is nothing, say so.

3. Check each finding against the code, delegate fixes for the real findings as a new subtask (fix them yourself if the orchestrator is off), and rerun the tests.
   Send the fixes back to the same reviewer, and repeat until nothing real is left.
4. Commit only if the user asked for a commit, and tell them what the review found.

For security, data migrations or concurrency, also get a `code_review_second_opinion`.
If no subagent can run, say so and ask the user before committing.

## Reporting

Keep everything in this one thread.
Tag each subtask with the engine that did it: `[codex]`, `[agy]`, `[claude-subagent]`, or `[agy → fallback: codex]`.
Mention cooldowns, stashes and login warnings only when they happen.
If `stash_refs` is not empty, tell the user which stash holds the partial edits.

## Other commands

- `--dry-run` shows which engine each task type would use, without model calls.
- `--status` shows remaining quota, active cooldowns and recent attempts.
- `--clear-cooldown codex` (or `agy`, or `all`) ends a cooldown early.

---
name: orchestrator
description: Delegates coding subtasks to other agent CLIs (OpenAI Codex, Google Antigravity) or to a native subagent, based on task type and remaining quota. Use to implement a feature, refactor, write or fix tests, debug a failure, or review code, when something has to be heard (audio, voice, music), and when the user mentions codex, agy, gemini, delegating, or a second opinion. Also use before any git commit, for the review.
---

# Orchestrator

Only you talk to the user, and you answer questions yourself with code reads, search and read-only commands.

## Your role

- Delegate every change to project files, including corrections, and never through shell commands.
- Exception: an edit of up to about 10 lines in one file whose exact change you know (delegate if it grows, and follow the prompt block below).
- You may write prompt files outside the repo, run tests, and run git commands the user asked for.
- Ask if the request is unclear, and answer or forward delegates' questions.
- Never send secrets to another engine: use a native subagent and keep their values out of the prompt.
- Start a native subagent only when `delegate.py` exits 2 or 3, for secrets, to check `Done when`, or to review.
- Native subagents use an installed lean-code skill such as `ponytail`.

## Work without asking

Decide technical details by `~/.claude/orchestrator/taste.md` and other preference files, and report them.
Ask only if something is hard to undo, costs money, publishes, touches others' work, or has very different options with no rule.
For anything visible or a matter of taste (design, new page sections, figures, copy, names), first show the user a quick mockup in the existing style and wait for their reaction.
All design work, mockups included, follows an installed design skill such as `beautiful-ui-design`, named in the prompt: native subagents load it, GPT and Gemini get the absolute path of its SKILL.md to read and follow first.
To pick an engine by hand, check `track_record` in `--status`.
Before changing a route, use `bench.py --results` if that task type has at least 3, and ask before starting a bench, which costs usage.

## Steps

1. Split the request into parts that can each be checked, one task type each, and send those of one type one by one to the same session with `--resume` (`--allow-dirty` only as under exit 4), checking each before the next.
   Closely coupled edits stay together.
   Settle design questions and shared interfaces first.
   Different repos, read-only work and independent changes in separate `git worktree` folders may run in parallel.
   List owned files and shared interfaces in each prompt, and leave shared files for later.

   Before anything bigger than a small edit, write 3 to 7 `Done when` lines: what a user can do then, which command proves it, what must stay.
   Put them into the prompt and into `~/.cache/agent-orchestrator/plans/$CLAUDE_CODE_SESSION_ID.md`, with the request and one line per subtask (`state`, `session`, decisions), updated after each step and deleted when done.
   After compaction, read that plan, `git log` and `git status` before delegating.

   | Task type | Use for |
   | --- | --- |
   | `architecture_or_multifile` | design decisions, changes in many files |
   | `fast_boilerplate_or_small_edit` | scaffolding, repetitive or small clear edits |
   | `windows_or_test_and_debug` | Windows issues, writing or fixing tests, debugging |
   | `code_review_second_opinion` | reviewing a diff or design, read-only |
   | `audio_listening` | anything to be heard: transcribing, judging voice or mix |
   | `browser_or_apps` | browser or app work, only as the backup in the `computer` skill |

   Judge type by difficulty, not size: a two-line race fix is `windows_or_test_and_debug`.
   For `audio_listening`, give the absolute audio path (get video sound with `ffmpeg` first), what to listen for, and "Answer in your reply, do not write a plan."
   Only Gemini hears, so on exit 3 tell the user instead of using a subagent.

2. Write a self-contained prompt outside the repo: goal, file paths, constraints, `Done when`, and exact test command (`python`, not `python3`, on Windows).
   For reviews, add the brief under "Review before every commit" (or a range like `git diff main...HEAD`).
   End every code-changing prompt (including native subagents) with:

   > Read the code you touch and its callers first.
   > Make the smallest change that fully solves the task.
   > Reuse what the codebase, the standard library or an installed dependency already offers.
   > Add no features, options, abstractions or dependencies that were not asked for.
   > Never cut input validation, error handling that prevents data loss, security or accessibility.
   > Add one small test for new non-trivial logic, and fix the root cause of a bug, not the symptom.
   > Only create or change files inside the project directory.
   > Do this yourself: do not delegate or use an orchestrator skill.
   > Do not download anything or use the web unless the task says so: a refused command can end your whole run.
   > Do not commit or push.
   > Finish with the files you changed, each test command with its real output, and anything unfinished.

3. Run with `run_in_background: true` (up to 25 minutes per engine), start nothing else on that tree meanwhile, keep `--title` under ten words without secrets, and add `--engine` (and `--model`) only if the user named them:

   ```bash
   python3 ~/.claude/orchestrator/delegate.py --task-type TYPE --title "TITLE" --prompt-file FILE --cwd PROJECT_DIR
   ```

4. Act on the exit code:
   - Exit 0: verify as in step 5.
   - Exit 2 (`delegate_to: claude_subagent`): give a native subagent the same prompt, with any `handover` before it.
   - Exit 3 (all failed or skipped): read `reason`.
     If HEAD moved, `files_changed_by_run` or `dirty_before` is null, or `changed_by_run_and_dirty_before` lists files the user may have edited, inspect and ask before changing anything.
     Otherwise the edits are most likely the run's own: check the diff, ask if anything does not fit the task, else continue with `--resume` or another engine and `--allow-dirty`.
     After a failed `--resume`, restart with a full prompt without it.
     If a user-named engine failed, tell them and wait, otherwise note it and give the prompt to a native subagent.
   - Exit 4 (config or usage): fix `error` and retry.
     Use `--allow-dirty` only if all uncommitted edits are from your subtasks (else ask), and delete a write marker only once no engine runs and you inspected the tree.
   - If no native subagent can run either, stop and ask the user.

5. Never trust a claim of success, but check each change only once.
   Look at `git status --short`, `git diff HEAD`, new files and any outside path `agy` mentions (its `auto` mode is not confined), which is enough for small text changes.
   For anything bigger, one fresh, skeptical native subagent (not the writer) runs the tests, checks each `Done when` line against the real thing and does the review below, without editing.
   Give it the requirements, `Done when`, the test command and how to start the project, never the writer's report.
   Do not repeat a full test run that a Claude agent outside a sandbox showed with real output, unless the code changed since, but run GPT's and Gemini's tests once outside their sandbox.
   For pages and windows it uses `computer` on its own test server, answering per line (`works`, `broken` or `not checked`) with what it did and saw.
   Send corrections via `delegate.py --resume SESSION` (usually `--allow-dirty`) with the failure output.
   After two failed rounds, restart fresh on another `--engine`.

## Review before every commit

A fresh Claude subagent reviews every change, even small ones, before it is committed.
For risky changes (security, money, data loss, concurrency, migrations), also run `code_review_second_opinion` with `--engine codex` and `--engine agy` side by side.
They only search for bugs there and never rewrite Claude's code because of their own finding.

1. Unless step 5 already covered this state, start a fresh general-purpose Claude subagent with the requirements, project path, test command (run it once despite the brief) and this brief:

   > Review the uncommitted change: `git status --short`, `git diff HEAD`, every untracked file, and the code that calls it.
   > Do this yourself, do not delegate, and do not edit anything.
   > Use only read-only git commands, one per call and not chained, and your file tools for everything else.
   > Answer in your reply, do not write a plan or a report file.
   > Report only missed requirements, bugs, security or data-loss risks, untested risky logic and removable code, not style.
   > Label each finding `proven` or `suspected` with file, line and proof.
   > If there is nothing, say so.

2. A finding needs proof before any code changes: a failing test, or exact input, the path through the code and the wrong result.
   Drop `suspected` ones you cannot show.
   Delegate the fixes (or fix yourself if the orchestrator is off), keep proofs as tests where sensible, and let the same reviewer rerun tests and recheck until clean.
3. Commit only if asked, report findings, and ask first if no subagent can run.

## Memory and phone calls

With your first delegated run, start `python3 ~/.claude/orchestrator/memory.py --watch` via Monitor (restarting if it expires while work runs).
On `LOW MEMORY` (or `"memory_low": true`), stop nothing, start nothing new in parallel, and run in the background with a plain brief (<= 4,000 chars, no secrets or paths, best 2-3 options):

```bash
python3 ~/.claude/orchestrator/phone.py --call memory --brief-file FILE
```

- It prints one JSON line: on `"called": false` or `"answered": false`, ask in chat and continue independent work.
- Use `--call question` for blocking choices, `--call finished` for big finished tasks (user rules win).
- A spoken yes suffices only for undoable actions (`"undo": true`), repeated in chat first, anything else needs a yes in the terminal.
  Never close apps by force.
- Add `--asked` when the user asks for a call, and never use `yap-fc` tools yourself unless they ask and `phone.py` is missing.

## Reporting and commands

For a time estimate, take `typical_durations` in `--status`, add review, a fix round and install, give a range and correct it early.
Report here, tagging subtasks `[codex]`, `[agy]`, `[claude-subagent]`, or `[agy -> fallback: codex]`, and name any cooldowns, `stash_refs` or login warnings.
Other commands: `/dispo` or `dashboard.py` (dashboard), `--dry-run`, `--status`, `--clear-cooldown codex|agy|all`, `bench.py --list`.

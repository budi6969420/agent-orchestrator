# agent-orchestrator

Let Claude Code hand coding subtasks to the other agent CLIs you already pay for, and move on to the next one when a quota runs out.

You keep talking to Claude Code only.
It answers questions, plans, delegates and checks, and leaves file changes to a delegate or its own subagents, apart from edits of a few lines.
It sorts each subtask into a type, adds lean-code rules to the prompt, sends it to [OpenAI Codex CLI](https://github.com/openai/codex), [Google Antigravity CLI](https://antigravity.google/docs/cli/reference) (`agy`) or its own subagent, then checks the result before telling you it is done.

- Works with the subscription logins of the official CLIs. It never reads credential files, and it removes API key variables such as `OPENAI_API_KEY` from the environment of every engine it starts.
- Checks how much quota Codex and `agy` have left before using them. If a limit is hit anyway, it reads the reset time from the error and skips that engine until then.
- Uses no permission-bypass flags. Codex runs in its own sandbox, and `agy` may edit files but not run shell commands.
- Stashes half-finished edits from a failed engine before the next one starts. It refuses to touch a dirty git tree unless you allow it, and lets only one engine write to a git working tree at a time.
- Has a fresh subagent review every change before Claude Code commits it.
- Plain Python 3.9+, no packages to install. The self-test, which uses fake CLIs, runs on Linux, macOS and Windows.

## Install

You need [Claude Code](https://code.claude.com), Python 3.9 or newer available as `python3`, git, and at least one of:

- Codex CLI, signed in with `codex login`
- Antigravity CLI 1.5.22 or newer, signed in with `agy login`

```bash
git clone https://github.com/budi6969420/agent-orchestrator.git
cd agent-orchestrator
python3 install.py
python3 ~/.claude/orchestrator/delegate.py --self-test
python3 ~/.claude/orchestrator/delegate.py --dry-run
```

`--self-test` uses fake CLIs and `--dry-run` makes no model calls, so neither costs quota.
To update, pull and run `install.py` again.
It keeps your edited `routes.json`.

Claude Code asks for permission each time it delegates.
To allow it permanently, add this to `permissions.allow` in `~/.claude/settings.json`:

```json
"Bash(python3 ~/.claude/orchestrator/delegate.py:*)"
```

The installer does not change that file for you.

### Always on

Claude Code decides per request whether to load a skill.
To use the orchestrator in every chat you open, add this hook to `~/.claude/settings.json`.
If the file already has `hooks`, merge it into them:

```json
"hooks": {
  "SessionStart": [
    { "hooks": [{ "type": "command", "command": "cat ~/.claude/orchestrator/always-on.md" }] }
  ]
}
```

Say "no orchestrator" to have Claude Code do the work itself for that chat.
Changes are still reviewed before a commit unless you decline that too.
Subagents start without this instruction.
Forks inherit it, but it tells them to ignore it.
Do not put it in `CLAUDE.md` instead: most subagents read that file and would start delegating too.

## Use

Ask Claude Code for something as usual.
The skill triggers on implementation, refactoring, test, debugging and review requests.
You can also ask directly: "get a second opinion from codex on this diff".

| Task type | Order |
| --- | --- |
| `architecture_or_multifile` | Claude subagent, codex, agy |
| `fast_boilerplate_or_small_edit` | agy, codex, Claude subagent |
| `windows_or_test_and_debug` | codex, agy, Claude subagent |
| `code_review_second_opinion` (read-only) | codex, agy, Claude subagent |

The script stops at a Claude subagent entry, so engines listed after it are never reached.
Move it down the list if you want them to be.

To see how much of each subscription is left, type `/quota` in Claude Code, or run this in a terminal:

```bash
python3 ~/.claude/orchestrator/delegate.py --usage
```

It covers Claude and every engine in `routes.json`, and makes no model calls.
Only `/quota` costs a little Claude usage, because Claude repeats the output.

You can run the script yourself too:

```bash
python3 ~/.claude/orchestrator/delegate.py --task-type code_review_second_opinion --prompt "Review git diff main...HEAD" --cwd .
python3 ~/.claude/orchestrator/delegate.py --status
python3 ~/.claude/orchestrator/delegate.py --clear-cooldown codex
```

Apart from `--usage`, it prints one JSON object.
Exit codes: `0` success, `2` use a Claude subagent, `3` every engine failed, `4` config or usage error.

## Configure

Everything lives in `~/.claude/orchestrator/routes.json`: the order per task type, timeouts, error patterns, and the exact command for each engine.
When a CLI renames a flag, fix it there.

- `{cwd}` and `{outfile}` are filled in for you.
- `{prompt}` puts the prompt on the command line. Leave it out and the prompt is sent on stdin, which is what the Codex command does.
- To pin a Codex model, add `"-m", "MODEL"` after `"exec"` in both Codex commands.
- `task_args` adds arguments for one task type. By default, small edits run Codex with low reasoning effort.
- `codex_min_remaining_pct` and `agy_min_remaining_pct` set how much quota must be left for an engine to be used.
- `login_check` and `quota_command` are optional and must not cost quota.
- To stop using an engine, remove it from the lists under `routes`.

| Variable | Default |
| --- | --- |
| `ORCH_ROUTES` | `routes.json` next to the script |
| `ORCH_COOLDOWNS` | `~/.cache/agent-cooldowns.json` |
| `ORCH_LOG_DIR` | `~/.cache/agent-orchestrator/` |

Logs contain the full output of each engine, including code from your project.
Run files older than 30 days are deleted.

## Good to know

- **What has been tried for real:** Codex, on Windows. The `agy` commands follow Google's documentation and the CLI's own help, but have not been run with a signed-in account yet. Please open an issue if something does not work.
- **Windows:** npm installs Codex as a `.cmd` file. `cmd.exe` cuts arguments at the first line break and runs whatever follows an `&`, so the script refuses to pass such a prompt on the command line. That is why Codex gets its prompt on stdin.
- **Windows, Python from the Microsoft Store:** it only works for your own Windows account, and the Codex sandbox uses a different one. Codex can still edit files but cannot run Python tests. Installing Python from python.org for all users fixes this, and Codex then finds it as `python`, not `python3`.
- **Windows, untrusted repositories:** use Python 3.12 or newer. Older versions look for programs in the current directory first, so a repository could ship its own `codex.cmd`.
- **Read-only reviews:** Codex enforces this with a sandbox. For `agy` it is plan mode, which is an instruction to the agent and not a hard barrier.
- **Interrupted runs:** if a write run is killed, the next one on that project is refused and names a marker file. Check that no engine is still running, look at the changes, then delete the file.
- **Outside git:** there is nothing to stash into, so if an engine fails after changing files the script stops and tells you.
- **Codex plugins:** they are turned off for delegated tasks with `--disable plugins`. On the machine this was measured on, that cut the first request from 84 KB to 57 KB and startup from 9 to 4 seconds. Remove the flag if your tasks need a plugin.
- **Codex quota:** it comes from `codex app-server`, which OpenAI marks as experimental. If that stops working, the quota counts as unknown and the engine is still used.

## Terms of service

This runs the official, unmodified CLIs on your machine with your own login.
Google's [Antigravity FAQ](https://antigravity.google/docs/faq) allows calling `agy -p` from another harness, and does not allow sharing accounts or using it as a raw model proxy.
Check the current terms of each provider yourself before relying on this.

This project is not affiliated with Anthropic, OpenAI or Google.

## License

[MIT](LICENSE)

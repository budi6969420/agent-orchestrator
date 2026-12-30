# agent-orchestrator

Let Claude Code hand coding subtasks to the other agent CLIs you already pay for, and move on to the next one when a quota runs out.

You keep talking to Claude Code only.
It answers questions, plans, delegates and checks, and leaves file changes to a delegate or its own subagents, apart from edits of a few lines.
It sorts each subtask into a type, adds lean-code rules to the prompt, sends it to [OpenAI Codex CLI](https://github.com/openai/codex), [Google Antigravity CLI](https://antigravity.google/docs/cli/reference) (`agy`) or its own subagent, then checks the result before telling you it is done.

- Works with the subscription logins of the official CLIs. It never reads credential files, and it removes API key variables such as `OPENAI_API_KEY` from the environment of every engine it starts.
- Checks how much quota Codex and `agy` have left before using them. If a limit is hit anyway, it reads the reset time from the error and skips that engine until then.
- Sends an engine that is running low to the back of the queue, so no single subscription is drained first.
- Shows every running agent in Dispo, a local dashboard: project, model, current step, and the usage left on each account.
- Continues a run that was cut off once by itself, instead of starting over: after the time limit, after a command that was refused, or when the engine went silent.
- Uses no permission-bypass flags. Codex runs in its own sandbox. `agy` runs in its `auto` mode, see [Good to know](#good-to-know) for what that does and does not stop.
- Stashes half-finished edits from a failed engine before the next one starts, or hands them over to it with `--allow-dirty`. It refuses to touch a dirty git tree unless you allow it, and lets only one engine write to a git working tree at a time.
- Has a fresh subagent review every change before Claude Code commits it.
- Plain Python 3.9+, no packages to install. The self-test, which uses fake CLIs, runs on Linux, macOS and Windows.

## Install

You need [Claude Code](https://code.claude.com), Python 3.9 or newer available as `python3`, git, and at least one of:

- Codex CLI, signed in with `codex login`
- Antigravity CLI 1.6.5 or newer, signed in with `agy login`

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
Any other file you changed, or already had under the same name, is saved next to it as `NAME.bak` before it is replaced.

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

### A sound when a task is done

Put a WAV file at `~/.claude/orchestrator/done.wav` and add this next to `SessionStart` in the same `hooks` object:

```json
"Stop": [
  { "hooks": [{ "type": "command", "command": "python3 ~/.claude/orchestrator/done.py" }] }
]
```

It plays once per request, when nothing is running any more and Claude Code either delegated work or finished at least 2 minutes after your last message.
Quick answers stay silent, and so does Claude Code while it still waits for an agent.
The same hook also starts the daily preference check and `~/PROJECTS.md` refresh in the background when due.

## Design work

The `beautiful-ui-design` skill keeps pages and screens from looking generated.
Claude Code loads it for any UI work.
It credits its sources in `skills/beautiful-ui-design/THIRD_PARTY_NOTICES.md`.

## Use

Ask Claude Code for something as usual.
The skill triggers on implementation, refactoring, test, debugging and review requests.
You can also ask directly: "get a second opinion from codex on this diff".

| Task type | Order |
| --- | --- |
| `architecture_or_multifile` | codex, agy, Claude subagent |
| `fast_boilerplate_or_small_edit` | agy, codex, Claude subagent |
| `windows_or_test_and_debug` | codex, agy, Claude subagent |
| `code_review_second_opinion` (read-only) | codex, agy, Claude subagent |
| `audio_listening` (read-only) | agy, because only Gemini can hear |
| `browser_or_apps` | agy, as the backup of a Claude Sonnet subagent |

The script stops at a Claude subagent entry, so engines listed after it are never reached.
Move it down the list if you want them to be.

When a delegate finishes, Claude Code checks its work and can send corrections with `--resume SESSION_ID`, using the `session` from the result.
The same engine continues its conversation, so the correction only needs to describe what went wrong.
Add `--allow-dirty` if the first round left edits in the tree.
If resuming fails, start again with a complete prompt and without `--resume`.

A run that hits the time limit, goes silent or gives up after a refused command is continued once by itself, in the same conversation and with a fresh time limit.
Both parts are in the result and the log, the second one with `continued: true`.
A login problem or a usage limit is never continued.
If a write run still fails and its edits stay in the project, the result has `partial: true` and the `session`, so the next step can build on them.

Every write run returns `files_changed_by_run` (paths that changed while it ran, with `added`, `modified` or `deleted`) and `dirty_before` (the paths that already differed from the last commit).
A file in both is also listed in `changed_by_run_and_dirty_before`, because its earlier content is mixed with the run's.
Edits that you make during the run are in the list too, because nothing shows who made them.
Files that git ignores are not listed, and edits inside a submodule only count as unknown.
The lists are `null` where that is unknown, as `dirty_before` always is outside git.
Each shows at most 200 paths, and `NAME_not_shown` has the number of the rest.
With `--allow-dirty` in a git project, nothing is ever stashed: the next engine continues in the same tree, and its prompt starts with who worked before, why that ended and which files changed meanwhile.
It is also told that some edits may be yours and must not be reverted.
If a Claude subagent is next, the result has the same text as `handover`.
No other engine runs if the failed one moved `HEAD` or if its changes are unknown.

If a write run has changed no file after 5 minutes, one line on stderr says so, and Dispo shows it under that agent until the first change.

### Independent writes in one project

Use `--parallel` for independent tasks and name the files each writer owns.
Only a second writer gets a detached Git worktree with the current edits and untracked files, excluding ignored files.
Copies go in `worktrees` beside the repository or in the existing parent named `worktrees`, unless you set `worktrees_dir` in `routes.json`.
On success the script checks a three-way apply and brings back clean changes without staging them.
If the project is busy, run the returned `delegate.py --apply RUN_ID` when it is free.
Conflicts leave the project untouched and the copy in place, and `--resume` continues a failed run in its copy.
After a crash, `--apply` restores only missing files and reports remaining changes against the saved `before_apply` commit.
Use `--status` to find remaining copies and test the combined changes after applying.

### Learning

Once a day, `done.py` starts `learn.py --if-due` in the background to learn how you like work done.
It reads only what you typed yourself in your recent Claude Code chats under `~/.claude/projects`.
It asks Claude Sonnet for lasting rules, which uses a little of your Claude subscription once a day.
Your raw messages go only to Claude, while the short learned rules are added to the prompt for every engine.
You can also run `python3 ~/.claude/orchestrator/learn.py` by hand at any time.

The list holds at most 25 rules.
Once it is full, a new rule can only replace a learned one that it makes unnecessary, never one you typed yourself.
At most 5,000 characters of preferences are added to a prompt.

Rules are saved in `~/.claude/orchestrator/taste.md`, state in `~/.cache/agent-orchestrator/learned.json`, and complaints about the orchestrator in `~/.cache/agent-orchestrator/problems.jsonl`.
Open `taste.md` to add, change or delete any line by hand.
A rule you delete or change is marked as rejected in `learned.json` and does not come back.
To turn automatic learning off, create an empty file at `~/.claude/orchestrator/no-learning`, which `learn.py --if-due` and `done.py` respect.

### Project list

If `~/PROJECTS.md` exists, `done.py` starts `projects.py --refresh` in the background at most once a day.
It updates each entry's `Activity` line from git or file dates, moves entries between `Active` and `Paused` after 30 quiet days while leaving `Done` alone, and adds new git repositories from the `Folders:` header unless listed in `Ignore:`.
Hand-written fields such as `What`, `Next` and `Agents` are kept as they are, and a missing `~/PROJECTS.md` is never created.

```bash
python3 ~/.claude/orchestrator/projects.py --refresh
python3 ~/.claude/orchestrator/projects.py --allowed
```

`--allowed` prints the entries marked `Agents: yes` as JSON lines, and `Agents` is only ever set by you.

### Dispo, the dashboard

Type `/dispo` in Claude Code (`/crew`, its old name, works too), or run `python3 ~/.claude/orchestrator/dashboard.py`.
It opens a window with every running Claude Code chat, its subagents, and every task handed to another engine, across all projects.
A task or subagent that ended stays under its chat for three minutes, with the reason if it failed.
A running task shows how long tasks of that kind usually take, once three of them have succeeded.
The timeline shows who worked when in the last hour, with one lane each for Claude, GPT and Gemini.

You can also run your agents from this page:

- **New task** (or the N key) opens a new Claude Code window in one of your recent projects, with your text as its first message.
  This works on Windows only for now, and needs the native `claude.exe` because a `.cmd` file cannot take the text safely.
- **A click on an agent** shows its last steps, its project folder, and its report once it ended.
- **Stop** in that panel ends a task that was handed to another engine, together with everything it started.
  Half-finished edits stay in the project, and the next task that edits it is refused until you checked them, as after any interrupted run.
- **Rules** lists what was learned about how you like things.
  A rule you remove is not learned again, and one you add yourself is never replaced.
  Below are the problems you complained about, each with a button that puts it into a new task.
  "Call me when" switches phone calls on and off, see [Low memory and phone calls](#low-memory-and-phone-calls).

Every action is a `POST` that the server only accepts from its own page.
It checks the host name, the origin, the content type and a random token that is new with every start.
Prompts and tokens are never logged.

The page itself is served on `127.0.0.1:4777` only.
It makes no model calls, only a task that you start does.
The server stops by itself about 30 minutes after you close the window, and restarts itself after an update.
If the page loses its server, it says "Reconnecting" for 15 seconds, then "Disconnected" with the old data dimmed, and recovers on its own when the server is back.
Codex or `agy` sessions that you start yourself are not shown.

#### What the work is worth

Every agent shows what its work would cost at the API list prices, and one line below the usage adds up this month and everything since the oldest record.
You pay by subscription, so none of this is a bill.
A click on an agent or on that line shows the details.

- The numbers come from the records that Claude Code, Codex and `agy` keep on this PC, including sessions you started yourself.
  Work from other devices, and runs whose session was not saved, are missing.
- A chat and its subagents are counted separately, and a task that several engines tried shows the sum on its last attempt.
- "About" marks an estimate, for example for older Claude work, of which only the token sums are left, and for Claude models in `agy`, which does not say what they wrote to the cache.
- A model without an official price gets no amount, and the details name it as not included.
- The panel of an ended task shows its share of the 5-hour limit, but only if no other work was recorded for that limit between two usage checks right before and after it.
- `cost.sqlite` in the log folder keeps token counts per day, so the totals survive when the CLIs delete their records.
  The first count runs in the background with low priority, and the line says so until it is done.

#### Watch from other devices

**Share** shows the same map, timeline and usage on a phone, another computer or a television in your network.
It is off until you switch it on, and other devices can only watch: the network page has its own port (`4778`) and knows no action.

- Open the address from the Share panel on the other device, compare its 4-digit code in the panel and click Allow.
  Or send the link, which needs no code.
- Other devices get titles, models, folder names, short states, the amounts, their share of the 5-hour limit and whether memory is low, but no paths, web or e-mail addresses, commands, error texts, reports or rules.
  A task without a title of its own is shown by its type, because its title would be the start of the prompt.
  Removing a device that came in through the link also stops that link.
- Sharing pauses in any network you did not switch it on in, and ignores virtual adapters.
  Dispo does not notice a switch to another network within a few seconds that gives the PC the same address.
  On macOS and Linux a network is recognised by its address range only, so two networks with the same range count as one.
- It is plain HTTP, so anyone who can read the traffic in that network can read the page.
  Only use it in networks you trust.
- Your firewall may ask whether Python may accept connections.
  Without that other devices cannot reach the page.
- An open device keeps Dispo running.
  After about 30 minutes without any viewer it stops, and `/dispo` starts it again.
- A phone can put the page on its home screen, where it may ask you to allow it once more.

On a television, such as a Fire TV, the page uses a larger layout by itself.
Everything fits on one screen: a button shows further agents, at most three waiting chats are listed, and where the timeline has too little room, running work and then the longest runs are shown.
It works with arrow keys, Enter and Backspace, or with a slow pointer.
To keep it on the screen, set the screensaver to Never in the Fire TV settings.
While a television shows the page, a Windows PC does not go to sleep by itself, on battery only above 30 %.
Closing the lid or choosing Sleep still puts it to sleep, and Windows may still limit this on battery.
On macOS and Linux Dispo does not keep the computer awake.

### Low memory and phone calls

Low memory never stops or refuses a run.
While delegated work is running, the chat watches the free memory with `memory.py --watch`.
Once it stays under 1.2 GB, or under 2.5 GB of what programs can still reserve, for 15 seconds, the chat starts nothing new in parallel and asks you what to close.
It suggests at most four things: running Docker containers, open apps, or waiting for a task that is still going.
`memory.py` itself never closes anything, and never suggests system programs, terminals or Claude Code.
Dispo shows one line under the headline while memory is low.

The question can reach you by phone if the MCP server `yap-fc` is set up in Claude Code.
`phone.py` then starts a separate Claude that has nothing but the phone, tells it what the call is about and hands your answer back to the chat.
It only rings if you have not touched the mouse or keyboard for 5 minutes, that kind of call is on, and no other call is running or began in the last 2 minutes.
A call you ask for (`--asked`) rings even while you are at the PC, with that kind of call off, and on macOS and Linux.
Otherwise, and on a PC without `yap-fc`, the chat asks the same in text.
Whether you are away is only known on Windows, so on macOS and Linux it never calls on its own.
Each call uses a little of your Claude subscription.

```bash
python3 ~/.claude/orchestrator/memory.py --status
python3 ~/.claude/orchestrator/phone.py --brief
```

The first shows the free memory and the suggestions, the second what the caller knows about your running work.

### Browser and apps

The `computer` skill lets Claude Code work in websites and desktop apps in the background while you keep using your computer.
Websites go through [agent-browser](https://github.com/vercel-labs/agent-browser) in its own invisible browser, and desktop apps go through [Cua Driver](https://github.com/trycua/cua) in the background.
Both start from a text list of controls rather than screenshots, and the skill tells the model to stop and ask you before anything is sent, submitted, bought, paid, posted or deleted.
This rule is an instruction to the model and not a technical lock.

Both tools are optional:

- Install `agent-browser` with `npm i -g agent-browser`.
- Install Cua Driver from its [releases](https://github.com/trycua/cua), and on Windows run `install.ps1` with `-NoAutoStart -NoConnect`.
- Run `cua-driver telemetry disable` after installing Cua Driver because its usage tracking is on by default.

If you already have `~/.claude/orchestrator/routes.json`, add the `browser_or_apps` route and `task_args` entry from [routes.json](orchestrator/routes.json) by hand because `install.py` keeps your existing file.
The same goes for `model_error_patterns` and the `pools` of `agy`: without them everything works as before.

### Usage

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
In `--status`, `typical_durations` shows how long successful tasks took per engine and task type: the number of `runs`, the median, and `slow_s`, which nine out of ten stayed under.
It needs at least 3 runs, counts a continued run as a whole, and leaves out corrections and benchmarks.
Exit codes: `0` success, `2` use a Claude subagent, `3` every engine failed, `4` config or usage error.

- `--engine NAME` runs only that engine, with no fallback or subagent.
- `--model NAME` overrides the model in the config and requires `--engine`.
- `--resume SESSION_ID` takes the engine, task type, directory and model from the log and continues the conversation without fallback.
  Supply a new prompt and title, and leave out `--engine`, `--model`, `--task-type` and `--cwd`.

### Benchmarks

`bench.py` runs a private set of real tasks against chosen models so route order can follow measured results.
Each task lives outside this repository in `~/.claude/orchestrator/bench/NAME/` with `prompt.md`, `task.json` (`repo`, `commit`, `task_type`, `check` and `timeout_s`), and an optional `hidden/` folder copied over the working tree only after the engine finished.
The check command comes from your own private `task.json` file, never from an engine or a repository.

```bash
python3 ~/.claude/orchestrator/bench.py --list
python3 ~/.claude/orchestrator/bench.py --run --engine codex --model gpt-5
python3 ~/.claude/orchestrator/bench.py --run --engine codex --model gpt-5 --yes
python3 ~/.claude/orchestrator/bench.py --results
```

Without `--yes`, `--run` only prints what it would run and the quota left.
With `--yes`, each task runs in a fresh export of its commit inside a temporary folder that is a new git repository, leaving your own repository untouched.
Results are appended to `bench.jsonl` in the log directory, do not count in `track_record`, and do not count as delegated work for the done sound.
If the engine is skipped, cannot start, or is refused by a limit, login or model error, no result is written and the remaining tasks do not run.

## Configure

Everything lives in `~/.claude/orchestrator/routes.json`: the order per task type, timeouts, error patterns, and the exact command for each engine.
When a CLI renames a flag, fix it there.

- `{cwd}` and `{outfile}` are filled in for you.
- `{prompt}` puts the prompt on the command line. Leave it out and the prompt is sent on stdin, which is what the Codex command does.
- To pin a Codex model, add `"-m", "MODEL"` after `"exec"` in both Codex commands.
- `task_args` adds arguments for one task type. By default, small edits run Codex with low reasoning effort, and each type picks its own Gemini model. Run `agy models` for the names.
- `resume_args` adds the arguments to continue a conversation, with `{session}` filled in from the log.
- `preferences_files` lists the files added to new task prompts and treated as known rules by `learn.py`, by default `["~/.claude/orchestrator/taste.md"]`.
- `save_below_pct` moves an engine behind the others once it has less than this much quota left.
- `codex_min_remaining_pct` and `agy_min_remaining_pct` set how much quota must be left for an engine to be used.
- `min_remaining_pct_by_task` sets a higher minimum for single task types, by default 25 for `architecture_or_multifile`.
  The higher of the two counts, except when a conversation is resumed.
- `prompt_note` in an engine is put before every new prompt for it, except for `browser_or_apps`.
  By default only `agy` has one, which tells it to ignore its plugin skills.
  Set it to `""` for none.
- `stall_seconds` in an engine ends a run whose output has been silent for that long, by default 480.
  It must be longer than your longest test run.
  Silence only counts after the first output, so an engine that prints everything at the end is not affected.
- `pools` in an engine separates limits that depend on the model, as `agy` has for Gemini models and for Claude and GPT models.
  Each pool has a `name`, a `model` pattern and a `quota_row_pattern`, and a limit on one leaves the others usable.
- `model_error_patterns` lists the errors that mean your account may not use a model.
  The engine is then skipped with that model for 6 hours.
- `memory` sets when memory counts as low, with `min_free_gb` and `min_commit_gb`.
- `phone` sets the `model` and `effort` of the Claude that makes a call.
- `prices` has the list prices in USD per million tokens, the day they were `checked`, and the official pages they come from.
  If you correct one, also change `checked`, because the newer of this table and the one in `cost.py` wins.
- `monthly_price_usd` is optional and maps `claude`, `codex` or `agy` to what you pay per month, for example `{"claude": 20}`.
  The details then show how many times over the work of this month was worth that.
- `login_check` and `quota_command` are optional and must not cost quota.
- To stop using an engine, remove it from the lists under `routes`.

| Variable | Default |
| --- | --- |
| `ORCH_ROUTES` | `routes.json` next to the script |
| `ORCH_TASTE` | `taste.md` next to the script |
| `ORCH_COOLDOWNS` | `~/.cache/agent-cooldowns.json` |
| `ORCH_LOG_DIR` | `~/.cache/agent-orchestrator/` |
| `ORCH_PORT` | `4777`, the port of Dispo. Sharing uses the next one |

Logs contain the full output of each engine, including code from your project.
The attempt log records the calling Claude chat as `parent`, the engine conversation as `session`, what all attempts of one task share as `task`, and `resumed: true` for corrections.
Run files older than 30 days are deleted.

## Good to know

- **What has been tried for real:** Codex and `agy`, both on Windows with signed-in accounts. macOS and Linux only have the self-test. Please open an issue if something does not work.
- **`agy` is not confined to your project:** in `auto` mode Google's own reviewer decides which commands run. In a test on Windows it allowed a command that overwrote a file elsewhere in the user profile, even with `--sandbox`. The prompts tell it to stay inside the project, but nothing enforces that. If you need a hard barrier, remove `agy` from the write routes.
- **`agy` in `accept-edits` mode does not work here:** it stops at the first command it may not run and still reports success. The script treats that as a failure.
- **Windows:** npm installs Codex as a `.cmd` file. `cmd.exe` cuts arguments at the first line break and runs whatever follows an `&`, so the script refuses to pass such a prompt on the command line. That is why Codex gets its prompt on stdin.
- **Windows, Python from the Microsoft Store:** it only works for your own Windows account, and the Codex sandbox uses a different one. Codex can still edit files but cannot run Python tests. Installing Python from python.org for all users fixes this, and Codex then finds it as `python`, not `python3`.
- **Windows, untrusted repositories:** use Python 3.12 or newer. Older versions look for programs in the current directory first, so a repository could ship its own `codex.cmd`.
- **Read-only reviews:** Codex enforces this with a sandbox. For `agy` it is plan mode, where only read-only git commands are allowed.
- **Windows, no extra windows:** every program is started without a console window, only **New task** opens one on purpose.
- **Interrupted runs:** if a write run is killed, the next one on that project is refused and names a marker file. Check that no engine is still running, look at the changes, then delete the file.
- **Outside git:** there is nothing to stash into, so if an engine fails after changing files the script stops and tells you, also with `--allow-dirty`.
- **Codex plugins:** they are turned off for delegated tasks with `--disable plugins`. On the machine this was measured on, that cut the first request from 84 KB to 57 KB and startup from 9 to 4 seconds. Remove the flag if your tasks need a plugin.
- **Codex quota:** it comes from `codex app-server`, which OpenAI marks as experimental. If that stops working, the quota counts as unknown and the engine is still used.

## Terms of service

This runs the official, unmodified CLIs on your machine with your own login.
Google's [Antigravity FAQ](https://antigravity.google/docs/faq) allows calling `agy -p` from another harness, and does not allow sharing accounts or using it as a raw model proxy.
Check the current terms of each provider yourself before relying on this.

This project is not affiliated with Anthropic, OpenAI or Google.
Their logos, taken from [Simple Icons](https://simpleicons.org), only mark which model did the work and belong to their owners.
Dispo uses the font Schibsted Grotesk under the [SIL Open Font License](orchestrator/dashboard-font-OFL.txt).

## License

[MIT](LICENSE)

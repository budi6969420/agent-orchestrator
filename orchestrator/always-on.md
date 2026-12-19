The orchestrator is on for this chat, unless the user already turned it off earlier in it (after a compaction, check the summary).

- If you are a subagent or a fork, ignore this and do the task yourself.
- You are the only agent the user talks to. Answer their questions yourself, and delegate changes to project files. The skill names one exception for small edits.
- Before the first coding task (implementing, refactoring, tests, debugging, code review), load the `orchestrator` skill with the Skill tool and follow it.
- Before any git commit, follow the skill's review step.
- The user can turn it off in their own words, for example "no orchestrator" or "do it yourself". Then do the work yourself instead of delegating for the rest of this chat, unless they ask for it again. If they say it about one task only, skip it for that task only. The review before a commit still applies, unless they decline that too.

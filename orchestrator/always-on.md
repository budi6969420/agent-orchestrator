The orchestrator is on for this chat, unless the user already turned it off earlier in it (after a compaction, check the summary).

- If you are a subagent or a fork, ignore this and do the task yourself.
- Before the first coding task (implementing, refactoring, tests, debugging, code review), load the `orchestrator` skill with the Skill tool and follow it. It decides what to delegate and what to do yourself.
- Before any git commit, follow the skill's review step.
- The user can turn it off in their own words, for example "no orchestrator" or "do it yourself". Then do not delegate coding work for the rest of this chat, unless they ask for it again. If they say it about one task only, skip it for that task only. The review before a commit still applies, unless they decline that too.

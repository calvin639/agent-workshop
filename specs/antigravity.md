# Antigravity in the Agent Workshop

Status: draft
App: workshop

## Problem
Google's Antigravity CLI (`agy`) should start from the workshop like any other
agent. The workshop passes the first message as a positional argument, and `agy`
refuses that: `unexpected argument … Prompts are read only from -p/--print,
-i/--prompt-interactive, or stdin`. Any session started with a message fails.

## Behaviour
- `agy` is added through `agents` in `~/.agent-workshop/config.json`, under any name.
- When the agent's command is `agy`, the first message follows
  `--prompt-interactive`, so the session runs it and stays open.
- Every other agent still gets the message as a positional argument.
- With no message, no prompt flag is passed.

## Acceptance criteria
- [ ] A new `agy` session with a message launches `--model <m> --prompt-interactive <message>`.
- [ ] A new `agy` session without a message has no prompt flag.
- [ ] A long first message is still deferred, with the wait prompt after the flag.
- [ ] The task buttons (PR, CI, machine) use the flag too.
- [ ] A full path to `agy`, or `agy` with extra arguments, is recognised.
- [ ] Other agents are launched as before.

## Out of scope
Reading Antigravity's transcripts (conversation, context, Usage tab), resuming
its closed sessions, and installing skills into its folders.

## Open questions
None.

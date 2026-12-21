# Hide the compaction summary in the workshop

Status: approved
App: workshop

## Problem
When a Claude Code session runs out of context, Claude Code writes a summary of the earlier conversation into the transcript as a `user` event. The Agent Workshop shows it as a message the user typed, counts it as a prompt, and can use it as the session's first or last prompt.

## Behaviour
The compaction summary is not a human prompt. It is left out of the conversation view, the prompt counts, the search text and the first/last prompt shown for a session. An event is the summary if it has `isCompactSummary` set, or, in transcripts without the flag, if its text starts with "This session is being continued from a previous conversation". Everything else is unchanged, including real prompts that follow it.

## Acceptance criteria
- [ ] A user event with `isCompactSummary` does not appear in `read_conversation`.
- [ ] A user event without the flag whose text starts with the handoff wording does not appear either.
- [ ] Neither counts in `prompts_by_day`, nor sets `first_prompt`, `last_prompt` or `prompt_text`.
- [ ] A normal prompt before and after the summary is still shown and counted.

## Out of scope
Showing the summary collapsed or on request. Changing how Claude Code writes it.

## Open questions
None.

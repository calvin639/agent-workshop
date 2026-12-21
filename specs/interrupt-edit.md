# Interrupt an agent and replace the last message

Status: approved
App: workshop

## Problem
The only way to stop a running agent is the red stop button, which ends the process. To change course mid-turn you must press Esc by hand, then send a second message. The agent then sees both messages and answers a mix of them.

## Behaviour
Next to the red stop button on each live chat row there is an interrupt button (also in the chat's action bar). On a busy agent it:
1. sends Escape, which stops the current turn and keeps the agent running;
2. rewinds the conversation with Claude Code's own rewind (Esc Esc, pick the last message, **Restore conversation**), so the interrupted message and everything after it are gone from the agent's context. Never "restore code": file changes stay;
3. clears the restored text from the agent's input box;
4. puts that message in the workshop's reply box to edit.

When you send the edit, the agent receives only it. The workshop's conversation view follows the live branch of the transcript, so the discarded message and partial reply disappear from the chat once the new message is sent. (Claude Code appends to its transcript and never deletes, so the discarded messages stay in the file.)

On an agent that is not busy, the button does nothing.

## Acceptance criteria
- [ ] `Workshop.interrupt(sid)` on a busy session sends Escape, then Escape twice, Up, Enter, and the number of the **Restore conversation** option, then Ctrl-C, and returns `{"rewound": true}`.
- [ ] When the confirm screen also offers "Restore code and conversation", the number sent is the one for **Restore conversation**.
- [ ] A session that is not busy sends no keys and returns `{"rewound": false}`.
- [ ] A session with no pane (closed, or a plain terminal) raises `UserError` and sends nothing.
- [ ] If the rewind screen never appears, it presses Escape to back out and raises `UserError`.
- [ ] `POST /api/sessions/<id>/interrupt` returns that result.
- [ ] `read_conversation` leaves out a message, and its replies, that a later message branched away from (same parent), and keeps everything before the branch point.
- [ ] A transcript without `uuid`s is shown in full.
- [ ] After a successful interrupt the reply box holds the last message you sent, unless you had already typed a draft; no prefill if the rewind failed.

## Out of scope
Reverting file changes the interrupted turn made. Rewinding when the agent is idle.

## Open questions
None.

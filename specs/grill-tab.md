# Workshop Grill tab

Status: approved
App: workshop

## Problem
Grilling asks many questions in a chat, where answers are typed one by one and
the questions scroll away. The user wants them as a tracked list they can
answer by clicking, defer, and send back in one go.

## Behaviour
- A **Grill** tab lists grill sessions on the left (newest first, with answered
  count) and shows the selected session's questions on the right.
- An agent creates a session with `agent-workshop grill new <file.json|->` (title, questions
  with options and a recommended index) and prints a link
  `http://127.0.0.1:<port>/#grill/<id>`; opening it selects that session.
- Each question shows its options as clickable cards, the recommended one marked.
  The user can click an option, type their own answer, or **Defer** the question.
  Clicking the chosen option again clears the answer.
- **Send to agent** at the bottom types all unsent answers into the agent's
  session as one message and marks those questions sent. A later round
  (`agent-workshop grill add <id> <file.json|->`) appends new questions to the same session.
- The agent's session is `session_id` if given; otherwise the live session in the
  same `cwd` that was most recently active.
- Errors: unanswered questions block send (the count is shown); a session with
  no live agent says so and keeps the answers.

## Acceptance criteria
- [x] Creating a grill stores it, with a link id, and rejects empty titles or questions without text.
- [ ] A recommended index outside the options is dropped, not stored.
- [ ] Answering by option, custom text or defer is saved; an option index out of range is rejected; answering again replaces it; clearing removes it.
- [ ] Send is refused while any unsent question is unanswered, and names how many.
- [ ] Send types one single-line message with each answer (deferred ones marked) to the agent and marks questions sent; a second send with nothing new is refused.
- [ ] Adding a round appends questions without touching sent answers.
- [ ] Without `session_id`, the live session matching `cwd` is chosen.
- [ ] Page behaviour (tab, cards, link selection) is checked by hand.

## Out of scope
Editing questions after creation; multi-select questions; cross-machine sync.

## Open questions
None.

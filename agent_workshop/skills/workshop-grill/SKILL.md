---
name: workshop-grill
description: Send questions to the user as clickable cards in Agent Workshop's Grill tab. Use whenever you grill or interview the user, or have two or more decisions to put to them, and the `agent-workshop` command is installed.
---

Put each round of questions in the Workshop's Grill tab instead of the chat, so the user can click answers. This skill only covers delivery; how to choose the questions is up to you or to whichever grilling skill you are following.

Write the round as JSON:

```json
{"title": "<what is being decided>", "questions": [
  {"title": "<question title>", "body": "<context, markdown ok>",
   "options": [{"label": "<short answer>", "description": "<why/consequence>"}],
   "recommended": 0}
]}
```

Give every question 2-4 concrete `options` and set `recommended` to the index of your pick. The user can also type their own answer or defer a question.

Send it:

- First round: `agent-workshop grill new <file.json>` (or `-` to read stdin).
- Later rounds of the same grill: `agent-workshop grill add <id> <file.json>`. The id is the end of the link.

The command prints a link. Send it to the user in chat as one line with the question count, then stop and wait. Their answers arrive as one message starting `Grill answers for ...`. A `DEFERRED` answer means move on without it, and ask again later if it still matters.

If the command fails because the Workshop isn't running, ask the questions in chat instead.

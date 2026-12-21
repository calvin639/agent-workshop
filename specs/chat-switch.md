# Workshop chat switching from the keyboard

Status: approved
App: workshop

## Problem
A keypad with a knob and three keys can talk to a chat (⌘B) and send, but
moving to another agent still needs the mouse.

## Behaviour
⌥↑ and ⌥↓ open the previous or next chat waiting for your input, in sidebar
order, wrapping round. When no other chat is waiting they step through all open
chats. The reply box is focused, ready to dictate.

## Acceptance criteria
- [ ] ⌥↓ / ⌥↑ step through the chats that need input.
- [ ] With none other waiting, they step through the open chats; closed and archived are skipped.
- [ ] Any dictation in the chat you leave stops.

## Out of scope
Choosing between an agent's answer options from the keypad.

## Open questions
None.

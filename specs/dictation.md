# Workshop dictation button

Status: shipped
App: workshop

## Problem
Typing long replies into a chat in the Agent Workshop is slow. A mic button lets
you speak the reply instead.

## Behaviour
A 🎤 button sits next to Send in a pane's reply box. Click it and what you say is
typed into the box after any text already there, and kept in the saved draft.
Click again to stop; ⌘B does the same as the
click, in the reply box, or in Quick launch or the New session dialog when you
are typing there. It is red and pulsing while listening. It uses the
browser's speech recognition, so in a browser without it the button stays
hidden. If microphone access is blocked, an alert says to allow it.

## Acceptance criteria
- [ ] The reply box has a mic button, hidden until speech recognition is known to exist.
- [ ] Spoken text is appended to the box and saved as the draft.
- [ ] A second click stops listening; the button shows a listening state meanwhile.
- [ ] ⌘B starts and stops dictation without reaching for the mouse.
- [ ] A blocked microphone gives a message instead of failing silently.

## Out of scope
The Quick launch box, and any server-side speech handling.

## Open questions
None.

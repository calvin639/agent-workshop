# Workshop usage meters, context bar and notification bell

Status: shipped
App: workshop

## Problem
Claude Code plan limits run out without warning, a chat can hit auto-compact
unnoticed, and GitHub events (deploys, new PRs) are only visible by opening
the right tab.

## Behaviour
- The Usage tab shows the current 5-hour session and a rolling 7 days: tokens
  used, % left, time to reset, and a per-model split. Usage is counted from the
  local Claude Code transcripts (input, output, cache-write tokens).
- The plan's real limits aren't published, so the user calibrates: type the %
  claude.ai shows, for all models or one, and the workshop stores
  budget = counted / %. Without a budget a card shows tokens only, with no alerts.
- At the bottom of each open chat, just above the reply box, a 5px bar shows that chat's context use: green under
  50%, yellow to 70%, orange to 85%, red above, and flashing slowly from
  `compact_at_pct` (default 92).
- A bell right of Settings lists notifications, newest first, with an unread
  badge. It holds usage alerts and GitHub events: workflow runs finishing
  (deploys named as such, failures in red), new PRs, review requests and unread
  GitHub notifications. Each also raises a browser popup when permission is granted.
- A meter (overall, or any model with its own budget) alerts once under 10% left
  and once under 5%, and re-arms when it climbs back above that line.
- The first GitHub poll only records state, so opening the workshop announces nothing old.

## Acceptance criteria
- [x] The 5-hour window opens at the first message after the previous window closed; an expired window reads empty.
- [x] The weekly figure sums the last 7 days and splits by model family with shares.
- [x] Calibrating `week:opus` sets a budget from the counted Opus usage; unknown keys and 0% are rejected.
- [ ] Alerts and the feed are browser-side and have no automated test; checked by hand in the page.

## Out of scope
Reading limits from claude.ai or the account's credentials. Server-side or
cross-device notification history (the feed lives in the browser's localStorage).

## Open questions
None.

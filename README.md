# Agent Workshop

One local browser page that runs and tracks all your Claude Code sessions, keeps
your skills in one place across repos, and watches GitHub for you.

An agent can work for ten minutes and then ask one question. If you run four
agents, the cost is not the work; it's finding the one that stopped. The
Workshop puts every session in one of four buckets and floats the one waiting on
you to the top, with the question it asks.

| Bucket | Meaning |
|---|---|
| Needs input | The agent waits for a human: a permission prompt, a question, a plan to approve. |
| In progress | The agent works. |
| Done | The agent finished its turn and is idle. |
| Closed | The process is gone. The conversation is still readable and can be resumed. |

Each session shows its conversation, model, context use, branch and pull request.

## Start it

```bash
brew install herdr gh                # once; then: gh auth login
herdr integration install claude     # recommended: exact agent state + session ids
pipx install git+https://github.com/calvin639/agent-workshop   # or: uv tool install git+https://…
cd ~/code/myrepo && agent-workshop start                       # opens http://127.0.0.1:8090
```

`agent-workshop start` runs the server in the background (log in
`~/.agent-workshop/server.log`); re-run it to restart, `agent-workshop stop` to
stop it. `agent-workshop serve` runs it in the foreground. With no config, the
folder you start it in is the one workspace; add more in the config below.

To work on the Workshop itself, clone it and install that copy instead:
`pipx install -e ~/code/agent-workshop`.

## Commands

| Command | Use |
|---|---|
| `agent-workshop start` / `stop` / `serve` / `status` | Run the server |
| `agent-workshop open` / `token` | Open the page logged in; print the login token |
| `agent-workshop agent "<task>"` | Start an agent on a task, in the workspace that holds the current folder |
| `agent-workshop agent default [name]` | Show or set the default agent |
| `agent-workshop grill new <file.json>` | Send question cards to the Grill tab; prints the link |
| `agent-workshop machine [name] [status\|logs <job>\|ssh]` | Check a machine from the terminal |
| `agent-workshop skills install` | Link the bundled `workshop-grill` skill into `~/.claude/skills`, so agents send their questions as cards |

## Tabs

| Tab | Use |
|---|---|
| Sessions | Click a chat to open it, double-click its name to rename it, or double-click the rest of its row to open it beside the others: each new chat halves the active panel, tiled like Omarchy. The one input goes to the active panel, which has the coloured border; click a panel to make it active. Read conversations, reply, answer prompts, start, resume, rename and archive sessions. Each chat in the list has a red stop button that ends the agent and moves it to Closed, and each closed chat has a green play button that restarts it with its full conversation. **Quick launch**, next to New session, starts a chat from a message: type it and press Shift+Enter to use the default agent, model and first workspace. Archived chats are at the bottom of the expanded Closed group. **Settings** (top right) switches light and dark and sets the primary colour. Drag the sidebar edge to resize it. Open the live terminal with **Show terminal**: it sits between the conversation and the reply box, and you drag its top edge to resize it. Shift+Enter sends a reply; Enter adds a new line. ⌘B starts and stops dictation. ⌥↑ and ⌥↓ switch to the previous or next chat waiting for you (any open chat when none is). Paste an image into the reply box, Quick launch or New session message and it is saved to `~/.agent-workshop/pastes/` (outside every repo, never in git) and its absolute path is typed in for the agent to read. The search box ranks chats by relevance: title first, then project and branch, your messages, then the agent's replies. |
| Grill | Grill sessions on the left, the selected one's questions on the right. An agent creates one with `agent-workshop grill new <file.json>` and sends you its link (`/#grill/<id>`). Each question is a card of clickable options with the recommended one marked; or type your own answer, or **Defer**. **Send to agent** types all your answers into that agent's chat as one message; later rounds (`agent-workshop grill add`) append to the same session. Stored in `~/.agent-workshop/grills/`. See `specs/grill-tab.md`. |
| Todos | Your list, kept in `TODO.md` at the root of your first workspace (`todo_file`): every add, tick and delete is committed on the current branch, that file only, and not pushed. **Detected** lists what a scan finds open every 5 minutes (`todo_scan_minutes`): uncommitted changes, unpushed commits, stashes, merged branches, a branch with no PR, failed CI runs, and PRs needing you. Detected items aren't stored and clear themselves once fixed; **Add to todos** keeps one. |
| Pull Requests | Your open PRs and PRs waiting on your review, with CI, review and comment state. **Start agent** checks the PR out in its own worktree and launches Claude on it. |
| GitHub | Recent workflow runs for your watched repos, and your GitHub notifications. |
| Skills | Shared skills per repo, folder-scoped skills, and what is installed in `~/.claude/skills`. **Install everywhere** symlinks a repo skill there so every session in every repo can use it. |
| Files | Browse, view, download and upload files in your workspaces. |
| Usage | Prompts and tokens per day and per session. Add per-model prices to the config to see an API-equivalent cost. |

## How it works

- **Discovery.** The workshop reads the records Claude Code already writes:
  `~/.claude/sessions/<pid>.json` (one per running process, with a live
  `busy`/`idle` status) and the transcripts in `~/.claude/projects/`. It finds a
  session whether the workshop started it or you started it in a terminal.
- **Control: Herdr first, tmux as fallback.** Agents run in
  [Herdr](https://herdr.dev), the agent multiplexer. Each one the workshop starts
  opens as a tab in a Herdr workspace labelled `agents`, so you see the same
  agents in the Herdr app. To reply, the workshop types into the pane through
  Herdr's CLI; the key row sends single keys to answer a terminal prompt.
  Agents you start inside Herdr yourself are found too and can be answered
  from here. If Herdr isn't installed, the workshop uses tmux instead (session
  `agents`, `tmux attach -t agents`). A session in a plain terminal is
  read-only here: quit it there and press **Resume** to take it over.
- **Needs input.** For Herdr panes the workshop uses Herdr's own agent state
  (`working`, `blocked`, `done`, `idle`), which comes from its per-agent screen
  rules, or exactly from its hooks once `herdr integration install claude` is
  run. A pending `AskUserQuestion` or plan in the transcript still counts as
  needing you. When Herdr says `unknown`, and for tmux, the workshop falls back
  to the process status, unanswered tool calls in the transcript, and a prompt
  visible at the bottom of the screen.
- **State.** The workshop never writes to Claude Code's records. It keeps only
  session names, the archive list, launched-pane ids and PR worktrees under
  `~/.agent-workshop/`. Delete that folder and you lose nothing important. The
  one thing it writes to the repo is `TODO.md`.
- **Page.** The server is Python 3.9+ standard library (`http.server`). The page
  is plain HTML, CSS and JavaScript: no framework, no build step, no runtime
  dependency. It polls once a second and keeps your scroll position, selection
  and reply drafts.
- **Safety.** The server binds to 127.0.0.1 only, rejects requests addressed to
  any other host name, and every write needs an `X-Agent-Workshop` header, so a
  web page you visit can't drive your agents. File access is confined to the
  configured workspaces.

## Agent Flows

An Agent Flow is a workflow, for example plan → build → check → open a PR. A
flow is just a skill with `flow: true` in its frontmatter; when you pick one in
**New session**, the agent starts with `/<flow> <your task>`. The workshop does
not drive the steps. The agent walks them and stops at the gates for you. Start
with a skill of your own: any skill in a workspace's `.claude/skills/` with `flow: true`.

## Config

Optional. `~/.agent-workshop/config.json` sets any of these (the values shown are examples or defaults):

```json
{
  "port": 8090,
  "workspaces": [{"name": "myrepo", "path": "~/code/myrepo"}],
  "github_repos": ["owner/myrepo"],
  "repo_paths": {"owner/myrepo": "~/code/myrepo"},
  "claude_cmd": "claude",
  "backend": "auto",
  "herdr_workspace": "agents",
  "herdr_session": "",
  "tmux_session": "agents",
  "history_days": 14,
  "context_window": 200000,
  "prices": {}
}
```

`backend` picks where new agents start: `auto` (Herdr if installed, else
tmux), `herdr` or `tmux`. Panes from both are always listed.
`herdr_session` targets a named Herdr session instead of the default one.

Add more `workspaces` to browse other repos and to see their skills on the
Skills tab. `~/.agent-workshop/quick-links.json` holds links for the header,
for example `[{"label": "AWS", "url": "https://console.aws.amazon.com"}]`.

## Tests

```bash
python3 -m unittest discover -s tests
```

`tests/fake_claude.py` stands in for `claude` (it writes the same session and
transcript records) for end-to-end runs against real Herdr and tmux.

## Machines (your Raspberry Pi)

Add machines to `~/.agent-workshop/config.json`, or run
`agent-workshop machine add pi pi@raspberrypi.local`:

```json
"machines": [{"name": "pi", "ssh": "pi@raspberrypi.local"}]
```

The Machines tab checks each one over SSH every minute: uptime, load, memory,
disk and temperature, plus every scheduled job however it's run (systemd
timers and failed units, cron entries, Docker containers). Failing jobs get a
badge, **Logs** shows the journal or `docker logs`, and **Start agent** hands
the failure and its last log lines to your default agent. Nothing is installed
on the machine: each check is one `ssh … python3 -` call.

## Agents other than Claude Code

Only Claude Code is set up by default. To add another, list it in
`~/.agent-workshop/config.json`, with its models if you want them in the dropdown:

```json
{
  "agents": {"codex": "codex"},
  "models": {"claude": ["haiku", "sonnet", "opus", "fable"], "codex": ["o4", "o4-mini"]},
  "default_models": {"claude": "sonnet", "codex": "o4"}
}
```

Each of these keys replaces the built-in value, so keep the `claude` entries.
The chosen model is passed as `--model`.

Pick the agent and model per session in **New session**. Set the default agent
with `agent-workshop agent default codex`. The default is what **Quick launch** and the PR, CI-failure and machine-job buttons start, on its default model
(Sonnet for Claude). Other agents are tracked by their pane, with Herdr's state;
Claude Code also gets its conversation, model and context, because the workshop
reads its transcripts.

### Antigravity

```bash
arch -arm64 brew install --cask antigravity-cli   # the `agy` command; the desktop app doesn't include it
agy                                               # once: sign in and answer its terms screen
herdr integration install antigravity-cli         # lets Herdr resume its conversations
agy models                                        # the exact model ids for your account
```

Then set `"agents": {"antigravity": "agy"}` and list its models as above. `agy`
refuses a positional message, so the workshop passes the first one with
`--prompt-interactive`. Its state comes from Herdr's screen rules, not from hooks.
Restart the workshop (`agent-workshop start`) after changing the config.

## Failures → agents

Failed workflow runs on the GitHub tab and failing jobs on the Machines tab
have **Start agent**: the agent gets its own worktree (for CI) or the logs (for
machines), finds the cause, fixes it with a test where it can, and asks before
pushing or touching the machine. `agent-workshop agent "<task>"` does the same from a terminal.

## Reaching it from another device

By default the workshop listens on 127.0.0.1 only. To reach it from your phone
over Tailscale, set `"bind": "0.0.0.0"` and add the host you'll use to
`"allowed_hosts"` (e.g. `"agentbox.tail1234.ts.net:8090"`). Any non-loopback
bind turns the login token on: open `/login?token=…` once per browser
(`agent-workshop token` prints it; `agent-workshop open` logs you in on this machine).

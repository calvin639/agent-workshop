# Agent Workshop

One local web page that runs and tracks coding-agent sessions. Read `README.md`
for what it does and how it is configured.

## Layout

```
agent_workshop/          the package: everything that is installed
├── cli.py               the `agent-workshop` command
├── server.py            HTTP routes (http.server); no logic of its own
├── service.py           behaviour, independent of HTTP
├── config.py            defaults, ~/.agent-workshop state files
├── discovery.py         reads Claude Code's session and transcript records
├── herdrctl.py tmuxctl.py mux.py   starting and typing into agents
├── github.py machines.py grills.py todos.py skills.py files.py
├── static/              the page: plain HTML, CSS and JS, no build step
└── skills/              skills shipped with the Workshop (`agent-workshop skills install`)
specs/                   one spec per feature; acceptance criteria become tests
tests/                   unittest; fake_claude.py stands in for `claude`
```

## Rules

- Standard library only, Python 3.9+. No runtime dependency and no build step
  for the page.
- Run `python3 -m unittest discover -s tests` before you say a change is done,
  and report the output. Work test first.
- New behaviour starts from a spec in `specs/`.
- The Workshop never writes to Claude Code's records under `~/.claude`, except
  the skill links it is asked to make. Its own state stays in `~/.agent-workshop/`.
- This repo is public. No personal paths, host names, repo names or tokens in
  code, tests, docs or commit messages; use `owner/myrepo` and `~/code/myrepo`.
- The server binds to loopback by default and every write needs the
  `X-Agent-Workshop` header. Don't weaken either.

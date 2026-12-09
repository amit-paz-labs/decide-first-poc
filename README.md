# decide-first (POC)

Implements the "POC Charter: User Answers First in Claude Code", **option A (hold and release)**.

1. User sends a prompt -> `UserPromptSubmit` hook **blocks** it (Claude never sees it), stores it, asks "what do you think the answer should be?".
2. User types their answer -> hook stores and **blocks** it too.
3. An async `asyncRewake` hook wakes Claude with **only the original prompt** (prefixed `[DECIDE-FIRST RELEASE]`).
4. `Stop` hook sends prompt + both answers to the service, which writes the <=150-word comparison note; the hook hands it to Claude to show verbatim.

If the service is down every hook exits silently (POC-10).

## Install in Claude Code
```
python3 service/server.py          # terminal 1: the service (127.0.0.1:8765)
/plugin marketplace add amit-paz-labs/decide-first-poc
/plugin install decide-first@human-skills-layer
```
Hooks call `python` (Windows). On macOS/Linux without a `python` command, change it to `python3` in `hooks/hooks.json`.

Then restart Claude Code and send any prompt. Review data: `curl localhost:8765/rounds`, `curl localhost:8765/stats`.

## Config (env vars)
`DECIDE_FIRST_PORT`, `DECIDE_FIRST_DB`, `DECIDE_FIRST_EXEMPT_SLASH` (default 1: `/commands` skip the question),
`DECIDE_FIRST_NOTE` = `claude` (default: Claude writes the note after answering, judging right/wrong; no API key) | `llm` (service calls the Anthropic API, needs `ANTHROPIC_API_KEY`) | `heuristic` (crude keyword comparison).

## Test
`python3 tests/e2e.py` simulates the hooks against a live service (POC-01..10 except real Claude Code behaviour).

## Not yet verified (needs a real Claude Code session)
- That an `asyncRewake` exit-2 actually starts a turn after a blocked prompt (the charter's "needs testing" item). If not, fall back to option B/C.
- POC-03/04 raw-request proof: run Claude Code through a logging proxy (`ANTHROPIC_BASE_URL`) and grep for the user's answer.
- Caveat: the note itself (containing quotes of the user's answer) enters context for *later* rounds; round N's answer is never exposed to round N's response.
- Open questions OQ-01..04 (exemptions, pilot group, who writes the note, data retention) are defaults here: slash commands exempt, service writes note, local SQLite, no auto-delete.

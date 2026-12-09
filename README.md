# OpenMinion Builder Agents: Hackathon Scout + Issue Triage

Two small, working agents built on the **OpenMinion 0.1 Python SDK** (`openminion==0.1.25`),
made for Cortensor Hackathon #5. Each one does a single repeatable job that a
builder in the Cortensor/OpenMinion ecosystem does every week:

| Agent | Job | SDK building blocks |
|---|---|---|
| **Hackathon Scout** (`scout/`) | Paste a hackathon URL and get a structured go/no-go brief: prize pool, deadline in *your* timezone, requirements, judging weights, reasons. Saves it to a local shortlist after you approve. | `Agent`, `@tool` (read-only + write), approval callback, `output_type` (Pydantic), `session_id` + `thread_id` continuity, `ProviderError` / `AgentOutputValidationError` handling |
| **Issue Triage** (`triage/`) | Reads recent open issues in `openminion/openminion` and drafts the triage: type, area, severity, likely duplicates, missing repro info, labels, a draft maintainer reply. Writes a Markdown report after you approve. **Never posts to GitHub.** | Two agents with `Handoff` (coordinator delegates duplicate detection), read-only GitHub tools, approval-gated write tool, `output_type` on both agents |

Both run with any model OpenMinion supports (OpenAI-compatible keys, OpenRouter, Gemini,
Groq, Ollama, Cortensor Portal and more).

## Setup (about 5 minutes)

Python **3.11+** required.

```bash
git clone <this repo> && cd <this repo>
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt

# 1. Pick a provider (see all presets: openminion setup --list-providers)
openminion setup --list-providers
export OPENAI_API_KEY=sk-...                            # or the variable your preset names
openminion setup --no-chat --provider openai --model gpt-4.1-mini --check-provider
#    (or: openminion config init --provider openai, then edit .openminion/agents.json)

# 2. Check the runtime can complete a real model turn
openminion doctor --check-turn --json > doctor.json; python -c "import json;print(json.load(open('doctor.json'))['summary'])"
```

Run every command **from the repo root**: both agents read `./.openminion/agents.json`
by default (override with `--config` or `OPENMINION_CONFIG`). Keep the key in an
environment variable rather than in `agents.json` (doctor warns about inline secrets).

**Cortensor Portal (optional):** `openminion setup --no-chat --provider cortensor-portal --model oss-20b`
with `CORTENSOR_API_KEY` set. Portal is experimental and can be slow; the agents set long
turn timeouts (300 s / 600 s) for that reason.

## Run

### Hackathon Scout

```bash
python scout/scout.py https://dorahacks.io/hackathon/2418/detail --tz Africa/Lagos
python scout/scout.py https://<another hackathon page> --tz Europe/Berlin
python scout/scout.py --list               # summary of your shortlist (same conversation thread)
python scout/scout.py <url> --yes          # skip the approval prompt
python scout/scout.py <url> --new-thread   # start a fresh conversation
```

What happens: `fetch_page` (read-only) downloads the page and turns it into text ->
`convert_deadline` (read-only, `zoneinfo`) converts the deadline to your timezone and
counts days left -> the model decides go / no-go / maybe -> `save_to_shortlist`
(a write tool) asks **you** before it writes `scout/shortlist.json` -> the reply is
validated into a `ScoutReport` Pydantic model and printed as JSON.

### Issue Triage

```bash
export GITHUB_TOKEN=...                    # optional; unauthenticated GitHub allows 60 requests/hour
python triage/triage.py --limit 8          # newest 8 open issues (pull requests skipped)
python triage/triage.py --issue 1055       # one issue
TRIAGE_FIXTURE=triage/fixtures/issues.json python triage/triage.py   # offline, saved issues
```

What happens: the **triage** agent calls `list_open_issues`, `list_repo_labels` and
`get_issue` (all read-only), then hands the issue list to a second agent,
**duplicate_checker**, through a `Handoff` (exposed to the model as the
`duplicate_check` tool). The checker returns a typed `DuplicateReport`. The coordinator
then writes `triage/reports/triage-YYYYMMDD.md` through `write_report`, which asks
you first, and returns a typed `TriageReport` that the CLI prints as a table.

## How the SDK workflow fits together

```text
Agent(instructions, tools=[@tool ...], output_type=PydanticModel, handoffs=[Handoff(...)],
      config_path=".openminion/agents.json", session_id="...")
   +- agent.run(message, thread_id=..., timeout_seconds=..., approval_callback=fn)
        |- model plans and calls tools
        |    |- @tool(min_scope="READ_ONLY", idempotent=True) -> runs without asking
        |    +- bare @tool (write) or Handoff tool -> approval_callback(tool, args, id) -> bool
        |- Handoff -> target Agent.run(...) -> typed output handed back as the tool result
        +- AgentRunResult(output=<validated model>, text, run_id, run_state, thread_id, stats)
```

- **Permissions:** read-only tools are declared `min_scope="READ_ONLY", idempotent=True`.
  Writes use a bare `@tool`, so the default action policy asks before running them.
- **Structured output:** `output_type` validates the final reply. The SDK does not send the
  schema to the model, so each agent puts `Model.model_json_schema()` in its instructions.
- **Continuity:** `session_id` groups runs. A new run starts a new *thread* unless you pass
  `thread_id`. Scout saves the last `thread_id` in `scout/.scout_state.json`, so `--list`
  continues the same conversation.

## Offline smoke test (no key, no GitHub)

```bash
python tests/smoke_test.py
```

This starts a scripted OpenAI-compatible model on 127.0.0.1 and runs both agents
through the real OpenMinion runtime: tool calls, approvals, handoff and typed output.
Only the model replies are scripted. Expected output: three `[PASS]` lines.

## Live model run (9 Dec 2026, Groq)

Both agents were run against a real model (`openai/gpt-oss-20b`, then `openai/gpt-oss-120b`)
through a local OpenAI-compatible proxy. Hackathon Scout produced a verified brief for
Cortensor Hackathon #5 (deadline 2026-12-19 08:59 WAT, $1,150 prize pool, verdict "maybe")
and saved it to `scout/shortlist.json`, but its final reply came back as prose instead of
the `ScoutReport` JSON. Issue Triage did not complete: the GitHub API rate limit, the Groq
daily token budget, and the model's trouble with the SDK's internal tool calls each stopped
a run. Full results, timings and new findings are in
[`BUILDING_BLOCKS.md`](BUILDING_BLOCKS.md).

Turn timeouts are env-configurable: `SCOUT_TIMEOUT_SECONDS` (default 300) and
`TRIAGE_TIMEOUT_SECONDS` (default 600). Raise them on metered backends, where rate-limit
pacing stretches one turn past 5 minutes.

## Building Blocks Tested / What We Learned

See [`BUILDING_BLOCKS.md`](BUILDING_BLOCKS.md) and [`WHAT_WE_LEARNED.md`](WHAT_WE_LEARNED.md).

## Repo layout

```text
scout/scout.py               Hackathon Scout agent + CLI
triage/triage.py             Issue Triage coordinator + duplicate checker + CLI
triage/fixtures/issues.json  Saved public issues for offline runs
tests/smoke_test.py          Offline end-to-end test against a scripted model
tests/repro_thread_order.py  Minimal repro for a thread-replay ordering issue (see findings)
requirements.txt, .env.example, LICENSE (MIT)
```

## Safety

- Triage never writes to GitHub: no token scopes beyond public read are needed.
- Every file write needs your approval (or an explicit `--yes`).
- No secrets are stored in the repo; `.env` and `.openminion/` are git-ignored.

# Building Blocks Tested

OpenMinion `0.1.25` from PyPI, Python 3.12, Linux, provider: Groq through a local
OpenAI-compatible proxy (`http://127.0.0.1:8123/v1`), model `openai/gpt-oss-20b`
(Scout runs 1–3, Triage live run, Triage fixture run 1); `openai/gpt-oss-120b` for the
two Triage fixture retries after the 20b daily token budget was exhausted,
dates tested: 2026-12-09

Legend: **Worked** · **Workaround** (worked, but needed a workaround) · **Failed** · **Observed** (seen in the offline harness, not yet confirmed with a real model)

Findings marked *(offline harness)* were reproduced through the real runtime with a
scripted OpenAI-compatible model (`tests/smoke_test.py`); only the model replies were
scripted. Items marked `[FILL]` need my live-model observations.

| Building block | Where we used it | Result | Notes |
|------------|------------|-------|--------------------|
| `Agent(...)` as context manager, `config_path=` | both agents | Worked | Clean lifecycle. Note: with `config_path` pointing at another folder, a ~3 MB `./.openminion/` data tree is still created in the working directory (Observed) |
| `@tool` with `min_scope="READ_ONLY"`, `idempotent=True` | `fetch_page`, `convert_deadline`, `list_shortlist`, `list_open_issues`, `get_issue`, `list_repo_labels` | Worked | Ran with no prompt. Arg schemas built from type hints and docstrings worked first time |
| Bare `@tool` (write) + `approval_callback(tool, args, approval_id) -> bool` | `save_to_shortlist`, `write_report` | Worked | Callback receives the exact arguments, so the user sees what will be written |
| Approval **denied** | both | Workaround | Turn ends with the text "Confirmation denied. The action was not run.", so an agent with `output_type` raises `AgentOutputValidationError` (tracked: #883). We catch it and print "Declined: nothing was written." |
| `output_type=` Pydantic model | `ScoutReport`, `TriageReport`, `DuplicateReport` | Workaround | Validation and JSON recovery work. The schema is **not** sent to the model (tracked: #853), so we put `model_json_schema()` in `instructions`. `result.text` keeps an `openminion: ` prefix (tracked: #567, #1022) |
| `Handoff(target, name, description)` | triage -> `duplicate_checker` | Workaround | Typed result comes back as `data.output`. The handoff tool is classed as a write, so it triggers the approval callback every time (tracked: #526, #774); we auto-approve `duplicate_check` only. The `openminion: ` prefix also leaks into the handoff tool's `content` |
| `session_id` | both | Workaround | On its own it does **not** continue a conversation: every run opens a new thread (docs: #1040/#1041; resume: #941) |
| `thread_id` on `run()` | Scout `--list` | Worked / Observed | Continuity works across processes when the saved `thread_id` is passed. But see finding F1: earlier tool calls are replayed **after** the earlier final answer |
| `timeout_seconds` | 300 s / 600 s | Workaround | 300 s was too short for Scout on Groq free tier: run 2 timed out at 300 s after saving the brief, because rate-limit pacing stretches one turn past 300 s. Both CLIs now read `SCOUT_TIMEOUT_SECONDS` / `TRIAGE_TIMEOUT_SECONDS` (defaults 300 / 600 unchanged). Scout run 3 used 900 s. Triage turns ended early on other errors, so its 600 s default was never the binding limit. |
| `ProviderError` | both CLIs | Worked | Missing key message is actionable: "Set providers.openai.api_key or export OPENAI_API_KEY" |
| `openminion config init`, `setup --list-providers` | setup | Worked | 20 presets incl. `cortensor-portal` |
| `openminion doctor --check-turn --json` | setup check | Workaround | Offline/scripted: 27 checks (23 ok / 4 warn), `agent.turn_smoke` ok. Live on Groq free tier: 27 checks (22 ok / 4 warn / 1 fail) — `agent.turn_smoke` FAILS with HTTP 413 because one decide request is ~8,200 tokens against the 8,000 TPM cap. Output is ~270 KB of JSON; the `summary` block is the useful part. Warns about inline API keys (good) |
| Memory / automatic fact extraction | implicit | (Observed) | Runs one extra model call per turn (tracked: #746) |
| Cortensor Portal | optional | Not tested | Not tested; no access. All live runs used Groq. | |

## Real model runs (fill in after recording)

| Run | Model | Wall time | `llm_calls` | `tool_calls` | Outcome |
|----------|------|-----|-----|-----|--------|
| Scout on DoraHacks 2418 | `openai/gpt-oss-20b` | ~300 s (run 2, timed out) / 165 s (run 3) | n/a, no result returned | n/a, no result returned | Brief saved to `scout/shortlist.json` and verified (run 2); run 3 produced a correct prose brief. Final `ScoutReport` JSON never produced (F2). ~15 model calls in run 2, ~12 in run 3 (proxy count). |
| Scout on a second hackathon | not run | | | | |
| Scout `--list` (same thread) | not run | | | | |
| Triage `--limit 8` | `openai/gpt-oss-20b` + `openai/gpt-oss-120b` | ~300 s (live) / ~700 s (fixture, 20b) / 64 s and 90 s (fixture, 120b) | n/a, no result returned | n/a, no result returned | 4 attempts, no report written. Live run blocked by GitHub API 403 rate limit (shared IP, 60/hr exhausted). Fixture runs blocked by the F4 canned reply (120b) and the Groq daily token budget (20b). See F6–F8. |
| Approval declined | not run live | | | | Offline harness only (smoke test). Live runs used `--yes` / auto-approve. |

## Findings

**F1 (new candidate, not found on the tracker as of 2026-12-09): a resumed thread replays earlier tool calls after the earlier final answer.**
On the second `run(..., thread_id=...)`, the model receives
`user -> assistant(final answer) -> assistant(tool_calls) -> tool -> user(new)` instead of
`user -> assistant(tool_calls) -> tool -> assistant(final answer) -> user(new)`.
Cause in 0.1.25: `with_replayed_tool_messages()` in
`openminion/modules/brain/loop/tools/transcript.py` (lines 57–68) appends all replayed
tool groups after the conversation messages (`[*_messages_from_context(context), *messages]`)
instead of placing each group in its turn. Repro: `python tests/repro_thread_order.py` (no key).
Impact: the model sees tool results that look like they arrived after it answered. With several
earlier turns, all their tool groups pile up at the end.

**F2 (candidate): built-in prompt contradicts `output_type`.** Every decide request carries
`[TOOL RESULT FORMAT] … Never expose raw JSON …` while our `output_type` needs a raw JSON
reply. Yes, on the live runs. Scout run 3 replied in Markdown prose instead of the
`ScoutReport` JSON (exit 2, `AgentOutputValidationError`), even though the brief content
was correct. The Triage closure judge wrote reasoning prose instead of the required
`submit_output` JSON (Groq `output_parse_failed`). The "Never expose raw JSON" instruction
won over the schema pasted in `instructions`.

**F3: cost per turn.** One Scout run made 10 model requests for 3 tool calls; triage 12–15.
The extras are memory fact extraction, the closure judge, and freshness/finalization
checks (tracked: #746, #635). The decide prompt also lists the whole built-in tool catalogue
under `enabled_tools`, though the agent can call only 4 tools (related: #619).

**F4: resumed thread + missing `task_update`.** On a resumed thread the first tool call must
carry a `task_update`; without it the turn ends `completed` with the canned text
"I could not safely update the task conditions…" (tracked: #719, #804).

Live (2026-12-09): the same canned reply ended three Triage turns on fresh threads (not
resumed), twice on `gpt-oss-120b` and once on `gpt-oss-20b` — the coordinator's first decide
call did not carry a `task_update`, so the turn ended `completed` with no report. F4 is not
limited to resumed threads.

**F5 (environment): proxies.** With `HTTP(S)_PROXY` set, a local `base_url` failed with
`AUTH_ERROR … HTTP 403` until `NO_PROXY=127.0.0.1,localhost` was set. The error names
authentication although the proxy caused it.

**Outside the SDK:** DoraHacks answers `405` to non-browser user agents (Scout sends a
browser-like UA); GitHub's `/issues` endpoint mixes in pull requests (Triage filters them);
unauthenticated GitHub allows 60 requests/hour per IP (use `GITHUB_TOKEN`).

**Live runs (2026-12-09, Groq): what broke or surprised us.** Scout run 1 died on the
Groq rate limit (`RATE_LIMITED`, exit 3). Scout run 2 saved the brief then timed out at the
300 s turn limit. Scout run 3 answered in prose instead of JSON (exit 2). Triage live run
ended "closure judgment unavailable; turn marked unverified and stopped" (exit 2) after the
GitHub API answered 403 rate limit exceeded. Triage fixture run on 20b died on the Groq
daily token budget (exit 3, `TIMEOUT` from the SDK while the proxy was pacing 429s).
Two Triage fixture runs on 120b ended with the F4 canned reply after ~5 model calls
(exit 2, 64 s and 90 s). No `run_id` was returned by any failed run, so none is recorded.

**F6 (environment): Groq free tier caps.** `gpt-oss-20b` and `gpt-oss-120b` are capped at
30 RPM, 1,000 RPD, 8,000 TPM and 200,000 TPD per model (separate budgets per model).
Groq counts prompt + `max_tokens` as the "Requested" figure for admission. The SDK's full
agent turn prompt is ~8,200 tokens, so `doctor --check-turn` fails with HTTP 413
("Request too large ... Limit 8000, Requested 9125"). Agent decide calls are ~4,100–4,600
tokens and fit, but back-to-back calls exhaust the 8,000 TPM window; the SDK does not
honour `retry-after`, so a pacing proxy is needed (ours waits the advertised time and
re-issues, up to 3 times, and refuses 429s with retry-after over 120 s). `max_tokens=512`
starved `gpt-oss-20b`: the model spends most of it on reasoning tokens, so tool-call JSON
came out truncated (Groq 400 "Failed to parse tool call arguments as JSON"); `max_tokens=2048`
fixed the truncation. The 20b daily budget (200,000) was exhausted by the repeated live runs
("TPD: Limit 200000, Used 198519, Requested 4976. Please try again in 25m9.84s"); the 120b
budget is separate and was fresh.

**F7 (candidate): the model cannot call `submit_output` correctly.** The SDK's internal
sub-calls (memory fact extraction, closure judge) pass a single tool, `submit_output`, whose
schema the model must guess. Both `gpt-oss-20b` and `gpt-oss-120b` omitted the required
`kind` property on items and invented `domain` values ("technology", "events", "software")
outside the enum (`general`, `finance`, `news`, `weather`, `regulation`, `shopping`, `sports`,
`other`). Groq returns 400 `tool_use_failed` every time. The SDK retries, burning time and
tokens. This hit every live run.

**F8 (candidate): the model calls tools that are not in the request.** On decide and sub-calls
the model tried `fetch_page`, `task_update`, `search`, `web.search` and `fetch` — none of them
in that request's `tools` array. Groq returns 400 `tool_use_failed`. This is F3 manifesting
live: the decide prompt lists the whole built-in tool catalogue under `enabled_tools`, so the
model believes those tools exist.

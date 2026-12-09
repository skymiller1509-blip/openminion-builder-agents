# Building Blocks Tested

OpenMinion `0.1.25` from PyPI, Python 3.12, Linux, provider: `[FILL: provider + model]`,
dates tested: `[FILL]`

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
| `timeout_seconds` | 300 s / 600 s | `[FILL]` | Set high for Cortensor Portal |
| `ProviderError` | both CLIs | Worked | Missing key message is actionable: "Set providers.openai.api_key or export OPENAI_API_KEY" |
| `openminion config init`, `setup --list-providers` | setup | Worked | 20 presets incl. `cortensor-portal` |
| `openminion doctor --check-turn --json` | setup check | Worked | 27 checks (23 ok / 4 warn), `agent.turn_smoke` ok. Output is ~270 KB of JSON; the `summary` block is the useful part. Warns about inline API keys (good) |
| Memory / automatic fact extraction | implicit | (Observed) | Runs one extra model call per turn (tracked: #746) |
| Cortensor Portal | optional | `[FILL: used / not used; latency; tool-call reliability]` | |

## Real model runs (fill in after recording)

| Run | Model | Wall time | `llm_calls` | `tool_calls` | Outcome |
|----------|------|-----|-----|-----|--------|
| Scout on DoraHacks 2418 | `[FILL]` | `[FILL]` | `[FILL]` | `[FILL]` | `[FILL]` |
| Scout on a second hackathon | `[FILL]` | | | | |
| Scout `--list` (same thread) | `[FILL]` | | | | |
| Triage `--limit 8` | `[FILL]` | | | | |
| Approval declined | `[FILL]` | | | | |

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
reply. `[FILL: did your model ever wrap or refuse JSON because of this?]`

**F3: cost per turn.** One Scout run made 10 model requests for 3 tool calls; triage 12–15.
The extras are memory fact extraction, the closure judge, and freshness/finalization
checks (tracked: #746, #635). The decide prompt also lists the whole built-in tool catalogue
under `enabled_tools`, though the agent can call only 4 tools (related: #619).

**F4: resumed thread + missing `task_update`.** On a resumed thread the first tool call must
carry a `task_update`; without it the turn ends `completed` with the canned text
"I could not safely update the task conditions…" (tracked: #719, #804).

**F5 (environment): proxies.** With `HTTP(S)_PROXY` set, a local `base_url` failed with
`AUTH_ERROR … HTTP 403` until `NO_PROXY=127.0.0.1,localhost` was set. The error names
authentication although the proxy caused it.

**Outside the SDK:** DoraHacks answers `405` to non-browser user agents (Scout sends a
browser-like UA); GitHub's `/issues` endpoint mixes in pull requests (Triage filters them);
unauthenticated GitHub allows 60 requests/hour per IP (use `GITHUB_TOKEN`).

`[FILL: anything that broke or surprised you on the live runs — exact error text, run_id]`

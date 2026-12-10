# What We Learned

Building two small agents on OpenMinion 0.1 showed that the core loop is solid: tools,
approvals, typed output and delegation all work as building blocks. Most of the friction
came from three places: what the model is told, what a "session" means, and how many model
calls one turn costs. Each item below says what to change.

## Actionable feedback for OpenMinion

1. **Send the `output_type` schema to the model, and strip the agent-name prefix before
   validation.** Every structured agent we wrote had to paste `model_json_schema()` into
   its instructions. One line in `Agent._build_payload` would remove that boilerplate and
   most validation failures (#853, #567, #1022).
2. **Make declines a typed outcome.** A declined approval should give
   `run_state="declined"` (or raise a `ToolDeclinedError`) instead of a text reply that then
   fails `output_type` validation (#883). Approval is the feature that makes agents safe to
   hand to non-developers, so its "no" path should be first-class.
3. **Let `Handoff` carry its own approval policy.** Delegating to a peer agent with no tools
   is not a write, but it prompts like one. A `Handoff(..., requires_approval=False)` flag,
   or treating handoffs to tool-less targets as read-only, would fix this (#526, #774).
4. **Fix replay order on resumed threads.** Tool groups from earlier turns should be placed
   inside their own turn, not appended after the last answer (finding F1, with a repro script).
5. **Make "continue this conversation" one argument.** `session_id` reads like memory but
   starts a new thread on every run. Either resume the latest thread by default, or rename
   and document it as a grouping key and add `resume=True` (#941).
6. **Show the cost of a turn.** `stats.llm_calls` was 10 for a 3-tool run. Breaking it down
   by purpose (decide / memory extraction / closure judge / freshness) in `AgentRunResult.stats`,
   plus a documented "lean mode" for small agents, would let builders on metered or slow
   backends (e.g. Cortensor Portal) budget turns (#746, #635).
7. **Keep the system prompt consistent with the agent.** Drop "Never expose raw JSON" when
   `output_type` is set, and list only the tools the agent can call under `enabled_tools` (#619).
8. **`doctor --json`: offer a short mode.** `--summary` with just `summary` and non-ok checks
   would make it usable in CI and bug reports (the full output is ~270 KB).
9. **Name the proxy when it is the proxy.** An HTTP 403 from a corporate or sandbox proxy is
   reported as `AUTH_ERROR`; mentioning `HTTP(S)_PROXY` / `NO_PROXY` in the hint would save time.
10. **Give each run a fresh thread unless resuming is the point.** A `session_id` reuses one
    thread, so a failed run's context piles into the next run's prompt until it exceeds the
    provider's token cap (finding F9: 13 messages, 413 on Groq free tier). Add a `--new-thread`
    flag to every CLI, or resume only on explicit request.
11. **Make the turn time budget visible and settable.** The CLI timeout is not the turn limit:
    the brain's `max_elapsed_ms` stops a turn at 300 s no matter what `timeout_seconds` says
    (finding F10). Surface it in `doctor` output and let a run raise it, or a slow backend can
    never finish a write before the turn is cut off.

## What we would tell the next builder

- Start every agent with `openminion doctor --check-turn --json` and keep the key in an env var.
- Declare every lookup `@tool(min_scope="READ_ONLY", idempotent=True)`; leave writes bare so
  the user approves them; always pass an `approval_callback`.
- Put the JSON schema in `instructions` and catch `AgentOutputValidationError`.
- Save `result.thread_id` if you want the next run to remember this one.
- Build an offline harness early (a scripted OpenAI-compatible server on localhost); it made
  every finding above reproducible without spending model credits.

## About Cortensor builder workflows

Not tested; no access. All live runs on 2026-12-09 used Groq (`openai/gpt-oss-20b`, then
`openai/gpt-oss-120b` after the 20b daily token budget ran out), not Cortensor Portal.
What the Groq runs did show about metered backends: a turn makes 10–15 model calls and the
SDK does not pace itself, so an 8,000 tokens-per-minute cap stretches one turn past 5 minutes
and a 300 s turn timeout is too short; budget the turn in minutes, not seconds, and expect
the model's tool calls to need a generous `max_tokens` (512 starved the reasoning model and
truncated its JSON, 2048 worked).

Retry on 2026-12-10: the 20b daily budget had reset and a vault-surrogate GitHub token
raised the API limit to 5,000/hr. Issue Triage still did not complete cleanly, but a
fresh-session fixture run finally wrote a real report (`triage/reports/triage_2026-12-10.md`,
issues #1055 and #1054, verified against the fixture and the SDK source) — after the
turn's 300 s inner budget expired, so the typed result never came back. The two things
that unblocked it were a fresh session (finding F9) and accepting that the report file,
not the typed reply, is the deliverable on a metered backend.

Next I would build a single-tool agent with no Handoff and no memory extraction, to see
whether the SDK's core decide loop works cleanly on a metered backend before adding back
the parts that kept failing live.

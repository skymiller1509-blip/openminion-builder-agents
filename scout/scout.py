"""Hackathon Scout: one URL in, a structured go/no-go brief out.

Built on the OpenMinion 0.1 Python SDK (Agent, @tool, output_type, approvals,
session_id). Usage:

    python scout.py https://dorahacks.io/hackathon/2418/detail --tz Africa/Lagos
    python scout.py --list
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field

from openminion import Agent, AgentOutputValidationError, ProviderError, tool

HERE = Path(__file__).resolve().parent
SHORTLIST = Path(os.getenv("SCOUT_SHORTLIST", HERE / "shortlist.json"))
STATE = Path(os.getenv("SCOUT_STATE", HERE / ".scout_state.json"))  # thread id between runs
MAX_PAGE_CHARS = int(os.getenv("SCOUT_MAX_PAGE_CHARS", "12000"))
# Turn timeout: 300 s is the default. Metered backends (Groq free tier, Cortensor
# Portal) need longer because rate-limit pacing stretches one turn past 300 s.
TURN_TIMEOUT_SECONDS = int(os.getenv("SCOUT_TIMEOUT_SECONDS", "300"))
# Some hackathon sites (e.g. DoraHacks) answer 405 to non-browser user agents.
USER_AGENT = os.getenv("SCOUT_USER_AGENT", "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/131.0 Safari/537.36 hackathon-scout/0.1")


# ---------------------------------------------------------------- output schema
class JudgingCriterion(BaseModel):
    criterion: str
    weight: str = Field(description="e.g. '25%' or 'unspecified'")


class ScoutReport(BaseModel):
    name: str
    url: str
    prize_pool: str = Field(description="total prize pool as written, or 'unknown'")
    deadline_original: str = Field(description="deadline exactly as the page states it")
    deadline_local: str = Field(description="deadline converted with convert_deadline, or 'unknown'")
    days_left: float | None = None
    requirements: list[str]
    judging: list[JudgingCriterion]
    verdict: Literal["go", "no-go", "maybe"]
    reasons: list[str] = Field(description="2-5 short reasons behind the verdict")
    saved_to_shortlist: bool = False


# ------------------------------------------------------------------------ tools
def _html_to_text(raw: str) -> str:
    raw = re.sub(r"(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", raw)
    raw = re.sub(r"(?i)<br\s*/?>|</(p|div|li|h[1-6]|tr)>", "\n", raw)
    text = html.unescape(re.sub(r"(?s)<[^>]+>", " ", raw))
    lines = (re.sub(r"[ \t\r\f\v]+", " ", line).strip() for line in text.splitlines())
    return "\n".join(line for line in lines if line)


@tool(min_scope="READ_ONLY", idempotent=True)
def fetch_page(url: str) -> str:
    """Fetch a public web page and return its readable text (truncated)."""
    if not url.startswith(("http://", "https://")):
        return "ERROR: url must start with http:// or https://"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            charset = resp.headers.get_content_charset() or "utf-8"
            body = resp.read(2_000_000).decode(charset, errors="replace")
    except Exception as exc:  # noqa: BLE001 - surface any network error to the model
        return f"ERROR fetching {url}: {type(exc).__name__}: {exc}"
    text = _html_to_text(body)
    if len(text) < 200:
        text += "\n[NOTE: very little text; the page may render with JavaScript.]"
    return text[:MAX_PAGE_CHARS]


@tool(min_scope="READ_ONLY", idempotent=True)
def convert_deadline(iso_datetime: str, source_tz: str, target_tz: str) -> str:
    """Convert an ISO-8601 datetime from source_tz (IANA name, or 'UTC') to
    target_tz and report days left from now. Example iso_datetime: 2026-12-19T07:59."""
    try:
        dt = datetime.fromisoformat(iso_datetime.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=ZoneInfo(source_tz))
        local = dt.astimezone(ZoneInfo(target_tz))
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": f"{type(exc).__name__}: {exc}"})
    days_left = (dt - datetime.now(timezone.utc)).total_seconds() / 86400
    return json.dumps({
        "utc": dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "local": local.strftime(f"%Y-%m-%d %H:%M {local.tzname()} ({target_tz})"),
        "days_left": round(days_left, 1),
    })


@tool  # bare @tool = local write -> the action policy asks for approval first
def save_to_shortlist(name: str, url: str, deadline_local: str, verdict: str, summary: str) -> str:
    """Save (or update) one hackathon in the local JSON shortlist."""
    items = json.loads(SHORTLIST.read_text()) if SHORTLIST.exists() else []
    items = [i for i in items if i.get("url") != url]
    items.append({"name": name, "url": url, "deadline_local": deadline_local,
                  "verdict": verdict, "summary": summary,
                  "saved_at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
    SHORTLIST.write_text(json.dumps(items, indent=2))
    return f"saved '{name}' ({len(items)} item(s) in {SHORTLIST.name})"


@tool(min_scope="READ_ONLY", idempotent=True)
def list_shortlist() -> str:
    """Return the saved hackathon shortlist as JSON."""
    return SHORTLIST.read_text() if SHORTLIST.exists() else "[]"


# ------------------------------------------------------------------------ agent
INSTRUCTIONS = f"""You are Hackathon Scout. You help a solo builder decide fast
whether a hackathon is worth entering.

Workflow for a URL:
1. Call fetch_page(url). Use only facts from the page; write 'unknown' when absent.
2. If a deadline is stated, call convert_deadline with it (ISO form) and the
   user's timezone. Never convert times in your head.
3. Decide go / no-go / maybe for ONE person with about 10 focused hours.
   Weigh days left, prize size versus effort, clarity of rules, and fit.
4. Call save_to_shortlist once with the result (the user approves it).
   Set saved_to_shortlist to true only if the tool reported success.
5. Reply with ONLY one JSON object that matches this JSON Schema, no prose,
   no code fences:
{json.dumps(ScoutReport.model_json_schema())}
"""


def ask_approval(tool_name: str, args: dict, approval_id: str) -> bool:
    """approval_callback(tool_name, args, approval_id) -> bool (SDK signature)."""
    if os.getenv("SCOUT_AUTO_APPROVE") == "1":
        print(f"[auto-approved] {tool_name}")
        return True
    shown = {k: v for k, v in args.items() if k != "task_update"}
    print(f"\nApproval needed: {tool_name}\n{json.dumps(shown, indent=2)[:800]}")
    return input("Allow? [y/N] ").strip().lower() in {"y", "yes"}


def strip_agent_prefix(text: str) -> str:
    # The runtime prefixes replies with "<config agent name>: " (see findings).
    return re.sub(r"^[\w.-]+:\s", "", text, count=1)


def main() -> int:
    p = argparse.ArgumentParser(description="Hackathon Scout (OpenMinion SDK)")
    p.add_argument("url", nargs="?", help="hackathon page URL")
    p.add_argument("--tz", default="UTC", help="IANA timezone, e.g. Africa/Lagos")
    p.add_argument("--list", action="store_true", help="summarise the saved shortlist")
    p.add_argument("--session", default="hackathon-scout", help="session id (memory across runs)")
    p.add_argument("--config", default=os.getenv("OPENMINION_CONFIG", ".openminion/agents.json"))
    p.add_argument("--yes", action="store_true", help="auto-approve the shortlist write")
    p.add_argument("--new-thread", action="store_true", help="forget earlier runs and start fresh")
    a = p.parse_args()
    if not a.url and not a.list:
        p.error("give a URL or --list")
    if a.yes:
        os.environ["SCOUT_AUTO_APPROVE"] = "1"
    ZoneInfo(a.tz)  # fail fast on a bad timezone name

    tools = [fetch_page, convert_deadline, save_to_shortlist, list_shortlist]
    if a.list:
        agent = Agent(name="scout", instructions="You are Hackathon Scout. Call list_shortlist "
                      "and summarise each saved hackathon in one line: name, local deadline, "
                      "verdict. Mention anything you remember from earlier runs in this session.",
                      tools=[list_shortlist], config_path=a.config, session_id=a.session)
        msg = "What is on my shortlist?"
    else:
        agent = Agent(name="scout", instructions=INSTRUCTIONS, output_type=ScoutReport,
                      tools=tools, config_path=a.config, session_id=a.session)
        msg = f"Scout this hackathon: {a.url}\nMy timezone: {a.tz}"

    # session_id alone starts a fresh thread on every run; passing the previous
    # thread_id is what carries the conversation across runs (see findings).
    state = json.loads(STATE.read_text()) if STATE.exists() and not a.new_thread else {}
    thread_id = state.get(a.session)
    try:
        with agent:
            result = agent.run(msg, thread_id=thread_id, timeout_seconds=TURN_TIMEOUT_SECONDS,
                               approval_callback=ask_approval)
    except AgentOutputValidationError as exc:
        if "denied" in exc.raw_text.lower():  # a declined approval ends the turn early
            print("Declined: nothing was written. " + strip_agent_prefix(exc.raw_text))
            return 0
        print("Model reply did not match ScoutReport:\n", exc.raw_text[:2000], file=sys.stderr)
        return 2
    except ProviderError as exc:
        print(f"Provider error: {exc}\nRun: openminion doctor --check-turn --json", file=sys.stderr)
        return 3

    if result.thread_id:
        state[a.session] = result.thread_id
        STATE.write_text(json.dumps(state, indent=2))
    if a.list:
        print(strip_agent_prefix(result.text))
    else:
        print(result.output.model_dump_json(indent=2))
    print(f"\n[run {result.run_id} | state {result.run_state} | session {result.session_id} | "
          f"thread {result.thread_id} | llm_calls {result.stats.get('llm_calls')} | "
          f"tool_calls {result.stats.get('tool_calls')}]",
          file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())

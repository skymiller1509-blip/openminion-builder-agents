"""Issue Triage for openminion/openminion (read-only; never posts to GitHub).

A coordinator agent reads recent open issues through read-only tools, hands the
duplicate check to a second agent (Handoff), and writes a Markdown report
through a write tool that needs your approval. Usage:

    python triage.py --limit 8
    python triage.py --issue 1055          # triage one issue
    TRIAGE_FIXTURE=fixtures/issues.json python triage.py   # offline, no GitHub calls
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from openminion import Agent, AgentOutputValidationError, Handoff, ProviderError, tool

HERE = Path(__file__).resolve().parent
REPO = os.getenv("TRIAGE_REPO", "openminion/openminion")
# Turn timeout: 600 s is the default. Metered backends (Groq free tier, Cortensor
# Portal) need longer because rate-limit pacing stretches one turn past 600 s.
TURN_TIMEOUT_SECONDS = int(os.getenv("TRIAGE_TIMEOUT_SECONDS", "600"))
API = f"https://api.github.com/repos/{REPO}"
REPORTS = HERE / "reports"
BODY_CHARS = 1500


# ---------------------------------------------------------------- output schema
class IssueTriage(BaseModel):
    number: int
    title: str
    url: str
    type: Literal["bug", "feature", "docs", "question"]
    area: str = Field(description="e.g. sdk, runtime, config, tools, docs, cli")
    severity: Literal["critical", "high", "medium", "low"]
    likely_duplicates: list[int] = Field(default_factory=list)
    missing_repro_info: list[str] = Field(default_factory=list)
    suggested_labels: list[str]
    draft_comment: str = Field(description="2-5 sentence maintainer reply; never posted")


class TriageReport(BaseModel):
    repo: str
    issues: list[IssueTriage]
    report_path: str = Field(description="path returned by write_report, or '' if not written")


class DuplicateGroup(BaseModel):
    issues: list[int]
    reason: str


class DuplicateReport(BaseModel):
    groups: list[DuplicateGroup]


# --------------------------------------------------------------- GitHub (read)
def _gh(path: str) -> object:
    req = urllib.request.Request(API + path, headers={
        "Accept": "application/vnd.github+json", "User-Agent": "openminion-issue-triage/0.1"})
    if os.getenv("GITHUB_TOKEN"):
        req.add_header("Authorization", f"Bearer {os.environ['GITHUB_TOKEN']}")
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _fixture() -> list[dict] | None:
    path = os.getenv("TRIAGE_FIXTURE")
    return json.loads(Path(path).read_text()) if path else None


def _slim(issue: dict, body_chars: int) -> dict:
    return {"number": issue["number"], "title": issue["title"], "url": issue["html_url"],
            "author": issue["user"]["login"], "created_at": issue["created_at"],
            "labels": [lbl["name"] for lbl in issue.get("labels", [])],
            "comments": issue.get("comments", 0),
            "body": (issue.get("body") or "")[:body_chars]}


@tool(min_scope="READ_ONLY", idempotent=True)
def list_open_issues(limit: int = 8) -> str:
    """List the most recent open issues (pull requests excluded) as JSON."""
    limit = max(1, min(int(limit), 20))
    try:
        raw = _fixture()
        if raw is None:
            raw = []
            for page in (1, 2, 3):  # the issues endpoint mixes in PRs; skip them
                raw += _gh(f"/issues?state=open&per_page=50&page={page}")
                if sum("pull_request" not in i for i in raw) >= limit:
                    break
        issues = [i for i in raw if "pull_request" not in i][:limit]
        return json.dumps([_slim(i, 400) for i in issues])
    except urllib.error.HTTPError as exc:
        hint = " (rate limited: set GITHUB_TOKEN)" if exc.code in (403, 429) else ""
        return f"ERROR: GitHub API {exc.code}{hint}"
    except Exception as exc:  # noqa: BLE001
        return f"ERROR: {type(exc).__name__}: {exc}"


@tool(min_scope="READ_ONLY", idempotent=True)
def get_issue(number: int) -> str:
    """Fetch one issue with a longer body excerpt as JSON."""
    try:
        raw = _fixture()
        if raw is not None:
            match = [i for i in raw if i["number"] == int(number)]
            return json.dumps(_slim(match[0], BODY_CHARS)) if match else "ERROR: not in fixture"
        return json.dumps(_slim(_gh(f"/issues/{int(number)}"), BODY_CHARS))
    except urllib.error.HTTPError as exc:
        return f"ERROR: GitHub API {exc.code}"
    except Exception as exc:  # noqa: BLE001
        return f"ERROR: {type(exc).__name__}: {exc}"


@tool(min_scope="READ_ONLY", idempotent=True)
def list_repo_labels() -> str:
    """List label names that already exist in the repository."""
    try:
        raw = _fixture()
        if raw is not None:
            return json.dumps(sorted({lbl["name"] for i in raw for lbl in i.get("labels", [])}))
        return json.dumps([lbl["name"] for lbl in _gh("/labels?per_page=100")])
    except Exception as exc:  # noqa: BLE001
        return f"ERROR: {type(exc).__name__}: {exc}"


# ----------------------------------------------------------------- local write
@tool  # bare @tool = write -> confirmed through approval_callback before it runs
def write_report(filename: str, markdown: str) -> str:
    """Write the Markdown triage report to the local reports/ folder."""
    safe = re.sub(r"[^A-Za-z0-9._-]", "-", Path(filename).name) or "triage.md"
    if not safe.endswith(".md"):
        safe += ".md"
    REPORTS.mkdir(exist_ok=True)
    path = REPORTS / safe
    path.write_text(markdown, encoding="utf-8")
    return f"wrote {path.relative_to(HERE)} ({len(markdown)} chars)"


# ---------------------------------------------------------------------- agents
DUP_INSTRUCTIONS = f"""You are a duplicate checker for GitHub issues.
You receive a JSON list of issues (number, title, short body). Group issues that
describe the same underlying problem or request. Only group when you are fairly
sure; an empty list is a fine answer. Reply with ONLY one JSON object matching:
{json.dumps(DuplicateReport.model_json_schema())}"""

COORD_INSTRUCTIONS = f"""You are an issue triage assistant for the {REPO} maintainers.
You only read GitHub and write a local file. You never post anything.

Workflow:
1. Call list_open_issues (or get_issue for a single number) and list_repo_labels.
   Call get_issue for any issue whose excerpt is too short to judge.
2. Call duplicate_check ONCE with a JSON list of {{number, title, body excerpt}}
   for all fetched issues. Use its groups for likely_duplicates.
3. For each issue decide type, area, severity, missing repro info (version, OS,
   minimal example, expected vs actual, logs), suggested labels (prefer existing
   repo labels) and a short, kind draft maintainer comment.
4. Call write_report once with filename 'triage-YYYYMMDD.md' and a Markdown
   report: a summary table (number, title, type, area, severity, labels), then
   one section per issue with duplicates, missing info and the draft comment.
5. Reply with ONLY one JSON object, no prose, matching:
{json.dumps(TriageReport.model_json_schema())}"""


def approve(tool_name: str, args: dict, approval_id: str) -> bool:
    """SDK approval_callback(tool_name, args, approval_id) -> bool."""
    if tool_name == "duplicate_check":  # handoff tools are WRITE_SAFE, so they ask too
        print("[approved] handoff -> duplicate checker")
        return True
    if os.getenv("TRIAGE_AUTO_APPROVE") == "1":
        print(f"[auto-approved] {tool_name}")
        return True
    preview = {k: (v[:300] + "...") if isinstance(v, str) and len(v) > 300 else v
               for k, v in args.items() if k != "task_update"}
    print(f"\nApproval needed: {tool_name}\n{json.dumps(preview, indent=2)}")
    return input("Allow? [y/N] ").strip().lower() in {"y", "yes"}


def strip_agent_prefix(text: str) -> str:
    # The runtime prefixes replies with "<config agent name>: " (see findings).
    return re.sub(r"^[\w.-]+:\s", "", text, count=1)


def main() -> int:
    p = argparse.ArgumentParser(description="OpenMinion issue triage (read-only)")
    p.add_argument("--limit", type=int, default=8)
    p.add_argument("--issue", type=int, help="triage a single issue number")
    p.add_argument("--config", default=os.getenv("OPENMINION_CONFIG", ".openminion/agents.json"))
    p.add_argument("--yes", action="store_true", help="auto-approve the report write")
    a = p.parse_args()
    if a.yes:
        os.environ["TRIAGE_AUTO_APPROVE"] = "1"

    dup_checker = Agent(name="duplicate_checker", instructions=DUP_INSTRUCTIONS,
                        output_type=DuplicateReport, tools=[], config_path=a.config)
    coordinator = Agent(
        name="triage", instructions=COORD_INSTRUCTIONS, output_type=TriageReport,
        tools=[list_open_issues, get_issue, list_repo_labels, write_report],
        handoffs=[Handoff(dup_checker, name="duplicate_check",
                          description="Find likely duplicate issues in a JSON list of issues.")],
        config_path=a.config, session_id="issue-triage")
    today = datetime.now(timezone.utc).strftime("%Y%m%d")
    ask = (f"Triage issue #{a.issue} in {REPO}." if a.issue
           else f"Triage the {a.limit} most recent open issues in {REPO}.")
    try:
        with coordinator, dup_checker:
            result = coordinator.run(f"{ask} Today is {today} (UTC).", timeout_seconds=TURN_TIMEOUT_SECONDS,
                                     approval_callback=approve)
    except AgentOutputValidationError as exc:
        if "denied" in exc.raw_text.lower():  # a declined approval ends the turn early
            print("Declined: nothing was written. " + strip_agent_prefix(exc.raw_text))
            return 0
        print("Reply did not match TriageReport:\n", exc.raw_text[:2000], file=sys.stderr)
        return 2
    except ProviderError as exc:
        print(f"Provider error: {exc}\nRun: openminion doctor --check-turn --json", file=sys.stderr)
        return 3

    report = result.output
    for it in report.issues:
        dups = f" dup-of {it.likely_duplicates}" if it.likely_duplicates else ""
        print(f"#{it.number:<5} {it.type:<8} {it.severity:<8} {it.area:<10} "
              f"{', '.join(it.suggested_labels)}{dups}\n       {it.title[:90]}")
    print(f"\nReport: {report.report_path or '(not written)'}")
    print(f"[run {result.run_id} | state {result.run_state} | llm_calls "
          f"{result.stats.get('llm_calls')} | tool_calls {result.stats.get('tool_calls')}]",
          file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())

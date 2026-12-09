"""Offline smoke test: runs both agents end to end against a scripted,
OpenAI-compatible mock model on 127.0.0.1. No API key, no GitHub calls.

It exercises the real OpenMinion runtime (tool calls, approvals, handoff,
output_type validation); only the model replies are scripted.

    python tests/smoke_test.py
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _call(name: str, args: dict) -> dict:
    return {"role": "assistant", "content": None, "tool_calls": [{
        "id": f"call_{name}", "type": "function",
        "function": {"name": name, "arguments": json.dumps(args)}}]}


def _say(obj: object) -> dict:
    return {"role": "assistant", "content": obj if isinstance(obj, str) else json.dumps(obj)}


def _with_task_update(req: dict, msg: dict) -> dict:
    """On a resumed thread the runtime expects a task_update on the first tool
    call (see findings); a real model adds it from the tool schema."""
    text = "\n".join(str(m.get("content") or "") for m in req["messages"] if m["role"] == "user")
    match = re.search(r'CURRENT TASK \(.*?"revision":\s*(\d+)', text, re.S)
    if not match or not msg.get("tool_calls"):
        return msg
    if any(m.get("tool_calls") for m in req["messages"][-3:]):  # already mid-turn
        return msg
    quote = req["messages"][-1]["content"]
    fn = msg["tool_calls"][0]["function"]
    args = json.loads(fn["arguments"])
    args["task_update"] = {"operation": "replace", "expected_revision": int(match.group(1)),
                           "user_quote": quote, "objective": quote}
    fn["arguments"] = json.dumps(args)
    return msg


def decide(req: dict) -> dict:
    """Scripted model: next tool call by what has already been called."""
    tools = [t["function"]["name"] for t in req.get("tools", [])]
    done = [tc["function"]["name"] for m in req["messages"] for tc in (m.get("tool_calls") or [])]
    last_tool = next((str(m.get("content")) for m in reversed(req["messages"]) if m["role"] == "tool"), "")
    if tools == ["submit_output"]:  # runtime-internal structured calls
        title = req["tools"][0]["function"]["parameters"].get("title")
        if title == "ClosureJudgment":
            return _call("submit_output", {"satisfied": True, "next_action": "close", "reason": "done"})
        return _call("submit_output", {"items": []} if title == "UserMessageCandidateReport" else {})
    if "fetch_page" in tools:  # Hackathon Scout
        for name, args in (("fetch_page", {"url": "https://example.com/"}),
                           ("convert_deadline", {"iso_datetime": "2026-12-19T07:59", "source_tz": "UTC",
                                                 "target_tz": "Africa/Lagos"}),
                           ("save_to_shortlist", {"name": "Example Hack", "url": "https://example.com/",
                                                  "deadline_local": "2026-12-19 08:59 WAT", "verdict": "go",
                                                  "summary": "smoke"})):
            if name not in done:
                return _call(name, args)
        return _say({"name": "Example Hack", "url": "https://example.com/", "prize_pool": "unknown",
                     "deadline_original": "2026/12/19 07:59 UTC", "deadline_local": "2026-12-19 08:59 WAT",
                     "days_left": 9.5, "requirements": ["demo video"],
                     "judging": [{"criterion": "working", "weight": "25%"}], "verdict": "go",
                     "reasons": ["smoke"], "saved_to_shortlist": "saved" in last_tool})
    if tools == ["list_shortlist"]:
        return _say("Shortlist: " + last_tool[:120]) if "list_shortlist" in done else _call("list_shortlist", {})
    if "duplicate_check" in tools:  # Issue Triage coordinator
        for name, args in (("list_open_issues", {"limit": 5}), ("list_repo_labels", {}),
                           ("duplicate_check", {"message": "[{\"number\":1055},{\"number\":1054}]"}),
                           ("write_report", {"filename": "triage-smoke.md", "markdown": "# Triage\n"})):
            if name not in done:
                return _call(name, args)
        issue = {"title": "t", "type": "bug", "area": "config", "severity": "medium",
                 "suggested_labels": ["bug"], "draft_comment": "Thanks!"}
        return _say({"repo": "openminion/openminion", "report_path": "reports/triage-smoke.md",
                     "issues": [dict(issue, number=n, url=f"https://github.com/openminion/openminion/issues/{n}")
                                for n in (1055, 1054)]})
    if "duplicate checker" in json.dumps(req["messages"]):
        return _say({"groups": []})
    return _say("unscripted request")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # quiet
        pass

    def _send(self, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._send({"data": [{"id": "mock-model", "object": "model"}]})

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        msg = _with_task_update(req, decide(req))
        if os.getenv("SMOKE_LOG"):
            with open(os.environ["SMOKE_LOG"], "a") as fh:
                fh.write(json.dumps({"req": req, "resp": msg}) + "\n")
        self._send({"id": "cmpl-mock", "object": "chat.completion", "created": 0, "model": "mock-model",
                    "choices": [{"index": 0, "message": msg,
                                 "finish_reason": "tool_calls" if msg.get("tool_calls") else "stop"}],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}})


def main() -> int:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    work = Path(tempfile.mkdtemp(prefix="om-smoke-"))
    env = dict(os.environ, OPENAI_API_KEY="sk-mock", NO_PROXY="127.0.0.1,localhost",
               no_proxy="127.0.0.1,localhost", TRIAGE_FIXTURE=str(ROOT / "triage/fixtures/issues.json"),
               SCOUT_SHORTLIST=str(work / "shortlist.json"), SCOUT_STATE=str(work / "state.json"))
    subprocess.run(["openminion", "config", "init", "--provider", "openai"], cwd=work, env=env,
                   check=True, capture_output=True)
    cfg_path = work / ".openminion" / "agents.json"
    cfg = json.loads(cfg_path.read_text())
    cfg["providers"]["openai"].update(base_url=f"http://127.0.0.1:{port}/v1", model="mock-model")
    cfg_path.write_text(json.dumps(cfg, indent=2))

    scout_py, triage_py = str(ROOT / "scout/scout.py"), str(ROOT / "triage/triage.py")
    runs = [("scout", [sys.executable, scout_py, "https://example.com/", "--tz", "Africa/Lagos",
                       "--yes", "--new-thread", "--config", str(cfg_path)], '"verdict": "go"'),
            ("scout --list", [sys.executable, scout_py, "--list", "--config", str(cfg_path)], "Shortlist"),
            ("triage", [sys.executable, triage_py, "--yes", "--config", str(cfg_path)], "Report: reports/")]
    failed = 0
    for label, cmd, expect in runs:
        # run from the temp dir so runtime state lands there, not in the repo
        proc = subprocess.run(cmd, cwd=work, env=env, capture_output=True, text=True, timeout=300)
        ok = proc.returncode == 0 and expect in proc.stdout
        failed += not ok
        print(f"[{'PASS' if ok else 'FAIL'}] {label}  (exit {proc.returncode})")
        if not ok:
            print(proc.stdout[-1500:], proc.stderr[-1500:])
    (ROOT / "triage/reports/triage-smoke.md").unlink(missing_ok=True)
    server.shutdown()
    shutil.rmtree(work, ignore_errors=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

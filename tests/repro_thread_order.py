"""Repro candidate: on a resumed thread, the previous turn's final assistant
reply is replayed BEFORE that turn's tool-call / tool-result messages.

Offline: scripted OpenAI-compatible model on 127.0.0.1, no key needed.
    python tests/repro_thread_order.py
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import smoke_test  # noqa: E402  (reuses the scripted mock server)

from openminion import Agent, tool  # noqa: E402

SEEN: list[dict] = []
_runtime_internal = smoke_test.decide  # answers the runtime's own submit_output calls


def decide(req):
    names = [t["function"]["name"] for t in req.get("tools", [])]
    if names == ["submit_output"]:
        return _runtime_internal(req)
    SEEN.append(req)
    called = any(m.get("tool_calls") for m in req["messages"])
    if "second question" in json.dumps(req["messages"][-1:]):
        return smoke_test._say("TURN-2 ANSWER")
    return smoke_test._say("TURN-1 FINAL ANSWER") if called else smoke_test._call("lookup", {"q": "x"})


@tool(min_scope="READ_ONLY", idempotent=True)
def lookup(q: str) -> str:
    """Look something up."""
    return "TOOL RESULT"


smoke_test.decide = decide
server = ThreadingHTTPServer(("127.0.0.1", 0), smoke_test.Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
work = Path(tempfile.mkdtemp(prefix="om-repro-"))
os.environ.update(OPENAI_API_KEY="sk-mock", NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
subprocess.run(["openminion", "config", "init", "--provider", "openai"], cwd=work, check=True, capture_output=True)
cfg = work / ".openminion" / "agents.json"
data = json.loads(cfg.read_text())
data["providers"]["openai"].update(base_url=f"http://127.0.0.1:{server.server_address[1]}/v1", model="mock")
cfg.write_text(json.dumps(data))
os.chdir(work)  # keep runtime state out of the repo

with Agent(instructions="Use lookup, then answer.", tools=[lookup], config_path=str(cfg),
           session_id="order-repro") as agent:
    first = agent.run("first question")
    agent.run("second question", thread_id=first.thread_id)

resumed = [r for r in SEEN if "second question" in json.dumps(r["messages"])][0]
print("Messages replayed for turn 2 (system omitted):")
for m in resumed["messages"]:
    if m["role"] == "system":
        continue
    label = "tool_calls" if m.get("tool_calls") else str(m.get("content"))[:40].replace("\n", " ")
    print(f"  {m['role']:<9} {label}")
print("\nExpected: user, assistant(tool_calls), tool, assistant(TURN-1 FINAL ANSWER), ... user(second question)")
server.shutdown()

"""Stands in for Ollama in the harness demos, with the same scripted replies every time.

It answers a question about the inventory on web-01: it lists the agents, reads the file through
the one it finds, which needs an approval, and then says what is in it. The harness, the server
and the agent are real, and so are the results that the harness shows.
"""

import http.server
import json
import re
import time

PORT = 11434
# As long as a model could plausibly take, so that a viewer can follow.
THINKING_TIME = 1.2
AGENT_ID = re.compile(r'"agent_id":\s*"([0-9a-f-]{36})"')
ANSWER = """The inventory on **web-01** lists two hosts:

- **web-01**, a web server at `10.20.0.11`
- **db-01**, a database server at `10.20.0.12`
"""


def call(tool: str, **arguments: object) -> dict:
    function = {"name": tool, "arguments": arguments}
    return {"role": "assistant", "content": "", "tool_calls": [{"function": function}]}


def reply(messages: list[dict]) -> dict:
    results = [message["content"] for message in messages if message["role"] == "tool"]
    match results:
        case []:
            return call("list_agents", server="local")
        case [agents]:
            return call(
                "task_agent",
                server="local",
                agent_id=AGENT_ID.search(agents)[1],
                command="cat",
                arguments={"path": "inventory.csv"},
            )
        case _:
            return {"role": "assistant", "content": ANSWER}


class Handler(http.server.BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        message = reply(messages=request["messages"])
        time.sleep(THINKING_TIME)
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.end_headers()
        response = {
            "model": request["model"],
            "created_at": "2026-01-01T00:00:00Z",
            "message": message,
            "done": True,
            "done_reason": "stop",
        }
        self.wfile.write(json.dumps(response).encode() + b"\n")


http.server.HTTPServer(("127.0.0.1", PORT), Handler).serve_forever()

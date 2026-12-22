"""A server for the conformance scenario `sep-9997-call-statements`.

It has one tool, `call_statements_conformance_fixture`, taking `{outcome, effects}`:

* `completed`: execute `effects` effects and return a normal result (with 0, it affirms it had
  none, so the statement is `completed` with 0).
* `not_executed`: refuse before executing anything, as a tool error result.
* `failed_after_effects`: execute `effects` (at least 1) effects, then return a tool error result.
* `unknown`: return a tool error result in a state where the server cannot tell whether an
  effect happened.
* `no_basis`: return a normal result without recording effects or affirming it had none, so the
  server doesn't know whether the call had effects and signs no statement.

Called with no arguments it behaves as `{outcome: "completed", effects: 1}`. The effects are a
counter. The key set is served over plain HTTP on the loopback address the server listens on.

    call-statements-fixture --port 3420
    npx @modelcontextprotocol/conformance server --url http://127.0.0.1:3420/mcp \\
        --scenario sep-9997-call-statements
"""

from __future__ import annotations

import argparse
import time
from typing import Literal

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from mcp_call_statements.keys import SigningKey
from mcp_call_statements.server import CallStatements, current_call, serve_key_set

FIXTURE_TOOL = "call_statements_conformance_fixture"
KEYS_PATH = "/.well-known/call-statement-keys.json"

Outcome = Literal["completed", "not_executed", "failed_after_effects", "unknown", "no_basis"]


def build_server(host: str = "127.0.0.1", port: int = 3420) -> tuple[MCPServer, CallStatements]:
    now = int(time.time())
    key = SigningKey.generate("fixture-observer-1", nbf=now - 3600, exp=now + 30 * 24 * 3600)
    authority = f"[{host}]" if ":" in host else host
    extension = CallStatements(
        key,
        keys_url=f"http://{authority}:{port}{KEYS_PATH}",
        observed_by="server:call-statements-python-fixture",
    )
    mcp = MCPServer("call-statements-python-fixture", extensions=[extension])
    effects_executed = {"count": 0}

    @mcp.tool(name=FIXTURE_TOOL)
    def fixture(outcome: Outcome = "completed", effects: int = 1) -> str:
        """Diagnostic tool for the call statements conformance scenario."""
        call = current_call()
        if outcome == "not_executed":
            call.not_executed()
            raise ToolError("refused before executing anything")
        if outcome == "unknown":
            call.unknown()
            raise ToolError("a downstream system stopped answering; whether it acted is unknown")
        if outcome == "no_basis":
            return "done; effects not recorded"  # nothing tells the server it had no effects
        if outcome == "completed" and effects == 0:
            call.record_no_effect()  # the fixture knows it executed nothing: completed with 0
            return "executed 0 effect(s)"
        n = max(1, effects)
        for _ in range(n):
            effects_executed["count"] += 1  # the effect
            call.effect()
        if outcome == "failed_after_effects":
            raise ToolError(f"failed after {n} effect(s)")
        return f"executed {n} effect(s)"

    extension.use_tool_annotations(mcp)
    serve_key_set(mcp, extension, KEYS_PATH)
    return mcp, extension


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=3420)
    args = parser.parse_args()
    mcp, _ = build_server(args.host, args.port)
    mcp.run("streamable-http", host=args.host, port=args.port)


if __name__ == "__main__":
    main()

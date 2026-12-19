"""The extension end to end, on the SDK's own client and server, over three connections:

* `in-process`: `Client(server)`, 2026-07-28, dispatched without JSON-RPC framing.
* `stream`: JSON-RPC over an in-memory stream, 2026-07-28 (`server/discover`, per-request capabilities).
* `legacy-stream`: JSON-RPC over an in-memory stream, 2025-11-25 (`initialize`).

The HTTP transport, in both eras, is covered by the conformance scenario (see the README).
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import anyio
import pytest
from mcp import Client
from mcp.client import advertise
from mcp.client._memory import InMemoryTransport
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from mcp_call_statements import (
    CALL_STATEMENT_KEY,
    EXTENSION_ID,
    INVOCATION_ID_KEY,
    CallStatements,
    CallStatementsClient,
    args_digest,
    check_statement,
    current_call,
)
from mcp_call_statements.conformance_fixture import FIXTURE_TOOL, build_server

pytestmark = pytest.mark.anyio

connections = pytest.mark.parametrize("over", ["in-process", "stream", "legacy-stream"])


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def server() -> tuple[MCPServer, CallStatements]:
    mcp, extension = build_server()

    @mcp.tool()
    def crashes() -> str:
        """Fails without saying what it did."""
        raise RuntimeError("downstream crashed")

    @mcp.tool()
    def reads(q: str = "all") -> str:
        """Completes without effects."""
        return f"read {q}"

    @mcp.tool()
    def refuses_quietly() -> str:
        """Refuses with a ToolError but never says not_executed."""
        raise ToolError("no")

    @mcp.tool()
    def counts(n: int) -> str:
        current_call().effect(n)
        return "ok"

    return mcp, extension


@asynccontextmanager
async def connect(mcp: MCPServer, over: str, extensions: list[Any]) -> AsyncIterator[Client]:
    with anyio.fail_after(5):
        target: Any = mcp if over == "in-process" else InMemoryTransport(mcp)
        mode = "legacy" if over.startswith("legacy") else "auto"
        async with Client(target, mode=mode, extensions=extensions) as client:
            yield client


def statement_of(result: Any) -> dict[str, Any] | None:
    return (result.meta or {}).get(CALL_STATEMENT_KEY)


@connections
async def test_the_server_advertises_its_settings(server: Any, over: str) -> None:
    mcp, extension = server
    async with connect(mcp, over, [CallStatementsClient()]) as client:
        settings = client.server_capabilities.extensions[EXTENSION_ID]
        assert settings == {
            "revision": "0.5",
            "keys": extension.keys_url,
            "receiptRecovery": "amep-receipt://{invocation}",
        }
        legacy = over.startswith("legacy")
        assert (client.session.protocol_version == "2025-11-25") is legacy


@connections
@pytest.mark.parametrize(
    ("args", "disposition", "count"),
    [
        ({"outcome": "completed", "effects": 2}, "completed", 2),
        ({"outcome": "not_executed", "effects": 0}, "not_executed", 0),
        ({"outcome": "failed_after_effects", "effects": 1}, "failed_after_effects", 1),
        (None, "completed", 1),
    ],
)
async def test_every_call_gets_a_checkable_statement(
    server: Any, over: str, args: dict[str, Any] | None, disposition: str, count: int
) -> None:
    mcp, extension = server
    statements = CallStatementsClient()
    async with connect(mcp, over, [statements]) as client:
        result = await client.call_tool(FIXTURE_TOOL, args)
        s = statement_of(result)
        assert s is not None
        api = client.extension(CallStatementsClient)
        sent = api.last
        assert sent is not None and s["invocation"] == sent.invocation
        assert s["disposition"] == disposition and s["effect_count"] == count
        assert s["observed_by"] == extension.observed_by and "task" not in s
        # Digest of the arguments as sent, before defaults: {} when there were none.
        assert s["args_digest"] == args_digest(args)
        verdict = await api.check(sent.invocation, key_set=extension.key_set())
        assert verdict.evidence and verdict.arguments_match, verdict.reason
        # Recovery returns the same statement, and the resources are never listed.
        assert await api.recover(sent.invocation) == s
        listed = await client.list_resources()
        assert not any(str(r.uri).startswith("amep-receipt:") for r in listed.resources)


@connections
@pytest.mark.parametrize(
    ("tool", "args"),
    [
        (FIXTURE_TOOL, {"outcome": "unknown"}),
        ("crashes", None),
        ("refuses_quietly", None),
    ],
)
async def test_no_statement_when_the_outcome_is_unknown(server: Any, over: str, tool: str, args: Any) -> None:
    mcp, extension = server
    async with connect(mcp, over, [CallStatementsClient()]) as client:
        result = await client.call_tool(tool, args)
        assert result.is_error and statement_of(result) is None
        api = client.extension(CallStatementsClient)
        assert api.last is not None
        assert await api.recover(api.last.invocation) is None
        assert await extension.store.get(api.last.invocation) is None


@connections
async def test_completed_without_effects(server: Any, over: str) -> None:
    mcp, _ = server
    async with connect(mcp, over, [CallStatementsClient()]) as client:
        s = statement_of(await client.call_tool("reads", {"q": "x"}))
        assert s is not None and s["disposition"] == "completed" and s["effect_count"] == 0


@connections
async def test_raw_arguments_are_digested_as_sent(server: Any, over: str) -> None:
    mcp, _ = server
    async with connect(mcp, over, [CallStatementsClient()]) as client:
        # 3.0 reaches the tool as 3 after validation; the digest is of what was sent, and JCS writes 3.0 as 3.
        s = statement_of(await client.call_tool("counts", {"n": 3.0}))
        assert s is not None and s["effect_count"] == 3 and s["args_digest"] == args_digest({"n": 3.0})


@connections
async def test_a_client_supplied_invocation_is_echoed(server: Any, over: str) -> None:
    mcp, _ = server
    async with connect(mcp, over, [CallStatementsClient()]) as client:
        result = await client.call_tool(FIXTURE_TOOL, None, meta={INVOCATION_ID_KEY: "i-chosen-by-the-gateway"})
        s = statement_of(result)
        assert s is not None and s["invocation"] == "i-chosen-by-the-gateway"


@connections
@pytest.mark.parametrize(
    "ad",
    [
        None,  # extension not advertised at all
        {"revision": "0.5"},  # no wantsReceipts
        {"revision": "0.5", "wantsReceipts": False},
        {"revision": "0.9", "wantsReceipts": True},  # a revision the server does not know
        {"revision": 0.5, "wantsReceipts": True},  # revision is a string
    ],
)
async def test_no_statement_unless_asked_for(server: Any, over: str, ad: dict[str, Any] | None) -> None:
    mcp, _ = server
    extensions = [] if ad is None else [advertise(EXTENSION_ID, ad)]
    async with connect(mcp, over, extensions) as client:
        result = await client.call_tool(FIXTURE_TOOL, None, meta={INVOCATION_ID_KEY: "i-AAAAAAAAAAAAAAAAAAAAAA"})
        assert not result.is_error and statement_of(result) is None


@connections
async def test_no_statement_without_an_invocation_id(server: Any, over: str) -> None:
    mcp, _ = server
    ad = advertise(EXTENSION_ID, {"revision": "0.5", "wantsReceipts": True})
    async with connect(mcp, over, [ad]) as client:
        assert statement_of(await client.call_tool(FIXTURE_TOOL)) is None
        too_long = "i-" + "a" * 300
        assert statement_of(await client.call_tool(FIXTURE_TOOL, None, meta={INVOCATION_ID_KEY: too_long})) is None


async def test_a_rewritten_call_is_detected(server: Any) -> None:
    """A gateway between client and server changes the arguments: the statement says so."""
    mcp, extension = server
    async with connect(mcp, "stream", [CallStatementsClient()]) as client:
        s = statement_of(await client.call_tool("counts", {"n": 1}))
        assert s is not None
        verdict = check_statement(s, extension.key_set(), invocation=s["invocation"], arguments={"n": 2})
        assert verdict.evidence and verdict.arguments_match is False

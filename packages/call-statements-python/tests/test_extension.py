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
from mcp_types import ToolAnnotations

from mcp_call_statements import (
    CALL_STATEMENT_KEY,
    EXTENSION_ID,
    INVOCATION_ID_KEY,
    CallStatements,
    CallStatementsClient,
    args_digest,
    check_statement,
    current_call,
    has_non_ijson_number,
    non_ijson_paths,
    record_no_effect,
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

    @mcp.tool(annotations=ToolAnnotations(read_only_hint=True))
    def reads(q: str = "all") -> str:
        """Completes without effects, as its registration declares."""
        return f"read {q}"

    @mcp.tool(annotations=ToolAnnotations(read_only_hint=True))
    def reads_but_fails() -> str:
        """Read-only, but the call fails with nothing recorded."""
        raise RuntimeError("backend down")

    @mcp.tool(annotations=ToolAnnotations(read_only_hint=True))
    def reads_and_affirms() -> str:
        """Read-only, and affirms during the call too: the claim about this call wins."""
        record_no_effect()
        return "read"

    @mcp.tool(annotations=ToolAnnotations(read_only_hint=True))
    def reads_but_writes() -> str:
        """Declared read-only, but records an effect: the record wins over the hint."""
        current_call().effect()
        return "wrote"

    @mcp.tool()
    def dry_run() -> str:
        """A write tool that affirms, during the call, that this call had no effects."""
        record_no_effect()
        return "nothing to do"

    @mcp.tool()
    def forgets() -> str:
        """A write tool that ran and recorded nothing: it may have acted."""
        return "done"

    @mcp.tool()
    def confused() -> str:
        """Records an effect and also affirms it had none: a tool bug."""
        current_call().effect()
        record_no_effect()
        return "done"

    @mcp.tool()
    def writes(n: Any = None, order: Any = None) -> str:
        current_call().effect()
        return "ok"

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
            "revision": "0.6",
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
@pytest.mark.parametrize(
    ("tool", "basis"),
    [("reads", "declared_readonly"), ("dry_run", "tool_affirmed"), ("reads_and_affirms", "tool_affirmed")],
)
async def test_completed_without_effects_only_when_known(server: Any, over: str, tool: str, basis: str) -> None:
    """readOnlyHint: true on the registration, or record_no_effect() during the call: completed, 0,
    and effects_basis says which, inside the signature; the checker reports it."""
    mcp, extension = server
    async with connect(mcp, over, [CallStatementsClient()]) as client:
        s = statement_of(await client.call_tool(tool, None))
        assert s is not None and s["disposition"] == "completed" and s["effect_count"] == 0
        assert s["effects_basis"] == basis
        api = client.extension(CallStatementsClient)
        assert api.last is not None
        verdict = await api.check(api.last.invocation, key_set=extension.key_set())
        assert verdict.evidence and verdict.effects_basis == basis


@connections
@pytest.mark.parametrize(
    ("tool", "args", "disposition", "count"),
    [
        (FIXTURE_TOOL, {"outcome": "not_executed", "effects": 0}, "not_executed", 0),
        (FIXTURE_TOOL, {"outcome": "failed_after_effects", "effects": 1}, "failed_after_effects", 1),
        ("confused", None, "completed", 1),
        ("reads_but_writes", None, "completed", 1),
    ],
)
async def test_no_effects_basis_outside_completed_with_zero(
    server: Any, over: str, tool: str, args: Any, disposition: str, count: int
) -> None:
    mcp, extension = server
    async with connect(mcp, over, [CallStatementsClient()]) as client:
        s = statement_of(await client.call_tool(tool, args))
        assert s is not None and (s["disposition"], s["effect_count"]) == (disposition, count)
        assert "effects_basis" not in s
        verdict = check_statement(s, extension.key_set(), invocation=s["invocation"], arguments=args)
        assert verdict.evidence and verdict.effects_basis is None


@connections
async def test_no_statement_is_unattested(server: Any, over: str) -> None:
    """A successful call with no statement is unattested: never read as not_executed."""
    mcp, extension = server
    async with connect(mcp, over, [CallStatementsClient()]) as client:
        result = await client.call_tool("forgets", None)
        assert not result.is_error and statement_of(result) is None
        api = client.extension(CallStatementsClient)
        assert api.last is not None
        verdict = await api.check(api.last.invocation, key_set=extension.key_set())
        assert not verdict.evidence and verdict.disposition is None
        assert "unattested" in (verdict.reason or "") and "never read as not_executed" in (verdict.reason or "")


@connections
async def test_the_fixture_no_basis_outcome_gets_no_statement(server: Any, over: str) -> None:
    """The conformance fixture's `no_basis` outcome: a success with nothing known about its effects."""
    mcp, extension = server
    async with connect(mcp, over, [CallStatementsClient()]) as client:
        result = await client.call_tool(FIXTURE_TOOL, {"outcome": "no_basis"})
        assert not result.is_error and statement_of(result) is None
        api = client.extension(CallStatementsClient)
        assert api.last is not None
        assert await api.recover(api.last.invocation) is None
        assert await extension.store.get(api.last.invocation) is None


@connections
@pytest.mark.parametrize("tool", ["forgets", "reads_but_fails"])
async def test_no_statement_when_nothing_was_recorded_and_no_effects_are_not_known(
    server: Any, over: str, tool: str
) -> None:
    """A write tool that ran and recorded nothing may have acted: never a signed claim that nothing ran."""
    mcp, extension = server
    async with connect(mcp, over, [CallStatementsClient()]) as client:
        assert statement_of(await client.call_tool(tool, None)) is None
        api = client.extension(CallStatementsClient)
        assert api.last is not None and await extension.store.get(api.last.invocation) is None


@connections
async def test_a_refusal_is_not_executed(server: Any, over: str) -> None:
    mcp, _ = server
    async with connect(mcp, over, [CallStatementsClient()]) as client:
        s = statement_of(await client.call_tool(FIXTURE_TOOL, {"outcome": "not_executed", "effects": 0}))
        assert s is not None and s["disposition"] == "not_executed" and s["effect_count"] == 0


async def test_effects_with_a_no_effect_affirmation_are_signed(server: Any, caplog: Any) -> None:
    mcp, _ = server
    async with connect(mcp, "stream", [CallStatementsClient()]) as client:
        s = statement_of(await client.call_tool("confused", None))
        assert s is not None and s["disposition"] == "completed" and s["effect_count"] == 1
    assert any("confused" in r.getMessage() and "affirmed it had none" in r.getMessage() for r in caplog.records)


UNBOUND = {
    "2^53 + 1": {"n": 2**53 + 1},
    "-(2^53 + 1)": {"n": -(2**53 + 1)},
    "1e21 as an integer": {"n": 10**21},
    "1e21 as a float": {"n": 1e21},
    "nested": {"order": {"lines": [{"qty": 1}, {"qty": 2**60}]}},
}


@connections
@pytest.mark.parametrize("label", list(UNBOUND))
async def test_numbers_outside_ijson_leave_the_arguments_unbound(server: Any, over: str, label: str) -> None:
    """The call runs; the statement carries args_unbound and no args_digest; never a mismatch."""
    mcp, extension = server
    args = UNBOUND[label]
    async with connect(mcp, over, [CallStatementsClient()]) as client:
        result = await client.call_tool("writes", args)
        s = statement_of(result)
        assert not result.is_error and s is not None
        assert s["args_unbound"] == "non_ijson_number" and "args_digest" not in s
        assert s["args_unbound_paths"] == non_ijson_paths(args)
        assert s["disposition"] == "completed" and s["effect_count"] == 1
        verdict = check_statement(s, extension.key_set(), invocation=s["invocation"], arguments=args)
        assert verdict.evidence and verdict.arguments_match is None and verdict.arguments_unbound
        assert verdict.args_unbound_paths == tuple(non_ijson_paths(args))
        api = client.extension(CallStatementsClient)
        assert api.last is not None and await api.recover(api.last.invocation) == s
        # Arguments sent with no such number: the server received other arguments.
        other = check_statement(s, extension.key_set(), invocation=s["invocation"], arguments={"n": 1})
        assert other.evidence and other.arguments_match is False


@connections
@pytest.mark.parametrize("args", [{"n": 2**53 - 1}, {"n": -(2**53 - 1)}, {"n": 1.5}])
async def test_numbers_inside_ijson_are_digested(server: Any, over: str, args: dict[str, Any]) -> None:
    mcp, extension = server
    async with connect(mcp, over, [CallStatementsClient()]) as client:
        s = statement_of(await client.call_tool("writes", args))
        assert s is not None and s["args_digest"] == args_digest(args) and "args_unbound" not in s
        verdict = check_statement(s, extension.key_set(), invocation=s["invocation"], arguments=args)
        assert verdict.evidence and verdict.arguments_match is True and not verdict.arguments_unbound


def test_detection_over_parsed_json_text() -> None:
    import json

    for text in ['{"n":9007199254740993}', '{"n":-9007199254740993}', '{"n":1000000000000000000000}',
                 '{"n":1e21}', '{"n":1e400}', '{"a":[{"b":[9007199254740992]}]}']:
        assert has_non_ijson_number(json.loads(text)), text
    for text in ['{"n":9007199254740991}', '{"n":-9007199254740991}', '{"n":1.5}', '{"n":1e-300}',
                 '{"s":"9007199254740993"}', '{"b":true}']:
        assert not has_non_ijson_number(json.loads(text)), text
    assert has_non_ijson_number({"n": float("nan")})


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
        {"revision": "0.6"},  # no wantsReceipts
        {"revision": "0.6", "wantsReceipts": False},
        {"revision": "0.9", "wantsReceipts": True},  # a revision the server does not know
        {"revision": "0.5", "wantsReceipts": True},  # the earlier revision: exact match, so no statements
        {"revision": 0.6, "wantsReceipts": True},  # revision is a string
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
    ad = advertise(EXTENSION_ID, {"revision": "0.6", "wantsReceipts": True})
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


@connections
async def test_nested_and_array_paths_end_to_end(server: Any, over: str) -> None:
    mcp, extension = server
    args = {"order": {"lines": [{"qty": 2**60}, {"qty": 1}, {"qty": -(2**54)}]}, "n": 10**21}
    async with connect(mcp, over, [CallStatementsClient()]) as client:
        s = statement_of(await client.call_tool("writes", args))
        assert s is not None
        assert s["args_unbound_paths"] == ["/n", "/order/lines/0/qty", "/order/lines/2/qty"]


async def test_a_caller_checker_detects_a_moved_big_number_as_a_rewrite(server: Any) -> None:
    """A hop moves the big number to another path: the server signs the paths it received, and the
    caller, holding the arguments it sent, sees they differ."""
    mcp, extension = server
    sent = {"order": {"lines": [{"qty": 2**60}, {"qty": 1}]}}
    delivered = {"order": {"lines": [{"qty": 1}, {"qty": 2**60}]}}
    async with connect(mcp, "stream", [CallStatementsClient()]) as client:
        s = statement_of(await client.call_tool("writes", delivered))
        assert s is not None and s["args_unbound_paths"] == ["/order/lines/1/qty"]
        verdict = check_statement(s, extension.key_set(), invocation=s["invocation"], arguments=sent)
        assert verdict.evidence and verdict.arguments_match is False and not verdict.arguments_unbound
        assert "args_unbound_paths" in (verdict.reason or "")

"""The server side of `io.modelcontextprotocol/call-statements`, on the MCP Python SDK's extension API.

`CallStatements` is a `ResourceProvider` extension:

* `settings()` advertises `revision`, `keys` and `receiptRecovery`. The SDK puts them in
  `capabilities.extensions` of `server/discover` (2026-07-28) or of the `initialize` result
  (2025-11-25 and earlier).
* Its `tools/call` middleware sees the raw request, so `args_digest` covers the arguments exactly
  as they arrived, before any defaults. It mints, signs and stores the statement on the execution
  path, after the tool returns and before the result goes back.
* `read_resource` serves stored statements at the `receiptRecovery` URI, and `list_resources`
  never lists them.

A tool says what it did through `current_call()`: `effect()` for each effect it executes,
`not_executed()` when it refuses or rejects the call before doing anything,
`record_no_effect()` when the call has no effects, and `unknown()` when it cannot tell whether
an effect happened. A tool registered with MCP's `readOnlyHint: true` annotation has no effects
by the server's own declaration (see `CallStatements.use_tool_annotations`). See `_disposition`
for the rules.

A `completed` statement with 0 effects says how the server knows there were none, in
`effects_basis`: `tool_affirmed` (the tool called `record_no_effect()`) or `declared_readonly`
(its `readOnlyHint: true` registration). Neither is proof; `ledger_observed`, which would be, is
never signed here, because this package has no effect ledger independent of the tool.

Arguments holding a number outside I-JSON get `args_unbound: "non_ijson_number"` instead of
`args_digest`, with `args_unbound_paths`, the JSON Pointer of each such number (never its value);
the call is never failed for it.
"""

from __future__ import annotations

import contextvars
import json
import logging
import secrets
import time
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import quote, unquote

from mcp.server import (
    ExtensionMiddleware,
    MethodHandler,
    MethodMiddleware,
    ResourceProvider,
    ServerRequestContext,
)
from mcp_types import (
    CallToolRequestParams,
    CallToolResult,
    ReadResourceRequestParams,
    ReadResourceResult,
    Result,
    TextResourceContents,
)

from mcp_call_statements.keys import SigningKey, jwk_set, validate_keys_url
from mcp_call_statements.statement import (
    CALL_STATEMENT_KEY,
    CLIENT_CAPABILITIES_META_KEY,
    EXTENSION_ID,
    INVOCATION_ID_KEY,
    MAX_INVOCATION_ID_LENGTH,
    NON_IJSON_NUMBER,
    REVISION,
    Disposition,
    EffectsBasis,
    args_digest,
    mint_statement,
    non_ijson_paths,
)

__all__ = [
    "DEFAULT_RECOVERY_TEMPLATE",
    "CallRecord",
    "CallStatements",
    "InMemoryStatementStore",
    "StatementStore",
    "current_call",
    "record_no_effect",
]

logger = logging.getLogger("mcp_call_statements")

DEFAULT_RECOVERY_TEMPLATE = "amep-receipt://{invocation}"


# ---------------------------------------------------------------------------------------------
# What a tool reports about its own execution


class CallRecord:
    """What the code performing one call says it did. Get it with `current_call()`."""

    def __init__(self) -> None:
        self.effect_count = 0
        self.refused = False
        self.indeterminate = False
        self.no_effect = False
        self.read_only = False  # set by the server: the tool is registered with readOnlyHint: true

    def effect(self, count: int = 1) -> None:
        """Record `count` effects as executed. Call it once an effect has happened."""
        if count < 0:
            raise ValueError("count must not be negative")
        self.effect_count += count

    def not_executed(self) -> None:
        """Say that the call executed nothing: a refusal, or arguments rejected before any effect."""
        self.refused = True

    def record_no_effect(self) -> None:
        """Affirm that this call has no effects (a lookup, a validation, a dry run).

        Without it, or the tool's `readOnlyHint: true` annotation, a normal result with no effect
        recorded gets no statement: the server can't tell "had no effects" from "forgot to record
        them". Effects recorded in the same call are a tool bug: they are signed, and logged.
        """
        self.no_effect = True

    def unknown(self) -> None:
        """Say that whether an effect happened can't be told (a downstream crash, a timeout).

        No statement is returned for the call: "not established" is safe, a wrong `not_executed` is not.
        """
        self.indeterminate = True


class _Untracked(CallRecord):
    """Returned outside a tracked call, so tools work the same with the extension off."""


_current: contextvars.ContextVar[CallRecord | None] = contextvars.ContextVar("call_statements_record", default=None)


def current_call() -> CallRecord:
    """The record of the `tools/call` being handled, or a detached one when no statement was asked for."""
    record = _current.get()
    return record if record is not None else _Untracked()


def record_no_effect() -> None:
    """Affirm that the call being handled has no effects: `current_call().record_no_effect()`."""
    current_call().record_no_effect()


def _disposition(record: CallRecord, *, failed: bool) -> tuple[Disposition, int, EffectsBasis | None] | None:
    """The disposition, count and `effects_basis` to sign, or `None` for no statement (Result Metadata, requirement 2).

    * `unknown()` was called: no statement.
    * Effects recorded: `completed`, or `failed_after_effects` when the call failed (an error
      result or an error response), with their count.
    * No effects recorded, and the tool said `not_executed()`: `not_executed`. Only a refusal is
      signed as "nothing ran": a tool that ran and forgot to record an effect must never get a
      signed claim that nothing ran.
    * No effects recorded, a normal result, and the server knows the tool has no effects:
      `completed`, 0, with how it knows. `tool_affirmed` when the tool called `record_no_effect()`
      (its own word, about this call), else `declared_readonly` when it is registered with
      `readOnlyHint: true` (a hint, given at registration).
    * Anything else: no statement. A crash may have happened after a downstream effect but
      before the tool could record it, or the tool may have forgotten to record one, so the
      server cannot tell.
    """
    if record.indeterminate:
        return None
    if record.effect_count > 0:
        return ("failed_after_effects" if failed else "completed"), record.effect_count, None
    if record.refused:
        return "not_executed", 0, None
    if not failed and record.no_effect:
        return "completed", 0, "tool_affirmed"
    if not failed and record.read_only:
        return "completed", 0, "declared_readonly"
    return None


# ---------------------------------------------------------------------------------------------
# Storage, for Recovery


class StatementStore(Protocol):
    """Where statements are persisted before the result is returned (Recovery)."""

    async def put(self, invocation: str, statement: dict[str, Any]) -> None: ...

    async def get(self, invocation: str) -> dict[str, Any] | None: ...


class InMemoryStatementStore:
    """Keeps statements in memory for `retention_seconds`. Good for tests and single-process servers.

    A server whose statements must survive a restart supplies a `StatementStore` backed by its
    own database, and documents the retention period.
    """

    def __init__(self, retention_seconds: float = 7 * 24 * 3600, clock: Callable[[], float] = time.time) -> None:
        self.retention_seconds = retention_seconds
        self._clock = clock
        self._items: dict[str, tuple[float, dict[str, Any]]] = {}

    async def put(self, invocation: str, statement: dict[str, Any]) -> None:
        self._expire()
        self._items[invocation] = (self._clock(), json.loads(json.dumps(statement)))

    async def get(self, invocation: str) -> dict[str, Any] | None:
        self._expire()
        item = self._items.get(invocation)
        return None if item is None else json.loads(json.dumps(item[1]))

    def _expire(self) -> None:
        cutoff = self._clock() - self.retention_seconds
        for key in [k for k, (stored, _) in self._items.items() if stored < cutoff]:
            del self._items[key]


# ---------------------------------------------------------------------------------------------
# The extension


@dataclass(frozen=True)
class _Request:
    invocation: str
    digest: str | None  # None when the arguments hold a number outside I-JSON (args_unbound)
    unbound_paths: tuple[str, ...] = ()  # then: the JSON Pointer of each such number


class CallStatements(ResourceProvider):
    """Return one signed call statement per `tools/call`, to clients that ask for them.

    Args:
        key: The `observer` key that signs statements.
        keys_url: Where the server publishes its JWK Set: HTTPS, or plain HTTP to a loopback host.
            Serve `key_set()` there (for an `MCPServer`, `serve_key_set(mcp, path)` adds the route).
        observed_by: The server's identifier in statements, e.g. `server:tickets.example`.
        store: Where statements are kept for recovery. Defaults to memory, for a week.
        recovery_template: The `receiptRecovery` URI template, or `None` to not serve statements
            through `resources/read` (they are still stored).
        published_keys: Other public JWKs to list in the key set, such as retired or revoked keys.
    """

    identifier = EXTENSION_ID

    def __init__(
        self,
        key: SigningKey,
        *,
        keys_url: str,
        observed_by: str,
        store: StatementStore | None = None,
        recovery_template: str | None = DEFAULT_RECOVERY_TEMPLATE,
        published_keys: Sequence[Mapping[str, Any]] = (),
        clock: Callable[[], float] = time.time,
    ) -> None:
        if recovery_template is not None and recovery_template.count("{invocation}") != 1:
            raise ValueError("recovery_template must contain {invocation} once")
        if unicodedata.normalize("NFC", observed_by) != observed_by:
            raise ValueError("observed_by must be in Unicode NFC")
        self.key = key
        self.keys_url = validate_keys_url(keys_url)
        self.observed_by = observed_by
        self.store: StatementStore = store if store is not None else InMemoryStatementStore()
        self.recovery_template = recovery_template
        self.published_keys = list(published_keys)
        self._clock = clock
        self._tools: Any = None

    def use_tool_annotations(self, server: Any) -> None:
        """Read MCP's `readOnlyHint` annotation from the server's own tool registrations.

        `server` is the `MCPServer` (anything with an async `list_tools()` returning tools with
        `annotations`). A tool registered with `readOnlyHint: true` has no effects by the server's
        own declaration, so a normal result from it with nothing recorded is signed `completed`
        with 0. Without this, such a tool needs `record_no_effect()`.
        """
        self._tools = server

    async def _read_only(self, name: str) -> bool:
        if self._tools is None:
            return False
        for tool in await self._tools.list_tools():
            if tool.name == name:
                annotations = tool.annotations
                return annotations is not None and annotations.read_only_hint is True
        return False

    # -- what the server advertises and publishes

    def settings(self) -> dict[str, Any]:
        settings: dict[str, Any] = {"revision": REVISION, "keys": self.keys_url}
        if self.recovery_template is not None:
            settings["receiptRecovery"] = self.recovery_template
        return settings

    def key_set(self) -> dict[str, Any]:
        """The JWK Set to serve at `keys_url`."""
        return jwk_set([self.key], self.published_keys)

    def middleware_layers(self) -> Sequence[ExtensionMiddleware]:
        return [_StatementMiddleware(self)]

    # -- negotiation and request metadata

    def _wanted(self, ctx: ServerRequestContext[Any, Any]) -> _Request | None:
        """The request's invocation identifier, if this call should get a statement."""
        if not self._client_wants_receipts(ctx):
            return None
        raw = ctx.params or {}
        meta = raw.get("_meta")
        invocation = meta.get(INVOCATION_ID_KEY) if isinstance(meta, Mapping) else None
        if not _valid_invocation(invocation):
            return None
        arguments = raw.get("arguments")
        if arguments is not None and not isinstance(arguments, Mapping):
            return None
        # Numbers outside I-JSON canonicalize differently across implementations: no digest, and
        # the path of each instead, so the caller can check they are where it put them.
        paths = tuple(non_ijson_paths(arguments or {}))
        return _Request(invocation=invocation, digest=None if paths else args_digest(arguments), unbound_paths=paths)

    @staticmethod
    def _client_wants_receipts(ctx: ServerRequestContext[Any, Any]) -> bool:
        """Capability Negotiation: the client advertised this revision with `wantsReceipts: true`.

        On 2026-07-28 and later the per-request `_meta` client capabilities are authoritative for
        the request. On 2025-11-25 and earlier they are the ones from `initialize`.
        """
        extensions: Any = None
        meta = (ctx.params or {}).get("_meta")
        if isinstance(meta, Mapping) and isinstance(meta.get(CLIENT_CAPABILITIES_META_KEY), Mapping):
            extensions = meta[CLIENT_CAPABILITIES_META_KEY].get("extensions")
        else:
            capabilities = ctx.session.client_capabilities
            extensions = capabilities.extensions if capabilities is not None else None
        settings = extensions.get(EXTENSION_ID) if isinstance(extensions, Mapping) else None
        if not isinstance(settings, Mapping):
            return False
        # A peer that receives a revision it does not know SHOULD NOT enable the extension.
        return settings.get("revision") == REVISION and settings.get("wantsReceipts") is True

    # -- minting

    async def _mint_and_store(
        self, request: _Request, disposition: Disposition, count: int, effects_basis: EffectsBasis | None
    ) -> dict[str, Any]:
        statement = mint_statement(
            key=self.key,
            statement_id=f"{self.observed_by}:c-{secrets.token_hex(8)}",
            invocation=request.invocation,
            digest=request.digest,
            observed_by=self.observed_by,
            disposition=disposition,
            effect_count=count,
            t=int(self._clock()),
            args_unbound=NON_IJSON_NUMBER if request.digest is None else None,
            args_unbound_paths=list(request.unbound_paths) if request.digest is None else None,
            effects_basis=effects_basis,
        )
        # Minting: stored before the result is returned.
        await self.store.put(request.invocation, statement)
        return statement

    # -- Recovery

    def recovery_uri(self, invocation: str) -> str | None:
        if self.recovery_template is None:
            return None
        return self.recovery_template.replace("{invocation}", quote(invocation, safe=""))

    def _invocation_from_uri(self, uri: str) -> str | None:
        if self.recovery_template is None:
            return None
        prefix, _, suffix = self.recovery_template.partition("{invocation}")
        if not uri.startswith(prefix) or not uri.endswith(suffix) or len(uri) < len(prefix) + len(suffix):
            return None
        encoded = uri[len(prefix) : len(uri) - len(suffix)]
        return unquote(encoded) if encoded else None

    async def read_resource(
        self, ctx: ServerRequestContext[Any, Any], params: ReadResourceRequestParams
    ) -> ReadResourceResult | None:
        invocation = self._invocation_from_uri(str(params.uri))
        if invocation is None:
            return None
        statement = await self.store.get(invocation)
        if statement is None:
            return None  # the server's own resources are tried next, then "not found"
        body = json.dumps({"call_statement": statement}, ensure_ascii=False, separators=(",", ":"))
        return ReadResourceResult(
            contents=[TextResourceContents(uri=str(params.uri), mime_type="application/json", text=body)]
        )

    async def list_resources(self, ctx: ServerRequestContext[Any, Any]) -> None:
        return None  # The server MUST NOT list these resources.


def _valid_invocation(value: Any) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= MAX_INVOCATION_ID_LENGTH
        and unicodedata.normalize("NFC", value) == value
    )


class _StatementMiddleware(MethodMiddleware):
    def __init__(self, extension: CallStatements) -> None:
        self.extension = extension

    async def on_call_tool(
        self,
        ctx: ServerRequestContext[Any, Any],
        params: CallToolRequestParams,
        call_next: MethodHandler[CallToolRequestParams, Result],
    ) -> Result:
        request = self.extension._wanted(ctx)
        if request is None:
            return await call_next(ctx, params)
        record = CallRecord()
        token = _current.set(record)
        try:
            result = await call_next(ctx, params)
        except Exception:
            # An error response carries no result `_meta`, but a statement for a call whose
            # outcome is known is still stored, so the client can recover it.
            outcome = _disposition(record, failed=True)
            if outcome is not None:
                await self.extension._mint_and_store(request, *outcome)
            raise
        finally:
            _current.reset(token)
        if not isinstance(result, CallToolResult):
            return result  # e.g. input_required: the call has not finished, so there is no statement yet
        if record.no_effect and record.effect_count > 0:
            logger.warning(
                "tool %r recorded %d effect(s) and also affirmed it had none; the effects are signed",
                params.name,
                record.effect_count,
            )
        if record.effect_count == 0 and not record.no_effect and not result.is_error:
            record.read_only = await self.extension._read_only(params.name)
        outcome = _disposition(record, failed=bool(result.is_error))
        if outcome is None:
            return result
        statement = await self.extension._mint_and_store(request, *outcome)
        result.meta = {**(result.meta or {}), CALL_STATEMENT_KEY: statement}
        return result


def serve_key_set(server: Any, extension: CallStatements, path: str) -> None:
    """Serve the extension's JWK Set on an `MCPServer`'s HTTP app at `path` (e.g. from `keys_url`)."""
    from starlette.requests import Request
    from starlette.responses import JSONResponse

    @server.custom_route(path, methods=["GET"])
    async def _keys(request: Request) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        return JSONResponse(extension.key_set(), headers={"Cache-Control": "max-age=300"})

"""The client side of `io.modelcontextprotocol/call-statements`.

`CallStatementsClient` is a `ClientExtension`. It advertises `{revision, wantsReceipts: true}`
(the SDK sends it in `initialize` on 2025-11-25 and earlier, and in each request's `_meta`
client capabilities from 2026-07-28), and its middleware gives every `tools/call` a fresh
invocation identifier unless the caller set one. It keeps what it saw for each invocation, so a
gateway or auditor can check it, and recover a statement whose response was lost.

Checking needs the server's key set. `fetch_key_set` fetches it over HTTPS (plain HTTP only to a
loopback host, and only when asked), and `check_statement` runs the four checking steps.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlsplit

import httpx2
from mcp.client import ClientExtension, ClientMiddleware, MCPMessage, SendNext

from mcp_call_statements.keys import is_loopback_http
from mcp_call_statements.statement import (
    CALL_STATEMENT_KEY,
    EXTENSION_ID,
    INVOCATION_ID_KEY,
    REVISION,
    CheckResult,
    check_statement,
    new_invocation_id,
)

if TYPE_CHECKING:
    from mcp import Client

__all__ = ["CallStatementsClient", "ObservedCall", "Statements", "fetch_key_set", "recovery_uri"]


@dataclass
class ObservedCall:
    """One `tools/call` as this client sent it, and the statement that came back, if any."""

    invocation: str
    tool: str
    arguments: dict[str, Any] | None
    statement: dict[str, Any] | None = None
    problems: list[str] = field(default_factory=list)


class CallStatementsClient(ClientExtension):
    """Ask servers for call statements, and remember what was sent and what came back.

    Args:
        wants_receipts: Advertise `wantsReceipts`. With `False` the client still advertises the
            extension, and servers return no statements.
        keep: How many recent calls to remember.
    """

    identifier = EXTENSION_ID

    def __init__(self, *, wants_receipts: bool = True, keep: int = 1000) -> None:
        self.wants_receipts = wants_receipts
        self.keep = keep
        self.calls: dict[str, ObservedCall] = {}

    def settings(self) -> dict[str, Any]:
        return {"revision": REVISION, "wantsReceipts": self.wants_receipts}

    def middleware_layers(self) -> Sequence[ClientMiddleware]:
        return [self._on_send]

    def bind(self, client: Client) -> Statements:
        return Statements(self, client)

    async def _on_send(self, message: MCPMessage[Any], call_next: SendNext) -> dict[str, Any]:
        if message.method != "tools/call" or message.is_notification:
            return await call_next(message)
        invocation = message.meta.get(INVOCATION_ID_KEY)
        if not isinstance(invocation, str):
            invocation = new_invocation_id()
            message = message.with_meta({INVOCATION_ID_KEY: invocation})
        arguments = message.params.get("arguments")
        observed = ObservedCall(
            invocation=invocation,
            tool=str(message.params.get("name")),
            arguments=json.loads(json.dumps(arguments)) if isinstance(arguments, Mapping) else None,
        )
        self._remember(observed)
        result = await call_next(message)
        meta = result.get("_meta")
        statement = meta.get(CALL_STATEMENT_KEY) if isinstance(meta, Mapping) else None
        if statement is not None:
            # A malformed statement never fails the call: it is kept, and checking says why it is no evidence.
            if isinstance(statement, Mapping):
                observed.statement = dict(statement)
            else:
                observed.problems.append("the call statement is not a JSON object")
        return result

    def _remember(self, observed: ObservedCall) -> None:
        self.calls[observed.invocation] = observed
        while len(self.calls) > self.keep:
            del self.calls[next(iter(self.calls))]


class Statements:
    """What `client.extension(CallStatementsClient)` returns."""

    def __init__(self, extension: CallStatementsClient, client: Client) -> None:
        self._extension = extension
        self._client = client

    @property
    def server_settings(self) -> Mapping[str, Any] | None:
        """The server's settings for the extension, or `None` if it does not advertise this revision."""
        capabilities = self._client.server_capabilities
        extensions = (capabilities.extensions if capabilities is not None else None) or {}
        settings = extensions.get(EXTENSION_ID)
        if not isinstance(settings, Mapping) or settings.get("revision") != REVISION:
            return None
        return settings

    def call(self, invocation: str) -> ObservedCall | None:
        return self._extension.calls.get(invocation)

    @property
    def last(self) -> ObservedCall | None:
        calls = self._extension.calls
        return calls[next(reversed(calls))] if calls else None

    async def recover(self, invocation: str) -> dict[str, Any] | None:
        """Read a statement through `resources/read` at the `receiptRecovery` URI (Recovery).

        Returns `None` when it can't be recovered. The call's outcome is then not established:
        that is not evidence that the call did not run, nor that it did.
        """
        settings = self.server_settings
        template = settings.get("receiptRecovery") if settings else None
        if not isinstance(template, str):
            return None
        try:
            result = await self._client.read_resource(recovery_uri(template, invocation))
        except Exception:
            return None
        for content in result.contents:
            text = getattr(content, "text", None)
            if not isinstance(text, str):
                continue
            try:
                body = json.loads(text)
            except ValueError:
                return None
            statement = body.get("call_statement") if isinstance(body, Mapping) else None
            if isinstance(statement, Mapping):
                observed = self.call(invocation)
                if observed is not None and observed.statement is None:
                    observed.statement = dict(statement)
                return dict(statement)
        return None

    async def check(
        self, invocation: str, *, key_set: Mapping[str, Any] | None = None, allow_loopback_http: bool = False
    ) -> CheckResult:
        """Check the statement for one of this client's calls against the server's key set."""
        observed = self.call(invocation)
        if observed is None or observed.statement is None:
            return CheckResult(False, None, None, None, "no statement for this invocation: unattested, never read as not_executed")
        if key_set is None:
            settings = self.server_settings
            url = settings.get("keys") if settings else None
            if not isinstance(url, str):
                return CheckResult(False, None, None, None, "the server advertises no key set")
            key_set = await fetch_key_set(url, allow_loopback_http=allow_loopback_http)
        return check_statement(
            observed.statement, key_set, invocation=observed.invocation, arguments=observed.arguments
        )


def recovery_uri(template: str, invocation: str) -> str:
    """The `receiptRecovery` template with `{invocation}` replaced by the URL-encoded identifier."""
    return template.replace("{invocation}", quote(invocation, safe=""))


async def fetch_key_set(url: str, *, allow_loopback_http: bool = False, timeout: float = 10.0) -> dict[str, Any]:
    """Fetch a server's JWK Set. A client MUST fetch it over HTTPS (Key Set).

    `allow_loopback_http` admits plain HTTP to localhost, for tests against a local server.
    """
    if urlsplit(url).scheme != "https" and not (allow_loopback_http and is_loopback_http(url)):
        raise ValueError(f"the key set must be fetched over HTTPS: {url!r}")
    async with httpx2.AsyncClient(timeout=timeout, follow_redirects=False) as http:
        response = await http.get(url, headers={"accept": "application/jwk-set+json, application/json"})
        response.raise_for_status()
        body = response.json()
    if not isinstance(body, dict) or not isinstance(body.get("keys"), list):
        raise ValueError("the keys URL did not serve a JWK Set")
    return body

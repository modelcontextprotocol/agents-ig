# call-statements-python

A Python implementation of the `io.modelcontextprotocol/call-statements` extension, revision 0.6
([agents-ig#31](https://github.com/modelcontextprotocol/agents-ig/pull/31),
`proposals/0000-amep-evidence-extension.md`), on the extension points of the
[MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) (SEP-3371,
python-sdk#4137).

A server that opts in returns one signed **call statement** per `tools/call`: whether the call
ran (`completed`, `not_executed` or `failed_after_effects`), how many effects it had, and the
SHA-256 of the arguments as the server received them. It is the second implementation of the
proposal, written from the proposal text. The first is the TypeScript reference on the
TypeScript SDK's extension API.

## Install

The SDK's extension points are on `main` but not yet in a release, so the package pins the merge
commit of python-sdk#4137 (`f0f5f917`):

```bash
uv venv && uv pip install -e ".[test]"
```

When a release carries the extension points, the pin becomes a version range.

## Server

```python
import time
from mcp.server import MCPServer
from mcp_call_statements import CallStatements, SigningKey, current_call, record_no_effect, serve_key_set
from mcp_types import ToolAnnotations

now = int(time.time())
key = SigningKey.generate("tickets-observer-1", nbf=now, exp=now + 90 * 86400)
statements = CallStatements(
    key,
    keys_url="https://tools.example/.well-known/call-statement-keys.json",
    observed_by="server:tickets.example",
)
mcp = MCPServer("tickets", extensions=[statements])
statements.use_tool_annotations(mcp)   # reads readOnlyHint from the tools' registrations
serve_key_set(mcp, statements, "/.well-known/call-statement-keys.json")


@mcp.tool()
def close_ticket(ticket: str) -> str:
    call = current_call()
    if ticket.startswith("locked-"):
        call.not_executed()          # refused before doing anything
        raise ValueError("ticket is locked")
    tickets.close(ticket)            # the effect
    call.effect()                    # recorded once it has happened
    return "closed"


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True))
def get_ticket(ticket: str) -> str:   # no effects, by the server's own declaration
    return tickets.get(ticket)


@mcp.tool()
def reopen_ticket(ticket: str) -> str:
    if tickets.is_open(ticket):
        record_no_effect()           # this call had no effects, and the tool knows it
        return "already open"
    tickets.reopen(ticket)
    current_call().effect()
    return "reopened"
```

What the extension does:

- **Negotiation.** `settings()` gives `{revision: "0.6", keys, receiptRecovery}`, which the SDK
  advertises in `server/discover` (2026-07-28) or in the `initialize` result (2025-11-25 and
  earlier). A call gets a statement only if the client advertised revision `"0.6"` with
  `wantsReceipts: true`: from the request's `_meta` client capabilities on 2026-07-28, which are
  authoritative for that request, and from `initialize` on earlier versions. A client revision
  the server does not know does not enable the extension.
- **Invocation identifier.** Taken from `params._meta["io.modelcontextprotocol/invocation-id"]`
  (a string of at most 256 characters, in NFC) and echoed in the statement. It is a correlation
  value only, never used for authorization. A call without one gets no statement.
- **`args_digest`.** The middleware reads the raw request params, so the digest is SHA-256 over
  the RFC 8785 (JCS) form of the arguments exactly as received, before validation or defaults
  (`{}` when there were none). JCS is implemented in `jcs.py` and tested against the RFC 8785
  number vectors. Arguments holding a number outside I-JSON (an `int` beyond ±(2^53 − 1), or a
  `float` beyond it or not finite, such as `1e21` or `inf`) canonicalize differently across
  implementations (AMEP spec 12.1, "Number range"); `1e400` is worse than imprecise, since
  JavaScript parses it to `Infinity` and `JSON.stringify` writes that as `null`, changing its
  type. The call still runs, and the statement carries `args_unbound: "non_ijson_number"` instead
  of `args_digest`, with `args_unbound_paths`: the JSON Pointer (RFC 6901) of each such number,
  sorted by UTF-16 code units, never its value (`{"order": {"lines": [{"qty": 1}, {"qty": 2**60}]}}`
  gives `["/order/lines/1/qty"]`). Member names are copied as they arrived, never normalized.
- **Dispositions.** The tool says what it did through `current_call()`:

  | The call | Statement |
  |---|---|
  | returned a normal result after recording effects | `completed`, with the count |
  | failed after recording effects | `failed_after_effects`, with the count |
  | said `not_executed()`, with no effects | `not_executed`, 0 |
  | returned a normal result with no effects, and called `record_no_effect()` | `completed`, 0, `effects_basis: "tool_affirmed"` |
  | returned a normal result with no effects, from a tool registered with `readOnlyHint: true` | `completed`, 0, `effects_basis: "declared_readonly"` |
  | called `unknown()` | none |
  | returned a normal result with nothing recorded and nothing known | none |
  | failed with nothing recorded and nothing said | none |

  The last two rows are deliberate: a tool that crashed, or simply forgot `effect()`, may have
  executed an effect it never recorded, so the server cannot tell, and it returns no statement
  rather than a wrong claim that nothing ran. Effects recorded in a call that also called
  `record_no_effect()` are a tool bug: the effects are signed, and a warning is logged on the
  `mcp_call_statements` logger.

  `effects_basis` is inside the signature, and only on `completed` with 0. Neither value this
  package signs is proof that nothing happened: `declared_readonly` is a hint given at
  registration, and `tool_affirmed` is the tool's own word about the call. The third value,
  `ledger_observed`, is for an effect ledger independent of the tool, which this package doesn't
  have, so it never signs it.
- **Signing.** Ed25519 over `"AMEP-v0.3" 0x00 "call_statement" 0x00 || JCS(statement without
  proof)`, with `proof: {alg: "Ed25519", kid, v: 2, sig}` and `sig` in lowercase hex. Minting
  refuses impossible statements (`not_executed` with effects, a key without the `observer` role,
  numbers outside the I-JSON safe range, strings not in NFC).
- **Key set.** `key_set()` is a JWK Set (RFC 7517 §5) with RFC 8037 Ed25519 keys and the
  extension's `roles`, `nbf`, `exp` and `revoked`. The `keys` URL must be HTTPS; plain HTTP is
  accepted on the server side for a loopback host only (`localhost`, `127.0.0.0/8`, `[::1]`), for
  servers tested on the machine they run on.
- **Recovery.** Each statement is stored before the result is returned (in memory for a week by
  default; pass your own `StatementStore` for durable storage) and served through
  `resources/read` at `receiptRecovery` (`amep-receipt://{invocation}`) as
  `{"call_statement": {...}}`. These resources are never listed. A statement for a call that
  ended in a JSON-RPC error, but whose outcome is known, is stored too, so it can be recovered.

Composition with Tasks is not implemented here: this package signs statements for direct calls
only, and never sets `task` (the proposal allows that).

## Client

```python
from mcp import Client
from mcp_call_statements import CallStatementsClient

async with Client(url, extensions=[CallStatementsClient()]) as client:
    await client.call_tool("close_ticket", {"ticket": "T-78"})
    statements = client.extension(CallStatementsClient)
    sent = statements.last                            # invocation, arguments, statement
    verdict = await statements.check(sent.invocation)  # fetches the key set over HTTPS
    if verdict.evidence and verdict.arguments_match:
        print(verdict.disposition, verdict.effect_count)
```

The client advertises `{revision: "0.6", wantsReceipts: true}` and gives every `tools/call` a
fresh invocation identifier (`i-` and 128 random bits in base64url) unless the caller set one. A
malformed statement never fails the call. `recover(invocation)` reads a lost statement through
`resources/read`; when that fails, the outcome is not established, which is neither evidence that
the call ran nor that it didn't.

## Checking a statement

`check_statement(statement, key_set, invocation=..., arguments=...)` runs the proposal's four
steps with no SDK involved:

1. `invocation` equals the identifier sent;
2. `args_digest` equals the SHA-256 of the JCS form of the arguments sent. A statement with
   `args_unbound` instead, for arguments that hold numbers outside I-JSON at exactly the paths in
   `args_unbound_paths`, leaves the binding not established (`arguments_match` is `None`,
   `arguments_unbound` is `True`), never a mismatch. If the arguments sent hold no such number,
   or hold them at other paths, the server received other arguments. Only the caller, holding the
   arguments it sent, can check this: with `check_arguments=False` (a third party holding only
   the statement), `arguments_unbound` is `True` but unverified, a reason the signer asserts;
3. `proof.kid` names exactly one key in the set, whose `alg` equals `proof.alg`, with the
   `observer` role, not revoked, with `nbf <= t < exp`, and the signature verifies. Ed25519
   acceptance is strict: canonical `R` and `S`, and no small-order or non-canonical public keys.
   Any other `alg` is reported as unsupported;
4. the disposition and count are possible, and `effects_basis` is present exactly for `completed`
   with 0, with a known value; otherwise the statement is malformed. `CheckResult.effects_basis`
   reports it, so a completed/0 outcome is never read without its source.

A call that came back with no statement is unattested: `Statements.check` says so, and nothing,
least of all `not_executed`, is inferred from the silence.

Failing step 1 or 3 means the statement is not evidence. Passing them but failing step 2 is
evidence of a different fact, that something between client and server changed the arguments
(`arguments_match` is `False`), as the proposal says (Checking a Statement).

From the command line:

```bash
call-statements-check --statement statement.json --keys jwks.json \
    --invocation i-RjQ2kcUM5rdq4lgZo4xZKw --arguments args.json
```

Exit status 0 is evidence for the call described, 2 is evidence that the arguments were changed,
and 1 is not evidence.

## Tests and conformance

```bash
.venv/bin/python -m pytest
```

190 tests: the RFC 8785 vectors, signing and the checking steps (including tampered statements,
key windows, revocation, roles and strict Ed25519), and the extension end to end on the SDK's own
`Client` and `MCPServer`, in-process and over JSON-RPC streams, on both 2026-07-28 and 2025-11-25.

The conformance fixture (`call-statements-fixture`, in `conformance_fixture.py`) serves the
diagnostic tool `call_statements_conformance_fixture` (`{outcome, effects}`) over streamable
HTTP, with its key set on the loopback address. Against the scenario `sep-9997-call-statements`
(the conformance PR for this extension):

```bash
call-statements-fixture --port 3420
node dist/index.js server --url http://127.0.0.1:3420/mcp \
    --scenario sep-9997-call-statements --spec-version 2026-07-28 --force
node dist/index.js server --url http://127.0.0.1:3420/mcp \
    --scenario sep-9997-call-statements --spec-version 2025-11-25 --force
```

Both pass 28/28, including the no-statement row for `no_basis`. The two Composition with Tasks rows are
skipped, because this package doesn't run tasks and its fixture has no task tool. (`--force` is needed
because extension scenarios are not on the spec timeline.)

## Interoperability with the TypeScript reference

Checked both ways, on 2026-07-28 and 2025-11-25 over streamable HTTP:

- This package's client called both conformance fixtures (Python and TypeScript). Every
  statement returned, and every one recovered through `resources/read`, passed this package's
  checker, and the `unknown` outcome got no statement from either server.
- The TypeScript reference's checker (`checkStatement` in `packages/mcp-evidence`) accepted all
  16 statements (8 from each server), and rejected copies with a changed count, another
  invocation, changed arguments or a corrupted signature.
- `args_digest` over ten sets of awkward arguments (number formatting, escapes, UTF-16 member
  order, non-BMP characters) equals the digest from the JCS in the conformance suite in all ten.

Two differences between the implementations came up, both where the proposal is quiet, and both
are now settled the same way in each (the proposal's Result Metadata, requirements 4 and 5, in
revision 0.6):

- A successful call with no effects recorded is `completed` with `effect_count: 0` only when the
  server knows the tool has none (`readOnlyHint: true`, or `record_no_effect()`), and says which in
  `effects_basis`; otherwise no statement, which a client grades unattested. `not_executed` is
  for a refusal before acting only.
- Arguments holding a number outside I-JSON get `args_unbound: "non_ijson_number"`, with
  `args_unbound_paths`, and no `args_digest`, and the call is never failed for it.

`effects_basis`, `args_unbound_paths` and the unattested grade were suggested by Brandon
(Voicescape) in review of the proposal.

## License

Apache-2.0, as the rest of this repository.

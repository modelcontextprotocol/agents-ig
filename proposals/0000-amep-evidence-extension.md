# AMEP Evidence Extension: Signed Call Statements for Tool Calls

- **Status**: Draft
- **Type**: Extensions Track
- **Created**: 2026-11-21
- **Revised**: 2026-12-11 (revision 0.5: official identifier, declared signature algorithm, JWK Set; see [Changes in revision 0.5](#changes-in-revision-05), and its [clarifications](#clarification-to-revision-05), including [composition with Tasks](#composition-with-tasks))
- **Author(s)**: Staford Titus Selvaraj ([@stafordtituss](https://github.com/stafordtituss))
- **Sponsor**: Luca Chang ([@LucaButBoring](https://github.com/LucaButBoring))
- **Associated Working Group**: MCP Agents Working Group
- **Proposed Extension Identifier**: `io.modelcontextprotocol/call-statements`
- **PR**: [#31](https://github.com/modelcontextprotocol/agents-ig/pull/31)

## Abstract

This proposal defines an optional MCP extension in which a tool server returns, for each `tools/call`, one **signed call statement**: whether the call ran (`completed`, `not_executed` or `failed_after_effects`), how many effects it had, and the SHA-256 digest of the arguments exactly as the server received them. The statement is signed with a key the server publishes, and it is also kept by the server so a client whose response was lost can fetch it.

Anyone holding the statement can check it with standard tools and no other software: recompute the digest of the arguments that were sent, and verify one signature (Ed25519, which every checker supports, or ML-DSA-65 where the server's key declares it). The extension adds no methods and uses only capability negotiation and `_meta`. Peers that don't advertise it behave exactly as today.

This is the first piece of a larger design. Signed receipts of each effect, references to the authority a call is made under, and amounts for payments build on it and are left to later proposals ([Later Pieces](#later-pieces)).

## Motivation

When an agent calls a tool, three questions come up afterwards, and MCP has no record that answers them from the server's side:

1. **Did it run?** A timeout, a lost response or an error result looks the same to the client whether the tool did nothing or did something and then failed. A retry can then repeat an effect that already happened, or a refusal can be reported upstream as a success.
2. **With which arguments?** Gateways, proxies and guardrails sit between the client and the server and may rewrite a call. Nothing lets the client show that the server acted on the arguments it sent.
3. **Who says so?** The only record is usually written by the agent's own runtime, which is the party whose behaviour is in question.

A signed statement from the server, bound to the exact arguments it received and stored before the result is returned, answers all three. It is small enough for a server to adopt without taking on anything else, and it is checkable by any implementer without trusting the author of this proposal or any particular verifier.

## Specification

The key words MUST, MUST NOT, SHOULD, SHOULD NOT and MAY are to be interpreted as described in RFC 2119 and RFC 8174.

### Extension Identifier

`io.modelcontextprotocol/call-statements`

The `_meta` keys this extension defines use the same reserved `io.modelcontextprotocol/` prefix. Implementations of revision 0.3 used `io.github.stafordtituss/amep-evidence` and `io.github.stafordtituss/amep-*` keys; whether to accept those names during a transition is [Open Question 4](#open-questions). This revision does not require it.

### Capability Negotiation

Negotiation follows MCP's [Extension Negotiation](https://modelcontextprotocol.io/specification/2026-07-28/basic/versioning#extension-negotiation):

- **Protocol `2026-07-28` and later.** The server advertises its settings in `capabilities.extensions` of its `server/discover` result. The client advertises its settings on each request, in `_meta["io.modelcontextprotocol/clientCapabilities"].extensions`. The per-request client capabilities are authoritative for that request.
- **Protocol `2025-11-25` and earlier.** Both sides use `capabilities.extensions` in the `initialize` request and result, as many SDKs already do ([Initialization-Based Versions](https://modelcontextprotocol.io/extensions/overview#initialization-based-versions)).

**Server settings:**

```json
"extensions": {
  "io.modelcontextprotocol/call-statements": {
    "revision": "0.5",
    "receiptRecovery": "amep-receipt://{invocation}",
    "keys": "https://tools.example/.well-known/call-statement-keys.json"
  }
}
```

| Field | Type | Meaning |
|---|---|---|
| `revision` | string | This document defines `"0.5"`. A peer that receives a revision it does not know SHOULD NOT enable the extension. |
| `receiptRecovery` | string, optional | URI template under which the server serves each call's statement through `resources/read` ([Recovery](#recovery)). Absent when the server does not serve statements that way. |
| `keys` | string (HTTPS URL) | Where the server publishes its key set ([Key Set](#key-set)). |

Advertising the extension means the server returns a call statement for every call that carries an invocation identifier from a client that asked for statements ([Result Metadata](#result-metadata-the-call-statement)).

**Client settings:**

```json
"io.modelcontextprotocol/call-statements": { "revision": "0.5", "wantsReceipts": true }
```

A server MUST NOT include statements unless the client advertised `wantsReceipts: true` for the request. (The member keeps its revision 0.3 name; see [Open Question 2](#open-questions).)

**Discovery and filtering.** Because the server's settings appear in `server/discover`, and can be repeated in a Server Card or registry listing, a client can learn before calling any tool whether a server signs call statements, and MAY prefer or require such servers, for example only for tools whose effects it considers high-impact.

### Request Metadata

A client or gateway that has advertised the extension SHOULD include in a `tools/call` request's `params._meta`:

| Key | Value |
|---|---|
| `io.modelcontextprotocol/invocation-id` | string, at most 256 characters: a fresh random nonce for this call, of at least 128 bits from a cryptographically secure random number generator, encoded in base64url or hex (for example `i-` followed by 16 random bytes in base64url: `i-RjQ2kcUM5rdq4lgZo4xZKw`) |

The identifier is a nonce, not a digest: it must exist before the call is sent and must not be predictable, so it is generated, never computed from the call. No party recomputes it. The server echoes it in the statement, and a checker compares the two for equality ([Checking](#checking-a-statement), step 1). The value that checkers do recompute is `args_digest`, the SHA-256 of the arguments.

The identifier is deliberately not the JSON-RPC request `id`, which is chosen per session, reused across sessions, and rewritten by proxies, so it cannot bind a statement to one call. A server MUST treat the identifier as a correlation value only and MUST NOT use it for authorization.

### Result Metadata: the Call Statement

For every `tools/call` that carried an invocation identifier, from a client that set `wantsReceipts`, the server MUST return a call statement in the result's `_meta`, except for a call whose outcome is unknown, which gets none (requirement 2 below):

```json
"_meta": {
  "io.modelcontextprotocol/call-statement": {
    "id": "server:tickets.example:c-78",
    "kind": "call_statement",
    "invocation": "i-RjQ2kcUM5rdq4lgZo4xZKw",
    "args_digest": "a91c…",
    "observed_by": "server:tickets.example",
    "disposition": "completed",
    "effect_count": 1,
    "t": 1767225611,
    "proof": { "alg": "Ed25519", "kid": "tickets-observer-1", "v": 2, "sig": "…" }
  }
}
```

| Field | Meaning |
|---|---|
| `invocation` | MUST equal the request's `io.modelcontextprotocol/invocation-id`. |
| `args_digest` | Lowercase hex SHA-256 of the RFC 8785 (JCS) form of the `arguments` object exactly as the server received it, before any defaults are applied (`{}` when the request had none). Absent only when `args_unbound` is present. |
| `args_unbound` | Present only instead of `args_digest`, when the arguments hold a number outside I-JSON: `"non_ijson_number"` ([Clarification 6](#clarification-to-revision-05)). |
| `args_unbound_paths` | Present exactly when `args_unbound` is: the JSON Pointers (RFC 6901) of those numbers, never their values, sorted by UTF-16 code units ([Clarification 6](#clarification-to-revision-05)). |
| `disposition` | `completed`; `not_executed`, when nothing was executed (for example after a validation error or a refusal); or `failed_after_effects`, when the call failed after executing the effects it counts. |
| `effect_count` | The number of effects the server executed for this call: `0` when `not_executed`. |
| `effects_basis` | Present exactly when `disposition` is `completed` and `effect_count` is `0`: how the server knows there were no effects, `declared_readonly`, `tool_affirmed` or `ledger_observed` ([Clarification 5](#clarification-to-revision-05)). |
| `task` | Present only when the call ran as a task ([Composition with Tasks](#composition-with-tasks)): the task identifier the server assigned. MUST NOT be present otherwise. |
| `observed_by` | An identifier of the server. |
| `t` | The time of the statement, in seconds since the epoch. |
| `proof` | The signature ([Signing](#signing)). |

Requirements:

1. **Minting.** The statement MUST be produced on the execution path, by the code that performs the call, and stored before the result is returned. A statement reconstructed afterwards from logs attests to the logging pipeline, not to the call, and MUST NOT be returned under this key.
2. **Honest dispositions.** A server MUST NOT sign `not_executed` for a call that executed any effect. When it cannot tell whether an effect happened (for example after a crash in a downstream system), it MUST NOT return a statement for that call: no statement is reported as "not established", which is safe, while a wrong `not_executed` is not. This includes a call that succeeded with nothing known about its effects ([Clarification 5](#clarification-to-revision-05)): a successful result may carry no statement when its effects were neither declared, affirmed, nor ledger-observed, so there is no `effects_basis` to sign. Such a call gets neither `completed` with `effect_count` 0 nor `not_executed`. A client that receives a successful result with no statement SHOULD show the result and mark its effects as unconfirmed (unattested), for example "Done, no proof yet about side effects", and MUST NOT present the call as having had no effects. From Maxim Frolov and Brandon (Voicescape) in review.
3. **Canonical data.** Numbers MUST be within the I-JSON safe range (RFC 7493), member names MUST be unique, and identifiers MUST be in Unicode NFC, so that every checker canonicalizes the statement identically.

### Signing

The signature scheme is declared, not fixed. `proof.alg` names it, and it MUST equal the `alg` of the signing key in the server's key set (no negotiation, as in AMEP Section 12.2). Two values are defined:

| `alg` | Scheme | Support |
|---|---|---|
| `Ed25519` | EdDSA with Ed25519 (RFC 8032; the JOSE name of RFC 9864) | Every checker MUST support it. |
| `ML-DSA-65` | ML-DSA-65 (FIPS 204), with an empty context string, as in RFC 9964 | OPTIONAL for servers and checkers. |

Whatever the algorithm, the signature covers the same bytes: `"AMEP-v0.3" 0x00 "call_statement" 0x00` followed by the JCS form of the statement without its `proof` member. The prefix means a signature the same key made for anything else can never be presented as a statement. `proof.kid` names the key, `proof.v` is `2`, and `proof.sig` is the signature in lowercase hex.

The signing key's roles MUST include `observer`. A server that signs with ML-DSA-65 should expect checkers without it to treat its statements as not evidence ([Checking](#checking-a-statement)); a server that needs every client to be able to check its statements signs with Ed25519.

AMEP's core specification already declares the algorithm per key, requires Ed25519 of verifiers and lists ML-DSA as optional. Its reference verifiers check Ed25519 only today: this extension declares `ML-DSA-65`, and verifier support in AMEP is to follow.

### Checking a Statement

A client, gateway or auditor checks a statement in four steps, with standard tools:

1. **It is for this call:** `invocation` equals the identifier the client sent.
2. **It is for these arguments:** the SHA-256 of the JCS form of the arguments the client sent equals `args_digest`. A mismatch means something between the client and the server changed the call (see below).
3. **It is signed:** the key named by `proof.kid` is in the server's key set, declares the same `alg` as `proof.alg`, has the `observer` role, is not revoked, and is inside its `nbf`–`exp` window at `t`; and the signature verifies under it. For Ed25519, acceptance follows AMEP's exact rule (canonical `R` and `S`, no small-order keys), so that every checker accepts the same signatures.
4. **What it says:** `completed` with a count, `not_executed`, or `failed_after_effects` with a count.

A statement that fails step 1 or 3 is not evidence. A client MUST NOT treat it as one, and SHOULD record why the check failed.

A statement that passes steps 1 and 3 but fails step 2 is evidence, of a different fact: the server signed for this invocation, but for arguments other than those the client sent, so something between them changed the call. The client MUST NOT read the statement as describing the call it sent, and SHOULD keep the statement and record the mismatch as evidence that the arguments were changed in transit, rather than discard it. AMEP evaluates it this way in its conformance vectors: where the statement reports effects, the call is a violation of the grant's scope (invariant I2, `arguments-rewritten-in-transit`); where it reports `not_executed`, nothing happened under the changed arguments and the outcome is not established (I7, `arguments-rewritten-in-transit--nothing-executed`). A hop that rewrites calls deliberately, such as a guardrail, should keep its own signed record of the rewrite ([Security Implications](#security-implications)). A statement whose `alg` the checker does not support is likewise not evidence: the checker SHOULD record the reason as an unsupported algorithm, and treats the call's outcome as not established, exactly as if no statement had arrived. Statements are audit data: clients SHOULD NOT place them in the model's context.

A recipe for steps 2 and 3 (Ed25519) with `jq`, `xxd`, `shasum` and OpenSSL alone is published with AMEP: [Verifying AMEP evidence by hand](https://github.com/stafordtituss/amep/blob/main/spec/verify-by-hand.md). AMEP's conformance suite includes call-statement vectors: a statement bound to another invocation, one signed by a key without the `observer` role, an unknown disposition, a negative count, and `not_executed` with a non-zero count.

### Recovery

A server MUST persist each call's statement before returning the result, for a retention period it documents, and SHOULD serve it through `resources/read` at the URI it advertised in `receiptRecovery`, with `{invocation}` replaced by the URL-encoded invocation identifier. The resource body is `{"call_statement": {...}}` as JSON. A client whose response was lost after the tool ran reads it there. The server MUST NOT list these resources. Invocation identifiers are unguessable, and a statement carries a digest of the arguments, never the arguments themselves. No new method is needed.

When the statement can't be recovered (the server doesn't advertise `receiptRecovery`, the read fails, or the resource is not found), the client MUST treat the call's outcome as **not established**. It MUST NOT read the absence as evidence that the call did not run, nor as evidence that it did. Whether to retry is then the client's own decision, as for any lost response, and a client SHOULD NOT automatically retry a call whose effects it considers high-impact.

### Composition with Tasks

When a `tools/call` is run as a task, the result the client finally receives is still a `CallToolResult`, the one the Tasks extension returns for the completed task. The call statement rides in that result's `_meta`, with the same semantics as for a call that completes directly:

1. **Binding.** The statement names the invocation identifier of the original `tools/call` request in `invocation`, and the task identifier in `task`. Both are inside the signature, so a statement for one task can't be presented for another, and a verifier can join the statement to the task's own records. A client whose response to the initial request was lost, and so never learned the task identifier, can still recover the statement by invocation identifier ([Recovery](#recovery)).
2. **When it is minted.** The statement is minted when the task reaches a terminal status, on the execution path, and stored before the terminal result is first returned. The response that creates the task carries no statement. While the task is still working or waiting for input, there is no statement, and the outcome is not established. There is deliberately no in-progress disposition: a statement is an account of a finished call, and an intermediate state would add nothing a verifier can rely on. Brandon (Voicescape) put the rule as "prepared versus readable": a server may prepare the statement when the work resolves, but the statement is readable as the call's outcome, in the result or through `resources/read`, only once the task store has recorded the terminal status. A statement that is readable while `tasks/get` still reports the task as working is premature closure. A binding from the statement to the task's terminal record is planned; once it is defined, a missing or mismatched binding reads as unresolved, never as a pass.
3. **Terminal statuses.** A task that completed is `completed`. A task that failed or was cancelled before executing any effect is `not_executed`, and one that failed or was cancelled after executing effects is `failed_after_effects`, with its `effect_count`. Requirement 2 of [Result Metadata](#result-metadata-the-call-statement) applies: a server that cannot tell whether a cancelled task executed an effect returns no statement. So does a task that completed with nothing known about its effects ([Clarification 5](#clarification-to-revision-05)): a successful result may carry no statement when its effects were neither declared, affirmed, nor ledger-observed. `tasks/get` then reports the task `completed`, its result carries no statement, and none is recoverable through `resources/read`. A client SHOULD show the task's result and mark its effects as unconfirmed (unattested), and MUST NOT present the task as having had no effects.
4. **Retention.** A statement outlives its task. It stays recoverable through `resources/read` for the server's documented retention period, even after the task has expired and the Tasks extension no longer returns it.
5. **One task per invocation.** A server MUST treat the invocation identifier as an idempotency key for task creation. A `tools/call` that repeats an invocation identifier the server has already accepted MUST NOT create a second task or execute again: the server returns the existing task, or its result once terminal. A repeat whose `args_digest` differs MUST be rejected. Without this, a client retrying after a lost response creates a second task that may execute the same effects again, and the two tasks' statements share one invocation identifier. The task a repeat returns may carry the status it had when it was created, for example `working` for a task that has since completed. So the answer to a repeat MUST name the state it reports, in the `_meta` member `io.modelcontextprotocol/snapshot`: `{"status": ..., "as_of": ...}`, where `status` is the task status the answer reports and `as_of` is when the server read it, as an RFC 3339 time: when it recorded the task at creation, or when it read its task store for this answer. A server that can read its task store when it answers the repeat SHOULD report the current status. A client MUST NOT take a status as current beyond its `as_of`, and learns the current status, and once the task is terminal its result and statement, with `tasks/get`; a repeat's answer without `snapshot`, from a server written before this rule, reports a status of unknown age. Found by Maxim Frolov on SDK 2.6.0, where a repeat after the task completed returned `working`, the next `tasks/get` returned `completed`, and the tool ran once. Naming the state is from Brandon (Voicescape), who put the failure as "prepared versus readable" one layer out: a caller reading only the answer can't tell "still working" from "was working when first recorded".

Neither extension depends on the other: a server that supports Tasks but not this extension behaves as before, and one that supports this extension but not Tasks signs statements for direct calls only.

### Key Set

The `keys` URL serves a JWK Set ([RFC 7517 §5](https://www.rfc-editor.org/rfc/rfc7517#section-5)). Each key carries `kid` and `alg`, which declares the key's signature algorithm. This extension adds three members to each JWK, as RFC 7517 §4 allows:

| Member | Meaning |
|---|---|
| `roles` | Array of strings. A key signs call statements only if it includes `observer`. |
| `nbf`, `exp` | Seconds since the epoch. The key is valid from `nbf` (inclusive) to `exp` (exclusive). |
| `revoked` | Boolean. A key whose `revoked` is present and not `false` is revoked. |

A client MUST fetch the key set over HTTPS, with one exception for local development and testing. A server running on a loopback host (`localhost`, `127.0.0.1` or `[::1]`) MAY advertise a `keys` URL with plain HTTP to a loopback host, as OAuth allows for loopback redirect URIs ([RFC 8252, Section 7.3](https://www.rfc-editor.org/rfc/rfc8252#section-7.3)), and a client connected to that server MAY fetch it. Traffic to a loopback address never leaves the machine, so no network attacker can substitute the keys. A client MUST NOT fetch a plain-HTTP `keys` URL advertised by a server that is not itself on a loopback host: such a URL would point the client at its own machine. Step 3 of [Checking a Statement](#checking-a-statement) says how these members are used.

*Non-normative example*, with an Ed25519 key (RFC 8037) and an ML-DSA-65 key (RFC 9964):

```json
{
  "keys": [
    {
      "kty": "OKP", "crv": "Ed25519", "x": "<32-byte public key, base64url>",
      "kid": "tickets-observer-1", "alg": "Ed25519", "use": "sig",
      "roles": ["observer"], "nbf": 1767225600, "exp": 1798761600, "revoked": false
    },
    {
      "kty": "AKP", "pub": "<1952-byte public key, base64url>",
      "kid": "tickets-observer-pq-1", "alg": "ML-DSA-65", "use": "sig",
      "roles": ["observer"], "nbf": 1767225600, "exp": 1798761600, "revoked": false
    }
  ]
}
```

AMEP's own key set (spec Section 12.4) carries the same members, with Ed25519 keys in hex. Converting between the two is a re-encoding of the key.

### End-to-End Flow

```mermaid
sequenceDiagram
    participant C as Client or gateway
    participant S as Tool server
    participant K as Key set (HTTPS)

    C->>S: tools/call, _meta: invocation-id (fresh 128-bit nonce), clientCapabilities with wantsReceipts
    S->>S: execute the tool
    S->>S: mint the call statement on the execution path, sign it, store it
    S-->>C: result, _meta: call-statement
    C->>K: fetch the key set (cached)
    Note over C: 1. invocation equals the id sent<br/>2. SHA-256(JCS(arguments sent)) equals args_digest<br/>3. proof verifies under an observer key with the same alg, in its window, not revoked<br/>4. read disposition and effect_count

    alt response lost (timeout, dropped connection)
        C->>S: resources/read at the receiptRecovery URI for the invocation id
        alt statement served
            S-->>C: resource contents with the call statement
            Note over C: check steps 1 to 4 as above
        else not advertised, not found, or read fails
            Note over C: outcome not established, not evidence of non-execution
        end
    end
```

### Partial Adoption and Graceful Degradation

- If either peer does not advertise the extension, both behave as if it did not exist.
- A deployment does not need every server to support it. Calls to servers without it carry no server-signed statement, and an auditor reports what they did as not established. Missing evidence is never treated as permission.
- A malformed statement MUST NOT cause the tool call to fail. The client ignores it and SHOULD log the problem.

## Later Pieces

The full design, reviewed in this PR as revision 0.3, is kept unchanged at [revision 0.3 of this proposal](https://github.com/stafordtituss/agents-ig/blob/3da8d14/proposals/0000-amep-evidence-extension.md), so the review comments below stay in context. Each later piece builds on the call statement and would be its own proposal:

1. **Effect receipts:** one signed receipt per effect, saying what the server actually executed (action, resource, effect class, data released). The statement's `effect_count` already makes a missing or extra receipt detectable.
2. **Binding to a signed invocation and an authority:** an invocation digest and a mandate reference in the request, so a statement or receipt binds to one signed call and the authority it was made under.
3. **Amounts:** a defined `value` on financial effects, so a mandate can cap amounts per call and per period. This answers the payments review below; the semantics live in AMEP, and the extension stays a carrier.

## Rationale

**Why call statements first.** They answer the questions every deployment has (did it run, with which arguments) without taking a position on how authority is described. They are checkable by an implementer who was never on a call and trusts neither the author nor any verifier. And they are the piece the blind interoperability run below tested.

**Why an extension, not core.** Most deployments don't need signed statements, and requiring every server to manage signing keys would add cost for no benefit. The intended destination is Stable, not Core.

**Why `_meta`, not a new method.** A statement belongs to the call it describes. Returning it on that call's result needs no extra round trip, and recovery reuses `resources/read`.

**Why the server signs.** The server is the only party that knows whether it acted, and it is separate from the agent and its host. A record written by the agent's runtime is the account of the party whose behaviour is in question.

**Why a declared algorithm.** Statements are audit records and may need to be checked years later. Declaring the algorithm per key lets a server move to ML-DSA-65 without a new revision, while Ed25519 as the one algorithm every checker supports keeps any two implementations able to check each other.

**Why a JWK Set.** It is the standard format for publishing public keys, and existing libraries parse it. The extension adds only what JWK lacks: roles and a validity window with revocation.

**Alternatives considered.**
- *OpenTelemetry spans:* good for correlation, but unsigned and mutable, so they can't be checked offline. Complementary: the invocation identifier can be carried as a span attribute.
- *SCITT transparency logs:* complementary. A statement can be registered as a SCITT signed statement, which also makes a dropped statement detectable.
- *A new `tools/statement` method:* adds a round trip and a race between a call and its statement.

## Backward Compatibility

No backward-compatibility concerns for MCP. The extension is opt-in on both sides, adds no methods, and changes no existing message.

Implementations of revisions 0.3 and 0.4 used the identifier `io.github.stafordtituss/amep-evidence` and an AMEP-format key set. Because the identifier has changed, a 0.5 peer and an earlier peer do not see each other's extension and fall back to core behaviour ([Partial Adoption](#partial-adoption-and-graceful-degradation)). The statement itself, its signing input and the meaning of each field are unchanged, except that `proof.alg` may now be `ML-DSA-65`.

## Security Implications

- **Correlation identifiers are not credentials.** Servers must not grant or widen access based on `io.modelcontextprotocol/invocation-id`.
- **Trust in the key set rests on HTTPS.** A statement shows what the server attests. It protects against a misbehaving agent, host or intermediary, not a dishonest server. Deployments needing more can anchor key sets or statements in a transparency log.
- **Key compromise.** A stolen `observer` key could forge statements for that server. Servers should keep observer keys separate from TLS and OAuth keys, rotate them, and mark revoked keys in the key set.
- **Algorithm choice.** Each key's algorithm is fixed in the key set, so a statement can't be downgraded to a weaker algorithm by relabelling `proof.alg`. A statement signed with Ed25519 is only as durable as Ed25519. Statements that must stay checkable for a long time can be signed with ML-DSA-65, or registered in a transparency log while the signature is still trusted.
- **Tampering in transit.** `args_digest` exposes any hop that changes a call's arguments. A gateway that rewrites requests deliberately (for example, a guardrail) should keep its own signed record of the rewrite.
- **Privacy.** A statement carries a digest of the arguments, never the arguments. Guessable arguments (an id from a small set) could be found by hashing candidates; servers with such tools should document it.

## Reference Implementation

- **TypeScript:** on the SDK's extension API from typescript-sdk#2820 (`{ id, setup(ctx) }`, `ctx.capability(...)`, `ctx.use("tools/call", ...)`), in `packages/mcp-evidence` of https://github.com/stafordtituss/amep. The middleware sees the raw request, so `args_digest` covers the arguments exactly as sent. A thrown tool error with nothing recorded signs no statement. 40 tests pass against the SDK's `main`, over in-memory, HTTP and stdio transports and both protocol eras, including recovery of a lost response through `resources/read`. Revision 0.5 is implemented in stafordtituss/amep#158 (`packages/mcp-evidence` 0.2.0-alpha.1): the `io.modelcontextprotocol/` identifiers, the JWK Set, a declared `proof.alg` with Ed25519 implemented and other algorithms reported as unsupported, and recovery. 59 tests pass against the SDK, over in-memory, HTTP and stdio transports and both protocol eras. Composition with Tasks (items 1 and 5: `task` in the statement, one task per invocation) is implemented in stafordtituss/amep#171, with 9 more tests (68 in all); the SDK carries the Tasks wire types but runs no tasks itself, so the server's task runner calls the extension at the terminal status.
- **Further implementations:** a standalone TypeScript package ([`packages/call-statements-typescript`](https://github.com/stafordtituss/agents-ig/tree/call-statements-typescript/packages/call-statements-typescript)) and a Python package on python-sdk's extension points from python-sdk#4137 ([`packages/call-statements-python`](https://github.com/stafordtituss/agents-ig/tree/call-statements-python/packages/call-statements-python)), prepared for this repository's `packages/` folder. These and `packages/mcp-evidence` are all by the author of this proposal. The TypeScript and Python packages each pass the conformance scenario `sep-9997-call-statements` (modelcontextprotocol/conformance#640), 27 of 27 checks on both protocol eras, and a cross-check between them, over HTTP on both eras, agrees on every case, including those of clarifications 5 and 6. Re-run after `effects_basis` and `args_unbound_paths` were added, it agrees on all 38 rows (19 cases on each era), down to each `effects_basis` and each list of paths, including nested arrays and escaped member names. The Python checker and both TypeScript checkers accept all 68 statements, and every one of them reads a big number moved to a new path as a rewrite; the TypeScript checkers also refuse every tampered copy, including a dropped or upgraded `effects_basis` and edited or dropped paths. Voicescape's fixtures, planned for January, will be the first independent implementation.
- **Interoperability, run blind:** with AER-1 (Brennan Zambo), expected results were committed before either side ran anything (stafordtituss/amep@5f59f88). A completed call bound to its signed invocation by digest alone, and a refusal was not taken as an effect. The run found and fixed a bug in which a refusal had been imported as an effect (stafordtituss/amep#11).
- **Evidence format and verifiers:** https://github.com/stafordtituss/amep, published as `amep-protocol` (PyPI) and `@stafordtituss/amep` (npm), with an IETF Internet-Draft (draft-stafordtituss-agentic-mandate-evidence).

## Discussion

- Presented at the MCP Agents Working Group call on 2026-11-20. Feedback: take it forward as an extension, on the TypeScript SDK's extension points; support discovery and filtering of servers that sign; clarify partial adoption; consider regulated industries as early adopters.
- Review on this PR, incorporated in revision 0.3:
  - @vendrell46 (payments) showed that, without an approval, nothing in the evidence bounded an amount. AMEP now defines exact-decimal `value` and per-call and per-period `limits` ([Later Pieces](#later-pieces), item 3).
  - @zambodotdev asked for outcome states around the receipt, binding to the call and its arguments, and minting on the execution path. These led to the call statement, `args_digest`, recovery and the minting rule.
- Revision 0.4 narrows the proposal to call statements, as @zambodotdev suggested on 26 November ("checkable beats presented") and as proposed to the sponsor the same day. The full design is kept at revision 0.3 and linked above.
- Revision 0.5 addresses the sponsor's review by @LucaButBoring on 10 December.

### Changes in revision 0.5

From @LucaButBoring's review:

1. The extension is `io.modelcontextprotocol/call-statements`, with `_meta` keys under the same prefix. The old names are noted once, and accepting them is an open question.
2. Capability negotiation states where each side advertises, per protocol era, in one place, matching MCP's Extension Negotiation (client capabilities in `_meta["io.modelcontextprotocol/clientCapabilities"]` from `2026-07-28`).
3. `callStatements: true` is removed; `revision` covers future changes.
4. The key set is a JWK Set (RFC 7517 §5), shown as a non-normative example. `roles`, `nbf`/`exp` and `revoked` are the only added members, and the "MUST ignore" line is removed.
5. The invocation identifier example is 128 random bits in base64url (a UUIDv4 has 122). The text now says the identifier is a nonce that nobody recomputes; the recomputed value is `args_digest`.
6. The requirement that the extension never changes `content` or `structuredContent` is removed.
7. The signature algorithm is declared (`proof.alg`, and `alg` per key). Ed25519 is the baseline every checker supports, and ML-DSA-65 (FIPS 204) is an option over the same domain-separated input. A statement with an unsupported algorithm is not evidence, and the checker records why.
8. The link to AMEP's by-hand verification recipe is fixed.
9. Recovery says what a client does when a statement can't be recovered: the outcome is not established, and the absence is not evidence that the call didn't run.
10. A sequence diagram shows the end-to-end flow, including recovery.
11. Engagement with the Security Interest Group is planned before this moves beyond Draft.

### Clarification to revision 0.5

No new message, and every change is additive, so the revision stays `"0.5"`.

1. A statement that fails only the argument check (step 2) is no longer "not evidence". It is kept as evidence that the call's arguments were changed between client and server, matching AMEP's conformance vectors `arguments-rewritten-in-transit` (I2, when effects executed) and `arguments-rewritten-in-transit--nothing-executed` (I7, when none did). Statements that fail the invocation or signature check (steps 1 and 3) remain not evidence. Found while implementing revision 0.5 in `packages/mcp-evidence` (stafordtituss/amep#158).
2. **Composition with Tasks** (new subsection). When a call runs as a task, the statement rides in the `CallToolResult` returned for the completed task, names the original invocation identifier, is minted at the terminal status, and outlives the task. From @LucaButBoring's suggestion that the task's result inherit the same semantics, minted on completion since `disposition` has no useful in-progress state. No new message or member.

3. **The task identifier in the statement** (Composition with Tasks, items 1 and 5). A statement for a call run as a task carries `task`, and the invocation identifier is the idempotency key for task creation. This closes two failure modes: a retry after a lost response creating a second task, and a statement for one task being presented for another. `task` appears only for calls run as tasks, and the checking steps are unchanged, so the revision stays `"0.5"`. From @LucaButBoring's question on how the task identifier relates to the invocation identifier.

4. **Plain HTTP for a key set on a loopback host** ([Key Set](#key-set)). A server running on `localhost`, `127.0.0.1` or `[::1]` may advertise a plain-HTTP `keys` URL on a loopback host, so a server can be run and tested locally, as every MCP conformance fixture is. A client accepts it only from a server that is itself on a loopback host. Everything else still requires HTTPS, and the revision stays `"0.5"`. Found while writing the conformance scenario (modelcontextprotocol/conformance#640), where a strict HTTPS check would fail every local fixture.

5. **A successful call with no effects recorded** ([Result Metadata](#result-metadata-the-call-statement), requirement 2). `not_executed` is signed only when the server knows the tool did not run: it refused before acting, or the call was never dispatched to it. A normal result with no effect recorded is `completed` with `effect_count` 0 only when the server knows the tool has no effects, and the statement then says how the server knows, in `effects_basis`, inside the signature:
   - `declared_readonly`: the tool is registered with MCP's own `readOnlyHint: true` annotation. This is a declaration made at registration, a hint by its own name: it says the tool was declared read-only, not that this call had no effects.
   - `tool_affirmed`: the tool affirmed during the call that it had none. This is a runtime assertion by the same party whose work is being attested. When both apply, the server signs `tool_affirmed`, the claim about this call.
   - `ledger_observed`: an effect ledger independent of the tool observed no effect for this call. Only this one is proven absence. It is defined so that a server with such a ledger can say so; neither reference implementation has one, so neither signs it.

   `effects_basis` MUST be present on every `completed` statement with `effect_count` 0, and MUST NOT be present on any other statement. A checker treats a statement that breaks either rule, or carries a value it does not know, as malformed, and so not evidence. A checker MUST report `effects_basis` with the outcome, and MUST NOT present `declared_readonly` or `tool_affirmed` as proof that nothing happened: absence of recorded effects, declared absence and proven absence are three different claims, and only the last stands without its source attached. Otherwise the outcome is unknown and the server returns no statement, as requirement 2 already says for an error with nothing recorded. "No statement" never means "nothing happened". A checker that sees a successful call with no statement grades the outcome unattested (not established, as everywhere else in this proposal), and MUST NOT infer `not_executed` from the silence: that inference would reopen the premature closure this clarification closes, one layer out, with the checker doing what the server's signature no longer does. The reason for the rule is that "nothing recorded" can mean "nothing happened" or "the tool forgot to record it", and a signed claim that nothing ran, for a tool that did run, is premature closure of the same kind as the Tasks bug Maxim Frolov found on SDK 2.6.0, where task-creating responses were signed `not_executed` while the task was still working. Effects recorded alongside a no-effect affirmation are a bug in the tool: the server signs the effects, with no `effects_basis`, and reports the bug. Found by building the extension twice: the TypeScript implementation signed `not_executed` for such a call and the Python one signed `completed` with 0. Both now follow this rule. `effects_basis` and the unattested grade are pins from Brandon (Voicescape) in review. `effects_basis` is a new member, required only on the statements this clarification already limits, so the revision stays `"0.5"`. A checker written before this clarification still verifies the signature but reads `completed` with 0 without its source; a checker written after it treats a `completed`/0 statement without `effects_basis`, as an earlier server signs it, as not evidence, so the outcome is not established, the safe direction.

6. **Numbers outside I-JSON in the arguments** ([Checking a Statement](#checking-a-statement), step 2). Arguments are whatever the tool's schema allows, so they can hold a number of magnitude above 2^53 - 1, or one no IEEE 754 double can hold, such as `1e400`. Such a number canonicalizes to different bytes in different implementations (AMEP spec 12.1, "Number range"): JavaScript parses 2^53 + 1 as 2^53, while Python keeps it exact, so no digest over it can be shared. `1e400` is worse than imprecise. JavaScript parses it to `Infinity`, which `JSON.stringify` then writes as `null`, so a careless pipeline changes the value's type, not just its precision: a round trip through a double is not close enough. The server MUST NOT fail the call because of such a number. It signs the statement without `args_digest`, with `args_unbound: "non_ijson_number"` instead, and with `args_unbound_paths`: the JSON Pointer (RFC 6901) of every such number, never the number itself, as an array sorted by UTF-16 code units (as JCS sorts member names). The pointers use member names exactly as received, never normalized, so the NFC rule of requirement 3 does not apply to them: the caller has to be able to recompute them from what it sent. For example, `{"order": {"lines": [{"qty": 1}, {"qty": 1152921504606846976}]}}` gives `["/order/lines/1/qty"]`. Both members are inside the signature, and `args_unbound_paths` MUST be present exactly when `args_unbound` is. The server detects the case by walking the parsed arguments and flagging any number that is not a finite double within ±(2^53 - 1); a fraction such as `1.5` is fine.

   What a checker can conclude depends on what it holds. A caller-checker, holding the arguments it sent, can verify the reason: it treats the binding to the arguments as not established, never as a mismatch, only when the arguments it sent hold numbers outside I-JSON at exactly the listed paths. If they hold no such number, or hold them at other paths, the server received other arguments than were sent, and step 2 fails as for a differing digest; a hop that rewrites the call and adds a big number, to get an unbound statement instead of a differing digest, at least has to match the shape of what was sent. A third-party checker, holding only the statement, cannot tell a genuine non-I-JSON argument from a rewrite: for it, no binding was established, for a reason the signer asserts, which is neither a detected rewrite nor a verified binding. A tool whose arguments carry large identifiers or amounts should take them as strings, so the binding holds. The rule under clarifications 5 and 6 is the same: a value that cannot be represented exactly is labelled unbound or unknown, and never left to a parser to decide what it meant. Found the same way: the TypeScript implementation failed the call, and the Python one signed a digest the TypeScript one could not reproduce. `args_unbound_paths` and the distinction between caller and third-party checkers are pins from Brandon (Voicescape) in review. `args_unbound` and `args_unbound_paths` are new optional members, used only where revision 0.5 as written had no shareable answer, so the revision stays `"0.5"`. A checker written before this clarification fails step 2 for such a statement, which is the safe direction: it fails closed on a shape it does not understand, rather than pass a binding it never verified.

7. **Where "no statement" is described, and the state a repeat reports** ([Result Metadata](#result-metadata-the-call-statement), requirement 2, and [Composition with Tasks](#composition-with-tasks), items 3 and 5). The exception of clarification 5 is now stated where the statement is required and where task statuses are listed: a successful result may carry no statement when its effects were neither declared, affirmed, nor ledger-observed; show the result, mark effects unconfirmed. Item 5 now says that a repeat may return the task's status from creation time, that its answer names the state it reports in `_meta` (`io.modelcontextprotocol/snapshot`, `{status, as_of}`), and that a client learns the current status with `tasks/get`. From Maxim Frolov's run of the reference implementation on SDK 2.6.0, and Brandon (Voicescape) in review. The `snapshot` member is new, on the answer to a repeat only, and a client that doesn't know it reads the handle as before, so the revision stays `"0.5"`.

## Open Questions

1. Should Server Cards or the registry `server.json` carry the extension settings, so clients can filter servers before connecting?
2. Should `wantsReceipts` be renamed `wantsStatements`, at the cost of compatibility with existing implementations?
3. **Security Interest Group review.** The Security Interest Group's charter includes "tamper-evident records of what a tool call did and under what authority". Engagement with the group is planned, and its review is a step before this proposal moves beyond Draft.
4. Should implementations also accept the revision 0.3 names (`io.github.stafordtituss/amep-evidence` and its `amep-*` keys) for a transition period, or only the `io.modelcontextprotocol/` names?
5. Should a client be able to state which signature algorithms it supports, or a server attach both an Ed25519 and an ML-DSA-65 signature, so that a server can adopt ML-DSA-65 without leaving Ed25519-only checkers without evidence?

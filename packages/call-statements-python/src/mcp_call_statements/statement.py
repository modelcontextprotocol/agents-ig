"""Call statements: what they contain, the bytes they sign, and how a checker reads them.

Section names in comments are those of the proposal, revision 0.5
(modelcontextprotocol/agents-ig#31, `proposals/0000-amep-evidence-extension.md`).
"""

from __future__ import annotations

import hashlib
import math
import re
import secrets
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from mcp_call_statements.jcs import canonicalize
from mcp_call_statements.keys import OBSERVER, SigningKey, b64url_decode, b64url_encode

__all__ = [
    "CALL_STATEMENT_KEY",
    "CLIENT_CAPABILITIES_META_KEY",
    "DISPOSITIONS",
    "EXTENSION_ID",
    "INVOCATION_ID_KEY",
    "NON_IJSON_NUMBER",
    "REVISION",
    "SIGNING_PREFIX",
    "CheckResult",
    "Disposition",
    "args_digest",
    "canonical_problems",
    "check_statement",
    "has_non_ijson_number",
    "mint_statement",
    "new_invocation_id",
    "signing_input",
]

EXTENSION_ID = "io.modelcontextprotocol/call-statements"
REVISION = "0.5"
INVOCATION_ID_KEY = "io.modelcontextprotocol/invocation-id"
CALL_STATEMENT_KEY = "io.modelcontextprotocol/call-statement"
CLIENT_CAPABILITIES_META_KEY = "io.modelcontextprotocol/clientCapabilities"

Disposition = Literal["completed", "not_executed", "failed_after_effects"]
DISPOSITIONS: tuple[Disposition, ...] = ("completed", "not_executed", "failed_after_effects")

# Signing: "AMEP-v0.3" 0x00 "call_statement" 0x00, then JCS(statement without proof).
SIGNING_PREFIX = b"AMEP-v0.3\x00call_statement\x00"

MAX_INVOCATION_ID_LENGTH = 256
_SAFE_INTEGER = 2**53 - 1  # I-JSON (RFC 7493) safe range
NON_IJSON_NUMBER = "non_ijson_number"  # the `args_unbound` reason
_HEX = re.compile(r"\A(?:[0-9a-f]{2})+\Z")


def new_invocation_id() -> str:
    """A fresh invocation identifier: `i-` and 128 random bits in base64url (Request Metadata)."""
    return "i-" + b64url_encode(secrets.token_bytes(16))


def args_digest(arguments: Mapping[str, Any] | None) -> str:
    """Lowercase hex SHA-256 of the JCS form of the arguments as received (`{}` when there were none)."""
    return hashlib.sha256(canonicalize({} if arguments is None else arguments)).hexdigest()


def has_non_ijson_number(value: Any) -> bool:
    """True when a parsed JSON value holds, anywhere, a number outside I-JSON.

    That is a number that isn't a finite IEEE 754 double within +/-(2^53 - 1): an `int` beyond
    the range (2^53 + 1, 10^21), or a `float` that is infinite, NaN, or beyond the range (`1e21`,
    which a JavaScript peer can't tell from the integer). Such a number canonicalizes differently
    across implementations (AMEP spec 12.1, "Number range"), so no digest over it can be shared.
    A fraction like 1.5 is fine.
    """
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return False
    if isinstance(value, int):
        return abs(value) > _SAFE_INTEGER
    if isinstance(value, float):
        return not math.isfinite(value) or abs(value) > _SAFE_INTEGER
    if isinstance(value, Mapping):
        return any(has_non_ijson_number(v) for v in value.values())
    if isinstance(value, Sequence) and not isinstance(value, bytes | bytearray):
        return any(has_non_ijson_number(v) for v in value)
    return False


def signing_input(statement: Mapping[str, Any]) -> bytes:
    """The bytes the signature covers: the prefix, then the JCS form of the statement without `proof`."""
    body = {k: v for k, v in statement.items() if k != "proof"}
    return SIGNING_PREFIX + canonicalize(body)


def canonical_problems(value: Any, path: str = "statement") -> list[str]:
    """Canonical data (Result Metadata, requirement 3): safe-range numbers and NFC strings.

    Member names are unique by construction in a parsed `dict`.
    """
    problems: list[str] = []
    if isinstance(value, bool) or value is None:
        return problems
    if isinstance(value, int):
        if abs(value) > _SAFE_INTEGER:
            problems.append(f"{path} is outside the I-JSON safe range")
    elif isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")) or abs(value) > _SAFE_INTEGER:
            problems.append(f"{path} is outside the I-JSON safe range")
    elif isinstance(value, str):
        if unicodedata.normalize("NFC", value) != value:
            problems.append(f"{path} is not in Unicode NFC")
    elif isinstance(value, Mapping):
        for k, v in value.items():
            if unicodedata.normalize("NFC", k) != k:
                problems.append(f"member name {k!r} in {path} is not in Unicode NFC")
            problems.extend(canonical_problems(v, f"{path}.{k}"))
    elif isinstance(value, Sequence):
        for i, v in enumerate(value):
            problems.extend(canonical_problems(v, f"{path}[{i}]"))
    return problems


def mint_statement(
    *,
    key: SigningKey,
    statement_id: str,
    invocation: str,
    digest: str | None,
    observed_by: str,
    disposition: Disposition,
    effect_count: int,
    t: int,
    task: str | None = None,
    args_unbound: str | None = None,
) -> dict[str, Any]:
    """Build and sign one call statement (Result Metadata, Signing).

    `digest` is the `args_digest`. For arguments holding a number outside I-JSON, pass
    `digest=None` and `args_unbound="non_ijson_number"` instead.
    """
    if (digest is None) == (args_unbound is None) or args_unbound not in (None, NON_IJSON_NUMBER):
        raise ValueError(f"a statement carries args_digest, or args_unbound {NON_IJSON_NUMBER!r}, not both")
    if disposition not in DISPOSITIONS:
        raise ValueError(f"unknown disposition {disposition!r}")
    if effect_count < 0 or (disposition == "not_executed" and effect_count != 0):
        # Honest dispositions: never sign not_executed for a call that executed an effect.
        raise ValueError(f"effect_count {effect_count} is not possible with disposition {disposition!r}")
    if disposition == "failed_after_effects" and effect_count == 0:
        raise ValueError("failed_after_effects needs at least one effect; with none the call is not_executed")
    if OBSERVER not in key.roles:
        raise ValueError(f"key {key.kid!r} does not have the observer role")
    statement: dict[str, Any] = {
        "id": statement_id,
        "kind": "call_statement",
        "invocation": invocation,
        **({"args_digest": digest} if digest is not None else {"args_unbound": args_unbound}),
        "observed_by": observed_by,
        "disposition": disposition,
        "effect_count": effect_count,
        "t": t,
    }
    if task is not None:
        statement["task"] = task
    problems = canonical_problems(statement)
    if problems:
        raise ValueError("; ".join(problems))
    statement["proof"] = {"alg": key.alg, "kid": key.kid, "v": 2, "sig": key.sign_hex(signing_input(statement))}
    return statement


# ---------------------------------------------------------------------------------------------
# Checking a Statement


@dataclass(frozen=True)
class CheckResult:
    """What a checker concludes about one statement (Checking a Statement).

    `evidence` is false when step 1 or 3 fails (or the algorithm is unsupported): the statement
    must not be treated as evidence. When `evidence` is true but `arguments_match` is false, the
    statement is evidence of a different fact: the server signed for this invocation, but for
    other arguments, so something between client and server changed the call. `arguments_match`
    is `None` when step 2 was skipped, or when the statement carries `args_unbound` for arguments
    that do hold a number outside I-JSON (`arguments_unbound` is then true): the binding to the
    arguments is not established, which is never a mismatch.
    """

    evidence: bool
    arguments_match: bool | None
    disposition: str | None
    effect_count: int | None
    reason: str | None = None
    unsupported_algorithm: bool = False
    arguments_unbound: bool = False

    @property
    def describes_the_call_sent(self) -> bool:
        return self.evidence and self.arguments_match is not False


def _not_evidence(reason: str, *, unsupported: bool = False) -> CheckResult:
    return CheckResult(False, None, None, None, reason, unsupported)


def check_statement(
    statement: Any,
    key_set: Mapping[str, Any],
    *,
    invocation: str | None = None,
    arguments: Mapping[str, Any] | None = None,
    check_arguments: bool = True,
) -> CheckResult:
    """Run the four checking steps on a statement.

    Args:
        statement: The statement, as received.
        key_set: The server's JWK Set, `{"keys": [...]}`.
        invocation: The identifier the client sent. `None` skips step 1 (for an auditor who
            only holds the statement).
        arguments: The arguments the client sent (`None` means none were sent: `{}`).
        check_arguments: `False` skips step 2.
    """
    if not isinstance(statement, Mapping):
        return _not_evidence("statement is not a JSON object")
    if statement.get("kind") != "call_statement":
        return _not_evidence("kind is not call_statement")

    # Step 1: it is for this call.
    if invocation is not None and statement.get("invocation") != invocation:
        return _not_evidence("invocation does not equal the identifier sent")

    # Step 3: it is signed (run before step 2, whose failure still leaves evidence).
    signed = _check_signature(statement, key_set)
    if signed is not None:
        return signed

    # Step 4: what it says. A statement whose fields are impossible is malformed, so not evidence.
    if "args_unbound" in statement and (
        statement.get("args_unbound") != NON_IJSON_NUMBER or "args_digest" in statement
    ):
        return _not_evidence("args_unbound is not 'non_ijson_number', or comes with args_digest")
    disposition = statement.get("disposition")
    count = statement.get("effect_count")
    if disposition not in DISPOSITIONS:
        return _not_evidence(f"unknown disposition {disposition!r}")
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        return _not_evidence("effect_count is not a non-negative integer")
    if disposition == "not_executed" and count != 0:
        return _not_evidence("not_executed with a non-zero effect_count")

    # Step 2: it is for these arguments.
    arguments_match: bool | None = None
    reason = None
    unbound = False
    if check_arguments:
        sent_unbound = has_non_ijson_number({} if arguments is None else arguments)
        if "args_unbound" in statement:
            if sent_unbound:
                # No digest over these arguments can be shared: the binding is not established.
                unbound = True
                reason = "arguments hold a number outside I-JSON: the binding to them is not established"
            else:
                # The arguments sent hold no such number, so the server received other arguments.
                arguments_match = False
                reason = (
                    "args_unbound, but the arguments sent hold no number outside I-JSON: "
                    "the call was changed in transit"
                )
        else:
            arguments_match = not sent_unbound and statement.get("args_digest") == args_digest(arguments)
            if not arguments_match:
                reason = "args_digest does not match the arguments sent: the call was changed in transit"
    return CheckResult(True, arguments_match, disposition, count, reason, arguments_unbound=unbound)


def _check_signature(statement: Mapping[str, Any], key_set: Mapping[str, Any]) -> CheckResult | None:
    proof = statement.get("proof")
    if not isinstance(proof, Mapping):
        return _not_evidence("statement has no proof")
    if proof.get("v") != 2:
        return _not_evidence("proof.v is not 2")
    kid, alg, sig = proof.get("kid"), proof.get("alg"), proof.get("sig")
    if not isinstance(kid, str) or not isinstance(alg, str) or not isinstance(sig, str):
        return _not_evidence("proof.kid, proof.alg and proof.sig must be strings")
    if not _HEX.match(sig):
        return _not_evidence("proof.sig is not lowercase hex")
    keys = key_set.get("keys") if isinstance(key_set, Mapping) else None
    if not isinstance(keys, list):
        return _not_evidence("the key set is not a JWK Set")
    matches = [k for k in keys if isinstance(k, Mapping) and k.get("kid") == kid]
    if len(matches) != 1:
        return _not_evidence(f"key {kid!r} is not in the key set" if not matches else f"key {kid!r} is listed twice")
    jwk = matches[0]
    if jwk.get("alg") != alg:
        return _not_evidence(f"proof.alg {alg!r} does not equal the key's alg {jwk.get('alg')!r}")
    roles = jwk.get("roles")
    if not isinstance(roles, list) or OBSERVER not in roles:
        return _not_evidence(f"key {kid!r} does not have the observer role")
    if "revoked" in jwk and jwk["revoked"] is not False:
        return _not_evidence(f"key {kid!r} is revoked")
    t, nbf, exp = statement.get("t"), jwk.get("nbf"), jwk.get("exp")
    if not all(isinstance(v, int) and not isinstance(v, bool) for v in (t, nbf, exp)):
        return _not_evidence("t, nbf and exp must be integers")
    assert isinstance(t, int) and isinstance(nbf, int) and isinstance(exp, int)
    if not nbf <= t < exp:
        return _not_evidence(f"t is outside key {kid!r}'s nbf-exp window")
    if alg != "Ed25519":
        return _not_evidence(f"unsupported algorithm {alg!r}", unsupported=True)
    try:
        if not verify_ed25519(jwk, bytes.fromhex(sig), signing_input(statement)):
            return _not_evidence("the signature does not verify")
    except ValueError as exc:
        return _not_evidence(str(exc))
    return None


# Ed25519 acceptance: canonical R and S, and no small-order public keys, so that every checker
# accepts the same signatures (Checking a Statement, step 3).
_P = 2**255 - 19
_L = 2**252 + 27742317777372353535851937790883648493
# The y coordinates of the points of small order: 0 (order 4), 1 (identity), p-1 (order 2) and
# the two of order 8. With the sign bit, these are all eight small-order points.
_ORDER_8_Y = int.from_bytes(bytes.fromhex("26e8958fc2b227b045c3f489f2ef98f0d5dfac05d3c63339b13802886d53fc05"), "little")
_SMALL_ORDER_Y = frozenset({0, 1, _P - 1, _ORDER_8_Y, _P - _ORDER_8_Y})


def _y_of(encoded: bytes) -> int:
    return int.from_bytes(encoded, "little") & ((1 << 255) - 1)


def verify_ed25519(jwk: Mapping[str, Any], signature: bytes, data: bytes) -> bool:
    """Verify an Ed25519 signature under a JWK, with the strict acceptance rule."""
    if jwk.get("kty") != "OKP" or jwk.get("crv") != "Ed25519" or not isinstance(jwk.get("x"), str):
        raise ValueError("the key is not an Ed25519 JWK")
    public = b64url_decode(jwk["x"])
    if len(public) != 32:
        raise ValueError("the Ed25519 key is not 32 bytes")
    y = _y_of(public)
    if y >= _P:
        raise ValueError("the Ed25519 key is not canonically encoded")
    if y in _SMALL_ORDER_Y:
        raise ValueError("the Ed25519 key has small order")
    if len(signature) != 64:
        return False
    if _y_of(signature[:32]) >= _P:
        return False  # non-canonical R
    if int.from_bytes(signature[32:], "little") >= _L:
        return False  # non-canonical S
    try:
        Ed25519PublicKey.from_public_bytes(public).verify(signature, data)
    except InvalidSignature:
        return False
    return True

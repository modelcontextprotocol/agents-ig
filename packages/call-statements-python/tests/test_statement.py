import copy
import hashlib
from typing import Any

import pytest

from mcp_call_statements import SigningKey, args_digest, check_statement, jwk_set, mint_statement, signing_input
from mcp_call_statements.keys import b64url_encode
from mcp_call_statements.statement import _ORDER_8_Y, _P, _L, new_invocation_id

NOW = 1_800_000_000
SEED = bytes(range(32))


def make_key(**kw: Any) -> SigningKey:
    return SigningKey.from_seed("observer-1", SEED, nbf=NOW - 100, exp=NOW + 100, **kw)


def make_statement(key: SigningKey, **kw: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "statement_id": "server:test:c-1",
        "invocation": "i-RjQ2kcUM5rdq4lgZo4xZKw",
        "digest": args_digest({"title": "Dune", "copies": 2}),
        "observed_by": "server:test",
        "disposition": "completed",
        "effect_count": 1,
        "t": NOW,
    } | kw
    return mint_statement(key=key, **fields)


def test_args_digest_is_sha256_of_jcs() -> None:
    assert args_digest(None) == hashlib.sha256(b"{}").hexdigest()
    assert args_digest({}) == args_digest(None)
    assert args_digest({"b": 1, "a": [1.0, "x"]}) == hashlib.sha256(b'{"a":[1,"x"],"b":1}').hexdigest()


def test_invocation_ids_are_128_random_bits() -> None:
    a, b = new_invocation_id(), new_invocation_id()
    assert a != b and a.startswith("i-") and len(a) == 2 + 22


def test_signing_input_has_the_prefix_and_omits_proof() -> None:
    key = make_key()
    s = make_statement(key)
    data = signing_input(s)
    assert data.startswith(b"AMEP-v0.3\x00call_statement\x00{")
    assert b"proof" not in data
    assert s["proof"] == {"alg": "Ed25519", "kid": "observer-1", "v": 2, "sig": s["proof"]["sig"]}
    assert len(s["proof"]["sig"]) == 128 and s["proof"]["sig"] == s["proof"]["sig"].lower()
    assert "task" not in s


def test_a_good_statement_is_evidence() -> None:
    key = make_key()
    s = make_statement(key)
    r = check_statement(s, jwk_set([key]), invocation=s["invocation"], arguments={"copies": 2, "title": "Dune"})
    assert r.evidence and r.arguments_match and r.disposition == "completed" and r.effect_count == 1


def test_changed_arguments_are_evidence_of_a_rewrite() -> None:
    key = make_key()
    s = make_statement(key)
    r = check_statement(s, jwk_set([key]), invocation=s["invocation"], arguments={"title": "Dune", "copies": 20})
    assert r.evidence and r.arguments_match is False and not r.describes_the_call_sent


def tamper(s: dict[str, Any], path: tuple[str, ...], value: Any) -> dict[str, Any]:
    s = copy.deepcopy(s)
    target = s
    for p in path[:-1]:
        target = target[p]
    target[path[-1]] = value
    return s


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ((("invocation",), "i-other"), "invocation"),
        ((("effect_count",), 5), "signature"),
        ((("proof", "kid"), "nobody"), "not in the key set"),
        ((("proof", "alg"), "ML-DSA-65"), "alg"),
        ((("proof", "v"), 1), "proof.v"),
        ((("proof", "sig"), "AB" * 64), "lowercase hex"),
        ((("t",), NOW + 1000), "window"),
        ((("t",), NOW - 1000), "window"),
    ],
)
def test_statements_that_are_not_evidence(change: tuple[tuple[str, ...], Any], reason: str) -> None:
    key = make_key()
    s = make_statement(key)
    bad = tamper(s, *change)
    r = check_statement(bad, jwk_set([key]), invocation=s["invocation"], arguments={"title": "Dune", "copies": 2})
    assert not r.evidence
    assert reason in (r.reason or "")


def test_key_set_members_are_honoured() -> None:
    s = make_statement(make_key())
    for jwk_change, reason in [
        ({"roles": ["approver"]}, "observer"),
        ({"revoked": True}, "revoked"),
        ({"revoked": "yes"}, "revoked"),
        ({"nbf": NOW + 1}, "window"),
        ({"exp": NOW}, "window"),  # exp is exclusive
    ]:
        jwks = jwk_set([make_key()])
        jwks["keys"][0].update(jwk_change)
        r = check_statement(s, jwks, check_arguments=False)
        assert not r.evidence and reason in (r.reason or ""), jwk_change


def test_an_unsupported_algorithm_is_reported_as_such() -> None:
    key = make_key()
    s = make_statement(key)
    s["proof"]["alg"] = "ML-DSA-65"
    jwks = {"keys": [{"kty": "AKP", "kid": "observer-1", "alg": "ML-DSA-65", "roles": ["observer"], "nbf": 0, "exp": NOW * 2}]}
    r = check_statement(s, jwks, check_arguments=False)
    assert not r.evidence and r.unsupported_algorithm


def test_a_key_without_the_observer_role_cannot_mint() -> None:
    with pytest.raises(ValueError):
        make_statement(make_key(roles=["approver"]))


@pytest.mark.parametrize(
    ("disposition", "count"), [("not_executed", 1), ("completed", -1), ("failed_after_effects", 0), ("maybe", 0)]
)
def test_dishonest_dispositions_are_refused(disposition: str, count: int) -> None:
    with pytest.raises(ValueError):
        make_statement(make_key(), disposition=disposition, effect_count=count)


def test_statements_must_be_canonical_data() -> None:
    with pytest.raises(ValueError, match="NFC"):
        make_statement(make_key(), invocation="i-cafe\u0301")
    with pytest.raises(ValueError, match="safe range"):
        make_statement(make_key(), t=2**53)


def test_strict_ed25519_acceptance() -> None:
    key = make_key()
    s = make_statement(key)
    jwks = jwk_set([key])
    sig = bytes.fromhex(s["proof"]["sig"])
    # S + L verifies under a lax checker but is not canonical.
    big_s = (int.from_bytes(sig[32:], "little") + _L).to_bytes(32, "little")
    r = check_statement(tamper(s, ("proof", "sig"), (sig[:32] + big_s).hex()), jwks, check_arguments=False)
    assert not r.evidence
    # Small-order and non-canonical public keys are refused.
    for public in [bytes(32), (1).to_bytes(32, "little"), (_P - 1).to_bytes(32, "little"),
                   _ORDER_8_Y.to_bytes(32, "little"), (_P + 3).to_bytes(32, "little")]:
        bad = copy.deepcopy(jwks)
        bad["keys"][0]["x"] = b64url_encode(public)
        assert not check_statement(s, bad, check_arguments=False).evidence


def test_small_order_constants() -> None:
    # The two order-8 points have y and p - y; both are in the list.
    other = int.from_bytes(bytes.fromhex("c7176a703d4dd84fba3c0b760d10670f2a2053fa2c39ccc64ec7fd7792ac037a"), "little")
    assert other + _ORDER_8_Y == _P


def test_task_is_signed_when_present() -> None:
    key = make_key()
    s = make_statement(key, task="task-42")
    assert s["task"] == "task-42"
    assert b'"task":"task-42"' in signing_input(s)
    assert check_statement(s, jwk_set([key]), check_arguments=False).evidence


# ---------------------------------------------------------------------------------------------
# effects_basis and args_unbound_paths (clarifications 5 and 6, with Brandon's pins)


def _resign(key: SigningKey, statement: dict[str, Any]) -> dict[str, Any]:
    """Sign a statement as given, bypassing mint_statement's checks: what a careless server could send."""
    body = {k: v for k, v in statement.items() if k != "proof"}
    body["proof"] = {"alg": key.alg, "kid": key.kid, "v": 2}
    body["proof"]["sig"] = key.sign_hex(signing_input(body))
    return body


@pytest.mark.parametrize("basis", ["declared_readonly", "tool_affirmed", "ledger_observed"])
def test_effects_basis_is_signed_and_reported(basis: str) -> None:
    key = make_key()
    s = make_statement(key, effect_count=0, effects_basis=basis)
    assert s["effects_basis"] == basis
    r = check_statement(s, jwk_set([key]), invocation=s["invocation"], arguments={"copies": 2, "title": "Dune"})
    assert r.evidence and r.effect_count == 0 and r.effects_basis == basis
    other = "ledger_observed" if basis != "ledger_observed" else "tool_affirmed"
    tampered = check_statement({**s, "effects_basis": other}, jwk_set([key]), check_arguments=False)
    assert not tampered.evidence and "signature" in (tampered.reason or "")


@pytest.mark.parametrize(
    "fields",
    [
        {"effect_count": 0},  # completed/0 without effects_basis
        {"effect_count": 0, "effects_basis": "readOnlyHint"},  # not a known basis
        {"effect_count": 1, "effects_basis": "tool_affirmed"},  # effects_basis with effects
        {"disposition": "not_executed", "effect_count": 0, "effects_basis": "declared_readonly"},
        {"disposition": "failed_after_effects", "effect_count": 1, "effects_basis": "tool_affirmed"},
    ],
)
def test_effects_basis_missing_or_misplaced_is_malformed(fields: dict[str, Any]) -> None:
    key = make_key()
    s = {k: v for k, v in make_statement(key).items() if k != "effects_basis"} | fields
    with pytest.raises(ValueError, match="effects_basis"):
        mint_statement(
            key=key,
            statement_id=s["id"],
            invocation=s["invocation"],
            digest=s["args_digest"],
            observed_by=s["observed_by"],
            disposition=s["disposition"],
            effect_count=s["effect_count"],
            t=s["t"],
            effects_basis=s.get("effects_basis"),
        )
    r = check_statement(_resign(key, s), jwk_set([key]), check_arguments=False)
    assert not r.evidence and "malformed" in (r.reason or "")


def test_effects_basis_is_reported_only_for_completed_with_zero() -> None:
    key = make_key()
    s = make_statement(key)
    assert "effects_basis" not in s
    assert check_statement(s, jwk_set([key]), check_arguments=False).effects_basis is None


def test_args_unbound_paths_are_json_pointers_sorted_by_code_units() -> None:
    from mcp_call_statements import is_unbound_paths, non_ijson_paths

    assert non_ijson_paths({"order": {"lines": [{"qty": 1}, {"qty": 2**60}]}}) == ["/order/lines/1/qty"]
    assert non_ijson_paths({"z": 2**60, "a": [1, float("inf"), [-(2**60)]], "m": {"n": 1.5}}) == [
        "/a/1",
        "/a/2/0",
        "/z",
    ]
    assert non_ijson_paths({"a/b": 2**60, "c~d": 1e21, "": [2**60]}) == ["//0", "/a~1b", "/c~0d"]
    assert non_ijson_paths({"n": 2**53 - 1, "s": "9007199254740993", "b": True}) == []
    # UTF-16 code units, as JCS sorts member names (and as JavaScript sorts): U+FF5E after U+1F600.
    assert non_ijson_paths({"\uff5e": 2**60, "\U0001f600": 2**60}) == ["/\U0001f600", "/\uff5e"]
    assert is_unbound_paths(["/a", "/b"])
    for bad in [[], ["/b", "/a"], ["/a", "/a"], ["a"], [""], ["/a~2"], [1], "/a"]:
        assert not is_unbound_paths(bad), bad


def _unbound(key: SigningKey, paths: list[str]) -> dict[str, Any]:
    return make_statement(key, digest=None, args_unbound="non_ijson_number", args_unbound_paths=paths)


def test_a_caller_checker_matches_args_unbound_paths_against_the_arguments_it_sent() -> None:
    key = make_key()
    sent = {"order": {"lines": [{"qty": 2**60}, {"qty": 1}]}}
    s = _unbound(key, ["/order/lines/0/qty"])
    ok = check_statement(s, jwk_set([key]), invocation=s["invocation"], arguments=sent)
    assert ok.evidence and ok.arguments_match is None and ok.arguments_unbound
    assert ok.args_unbound_paths == ("/order/lines/0/qty",)
    # The server received the big number at another path, or one more: a rewrite.
    for delivered_paths in (["/order/lines/1/qty"], ["/fee", "/order/lines/0/qty"]):
        moved = _unbound(key, delivered_paths)
        r = check_statement(moved, jwk_set([key]), invocation=moved["invocation"], arguments=sent)
        assert r.evidence and r.arguments_match is False and not r.arguments_unbound
        assert "changed in transit" in (r.reason or "")


def test_a_third_party_sees_only_that_no_binding_was_established() -> None:
    key = make_key()
    s = _unbound(key, ["/n"])
    r = check_statement(s, jwk_set([key]), check_arguments=False)
    assert r.evidence and r.arguments_match is None and r.arguments_unbound
    assert "asserted by the signer" in (r.reason or "")


@pytest.mark.parametrize(
    "change",
    [
        {"args_unbound_paths": None},  # args_unbound without paths
        {"args_unbound_paths": []},
        {"args_unbound_paths": ["n"]},
        {"args_unbound_paths": ["/b", "/a"]},
    ],
)
def test_args_unbound_paths_missing_or_malformed_is_not_evidence(change: dict[str, Any]) -> None:
    key = make_key()
    s = _unbound(key, ["/n"])
    s = {k: v for k, v in s.items() if k != "args_unbound_paths"}
    if change["args_unbound_paths"] is not None:
        s["args_unbound_paths"] = change["args_unbound_paths"]
    r = check_statement(_resign(key, s), jwk_set([key]), arguments={"n": 2**60})
    assert not r.evidence and "args_unbound_paths" in (r.reason or "")


def test_args_unbound_paths_without_args_unbound_is_not_evidence() -> None:
    key = make_key()
    s = make_statement(key) | {"args_unbound_paths": ["/n"]}
    r = check_statement(_resign(key, s), jwk_set([key]), check_arguments=False)
    assert not r.evidence
    with pytest.raises(ValueError, match="args_unbound_paths"):
        make_statement(key, args_unbound_paths=["/n"])
    with pytest.raises(ValueError, match="args_unbound_paths"):
        make_statement(key, digest=None, args_unbound="non_ijson_number")


def test_paths_keep_member_names_as_they_arrived() -> None:
    """A member name not in NFC is copied, not normalized, so the caller recomputes the same path."""
    key = make_key()
    name = "e\u0301"  # NFD
    s = _unbound(key, [f"/{name}"])
    r = check_statement(s, jwk_set([key]), invocation=s["invocation"], arguments={name: 2**60})
    assert r.evidence and r.arguments_unbound

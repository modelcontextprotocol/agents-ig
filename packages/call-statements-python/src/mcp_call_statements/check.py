"""Check one call statement from the command line.

    call-statements-check --statement s.json --keys jwks.json \\
        [--invocation i-...] [--arguments args.json | --no-arguments-check]

`--statement` takes the statement itself, a `{"call_statement": ...}` recovery body, or a
`tools/call` result with the statement in `_meta`. Prints the outcome as JSON. Exits 0 when the
statement is evidence for the call described, 2 when it is evidence that the arguments were
changed in transit, and 1 when it is not evidence.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from typing import Any

from mcp_call_statements.statement import CALL_STATEMENT_KEY, check_statement


def _load(path: str) -> Any:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _statement_of(body: Any) -> Any:
    if isinstance(body, dict):
        if "call_statement" in body:
            return body["call_statement"]
        meta = body.get("_meta")
        if isinstance(meta, dict) and CALL_STATEMENT_KEY in meta:
            return meta[CALL_STATEMENT_KEY]
    return body


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--statement", required=True)
    parser.add_argument("--keys", required=True, help="the server's JWK Set, as a file")
    parser.add_argument("--invocation", help="the invocation identifier the client sent")
    parser.add_argument("--arguments", help="the arguments the client sent, as a file (default: {})")
    parser.add_argument("--no-arguments-check", action="store_true")
    args = parser.parse_args(argv)

    result = check_statement(
        _statement_of(_load(args.statement)),
        _load(args.keys),
        invocation=args.invocation,
        arguments=_load(args.arguments) if args.arguments else None,
        check_arguments=not args.no_arguments_check,
    )
    print(json.dumps(asdict(result), indent=2))
    if not result.evidence:
        return 1
    return 2 if result.arguments_match is False else 0


if __name__ == "__main__":
    sys.exit(main())

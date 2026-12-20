"""`io.modelcontextprotocol/call-statements` (revision 0.5) for the MCP Python SDK.

Server: `CallStatements` (an extension) and `current_call()` (what a tool reports it did).
Client: `CallStatementsClient`. Checking: `check_statement`, standalone, with no SDK involved.
"""

from mcp_call_statements.client import CallStatementsClient, fetch_key_set, recovery_uri
from mcp_call_statements.keys import OBSERVER, SigningKey, jwk_set
from mcp_call_statements.server import (
    CallRecord,
    CallStatements,
    InMemoryStatementStore,
    StatementStore,
    current_call,
    record_no_effect,
    serve_key_set,
)
from mcp_call_statements.statement import (
    CALL_STATEMENT_KEY,
    EXTENSION_ID,
    INVOCATION_ID_KEY,
    REVISION,
    CheckResult,
    NON_IJSON_NUMBER,
    args_digest,
    check_statement,
    has_non_ijson_number,
    mint_statement,
    new_invocation_id,
    signing_input,
)

__all__ = [
    "CALL_STATEMENT_KEY",
    "EXTENSION_ID",
    "INVOCATION_ID_KEY",
    "OBSERVER",
    "REVISION",
    "CallRecord",
    "CallStatements",
    "CallStatementsClient",
    "CheckResult",
    "NON_IJSON_NUMBER",
    "InMemoryStatementStore",
    "SigningKey",
    "StatementStore",
    "args_digest",
    "check_statement",
    "current_call",
    "fetch_key_set",
    "has_non_ijson_number",
    "jwk_set",
    "mint_statement",
    "new_invocation_id",
    "record_no_effect",
    "recovery_uri",
    "serve_key_set",
    "signing_input",
]

"""RFC 8785 JSON Canonicalization Scheme (JCS).

Written from RFC 8785 itself:

* Objects: members sorted by their names as arrays of UTF-16 code units (section 3.2.3).
* Strings: the ECMAScript JSON.stringify form, so only `"`, `\\` and control characters below
  U+0020 are escaped, with the short forms where they exist and `\\u00xx` (lowercase hex)
  otherwise (section 3.2.2.2).
* Numbers: IEEE 754 doubles, written as ECMAScript's Number.prototype.toString writes them
  (section 3.2.2.3). An integer that is not exactly a double is first rounded to one, which is
  what every JavaScript checker does when it parses the same JSON.
* Literals: `null`, `true`, `false`. No whitespace anywhere.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any

__all__ = ["canonicalize", "canonicalize_text", "format_number"]

_SHORT_ESCAPES = {
    0x08: "\\b",
    0x09: "\\t",
    0x0A: "\\n",
    0x0C: "\\f",
    0x0D: "\\r",
    0x22: '\\"',
    0x5C: "\\\\",
}


def canonicalize(value: Any) -> bytes:
    """The JCS form of a JSON value, as UTF-8 bytes."""
    return canonicalize_text(value).encode("utf-8")


def canonicalize_text(value: Any) -> str:
    """The JCS form of a JSON value, as a string."""
    parts: list[str] = []
    _write(value, parts)
    return "".join(parts)


def _write(value: Any, out: list[str]) -> None:
    if value is None:
        out.append("null")
    elif value is True:
        out.append("true")
    elif value is False:
        out.append("false")
    elif isinstance(value, str):
        out.append(_string(value))
    elif isinstance(value, int | float):
        out.append(format_number(value))
    elif isinstance(value, Mapping):
        for key in value:
            if not isinstance(key, str):
                raise TypeError(f"JCS: object member names must be strings, not {type(key).__name__}")
        out.append("{")
        for i, key in enumerate(sorted(value, key=_utf16_key)):
            if i:
                out.append(",")
            out.append(_string(key))
            out.append(":")
            _write(value[key], out)
        out.append("}")
    elif isinstance(value, Sequence) and not isinstance(value, bytes | bytearray):
        out.append("[")
        for i, item in enumerate(value):
            if i:
                out.append(",")
            _write(item, out)
        out.append("]")
    else:
        raise TypeError(f"JCS: {type(value).__name__} is not a JSON value")


def _utf16_key(name: str) -> bytes:
    # Big-endian UTF-16 bytes compare in the same order as the code units they encode.
    return name.encode("utf-16-be", "surrogatepass")


def _string(text: str) -> str:
    out = ['"']
    for ch in text:
        code = ord(ch)
        if code in _SHORT_ESCAPES:
            out.append(_SHORT_ESCAPES[code])
        elif code < 0x20:
            out.append(f"\\u{code:04x}")
        elif 0xD800 <= code <= 0xDFFF:
            # A lone surrogate has no UTF-8 form, so the canonical bytes would not exist.
            raise ValueError("JCS: string contains a lone surrogate")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def format_number(number: int | float) -> str:
    """Write a number as ECMAScript's Number.prototype.toString does (RFC 8785 section 3.2.2.3)."""
    if isinstance(number, bool):
        raise TypeError("JCS: a boolean is not a number")
    value = float(number)  # an int that a double can't hold exactly is rounded, as JavaScript does
    if math.isnan(value) or math.isinf(value):
        raise ValueError("JCS: NaN and Infinity are not JSON numbers")
    if value == 0:
        return "0"  # also -0
    sign = "-" if value < 0 else ""
    # repr() gives the shortest digit string that round-trips, which is what ECMAScript requires.
    digits_tuple = Decimal(repr(abs(value))).as_tuple()
    digits = "".join(str(d) for d in digits_tuple.digits)
    exponent = int(digits_tuple.exponent)
    stripped = digits.rstrip("0")
    exponent += len(digits) - len(stripped)
    digits = stripped.lstrip("0")
    k = len(digits)
    n = k + exponent  # value = 0.d1d2...dk * 10^n
    if k <= n <= 21:
        body = digits + "0" * (n - k)
    elif 0 < n <= 21:
        body = digits[:n] + "." + digits[n:]
    elif -6 < n <= 0:
        body = "0." + "0" * (-n) + digits
    else:
        e = n - 1
        mantissa = digits[0] + ("." + digits[1:] if k > 1 else "")
        body = f"{mantissa}e{'+' if e >= 0 else '-'}{abs(e)}"
    return sign + body

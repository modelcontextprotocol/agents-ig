import struct

import pytest

from mcp_call_statements.jcs import canonicalize_text, format_number


def from_bits(bits: int) -> float:
    return struct.unpack(">d", bits.to_bytes(8, "big"))[0]


# RFC 8785, Appendix B: IEEE 754 bit patterns and their canonical form.
@pytest.mark.parametrize(
    ("bits", "expected"),
    [
        (0x0000000000000000, "0"),
        (0x8000000000000000, "0"),
        (0x0000000000000001, "5e-324"),
        (0x8000000000000001, "-5e-324"),
        (0x7FEFFFFFFFFFFFFF, "1.7976931348623157e+308"),
        (0xFFEFFFFFFFFFFFFF, "-1.7976931348623157e+308"),
        (0x4340000000000000, "9007199254740992"),
        (0xC340000000000000, "-9007199254740992"),
        (0x4430000000000000, "295147905179352830000"),
        (0x44B52D02C7E14AF5, "9.999999999999997e+22"),
        (0x44B52D02C7E14AF6, "1e+23"),
        (0x44B52D02C7E14AF7, "1.0000000000000001e+23"),
        (0x444B1AE4D6E2EF4E, "999999999999999700000"),
        (0x444B1AE4D6E2EF4F, "999999999999999900000"),
        (0x444B1AE4D6E2EF50, "1e+21"),
        (0x3EB0C6F7A0B5ED8C, "9.999999999999997e-7"),
        (0x3EB0C6F7A0B5ED8D, "0.000001"),
        (0x41B3DE4355555553, "333333333.3333332"),
        (0x41B3DE4355555554, "333333333.33333325"),
        (0x41B3DE4355555555, "333333333.3333333"),
        (0x41B3DE4355555556, "333333333.3333334"),
        (0x41B3DE4355555557, "333333333.33333343"),
        (0xBECBF647612F3696, "-0.0000033333333333333333"),
        (0x43143FF3C1CB0959, "1424953923781206.2"),
    ],
)
def test_rfc8785_numbers(bits: int, expected: str) -> None:
    assert format_number(from_bits(bits)) == expected


def test_integers_are_doubles() -> None:
    assert format_number(1) == "1"
    assert format_number(1.0) == "1"
    assert format_number(-0.0) == "0"
    assert format_number(4.5) == "4.5"
    assert format_number(0.002) == "0.002"
    assert format_number(1e-7) == "1e-7"
    assert format_number(1e21) == "1e+21"
    # An integer a double can't hold is rounded, as a JavaScript checker parsing the same JSON would.
    assert format_number(2**53 + 1) == "9007199254740992"
    assert format_number(12345678901234567890) == "12345678901234567000"


def test_non_finite_numbers_are_refused() -> None:
    for bad in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError):
            format_number(bad)


def test_member_order_is_by_utf16_code_units() -> None:
    # RFC 8785 section 3.2.3.
    value = {
        "\u20ac": "Euro Sign",
        "\r": "Carriage Return",
        "\ufb33": "Hebrew Letter Dalet With Dagesh",
        "1": "One",
        "\U0001f600": "Emoji: Grinning Face",
        "\u0080": "Control",
        "\u00f6": "Latin Small Letter O With Diaeresis",
    }
    out = canonicalize_text(value)
    order = [out.index(f'"{k}"') if k != "\r" else out.index('"\\r"') for k in value]
    names = [k for _, k in sorted(zip(order, value, strict=True))]
    assert names == ["\r", "1", "\u0080", "\u00f6", "\u20ac", "\U0001f600", "\ufb33"]


def test_strings_escape_only_what_json_stringify_does() -> None:
    assert canonicalize_text("\u20ac$\u000f\nA'B\"\\\\\"/") == '"\u20ac$\\u000f\\nA\'B\\"\\\\\\\\\\"/"'
    assert canonicalize_text("\b\t\f\r\u001f") == '"\\b\\t\\f\\r\\u001f"'
    assert canonicalize_text("<\u2028>") == '"<\u2028>"'


def test_rfc8785_structure_example() -> None:
    # RFC 8785 section 3.2.2.
    value = {
        "numbers": [333333333.33333329, 1e30, 4.50, 2e-3, 0.000000000000000000000000001],
        "string": "\u20ac$\u000f\nA'B\"\\\\\"/",
        "literals": [None, True, False],
    }
    assert canonicalize_text(value) == (
        '{"literals":[null,true,false],"numbers":[333333333.3333333,1e+30,4.5,0.002,1e-27],'
        '"string":"\u20ac$\\u000f\\nA\'B\\"\\\\\\\\\\"/"}'
    )


def test_refuses_what_has_no_canonical_form() -> None:
    with pytest.raises(TypeError):
        canonicalize_text({1: "x"})
    with pytest.raises(ValueError):
        canonicalize_text("\ud800")
    with pytest.raises(TypeError):
        canonicalize_text(b"bytes")

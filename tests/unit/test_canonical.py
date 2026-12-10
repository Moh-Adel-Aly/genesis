"""Canonical JSON (RFC 8785 / JCS) — spec §6.1. Supports T02/T27 hashing determinism."""
import json
import math
import re

import pytest
from hypothesis import given, settings, strategies as st

from genesis_core.canonical import CanonicalizationError, canonical_json, format_number

NUMBER_RE = re.compile(r"^-?(0|[1-9][0-9]*)(\.[0-9]+)?(e[+-][0-9]+)?$")


@pytest.mark.parametrize("value, expected", [
    (0.0, "0"), (-0.0, "0"), (1.0, "1"), (-1.0, "-1"), (0.5, "0.5"), (4.35, "4.35"),
    (1e21, "1e+21"), (1e20, "100000000000000000000"), (1e-6, "0.000001"), (1e-7, "1e-7"),
    (5e-324, "5e-324"), (1.7976931348623157e308, "1.7976931348623157e+308"),
    (333333333.3333333, "333333333.3333333"), (0.1 + 0.2, "0.30000000000000004"),
    (123456789012345680000.0, "123456789012345680000"), (9007199254740992.0, "9007199254740992"),
    (-1.5e-10, "-1.5e-10"), (1.2345e22, "1.2345e+22"), (1.5e-5, "0.000015"),
    (0.33, "0.33"), (2.5e-7, "2.5e-7"), (123e-20, "1.23e-18"),
    (0, "0"), (7, "7"), (-42, "-42"), (2**53 - 1, "9007199254740991"),
])
def test_number_formatting_matches_ecmascript(value, expected):
    assert format_number(value) == expected
    assert canonical_json(value) == expected.encode()


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_non_finite_rejected(bad):
    with pytest.raises(CanonicalizationError):
        canonical_json({"x": bad})


def test_unsafe_integers_rejected():
    with pytest.raises(CanonicalizationError):
        canonical_json(2**53 + 1)
    with pytest.raises(CanonicalizationError):
        canonical_json(18446744073709551615)
    with pytest.raises(CanonicalizationError):
        canonical_json(10**400)


def test_large_integers_exact_as_double_format_like_the_double():
    assert canonical_json(2**53) == b"9007199254740992"
    assert canonical_json(10**21) == b"1e+21"
    assert canonical_json(-(2**64)) == b"-18446744073709552000"


def test_structure_whitespace_and_literals():
    obj = {"b": [1, True, None, False], "a": {"z": "x", "y": 1.5}, "": 0}
    assert canonical_json(obj) == b'{"":0,"a":{"y":1.5,"z":"x"},"b":[1,true,null,false]}'
    assert canonical_json((1, 2)) == b"[1,2]"


def test_string_escaping():
    s = "q\"b\\s/\b\f\n\r\t\x00\x1f\x7f é😀"
    out = canonical_json(s).decode("utf-8")
    assert out == '"q\\"b\\\\s/\\b\\f\\n\\r\\t\\u0000\\u001f\x7f é😀"'
    assert json.loads(out) == s


def test_keys_sorted_by_utf16_code_units():
    # U+1F600 is a surrogate pair (D83D ...) and sorts BEFORE U+FB01 in UTF-16,
    # although its code point is larger.
    obj = {"ﬁ": 1, "\U0001F600": 2, "a": 3, "B": 4}
    assert canonical_json(obj).decode() == '{"B":4,"a":3,"\U0001F600":2,"ﬁ":1}'


def test_rfc8785_example_object():
    obj = {"numbers": [333333333.33333329, 1e30, 4.50, 2e-3, 0.000000000000000000000000001],
           "string": "€$" + chr(0x0F) + chr(0x0A) + "A'B" + chr(0x22) + chr(0x5C) + "\\" + '"/',
           "literals": [None, True, False]}
    expected = ('{"literals":[null,true,false],"numbers":[333333333.3333333,1e+30,4.5,0.002,1e-27],'
                '"string":"€$\\u000f\\nA\'B\\"\\\\\\\\\\"/"}')
    assert canonical_json(obj).decode("utf-8") == expected


def test_rejects_bad_types_and_keys():
    with pytest.raises(TypeError):
        canonical_json({1: "x"})
    with pytest.raises(TypeError):
        canonical_json({1, 2})
    with pytest.raises(CanonicalizationError):
        canonical_json("\ud800")


@settings(max_examples=500)
@given(st.floats(allow_nan=False, allow_infinity=False))
def test_float_round_trip(x):
    s = format_number(x)
    assert NUMBER_RE.match(s), s
    assert float(s) == x


json_values = st.recursive(
    st.none() | st.booleans() | st.integers(-(2**53 - 1), 2**53 - 1)
    | st.floats(allow_nan=False, allow_infinity=False) | st.text(),
    lambda children: st.lists(children, max_size=5)
    | st.dictionaries(st.text(st.characters(max_codepoint=0xD7FF), max_size=8), children, max_size=5),
    max_leaves=25)


@settings(max_examples=300)
@given(json_values)
def test_idempotent_and_parseable(v):
    b = canonical_json(v)
    again = canonical_json(json.loads(b.decode("utf-8")))
    assert again == b


no_float_values = st.recursive(
    st.none() | st.booleans() | st.integers(-(2**53 - 1), 2**53 - 1) | st.text(),
    lambda children: st.lists(children, max_size=5)
    | st.dictionaries(st.text(st.characters(max_codepoint=0xD7FF), max_size=8), children, max_size=5),
    max_leaves=25)


@settings(max_examples=300)
@given(no_float_values)
def test_matches_python_json_for_bmp_keys_without_floats(v):
    expected = json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert canonical_json(v) == expected.encode("utf-8")

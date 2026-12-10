"""Canonical JSON for hashing and wire checksums (spec §6.1).

RFC 8785 (JSON Canonicalization Scheme, JCS) compatible output:

* object members sorted by key, comparing UTF-16 code units;
* no insignificant whitespace;
* UTF-8 output; strings escape only ``"``, ``\\`` and U+0000..U+001F
  (``\\b \\t \\n \\f \\r`` short forms, otherwise ``\\u00xx`` lowercase hex);
  every other code point is emitted literally;
* numbers use the ECMAScript ``Number.prototype.toString`` algorithm.

Python-specific rules (documented in contracts/README.md):

* ``int`` values within ±(2**53 - 1) are emitted as plain decimal. Larger
  integers are accepted only if they denote an IEEE-754 double exactly or are
  its ECMAScript rendering (formatted like that double, so canonical output
  parsed by Python re-canonicalizes identically); others are rejected. uint64 seeds therefore travel as
  decimal strings.
* ``float`` NaN / ±Infinity are rejected; ``-0.0`` is emitted as ``0``.
* ``bool`` -> ``true``/``false``; ``None`` -> ``null``; ``tuple``/``list`` ->
  array; ``Mapping`` with ``str`` keys -> object. ``str``-valued Enums are
  emitted as their value. Anything else raises ``TypeError``.
* Lone surrogates in strings are rejected (not representable in UTF-8).
"""
from __future__ import annotations

import math
from enum import Enum
from typing import Any, Mapping

MAX_SAFE_INTEGER = 2**53 - 1

__all__ = ["canonical_json", "format_number", "CanonicalizationError", "MAX_SAFE_INTEGER"]


class CanonicalizationError(ValueError):
    """Value cannot be represented in canonical JSON."""


_SHORT_ESCAPES = {
    0x08: "\\b", 0x09: "\\t", 0x0A: "\\n", 0x0C: "\\f", 0x0D: "\\r",
    0x22: '\\"', 0x5C: "\\\\",
}


def _escape_string(s: str) -> str:
    out = ['"']
    for ch in s:
        cp = ord(ch)
        if cp in _SHORT_ESCAPES:
            out.append(_SHORT_ESCAPES[cp])
        elif cp < 0x20:
            out.append("\\u%04x" % cp)
        elif 0xD800 <= cp <= 0xDFFF:
            raise CanonicalizationError("lone surrogate in string")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def _format_float(x: float) -> str:
    """ECMAScript Number::toString for a finite double (radix 10)."""
    if math.isnan(x) or math.isinf(x):
        raise CanonicalizationError("NaN and Infinity are not representable in JSON")
    if x == 0.0:
        return "0"  # covers -0.0
    sign = "-" if x < 0 else ""
    # repr() yields the shortest round-tripping digit string (same digit
    # selection as ECMAScript); we only need to re-layout it.
    r = repr(abs(x))
    if "e" in r or "E" in r:
        mant, exp_s = r.lower().split("e")
        exp = int(exp_s)
    else:
        mant, exp = r, 0
    if "." in mant:
        int_part, frac_part = mant.split(".")
    else:
        int_part, frac_part = mant, ""
    digits = (int_part + frac_part)
    # value = 0.digits... * 10**point  (before stripping leading zeros)
    point = len(int_part) + exp
    stripped = digits.lstrip("0")
    point -= len(digits) - len(stripped)
    digits = stripped.rstrip("0") or "0"
    k = len(digits)
    n = point  # ECMAScript's n: value = digits * 10**(n-k)
    if k <= n <= 21:
        body = digits + "0" * (n - k)
    elif 0 < n <= 21:
        body = digits[:n] + "." + digits[n:]
    elif -6 < n <= 0:
        body = "0." + "0" * (-n) + digits
    else:
        e = n - 1
        esign = "+" if e >= 0 else "-"
        if k == 1:
            body = digits + "e" + esign + str(abs(e))
        else:
            body = digits[0] + "." + digits[1:] + "e" + esign + str(abs(e))
    return sign + body


def format_number(x: Any) -> str:
    """Format an int or float per JCS / ECMAScript rules."""
    if isinstance(x, bool):
        raise TypeError("bool is not a number")
    if isinstance(x, int):
        if abs(x) <= MAX_SAFE_INTEGER:
            return str(x)
        # Outside the safe range an integer is only accepted if it denotes a
        # double unambiguously: it equals that double exactly, or it is the
        # ECMAScript rendering of that double (e.g. "49811453694249310" for
        # 4.981145369424931e16 parsed back as a Python int). Anything else
        # would be silently rounded by a JCS implementation.
        try:
            f = float(x)
        except OverflowError:
            f = math.inf
        if not math.isinf(f):
            s = _format_float(f)
            if int(f) == x or s == str(x):
                return s
        raise CanonicalizationError(
            f"integer {x} is not exactly a double; encode as a decimal string")
    if isinstance(x, float):
        return _format_float(x)
    raise TypeError(f"not a number: {type(x).__name__}")


def _utf16_key(s: str) -> bytes:
    try:
        return s.encode("utf-16-be")
    except UnicodeEncodeError as exc:  # lone surrogate
        raise CanonicalizationError("lone surrogate in key") from exc


def _emit(obj: Any, out: list) -> None:
    if obj is None:
        out.append("null")
    elif obj is True:
        out.append("true")
    elif obj is False:
        out.append("false")
    elif isinstance(obj, Enum):
        _emit(obj.value, out)
    elif isinstance(obj, str):
        out.append(_escape_string(obj))
    elif isinstance(obj, (int, float)):
        out.append(format_number(obj))
    elif isinstance(obj, Mapping):
        items = []
        for k, v in obj.items():
            if isinstance(k, Enum):
                k = k.value
            if not isinstance(k, str):
                raise TypeError(f"object keys must be str, got {type(k).__name__}")
            items.append((k, v))
        items.sort(key=lambda kv: _utf16_key(kv[0]))
        for i in range(1, len(items)):
            if items[i][0] == items[i - 1][0]:
                raise CanonicalizationError(f"duplicate key {items[i][0]!r}")
        out.append("{")
        for i, (k, v) in enumerate(items):
            if i:
                out.append(",")
            out.append(_escape_string(k))
            out.append(":")
            _emit(v, out)
        out.append("}")
    elif isinstance(obj, (list, tuple)):
        out.append("[")
        for i, v in enumerate(obj):
            if i:
                out.append(",")
            _emit(v, out)
        out.append("]")
    else:
        raise TypeError(f"type {type(obj).__name__} is not JSON-serializable")


def canonical_json(obj: Any) -> bytes:
    """Return the RFC 8785-compatible canonical UTF-8 encoding of ``obj``."""
    out: list = []
    _emit(obj, out)
    return "".join(out).encode("utf-8")

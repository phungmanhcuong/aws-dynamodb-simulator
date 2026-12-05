"""DynamoDB attribute values: validation, number form, comparison, size."""
from __future__ import annotations

from decimal import Context, Decimal, InvalidOperation

WIDE = Context(prec=80)       # wide enough to count the digits of any input before the 38-digit check

TYPES = ("S", "N", "B", "BOOL", "NULL", "L", "M", "SS", "NS", "BS")


class ValidationError(Exception):
    """A ValidationException with real DynamoDB's message."""


def type_of(v: dict) -> str:
    return next(iter(v))


def number(text: str) -> str:
    """A number as DynamoDB stores and returns it: no leading or trailing zeros, at most 38 significant digits,
    magnitude between 1E-130 and 9.99...E+125."""
    try:
        d = WIDE.create_decimal(text)
    except (InvalidOperation, TypeError, ValueError):
        raise ValidationError(f"The parameter cannot be converted to a numeric value: {text}") from None
    if not d.is_finite():
        raise ValidationError(f"The parameter cannot be converted to a numeric value: {text}")
    if d == 0:
        return "0"
    digits = d.normalize(WIDE).as_tuple()
    if len(digits.digits) > 38:
        raise ValidationError("Attempting to store more than 38 significant digits in a Number")
    magnitude = len(digits.digits) + digits.exponent      # position of the leading digit
    if magnitude > 126:
        raise ValidationError("Number overflow. Attempting to store a number with magnitude larger than supported range")
    if magnitude < -129:
        raise ValidationError("Number underflow. Attempting to store a number with magnitude smaller than supported range")
    return format(d.normalize(WIDE), "f")


def raw_bytes(b) -> bytes:
    if isinstance(b, (bytes, bytearray)):
        return bytes(b)
    return str(b).encode()            # botocore sends a str given for a blob as its UTF-8 bytes


def clean(v: dict, top: bool = True, depth: int = 1) -> dict:
    """An attribute value checked and put in stored form (numbers normalised, sets checked)."""
    if depth > 32:
        raise ValidationError("Nesting Levels have exceeded supported limits: Attributes in the item have nested levels "
                              "beyond supported limit")
    if not isinstance(v, dict) or len(v) != 1 or type_of(v) not in TYPES:
        raise ValidationError("Supplied AttributeValue is empty, must contain exactly one of the supported datatypes")
    t = type_of(v)
    x = v[t]
    if t == "N":
        return {"N": number(x)}
    if t == "B":
        return {"B": raw_bytes(x)}
    if t in ("SS", "NS", "BS"):
        if not x:
            name = {"SS": "string", "NS": "number", "BS": "binary"}[t]
            raise ValidationError(f"One or more parameter values were invalid: An {name} set  may not be empty")
        items = [number(i) for i in x] if t == "NS" else [raw_bytes(i) for i in x] if t == "BS" else list(x)
        if len(set(items)) != len(items):
            shown = "[" + ", ".join(i if t == "NS" else '"%s"' % i for i in x) + "]" if t != "BS" else str(x)
            raise ValidationError(f"One or more parameter values were invalid: Input collection {shown} contains "
                                  f"duplicates.")
        return {t: items}
    if t == "NULL" and x is not True:
        raise ValidationError("One or more parameter values were invalid: Null attribute value types must have the "
                              "value of true")
    if t == "L":
        return {"L": [clean(i, False, depth + 1) for i in x]}
    if t == "M":
        if "" in x:
            raise ValidationError("Empty attribute name")
        return {"M": {k: clean(i, False, depth + 1) for k, i in x.items()}}
    return {t: x}


def out(v: dict) -> dict:
    """An attribute value as DynamoDB returns it: sets in sorted order."""
    t = type_of(v)
    if t == "SS":
        return {"SS": sorted(v["SS"])}
    if t == "NS":
        return {"NS": sorted(v["NS"], key=Decimal)}
    if t == "BS":
        return {"BS": sorted(v["BS"])}
    if t == "L":
        return {"L": [out(i) for i in v["L"]]}
    if t == "M":
        return {"M": {k: out(i) for k, i in v["M"].items()}}
    return {t: v[t]}


def compare(a: dict, b: dict):
    """-1, 0, 1 for two values of one comparable type; 0 or None (not equal / not comparable) otherwise."""
    ta, tb = type_of(a), type_of(b)
    if ta != tb:
        return None
    x, y = a[ta], b[tb]
    if ta == "N":
        x, y = Decimal(x), Decimal(y)
    elif ta == "S":
        x, y = x.encode(), y.encode()
    elif ta in ("SS", "NS", "BS"):
        return 0 if set(x) == set(y) else None
    elif ta in ("L", "M", "BOOL", "NULL"):
        return 0 if out(a) == out(b) else None
    return (x > y) - (x < y)


def size_of(v: dict) -> int:
    t = type_of(v)
    if t == "S":
        return len(v["S"])
    if t in ("B",):
        return len(v["B"])
    if t in ("SS", "NS", "BS", "L", "M"):
        return len(v[t])
    raise ValidationError("Invalid operand type for size")


def item_bytes(item: dict) -> int:
    """Rough size of an item, for the 1 MB page limit of Query and Scan."""
    def one(v):
        t = type_of(v)
        if t in ("S", "N"):
            return len(str(v[t]).encode())
        if t == "B":
            return len(v["B"])
        if t in ("SS", "NS"):
            return sum(len(str(i).encode()) for i in v[t])
        if t == "BS":
            return sum(len(i) for i in v["BS"])
        if t == "L":
            return 3 + sum(one(i) + 1 for i in v["L"])
        if t == "M":
            return 3 + sum(len(k.encode()) + one(i) + 1 for k, i in v["M"].items())
        return 1
    return sum(len(k.encode()) + one(v) for k, v in item.items())

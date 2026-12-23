"""DynamoDB expressions: condition / filter / key condition, update, projection.

Values are DynamoDB attribute values ({"S": "x"}, {"N": "1.5"}, {"L": [...]}, ...). Errors carry the message real
DynamoDB returns for the same mistake (tests/fixtures/real).
"""
from __future__ import annotations

import re
from decimal import Decimal
from typing import Optional

from .values import ValidationError, compare, number, size_of, type_of

TOKEN = re.compile(r"\s*(?:(?P<name>#[A-Za-z0-9_]+)|(?P<value>:[A-Za-z0-9_]+)|(?P<word>[A-Za-z_][A-Za-z0-9_]*)"
                   r"|(?P<num>\d+)|(?P<op><>|<=|>=|=|<|>|\(|\)|,|\.|\[|\]|\+|-))")
RESERVED = {w.upper() for w in """abort absolute action add after agent aggregate all allocate alter analyze and any archive
are array as asc ascii asensitive assertion asymmetric at atomic attach attribute auth authorization authorize auto avg back
backup base batch before begin between bigint binary bit blob block boolean both breadth bucket bulk by byte call called
calling capacity cascade cascaded case cast catalog char character check class clob close cluster clustered clustering
clusters coalesce collate collation collection column columns combine comment commit compact compile compress condition
conflict connect connection consistency consistent constraint constraints constructor consumed continue convert copy
corresponding count counter create cross cube current cursor cycle data database date datetime day deallocate dec decimal
declare default deferrable deferred define defined definition delete delimited depth deref desc describe descriptor detach
deterministic diagnostics directories disable disconnect distinct distribute do domain double drop dump duration dynamic
each element else elseif empty enable end equal equals error escape escaped eval evaluate exceeded except exception
exceptions exclusive exec execute exists exit explain explode export expression extended external extract fail false family
fetch fields file filter filtering final finish first fixed flattern float for force foreign format forward found free from
full function functions general generate get glob global go goto grant greater group grouping handler hash have having heap
hidden hold hour identified identity if ignore immediate import in including inclusive increment incremental index indexed
indexes indicator infinite initially inline inner innter inout input insensitive insert instead int integer intersect
interval into invalidate is isolation item items iterate join key keys lag language large last later lateral lead leading
leave left length less level like limit limited lines list load local localtime localtimestamp location locator lock locks
log loged long loop lower map match materialized max maxlen member merge method metrics min minus minute missing mod mode
modifies modify module month multi multiset name names national natural nchar nclob new next no none not null nullif
number numeric object of offline offset old on online only opaque open operator option or order ordinality other others out
outer output over overlaps override owner pad parallel parameter parameters partial partition partitioned partitions path
percent percentile permission permissions pipe pipelined plan pool position precision prepare preserve primary prior
private privileges procedure processed project projection property provisioning public put query quit quorum raise random
range rank raw read reads real rebuild record recursive reduce ref reference references referencing regexp region reindex
relative release remainder rename repeat replace request reset resignal resource response restore restrict result return
returning returns reverse revoke right role roles rollback rollup routine row rows rule rules sample satisfies save
savepoint scan schema scope scroll search second section segment segments select self semi sensitive separate sequence
serializable session set sets shard share shared short show signal similar size skewed smallint snapshot some source space
spaces sparse specific specifictype split sql sqlcode sqlerror sqlexception sqlstate sqlwarning start state static
statistics store stored stream string struct style sub submultiset subpartition substring subtype sum super symmetric
synonym system table tablesample temp temporary terminated text than then throughput time timestamp timezone tinyint to
token total touch trailing transaction transform translate translation treat trigger trim true truncate ttl tuple type
under undo union unique unit unknown unlogged unnest unprocessed unsigned until update upper url usage use user users using
uuid vacuum value valued values varchar variable variance varint varying view views virtual void wait when whenever where
while window with within without work wrapped write year zone""".split()}
RESERVED.add("STATUS")
RESERVED.discard("SIZE")        # real DynamoDB accepts "size = :v" as an attribute named size
FUNCTIONS = {"attribute_exists", "attribute_not_exists", "attribute_type", "begins_with", "contains", "size"}


class Syntax(ValidationError):
    pass


def tokenize(text: str, kind: str, spans: Optional[list] = None) -> list:
    out, pos = [], 0
    text = text or ""
    while pos < len(text):
        m = TOKEN.match(text, pos)
        if not m:
            if not text[pos:].strip():
                break
            bad = text[pos:].strip()[:1]
            raise Syntax(f"Invalid {kind}: Syntax error; token: \"{bad}\", near: \"{text[max(0, pos - 2):pos + 4].strip()}\"")
        pos = m.end()
        for k in ("name", "value", "word", "num", "op"):
            if m.group(k) is not None:
                out.append((k, m.group(k)))
                if spans is not None:
                    spans.append(m.span(k))
                break
    return out


class Parser:
    """One expression of a request. `names` and `values` are ExpressionAttributeNames / Values; the ones used are
    remembered so that unused ones can be reported."""

    def __init__(self, text: str, kind: str, names: dict, values: dict, used_names: set, used_values: set):
        self.kind, self.text = kind, text or ""
        self.spans: list = []
        self.toks = tokenize(text, kind, self.spans)
        self.i = 0
        self.names, self.values = names or {}, values or {}
        self.used_names, self.used_values = used_names, used_values

    # -- token helpers
    def peek(self, k=0):
        return self.toks[self.i + k] if self.i + k < len(self.toks) else (None, None)

    def take(self):
        t = self.peek()
        self.i += 1
        return t

    def fail(self):
        kind, tok = self.peek()
        if not self.spans:
            near = ""
        elif tok is None:                 # the text from the last token to the end, as it was written
            near = self.text[self.spans[-1][0]:]
        else:                             # from the token before to the token after
            near = self.text[self.spans[max(0, self.i - 1)][0]:self.spans[min(len(self.spans) - 1, self.i + 1)][1]]
        raise Syntax(f"Invalid {self.kind}: Syntax error; token: \"{tok if tok is not None else '<EOF>'}\", "
                     f"near: \"{near}\"")

    def expect(self, text: str):
        if self.peek()[1] != text:
            self.fail()
        self.i += 1

    def word(self, w: str) -> bool:
        k, t = self.peek()
        return k == "word" and t.upper() == w

    # -- operands
    def path(self) -> list:
        """A document path as a list of attribute names (str) and list indexes (int)."""
        out = []
        while True:
            k, t = self.take()
            if k == "name":
                if t not in self.names:
                    raise Syntax(f"Invalid {self.kind}: An expression attribute name used in the document path is not "
                                 f"defined; attribute name: {t}")
                self.used_names.add(t)
                out.append(self.names[t])
            elif k == "word":
                if t.upper() in RESERVED:
                    raise Syntax(f"Invalid {self.kind}: Attribute name is a reserved keyword; reserved keyword: {t}")
                out.append(t)
            else:
                self.i -= 1
                self.fail()
            while self.peek()[1] == "[":
                self.i += 1
                k, t = self.take()
                if k != "num":
                    self.i -= 1
                    self.fail()
                out.append(int(t))
                self.expect("]")
            if self.peek()[1] == ".":
                self.i += 1
                continue
            return out

    def operand(self):
        """("value", attribute value) | ("path", path) | ("func", name, args)"""
        k, t = self.peek()
        if k == "value":
            self.i += 1
            if t not in self.values:
                raise Syntax(f"Invalid {self.kind}: An expression attribute value used in expression is not defined; "
                             f"attribute value: {t}")
            self.used_values.add(t)
            return ("value", self.values[t])
        if k == "word" and self.peek(1)[1] == "(":
            name = t
            self.i += 2
            args = []
            if self.peek()[1] != ")":
                args.append(self.operand())
                while self.peek()[1] == ",":
                    self.i += 1
                    args.append(self.operand())
            self.expect(")")
            if name not in FUNCTIONS and name not in ("if_not_exists", "list_append"):
                raise Syntax(f"Invalid {self.kind}: Invalid function name; function: {name}")
            if len(args) != OPERANDS.get(name, 2):
                raise Syntax(f"Invalid {self.kind}: Incorrect number of operands for operator or function; operator or "
                             f"function: {name}, number of operands: {len(args)}")
            return ("func", name, args)
        if k in ("name", "word"):
            return ("path", self.path())
        self.fail()

    # -- conditions
    def condition(self):
        node = self.or_()
        if self.i < len(self.toks):
            self.fail()
        check_types(node, self.kind)
        return node

    def or_(self):
        node = self.and_()
        while self.word("OR"):
            self.i += 1
            node = ("or", node, self.and_())
        return node

    def and_(self):
        node = self.not_()
        while self.word("AND"):
            self.i += 1
            node = ("and", node, self.not_())
        return node

    def not_(self):
        if self.word("NOT"):
            self.i += 1
            return ("not", self.not_())
        return self.comparison()

    def comparison(self):
        if self.peek()[1] == "(":
            self.i += 1
            node = self.or_()
            self.expect(")")
            return node
        left = self.operand()
        k, t = self.peek()
        if t in ("=", "<>", "<", "<=", ">", ">="):
            self.i += 1
            return ("cmp", t, left, self.operand())
        if self.word("BETWEEN"):
            self.i += 1
            lo = self.operand()
            if not self.word("AND"):
                self.fail()
            self.i += 1
            return ("between", left, lo, self.operand())
        if self.word("IN"):
            self.i += 1
            self.expect("(")
            items = [self.operand()]
            while self.peek()[1] == ",":
                self.i += 1
                items.append(self.operand())
            self.expect(")")
            return ("in", left, items)
        if left[0] == "func" and left[1] in FUNCTIONS and left[1] != "size":
            return ("call", left[1], left[2])
        self.fail()

    # -- projection
    def projection(self) -> list:
        paths = [self.path()]
        while self.peek()[1] == ",":
            self.i += 1
            paths.append(self.path())
        if self.i < len(self.toks):
            self.fail()
        check_overlap(paths, self.kind)
        return paths

    # -- update
    def update(self) -> dict:
        out = {"SET": [], "REMOVE": [], "ADD": [], "DELETE": []}
        seen = set()
        if not self.toks:
            self.fail()
        while self.i < len(self.toks):
            k, t = self.take()
            clause = t.upper() if k == "word" else None
            if clause not in out or clause in seen:
                self.i -= 1
                self.fail()
            seen.add(clause)
            while True:
                if self.peek()[0] is None:
                    self.fail()
                path = self.path()
                if clause == "SET":
                    self.expect("=")
                    out["SET"].append((path, self.set_value()))
                elif clause == "REMOVE":
                    out["REMOVE"].append(path)
                else:
                    out[clause].append((path, self.operand()))
                if self.peek()[1] == ",":
                    self.i += 1
                    continue
                break
        check_overlap([p for p, _ in out["SET"]] + out["REMOVE"] + [p for p, _ in out["ADD"]] + [p for p, _ in out["DELETE"]],
                      self.kind)
        names = {"S": "STRING", "N": "NUMBER", "B": "BINARY", "BOOL": "BOOLEAN", "NULL": "NULL", "L": "LIST", "M": "MAP",
                 "SS": "SS", "NS": "NS", "BS": "BS"}
        for clause, allowed in (("ADD", ("N", "SS", "NS", "BS")), ("DELETE", ("SS", "NS", "BS"))):
            for _, node in out[clause]:
                if node[0] == "value" and type_of(node[1]) not in allowed:
                    raise Syntax(f"Invalid {self.kind}: Incorrect operand type for operator or function; operator: {clause}, "
                                 f"operand type: {names[type_of(node[1])]}, typeSet: ALLOWED_FOR_{clause}_OPERAND")
        return out

    def set_value(self):
        left = self.operand()
        if self.peek()[1] in ("+", "-"):
            op = self.take()[1]
            return ("arith", op, left, self.operand())
        return left


OPERANDS = {"attribute_exists": 1, "attribute_not_exists": 1, "size": 1}        # the other functions take two


def check_overlap(paths: list, kind: str):
    show = lambda p: "[" + ", ".join(str(x) if isinstance(x, str) else f"[{x}]" for x in p) + "]"
    for a in range(len(paths)):
        for b in range(a + 1, len(paths)):
            x, y = paths[a], paths[b]
            n = min(len(x), len(y))
            if x[:n] == y[:n]:
                raise Syntax(f"Invalid {kind}: Two document paths overlap with each other; must remove or rewrite one "
                             f"of these paths; path one: {show(x)}, path two: {show(y)}")


def check_types(node, kind: str):
    """What real DynamoDB refuses before it looks at the item: operand values of a type the operator cannot take."""
    def shown(v):
        t = type_of(v)
        return "{" + t + ":" + str(v[t]) + "}"

    def bad_type(op: str, v):
        return Syntax(f"Invalid {kind}: Incorrect operand type for operator or function; operator or function: {op}, "
                      f"operand type: {type_of(v)}")

    def same_path(op: str, first, rest):
        if first[0] == "path" and any(r[0] == "path" and r[1] == first[1] for r in rest):
            shown_path = "[" + ", ".join(str(x) if isinstance(x, str) else f"[{x}]" for x in first[1]) + "]"
            raise Syntax(f"Invalid {kind}: The first operand must be distinct from the remaining operands for this "
                         f"operator or function; operator: {op}, first operand: {shown_path}")

    if not isinstance(node, tuple):
        return
    if node[0] == "cmp":
        same_path(node[1], node[2], [node[3]])
    elif node[0] == "between":
        same_path("BETWEEN", node[1], [node[2], node[3]])
    elif node[0] == "in":
        if len(node[2]) > 100:
            raise Syntax(f"Invalid {kind}: The IN operator is provided with too many operands; number of operands: "
                         f"{len(node[2])}")
        same_path("IN", node[1], node[2])
    elif node[0] == "call" and node[1] in ("begins_with", "contains", "attribute_type") and len(node[2]) > 1:
        same_path(node[1], node[2][0], node[2][1:])
    if node[0] in ("and", "or", "not"):
        for child in node[1:]:
            check_types(child, kind)
    elif node[0] == "cmp" and node[1] in ("<", "<=", ">", ">="):
        for side in node[2:4]:
            if side[0] == "value" and type_of(side[1]) not in ("S", "N", "B"):
                raise bad_type(node[1], side[1])
    elif node[0] == "between":
        lo, hi = node[2], node[3]
        for side in (lo, hi):
            if side[0] == "value" and type_of(side[1]) not in ("S", "N", "B"):
                raise bad_type("BETWEEN", side[1])
        if lo[0] == "value" and hi[0] == "value":
            if type_of(lo[1]) != type_of(hi[1]):
                raise Syntax(f"Invalid {kind}: The BETWEEN operator requires same data type for lower and upper bounds; "
                             f"lower bound operand: AttributeValue: {shown(lo[1])}, upper bound operand: AttributeValue: "
                             f"{shown(hi[1])}")
            if kind != "KeyConditionExpression" and compare(lo[1], hi[1]) > 0:
                raise Syntax(f"Invalid {kind}: The BETWEEN operator requires upper bound to be greater than or equal to "
                             f"lower bound; lower bound operand: AttributeValue: {shown(lo[1])}, upper bound operand: "
                             f"AttributeValue: {shown(hi[1])}")
    elif node[0] == "call" and node[1] == "attribute_type" and len(node[2]) > 1 and node[2][1][0] == "value":
        v = node[2][1][1]
        if type_of(v) != "S":
            raise bad_type("attribute_type", v)
        if v["S"] not in ("S", "SS", "N", "NS", "B", "BS", "BOOL", "NULL", "L", "M"):
            raise Syntax(f"Invalid {kind}: Invalid attribute type name found; type: {v['S']}, valid types: "
                         "{S,SS,N,NS,B,BS,BOOL,NULL,L,M}")
    elif node[0] == "call" and node[1] == "begins_with" and len(node[2]) > 1 and node[2][1][0] == "value":
        if type_of(node[2][1][1]) not in ("S", "B"):
            raise bad_type("begins_with", node[2][1][1])
    elif node[0] == "call" and node[1] in ("begins_with", "contains") and len(node[2]) > 1 and node[2][1][0] == "func" \
            and node[2][1][1] == "size":                 # size() is a number
        raise Syntax(f"Invalid {kind}: Incorrect operand type for operator or function; operator or function: "
                     f"{node[1]}, operand type: N")


# ------------------------------------------------------------------------------------------------- evaluation
def get_path(item: dict, path: list):
    """The attribute value at a path, or None."""
    cur = {"M": item}
    for part in path:
        if isinstance(part, int):
            if "L" not in cur or part >= len(cur["L"]):
                return None
            cur = cur["L"][part]
        else:
            if "M" not in cur or part not in cur["M"]:
                return None
            cur = cur["M"][part]
    return cur


def resolve(node, item: dict):
    """The attribute value an operand stands for (None if the path is absent)."""
    if node[0] == "value":
        return node[1]
    if node[0] == "path":
        return get_path(item, node[1])
    if node[0] == "func" and node[1] == "size":
        v = resolve(node[2][0], item)
        if v is None or type_of(v) in ("N", "BOOL", "NULL"):       # no size: the comparison is false, not an error
            return None
        return {"N": str(size_of(v))}
    raise ValidationError("Invalid function usage")


def evaluate(node, item: dict) -> bool:
    kind = node[0]
    if kind == "or":
        return evaluate(node[1], item) or evaluate(node[2], item)
    if kind == "and":
        return evaluate(node[1], item) and evaluate(node[2], item)
    if kind == "not":
        return not evaluate(node[1], item)
    if kind == "cmp":
        a, b = resolve(node[2], item), resolve(node[3], item)
        if a is None or b is None:
            return node[1] == "<>" and not (node[2][0] == "func" or node[3][0] == "func")     # absent is "not equal"
        c = compare(a, b)
        if c is None:
            return node[1] == "<>" and type_of(a) != type_of(b) or (node[1] == "<>" and a != b)
        return {"=": c == 0, "<>": c != 0, "<": c < 0, "<=": c <= 0, ">": c > 0, ">=": c >= 0}[node[1]]
    if kind == "between":
        v, lo, hi = (resolve(n, item) for n in node[1:4])
        if v is None or lo is None or hi is None:
            return False
        a, b = compare(v, lo), compare(v, hi)
        return a is not None and b is not None and a >= 0 and b <= 0
    if kind == "in":
        v = resolve(node[1], item)
        return v is not None and any(compare(v, x) == 0 for x in (resolve(n, item) for n in node[2]) if x is not None)
    if kind == "call":
        name, args = node[1], node[2]
        if name in ("attribute_exists", "attribute_not_exists"):
            present = args[0][0] == "path" and get_path(item, args[0][1]) is not None
            return present if name == "attribute_exists" else not present
        a = resolve(args[0], item)
        b = resolve(args[1], item) if len(args) > 1 else None
        if name == "attribute_type":
            return a is not None and b is not None and type_of(a) == b.get("S")
        if a is None or b is None:
            return False
        if name == "begins_with":
            return type_of(a) == type_of(b) and type_of(a) in ("S", "B") and a[type_of(a)].startswith(b[type_of(b)])
        if name == "contains":
            ta, tb = type_of(a), type_of(b)
            if ta in ("S", "B") and tb == ta:
                return b[tb] in a[ta]
            if ta in ("SS", "NS", "BS") and tb == ta[0]:
                return any(compare({tb: x}, b) == 0 for x in a[ta])
            if ta == "L":
                return any(compare(x, b) == 0 for x in a["L"])
            return False
    raise ValidationError("unsupported expression")


def paths_in(node) -> list:
    """Every document path a condition tree reads (top-level attribute names matter for key checks)."""
    if not isinstance(node, tuple):
        return []
    if node[0] == "path":
        return [node[1]]
    out = []
    for x in node[1:]:
        if isinstance(x, tuple):
            out += paths_in(x)
        elif isinstance(x, list):
            for y in x:
                out += paths_in(y)
    return out


def arithmetic(op: str, a: dict, b: dict) -> dict:
    if a is None or b is None:
        raise ValidationError("The provided expression refers to an attribute that does not exist in the item")
    if type_of(a) != "N" or type_of(b) != "N":
        raise ValidationError("An operand in the update expression has an incorrect data type")
    from .values import WIDE
    x, y = Decimal(a["N"]), Decimal(b["N"])
    return {"N": number(str(WIDE.add(x, y) if op == "+" else WIDE.subtract(x, y)))}
